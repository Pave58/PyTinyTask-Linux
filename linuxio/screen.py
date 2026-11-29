"""Monitor geometry and screenshots on Wayland (KDE first, X11 as fallback).

Coordinates everywhere in PyTinyTask are the compositor's *logical* global
coordinates (what KWin reports as the cursor position).  Screenshots are
resampled to that space so templates, clicks and footage line up even with
fractional scaling.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

Rect = Tuple[int, int, int, int]
_CACHE_TTL = 30.0

_lock = threading.Lock()
_monitors: List[dict] = []
_monitors_at = 0.0
_refreshing = False
_detect_seq = 0
_published_seq = 0


def session_type() -> str:
    return (os.environ.get("XDG_SESSION_TYPE") or ("wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11")).lower()


def is_wayland() -> bool:
    return session_type() == "wayland"


def _is_kde_session() -> bool:
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP", "") + ":" +
               os.environ.get("XDG_SESSION_DESKTOP", "")).upper()
    return "KDE" in desktop or "PLASMA" in desktop


def _is_gnome_session() -> bool:
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP", "") + ":" +
               os.environ.get("XDG_SESSION_DESKTOP", "")).upper()
    return any(name in desktop for name in ("GNOME", "MUTTER", "PANTHEON"))


# ── monitors ───────────────────────────────────────────────────────────────
def _from_kwin() -> List[dict]:
    if not _is_kde_session():
        return []
    from . import kwin
    bridge = kwin.get_bridge()
    if bridge is None:
        return []
    out = []
    for s in bridge.screens():
        w, h = int(s.get("w", 0)), int(s.get("h", 0))
        if w > 0 and h > 0:
            out.append({"name": s.get("name", ""), "rect": (int(s["x"]), int(s["y"]), int(s["x"]) + w, int(s["y"]) + h),
                        "scale": float(s.get("scale", 1) or 1)})
    return out


def _unwrap_busctl_json(value):
    """Convert busctl's typed JSON tree into ordinary Python containers."""
    if isinstance(value, list):
        return [_unwrap_busctl_json(item) for item in value]
    if not isinstance(value, dict) or "type" not in value or "data" not in value:
        return value
    kind = value.get("type", "")
    data = value.get("data")
    if kind.startswith("a{") and isinstance(data, dict):
        return {key: _unwrap_busctl_json(item) for key, item in data.items()}
    if kind.startswith("a{") and isinstance(data, list):
        result = {}
        for entry in data:
            pair = entry.get("data") if isinstance(entry, dict) else entry
            if isinstance(pair, list) and len(pair) == 2:
                result[pair[0]] = _unwrap_busctl_json(pair[1])
        return result
    if isinstance(data, list):
        return [_unwrap_busctl_json(item) for item in data]
    return _unwrap_busctl_json(data)


def _parse_mutter_state(payload) -> List[dict]:
    """Parse Mutter DisplayConfig.GetCurrentState() typed JSON response."""
    state = _unwrap_busctl_json(payload)
    if not isinstance(state, list) or len(state) != 4:
        return []
    monitors, logical_monitors, properties = state[1:]
    layout_mode = properties.get("layout-mode", 1) if isinstance(properties, dict) else 1
    if not isinstance(monitors, list) or not isinstance(logical_monitors, list):
        return []

    active_modes = {}
    for monitor in monitors:
        # GetCurrentState returns each monitor as
        # (identity(ssss), modes, properties).
        if not isinstance(monitor, list) or len(monitor) < 2:
            continue
        identity, modes = monitor[0], monitor[1]
        if not isinstance(identity, list) or not identity or not isinstance(modes, list):
            continue
        connector = identity[0]
        for mode in modes:
            # Mode tuple: (id, width, height, refresh, scale, scales, props)
            if not isinstance(mode, list) or len(mode) < 7 or not isinstance(mode[6], dict):
                continue
            if mode[6].get("is-current"):
                try:
                    active_modes[connector] = (int(mode[1]), int(mode[2]))
                except (TypeError, ValueError):
                    pass
                break

    out = []
    for logical in logical_monitors:
        if not isinstance(logical, list) or len(logical) < 6:
            continue
        x, y, scale, transform, _primary, members = logical[:6]
        if not isinstance(members, list) or not members:
            continue
        dimensions = [active_modes.get(member[0], (0, 0)) for member in members
                      if isinstance(member, list) and member]
        dimensions = [(w, h) for w, h in dimensions if w > 0 and h > 0]
        if not dimensions:
            continue
        width = max(w for w, _h in dimensions)
        height = max(h for _w, h in dimensions)
        if int(transform) in (1, 3, 5, 7):
            width, height = height, width
        scale = float(scale) or 1.0
        if layout_mode == 1:
            width, height = int(round(width / scale)), int(round(height / scale))
        if width > 0 and height > 0:
            name = "+".join(str(member[0]) for member in members if isinstance(member, list) and member)
            out.append({"name": name, "rect": (int(x), int(y), int(x) + width, int(y) + height), "scale": scale})
    return out


