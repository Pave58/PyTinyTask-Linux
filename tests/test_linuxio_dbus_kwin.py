import json
import os
import re
import stat
import shutil
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from linuxio import kwin, minidbus

HAVE_DAEMON = shutil.which('dbus-daemon') is not None


@unittest.skipUnless(HAVE_DAEMON, 'dbus-daemon not installed')
class DBusTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_bus = os.environ.get('DBUS_SESSION_BUS_ADDRESS')
        cls.daemon = subprocess.Popen(
            ['dbus-daemon', '--session', '--nofork', '--print-address=1'],
            stdout=subprocess.PIPE, text=True)
        cls.address = cls.daemon.stdout.readline().strip()
        os.environ['DBUS_SESSION_BUS_ADDRESS'] = cls.address

    @classmethod
    def tearDownClass(cls):
        cls.daemon.terminate()
        cls.daemon.wait(timeout=5)
        if cls._saved_bus is None:
            os.environ.pop('DBUS_SESSION_BUS_ADDRESS', None)
        else:
            os.environ['DBUS_SESSION_BUS_ADDRESS'] = cls._saved_bus


class MiniDBusTests(DBusTestCase):
    def test_roundtrip_between_two_connections(self):
        server, client = minidbus.Connection(), minidbus.Connection()
        self.addCleanup(server.close)
        self.addCleanup(client.close)
        self.assertTrue(server.request_name('org.pytinytask.Test'))
        got = []
        server.export('/o', 'org.t.I', 'Pos', lambda m: got.append(m.body))
        server.export('/o', 'org.t.I', 'Echo', lambda m: ('sai', (m.body[0], [1, 2, 3])))
        client.call('org.pytinytask.Test', '/o', 'org.t.I', 'Pos', 'ii', (5, -6))
        client.call('org.pytinytask.Test', '/o', 'org.t.I', 'Pos', 'dd', (3.5, 4.5))
        self.assertEqual(got, [(5, -6), (3.5, 4.5)])
        self.assertEqual(client.call('org.pytinytask.Test', '/o', 'org.t.I', 'Echo', 's', ('hi',)),
                         ('hi', [1, 2, 3]))
        with self.assertRaises(minidbus.DBusError):
            client.call('org.pytinytask.Test', '/o', 'org.t.I', 'Missing')
        self.assertTrue(client.name_has_owner('org.pytinytask.Test'))

    def test_dbus_send_cli_can_call_us(self):
        if not shutil.which('dbus-send'):
            self.skipTest('dbus-send missing')
        server = minidbus.Connection()
        self.addCleanup(server.close)
        server.request_name('org.pytinytask.Cli')
        server.export('/o', 'org.t.I', 'Echo', lambda m: ('s', (m.body[0],)))
        out = subprocess.run(['dbus-send', '--session', '--print-reply', '--dest=org.pytinytask.Cli',
                              '/o', 'org.t.I.Echo', 'string:cli'], capture_output=True, text=True)
        self.assertIn('cli', out.stdout)

    def test_marshalling_roundtrip(self):
        w = minidbus._Writer()
        w.write('a{sv}', {'a': ('i', 3), 'b': ('s', 'x')})
        w.write('(ixs)', (1, 2, 'z'))
        w.write('as', ['q', 'rr'])
        w.write('b', True)
        r = minidbus._Reader(bytes(w.buf))
        self.assertEqual(r.read('a{sv}'), {'a': 3, 'b': 'x'})
        self.assertEqual(r.read('(ixs)'), (1, 2, 'z'))
        self.assertEqual(r.read('as'), ['q', 'rr'])
        self.assertIs(r.read('b'), True)


class FakeKWin:
    """Implements org.kde.kwin.Scripting / Script like KWin does and 'executes' the scripts."""

    def __init__(self):
        self.conn = minidbus.Connection()
        self.conn.request_name('org.kde.KWin')
        self.loaded = {}
        self.unloaded = []
        self.next_id = 3
        self.conn.export('/Scripting', 'org.kde.kwin.Scripting', 'loadScript', self.load)
        self.conn.export('/Scripting', 'org.kde.kwin.Scripting', 'unloadScript', self.unload)
        for sid in range(4, 40):
            self.conn.export(f'/Scripting/Script{sid}', 'org.kde.kwin.Script', 'run',
                             lambda m, sid=sid: self.run(sid))

    def load(self, msg):
        path, name = msg.body
        if name in self.loaded:
            return ('i', (-1,))
        self.next_id += 1
        with open(path) as fh:
            self.loaded[name] = (self.next_id, fh.read())
        return ('i', (self.next_id,))

    def unload(self, msg):
        name = msg.body[0]
        self.unloaded.append(name)
        return ('b', (self.loaded.pop(name, None) is not None,))

    def run(self, sid):
        for name, (i, src) in self.loaded.items():
            if i == sid:
                threading.Thread(target=self._execute, args=(name, src), daemon=True).start()

    def _execute(self, name, src):
        call = lambda member, sig, body: self.conn.call(
            kwin.SERVICE_BASE, kwin.OBJECT_PATH, kwin.INTERFACE, member, sig, body)
        time.sleep(0.02)
        if 'cursor' in name:
            for k in range(3):
                call('Pos', 'ii', (100 + k, 200))
                time.sleep(0.01)
        elif 'screens' in name:
            request = re.search(r'"Screens", "([0-9a-f]+)"', src)[1]
            call('Screens', 'ss', (request, json.dumps([{"name": "DP-1", "x": 0, "y": 0, "w": 1920, "h": 1080, "scale": 1}]),))
        elif 'windows' in name:
            call('Windows', 's', (json.dumps([{"id": "{a}", "title": "T", "cls": "c", "x": 1, "y": 2, "w": 3, "h": 4}]),))

    def close(self):
        self.conn.close()


