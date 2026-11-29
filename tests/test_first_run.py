import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import main as app_main
from linuxio import first_run


class FirstRunTests(unittest.TestCase):
    def test_build_input_rules_script_quotes_paths(self):
        script = first_run.build_input_rules_script()
        self.assertIn('70-pytinytask-uinput.rules', script)
        self.assertIn('pytinytask-uinput.conf', script)
        self.assertIn('udevadm control --reload-rules', script)

    def test_apply_input_rules_handles_success_and_cancel(self):
        with mock.patch.object(first_run.shutil, 'which', side_effect=lambda x: '/usr/bin/pkexec' if x == 'pkexec' else None):
            with mock.patch.object(first_run.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout='', stderr='')) as run_mock:
                ok, msg = first_run.apply_input_rules()
                self.assertTrue(ok)
                self.assertIn('configured', msg)
                self.assertEqual(run_mock.call_args[0][0][0], '/usr/bin/pkexec')

            with mock.patch.object(first_run.subprocess, 'run', return_value=mock.Mock(returncode=126, stdout='', stderr='')):
                ok, msg = first_run.apply_input_rules()
                self.assertFalse(ok)
                self.assertIn('cancelled', msg)

    def test_apply_input_rules_stages_readable_copies_for_elevation(self):
        """Root cannot read FUSE AppImage mounts, so the pkexec script must
        reference staged copies on a normal filesystem, never the bundle."""
        observed = {}

        def capture_script(cmd, **kwargs):
            script = cmd[3]
            staged_file = Path(script.split('install -m 0644 ')[1].split(' /etc/')[0])
            observed['dir'] = staged_file.parent
            observed['mode'] = staged_file.stat().st_mode & 0o777
            observed['exists_during_run'] = staged_file.is_file()
            return mock.Mock(returncode=0, stdout='', stderr='')

        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / 'packaging'
            pkg.mkdir()
            (pkg / '70-pytinytask-uinput.rules').write_text('RULE', encoding='utf-8')
            (pkg / 'pytinytask-uinput.conf').write_text('CONF', encoding='utf-8')
            with mock.patch.object(first_run.shutil, 'which', side_effect=lambda x: '/usr/bin/pkexec' if x == 'pkexec' else None), \
                 mock.patch.object(first_run.subprocess, 'run', side_effect=capture_script):
                ok, _ = first_run.apply_input_rules(pkg)
                self.assertTrue(ok)

        self.assertTrue(observed['exists_during_run'], 'staged rules must exist while pkexec runs')
        self.assertEqual(observed['mode'], 0o644)
        self.assertNotEqual(observed['dir'], pkg, 'files must be staged outside the (FUSE) source dir')
        self.assertFalse(observed['dir'].exists(), 'staging copies are cleaned up afterwards')

    def test_apply_input_rules_reports_missing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok, msg = first_run.apply_input_rules(Path(tmp))
            self.assertFalse(ok)
            self.assertIn('Missing packaging rule files', msg)

    def test_ensure_desktop_entry_uses_appimage_path_when_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {'XDG_DATA_HOME': tmp, 'APPIMAGE': '/home/user/PyTinyTask-x86_64.AppImage'}), \
                 mock.patch.object(first_run.shutil, 'which', return_value=None):
                dst = first_run.ensure_desktop_entry()
                self.assertTrue(dst.is_file())
                text = dst.read_text(encoding='utf-8')
                self.assertIn('Exec="/home/user/PyTinyTask-x86_64.AppImage"', text)
                self.assertIn('StartupWMClass=PyTinyTask', text)

    def test_check_setup_status_reports_needed_items(self):
        with mock.patch.object(first_run.system, 'input_problem', return_value='No permission'), \
             mock.patch.object(first_run.os.path, 'exists', return_value=False), \
             mock.patch.object(first_run.compositor, 'is_gnome', return_value=True), \
             mock.patch.object(first_run.gnome, 'extension_installed', return_value=False), \
             mock.patch.object(first_run.gnome, 'extension_enabled', return_value=None), \
             mock.patch.object(first_run.gnome, 'extension_outdated', return_value=False), \
             mock.patch.object(first_run.gnome, 'get_bridge', return_value=None):
            status = first_run.check_setup_status()
            self.assertTrue(status.needs_input_setup)
            self.assertTrue(status.needs_gnome_extension)
            self.assertTrue(status.needs_setup)

    def test_check_setup_status_flags_stale_but_active_extension(self):
        """The "it used to work" case: installed, ACTIVE for GNOME, older code.

        The bridge may still answer (old extension) while the app expects
        CaptureScreen, so this must count as needing setup."""
        with mock.patch.object(first_run.system, 'input_problem', return_value=None), \
             mock.patch.object(first_run.os.path, 'exists', return_value=True), \
             mock.patch.object(first_run.os, 'access', return_value=True), \
             mock.patch.object(first_run.compositor, 'is_gnome', return_value=True), \
             mock.patch.object(first_run.gnome, 'extension_installed', return_value=True), \
             mock.patch.object(first_run.gnome, 'extension_enabled', return_value=True), \
             mock.patch.object(first_run.gnome, 'extension_outdated', return_value=True), \
             mock.patch.object(first_run.gnome, 'get_bridge', return_value=mock.Mock()):
            status = first_run.check_setup_status()
            self.assertTrue(status.gnome_bridge_active)
            self.assertTrue(status.gnome_extension_outdated)
            self.assertTrue(status.needs_gnome_extension)
            self.assertTrue(status.needs_setup)

    def test_install_gnome_extension_repairs_stale_install(self):
        """A stale install is updated in place and the user is told to relogin."""
        with mock.patch.object(first_run.gnome, 'extension_installed', return_value=True), \
             mock.patch.object(first_run.gnome, 'extension_outdated', return_value=True), \
             mock.patch.object(first_run.gnome, 'capture_supported', return_value=False), \
             mock.patch.object(first_run.gnome, 'extension_enabled', return_value=True), \
             mock.patch.object(first_run.gnome, 'install_extension') as install:
            ok, msg = first_run.install_gnome_extension()
        self.assertTrue(ok)
        self.assertIn('updated', msg.lower())
        self.assertIn('log out and back in', msg.lower())
        install.assert_called_once_with(enable=True)

    def test_install_gnome_extension_current_on_disk_only_needs_relogin(self):
        """The file is already current but the Shell still runs the old one:
        nothing is reinstalled, and the message says so instead of claiming
        an update happened."""
        with mock.patch.object(first_run.gnome, 'extension_installed', return_value=True), \
             mock.patch.object(first_run.gnome, 'extension_outdated', return_value=False), \
             mock.patch.object(first_run.gnome, 'capture_supported', return_value=False), \
             mock.patch.object(first_run.gnome, 'extension_enabled', return_value=True), \
             mock.patch.object(first_run.gnome, 'install_extension') as install:
            ok, msg = first_run.install_gnome_extension()
        self.assertTrue(ok)
        install.assert_not_called()
        self.assertIn('already up to date', msg)
        self.assertIn('log out and back in', msg.lower())

    def test_current_extension_enable_failure_recommends_manual_enable(self):
        with mock.patch.object(first_run.gnome, 'extension_installed', return_value=True), \
             mock.patch.object(first_run.gnome, 'extension_outdated', return_value=False), \
             mock.patch.object(first_run.gnome, 'capture_supported', return_value=False), \
             mock.patch.object(first_run.gnome, 'extension_enabled', return_value=False), \
             mock.patch.object(first_run.gnome, 'install_extension', return_value='/extension'):
            ok, msg = first_run.install_gnome_extension()
        self.assertTrue(ok)
        self.assertIn('Installed GNOME extension to /extension', msg)
        self.assertIn('enable it from GNOME Extensions', msg)

    def test_capture_setup_problem_requests_update_when_disk_is_stale(self):
        with mock.patch.object(first_run.gnome, 'get_bridge'), \
             mock.patch.object(first_run.gnome, 'capture_supported', return_value=False), \
             mock.patch.object(first_run.gnome, 'extension_outdated', return_value=True):
            self.assertIn('Desktop Setup to update', first_run.gnome.capture_setup_problem())

    def test_capture_setup_problem_reports_stale_loaded_extension(self):
        """Startup health check: the bridge answers but lacks CaptureScreen,
        so the user is told to log out and back in (there is no button left)."""
        from linuxio import compositor
        with mock.patch.object(compositor, 'is_gnome', return_value=True), \
             mock.patch.object(first_run.gnome, 'get_bridge', return_value=mock.Mock()), \
             mock.patch.object(first_run.gnome, 'capture_supported', return_value=False), \
             mock.patch.object(first_run.gnome, 'extension_outdated', return_value=False):
            message = compositor.capture_setup_problem()
        self.assertIsNotNone(message)
        self.assertIn('log out and back in', message.lower())
        self.assertIn('footage', message.lower())

    def test_capture_setup_problem_is_silent_when_capture_works(self):
        from linuxio import compositor
        with mock.patch.object(compositor, 'is_gnome', return_value=True), \
             mock.patch.object(first_run.gnome, 'get_bridge', return_value=mock.Mock()), \
             mock.patch.object(first_run.gnome, 'capture_supported', return_value=True):
            self.assertIsNone(compositor.capture_setup_problem())
        with mock.patch.object(compositor, 'is_gnome', return_value=False):
            self.assertIsNone(compositor.capture_setup_problem())

    def test_resolve_runtime_workdir_uses_xdg_data_home_in_appimage(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {'APPIMAGE': '/tmp/fake.AppImage', 'XDG_DATA_HOME': tmp}, clear=False):
                os.environ.pop('PYTINYTASK_DATA_DIR', None)
                resolved = app_main._resolve_runtime_workdir()
                self.assertEqual(resolved, os.path.join(tmp, 'pytinytask'))
                self.assertTrue(os.path.isdir(resolved))

    def test_main_exports_app_and_data_env_vars(self):
        """main.py must export PYTINYTASK_APP_DIR and PYTINYTASK_DATA_DIR."""
        self.assertIn('PYTINYTASK_APP_DIR', os.environ)
        self.assertIn('PYTINYTASK_DATA_DIR', os.environ)
        self.assertTrue(os.path.isabs(os.environ['PYTINYTASK_APP_DIR']))
        self.assertTrue(os.path.isabs(os.environ['PYTINYTASK_DATA_DIR']))


if __name__ == '__main__':
    unittest.main()
