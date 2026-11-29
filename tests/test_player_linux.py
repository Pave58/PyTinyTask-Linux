import os
import sys
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))


def _purge_stub_modules():
    """Other test modules install stand-ins for core.* (no __file__); drop them."""
    for name in list(sys.modules):
        if name == 'core' or name.startswith('core.'):
            if not getattr(sys.modules[name], '__file__', None):
                del sys.modules[name]


_purge_stub_modules()

from linuxio import keycodes as kc
from linuxio import screen, system
from core import player_sendinput as psi
# Action must be the very class the Player module uses (other tests may re-import core.*)
from core.player import Action, Player
from tests.test_linuxio_xkb_screen_uinput import make_injector

RECT = (0, 0, 1920, 1080)


class RecordingInputBackend:
    def __init__(self):
        self.events = []
        self.release_all_calls = 0

    def move_absolute(self, x, y):
        self.events.append(('move_absolute', int(x), int(y)))

    def move_relative(self, dx, dy):
        self.events.append(('move_relative', int(dx), int(dy)))

    def button(self, name_or_code, pressed):
        self.events.append(('button', name_or_code, bool(pressed)))

    def scroll(self, dx=0, dy=0):
        self.events.append(('scroll', dx, dy))

    def key(self, code, pressed):
        self.events.append(('key', int(code), bool(pressed)))

    def capture_screen(self, region=None):
        self.events.append(('capture_screen', region))
        return None

    def release_all(self):
        self.release_all_calls += 1


