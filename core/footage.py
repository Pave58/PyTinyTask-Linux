"""Screen-footage capture and serialization helpers."""

from __future__ import annotations

import copy
import io
import json
import logging
import lzma
import math
import os
import shutil
import sqlite3
import struct
import tempfile
import threading
from collections.abc import Iterable as IterableABC
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.macro_format import MACRO_FORMAT, MACRO_SCHEMA_VERSION

logger = logging.getLogger(__name__)

# Screenshots on Wayland go through the compositor (spectacle / portal) and take a few
# hundred milliseconds each, so footage is a low-rate preview here.
FOOTAGE_FPS = 3
FOOTAGE_WIDTH = 854
FOOTAGE_HEIGHT = 480
FOOTAGE_FORMAT = "jpeg"
FOOTAGE_JPEG_QUALITY = 45
FOOTAGE_JPEG_OPTIMIZE = False
FOOTAGE_EXTERNAL_SCHEMA_VERSION = 3
FOOTAGE_SIDECAR_EXT = ".pttf"
FOOTAGE_TEMP_PREFIX = "pytinytask_footage_"
FOOTAGE_COMPRESSED_MAGIC = b"PTTFZ1\n"
FOOTAGE_COMPRESSED_STORAGE = "sqlite-lzma"
FOOTAGE_COMPRESSED_HEADER_LIMIT = 64 * 1024
FOOTAGE_COMPRESSION_PRESET = 3


def _normalize_capture_rect(capture_rect: Optional[Tuple[int, int, int, int]] = None) -> Optional[Tuple[int, int, int, int]]:
    if not isinstance(capture_rect, (list, tuple)) or len(capture_rect) != 4:
        return None
    try:
        left, top, right, bottom = [int(value) for value in capture_rect]
    except (TypeError, ValueError):
        return None
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


