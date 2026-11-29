#!/usr/bin/env python3
"""Benchmark capture & footage encoding paths (PNG-disk roundtrip vs SHM RGB, PIL vs OpenCV JPEG)."""

from __future__ import annotations

import mmap
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.footage import FOOTAGE_HEIGHT, FOOTAGE_JPEG_QUALITY, FOOTAGE_WIDTH, encode_footage_snapshot  # noqa: E402
from linuxio.pipewire_capture import HEADER_SIZE, read_shm_frame, write_shm_frame  # noqa: E402


def bench(fn, rounds=15):
    fn()
    samples = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return statistics.median(samples)


def main():
    rng = np.random.default_rng(42)
    arr = rng.integers(0, 255, (1080, 1920, 3), dtype=np.uint8)
    img = Image.fromarray(arr, "RGB")
    raw_bytes = arr.tobytes()

    with tempfile.TemporaryDirectory() as tmp:
        png_path = os.path.join(tmp, "frame.png")

        def png_roundtrip():
            img.save(png_path, format="PNG")
            with Image.open(png_path) as loaded:
                loaded.load()
                return loaded.convert("RGB")

        shm_path = os.path.join(tmp, "shm.bin")
        with open(shm_path, "w+b") as fh:
            fh.truncate(HEADER_SIZE + len(raw_bytes))
            mm = mmap.mmap(fh.fileno(), HEADER_SIZE + len(raw_bytes))
            try:
                write_shm_frame(mm, 0, raw_bytes, 1920, 1080)

                def shm_read():
                    w, h, stride, data = read_shm_frame(mm)
                    return Image.frombuffer("RGB", (w, h), data, "raw", "RGB", stride, 1)

                png_ms = bench(png_roundtrip, rounds=5)
                shm_ms = bench(shm_read, rounds=20)
                print(f"Capture transport (1920x1080): PNG-disk={png_ms:.2f}ms vs SHM-raw={shm_ms:.2f}ms (speedup={png_ms / shm_ms:.1f}x)")
            finally:
                mm.close()

    def pil_footage():
        import io
        small = img.resize((FOOTAGE_WIDTH, FOOTAGE_HEIGHT), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        small.save(buf, format="JPEG", quality=FOOTAGE_JPEG_QUALITY, optimize=False)
        return buf.getvalue()

    pil_ms = bench(pil_footage, rounds=20)
    cv2_ms = bench(lambda: encode_footage_snapshot(img, (960, 540)), rounds=20)
    print(f"Footage encode (1080p->480p JPEG): PIL={pil_ms:.2f}ms vs OpenCV={cv2_ms:.2f}ms (speedup={pil_ms / cv2_ms:.2f}x)")


if __name__ == "__main__":
    main()
