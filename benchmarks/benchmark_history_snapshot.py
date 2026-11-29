"""Measure editor undo snapshot cost without creating a Tk window."""

from __future__ import annotations

import copy
import statistics
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.action import Action
from editors.visual_macro_maker import VisualMacroMaker


def measure(actions, fn, repeat=3):
    samples = []
    for _ in range(repeat):
        start = time.perf_counter_ns()
        fn(actions)
        samples.append((time.perf_counter_ns() - start) / 1_000_000)
    return statistics.median(samples)


def main():
    print("Undo snapshot benchmark (median of 3 runs)")
    print("actions | deepcopy baseline ms | validated clone ms | speedup")
    for count in (1_000, 10_000, 50_000):
        actions = [Action("move", index * 0.01, x=index, y=index % 1080) for index in range(count)]
        baseline = measure(actions, copy.deepcopy)
        clone = measure(actions, VisualMacroMaker._clone_action_list)
        print(
            f"{count:7d} | {baseline:21.2f} | {clone:18.2f} | "
            f"{baseline / max(clone, 1e-9):7.2f}x"
        )


if __name__ == "__main__":
    main()
