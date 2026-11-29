"""Unit tests for Sway session wiring using fake compositor/helper processes.

These tests do not exercise a real Sway compositor, Wayland cursor, or pointer
constraint. Use the integration probes under ``tools/`` for those behaviors.
"""

import os
import pathlib
import stat
import tempfile
import textwrap
import threading
import time
import unittest

from linuxio.headless_sway import (
    HeadlessSwaySession,
    WaylandVirtualInputBackend,
    _find_sway_path,
)


def executable(path, content):
    path.write_text(textwrap.dedent(content), encoding='utf-8')
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


class WaylandVirtualInputBackendTests(unittest.TestCase):
    def test_private_sway_is_preferred_to_the_system_path(self):
        with tempfile.TemporaryDirectory(prefix='pytinytask-sway-path-test-') as temp:
            root = pathlib.Path(temp)
            data_home = root / 'data'
            custom_path = data_home / 'pytinytask' / 'sway' / 'install' / 'bin' / 'sway'
            custom_path.parent.mkdir(parents=True)
            custom = executable(custom_path, '#!/bin/sh\nexit 0\n')
            system_dir = root / 'system-bin'
            system_dir.mkdir()
            executable(system_dir / 'sway', '#!/bin/sh\nexit 0\n')
            self.assertEqual(_find_sway_path({
                'XDG_DATA_HOME': str(data_home), 'PATH': str(system_dir)
            }), custom)

    def test_missing_private_sway_falls_back_to_system_path(self):
        with tempfile.TemporaryDirectory(prefix='pytinytask-sway-path-test-') as temp:
            root = pathlib.Path(temp)
            system_dir = root / 'system-bin'
            system_dir.mkdir()
            system_sway = executable(system_dir / 'sway', '#!/bin/sh\nexit 0\n')
            self.assertEqual(_find_sway_path({
                'PATH': str(system_dir), 'XDG_DATA_HOME': str(root / 'data')
            }), system_sway)

    def test_input_methods_and_cleanup_send_isolated_protocol_commands(self):
        with tempfile.TemporaryDirectory(prefix='pytinytask-helper-test-') as temp:
            root = pathlib.Path(temp)
            log = root / 'commands.log'
            helper = executable(root / 'helper', f'''\
                #!/usr/bin/python3
                import os,sys
                with open(os.environ['COMMAND_LOG'],'a') as f: f.write('ENV='+os.environ.get('WAYLAND_DISPLAY','')+'\\n')
                print('READY',flush=True)
                for line in sys.stdin:
                    with open(os.environ['COMMAND_LOG'],'a') as f: f.write(line)
                    if line.strip() == 'Q': break
            ''')
            backend = WaylandVirtualInputBackend(
                str(root), 'wayland-7', width=640, height=480,
                env={'COMMAND_LOG': str(log)}, helper_path=helper,
            )
            backend.move_absolute(-2, 500)
            backend.move_relative(1.4, -2.6)
            backend.button('left', True)
            backend.scroll(dx=1, dy=-2)
            backend.key(30, True)
            backend.release_all()
            backend.close()

            self.assertEqual(log.read_text().splitlines(), [
                'ENV=wayland-7',
                'M 0 480',
                'R 1.400000 -2.600000',
                'B 272 1',
                'S 1 -2',
                'K 30 1',
                'K 30 0',
                'B 272 0',
                'Q',
            ])

    def test_unsupported_button_is_rejected(self):
        with self.assertRaises(ValueError):
            WaylandVirtualInputBackend._button_code('banana')

    def test_host_desktop_origin_maps_into_private_output(self):
        with tempfile.TemporaryDirectory(prefix='pytinytask-coordinate-test-') as temp:
            root = pathlib.Path(temp)
            helper = executable(root / 'helper', '''\
                #!/usr/bin/python3
                import sys
                print('READY',flush=True)
                for line in sys.stdin:
                    if line.strip() == 'Q': break
            ''')
            backend = WaylandVirtualInputBackend(
                temp, 'wayland-7', width=1920, height=1080,
                coordinate_origin=(-1920, -200), helper_path=helper,
            )
            try:
                self.assertEqual(backend.map_coordinates(-1810, 300), (110, 500))
            finally:
                backend.close()

    def test_close_waits_for_inflight_press_then_releases_before_quit(self):
        with tempfile.TemporaryDirectory(prefix='pytinytask-close-race-test-') as temp:
            root = pathlib.Path(temp)
            log = root / 'commands.log'
            helper = executable(root / 'helper', f'''\
                #!/usr/bin/python3
                import os,sys
                print('READY',flush=True)
                for line in sys.stdin:
                    with open(os.environ['COMMAND_LOG'],'a') as f: f.write(line)
                    if line.strip() == 'Q': break
            ''')
            backend = WaylandVirtualInputBackend(
                temp, 'wayland-7', helper_path=helper,
                env={'COMMAND_LOG': str(log)},
            )
            self.addCleanup(backend.close)
            command_written = threading.Event()
            allow_press_to_finish = threading.Event()
            close_finished = threading.Event()
            original_send_locked = backend._send_locked

            def block_after_press(command, *, allow_closing=False):
                original_send_locked(command, allow_closing=allow_closing)
                if command == 'K 30 1':
                    command_written.set()
                    allow_press_to_finish.wait(1.0)

            backend._send_locked = block_after_press
            press_thread = threading.Thread(target=lambda: backend.key(30, True), daemon=True)
            close_thread = threading.Thread(
                target=lambda: (backend.close(), close_finished.set()), daemon=True
            )
            press_thread.start()
            try:
                self.assertTrue(command_written.wait(1.0))
                close_thread.start()
                time.sleep(0.03)
                self.assertFalse(close_finished.is_set())
            finally:
                allow_press_to_finish.set()
            press_thread.join(1.0)
            close_thread.join(2.0)

            self.assertFalse(press_thread.is_alive())
            self.assertFalse(close_thread.is_alive())
            self.assertEqual(log.read_text().splitlines(), ['K 30 1', 'K 30 0', 'Q'])


