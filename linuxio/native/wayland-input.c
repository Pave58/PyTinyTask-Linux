#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/input-event-codes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon.h>

#include "virtual-keyboard-unstable-v1-client-protocol.h"
#include "wlr-virtual-pointer-unstable-v1-client-protocol.h"

struct app {
    struct wl_display *display;
    struct wl_registry *registry;
    struct wl_seat *seat;
    struct wl_output *output;
    uint32_t pointer_manager_version;
    struct zwlr_virtual_pointer_manager_v1 *pointer_manager;
    struct zwlr_virtual_pointer_v1 *pointer;
    struct zwp_virtual_keyboard_manager_v1 *keyboard_manager;
    struct zwp_virtual_keyboard_v1 *keyboard;
    uint32_t width;
    uint32_t height;
};

static uint32_t event_time(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint32_t)(now.tv_sec * 1000u + now.tv_nsec / 1000000u);
}

static void on_global(void *data, struct wl_registry *registry, uint32_t name,
                      const char *interface, uint32_t version) {
    struct app *app = data;
    if (strcmp(interface, wl_seat_interface.name) == 0 && !app->seat) {
        app->seat = wl_registry_bind(registry, name, &wl_seat_interface,
                                     version < 1 ? version : 1);
    } else if (strcmp(interface, wl_output_interface.name) == 0 && !app->output) {
        app->output = wl_registry_bind(registry, name, &wl_output_interface,
                                       version < 1 ? version : 1);
    } else if (strcmp(interface, zwlr_virtual_pointer_manager_v1_interface.name) == 0 &&
               !app->pointer_manager) {
        uint32_t bind_version = version < 2 ? version : 2;
        app->pointer_manager_version = bind_version;
        app->pointer_manager = wl_registry_bind(
            registry, name, &zwlr_virtual_pointer_manager_v1_interface, bind_version);
    } else if (strcmp(interface, zwp_virtual_keyboard_manager_v1_interface.name) == 0 &&
               !app->keyboard_manager) {
        app->keyboard_manager = wl_registry_bind(
            registry, name, &zwp_virtual_keyboard_manager_v1_interface, 1);
    }
}

static void on_global_remove(void *data, struct wl_registry *registry, uint32_t name) {
    (void)data;
    (void)registry;
    (void)name;
}

static const struct wl_registry_listener registry_listener = {
    .global = on_global,
    .global_remove = on_global_remove,
};

static int install_keymap(struct app *app) {
    struct xkb_context *context = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    if (!context) return -1;
    struct xkb_keymap *keymap = xkb_keymap_new_from_names(context, NULL,
                                                          XKB_KEYMAP_COMPILE_NO_FLAGS);
    if (!keymap) {
        xkb_context_unref(context);
        return -1;
    }
    char *text = xkb_keymap_get_as_string(keymap, XKB_KEYMAP_FORMAT_TEXT_V1);
    xkb_keymap_unref(keymap);
    xkb_context_unref(context);
    if (!text) return -1;

    size_t size = strlen(text) + 1;
    int fd = memfd_create("pytinytask-keymap", MFD_CLOEXEC);
    if (fd < 0) {
        free(text);
        return -1;
    }
    size_t written = 0;
    while (written < size) {
        ssize_t count = write(fd, text + written, size - written);
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) {
            close(fd);
            free(text);
            return -1;
        }
        written += (size_t)count;
    }
    free(text);
    zwp_virtual_keyboard_v1_keymap(app->keyboard, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1,
                                   fd, (uint32_t)size);
    close(fd);
    return wl_display_roundtrip(app->display) < 0 ? -1 : 0;
}

static int connect_wayland(struct app *app) {
    app->display = wl_display_connect(NULL);
    if (!app->display) return -1;
    app->registry = wl_display_get_registry(app->display);
    if (!app->registry) return -1;
    if (wl_registry_add_listener(app->registry, &registry_listener, app) < 0 ||
        wl_display_roundtrip(app->display) < 0) return -1;
    if (!app->seat || !app->pointer_manager || !app->keyboard_manager) return -1;

    if (app->output && app->pointer_manager_version >= 2) {
        /* Absolute pointer events need to be associated with the private
         * output, otherwise wlroots can accept them without focusing a client. */
        app->pointer = zwlr_virtual_pointer_manager_v1_create_virtual_pointer_with_output(
            app->pointer_manager, app->seat, app->output);
    } else {
        app->pointer = zwlr_virtual_pointer_manager_v1_create_virtual_pointer(
            app->pointer_manager, app->seat);
    }
    app->keyboard = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(
        app->keyboard_manager, app->seat);
    if (!app->pointer || !app->keyboard || install_keymap(app) < 0) return -1;
    return wl_display_roundtrip(app->display) < 0 ? -1 : 0;
}

static int send_pointer_frame(struct app *app) {
    zwlr_virtual_pointer_v1_frame(app->pointer);
    return wl_display_flush(app->display) < 0 ? -1 : 0;
}

