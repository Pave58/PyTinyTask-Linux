"""Compare reusable cursor scrubbing with the previous Python scan."""

from __future__ import annotations

import bisect
import statistics
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from linuxio.native import build_cursor_index


def make_actions(count):
    return [
        (index * 0.01, "move", {"x": index % 1920, "y": (index * 3) % 1080})
        for index in range(count)
    ]


def python_query(actions, timestamp):
    position = None
    for action_time, action_type, data in actions:
        if action_time > timestamp:
            break
        if action_type in {"move", "click", "release", "scroll"}:
            position = (int(data["x"]), int(data["y"]))
    return position


def measure(actions, queries, repeat=3):
    python_samples = []
    native_samples = []
    for _ in range(repeat):
        start = time.perf_counter_ns()
        for timestamp in queries:
            python_query(actions, timestamp)
        python_samples.append((time.perf_counter_ns() - start) / 1_000_000)

        start = time.perf_counter_ns()
        native = build_cursor_index(actions)
        if native is None:
            return None
        timestamps, positions = native
        for timestamp in queries:
            index = bisect.bisect_right(timestamps, timestamp) - 1
            if index >= 0:
                _ = positions[index]
        native_samples.append((time.perf_counter_ns() - start) / 1_000_000)
    return statistics.median(python_samples), statistics.median(native_samples)


def main():
    print("Cursor index benchmark (build + scrubbing; median of 3 runs)")
    print("actions | Python scan ms | Rust index ms | speedup")
    for count in (1_000, 10_000, 50_000):
        actions = make_actions(count)
        queries = [index * (count * 0.01) / 199 for index in range(200)]
        result = measure(actions, queries)
        if result is None:
            print("Rust cursor library unavailable; run ./build-rust.sh first")
            return
        python_ms, native_ms = result
        print(
            f"{count:7d} | {python_ms:14.2f} | {native_ms:13.2f} | "
            f"{python_ms / max(native_ms, 1e-9):7.2f}x"
        )


if __name__ == "__main__":
    main()
