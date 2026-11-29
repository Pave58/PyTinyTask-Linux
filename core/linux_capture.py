"""Recording backend for Linux/Wayland.

Sources
-------
* ``/dev/input`` (evdev hub): keys, mouse buttons, wheel and *raw* pointer deltas,
  all with kernel timestamps.
* KWin cursor feed (``workspace.cursorPos``): the host pointer position while it
  is free.

Free-cursor movement is recorded from the compositor feed (the coordinates the
user saw). A visible nested target is considered locked only after repeated raw
motion arrives without matching cursor movement; locked movement is recorded
from evdev deltas.

The feed is required for mouse recording. Raw deltas are unaccelerated device
units and the pointer origin would be a guess, so a recording made without it
would start and replay in the wrong places; ``start()`` refuses instead.
"""

import logging
import math
import os
import queue
import threading
import time
from collections import deque
from typing import Deque, List, Optional, Tuple

from linuxio import compositor, keycodes as kc, kwin, system
from linuxio.evdev_input import HubEvent, get_hub
from utils.key_names import vk_to_key_string
from utils.platform_utils import is_outward_edge_delta

logger = logging.getLogger(__name__)

# Mouse events are processed slightly late so that the KWin position update that
# belongs to them (delivered over D-Bus) has already arrived.
MOUSE_SETTLE_NS = 8_000_000
# Pointer-lock promotion thresholds (same spirit as the original Windows heuristic)
LOCK_MIN_PACKETS = 4
LOCK_MIN_DISTANCE = 8
LOCK_MIN_DURATION_NS = 20_000_000
# KWin reports cursor positions over D-Bus while evdev delivers directly from
# the kernel. Their callback timestamps can differ by several display frames,
# so associate events with actual position changes in a wider window instead
# of treating a 3 ms timestamp mismatch as a pointer lock.
CURSOR_MATCH_WINDOW_NS = 30_000_000
PENDING_MAX_AGE_NS = 250_000_000


