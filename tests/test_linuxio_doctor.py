import contextlib
import io
import os
import types
import unittest
from unittest import mock

from linuxio import doctor, uinput


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.saved_results = dict(doctor._results)
        doctor._results.update(ok=0, warn=0, fail=0)

    def tearDown(self):
        doctor._results.update(self.saved_results)

    def test_main_closes_injector_when_pointer_probe_raises(self):
        inj = mock.Mock()
        inj.move_absolute.side_effect = OSError('pointer probe failed')
        with mock.patch.multiple(
            doctor, check_session=mock.DEFAULT, check_evdev=mock.DEFAULT,
            check_uinput=mock.DEFAULT, check_compositor=mock.DEFAULT, check_screen=mock.DEFAULT,
            check_layout=mock.DEFAULT, check_isolated_playback=mock.DEFAULT,
        ) as checks, mock.patch('linuxio.screen.get_virtual_screen_rect', return_value=(0, 0, 100, 100)), \
             contextlib.redirect_stdout(io.StringIO()):
            checks['check_uinput'].return_value = inj
            with self.assertRaisesRegex(OSError, 'pointer probe failed'):
                doctor.main(['--test-input'])
        inj.close.assert_called_once_with()

    def test_check_uinput_reports_missing_device(self):
        output = io.StringIO()
        with mock.patch.object(doctor.os.path, 'exists', return_value=False), \
             contextlib.redirect_stdout(output):
            result = doctor.check_uinput()

        self.assertIsNone(result)
        self.assertEqual(doctor._results['fail'], 1)
        self.assertIn('/dev/uinput missing', output.getvalue())

    def test_check_uinput_reports_unwritable_device(self):
        output = io.StringIO()
        with mock.patch.object(doctor.os.path, 'exists', return_value=True), \
             mock.patch.object(doctor.os, 'access', return_value=False), \
             contextlib.redirect_stdout(output):
            result = doctor.check_uinput()

        self.assertIsNone(result)
        self.assertEqual(doctor._results['fail'], 1)
        self.assertIn('/dev/uinput not writable', output.getvalue())
        self.assertIn('install.sh', output.getvalue())

    def test_check_uinput_reports_injector_error(self):
        output = io.StringIO()
        with mock.patch.object(doctor.os.path, 'exists', return_value=True), \
             mock.patch.object(doctor.os, 'access', return_value=True), \
             mock.patch.object(uinput, 'Injector', side_effect=uinput.UInputError('boom')), \
             contextlib.redirect_stdout(output):
            result = doctor.check_uinput()

        self.assertIsNone(result)
        self.assertEqual(doctor._results['fail'], 1)
        self.assertIn('Could not create the virtual device', output.getvalue())
        self.assertIn('boom', output.getvalue())

    def test_check_uinput_succeeds_when_writable_and_injector_opens(self):
        fake_injector = object()
        output = io.StringIO()
        with mock.patch.object(doctor.os.path, 'exists', return_value=True), \
             mock.patch.object(doctor.os, 'access', return_value=True), \
             mock.patch.object(uinput, 'Injector', return_value=fake_injector), \
             contextlib.redirect_stdout(output):
            result = doctor.check_uinput()

        self.assertIs(result, fake_injector)
        self.assertEqual(doctor._results['ok'], 1)
        self.assertIn('Virtual input device created', output.getvalue())

    def test_check_session_flags_missing_display_and_non_wayland(self):
        output = io.StringIO()
        with mock.patch.dict(os.environ, {'XDG_SESSION_TYPE': 'x11', 'XDG_CURRENT_DESKTOP': 'KDE'}, clear=True), \
             contextlib.redirect_stdout(output):
            doctor.check_session()

        self.assertEqual(doctor._results['warn'], 1)
        self.assertEqual(doctor._results['fail'], 1)
        self.assertIn('Session: x11 / KDE', output.getvalue())
        self.assertIn('No DISPLAY', output.getvalue())

    def test_check_evdev_reports_unreadable_input_devices(self):
        fake_hub = types.SimpleNamespace(
            device_names=[],
            start=lambda: None,
            stop=lambda: None,
        )
        output = io.StringIO()
        with mock.patch('linuxio.evdev_input.InputHub', return_value=fake_hub), \
             mock.patch.object(doctor.time, 'sleep', return_value=None), \
             mock.patch.object(doctor.glob, 'glob', return_value=['/dev/input/event0']), \
             contextlib.redirect_stdout(output):
            doctor.check_evdev()

        self.assertEqual(doctor._results['fail'], 1)
        self.assertIn('No input device can be read', output.getvalue())
        self.assertIn('1 event nodes exist', output.getvalue())

    def test_check_kwin_fails_on_kde_and_warns_on_other_desktops(self):
        with mock.patch('linuxio.kwin.get_bridge', return_value=None), \
             mock.patch('linuxio.kwin.bridge_error', return_value='D-Bus session bus unavailable'):
            kde_out = io.StringIO()
            with mock.patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'KDE', 'XDG_SESSION_DESKTOP': 'plasma'}, clear=False), \
                 contextlib.redirect_stdout(kde_out):
                doctor.check_kwin()
            self.assertEqual(doctor._results['fail'], 1)
            self.assertIn('D-Bus session bus unavailable', kde_out.getvalue())

            doctor._results.update(ok=0, warn=0, fail=0)
            sway_out = io.StringIO()
            with mock.patch.dict(os.environ, {'XDG_CURRENT_DESKTOP': 'sway', 'XDG_SESSION_DESKTOP': 'sway'}, clear=False), \
                 contextlib.redirect_stdout(sway_out):
                doctor.check_kwin()
            self.assertEqual(doctor._results['warn'], 1)
            self.assertIn('KWin bridge unavailable', sway_out.getvalue())

    def test_check_screen_reports_screenshot_failure(self):
        output = io.StringIO()
        with mock.patch('linuxio.screen.get_virtual_screen_rect', return_value=(0, 0, 1920, 1080)), \
             mock.patch('linuxio.screen.grab', side_effect=RuntimeError('capture blocked')), \
             contextlib.redirect_stdout(output):
            doctor.check_screen()

        self.assertEqual(doctor._results['fail'], 1)
        self.assertIn('Screenshot failed', output.getvalue())
        self.assertIn('capture blocked', output.getvalue())

    def test_uinput_open_raises_actionable_errors(self):
        with mock.patch.object(uinput.os, 'open', side_effect=PermissionError('denied')):
            with self.assertRaises(uinput.UInputError) as ctx:
                uinput._open_uinput()
            self.assertIn('install.sh', str(ctx.exception))

        with mock.patch.object(uinput.os, 'open', side_effect=FileNotFoundError('missing')):
            with self.assertRaises(uinput.UInputError) as ctx:
                uinput._open_uinput()
            self.assertIn('uinput', str(ctx.exception).lower())

    def test_isolated_playback_diagnostic_matches_settings_option(self):
        output = io.StringIO()
        with mock.patch.object(doctor.shutil, 'which', return_value='/usr/bin/fake'), \
             mock.patch.object(doctor.os.path, 'isfile', return_value=True), \
             mock.patch.object(doctor.os, 'access', return_value=True), \
             contextlib.redirect_stdout(output):
            doctor.check_isolated_playback()

        self.assertIn('available in Settings', output.getvalue())
        self.assertIn('single macro only', output.getvalue())
        self.assertNotIn('not in the GUI yet', output.getvalue())

    def test_isolated_playback_diagnostic_lists_missing_setup(self):
        output = io.StringIO()
        with mock.patch.object(doctor.shutil, 'which', return_value=None), \
             mock.patch.object(doctor.os.path, 'isfile', return_value=False), \
             contextlib.redirect_stdout(output):
            doctor.check_isolated_playback()

        self.assertIn('Missing: sway, swaymsg, grim, compiled Wayland input helper', output.getvalue())
        self.assertIn('package manager', output.getvalue())


if __name__ == '__main__':
    unittest.main()
