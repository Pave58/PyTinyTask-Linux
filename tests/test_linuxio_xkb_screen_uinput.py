import os
import shutil
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from linuxio import keycodes as kc
from linuxio import screen, system, uinput
from linuxio.xkb import KeyboardLayout


class XkbTests(unittest.TestCase):
    def layout(self, name, variant=''):
        layout = KeyboardLayout('pc105', name, variant, '')
        if not layout.available:
            self.skipTest('libxkbcommon/xkb data not available')
        return layout

    def test_us_hotkey_characters(self):
        layout = self.layout('us')
        self.assertEqual(layout.key_for_char('\\'), (43, False, False))
        self.assertEqual(layout.key_for_char('['), (26, False, False))
        self.assertEqual(layout.key_for_char("'"), (40, False, False))
        self.assertEqual(layout.key_for_char('A'), (30, True, False))

    def test_brazilian_abnt2_hotkey_characters(self):
        layout = self.layout('br', 'abnt2')
        self.assertEqual(layout.key_for_char('\\'), (86, False, False))   # extra key next to Z
        self.assertEqual(layout.key_for_char('['), (27, False, False))
        self.assertEqual(layout.key_for_char("'"), (41, False, False))
        self.assertEqual(layout.key_for_char('ç'), (39, False, False))
        self.assertEqual(layout.char_for_code(39), 'ç')

    def test_char_for_code_with_modifiers(self):
        layout = self.layout('us')
        self.assertEqual(layout.char_for_code(30), 'a')
        self.assertEqual(layout.char_for_code(30, shift=True), 'A')
        self.assertEqual(layout.char_for_code(26, shift=True), '{')


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self._saved = (screen._monitors, screen._monitors_at, screen._IMPLS.copy(), screen._last_frame)
        self._saved_backoff = dict(screen._backoff)
        self._saved_capture = os.environ.get('PYTINYTASK_CAPTURE')
        os.environ['PYTINYTASK_CAPTURE'] = 'imagegrab'
        screen._monitors = [{'name': 't', 'rect': (0, 0, 800, 600), 'scale': 1.0}]
        screen._monitors_at = time.monotonic() + 1e6
        screen._last_frame = (0.0, None)
        screen._backoff.clear()

    def tearDown(self):
        screen._monitors, screen._monitors_at, impls, screen._last_frame = self._saved
        screen._IMPLS.clear()
        screen._IMPLS.update(impls)
        screen._backoff.clear()
        screen._backoff.update(self._saved_backoff)
        if self._saved_capture is None:
            os.environ.pop('PYTINYTASK_CAPTURE', None)
        else:
            os.environ['PYTINYTASK_CAPTURE'] = self._saved_capture

    def test_grab_resamples_to_logical_size_and_crops(self):
        from PIL import Image
        screen._IMPLS['imagegrab'] = lambda: Image.new('RGB', (1600, 1200), (10, 20, 30))
        self.assertEqual(screen.grab().size, (800, 600))
        self.assertEqual(screen.grab((100, 100, 300, 200)).size, (200, 100))
        self.assertEqual(screen.get_pixel(5, 5), (10, 20, 30))

    def test_grab_corrects_height_only_and_small_width_mismatches(self):
        from PIL import Image
        screen._IMPLS['imagegrab'] = lambda: Image.new('RGB', (800, 602))
        self.assertEqual(screen.grab().size, (800, 600))

        screen._last_frame = (0.0, None)
        screen._IMPLS['imagegrab'] = lambda: Image.new('RGB', (801, 600))
        self.assertEqual(screen.grab().size, (800, 600))

    def test_grab_failure_has_actionable_message(self):
        screen._IMPLS['imagegrab'] = lambda: None
        with self.assertRaises(RuntimeError) as ctx:
            screen.grab()
        message = str(ctx.exception).lower()
        self.assertIn('screen capture failed', message)
        self.assertIn('backend', message)

    def test_mutter_monitor_parser_uses_logical_layout_and_active_modes(self):
        def atom(kind, data):
            return {"type": kind, "data": data}

        def pair(key, value):
            return {"type": "{sv}", "data": [key, value]}

        # Real GetCurrentState mode tuple:
        # (id, width, height, refresh, preferred_scale, scales, properties)
        mode = atom("(siiddada{sv})", [
            "mode-1", 2560, 1440, 60.0, 2.0, [1.0, 2.0],
            atom("a{sv}", [pair("is-current", atom("b", True))]),
        ])
        # Real monitor tuple: (identity(ssss), modes, properties)
        monitor = [["DP-1", "Vendor", "Panel", "Serial"], [mode], atom("a{sv}", [])]
        logical = [-2560, 120, 2.0, 0, True, [["DP-1", "Vendor", "Panel", "Serial"]], {}]
        payload = atom("(ua((ssss)a(siiddada{sv})a{sv})a(iiduba(ssss)a{sv})a{sv})", [
            4, [monitor], [logical], {},
        ])

        self.assertEqual(screen._parse_mutter_state(payload), [
            {"name": "DP-1", "rect": (-2560, 120, -1280, 840), "scale": 2.0},
        ])

        payload["data"][3] = atom("a{sv}", [pair("layout-mode", atom("u", 2))])
        self.assertEqual(screen._parse_mutter_state(payload), [
            {"name": "DP-1", "rect": (-2560, 120, 0, 1560), "scale": 2.0},
        ])

    def test_gnome_wayland_capture_starts_with_flash_free_bridge_without_probing_kwin(self):
        old_desktop = os.environ.get("XDG_CURRENT_DESKTOP")
        old_session_desktop = os.environ.get("XDG_SESSION_DESKTOP")
        old_session = os.environ.get("XDG_SESSION_TYPE")
        old_capture = os.environ.pop("PYTINYTASK_CAPTURE", None)
        old_method = screen._last_method
        try:
            os.environ["XDG_CURRENT_DESKTOP"] = "GNOME"
            os.environ.pop("XDG_SESSION_DESKTOP", None)
            os.environ["XDG_SESSION_TYPE"] = "wayland"
            screen._last_method = None
            # The bundled extension captures from inside the Shell process,
            # which is the only GNOME path that neither flashes nor depends
            # on the Shell's D-Bus caller allowlist.
            order = screen._method_order()
            # The extension is the only flash-free path that does not put up
            # GNOME's screen-sharing indicator either.
            self.assertEqual(order, ["gnome_bridge"])
        finally:
            screen._last_method = old_method
            if old_capture is not None:
                os.environ["PYTINYTASK_CAPTURE"] = old_capture
            if old_desktop is None:
                os.environ.pop("XDG_CURRENT_DESKTOP", None)
            else:
                os.environ["XDG_CURRENT_DESKTOP"] = old_desktop
            if old_session_desktop is None:
                os.environ.pop("XDG_SESSION_DESKTOP", None)
            else:
                os.environ["XDG_SESSION_DESKTOP"] = old_session_desktop
            if old_session is None:
                os.environ.pop("XDG_SESSION_TYPE", None)
            else:
                os.environ["XDG_SESSION_TYPE"] = old_session

    def test_wlr_randr_parser_handles_scaled_rotated_negative_monitor(self):
        output = '''DP-1 "DisplayPort-1"
  Enabled: yes
  Modes:
    2560x1440 px, 59.950000 Hz (current)
  Position: -1280,0
  Transform: 90
  Scale: 2.000000
HDMI-A-1 "HDMI-A-1"
  Enabled: no
  Modes:
    1920x1080 px, 60.000000 Hz (current)
  Position: 0,0
  Scale: 1.000000
'''

        self.assertEqual(screen._parse_wlr_randr(output), [
            {"name": "DP-1", "rect": (-1280, 0, -560, 1280), "scale": 2.0},
        ])


