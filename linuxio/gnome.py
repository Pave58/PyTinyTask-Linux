"""Bridge to GNOME Shell / Mutter through the bundled PyTinyTask D-Bus extension."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, Deque, List, Optional, Tuple

from .minidbus import Connection, DBusError, Message, NameOwner

logger = logging.getLogger(__name__)

BUS_NAME = "org.pytinytask.GnomeBridge"
OBJECT_PATH = "/org/pytinytask/GnomeBridge"
INTERFACE = "org.pytinytask.GnomeBridge"
EXTENSION_UUID = "pytinytask-bridge@pytinytask.org"


class GnomeBridgeUnavailable(RuntimeError):
    pass


class BridgeMethodMissing(RuntimeError):
    """The extension loaded in GNOME Shell is older than this app expects.

    Raised instead of returning ``None`` so callers can tell "capture failed"
    apart from "the Shell is still running yesterday's extension.js", which is
    only fixed by logging out and back in (the Shell never re-reads the file
    within a session).
    """
    pass


def extension_source_dir() -> Path:
    """Return the bundled GNOME Shell extension directory."""
    return Path(__file__).resolve().parent.parent / "packaging" / "gnome-extension" / EXTENSION_UUID


def extension_install_dir() -> Path:
    """Return the user-local GNOME Shell extension installation directory."""
    data_home = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return data_home / "gnome-shell" / "extensions" / EXTENSION_UUID


def extension_installed() -> bool:
    return (extension_install_dir() / "extension.js").is_file()


def extension_state() -> Optional[str]:
    """Return the raw GNOME extension state token (e.g. ACTIVE, INACTIVE,
    INCOMPATIBLE), or None when ``gnome-extensions`` cannot report it."""
    exe = shutil.which("gnome-extensions")
    if not exe:
        return None
    try:
        res = subprocess.run(
            [exe, "info", EXTENSION_UUID],
            capture_output=True, text=True, timeout=3.0, check=False,
        )
        if res.returncode != 0:
            return None
        for line in res.stdout.splitlines():
            stripped = line.strip()
            if stripped.lower().startswith("state:"):
                return stripped.split(":", 1)[1].strip().upper()
        return None
    except Exception:
        return None


def extension_outdated() -> bool:
    """True when the installed ``extension.js`` differs from the bundled one.

    An extension present on disk but stale relative to the running app is the
    classic "it used to work" case: GNOME keeps reporting ACTIVE (the old
    code is loaded and fine), so nothing looks broken - until the app expects
    something the old extension does not provide (e.g. CaptureScreen), or the
    stale install turns INCOMPATIBLE after a GNOME upgrade and nothing hints
    that a reinstall is needed.
    """
    installed = extension_install_dir() / "extension.js"
    if not installed.is_file():
        return False  # missing is reported separately, not "outdated"
    bundled = extension_source_dir() / "extension.js"
    try:
        return installed.read_bytes() != bundled.read_bytes()
    except OSError:
        return False


def repair_extension() -> Tuple[bool, str]:
    """Reinstall the bundled extension so GNOME Shell loads it on next login.

    GNOME Shell caches imported extension modules for the lifetime of the
    session (``ReloadExtension`` is deprecated/unsupported and ``disable`` +
    ``enable`` reuses the already-imported module), so a logout/login is
    required for updated ``extension.js`` code to take effect.
    """
    install_extension(enable=True)
    return True, (
        "Extension updated. Log out and back in so GNOME Shell loads the new version, "
        "then reopen this dialog."
    )


# States that mean the extension is loaded or will load on the next login.
_ENABLED_STATES = ("ACTIVE", "ENABLED", "ACTIVATING")
# States that must not be mistaken for enabled even as substrings
# ("INACTIVE" contains "ACTIVE", "INCOMPATIBLE" contains neither token).
_DISABLED_STATES = ("INACTIVE", "DISABLED", "DEACTIVATING", "INCOMPATIBLE",
                    "ERROR", "OUT_OF_DATE", "UNINSTALLED", "INCOMPLETE", "UNKNOWN")


def extension_enabled() -> Optional[bool]:
    """Return True/False if ``gnome-extensions`` reports the state, or None if unknown."""
    state = extension_state()
    if state is None:
        return None
    if state.startswith(_DISABLED_STATES):
        return False
    if state.startswith(_ENABLED_STATES):
        return True
    return None


def shell_version_major() -> Optional[int]:
    """Return the running GNOME Shell major version, or None if undetectable."""
    exe = shutil.which("gnome-shell")
    if not exe:
        return None
    try:
        res = subprocess.run(
            [exe, "--version"],
            capture_output=True, text=True, timeout=3.0, check=False,
        )
        match = __import__("re").search(r"GNOME Shell\s+(\d+)", res.stdout)
        return int(match.group(1)) if match else None
    except Exception:
        return None


def install_extension(enable: bool = True) -> Path:
    """Copy the bundled GNOME Shell extension to ``~/.local/share/gnome-shell/extensions``."""
    src = extension_source_dir()
    if not (src / "extension.js").is_file():
        raise FileNotFoundError(f"Bundled GNOME extension not found at {src}")
    dst = extension_install_dir()
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, dirs_exist_ok=True)
    # The bundle ships a shell-version list frozen at build time. A rolling
    # distro (Arch/CachyOS) can run a newer GNOME Shell than any listed
    # version, and GNOME then refuses to load the extension as INCOMPATIBLE.
    # Patch the installed copy with the host's current version so the
    # extension keeps working across distro upgrades.
    host_version = shell_version_major()
    metadata_path = dst / "metadata.json"
    if host_version is not None and metadata_path.is_file():
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            versions = [str(v) for v in metadata.get("shell-version", [])]
            if str(host_version) not in versions:
                versions.append(str(host_version))
                metadata["shell-version"] = versions
                metadata_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        except (OSError, ValueError) as exc:
            logger.debug("Could not patch GNOME extension metadata: %s", exc)
    if enable:
        exe = shutil.which("gnome-extensions")
        if exe:
            # The copy already succeeded; a non-zero exit here only means the
            # user must enable the extension manually after the next login.
            try:
                proc = subprocess.run([exe, "enable", EXTENSION_UUID],
                                      capture_output=True, text=True, timeout=3.0, check=False)
                if proc.returncode != 0:
                    logger.warning(
                        "Copied %s but 'gnome-extensions enable' failed (exit %s): %s",
                        dst, proc.returncode, (proc.stderr or proc.stdout or "").strip(),
                    )
            except (OSError, subprocess.TimeoutExpired) as exc:
                logger.warning("Copied %s but could not enable it: %s", dst, exc)
    return dst


class GnomeBridge:
    """Owns the D-Bus connection to ``org.pytinytask.GnomeBridge``."""

    def __init__(self) -> None:
        self.conn = Connection()
        self.service = BUS_NAME
        self.pos_callbacks: List[Callable[[int, int, int], None]] = []
        self._match_installed = False
        self._cursor_owner: Optional[NameOwner] = None
        self.conn.signal_callbacks.append(self._on_signal)

    def _on_signal(self, msg: Message) -> None:
        if msg.path != OBJECT_PATH or msg.interface != INTERFACE or msg.member != "CursorPos":
            return
        if self._cursor_owner is None or not self._cursor_owner.matches(msg.sender):
            return
        now = time.perf_counter_ns()
        try:
            x, y = int(round(msg.body[0])), int(round(msg.body[1]))
        except (IndexError, TypeError, ValueError):
            return
        for cb in list(self.pos_callbacks):
            try:
                cb(x, y, now)
            except Exception:
                logger.debug("GNOME cursor callback failed", exc_info=True)

    def available(self) -> bool:
        return self.conn.name_has_owner(BUS_NAME)

    def has_method(self, member: str) -> bool:
        """True when the extension *loaded in the Shell* exports ``member``.

        The file on disk is not the source of truth here: GNOME Shell caches
        imported extension modules for the whole session, so an updated
        ``extension.js`` only takes effect after logout/login. Introspecting
        the exported object tells which code is answering. A peer that does
        not answer Introspect properly is given the benefit of the doubt: the
        real ``UnknownMethod`` on the actual call is the final word.
        """
        try:
            (xml,) = self.conn.call(
                BUS_NAME, OBJECT_PATH, "org.freedesktop.DBus.Introspectable", "Introspect",
                timeout=2.0,
            )
        except DBusError:
            return True
        if not xml or xml.strip() == "<node/>":
            return True
        return f'name="{member}"' in xml

    def _call(self, member: str, sig: str = "", body=(), timeout: float = 3.0):
        return self.conn.call(BUS_NAME, OBJECT_PATH, INTERFACE, member, sig, body, timeout=timeout)

    def _ensure_match(self) -> None:
        if self._match_installed:
            return
        if self._cursor_owner is None:
            self._cursor_owner = NameOwner(self.conn, BUS_NAME)
        self.conn.add_match(
            f"type='signal',sender='{BUS_NAME}',interface='{INTERFACE}',member='CursorPos',path='{OBJECT_PATH}'"
        )
        self._match_installed = True

    def start_cursor_feed(self, interval_ms: int = 8) -> bool:
        self._ensure_match()
        try:
            (ok,) = self._call("StartCursorFeed", "u", (max(4, int(interval_ms)),))
            return bool(ok)
        except DBusError as exc:
            raise GnomeBridgeUnavailable(f"GNOME bridge cursor feed failed: {exc}") from exc

    def stop_cursor_feed(self) -> None:
        try:
            self._call("StopCursorFeed")
        except DBusError:
            pass

    def cursor_once(self, timeout: float = 1.5) -> Optional[Tuple[int, int]]:
        try:
            x, y = self._call("GetCursorPos", timeout=timeout)
            return int(round(x)), int(round(y))
        except DBusError:
            return None

    def screens(self) -> List[dict]:
        try:
            (raw,) = self._call("GetScreens")
            return json.loads(raw) if raw else []
        except (DBusError, json.JSONDecodeError):
            return []

    def windows(self) -> List[dict]:
        try:
            (raw,) = self._call("GetWindows")
            return json.loads(raw) if raw else []
        except (DBusError, json.JSONDecodeError):
            return []

    def activate_window(self, window_id: str) -> None:
        safe = "".join(ch for ch in str(window_id) if ch.isalnum() or ch in "{}-")
        try:
            self._call("ActivateWindow", "s", (safe,))
        except DBusError:
            pass

    def maximize_window(self, window_id: str) -> None:
        safe = "".join(ch for ch in str(window_id) if ch.isalnum() or ch in "{}-")
        try:
            self._call("MaximizeWindow", "s", (safe,))
        except DBusError:
            pass

    def capture_screen(self, include_cursor: bool = False, timeout: float = 8.0):
        """Capture the screen from inside GNOME Shell and return a PIL RGB image.

        The bridge extension runs in the Shell process and uses the Shell's
        own screenshot object, so this never goes through the D-Bus caller
        allowlist and never triggers the flash effect or shutter sound. The
        extension writes the PNG under the runtime directory and returns the
        path (no pixel data crosses D-Bus, which has per-message size limits);
        this side reads it and deletes it afterwards.
        Returns ``None`` when the capture fails.

        Raises :class:`BridgeMethodMissing` when the loaded extension does not
        implement ``CaptureScreen`` at all. GNOME Shell caches imported
        extension modules for the lifetime of the session, so after updating
        the extension on disk the old code keeps answering until the user logs
        out and back in; an ``UnknownMethod`` here is the one unmistakable
        sign of that, and it must not be mistaken for a transient failure.
        """
        from urllib.parse import unquote, urlparse
        from PIL import Image
        try:
            ok, location = self._call(
                "CaptureScreen", "b", (bool(include_cursor),), timeout=timeout,
            )
        except DBusError as exc:
            if exc.name == "org.freedesktop.DBus.Error.UnknownMethod":
                raise BridgeMethodMissing(
                    "the GNOME extension loaded in this session has no CaptureScreen method "
                    "(an older version is still loaded; log out and back in)"
                ) from exc
            logger.debug("GNOME bridge CaptureScreen D-Bus call failed", exc_info=True)
            return None
        if not ok or not location:
            return None
        path = unquote(urlparse(location).path) if "://" in location else location
        try:
            with Image.open(path) as image:
                image.load()
                return image.convert("RGB")
        except Exception:
            logger.debug("GNOME bridge capture returned an invalid image", exc_info=True)
            return None
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def close(self) -> None:
        try:
            self.stop_cursor_feed()
        finally:
            self.conn.close()


class GnomeCursorTracker:
    """Continuous cursor position feed (ref-counted; active only while needed)."""

    def __init__(self, bridge: GnomeBridge, interval_ms: int = 8):
        self.bridge = bridge
        self.interval_ms = interval_ms
        self._lock = threading.Lock()
        self._refs = 0
        self.pos: Optional[Tuple[int, int]] = None
        self.pos_ns = 0
        self.updates: Deque[int] = deque(maxlen=1024)
        self.listeners: List[Callable[[int, int, int], None]] = []
        self._first = threading.Event()
        self.count = 0

    def _on_pos(self, x: int, y: int, t_ns: int) -> None:
        self.pos = (x, y)
        self.pos_ns = t_ns
        self.updates.append(t_ns)
        self.count += 1
        self._first.set()
        for cb in list(self.listeners):
            try:
                cb(x, y, t_ns)
            except Exception:
                logger.debug("GNOME tracker listener failed", exc_info=True)

    def acquire(self, wait: float = 0.5) -> bool:
        with self._lock:
            self._refs += 1
            first_user = self._refs == 1
            if first_user:
                self._first.clear()
                self.bridge.pos_callbacks.append(self._on_pos)
                try:
                    self.bridge.start_cursor_feed(self.interval_ms)
                except Exception:
                    if self._on_pos in self.bridge.pos_callbacks:
                        self.bridge.pos_callbacks.remove(self._on_pos)
                    self._refs -= 1
                    raise
        return self._first.wait(wait) or self.pos is not None

    def release(self) -> None:
        with self._lock:
            if self._refs <= 0:
                return
            self._refs -= 1
            if self._refs:
                return
            if self._on_pos in self.bridge.pos_callbacks:
                self.bridge.pos_callbacks.remove(self._on_pos)
            # Stop the feed under the same lock acquire() uses to start it,
            # otherwise a concurrent acquire could have its fresh feed torn down.
            self.bridge.stop_cursor_feed()

    @property
    def running(self) -> bool:
        return self._refs > 0

    def changed_since(self, t_ns: int) -> bool:
        return bool(self.updates) and self.updates[-1] >= t_ns


_bridge: Optional[GnomeBridge] = None
_tracker: Optional[GnomeCursorTracker] = None
_bridge_lock = threading.Lock()
_bridge_error: Optional[str] = None
# Whether the extension *loaded in the Shell* implements CaptureScreen. False
# while the file on disk is new but the Shell still runs the previous session's
# cached module; see GnomeBridge.has_method().
_capture_supported = True


def capture_supported() -> bool:
    """True when the loaded bridge can capture the screen (see has_method)."""
    return _capture_supported


def mark_capture_unsupported() -> None:
    """Latch that the loaded extension lacks CaptureScreen (UnknownMethod)."""
    global _capture_supported
    _capture_supported = False


def get_bridge() -> Optional[GnomeBridge]:
    """Return the shared GNOME bridge, or ``None`` when unavailable."""
    global _bridge, _bridge_error, _capture_supported
    with _bridge_lock:
        if _bridge is not None and not _bridge.conn.closed:
            return _bridge
        try:
            bridge = GnomeBridge()
            if not bridge.available():
                state = extension_state()
                if not extension_installed():
                    _bridge_error = (
                        f"GNOME bridge extension ({EXTENSION_UUID}) is not installed; "
                        "install it from the setup dialog (Desktop Setup)."
                    )
                elif extension_outdated():
                    # Checked before the disabled/incompatible states: an old
                    # install is the root cause in every one of them (enabling
                    # it would just load the stale code back), and the fix is
                    # the same - Desktop Setup updates it, then logout/login.
                    _bridge_error = (
                        f"GNOME bridge extension ({EXTENSION_UUID}) is installed from an older "
                        "PyTinyTask version. Use Desktop Setup to update it, then log out and back in."
                    )
                elif state in ("INCOMPATIBLE", "OUT_OF_DATE"):
                    _bridge_error = (
                        f"GNOME bridge extension ({EXTENSION_UUID}) is installed but marked "
                        f"{state} by GNOME Shell. Reinstall it from the setup dialog to update "
                        "it for this GNOME version, then log out and back in."
                    )
                elif state == "ERROR":
                    _bridge_error = (
                        f"GNOME bridge extension ({EXTENSION_UUID}) failed to load inside GNOME Shell "
                        f"(check 'journalctl --user -b | grep -i {EXTENSION_UUID}'); reinstall it "
                        "from the setup dialog."
                    )
                elif extension_enabled() is False:
                    _bridge_error = (
                        f"GNOME bridge extension ({EXTENSION_UUID}) is installed but disabled; "
                        f"run 'gnome-extensions enable {EXTENSION_UUID}' and log out/in."
                    )
                else:
                    _bridge_error = (
                        f"{BUS_NAME} is not active on the session bus "
                        "(log out and back in after enabling the GNOME extension)."
                    )
                bridge.close()
                return None
            # The bridge is up, but the Shell may still be running an older
            # extension.js (it never re-reads the file within a session). Cursor
            # and window calls still work on old versions, so the bridge stays
            # usable; only screen capture is unavailable and says so.
            _capture_supported = bridge.has_method("CaptureScreen")
            if not _capture_supported:
                logger.warning(
                    "GNOME bridge %s is loaded but has no CaptureScreen: the extension was "
                    "updated on disk but GNOME Shell still runs the old code. Log out and back in.",
                    EXTENSION_UUID,
                )
            _bridge = bridge
            _bridge_error = None
            return bridge
        except Exception as exc:
            _bridge_error = f"D-Bus session bus unavailable: {exc}"
            return None


def bridge_error() -> Optional[str]:
    return _bridge_error


def capture_setup_problem() -> Optional[str]:
    """Explain why screen capture through the extension is unavailable, or ``None``.

    Screen capture (footage and image search) on GNOME goes through the Shell
    extension only. Two states cannot be fixed by the user without being told:

    * the extension is missing, outdated or disabled - Desktop Setup installs
      or updates it;
    * the extension is already up to date on disk but GNOME Shell still runs
      the version imported at login - it never re-reads the file within a
      session, so only a logout/login activates it. Nothing is left to click
      on, which is exactly why this has to be said out loud.

    The caller decides whether this is a GNOME session at all.
    """
    bridge = get_bridge()  # refreshes bridge_error() and the CaptureScreen probe
    if bridge is None:
        # _capture_supported can still hold its initial True from before the
        # bridge was ever queried; absence of the bridge takes precedence.
        return (
            "Screen capture (footage and image search) needs the PyTinyTask GNOME Shell "
            "extension. Open Desktop Setup to install or update it, then log out and back in."
        )
    if capture_supported():
        return None
    if extension_outdated():
        return (
            "Open Desktop Setup to update the PyTinyTask GNOME Shell extension for screen capture, "
            "then log out and back in."
        )
    return (
        "Screen capture (footage and image search) is paused until you log out and "
        "back in: the PyTinyTask GNOME Shell extension was updated, but GNOME only "
        "loads the new version at login."
    )


def get_tracker() -> Optional[GnomeCursorTracker]:
    global _tracker
    bridge = get_bridge()
    if bridge is None:
        return None
    with _bridge_lock:
        if _tracker is None or _tracker.bridge is not bridge:
            _tracker = GnomeCursorTracker(bridge)
        return _tracker
