"""Optional native helpers. The application remains fully usable without Rust."""

from __future__ import annotations

import ctypes
import os
import platform
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional


class _PathSegment(ctypes.Structure):
    _fields_ = [
        ("x1", ctypes.c_double),
        ("y1", ctypes.c_double),
        ("x2", ctypes.c_double),
        ("y2", ctypes.c_double),
        ("rgba", ctypes.c_uint32),
        ("width", ctypes.c_uint32),
        ("dashed", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 3),
    ]


def _library_suffix() -> str:
    system = platform.system()
    if system == "Windows":
        return ".dll"
    if system == "Darwin":
        return ".dylib"
    return ".so"


@lru_cache(maxsize=1)
def _load_renderer():
    if os.environ.get("PYTINYTASK_NATIVE_RENDERER", "auto").lower() in {"0", "false", "off", "no"}:
        return None

    root = Path(__file__).resolve().parent.parent
    suffix = _library_suffix()
    candidates = (
        root / "native" / "target" / "release" / f"libpytinytask_native{suffix}",
        root / "native" / "target" / "debug" / f"libpytinytask_native{suffix}",
        Path(__file__).resolve().parent / f"libpytinytask_native{suffix}",
    )
    for path in candidates:
        if not path.is_file():
            continue
        try:
            library = ctypes.CDLL(str(path))
            function = library.pytinytask_render_paths
            function.argtypes = [
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.POINTER(_PathSegment),
                ctypes.c_size_t,
                ctypes.POINTER(ctypes.c_uint8),
            ]
            function.restype = ctypes.c_int
            return function
        except (OSError, AttributeError):
            continue
    return None


def _rgba(color: str) -> int:
    value = str(color or "#ffffff").lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        value = "ffffff"
    try:
        red, green, blue = (int(value[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        red, green, blue = 255, 255, 255
    return red | (green << 8) | (blue << 16) | (220 << 24)


def render_path_segments(width: int, height: int, segments: Iterable[tuple]) -> Optional[bytes]:
    """Rasterize canvas paths with the optional Rust library; return ``None`` if unavailable."""
    function = _load_renderer()
    if function is None:
        return None

    width, height = int(width), int(height)
    if width <= 0 or height <= 0:
        return None

    try:
        segment_list = list(segments)
        packed_type = _PathSegment * len(segment_list)
        packed = packed_type()
        for index, segment in enumerate(segment_list):
            x1, y1, x2, y2, color, line_width, dashed = segment[:7]
            packed[index] = _PathSegment(
                float(x1), float(y1), float(x2), float(y2), _rgba(color),
                max(1, int(line_width)), 1 if dashed else 0, (ctypes.c_uint8 * 3)(0, 0, 0),
            )

        pixels = bytearray(width * height * 4)
        output = (ctypes.c_uint8 * len(pixels)).from_buffer(pixels)
        result = function(width, height, packed, len(packed), output)
        if result != 0:
            return None
        return bytes(pixels)
    except (OverflowError, TypeError, ValueError):
        return None
