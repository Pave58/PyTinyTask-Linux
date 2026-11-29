import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from linuxio import compositor, doctor, gnome, minidbus
from utils import platform_utils

HAVE_DAEMON = shutil.which('dbus-daemon') is not None


class FakeGnomeShellBridge:
    """Implements org.pytinytask.GnomeBridge over a real session dbus-daemon."""

    def __init__(self):
        self.conn = minidbus.Connection()
        self.conn.request_name(gnome.BUS_NAME)
        self.feed_active = False
        self.activated = []
        self.maximized = []
        self.conn.export(gnome.OBJECT_PATH, gnome.INTERFACE, 'GetCursorPos',
                         lambda m: ('ii', (320, 480)))
        self.conn.export(gnome.OBJECT_PATH, gnome.INTERFACE, 'GetScreens',
                         lambda m: ('s', (json.dumps([
                             {'name': '0', 'x': 0, 'y': 0, 'w': 1920, 'h': 1080, 'scale': 1.0}
                         ]),)))
        self.conn.export(gnome.OBJECT_PATH, gnome.INTERFACE, 'GetWindows',
                         lambda m: ('s', (json.dumps([
                             {'id': '42', 'pid': 1234, 'title': 'Terminal', 'cls': 'ptyxis',
                              'x': 100, 'y': 50, 'w': 800, 'h': 600,
                              'client_x': 100, 'client_y': 50, 'client_w': 800, 'client_h': 600,
                              'area_x': 0, 'area_y': 32, 'area_w': 1920, 'area_h': 1048,
                              'full_screen': False, 'active': True}
                         ]),)))
        self.conn.export(gnome.OBJECT_PATH, gnome.INTERFACE, 'ActivateWindow', self._activate)
        self.conn.export(gnome.OBJECT_PATH, gnome.INTERFACE, 'MaximizeWindow', self._maximize)
        self.conn.export(gnome.OBJECT_PATH, gnome.INTERFACE, 'StartCursorFeed', self._start_feed)
        self.conn.export(gnome.OBJECT_PATH, gnome.INTERFACE, 'StopCursorFeed', self._stop_feed)

    def _activate(self, msg):
        self.activated.append(msg.body[0])
        return ('b', (True,))

    def _maximize(self, msg):
        self.maximized.append(msg.body[0])
        return ('b', (True,))

    def _start_feed(self, msg):
        self.feed_active = True
        threading.Thread(target=self._emit_samples, daemon=True).start()
        return ('b', (True,))

    def _stop_feed(self, _msg):
        self.feed_active = False
        return ('b', (True,))

    def _emit_samples(self):
        time.sleep(0.02)
        for dx in range(3):
            if not self.feed_active:
                break
            pkt = minidbus._build(
                minidbus.SIGNAL,
                self.conn._next_serial(),
                path=gnome.OBJECT_PATH,
                interface=gnome.INTERFACE,
                member='CursorPos',
                signature='ii',
                body=(400 + dx, 500),
            )
            self.conn._send(pkt)
            time.sleep(0.01)

    def close(self):
        self.feed_active = False
        self.conn.close()


