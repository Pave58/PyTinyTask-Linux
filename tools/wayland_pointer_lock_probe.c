#define _GNU_SOURCE
#include <wayland-client.h>
#include <wayland-client-protocol.h>
#include <sys/mman.h>
#include <unistd.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <time.h>
#include <string.h>
#include "xdg-shell-client-protocol.h"
#include "pointer-constraints-unstable-v1-client-protocol.h"
#include "relative-pointer-unstable-v1-client-protocol.h"

struct probe {
    struct wl_display *display;
    struct wl_compositor *compositor;
    struct wl_shm *shm;
    struct wl_seat *seat;
    struct wl_keyboard *keyboard;
    struct wl_pointer *pointer;
    struct wl_surface *surface;
    struct wl_surface *cursor_surface;
    struct wl_buffer *cursor_buffer;
    struct xdg_wm_base *wm_base;
    struct xdg_surface *xdg_surface;
    struct xdg_toplevel *toplevel;
    struct zwp_pointer_constraints_v1 *constraints;
    struct zwp_relative_pointer_manager_v1 *relative_manager;
    struct zwp_locked_pointer_v1 *locked_pointer;
    struct zwp_relative_pointer_v1 *relative_pointer;
    struct wl_buffer *buffer;
    FILE *log;
    int configured;
    int lock_active;
    uint32_t pointer_serial;
    int quit;
};

static uint64_t monotonic_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + ts.tv_nsec;
}

static void event(struct probe *p, const char *message)
{
    fprintf(p->log, "%llu %s\n", (unsigned long long)monotonic_ns(), message);
    fflush(p->log);
}

static void relative_motion(void *data, struct zwp_relative_pointer_v1 *pointer,
                            uint32_t time_hi, uint32_t time_lo,
                            wl_fixed_t dx, wl_fixed_t dy,
                            wl_fixed_t raw_dx, wl_fixed_t raw_dy)
{
    struct probe *p = data;
    fprintf(p->log, "%llu REL %.6f %.6f RAW %.6f %.6f\n",
            (unsigned long long)monotonic_ns(), wl_fixed_to_double(dx),
            wl_fixed_to_double(dy), wl_fixed_to_double(raw_dx),
            wl_fixed_to_double(raw_dy));
    fflush(p->log);
}

static const struct zwp_relative_pointer_v1_listener relative_listener = {
    .relative_motion = relative_motion,
};

static void locked(void *data, struct zwp_locked_pointer_v1 *pointer)
{
    struct probe *p = data;
    p->lock_active = 1;
    event(p, "LOCKED");
}

static void unlocked(void *data, struct zwp_locked_pointer_v1 *pointer)
{
    struct probe *p = data;
    p->lock_active = 0;
    event(p, "UNLOCKED");
}

static const struct zwp_locked_pointer_v1_listener lock_listener = {
    .locked = locked,
    .unlocked = unlocked,
};

static void request_lock(struct probe *p)
{
    if (!p->configured || !p->pointer || p->locked_pointer ||
        !p->constraints || !p->relative_manager)
        return;
    struct wl_region *region = NULL;
    if (getenv("PYTINYTASK_PROBE_LOCK_CENTER") != NULL) {
        region = wl_compositor_create_region(p->compositor);
        wl_region_add(region, 639, 359, 2, 2);
    }
    p->locked_pointer = zwp_pointer_constraints_v1_lock_pointer(
        p->constraints, p->surface, p->pointer, region,
        ZWP_POINTER_CONSTRAINTS_V1_LIFETIME_PERSISTENT);
    if (region)
        wl_region_destroy(region);
    zwp_locked_pointer_v1_add_listener(p->locked_pointer, &lock_listener, p);
    p->relative_pointer = zwp_relative_pointer_manager_v1_get_relative_pointer(
        p->relative_manager, p->pointer);
    zwp_relative_pointer_v1_add_listener(p->relative_pointer,
                                         &relative_listener, p);
    wl_display_flush(p->display);
    event(p, "LOCK_REQUESTED");
}

