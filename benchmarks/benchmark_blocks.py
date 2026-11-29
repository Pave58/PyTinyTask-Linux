#!/usr/bin/env python3
"""Benchmark AST block compilation and reverse-conversion throughput."""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.blocks import BlockNode, blocks_from_actions, compile_blocks_to_actions  # noqa: E402


def make_tree(count: int):
    nodes = []
    for i in range(count):
        nodes.append(BlockNode(
            kind="if_vision",
            params={"template_path": f"templates/t_{i % 10}.png", "confidence": 0.88},
            children=[BlockNode(kind="click_vision", params={"template_path": f"templates/t_{i % 10}.png"})],
            else_children=[BlockNode(kind="wait", params={"seconds": 0.1})],
        ))
    return nodes


def bench(fn, rounds=10):
    fn()
    samples = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return statistics.median(samples)


def main():
    for count in (50, 250, 1000):
        tree = make_tree(count)
        compile_ms = bench(lambda: compile_blocks_to_actions(tree))
        actions = compile_blocks_to_actions(tree)
        decompile_ms = bench(lambda: blocks_from_actions(actions))
        print(f"blocks={count:4d} ({len(actions):4d} actions): compile={compile_ms:.2f}ms, from_actions={decompile_ms:.2f}ms")


if __name__ == "__main__":
    main()