def _from_mutter() -> List[dict]:
    """Read GNOME/Mutter logical monitor geometry without XWayland guesses."""
    if not is_wayland() or not _is_gnome_session():
        return []
    busctl = shutil.which("busctl")
    if busctl:
        try:
            result = subprocess.run(
                [busctl, "--user", "--json=short", "call", "org.gnome.Mutter.DisplayConfig",
                 "/org/gnome/Mutter/DisplayConfig", "org.gnome.Mutter.DisplayConfig", "GetCurrentState"],
                capture_output=True, text=True, timeout=3.0, check=True,
            )
            parsed = _parse_mutter_state(json.loads(result.stdout))
            if parsed:
                return parsed
        except Exception as exc:
            logger.debug("Mutter monitor query failed: %s", exc)
    from . import gnome
    bridge = gnome.get_bridge()
    if bridge is None:
        return []
    out = []
    for s in bridge.screens():
        w, h = int(s.get("w", 0)), int(s.get("h", 0))
        if w > 0 and h > 0:
            out.append({"name": s.get("name", ""), "rect": (int(s["x"]), int(s["y"]), int(s["x"]) + w, int(s["y"]) + h),
                        "scale": float(s.get("scale", 1) or 1)})
    return out


def _parse_wlr_randr(text: str) -> List[dict]:
    """Parse the read-only, human-readable output of wlr-randr."""
    out = []
    current = None
    for line in str(text or "").splitlines() + [""]:
        if line and not line[0].isspace():
            if current:
                _append_wlr_monitor(out, current)
            current = {"name": line.split(maxsplit=1)[0]}
            continue
        if current is None:
            continue
        stripped = line.strip()
        if stripped.startswith("Enabled:"):
            current["enabled"] = stripped.split(":", 1)[1].strip().lower() == "yes"
        elif stripped.startswith("Position:"):
            match = re.match(r"(-?\d+)\s*,\s*(-?\d+)", stripped.split(":", 1)[1].strip())
            if match:
                current["x"], current["y"] = map(int, match.groups())
        elif stripped.startswith("Scale:"):
            try:
                current["scale"] = float(stripped.split(":", 1)[1])
            except ValueError:
                pass
        elif stripped.startswith("Transform:"):
            current["transform"] = stripped.split(":", 1)[1].strip().lower()
        else:
            mode = re.match(r"(\d+)x(\d+)\s+px,.*\(current\)", stripped)
            if mode:
                current["mode"] = (int(mode.group(1)), int(mode.group(2)))
    if current:
        _append_wlr_monitor(out, current)
    return out


def _append_wlr_monitor(out: list, data: dict) -> None:
    if not data.get("enabled") or "mode" not in data:
        return
    width, height = data["mode"]
    if data.get("transform") in {"90", "270", "flipped-90", "flipped-270"}:
        width, height = height, width
    scale = float(data.get("scale", 1.0) or 1.0)
    if scale <= 0:
        return
    width, height = int(round(width / scale)), int(round(height / scale))
    if width <= 0 or height <= 0:
        return
    x, y = int(data.get("x", 0)), int(data.get("y", 0))
    out.append({"name": data["name"], "rect": (x, y, x + width, y + height), "scale": scale})