static void toggle_pointer_lock(struct probe *p)
{
    if (!p->pointer || !p->pointer_serial)
        return;
    if (p->lock_active) {
        zwp_locked_pointer_v1_destroy(p->locked_pointer);
        p->locked_pointer = NULL;
        zwp_relative_pointer_v1_destroy(p->relative_pointer);
        p->relative_pointer = NULL;
        p->lock_active = 0;
        wl_pointer_set_cursor(p->pointer, p->pointer_serial,
                              p->cursor_surface, 0, 0);
        wl_surface_commit(p->cursor_surface);
        wl_display_flush(p->display);
        event(p, "UNLOCKED");
    } else {
        wl_pointer_set_cursor(p->pointer, p->pointer_serial, NULL, 0, 0);
        wl_display_flush(p->display);
        request_lock(p);
    }
}

static void keyboard_keymap(void *data, struct wl_keyboard *keyboard,
                            uint32_t format, int32_t fd, uint32_t size)
{
    close(fd);
}
static void keyboard_enter(void *data, struct wl_keyboard *keyboard,
                           uint32_t serial, struct wl_surface *surface,
                           struct wl_array *keys) {}
static void keyboard_leave(void *data, struct wl_keyboard *keyboard,
                           uint32_t serial, struct wl_surface *surface) {}
static void keyboard_key(void *data, struct wl_keyboard *keyboard,
                         uint32_t serial, uint32_t time, uint32_t key,
                         uint32_t state)
{
    struct probe *p = data;
    if (key == 88 && state == WL_KEYBOARD_KEY_STATE_PRESSED) {
        event(p, "LOCK_TOGGLE_KEY");
        toggle_pointer_lock(p);
    }
}
static void keyboard_modifiers(void *data, struct wl_keyboard *keyboard,
                               uint32_t serial, uint32_t depressed,
                               uint32_t latched, uint32_t locked,
                               uint32_t group) {}
static void keyboard_repeat_info(void *data, struct wl_keyboard *keyboard,
                                 int32_t rate, int32_t delay) {}
static const struct wl_keyboard_listener keyboard_listener = {
    .keymap = keyboard_keymap,
    .enter = keyboard_enter,
    .leave = keyboard_leave,
    .key = keyboard_key,
    .modifiers = keyboard_modifiers,
    .repeat_info = keyboard_repeat_info,
};

static void pointer_enter(void *data, struct wl_pointer *pointer,
                          uint32_t serial, struct wl_surface *surface,
                          wl_fixed_t x, wl_fixed_t y)
{
    struct probe *p = data;
    p->pointer_serial = serial;
    fprintf(p->log, "%llu MOTION %.6f %.6f\n",
            (unsigned long long)monotonic_ns(), wl_fixed_to_double(x),
            wl_fixed_to_double(y));
    fflush(p->log);
    wl_pointer_set_cursor(pointer, serial, NULL, 0, 0);
    event(p, "POINTER_ENTER_CURSOR_HIDDEN");
    if (getenv("PYTINYTASK_PROBE_NO_AUTOLOCK") == NULL) {
        request_lock(p);
    }
}

static void pointer_leave(void *data, struct wl_pointer *pointer,
                          uint32_t serial, struct wl_surface *surface) {}
static void pointer_motion(void *data, struct wl_pointer *pointer, uint32_t time,
                           wl_fixed_t x, wl_fixed_t y)
{
    struct probe *p = data;
    fprintf(p->log, "%llu MOTION %.6f %.6f\n",
            (unsigned long long)monotonic_ns(), wl_fixed_to_double(x),
            wl_fixed_to_double(y));
    fflush(p->log);
}
static void pointer_button(void *data, struct wl_pointer *pointer, uint32_t serial,
                           uint32_t time, uint32_t button, uint32_t state)
{
    struct probe *p = data;
    fprintf(p->log, "%llu BUTTON %u %u\n",
            (unsigned long long)monotonic_ns(), button, state);
    fflush(p->log);
}
static void pointer_axis(void *data, struct wl_pointer *pointer, uint32_t time,
                         uint32_t axis, wl_fixed_t value) {}
