import io
import unittest
from unittest import mock

from PIL import Image

from linuxio.headless_capture import HeadlessWaylandCapture


def png_bytes(color=(12, 34, 56)):
    image = Image.new('RGB', (3, 2), color)
    out = io.BytesIO()
    image.save(out, format='PNG')
    return out.getvalue()


class HeadlessWaylandCaptureTests(unittest.TestCase):
    def test_capture_uses_explicit_private_display_and_returns_rgb(self):
        capture = HeadlessWaylandCapture(
            '/run/user/1000/private-sway', 'wayland-9', 'HEADLESS-1',
            env={'DISPLAY': ':0', 'KEEP': 'yes'}, grim_path='/usr/bin/grim',
        )
        completed = mock.Mock(returncode=0, stdout=png_bytes(), stderr=b'')

        with mock.patch('linuxio.headless_capture.subprocess.run', return_value=completed) as run:
            image = capture.capture_screen()

        command, = run.call_args.args
        kwargs = run.call_args.kwargs
        self.assertEqual(command, ['/usr/bin/grim', '-o', 'HEADLESS-1', '-'])
        self.assertEqual(kwargs['env']['XDG_RUNTIME_DIR'], '/run/user/1000/private-sway')
        self.assertEqual(kwargs['env']['WAYLAND_DISPLAY'], 'wayland-9')
        self.assertNotIn('DISPLAY', kwargs['env'])
        self.assertEqual(kwargs['env']['KEEP'], 'yes')
        self.assertEqual(image.mode, 'RGB')
        self.assertEqual(image.size, (3, 2))

    def test_capture_region_uses_xyxy_coordinates(self):
        capture = HeadlessWaylandCapture(
            '/tmp/runtime', 'wayland-9', 'HEADLESS-1', grim_path='grim'
        )
        completed = mock.Mock(returncode=0, stdout=png_bytes(), stderr=b'')

        with mock.patch('linuxio.headless_capture.subprocess.run', return_value=completed) as run:
            capture.capture_screen((10, 20, 40, 60))

        self.assertEqual(run.call_args.args[0], ['grim', '-g', '10,20 30x40', '-'])

    def test_capture_region_maps_from_negative_host_origin(self):
        capture = HeadlessWaylandCapture(
            '/tmp/runtime', 'wayland-9', grim_path='grim',
            coordinate_origin=(-1920, -200),
        )
        completed = mock.Mock(returncode=0, stdout=png_bytes(), stderr=b'')

        with mock.patch('linuxio.headless_capture.subprocess.run', return_value=completed) as run:
            capture.capture_screen((-1810, -100, -1780, -60))

        self.assertEqual(run.call_args.args[0], ['grim', '-g', '110,100 30x40', '-'])

    def test_failure_never_falls_back_to_host_capture(self):
        capture = HeadlessWaylandCapture('/tmp/runtime', 'wayland-9', grim_path='grim')
        completed = mock.Mock(returncode=1, stdout=b'', stderr=b'no such display')

        with mock.patch('linuxio.headless_capture.subprocess.run', return_value=completed) as run:
            self.assertIsNone(capture.capture_screen())
        self.assertEqual(run.call_count, 1)

    def test_invalid_region_is_rejected_before_subprocess(self):
        capture = HeadlessWaylandCapture('/tmp/runtime', 'wayland-9', grim_path='grim')
        with mock.patch('linuxio.headless_capture.subprocess.run') as run:
            self.assertIsNone(capture.capture_screen((10, 20, 10, 30)))
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