def _from_wlr_randr() -> List[dict]:
    """Query wlroots output geometry for Sway and similar Wayland desktops."""
    if not is_wayland():
        return []
    exe = shutil.which("wlr-randr")
    if not exe:
        return []
    try:
        result = subprocess.run([exe], capture_output=True, text=True, timeout=3.0, check=True)
        return _parse_wlr_randr(result.stdout)
    except Exception as exc:
        logger.debug("wlr-randr monitor query failed: %s", exc)
        return []


def _from_kscreen() -> List[dict]:
    exe = shutil.which("kscreen-doctor")
    if not exe:
        return []
    try:
        raw = subprocess.run([exe, "-j"], capture_output=True, text=True, timeout=4).stdout
        data = json.loads(raw)
    except Exception:
        return []
    out = []
    for o in data.get("outputs", []):
        if not o.get("enabled", True):
            continue
        scale = float(o.get("scale", 1) or 1)
        size = o.get("size") or {}
        pos = o.get("pos") or {}
        w, h = int(size.get("width", 0)), int(size.get("height", 0))
        if o.get("rotation") in (2, 8):  # rotated 90/270 degrees
            w, h = h, w
        if w <= 0 or h <= 0:
            continue
        w, h = int(round(w / scale)), int(round(h / scale))
        x, y = int(pos.get("x", 0)), int(pos.get("y", 0))
        out.append({"name": o.get("name", ""), "rect": (x, y, x + w, y + h), "scale": scale})
    return out


def _from_xrandr() -> List[dict]:
    exe = shutil.which("xrandr")
    if not exe:
        return []
    try:
        text = subprocess.run([exe, "--query"], capture_output=True, text=True, timeout=3).stdout
    except Exception:
        return []
    out = []
    for m in re.finditer(r"^(\S+) connected (?:primary )?(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", text, re.M):
        name, w, h, x, y = m.group(1), *map(int, m.groups()[1:])
        out.append({"name": name, "rect": (x, y, x + w, y + h), "scale": 1.0})
    return out


def _from_env() -> List[dict]:
    m = re.match(r"(\d+)x(\d+)$", os.environ.get("PYTINYTASK_SCREEN", ""))
    if m:
        return [{"name": "env", "rect": (0, 0, int(m.group(1)), int(m.group(2))), "scale": 1.0}]
    return []


def _detect() -> List[dict]:
    for source in (_from_env, _from_kwin, _from_mutter, _from_wlr_randr, _from_kscreen, _from_xrandr):
        try:
            found = source()
        except Exception:
            logger.debug("monitor source %s failed", source.__name__, exc_info=True)
            continue
        if found:
            logger.debug("monitors from %s: %s", source.__name__, found)
            return sorted(found, key=lambda m: (m["rect"][1], m["rect"][0]))
    return [{"name": "fallback", "rect": (0, 0, 1920, 1080), "scale": 1.0}]


def _begin_detection() -> int:
    global _detect_seq
    with _lock:
        _detect_seq += 1
        return _detect_seq


def _publish_detection(found: List[dict], seq: int) -> None:
    global _monitors, _monitors_at, _published_seq
    with _lock:
        # A detection started later already published; an older result must
        # not overwrite the fresher geometry.
        if seq < _published_seq:
            return
        _monitors, _monitors_at = found, time.monotonic()
        _published_seq = seq


def _refresh_async() -> None:
    global _refreshing
    with _lock:
        if _refreshing:
            return
        _refreshing = True

    def work():
        global _refreshing
        try:
            seq = _begin_detection()
            found = _detect()
            _publish_detection(found, seq)
        finally:
            with _lock:
                _refreshing = False

    threading.Thread(target=work, name="MonitorRefresh", daemon=True).start()