static void pointer_frame(void *data, struct wl_pointer *pointer) {}
static void pointer_axis_source(void *data, struct wl_pointer *pointer,
                                uint32_t source) {}
static void pointer_axis_stop(void *data, struct wl_pointer *pointer,
                              uint32_t time, uint32_t axis) {}
static void pointer_axis_discrete(void *data, struct wl_pointer *pointer,
                                  uint32_t axis, int32_t discrete) {}
static void pointer_axis_value120(void *data, struct wl_pointer *pointer,
                                  uint32_t axis, int32_t value120) {}

static const struct wl_pointer_listener pointer_listener = {
    .enter = pointer_enter, .leave = pointer_leave, .motion = pointer_motion,
    .button = pointer_button, .axis = pointer_axis, .frame = pointer_frame,
    .axis_source = pointer_axis_source, .axis_stop = pointer_axis_stop,
    .axis_discrete = pointer_axis_discrete, .axis_value120 = pointer_axis_value120,
};

static void seat_capabilities(void *data, struct wl_seat *seat, uint32_t caps)
{
    struct probe *p = data;
    if ((caps & WL_SEAT_CAPABILITY_POINTER) && !p->pointer) {
        p->pointer = wl_seat_get_pointer(seat);
        wl_pointer_add_listener(p->pointer, &pointer_listener, p);
        request_lock(p);
    }
    if ((caps & WL_SEAT_CAPABILITY_KEYBOARD) && !p->keyboard) {
        p->keyboard = wl_seat_get_keyboard(seat);
        wl_keyboard_add_listener(p->keyboard, &keyboard_listener, p);
    }
}

static void seat_name(void *data, struct wl_seat *seat, const char *name) {}
static const struct wl_seat_listener seat_listener = {
    .capabilities = seat_capabilities, .name = seat_name,
};

static void wm_ping(void *data, struct xdg_wm_base *wm, uint32_t serial)
{
    xdg_wm_base_pong(wm, serial);
}
static const struct xdg_wm_base_listener wm_listener = { .ping = wm_ping };

static void toplevel_configure(void *data, struct xdg_toplevel *toplevel,
                              int32_t width, int32_t height,
                              struct wl_array *states) {}
static void toplevel_close(void *data, struct xdg_toplevel *toplevel)
{
    ((struct probe *)data)->quit = 1;
}
static void toplevel_configure_bounds(void *data, struct xdg_toplevel *toplevel,
                                      int32_t width, int32_t height) {}
static void toplevel_capabilities(void *data, struct xdg_toplevel *toplevel,
                                  struct wl_array *caps) {}
static const struct xdg_toplevel_listener toplevel_listener = {
    .configure = toplevel_configure, .close = toplevel_close,
    .configure_bounds = toplevel_configure_bounds,
    .wm_capabilities = toplevel_capabilities,
};

static struct wl_buffer *make_buffer(struct probe *p, int width, int height)
{
    const int stride = width * 4;
    const int size = stride * height;
    int fd = memfd_create("pointer-lock-probe", MFD_CLOEXEC);
    if (fd < 0 || ftruncate(fd, size) < 0)
        return NULL;
    uint32_t *pixels = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (pixels == MAP_FAILED) {
        close(fd);
        return NULL;
    }
    for (int i = 0; i < width * height; ++i)
        pixels[i] = 0xff203050;
    munmap(pixels, size);
    struct wl_shm_pool *pool = wl_shm_create_pool(p->shm, fd, size);
    struct wl_buffer *buffer = wl_shm_pool_create_buffer(
        pool, 0, width, height, stride, WL_SHM_FORMAT_XRGB8888);
    wl_shm_pool_destroy(pool);
    close(fd);
    return buffer;
}

static void xdg_configure(void *data, struct xdg_surface *surface, uint32_t serial)
{
    struct probe *p = data;
    xdg_surface_ack_configure(surface, serial);
    if (!p->configured) {
        p->configured = 1;
        p->buffer = make_buffer(p, 1280, 720);
        wl_surface_attach(p->surface, p->buffer, 0, 0);
        wl_surface_damage_buffer(p->surface, 0, 0, 1280, 720);
        wl_surface_commit(p->surface);
        event(p, "SURFACE_CONFIGURED");
        request_lock(p);
    }
}
static const struct xdg_surface_listener xdg_surface_listener = {
    .configure = xdg_configure,
};

