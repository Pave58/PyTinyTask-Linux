"""Discover and resolve launchable desktop applications from XDG entries."""

from __future__ import annotations

import configparser
import locale
import os
import re
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path


_FIELD_CODE = re.compile(r'%(?:[fFuUdDnNickvm]|%)')


@dataclass(frozen=True)
class DesktopApplication:
    name: str
    command: tuple[str, ...]
    desktop_id: str
    comment: str = ''

    @property
    def command_text(self) -> str:
        return shlex.join(self.command)


def _localized_value(section, key: str) -> str:
    value = section.get(key, fallback='').strip()
    if value:
        return value
    try:
        language, _ = locale.getlocale()
    except (ValueError, TypeError):
        language = None
    candidates = []
    if language:
        candidates.extend((language, language.split('_', 1)[0]))
    for candidate in candidates:
        localized = section.get(f'{key}[{candidate}]', fallback='').strip()
        if localized:
            return localized
    return ''


def _expand_exec(exec_line: str, *, name: str, desktop_file: Path, icon: str) -> tuple[str, ...]:
    """Expand the common Desktop Entry Exec field codes into an argv tuple."""
    raw_argv = shlex.split(exec_line, posix=True)
    argv: list[str] = []
    for token in raw_argv:
        if token == '%i':
            if icon:
                argv.extend(('--icon', icon))
            continue
        if token in ('%f', '%F', '%u', '%U', '%d', '%D', '%n', '%N', '%v', '%m'):
            continue

        def replace(match):
            code = match.group(0)
            return {
                '%%': '%', '%c': name, '%k': str(desktop_file),
                '%f': '', '%F': '', '%u': '', '%U': '', '%d': '', '%D': '',
                '%n': '', '%N': '', '%v': '', '%m': '',
            }.get(code, code)

        value = _FIELD_CODE.sub(replace, token)
        # An explicit empty argument ("") is positional and must be preserved;
        # only drop arguments that became empty because they *were* a field code.
        if value or token and _FIELD_CODE.fullmatch(token) is None:
            argv.append(value)
    if not argv or not argv[0]:
        raise ValueError('Desktop application has no launch command')
    return tuple(argv)


def _application_dirs() -> list[Path]:
    data_home = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    # XDG spec: an EMPTY XDG_DATA_DIRS means the defaults, same as unset.
    data_dirs = os.environ.get('XDG_DATA_DIRS') or '/usr/local/share:/usr/share'
    result = [data_home / 'applications']
    result.extend(Path(part) / 'applications' for part in data_dirs.split(':') if part)
    return result


def list_desktop_applications() -> list[DesktopApplication]:
    """Return installed, user-visible launchers, with user entries taking precedence."""
    by_id: dict[str, DesktopApplication | None] = {}
    for directory in _application_dirs():
        if not directory.is_dir():
            continue
        for desktop_file in sorted(directory.rglob('*.desktop')):
            desktop_id = desktop_file.relative_to(directory).as_posix().replace('/', '-')
            if desktop_id in by_id:
                continue
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                parser.read(desktop_file, encoding='utf-8')
                section = parser['Desktop Entry']
                if section.get('Type', 'Application').strip() != 'Application':
                    by_id[desktop_id] = None
                    continue
                if section.getboolean('Hidden', fallback=False) or section.getboolean('NoDisplay', fallback=False):
                    by_id[desktop_id] = None
                    continue
                if section.getboolean('Terminal', fallback=False):
                    by_id[desktop_id] = None
                    continue
                name = _localized_value(section, 'Name')
                exec_line = section.get('Exec', fallback='').strip()
                if not name or not exec_line:
                    by_id[desktop_id] = None
                    continue
                try_exec = section.get('TryExec', fallback='').strip()
                # TryExec must resolve to an *executable*; is_file() alone would
                # accept a 0644 regular file the shell could never run.
                if try_exec and shutil.which(try_exec) is None:
                    by_id[desktop_id] = None
                    continue
                icon = section.get('Icon', fallback='').strip()
                command = _expand_exec(exec_line, name=name, desktop_file=desktop_file, icon=icon)
                by_id[desktop_id] = DesktopApplication(
                    name=name,
                    command=command,
                    desktop_id=desktop_id,
                    comment=_localized_value(section, 'Comment'),
                )
            except (OSError, configparser.Error, KeyError, ValueError):
                by_id.setdefault(desktop_id, None)
    return sorted((app for app in by_id.values() if app is not None), key=lambda app: app.name.casefold())
