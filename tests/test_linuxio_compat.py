import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from linuxio import compat, keycodes as kc, system
from linuxio.evdev_input import HubEvent, InputHub
from linuxio.xkb import KeyboardLayout
from tests.test_linuxio_xkb_screen_uinput import make_injector


class CompatTests(unittest.TestCase):
    def setUp(self):
        self.hub = InputHub(device_glob='/nonexistent*')
        p = mock.patch.object(compat, 'get_hub', lambda: self.hub)
        p.start()
        self.addCleanup(p.stop)
        us_layout = KeyboardLayout('pc105', 'us', '', '')
        if not us_layout.available:
            self.skipTest('libxkbcommon/xkb data not available')
        p = mock.patch.object(compat, 'get_layout', lambda: us_layout)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.hub.stop)
        self.hub.start()

    def press(self, code, value):
        self.hub._emit(HubEvent('key', code, value, 0, 0, 0))
        if value:
            self.hub._down.add(code)
        else:
            self.hub._down.discard(code)

    def test_listener_delivers_special_and_char_keys(self):
        got = []
        listener = compat.keyboard.Listener(on_press=lambda k: got.append(k))
        listener.start()
        self.addCleanup(listener.stop)
        self.press(66, 1)                     # F8
        self.press(30, 1)                     # a
        self.press(42, 1)                     # shift
        self.press(30, 1)                     # A
        time.sleep(0.2)
        self.assertEqual(got[0], compat.keyboard.Key.f8)
        self.assertEqual(str(got[0]), 'Key.f8')
        self.assertEqual(got[1].char, 'a')
        self.assertEqual(got[2], compat.keyboard.Key.shift_l)
        self.assertEqual(got[3].char, 'A')

    def test_listener_stops_when_callback_returns_false(self):
        got = []
        listener = compat.keyboard.Listener(on_release=lambda k: got.append(k) or False)
        listener.start()
        self.press(30, 1)
        self.press(30, 0)
        self.press(31, 1)
        self.press(31, 0)
        time.sleep(0.3)
        self.assertEqual(len(got), 1)
        self.assertFalse(listener.running)

    def test_listener_wait_returns_when_ready(self):
        listener = compat.keyboard.Listener()
        listener.start()
        self.addCleanup(listener.stop)
        # pynput's wait() means "subscribed and ready", not "worker exited".
        listener.wait()
        self.assertTrue(listener.running)
        self.assertTrue(listener._thread.is_alive())
        listener.stop()
        listener.join(timeout=1.0)
        self.assertFalse(listener._thread.is_alive())

    def test_global_hotkeys_with_modifiers(self):
        hits = []
        hot = compat.keyboard.GlobalHotKeys({'<ctrl>+<alt>+h': lambda: hits.append('combo'),
                                             '<f8>': lambda: hits.append('f8')})
        hot.start()
        self.addCleanup(hot.stop)
        for code, val in [(29, 1), (56, 1), (35, 1), (35, 0), (56, 0), (29, 0), (66, 1), (66, 0)]:
            self.press(code, val)
        self.press(35, 1)                     # plain 'h' must not trigger the combo
        self.press(35, 0)
        time.sleep(0.3)
        self.assertEqual(hits, ['combo', 'f8'])

    def test_keyboard_controller_adds_shift_for_uppercase(self):
        inj = make_injector()
        with mock.patch.object(system, 'get_injector', lambda: inj):
            ctl = compat.keyboard.Controller()
            ctl.type('Hi')
        flat = [e for batch in inj._main.sent for e in batch]
        keys = [(e[1], e[2]) for e in flat if e[0] == kc.EV_KEY]
        self.assertEqual(keys[:4], [(42, 1), (35, 1), (35, 0), (42, 0)])   # Shift+H
        self.assertEqual(keys[4:], [(23, 1), (23, 0)])                     # i

    def test_special_keys_and_buttons(self):
        inj = make_injector()
        with mock.patch.object(system, 'get_injector', lambda: inj), \
                mock.patch.object(system, 'move_to') as move_to:
            kb = compat.keyboard.Controller()
            kb.press(compat.keyboard.Key.ctrl_r)
            kb.release(compat.keyboard.Key.ctrl_r)
            ms = compat.mouse.Controller()
            ms.position = (10, 20)
            ms.press(compat.mouse.Button.right)
            ms.scroll(0, 3)
        flat = [e for batch in inj._main.sent for e in batch]
        self.assertIn((kc.EV_KEY, 97, 1), flat)
        self.assertIn((kc.EV_KEY, kc.BTN_RIGHT, 1), flat)
        self.assertIn((kc.EV_REL, kc.REL_WHEEL, 3), flat)
        move_to.assert_called_once_with(10, 20)

    def test_hotkey_parser_rejects_garbage(self):
        with self.assertRaises(ValueError):
            compat.keyboard.HotKey.parse('<nonsense>')

    def test_numeric_hotkeys_compare_event_vk_and_character_hotkeys_use_layout(self):
        hits = []
        hot = compat.keyboard.GlobalHotKeys({
            '<65>': lambda: hits.append('VK_A'),
            'a': lambda: hits.append('a'),
            '<97>': lambda: hits.append('KP1'),
        })
        hot.start()
        self.addCleanup(hot.stop)
        self.press(79, 1)
        self.press(79, 0)
        self.press(30, 1)
        self.press(30, 0)
        hot._q.put(None)
        hot.join(1.0)
        self.assertEqual(hits, ['KP1', 'VK_A', 'a'])

    def test_release_forgets_character_used_before_modifier_change(self):
        hits = []
        hot = compat.keyboard.GlobalHotKeys({'!+a': lambda: hits.append('combo')})
        hot.start()
        self.addCleanup(hot.stop)
        for code, val in [(42, 1), (2, 1), (30, 1), (30, 0), (42, 0), (2, 0), (30, 1)]:
            self.press(code, val)
        hot._q.put(None)
        hot.join(1.0)
        self.assertEqual(hits, ['combo'])

    def test_stop_before_subscription_token_is_published(self):
        listener = compat.keyboard.Listener()
        subscribe = self.hub.subscribe

        def stop_after_subscribe(callback):
            token = subscribe(callback)
            listener.stop()
            return token

        with mock.patch.object(self.hub, 'subscribe', side_effect=stop_after_subscribe):
            listener.start()
        listener.join(1.0)
        self.assertFalse(listener.running)
        self.assertEqual(self.hub._subs, {})

    def test_pipe_failure_leaves_no_subscription_or_ready_listener(self):
        hub = InputHub(device_glob='/nonexistent*')
        listener = compat.keyboard.Listener()
        with mock.patch.object(compat, 'get_hub', return_value=hub), \
             mock.patch('linuxio.evdev_input.os.pipe', side_effect=OSError('pipe failed')):
            with self.assertRaisesRegex(OSError, 'pipe failed'):
                listener.start()
        with self.assertRaisesRegex(OSError, 'pipe failed'):
            listener.wait()
        self.assertFalse(listener._ready.is_set())
        self.assertFalse(listener._thread.is_alive())
        self.assertEqual(hub._subs, {})

    def test_modifier_injection_failure_releases_already_pressed_modifier(self):
        controller = compat.keyboard.Controller()
        with mock.patch.object(controller, '_resolve', return_value=(30, True, True)), \
             mock.patch.object(controller, '_inj') as get_injector:
            key = get_injector.return_value.key
            key.side_effect = [None, OSError('AltGr failed'), None]
            with self.assertRaisesRegex(OSError, 'AltGr failed'):
                controller.press('a')
            self.assertEqual(key.call_args_list, [mock.call(42, True), mock.call(100, True), mock.call(42, False)])


if __name__ == '__main__':
    unittest.main()