class LinuxCaptureMixin:
    """Mixin used by :class:`core.recorder.Recorder`."""

    # ── lifecycle ──────────────────────────────────────────────────────────
    def _init_capture_state(self):
        self._hub_token: Optional[int] = None
        self._tracker = None
        self._cursor_pos: Optional[Tuple[int, int]] = None
        self._pos_history: Deque[Tuple[int, int, int]] = deque(maxlen=8192)
        self._tracker_healthy: bool = False
        self._mouse_queue: "queue.Queue" = queue.Queue()
        self._mouse_worker: Optional[threading.Thread] = None
        self._mouse_worker_stop = threading.Event()
        self._capture_error: Optional[str] = None
        self._capture_cursor_origin = (0, 0)
        self._capture_cursor_bounds: Optional[Tuple[int, int, int, int]] = None
        self._capture_cursor_source_size: Optional[Tuple[int, int]] = None

    def _cursor_to_capture_space(self, position: Optional[Tuple[int, int]]):
        if position is None:
            return None
        origin_x, origin_y = self._capture_cursor_origin
        x = int(position[0]) - origin_x
        y = int(position[1]) - origin_y
        source_size = self._capture_cursor_source_size
        bounds = self._capture_cursor_bounds
        if source_size is not None and bounds is not None:
            source_width, source_height = source_size
            left, top, right, bottom = bounds
            if source_width > 0 and source_height > 0 and right > left and bottom > top:
                x = left + round(x * (right - left) / source_width)
                y = top + round(y * (bottom - top) / source_height)
        return x, y

    def _get_cursor_position(self) -> Optional[Tuple[int, int]]:
        """Best known cursor position (live feed first, one-shot query otherwise)."""
        if self._tracker is not None and self._cursor_pos is not None:
            return self._cursor_pos
        try:
            return self._cursor_to_capture_space(system.cursor_position())
        except Exception:
            return None

    def _start_capture_backend(self, initial_cursor: Optional[Tuple[int, int]] = None):
        """Subscribe to evdev + the KWin cursor feed."""
        self._mouse_worker_stop.clear()
        self._mouse_queue = queue.Queue()
        self._pos_history.clear()
        self._tracker_healthy = False
        self._tracker = None
        self._cursor_pos = initial_cursor

        hub = get_hub()
        hub.start()
        if not hub.device_names and hub.last_error:
            raise RuntimeError(hub.last_error)

        # Subscribe before starting the slower compositor cursor handshake.
        # The hub serializes this snapshot with event delivery, so held keys
        # are recorded before any presses/releases that happen after startup.
        self._mouse_worker = threading.Thread(target=self._mouse_worker_loop, name="RecorderMouse", daemon=True)
        self._mouse_worker.start()
        if self.rec_keys:
            self._hub_token = hub.subscribe_with_snapshot(
                self._on_hub_event,
                lambda pressed: self._record_initial_pressed_keys(
                    pressed_codes=pressed, timestamp=self._timestamp_offset
                ),
            )
        else:
            self._hub_token = hub.subscribe(self._on_hub_event)

        backend = 'evdev'
        if self.rec_mouse:
            tracker = None
            try:
                tracker = compositor.get_tracker()
                if tracker is not None:
                    tracker.listeners.append(self._on_cursor_update)
                    got_first = tracker.acquire(0.8)
                    self._tracker = tracker
                    if tracker.pos is not None:
                        self._cursor_pos = self._cursor_to_capture_space(tracker.pos)
                        self._record_position_sample(
                            self._cursor_pos[0], self._cursor_pos[1], time.perf_counter_ns()
                        )
                    self._tracker_healthy = bool(got_first)
                    backend = 'evdev+gnome' if compositor.is_gnome() else 'evdev+kwin'
                else:
                    # Without the compositor feed there is no way to read the
                    # real pointer position. Integrating raw deltas from a
                    # guessed origin produces a path that starts in the wrong
                    # place and diverges from what the user did, so refuse
                    # instead of recording a macro that replays wrong clicks.
                    raise RuntimeError(compositor.cursor_feed_required_error())
            except RuntimeError:
                self._tracker = None
                raise
            except Exception as exc:
                # A feed that exists but cannot start is just as unusable as a
                # missing one: no real pointer position means no recording.
                logger.warning("Could not start the compositor cursor feed: %s", exc)
                if tracker is not None and self._on_cursor_update in tracker.listeners:
                    tracker.listeners.remove(self._on_cursor_update)
                self._tracker = None
                raise RuntimeError(compositor.cursor_feed_required_error()) from exc
        self.capture_backend = backend
        # raw-delta lock detection needs a trustworthy position feed
        self.game_mode = bool(self._tracker_healthy)

    def _stop_capture_backend(self):
        hub = get_hub()
        if self._hub_token is not None:
            hub.unsubscribe(self._hub_token)
            self._hub_token = None
        # let queued mouse events (with their settle delay) finish, then flush
        self._mouse_queue.put(None)
        worker = self._mouse_worker
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=1.0)
        self._mouse_worker = None
        tracker = self._tracker
        if tracker is not None:
            if self._on_cursor_update in tracker.listeners:
                tracker.listeners.remove(self._on_cursor_update)
            try:
                tracker.release()
            except Exception:
                logger.debug("tracker release failed", exc_info=True)
        self._tracker = None
        self._tracker_healthy = False

    # ── timestamps ─────────────────────────────────────────────────────────
    def _timestamp_from_ns(self, t_ns: int) -> Optional[float]:
        """Macro-relative timestamp for a monotonic ``perf_counter_ns`` time."""
        with self._pause_lock:
            if any(start <= t_ns < end for start, end in self._pause_intervals):
                return None
            if self.paused and self._pause_started_ns and t_ns >= self._pause_started_ns:
                return None
            # Convert historical events using only pauses that had already
            # ended at that event's timestamp. A queued pre-pause mouse event
            # may be processed after resume, when the current pause total is
            # larger than the total that applied when the event happened.
            paused_ns = sum(end - start for start, end in self._pause_intervals if end <= t_ns)
        elapsed = max(0, int(t_ns) - self._clock_start_ns - paused_ns)
        return max(0.0, self._timestamp_offset + elapsed / 1_000_000_000.0)

    # ── cursor feed ────────────────────────────────────────────────────────
    def _record_position_sample(self, x: int, y: int, t_ns: int):
        self._pos_history.append((t_ns, x, y))

    def _position_at(self, t_ns: int) -> Optional[Tuple[int, int]]:
        """Cursor position at (or just before) ``t_ns``."""
        hist = self._pos_history
        if not hist:
            return self._cursor_pos
        best = None
        for sample in reversed(hist):
            if sample[0] <= t_ns:
                best = sample
                break
        if best is None:
            best = hist[0]
        return (best[1], best[2])

    def _cursor_moved_near(self, t_ns: int) -> bool:
        """Whether KWin reported actual cursor movement near an evdev event."""
        hist = self._pos_history
        newer = None
        for sample in reversed(hist):
            delta_ns = sample[0] - t_ns
            if delta_ns > CURSOR_MATCH_WINDOW_NS:
                continue
            if newer is not None and newer[1:3] != sample[1:3]:
                return True
            if delta_ns < -CURSOR_MATCH_WINDOW_NS:
                break
            newer = sample
        return False

    def _on_cursor_update(self, x: int, y: int, t_ns: int):
        """Called by the KWin tracker thread for every pointer position change."""
        x, y = self._cursor_to_capture_space((x, y))
        previous = self._cursor_pos
        self._cursor_pos = (x, y)
        self._record_position_sample(x, y, t_ns)
        self._tracker_healthy = True
        was_pointer_locked = False
        if self.relative_mouse_capture and previous != (x, y):
            # A visible cursor update means pointer lock is currently off.
            # In particular, Sway/KWin may report the cursor's restore warp
            # when a game releases Shift Lock; that is state information, not
            # a relative movement to add to the recording.
            with self._game_mode_state_lock:
                was_pointer_locked = self._game_mode_cursor_locked
                self._game_mode_cursor_locked = False
                self._game_mode_relative_segment_active = False
                self._pending_raw_packets = []
                self._stationary_raw_packets = 0
                self._stationary_raw_distance = 0
            if was_pointer_locked:
                logger.info("Visible target pointer unlocked; ignoring cursor restore warp")
        if not self.recording or not self.rec_mouse or previous == (x, y):
            return
        event_timestamp = self._timestamp_from_ns(t_ns)
        if self.relative_mouse_capture:
            if was_pointer_locked and event_timestamp is not None:
                # Reset the replay origin when a locked game cursor is
                # restored. Without this boundary, later free-cursor deltas
                # are applied to the pre-lock position (or to wherever the
                # user moved the cursor during playback).
                self.record_event(
                    'move',
                    timestamp=event_timestamp,
                    force=self.paused,
                    game_mode_anchor=True,
                    pointer_locked=False,
                    x=x,
                    y=y,
                )
                return
            if self.relative_mouse_raw:
                return
            if event_timestamp is not None and previous is not None:
                self.record_event(
                    'mouse_delta',
                    timestamp=event_timestamp,
                    force=self.paused,
                    dx=x - previous[0],
                    dy=y - previous[1],
                )
            return
        with self._game_mode_state_lock:
            self._game_mode_cursor_locked = False
            self._game_mode_relative_segment_active = False
            self._pending_raw_packets = []
            self._stationary_raw_packets = 0
            self._stationary_raw_distance = 0
            if event_timestamp is not None:
                self._last_visible_mouse_event_timestamp = event_timestamp
        if event_timestamp is not None:
            self.record_event('move', timestamp=event_timestamp, force=self.paused, x=x, y=y)

    # ── hub events ─────────────────────────────────────────────────────────
    def _on_hub_event(self, ev: HubEvent):
        if not self.recording:
            return
        if ev.kind == 'key':
            self._handle_key_event(ev)
        elif ev.kind in ('button', 'wheel', 'rel'):
            if self.rec_mouse:
                self._mouse_queue.put(ev)

    def _handle_key_event(self, ev: HubEvent):
        code = ev.code
        vk = kc.EVDEV_TO_VK.get(code, 0)
        scan_code = kc.EVDEV_TO_SCAN.get(code, 0)
        key_str = vk_to_key_string(vk) if vk else ''
        key_str, vk, scan_code = self._normalize_standard_key_record(None, key_str, vk, scan_code)
        pressed = bool(ev.value)

        callbacks = self._hotkey_callbacks if pressed else self._hotkey_release_callbacks
        callback = callbacks.get(vk) if vk else None
        if callback is not None:
            try:
                callback()
            except Exception:
                logger.error("Hotkey callback failed", exc_info=True)

        if not self.rec_keys:
            return
        if self._is_hotkey_keyboard_event(vk, scan_code, key_str):
            return
        event_timestamp = self._timestamp_from_ns(ev.t_ns)
        if event_timestamp is None:
            return
        self.record_event('press' if pressed else 'key_release',
                          timestamp=event_timestamp, force=self.paused,
                          key=key_str, vk=vk, scan_code=scan_code)

    # ── mouse sequencing ───────────────────────────────────────────────────
    def _mouse_worker_loop(self):
        while True:
            try:
                ev = self._mouse_queue.get(timeout=0.5)
            except queue.Empty:
                if self._mouse_worker_stop.is_set():
                    return
                continue
            if ev is None:
                self._drain_mouse_queue()
                return
            delay = (ev.t_ns + MOUSE_SETTLE_NS - time.perf_counter_ns()) / 1e9
            if delay > 0:
                time.sleep(min(delay, 0.05))
            try:
                self._process_mouse_event(ev)
            except Exception:
                logger.error("Error processing mouse event", exc_info=True)

    def _drain_mouse_queue(self):
        while True:
            try:
                ev = self._mouse_queue.get_nowait()
            except queue.Empty:
                return
            if ev is None:
                continue
            try:
                self._process_mouse_event(ev)
            except Exception:
                logger.error("Error processing mouse event", exc_info=True)

    def _process_mouse_event(self, ev: HubEvent):
        if not self.recording:
            return
        ts = self._timestamp_from_ns(ev.t_ns)
        if ts is None:
            return
        if ev.kind == 'button':
            pos = self._position_at(ev.t_ns) or self._cursor_pos or (0, 0)
            name = kc.BUTTON_CODE_TO_NAME.get(ev.code, 'left')
            self.record_event('click' if ev.value else 'release', timestamp=ts, force=self.paused,
                              x=pos[0], y=pos[1], button=name)
        elif ev.kind == 'wheel':
            pos = self._position_at(ev.t_ns) or self._cursor_pos or (0, 0)
            self.record_event('scroll', timestamp=ts, force=self.paused,
                              x=pos[0], y=pos[1], dx=ev.x, dy=ev.y)
        elif ev.kind == 'rel':
            self._process_raw_delta(ev)

    def _process_raw_delta(self, ev: HubEvent):
        dx, dy, t_ns = int(ev.x), int(ev.y), int(ev.t_ns)
        if dx == 0 and dy == 0:
            return

        if self.relative_mouse_capture:
            cursor_followed_event = bool(
                self._tracker_healthy
                and self._cursor_moved_near(t_ns)
            )
            with self._game_mode_state_lock:
                was_pointer_locked = self._game_mode_cursor_locked
            if (
                not was_pointer_locked
                and not cursor_followed_event
                and is_outward_edge_delta(
                    self._cursor_pos, dx, dy, bounds=self._capture_cursor_bounds
                )
            ):
                # At the edge of the visible target, attempted outward motion
                # produces raw packets but no cursor update; that is not an
                # application pointer lock.
                with self._game_mode_state_lock:
                    self._pending_raw_packets = []
                    self._stationary_raw_packets = 0
                    self._stationary_raw_distance = 0
                return

            promoted: List[Tuple[int, int, int]] = []
            with self._game_mode_state_lock:
                if cursor_followed_event:
                    self._game_mode_cursor_locked = False
                    self._game_mode_relative_segment_active = False
                    self._pending_raw_packets = []
                    self._stationary_raw_packets = 0
                    self._stationary_raw_distance = 0
                elif not self._game_mode_cursor_locked and not self.relative_mouse_raw:
                    pending = [
                        packet for packet in self._pending_raw_packets
                        if t_ns - packet[0] <= PENDING_MAX_AGE_NS
                    ]
                    pending.append((t_ns, dx, dy))
                    self._pending_raw_packets = pending
                    self._stationary_raw_packets = len(pending)
                    self._stationary_raw_distance = sum(
                        abs(packet[1]) + abs(packet[2]) for packet in pending
                    )
                    if (len(pending) >= LOCK_MIN_PACKETS
                            and self._stationary_raw_distance >= LOCK_MIN_DISTANCE
                            and t_ns - pending[0][0] >= LOCK_MIN_DURATION_NS):
                        self._game_mode_cursor_locked = True
                        self._pending_raw_packets = []
                        self._stationary_raw_packets = 0
                        self._stationary_raw_distance = 0
                        promoted = pending
                is_pointer_locked = self._game_mode_cursor_locked
            if was_pointer_locked != is_pointer_locked:
                logger.info(
                    "Visible target pointer mode changed: %s",
                    "locked" if is_pointer_locked else "free",
                )

            if is_pointer_locked:
                first_locked_ns = promoted[0][0] if promoted else t_ns
                lock_timestamp = self._timestamp_from_ns(first_locked_ns)
                if lock_timestamp is not None:
                    self._ensure_game_mode_anchor(
                        timestamp=lock_timestamp, force=self.paused,
                    )

            if not self.relative_mouse_raw and cursor_followed_event:
                # KWin's cursor feed follows the nested Sway pointer after its
                # acceleration/constraints. Use that delta once instead of
                # double-counting the corresponding raw device event. If the
                # pointer is truly locked and KWin has no matching update, keep
                # the raw delta as a fallback.
                return

            packets = promoted if promoted else ([(t_ns, dx, dy)] if is_pointer_locked or self.relative_mouse_raw else [])
            for packet_ns, packet_dx, packet_dy in packets:
                ts = self._timestamp_from_ns(packet_ns)
                if ts is not None:
                    self.record_event(
                        'mouse_delta', timestamp=ts, force=self.paused,
                        dx=packet_dx, dy=packet_dy,
                    )
            return

        if not self._tracker_healthy:
            # The feed exists but has not reported a position yet (it starts
            # within milliseconds). Guessing one from raw deltas would put the
            # path somewhere the pointer never was, so wait for the real one.
            logger.debug("Dropping raw pointer motion received before the first cursor position")
            return

        with self._game_mode_state_lock:
            locked = self._game_mode_cursor_locked
        if locked:
            self._record_locked_delta(dx, dy, t_ns)
            return

        # Match by observed position movement, not callback ordering. The feed
        # may report an evdev event a little before or after its timestamp.
        if self._cursor_moved_near(t_ns):
            with self._game_mode_state_lock:
                self._pending_raw_packets = []
                self._stationary_raw_packets = 0
                self._stationary_raw_distance = 0
            return
        if is_outward_edge_delta(self._cursor_pos, dx, dy):
            return

        promote: List[Tuple[int, int, int]] = []
        with self._game_mode_state_lock:
            pending = [p for p in self._pending_raw_packets if t_ns - p[0] <= PENDING_MAX_AGE_NS]
            pending.append((t_ns, dx, dy))
            self._pending_raw_packets = pending
            self._stationary_raw_packets = len(pending)
            self._stationary_raw_distance = sum(abs(p[1]) + abs(p[2]) for p in pending)
            if (len(pending) >= LOCK_MIN_PACKETS
                    and self._stationary_raw_distance >= LOCK_MIN_DISTANCE
                    and t_ns - pending[0][0] >= LOCK_MIN_DURATION_NS):
                self._game_mode_cursor_locked = True
                promote = list(pending)
                self._pending_raw_packets = []
        for p_t, p_dx, p_dy in promote:
            self._record_locked_delta(p_dx, p_dy, p_t)

    def _record_locked_delta(self, dx: int, dy: int, t_ns: int):
        ts = self._timestamp_from_ns(t_ns)
        if ts is None:
            return
        self._ensure_game_mode_anchor(timestamp=ts, force=self.paused)
        self.record_event('mouse_delta', timestamp=ts, force=self.paused, dx=dx, dy=dy)

    # ── ordered insertion ──────────────────────────────────────────────────
    @staticmethod
    def _insert_action_ordered(actions: list, action) -> None:
        """Append, keeping actions sorted by timestamp (stable for equal times)."""
        index = len(actions)
        ts = action.timestamp
        while index > 0 and actions[index - 1].timestamp > ts:
            index -= 1
        actions.insert(index, action)

    def _is_hotkey_keyboard_event(self, vk: int, scan_code: int, key_str: str = '') -> bool:
        """Return True when a keyboard event matches a configured app hotkey."""
        try:
            normalized_vk = int(vk or 0)
        except (TypeError, ValueError):
            normalized_vk = 0
        try:
            normalized_scan = int(scan_code or 0)
        except (TypeError, ValueError):
            normalized_scan = 0
        normalized_key = str(key_str or '')

        if normalized_vk and normalized_vk in getattr(self, '_hotkey_vk_codes', set()):
            return True
        if normalized_scan and normalized_scan in getattr(self, '_hotkey_scan_codes', set()):
            return True
        if normalized_key and normalized_key in getattr(self, '_hotkey_key_strings', set()):
            return True
        return False
