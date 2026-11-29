#!/usr/bin/env python3
"""Small Python-vs-Rust benchmark for the visual editor's path rasterizer."""

from __future__ import annotations

import random
import statistics
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from native_adapter import render_path_segments  # noqa: E402


WIDTH = 1280
HEIGHT = 720


def _hex_to_rgba(color: str):
    value = color.lstrip("#")
    return tuple(int(value[index:index + 2], 16) for index in (0, 2, 4)) + (220,)


def _draw_dashed_line(draw, x1, y1, x2, y2, *, fill, width, dash=(5, 4)):
    total = ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5
    if total <= 0:
        return
    dash_on, dash_off = dash
    step = max(1.0, float(dash_on + dash_off))
    distance = 0.0
    while distance < total:
        end = min(total, distance + dash_on)
        start_ratio = distance / total
        end_ratio = end / total
        draw.line(
            (
                x1 + ((x2 - x1) * start_ratio),
                y1 + ((y2 - y1) * start_ratio),
                x1 + ((x2 - x1) * end_ratio),
                y1 + ((y2 - y1) * end_ratio),
            ),
            fill=fill,
            width=width,
        )
        distance += step


def render_python(segments):
    image = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    for x1, y1, x2, y2, color, line_width, dashed in segments:
        fill = _hex_to_rgba(color)
        if dashed:
            _draw_dashed_line(draw, x1, y1, x2, y2, fill=fill, width=line_width)
        else:
            draw.line((x1, y1, x2, y2), fill=fill, width=line_width)
    return image.tobytes()


def make_segments(count: int):
    rng = random.Random(17)
    x, y = WIDTH / 2, HEIGHT / 2
    result = []
    for index in range(count):
        x2 = min(WIDTH + 100, max(-100, x + rng.randint(-35, 35)))
        y2 = min(HEIGHT + 100, max(-100, y + rng.randint(-25, 25)))
        result.append(
            (
                x,
                y,
                x2,
                y2,
                "#14b8a6" if index % 3 else "#00ff00",
                1 + (index % 3),
                index % 7 == 0,
            )
        )
        x, y = x2, y2
    return result


def median_seconds(function, *, warmups=1, rounds=3):
    for _ in range(warmups):
        function()
    samples = []
    for _ in range(rounds):
        started = time.perf_counter()
        function()
        samples.append(time.perf_counter() - started)
    return statistics.median(samples)


def main():
    if render_path_segments(WIDTH, HEIGHT, ()) is None:
        raise SystemExit("Rust renderer is unavailable. Run ./build-rust.sh first.")

    print(f"Canvas: {WIDTH}x{HEIGHT}; median of 3 runs after one warm-up")
    print("segments | Python (ms) | Rust incl. packing (ms) | speed-up")
    for count in (1_000, 10_000, 50_000):
        segments = make_segments(count)
        rust = lambda: render_path_segments(WIDTH, HEIGHT, segments)
        python = lambda: render_python(segments)
        python_time = median_seconds(python)
        rust_time = median_seconds(rust)
        print(
            f"{count:>8,} | {python_time * 1000:>11.1f} | "
            f"{rust_time * 1000:>23.1f} | {python_time / rust_time:>7.2f}x"
        )


if __name__ == "__main__":
    main()
