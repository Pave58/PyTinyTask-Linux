"""Facade over the Linux backends used by the rest of PyTinyTask."""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Optional, Set, Tuple

from . import keycodes as kc
from . import compositor, kwin, screen
from .evdev_input import get_hub
from .uinput import Injector, UInputError
from .xkb import get_layout

logger = logging.getLogger(__name__)

_inj_lock = threading.Lock()
_injector: Optional[Injector] = None
_calibrated = False


def get_injector() -> Injector:
    """Create the virtual device on first use (raises :class:`UInputError`)."""
    global _injector
    with _inj_lock:
        if _injector is None:
            _injector = Injector()
        return _injector


def release_all_if_active() -> None:
    """Release every key/button the virtual device still holds (no device is created)."""
    inj = _injector
    if inj is not None:
        inj.release_all()


def shutdown() -> None:
    global _injector
    with _inj_lock:
        if _injector is not None:
            try:
                _injector.close()
            finally:
                _injector = None
    compositor.shutdown()
    get_hub().stop()


# ── cursor ─────────────────────────────────────────────────────────────────
def cursor_position(max_wait: float = 1.5) -> Optional[Tuple[int, int]]:
    """Current logical cursor position (None if it cannot be determined)."""
    tracker = compositor.get_tracker()
    if tracker is not None and tracker.running and tracker.pos is not None:
        return tracker.pos
    bridge = compositor.get_bridge()
    if bridge is not None:
        try:
            return bridge.cursor_once(max_wait)
        except Exception:
            logger.debug("cursor query failed", exc_info=True)
    return None


def cursor_feed_available() -> bool:
    return compositor.get_bridge() is not None


def _calibrate_once() -> None:
    global _calibrated
    if _calibrated or os.environ.get("PYTINYTASK_CALIBRATE") != "1":
        _calibrated = True
        return
    _calibrated = True
    bridge = compositor.get_bridge()
    if bridge is None:
        return
    try:
        get_injector().calibrate(screen.get_virtual_screen_rect(), lambda: bridge.cursor_once(1.0))
    except Exception:
        logger.debug("calibration failed", exc_info=True)


def move_to(x: int, y: int) -> None:
    inj = get_injector()
    if not _calibrated:
        _calibrate_once()
    inj.move_absolute(int(x), int(y), screen.get_virtual_screen_rect())


# ── keyboard helpers ───────────────────────────────────────────────────────
def hotkey_codes(hotkey: str) -> Set[int]:
    """evdev codes matching a stored single-key hotkey string (layout aware)."""
    text = str(hotkey or "")
    if not text:
        return set()
    if len(text) == 1:
        codes = set(get_layout().codes_for_char(text))
        if text == "\\":
            codes.update({43, 86})  # ISO/ABNT keyboards expose the backslash key differently
        if not codes:
            code = kc.key_string_to_evdev(text)
            if code:
                codes.add(code)
        return codes
    code = kc.key_string_to_evdev(text)
    return {code} if code else set()


def hotkey_vks(hotkey: str) -> Set[int]:
    return {kc.EVDEV_TO_VK[c] for c in hotkey_codes(hotkey) if c in kc.EVDEV_TO_VK}


def vk_to_scan(vk: int) -> int:
    code = kc.EXTENDED_VK_TO_EVDEV.get(vk & 0xFF) or kc.VK_TO_EVDEV.get(vk & 0xFF)
    if not code:
        return 0
    return kc.EVDEV_TO_SCAN.get(code, 0) & 0xFF


def pressed_vks() -> Set[int]:
    return {kc.EVDEV_TO_VK[c] for c in get_hub().pressed_keys() if c in kc.EVDEV_TO_VK}


def modifier_state() -> Tuple[bool, bool, bool]:
    """(ctrl, shift, alt) currently held on any keyboard."""
    hub = get_hub()
    return (any(hub.is_down(c) for c in kc.CTRL_CODES),
            any(hub.is_down(c) for c in kc.SHIFT_CODES),
            any(hub.is_down(c) for c in kc.ALT_CODES | kc.ALTGR_CODES))


def input_problem() -> Optional[str]:
    hub = get_hub()
    hub.start()
    time.sleep(0.05)
    return hub.last_error
