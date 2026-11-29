"""A small, pynput-compatible API (``mouse`` and ``keyboard`` namespaces).

PyTinyTask's UI and editors were written against pynput, which does not see
global input on Wayland.  This module offers the subset they use, implemented on
top of the evdev hub (listening) and uinput (injection).
"""

from __future__ import annotations

import enum
import logging
import queue
import threading
import types
from typing import Callable, Dict, Optional

from . import compositor, keycodes as kc, system
from .evdev_input import HubEvent, get_hub
from .xkb import get_layout

logger = logging.getLogger(__name__)


# ═══ keyboard ═══════════════════════════════════════════════════════════════
class KeyCode:
    __slots__ = ("vk", "char")

    def __init__(self, vk: Optional[int] = None, char: Optional[str] = None):
        self.vk, self.char = vk, char

    @classmethod
    def from_char(cls, char: str) -> "KeyCode":
        return cls(char=char)

    @classmethod
    def from_vk(cls, vk: int) -> "KeyCode":
        return cls(vk=vk)

    def __eq__(self, other):
        return isinstance(other, KeyCode) and (self.vk, self.char) == (other.vk, other.char)

    def __hash__(self):
        return hash((self.vk, self.char))

    def __repr__(self):
        return repr(self.char) if self.char is not None else f"<{self.vk}>"

    __str__ = __repr__


_SPECIAL_VK = {
    "alt": 0x12, "alt_l": 0xA4, "alt_r": 0xA5, "alt_gr": 0xA5, "backspace": 0x08, "caps_lock": 0x14,
    "cmd": 0x5B, "cmd_l": 0x5B, "cmd_r": 0x5C, "ctrl": 0x11, "ctrl_l": 0xA2, "ctrl_r": 0xA3,
    "delete": 0x2E, "down": 0x28, "end": 0x23, "enter": 0x0D, "esc": 0x1B, "home": 0x24,
    "insert": 0x2D, "left": 0x25, "media_next": 0xB0, "media_play_pause": 0xB3,
    "media_previous": 0xB1, "media_volume_down": 0xAE, "media_volume_mute": 0xAD,
    "media_volume_up": 0xAF, "menu": 0x5D, "num_lock": 0x90, "page_down": 0x22, "page_up": 0x21,
    "pause": 0x13, "print_screen": 0x2C, "right": 0x27, "scroll_lock": 0x91, "shift": 0x10,
    "shift_l": 0xA0, "shift_r": 0xA1, "space": 0x20, "tab": 0x09, "up": 0x26,
}
for _n in range(1, 25):
    _SPECIAL_VK[f"f{_n}"] = 0x6F + _n

# ``alt_gr`` shares the VK of ``alt_r`` and would become an enum alias: that matches pynput on Windows.
Key = enum.Enum("Key", {name: KeyCode(vk=vk) for name, vk in _SPECIAL_VK.items()})
Key.__str__ = lambda self: f"Key.{self.name}"  # type: ignore

_VK_TO_KEY: Dict[int, Key] = {}
for _m in Key:
    _VK_TO_KEY.setdefault(_m.value.vk, _m)
_CANON = {"ctrl_l": "ctrl", "ctrl_r": "ctrl", "shift_l": "shift", "shift_r": "shift",
          "alt_l": "alt", "alt_r": "alt", "alt_gr": "alt", "cmd_l": "cmd", "cmd_r": "cmd"}
_NO_CHAR_VKS = set(_VK_TO_KEY) - {0x20, 0x09, 0x0D}


def _key_from_code(code: int):
    """evdev code -> pynput style key object using the current modifier state."""
    vk = kc.EVDEV_TO_VK.get(code, 0)
    if vk in _VK_TO_KEY and not (0x60 <= vk <= 0x6F):
        return _VK_TO_KEY[vk]
    hub = get_hub()
    shift = hub.is_down(42) or hub.is_down(54)
    altgr = hub.is_down(100) and not (hub.is_down(29) or hub.is_down(97))
    ch = get_layout().char_for_code(code, shift, altgr)
    return KeyCode(vk=vk, char=ch)


def _canon(key):
    if isinstance(key, Key):
        name = _CANON.get(key.name, key.name)
        return ("k", name)
    if isinstance(key, KeyCode):
        if key.char:
            return ("c", key.char.lower())
        if key.vk:
            # Numeric <N> shortcuts carry only a virtual key. Resolve special
            # VKs to their Key identity and printable VKs to the character
            # identity that layout events actually produce.
            special = _VK_TO_KEY.get(key.vk)
            if special is not None:
                return _canon(special)
            if 0x20 <= key.vk <= 0x7E:
                return ("c", chr(key.vk).lower())
        return ("v", key.vk)
    return ("c", str(key).lower())


