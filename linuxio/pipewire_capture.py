"""Persistent PipeWire ScreenCast capture for Wayland (KDE Plasma / Fedora).

Uses ``org.freedesktop.portal.ScreenCast`` + GStreamer ``pipewiresrc`` in a
lightweight ``/usr/bin/python3`` worker (which has system ``gi``/``Gst``) and
exposes the latest RGB frame in ``/dev/shm`` with a lock-free sequence counter.
"""

from __future__ import annotations

import logging
import mmap
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import uuid
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

SHM_MAGIC = b"PTTPW1\x00\x00"
HEADER_STRUCT = struct.Struct("<8sQIIIQ")  # magic, seq, width, height, stride, payload_bytes
HEADER_SIZE = HEADER_STRUCT.size  # 32 bytes
DEFAULT_MAX_BYTES = 3840 * 2160 * 3  # 4K RGB (~24.9 MB)

_WORKER_SCRIPT = r"""
import mmap
import os
import signal
import struct
import sys
import uuid

import gi
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gst

SHM_MAGIC = b"PTTPW1\x00\x00"
HEADER_STRUCT = struct.Struct("<8sQIIIQ")
HEADER_SIZE = HEADER_STRUCT.size

shm_path = sys.argv[1]
max_bytes = int(sys.argv[2])
ready_fd = int(sys.argv[3])

fd_obj = open(shm_path, "r+b")
mm = mmap.mmap(fd_obj.fileno(), HEADER_SIZE + max_bytes)
seq = 0


def write_frame(data: bytes, width: int, height: int, stride: int) -> None:
    global seq
    payload_bytes = len(data)
    if payload_bytes > max_bytes or width <= 0 or height <= 0:
        return
    seq += 1  # odd => write in progress
    mm.seek(0)
    mm.write(HEADER_STRUCT.pack(SHM_MAGIC, seq, width, height, stride, payload_bytes))
    mm.seek(HEADER_SIZE)
    mm.write(data)
    seq += 1  # even => stable frame
    mm.seek(0)
    mm.write(HEADER_STRUCT.pack(SHM_MAGIC, seq, width, height, stride, payload_bytes))


def call_portal_request(bus, method, signature, args):
    token = "pw" + uuid.uuid4().hex[:10]
    sender = bus.get_unique_name().lstrip(":").replace(".", "_")
    handle = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
    loop = GLib.MainLoop()
    result = {}

    def on_response(_conn, _sender, _path, _iface, _signal, params, *_extra):
        code, data = params.unpack()
        result["code"] = code
        result["data"] = data
        loop.quit()

    sub_id = bus.signal_subscribe(
        "org.freedesktop.portal.Desktop",
        "org.freedesktop.portal.Request",
        "Response",
        handle,
        None,
        Gio.DBusSignalFlags.NONE,
        on_response,
    )
    try:
        # Inject handle_token into the last dict argument
        args[-1]["handle_token"] = GLib.Variant("s", token)
        bus.call_sync(
            "org.freedesktop.portal.Desktop",
            "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.ScreenCast",
            method,
            GLib.Variant(signature, tuple(args)),
            None,
            Gio.DBusCallFlags.NONE,
            10000,
            None,
        )
        GLib.timeout_add_seconds(30, loop.quit)
        loop.run()
    finally:
        bus.signal_unsubscribe(sub_id)
    if result.get("code") != 0:
        raise RuntimeError(f"Portal {method} failed: {result}")
    return result["data"]


def main():
    Gst.init(None)
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    session_token = "pws" + uuid.uuid4().hex[:10]
    res = call_portal_request(
        bus, "CreateSession", "(a{sv})", [{"session_handle_token": GLib.Variant("s", session_token)}]
    )
    session_handle = res["session_handle"]

    call_portal_request(
        bus,
        "SelectSources",
        "(oa{sv})",
        [session_handle, {"types": GLib.Variant("u", 1), "multiple": GLib.Variant("b", False)}],
    )
    started = call_portal_request(
        bus, "Start", "(osa{sv})", [session_handle, "", {}]
    )
    streams = started.get("streams") or []
    if not streams:
        raise RuntimeError("ScreenCast returned no streams")
    node_id = int(streams[0][0])

    reply, out_fds = bus.call_with_unix_fd_list_sync(
        "org.freedesktop.portal.Desktop",
        "/org/freedesktop/portal/desktop",
        "org.freedesktop.portal.ScreenCast",
        "OpenPipeWireRemote",
        GLib.Variant("(oa{sv})", (session_handle, {})),
        GLib.VariantType("(h)"),
        Gio.DBusCallFlags.NONE,
        5000,
        None,
        None,
    )
    fd_idx = reply.unpack()[0]
    pw_fd = out_fds.get(fd_idx)

    pipeline_str = (
        f"pipewiresrc fd={pw_fd} path={node_id} do-timestamp=true keepalive-time=1000 "
        "! videoconvert ! video/x-raw,format=RGB ! appsink name=sink emit-signals=true max-buffers=1 drop=true"
    )
    pipeline = Gst.parse_launch(pipeline_str)
    sink = pipeline.get_by_name("sink")

    def on_new_sample(appsink):
        sample = appsink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        caps = sample.get_caps()
        structure = caps.get_structure(0)
        width = structure.get_value("width")
        height = structure.get_value("height")
        buf = sample.get_buffer()
        ok, map_info = buf.map(Gst.MapFlags.READ)
        if ok:
            try:
                stride = len(map_info.data) // max(1, height)
                write_frame(map_info.data, width, height, stride)
            finally:
                buf.unmap(map_info)
        return Gst.FlowReturn.OK

    sink.connect("new-sample", on_new_sample)
    pipeline.set_state(Gst.State.PLAYING)
    os.write(ready_fd, b"OK\n")
    os.close(ready_fd)

    main_loop = GLib.MainLoop()
    signal.signal(signal.SIGTERM, lambda *_: main_loop.quit())
    signal.signal(signal.SIGINT, lambda *_: main_loop.quit())
    try:
        main_loop.run()
    finally:
        pipeline.set_state(Gst.State.NULL)
        mm.close()
        fd_obj.close()


if __name__ == "__main__":
    main()
"""