static void registry_global(void *data, struct wl_registry *registry,
                            uint32_t name, const char *interface, uint32_t version)
{
    struct probe *p = data;
    if (!strcmp(interface, "wl_compositor"))
        p->compositor = wl_registry_bind(registry, name, &wl_compositor_interface,
                                         version < 4 ? version : 4);
    else if (!strcmp(interface, "wl_shm"))
        p->shm = wl_registry_bind(registry, name, &wl_shm_interface, 1);
    else if (!strcmp(interface, "wl_seat")) {
        p->seat = wl_registry_bind(registry, name, &wl_seat_interface,
                                   version < 7 ? version : 7);
        wl_seat_add_listener(p->seat, &seat_listener, p);
    } else if (!strcmp(interface, "xdg_wm_base")) {
        p->wm_base = wl_registry_bind(registry, name, &xdg_wm_base_interface,
                                      version < 6 ? version : 6);
        xdg_wm_base_add_listener(p->wm_base, &wm_listener, p);
    } else if (!strcmp(interface, "zwp_pointer_constraints_v1"))
        p->constraints = wl_registry_bind(registry, name,
            &zwp_pointer_constraints_v1_interface, 1);
    else if (!strcmp(interface, "zwp_relative_pointer_manager_v1"))
        p->relative_manager = wl_registry_bind(registry, name,
            &zwp_relative_pointer_manager_v1_interface, 1);
}

static void registry_remove(void *data, struct wl_registry *registry, uint32_t name) {}
static const struct wl_registry_listener registry_listener = {
    .global = registry_global, .global_remove = registry_remove,
};

int main(void)
{
    const char *path = getenv("PYTINYTASK_RELATIVE_LOG");
    struct probe p = {0};
    p.log = fopen(path ? path : "/tmp/pytinytask-relative-events.log", "w");
    if (!p.log)
        return 2;
    p.display = wl_display_connect(NULL);
    if (!p.display) {
        event(&p, "CONNECT_FAILED");
        return 3;
    }
    struct wl_registry *registry = wl_display_get_registry(p.display);
    wl_registry_add_listener(registry, &registry_listener, &p);
    wl_display_roundtrip(p.display);
    if (!p.compositor || !p.shm || !p.seat || !p.wm_base ||
        !p.constraints || !p.relative_manager) {
        event(&p, "MISSING_REQUIRED_GLOBAL");
        return 4;
    }
    p.surface = wl_compositor_create_surface(p.compositor);
    p.cursor_surface = wl_compositor_create_surface(p.compositor);
    p.cursor_buffer = make_buffer(&p, 16, 16);
    wl_surface_attach(p.cursor_surface, p.cursor_buffer, 0, 0);
    wl_surface_commit(p.cursor_surface);
    p.xdg_surface = xdg_wm_base_get_xdg_surface(p.wm_base, p.surface);
    xdg_surface_add_listener(p.xdg_surface, &xdg_surface_listener, &p);
    p.toplevel = xdg_surface_get_toplevel(p.xdg_surface);
    xdg_toplevel_add_listener(p.toplevel, &toplevel_listener, &p);
    xdg_toplevel_set_title(p.toplevel, "PyTinyTask pointer-lock probe");
    xdg_toplevel_set_app_id(p.toplevel, "pytinytask-pointer-lock-probe");
    if (getenv("PYTINYTASK_PROBE_WINDOWED") == NULL) {
        xdg_toplevel_set_fullscreen(p.toplevel, NULL);
    }
    wl_surface_commit(p.surface);
    wl_display_flush(p.display);
    event(&p, "STARTED");
    uint64_t deadline = monotonic_ns() + 30000000000ull;
    while (!p.quit && monotonic_ns() < deadline) {
        if (wl_display_dispatch(p.display) < 0) {
            event(&p, "WAYLAND_DISPATCH_FAILED");
            break;
        }
    }
    event(&p, "DONE");
    return 0;
}
