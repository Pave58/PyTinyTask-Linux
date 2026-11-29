"""
Recorder class - Records user actions (mouse and keyboard)
"""

from typing import List, Optional, Tuple
import time
import logging
import threading
import os
import queue

from core.action import Action
from core.footage import (
    FOOTAGE_FPS,
    FootageStore,
    capture_footage_frame_fast,
    clone_footage_frames,
    copy_footage_source_to_temp,
    create_temp_footage_store,
    delete_footage_store,
    encode_footage_snapshot,
    read_compressed_footage_header,
)
from core.linux_capture import LinuxCaptureMixin
from linuxio import keycodes as _kc
from linuxio.evdev_input import get_hub
from utils.key_names import vk_to_key_string
from utils.platform_utils import get_scan_code

logger = logging.getLogger(__name__)

_EXACT_INPUT_ACTION_TYPES = {
    'move',
    'click',
    'release',
    'press',
    'key_release',
    'scroll',
    'mouse_delta',
}
_PRINT_SCREEN_SCAN_CODE = 0xE037
_UNKNOWN_SPECIAL_VK = 0xFF
_GENERIC_MODIFIER_VKS = {
    0x10: (0xA0, 0xA1),  # Shift, left/right shift
    0x11: (0xA2, 0xA3),  # Ctrl, left/right ctrl
    0x12: (0xA4, 0xA5),  # Alt, left/right alt
}
_INITIAL_KEYBOARD_VK_CODES = tuple(sorted({
    *range(0x08, 0x21),
    *range(0x21, 0x2F),
    *range(0x30, 0x3A),
    *range(0x41, 0x5E),
    *range(0x60, 0x88),
    0x90,
    0x91,
    *range(0xA0, 0xA6),
    *range(0xBA, 0xC1),
    *range(0xDB, 0xDF),
    0xE2,
}))


def _clamp_point_to_virtual_screen(x: int, y: int) -> Tuple[int, int]:
    try:
        from utils.platform_utils import clamp_point_to_virtual_screen

        return clamp_point_to_virtual_screen(x, y)
    except Exception:
        return int(x), int(y)


def _get_virtual_screen_rect() -> Tuple[int, int, int, int]:
    try:
        from utils.platform_utils import get_virtual_screen_rect

        return get_virtual_screen_rect()
    except Exception:
        return 0, 0, 1, 1


def _coerce_capture_rect(capture_rect) -> Optional[Tuple[int, int, int, int]]:
    if not isinstance(capture_rect, (list, tuple)) or len(capture_rect) != 4:
        return None
    try:
        left, top, right, bottom = [int(value) for value in capture_rect]
    except (TypeError, ValueError):
        return None
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