def write_shm_frame(mm: mmap.mmap, seq: int, rgb_bytes: bytes, width: int, height: int) -> int:
    """Write an RGB frame into shared memory using an odd/even sequence guard."""
    stride = width * 3
    payload_bytes = len(rgb_bytes)
    seq += 1
    mm.seek(0)
    mm.write(HEADER_STRUCT.pack(SHM_MAGIC, seq, width, height, stride, payload_bytes))
    mm.seek(HEADER_SIZE)
    mm.write(rgb_bytes)
    seq += 1
    mm.seek(0)
    mm.write(HEADER_STRUCT.pack(SHM_MAGIC, seq, width, height, stride, payload_bytes))
    return seq


def read_shm_frame(mm: mmap.mmap) -> Optional[Tuple[int, int, int, bytes]]:
    """Read a tear-free ``(width, height, stride, raw_rgb_bytes)`` from shared memory."""
    for _ in range(4):
        mm.seek(0)
        header = mm.read(HEADER_SIZE)
        if len(header) < HEADER_SIZE:
            return None
        magic, seq1, width, height, stride, payload_bytes = HEADER_STRUCT.unpack(header)
        if magic != SHM_MAGIC or seq1 == 0 or (seq1 & 1) or width <= 0 or height <= 0 or payload_bytes <= 0:
            continue
        mm.seek(HEADER_SIZE)
        data = mm.read(payload_bytes)
        mm.seek(0)
        seq2 = HEADER_STRUCT.unpack(mm.read(HEADER_SIZE))[1]
        if seq1 == seq2 and len(data) == payload_bytes:
            return width, height, stride, data
    return None


def _clean_system_env() -> dict:
    """Return an environment suitable for spawning the host ``/usr/bin/python3``.

    Inside an AppImage, ``PYTHONHOME``, ``PYTHONPATH``, ``TCL_LIBRARY``,
    ``TK_LIBRARY`` and ``LD_LIBRARY_PATH`` point at the bundled runtime.
    Inheriting them causes ``/usr/bin/python3`` to crash on startup before it
    can import ``gi``/GStreamer.
    """
    env = os.environ.copy()
    for key in (
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONNOUSERSITE",
        "PYTHONDONTWRITEBYTECODE",
        "TCL_LIBRARY",
        "TK_LIBRARY",
    ):
        env.pop(key, None)
    appdir = env.get("APPDIR", "")
    ld_path = env.get("LD_LIBRARY_PATH", "")
    if ld_path:
        parts = [
            p for p in ld_path.split(":")
            if p and (not appdir or not p.startswith(appdir)) and "/.mount_" not in p
        ]
        if parts:
            env["LD_LIBRARY_PATH"] = ":".join(parts)
        else:
            env.pop("LD_LIBRARY_PATH", None)
    return env


