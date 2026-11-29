"""Bridge to KDE's KWin compositor through its scripting API.

Wayland gives ordinary applications no way to read the pointer position, list
windows or query monitors.  KWin however lets us load a small JavaScript at
runtime that can read ``workspace.cursorPos`` (and gets a ``cursorPosChanged``
signal) and report back over D-Bus with ``callDBus``.  The same trick is used
by the ``kdotool`` utility.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from collections import deque
from typing import Callable, Deque, Dict, List, Optional, Tuple

from .minidbus import Connection, DBusError, Message, NameOwner

logger = logging.getLogger(__name__)

SERVICE_BASE = "org.pytinytask.Bridge"
OBJECT_PATH = "/org/pytinytask/Bridge"
INTERFACE = "org.pytinytask.Bridge"

_JS_PREAMBLE = """
var SVC = "%(svc)s", PATH = "%(path)s", IFACE = "%(iface)s";
"""

CURSOR_JS = _JS_PREAMBLE + """
function sendPos() {
    var p = workspace.cursorPos;
    callDBus(SVC, PATH, IFACE, "Pos", p.x, p.y);
}
workspace.cursorPosChanged.connect(sendPos);
sendPos();
"""

CURSOR_ONCE_JS = _JS_PREAMBLE + """
var p = workspace.cursorPos;
callDBus(SVC, PATH, IFACE, "Pos", p.x, p.y);
"""

SCREENS_JS = _JS_PREAMBLE + """
var out = [];
var list = workspace.screens || [];
for (var i = 0; i < list.length; i++) {
    var s = list[i], g = s.geometry;
    out.push({name: String(s.name), x: g.x, y: g.y, w: g.width, h: g.height,
              scale: (s.devicePixelRatio || s.scale || 1)});
}
callDBus(SVC, PATH, IFACE, "Screens", "%(request)s", JSON.stringify(out));
"""

WINDOWS_JS = _JS_PREAMBLE + """
var out = [];
var list = workspace.windowList ? workspace.windowList() : workspace.clientList();
for (var i = 0; i < list.length; i++) {
    var w = list[i];
    if (!w.normalWindow || w.minimized) continue;
    var g = w.frameGeometry, c = w.clientGeometry || g;
    var a = workspace.clientArea(KWin.MaximizeArea, w);
    out.push({id: String(w.internalId), pid: Number(w.pid || 0), title: String(w.caption), cls: "" + w.resourceClass,
              x: Math.round(g.x), y: Math.round(g.y), w: Math.round(g.width), h: Math.round(g.height),
              client_x: Math.round(c.x), client_y: Math.round(c.y),
              client_w: Math.round(c.width), client_h: Math.round(c.height),
              area_x: Math.round(a.x), area_y: Math.round(a.y),
              area_w: Math.round(a.width), area_h: Math.round(a.height),
              full_screen: !!w.fullScreen, active: !!w.active});
}
callDBus(SVC, PATH, IFACE, "Windows", JSON.stringify(out));
"""

ACTIVATE_JS = _JS_PREAMBLE + """
var list = workspace.windowList ? workspace.windowList() : workspace.clientList();
for (var i = 0; i < list.length; i++) {
    if (String(list[i].internalId) === "%(target)s") {
        if ("activeWindow" in workspace) workspace.activeWindow = list[i];
        else workspace.activeClient = list[i];
        break;
    }
}
"""

MAXIMIZE_JS = _JS_PREAMBLE + """
var list = workspace.windowList ? workspace.windowList() : workspace.clientList();
for (var i = 0; i < list.length; i++) {
    if (String(list[i].internalId) === "%(target)s") {
        workspace.activeWindow = list[i];
        list[i].setMaximize(true, true);
        break;
    }
}
"""

class KWinUnavailable(RuntimeError):
    pass


class KWinBridge:
    """Owns the D-Bus connection and the helper service KWin scripts talk to."""

    def __init__(self) -> None:
        self.conn = Connection()
        self.script_dir = None
        try:
            self.service = SERVICE_BASE
            if not self.conn.request_name(self.service):
                self.service = f"{SERVICE_BASE}.p{os.getpid()}"
                if not self.conn.request_name(self.service):
                    raise RuntimeError("could not claim a D-Bus service name")
            self.pos_callbacks: List[Callable[[int, int, int], None]] = []
            self._oneshot: Dict[str, Tuple[threading.Event, list]] = {}
            self._lock = threading.Lock()
            self._loaded: Dict[str, int] = {}
            self._kwin_owner = NameOwner(self.conn, "org.kde.KWin")
            self.script_dir = tempfile.mkdtemp(
                prefix="pytinytask-kwin-", dir=os.environ.get("XDG_RUNTIME_DIR") or None)
            for member in ("Pos", "Screens", "Windows"):
                handler = getattr(self, "_on_" + member.lower())
                self.conn.export(OBJECT_PATH, INTERFACE, member,
                                 lambda msg, handler=handler: self._from_kwin(msg, handler))
        except BaseException:
            self.conn.close()
            if self.script_dir is not None:
                shutil.rmtree(self.script_dir, ignore_errors=True)
            raise

    def _from_kwin(self, msg: Message, handler):
        if self._kwin_owner.matches(msg.sender):
            return handler(msg)
        return None

    # ── helper-service callbacks (called by KWin) ──────────────────────────
    def _on_pos(self, msg: Message) -> None:
        now = time.perf_counter_ns()
        try:
            x, y = int(round(msg.body[0])), int(round(msg.body[1]))
        except (IndexError, TypeError, ValueError):
            return None
        for cb in list(self.pos_callbacks):
            try:
                cb(x, y, now)
            except Exception:
                logger.debug("cursor callback failed", exc_info=True)
        self._complete("pos", (x, y))
        return None

    def _on_screens(self, msg: Message) -> None:
        if msg.signature == "ss":
            request, value = msg.body
            self._complete(f"screens:{request}", value)

    def _on_windows(self, msg: Message) -> None:
        self._complete("windows", msg.body[0] if msg.body else "[]")

    def _complete(self, key: str, value) -> None:
        with self._lock:
            entry = self._oneshot.get(key)
            if entry and not entry[0].is_set():
                entry[1].append(value)
                entry[0].set()

    # ── script management ──────────────────────────────────────────────────
    def available(self) -> bool:
        return self.conn.name_has_owner("org.kde.KWin")

    def _kwin(self, path: str, iface: str, member: str, sig: str = "", body=()):
        return self.conn.call("org.kde.KWin", path, iface, member, sig, body, timeout=3.0)

    def load_script(self, name: str, source: str, **fmt) -> int:
        params = {"svc": self.service, "path": OBJECT_PATH, "iface": INTERFACE}
        params.update(fmt)
        path = os.path.join(self.script_dir, f"{name}.js")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(source % params)
        try:  # drop a stale copy left over by a crashed session
            self._kwin("/Scripting", "org.kde.kwin.Scripting", "unloadScript", "s", (name,))
        except DBusError:
            pass
        try:
            (script_id,) = self._kwin("/Scripting", "org.kde.kwin.Scripting", "loadScript",
                                      "ss", (path, name))
        except DBusError as exc:
            raise KWinUnavailable(f"KWin refused to load the script: {exc}") from exc
        if script_id < 0:
            raise KWinUnavailable("KWin could not load the helper script")
        last: Optional[Exception] = None
        for obj in (f"/Scripting/Script{script_id}", f"/{script_id}"):
            try:
                self._kwin(obj, "org.kde.kwin.Script", "run")
                self._loaded[name] = script_id
                return script_id
            except DBusError as exc:
                last = exc
        raise KWinUnavailable(f"Could not start the KWin script: {last}")

    def unload_script(self, name: str) -> None:
        self._loaded.pop(name, None)
        try:
            self._kwin("/Scripting", "org.kde.kwin.Scripting", "unloadScript", "s", (name,))
        except DBusError:
            pass

    def run_oneshot(self, key: str, name: str, source: str, timeout: float = 2.0, **fmt):
        screens_query = key == "screens"
        if screens_query:
            request = uuid.uuid4().hex
            key = f"screens:{request}"
            name = f"{name}-{request}"
            fmt["request"] = request
        ev, box = threading.Event(), []
        with self._lock:
            self._oneshot[key] = (ev, box)
        try:
            self.load_script(name, source, **fmt)
            if not ev.wait(timeout):
                return None
            return box[0]
        finally:
            with self._lock:
                self._oneshot.pop(key, None)
            try:
                self.unload_script(name)
            finally:
                if screens_query:
                    try:
                        os.unlink(os.path.join(self.script_dir, f"{name}.js"))
                    except FileNotFoundError:
                        pass

    # ── queries ────────────────────────────────────────────────────────────
    def cursor_once(self, timeout: float = 1.5) -> Optional[Tuple[int, int]]:
        return self.run_oneshot("pos", "pytinytask-cursor-once", CURSOR_ONCE_JS, timeout)

    def screens(self) -> List[dict]:
        raw = self.run_oneshot("screens", "pytinytask-screens", SCREENS_JS)
        return json.loads(raw) if raw else []

    def windows(self) -> List[dict]:
        raw = self.run_oneshot("windows", "pytinytask-windows", WINDOWS_JS)
        return json.loads(raw) if raw else []

    def activate_window(self, window_id: str) -> None:
        safe = "".join(ch for ch in str(window_id) if ch.isalnum() or ch in "{}-")
        try:
            self.load_script("pytinytask-activate", ACTIVATE_JS, target=safe)
        finally:
            time.sleep(0.05)
            self.unload_script("pytinytask-activate")

    def maximize_window(self, window_id: str) -> None:
        safe = "".join(ch for ch in str(window_id) if ch.isalnum() or ch in "{}-")
        self.activate_window(safe)
        time.sleep(0.1)
        try:
            self.load_script("pytinytask-maximize", MAXIMIZE_JS, target=safe)
        finally:
            time.sleep(0.1)
            self.unload_script("pytinytask-maximize")

    def close(self) -> None:
        try:
            for name in list(self._loaded):
                self.unload_script(name)
        finally:
            self.conn.close()
            shutil.rmtree(self.script_dir, ignore_errors=True)


class CursorTracker:
    """Continuous cursor position feed (ref-counted; script only runs while needed)."""

    SCRIPT_NAME = "pytinytask-cursor"

    def __init__(self, bridge: KWinBridge):
        self.bridge = bridge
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
                logger.debug("tracker listener failed", exc_info=True)

    def acquire(self, wait: float = 0.5) -> bool:
        with self._lock:
            self._refs += 1
            first_user = self._refs == 1
            if first_user:
                self._first.clear()
                self.bridge.pos_callbacks.append(self._on_pos)
                try:
                    self.bridge.load_script(self.SCRIPT_NAME, CURSOR_JS)
                except Exception:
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
        self.bridge.unload_script(self.SCRIPT_NAME)

    @property
    def running(self) -> bool:
        return self._refs > 0

    def changed_since(self, t_ns: int) -> bool:
        return bool(self.updates) and self.updates[-1] >= t_ns


_bridge: Optional[KWinBridge] = None
_tracker: Optional[CursorTracker] = None
_bridge_lock = threading.Lock()
_bridge_error: Optional[str] = None


def get_bridge() -> Optional[KWinBridge]:
    """Return the shared bridge, or ``None`` when not on KDE/KWin."""
    global _bridge, _bridge_error
    with _bridge_lock:
        if _bridge is not None and not _bridge.conn.closed:
            return _bridge
        try:
            bridge = KWinBridge()
            if not bridge.available():
                _bridge_error = "org.kde.KWin is not running on the session bus (not a KDE session?)"
                bridge.close()
                return None
            _bridge = bridge
            _bridge_error = None
            return bridge
        except Exception as exc:  # no session bus, auth failure, ...
            _bridge_error = f"D-Bus session bus unavailable: {exc}"
            return None


def bridge_error() -> Optional[str]:
    return _bridge_error


def get_tracker() -> Optional[CursorTracker]:
    global _tracker
    bridge = get_bridge()
    if bridge is None:
        return None
    with _bridge_lock:
        if _tracker is None or _tracker.bridge is not bridge:
            _tracker = CursorTracker(bridge)
        return _tracker