static int command(struct app *app, char *line) {
    char kind;
    int a, b;
    if (sscanf(line, " %c", &kind) != 1) return 0;
    uint32_t time = event_time();
    switch (kind) {
    case 'M':
        if (sscanf(line, " M %d %d", &a, &b) != 2) return -1;
        if (a < 0) a = 0;
        if ((uint32_t)a > app->width) a = (int)app->width;
        if (b < 0) b = 0;
        if ((uint32_t)b > app->height) b = (int)app->height;
        zwlr_virtual_pointer_v1_motion_absolute(app->pointer, time, (uint32_t)a,
                                                 (uint32_t)b, app->width, app->height);
        return send_pointer_frame(app);
    case 'R':
        {
            double dx, dy;
            if (sscanf(line, " R %lf %lf", &dx, &dy) != 2) return -1;
            zwlr_virtual_pointer_v1_motion(app->pointer, time, wl_fixed_from_double(dx),
                                           wl_fixed_from_double(dy));
        }
        return send_pointer_frame(app);
    case 'B':
        if (sscanf(line, " B %d %d", &a, &b) != 2 || (b != 0 && b != 1)) return -1;
        zwlr_virtual_pointer_v1_button(app->pointer, time, (uint32_t)a,
            b ? WL_POINTER_BUTTON_STATE_PRESSED : WL_POINTER_BUTTON_STATE_RELEASED);
        return send_pointer_frame(app);
    case 'K':
        if (sscanf(line, " K %d %d", &a, &b) != 2 || a < 0 || (b != 0 && b != 1)) return -1;
        zwp_virtual_keyboard_v1_key(app->keyboard, time, (uint32_t)a, (uint32_t)b);
        return wl_display_flush(app->display) < 0 ? -1 : 0;
    case 'S':
        if (sscanf(line, " S %d %d", &a, &b) != 2) return -1;
        zwlr_virtual_pointer_v1_axis_source(app->pointer, WL_POINTER_AXIS_SOURCE_WHEEL);
        if (a) zwlr_virtual_pointer_v1_axis(app->pointer, time,
                    WL_POINTER_AXIS_HORIZONTAL_SCROLL, wl_fixed_from_int(-a * 15));
        if (b) zwlr_virtual_pointer_v1_axis(app->pointer, time,
                    WL_POINTER_AXIS_VERTICAL_SCROLL, wl_fixed_from_int(-b * 15));
        if (a) zwlr_virtual_pointer_v1_axis_discrete(app->pointer, time,
                    WL_POINTER_AXIS_HORIZONTAL_SCROLL, wl_fixed_from_int(-a * 15), -a);
        if (b) zwlr_virtual_pointer_v1_axis_discrete(app->pointer, time,
                    WL_POINTER_AXIS_VERTICAL_SCROLL, wl_fixed_from_int(-b * 15), -b);
        return send_pointer_frame(app);
    case 'Q':
        return 1;
    default:
        return -1;
    }
}

static void cleanup(struct app *app) {
    if (app->keyboard) zwp_virtual_keyboard_v1_destroy(app->keyboard);
    if (app->pointer) zwlr_virtual_pointer_v1_destroy(app->pointer);
    if (app->keyboard_manager) zwp_virtual_keyboard_manager_v1_destroy(app->keyboard_manager);
    if (app->pointer_manager) zwlr_virtual_pointer_manager_v1_destroy(app->pointer_manager);
    if (app->output) wl_output_destroy(app->output);
    if (app->seat) wl_seat_destroy(app->seat);
    if (app->registry) wl_registry_destroy(app->registry);
    if (app->display) {
        wl_display_flush(app->display);
        wl_display_disconnect(app->display);
    }
}

int main(int argc, char **argv) {
    struct app app = {.width = 1280, .height = 720};
    if (argc == 3) {
        char *end_x = NULL, *end_y = NULL;
        unsigned long width = strtoul(argv[1], &end_x, 10);
        unsigned long height = strtoul(argv[2], &end_y, 10);
        if (!end_x || *end_x || !end_y || *end_y || width == 0 || height == 0 ||
            width > UINT32_MAX || height > UINT32_MAX) return 2;
        app.width = (uint32_t)width;
        app.height = (uint32_t)height;
    } else if (argc != 1) {
        return 2;
    }

    if (connect_wayland(&app) < 0) {
        fprintf(stderr, "Could not initialize virtual Wayland input protocols\n");
        cleanup(&app);
        return 1;
    }
    puts("READY");
    fflush(stdout);

    char *line = NULL;
    size_t capacity = 0;
    int rc = 0;
    while (getline(&line, &capacity, stdin) >= 0) {
        int result = command(&app, line);
        if (result == 1) break;
        if (result < 0 || wl_display_get_error(app.display) != 0) {
            fprintf(stderr, "Wayland input command failed\n");
            rc = 1;
            break;
        }
    }
    free(line);
    cleanup(&app);
    return rc;
}