class PipeWireScreenCast:
    """Manages a persistent PipeWire ScreenCast worker and shared-memory frame reader."""

    def __init__(self, max_bytes: int = DEFAULT_MAX_BYTES):
        self.max_bytes = int(max_bytes)
        self._lock = threading.Lock()
        self._process: Optional[subprocess.Popen] = None
        self._shm_path: Optional[str] = None
        self._shm_file = None
        self._mm: Optional[mmap.mmap] = None
        self.last_error: Optional[str] = None

    @staticmethod
    def is_supported() -> bool:
        py = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else shutil.which("python3")
        return bool(py and shutil.which("gst-inspect-1.0"))

    def start(self, timeout: float = 20.0) -> bool:
        with self._lock:
            if self._process is not None and self._process.poll() is None and self._mm is not None:
                return True
            self.stop()
            base = "/dev/shm" if os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK) else tempfile.gettempdir()
            shm_path = os.path.join(base, f"pytinytask-pw-{os.getpid()}-{uuid.uuid4().hex[:8]}.bin")
            fd_obj = open(shm_path, "w+b")
            fd_obj.truncate(HEADER_SIZE + self.max_bytes)
            mm = mmap.mmap(fd_obj.fileno(), HEADER_SIZE + self.max_bytes)
            r_fd, w_fd = os.pipe()
            py = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else "python3"
            proc = subprocess.Popen(
                [py, "-c", _WORKER_SCRIPT, shm_path, str(self.max_bytes), str(w_fd)],
                pass_fds=(w_fd,),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                # Nothing ever consumes the worker's stderr; an unread PIPE
                # would fill up and block the GStreamer pipeline mid-session.
                stderr=subprocess.DEVNULL,
                env=_clean_system_env(),
            )
            os.close(w_fd)
            try:
                import select
                ready, _, _ = select.select([r_fd], [], [], timeout)
                if not ready:
                    raise TimeoutError("PipeWire ScreenCast worker timed out")
                ack = os.read(r_fd, 16)
                if not ack.startswith(b"OK"):
                    raise RuntimeError("PipeWire ScreenCast worker failed to start")
            except Exception as exc:
                self.last_error = str(exc)
                logger.debug("PipeWire ScreenCast start failed: %s", exc)
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                mm.close()
                fd_obj.close()
                try:
                    os.remove(shm_path)
                except OSError:
                    pass
                return False
            finally:
                os.close(r_fd)
            self._process = proc
            self._shm_path = shm_path
            self._shm_file = fd_obj
            self._mm = mm
            return True

    def grab_rgb(self):
        """Return the latest frame as a PIL RGB Image, or None if unavailable."""
        from PIL import Image
        with self._lock:
            if self._mm is None or self._process is None or self._process.poll() is not None:
                return None
            frame = read_shm_frame(self._mm)
            if frame is None:
                return None
            width, height, stride, data = frame
            return Image.frombuffer("RGB", (width, height), data, "raw", "RGB", stride, 1).copy()

    def stop(self) -> None:
        if self._process is not None:
            if self._process.poll() is None:
                self._process.terminate()
                try:
                    self._process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._process.kill()
            self._process = None
        if self._mm is not None:
            self._mm.close()
            self._mm = None
        if self._shm_file is not None:
            self._shm_file.close()
            self._shm_file = None
        if self._shm_path is not None:
            try:
                os.remove(self._shm_path)
            except OSError:
                pass
            self._shm_path = None


_INSTANCE: Optional[PipeWireScreenCast] = None
_INSTANCE_LOCK = threading.Lock()


def get_screencast() -> PipeWireScreenCast:
    global _INSTANCE
    with _INSTANCE_LOCK:
        if _INSTANCE is None:
            _INSTANCE = PipeWireScreenCast()
        return _INSTANCE


# Once the portal dialog is denied or times out, never ask again this
# session: a per-frame capture loop would otherwise re-open the dialog
# (or a 30s portal timeout) on every frame.
_denied = False
_denied_lock = threading.Lock()


def deny_latched() -> bool:
    return _denied


def grab():
    """Capture one frame via PipeWire ScreenCast (returns PIL RGB Image or None)."""
    global _denied
    with _denied_lock:
        if _denied:
            return None
    sc = get_screencast()
    if not sc.start():
        with _denied_lock:
            _denied = True
        return None
    for _ in range(20):
        img = sc.grab_rgb()
        if img is not None:
            return img
        time.sleep(0.01)
    return None


def last_error() -> Optional[str]:
    """Return the most recent worker startup failure, if any."""
    return get_screencast().last_error
