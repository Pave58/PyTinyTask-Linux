"""Global keyboard/mouse capture by reading /dev/input/event* (pure Python).

This is the only mechanism that observes input globally on Wayland.  Devices
are opened read-only (no grab), so everything keeps working normally.  Kernel
timestamps are requested on CLOCK_MONOTONIC so they are directly comparable
with ``time.perf_counter_ns()`` used by the recorder.
"""

from __future__ import annotations

import errno
import fcntl
import glob
import logging
import os
import selectors
import threading
import time
from collections import namedtuple
from typing import Callable, Dict, List, Optional, Set

from . import keycodes as kc
from .uinput import VIRTUAL_NAME, _IOC, _IOC_READ, _IOC_WRITE

logger = logging.getLogger(__name__)

HubEvent = namedtuple("HubEvent", "kind code value x y t_ns")
# kind: 'key' (code,value 0/1) | 'button' (code,value 0/1) | 'rel' (x=dx,y=dy) | 'wheel' (x=h notches,y=v notches)

EVIOCGNAME = lambda n: _IOC(_IOC_READ, "E", 0x06, n)
EVIOCGBIT = lambda ev, n: _IOC(_IOC_READ, "E", 0x20 + ev, n)
EVIOCGKEY = lambda n: _IOC(_IOC_READ, "E", 0x18, n)
EVIOCSCLOCKID = _IOC(_IOC_WRITE, "E", 0xA0, 4)
CLOCK_MONOTONIC = 1
EVIOCGRAB = _IOC(_IOC_WRITE, "E", 0x90, 4)


class InputPermissionError(PermissionError):
    pass


def _bits(fd: int, ev_type: int, size: int = 96) -> Set[int]:
    buf = bytearray(size)
    try:
        fcntl.ioctl(fd, EVIOCGBIT(ev_type, size), buf)
    except OSError:
        return set()
    return {i * 8 + b for i, byte in enumerate(buf) for b in range(8) if byte >> b & 1}


def _query_down(fd: int) -> Set[int]:
    buf = bytearray(96)
    fcntl.ioctl(fd, EVIOCGKEY(len(buf)), buf)
    return {i * 8 + b for i, byte in enumerate(buf) for b in range(8) if byte >> b & 1}


class _Device:
    def __init__(self, fd: int, path: str, name: str, keyboard: bool, pointer: bool, hires: bool,
                 hires_axes: Optional[Set[int]] = None):
        self.fd, self.path, self.name = fd, path, name
        self.keyboard, self.pointer, self.hires = keyboard, pointer, hires
        # Scroll axes with high-resolution support: 0 = horizontal, 1 = vertical.
        self.hires_axes = set(hires_axes) if hires_axes is not None else ({0, 1} if hires else set())
        self.sync_dropped = False
        self.dx = self.dy = 0
        self.wheel_acc = [0, 0]  # h, v in 1/120 notches
        self.wheel_lo = [0, 0]
        self.buf = b""
        self.mono = True
        self.down: Set[int] = set()
        self.buttons: Set[int] = set()
        self.grabbed: bool = False