class FootageStore:
    """SQLite-backed sidecar store for editor footage frames."""

    def __init__(self, path: str, writable: bool = False):
        self.path = os.path.abspath(path)
        self.writable = bool(writable)
        self._conn = None
        self._lock = threading.RLock()
        # ``get_frame(index)`` is used while scrubbing the editor. Keep the
        # timestamp order's primary keys so random scrubs do not degenerate
        # into SQLite LIMIT/OFFSET scans over every preceding frame.
        self._ordered_frame_ids = None
        if self.writable:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self._ensure_schema()

    def _connect(self):
        with self._lock:
            if self._conn is None:
                self._conn = sqlite3.connect(self.path, timeout=5.0, check_same_thread=False)
                self._conn.execute("PRAGMA synchronous=NORMAL")
                if self.writable:
                    self._ensure_schema(self._conn)
            return self._conn

    def _ensure_schema(self, conn=None):
        conn = conn or self._connect()
        with self._lock:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS frames (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    image BLOB NOT NULL,
                    source_rect TEXT,
                    cursor_position TEXT,
                    format TEXT NOT NULL DEFAULT 'jpeg',
                    width INTEGER NOT NULL DEFAULT 854,
                    height INTEGER NOT NULL DEFAULT 480
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_frames_timestamp ON frames(timestamp, id)")
            conn.executemany(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES(?, ?)",
                [
                    ("version", str(FOOTAGE_EXTERNAL_SCHEMA_VERSION)),
                    ("fps", str(FOOTAGE_FPS)),
                    ("width", str(FOOTAGE_WIDTH)),
                    ("height", str(FOOTAGE_HEIGHT)),
                    ("format", FOOTAGE_FORMAT),
                ],
            )
            conn.commit()

    def close(self):
        with self._lock:
            if self._conn is not None:
                self._conn.commit()
                self._conn.close()
                self._conn = None

    def __enter__(self):
        self._connect()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def append_frame(
        self,
        timestamp: float,
        image: bytes,
        source_rect: Optional[Iterable[int]] = None,
        cursor_position: Optional[Iterable[int]] = None,
        image_format: str = FOOTAGE_FORMAT,
    ) -> bool:
        timestamp = _coerce_timestamp(timestamp)
        if timestamp is None or not isinstance(image, (bytes, bytearray)) or not image:
            return False

        if not self.writable:
            raise RuntimeError("FootageStore is read-only")

        serialized_source_rect = ""
        if isinstance(source_rect, (list, tuple)) and len(source_rect) == 4:
            try:
                serialized_source_rect = json.dumps([int(value) for value in source_rect], separators=(",", ":"))
            except (TypeError, ValueError):
                serialized_source_rect = ""

        serialized_cursor_position = ""
        if isinstance(cursor_position, (list, tuple)) and len(cursor_position) == 2:
            try:
                serialized_cursor_position = json.dumps([int(value) for value in cursor_position], separators=(",", ":"))
            except (TypeError, ValueError):
                serialized_cursor_position = ""

        conn = self._connect()
        with self._lock:
            conn.execute(
                """
                INSERT INTO frames(timestamp, image, source_rect, cursor_position, format, width, height)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    float(timestamp),
                    sqlite3.Binary(bytes(image)),
                    serialized_source_rect,
                    serialized_cursor_position,
                    str(image_format or FOOTAGE_FORMAT),
                    FOOTAGE_WIDTH,
                    FOOTAGE_HEIGHT,
                ),
            )
            conn.commit()
            self._ordered_frame_ids = None
        return True

    def append_frames(self, frames: Optional[Iterable[Dict[str, Any]]]) -> int:
        count = 0
        for frame in frames or []:
            if not isinstance(frame, dict):
                continue
            if self.append_frame(
                frame.get("timestamp"),
                frame.get("image"),
                frame.get("source_rect"),
                frame.get("cursor_position"),
                frame.get("format", FOOTAGE_FORMAT),
            ):
                count += 1
        return count

    def frame_count(self) -> int:
        if not os.path.exists(self.path):
            return 0
        try:
            row = self._connect().execute("SELECT COUNT(*) FROM frames").fetchone()
            return int(row[0] or 0) if row else 0
        except sqlite3.Error:
            logger.debug("Failed to count footage frames in %s", self.path, exc_info=True)
            return 0

    def list_timestamps(self) -> List[float]:
        if not os.path.exists(self.path):
            return []
        try:
            rows = self._connect().execute(
                "SELECT id, timestamp FROM frames ORDER BY timestamp, id"
            ).fetchall()
            self._ordered_frame_ids = [int(row[0]) for row in rows]
            return [float(row[1]) for row in rows]
        except sqlite3.Error:
            logger.debug("Failed to read footage timestamps from %s", self.path, exc_info=True)
            return []

    def has_current_schema(self) -> bool:
        if not os.path.exists(self.path):
            return False
        try:
            columns = {
                str(row[1])
                for row in self._connect().execute("PRAGMA table_info(frames)").fetchall()
                if len(row) > 1
            }
        except sqlite3.Error:
            logger.debug("Failed to inspect footage schema in %s", self.path, exc_info=True)
            return False

        required_columns = {
            "timestamp",
            "image",
            "source_rect",
            "cursor_position",
            "format",
            "width",
            "height",
        }
        return required_columns.issubset(columns)

    def get_frame(self, index: int) -> Optional[Dict[str, Any]]:
        try:
            index = int(index)
        except (TypeError, ValueError):
            return None
        if index < 0 or not os.path.exists(self.path):
            return None
        columns = self._frame_select_columns()
        try:
            with self._lock:
                conn = self._connect()
                if self._ordered_frame_ids is None:
                    self._ordered_frame_ids = [
                        int(row[0])
                        for row in conn.execute(
                            "SELECT id FROM frames ORDER BY timestamp, id"
                        ).fetchall()
                    ]
                if index >= len(self._ordered_frame_ids):
                    return None
                row = conn.execute(
                    f"SELECT {columns} FROM frames WHERE id = ?",
                    (self._ordered_frame_ids[index],),
                ).fetchone()
        except sqlite3.Error:
            logger.debug("Failed to read footage frame %s from %s", index, self.path, exc_info=True)
            return None

        if not row:
            return None
        return _row_to_frame(row)

    def iter_frames(self):
        if not os.path.exists(self.path):
            return
        columns = self._frame_select_columns()
        try:
            rows = self._connect().execute(
                f"""
                SELECT {columns}
                FROM frames
                ORDER BY timestamp, id
                """
            )
            for row in rows:
                frame = _row_to_frame(row)
                if frame:
                    yield frame
        except sqlite3.Error:
            logger.debug("Failed to iterate footage frames from %s", self.path, exc_info=True)
            return

    def _frame_select_columns(self) -> str:
        return "timestamp, image, source_rect, format, width, height, cursor_position"


def _row_to_frame(row) -> Optional[Dict[str, Any]]:
    # Reject malformed rows before any conversion so one bad frame cannot
    # abort restoration of the remaining sidecar.
    try:
        image = row[1]
        if not isinstance(image, (bytes, bytearray, memoryview)) or not image:
            return None
        timestamp = float(row[0])
        width = int(row[4] or FOOTAGE_WIDTH)
        height = int(row[5] or FOOTAGE_HEIGHT)
    except (TypeError, ValueError, OverflowError, IndexError):
        return None
    if width <= 0 or height <= 0:
        return None
    try:
        source_rect = json.loads(row[2]) if row[2] else []
    except Exception:
        source_rect = []
    try:
        cursor_position = json.loads(row[6]) if len(row) > 6 and row[6] else []
    except Exception:
        cursor_position = []
    return {
        "timestamp": timestamp,
        "image": bytes(image),
        "source_rect": source_rect,
        "cursor_position": cursor_position,
        "format": row[3] or FOOTAGE_FORMAT,
        "width": width,
        "height": height,
    }


def get_sidecar_path_for_macro(macro_path: str) -> str:
    base, _ext = os.path.splitext(os.path.abspath(macro_path))
    return f"{base}{FOOTAGE_SIDECAR_EXT}"


def create_temp_footage_store(frames: Optional[Iterable[Dict[str, Any]]] = None) -> FootageStore:
    handle = tempfile.NamedTemporaryFile(prefix=FOOTAGE_TEMP_PREFIX, suffix=FOOTAGE_SIDECAR_EXT, delete=False)
    path = handle.name
    handle.close()
    store = None
    try:
        store = FootageStore(path, writable=True)
        if frames:
            store.append_frames(frames)
        return store
    except BaseException:
        # Only hand ownership of the temp file over after full success.
        if store is not None:
            try:
                store.close()
            except Exception:
                pass
        delete_footage_store(path)
        raise


def is_temp_footage_path(path: Any) -> bool:
    """Return True for footage stores created by create_temp_footage_store()."""
    if not isinstance(path, str) or not path:
        return False

    try:
        abs_path = os.path.abspath(path)
        temp_dir = os.path.abspath(tempfile.gettempdir())
    except Exception:
        return False

    return (
        os.path.normcase(os.path.dirname(abs_path)) == os.path.normcase(temp_dir)
        and os.path.basename(abs_path).startswith(FOOTAGE_TEMP_PREFIX)
        and os.path.basename(abs_path).endswith(FOOTAGE_SIDECAR_EXT)
    )


def delete_footage_store(path: Any, only_temp: bool = True) -> bool:
    """Delete a footage store and SQLite side files when ownership is safe."""
    if not isinstance(path, str) or not path:
        return False

    abs_path = os.path.abspath(path)
    if only_temp and not is_temp_footage_path(abs_path):
        return False

    removed = False
    for candidate in (abs_path, f"{abs_path}-wal", f"{abs_path}-shm", f"{abs_path}-journal"):
        try:
            os.remove(candidate)
            removed = True
        except FileNotFoundError:
            continue
        except OSError:
            logger.debug("Failed to delete footage store file %s", candidate, exc_info=True)
    return removed


def _backup_sqlite_footage_store(source_path: str, dest_path: str) -> bool:
    if not source_path or not os.path.exists(source_path):
        return False

    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    try:
        if os.path.abspath(source_path) == os.path.abspath(dest_path):
            return True

        source_conn = sqlite3.connect(source_path)
        dest_conn = sqlite3.connect(dest_path)
        try:
            source_conn.backup(dest_conn)
            dest_conn.commit()
        finally:
            dest_conn.close()
            source_conn.close()
        return True
    except sqlite3.Error:
        logger.debug("SQLite backup failed for footage store", exc_info=True)
        return False


def copy_footage_store(source_path: str, dest_path: str) -> bool:
    if not source_path or not os.path.exists(source_path):
        return False

    if is_compressed_footage_store(source_path):
        decompressed = decompress_footage_store_to_temp(source_path, writable=False)
        if not decompressed:
            return False
        temp_path = decompressed.path
        decompressed.close()
        try:
            return copy_footage_store(temp_path, dest_path)
        finally:
            delete_footage_store(temp_path)

    if _backup_sqlite_footage_store(source_path, dest_path):
        return True

    logger.debug("Failed to copy footage store from %s to %s", source_path, dest_path, exc_info=True)
    return False


def _make_temp_footage_path(suffix: str = FOOTAGE_SIDECAR_EXT) -> str:
    handle = tempfile.NamedTemporaryFile(prefix=FOOTAGE_TEMP_PREFIX, suffix=suffix, delete=False)
    path = handle.name
    handle.close()
    return path


def _read_compressed_footage_header_from_file(file_obj) -> Optional[Dict[str, Any]]:
    if file_obj.read(len(FOOTAGE_COMPRESSED_MAGIC)) != FOOTAGE_COMPRESSED_MAGIC:
        return None

    raw_length = file_obj.read(4)
    if len(raw_length) != 4:
        return None
    header_length = struct.unpack(">I", raw_length)[0]
    if header_length <= 0 or header_length > FOOTAGE_COMPRESSED_HEADER_LIMIT:
        return None

    raw_header = file_obj.read(header_length)
    if len(raw_header) != header_length:
        return None

    try:
        header = json.loads(raw_header.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(header, dict):
        return None
    if header.get("storage") != FOOTAGE_COMPRESSED_STORAGE:
        return None
    if header.get("version") != FOOTAGE_EXTERNAL_SCHEMA_VERSION:
        return None
    return header


def read_compressed_footage_header(path: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(path, str) or not path or not os.path.exists(path):
        return None
    try:
        with open(path, "rb") as file_obj:
            return _read_compressed_footage_header_from_file(file_obj)
    except OSError:
        logger.debug("Failed to read compressed footage header from %s", path, exc_info=True)
        return None


def is_compressed_footage_store(path: Any) -> bool:
    return read_compressed_footage_header(path) is not None


def export_footage_store(source_path: str, dest_path: str) -> Optional[Dict[str, Any]]:
    """Write a compressed final .pttf sidecar from an internal SQLite footage store."""
    if not source_path or not os.path.exists(source_path):
        return None

    dest_abs = os.path.abspath(dest_path)
    dest_dir = os.path.dirname(dest_abs)
    os.makedirs(dest_dir, exist_ok=True)

    existing_metadata = read_compressed_footage_header(source_path)
    if existing_metadata:
        try:
            if os.path.abspath(source_path) != dest_abs:
                shutil.copy2(source_path, dest_abs)
            return existing_metadata
        except Exception:
            logger.debug("Failed to copy compressed footage store from %s to %s", source_path, dest_path, exc_info=True)
            return None

    backup_path = _make_temp_footage_path(".sqlite")
    temp_output = None
    try:
        if not _backup_sqlite_footage_store(source_path, backup_path):
            return None

        store = FootageStore(backup_path)
        try:
            if not store.has_current_schema():
                return None
            frame_count = store.frame_count()
        finally:
            store.close()
        if frame_count <= 0:
            return None

        metadata = {
            "version": FOOTAGE_EXTERNAL_SCHEMA_VERSION,
            "storage": FOOTAGE_COMPRESSED_STORAGE,
            "compression": "lzma",
            "fps": FOOTAGE_FPS,
            "width": FOOTAGE_WIDTH,
            "height": FOOTAGE_HEIGHT,
            "format": FOOTAGE_FORMAT,
            "frames": frame_count,
        }
        raw_header = json.dumps(metadata, separators=(",", ":"), sort_keys=True).encode("utf-8")
        if len(raw_header) > FOOTAGE_COMPRESSED_HEADER_LIMIT:
            return None

        handle = tempfile.NamedTemporaryFile(
            prefix=f".{os.path.basename(dest_abs)}.",
            suffix=".tmp",
            dir=dest_dir or None,
            delete=False,
        )
        temp_output = handle.name
        handle.close()

        with open(temp_output, "wb") as output, open(backup_path, "rb") as source:
            output.write(FOOTAGE_COMPRESSED_MAGIC)
            output.write(struct.pack(">I", len(raw_header)))
            output.write(raw_header)
            with lzma.LZMAFile(output, "wb", preset=FOOTAGE_COMPRESSION_PRESET) as compressed:
                shutil.copyfileobj(source, compressed, length=1024 * 1024)

        os.replace(temp_output, dest_abs)
        temp_output = None
        return metadata
    except Exception:
        logger.debug("Failed to export compressed footage store from %s to %s", source_path, dest_path, exc_info=True)
        return None
    finally:
        delete_footage_store(backup_path, only_temp=False)
        if temp_output:
            try:
                os.remove(temp_output)
            except OSError:
                pass


def decompress_footage_store_to_temp(source_path: str, writable: bool = False) -> Optional[FootageStore]:
    """Materialize a compressed final .pttf sidecar into a temporary SQLite store."""
    if not source_path or not os.path.exists(source_path):
        return None

    temp_path = _make_temp_footage_path()
    try:
        with open(source_path, "rb") as source:
            header = _read_compressed_footage_header_from_file(source)
            if not header:
                return None
            with lzma.LZMAFile(source, "rb") as compressed, open(temp_path, "wb") as output:
                shutil.copyfileobj(compressed, output, length=1024 * 1024)

        store = FootageStore(temp_path)
        try:
            if not store.has_current_schema():
                return None
            frame_count = store.frame_count()
        finally:
            store.close()
        if frame_count <= 0:
            return None
        output_path = temp_path
        # Build the returned store while temp_path is still owned by the
        # finally block; only transfer ownership after success.
        result = FootageStore(output_path, writable=writable)
        temp_path = None
        return result
    except Exception:
        logger.debug("Failed to decompress footage store from %s", source_path, exc_info=True)
        return None
    finally:
        if temp_path:
            delete_footage_store(temp_path)


def copy_footage_source_to_temp(source: Any) -> Optional[FootageStore]:
    if isinstance(source, FootageStore):
        source = source.path

    if isinstance(source, str) and os.path.exists(source):
        store = create_temp_footage_store()
        store.close()
        if copy_footage_store(source, store.path):
            return FootageStore(store.path, writable=True)
        delete_footage_store(store.path)
        return None

    if isinstance(source, IterableABC):
        frames = clone_footage_frames(source)
        if frames:
            return create_temp_footage_store(frames)

    return None


def build_external_footage_payload(macro_path: str, footage_path: str) -> Optional[Dict[str, Any]]:
    if not footage_path or not os.path.exists(footage_path):
        return None

    metadata = read_compressed_footage_header(footage_path)
    if not metadata:
        return None
    try:
        count = int(metadata.get("frames", 0) or 0)
    except (TypeError, ValueError):
        count = 0
    if count <= 0:
        return None

    macro_dir = os.path.dirname(os.path.abspath(macro_path))
    try:
        external = os.path.relpath(os.path.abspath(footage_path), macro_dir)
    except ValueError:
        external = os.path.abspath(footage_path)

    return {
        "version": FOOTAGE_EXTERNAL_SCHEMA_VERSION,
        "external": external,
        "storage": FOOTAGE_COMPRESSED_STORAGE,
        "compression": "lzma",
        "fps": int(metadata.get("fps", FOOTAGE_FPS) or FOOTAGE_FPS),
        "width": int(metadata.get("width", FOOTAGE_WIDTH) or FOOTAGE_WIDTH),
        "height": int(metadata.get("height", FOOTAGE_HEIGHT) or FOOTAGE_HEIGHT),
        "format": str(metadata.get("format", FOOTAGE_FORMAT) or FOOTAGE_FORMAT),
        "frames": count,
    }


def get_external_footage_path(data: Any, macro_path: Optional[str] = None) -> Optional[str]:
    if not isinstance(data, dict):
        return None
    if data.get("format") != MACRO_FORMAT or data.get("version") != MACRO_SCHEMA_VERSION:
        return None

    payload = data.get("footage")
    if not isinstance(payload, dict):
        return None

    external = payload.get("external")
    if not isinstance(external, str) or not external.strip():
        return None

    external = external.strip()
    if os.path.isabs(external):
        return external
    if macro_path:
        return os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(macro_path)), external))
    return os.path.abspath(external)


def open_footage_store_from_payload(data: Any, macro_path: Optional[str] = None) -> Optional[FootageStore]:
    payload = data.get("footage") if isinstance(data, dict) else None
    if not isinstance(payload, dict):
        return None
    if payload.get("version") != FOOTAGE_EXTERNAL_SCHEMA_VERSION:
        return None
    if payload.get("storage") != FOOTAGE_COMPRESSED_STORAGE:
        return None

    external_path = get_external_footage_path(data, macro_path)
    if external_path and os.path.exists(external_path):
        store = decompress_footage_store_to_temp(external_path, writable=True)
        if store and store.has_current_schema() and store.frame_count() > 0:
            return store
        if store:
            temp_path = store.path
            store.close()
            delete_footage_store(temp_path)

    return None


def _coerce_timestamp(value: Any) -> Optional[float]:
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        return None

    if not math.isfinite(timestamp) or timestamp < 0:
        return None

    return timestamp


def clone_footage_frames(frames: Optional[Iterable[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Deep-copy footage frame metadata without sharing mutable state."""
    cloned: List[Dict[str, Any]] = []
    for frame in frames or []:
        if not isinstance(frame, dict):
            continue

        frame_copy = {}
        for key, value in frame.items():
            if key == "image" and isinstance(value, (bytes, bytearray)):
                frame_copy[key] = bytes(value)
            else:
                frame_copy[key] = copy.deepcopy(value)
        cloned.append(frame_copy)

    return cloned


def deserialize_footage_payload(data: Any, macro_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Load footage frames from the current external sidecar payload."""
    if not isinstance(data, dict):
        return []
    if data.get("format") != MACRO_FORMAT or data.get("version") != MACRO_SCHEMA_VERSION:
        return []

    store = open_footage_store_from_payload(data, macro_path=macro_path)
    if not store:
        return []
    temp_path = store.path
    try:
        return list(store.iter_frames() or [])
    finally:
        store.close()
        delete_footage_store(temp_path)


def build_macro_payload(
    actions_payload: List[Dict[str, Any]],
    frames: Optional[Iterable[Dict[str, Any]]] = None,
    footage_ref: Optional[Dict[str, Any]] = None,
    editor_state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Return the current macro payload with optional external footage."""
    editor_payload = editor_state if isinstance(editor_state, dict) and editor_state else None

    payload = {
        "format": MACRO_FORMAT,
        "version": MACRO_SCHEMA_VERSION,
        "actions": actions_payload,
    }
    if footage_ref:
        payload["footage"] = footage_ref
    if editor_payload:
        payload["editor"] = editor_payload
    return payload


def _fit_to_480p(img, cursor_position: Optional[Tuple[int, int]], capture_rect: Tuple[int, int, int, int]):
    from PIL import Image, ImageDraw

    img = img.convert("RGB")
    src_width, src_height = img.size
    if src_width <= 0 or src_height <= 0:
        return None

    # BILINEAR keeps the 480p preview clear enough while avoiding the CPU spikes
    # from LANCZOS during live recording.
    frame = img.resize((FOOTAGE_WIDTH, FOOTAGE_HEIGHT), Image.Resampling.BILINEAR)

    if cursor_position is not None:
        left, top, _, _ = capture_rect
        cursor_x = int(((cursor_position[0] - left) / src_width) * FOOTAGE_WIDTH)
        cursor_y = int(((cursor_position[1] - top) / src_height) * FOOTAGE_HEIGHT)
        if 0 <= cursor_x < FOOTAGE_WIDTH and 0 <= cursor_y < FOOTAGE_HEIGHT:
            draw = ImageDraw.Draw(frame)
            radius = 6
            draw.ellipse(
                (cursor_x - radius, cursor_y - radius, cursor_x + radius, cursor_y + radius),
                outline=(255, 255, 255),
                width=2,
            )
            draw.ellipse(
                (cursor_x - 2, cursor_y - 2, cursor_x + 2, cursor_y + 2),
                fill=(255, 64, 64),
            )

    return frame


def capture_footage_frame_fast(
    cursor_position: Optional[Tuple[int, int]] = None,
    return_source_rect: bool = False,
    capture_rect: Optional[Tuple[int, int, int, int]] = None,
):
    """Capture a compressed 480p frame (screenshot through the Wayland-aware backend)."""
    return capture_footage_frame(
        cursor_position=cursor_position,
        return_source_rect=return_source_rect,
        capture_rect=capture_rect,
    )


def capture_footage_snapshot(
    return_source_rect: bool = False,
    capture_rect: Optional[Tuple[int, int, int, int]] = None,
):
    """Capture the current virtual desktop without resizing or JPEG encoding."""
    try:
        from linuxio import screen
        from utils.platform_utils import get_virtual_screen_rect

        capture_rect = _normalize_capture_rect(capture_rect) or get_virtual_screen_rect()
        img = screen.grab(capture_rect)

        if return_source_rect:
            return img, capture_rect
        return img
    except Exception:
        logger.debug("Failed to capture footage snapshot", exc_info=True)
        return None


def _encode_footage_cv2(
    img,
    cursor_position: Optional[Tuple[int, int]],
    capture_rect: Tuple[int, int, int, int],
) -> Optional[bytes]:
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    if isinstance(img, np.ndarray):
        arr = img
        if arr.ndim != 3 or arr.shape[2] < 3:
            return None
        src_height, src_width = arr.shape[:2]
    else:
        rgb = img if getattr(img, "mode", None) == "RGB" else img.convert("RGB")
        src_width, src_height = rgb.size
        arr = np.asarray(rgb)
    if src_width <= 0 or src_height <= 0:
        return None
    small = cv2.resize(arr, (FOOTAGE_WIDTH, FOOTAGE_HEIGHT), interpolation=cv2.INTER_LINEAR)
    bgr = cv2.cvtColor(small[:, :, :3], cv2.COLOR_RGB2BGR)
    if cursor_position is not None:
        left, top, _, _ = capture_rect
        cursor_x = int(((cursor_position[0] - left) / src_width) * FOOTAGE_WIDTH)
        cursor_y = int(((cursor_position[1] - top) / src_height) * FOOTAGE_HEIGHT)
        if 0 <= cursor_x < FOOTAGE_WIDTH and 0 <= cursor_y < FOOTAGE_HEIGHT:
            cv2.circle(bgr, (cursor_x, cursor_y), 6, (255, 255, 255), thickness=2, lineType=cv2.LINE_AA)
            cv2.circle(bgr, (cursor_x, cursor_y), 2, (64, 64, 255), thickness=-1, lineType=cv2.LINE_AA)
    ok, encoded = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, FOOTAGE_JPEG_QUALITY])
    return encoded.tobytes() if ok else None


def encode_footage_snapshot(
    img,
    cursor_position: Optional[Tuple[int, int]] = None,
    capture_rect: Optional[Tuple[int, int, int, int]] = None,
) -> Optional[bytes]:
    """Resize and compress a captured screenshot into the editor-footage format."""
    try:
        if capture_rect is None:
            if isinstance(img, np.ndarray):
                capture_rect = (0, 0, img.shape[1], img.shape[0])
            else:
                capture_rect = (0, 0, img.size[0], img.size[1])

        fast = _encode_footage_cv2(img, cursor_position, capture_rect)
        if fast is not None:
            return fast

        frame = _fit_to_480p(img, cursor_position, capture_rect)
        if frame is None:
            return None
        output = io.BytesIO()
        frame.save(
            output,
            format="JPEG",
            quality=FOOTAGE_JPEG_QUALITY,
            optimize=FOOTAGE_JPEG_OPTIMIZE,
        )
        return output.getvalue()
    except Exception:
        logger.debug("Failed to encode footage snapshot", exc_info=True)
        return None


def capture_footage_frame(
    cursor_position: Optional[Tuple[int, int]] = None,
    return_source_rect: bool = False,
    capture_rect: Optional[Tuple[int, int, int, int]] = None,
):
    """Capture the current virtual desktop as a compressed 480p JPEG frame."""
    try:
        capture_result = capture_footage_snapshot(return_source_rect=True, capture_rect=capture_rect)
        if not isinstance(capture_result, tuple):
            return None

        img, capture_rect = capture_result
        image_data = encode_footage_snapshot(img, cursor_position=cursor_position, capture_rect=capture_rect)
        if not image_data:
            return None

        if return_source_rect:
            return image_data, capture_rect
        return image_data
    except Exception:
        logger.debug("Failed to capture footage frame", exc_info=True)
        return None
