"""A tiny, dependency-free D-Bus implementation (session bus, little endian).

Supports what PyTinyTask needs: method calls with replies, exporting handlers
(the KWin script calls into us), signals and match rules.  File descriptor
passing is intentionally not implemented.
"""

from __future__ import annotations

import logging
import os
import socket
import struct
import threading
from collections import namedtuple
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

METHOD_CALL, METHOD_RETURN, ERROR, SIGNAL = 1, 2, 3, 4
NO_REPLY_EXPECTED = 0x1

Message = namedtuple(
    "Message",
    "type flags serial path interface member error_name reply_serial destination sender signature body",
)


class DBusError(Exception):
    def __init__(self, name: str, message: str = ""):
        super().__init__(f"{name}: {message}")
        self.name, self.message = name, message


# ── marshalling ────────────────────────────────────────────────────────────
_ALIGN = {"y": 1, "b": 4, "n": 2, "q": 2, "i": 4, "u": 4, "x": 8, "t": 8, "d": 8,
          "s": 4, "o": 4, "g": 1, "a": 4, "(": 8, "{": 8, "v": 1, "h": 4}
_FMT = {"y": "B", "n": "h", "q": "H", "i": "i", "u": "I", "x": "q", "t": "Q", "d": "d", "h": "I"}


def split_signature(sig: str) -> List[str]:
    out, i = [], 0
    while i < len(sig):
        j = _end_of_type(sig, i)
        out.append(sig[i:j])
        i = j
    return out


def _end_of_type(sig: str, i: int) -> int:
    c = sig[i]
    if c == "a":
        return _end_of_type(sig, i + 1)
    if c in "({":
        depth, j = 1, i + 1
        while depth:
            if sig[j] in "({":
                depth += 1
            elif sig[j] in ")}":
                depth -= 1
            j += 1
        return j
    return i + 1


class _Writer:
    def __init__(self) -> None:
        self.buf = bytearray()

    def align(self, n: int) -> None:
        self.buf.extend(b"\0" * (-len(self.buf) % n))

    def write(self, t: str, v: Any) -> None:
        c = t[0]
        self.align(_ALIGN[c])
        if c in _FMT:
            self.buf.extend(struct.pack("<" + _FMT[c], v))
        elif c == "b":
            self.buf.extend(struct.pack("<I", 1 if v else 0))
        elif c in "so":
            data = str(v).encode()
            self.buf.extend(struct.pack("<I", len(data)) + data + b"\0")
        elif c == "g":
            data = str(v).encode()
            self.buf.extend(bytes([len(data)]) + data + b"\0")
        elif c == "v":
            vsig, val = v
            self.write("g", vsig)
            self.write(vsig, val)
        elif c == "a":
            elem = t[1:]
            pos = len(self.buf)
            self.buf.extend(b"\0\0\0\0")
            self.align(_ALIGN[elem[0]])
            start = len(self.buf)
            items = v.items() if isinstance(v, dict) else v
            for item in items:
                self.write(elem, item)
            self.buf[pos:pos + 4] = struct.pack("<I", len(self.buf) - start)
        elif c == "(":
            for sub, val in zip(split_signature(t[1:-1]), v):
                self.write(sub, val)
        elif c == "{":
            k, vt = split_signature(t[1:-1])
            self.write(k, v[0])
            self.write(vt, v[1])
        else:
            raise ValueError(f"unsupported type {t!r}")


