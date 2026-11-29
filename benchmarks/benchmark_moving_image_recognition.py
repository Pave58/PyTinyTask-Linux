#!/usr/bin/env python3
"""Compare original and candidate matchers while a small target moves on screen.

The benchmark is deterministic and headless: each frame is a synthetic screen
image, while timing covers detector work only (not frame construction or desktop
screen capture). Both matchers receive the exact same frames. Pass --template to
use the same image as a real macro.
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.vision_engine import VISION_AVAILABLE, VisionEngine, VisionTarget  # noqa: E402
from benchmarks.vision_benchmark_reference import OriginalTemplateMatcher  # noqa: E402


DIRECTIONS = {
    "right": (1, 0), "left": (-1, 0), "down": (0, 1), "up": (0, -1),
    "down-right": (1, 1), "down-left": (-1, 1),
    "up-right": (1, -1), "up-left": (-1, -1),
}


def make_complex_template(size: int = 36) -> Image.Image:
    """Create a small textured target when no user template is supplied."""
    if size < 6:
        raise ValueError("Generated target size must be at least 6 pixels.")
    rng = np.random.default_rng(104)
    pixels = rng.integers(18, 238, (size, size, 3), dtype=np.uint8)
    image = Image.fromarray(pixels, "RGB")
    draw = ImageDraw.Draw(image)
    draw.rectangle((1, 1, size - 2, size - 2), outline="#f8fafc", width=2)
    if size >= 12:
        draw.ellipse((5, 5, size - 6, size - 6), outline="#ff4d6d", width=3)
    draw.line((4, size // 2, size - 5, size // 2), fill="#00f5d4", width=2)
    draw.line((size // 2, 4, size // 2, size - 5), fill="#fee440", width=2)
    draw.polygon(
        [(size // 2, 8), (size - 8, size - 8), (8, size - 8)],
        outline="#ffffff",
        fill="#4361ee",
    )
    draw.ellipse((size // 2 - 3, size // 2 - 3, size // 2 + 3, size // 2 + 3), fill="#ffbe0b")
    return image


def make_scene(width: int, height: int) -> Image.Image:
    """Make a repeatable screen-like background with texture and UI elements."""
    rng = np.random.default_rng(908)
    yy, xx = np.mgrid[0:height, 0:width]
    base = np.empty((height, width, 3), dtype=np.uint8)
    base[:, :, 0] = np.clip(28 + xx * 0.025 + yy * 0.01, 0, 255)
    base[:, :, 1] = np.clip(36 + yy * 0.035, 0, 255)
    base[:, :, 2] = np.clip(52 + xx * 0.025, 0, 255)
    noise = rng.normal(0, 4, (height, width, 1))
    base = np.clip(base.astype(np.float32) + noise, 0, 255).astype(np.uint8)
    scene = Image.fromarray(base, "RGB")
    draw = ImageDraw.Draw(scene)
    for x in range(20, width, 112):
        draw.line((x, 0, x, height), fill="#364152", width=1)
    for y in range(18, height, 76):
        draw.line((0, y, width, y), fill="#364152", width=1)
    for row, y in enumerate(range(45, height - 28, 130)):
        x = 28 + (row * 83) % max(1, width - 240)
        draw.rounded_rectangle((x, y, x + 188, y + 82), radius=8, fill="#1d2939", outline="#667085")
        draw.rounded_rectangle((x + 12, y + 12, x + 84, y + 31), radius=4, fill="#344054")
        draw.rectangle((x + 12, y + 43, x + 160, y + 48), fill="#475467")
        draw.rectangle((x + 12, y + 57, x + 122, y + 62), fill="#344054")
    return scene


def make_positions(width, height, target_width, target_height, dx, dy, speed, count):
    margin = 8
    if dx > 0:
        start_x = margin
    elif dx < 0:
        start_x = width - target_width - margin
    else:
        start_x = (width - target_width) // 2
    if dy > 0:
        start_y = margin
    elif dy < 0:
        start_y = height - target_height - margin
    else:
        start_y = (height - target_height) // 2

    positions = []
    for index in range(count):
        x, y = start_x + dx * speed * index, start_y + dy * speed * index
        if x < 0 or y < 0 or x + target_width > width or y + target_height > height:
            break
        positions.append((x, y))
    return positions


def percentile(values, fraction):
    return float(np.percentile(values, fraction)) if values else 0.0


def run(args):
    if not VISION_AVAILABLE:
        raise SystemExit("Image recognition requires OpenCV and Pillow in the active Python environment.")
    if args.width < 160 or args.height < 120:
        raise SystemExit("Screen dimensions must be at least 160x120.")

    if args.template:
        template = Image.open(args.template).convert("RGB")
        template_name = str(Path(args.template).resolve())
    else:
        template = make_complex_template(args.target_size)
        template_name = "generated complex target"
    tw, th = template.size
    if tw > args.width or th > args.height:
        raise SystemExit(f"Template {tw}x{th} does not fit the simulated screen.")

    scene = make_scene(args.width, args.height)
    speeds = [int(part) for part in args.speeds.split(",") if part.strip()]
    if not speeds or any(speed <= 0 for speed in speeds):
        raise SystemExit("--speeds must be a comma-separated list of positive pixel/frame values.")

    reference = OriginalTemplateMatcher()
    metrics = {
        name: {"samples_ms": [], "errors_px": [], "hits": 0, "misses": 0,
               "location_errors": 0, "false_positives": 0, "results": []}
        for name in ("original", "candidate")
    }
    # A detection counts as a hit only when its center is close enough to the
    # true target center; a match elsewhere is a location error, not recall.
    hit_tolerance_px = max(2.0, 0.25 * min(tw, th))
    frames = 0
    with tempfile.TemporaryDirectory(prefix="pytinytask-moving-image-") as temporary_dir:
        template_path = Path(temporary_dir) / "moving-target.png"
        template.save(template_path)
        current_frame = [scene]
        engine = VisionEngine(temporary_dir, capture_provider=lambda _region: current_frame[0])
        target = VisionTarget(
            template_path=str(template_path),
            confidence=args.confidence,
        )

        # Warm OpenCV's dispatch and template cache before collecting samples.
        engine.detect(target)
        reference.detect(scene, template, args.confidence)
        for speed in speeds:
            for direction, (dx, dy) in DIRECTIONS.items():
                positions = make_positions(args.width, args.height, tw, th, dx, dy, speed, args.positions)
                for x, y in positions:
                    frame = scene.copy()
                    frame.paste(template, (x, y))
                    current_frame[0] = frame
                    frames += 1
                    for name, detect in (
                        ("original", lambda: reference.detect(frame, template, args.confidence)),
                        ("candidate", lambda: engine.detect(target)),
                    ):
                        started = time.perf_counter_ns()
                        result = detect()
                        elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
                        item = metrics[name]
                        item["samples_ms"].append(elapsed_ms)
                        if result.found and result.x is not None and result.y is not None:
                            error = math.hypot(result.x - (x + tw // 2), result.y - (y + th // 2))
                            item["errors_px"].append(error)
                            if error <= hit_tolerance_px:
                                item["hits"] += 1
                            else:
                                item["location_errors"] += 1
                            item["results"].append((direction, speed, x, y, result.x, result.y, error, elapsed_ms))
                        else:
                            item["misses"] += 1
                            item["results"].append((direction, speed, x, y, None, None, None, elapsed_ms))

        # Negative frames test whether the busy background produces a ghost match.
        for _ in range(args.negative_frames):
            current_frame[0] = scene
            frames += 1
            for name, detect in (
                ("original", lambda: reference.detect(scene, template, args.confidence)),
                ("candidate", lambda: engine.detect(target)),
            ):
                started = time.perf_counter_ns()
                result = detect()
                metrics[name]["samples_ms"].append((time.perf_counter_ns() - started) / 1_000_000)
                metrics[name]["false_positives"] += bool(result.found)

    budget_ms = 1000.0 / args.fps
    print("Moving image recognition benchmark (same frames; original vs candidate; no rotation)")
    print(f"Template: {template_name} ({tw}x{th}); threshold={args.confidence:.2f}")
    print(f"Screen: {args.width}x{args.height}; direction count={len(DIRECTIONS)}; speeds={speeds} px/frame ({args.fps} FPS budget={budget_ms:.2f} ms)")
    print(f"Frames: {frames} total, {frames - args.negative_frames} target-present, {args.negative_frames} target-absent")
    for name, item in metrics.items():
        samples_ms = item["samples_ms"]
        errors_px = item["errors_px"]
        hits, misses = item["hits"], item["misses"]
        median_error = f"{statistics.median(errors_px):.2f}px" if errors_px else "n/a (no detections)"
        within_budget = 100 * sum(value <= budget_ms for value in samples_ms) / max(1, len(samples_ms))
        print(f"{name}: recall={hits}/{hits + misses} ({100 * hits / max(1, hits + misses):.1f}%), "
              f"location errors={item['location_errors']}, "
              f"false positives={item['false_positives']}/{args.negative_frames}, "
              f"position error median={median_error}, p95={percentile(errors_px, 95):.2f}px, "
              f"median latency={statistics.median(samples_ms):.2f}ms, "
              f"p95={percentile(samples_ms, 95):.2f}ms, within FPS budget={within_budget:.1f}%")
    if args.verbose:
        for name, item in metrics.items():
            print(f"{name} per-frame results: direction | px/frame | expected x,y | detected x,y | error px | latency ms")
            for direction, speed, x, y, found_x, found_y, error, latency in item["results"]:
                found = "miss" if found_x is None else f"{found_x},{found_y}"
                err = "-" if error is None else f"{error:.2f}"
                print(f"{direction:10} | {speed:8} | {x + tw // 2:12},{y + th // 2:<4} | {found:>14} | {err:>8} | {latency:10.2f}")


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", help="Small complex image to track; generated target is used if omitted")
    parser.add_argument("--width", type=int, default=960, help="Synthetic screen width")
    parser.add_argument("--height", type=int, default=540, help="Synthetic screen height")
    parser.add_argument("--target-size", type=int, default=36, help="Generated target size in pixels")
    parser.add_argument("--speeds", default="24,48", help="Target movement in pixels per sampled frame")
    parser.add_argument("--positions", type=int, default=12, help="Positions sampled for each direction and speed")
    parser.add_argument("--fps", type=float, default=60, help="Playback frame rate used for the latency budget")
    parser.add_argument("--confidence", type=float, default=0.88)
    parser.add_argument("--negative-frames", type=int, default=8, help="No-target frames for false-positive checks")
    parser.add_argument("--verbose", action="store_true", help="Print every detection and position error")
    return parser.parse_args()


if __name__ == "__main__":
    run(parse_args())
