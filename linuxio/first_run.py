"""First-run permission & desktop integration helpers (pkexec, GNOME extension, .desktop)."""

from __future__ import annotations

import logging
import os
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from . import compositor, gnome, system

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SetupStatus:
    input_error: Optional[str]
    uinput_exists: bool
    uinput_writable: bool
    is_gnome: bool
    gnome_extension_installed: bool
    gnome_extension_enabled: Optional[bool]
    gnome_extension_outdated: bool
    gnome_bridge_active: bool
    # The bridge answers, but the extension loaded in the Shell predates
    # screen capture: the file on disk was updated and GNOME still runs the
    # cached old module until the next login.
    gnome_capture_supported: bool
    desktop_entry_installed: bool

    @property
    def needs_input_setup(self) -> bool:
        return bool(self.input_error) or not self.uinput_exists or not self.uinput_writable

    @property
    def needs_gnome_extension(self) -> bool:
        if not self.is_gnome:
            return False
        if not self.gnome_extension_installed:
            return True
        if self.gnome_extension_outdated:
            return True
        if self.gnome_bridge_active and not self.gnome_capture_supported:
            # Loaded but stale: ACTIVE for GNOME, no CaptureScreen for us.
            return True
        # Installed but not usable: disabled, or rejected by GNOME Shell as
        # INCOMPATIBLE/ERROR (enabled reports False for all of these).
        return self.gnome_extension_enabled is not True

    @property
    def needs_setup(self) -> bool:
        return self.needs_input_setup or self.needs_gnome_extension


def app_root_dir() -> Path:
    # Prefer the env var set by main.py (reliable inside AppImage).
    app_dir = os.environ.get("PYTINYTASK_APP_DIR")
    if app_dir:
        return Path(app_dir)
    return Path(__file__).resolve().parent.parent


def packaging_dir() -> Path:
    return app_root_dir() / "packaging"


def desktop_entry_path() -> Path:
    data_home = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return data_home / "applications" / "pytinytask.desktop"


def check_setup_status() -> SetupStatus:
    input_error = system.input_problem()
    uinput_exists = os.path.exists("/dev/uinput")
    uinput_writable = os.access("/dev/uinput", os.W_OK) if uinput_exists else False
    is_gnome = compositor.is_gnome()
    ext_installed = gnome.extension_installed() if is_gnome else False
    ext_enabled = gnome.extension_enabled() if is_gnome else None
    ext_outdated = gnome.extension_outdated() if is_gnome else False
    bridge_active = gnome.get_bridge() is not None if is_gnome else False
    # Only meaningful with a live bridge; get_bridge() refreshed it above.
    capture_ok = gnome.capture_supported() if bridge_active else True
    return SetupStatus(
        input_error=input_error,
        uinput_exists=uinput_exists,
        uinput_writable=uinput_writable,
        is_gnome=is_gnome,
        gnome_extension_installed=ext_installed,
        gnome_extension_enabled=ext_enabled,
        gnome_extension_outdated=ext_outdated,
        gnome_bridge_active=bridge_active,
        gnome_capture_supported=capture_ok,
        desktop_entry_installed=desktop_entry_path().is_file(),
    )


def build_input_rules_script(pkg_dir: Optional[Path] = None) -> str:
    pkg = pkg_dir or packaging_dir()
    rules = pkg / "70-pytinytask-uinput.rules"
    conf = pkg / "pytinytask-uinput.conf"
    if not rules.is_file() or not conf.is_file():
        raise FileNotFoundError(f"Missing packaging rule files in {pkg}")
    return (
        "set -euo pipefail; "
        f"install -m 0644 {shlex.quote(str(rules))} /etc/udev/rules.d/70-pytinytask-uinput.rules; "
        f"install -m 0644 {shlex.quote(str(conf))} /etc/modules-load.d/pytinytask-uinput.conf; "
        "modprobe uinput || true; "
        "udevadm control --reload-rules; "
        "udevadm trigger --action=add --name-match=uinput || true; "
        "udevadm trigger --subsystem-match=input || true"
    )


