"""Compare flow-reference resolution before and after the timestamp index."""

from __future__ import annotations

import math
import statistics
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.action import Action
from core.player import Player


def make_actions(count):
    # Deliberately keep duplicate timestamps: the indexed implementation must
    # retain the historical lowest-index tie break.
    return [Action("label", (index // 2) * 0.01, name=f"L{index}") for index in range(count)]


def linear_resolve(actions, timestamp):
    closest_idx = None
    closest_distance = math.inf
    for index, action in enumerate(actions):
        try:
            action_time = float(action.timestamp)
        except (TypeError, ValueError):
            action_time = 0.0
        if not math.isfinite(action_time):
            action_time = 0.0
        distance = abs(action_time - timestamp)
        if distance < closest_distance:
            closest_distance = distance
            closest_idx = index
    return closest_idx


def measure(actions, queries, repeat=3):
    linear_samples = []
    indexed_samples = []
    for _ in range(repeat):
        start = time.perf_counter_ns()
        for timestamp in queries:
            linear_resolve(actions, timestamp)
        linear_samples.append((time.perf_counter_ns() - start) / 1_000_000)

        player = Player.__new__(Player)
        player._action_timestamp_index = None
        start = time.perf_counter_ns()
        for timestamp in queries:
            player._resolve_action_reference_index(actions, {"timestamp": timestamp})
        indexed_samples.append((time.perf_counter_ns() - start) / 1_000_000)
    return statistics.median(linear_samples), statistics.median(indexed_samples)


def main():
    print("Player timestamp-reference benchmark (median of 3 runs)")
    print("actions | linear scan ms | indexed ms | speedup")
    for count in (1_000, 10_000, 50_000):
        actions = make_actions(count)
        queries = [index * (count * 0.005) / 199 for index in range(200)]
        linear_ms, indexed_ms = measure(actions, queries)
        print(
            f"{count:7d} | {linear_ms:15.2f} | {indexed_ms:10.2f} | "
            f"{linear_ms / max(indexed_ms, 1e-9):7.2f}x"
        )


if __name__ == "__main__":
    main()
