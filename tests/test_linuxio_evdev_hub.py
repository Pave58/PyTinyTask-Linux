import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from linuxio import keycodes as kc
from linuxio.evdev_input import InputHub


def ev(t, c, v, sec=1, usec=500):
    return kc.EVENT_STRUCT.pack(sec, usec, t, c, v)


SYN = ev(0, 0, 0)


class HubTests(unittest.TestCase):
    def setUp(self):
        self.hub = InputHub(device_glob='/nonexistent*')
        self.events = []
        self.hub.subscribe(self.events.append)

    def tearDown(self):
        self.hub.stop()

    def attach(self, hires=False):
        r, w = os.pipe()
        self.hub.add_fd(r, 'fake', True, True, hires=hires)
        self.addCleanup(lambda: os.close(w))
        return w

    def wait(self, n, timeout=2.0):
        end = time.time() + timeout
        while len(self.events) < n and time.time() < end:
            time.sleep(0.01)

    def wait_until(self, predicate, timeout=2.0):
        end = time.time() + timeout
        while not predicate() and time.time() < end:
            time.sleep(0.01)
        self.assertTrue(predicate(), 'condition not reached before timeout')

    def test_keys_buttons_and_repeat_filter(self):
        w = self.attach()
        os.write(w, ev(kc.EV_KEY, 30, 1) + SYN + ev(kc.EV_KEY, 30, 2) + ev(kc.EV_KEY, 30, 0) + SYN
                 + ev(kc.EV_KEY, kc.BTN_LEFT, 1) + SYN)
        self.wait(3)
        self.assertEqual([(e.kind, e.code, e.value) for e in self.events],
                         [('key', 30, 1), ('key', 30, 0), ('button', kc.BTN_LEFT, 1)])

    def test_relative_motion_is_coalesced_per_frame(self):
        w = self.attach()
        os.write(w, ev(kc.EV_REL, kc.REL_X, 5) + ev(kc.EV_REL, kc.REL_Y, -3) + SYN)
        self.wait(1)
        self.assertEqual((self.events[0].kind, self.events[0].x, self.events[0].y), ('rel', 5, -3))

    def test_hires_wheel_accumulates_to_notches(self):
        w = self.attach(hires=True)
        os.write(w, ev(kc.EV_REL, kc.REL_WHEEL_HI_RES, -120) + ev(kc.EV_REL, kc.REL_WHEEL, -1) + SYN)
        os.write(w, ev(kc.EV_REL, kc.REL_WHEEL_HI_RES, 60) + SYN + ev(kc.EV_REL, kc.REL_WHEEL_HI_RES, 60) + SYN)
        self.wait(2)
        self.assertEqual([(e.kind, e.y) for e in self.events], [('wheel', -1), ('wheel', 1)])

    def test_syn_dropped_rebuilds_only_the_affected_device_state(self):
        w1 = self.attach(hires=True)
        w2 = self.attach()
        os.write(w1, ev(kc.EV_KEY, 29, 1) + ev(kc.EV_KEY, kc.BTN_RIGHT, 1)
                 + ev(kc.EV_KEY, 30, 1) + SYN)
        os.write(w2, ev(kc.EV_KEY, 30, 1) + SYN)
        self.wait_until(lambda: all(30 in dev.down for dev in self.hub._devices.values()))
        with self.hub._event_lock:
            self.events.clear()

        def ioctl(_fd, request, buf):
            from linuxio.evdev_input import EVIOCGKEY
            self.assertEqual(request, EVIOCGKEY(len(buf)))
            for code in (16, kc.BTN_LEFT):
                buf[code // 8] |= 1 << (code % 8)

        with mock.patch('linuxio.evdev_input.fcntl.ioctl', side_effect=ioctl):
            os.write(w1, ev(kc.EV_REL, kc.REL_X, 99)
                     + ev(kc.EV_REL, kc.REL_WHEEL_HI_RES, 120)
                     + ev(kc.EV_SYN, kc.SYN_DROPPED, 0)
                     + ev(kc.EV_KEY, 33, 1) + SYN
                     + ev(kc.EV_REL, kc.REL_X, 3) + SYN)
            self.wait(5)
        self.assertEqual(self.hub.pressed_keys(), {16, 30})
        self.assertEqual([(e.kind, e.code, e.value, e.x) for e in self.events], [
            ('key', 29, 0, 0), ('button', kc.BTN_RIGHT, 0, 0),
            ('key', 16, 1, 0), ('button', kc.BTN_LEFT, 1, 0), ('rel', 0, 0, 3),
        ])

    def test_partial_reads_are_reassembled(self):
        w = self.attach()
        data = ev(kc.EV_KEY, 48, 1) + SYN
        os.write(w, data[:10])
        time.sleep(0.1)
        os.write(w, data[10:])
        self.wait(1)
        self.assertEqual(self.events[0].code, 48)
        self.assertEqual(self.hub.pressed_keys(), {48})

    def test_subscribe_snapshot_is_ordered_before_new_key_events(self):
        self.attach()
        fd = next(fd for fd in self.hub._devices)
        dev = self.hub._devices[fd]
        self.hub._handle(dev, kc.EV_KEY, 30, 1, time.perf_counter_ns())

        received = []
        snapshot = []
        started = threading.Event()
        release = threading.Thread(
            target=lambda: (started.set(), self.hub._handle(
                dev, kc.EV_KEY, 30, 0, time.perf_counter_ns()
            )),
            daemon=True,
        )

        def record_snapshot(pressed):
            snapshot.extend(pressed)
            release.start()
            self.assertTrue(started.wait(1.0))

        self.hub.subscribe_with_snapshot(received.append, record_snapshot)
        release.join(1.0)
        self.assertFalse(release.is_alive())
        self.assertEqual(snapshot, [30])
        self.assertEqual([(event.code, event.value) for event in received], [(30, 0)])

    def test_unsubscribe_waits_for_an_inflight_callback(self):
        self.attach()
        dev = next(iter(self.hub._devices.values()))
        entered = threading.Event()
        finish_callback = threading.Event()
        unsubscribe_done = threading.Event()

        def callback(_event):
            entered.set()
            finish_callback.wait(1.0)

        token = self.hub.subscribe(callback)
        dispatch = threading.Thread(
            target=lambda: self.hub._handle(dev, kc.EV_KEY, 30, 1, time.perf_counter_ns()),
            daemon=True,
        )
        dispatch.start()
        self.assertTrue(entered.wait(1.0))
        unsubscribe = threading.Thread(
            target=lambda: (self.hub.unsubscribe(token), unsubscribe_done.set()), daemon=True
        )
        unsubscribe.start()
        time.sleep(0.02)
        self.assertFalse(unsubscribe_done.is_set())
        finish_callback.set()
        dispatch.join(1.0)
        unsubscribe.join(1.0)
        self.assertTrue(unsubscribe_done.is_set())

    def test_overlapping_keys_from_multiple_devices_release_only_after_both(self):
        w1 = self.attach()
        w2 = self.attach()
        os.write(w1, ev(kc.EV_KEY, 30, 1) + SYN)
        os.write(w2, ev(kc.EV_KEY, 30, 1) + SYN)
        # select() does not guarantee device order: wait until both physical
        # devices are known to hold the key before releasing one.
        self.wait_until(lambda: len(self.hub._devices) == 2
                        and all(30 in dev.down for dev in self.hub._devices.values()))
        os.write(w1, ev(kc.EV_KEY, 30, 0) + SYN)
        self.wait_until(lambda: any(30 not in dev.down for dev in self.hub._devices.values()))
        self.assertTrue(self.hub.is_down(30))
        self.assertEqual([(e.code, e.value) for e in self.events], [(30, 1)])

        os.write(w2, ev(kc.EV_KEY, 30, 0) + SYN)
        self.wait(2)
        self.assertFalse(self.hub.is_down(30))
        self.assertEqual([(e.code, e.value) for e in self.events], [(30, 1), (30, 0)])

    def test_device_disconnect_synthesizes_release_for_held_keys(self):
        r, w = os.pipe()
        self.hub.add_fd(r, 'disconnecting keyboard', True, False)
        os.write(w, ev(kc.EV_KEY, 42, 1) + SYN)
        self.wait(1)
        self.assertTrue(self.hub.is_down(42))

        os.close(w)
        self.wait(2)

        self.assertFalse(self.hub.is_down(42))
        self.assertEqual([(event.code, event.value) for event in self.events], [(42, 1), (42, 0)])

    def test_overlapping_mouse_buttons_from_multiple_devices_are_aggregated(self):
        w1 = self.attach()
        w2 = self.attach()
        os.write(w1, ev(kc.EV_KEY, kc.BTN_LEFT, 1) + SYN)
        os.write(w2, ev(kc.EV_KEY, kc.BTN_LEFT, 1) + SYN)
        self.wait_until(lambda: len(self.hub._devices) == 2
                        and all(kc.BTN_LEFT in dev.buttons for dev in self.hub._devices.values()))
        os.write(w1, ev(kc.EV_KEY, kc.BTN_LEFT, 0) + SYN)
        self.wait_until(lambda: any(kc.BTN_LEFT not in dev.buttons for dev in self.hub._devices.values()))
        self.assertEqual([(event.kind, event.value) for event in self.events], [('button', 1)])

        os.write(w2, ev(kc.EV_KEY, kc.BTN_LEFT, 0) + SYN)
        self.wait(2)
        self.assertEqual([(event.kind, event.value) for event in self.events], [('button', 1), ('button', 0)])

    def test_mouse_disconnect_releases_held_button(self):
        r, w = os.pipe()
        self.hub.add_fd(r, 'disconnecting mouse', False, True)
        os.write(w, ev(kc.EV_KEY, kc.BTN_RIGHT, 1) + SYN)
        self.wait(1)
        os.close(w)
        self.wait(2)

        self.assertEqual(
            [(event.kind, event.code, event.value) for event in self.events],
            [('button', kc.BTN_RIGHT, 1), ('button', kc.BTN_RIGHT, 0)],
        )

    def test_rescan_clears_stale_permission_error(self):
        self.hub.permission_denied = True
        self.hub.last_error = 'No permission to read /dev/input/event*'

        with mock.patch('linuxio.evdev_input.glob.glob', return_value=[]):
            self.hub._scan()

        self.assertFalse(self.hub.permission_denied)
        self.assertIsNone(self.hub.last_error)

    def test_unknown_keys_are_ignored(self):
        w = self.attach()
        os.write(w, ev(kc.EV_KEY, 0x2FF, 1) + SYN + ev(kc.EV_KEY, 30, 1) + SYN)
        self.wait(1)
        self.assertEqual([e.code for e in self.events], [30])

    def test_grab_and_release_pointer_devices_pass_int_eviocgrab_args(self):
        r, w = os.pipe()
        self.addCleanup(lambda: os.close(w))
        self.hub.add_fd(r, 'pointer', False, True)
        calls = []

        def fake_ioctl(fd, op, arg):
            calls.append((fd, op, arg))
            return 0

        with mock.patch('linuxio.evdev_input.fcntl.ioctl', side_effect=fake_ioctl):
            count = self.hub.grab_pointer_devices()
            self.assertEqual(count, 1)
            self.hub.release_pointer_devices()

        self.assertEqual(len(calls), 2)
        self.assertIs(type(calls[0][2]), int)
        self.assertEqual(calls[0][2], 1)
        self.assertIs(type(calls[1][2]), int)
        self.assertEqual(calls[1][2], 0)


if __name__ == '__main__':
    unittest.main()
