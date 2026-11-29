"""Keyboard-layout aware key <-> character mapping through libxkbcommon.

Used so that hotkeys written as characters (``\\``, ``[``, ``'``) resolve to the
right *physical* key on the user's layout (e.g. Brazilian ABNT2), and so that
text typed from the editor ("press a") produces the expected character.
Everything degrades to a US layout table when libxkbcommon is unavailable.
"""

from __future__ import annotations

import configparser
import ctypes
import ctypes.util
import logging
import os
import re
import subprocess
import threading
from typing import Dict, List, Optional, Tuple

from . import keycodes as kc

logger = logging.getLogger(__name__)

XKB_KEY_UP, XKB_KEY_DOWN = 0, 1
EVDEV_OFFSET = 8  # xkb keycode = evdev code + 8


class _RuleNames(ctypes.Structure):
    _fields_ = [("rules", ctypes.c_char_p), ("model", ctypes.c_char_p),
                ("layout", ctypes.c_char_p), ("variant", ctypes.c_char_p),
                ("options", ctypes.c_char_p)]


def detect_layout() -> Tuple[str, str, str, str]:
    """Return (model, layout, variant, options) of the user's keyboard."""
    model, layout, variant, options = "pc105", "", "", ""
    cfg = os.path.expanduser("~/.config/kxkbrc")
    if os.path.exists(cfg):
        parser = configparser.RawConfigParser()
        parser.optionxform = str
        try:
            parser.read(cfg)
            if parser.has_section("Layout") and parser.get("Layout", "Use", fallback="true") != "false":
                layout = parser.get("Layout", "LayoutList", fallback="")
                variant = parser.get("Layout", "VariantList", fallback="")
                model = parser.get("Layout", "Model", fallback=model) or model
                options = parser.get("Layout", "Options", fallback="")
        except configparser.Error:
            pass
    if not layout:
        layout = os.environ.get("XKB_DEFAULT_LAYOUT", "")
        variant = os.environ.get("XKB_DEFAULT_VARIANT", variant)
    if not layout:
        try:
            out = subprocess.run(["localectl", "status"], capture_output=True, text=True, timeout=2).stdout
            m = re.search(r"X11 Layout:\s*(\S+)", out)
            if m:
                layout = m.group(1)
            m = re.search(r"X11 Variant:\s*(\S+)", out)
            if m:
                variant = m.group(1)
        except Exception:
            pass
    return model, layout or "us", variant, options