class _Reader:
    def __init__(self, data: bytes, pos: int = 0) -> None:
        self.d, self.p = data, pos

    def align(self, n: int) -> None:
        self.p += -self.p % n

    def read(self, t: str) -> Any:
        c = t[0]
        self.align(_ALIGN[c])
        if c in _FMT:
            fmt = "<" + _FMT[c]
            (v,) = struct.unpack_from(fmt, self.d, self.p)
            self.p += struct.calcsize(fmt)
            return v
        if c == "b":
            (v,) = struct.unpack_from("<I", self.d, self.p)
            self.p += 4
            return bool(v)
        if c in "so":
            (n,) = struct.unpack_from("<I", self.d, self.p)
            v = self.d[self.p + 4:self.p + 4 + n].decode(errors="replace")
            self.p += 4 + n + 1
            return v
        if c == "g":
            n = self.d[self.p]
            v = self.d[self.p + 1:self.p + 1 + n].decode()
            self.p += 2 + n
            return v
        if c == "v":
            return self.read(self.read("g"))
        if c == "a":
            (n,) = struct.unpack_from("<I", self.d, self.p)
            self.p += 4
            elem = t[1:]
            self.align(_ALIGN[elem[0]])
            end = self.p + n
            items = []
            while self.p < end:
                items.append(self.read(elem))
            if elem[0] == "{":
                return dict(items)
            return items
        if c == "(":
            return tuple(self.read(sub) for sub in split_signature(t[1:-1]))
        if c == "{":
            k, vt = split_signature(t[1:-1])
            return (self.read(k), self.read(vt))
        raise ValueError(f"unsupported type {t!r}")


def _parse(data: bytes) -> Message:
    if data[0:1] != b"l":
        raise ValueError("big-endian D-Bus messages are not supported")
    mtype, flags, _ver, body_len, serial, fields_len = struct.unpack_from("<BBBIII", data, 1)
    rd = _Reader(data, 16)
    end = 16 + fields_len
    f: Dict[int, Any] = {}
    while rd.p < end:
        rd.align(8)
        code = rd.read("y")
        f[code] = rd.read("v")
    body_start = end + (-end % 8)
    sig = f.get(8, "")
    body = ()
    if sig and body_len:
        br = _Reader(data[body_start:body_start + body_len])
        body = tuple(br.read(t) for t in split_signature(sig))
    return Message(mtype, flags, serial, f.get(1), f.get(2), f.get(3), f.get(4), f.get(5),
                   f.get(6), f.get(7), sig, body)


def _build(mtype: int, serial: int, flags: int = 0, path=None, interface=None, member=None,
           error_name=None, reply_serial=None, destination=None, signature="", body=()) -> bytes:
    bw = _Writer()
    for t, v in zip(split_signature(signature), body):
        bw.write(t, v)
    fields = []
    if path is not None:
        fields.append((1, ("o", path)))
    if interface is not None:
        fields.append((2, ("s", interface)))
    if member is not None:
        fields.append((3, ("s", member)))
    if error_name is not None:
        fields.append((4, ("s", error_name)))
    if reply_serial is not None:
        fields.append((5, ("u", reply_serial)))
    if destination is not None:
        fields.append((6, ("s", destination)))
    if signature:
        fields.append((8, ("g", signature)))
    hw = _Writer()
    hw.buf.extend(b"l" + bytes([mtype, flags, 1]) + struct.pack("<II", len(bw.buf), serial))
    hw.write("a(yv)", fields)
    hw.align(8)
    return bytes(hw.buf) + bytes(bw.buf)


# ── connection ─────────────────────────────────────────────────────────────
def _session_address() -> str:
    addr = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    if addr:
        return addr
    return f"unix:path=/run/user/{os.getuid()}/bus"


