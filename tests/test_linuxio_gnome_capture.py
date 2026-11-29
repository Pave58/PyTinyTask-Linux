import io
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from linuxio import minidbus, screen

HAVE_DAEMON = shutil.which('dbus-daemon') is not None


@unittest.skipUnless(HAVE_DAEMON, 'dbus-daemon not installed')
class GNOMECaptureTests(unittest.TestCase):
    """The GNOME capture path must never trigger the Shell's flash effect."""

    @classmethod
    def setUpClass(cls):
        cls.daemon = subprocess.Popen(
            ['dbus-daemon', '--session', '--nofork', '--print-address=1'],
            stdout=subprocess.PIPE, text=True)
        # Register cleanup before reading: a failed preparation must not leak
        # the daemon or hang the whole test run.
        cls.addClassCleanup(cls._stop_daemon)
        cls.address = cls._read_address(cls.daemon)
        if not cls.address:
            raise unittest.SkipTest('dbus-daemon did not publish an address')
        cls.tmp = tempfile.mkdtemp(prefix='pytinytask-gnome-capture-')
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)

    @staticmethod
    def _read_address(proc, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.0, deadline - time.monotonic())
            ready, _, _ = select.select([proc.stdout], [], [], remaining)
            if not ready:
                break
            line = proc.stdout.readline()
            if line:
                return line.strip()
            break
        return ''

    @classmethod
    def _stop_daemon(cls):
        if cls.daemon.poll() is None:
            cls.daemon.terminate()
            try:
                cls.daemon.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cls.daemon.kill()
                cls.daemon.wait()

    def setUp(self):
        self._bus = os.environ.get('DBUS_SESSION_BUS_ADDRESS')
        os.environ['DBUS_SESSION_BUS_ADDRESS'] = self.address
        self._impls = screen._IMPLS.copy()
        self._method = screen._last_method
        self._tmp_path = screen._tmp_path
        self._methods = dict(screen._methods_tried)
        screen._methods_tried.clear()
        # Keep every screenshot inside the test directory so leaks are visible.
        screen._tmp_path = lambda ext='.png': os.path.join(self.tmp, 'shot' + ext)

    def tearDown(self):
        if self._bus is None:
            os.environ.pop('DBUS_SESSION_BUS_ADDRESS', None)
        else:
            os.environ['DBUS_SESSION_BUS_ADDRESS'] = self._bus
        screen._IMPLS.clear()
        screen._IMPLS.update(self._impls)
        screen._last_method = self._method
        screen._tmp_path = self._tmp_path
        screen._methods_tried.clear()
        screen._methods_tried.update(self._methods)

    def _serve_shell(self, reply):
        """Export a fake ``org.gnome.Shell.Screenshot`` and record its calls."""
        server = minidbus.Connection()
        self.addCleanup(server.close)
        self.assertTrue(server.request_name('org.gnome.Shell.Screenshot'))
        calls = []

        def screenshot(msg):
            calls.append(tuple(msg.body))
            _include_cursor, _flash, filename = msg.body
            with open(filename, 'wb') as handle:
                handle.write(reply)
            return ('bs', (True, filename))

        server.export('/org/gnome/Shell/Screenshot', 'org.gnome.Shell.Screenshot',
                      'Screenshot', screenshot)
        return calls

    def _png_bytes(self):
        import io
        from PIL import Image
        buffer = io.BytesIO()
        Image.new('RGB', (16, 9), (1, 2, 3)).save(buffer, 'PNG')
        return buffer.getvalue()

    @staticmethod
    def _pillow_has_xcb():
        try:
            from PIL import Image
            return bool(Image.core.HAVE_XCB)
        except Exception:
            return False

    def _serve_bridge_extension(self, png):
        """Export a fake org.pytinytask.GnomeBridge with CaptureScreen."""
        from linuxio import gnome
        server = minidbus.Connection()
        self.addCleanup(server.close)
        self.assertTrue(server.request_name(gnome.BUS_NAME))
        tmp = self.tmp

        def capture(msg):
            include_cursor = msg.body[0]
            self.assertIs(include_cursor, False)
            path = os.path.join(tmp, 'bridge-capture.png')
            with open(path, 'wb') as handle:
                handle.write(png)
            return ('bs', (True, path))

        server.export(gnome.OBJECT_PATH, gnome.INTERFACE,
                      'CaptureScreen', capture)
        return server

    def test_gnome_bridge_capture_returns_image(self):
        png = self._png_bytes()
        self._serve_bridge_extension(png)
        image = screen._grab_gnome_bridge()
        self.assertIsNotNone(image)
        self.assertEqual(image.size, (16, 9))
        self.assertEqual(image.getpixel((0, 0)), (1, 2, 3))

    def test_gnome_bridge_capture_failure_reports_reason(self):
        self._serve_bridge_extension(self._png_bytes())
        # A bridge whose capture fails (extension older than the protocol)
        # must surface the reason instead of returning a bare None.
        from linuxio import gnome as gnome_mod
        with mock.patch.object(gnome_mod.GnomeBridge, 'capture_screen',
                               return_value=None):
            self.assertIsNone(screen._grab_gnome_bridge())
        self.assertIn('bridge capture failed', screen._methods_tried['gnome_bridge'])

    def test_gnome_shell_capture_disables_flash_and_cleans_up(self):
        from PIL import Image
        import io
        buffer = io.BytesIO()
        Image.new('RGB', (16, 9), (1, 2, 3)).save(buffer, 'PNG')
        calls = self._serve_shell(buffer.getvalue())

        image = screen._grab_gnome_shell()

        self.assertIsNotNone(image)
        self.assertEqual(image.size, (16, 9))
        # (include_cursor, flash, filename): the flash is the second argument.
        self.assertEqual(len(calls), 1)
        self.assertIs(calls[0][0], False)
        self.assertIs(calls[0][1], False)
        self.assertEqual(os.listdir(self.tmp), [])

    def test_gnome_shell_capture_is_preferred_over_flashing_cli_on_gnome(self):
        for key in ('XDG_CURRENT_DESKTOP', 'XDG_SESSION_DESKTOP', 'XDG_SESSION_TYPE',
                    'PYTINYTASK_CAPTURE', 'SWAYSOCK'):
            self._env(key, None)
        os.environ['XDG_CURRENT_DESKTOP'] = 'GNOME'
        os.environ['XDG_SESSION_TYPE'] = 'wayland'
        screen._last_method = None
        with mock.patch.object(screen.shutil, 'which', return_value='/usr/bin/gnome-screenshot'):
            order = screen._method_order()
        # Only the extension runs inside the Shell process; everything else is
        # either denied by the Shell's caller allowlist or flashes. PipeWire
        # ScreenCast would keep GNOME's screen-sharing indicator up, so it is
        # not an automatic path either.
        self.assertEqual(order, ['gnome_bridge'])

    def test_gnome_capture_chain_never_reaches_flashing_cli(self):
        """Reproduces the real Shell behaviour: the allowlist denies the app,
        the Shell Screenshot D-Bus call fails, and the chain must give up
        instead of falling through to the always-flashing gnome-screenshot."""
        for key in ('XDG_CURRENT_DESKTOP', 'XDG_SESSION_DESKTOP', 'XDG_SESSION_TYPE',
                    'PYTINYTASK_CAPTURE', 'SWAYSOCK'):
            self._env(key, None)
        os.environ['XDG_CURRENT_DESKTOP'] = 'GNOME'
        os.environ['XDG_SESSION_TYPE'] = 'wayland'
        screen._last_method = None
        screen._backoff.clear()
        self.addCleanup(screen._backoff.clear)
        # No bridge extension — the only automatic GNOME path is gone, so the
        # chain must give up without touching flashing or screen-sharing
        # backends.
        from linuxio import gnome as gnome_mod
        with mock.patch.object(gnome_mod, 'get_bridge', return_value=None), \
             mock.patch.object(gnome_mod, 'bridge_error', return_value='extension missing'), \
             mock.patch.dict(screen._IMPLS, {
                 'gnome_shell': lambda: (_ for _ in ()).throw(AssertionError('never tried')),
                 'pipewire': lambda: (_ for _ in ()).throw(AssertionError('never tried')),
                 'portal': lambda: (_ for _ in ()).throw(AssertionError('never tried')),
                 'grim': lambda: (_ for _ in ()).throw(AssertionError('never tried')),
             }):
            self.assertIsNone(screen._grab_full())
        self.assertIn('gnome_bridge', screen._methods_tried)
        self.assertNotIn('gnome_shell', screen._methods_tried)

    def test_gnome_bridge_stale_extension_is_reported_and_latched(self):
        """The Shell keeps the previously imported extension.js for the whole
        session, so a bridge can answer D-Bus while lacking CaptureScreen.
        That must be reported as 'log out and back in' (not as a capture
        failure) and latched so the per-frame loop stops asking."""
        from linuxio import gnome as gnome_mod
        screen._backoff.clear()
        self.addCleanup(screen._backoff.clear)
        stale = gnome_mod.BridgeMethodMissing(
            'the GNOME extension loaded in this session has no CaptureScreen method '
            '(an older version is still loaded; log out and back in)')
        bridge = mock.Mock()
        bridge.capture_screen.side_effect = stale
        try:
            with mock.patch.object(gnome_mod, 'get_bridge', return_value=bridge):
                self.assertIsNone(screen._grab_gnome_bridge())
                self.assertIn('CaptureScreen', screen._methods_tried['gnome_bridge'])
                self.assertIn('log out and back in', screen._methods_tried['gnome_bridge'])
                # Latched: a second frame must not hit D-Bus again.
                self.assertFalse(gnome_mod.capture_supported())
                self.assertIsNone(screen._grab_gnome_bridge())
                self.assertEqual(bridge.capture_screen.call_count, 1)
        finally:
            gnome_mod._capture_supported = True

    def test_gnome_bridge_capture_is_used_first(self):
        png = self._png_bytes()
        from PIL import Image as PILImage
        bridge = mock.Mock()
        bridge.capture_screen.return_value = PILImage.open(io.BytesIO(png))
        from linuxio import gnome as gnome_mod
        try:
            with mock.patch.object(gnome_mod, 'get_bridge', return_value=bridge):
                self.assertIsNotNone(screen._grab_gnome_bridge())
            bridge.capture_screen.assert_called_once_with()
            self.assertEqual(screen.capture_method(), None)  # set only by _grab_full
        finally:
            gnome_mod._capture_supported = True

    def test_gnome_bridge_capture_without_extension_returns_none(self):
        from linuxio import gnome as gnome_mod
        with mock.patch.object(gnome_mod, 'get_bridge', return_value=None), \
             mock.patch.object(gnome_mod, 'bridge_error', return_value='extension missing'):
            self.assertIsNone(screen._grab_gnome_bridge())
        self.assertIn('gnome_bridge', screen._methods_tried)

    def test_pipewire_denial_is_latched(self):
        from linuxio import pipewire_capture
        screen._backoff.clear()
        self.addCleanup(screen._backoff.clear)
        with mock.patch.object(pipewire_capture, '_denied', False), \
             mock.patch.object(pipewire_capture.PipeWireScreenCast, 'start',
                               return_value=False):
            self.assertIsNone(screen._IMPLS['pipewire']())
            self.assertTrue(pipewire_capture.deny_latched())
            # Second call never touches the portal again.
            self.assertIsNone(screen._IMPLS['pipewire']())

    def test_pipewire_stream_geometry_must_match_desktop(self):
        from linuxio import pipewire_capture
        from PIL import Image as PILImage
        screen._backoff.clear()
        self.addCleanup(screen._backoff.clear)
        frames = [PILImage.new('RGB', (800, 600)),   # matches the fake desktop
                  PILImage.new('RGB', (1600, 1200)), # 2x physical for one monitor
                  PILImage.new('RGB', (500, 400))]   # wrong shape: rejected
        with mock.patch.object(screen, 'get_virtual_screen_rect',
                               return_value=(0, 0, 800, 600)), \
             mock.patch.object(pipewire_capture, 'grab',
                               side_effect=lambda: frames.pop(0)):
            self.assertEqual(screen._IMPLS['pipewire']().size, (800, 600))
            self.assertEqual(screen._IMPLS['pipewire']().size, (1600, 1200))
            self.assertIsNone(screen._IMPLS['pipewire']())
            self.assertIn('pipewire', screen._methods_tried)

    def test_gnome_shell_capture_returns_none_when_shell_is_missing(self):
        self.assertIsNone(screen._grab_gnome_shell())
        self.assertEqual(os.listdir(self.tmp), [])

    def _env(self, key, value):
        saved = os.environ.get(key)
        self.addCleanup(self._restore_env, key, saved)
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

    def _restore_env(self, key, saved):
        if saved is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = saved


if __name__ == '__main__':
    unittest.main()
