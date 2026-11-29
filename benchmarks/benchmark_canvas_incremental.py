"""Lightweight benchmark for retained-mode move dragging.

This does not require a display.  It compares the number/time of canvas
operations needed to move one action in a long path: the previous strategy
recreated every edge and marker, while the incremental strategy touches only
the moved marker and its two incident edges.
"""

from __future__ import annotations

import statistics
import sys
import time
from types import SimpleNamespace
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from editors.vmm_canvas import CanvasMixin


class CanvasStub:
    def __init__(self, edge_count: int):
        self.tags = set()
        self.delete_calls = 0
        self.create_calls = 0
        for index in range(1, edge_count):
            self.tags.update((f"path_from_{index - 1}", f"path_to_{index}"))
        self.tags.update(f"move_{index}" for index in range(edge_count))

    def find_withtag(self, tag):
        return [1] if tag in self.tags else []

    def delete(self, tag):
        self.delete_calls += 1
        if tag == "all":
            self.tags.clear()
        else:
            self.tags.discard(tag)

    def create_line(self, *args, tags=(), **kwargs):
        self.create_calls += 1
        self.tags.update(tags if isinstance(tags, (tuple, list)) else (tags,))
        return self.create_calls

    def create_oval(self, *args, tags=(), **kwargs):
        self.create_calls += 1
        self.tags.update(tags if isinstance(tags, (tuple, list)) else (tags,))
        return self.create_calls

    def tag_bind(self, *args, **kwargs):
        return None


def make_canvas_model(action_count: int, moved_index: int):
    canvas = CanvasStub(action_count)
    obj = CanvasMixin.__new__(CanvasMixin)
    obj.canvas = canvas
    obj.actions = [
        SimpleNamespace(type="move", data={"x": index, "y": index % 97})
        for index in range(action_count)
    ]
    obj._last_canvas_drag_indices = [moved_index]
    obj._canvas_has_rasterized_movement_layer = False
    obj.show_path = True
    obj.show_moves = True
    obj.selected_indices = []
    obj.move_items = {index: {"action": action} for index, action in enumerate(obj.actions)}
    obj.zoom = 1.0
    obj.pan_x = 0
    obj.pan_y = 0
    obj.enabled_screen_rects = None
    obj._get_screen_boundary_rects = lambda *args, **kwargs: []
    obj._select_screen_boundary_rects = lambda rects, *args, **kwargs: []
    obj._effective_screen_point = lambda point, rects, **kwargs: point
    obj._canvas_point_for_screen_point = lambda point: (point[0], point[1])
    obj._screen_rects_are_usable = lambda rects: False
    obj._point_in_any_rect = lambda point, rects: True
    obj._draw_canvas_screen_path_line = lambda start, end, **kwargs: canvas.create_line(
        start[0], start[1], end[0], end[1], tags=kwargs.get("tags", ())
    )
    return obj


def full_rebuild(obj):
    canvas = obj.canvas
    canvas.delete("all")
    for index in range(1, len(obj.actions)):
        canvas.create_line(0, 0, 1, 1, tags=("path", f"path_from_{index - 1}", f"path_to_{index}"))
    for index in range(len(obj.actions)):
        canvas.create_oval(0, 0, 1, 1, tags=(f"move_{index}", "action_marker"))


def measure(factory, fn, repeat=7):
    samples = []
    for _ in range(repeat):
        obj = factory()
        start = time.perf_counter_ns()
        fn(obj)
        samples.append((time.perf_counter_ns() - start) / 1_000_000)
    return statistics.median(samples)


def main():
    print("Canvas move-drag benchmark (headless operation model; median of 7 runs)")
    print("actions | full rebuild ms | incremental ms | speedup | touched ops")
    for action_count in (1_000, 5_000, 20_000):
        moved_index = action_count // 2
        factory = lambda: make_canvas_model(action_count, moved_index)
        full_ms = measure(factory, full_rebuild)
        incremental_ms = measure(factory, CanvasMixin._update_move_drag_incrementally)
        probe = factory()
        CanvasMixin._update_move_drag_incrementally(probe)
        touched = probe.canvas.delete_calls + probe.canvas.create_calls
        print(
            f"{action_count:7d} | {full_ms:15.3f} | {incremental_ms:14.3f} | "
            f"{full_ms / max(incremental_ms, 1e-9):7.2f}x | {touched:11d}"
        )


if __name__ == "__main__":
    main()