class KWinBridgeTests(DBusTestCase):
    def setUp(self):
        kwin._bridge = None
        kwin._tracker = None
        self.fake = FakeKWin()
        self.addCleanup(self.fake.close)

    def tearDown(self):
        if kwin._bridge:
            kwin._bridge.close()
        kwin._bridge = None
        kwin._tracker = None

    def test_queries(self):
        bridge = kwin.get_bridge()
        self.assertIsNotNone(bridge, kwin.bridge_error())
        self.assertEqual(bridge.cursor_once(), (100, 200))
        self.assertEqual(bridge.screens()[0]['w'], 1920)
        self.assertEqual(bridge.windows()[0]['title'], 'T')
        # one-shot scripts are always unloaded again
        self.assertIn('pytinytask-cursor-once', self.fake.unloaded)

    def test_private_script_directories_are_distinct_and_removed(self):
        first, second = kwin.KWinBridge(), kwin.KWinBridge()
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        self.assertNotEqual(first.script_dir, second.script_dir)
        self.assertEqual(stat.S_IMODE(os.stat(first.script_dir).st_mode), 0o700)
        first.close()
        self.assertFalse(os.path.exists(first.script_dir))
        self.assertTrue(os.path.isdir(second.script_dir))

    def test_callbacks_follow_current_kwin_owner(self):
        bridge = kwin.get_bridge()
        other = minidbus.Connection()
        self.addCleanup(other.close)
        seen = []
        bridge.pos_callbacks.append(lambda x, y, _t: seen.append((x, y)))

        def pos(conn, x):
            conn.call(bridge.service, kwin.OBJECT_PATH, kwin.INTERFACE, 'Pos', 'ii', (x, 0))

        pos(other, 1)
        pos(self.fake.conn, 2)
        self.fake.conn.release_name('org.kde.KWin')
        self.assertTrue(other.request_name('org.kde.KWin'))
        pos(self.fake.conn, 3)
        pos(other, 4)
        self.assertEqual(seen, [(2, 0), (4, 0)])

    def test_overlapping_screens_receive_their_own_replies(self):
        bridge = kwin.get_bridge()
        first_ready, second_ready = threading.Event(), threading.Event()
        requests = []
        results = {}

        def capture_request(name, src):
            request = re.search(r'"Screens", "([0-9a-f]+)"', src)[1]
            requests.append((name, request))
            (first_ready if len(requests) == 1 else second_ready).set()

        self.fake._execute = capture_request
        first = threading.Thread(target=lambda: results.update(first=bridge.screens()), daemon=True)
        second = threading.Thread(target=lambda: results.update(second=bridge.screens()), daemon=True)
        first.start()
        self.assertTrue(first_ready.wait(1))
        second.start()
        self.assertTrue(second_ready.wait(1))
        for name, request in reversed(requests):
            self.fake.conn.call(bridge.service, kwin.OBJECT_PATH, kwin.INTERFACE,
                                'Screens', 'ss', (request, json.dumps([name])))
        first.join(2)
        second.join(2)
        self.assertEqual(results, {'first': [requests[0][0]], 'second': [requests[1][0]]})
        self.assertTrue(all(name in self.fake.unloaded for name, _ in requests))

    def test_tracker_lifecycle_and_script_content(self):
        tracker = kwin.get_tracker()
        seen = []
        tracker.listeners.append(lambda x, y, t: seen.append((x, y)))
        self.assertTrue(tracker.acquire(1.0))
        time.sleep(0.2)
        self.assertEqual(tracker.pos, (102, 200))
        self.assertEqual(seen, [(100, 200), (101, 200), (102, 200)])
        source = self.fake.loaded['pytinytask-cursor'][1]
        self.assertIn('workspace.cursorPosChanged.connect', source)
        self.assertIn('org.pytinytask.Bridge', source)
        tracker.release()
        time.sleep(0.1)
        self.assertEqual(self.fake.unloaded[-1], 'pytinytask-cursor')

    def test_unavailable_without_kwin(self):
        self.fake.close()
        kwin._bridge = None
        self.assertIsNone(kwin.get_bridge())
        self.assertIn('KWin', kwin.bridge_error())


if __name__ == '__main__':
    unittest.main()
