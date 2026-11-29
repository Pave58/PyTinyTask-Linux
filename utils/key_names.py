"""Shared key naming helpers for recording and editor display."""

import re


VK_TO_PYNPUT_KEY = {
    0x08: 'Key.backspace',
    0x09: 'Key.tab',
    0x0D: 'Key.enter',
    0x10: 'Key.shift',
    0x11: 'Key.ctrl',
    0x12: 'Key.alt',
    0x13: 'Key.pause',
    0x14: 'Key.caps_lock',
    0x1B: 'Key.esc',
    0x20: 'Key.space',
    0x21: 'Key.page_up',
    0x22: 'Key.page_down',
    0x23: 'Key.end',
    0x24: 'Key.home',
    0x25: 'Key.left',
    0x26: 'Key.up',
    0x27: 'Key.right',
    0x28: 'Key.down',
    0x2C: 'Key.print_screen',
    0x2D: 'Key.insert',
    0x2E: 'Key.delete',
    0x5B: 'Key.cmd_l',
    0x5C: 'Key.cmd_r',
    0x90: 'Key.num_lock',
    0x91: 'Key.scroll_lock',
    0xA0: 'Key.shift_l',
    0xA1: 'Key.shift_r',
    0xA2: 'Key.ctrl_l',
    0xA3: 'Key.ctrl_r',
    0xA4: 'Key.alt_l',
    0xA5: 'Key.alt_r',
    0xBA: ';',
    0xBB: '=',
    0xBC: ',',
    0xBD: '-',
    0xBE: '.',
    0xBF: '/',
    0xC0: '`',
    0xDB: '[',
    0xDC: '\\',
    0xDD: ']',
    0xDE: "'",
}

for _vk in range(0x60, 0x6A):
    VK_TO_PYNPUT_KEY[_vk] = f'np{_vk - 0x60}'

VK_TO_PYNPUT_KEY.update({
    0x6A: 'np*',
    0x6B: 'np+',
    0x6C: 'npsep',
    0x6D: 'np-',
    0x6E: 'np.',
    0x6F: 'np/',
})

for _vk in range(0x70, 0x88):
    VK_TO_PYNPUT_KEY[_vk] = f'Key.f{_vk - 0x6F}'


VK_DISPLAY_NAMES = {
    0x08: 'BACKSPACE',
    0x09: 'TAB',
    0x0C: 'CLEAR',
    0x0D: 'ENTER',
    0x10: 'SHIFT',
    0x11: 'CTRL',
    0x12: 'ALT',
    0x13: 'PAUSE',
    0x14: 'CAPSLOCK',
    0x1B: 'ESC',
    0x20: 'SPACE',
    0x21: 'PGUP',
    0x22: 'PGDN',
    0x23: 'END',
    0x24: 'HOME',
    0x25: 'LEFT',
    0x26: 'UP',
    0x27: 'RIGHT',
    0x28: 'DOWN',
    0x29: 'SELECT',
    0x2A: 'PRINT',
    0x2B: 'EXEC',
    0x2C: 'PRTSC',
    0x2D: 'INS',
    0x2E: 'DEL',
    0x2F: 'HELP',
    0x5B: 'LWIN',
    0x5C: 'RWIN',
    0x5D: 'APPS',
    0x90: 'NUMLOCK',
    0x91: 'SCROLLLOCK',
    0xA0: 'LSHIFT',
    0xA1: 'RSHIFT',
    0xA2: 'LCTRL',
    0xA3: 'RCTRL',
    0xA4: 'LALT',
    0xA5: 'RALT',
    0xA6: 'BROWSERBACK',
    0xA7: 'BROWSERFWD',
    0xA8: 'BROWSERREFRESH',
    0xA9: 'BROWSERSTOP',
    0xAA: 'BROWSERSEARCH',
    0xAB: 'BROWSERFAV',
    0xAC: 'BROWSERHOME',
    0xAD: 'VOL-',
    0xAE: 'VOL+',
    0xAF: 'MUTE',
    0xB0: 'MEDIA_NEXT',
    0xB1: 'MEDIA_PREV',
    0xB2: 'MEDIA_STOP',
    0xB3: 'MEDIA_PLAY',
    0xB4: 'MAIL',
    0xB5: 'MEDIA_SELECT',
    0xB6: 'APP1',
    0xB7: 'APP2',
    0xBA: ';',
    0xBB: '=',
    0xBC: ',',
    0xBD: '-',
    0xBE: '.',
    0xBF: '/',
    0xC0: '`',
    0xDB: '[',
    0xDC: '\\',
    0xDD: ']',
    0xDE: "'",
    0xE2: 'OEM102',
    0xE5: 'PROCESS',
    0xF6: 'ATTN',
    0xF7: 'CRSEL',
    0xF8: 'EXSEL',
    0xF9: 'ERASE',
    0xFA: 'PLAY',
    0xFB: 'ZOOM',
    0xFC: 'NONAME',
    0xFD: 'PA1',
    0xFE: 'CLEAR',
}

for _vk in range(0x30, 0x3A):
    VK_DISPLAY_NAMES[_vk] = chr(_vk)

for _vk in range(0x41, 0x5B):
    VK_DISPLAY_NAMES[_vk] = chr(_vk)

for _vk in range(0x60, 0x6A):
    VK_DISPLAY_NAMES[_vk] = f'NP{_vk - 0x60}'

VK_DISPLAY_NAMES.update({
    0x6A: 'NP*',
    0x6B: 'NP+',
    0x6C: 'NPSEP',
    0x6D: 'NP-',
    0x6E: 'NP.',
    0x6F: 'NP/',
})