class PlayerLinuxTests(unittest.TestCase):
    def setUp(self):
        self.inj = make_injector()
        for p in (mock.patch.object(system, 'get_injector', lambda: self.inj),
                  mock.patch.object(system, '_calibrated', True),
                  mock.patch.object(screen, 'get_virtual_screen_rect', lambda: RECT)):
            p.start()
            self.addCleanup(p.stop)

    def events(self):
        return [e for batch in self.inj._main.sent for e in batch]

    def test_playback_scheduler_uses_monotonic_clock(self):
        player = Player(input_backend=RecordingInputBackend())
        with mock.patch('core.player.time.time', side_effect=AssertionError('wall clock used')):
            can_continue, paused_duration = player._wait_for_runtime(0)
        self.assertTrue(can_continue)
        self.assertEqual(paused_duration, 0.0)

    def test_playback_pause_duration_uses_monotonic_clock(self):
        player = Player(input_backend=RecordingInputBackend())
        player.playing = True
        self.assertTrue(player.pause())
        result = []
        entered_pause = threading.Event()
        real_sleep = time.sleep

        def sleep_and_signal(delay):
            entered_pause.set()
            real_sleep(delay)

        with mock.patch('core.player.time.sleep', side_effect=sleep_and_signal), \
             mock.patch('core.player.time.time', side_effect=AssertionError('wall clock used')):
            worker = threading.Thread(target=lambda: result.append(player._wait_for_runtime(0)))
            worker.start()
            self.assertTrue(entered_pause.wait(1.0), 'worker did not enter the pause branch')
            real_sleep(0.04)
            self.assertTrue(player.resume())
            worker.join(1.0)
        player.playing = False
        self.assertFalse(worker.is_alive())
        self.assertTrue(result[0][0])
        self.assertGreaterEqual(result[0][1], 0.02)

    def test_send_helpers(self):
        psi.send_key(vk=0x41, scan_code=0x1E, is_down=True)
        psi.send_key(vk=0x26, scan_code=0xE048, is_down=True)
        psi.send_key_vk(0x2C, is_down=True)
        psi.send_mouse_click('right', True)
        psi.send_mouse_click('x1', True)
        psi.send_mouse_delta(4, -2)
        psi.send_mouse_scroll(dx=0, dy=-120)
        flat = self.events()
        for expected in [(kc.EV_KEY, 30, 1), (kc.EV_KEY, 103, 1), (kc.EV_KEY, 99, 1),
                         (kc.EV_KEY, kc.BTN_RIGHT, 1), (kc.EV_KEY, kc.BTN_SIDE, 1),
                         (kc.EV_REL, kc.REL_X, 4), (kc.EV_REL, kc.REL_Y, -2),
                         (kc.EV_REL, kc.REL_WHEEL, -1)]:
            self.assertIn(expected, flat)

    def test_zero_delta_sends_nothing(self):
        psi.send_mouse_delta(0, 0)
        self.assertEqual(self.events(), [])

    def test_unknown_key_is_skipped_not_fatal(self):
        psi.send_key(vk=0, scan_code=0)
        self.assertEqual(self.events(), [])

    def test_standard_execution_moves_clicks_and_types(self):
        player = Player()
        player._execute_standard(Action('move', 0.0, x=100, y=200))
        player._execute_standard(Action('click', 0.1, x=100, y=200, button='left'))
        player._execute_standard(Action('release', 0.2, x=100, y=200, button='left'))
        player._execute_standard(Action('press', 0.3, key='a', vk=0x41, scan_code=0x1E, game_mode_hybrid=True))
        player._execute_standard(Action('key_release', 0.4, key='a', vk=0x41, scan_code=0x1E, game_mode_hybrid=True))
        player._execute_standard(Action('mouse_delta', 0.5, dx=7, dy=1, game_mode_hybrid=True))
        flat = self.events()
        self.assertIn((kc.EV_ABS, kc.ABS_X, int((100 + .5) * 65536 / 1920)), flat)
        self.assertIn((kc.EV_KEY, kc.BTN_LEFT, 1), flat)
        self.assertIn((kc.EV_KEY, kc.BTN_LEFT, 0), flat)
        self.assertIn((kc.EV_KEY, 30, 1), flat)
        self.assertIn((kc.EV_REL, kc.REL_X, 7), flat)

    def test_player_local_backend_receives_actions_without_global_injection(self):
        backend = RecordingInputBackend()
        with mock.patch('core.player.mouse.Controller', side_effect=AssertionError('host mouse controller created')):
            with mock.patch('core.player.keyboard.Controller', side_effect=AssertionError('host keyboard controller created')):
                player = Player(input_backend=backend)
        player._resolve_coordinates = lambda action: (
            action.data.get('x', 0), action.data.get('y', 0)
        )
        player._get_anchor_offset = lambda: (0, 0)

        with mock.patch.multiple(
            'core.player',
            send_mouse_delta=mock.DEFAULT,
            send_mouse_click=mock.DEFAULT,
            send_mouse_move_absolute=mock.DEFAULT,
            send_mouse_scroll=mock.DEFAULT,
            send_key=mock.DEFAULT,
            send_key_vk=mock.DEFAULT,
        ) as sendinput:
            for mocked in sendinput.values():
                mocked.side_effect = AssertionError('global SendInput path used')

            player._execute_standard(Action('move', 0.0, x=10, y=20))
            player._execute_standard(Action('click', 0.1, x=30, y=40, button='right'))
            player._execute_standard(Action('release', 0.2, x=30, y=40, button='right'))
            player._execute_standard(Action('press', 0.3, key='a', vk=0x41, scan_code=0x1E))
            player._execute_standard(Action('key_release', 0.4, key='a', vk=0x41, scan_code=0x1E))
            player._execute_standard(Action('scroll', 0.5, x=50, y=60, dx=1, dy=-2))
            player._execute_standard(Action('mouse_delta', 0.6, dx=3, dy=4))

        self.assertEqual(backend.events, [
            ('move_absolute', 10, 20),
            ('move_absolute', 30, 40), ('button', 'right', True),
            ('move_absolute', 30, 40), ('button', 'right', False),
            ('key', 30, True), ('key', 30, False),
            ('move_absolute', 50, 60), ('scroll', 1, -2),
            ('move_relative', 3, 4),
        ])

    def test_relative_drag_releases_without_absolute_pointer_warp(self):
        backend = RecordingInputBackend()
        player = Player(input_backend=backend)
        player._resolve_coordinates = lambda action: (
            action.data.get('x', 0), action.data.get('y', 0)
        )
        player._get_anchor_offset = lambda: (0, 0)

        player._execute_standard(Action('move', 0.0, x=100, y=100, game_mode_hybrid=True))
        player._execute_standard(Action(
            'click', 0.1, x=100, y=100, button='right', input_mode='relative', game_mode_hybrid=True
        ))
        player._execute_standard(Action(
            'mouse_delta', 0.2, dx=40, dy=-10, game_mode_hybrid=True
        ))
        player._execute_standard(Action(
            'release', 0.3, x=140, y=90, button='right', input_mode='relative', game_mode_hybrid=True
        ))

        self.assertEqual(backend.events, [
            ('move_absolute', 100, 100),
            ('button', 'right', True),
            ('move_relative', 40, -10),
            ('button', 'right', False),
        ])

    def test_relative_path_replay_returns_to_recorded_origin_each_time(self):
        from core.action import relative_mouse_path

        class CursorBackend(RecordingInputBackend):
            def __init__(self):
                super().__init__()
                self.position = (100, 50)

            def move_absolute(self, x, y):
                self.position = (int(x), int(y))
                super().move_absolute(x, y)

            def move_relative(self, dx, dy):
                self.position = (self.position[0] + int(dx), self.position[1] + int(dy))
                super().move_relative(dx, dy)

        backend = CursorBackend()
        player = Player(input_backend=backend)
        actions = relative_mouse_path([
            Action('move', 0.0, x=0, y=0, game_mode_anchor=True, game_mode_hybrid=True),
            Action('mouse_delta', 0.1, dx=100, dy=0, game_mode_hybrid=True),
        ])

        for _ in range(2):
            for action in actions:
                player._execute_with_input_backend(
                    action,
                    resolved_x=int(action.data.get('x', 0)),
                    resolved_y=int(action.data.get('y', 0)),
                    x_offset=0,
                    y_offset=0,
                    is_game_mode=True,
                )
            self.assertEqual(backend.position, (100, 0))

    def test_relative_path_collapses_duplicate_locked_anchors(self):
        from core.action import relative_mouse_path

        actions = relative_mouse_path([
            Action('move', 0.0, x=120, y=80, game_mode_anchor=True),
            Action('move', 0.1, x=120, y=80,
                   game_mode_anchor=True, pointer_locked=True),
            Action('mouse_delta', 0.11, dx=3, dy=1),
            Action('move', 0.12, x=120, y=80,
                   game_mode_anchor=True, pointer_locked=True),
            Action('mouse_delta', 0.13, dx=4, dy=2),
        ])

        locked_anchors = [
            action for action in actions
            if action.type == 'move' and action.data.get('pointer_locked')
        ]
        deltas = [action for action in actions if action.type == 'mouse_delta']
        self.assertEqual(len(locked_anchors), 1)
        self.assertEqual([(action.data['dx'], action.data['dy']) for action in deltas],
                         [(3, 1), (4, 2)])

    def test_player_local_backend_owns_emergency_release(self):
        backend = RecordingInputBackend()
        player = Player(input_backend=backend)
        player._pressed_keys = {'a'}
        player._pressed_mouse_buttons = {'left'}

        with mock.patch.object(system, 'release_all_if_active', side_effect=AssertionError('global release used')):
            with mock.patch.object(psi, 'send_mouse_click', side_effect=AssertionError('global click used')):
                player._release_all_inputs()

        self.assertEqual(backend.release_all_calls, 1)
        self.assertEqual(player._pressed_keys, set())
        self.assertEqual(player._pressed_mouse_buttons, set())

    def test_play_with_player_local_backend_skips_global_uinput_preflight(self):
        backend = RecordingInputBackend()
        player = Player(input_backend=backend)
        actions = [
            Action('move', 0.0, x=70, y=80),
            Action('click', 0.0, x=70, y=80, button='left'),
            Action('release', 0.0, x=70, y=80, button='left'),
        ]

        with mock.patch.object(system, 'get_injector', side_effect=AssertionError('global uinput initialized')):
            player.play(actions, background_mode=True)
            self.assertTrue(player.wait(timeout=2.0))

        self.assertEqual(backend.events, [
            ('move_absolute', 70, 80),
            ('move_absolute', 70, 80), ('button', 'left', True),
            ('move_absolute', 70, 80), ('button', 'left', False),
        ])
        self.assertEqual(backend.release_all_calls, 1)

    def test_player_local_backend_supplies_isolated_vision_capture(self):
        backend = RecordingInputBackend()
        player = Player(input_backend=backend)
        if player._image_matcher is None:
            self.skipTest('VisionEngine unavailable')
        self.assertIs(player._image_matcher.capture_provider.__self__, backend)

    def test_input_backend_can_be_switched_only_while_player_is_idle(self):
        backend = RecordingInputBackend()
        player = Player()
        player.set_input_backend(backend)
        self.assertIs(player.input_backend, backend)
        self.assertIsNone(player.mouse_controller)
        if player._image_matcher is not None:
            self.assertIs(player._image_matcher.capture_provider.__self__, backend)

        player.playing = True
        try:
            with self.assertRaises(RuntimeError):
                player.set_input_backend(None)
        finally:
            player.playing = False

    def test_player_maps_host_desktop_coordinates_into_private_output(self):
        backend = RecordingInputBackend()
        backend.map_coordinates = lambda x, y: (x + 1920, y + 200)
        player = Player(input_backend=backend)

        player._execute_standard(Action('move', 0.0, x=-1810, y=300))
        player._execute_standard(Action('click', 0.1, x=-1800, y=310, button='left'))

        self.assertEqual(backend.events, [
            ('move_absolute', 110, 500),
            ('move_absolute', 120, 510),
            ('button', 'left', True),
        ])

    def test_vision_click_uses_only_player_local_backend(self):
        backend = RecordingInputBackend()
        player = Player(input_backend=backend)
        player._wait_for_vision_condition = lambda *_args, **_kwargs: (
            True,
            types.SimpleNamespace(found=True, x=41, y=51, method='template', confidence=0.99),
        )
        player._wait_interruptibly = lambda _duration: True

        player._execute_vision_click(Action('vision_click', 0.0, button='right', hold_duration=0.02))

        self.assertEqual(backend.events, [
            ('move_absolute', 41, 51),
            ('button', 'right', True),
            ('button', 'right', False),
        ])

    def test_vision_click_maps_host_search_region_result_to_private_output(self):
        backend = RecordingInputBackend()
        backend.map_coordinates = lambda x, y: (x + 1920, y + 200)
        player = Player(input_backend=backend)
        player._wait_for_vision_condition = lambda *_args, **_kwargs: (
            True,
            types.SimpleNamespace(found=True, x=-1800, y=-100, search_region=(-1920, -200, 0, 500)),
        )
        player._wait_interruptibly = lambda _duration: True

        player._execute_vision_click(Action('vision_click', 0.0, button='left'))

        self.assertEqual(backend.events, [
            ('move_absolute', 120, 100),
            ('button', 'left', True),
            ('button', 'left', False),
        ])

    def test_full_screen_vision_results_stay_in_host_coordinates_until_injected(self):
        backend = RecordingInputBackend()
        backend.map_coordinates = lambda x, y: (x + 1920, y + 200)
        player = Player(input_backend=backend)
        player._wait_interruptibly = lambda _duration: True
        result = types.SimpleNamespace(found=True, x=120, y=80, search_region=None)
        player._image_matcher = types.SimpleNamespace(detect_data=lambda _data: result)

        # Detection keeps host coordinates so original_x/original_y and the
        # anchor offset are computed in the recorded (host) space.
        with mock.patch('core.player_image.IMAGE_MATCHING_AVAILABLE', True):
            detected = player._detect_vision_once({})
        self.assertEqual((detected.x, detected.y), (120, 80))

        # Only injection translates host -> private output, exactly once.
        player._perform_image_click(120, 80, 'left', 0.0)
        self.assertEqual(backend.events, [
            ('move_absolute', 2040, 280),
            ('button', 'left', True),
            ('button', 'left', False),
        ])

    def test_vision_anchor_offset_is_computed_in_host_coordinates(self):
        backend = RecordingInputBackend()
        backend.map_coordinates = lambda x, y: (x + 1920, y + 200)
        player = Player(input_backend=backend)
        player._wait_interruptibly = lambda _duration: True
        player._image_matcher = types.SimpleNamespace(
            detect_data=lambda _data: types.SimpleNamespace(found=True, x=120, y=80, search_region=None),
        )
        action = Action('vision_anchor', 0.0, template_path='templates/btn.png', original_x=100, original_y=60)

        with mock.patch('core.player_image.IMAGE_MATCHING_AVAILABLE', True):
            player._execute_vision_anchor(action)

        # (120, 80) found vs (100, 60) recorded -> the window moved by (20, 20).
        self.assertEqual(player._anchor_offset, (20, 20))

    def test_legacy_image_click_maps_host_coordinates_exactly_once(self):
        backend = RecordingInputBackend()
        backend.map_coordinates = lambda x, y: (x + 1920, y + 200)
        player = Player(input_backend=backend)
        player._wait_interruptibly = lambda _duration: True
        player._image_matcher = types.SimpleNamespace(
            detect_data=lambda _data: types.SimpleNamespace(found=True, x=120, y=80, search_region=None),
        )

        with mock.patch('core.player_image.IMAGE_MATCHING_AVAILABLE', True):
            player._execute_image_click(Action('image_click', 0.0, template_path='templates/btn.png'))

        self.assertEqual(backend.events, [
            ('move_absolute', 2040, 280),
            ('button', 'left', True),
            ('button', 'left', False),
        ])

    def test_image_key_uses_only_player_local_backend(self):
        backend = RecordingInputBackend()
        player = Player(input_backend=backend)
        player._wait_interruptibly = lambda _duration: True

        self.assertTrue(player._perform_image_key('Key.enter', None, 0.01))

        self.assertEqual(backend.events, [('key', 28, True), ('key', 28, False)])

    def test_locked_game_anchor_moves_are_not_injected(self):
        player = Player()
        player._playback_game_mode = True
        before = len(self.events())
        player._execute_standard(Action(
            'move', 0.0, x=5, y=5, game_mode_anchor=True,
            pointer_locked=True, game_mode_hybrid=True,
        ))
        self.assertEqual(len(self.events()), before)

    def test_free_game_anchor_is_restored_in_game_mode(self):
        player = Player()
        controller = types.SimpleNamespace(position=None)
        player.mouse_controller = controller
        player._playback_game_mode = True
        action = Action(
            'move', 0.0, x=125, y=240,
            game_mode_anchor=True, game_mode_hybrid=True,
        )

        player._execute_standard(action)

        self.assertEqual(controller.position, (125, 240))

    def test_free_cursor_playback_restores_hybrid_anchor(self):
        backend = RecordingInputBackend()
        player = Player(input_backend=backend)
        player._playback_game_mode = False
        player._execute_with_input_backend(
            Action('move', 0.0, x=125, y=240, game_mode_anchor=True, game_mode_hybrid=True),
            resolved_x=125, resolved_y=240, x_offset=0, y_offset=0,
            is_game_mode=True,
        )
        self.assertEqual(backend.events, [('move_absolute', 125, 240)])

    def test_game_mode_restores_free_anchor_but_skips_locked_anchor(self):
        backend = RecordingInputBackend()
        player = Player(input_backend=backend)
        player._playback_game_mode = True

        for data in (
            {'game_mode_anchor': True, 'game_mode_hybrid': True},
            {'game_mode_anchor': True, 'pointer_locked': True, 'game_mode_hybrid': True},
        ):
            player._execute_with_input_backend(
                Action('move', 0.0, x=125, y=240, **data),
                resolved_x=125, resolved_y=240, x_offset=0, y_offset=0,
                is_game_mode=True,
            )

        self.assertEqual(backend.events, [('move_absolute', 125, 240)])

    def test_key_names_from_the_editor_use_the_compat_controller(self):
        player = Player()
        player._execute_standard(Action('press', 0.0, key='Key.enter'))
        player._execute_standard(Action('key_release', 0.1, key='Key.enter'))
        self.assertIn((kc.EV_KEY, 28, 1), self.events())
        self.assertIn((kc.EV_KEY, 28, 0), self.events())

    def test_release_all_releases_what_was_pressed(self):
        psi.send_mouse_click('left', True)
        psi.send_key(vk=0x41, scan_code=0x1E, is_down=True)
        player = Player()
        player._release_all_inputs()
        # nothing is tracked by *this* player, but the shared injector state is cleared
        with mock.patch.object(system, '_injector', self.inj):
            system.release_all_if_active()
        flat = self.events()
        self.assertIn((kc.EV_KEY, kc.BTN_LEFT, 0), flat)
        self.assertIn((kc.EV_KEY, 30, 0), flat)

    def test_play_fails_early_with_clear_error_when_uinput_is_unavailable(self):
        def broken():
            raise system.UInputError("No permission to open /dev/uinput")
        with mock.patch.object(system, 'get_injector', broken):
            with self.assertRaises(system.UInputError):
                Player().play([Action('move', 0.0, x=1, y=1)])

    def test_move_to_does_not_teleport_for_auto_calibration_by_default(self):
        with mock.patch.object(system, '_calibrated', False), \
             mock.patch.dict(os.environ, {}, clear=False), \
             mock.patch.object(self.inj, 'calibrate') as calibrate_mock:
            os.environ.pop('PYTINYTASK_CALIBRATE', None)
            system.move_to(500, 400)
        calibrate_mock.assert_not_called()

    def test_play_does_not_grab_physical_pointer_devices(self):
        # Playback drives a separate virtual uinput device, so EVIOCGRAB on
        # the physical mouse is unnecessary; users reported it as the app
        # "fully locking" their mouse. The cursor still follows the macro.
        player = Player()
        with mock.patch.object(system, 'get_hub') as hub_factory:
            player.play([Action('move', 0.0, x=1, y=1)])
            player.stop()
            player.wait(2.0)
        hub_factory.return_value.grab_pointer_devices.assert_not_called()
        hub_factory.return_value.release_pointer_devices.assert_not_called()


if __name__ == '__main__':
    unittest.main()
