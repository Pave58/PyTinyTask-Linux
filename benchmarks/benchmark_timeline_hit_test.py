#!/usr/bin/env python3
"""Compare the previous full-visible-range timeline hit test with the indexed one."""

from __future__ import annotations

import random
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from editors.vmm_timeline import TIMELINE_INTERACTIVE_TYPES, TimelineMixin  # noqa: E402


@dataclass(slots=True)
class Action:
    timestamp: float
    type: str
    data: dict = field(default_factory=dict)


class CanvasStub:
    def winfo_width(self):
        return 1280

    def winfo_height(self):
        return 100


class Timeline(TimelineMixin):
    def __init__(self, count: int):
        duration = 600.0
        action_types = ("click", "press", "release", "key_release", "move", "scroll")
        self.actions = [
            Action(duration * index / max(1, count - 1), action_types[index % len(action_types)])
            for index in range(count)
        ]
        self.timeline_canvas = CanvasStub()
        self.timeline_drag_frozen_max_time = None
        self.timeline_zoom = 1.0
        self.timeline_offset = 0.0
        self._timeline_revision = 1
        self.timeline_show_clicks = True
        self.timeline_show_keys = True
        self.timeline_show_moves = True
        self.timeline_show_images = True
        self.timeline_show_flow = True


def previous_full_scan(timeline, canvas_x, viewport, threshold_px, canvas_y):
    """Reference implementation used before the time-window index optimization."""
    closest_idx = None
    closest_score = None
    lane_divider_y = int(viewport["height"] * 0.40)
    in_action_lane = 17 <= canvas_y <= 73
    in_movement_lane = (lane_divider_y + 2) <= canvas_y <= (lane_divider_y + 42)
    if not (in_action_lane or in_movement_lane):
        return None

    for idx in timeline._timeline_visible_action_indices(viewport):
        action = timeline.actions[idx]
        if action.type not in TIMELINE_INTERACTIVE_TYPES:
            continue
        if not timeline._timeline_action_type_visible(action):
            continue
        action_x = timeline._timeline_time_to_canvas_x(action.timestamp, viewport)
        distance_x = abs(canvas_x - action_x)
        if distance_x > threshold_px:
            continue
        action_y = timeline._timeline_action_hit_center_y(action, lane_divider_y)
        distance_y = abs(canvas_y - action_y)
        if distance_y > 18:
            continue
        score = float(distance_x) + (distance_y * 0.35)
        if closest_score is None or score < closest_score:
            closest_idx = idx
            closest_score = score
    return closest_idx


def median_batch_seconds(function, rounds=3):
    function()
    samples = []
    for _ in range(rounds):
        started = time.perf_counter()
        function()
        samples.append(time.perf_counter() - started)
    return statistics.median(samples)


def run_case(count: int):
    timeline = Timeline(count)
    viewport = timeline._timeline_get_viewport(max_time=600.0)
    rng = random.Random(17)
    query_times = [rng.uniform(0.0, 600.0) for _ in range(40)]
    queries = [
        (
            timeline._timeline_time_to_canvas_x(timestamp, viewport),
            viewport,
            28,
            35,
        )
        for timestamp in query_times
    ]

    def run_reference():
        return [previous_full_scan(timeline, *query) for query in queries]

    def run_indexed():
        return [timeline._timeline_find_action_at_x(*query[:3], canvas_y=query[3]) for query in queries]

    reference_results = run_reference()
    indexed_results = run_indexed()
    if reference_results != indexed_results:
        raise AssertionError(f"Hit-test mismatch for {count:,} actions")

    reference_seconds = median_batch_seconds(run_reference)
    indexed_seconds = median_batch_seconds(run_indexed)
    return reference_seconds, indexed_seconds


def main():
    print("Timeline hover hit-test: 40 pointer positions; median of 3 batches")
    print("actions | full visible scan (ms) | indexed range (ms) | speed-up")
    for count in (1_000, 5_000, 20_000):
        full_scan, indexed = run_case(count)
        print(
            f"{count:>7,} | {full_scan * 1000:>22.2f} | "
            f"{indexed * 1000:>17.2f} | {full_scan / indexed:>7.2f}x"
        )


if __name__ == "__main__":
    main()