def get_monitors(refresh: bool = False) -> List[dict]:
    with _lock:
        have = bool(_monitors)
        fresh = have and (time.monotonic() - _monitors_at) < _CACHE_TTL
    if refresh or not have:
        seq = _begin_detection()
        found = _detect()
        _publish_detection(found, seq)
        with _lock:
            return list(_monitors)
    if not fresh:
        _refresh_async()
    with _lock:
        return list(_monitors)


def get_monitor_rects() -> List[Rect]:
    return [m["rect"] for m in get_monitors()]


def get_virtual_screen_rect() -> Rect:
    rects = get_monitor_rects()
    return (min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects))


def physical_scale() -> float:
    mons = get_monitors()
    return float(mons[0].get("scale", 1.0)) if mons else 1.0


# ── screenshots ────────────────────────────────────────────────────────────
_methods_tried: Dict[str, str] = {}
_last_method: Optional[str] = None
_last_frame = (0.0, None, None)  # (monotonic time, PIL image, normalized virtual rect)
_grab_lock = threading.Lock()
_kwin_connection = None
_kwin_connection_lock = threading.Lock()


def _tmp_path(ext: str) -> str:
    base = "/dev/shm" if os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK) else (
        os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())
    return os.path.join(base, f"pytinytask-{os.getuid()}-{uuid.uuid4().hex[:10]}{ext}")