class FakeDevice:
    def __init__(self):
        self.sent = []
        self.closed = False

    def emit(self, events, sync=True):
        self.sent.append(list(events))

    def close(self):
        self.closed = True


def make_injector():
    inj = uinput.Injector.__new__(uinput.Injector)
    inj._main = inj._abs = FakeDevice()
    inj._split = None
    inj._last_abs_at = 0.0
    inj._state_lock = threading.RLock()
    inj._closed = False
    inj._down_keys = set()
    inj._down_buttons = set()
    inj._cal = [(1.0, 0.0), (1.0, 0.0)]
    return inj


class InjectorTests(unittest.TestCase):
    RECT = (0, 0, 1920, 1080)

    @staticmethod
    def compositor(events, width=1920, height=1080, offset=0.0):
        d = {e[1]: e[2] for e in events}
        return int(d[kc.ABS_X] * width / 65536 + offset), int(d[kc.ABS_Y] * height / 65536)

    def test_absolute_targets_pixel_centre(self):
        inj = make_injector()
        for target in [(0, 0), (960, 540), (1919, 1079), (1, 1)]:
            inj.move_absolute(*target, self.RECT)
            self.assertEqual(self.compositor(inj._abs.sent[-1]), target)

    def test_clamps_outside_points(self):
        inj = make_injector()
        inj.move_absolute(-50, 99999, self.RECT)
        self.assertEqual(self.compositor(inj._abs.sent[-1]), (0, 1079))

    def test_multi_monitor_origin_offset(self):
        inj = make_injector()
        rect = (-1920, 0, 1920, 1080)
        inj.move_absolute(-1920, 0, rect)
        self.assertEqual(self.compositor(inj._abs.sent[-1], width=3840), (0, 0))
        inj.move_absolute(0, 500, rect)
        self.assertEqual(self.compositor(inj._abs.sent[-1], width=3840), (1920, 500))

    def test_calibration_compensates_a_consistent_offset(self):
        inj = make_injector()
        measure = lambda: self.compositor(inj._abs.sent[-1], offset=2.0)
        info = inj.calibrate(self.RECT, measure, settle=0)
        self.assertIsNotNone(info)
        inj.move_absolute(960, 540, self.RECT)
        self.assertEqual(self.compositor(inj._abs.sent[-1], offset=2.0), (960, 540))

    def test_implausible_calibration_is_discarded(self):
        inj = make_injector()
        info = inj.calibrate(self.RECT, lambda: (5, 5), settle=0)
        self.assertIsNone(info)
        self.assertEqual(inj._cal, [(1.0, 0.0), (1.0, 0.0)])

    def test_scroll_emits_hires_and_legacy_axes(self):
        inj = make_injector()
        inj.scroll(0, -2)
        events = inj._main.sent[-1]
        self.assertIn((kc.EV_REL, kc.REL_WHEEL_HI_RES, -240), events)
        self.assertIn((kc.EV_REL, kc.REL_WHEEL, -2), events)

    def test_button_and_key_tracking_for_release_all(self):
        inj = make_injector()
        inj.button('left', True)
        inj.key(30, True)
        inj.release_all()
        flat = [e for batch in inj._main.sent for e in batch]
        self.assertIn((kc.EV_KEY, kc.BTN_LEFT, 0), flat)
        self.assertIn((kc.EV_KEY, 30, 0), flat)

    def test_close_releases_key_pressed_concurrently(self):
        inj = make_injector()
        command_written = threading.Event()
        allow_press_to_finish = threading.Event()
        close_finished = threading.Event()
        original_emit = inj._main.emit

        def block_after_press(events, sync=True):
            original_emit(events, sync=sync)
            if events == [(kc.EV_KEY, 30, 1)]:
                command_written.set()
                allow_press_to_finish.wait(1.0)

        inj._main.emit = block_after_press
        press_thread = threading.Thread(target=lambda: inj.key(30, True), daemon=True)
        close_started = threading.Event()

        def close_worker():
            close_started.set()
            inj.close()
            close_finished.set()

        close_thread = threading.Thread(target=close_worker, daemon=True)
        press_thread.start()
        try:
            self.assertTrue(command_written.wait(1.0))
            close_thread.start()
            self.assertTrue(close_started.wait(1.0), 'close() thread did not start')
            time.sleep(0.03)
            self.assertFalse(close_finished.is_set())
        finally:
            allow_press_to_finish.set()
        press_thread.join(1.0)
        close_thread.join(1.0)

        self.assertFalse(press_thread.is_alive())
        self.assertFalse(close_thread.is_alive())
        flat = [event for batch in inj._main.sent for event in batch]
        self.assertIn((kc.EV_KEY, 30, 1), flat)
        self.assertIn((kc.EV_KEY, 30, 0), flat)
        self.assertFalse(inj._down_keys)

    def test_split_device_creation_failure_closes_main_device(self):
        main_device = FakeDevice()
        with mock.patch.object(
            uinput, 'VirtualDevice', side_effect=[main_device, uinput.UInputError('failed')]
        ):
            with self.assertRaises(uinput.UInputError):
                uinput.Injector(split_devices=True)

        self.assertTrue(main_device.closed)


class SystemHotkeyTests(unittest.TestCase):
    def test_default_hotkey_names_resolve(self):
        self.assertEqual(system.hotkey_codes('<f8>'), {66})
        self.assertEqual(system.hotkey_vks('<f12>'), {0x7B})
        self.assertEqual(system.hotkey_codes('<esc>'), {1})
        self.assertEqual(system.hotkey_codes('<escape>'), {1})
        self.assertEqual(system.hotkey_codes(''), set())

    def test_backslash_covers_both_iso_and_ansi_keys(self):
        self.assertTrue({43, 86} <= system.hotkey_codes('\\'))

    def test_vk_to_scan(self):
        self.assertEqual(system.vk_to_scan(0x41), 0x1E)
        self.assertEqual(system.vk_to_scan(0x77), 0x42)


if __name__ == '__main__':
    unittest.main()
