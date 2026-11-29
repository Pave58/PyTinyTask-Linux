import os
import sys
import tempfile
import threading
import time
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
from linuxio import screen
from linuxio.evdev_input import HubEvent
import core.linux_capture as capture
import core.recorder as recorder_module


class FakeHub:
    def __init__(self):
        self.cb = None
        self.down = set()
        self.device_names = ['fake']
        self.last_error = None

    def start(self):
        pass

    def subscribe(self, cb):
        self.cb = cb
        return 1

    def subscribe_with_snapshot(self, cb, on_snapshot):
        self.cb = cb
        on_snapshot(set(self.down))
        return 1

    def unsubscribe(self, token):
        self.cb = None

    def pressed_keys(self):
        return set(self.down)

    def is_down(self, code):
        return code in self.down


class FakeTracker:
    def __init__(self, pos=(500, 400)):
        self.listeners = []
        self.pos = pos
        self.running = True
        self.released = False
        self.on_acquire = None

    def acquire(self, wait=0):
        if self.on_acquire:
            self.on_acquire()
        return True

    def release(self):
        self.released = True

    def move(self, x, y):
        t = time.perf_counter_ns()
        for cb in list(self.listeners):
            cb(x, y, t)


now = time.perf_counter_ns


class RecorderLinuxTests(unittest.TestCase):
    def setUp(self):
        self._screen_saved = (screen._monitors, screen._monitors_at)
        screen._monitors = [{'name': 't', 'rect': (0, 0, 1920, 1080), 'scale': 1.0}]
        screen._monitors_at = time.monotonic() + 1e6
        self.hub = FakeHub()
        self.tracker = FakeTracker()
        patches = [
            mock.patch.object(capture, 'get_hub', lambda: self.hub),
            mock.patch.object(recorder_module, 'get_hub', lambda: self.hub),
            mock.patch.object(capture.kwin, 'get_tracker', lambda: self.tracker),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.rec = recorder_module.Recorder()

    def tearDown(self):
        if self.rec.recording:
            self.rec.stop()
        screen._monitors, screen._monitors_at = self._screen_saved

    def start(self, **kw):
        kw.setdefault('record_footage', False)
        self.rec.start(rec_mouse=kw.pop('rec_mouse', True), rec_keys=kw.pop('rec_keys', True), **kw)

    def send(self, kind, code=0, value=0, x=0, y=0, t=None):
        self.hub.cb(HubEvent(kind, code, value, x, y, t or now()))

    def types(self):
        return [a.type for a in self.rec.actions]

    def test_visible_motion_click_and_keys(self):
        self.start()
        self.assertEqual(self.rec.capture_backend, 'evdev+kwin')
        t0 = now()
        self.send('rel', x=5, y=2, t=t0)
        self.tracker.move(505, 402)
        time.sleep(0.02)
        self.send('button', kc.BTN_LEFT, 1)
        time.sleep(0.02)
        self.send('button', kc.BTN_LEFT, 0)
        self.send('key', 30, 1)
        self.send('key', 30, 0)
        time.sleep(0.03)
        self.rec.stop()
        self.assertEqual(self.types(), ['move', 'click', 'release', 'press', 'key_release'])
        click = self.rec.actions[1]
        self.assertEqual((click.data['x'], click.data['y'], click.data['button']), (505, 402, 'left'))
        press = self.rec.actions[3]
        self.assertEqual((press.data['key'], press.data['vk'], press.data['scan_code']), ('a', 0x41, 0x1E))
        self.assertTrue(self.tracker.released)

    def test_visible_target_recording_maps_host_cursor_to_session_coordinates(self):
        self.start(
            cursor_origin=(100, 50),
            cursor_bounds=(0, 0, 800, 600),
        )
        self.tracker.move(620, 470)
        time.sleep(0.02)
        self.send('button', kc.BTN_LEFT, 1)
        self.send('button', kc.BTN_LEFT, 0)
        time.sleep(0.03)
        self.rec.stop()

        move = next(action for action in self.rec.actions if action.type == 'move')
        click = next(action for action in self.rec.actions if action.type == 'click')
        self.assertEqual((move.data['x'], move.data['y']), (520, 420))
        self.assertEqual((click.data['x'], click.data['y']), (520, 420))

    def test_isolated_free_pointer_keeps_button_coordinates_absolute(self):
        with mock.patch.object(capture.system, 'cursor_position', lambda: (500, 400)):
            self.start(
                cursor_origin=(100, 50),
                cursor_bounds=(0, 0, 800, 600),
                relative_mouse_capture=True,
            )
            self.tracker.move(505, 403)
            self.send('rel', x=5, y=3)
            time.sleep(0.02)
            self.send('button', kc.BTN_LEFT, 1)
            self.send('wheel', x=1, y=-1)
            self.send('button', kc.BTN_LEFT, 0)
            time.sleep(0.03)
            self.tracker.move(509, 401)
            time.sleep(0.03)
            self.rec.stop()

        deltas = [action for action in self.rec.actions if action.type == 'mouse_delta']
        clicks = [action for action in self.rec.actions if action.type in ('click', 'release')]
        scrolls = [action for action in self.rec.actions if action.type == 'scroll']
        self.assertEqual([(action.data['dx'], action.data['dy']) for action in deltas], [(5, 3), (4, -2)])
        self.assertEqual([action.type for action in clicks], ['click', 'release'])
        self.assertTrue(all(action.data['input_mode'] == 'absolute' for action in clicks))
        self.assertEqual(len(scrolls), 1)
        self.assertEqual(scrolls[0].data['input_mode'], 'absolute')
        anchors = [a for a in self.rec.actions if a.type == 'move' and a.data.get('game_mode_anchor')]
        self.assertEqual(len(anchors), 1)
        self.assertEqual((anchors[0].data['x'], anchors[0].data['y']), (400, 350))
        self.assertFalse(anchors[0].data.get('pointer_locked', False))

    def test_isolated_free_cursor_feed_can_arrive_after_evdev_timestamp(self):
        with mock.patch.object(capture.system, 'cursor_position', lambda: (500, 400)):
            self.start(relative_mouse_capture=True)
            event_time = now()
            self.send('rel', x=5, y=3, t=event_time)
            time.sleep(0.005)
            self.tracker.move(505, 403)
            time.sleep(0.03)
            self.rec.stop()

        anchors = [
            action for action in self.rec.actions
            if action.type == 'move' and action.data.get('game_mode_anchor')
        ]
        deltas = [action for action in self.rec.actions if action.type == 'mouse_delta']
        self.assertFalse(any(action.data.get('pointer_locked') for action in anchors))
        self.assertEqual([(action.data['dx'], action.data['dy']) for action in deltas], [(5, 3)])

    def test_visible_target_scales_host_cursor_to_sway_output(self):
        with mock.patch.object(capture.system, 'cursor_position', lambda: (500, 400)):
            self.start(
                cursor_origin=(100, 50),
                cursor_bounds=(0, 0, 800, 600),
                cursor_source_size=(1000, 800),
                relative_mouse_capture=True,
            )
            self.tracker.move(600, 450)
            time.sleep(0.02)
            self.rec.stop()

        anchor = next(
            action for action in self.rec.actions
            if action.type == 'move' and action.data.get('game_mode_anchor')
        )
        delta = next(action for action in self.rec.actions if action.type == 'mouse_delta')
        self.assertEqual((anchor.data['x'], anchor.data['y']), (320, 262))
        self.assertEqual((delta.data['dx'], delta.data['dy']), (80, 38))

    def test_isolated_game_mode_records_raw_deltas_not_accelerated_cursor_motion(self):
        with mock.patch.object(capture.system, 'cursor_position', lambda: (500, 400)):
            self.start(
                cursor_origin=(100, 50),
                cursor_bounds=(0, 0, 800, 600),
                relative_mouse_capture=True,
                relative_mouse_raw=True,
            )
            self.tracker.move(510, 406)  # accelerated/visible host cursor only
            self.send('rel', x=3, y=-1)
            time.sleep(0.02)
            self.tracker.move(530, 415)
            self.send('rel', x=4, y=2)
            time.sleep(0.03)
            self.send('button', kc.BTN_LEFT, 1)
            self.send('button', kc.BTN_LEFT, 0)
            time.sleep(0.03)
            self.rec.stop()

        deltas = [action for action in self.rec.actions if action.type == 'mouse_delta']
        clicks = [action for action in self.rec.actions if action.type in ('click', 'release')]
        self.assertEqual([(action.data['dx'], action.data['dy']) for action in deltas], [(3, -1), (4, 2)])
        anchors = [a for a in self.rec.actions if a.type == 'move' and a.data.get('game_mode_anchor')]
        self.assertEqual(len(anchors), 1)
        self.assertEqual((anchors[0].data['x'], anchors[0].data['y']), (400, 350))
        self.assertTrue(all(action.data['input_mode'] == 'absolute' for action in clicks))

    def test_isolated_locked_pointer_keeps_raw_deltas_and_relative_clicks(self):
        with mock.patch.object(capture.system, 'cursor_position', lambda: (500, 400)):
            self.start(
                cursor_origin=(100, 50),
                cursor_bounds=(0, 0, 800, 600),
                relative_mouse_capture=True,
                relative_mouse_raw=False,
            )
            for _ in range(4):
                self.send('rel', x=2, y=-1)
                time.sleep(0.01)
            self.send('button', kc.BTN_LEFT, 1)
            self.send('button', kc.BTN_LEFT, 0)
            time.sleep(0.02)
            self.rec.stop()

        delta_actions = [a for a in self.rec.actions if a.type == 'mouse_delta']
        clicks = [a for a in self.rec.actions if a.type in ('click', 'release')]
        locked_anchors = [
            a for a in self.rec.actions
            if a.type == 'move' and a.data.get('game_mode_anchor')
            and a.data.get('pointer_locked')
        ]
        self.assertEqual(
            [(a.data['dx'], a.data['dy']) for a in delta_actions],
            [(2, -1)] * 4,
        )
        self.assertTrue(all(a.data['input_mode'] == 'relative' for a in clicks))
        self.assertEqual(len(locked_anchors), 1)

    def test_isolated_unlock_restore_warp_is_not_recorded_as_motion(self):
        with mock.patch.object(capture.system, 'cursor_position', lambda: (500, 400)):
            self.start(
                cursor_origin=(100, 50),
                cursor_bounds=(0, 0, 800, 600),
                relative_mouse_capture=True,
                relative_mouse_raw=False,
            )
            for _ in range(4):
                self.send('rel', x=2, y=-1)
                time.sleep(0.01)
            self.tracker.move(520, 410)  # Cursor warp emitted when pointer lock ends.
            time.sleep(0.02)
            self.tracker.move(523, 412)  # Subsequent free movement remains recordable.
            time.sleep(0.03)
            self.rec.stop()

        deltas = [a for a in self.rec.actions if a.type == 'mouse_delta']
        self.assertEqual(
            [(a.data['dx'], a.data['dy']) for a in deltas],
            [(2, -1)] * 4 + [(3, 2)],
        )

    def test_isolated_lock_waits_for_repeated_stationary_motion_before_promotion(self):
        with mock.patch.object(capture.system, 'cursor_position', lambda: (500, 400)):
            self.start(relative_mouse_capture=True, relative_mouse_raw=False)
            first_ns = now()
            for index in range(4):
                self.rec._process_raw_delta(HubEvent(
                    'rel', 0, 0, 3, -1, first_ns + index * 10_000_000,
                ))
            time.sleep(0.02)
            self.rec.stop()

        deltas = [a for a in self.rec.actions if a.type == 'mouse_delta']
        locked_anchors = [
            a for a in self.rec.actions
            if a.type == 'move' and a.data.get('pointer_locked')
        ]
        self.assertEqual([(a.data['dx'], a.data['dy']) for a in deltas], [(3, -1)] * 4)
        self.assertEqual(len(locked_anchors), 1)

    def test_hotkey_fires_callback_and_is_not_recorded(self):
        fired = []
        self.start(hotkey_vk_codes={0x77}, hotkey_callbacks={0x77: lambda: fired.append('down')},
                   hotkey_release_callbacks={0x77: lambda: fired.append('up')})
        self.send('key', 66, 1)
        self.send('key', 66, 0)
        time.sleep(0.02)
        self.rec.stop()
        self.assertEqual(fired, ['down', 'up'])
        self.assertEqual(self.rec.actions, [])

    def test_pointer_lock_records_relative_deltas_and_clicks(self):
        self.start()
        for _ in range(8):
            self.send('rel', x=3, y=-1)
            time.sleep(0.01)
        time.sleep(0.05)
        self.send('button', kc.BTN_LEFT, 1)
        self.send('button', kc.BTN_LEFT, 0)
        time.sleep(0.05)
        self.tracker.move(600, 300)        # cursor free again
        time.sleep(0.03)
        self.rec.stop()
        types = self.types()
        self.assertEqual(types.count('mouse_delta'), 8)
        anchor = [a for a in self.rec.actions if a.type == 'move' and a.data.get('game_mode_anchor')]
        self.assertEqual(len(anchor), 1)
        self.assertEqual((anchor[0].data['x'], anchor[0].data['y']), (500, 400))
        clicks = [a for a in self.rec.actions if a.type in ('click', 'release')]
        self.assertTrue(all(c.data.get('input_mode') == 'relative' for c in clicks))
        self.assertEqual(self.rec.actions[-1].type, 'move')
        self.assertEqual(self.rec.actions[-1].data['x'], 600)

    def test_slow_visible_movement_is_not_mistaken_for_a_lock(self):
        self.start()
        for i in range(10):
            self.send('rel', x=1, y=0)
            time.sleep(0.004)
            self.tracker.move(500 + i + 1, 400)   # compositor moved the cursor every time
        time.sleep(0.05)
        self.rec.stop()
        self.assertNotIn('mouse_delta', self.types())
        self.assertEqual(self.types().count('move'), 10)

    def test_screen_edge_push_is_not_a_lock(self):
        self.tracker.pos = (0, 400)
        self.start()
        for _ in range(8):
            self.send('rel', x=-5, y=0)
            time.sleep(0.01)
        time.sleep(0.05)
        self.rec.stop()
        self.assertNotIn('mouse_delta', self.types())

    def test_isolated_cursor_edge_push_does_not_enter_relative_mode(self):
        self.tracker.pos = (0, 400)
        with mock.patch.object(capture.system, 'cursor_position', lambda: (0, 400)):
            self.start(
                cursor_bounds=(0, 0, 800, 600),
                relative_mouse_capture=True,
                relative_mouse_raw=False,
            )
            for _ in range(8):
                self.send('rel', x=-5, y=0)
                time.sleep(0.01)
            time.sleep(0.03)
            self.rec.stop()

        self.assertNotIn('mouse_delta', self.types())
        self.assertFalse(self.rec._is_game_mode_cursor_locked())

    def test_events_stay_ordered_by_timestamp(self):
        self.start()
        self.send('button', kc.BTN_LEFT, 1)
        time.sleep(0.001)
        self.tracker.move(510, 410)          # arrives while the click is still being settled
        time.sleep(0.03)
        self.rec.stop()
        stamps = [a.timestamp for a in self.rec.actions]
        self.assertEqual(stamps, sorted(stamps))
        self.assertEqual(self.types()[0], 'click')

    def test_click_uses_position_at_click_time(self):
        self.start()
        self.tracker.move(520, 420)
        time.sleep(0.01)
        t_click = now()
        self.send('button', kc.BTN_LEFT, 1, t=t_click)
        time.sleep(0.001)
        self.tracker.move(900, 900)          # moved after the click
        time.sleep(0.03)
        self.rec.stop()
        click = [a for a in self.rec.actions if a.type == 'click'][0]
        self.assertEqual((click.data['x'], click.data['y']), (520, 420))

    def test_mouse_recording_refuses_to_guess_without_cursor_feed(self):
        # Raw deltas are unaccelerated device units and the origin would be a
        # guess, so a recording made this way starts and replays in the wrong
        # places. It must fail loudly instead of looking successful.
        with mock.patch.object(capture.compositor, 'is_kde', lambda: True), \
             mock.patch.object(capture.compositor, 'is_gnome', lambda: False), \
             mock.patch.object(capture.kwin, 'get_tracker', lambda: None), \
             mock.patch.object(capture.system, 'cursor_position', lambda: None), \
             mock.patch.object(capture.compositor, 'bridge_error', lambda: 'bridge is off'):
            with self.assertRaises(RuntimeError) as ctx:
                self.start()
        message = str(ctx.exception)
        self.assertIn('Mouse recording needs', message)
        self.assertIn('bridge is off', message)
        self.assertIn('Open Desktop Setup', message)
        self.assertFalse(self.rec.recording)
        self.assertEqual(self.rec.actions, [])

    def test_keyboard_only_recording_works_without_cursor_feed(self):
        with mock.patch.object(capture.kwin, 'get_tracker', lambda: None), \
             mock.patch.object(capture.system, 'cursor_position', lambda: None):
            self.start(rec_mouse=False)
            self.send('key', 30, 1)
            self.send('key', 30, 0)
            time.sleep(0.03)
            self.rec.stop()
        self.assertEqual(self.types(), ['press', 'key_release'])

    def test_stop_closes_key_still_held(self):
        self.start()
        self.send('key', 42, 1)              # shift down, never released
        time.sleep(0.02)
        self.rec.stop()
        self.assertEqual(self.types(), ['press', 'key_release'])

    def test_keys_held_when_recording_starts_are_recorded_but_hotkeys_are_not(self):
        self.hub.down = {105, 66}            # Left arrow + F8
        self.start(hotkey_vk_codes={0x77})
        self.rec.stop()
        initial = [a for a in self.rec.actions if a.type == 'press']
        self.assertEqual([a.data['vk'] for a in initial], [0x25])
        self.assertTrue(initial[0].data['initial_state'])

    def test_keys_pressed_during_cursor_startup_are_not_lost(self):
        def press_and_release_during_startup():
            self.send('key', 30, 1)
            self.send('key', 30, 0)

        self.tracker.on_acquire = press_and_release_during_startup
        self.start()
        self.rec.stop()
        self.assertEqual(self.types(), ['press', 'key_release'])

    def test_delayed_mouse_event_from_before_pause_is_kept(self):
        self.start()
        event_ns = now()
        expected_timestamp = (event_ns - self.rec._clock_start_ns) / 1_000_000_000
        self.send('button', kc.BTN_LEFT, 1, t=event_ns)
        self.rec.pause()
        time.sleep(0.03)
        self.rec.resume()
        self.rec.stop()
        self.assertEqual(self.types(), ['click', 'release'])
        click = next(action for action in self.rec.actions if action.type == 'click')
        self.assertAlmostEqual(click.timestamp, expected_timestamp, places=4)

    def test_mouse_event_that_occurred_during_pause_is_discarded_after_resume(self):
        self.start()
        self.rec.pause()
        self.send('button', kc.BTN_LEFT, 1, t=now())
        time.sleep(0.03)
        self.rec.resume()
        self.rec.stop()
        self.assertEqual(self.rec.actions, [])

    def test_mouse_only_mode_ignores_keyboard(self):
        self.start(rec_keys=False)
        self.send('key', 30, 1)
        self.send('key', 30, 0)
        time.sleep(0.02)
        self.rec.stop()
        self.assertEqual(self.rec.actions, [])

    def test_missing_input_permission_raises_actionable_error(self):
        self.hub.device_names = []
        self.hub.last_error = "No permission to read /dev/input/event*."
        with self.assertRaises(RuntimeError) as ctx:
            self.start()
        self.assertIn('/dev/input', str(ctx.exception))
        self.assertFalse(self.rec.recording)

    def test_stop_publishes_cutoff_before_cursor_query_and_event_insert(self):
        self.start()
        clamping, finish_clamping = threading.Event(), threading.Event()
        worker = threading.Thread(target=self.rec.record_event, args=('move',),
                                  kwargs={'x': 9, 'y': 9, 'timestamp': 1.0}, daemon=True)

        def clamp(x, y):
            if x == 9:
                clamping.set()
                finish_clamping.wait(2.0)
            return x, y

        def cursor():
            self.rec.record_event('move', x=1, y=2, timestamp=1.0)
            self.rec.record_event('move', x=3, y=4, timestamp=0.5)
            finish_clamping.set()
            worker.join(1.0)
            return (0, 0)

        with mock.patch.object(recorder_module, '_clamp_point_to_virtual_screen', side_effect=clamp), \
             mock.patch.object(self.rec, '_current_recording_timestamp', return_value=1.0), \
             mock.patch.object(self.rec, '_get_cursor_position', side_effect=cursor):
            worker.start()
            self.assertTrue(clamping.wait(1.0))
            self.rec.stop()
        self.assertFalse(worker.is_alive())
        self.assertEqual([action.timestamp for action in self.rec.actions], [0.5])

    def test_duplicate_start_is_ignored_and_stop_timestamp_drops_late_events(self):
        self.start()
        first_token = self.rec._hub_token
        self.start()
        self.assertEqual(self.rec._hub_token, first_token)
        self.rec.stop()
        late_ts = self.rec._stop_timestamp + 0.05
        self.rec.record_event('move', x=10, y=10, timestamp=late_ts)
        self.assertEqual(self.rec.actions, [])


if __name__ == '__main__':
    unittest.main()