class KeyboardLayout:
    """Maps evdev key codes to characters for one xkb layout."""

    def __init__(self, model: str = "", layout: str = "", variant: str = "", options: str = ""):
        self.lib = None
        self.ctx = self.keymap = self.state = None
        self._lock = threading.Lock()
        self._to_key: Dict[str, Tuple[int, bool, bool]] = {}
        self.layout_name = layout
        if not layout:
            model, layout, variant, options = detect_layout()
            self.layout_name = layout
        self._load(model, layout, variant, options)

    @property
    def available(self) -> bool:
        return self.keymap is not None

    def _load(self, model, layout, variant, options) -> None:
        path = ctypes.util.find_library("xkbcommon") or "libxkbcommon.so.0"
        try:
            lib = ctypes.CDLL(path)
        except OSError:
            logger.info("libxkbcommon not found; using US layout fallback")
            return
        lib.xkb_context_new.restype = ctypes.c_void_p
        lib.xkb_keymap_new_from_names.restype = ctypes.c_void_p
        lib.xkb_keymap_new_from_names.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RuleNames), ctypes.c_int]
        lib.xkb_state_new.restype = ctypes.c_void_p
        lib.xkb_state_new.argtypes = [ctypes.c_void_p]
        lib.xkb_state_update_key.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int]
        lib.xkb_state_key_get_utf8.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t]
        lib.xkb_keymap_num_levels_for_key.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
        lib.xkb_keymap_key_get_syms_by_level.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.POINTER(ctypes.POINTER(ctypes.c_uint32))]
        lib.xkb_keysym_to_utf8.argtypes = [ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t]
        lib.xkb_keymap_key_get_mods_for_level.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_size_t]
        lib.xkb_keymap_mod_get_index.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.xkb_keymap_mod_get_index.restype = ctypes.c_uint32
        lib.xkb_keymap_num_layouts.argtypes = [ctypes.c_void_p]
        lib.xkb_keymap_num_layouts.restype = ctypes.c_uint32
        lib.xkb_state_update_mask.argtypes = [ctypes.c_void_p] + [ctypes.c_uint32] * 6
        ctx = lib.xkb_context_new(0)
        names = _RuleNames(b"evdev", model.encode(), layout.encode(), variant.encode(), options.encode())
        keymap = lib.xkb_keymap_new_from_names(ctx, ctypes.byref(names), 0)
        if not keymap and (variant or options or layout != "us"):
            logger.warning("xkb layout %s(%s) could not be compiled; trying plain 'us'", layout, variant)
            names = _RuleNames(b"evdev", b"pc105", b"us", b"", b"")
            keymap = lib.xkb_keymap_new_from_names(ctx, ctypes.byref(names), 0)
            self.layout_name = "us"
        if not keymap:
            return
        self.lib, self.ctx, self.keymap = lib, ctx, keymap
        self.state = lib.xkb_state_new(keymap)
        idx = lambda n: lib.xkb_keymap_mod_get_index(keymap, n)
        self._shift_idx = idx(b"Shift")
        self._altgr_idx = idx(b"Mod5")
        self._build_reverse()

    def _sym_char(self, sym: int) -> str:
        buf = ctypes.create_string_buffer(8)
        n = self.lib.xkb_keysym_to_utf8(sym, buf, 8)
        return buf.value.decode(errors="ignore") if n > 0 else ""

    def _build_reverse(self) -> None:
        lib, keymap = self.lib, self.keymap
        invalid = 0xFFFFFFFF
        for code in sorted(kc.CODE_TO_NAME):
            xkey = code + EVDEV_OFFSET
            levels = lib.xkb_keymap_num_levels_for_key(keymap, xkey, 0)
            for level in range(min(levels, 4)):
                syms = ctypes.POINTER(ctypes.c_uint32)()
                n = lib.xkb_keymap_key_get_syms_by_level(keymap, xkey, 0, level, ctypes.byref(syms))
                if n != 1:
                    continue
                ch = self._sym_char(syms[0])
                if not ch or (not ch.isprintable() and ch not in "\t\n "):
                    continue
                masks = (ctypes.c_uint32 * 4)()
                nm = lib.xkb_keymap_key_get_mods_for_level(keymap, xkey, 0, level, masks, 4)
                mask = masks[0] if nm else 0
                shift = bool(self._shift_idx != invalid and mask & (1 << self._shift_idx))
                altgr = bool(self._altgr_idx != invalid and mask & (1 << self._altgr_idx))
                if mask and not (shift or altgr):
                    continue  # needs some other modifier (e.g. Lock) - skip
                cost = int(shift) + int(altgr)
                old = self._to_key.get(ch)
                if old is None or cost < int(old[1]) + int(old[2]):
                    self._to_key[ch] = (code, shift, altgr)

    # ── public API ─────────────────────────────────────────────────────────
    def char_for_code(self, code: int, shift: bool = False, altgr: bool = False) -> Optional[str]:
        """Character produced by a physical key with the given modifiers."""
        if not self.available:
            ch = kc.us_char_for_code(code)
            if ch and shift:
                inv = {v: k for k, v in kc._US_SHIFTED.items()}
                return inv.get(ch, ch.upper())
            return ch
        lib = self.lib
        xkey = code + EVDEV_OFFSET
        invalid = 0xFFFFFFFF
        with self._lock:
            mods = 0
            if shift and self._shift_idx != invalid:
                mods |= 1 << self._shift_idx
            if altgr and self._altgr_idx != invalid:
                mods |= 1 << self._altgr_idx
            lib.xkb_state_update_mask(self.state, mods, 0, 0, 0, 0, 0)
            buf = ctypes.create_string_buffer(16)
            n = lib.xkb_state_key_get_utf8(self.state, xkey, buf, 16)
        if n <= 0:
            return None
        ch = buf.value.decode(errors="ignore")
        return ch if ch and (ch.isprintable() or ch in "\t\n") else None

    def key_for_char(self, ch: str) -> Optional[Tuple[int, bool, bool]]:
        """``(evdev_code, needs_shift, needs_altgr)`` that types ``ch``, if any."""
        if len(ch) != 1:
            return None
        if self.available:
            return self._to_key.get(ch)
        low = ch.lower()
        if low in kc._US_CHARS and ch == low:
            return kc._US_CHARS[low], False, False
        if ch.isalpha() and ch.upper() == ch and low in kc._US_CHARS:
            return kc._US_CHARS[low], True, False
        if ch in kc._US_SHIFTED:
            return kc._US_CHARS[kc._US_SHIFTED[ch]], True, False
        return None

    def codes_for_char(self, ch: str) -> List[int]:
        """All physical keys that produce ``ch`` *unshifted* (for hotkeys)."""
        out: List[int] = []
        info = self.key_for_char(ch)
        if info and not info[1] and not info[2]:
            out.append(info[0])
        if not self.available and ch == "\\":
            out.append(86)
        return out


_layout: Optional[KeyboardLayout] = None
_layout_lock = threading.Lock()


def get_layout(refresh: bool = False) -> KeyboardLayout:
    global _layout
    with _layout_lock:
        if _layout is None or refresh:
            try:
                _layout = KeyboardLayout()
            except Exception:
                logger.debug("xkb init failed", exc_info=True)
                _layout = KeyboardLayout.__new__(KeyboardLayout)
                _layout.lib = _layout.keymap = _layout.state = None
                _layout._to_key = {}
                _layout._lock = threading.Lock()
                _layout.layout_name = "us"
        return _layout
