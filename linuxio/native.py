"""Optional Rust helpers used by the preview without changing the fallback path."""

from __future__ import annotations

import ctypes
import os
import platform
from functools import lru_cache
from pathlib import Path
from typing import Optional


class _CursorAction(ctypes.Structure):
    _fields_ = [
        ("timestamp", ctypes.c_double),
        ("kind", ctypes.c_uint8),
        ("has_position", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 6),
        ("x", ctypes.c_int64),
        ("y", ctypes.c_int64),
        ("dx", ctypes.c_int64),
        ("dy", ctypes.c_int64),
    ]


def _library_path() -> Optional[Path]:
    suffix = {"Windows": ".dll", "Darwin": ".dylib"}.get(platform.system(), ".so")
    root = Path(__file__).resolve().parent.parent
    for candidate in (
        root / "native" / "target" / "release" / f"libpytinytask_native{suffix}",
        root / "native" / "target" / "debug" / f"libpytinytask_native{suffix}",
    ):
        if candidate.is_file():
            return candidate
    return None


@lru_cache(maxsize=1)
def _cursor_index_function():
    if os.environ.get("PYTINYTASK_NATIVE_CURSOR", "auto").lower() in {"0", "false", "off", "no"}:
        return None
    path = _library_path()
    if path is None:
        return None
    try:
        library = ctypes.CDLL(str(path))
        function = library.pytinytask_build_cursor_index
        function.argtypes = [
            ctypes.POINTER(_CursorAction),
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_int64),
        ]
        function.restype = ctypes.c_int
        return function
    except (OSError, AttributeError):
        return None


def build_cursor_index(actions):
    """Return ``(timestamps, positions)`` or ``None`` when Rust is unavailable."""
    function = _cursor_index_function()
    if function is None:
        return None
    try:
        action_list = list(actions)
        packed_type = _CursorAction * len(action_list)
        packed = packed_type()
        kind_map = {"mouse_delta": 1, "move": 2, "click": 3, "release": 4, "scroll": 5}
        timestamps = []
        for index, (timestamp, action_type, data) in enumerate(action_list):
            data = data or {}
            kind = kind_map.get(action_type, 0)
            has_position = int(
                ("x" in data and "y" in data)
                or ("cursor_x" in data and "cursor_y" in data)
            )
            packed[index] = _CursorAction(
                float(timestamp),
                kind,
                has_position,
                (ctypes.c_uint8 * 6)(0, 0, 0, 0, 0, 0),
                int(data.get("x", data.get("cursor_x", 0)) or 0),
                int(data.get("y", data.get("cursor_y", 0)) or 0),
                int(data.get("dx", 0) or 0),
                int(data.get("dy", 0) or 0),
            )
            timestamps.append(float(timestamp))

        output = (ctypes.c_int64 * (len(action_list) * 2))()
        if function(packed, len(action_list), output) != 0:
            return None
        positions = [(int(output[i * 2]), int(output[i * 2 + 1])) for i in range(len(action_list))]
        return timestamps, positions
    except (OverflowError, TypeError, ValueError):
        return None
