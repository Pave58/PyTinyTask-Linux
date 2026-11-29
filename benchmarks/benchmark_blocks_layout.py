#!/usr/bin/env python3
"""Benchmark Scratch-style block layout and virtualized viewport culling."""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.blocks import BlockNode  # noqa: E402
from editors.vmm_blocks import compute_block_layout, visible_block_rects  # noqa: E402


def make_blocks(count: int):
    out = []
    for i in range(count):
        if i % 5 == 0:
            out.append(BlockNode(
                kind="if_vision",
                params={"template_path": "templates/btn.png"},
                children=[BlockNode(kind="click_vision", params={"template_path": "templates/btn.png"})],
                else_children=[BlockNode(kind="wait", params={"seconds": 0.2})],
            ))
        else:
            out.append(BlockNode(kind="wait", params={"seconds": 0.1}))
    return out


def bench(fn, rounds=10):
    fn()
    samples = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return statistics.median(samples)


def main():
    for count in (100, 1000, 5000):
        blocks = make_blocks(count)
        layout_ms = bench(lambda: compute_block_layout(blocks))
        rects, _ = compute_block_layout(blocks)
        cull_ms = bench(lambda: visible_block_rects(rects, 1200, 2000))
        vis_count = len(visible_block_rects(rects, 1200, 2000))
        print(f"blocks={count:4d} (rects={len(rects):4d}): layout={layout_ms:.2f}ms, cull={cull_ms:.3f}ms (drawn={vis_count})")


if __name__ == "__main__":
    main()