def _run_to_file(cmd_builder, ext=".png", timeout=8.0):
    from PIL import Image
    path = _tmp_path(ext)
    try:
        subprocess.run(cmd_builder(path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=timeout, check=False)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            img = Image.open(path)
            img.load()
            return img.convert("RGB")
    except Exception as exc:
        _methods_tried[cmd_builder.__name__] = str(exc)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return None


def _grab_spectacle():
    exe = shutil.which("spectacle")
    if not exe:
        return None

    def build(path):
        return [exe, "-b", "-n", "-f", "-o", path]
    return _run_to_file(build)


def _grab_kwin():
    """Ask KWin for a screenshot directly over D-Bus without starting Spectacle."""
    from pathlib import Path
    from urllib.parse import unquote, urlparse
    from PIL import Image
    from .minidbus import Connection, DBusError

    global _kwin_connection
    with _kwin_connection_lock:
        connection = _kwin_connection
        if connection is None or connection.closed:
            try:
                connection = Connection()
                _kwin_connection = connection
            except DBusError:
                _kwin_connection = None
                return None

    if not connection.name_has_owner("org.kde.KWin"):
        return None

    result = connection.call(
        "org.kde.KWin",
        "/Screenshot",
        "org.kde.kwin.Screenshot",
        "screenshotFullscreen",
        timeout=8.0,
    )
    if not result or not isinstance(result[0], str):
        return None

    location = result[0]
    parsed = urlparse(location)
    path = unquote(parsed.path) if parsed.scheme == "file" else location
    if not path or not Path(path).is_file():
        return None

    try:
        with Image.open(path) as image:
            image.load()
            return image.convert("RGB")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _grab_grim():
    exe = shutil.which("grim")
    return _run_to_file(lambda p: [exe, p]) if exe else None


def _grab_gnome():
    exe = shutil.which("gnome-screenshot")
    return _run_to_file(lambda p: [exe, "-f", p]) if exe else None


def _grab_gnome_shell():
    """Ask GNOME Shell for a screenshot over D-Bus with the flash effect off.

    ``gnome-screenshot`` always asks for the flash (and the camera sound),
    which is why footage capture at several frames per second made the whole
    screen blink.  ``org.gnome.Shell.Screenshot`` takes the flash as an
    argument, so no visible effect is produced at all.

    The Shell only accepts calls from a fixed allowlist (SettingsDaemon, the
    portal backends and, before GNOME 49, gnome-screenshot). Any other caller
    gets ``AccessDenied``; this is reported through ``_methods_tried`` so the
    caller can tell a denied API apart from a missing one, and no temporary
    file is created in that case.
    """
    from pathlib import Path
    from urllib.parse import unquote, urlparse
    from PIL import Image
    from .minidbus import Connection, DBusError

    conn = None
    created = []
    try:
        conn = Connection()
        if not conn.name_has_owner("org.gnome.Shell.Screenshot"):
            return None
        path = _tmp_path(".png")
        created.append(path)
        success, filename_used = conn.call(
            "org.gnome.Shell.Screenshot", "/org/gnome/Shell/Screenshot",
            "org.gnome.Shell.Screenshot", "Screenshot", "bbs", (False, False, path),
            timeout=8.0,
        )
        if not success:
            return None
        used = unquote(urlparse(filename_used).path) if filename_used else path
        if used not in created:
            created.append(used)
        if not Path(used).is_file():
            return None
        with Image.open(used) as image:
            image.load()
            return image.convert("RGB")
    except DBusError as exc:
        _methods_tried["gnome_shell"] = str(exc)
        return None
    finally:
        if conn is not None:
            conn.close()
        for leftover in created:
            try:
                os.remove(leftover)
            except OSError:
                pass


def _grab_gnome_bridge():
    """Capture through the bundled GNOME Shell extension (no flash, no sound).

    The extension runs inside the Shell process, so it is not subject to the
    ``org.gnome.Shell.Screenshot`` caller allowlist and never triggers the
    flash effect. This is the only GNOME capture path that works on every
    GNOME version without the screen blinking, so it is tried first.
    """
    from . import gnome
    bridge = gnome.get_bridge()
    if bridge is None:
        _methods_tried["gnome_bridge"] = gnome.bridge_error() or "GNOME bridge unavailable"
        return None
    if not gnome.capture_supported():
        # The Shell still runs an older extension.js (cached for this whole
        # session even though the file on disk is already up to date). No
        # point in a D-Bus round-trip per footage frame; report the one fix.
        _methods_tried["gnome_bridge"] = _STALE_EXTENSION_MESSAGE
        return None
    try:
        img = bridge.capture_screen()
    except gnome.BridgeMethodMissing as exc:
        # Not a transient failure: the Shell is running an older extension.js
        # (cached for this whole session). Remember it so the per-frame loop
        # stops paying a D-Bus round-trip, and report the one real fix.
        gnome.mark_capture_unsupported()
        _methods_tried["gnome_bridge"] = str(exc)
        return None
    if img is None:
        _methods_tried["gnome_bridge"] = "bridge capture failed (update the extension from Desktop Setup)"
    return img


_STALE_EXTENSION_MESSAGE = (
    "the GNOME extension loaded in this session is older than this app and has no "
    "CaptureScreen; it was updated on disk but GNOME Shell only loads it after you "
    "log out and back in"
)


def _grab_portal():
    """xdg-desktop-portal Screenshot (no UI; the first call may ask for permission)."""
    from PIL import Image
    from .minidbus import Connection, DBusError
    from urllib.parse import unquote, urlparse
    try:
        conn = Connection()
    except Exception:
        return None
    try:
        token = "pytt" + uuid.uuid4().hex[:8]
        sender = conn.unique_name.lstrip(":").replace(".", "_")
        handle = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        done = threading.Event()
        result = {}

        def on_signal(msg):
            if msg.path == handle and msg.member == "Response":
                result["code"], result["data"] = msg.body[0], msg.body[1]
                done.set()
        conn.signal_callbacks.append(on_signal)
        conn.add_match(f"type='signal',interface='org.freedesktop.portal.Request',path='{handle}'")
        conn.call("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                  "org.freedesktop.portal.Screenshot", "Screenshot", "sa{sv}",
                  ("", {"handle_token": ("s", token), "interactive": ("b", False)}), timeout=5.0)
        if not done.wait(10.0) or result.get("code") != 0:
            return None
        uri = result["data"].get("uri")
        if not uri:
            return None
        path = unquote(urlparse(uri).path)
        try:
            img = Image.open(path)
            img.load()
            return img.convert("RGB")
        finally:
            # The portal hands us a file it will not clean up itself.
            try:
                os.remove(path)
            except OSError:
                pass
    except DBusError:
        return None
    finally:
        conn.close()


def _grab_pipewire_checked():
    """PipeWire ScreenCast with a geometry sanity check against the desktop.

    A stream from a single monitor stretched over the whole virtual desktop
    would silently misalign image matching on multi-monitor setups, and a
    portal denial must not re-open its dialog on every footage frame: both
    are handled here so the backend can sit in the per-frame chain.
    """
    from . import pipewire_capture
    img = pipewire_capture.grab()
    if img is None:
        return None
    try:
        left, top, right, bottom = get_virtual_screen_rect()
        want_w, want_h = right - left, bottom - top
    except Exception:
        return img
    got_w, got_h = img.size
    # Only exact shapes are trusted; grab() rescales otherwise and template
    # matching runs in logical coordinates.
    if got_w == want_w and got_h == want_h:
        return img
    # A physical (HiDPI) frame of the same monitor is exactly 2x in each axis.
    if got_w == want_w * 2 and got_h == want_h * 2:
        return img
    _methods_tried["pipewire"] = (
        f"stream is {got_w}x{got_h}, desktop is {want_w}x{want_h}"
    )
    return None


def _grab_imagegrab():
    from PIL import ImageGrab
    try:
        return ImageGrab.grab(all_screens=True).convert("RGB")
    except TypeError:
        return ImageGrab.grab().convert("RGB")


def _is_sway_session() -> bool:
    if os.environ.get("SWAYSOCK"):
        return True
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP", "") + ":" +
               os.environ.get("XDG_SESSION_DESKTOP", "")).upper()
    return "SWAY" in desktop