class HeadlessSwaySessionTests(unittest.TestCase):
    def test_private_socket_is_discovered_and_apps_get_private_environment(self):
        with tempfile.TemporaryDirectory(prefix='pytinytask-session-test-') as temp:
            root = pathlib.Path(temp)
            sway = executable(root / 'fake-sway', '''\
                #!/usr/bin/python3
                import os,signal,socket,sys,time
                with open(os.environ['SWAY_CONFIG_LOG'],'w') as f: f.write(open(sys.argv[2]).read())
                path=os.path.join(os.environ['XDG_RUNTIME_DIR'],'wayland-99')
                sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);sock.bind(path)
                ipc=os.path.join(os.environ['XDG_RUNTIME_DIR'],'sway-ipc.test.sock')
                ipc_sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);ipc_sock.bind(ipc)
                signal.signal(signal.SIGTERM,lambda *_:sys.exit(0))
                while True: time.sleep(1)
            ''')
            helper = executable(root / 'fake-helper', '''\
                #!/usr/bin/python3
                import os,sys
                marker=os.environ.get('HELPER_START_LOG')
                if marker: open(marker,'w').write('started')
                print('READY',flush=True)
                for line in sys.stdin:
                    if line.strip() == 'Q': break
            ''')
            swaymsg = executable(root / 'fake-swaymsg', '''\
                #!/usr/bin/python3
                import json,os,shlex,subprocess,sys
                command=shlex.split(sys.argv[-1])
                assert command[:2] == ['exec','--no-startup-id']
                child_env=os.environ.copy();child_env['DISPLAY']=':99'
                subprocess.Popen(command[2:],env=child_env)
                print('[{"success": true}]')
            ''')
            session = HeadlessSwaySession(
                width=640, height=480, sway_path=sway, helper_path=helper,
                swaymsg_path=swaymsg,
                env={
                    'DISPLAY': ':0',
                    'XDG_RUNTIME_DIR': temp,
                    'SWAY_CONFIG_LOG': str(root / 'sway-config'),
                    'HELPER_START_LOG': str(root / 'helper-started'),
                },
            )
            try:
                session.start()
                self.assertEqual(session.wayland_display, 'wayland-99')
                self.assertEqual(session.env['WAYLAND_DISPLAY'], 'wayland-99')
                self.assertEqual(session.env['XDG_RUNTIME_DIR'], session.runtime_dir)
                self.assertNotIn('DISPLAY', session.env)
                self.assertIn(
                    'input type:pointer {\n    accel_profile flat\n}',
                    (root / 'sway-config').read_text(),
                )
                self.assertIsNone(session._backend)
                self.assertFalse((root / 'helper-started').exists())
                session.input_backend
                self.assertEqual((root / 'helper-started').read_text(), 'started')
                session.close_input_backend()
                self.assertIsNone(session._backend)
                marker = root / 'target-env'
                child = session.launch_app([
                    '/usr/bin/python3', '-c',
                    'import os,sys; open(sys.argv[1],"w").write(os.environ["DISPLAY"]+" "+os.environ["WAYLAND_DISPLAY"]+" "+os.environ["SWAYSOCK"])',
                    str(marker),
                ])
                self.assertEqual(child.wait(timeout=2), -1)
                self.assertEqual(marker.read_text().split(), [':99', 'wayland-99', session.sway_socket])
            finally:
                session.close()

    def test_sway_session_prefers_grim_screenshot_backend(self):
        from unittest import mock
        from linuxio import screen
        old_last = screen._last_method
        try:
            screen._last_method = None
            with mock.patch.dict(os.environ, {
                'XDG_SESSION_TYPE': 'wayland',
                'WAYLAND_DISPLAY': 'wayland-1',
                'XDG_CURRENT_DESKTOP': 'sway',
                'XDG_SESSION_DESKTOP': 'sway',
                'SWAYSOCK': '/run/user/1000/sway-ipc.sock',
            }, clear=False):
                order = screen._method_order()
                self.assertEqual(order[0], 'grim')
        finally:
            screen._last_method = old_last


if __name__ == '__main__':
    unittest.main()
