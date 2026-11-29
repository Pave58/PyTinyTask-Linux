"""Linux evdev constants and key tables.

The macro file format stores Windows virtual-key codes (``vk``) and set-1 scan
codes (``scan_code``, ``0xE0xx`` for extended keys).  This module translates
between those and Linux evdev key codes so that macros recorded on Windows can
be replayed on Linux and vice-versa.  VK codes are assigned from the *physical*
key position using a US reference layout (exactly what a scan code is).
"""

from __future__ import annotations

import struct
from typing import Dict, Optional, Tuple

# ── event types / misc ──────────────────────────────────────────────────────
EV_SYN, EV_KEY, EV_REL, EV_ABS, EV_MSC = 0, 1, 2, 3, 4
SYN_REPORT = 0
SYN_DROPPED = 3
REL_X, REL_Y, REL_HWHEEL, REL_WHEEL = 0, 1, 6, 8
REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES = 0x0B, 0x0C
ABS_X, ABS_Y = 0, 1
KEY_MAX = 0x2FF
BUS_VIRTUAL = 6
# Windows VK_PRINT_SCREEN. Its macro scan code is 0xE037 (extended) but the
# key is not an extended key, so it is excluded from the extended-VK path.
VK_PRINT_SCREEN = 0x2C

BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112
BTN_SIDE, BTN_EXTRA, BTN_FORWARD, BTN_BACK, BTN_TASK = 0x113, 0x114, 0x115, 0x116, 0x117

# struct input_event {struct timeval time; __u16 type; __u16 code; __s32 value;}
EVENT_STRUCT = struct.Struct("@llHHi")
EVENT_SIZE = EVENT_STRUCT.size

# Mouse buttons: evdev code -> macro button name (x1 = back, x2 = forward)
BUTTON_CODE_TO_NAME: Dict[int, str] = {
    BTN_LEFT: "left", BTN_RIGHT: "right", BTN_MIDDLE: "middle",
    BTN_SIDE: "x1", BTN_BACK: "x1", BTN_EXTRA: "x2", BTN_FORWARD: "x2",
}
BUTTON_NAME_TO_CODE: Dict[str, int] = {
    "left": BTN_LEFT, "right": BTN_RIGHT, "middle": BTN_MIDDLE,
    "x1": BTN_SIDE, "x2": BTN_EXTRA,
}

