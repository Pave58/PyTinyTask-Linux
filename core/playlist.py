"""Playlist data model for macro chaining."""
from dataclasses import dataclass
import json
import logging
import math
import os
import tempfile
from typing import Any, Optional

logger = logging.getLogger(__name__)


def _coerce_int(value: Any, default: int, field_name: str) -> int:
    """Coerce a persisted integer field while remaining backward-compatible."""
    if isinstance(value, bool):
        logger.warning(f"Invalid boolean value for {field_name}: {value!r}; using {default!r}")
        return default

    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        logger.warning(f"Invalid integer value for {field_name}: {value!r}; using {default!r}")
        return default


def _coerce_float(value: Any, default: float, field_name: str) -> float:
    """Coerce a persisted float field while rejecting NaN and infinity."""
    if isinstance(value, bool):
        logger.warning(f"Invalid boolean value for {field_name}: {value!r}; using {default!r}")
        return default

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        logger.warning(f"Invalid float value for {field_name}: {value!r}; using {default!r}")
        return default

    if not math.isfinite(number):
        logger.warning(f"Non-finite float value for {field_name}: {value!r}; using {default!r}")
        return default

    return number


def _coerce_bool(value: Any, default: bool, field_name: str) -> bool:
    """Coerce a persisted boolean field while accepting common string forms."""
    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {'1', 'true', 'yes', 'on'}:
            return True
        if lowered in {'0', 'false', 'no', 'off'}:
            return False

    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)

    logger.warning(f"Invalid boolean value for {field_name}: {value!r}; using {default!r}")
    return default


@dataclass(frozen=True)
class PlaylistEntryValidation:
    """Validation status for a playlist entry."""

    code: str
    message: str
    detail: str
    severity: str
    can_run: bool
    resolved_path: str
    raw_path: str


class PlaylistEntry:
    """A single entry in a playlist."""

    def __init__(self, macro_path, loops=1, speed=1.0, delay_after=1.0,
                 enabled=True, name=None):
        """
        Args:
            macro_path: Path to the .json macro file
            loops: Number of times to play this macro (0 entries are skipped by playlist runtime)
            speed: Playback speed multiplier
            delay_after: Seconds to wait after this macro finishes before starting next
            enabled: Whether this entry is active (can be toggled off to skip)
            name: Display name (defaults to filename)
        """
        self.macro_path = str(macro_path or '')
        self.loops = loops
        self.speed = speed
        self.delay_after = delay_after
        self.enabled = enabled
        self.name = name or os.path.basename(self.macro_path)

    def to_dict(self):
        return {
            'macro_path': self.macro_path,
            'loops': self.loops,
            'speed': self.speed,
            'delay_after': self.delay_after,
            'enabled': self.enabled,
            'name': self.name,
        }

    @staticmethod
    def from_dict(d):
        if not isinstance(d, dict):
            raise TypeError(f"Playlist entry must be dict, got {type(d).__name__}")

        macro_path = d.get('macro_path', '')
        if macro_path is None:
            macro_path = ''
        else:
            try:
                macro_path = os.fspath(macro_path)
            except TypeError:
                macro_path = str(macro_path)

        name = d.get('name')
        if name is not None and not isinstance(name, str):
            name = str(name)

        return PlaylistEntry(
            macro_path=macro_path,
            loops=_coerce_int(d.get('loops', 1), 1, 'PlaylistEntry.loops'),
            speed=_coerce_float(d.get('speed', 1.0), 1.0, 'PlaylistEntry.speed'),
            delay_after=_coerce_float(d.get('delay_after', 1.0), 1.0, 'PlaylistEntry.delay_after'),
            enabled=_coerce_bool(d.get('enabled', True), True, 'PlaylistEntry.enabled'),
            name=name,
        )


