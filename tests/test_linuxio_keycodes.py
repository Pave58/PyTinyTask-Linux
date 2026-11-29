import os
import re
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from linuxio import keycodes as kc
from linuxio import uinput as ui

HEADER = '/usr/include/linux/input-event-codes.h'


class KeycodeTests(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(HEADER), 'kernel headers not installed')
    def test_constants_match_kernel_header(self):
        with open(HEADER) as fh:
            text = fh.read()
        values = {}
        for name, val in re.findall(r'#define\s+((?:KEY|BTN|REL|ABS|EV|SYN)_\w+)\s+(0x[0-9a-fA-F]+|\d+)', text):
            values[name] = int(val, 0)
        for row in kc._ROWS:
            kernel_name = 'KEY_' + row[0]
            self.assertEqual(values.get(kernel_name), row[1], kernel_name)
        for name, mine in {
            'EV_KEY': kc.EV_KEY, 'EV_REL': kc.EV_REL, 'EV_ABS': kc.EV_ABS, 'SYN_REPORT': kc.SYN_REPORT,
            'REL_X': kc.REL_X, 'REL_Y': kc.REL_Y, 'REL_WHEEL': kc.REL_WHEEL, 'REL_HWHEEL': kc.REL_HWHEEL,
            'REL_WHEEL_HI_RES': kc.REL_WHEEL_HI_RES, 'REL_HWHEEL_HI_RES': kc.REL_HWHEEL_HI_RES,
            'BTN_LEFT': kc.BTN_LEFT, 'BTN_RIGHT': kc.BTN_RIGHT, 'BTN_MIDDLE': kc.BTN_MIDDLE,
            'BTN_SIDE': kc.BTN_SIDE, 'BTN_EXTRA': kc.BTN_EXTRA,
        }.items():
            self.assertEqual(values[name], mine, name)

    def test_uinput_ioctl_numbers(self):
        # values produced by compiling against <linux/uinput.h>
        self.assertEqual(ui.UI_DEV_CREATE, 0x5501)
        self.assertEqual(ui.UI_DEV_DESTROY, 0x5502)
        self.assertEqual(ui.UI_DEV_SETUP, 1079792899)
        self.assertEqual(ui.UI_ABS_SETUP, 1075598596)
        self.assertEqual(ui.UI_SET_EVBIT, 1074025828)
        self.assertEqual(ui.UI_SET_KEYBIT, 1074025829)
        self.assertEqual(ui.UI_SET_RELBIT, 1074025830)
        self.assertEqual(ui.UI_SET_ABSBIT, 1074025831)

    def test_no_duplicate_evdev_codes(self):
        codes = [row[1] for row in kc._ROWS]
        self.assertEqual(len(codes), len(set(codes)))

    def test_scan_code_wins_over_vk(self):
        self.assertEqual(kc.resolve_evdev_code(vk=0x41, scan_code=0x1E), 30)
        # layout dependent VK, physical scan code decides
        self.assertEqual(kc.resolve_evdev_code(vk=0xBA, scan_code=0x27), 39)

    def test_extended_keys(self):
        self.assertEqual(kc.resolve_evdev_code(vk=0x26, scan_code=0xE048), 103)   # Up
        self.assertEqual(kc.resolve_evdev_code(vk=0x26, scan_code=0x48), 103)     # Up recorded without E0
        self.assertEqual(kc.resolve_evdev_code(vk=0x68, scan_code=0x48), 72)      # numpad 8
        self.assertEqual(kc.resolve_evdev_code(vk=0x2C, scan_code=0xE037), 99)    # PrintScreen
        self.assertEqual(kc.resolve_evdev_code(vk=0x0D, scan_code=0xE01C), 96)    # keypad enter
        self.assertEqual(kc.resolve_evdev_code(vk=0x0D, scan_code=0x1C), 28)

    def test_vk_only_and_names(self):
        self.assertEqual(kc.resolve_evdev_code(vk=0x77), 66)                      # F8
        self.assertEqual(kc.resolve_evdev_code(key='Key.f5'), 63)
        self.assertEqual(kc.resolve_evdev_code(key='Key.ctrl_r'), 97)
        self.assertEqual(kc.resolve_evdev_code(key='np5'), 76)
        self.assertEqual(kc.resolve_evdev_code(key='a'), 30)
        self.assertEqual(kc.resolve_evdev_code(key='A'), 30)
        self.assertIsNone(kc.resolve_evdev_code(key='definitely not a key'))

    def test_roundtrip_every_known_key(self):
        for row in kc._ROWS:
            code = row[1]
            vk, scan = kc.describe_key(code)
            resolved = kc.resolve_evdev_code(vk=vk, scan_code=scan)
            # a few keys are aliases on Windows (e.g. the two ABNT keypad commas)
            self.assertEqual(kc.describe_key(resolved), (vk, scan), row[0])

    def test_scroll_units(self):
        self.assertEqual(ui.scroll_to_notches(1), 1)
        self.assertEqual(ui.scroll_to_notches(-3), -3)
        self.assertEqual(ui.scroll_to_notches(-120), -1)   # editor default (WHEEL_DELTA units)
        self.assertEqual(ui.scroll_to_notches(240), 2)
        self.assertEqual(ui.scroll_to_notches('x'), 0)


if __name__ == '__main__':
    unittest.main()