# ── key table ───────────────────────────────────────────────────────────────
# (evdev_name, evdev_code, vk, scan_low_byte, extended)
_ROWS = [
    ("ESC", 1, 0x1B, 0x01, False),
    ("1", 2, 0x31, 0x02, False), ("2", 3, 0x32, 0x03, False), ("3", 4, 0x33, 0x04, False),
    ("4", 5, 0x34, 0x05, False), ("5", 6, 0x35, 0x06, False), ("6", 7, 0x36, 0x07, False),
    ("7", 8, 0x37, 0x08, False), ("8", 9, 0x38, 0x09, False), ("9", 10, 0x39, 0x0A, False),
    ("0", 11, 0x30, 0x0B, False),
    ("MINUS", 12, 0xBD, 0x0C, False), ("EQUAL", 13, 0xBB, 0x0D, False),
    ("BACKSPACE", 14, 0x08, 0x0E, False), ("TAB", 15, 0x09, 0x0F, False),
    ("Q", 16, 0x51, 0x10, False), ("W", 17, 0x57, 0x11, False), ("E", 18, 0x45, 0x12, False),
    ("R", 19, 0x52, 0x13, False), ("T", 20, 0x54, 0x14, False), ("Y", 21, 0x59, 0x15, False),
    ("U", 22, 0x55, 0x16, False), ("I", 23, 0x49, 0x17, False), ("O", 24, 0x4F, 0x18, False),
    ("P", 25, 0x50, 0x19, False),
    ("LEFTBRACE", 26, 0xDB, 0x1A, False), ("RIGHTBRACE", 27, 0xDD, 0x1B, False),
    ("ENTER", 28, 0x0D, 0x1C, False), ("LEFTCTRL", 29, 0xA2, 0x1D, False),
    ("A", 30, 0x41, 0x1E, False), ("S", 31, 0x53, 0x1F, False), ("D", 32, 0x44, 0x20, False),
    ("F", 33, 0x46, 0x21, False), ("G", 34, 0x47, 0x22, False), ("H", 35, 0x48, 0x23, False),
    ("J", 36, 0x4A, 0x24, False), ("K", 37, 0x4B, 0x25, False), ("L", 38, 0x4C, 0x26, False),
    ("SEMICOLON", 39, 0xBA, 0x27, False), ("APOSTROPHE", 40, 0xDE, 0x28, False),
    ("GRAVE", 41, 0xC0, 0x29, False), ("LEFTSHIFT", 42, 0xA0, 0x2A, False),
    ("BACKSLASH", 43, 0xDC, 0x2B, False),
    ("Z", 44, 0x5A, 0x2C, False), ("X", 45, 0x58, 0x2D, False), ("C", 46, 0x43, 0x2E, False),
    ("V", 47, 0x56, 0x2F, False), ("B", 48, 0x42, 0x30, False), ("N", 49, 0x4E, 0x31, False),
    ("M", 50, 0x4D, 0x32, False),
    ("COMMA", 51, 0xBC, 0x33, False), ("DOT", 52, 0xBE, 0x34, False), ("SLASH", 53, 0xBF, 0x35, False),
    ("RIGHTSHIFT", 54, 0xA1, 0x36, False), ("KPASTERISK", 55, 0x6A, 0x37, False),
    ("LEFTALT", 56, 0xA4, 0x38, False), ("SPACE", 57, 0x20, 0x39, False),
    ("CAPSLOCK", 58, 0x14, 0x3A, False),
    ("F1", 59, 0x70, 0x3B, False), ("F2", 60, 0x71, 0x3C, False), ("F3", 61, 0x72, 0x3D, False),
    ("F4", 62, 0x73, 0x3E, False), ("F5", 63, 0x74, 0x3F, False), ("F6", 64, 0x75, 0x40, False),
    ("F7", 65, 0x76, 0x41, False), ("F8", 66, 0x77, 0x42, False), ("F9", 67, 0x78, 0x43, False),
    ("F10", 68, 0x79, 0x44, False),
    ("NUMLOCK", 69, 0x90, 0x45, False), ("SCROLLLOCK", 70, 0x91, 0x46, False),
    ("KP7", 71, 0x67, 0x47, False), ("KP8", 72, 0x68, 0x48, False), ("KP9", 73, 0x69, 0x49, False),
    ("KPMINUS", 74, 0x6D, 0x4A, False),
    ("KP4", 75, 0x64, 0x4B, False), ("KP5", 76, 0x65, 0x4C, False), ("KP6", 77, 0x66, 0x4D, False),
    ("KPPLUS", 78, 0x6B, 0x4E, False),
    ("KP1", 79, 0x61, 0x4F, False), ("KP2", 80, 0x62, 0x50, False), ("KP3", 81, 0x63, 0x51, False),
    ("KP0", 82, 0x60, 0x52, False), ("KPDOT", 83, 0x6E, 0x53, False),
    ("102ND", 86, 0xE2, 0x56, False),
    ("F11", 87, 0x7A, 0x57, False), ("F12", 88, 0x7B, 0x58, False),
    ("RO", 89, 0xC1, 0x73, False),            # ABNT2 "/ ?" key (VK_ABNT_C1)
    ("KPJPCOMMA", 95, 0xC2, 0x7E, False),     # VK_ABNT_C2
    ("KPENTER", 96, 0x0D, 0x1C, True), ("RIGHTCTRL", 97, 0xA3, 0x1D, True),
    ("KPSLASH", 98, 0x6F, 0x35, True), ("SYSRQ", 99, 0x2C, 0x37, True),
    ("RIGHTALT", 100, 0xA5, 0x38, True),
    ("HOME", 102, 0x24, 0x47, True), ("UP", 103, 0x26, 0x48, True), ("PAGEUP", 104, 0x21, 0x49, True),
    ("LEFT", 105, 0x25, 0x4B, True), ("RIGHT", 106, 0x27, 0x4D, True), ("END", 107, 0x23, 0x4F, True),
    ("DOWN", 108, 0x28, 0x50, True), ("PAGEDOWN", 109, 0x22, 0x51, True),
    ("INSERT", 110, 0x2D, 0x52, True), ("DELETE", 111, 0x2E, 0x53, True),
    ("MUTE", 113, 0xAD, 0x20, True), ("VOLUMEDOWN", 114, 0xAE, 0x2E, True),
    ("VOLUMEUP", 115, 0xAF, 0x30, True),
    ("PAUSE", 119, 0x13, 0x45, False),
    ("KPCOMMA", 121, 0xC2, 0x7E, False),
    ("LEFTMETA", 125, 0x5B, 0x5B, True), ("RIGHTMETA", 126, 0x5C, 0x5C, True),
    ("COMPOSE", 127, 0x5D, 0x5D, True),
    ("NEXTSONG", 163, 0xB0, 0x19, True), ("PLAYPAUSE", 164, 0xB3, 0x22, True),
    ("PREVIOUSSONG", 165, 0xB1, 0x10, True), ("STOPCD", 166, 0xB2, 0x24, True),
]
# Scan code set 1: F13..F23 are 0x64..0x6E, but F24 is 0x76 (0x6F is unused).
_F_KEY_SCAN = {
    13: 0x64, 14: 0x65, 15: 0x66, 16: 0x67, 17: 0x68, 18: 0x69,
    19: 0x6A, 20: 0x6B, 21: 0x6C, 22: 0x6D, 23: 0x6E, 24: 0x76,
}
for _n in range(13, 25):  # F13..F24 -> KEY_F13=183..KEY_F24=194
    _ROWS.append((f"F{_n}", 183 + _n - 13, 0x7C + _n - 13, _F_KEY_SCAN[_n], False))