class _ThreadedListener:
    """Common machinery: hub subscription + callback thread (pynput.Listener-like)."""

    def __init__(self):
        self._q: "queue.Queue" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._token: Optional[int] = None
        self._stopped = threading.Event()
        self._ready = threading.Event()
        self.running = False
        self.daemon = True

    # hooks
    def _subscribe(self): ...
    def _unsubscribe(self): ...
    def _handle(self, item) -> bool: return True

    def start(self):
        if self._thread:
            return
        self._stopped.clear()
        self._ready.clear()
        self.running = True
        self._thread = threading.Thread(target=self._loop, name=type(self).__name__, daemon=True)
        self._thread.start()
        try:
            self._subscribe()
        finally:
            # Ready means subscribed, not exited (pynput semantics).
            self._ready.set()

    def _loop(self):
        while not self._stopped.is_set():
            try:
                item = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break
            try:
                if self._handle(item) is False:
                    self.stop()
                    break
            except Exception:
                logger.debug("listener callback failed", exc_info=True)
        self.running = False

    def stop(self):
        if self._stopped.is_set():
            return
        self._stopped.set()
        self.running = False
        self._unsubscribe()
        self._q.put(None)

    def join(self, timeout: Optional[float] = None):
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    def wait(self):
        """Block until the listener is subscribed and ready, matching pynput."""
        self._ready.wait()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()


class _KeyboardListener(_ThreadedListener):
    def __init__(self, on_press=None, on_release=None, suppress=False, **_kw):
        super().__init__()
        self.on_press, self.on_release = on_press, on_release

    def _subscribe(self):
        self._token = get_hub().subscribe(self._on_event)

    def _unsubscribe(self):
        if self._token is not None:
            get_hub().unsubscribe(self._token)

    def _on_event(self, ev: HubEvent):
        if ev.kind != "key":
            return
        self._q.put((_key_from_code(ev.code), bool(ev.value)))

    def _handle(self, item):
        key, down = item
        cb = self.on_press if down else self.on_release
        return cb(key) if cb else True


class HotKey:
    @staticmethod
    def parse(text: str):
        keys = []
        for part in str(text).split("+"):
            part = part.strip()
            if part.startswith("<") and part.endswith(">"):
                inner = part[1:-1]
                if inner in _SPECIAL_VK:
                    keys.append(Key[inner])
                elif inner.isdigit():
                    keys.append(KeyCode(vk=int(inner)))
                else:
                    raise ValueError(f"unknown key {part!r}")
            elif len(part) == 1:
                keys.append(KeyCode.from_char(part))
            else:
                raise ValueError(f"unknown key {part!r}")
        return keys


class GlobalHotKeys(_KeyboardListener):
    def __init__(self, hotkeys: Dict[str, Callable]):
        super().__init__()
        self._hot = []
        self._down_physical: Dict[str, set] = {}
        for text, cb in hotkeys.items():
            keys = {_canon(k) for k in HotKey.parse(text)}
            self._hot.append((keys, cb, set()))

    @staticmethod
    def _physical(key):
        if isinstance(key, Key):
            # Keep left/right distinct so releasing one Ctrl does not clear
            # the canonical Ctrl while the other side is still held.
            return ("k", key.name)
        if isinstance(key, KeyCode):
            return ("v", key.vk) if key.vk else ("c", (key.char or "").lower())
        return ("c", str(key).lower())

    def _handle(self, item):
        key, down = item
        canon = _canon(key)
        physical = self._physical(key)
        if down:
            self._down_physical.setdefault(canon, set()).add(physical)
        else:
            held = self._down_physical.get(canon)
            if held is not None:
                held.discard(physical)
                if not held:
                    self._down_physical.pop(canon, None)
        for keys, cb, state in self._hot:
            if canon not in keys:
                continue
            if down:
                state.add(canon)
                if state == keys:
                    try:
                        cb()
                    except Exception:
                        logger.debug("hotkey callback failed", exc_info=True)
            else:
                # Remove the canonical key only when no physical key that
                # maps to it is still pressed (Ctrl left + Ctrl right).
                if canon not in self._down_physical:
                    state.discard(canon)
        return True