@unittest.skipUnless(HAVE_DAEMON, 'dbus-daemon not installed')
class GnomeBridgeTests(unittest.TestCase):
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

    def setUp(self):
        gnome._bridge = None
        gnome._tracker = None
        gnome._bridge_error = None
        self.fake = FakeGnomeShellBridge()
        self.addCleanup(self.fake.close)

    def tearDown(self):
        if gnome._bridge:
            gnome._bridge.close()
        gnome._bridge = None
        gnome._tracker = None
        gnome._bridge_error = None

    def test_queries_and_window_actions(self):
        bridge = gnome.get_bridge()
        self.assertIsNotNone(bridge, gnome.bridge_error())
        self.assertEqual(bridge.cursor_once(), (320, 480))
        self.assertEqual(bridge.screens()[0]['w'], 1920)
        self.assertEqual(bridge.windows()[0]['title'], 'Terminal')
        bridge.activate_window('42')
        bridge.maximize_window('42')
        self.assertEqual(self.fake.activated, ['42'])
        self.assertEqual(self.fake.maximized, ['42'])

    def test_tracker_lifecycle_and_refcount(self):
        tracker = gnome.get_tracker()
        self.assertIsNotNone(tracker)
        seen = []
        tracker.listeners.append(lambda x, y, _t: seen.append((x, y)))
        self.assertTrue(tracker.acquire(1.0))
        self.assertTrue(tracker.acquire(1.0))
        time.sleep(0.15)
        self.assertEqual(tracker.pos, (402, 500))
        self.assertEqual(seen, [(400, 500), (401, 500), (402, 500)])
        tracker.release()
        self.assertTrue(tracker.running)
        tracker.release()
        self.assertFalse(tracker.running)
        self.assertFalse(self.fake.feed_active)

    def test_cursor_signals_follow_current_bridge_owner(self):
        bridge = gnome.get_bridge()
        bridge._ensure_match()
        successor = minidbus.Connection()
        self.addCleanup(successor.close)
        seen = []
        bridge.pos_callbacks.append(lambda x, y, _t: seen.append((x, y)))

        def emit(conn, x):
            # Directed signals reach the client even without its match rule.
            conn._send(minidbus._build(
                minidbus.SIGNAL, conn._next_serial(), path=gnome.OBJECT_PATH,
                interface=gnome.INTERFACE, member='CursorPos',
                destination=bridge.conn.unique_name, signature='ii', body=(x, 0)))
            conn.call(bridge.conn.unique_name, gnome.OBJECT_PATH,
                      'org.freedesktop.DBus.Peer', 'Ping')

        emit(successor, 1)
        emit(self.fake.conn, 2)
        self.fake.conn.release_name(gnome.BUS_NAME)
        self.assertTrue(successor.request_name(gnome.BUS_NAME))
        emit(self.fake.conn, 3)
        emit(successor, 4)
        self.assertEqual(seen, [(2, 0), (4, 0)])

    def test_unavailable_reports_missing_extension(self):
        self.fake.close()
        gnome._bridge = None
        with mock.patch.object(gnome, 'extension_installed', return_value=False):
            self.assertIsNone(gnome.get_bridge())
        self.assertIn('not installed', gnome.bridge_error())


class ExtensionStateParsingTests(unittest.TestCase):
    """gnome-extensions reports states like 'INACTIVE' whose substrings
    ('ACTIVE') must not flip the enabled verdict."""

    def run_info(self, state_token):
        with mock.patch.object(gnome.shutil, 'which', return_value='/usr/bin/gnome-extensions'), \
             mock.patch.object(gnome.subprocess, 'run',
                               return_value=mock.Mock(returncode=0, stdout=f"State: {state_token}\n", stderr='')):
            return gnome.extension_enabled(), gnome.extension_state()

    def test_active_and_enabled_are_true(self):
        enabled, state = self.run_info('ACTIVE')
        self.assertEqual(state, 'ACTIVE')
        self.assertTrue(enabled)

    def test_inactive_is_not_enabled(self):
        enabled, state = self.run_info('INACTIVE')
        self.assertEqual(state, 'INACTIVE')
        self.assertFalse(enabled)

    def test_incompatible_is_not_enabled(self):
        enabled, state = self.run_info('INCOMPATIBLE')
        self.assertEqual(state, 'INCOMPATIBLE')
        self.assertFalse(enabled)

    def test_error_and_out_of_date_are_not_enabled(self):
        for token in ('ERROR', 'OUT_OF_DATE', 'DISABLED', 'UNINSTALLED'):
            enabled, state = self.run_info(token)
            self.assertEqual(state, token)
            self.assertFalse(enabled)

    def test_enabled_case_insensitive(self):
        enabled, state = self.run_info('Enabled')
        self.assertEqual(state, 'ENABLED')
        self.assertTrue(enabled)

    def test_unknown_state_returns_none(self):
        enabled, state = self.run_info('SOMETHING_ELSE')
        self.assertEqual(state, 'SOMETHING_ELSE')
        self.assertIsNone(enabled)


class ExtensionInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        data_home = Path(self.tmp.name)
        self.src = data_home / 'packaging' / 'gnome-extension' / gnome.EXTENSION_UUID
        self.src.mkdir(parents=True)
        (self.src / 'extension.js').write_text('// js', encoding='utf-8')
        (self.src / 'metadata.json').write_text(json.dumps({
            'uuid': gnome.EXTENSION_UUID,
            'shell-version': ['45'],
        }), encoding='utf-8')
        self.dst = data_home / 'gnome-shell' / 'extensions' / gnome.EXTENSION_UUID
        # extension_source_dir/extension_install_dir derive from __file__ and
        # XDG_DATA_HOME; point both at the sandbox.
        env = {'XDG_DATA_HOME': str(data_home)}
        self._env = mock.patch.dict(gnome.os.environ, env)
        self._env.start()
        self.addCleanup(self._env.stop)
        self._src_patch = mock.patch.object(
            gnome, 'extension_source_dir', return_value=self.src)
        self._src_patch.start()
        self.addCleanup(self._src_patch.stop)
        self._dst_patch = mock.patch.object(
            gnome, 'extension_install_dir', return_value=self.dst)
        self._dst_patch.start()
        self.addCleanup(self._dst_patch.stop)
        # no gnome-shell binary in the sandbox
        self._shell_patch = mock.patch.object(gnome.shutil, 'which', return_value=None)
        self._shell_patch.start()
        self.addCleanup(self._shell_patch.stop)

    def test_install_copies_extension(self):
        dst = gnome.install_extension(enable=False)
        self.assertTrue((dst / 'extension.js').is_file())
        self.assertTrue((dst / 'metadata.json').is_file())

    def test_outdated_detects_stale_install_but_not_missing_or_current(self):
        # Missing install is "not installed", never "outdated".
        self.assertFalse(gnome.extension_outdated())
        gnome.install_extension(enable=False)
        self.assertFalse(gnome.extension_outdated())
        # A leftover from a previous app version: same file name, older code.
        (self.dst / 'extension.js').write_text('// old version without CaptureScreen', encoding='utf-8')
        self.assertTrue(gnome.extension_outdated())

    def test_repair_overwrites_stale_install_and_asks_for_login(self):
        gnome.install_extension(enable=False)
        (self.dst / 'extension.js').write_text('// old version', encoding='utf-8')
        self.assertTrue(gnome.extension_outdated())
        with mock.patch.object(gnome, 'install_extension', wraps=gnome.install_extension) as inst:
            ok, message = gnome.repair_extension()
        self.assertTrue(ok)
        self.assertFalse(gnome.extension_outdated())
        inst.assert_called_once_with(enable=True)
        self.assertIn('log out and back in', message.lower())

    def test_bridge_error_names_stale_install(self):
        """The "it used to work" report: ACTIVE per GNOME, yet no bus name."""
        gnome._bridge = None
        gnome._tracker = None
        self.addCleanup(setattr, gnome, '_bridge', None)
        self.addCleanup(setattr, gnome, '_tracker', None)
        gnome.install_extension(enable=False)
        (self.dst / 'extension.js').write_text('// old', encoding='utf-8')
        conn = mock.Mock()
        conn.available.return_value = False
        with mock.patch.object(gnome, 'extension_state', return_value='ACTIVE'), \
             mock.patch.object(gnome, 'extension_enabled', return_value=True), \
             mock.patch.object(gnome, 'GnomeBridge', return_value=conn):
            self.assertIsNone(gnome.get_bridge())
        self.assertIn('older', gnome.bridge_error())
        self.assertIn('Desktop Setup', gnome.bridge_error())

    def test_install_patches_metadata_with_host_shell_version(self):
        with mock.patch.object(gnome, 'shell_version_major', return_value=51):
            gnome.install_extension(enable=False)
        versions = json.loads((self.dst / 'metadata.json').read_text(encoding='utf-8'))['shell-version']
        self.assertIn('45', versions)
        self.assertIn('51', versions)

    def test_install_keeps_existing_host_version(self):
        with mock.patch.object(gnome, 'shell_version_major', return_value=45):
            gnome.install_extension(enable=False)
        versions = json.loads((self.dst / 'metadata.json').read_text(encoding='utf-8'))['shell-version']
        self.assertEqual(versions, ['45'])

    def test_install_without_detectable_version_keeps_metadata(self):
        with mock.patch.object(gnome, 'shell_version_major', return_value=None):
            gnome.install_extension(enable=False)
        versions = json.loads((self.dst / 'metadata.json').read_text(encoding='utf-8'))['shell-version']
        self.assertEqual(versions, ['45'])