def _method_order() -> List[str]:
    forced = os.environ.get("PYTINYTASK_CAPTURE")
    if forced:
        return [forced]
    if is_wayland():
        if _is_kde_session():
            order = ["kwin", "portal", "grim", "gnome_shell", "imagegrab", "gnome", "spectacle"]
        elif _is_gnome_session():
            # The bundled Shell extension captures from inside the Shell
            # process: no caller allowlist, no flash, no shutter sound, and it
            # works on every GNOME version. It is the only automatic capture
            # path on GNOME: PipeWire ScreenCast keeps GNOME's "screen is
            # being shared" indicator up for as long as the app runs (a
            # recorder must not look like it is transmitting the screen), and
            # everything else either flashes or is denied by the Shell's
            # caller allowlist. org.gnome.Shell.Screenshot takes the flash as
            # an argument but the Shell only accepts a fixed caller allowlist
            # (anyone else gets AccessDenied), the gnome-screenshot CLI is
            # allowlisted only up to GNOME 48 while always asking for
            # flash=TRUE, and xdg-desktop-portal Screenshot also triggers the
            # Shell flash on GNOME. On Wayland, Pillow's imagegrab either
            # shells out to that same CLI (no XCB) or reads the XWayland root
            # window (XCB: flash-free but a false black frame on a GNOME
            # session). A screen that blinks, turns black, or shows a sharing
            # indicator is worse than no footage, so none of those go in the
            # chain: when the extension is stale the app says to log out and
            # back in instead of silently switching to a worse path.
            order = ["gnome_bridge"]
        elif _is_sway_session():
            order = ["grim", "portal", "gnome_shell", "imagegrab", "gnome", "spectacle"]
        else:
            order = ["portal", "grim", "gnome_shell", "imagegrab", "gnome", "spectacle"]
    else:
        order = ["imagegrab", "kwin", "gnome_shell", "gnome", "grim", "portal", "spectacle"]
    if _last_method in order:
        order.remove(_last_method)
        order.insert(0, _last_method)
    return order


