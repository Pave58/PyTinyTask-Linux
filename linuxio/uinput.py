"""Virtual input device through /dev/uinput (pure Python, no dependencies).

Wayland compositors accept events from uinput devices exactly like from real
hardware, which makes this the most compatible way to replay macros (also in
games).  Absolute pointer positioning uses an ABS_X/ABS_Y axis pair that KWin
maps over the whole virtual desktop.
"""

from __future__ import annotations

import fcntl
import logging
import os
import struct
import threading
import time
from typing import Iterable, List, Optional, Tuple

from . import keycodes as kc

logger = logging.getLogger(__name__)

VIRTUAL_NAME = "PyTinyTask Virtual Input"
ABS_RANGE = 0xFFFF  # absolute axes span 0..0xFFFF


def _IOC(direction: int, typ: str, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (ord(typ) << 8) | nr


_IOC_NONE, _IOC_WRITE, _IOC_READ = 0, 1, 2
UI_DEV_CREATE = _IOC(_IOC_NONE, "U", 1, 0)
UI_DEV_DESTROY = _IOC(_IOC_NONE, "U", 2, 0)
UI_DEV_SETUP = _IOC(_IOC_WRITE, "U", 3, 92)
UI_ABS_SETUP = _IOC(_IOC_WRITE, "U", 4, 28)
UI_SET_EVBIT = _IOC(_IOC_WRITE, "U", 100, 4)
UI_SET_KEYBIT = _IOC(_IOC_WRITE, "U", 101, 4)
UI_SET_RELBIT = _IOC(_IOC_WRITE, "U", 102, 4)
UI_SET_ABSBIT = _IOC(_IOC_WRITE, "U", 103, 4)

_SETUP = struct.Struct("=HHHH80sI")      # input_id + name + ff_effects_max (92 bytes)
_ABS_SETUP = struct.Struct("=HHiiiiii")  # code, pad, absinfo (28 bytes)


class UInputError(RuntimeError):
    """Raised when the virtual input device cannot be created."""


def _open_uinput() -> int:
    last: Optional[Exception] = None
    for path in ("/dev/uinput", "/dev/input/uinput"):
        try:
            return os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except FileNotFoundError as exc:
            last = exc
        except PermissionError as exc:
            raise UInputError(
                f"No permission to open {path}. Run ./install.sh (adds the udev rule and the "
                "'input' group), then log out and back in."
            ) from exc
        except OSError as exc:
            last = exc
    raise UInputError(
        "/dev/uinput not found. Load the module: sudo modprobe uinput "
        "(install.sh makes this permanent)."
    ) from last


class VirtualDevice:
    """One uinput device with a fixed capability set."""

    def __init__(self, name: str, keys: Iterable[int] = (), rel: Iterable[int] = (),
                 absolute: Iterable[int] = ()):
        self.name = name
        self._lock = threading.Lock()
        self.fd = _open_uinput()
        try:
            keys, rel, absolute = list(keys), list(rel), list(absolute)
            if keys:
                fcntl.ioctl(self.fd, UI_SET_EVBIT, kc.EV_KEY)
                for code in keys:
                    fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
            if rel:
                fcntl.ioctl(self.fd, UI_SET_EVBIT, kc.EV_REL)
                for code in rel:
                    fcntl.ioctl(self.fd, UI_SET_RELBIT, code)
            if absolute:
                fcntl.ioctl(self.fd, UI_SET_EVBIT, kc.EV_ABS)
                for code in absolute:
                    fcntl.ioctl(self.fd, UI_SET_ABSBIT, code)
                    fcntl.ioctl(self.fd, UI_ABS_SETUP,
                                _ABS_SETUP.pack(code, 0, 0, 0, ABS_RANGE, 0, 0, 0))
            setup = _SETUP.pack(kc.BUS_VIRTUAL, 0x1209, 0x7777, 1,
                                name.encode()[:79], 0)
            fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
            fcntl.ioctl(self.fd, UI_DEV_CREATE)
        except OSError as exc:
            os.close(self.fd)
            raise UInputError(f"Could not create virtual device '{name}': {exc}") from exc
        # The compositor needs a moment to discover the new device.
        time.sleep(0.25)

    def emit(self, events: List[Tuple[int, int, int]], sync: bool = True) -> None:
        payload = b"".join(kc.EVENT_STRUCT.pack(0, 0, t, c, v) for t, c, v in events)
        if sync:
            payload += kc.EVENT_STRUCT.pack(0, 0, kc.EV_SYN, kc.SYN_REPORT, 0)
        with self._lock:
            if self.fd < 0:
                return
            os.write(self.fd, payload)

    def close(self) -> None:
        with self._lock:
            if self.fd < 0:
                return
            try:
                fcntl.ioctl(self.fd, UI_DEV_DESTROY)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = -1


def _all_keyboard_codes() -> List[int]:
    return sorted(set(kc.CODE_TO_NAME))


class Injector:
    """High level input injection used by the player."""

    def __init__(self, split_devices: Optional[bool] = None):
        if split_devices is None:
            split_devices = os.environ.get("PYTINYTASK_UINPUT_SPLIT", "0") == "1"
        buttons = [kc.BTN_LEFT, kc.BTN_RIGHT, kc.BTN_MIDDLE, kc.BTN_SIDE, kc.BTN_EXTRA]
        rel = [kc.REL_X, kc.REL_Y, kc.REL_WHEEL, kc.REL_HWHEEL,
               kc.REL_WHEEL_HI_RES, kc.REL_HWHEEL_HI_RES]
        self._main = VirtualDevice(
            VIRTUAL_NAME, keys=_all_keyboard_codes() + buttons, rel=rel,
            absolute=[] if split_devices else [kc.ABS_X, kc.ABS_Y],
        )
        self._abs = self._main
        self._split = None
        if split_devices:
            try:
                self._split = VirtualDevice(
                    VIRTUAL_NAME + " Absolute", keys=[kc.BTN_LEFT, kc.BTN_RIGHT, kc.BTN_MIDDLE],
                    absolute=[kc.ABS_X, kc.ABS_Y],
                )
            except Exception:
                self._main.close()
                raise
            self._abs = self._split
        self._last_abs_at = 0.0
        self._state_lock = threading.RLock()
        self._closed = False
        self._down_keys: set = set()
        self._down_buttons: set = set()
        # px-space correction learnt by calibrate(): (m, c) per axis
        self._cal = [(1.0, 0.0), (1.0, 0.0)]

    # ── pointer ────────────────────────────────────────────────────────────
    def move_absolute(self, x: int, y: int, rect: Tuple[int, int, int, int]) -> None:
        left, top, right, bottom = rect
        width, height = max(1, right - left), max(1, bottom - top)
        x = min(max(int(x), left), right - 1)
        y = min(max(int(y), top), bottom - 1)
        # optional px-space correction learnt by calibrate(): measured = m * asked + c
        (mx, cx), (my, cy) = self._cal
        ax = min(max((x - cx) / mx, left), right - 1)
        ay = min(max((y - cy) / my, top), bottom - 1)
        # libinput maps abs -> px as (v - min) * size / (range + 1); aim for pixel centre
        vx = int(round((ax - left + 0.5) * (ABS_RANGE + 1) / width))
        vy = int(round((ay - top + 0.5) * (ABS_RANGE + 1) / height))
        vx = min(max(vx, 0), ABS_RANGE)
        vy = min(max(vy, 0), ABS_RANGE)
        self._abs.emit([(kc.EV_ABS, kc.ABS_X, vx), (kc.EV_ABS, kc.ABS_Y, vy)])
        self._last_abs_at = time.monotonic()

    def calibrate(self, rect: Tuple[int, int, int, int], measure, settle: float = 0.08) -> Optional[dict]:
        """Learn how the compositor maps our absolute axes onto pixels.

        ``measure()`` must return the real ``(x, y)`` cursor position.  Two probe
        points give a per-axis ``measured = m * asked + c``.  Implausible results
        are discarded so a flaky measurement can never make things worse.
        """
        left, top, right, bottom = rect
        pts = [(left + int((right - left) * 0.15), top + int((bottom - top) * 0.15)),
               (left + int((right - left) * 0.85), top + int((bottom - top) * 0.85))]
        self._cal = [(1.0, 0.0), (1.0, 0.0)]
        got = []
        for px, py in pts:
            self.move_absolute(px, py, rect)
            time.sleep(settle)
            pos = measure()
            if pos is None:
                return None
            got.append((px, py, pos[0], pos[1]))
        result = []
        for i in (0, 1):
            a0, m0 = got[0][i], got[0][2 + i]
            a1, m1 = got[1][i], got[1][2 + i]
            if a1 == a0:
                return None
            m = (m1 - m0) / (a1 - a0)
            c = m0 - m * a0
            if not (0.9 < m < 1.1 and abs(c) <= 8):
                logger.warning("Ignoring implausible pointer calibration (m=%.3f c=%.1f)", m, c)
                return None
            result.append((m, c))
        self._cal = result
        info = {"x": result[0], "y": result[1]}
        logger.info("Pointer calibration: %s", info)
        return info

    def move_relative(self, dx: int, dy: int) -> None:
        events = []
        if dx:
            events.append((kc.EV_REL, kc.REL_X, int(dx)))
        if dy:
            events.append((kc.EV_REL, kc.REL_Y, int(dy)))
        if events:
            self._main.emit(events)

    def _settle(self) -> None:
        # keep ordering between the absolute move and a following button event
        wait = 0.002 - (time.monotonic() - self._last_abs_at)
        if wait > 0:
            time.sleep(wait)

    def button(self, name_or_code, pressed: bool) -> None:
        code = name_or_code if isinstance(name_or_code, int) else kc.BUTTON_NAME_TO_CODE.get(
            str(name_or_code).lower())
        if not code:
            logger.warning("Unknown mouse button %r", name_or_code)
            return
        with self._state_lock:
            if self._closed:
                return
            self._settle()
            self._main.emit([(kc.EV_KEY, code, 1 if pressed else 0)])
            (self._down_buttons.add if pressed else self._down_buttons.discard)(code)

    def scroll(self, dx: float = 0, dy: float = 0) -> None:
        events = []
        for axis, hires, value in ((kc.REL_WHEEL, kc.REL_WHEEL_HI_RES, dy),
                                   (kc.REL_HWHEEL, kc.REL_HWHEEL_HI_RES, dx)):
            notches = scroll_to_notches(value)
            if notches:
                events.append((kc.EV_REL, hires, notches * 120))
                events.append((kc.EV_REL, axis, notches))
        if events:
            self._settle()
            self._main.emit(events)

    # ── keyboard ───────────────────────────────────────────────────────────
    def key(self, code: int, pressed: bool) -> None:
        code = int(code)
        with self._state_lock:
            if self._closed:
                return
            self._main.emit([(kc.EV_KEY, code, 1 if pressed else 0)])
            (self._down_keys.add if pressed else self._down_keys.discard)(code)

    def release_all(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            for code in tuple(self._down_keys):
                try:
                    self.key(code, False)
                except OSError:
                    self._down_keys.discard(code)
            for code in tuple(self._down_buttons):
                try:
                    self.button(code, False)
                except OSError:
                    self._down_buttons.discard(code)

    def close(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            self.release_all()
            self._closed = True
            try:
                self._main.close()
            finally:
                if self._split:
                    self._split.close()


def scroll_to_notches(value) -> int:
    """Macro scroll units -> wheel notches.

    Recorded events use notches (+/-1).  The editor creates values in Windows
    WHEEL_DELTA units (+/-120), so anything with |value| >= 120 is divided.
    """
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0
    if abs(v) >= 120:
        v = v / 120.0
    return int(round(v))
