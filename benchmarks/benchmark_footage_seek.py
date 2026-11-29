"""Measure indexed footage scrubbing against SQLite LIMIT/OFFSET lookup."""

from __future__ import annotations

import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.footage import FootageStore, delete_footage_store


def measure(store, queries, indexed, repeat=3):
    samples = []
    columns = store._frame_select_columns()
    for _ in range(repeat):
        store._ordered_frame_ids = None
        start = time.perf_counter_ns()
        for index in queries:
            if indexed:
                store.get_frame(index)
            else:
                store._connect().execute(
                    f"SELECT {columns} FROM frames ORDER BY timestamp, id LIMIT 1 OFFSET ?",
                    (index,),
                ).fetchone()
        samples.append((time.perf_counter_ns() - start) / 1_000_000)
    return statistics.median(samples)


def main():
    random.seed(7)
    path = tempfile.NamedTemporaryFile(prefix="pytinytask_seek_", suffix=".pttf", delete=False).name
    store = FootageStore(path, writable=True)
    try:
        # Direct setup avoids measuring one SQLite commit per synthetic frame.
        conn = store._connect()
        conn.executemany(
            "INSERT INTO frames(timestamp, image, source_rect, cursor_position, format, width, height) "
            "VALUES(?, ?, '', '', 'jpeg', 854, 480)",
            ((index * 0.01, b"x") for index in range(5000)),
        )
        conn.commit()
        queries = [random.randrange(5000) for _ in range(200)]
        baseline = measure(store, queries, indexed=False)
        indexed = measure(store, queries, indexed=True)
        print("Footage random-seek benchmark (median of 3 runs)")
        print(f"frames | LIMIT/OFFSET ms | indexed-id ms | speedup")
        print(f"{5000:6d} | {baseline:17.2f} | {indexed:13.2f} | {baseline / max(indexed, 1e-9):7.2f}x")
    finally:
        store.close()
        delete_footage_store(path, only_temp=False)


if __name__ == "__main__":
    main()