KEY_NAME_TO_CODE: Dict[str, int] = {row[0]: row[1] for row in _ROWS}
CODE_TO_NAME: Dict[int, str] = {row[1]: row[0] for row in _ROWS}
EVDEV_TO_VK: Dict[int, int] = {row[1]: row[2] for row in _ROWS}
EVDEV_TO_SCAN: Dict[int, int] = {
    row[1]: ((0xE000 | row[3]) if row[4] else row[3]) for row in _ROWS
}

# Preferred reverse mapping VK -> evdev (first non-extended / left variant wins)
VK_TO_EVDEV: Dict[int, int] = {}
for _row in _ROWS:
    VK_TO_EVDEV.setdefault(_row[2], _row[1])
VK_TO_EVDEV.update({
    0x10: 42, 0x11: 29, 0x12: 56,           # generic Shift/Ctrl/Alt -> left variants
    0x0D: 28, 0x5D: 127, 0x5B: 125, 0x5C: 126,
    0x2C: 99,
    0x0C: 76,                                # VK_CLEAR ~ KP5 without numlock
})

# Scan-code -> evdev.  Non extended codes <= 0x58 are identical in both worlds.
_SCAN_TO_EVDEV: Dict[int, int] = {}
for _row in _ROWS:
    if _row[4]:
        _SCAN_TO_EVDEV[0xE000 | _row[3]] = _row[1]
    elif _row[3]:
        _SCAN_TO_EVDEV.setdefault(_row[3], _row[1])
_SCAN_TO_EVDEV[0xE000 | 0x37] = 99
_SCAN_TO_EVDEV[0xE000 | 0x1C] = 96
# Windows keyboards also report these with the E0 prefix
_SCAN_TO_EVDEV[0xE000 | 0x5B] = 125

#: VKs whose Windows scan code is shared with a numpad key unless E0-prefixed
EXTENDED_VK_TO_EVDEV: Dict[int, int] = {
    0x21: 104, 0x22: 109, 0x23: 107, 0x24: 102, 0x25: 105, 0x26: 103, 0x27: 106,
    0x28: 108, 0x2D: 110, 0x2E: 111, 0x2C: 99, 0x5B: 125, 0x5C: 126, 0x5D: 127,
    0xA3: 97, 0xA5: 100, 0x6F: 98,
}

MODIFIER_CODES = {29, 97, 42, 54, 56, 100, 125, 126}
SHIFT_CODES = {42, 54}
CTRL_CODES = {29, 97}
ALT_CODES = {56}
ALTGR_CODES = {100}
META_CODES = {125, 126}


def evdev_to_vk(code: int) -> int:
    return EVDEV_TO_VK.get(int(code), 0)


def evdev_to_scan(code: int) -> int:
    return EVDEV_TO_SCAN.get(int(code), 0)


def is_recordable_key(code: int) -> bool:
    return int(code) in EVDEV_TO_VK


def resolve_evdev_code(vk: int = 0, scan_code: int = 0, key: str = "") -> Optional[int]:
    """Best evdev key code for a stored macro key (scan code > vk > name)."""
    vk = int(vk or 0) & 0xFF
    scan_code = int(scan_code or 0)

    if vk == 0x13:  # Pause shares scan code 0x45 with NumLock
        return 119

    if (scan_code & 0xFF00) in (0xE000, 0xE100):
        code = _SCAN_TO_EVDEV.get(0xE000 | (scan_code & 0xFF))
        if code:
            return code
    if scan_code:
        low = scan_code & 0xFF
        # Arrow/navigation scan codes recorded without the E0 flag: VK decides
        if vk in EXTENDED_VK_TO_EVDEV and low in (
            0x47, 0x48, 0x49, 0x4B, 0x4D, 0x4F, 0x50, 0x51, 0x52, 0x53,
        ):
            return EXTENDED_VK_TO_EVDEV[vk]
        code = _SCAN_TO_EVDEV.get(low)
        if code:
            # scan codes are physical: they win over the layout dependent VK
            return code
    if vk:
        if vk in EXTENDED_VK_TO_EVDEV and vk != VK_PRINT_SCREEN:
            return EXTENDED_VK_TO_EVDEV[vk]
        code = VK_TO_EVDEV.get(vk)
        if code:
            return code
    return key_string_to_evdev(key)