class Connection:
    def __init__(self, address: Optional[str] = None):
        addr = address or _session_address()
        target = None
        for part in addr.split(";"):
            if not part.startswith("unix:"):
                continue
            params = dict(kv.split("=", 1) for kv in part[5:].split(",") if "=" in kv)
            if "path" in params:
                target = params["path"]
            elif "abstract" in params:
                target = "\0" + params["abstract"]
            if target:
                break
        if not target:
            raise DBusError("org.freedesktop.DBus.Error.NoServer", f"unsupported address {addr!r}")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.connect(target)
            uid_hex = str(os.getuid()).encode().hex().encode()
            self.sock.sendall(b"\0AUTH EXTERNAL " + uid_hex + b"\r\n")
            line = self._read_line()
            if not line.startswith(b"OK"):
                raise DBusError("org.freedesktop.DBus.Error.AuthFailed", line.decode(errors="replace"))
            self.sock.sendall(b"BEGIN\r\n")
        except BaseException:
            self.sock.close()
            raise
        self._serial = 0
        self._wlock = threading.Lock()
        self._pending: Dict[int, Tuple[threading.Event, List[Any], Optional[str]]] = {}
        self._plock = threading.Lock()
        self.handlers: Dict[Tuple[str, str, str], Callable[[Message], Any]] = {}
        self.signal_callbacks: List[Callable[[Message], None]] = []
        self.closed = False
        self._thread = threading.Thread(target=self._read_loop, name="MiniDBus", daemon=True)
        self._thread.start()
        self.unique_name = self.call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                     "org.freedesktop.DBus", "Hello")[0]

    def _read_line(self) -> bytes:
        buf = b""
        while not buf.endswith(b"\r\n"):
            chunk = self.sock.recv(1)
            if not chunk:
                raise DBusError("org.freedesktop.DBus.Error.NoServer", "connection closed")
            buf += chunk
        return buf

    def _recv_exact(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return bytes(buf)

    def _next_serial(self) -> int:
        with self._wlock:
            self._serial += 1
            return self._serial

    def _send(self, data: bytes) -> None:
        with self._wlock:
            self.sock.sendall(data)

    # ── reading ────────────────────────────────────────────────────────────
    def _read_loop(self) -> None:
        try:
            while not self.closed:
                head = self._recv_exact(16)
                body_len, = struct.unpack_from("<I", head, 4)
                fields_len, = struct.unpack_from("<I", head, 12)
                pad = -(16 + fields_len) % 8
                rest = self._recv_exact(fields_len + pad + body_len)
                try:
                    msg = _parse(head + rest)
                except Exception:
                    logger.debug("bad D-Bus message", exc_info=True)
                    continue
                self._dispatch(msg)
        except (EOFError, OSError):
            pass
        finally:
            self.closed = True
            with self._plock:
                for ev, box, _ in self._pending.values():
                    box.append(DBusError("org.freedesktop.DBus.Error.Disconnected", "closed"))
                    ev.set()

    def _dispatch(self, msg: Message) -> None:
        if msg.type in (METHOD_RETURN, ERROR):
            with self._plock:
                entry = self._pending.get(msg.reply_serial)
                if entry is None or (entry[2] is not None and msg.sender != entry[2]):
                    return
                self._pending.pop(msg.reply_serial)
            ev, box, _ = entry
            if msg.type == ERROR:
                text = msg.body[0] if msg.body and isinstance(msg.body[0], str) else ""
                box.append(DBusError(msg.error_name or "Error", text))
            else:
                box.append(msg.body)
            ev.set()
        elif msg.type == METHOD_CALL:
            self._handle_call(msg)
        elif msg.type == SIGNAL:
            for cb in list(self.signal_callbacks):
                try:
                    cb(msg)
                except Exception:
                    logger.debug("signal callback failed", exc_info=True)

    def _handle_call(self, msg: Message) -> None:
        reply = True if not (msg.flags & NO_REPLY_EXPECTED) else False
        if msg.interface == "org.freedesktop.DBus.Peer" and msg.member == "Ping":
            if reply:
                self._send(_build(METHOD_RETURN, self._next_serial(), reply_serial=msg.serial,
                                  destination=msg.sender))
            return
        if msg.interface == "org.freedesktop.DBus.Introspectable" and msg.member == "Introspect":
            if reply:
                self._send(_build(METHOD_RETURN, self._next_serial(), reply_serial=msg.serial,
                                  destination=msg.sender, signature="s", body=("<node/>",)))
            return
        handler = self.handlers.get((msg.path, msg.interface, msg.member))
        if handler is None:
            if reply:
                self._send(_build(ERROR, self._next_serial(), reply_serial=msg.serial,
                                  destination=msg.sender,
                                  error_name="org.freedesktop.DBus.Error.UnknownMethod",
                                  signature="s", body=(f"Unknown method {msg.member}",)))
            return
        try:
            result = handler(msg)
        except Exception as exc:
            logger.debug("D-Bus handler failed", exc_info=True)
            if reply:
                self._send(_build(ERROR, self._next_serial(), reply_serial=msg.serial,
                                  destination=msg.sender,
                                  error_name="org.freedesktop.DBus.Error.Failed",
                                  signature="s", body=(str(exc),)))
            return
        if reply:
            sig, body = result if result else ("", ())
            self._send(_build(METHOD_RETURN, self._next_serial(), reply_serial=msg.serial,
                              destination=msg.sender, signature=sig, body=body))

    # ── public API ─────────────────────────────────────────────────────────
    def call(self, destination: str, path: str, interface: str, member: str,
             signature: str = "", body: Sequence[Any] = (), timeout: float = 3.0) -> tuple:
        if self.closed:
            raise DBusError("org.freedesktop.DBus.Error.Disconnected", "connection closed")
        serial = self._next_serial()
        ev, box = threading.Event(), []
        with self._plock:
            # Owner tracking relies on authentic replies from the bus daemon.
            sender = destination if destination == "org.freedesktop.DBus" else None
            self._pending[serial] = (ev, box, sender)
        self._send(_build(METHOD_CALL, serial, path=path, interface=interface, member=member,
                          destination=destination, signature=signature, body=tuple(body)))
        if not ev.wait(timeout):
            with self._plock:
                self._pending.pop(serial, None)
            raise DBusError("org.freedesktop.DBus.Error.NoReply", f"{member} timed out")
        result = box[0]
        if isinstance(result, DBusError):
            raise result
        return result

    def request_name(self, name: str) -> bool:
        (code,) = self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                            "RequestName", "su", (name, 4))  # DO_NOT_QUEUE
        return code in (1, 4)  # PRIMARY_OWNER / ALREADY_OWNER

    def release_name(self, name: str) -> None:
        try:
            self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                      "ReleaseName", "s", (name,))
        except DBusError:
            pass

    def name_has_owner(self, name: str) -> bool:
        try:
            return bool(self.call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                  "org.freedesktop.DBus", "NameHasOwner", "s", (name,))[0])
        except DBusError:
            return False

    def get_name_owner(self, name: str) -> Optional[str]:
        try:
            return self.call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                             "org.freedesktop.DBus", "GetNameOwner", "s", (name,))[0]
        except DBusError as exc:
            if exc.name != "org.freedesktop.DBus.Error.NameHasNoOwner":
                raise
            return None

    def add_match(self, rule: str) -> None:
        self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                  "AddMatch", "s", (rule,))

    def export(self, path: str, interface: str, member: str, handler: Callable[[Message], Any]) -> None:
        self.handlers[(path, interface, member)] = handler

    def close(self) -> None:
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass



class NameOwner:
    """Track a well-known name without blocking the D-Bus reader thread."""

    def __init__(self, conn: Connection, name: str) -> None:
        self._name = name
        self._owner: Optional[str] = None
        self._lock = threading.Lock()
        self._changed = False
        conn.signal_callbacks.append(self._on_signal)
        try:
            conn.add_match(
                "type='signal',sender='org.freedesktop.DBus',path='/org/freedesktop/DBus',"
                f"interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='{name}'"
            )
            owner = conn.get_name_owner(name)
        except BaseException:
            conn.signal_callbacks.remove(self._on_signal)
            raise
        with self._lock:
            # A change dispatched during the lookup already supplies the owner.
            if not self._changed:
                self._owner = owner

    def _on_signal(self, msg: Message) -> None:
        if (msg.sender == "org.freedesktop.DBus" and msg.path == "/org/freedesktop/DBus"
                and msg.interface == "org.freedesktop.DBus" and msg.member == "NameOwnerChanged"
                and len(msg.body) == 3 and msg.body[0] == self._name):
            with self._lock:
                self._changed = True
                self._owner = msg.body[2] or None

    def matches(self, sender: Optional[str]) -> bool:
        with self._lock:
            return sender is not None and sender.startswith(":") and sender == self._owner