class _KeyboardController:
    def __init__(self):
        self._mods: Dict[int, tuple] = {}

    def _inj(self):
        return system.get_injector()

    def _resolve(self, key):
        """-> (evdev_code, need_shift, need_altgr)"""
        if isinstance(key, Key):
            code = kc.key_string_to_evdev(f"Key.{key.name}")
            return (code, False, False) if code else (None, False, False)
        if isinstance(key, KeyCode):
            if key.char:
                return self._resolve(key.char)
            code = kc.VK_TO_EVDEV.get((key.vk or 0) & 0xFF)
            return (code, False, False)
        text = str(key)
        code = kc.key_string_to_evdev(text) if len(text) > 1 else None
        if code:
            return code, False, False
        info = get_layout().key_for_char(text) if len(text) == 1 else None
        if info:
            return info
        code = kc.key_string_to_evdev(text)
        return (code, False, False) if code else (None, False, False)

    def press(self, key):
        code, shift, altgr = self._resolve(key)
        if code is None:
            raise ValueError(f"cannot type {key!r} with the current keyboard layout")
        inj = self._inj()
        hub = get_hub()
        pressed = []
        if shift and not (hub.is_down(42) or hub.is_down(54)):
            inj.key(42, True)
            pressed.append(42)
        if altgr and not hub.is_down(100):
            inj.key(100, True)
            pressed.append(100)
        try:
            inj.key(code, True)
        except BaseException:
            # Undo only the modifiers this call pressed; leave pre-existing
            # ones held.
            for mod in reversed(pressed):
                try:
                    inj.key(mod, False)
                except Exception:
                    pass
            self._mods.pop(code, None)
            raise
        self._mods[code] = tuple(pressed)

    def release(self, key):
        code, _s, _a = self._resolve(key)
        if code is None:
            return
        inj = self._inj()
        inj.key(code, False)
        for mod in reversed(self._mods.pop(code, ())):
            inj.key(mod, False)

    def tap(self, key):
        self.press(key)
        self.release(key)

    def type(self, text: str):
        for ch in text:
            self.tap(ch)


keyboard = types.SimpleNamespace(
    Key=Key, KeyCode=KeyCode, Listener=_KeyboardListener, GlobalHotKeys=GlobalHotKeys,
    HotKey=HotKey, Controller=_KeyboardController,
)


# ═══ mouse ══════════════════════════════════════════════════════════════════
class Button(enum.Enum):
    unknown = 0
    left = 1
    middle = 2
    right = 3
    x1 = 4
    x2 = 5

    def __str__(self):
        return f"Button.{self.name}"


class _MouseListener(_ThreadedListener):
    def __init__(self, on_move=None, on_click=None, on_scroll=None, suppress=False, **_kw):
        super().__init__()
        self.on_move, self.on_click, self.on_scroll = on_move, on_click, on_scroll
        self._tracker = None
        self._tracker_cb = None
        self._tracker_lock = threading.Lock()

    def _subscribe(self):
        token = get_hub().subscribe(self._on_event)
        self._token = token
        if self._stopped.is_set():
            get_hub().unsubscribe(token)
            self._token = None
            return
        tracker = compositor.get_tracker()
        if tracker is None:
            return
        try:
            tracker.acquire(0.5)
        except Exception:
            logger.debug("mouse listener has no cursor feed", exc_info=True)
            return
        with self._tracker_lock:
            if self._stopped.is_set():
                # stop() ran while acquire() was waiting; it could not see
                # the tracker yet, so release it here.
                tracker.release()
                return
            self._tracker = tracker
            if self.on_move:
                self._tracker_cb = lambda x, y, t: self._q.put(("move", x, y))
                tracker.listeners.append(self._tracker_cb)

    def _unsubscribe(self):
        if self._token is not None:
            get_hub().unsubscribe(self._token)
            self._token = None
        with self._tracker_lock:
            tracker, cb = self._tracker, self._tracker_cb
            self._tracker = None
            self._tracker_cb = None
        if tracker is not None:
            if cb in tracker.listeners:
                tracker.listeners.remove(cb)
            tracker.release()

    def _pos(self):
        if self._tracker is not None and self._tracker.pos is not None:
            return self._tracker.pos
        return (0, 0)

    def _on_event(self, ev: HubEvent):
        x, y = self._pos()
        if ev.kind == "button":
            name = kc.BUTTON_CODE_TO_NAME.get(ev.code, "unknown")
            self._q.put(("click", x, y, Button[name], bool(ev.value)))
        elif ev.kind == "wheel":
            self._q.put(("scroll", x, y, ev.x, ev.y))

    def _handle(self, item):
        kind = item[0]
        if kind == "move" and self.on_move:
            return self.on_move(item[1], item[2])
        if kind == "click" and self.on_click:
            return self.on_click(item[1], item[2], item[3], item[4])
        if kind == "scroll" and self.on_scroll:
            return self.on_scroll(item[1], item[2], item[3], item[4])
        return True


class _MouseController:
    @property
    def position(self):
        pos = system.cursor_position()
        return pos if pos is not None else (0, 0)

    @position.setter
    def position(self, value):
        system.move_to(int(value[0]), int(value[1]))

    def move(self, dx, dy):
        system.get_injector().move_relative(int(dx), int(dy))

    def press(self, button):
        name = button.name if isinstance(button, Button) else str(button)
        system.get_injector().button(name, True)

    def release(self, button):
        name = button.name if isinstance(button, Button) else str(button)
        system.get_injector().button(name, False)

    def click(self, button, count=1):
        for _ in range(count):
            self.press(button)
            self.release(button)

    def scroll(self, dx, dy):
        system.get_injector().scroll(dx, dy)


mouse = types.SimpleNamespace(Button=Button, Listener=_MouseListener, Controller=_MouseController)