# ── pynput style names ─────────────────────────────────────────────────────
_NAME_ALIASES = {
    "Key.shift": 42, "Key.shift_l": 42, "Key.shift_r": 54,
    "Key.ctrl": 29, "Key.ctrl_l": 29, "Key.ctrl_r": 97,
    "Key.alt": 56, "Key.alt_l": 56, "Key.alt_r": 100, "Key.alt_gr": 100,
    "Key.cmd": 125, "Key.cmd_l": 125, "Key.cmd_r": 126,
    "Key.enter": 28, "Key.esc": 1, "Key.escape": 1, "Key.space": 57, "Key.tab": 15,
    "Key.backspace": 14, "Key.delete": 111, "Key.insert": 110,
    "Key.home": 102, "Key.end": 107, "Key.page_up": 104, "Key.page_down": 109,
    "Key.up": 103, "Key.down": 108, "Key.left": 105, "Key.right": 106,
    "Key.caps_lock": 58, "Key.num_lock": 69, "Key.scroll_lock": 70,
    "Key.pause": 119, "Key.print_screen": 99, "Key.menu": 127,
    "Key.media_play_pause": 164, "Key.media_next": 163, "Key.media_previous": 165,
    "Key.media_volume_up": 115, "Key.media_volume_down": 114, "Key.media_volume_mute": 113,
}
for _n in range(1, 25):
    _NAME_ALIASES[f"Key.f{_n}"] = KEY_NAME_TO_CODE[f"F{_n}"]

_NUMPAD_NAMES = {
    **{f"np{d}": KEY_NAME_TO_CODE[f"KP{d}"] for d in range(10)},
    "np*": 55, "np+": 78, "np-": 74, "np.": 83, "np/": 98, "npsep": 83,
}

#: Unshifted US characters (physical reference layout) -> evdev code
_US_CHARS: Dict[str, int] = {}
for _c in "abcdefghijklmnopqrstuvwxyz":
    _US_CHARS[_c] = KEY_NAME_TO_CODE[_c.upper()]
for _c in "1234567890":
    _US_CHARS[_c] = KEY_NAME_TO_CODE[_c]
_US_CHARS.update({
    "-": 12, "=": 13, "[": 26, "]": 27, ";": 39, "'": 40, "`": 41, "\\": 43,
    ",": 51, ".": 52, "/": 53, " ": 57, "\t": 15, "\n": 28,
})
_US_SHIFTED = {
    "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8",
    "(": "9", ")": "0", "_": "-", "+": "=", "{": "[", "}": "]", ":": ";", '"': "'",
    "~": "`", "|": "\\", "<": ",", ">": ".", "?": "/",
}


def key_string_to_evdev(key: str) -> Optional[int]:
    text = str(key or "")
    if not text:
        return None
    if text in _NAME_ALIASES:
        return _NAME_ALIASES[text]
    if text in _NUMPAD_NAMES:
        return _NUMPAD_NAMES[text]
    low = text.lower()
    if len(text) == 1:
        if low in _US_CHARS:
            return _US_CHARS[low]
        if text in _US_SHIFTED:
            return _US_CHARS[_US_SHIFTED[text]]
    if text.startswith("<") and text.endswith(">"):
        inner = text[1:-1]
        if inner.lower().startswith("vk:"):
            try:
                return VK_TO_EVDEV.get(int(inner[3:]) & 0xFF)
            except ValueError:
                return None
        return key_string_to_evdev("Key." + inner.lower())
    return None


def us_char_for_code(code: int) -> Optional[str]:
    for ch, c in _US_CHARS.items():
        if c == code and ch not in (" ", "\t", "\n"):
            return ch
    return None


def key_name(code: int) -> str:
    return CODE_TO_NAME.get(int(code), f"KEY_{int(code)}")


def describe_key(code: int) -> Tuple[int, int]:
    """Return ``(vk, scan_code)`` as stored in macro files."""
    return evdev_to_vk(code), evdev_to_scan(code)