_IMPLS = {"pipewire": _grab_pipewire_checked, "kwin": _grab_kwin, "spectacle": _grab_spectacle,
          "portal": _grab_portal, "grim": _grab_grim, "gnome": _grab_gnome,
          "gnome_shell": _grab_gnome_shell, "gnome_bridge": _grab_gnome_bridge,
          "imagegrab": _grab_imagegrab}


def capture_method() -> Optional[str]:
    return _last_method


# Methods that failed recently are skipped for a short while so a per-frame
# capture loop (footage at 3 fps, image search) does not pay for a probe on
# every frame: the portal alone can block for seconds waiting on a dialog.
_BACKOFF_SECONDS = 5.0
_backoff: Dict[str, float] = {}


def _in_backoff(name: str) -> bool:
    until = _backoff.get(name)
    if until is None:
        return False
    if time.monotonic() >= until:
        del _backoff[name]
        return False
    return True


def _mark_failed(name: str) -> None:
    _backoff[name] = time.monotonic() + _BACKOFF_SECONDS


def _failure_details() -> str:
    return "; ".join(f"{name}: {detail}" for name, detail in _methods_tried.items())


def _grab_full():
    global _last_method
    for name in _method_order():
        # Backoff applies to every backend, including the last successful one:
        # a portal that timed out must not be retried on every frame.
        if _in_backoff(name):
            continue
        try:
            img = _IMPLS[name]()
        except Exception as exc:
            _methods_tried[name] = str(exc)
            _mark_failed(name)
            continue
        if img is not None:
            _last_method = name
            return img
        _mark_failed(name)
    return None


def grab(bbox: Optional[Rect] = None, max_age: float = 0.0):
    """Screenshot of the virtual desktop in logical coordinates (PIL RGB image)."""
    global _last_frame
    from PIL import Image
    with _grab_lock:
        now = time.monotonic()
        full = None
        frame_rect = None
        if max_age > 0 and _last_frame[1] is not None and now - _last_frame[0] <= max_age:
            full = _last_frame[1]
            frame_rect = _last_frame[2] if len(_last_frame) > 2 else None
        if full is None:
            full = _grab_full()
            if full is None:
                details = _failure_details()
                message = (
                    "Screen capture failed. Check the desktop screenshot permission or install a "
                    "compatible capture backend."
                )
                if _is_gnome_session() and is_wayland():
                    if "log out and back in" in details:
                        # The stale-extension case: the one fix is relogin.
                        message = (
                            "GNOME screen capture needs a session restart: the updated "
                            "PyTinyTask Shell extension is installed, but GNOME Shell keeps "
                            "the previous version loaded until you log out and back in. "
                            "Footage and image search will work right after that."
                        )
                    else:
                        message += (
                            " On GNOME the PyTinyTask Shell extension provides flash-free capture; "
                            "install or re-enable it from Desktop Setup and log out and back in."
                        )
                if details:
                    message += f" Tried: {details}"
                raise RuntimeError(message)
            # Keep the geometry this frame was normalized to; the desktop
            # origin may change while the frame is cached.
            frame_rect = get_virtual_screen_rect()
            left, top, right, bottom = frame_rect
            size = (right - left, bottom - top)
            if size[0] > 0 and size[1] > 0 and full.size != size:
                full = full.resize(size, Image.Resampling.BILINEAR)
            _last_frame = (time.monotonic(), full, frame_rect)
    if bbox is None:
        return full.copy()
    left, top, _r, _b = frame_rect or get_virtual_screen_rect()
    x0, y0, x1, y1 = (int(bbox[0]) - left, int(bbox[1]) - top, int(bbox[2]) - left, int(bbox[3]) - top)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(full.size[0], x1), min(full.size[1], y1)
    if x1 <= x0 or y1 <= y0:
        return Image.new("RGB", (1, 1))
    return full.crop((x0, y0, x1, y1))


def get_pixel(x: int, y: int) -> Tuple[int, int, int]:
    img = grab((x, y, x + 1, y + 1))
    return img.getpixel((0, 0))[:3]
