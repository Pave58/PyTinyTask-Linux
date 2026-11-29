"""Tests for the PipeWire ScreenCast shared-memory protocol and screen.py hook."""

import mmap
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from linuxio import pipewire_capture, screen  # noqa: E402


class PipeWireShmTests(unittest.TestCase):
    def test_shm_write_and_tear_free_read_roundtrip(self):
        width, height = 4, 3
        payload = bytes(range(width * height * 3))
        total_size = pipewire_capture.HEADER_SIZE + len(payload)

        with tempfile.TemporaryFile() as fh:
            fh.truncate(total_size)
            mm = mmap.mmap(fh.fileno(), total_size)
            try:
                self.assertIsNone(pipewire_capture.read_shm_frame(mm))
                seq = pipewire_capture.write_shm_frame(mm, 0, payload, width, height)
                self.assertEqual(seq, 2)
                frame = pipewire_capture.read_shm_frame(mm)
                self.assertIsNotNone(frame)
                rw, rh, stride, data = frame
                self.assertEqual((rw, rh, stride), (4, 3, 12))
                self.assertEqual(data, payload)
            finally:
                mm.close()

    def test_odd_sequence_number_is_rejected_as_torn(self):
        width, height = 2, 2
        payload = b"\x11" * (width * height * 3)
        total_size = pipewire_capture.HEADER_SIZE + len(payload)

        with tempfile.TemporaryFile() as fh:
            fh.truncate(total_size)
            mm = mmap.mmap(fh.fileno(), total_size)
            try:
                mm.seek(0)
                mm.write(pipewire_capture.HEADER_STRUCT.pack(
                    pipewire_capture.SHM_MAGIC, 3, width, height, width * 3, len(payload),
                ))
                self.assertIsNone(pipewire_capture.read_shm_frame(mm))
            finally:
                mm.close()

    def test_screen_registers_pipewire_backend(self):
        self.assertIn("pipewire", screen._IMPLS)


if __name__ == "__main__":
    unittest.main()
