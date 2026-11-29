#!/usr/bin/env python3
"""Stress image matching with moving targets, clutter, and near-duplicate decoys.

This deterministic synthetic benchmark measures matching only; display capture
latency is intentionally excluded. Run with --template to substitute a real
macro template while retaining generated decoys and backgrounds.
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
from benchmarks.benchmark_moving_image_recognition import make_complex_template, make_scene  # noqa: E402


def make_decoy(template: Image.Image, changed_fraction: float, seed: int) -> Image.Image:
    """Change a deterministic pixel subset while keeping a near-identical image."""
    source = np.asarray(template.convert("RGB")).copy()
    rng = np.random.default_rng(seed)
    count = max(1, int(source.shape[0] * source.shape[1] * changed_fraction))
    indices = rng.choice(source.shape[0] * source.shape[1], count, replace=False)
    ys, xs = np.divmod(indices, source.shape[1])
    replacements = rng.integers(0, 256, (count, 3), dtype=np.uint8)
    unchanged = np.all(replacements == source[ys, xs], axis=1)
    replacements[unchanged, 0] = (replacements[unchanged, 0].astype(np.uint16) + 1).astype(np.uint8)
    source[ys, xs] = replacements
    return Image.fromarray(source, "RGB")


def paste_decoys(frame: Image.Image, decoys, positions) -> None:
    for decoy, (x, y) in zip(decoys, positions):
        frame.paste(decoy, (x, y))


def summarize(label, samples, positives, hits, wrong_locations, false_accepts, negatives):
    times = [sample[0] for sample in samples]
    errors = [sample[1] for sample in samples if sample[1] is not None]
    print(
        f"{label}: recall={hits}/{positives} ({100 * hits / max(1, positives):.1f}%), "
        f"wrong-location={wrong_locations}, false-accept={false_accepts}/{negatives}, "
        f"median={statistics.median(times):.2f}ms, "
        f"p95={np.percentile(times, 95):.2f}ms, "
        f"median-position-error={statistics.median(errors):.2f}px"
        if errors else
        f"{label}: recall={hits}/{positives} ({100 * hits / max(1, positives):.1f}%), "
        f"wrong-location={wrong_locations}, false-accept={false_accepts}/{negatives}, "
        f"median={statistics.median(times):.2f}ms, p95={np.percentile(times, 95):.2f}ms"
    )


def compare_image_groups(screen, template, template_path, templates_dir):
    """Compare repeated original calls with one-frame candidate group detection."""
    reference = OriginalTemplateMatcher()
    frame_ref = [screen]
    capture_calls = [0]

    def capture(_region):
        capture_calls[0] += 1
        return frame_ref[0]

    engine = VisionEngine(templates_dir, capture_provider=capture)
    engine.detect_many_data([{"template_path": str(template_path), "confidence": 0.88}])
    print("image-group preprocessing benchmark (same frame, capture time excluded):")
    for group_size in (2, 4, 8):
        payloads = [
            {"template_path": str(template_path), "confidence": 0.88}
            for _ in range(group_size)
        ]
        old_samples, candidate_samples = [], []
        old_found = candidate_found = 0
        for _ in range(3):
            started = time.perf_counter_ns()
            old_results = [reference.detect(screen, template, 0.88) for _ in range(group_size)]
            old_samples.append((time.perf_counter_ns() - started) / 1_000_000)
            old_found = sum(result.found for result in old_results)

            frame_ref[0] = screen
            started = time.perf_counter_ns()
            new_results = engine.detect_many_data(payloads)
            candidate_samples.append((time.perf_counter_ns() - started) / 1_000_000)
            candidate_found = sum(result.found for result in new_results)

        old_median = statistics.median(old_samples)
        new_median = statistics.median(candidate_samples)
        speedup = old_median / max(new_median, 1e-9)
        print(
            f"  {group_size} targets: original={old_median:.2f}ms/{old_found} found; "
            f"candidate={new_median:.2f}ms/{candidate_found} found; "
            f"speedup={speedup:.2f}x; candidate capture calls=1 per group"
        )


def run(args):
    if not VISION_AVAILABLE:
        raise SystemExit("Image recognition requires OpenCV and Pillow in the active Python environment.")
    if args.frames < 1:
        raise SystemExit("--frames must be at least 1.")
    if min(args.width, args.height) <= 0:
        raise SystemExit("Screen dimensions must be positive.")
    template = Image.open(args.template).convert("RGB") if args.template else make_complex_template(args.target_size)
    tw, th = template.size
    if tw < 6 or th < 6:
        raise SystemExit("Stress benchmark requires a template at least 6x6 pixels.")
    if tw + 32 >= args.width or th + 32 >= args.height:
        raise SystemExit("Screen must be at least 32 pixels larger than the template in both dimensions.")

    thresholds = [float(item) for item in args.thresholds.split(",") if item.strip()]
    if not thresholds or any(not 0.0 <= value <= 1.0 for value in thresholds):
        raise SystemExit("--thresholds must be comma-separated values from 0 to 1.")

    base = make_scene(args.width, args.height)
    # Dense, high-contrast marks and UI-like panels create repeated structures
    # that can outrank the target during the fast candidate-ranking stage.
    draw = ImageDraw.Draw(base)
    for index in range(18):
        x = (index * 97 + 31) % max(1, args.width - 80)
        y = (index * 61 + 19) % max(1, args.height - 40)
        draw.rectangle((x, y, x + 44, y + 18), outline=(220, 225, 235), width=1)
        draw.line((x, y + 9, x + 44, y + 9), fill=(110, 125, 145), width=1)

    changed_fractions = (0.01, 0.03, 0.08, 0.16, 0.30)
    variants = [make_decoy(template, fraction, 100 + index)
                for index, fraction in enumerate(changed_fractions)]
    positions = [
        (12, 12), (args.width - tw - 12, 12), (12, args.height - th - 12),
        (args.width - tw - 12, args.height - th - 12),
        ((args.width - tw) // 2, 12),
    ]

    def moving_decoy_positions(frame_index):
        max_x, max_y = args.width - tw - 1, args.height - th - 1
        return [
            ((x + frame_index * (9 + index * 2)) % max_x,
             (y + frame_index * (7 + index * 3)) % max_y)
            for index, (x, y) in enumerate(positions)
        ]
    # Keep the target path away from the fixed decoy positions.
    moving_positions = [
        (int((args.width - tw - 24) * step / max(1, args.frames - 1)) + 12,
         int((args.height - th - 24) * ((step * 5) % args.frames) / max(1, args.frames - 1)) + 12)
        for step in range(args.frames)
    ]

    with tempfile.TemporaryDirectory(prefix="pytinytask-vision-stress-") as tmp:
        template_path = Path(tmp) / "target.png"
        template.save(template_path)
        reference = OriginalTemplateMatcher()
        for threshold in thresholds:
            frame_ref = [base]
            engine = VisionEngine(tmp, capture_provider=lambda _region: frame_ref[0])
            target = VisionTarget(template_path=str(template_path), confidence=threshold)
            engine.detect(target)  # warm OpenCV and prepared-template caches
            reference.detect(base, template, threshold)
            metrics = {
                name: {"samples": [], "hits": 0, "wrong": 0, "false": 0}
                for name in ("original", "candidate")
            }
            positives = args.frames
            negatives = args.frames

            for index, (x, y) in enumerate(moving_positions):
                frame = base.copy()
                decoy_positions = moving_decoy_positions(index)[:len(variants)]
                paste_decoys(frame, variants, decoy_positions)
                frame.paste(template, (x, y))
                frame_ref[0] = frame
                for name, detect in (
                    ("original", lambda: reference.detect(frame, template, threshold)),
                    ("candidate", lambda: engine.detect(target)),
                ):
                    started = time.perf_counter_ns()
                    result = detect()
                    elapsed = (time.perf_counter_ns() - started) / 1_000_000
                    error = math.hypot((result.x or 0) - (x + tw // 2), (result.y or 0) - (y + th // 2))
                    metrics[name]["samples"].append((elapsed, error if result.found else None))
                    if result.found:
                        key = "hits" if error <= args.position_tolerance else "wrong"
                        metrics[name][key] += 1

            # Target-absent scenes contain only near-identical copies. Any
            # accepted match is a false positive at that similarity threshold.
            for index in range(args.frames):
                frame = base.copy()
                paste_decoys(frame, variants, moving_decoy_positions(index)[:len(variants)])
                frame_ref[0] = frame
                for name, detect in (
                    ("original", lambda: reference.detect(frame, template, threshold)),
                    ("candidate", lambda: engine.detect(target)),
                ):
                    started = time.perf_counter_ns()
                    result = detect()
                    elapsed = (time.perf_counter_ns() - started) / 1_000_000
                    metrics[name]["samples"].append((elapsed, None))
                    metrics[name]["false"] += bool(result.found)

            for name, item in metrics.items():
                summarize(f"{name} threshold={threshold:.3f}", item["samples"], positives,
                          item["hits"], item["wrong"], item["false"], negatives)

        # Measure similarity scores for each decoy independently so thresholds
        # can be interpreted as an explicit false-accept tradeoff.
        frame_ref = [base]
        engine = VisionEngine(tmp, capture_provider=lambda _region: frame_ref[0])
        target = VisionTarget(template_path=str(template_path), confidence=1.0)
        engine.detect(target)
        reference.detect(base, template, 1.0)
        print("decoy-only best confidence by changed-pixel fraction (original / candidate):")
        for fraction, decoy, (x, y) in zip(changed_fractions, variants, positions):
            frame = base.copy()
            frame.paste(decoy, (x, y))
            frame_ref[0] = frame
            old_result = reference.detect(frame, template, 1.0)
            new_result = engine.detect(target)
            old_accepted = ",".join(f"{value:.3f}" for value in thresholds if old_result.confidence >= value) or "none"
            new_accepted = ",".join(f"{value:.3f}" for value in thresholds if new_result.confidence >= value) or "none"
            print(f"  changed={fraction:.0%}: score={old_result.confidence:.4f}/{new_result.confidence:.4f}; "
                  f"accepted at={old_accepted}/{new_accepted}")

        group_frame = base.copy()
        group_frame.paste(template, ((args.width - tw) // 2, (args.height - th) // 2))
        compare_image_groups(group_frame, template, template_path, tmp)

    print(
        f"setup: {args.width}x{args.height}, template={tw}x{th}, "
        f"{args.frames} moving positives + {args.frames} decoy-only negatives per threshold; "
        f"position tolerance={args.position_tolerance}px; capture excluded"
    )


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", help="Real image template; generated complex target is used if omitted")
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    parser.add_argument("--target-size", type=int, default=36)
    parser.add_argument("--frames", type=int, default=12, help="Frames per positive/negative scenario")
    parser.add_argument("--thresholds", default="0.75,0.85,0.88,0.92,0.96,0.995")
    parser.add_argument("--position-tolerance", type=float, default=2.0)
    return parser.parse_args()


if __name__ == "__main__":
    run(parse_args())