class CompositorDispatchTests(unittest.TestCase):
    def test_desktop_kind_detection(self):
        with mock.patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'GNOME', 'XDG_SESSION_DESKTOP': 'gnome'}):
            self.assertEqual(compositor.desktop_kind(), 'gnome')
            self.assertTrue(compositor.is_gnome())
            self.assertFalse(compositor.is_kde())
        with mock.patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'ubuntu:GNOME', 'XDG_SESSION_DESKTOP': 'ubuntu'}):
            self.assertEqual(compositor.desktop_kind(), 'gnome')
        with mock.patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'KDE', 'XDG_SESSION_DESKTOP': 'plasma'}):
            self.assertEqual(compositor.desktop_kind(), 'kde')
            self.assertTrue(compositor.is_kde())
            self.assertFalse(compositor.is_gnome())

    def test_platform_utils_uses_gnome_bridge_when_on_gnome(self):
        fake_bridge = mock.Mock()
        fake_bridge.windows.return_value = [
            {'id': '9', 'title': 'Files', 'cls': 'org.gnome.Nautilus', 'x': 10, 'y': 20, 'w': 600, 'h': 400}
        ]
        with mock.patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'GNOME', 'XDG_SESSION_DESKTOP': 'gnome'}), \
             mock.patch.object(gnome, 'get_bridge', return_value=fake_bridge):
            self.assertEqual(platform_utils.get_open_windows(), [('9', 'Files')])
            self.assertEqual(platform_utils.get_window_rect('9'), (10, 20, 610, 420))
            self.assertEqual(platform_utils.window_id_at_point(50, 50), '9')

    def test_doctor_dispatches_to_gnome_on_gnome_session(self):
        saved = dict(doctor._results)
        doctor._results.update(ok=0, warn=0, fail=0)
        try:
            output = io.StringIO()
            with mock.patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'GNOME', 'XDG_SESSION_DESKTOP': 'gnome'}), \
                 mock.patch.object(gnome, 'extension_installed', return_value=False), \
                 mock.patch.object(gnome, 'get_bridge', return_value=None), \
                 mock.patch.object(gnome, 'bridge_error', return_value='extension missing'), \
                 contextlib.redirect_stdout(output):
                doctor.check_compositor()
            text = output.getvalue()
            self.assertIn('GNOME bridge extension', text)
            self.assertIn('GNOME bridge unavailable', text)
        finally:
            doctor._results.update(saved)

    def test_bundled_gnome_extension_files_are_valid(self):
        ext_dir = gnome.extension_source_dir()
        meta_path = ext_dir / 'metadata.json'
        js_path = ext_dir / 'extension.js'
        self.assertTrue(meta_path.is_file())
        self.assertTrue(js_path.is_file())
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        self.assertEqual(meta['uuid'], gnome.EXTENSION_UUID)
        self.assertIn('45', meta['shell-version'])
        # Arch/CachyOS ships the current GNOME Shell; the list must cover it.
        self.assertIn('50', meta['shell-version'])
        self.assertIn('51', meta['shell-version'])
        node = shutil.which('node')
        if node:
            res = subprocess.run([node, '--check', str(js_path)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_doctor_check_screen_uses_gnome_tools_on_gnome(self):
        saved = dict(doctor._results)
        doctor._results.update(ok=0, warn=0, fail=0)
        try:
            output = io.StringIO()
            with mock.patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'GNOME', 'XDG_SESSION_DESKTOP': 'gnome'}), \
                 mock.patch('linuxio.screen.get_virtual_screen_rect', return_value=(0, 0, 1920, 1080)), \
                 mock.patch('linuxio.screen.grab', return_value=mock.Mock(size=(1920, 1080))), \
                 mock.patch('linuxio.screen.capture_method', return_value='portal'), \
                 mock.patch.object(doctor.shutil, 'which', side_effect=lambda t: '/usr/bin/busctl' if t == 'busctl' else None), \
                 contextlib.redirect_stdout(output):
                doctor.check_screen()
            text = output.getvalue()
            self.assertIn('busctl found', text)
            self.assertNotIn('spectacle', text)
            self.assertNotIn('kscreen-doctor', text)
        finally:
            doctor._results.update(saved)


if __name__ == '__main__':
    unittest.main()