for _vk in range(0x70, 0x88):
    VK_DISPLAY_NAMES[_vk] = f'F{_vk - 0x6F}'


KEY_STORAGE_DISPLAY = {
    'backspace': 'BACKSPACE',
    'tab': 'TAB',
    'enter': 'ENTER',
    'return': 'ENTER',
    'shift': 'SHIFT',
    'shift_l': 'LSHIFT',
    'shift_r': 'RSHIFT',
    'ctrl': 'CTRL',
    'ctrl_l': 'LCTRL',
    'ctrl_r': 'RCTRL',
    'alt': 'ALT',
    'alt_l': 'LALT',
    'alt_r': 'RALT',
    'cmd': 'WIN',
    'cmd_l': 'LWIN',
    'cmd_r': 'RWIN',
    'pause': 'PAUSE',
    'caps_lock': 'CAPSLOCK',
    'esc': 'ESC',
    'space': 'SPACE',
    'page_up': 'PGUP',
    'page_down': 'PGDN',
    'end': 'END',
    'home': 'HOME',
    'left': 'LEFT',
    'up': 'UP',
    'right': 'RIGHT',
    'down': 'DOWN',
    'print_screen': 'PRTSC',
    'insert': 'INS',
    'delete': 'DEL',
    'num_lock': 'NUMLOCK',
    'scroll_lock': 'SCROLLLOCK',
}

for _num in range(1, 25):
    KEY_STORAGE_DISPLAY[f'f{_num}'] = f'F{_num}'


COMPACT_KEY_DISPLAY = {
    'BACKSPACE': 'BKSP',
    'CAPSLOCK': 'CAPS',
    'SCROLLLOCK': 'SCRL',
    'NUMLOCK': 'NUM',
    'ENTER': 'ENT',
    'SPACE': 'SPC',
    'DELETE': 'DEL',
    'INSERT': 'INS',
    'SHIFT': 'SHF',
    'CTRL': 'CTL',
    'LSHIFT': 'LSH',
    'RSHIFT': 'RSH',
    'ALT': 'ALT',
    'LCTRL': 'LCT',
    'RCTRL': 'RCT',
    'LALT': 'LAL',
    'RALT': 'RAL',
    'PGUP': 'PGU',
    'PGDN': 'PGD',
    'PRTSC': 'PRT',
    'BROWSERBACK': 'BBK',
    'BROWSERFWD': 'BFW',
    'BROWSERREFRESH': 'BRF',
    'BROWSERSTOP': 'BST',
    'BROWSERSEARCH': 'BSR',
    'BROWSERFAV': 'BFV',
    'BROWSERHOME': 'BHM',
    'MEDIA_NEXT': 'NEXT',
    'MEDIA_PREV': 'PREV',
    'MEDIA_STOP': 'STOP',
    'MEDIA_PLAY': 'PLAY',
    'MEDIA_SELECT': 'MSEL',
}


def _coerce_vk(vk) -> int:
    try:
        value = int(vk or 0)
    except (TypeError, ValueError):
        return 0
    return value if 0 <= value <= 0xFF else 0


def extract_vk_from_key_text(key_text) -> int:
    text = str(key_text or '').strip()
    if not text:
        return 0

    patterns = (
        r'^<\s*vk\s*:\s*(\d+)\s*>$',
        r'^VK[_\s-]?(\d+)$',
        r'^<\s*(\d+)\s*>$',
    )
    for pattern in patterns:
        match = re.match(pattern, text, flags=re.IGNORECASE)
        if match:
            return _coerce_vk(match.group(1))
    return 0


def vk_to_key_string(vk) -> str:
    vk_code = _coerce_vk(vk)
    if vk_code in VK_TO_PYNPUT_KEY:
        return VK_TO_PYNPUT_KEY[vk_code]
    if 0x30 <= vk_code <= 0x39:
        return chr(vk_code)
    if 0x41 <= vk_code <= 0x5A:
        return chr(vk_code + 32)
    return f'<vk:{vk_code}>'


def vk_to_display_name(vk) -> str:
    vk_code = _coerce_vk(vk)
    return VK_DISPLAY_NAMES.get(vk_code, f'VK{vk_code}')


def key_to_display_name(key_text, vk=None) -> str:
    text = str(key_text or '').strip()
    vk_code = _coerce_vk(vk) or extract_vk_from_key_text(text)

    if text.startswith('<') or text.upper().startswith('VK'):
        return vk_to_display_name(vk_code) if vk_code else text.upper()

    if text.startswith('Key.'):
        key_name = text.split('.', 1)[1]
        return KEY_STORAGE_DISPLAY.get(key_name, key_name.replace('_', '').upper())

    lowered = text.lower()
    if lowered.startswith('np') and len(lowered) > 2:
        return 'NP' + text[2:].upper()

    if len(text) == 1:
        return text.upper()

    if text:
        return text.replace(' ', '').upper()

    return vk_to_display_name(vk_code) if vk_code else 'UNKNOWN'


def format_key_display(action_data_or_key, vk=None, max_chars=None) -> str:
    if isinstance(action_data_or_key, dict):
        key_text = action_data_or_key.get('key', '')
        vk = action_data_or_key.get('vk', vk)
    else:
        key_text = action_data_or_key

    label = key_to_display_name(key_text, vk)
    if max_chars is None or len(label) <= max_chars:
        return label

    compact = COMPACT_KEY_DISPLAY.get(label)
    if compact and len(compact) <= max_chars:
        return compact
    return label[:max(1, int(max_chars))]