class Playlist:
    """A sequence of macro files to execute."""

    def __init__(self, name="Untitled Playlist"):
        self.name = name
        self.entries = []  # List[PlaylistEntry]
        self.loop_playlist = 1  # How many times to loop the entire playlist (0 = infinite)
        self.share_variables = True  # Share variables across macros
        self.filepath: Optional[str] = None

    @staticmethod
    def _normalize_path(path):
        if path is None:
            return ''

        try:
            path_str = os.fspath(path)
        except TypeError:
            path_str = str(path)

        path_str = str(path_str).strip()
        if not path_str:
            return ''

        path_str = os.path.expandvars(path_str)
        try:
            path_str = os.path.expanduser(path_str)
        except Exception:
            pass

        return os.path.normpath(path_str)

    @classmethod
    def _normalize_playlist_path(cls, filepath):
        normalized = cls._normalize_path(filepath)
        if not normalized:
            return None
        return os.path.abspath(normalized)

    @classmethod
    def _playlist_dir(cls, filepath):
        normalized = cls._normalize_playlist_path(filepath)
        if not normalized:
            return ''
        return os.path.dirname(normalized)

    @classmethod
    def resolve_macro_path(cls, macro_path, playlist_path=None):
        """Resolve a stored macro path using the playlist file as the anchor."""
        raw_path = cls._normalize_path(macro_path)
        if not raw_path:
            return ''

        if os.path.isabs(raw_path):
            return os.path.normpath(raw_path)

        playlist_dir = cls._playlist_dir(playlist_path)
        if playlist_dir:
            return os.path.normpath(os.path.abspath(os.path.join(playlist_dir, raw_path)))

        return os.path.normpath(os.path.abspath(raw_path))

    @classmethod
    def serialize_macro_path(cls, macro_path, playlist_path=None):
        """Serialize a macro path relative to the playlist when possible."""
        raw_path = cls._normalize_path(macro_path)
        if not raw_path:
            return ''

        playlist_dir = cls._playlist_dir(playlist_path)
        if not playlist_dir:
            if os.path.isabs(raw_path):
                return os.path.normpath(os.path.abspath(raw_path))
            return raw_path

        resolved_path = cls.resolve_macro_path(raw_path, playlist_path)
        try:
            return os.path.normpath(os.path.relpath(resolved_path, playlist_dir))
        except ValueError:
            # Different drive / mount on Windows — keep absolute path for portability.
            return resolved_path

    def resolve_entry_path(self, entry):
        """Resolve the runtime path for a playlist entry."""
        return self.resolve_macro_path(getattr(entry, 'macro_path', ''), self.filepath)

    def validate_entry(self, entry):
        """Return shallow validation status for a single entry."""
        raw_path = self._normalize_path(getattr(entry, 'macro_path', ''))
        resolved_path = self.resolve_macro_path(raw_path, self.filepath)

        if not getattr(entry, 'enabled', True):
            return PlaylistEntryValidation(
                code='disabled',
                message='Disabled',
                detail='Entry is disabled and will be skipped.',
                severity='info',
                can_run=False,
                resolved_path=resolved_path,
                raw_path=raw_path,
            )

        loops = getattr(entry, 'loops', 1)
        if isinstance(loops, bool) or not isinstance(loops, int):
            return PlaylistEntryValidation(
                code='invalid_loops',
                message='Invalid loops',
                detail=f"Loop count must be an integer, got {loops!r}.",
                severity='error',
                can_run=False,
                resolved_path=resolved_path,
                raw_path=raw_path,
            )
        if loops < 0:
            return PlaylistEntryValidation(
                code='invalid_loops',
                message='Invalid loops',
                detail=f"Loop count must be >= 0, got {loops}.",
                severity='error',
                can_run=False,
                resolved_path=resolved_path,
                raw_path=raw_path,
            )
        if loops == 0:
            return PlaylistEntryValidation(
                code='zero_loops',
                message='0 loops — skipped',
                detail='Entry loop count is 0, so it will be skipped.',
                severity='warning',
                can_run=False,
                resolved_path=resolved_path,
                raw_path=raw_path,
            )

        speed = getattr(entry, 'speed', 1.0)
        if (
            isinstance(speed, bool)
            or not isinstance(speed, (int, float))
            or not math.isfinite(float(speed))
            or float(speed) <= 0
        ):
            return PlaylistEntryValidation(
                code='invalid_speed',
                message='Invalid speed',
                detail=f"Playback speed must be a positive finite number, got {speed!r}.",
                severity='error',
                can_run=False,
                resolved_path=resolved_path,
                raw_path=raw_path,
            )

        if not raw_path:
            return PlaylistEntryValidation(
                code='missing_path',
                message='No macro file',
                detail='Entry has no macro file path.',
                severity='error',
                can_run=False,
                resolved_path=resolved_path,
                raw_path=raw_path,
            )

        if not os.path.isfile(resolved_path):
            return PlaylistEntryValidation(
                code='missing_file',
                message='Missing file',
                detail=f"Macro file not found: {resolved_path}",
                severity='error',
                can_run=False,
                resolved_path=resolved_path,
                raw_path=raw_path,
            )

        return PlaylistEntryValidation(
            code='ok',
            message='Ready',
            detail='Entry is ready to run.',
            severity='success',
            can_run=True,
            resolved_path=resolved_path,
            raw_path=raw_path,
        )

    def validate_entries(self):
        """Validate all entries using the current playlist filepath context."""
        return [self.validate_entry(entry) for entry in self.entries]

    def add_entry(self, entry):
        self.entries.append(entry)

    def remove_entry(self, index):
        if 0 <= index < len(self.entries):
            self.entries.pop(index)

    def move_entry(self, from_index, to_index):
        if 0 <= from_index < len(self.entries) and 0 <= to_index < len(self.entries):
            entry = self.entries.pop(from_index)
            self.entries.insert(to_index, entry)

    def _entry_to_dict(self, entry, filepath=None):
        data = entry.to_dict()
        data['macro_path'] = self.serialize_macro_path(entry.macro_path, filepath or self.filepath)
        return data

    def to_dict(self, filepath=None):
        playlist_path = self._normalize_playlist_path(filepath) or self.filepath
        return {
            'format': 'pytinytask_playlist',
            'version': 1,
            'name': self.name,
            'loop_playlist': self.loop_playlist,
            'share_variables': self.share_variables,
            'entries': [self._entry_to_dict(entry, playlist_path) for entry in self.entries],
        }

    def save(self, filepath):
        normalized_path = self._normalize_playlist_path(filepath)
        if not normalized_path:
            raise ValueError("Playlist filepath cannot be empty")

        # Write to a temp file in the same directory and publish atomically so
        # an interrupted save never destroys an existing playlist.
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                'w', encoding='utf-8', dir=os.path.dirname(normalized_path) or '.',
                prefix='.pytinytask-playlist-', suffix='.tmp', delete=False,
            ) as f:
                tmp_path = f.name
                json.dump(self.to_dict(normalized_path), f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, normalized_path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

        self.filepath = normalized_path
        logger.info(f"Playlist saved: {normalized_path}")

    @staticmethod
    def load(filepath):
        normalized_path = Playlist._normalize_playlist_path(filepath)
        if not normalized_path:
            raise ValueError("Playlist filepath cannot be empty")

        with open(normalized_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        if data.get('format') != 'pytinytask_playlist':
            raise ValueError("Not a valid playlist file")

        playlist = Playlist.from_dict(data, filepath=normalized_path)
        logger.info(f"Playlist loaded: {normalized_path}")
        return playlist

    @staticmethod
    def from_dict(data, filepath=None):
        if not isinstance(data, dict):
            raise TypeError(f"Playlist data must be dict, got {type(data).__name__}")

        name = data.get('name', 'Untitled')
        if not isinstance(name, str):
            name = str(name)

        entries_data = data.get('entries', [])
        if not isinstance(entries_data, list):
            raise ValueError("Invalid playlist file: 'entries' must be a list")

        pl = Playlist(name=name or 'Untitled')
        pl.filepath = Playlist._normalize_playlist_path(filepath)
        pl.loop_playlist = _coerce_int(data.get('loop_playlist', 1), 1, 'Playlist.loop_playlist')
        if pl.loop_playlist < 0:
            logger.warning(f"Invalid negative Playlist.loop_playlist: {pl.loop_playlist}; using 1")
            pl.loop_playlist = 1
        pl.share_variables = _coerce_bool(
            data.get('share_variables', True),
            True,
            'Playlist.share_variables',
        )

        pl.entries = []
        for entry_data in entries_data:
            entry = PlaylistEntry.from_dict(entry_data)
            entry.macro_path = pl.resolve_macro_path(entry.macro_path, pl.filepath)
            if not entry.name:
                entry.name = os.path.basename(entry.macro_path)
            pl.entries.append(entry)

        return pl