def apply_input_rules(pkg_dir: Optional[Path] = None) -> Tuple[bool, str]:
    """Install udev/uinput rules using pkexec (graphical Polkit prompt)."""
    pkg = pkg_dir or packaging_dir()
    rules_src = pkg / "70-pytinytask-uinput.rules"
    conf_src = pkg / "pytinytask-uinput.conf"
    if not rules_src.is_file() or not conf_src.is_file():
        return False, f"Missing packaging rule files in {pkg}"

    # Files inside a mounted AppImage live on a FUSE filesystem that rejects
    # every uid except the mounting user's -- root included -- so the elevated
    # `install` cannot even stat them ("Permission denied"). Stage readable
    # copies on a normal filesystem and point the elevated script at those.
    # The copies must survive until the elevated command has run.
    staged = Path(tempfile.mkdtemp(prefix="pytinytask-rules-"))
    try:
        try:
            os.chmod(staged, 0o755)
            rules = staged / rules_src.name
            conf = staged / conf_src.name
            shutil.copyfile(rules_src, rules)
            shutil.copyfile(conf_src, conf)
            os.chmod(rules, 0o644)
            os.chmod(conf, 0o644)
        except OSError as exc:
            return False, f"Could not stage rule files for the admin prompt: {exc}"

        script = build_input_rules_script(staged)
        elevator = shutil.which("pkexec") or shutil.which("sudo")
        if not elevator:
            return False, "Neither pkexec nor sudo was found. Run ./install.sh in a terminal."

        cmd: List[str] = [elevator, "bash", "-c", script]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
        except subprocess.TimeoutExpired:
            return False, "Administrator authentication timed out."
        except OSError as exc:
            return False, f"Could not launch {os.path.basename(elevator)}: {exc}"
    finally:
        shutil.rmtree(staged, ignore_errors=True)

    if res.returncode == 0:
        return True, "Global input permissions configured. If access is still denied, log out and back in."
    if res.returncode in (126, 127):
        return False, "Administrator authorization was cancelled."
    detail = (res.stderr or res.stdout or "").strip()
    return False, detail or f"Setup failed with exit code {res.returncode}."


def install_gnome_extension() -> Tuple[bool, str]:
    try:
        # A stale install from a previous PyTinyTask version is the classic
        # "it used to work" state. Reinstalling fixes the file on disk, but
        # GNOME Shell caches the imported module for the whole session, so the
        # new code only runs after logout/login (disable+enable re-runs the
        # already-imported old class; it never re-reads extension.js).
        def enable_help(dst):
            return (
                f"Installed GNOME extension to {dst}, but enabling it could not be confirmed. "
                "Log out and back in, then enable it from GNOME Extensions."
            )

        if gnome.extension_installed() and (gnome.extension_outdated() or not gnome.capture_supported()):
            if gnome.extension_outdated():
                dst = gnome.install_extension(enable=True)
                if gnome.extension_enabled() is False:
                    return True, enable_help(dst)
                done = "GNOME extension updated."
            elif gnome.extension_enabled() is False:
                # The file is current but the extension is disabled; enabling
                # it now is the only way it can load at the next login.
                dst = gnome.install_extension(enable=True)
                if gnome.extension_enabled() is not True:
                    return True, enable_help(dst)
                done = "GNOME extension enabled."
            else:
                # Already current on disk; the Shell just has not reloaded it.
                done = "The GNOME extension is already up to date."
            return True, (
                f"{done} Now log out and back in (GNOME only loads the extension "
                "at login), then reopen PyTinyTask."
            )
        state = gnome.extension_state()
        dst = gnome.install_extension(enable=True)
        if gnome.extension_enabled() is False:
            return True, enable_help(dst)
        if state == "INCOMPATIBLE":
            return True, (
                f"Installed GNOME extension to {dst}. "
                "Log out and back in so GNOME Shell loads it, then reopen PyTinyTask."
            )
        return True, (
            f"Installed GNOME extension to {dst}. "
            "Log out and back in once if GNOME Shell has not loaded it yet."
        )
    except Exception as exc:
        return False, f"Could not install GNOME extension: {exc}"


def _desktop_exec_quote(path: str) -> str:
    """Quote *path* as a single argument for a .desktop ``Exec`` field.

    The Desktop Entry Specification requires double quotes and backslash
    escapes — ``shlex.quote``'s single quotes are invalid there.
    """
    return '"' + (
        path.replace('\\', '\\\\')
        .replace('`', '\\`')
        .replace('$', '\\$')
        .replace('"', '\\"')
        .replace('%', '%%')
    ) + '"'


def ensure_desktop_entry(exec_target: Optional[str] = None) -> Path:
    """Create or update the user's application menu entry."""
    dst = desktop_entry_path()
    dst.parent.mkdir(parents=True, exist_ok=True)
    if exec_target is None:
        appimage = os.environ.get("APPIMAGE")
        if appimage:
            exec_target = _desktop_exec_quote(appimage)
        else:
            exec_target = _desktop_exec_quote(str(app_root_dir() / "pytinytask.sh"))

    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=PyTinyTask\n"
        "Comment=Macro recorder and player for Linux Wayland\n"
        f"Exec={exec_target}\n"
        "Icon=input-keyboard\n"
        "Terminal=false\n"
        "Categories=Utility;\n"
        "StartupWMClass=PyTinyTask\n"
    )
    dst.write_text(content, encoding="utf-8")
    updater = shutil.which("update-desktop-database")
    if updater:
        try:
            subprocess.run([updater, str(dst.parent)], capture_output=True, timeout=3, check=False)
        except subprocess.TimeoutExpired:
            # The entry itself was written; refreshing the cache is best-effort.
            logger.debug("update-desktop-database timed out; menu entry still created")
    return dst