class Recorder(LinuxCaptureMixin):
    """
    Record the user's mouse and keyboard actions
    
    Attributes:
        actions (List[Action]): List of recorded actions
        recording (bool): Whether recording is currently active
        rec_mouse (bool): Whether mouse input is being recorded
        rec_keys (bool): Whether keyboard input is being recorded
        game_mode (bool): Whether Game Mode is enabled (raw input for deltas)
    
    Note:
        Recorder is controlled exclusively by start() and stop() methods.
        The UI is responsible for managing recording state via hotkeys.
    """
    
    def __init__(self):
        self.actions: List[Action] = []
        self.start_time: float = 0
        self.recording: bool = False
        self.paused: bool = False
        self.pause_time: float = 0  # Time when paused (for adjusting timestamps)
        self.total_pause_duration: float = 0  # Total accumulated pause time
        self.rec_mouse: bool = True
        self.rec_keys: bool = True
        self.record_footage: bool = True
        self.footage_capture_rect: Optional[Tuple[int, int, int, int]] = None
        self.game_mode: bool = False
        self._timestamp_offset: float = 0.0
        self._clock_start_ns: int = 0
        self._stop_timestamp: Optional[float] = None
        self._pause_started_ns: int = 0
        self._paused_total_ns: int = 0
        self._pause_lock = threading.RLock()
        self._pause_intervals = ()
        self.lock = threading.Lock()  # Thread safety for actions list
        self.capture_backend: str = 'standard'
        self.relative_mouse_capture: bool = False
        self.relative_mouse_raw: bool = False
        
        # Window-relative recording mode (Feature 3)
        self.relative_mode: bool = False
        self.target_window_title: str = ''
        self.target_window_class: str = ''
        
        # Game mode (pointer lock) state
        self._init_capture_state()
        self._game_mode_state_lock = threading.Lock()
        self._game_mode_cursor_locked: bool = False
        self._last_cursor_sample: Optional[Tuple[int, int]] = None
        self._game_mode_anchor_position: Optional[Tuple[int, int]] = None
        self._game_mode_relative_segment_active: bool = False
        self._pending_raw_packets = []
        self._stationary_raw_packets: int = 0
        self._stationary_raw_distance: int = 0
        self._last_visible_mouse_event_timestamp: Optional[float] = None
        self._lock_transition_suppress_until: Optional[float] = None
        self._hotkey_vk_codes = set()
        self._hotkey_scan_codes = set()
        self._hotkey_key_strings = set()
        self._hotkey_callbacks: dict = {}  # VK code -> callback function for game mode hotkey detection
        self._hotkey_release_callbacks: dict = {}  # VK code -> release callback for edge-triggered hotkeys

        # Low-resolution editor footage captured during recording.
        self.footage_frames = []
        self.footage_store_path: Optional[str] = None
        self._footage_frame_count: int = 0
        self._footage_thread: Optional[threading.Thread] = None
        self._footage_writer_thread: Optional[threading.Thread] = None
        self._footage_capture_queue = None
        self._footage_stop_event = threading.Event()
        self._footage_lock = threading.Lock()
        self._footage_capture_error: Optional[str] = None
        self._footage_backend: str = 'none'

    def get_footage_frame_count(self) -> int:
        """Return the current available footage frame count without loading blobs."""
        path = getattr(self, 'footage_store_path', None)
        if path and os.path.exists(path):
            compressed_header = read_compressed_footage_header(path)
            if compressed_header:
                try:
                    count = int(compressed_header.get("frames", 0) or 0)
                except (TypeError, ValueError):
                    count = 0
                self._footage_frame_count = count
                return count
            store = FootageStore(path)
            try:
                count = store.frame_count()
                self._footage_frame_count = count
                return count
            finally:
                store.close()
        return len(getattr(self, 'footage_frames', []) or [])

    def get_footage_source(self):
        """Return a lazy footage source for the editor when possible."""
        path = getattr(self, 'footage_store_path', None)
        if path and os.path.exists(path):
            compressed_header = read_compressed_footage_header(path)
            if compressed_header:
                store = copy_footage_source_to_temp(path)
                if store:
                    setattr(store, "_delete_on_close", True)
                    try:
                        self._footage_frame_count = int(compressed_header.get("frames", 0) or 0)
                    except (TypeError, ValueError):
                        self._footage_frame_count = 0
                    return store
                return []
            store = FootageStore(path)
            if store.frame_count() > 0:
                return store
            store.close()
        return clone_footage_frames(getattr(self, 'footage_frames', []))

    @staticmethod
    def _now_ns() -> int:
        """Return a monotonic high-resolution timestamp in nanoseconds."""
        return time.perf_counter_ns()

    @staticmethod
    def _normalize_standard_key_record(key, key_str: str, vk: int, scan_code: int):
        """Canonicalize pynput keyboard events for storage in the macro timeline."""
        normalized_key = str(key_str or '')
        normalized_vk = int(vk or 0)
        normalized_scan_code = int(scan_code or 0)

        key_name = str(getattr(key, 'name', '') or '')
        if normalized_key == 'Key.print_screen' or key_name == 'print_screen':
            return 'Key.print_screen', _kc.VK_PRINT_SCREEN, _PRINT_SCREEN_SCAN_CODE

        if normalized_vk == _UNKNOWN_SPECIAL_VK and normalized_key in {'<255>', '<vk:255>'}:
            normalized_vk = 0
            normalized_scan_code = 0

        return normalized_key, normalized_vk, normalized_scan_code

    @staticmethod
    def _last_action_timestamp(actions: List[Action]) -> float:
        timestamp = 0.0
        for action in actions or []:
            try:
                timestamp = max(timestamp, float(getattr(action, 'timestamp', 0.0) or 0.0))
            except (TypeError, ValueError):
                continue
        return max(0.0, timestamp)

    @staticmethod
    def _append_missing_input_releases_to_actions(
        actions: List[Action],
        timestamp: float,
        cursor_position: Optional[Tuple[int, int]] = None,
    ) -> int:
        """Close key/button presses that are still logically down in a recording segment."""
        if not actions:
            return 0

        open_inputs = {}
        for action in actions:
            data = getattr(action, 'data', {}) or {}
            if action.type == 'press':
                key = str(data.get('key', '') or '')
                if key:
                    open_inputs[('key', key)] = action
            elif action.type == 'key_release':
                key = str(data.get('key', '') or '')
                if key:
                    open_inputs.pop(('key', key), None)
            elif action.type == 'click':
                button = str(data.get('button', 'left') or 'left').lower()
                open_inputs[('mouse', button)] = action
            elif action.type == 'release':
                button = str(data.get('button', 'left') or 'left').lower()
                open_inputs.pop(('mouse', button), None)

        if not open_inputs:
            return 0

        release_timestamp = max(
            Recorder._last_action_timestamp(actions),
            max(0.0, float(timestamp or 0.0)),
        )
        appended = 0

        for kind, identifier in reversed(list(open_inputs.keys())):
            source_action = open_inputs[(kind, identifier)]
            source_data = getattr(source_action, 'data', {}) or {}
            if kind == 'key':
                release_data = {
                    'key': identifier,
                    'game_mode_hybrid': True,
                }
                for field in ('vk', 'scan_code'):
                    if field in source_data:
                        release_data[field] = source_data[field]
                actions.append(Action('key_release', release_timestamp, **release_data))
                appended += 1
                continue

            release_data = {
                'button': identifier,
                'game_mode_hybrid': True,
            }
            for field in (
                'input_mode',
                'coord_mode',
                'rel_window_title',
                'rel_window_class',
                'window_title',
                'window_class',
                'client_x',
                'client_y',
            ):
                if field in source_data:
                    release_data[field] = source_data[field]

            if release_data.get('input_mode') != 'relative' and cursor_position is not None:
                release_data['x'] = int(cursor_position[0])
                release_data['y'] = int(cursor_position[1])
            else:
                if 'x' in source_data:
                    release_data['x'] = source_data['x']
                if 'y' in source_data:
                    release_data['y'] = source_data['y']

            actions.append(Action('release', release_timestamp, **release_data))
            appended += 1

        return appended

    def _is_virtual_key_pressed(self, vk: int) -> bool:
        """Return True when the VK maps to a key that is physically down right now."""
        try:
            code = _kc.EXTENDED_VK_TO_EVDEV.get(int(vk) & 0xFF) or _kc.VK_TO_EVDEV.get(int(vk) & 0xFF)
            return bool(code and get_hub().is_down(code))
        except Exception:
            logger.debug("Failed to query keyboard state for VK %s", vk, exc_info=True)
            return False

    def _record_initial_pressed_keys(self, pressed_codes=None, timestamp: Optional[float] = None):
        """Record key-down events for keyboard keys held before recording started."""
        if not self.rec_keys:
            return

        pressed_vks = set()
        if pressed_codes is None:
            pressed_codes = get_hub().pressed_keys()
        for code in pressed_codes:
            vk = _kc.EVDEV_TO_VK.get(code, 0)
            if vk:
                pressed_vks.add(vk)

        initial_timestamp = self._timestamp_offset if timestamp is None else timestamp
        for vk in sorted(pressed_vks):
            scan_code = _kc.EVDEV_TO_SCAN.get(_kc.EXTENDED_VK_TO_EVDEV.get(vk) or _kc.VK_TO_EVDEV.get(vk, 0), 0)
            key_str = vk_to_key_string(vk)
            key_str, vk, scan_code = self._normalize_standard_key_record(None, key_str, vk, scan_code)
            if self._is_hotkey_keyboard_event(vk, scan_code, key_str):
                continue
            self.record_event(
                'press',
                timestamp=initial_timestamp,
                key=key_str,
                vk=vk,
                scan_code=scan_code,
                initial_state=True,
            )

    def start(self, rec_mouse: bool = True, rec_keys: bool = True, game_mode: bool = False,
              relative_mode: bool = False, target_window_title: str = '', target_window_class: str = '',
              append_actions: Optional[List[Action]] = None, append_footage=None, hotkey_vk_codes: Optional[set] = None,
              hotkey_scan_codes: Optional[set] = None, hotkey_key_strings: Optional[set] = None,
              hotkey_callbacks: Optional[dict] = None, hotkey_release_callbacks: Optional[dict] = None,
              use_raw_input: Optional[bool] = None, record_footage: bool = True,
              footage_capture_rect: Optional[Tuple[int, int, int, int]] = None,
              cursor_origin: Tuple[int, int] = (0, 0),
              cursor_bounds: Optional[Tuple[int, int, int, int]] = None,
              cursor_source_size: Optional[Tuple[int, int]] = None,
              relative_mouse_capture: bool = False,
              relative_mouse_raw: bool = False):
        """
        Start recording
        
        Args:
            rec_mouse: Whether mouse input should be recorded
            rec_keys: Whether keyboard input should be recorded
            game_mode: Whether to use Game Mode (raw input for mouse deltas)
            relative_mode: Whether to record coordinates relative to the target window
            target_window_title: Target window title for relative mode
            target_window_class: Target window class for relative mode
            append_actions: Optional base list used to continue an existing recording
            append_footage: Optional footage frames to keep when appending
            record_footage: Whether to capture low-resolution screen footage
            footage_capture_rect: Optional screen rectangle to capture; None captures the full virtual desktop
            cursor_origin: Screen position mapped to macro coordinate (0, 0)
            cursor_bounds: Optional cursor bounds in macro coordinate space
            cursor_source_size: Optional host-window size used to scale cursor
                samples into the target's coordinate space
        """
        # Cheap early rejection so a duplicate start never allocates footage.
        with self.lock:
            if self.recording:
                logger.warning("Recording already in progress, ignoring start()")
                return

        try:
            self._capture_cursor_origin = (int(cursor_origin[0]), int(cursor_origin[1]))
        except (TypeError, ValueError, IndexError):
            self._capture_cursor_origin = (0, 0)
        try:
            self._capture_cursor_bounds = (
                tuple(int(value) for value in cursor_bounds)
                if cursor_bounds is not None and len(cursor_bounds) == 4
                else None
            )
        except (TypeError, ValueError):
            self._capture_cursor_bounds = None
        try:
            source_size = tuple(int(value) for value in cursor_source_size)
            self._capture_cursor_source_size = (
                source_size if len(source_size) == 2 and min(source_size) > 0 else None
            )
        except (TypeError, ValueError):
            self._capture_cursor_source_size = None

        base_actions = list(append_actions) if append_actions else []
        if base_actions:
            self._append_missing_input_releases_to_actions(
                base_actions,
                self._last_action_timestamp(base_actions),
            )
        base_footage_store = None
        if append_actions:
            append_source = append_footage
            if append_source is None:
                append_source = getattr(self, 'footage_store_path', None) or getattr(self, 'footage_frames', [])
            base_footage_store = copy_footage_source_to_temp(append_source)

        footage_store_path = base_footage_store.path if base_footage_store else None
        footage_frame_count = base_footage_store.frame_count() if base_footage_store else 0
        if not footage_store_path and record_footage:
            base_footage_store = create_temp_footage_store()
            footage_store_path = base_footage_store.path
            footage_frame_count = 0
        if base_footage_store:
            base_footage_store.close()

        initial_cursor = self._get_cursor_position() if rec_mouse else None
        previous_footage_store_path = None

        with self.lock:
            # Prevent double-start race condition
            if self.recording:
                logger.warning("Recording already in progress, ignoring start()")
                # The early guard can lose a race; never leak the footage
                # allocated by this rejected attempt.
                if footage_store_path:
                    delete_footage_store(footage_store_path)
                return
            
            self.actions = base_actions
            self.start_time = time.time()
            self._clock_start_ns = self._now_ns()
            self._stop_timestamp = None
            self.recording = True
            self.paused = False
            self.pause_time = 0
            self._pause_started_ns = 0
            self.total_pause_duration = 0
            self._paused_total_ns = 0
            with self._pause_lock:
                self._pause_intervals = ()
            self._timestamp_offset = base_actions[-1].timestamp if base_actions else 0.0
            self.rec_mouse = rec_mouse
            self.rec_keys = rec_keys
            self.record_footage = bool(record_footage)
            self.relative_mouse_capture = bool(relative_mouse_capture and rec_mouse)
            self.relative_mouse_raw = bool(self.relative_mouse_capture and relative_mouse_raw)
            self.footage_capture_rect = _coerce_capture_rect(footage_capture_rect)
            self.game_mode = False
            self.capture_backend = 'standard'
            self.relative_mode = relative_mode
            self.target_window_title = target_window_title
            self.target_window_class = target_window_class
            with self._footage_lock:
                previous_footage_store_path = self.footage_store_path
                self.footage_frames = []
                self.footage_store_path = footage_store_path
                self._footage_frame_count = footage_frame_count
            self._footage_capture_error = None

        with self._game_mode_state_lock:
            self._game_mode_cursor_locked = False
            self._last_cursor_sample = initial_cursor
            self._game_mode_anchor_position = initial_cursor
            self._game_mode_relative_segment_active = False
            self._pending_raw_packets = []
            self._stationary_raw_packets = 0
            self._stationary_raw_distance = 0
            self._last_visible_mouse_event_timestamp = None
            self._lock_transition_suppress_until = None
        if self.relative_mouse_capture and initial_cursor is not None:
            # Relative deltas have no absolute origin. Save the target-local
            # pointer position so playback can reset a free cursor before
            # applying the recorded path, making repeated plays idempotent.
            self.record_event(
                'move', timestamp=self._current_recording_timestamp(), game_mode_anchor=True,
                x=int(initial_cursor[0]), y=int(initial_cursor[1]),
            )
        
        # Store hotkey VK codes so raw input thread can skip them
        self._hotkey_vk_codes = set(hotkey_vk_codes) if hotkey_vk_codes else set()
        self._hotkey_scan_codes = set(hotkey_scan_codes) if hotkey_scan_codes else set()
        self._hotkey_key_strings = set(hotkey_key_strings) if hotkey_key_strings else set()
        self._hotkey_callbacks = dict(hotkey_callbacks) if hotkey_callbacks else {}
        self._hotkey_release_callbacks = dict(hotkey_release_callbacks) if hotkey_release_callbacks else {}
        
        logger.info(
            f"Starting recording (mouse={rec_mouse}, keys={rec_keys}, relative_mouse_capture={self.relative_mouse_capture}, relative_mouse_raw={self.relative_mouse_raw}, game_mode={game_mode})"
        )
        
        try:
            self._start_capture_backend(initial_cursor=initial_cursor)
            # Hotkeys are matched by the capture backend (kept out of the recording)

            logger.info(f"Recording backend active: {self.capture_backend}")
            if self.record_footage:
                self._start_footage_capture()
        except Exception as e:
            logger.error(f"Failed to start listeners: {e}")
            self.stop()
            raise
        else:
            if previous_footage_store_path and previous_footage_store_path != self.footage_store_path:
                delete_footage_store(previous_footage_store_path)

    def stop(self):
        """Stop recording"""
        # Publish the cutoff before querying the compositor or flushing input.
        with self.lock:
            was_recording = bool(self.recording)
            try:
                stop_timestamp = self._current_recording_timestamp()
            except Exception:
                stop_timestamp = self._last_action_timestamp(self.actions)
            self._stop_timestamp = stop_timestamp
        try:
            stop_cursor = self._get_cursor_position() if self.rec_mouse else None
        except Exception:
            stop_cursor = None

        with self._pause_lock:
            if self._pause_started_ns:
                pause_end_ns = self._now_ns()
                self._pause_intervals += ((self._pause_started_ns, pause_end_ns),)
                self._paused_total_ns += max(0, pause_end_ns - self._pause_started_ns)
                self._pause_started_ns = 0
            self.paused = False
        self._stop_footage_capture()

        # Stop the capture backend first: it flushes the queued mouse events
        # (which are still recorded because ``recording`` is True at this point).
        self._stop_capture_backend()
        with self.lock:
            self.recording = False
        self.game_mode = False
        self.relative_mouse_capture = False
        self.relative_mouse_raw = False
        self.capture_backend = 'standard'
        self._clock_start_ns = 0
        with self._pause_lock:
            self._pause_started_ns = 0
            self._paused_total_ns = 0

        with self._game_mode_state_lock:
            self._game_mode_cursor_locked = False
            self._last_cursor_sample = None
            self._game_mode_anchor_position = None
            self._game_mode_relative_segment_active = False
            self._pending_raw_packets = []
            self._stationary_raw_packets = 0
            self._stationary_raw_distance = 0
            self._last_visible_mouse_event_timestamp = None
            self._lock_transition_suppress_until = None

        self._hotkey_vk_codes = set()
        self._hotkey_scan_codes = set()
        self._hotkey_key_strings = set()
        self._hotkey_callbacks = {}
        self._hotkey_release_callbacks = {}
        
        with self.lock:
            if was_recording:
                self._append_missing_input_releases_to_actions(
                    self.actions,
                    stop_timestamp,
                    cursor_position=stop_cursor,
                )
            # Preserve the original event sequence exactly as it was captured.
            # Timestamps describe timing, but they should not be allowed to
            # reorder near-simultaneous events after the fact.
            action_count = len(self.actions)
        
        logger.info(f"Recording stopped. {action_count} actions recorded.")

    def _start_footage_capture(self):
        """Start background screen capture for editor preview footage."""
        if self._footage_thread and self._footage_thread.is_alive():
            return
        if self._footage_writer_thread and self._footage_writer_thread.is_alive():
            return

        with self._footage_lock:
            if not self.footage_store_path:
                store = create_temp_footage_store()
                self.footage_store_path = store.path
                store.close()

        self._footage_stop_event.clear()

        self._footage_backend = 'screenshot'
        self._footage_capture_queue = queue.Queue(maxsize=2)
        self._footage_writer_thread = threading.Thread(
            target=self._footage_writer_loop,
            daemon=True,
            name="FootageWriterThread",
        )
        self._footage_writer_thread.start()
        self._footage_thread = threading.Thread(
            target=self._footage_capture_loop,
            daemon=True,
            name="FootageCaptureThread",
        )
        self._footage_thread.start()
        logger.info("Footage capture backend active: compositor screenshots (low frame rate)")

    def _stop_footage_capture(self):
        """Stop background screen capture and wait briefly for cleanup."""
        self._footage_stop_event.set()
        if self._footage_thread and self._footage_thread.is_alive():
            self._footage_thread.join(timeout=2.0)
            if self._footage_thread.is_alive():
                logger.warning("Footage capture thread did not stop within timeout")
        self._footage_thread = None
        if self._footage_writer_thread and self._footage_writer_thread.is_alive():
            self._footage_writer_thread.join(timeout=2.0)
            if self._footage_writer_thread.is_alive():
                logger.warning("Footage writer thread did not stop within timeout")
        self._footage_writer_thread = None
        self._footage_capture_queue = None
        self._footage_backend = 'none'

    def _set_footage_thread_priority(self):
        """Keep footage capture from competing with input hooks under load."""
        try:
            # Linux applies nice values per thread
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 5)
        except Exception:
            logger.debug("Failed to lower footage capture thread priority", exc_info=True)

    def _footage_capture_loop(self):
        self._set_footage_thread_priority()

        interval = 1.0 / max(1, FOOTAGE_FPS)
        next_capture_at = time.perf_counter()

        while not self._footage_stop_event.is_set():
            if not self.recording:
                break

            now = time.perf_counter()
            wait_time = next_capture_at - now
            if wait_time > 0:
                if self._footage_stop_event.wait(wait_time):
                    break

            next_capture_at += interval

            if not self.recording or self.paused:
                continue

            timestamp = self._current_recording_timestamp()
            cursor_position = self._get_cursor_position()
            capture_rect = getattr(self, 'footage_capture_rect', None)
            capture_result = capture_footage_frame_fast(
                cursor_position=None,
                return_source_rect=True,
                capture_rect=capture_rect,
            )
            capture_finished_at = time.perf_counter()
            if capture_finished_at >= next_capture_at:
                # Do not catch up with back-to-back captures. Dropping a footage
                # frame is preferable to stealing time from mouse/keyboard hooks.
                next_capture_at = capture_finished_at + interval

            if isinstance(capture_result, tuple):
                image_data, source_rect = capture_result
            else:
                image_data = capture_result
                source_rect = capture_rect or _get_virtual_screen_rect()

            if not image_data:
                if self._footage_capture_error is None:
                    self._footage_capture_error = "screen capture failed"
                    logger.warning("Footage capture unavailable; recording continues without footage")
                continue

            frame = {
                "timestamp": timestamp,
                "image_data": image_data,
                "cursor_position": cursor_position,
                "source_rect": source_rect,
            }
            capture_queue = self._footage_capture_queue
            if capture_queue is None:
                continue
            try:
                capture_queue.put_nowait(frame)
            except queue.Full:
                # Footage is best-effort. Dropping frames protects input capture.
                continue

    def _footage_writer_loop(self):
        self._set_footage_thread_priority()
        path = getattr(self, 'footage_store_path', None)
        if not path:
            return

        store = FootageStore(path, writable=True)
        try:
            while True:
                capture_queue = self._footage_capture_queue
                if capture_queue is None:
                    break
                if self._footage_stop_event.is_set() and capture_queue.empty():
                    break

                try:
                    frame = capture_queue.get(timeout=0.1)
                except queue.Empty:
                    continue

                try:
                    image_data = frame.get("image_data")
                    if not image_data:
                        image_data = encode_footage_snapshot(
                            frame.get("image"),
                            cursor_position=None,
                            capture_rect=frame.get("source_rect"),
                        )
                    if image_data and store.append_frame(
                        frame.get("timestamp"),
                        image_data,
                        source_rect=frame.get("source_rect"),
                        cursor_position=frame.get("cursor_position"),
                        image_format="jpeg",
                    ):
                        with self._footage_lock:
                            self._footage_frame_count += 1
                finally:
                    try:
                        capture_queue.task_done()
                    except Exception:
                        pass
        finally:
            store.close()
    
    def pause(self):
        """Pause recording (listeners stay active but events are ignored)"""
        with self._pause_lock:
            if not self.recording or self.paused:
                return
            self._pause_started_ns = self._now_ns()
            self.paused = True
            self.pause_time = time.time()
        logger.info(f"Recording paused at {self._current_recording_timestamp():.2f}s ({len(self.actions)} actions so far)")
    
    def resume(self):
        """Resume paused recording (adjust timestamps to preserve continuity)"""
        with self._pause_lock:
            if not self.recording or not self.paused:
                return
            pause_duration = time.time() - self.pause_time
            if self._pause_started_ns:
                pause_end_ns = self._now_ns()
                self._pause_intervals += ((self._pause_started_ns, pause_end_ns),)
                self._paused_total_ns += max(0, pause_end_ns - self._pause_started_ns)
                self._pause_started_ns = 0
            self.paused = False
        self.total_pause_duration += pause_duration
        logger.info(f"Recording resumed (paused for {pause_duration:.2f}s, total pause: {self.total_pause_duration:.2f}s)")
    
    def toggle_pause(self):
        """Toggle between paused and recording"""
        if self.paused:
            self.resume()
        else:
            self.pause()

    def _current_recording_timestamp(self) -> float:
        """Return the current macro-relative timestamp for a new event."""
        if self._clock_start_ns:
            with self._pause_lock:
                paused_ns = self._paused_total_ns
                if self.paused and self._pause_started_ns:
                    paused_ns += max(0, self._now_ns() - self._pause_started_ns)
            elapsed_ns = max(0, self._now_ns() - self._clock_start_ns - paused_ns)
            return max(0.0, self._timestamp_offset + (elapsed_ns / 1_000_000_000.0))
        paused_duration = self.total_pause_duration
        if self.paused and self.pause_time:
            paused_duration += max(0.0, time.time() - self.pause_time)
        return max(0.0, self._timestamp_offset + time.time() - self.start_time - paused_duration)

    def _is_game_mode_cursor_locked(self) -> bool:
        """Return True when raw capture is currently operating in relative mode."""
        with self._game_mode_state_lock:
            return bool(self._game_mode_cursor_locked)

    # Same answer under the older name; kept for callers that used either.
    _is_game_mode_probably_locked = _is_game_mode_cursor_locked

    def _ensure_game_mode_anchor(self, timestamp: Optional[float] = None, force: bool = False):
        """Insert one absolute anchor move before the first relative game-mode event."""
        with self._game_mode_state_lock:
            if self._game_mode_relative_segment_active:
                return

            anchor_position = self._game_mode_anchor_position
            if anchor_position is None:
                return

            self._game_mode_relative_segment_active = True

        anchor_timestamp = self._current_recording_timestamp() if timestamp is None else max(0.0, float(timestamp))
        self.record_event(
            'move',
            timestamp=anchor_timestamp,
            force=force,
            game_mode_anchor=True,
            pointer_locked=True,
            x=anchor_position[0],
            y=anchor_position[1],
        )

    def record_event(
        self,
        action_type: str,
        timestamp: Optional[float] = None,
        force: bool = False,
        game_mode_anchor: bool = False,
        **kwargs,
    ):
        """
        Record an event
        
        Args:
            action_type: Action type
            timestamp: Optional precomputed relative timestamp
            force: Allow recording during internal recorder finalization
            game_mode_anchor: Mark an internal move that anchors a relative segment
            **kwargs: Action data
        """
        if (not self.recording or self.paused) and not force:
            return

        dt = self._current_recording_timestamp() if timestamp is None else max(0.0, float(timestamp))

        # Events that arrive after stop() was requested must not extend the
        # macro, even though ``recording`` stays True while the backends are
        # flushed. Already-queued events carry earlier timestamps and pass.
        stop_timestamp = getattr(self, '_stop_timestamp', None)
        if stop_timestamp is not None and not force and dt >= stop_timestamp:
            return

        if (not game_mode_anchor and kwargs.get('input_mode') != 'relative'
                and action_type in ['move', 'click', 'release', 'scroll']):
            if 'x' in kwargs and 'y' in kwargs and kwargs.get('x') is not None and kwargs.get('y') is not None:
                try:
                    kwargs['x'], kwargs['y'] = _clamp_point_to_virtual_screen(kwargs['x'], kwargs['y'])
                except Exception:
                    logger.debug("Failed to clamp visible mouse coordinate", exc_info=True)

        if action_type in _EXACT_INPUT_ACTION_TYPES:
            kwargs['game_mode_hybrid'] = True

        if game_mode_anchor:
            kwargs['game_mode_anchor'] = True
            kwargs.setdefault('game_mode_hybrid', True)

        # Clicks on a locked game pointer are relative to its current position.
        # With a free cursor, preserve absolute coordinates so text fields and
        # ordinary controls are replayed at the recorded location.
        if self.relative_mouse_capture and action_type in ['click', 'release', 'scroll']:
            kwargs['input_mode'] = (
                'relative' if self._is_game_mode_probably_locked() else 'absolute'
            )
            kwargs['game_mode_hybrid'] = True
        elif self.game_mode and action_type in ['click', 'release', 'scroll']:
            if self._is_game_mode_probably_locked():
                self._ensure_game_mode_anchor(timestamp=dt, force=force)
                kwargs['input_mode'] = 'relative'
                kwargs['game_mode_hybrid'] = True

        if self.game_mode and action_type in ['move', 'click', 'release', 'scroll'] and kwargs.get('input_mode') != 'relative':
            absolute_x = kwargs.get('x')
            absolute_y = kwargs.get('y')
            with self._game_mode_state_lock:
                if absolute_x is not None and absolute_y is not None:
                    self._game_mode_anchor_position = (int(absolute_x), int(absolute_y))

                if game_mode_anchor:
                    self._game_mode_relative_segment_active = True
                else:
                    self._game_mode_relative_segment_active = False

        # Thread-safe, timestamp-ordered insert (mouse events are processed a few
        # milliseconds late, so they must slot in before newer moves).
        with self.lock:
            if not force and (not self.recording or (
                self._stop_timestamp is not None and dt >= self._stop_timestamp
            )):
                return
            self._insert_action_ordered(self.actions, Action(action_type, dt, **kwargs))