class InputHub:
    """Reads all physical input devices and fans events out to subscribers."""

    SCAN_INTERVAL = 2.0

    def __init__(self, device_glob: str = "/dev/input/event*"):
        self._glob = device_glob
        self._devices: Dict[int, _Device] = {}
        self._paths: Set[str] = set()
        self._subs: Dict[int, Callable[[HubEvent], None]] = {}
        self._next_token = 1
        self._lock = threading.RLock()
        # Serializes state changes + event delivery with subscription snapshots.
        # Without this, a subscriber could see an updated key state in its
        # snapshot and then receive the same key-down as a delayed callback.
        self._event_lock = threading.RLock()
        self._down: Set[int] = set()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._sel: Optional[selectors.BaseSelector] = None
        self._wake_r = self._wake_w = -1
        self.permission_denied = False
        self.last_error: Optional[str] = None
        self._pointer_grab_active = False

    # ── subscription ───────────────────────────────────────────────────────
    def subscribe(self, callback: Callable[[HubEvent], None]) -> int:
        with self._event_lock:
            with self._lock:
                token = self._next_token
                self._next_token += 1
                self._subs[token] = callback
            try:
                self.start()
            except BaseException:
                self.unsubscribe(token)
                raise
            return token

    def subscribe_with_snapshot(
        self,
        callback: Callable[[HubEvent], None],
        on_snapshot: Callable[[Set[int]], None],
    ) -> int:
        """Subscribe and synchronously deliver the held-key snapshot.

        The snapshot callback runs while input dispatch is paused, so every
        subsequent event is delivered after the initial state has been
        recorded. Keep it short and do not wait for other threads in it.
        """
        with self._event_lock:
            # Start and scan first: devices already holding keys are merged
            # into _down here, and dispatch remains blocked until we subscribe.
            self.start()
            with self._lock:
                token = self._next_token
                self._next_token += 1
                self._subs[token] = callback
                pressed = set(self._down)
            try:
                on_snapshot(pressed)
            except BaseException:
                # The caller never receives the token, so remove the
                # subscription here instead of leaking it.
                with self._lock:
                    self._subs.pop(token, None)
                raise
            return token

    def unsubscribe(self, token: int) -> None:
        # Wait for any callback already in flight before the caller tears its
        # listener state down (Recorder.stop relies on this quiescence).
        with self._event_lock:
            with self._lock:
                self._subs.pop(token, None)

    def pressed_keys(self) -> Set[int]:
        with self._lock:
            return set(self._down)

    def is_down(self, code: int) -> bool:
        with self._lock:
            return code in self._down

    def grab_pointer_devices(self) -> int:
        """Route physical pointer events only to this hub until released.

        Playback uses a separate virtual device, so the macro continues to
        reach applications while physical mouse motion cannot perturb it.
        """
        with self._event_lock:
            with self._lock:
                devices = [dev for dev in self._devices.values() if dev.pointer]
                if not devices:
                    raise RuntimeError("No physical pointer devices are available to suppress")
                grabbed = []
                try:
                    for dev in devices:
                        if getattr(dev, "grabbed", False):
                            continue
                        fcntl.ioctl(dev.fd, EVIOCGRAB, 1)
                        dev.grabbed = True
                        grabbed.append(dev)
                except OSError:
                    for dev in grabbed:
                        try:
                            fcntl.ioctl(dev.fd, EVIOCGRAB, 0)
                        except OSError:
                            pass
                        dev.grabbed = False
                    raise
                self._pointer_grab_active = True
                return len(devices)

    def release_pointer_devices(self) -> None:
        """Return physical pointer events to the desktop compositor."""
        with self._event_lock:
            with self._lock:
                for dev in self._devices.values():
                    if not getattr(dev, "grabbed", False):
                        continue
                    try:
                        fcntl.ioctl(dev.fd, EVIOCGRAB, 0)
                    except OSError as exc:
                        if exc.errno not in (errno.EBADF, errno.ENODEV):
                            logger.warning("Could not release pointer device %s: %s", dev.name, exc)
                    dev.grabbed = False
                self._pointer_grab_active = False

    @property
    def device_names(self) -> List[str]:
        with self._lock:
            return [d.name for d in self._devices.values()]

    # ── lifecycle ──────────────────────────────────────────────────────────
    def start(self) -> None:
        with self._event_lock:
            with self._lock:
                if self._thread and self._thread.is_alive():
                    return
                self._stop.clear()
                self._sel = selectors.DefaultSelector()
                try:
                    self._wake_r, self._wake_w = os.pipe()
                except OSError:
                    self._sel.close()
                    self._sel = None
                    raise
                os.set_blocking(self._wake_r, False)
                self._sel.register(self._wake_r, selectors.EVENT_READ, None)
                # FDs added before start() (tests) are already in _devices;
                # register them now that a selector exists.
                for dev in list(self._devices.values()):
                    try:
                        self._sel.register(dev.fd, selectors.EVENT_READ, dev)
                    except (KeyError, ValueError):
                        pass
            self._scan()
            with self._lock:
                self._thread = threading.Thread(target=self._run, name="EvdevHub", daemon=True)
                self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._wake_w >= 0:
            try:
                os.write(self._wake_w, b"x")
            except OSError:
                pass
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        with self._event_lock:
            self._stop_cleanup()

    def _stop_cleanup(self) -> None:
        with self._lock:
            for dev in list(self._devices.values()):
                self._close_device(dev, emit_releases=False)
            for fd in (self._wake_r, self._wake_w):
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            self._wake_r = self._wake_w = -1
            if self._sel:
                self._sel.close()
                self._sel = None
            self._thread = None
            self._down.clear()
            self._pointer_grab_active = False

    # ── devices ────────────────────────────────────────────────────────────
    def add_fd(self, fd: int, name: str = "test", keyboard: bool = True, pointer: bool = True,
               hires: bool = False) -> None:
        """Attach an arbitrary fd carrying ``struct input_event`` records (tests)."""
        dev = _Device(fd, f"fd:{fd}", name, keyboard, pointer, hires)
        dev.mono = False
        with self._event_lock:
            with self._lock:
                self._register(dev)

    def _register(self, dev: _Device) -> None:
        os.set_blocking(dev.fd, False)
        if self._pointer_grab_active and dev.pointer:
            try:
                fcntl.ioctl(dev.fd, EVIOCGRAB, 1)
                dev.grabbed = True
            except OSError:
                logger.warning("Could not suppress newly attached pointer device %s", dev.name, exc_info=True)
        self._devices[dev.fd] = dev
        self._paths.add(dev.path)
        self._down.update(dev.down)
        if self._sel:
            self._sel.register(dev.fd, selectors.EVENT_READ, dev)
            try:
                self._sel.modify(self._wake_r, selectors.EVENT_READ, None)
            except Exception:
                pass
            if self._wake_w >= 0 and self._thread:
                try:
                    os.write(self._wake_w, b"x")
                except OSError:
                    pass

    def _close_device(self, dev: _Device, *, emit_releases: bool = True) -> None:
        with self._event_lock:
            self._close_device_serialized(dev, emit_releases=emit_releases)

    def _close_device_serialized(self, dev: _Device, *, emit_releases: bool = True) -> None:
        releases = []
        with self._lock:
            if self._devices.pop(dev.fd, None) is None:
                return
            self._paths.discard(dev.path)
            if self._sel:
                try:
                    self._sel.unregister(dev.fd)
                except Exception:
                    pass
            for code in dev.down:
                if not any(code in other.down for other in self._devices.values()):
                    self._down.discard(code)
                    if emit_releases:
                        releases.append(HubEvent("key", code, 0, 0, 0, time.perf_counter_ns()))
            dev.down.clear()
            for code in dev.buttons:
                if not any(code in other.buttons for other in self._devices.values()) and emit_releases:
                    releases.append(HubEvent("button", code, 0, 0, 0, time.perf_counter_ns()))
            dev.buttons.clear()
            if getattr(dev, "grabbed", False):
                try:
                    fcntl.ioctl(dev.fd, EVIOCGRAB, 0)
                except OSError:
                    pass
                dev.grabbed = False
            try:
                os.close(dev.fd)
            except OSError:
                pass
        for event in releases:
            self._emit(event)

    def _open(self, path: str) -> Optional[_Device]:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except PermissionError:
            self.permission_denied = True
            return None
        except OSError:
            return None
        try:
            nbuf = bytearray(256)
            try:
                n = fcntl.ioctl(fd, EVIOCGNAME(256), nbuf)
                name = bytes(nbuf[:max(0, n - 1)]).decode(errors="replace")
            except OSError:
                name = path
            if name.startswith(VIRTUAL_NAME):
                os.close(fd)
                return None
            types = _bits(fd, 0, 8)
            keys = _bits(fd, kc.EV_KEY, 96) if kc.EV_KEY in types else set()
            rel = _bits(fd, kc.EV_REL, 8) if kc.EV_REL in types else set()
            is_keyboard = bool(keys & {30, 28, 57}) or bool(keys & {113, 114, 115, 163, 164, 165})
            is_pointer = bool(keys & {kc.BTN_LEFT, kc.BTN_RIGHT}) or kc.REL_X in rel
            if not (is_keyboard or is_pointer):
                os.close(fd)
                return None
            hires_axes = set()
            if kc.REL_HWHEEL_HI_RES in rel:
                hires_axes.add(0)
            if kc.REL_WHEEL_HI_RES in rel:
                hires_axes.add(1)
            dev = _Device(fd, path, name, is_keyboard, is_pointer,
                          kc.REL_WHEEL_HI_RES in rel, hires_axes)
            try:
                fcntl.ioctl(fd, EVIOCSCLOCKID, CLOCK_MONOTONIC.to_bytes(4, "little"))
            except OSError:
                dev.mono = False
            try:  # key state at attach time
                down = _query_down(fd)
                if dev.keyboard:
                    dev.down = down.intersection(kc.EVDEV_TO_VK)
                if dev.pointer:
                    dev.buttons = down.intersection(kc.BUTTON_CODE_TO_NAME)
            except OSError:
                pass
            return dev
        except Exception:
            os.close(fd)
            raise

    def _scan(self) -> None:
        with self._lock:
            self.permission_denied = False
            self.last_error = None
        for path in sorted(glob.glob(self._glob)):
            with self._lock:
                if path in self._paths:
                    continue
            dev = self._open(path)
            if dev is None:
                continue
            with self._event_lock:
                with self._lock:
                    self._register(dev)
            logger.info("Input device attached: %s (%s)", dev.name, path)
        if not self._devices and self.permission_denied:
            self.last_error = (
                "No permission to read /dev/input/event*. Add your user to the 'input' group "
                "(run ./install.sh) and log out/in."
            )

    # ── main loop ──────────────────────────────────────────────────────────
    def _run(self) -> None:
        next_scan = time.monotonic() + self.SCAN_INTERVAL
        while not self._stop.is_set():
            sel = self._sel
            if sel is None:
                break
            try:
                ready = sel.select(timeout=max(0.05, next_scan - time.monotonic()))
            except (OSError, ValueError):
                break
            for key, _ in ready:
                if key.data is None:
                    try:
                        os.read(self._wake_r, 64)
                    except OSError:
                        pass
                    continue
                self._read_device(key.data)
            if time.monotonic() >= next_scan:
                try:
                    self._scan()
                except Exception:
                    logger.debug("device scan failed", exc_info=True)
                next_scan = time.monotonic() + self.SCAN_INTERVAL

    def _read_device(self, dev: _Device) -> None:
        try:
            data = os.read(dev.fd, kc.EVENT_SIZE * 128)
        except BlockingIOError:
            return
        except OSError as exc:
            if exc.errno in (errno.ENODEV, errno.EBADF, errno.EIO):
                logger.info("Input device removed: %s", dev.name)
            self._close_device(dev)
            return
        if not data:
            self._close_device(dev)
            return
        data = dev.buf + data
        usable = len(data) - len(data) % kc.EVENT_SIZE
        dev.buf = data[usable:]
        now_ns = time.perf_counter_ns()
        for off in range(0, usable, kc.EVENT_SIZE):
            sec, usec, etype, code, value = kc.EVENT_STRUCT.unpack_from(data, off)
            t_ns = sec * 1_000_000_000 + usec * 1000 if dev.mono else now_ns
            self._handle(dev, etype, code, value, t_ns)

    def _emit(self, ev: HubEvent) -> None:
        with self._lock:
            subs = list(self._subs.values())
        for cb in subs:
            try:
                cb(ev)
            except Exception:
                logger.debug("hub subscriber failed", exc_info=True)

    def _handle(self, dev: _Device, etype: int, code: int, value: int, t_ns: int) -> None:
        with self._event_lock:
            self._handle_serialized(dev, etype, code, value, t_ns)

    def _resync_device(self, dev: _Device, t_ns: int) -> None:
        try:
            down = _query_down(dev.fd)
        except OSError:
            logger.debug("could not resync input state for %s", dev.path, exc_info=True)
            return
        with self._lock:
            old_keys = self._down
            old_buttons = set().union(*(other.buttons for other in self._devices.values()))
            dev.down = down.intersection(kc.EVDEV_TO_VK) if dev.keyboard else set()
            dev.buttons = down.intersection(kc.BUTTON_CODE_TO_NAME) if dev.pointer else set()
            self._down = set().union(*(other.down for other in self._devices.values()))
            buttons = set().union(*(other.buttons for other in self._devices.values()))
            changes = [
                HubEvent(kind, code, int(code in current), 0, 0, t_ns)
                for kind, previous, current in (
                    ("key", old_keys, self._down), ("button", old_buttons, buttons))
                for code in sorted(previous ^ current)
            ]
        # Clear released modifiers in subscribers before reporting new presses.
        changes.sort(key=lambda event: event.value)
        for event in changes:
            self._emit(event)

    def _handle_serialized(self, dev: _Device, etype: int, code: int, value: int, t_ns: int) -> None:
        if etype == kc.EV_SYN and code == kc.SYN_DROPPED:
            dev.sync_dropped = True
            dev.dx = dev.dy = 0
            dev.wheel_acc = [0, 0]
            dev.wheel_lo = [0, 0]
            return
        if dev.sync_dropped:
            if etype == kc.EV_SYN and code == kc.SYN_REPORT:
                dev.sync_dropped = False
                self._resync_device(dev, t_ns)
            return
        if etype == kc.EV_KEY:
            if value == 2:
                return
            if code in kc.BUTTON_CODE_TO_NAME and dev.pointer:
                with self._lock:
                    was_down = any(code in other.buttons for other in self._devices.values())
                    if value:
                        dev.buttons.add(code)
                    else:
                        dev.buttons.discard(code)
                    is_down = any(code in other.buttons for other in self._devices.values())
                if was_down != is_down:
                    self._emit(HubEvent("button", code, 1 if is_down else 0, 0, 0, t_ns))
            elif code in kc.EVDEV_TO_VK and dev.keyboard:
                with self._lock:
                    was_down = code in self._down
                    if value:
                        dev.down.add(code)
                        self._down.add(code)
                    else:
                        dev.down.discard(code)
                        still_down = any(code in other.down for other in self._devices.values())
                        if not still_down:
                            self._down.discard(code)
                    is_down = code in self._down
                if was_down != is_down:
                    self._emit(HubEvent("key", code, 1 if is_down else 0, 0, 0, t_ns))
        elif etype == kc.EV_REL:
            if code == kc.REL_X:
                dev.dx += value
            elif code == kc.REL_Y:
                dev.dy += value
            elif code in (kc.REL_WHEEL_HI_RES, kc.REL_HWHEEL_HI_RES):
                dev.wheel_acc[0 if code == kc.REL_HWHEEL_HI_RES else 1] += value
            elif code in (kc.REL_WHEEL, kc.REL_HWHEEL):
                dev.wheel_lo[0 if code == kc.REL_HWHEEL else 1] += value
        elif etype == kc.EV_SYN and code == kc.SYN_REPORT:
            if dev.dx or dev.dy:
                ev = HubEvent("rel", 0, 0, dev.dx, dev.dy, t_ns)
                dev.dx = dev.dy = 0
                self._emit(ev)
            hx = hy = 0
            for i in (0, 1):
                if i in dev.hires_axes:
                    acc = dev.wheel_acc[i]
                    n = int(acc / 120)
                    dev.wheel_acc[i] = acc % 120 if acc >= 0 else -((-acc) % 120)
                else:
                    n, dev.wheel_lo[i] = dev.wheel_lo[i], 0
                    dev.wheel_acc[i] = 0
                if i == 0:
                    hx = n
                else:
                    hy = n
            dev.wheel_lo = [0, 0]
            if hx or hy:
                self._emit(HubEvent("wheel", 0, 0, hx, hy, t_ns))


_hub: Optional[InputHub] = None
_hub_lock = threading.Lock()


def get_hub() -> InputHub:
    global _hub
    with _hub_lock:
        if _hub is None:
            _hub = InputHub()
        return _hub
