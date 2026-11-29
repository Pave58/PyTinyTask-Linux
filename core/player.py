"""
Player class - Plays recorded macros
"""

from typing import List, Optional, Callable, Tuple
from dataclasses import dataclass
import copy
import bisect
import time
import threading
import logging
import math
from linuxio.compat import mouse, keyboard

from core.action import Action, ALL_IMAGE_TYPES, FOREGROUND_IMAGE_TYPES, FLOW_CONTROL_TYPES
try:
    from core.action import ALL_VISION_TYPES
except ImportError:
    ALL_VISION_TYPES = set()
from core.player_sendinput import (
    send_mouse_delta, send_mouse_click, send_mouse_move_absolute,
    send_mouse_scroll, send_key, send_key_vk,
)
from linuxio.input_backend import InputBackend
from linuxio import keycodes as linux_keycodes
from core.player_image import ImagePlayerMixin, IMAGE_MATCHING_AVAILABLE, ImageMatcher
from core.player_coords import CoordResolverMixin
from core.player_variables import VariablesMixin
from core.player_flow import FlowControlMixin

logger = logging.getLogger(__name__)

_MODIFIER_KEYS = {
    'Key.ctrl', 'Key.ctrl_l', 'Key.ctrl_r',
    'Key.shift', 'Key.shift_l', 'Key.shift_r',
    'Key.alt', 'Key.alt_l', 'Key.alt_r',
    'Key.cmd', 'Key.cmd_l', 'Key.cmd_r',
}


@dataclass(frozen=True)
class _PlaybackRunResult:
    reason: str
    loops_completed: int
    error_count: int


class Player(CoordResolverMixin, ImagePlayerMixin, VariablesMixin, FlowControlMixin):
    """
    Play macros through the default Linux input path or a player-local backend.
    
    Features:
        - Loop execution
        - Speed control
        - Progress callbacks
    
    Attributes:
        playing (bool): Whether playback is currently active
        override_hwnd: Ignored by the default Linux backend
    """
    
    def __init__(self, input_backend: Optional[InputBackend] = None):
        # An optional player-local backend allows isolated sessions to own
        # their input channel. The default path below remains unchanged.
        self.input_backend = input_backend
        self.playing: bool = False
        self.paused: bool = False
        self.mouse_controller = mouse.Controller() if input_backend is None else None
        self.keyboard_controller = keyboard.Controller() if input_backend is None else None
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()  # Set = NOT paused; clear = paused
        self.pause_event.set()  # Start unpaused
        self.override_hwnd: Optional[int] = None
        self.lock = threading.Lock()  # Thread safety
        self.error_count: int = 0  # Track errors during playback
        self._worker: Optional[threading.Thread] = None
        self.last_run_result: Optional[_PlaybackRunResult] = None
        self._current_action_index: int = 0  # Current action index for real progress tracking
        self._total_actions: int = 0  # Total actions in current playback
        self._current_loop: int = 0  # Current loop number (1-based during playback)
        self._total_loops: int = 0  # Total loops configured
        self._playback_game_mode: bool = False
        self.allow_focus_fallback: bool = False
        self._pressed_keys = set()
        self._pressed_mouse_buttons = set()
        
        # Image anchor offset state
        self._anchor_offset = (0, 0)  # Current active anchor offset (dx, dy)
        self._anchor_scope = 'until_next'  # 'until_next', 'count', or 'all'
        self._anchor_remaining = -1  # -1 = unlimited, 0 = expired, >0 = count remaining
        self._anchor_range_start_index: Optional[int] = None
        self._anchor_range_end_index: Optional[int] = None
        self._anchor_range_excluded_indices = set()
        self._vision_execution_range_start_index: Optional[int] = None
        self._vision_execution_range_end_index: Optional[int] = None
        self._vision_execution_excluded_indices = set()
        self._vision_skip_range_start_index: Optional[int] = None
        self._vision_skip_range_end_index: Optional[int] = None
        self._vision_skip_excluded_indices = set()
        self._vision_repeat_counts = {}
        self._action_timestamp_index = None
        
        # Variables (Feature 11)
        self._init_variables()
        
        # Image matcher for image_click actions
        self._image_matcher: Optional['ImageMatcher'] = self._build_image_matcher(input_backend)

    @staticmethod
    def _build_image_matcher(input_backend: Optional[InputBackend]) -> Optional['ImageMatcher']:
        """Create the vision engine bound to the backend that owns screen capture."""
        if not IMAGE_MATCHING_AVAILABLE or ImageMatcher is None:
            return None
        try:
            if input_backend is None:
                return ImageMatcher()
            capture_provider = getattr(input_backend, 'capture_screen', None)
            if not callable(capture_provider):
                logger.warning(
                    "Player-local input backend has no screen capture provider; "
                    "image actions are disabled for this player"
                )
                capture_provider = lambda _region=None: None
            return ImageMatcher(capture_provider=capture_provider)
        except Exception as exc:
            logger.warning("Failed to initialize ImageMatcher: %s", exc)
            return None

    def has_active_worker(self) -> bool:
        """Return True while the owned playback worker is still alive."""
        with self.lock:
            return self._worker is not None and self._worker.is_alive()

    def set_input_backend(self, input_backend: Optional[InputBackend]) -> None:
        """Select this player's input and capture target while playback is idle."""
        with self.lock:
            if self.playing or (self._worker is not None and self._worker.is_alive()):
                raise RuntimeError("Cannot change input backend while playback is active")
            self.input_backend = input_backend
            self.mouse_controller = mouse.Controller() if input_backend is None else None
            self.keyboard_controller = keyboard.Controller() if input_backend is None else None

        self._image_matcher = self._build_image_matcher(input_backend)

    def wait(self, timeout: Optional[float] = None) -> bool:
        """Wait for the current playback worker to finish."""
        with self.lock:
            worker = self._worker

        if worker is None:
            return True

        if worker is threading.current_thread():
            logger.debug("Ignoring wait() call from playback worker thread")
            return False

        worker.join(timeout)
        return not worker.is_alive()

    def _snapshot_actions(self, actions: List[Action]) -> List[Action]:
        """Create an isolated runtime snapshot while preserving event sequence."""
        snapshot = []
        for action in list(actions):
            clone_method = getattr(action, 'clone', None)
            if callable(clone_method):
                try:
                    snapshot.append(clone_method())
                    continue
                except Exception:
                    pass
            snapshot.append(Action.from_dict(copy.deepcopy(action.to_dict())))
        return snapshot

    @staticmethod
    def _should_use_vk_key_path(data: dict) -> bool:
        """Return True for keys that are more reliable through VK injection."""
        key_str = str(data.get('key', '') or '')
        vk = int(data.get('vk', 0) or 0)
        scan_code = int(data.get('scan_code', 0) or 0)
        return (
            vk == linux_keycodes.VK_PRINT_SCREEN
            or key_str == 'Key.print_screen'
            or (vk == 0xFF and (scan_code & 0xFF) == 0x37)
        )

    @staticmethod
    def _resolve_action_vk(data: dict) -> int:
        """Resolve the effective VK used for playback of special keys."""
        if Player._should_use_vk_key_path(data):
            return linux_keycodes.VK_PRINT_SCREEN
        return int(data.get('vk', 0) or 0)

    def _wait_for_runtime(self, duration: float = 0.0) -> Tuple[bool, float]:
        """Wait for playback timing while remaining interruptible by pause/stop."""
        paused_duration = 0.0
        deadline = time.monotonic() + max(0.0, duration)

        while True:
            if self.stop_event.is_set():
                return False, paused_duration

            if not self.pause_event.is_set():
                pause_started_at = time.monotonic()
                while not self.pause_event.is_set():
                    if self.stop_event.is_set():
                        return False, paused_duration
                    time.sleep(0.05)

                paused_for = time.monotonic() - pause_started_at
                paused_duration += paused_for
                deadline += paused_for

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True, paused_duration

            time.sleep(min(remaining, 0.05))

    def _finish_playback(
        self,
        reason: str,
        loops_completed: int,
        on_finish: Optional[Callable]
    ):
        """Finalize a playback session exactly once from the worker thread."""
        result = _PlaybackRunResult(
            reason=reason,
            loops_completed=loops_completed,
            error_count=self.error_count,
        )

        self._release_all_inputs()

        with self.lock:
            self._worker = None
            self.playing = False
            self.paused = False
            self.override_hwnd = None
            self.pause_event.set()
            self.last_run_result = result
            self._playback_game_mode = False
            self.allow_focus_fallback = False
            self._current_action_index = 0
            self._total_actions = 0
            self._current_loop = 0
            self._total_loops = 0

        if on_finish:
            try:
                on_finish()
            except Exception as e:
                logger.error(f"Error in on_finish callback: {e}")

    def _track_input_press(self, action: Action):
        data = action.data if isinstance(action.data, dict) else {}
        if action.type == 'press':
            key_str = str(data.get('key', '') or '')
            if key_str:
                self._pressed_keys.add(key_str)
        elif action.type == 'click':
            button_name = str(data.get('button', 'left') or 'left').lower()
            self._pressed_mouse_buttons.add(button_name)

    def _track_input_release(self, action: Action):
        data = action.data if isinstance(action.data, dict) else {}
        if action.type == 'key_release':
            key_str = str(data.get('key', '') or '')
            if key_str:
                self._pressed_keys.discard(key_str)
        elif action.type == 'release':
            button_name = str(data.get('button', 'left') or 'left').lower()
            self._pressed_mouse_buttons.discard(button_name)

    def _logical_to_physical_button(self, button_name: str) -> str:
        try:
            from utils.platform_utils import logical_to_physical_mouse_button

            return logical_to_physical_mouse_button(button_name)
        except Exception:
            return str(button_name or 'left').lower()

    def _resolve_action_reference_index(self, actions, reference) -> Optional[int]:
        if not actions:
            return None

        ref_timestamp = reference.get('timestamp') if isinstance(reference, dict) else None
        if ref_timestamp not in (None, ''):
            try:
                timestamp = float(ref_timestamp)
            except (TypeError, ValueError):
                timestamp = None
            if timestamp is not None and math.isfinite(timestamp):
                cache = getattr(self, '_action_timestamp_index', None)
                if cache is None or cache[:2] != (id(actions), len(actions)):
                    entries = []
                    for idx, action in enumerate(actions):
                        try:
                            action_time = float(getattr(action, 'timestamp', 0.0) or 0.0)
                        except (TypeError, ValueError):
                            action_time = 0.0
                        if not math.isfinite(action_time):
                            action_time = 0.0
                        entries.append((action_time, idx))
                    entries.sort(key=lambda item: (item[0], item[1]))
                    cache = (id(actions), len(actions), entries, [item[0] for item in entries])
                    self._action_timestamp_index = cache

                entries = cache[2]
                times = cache[3]
                position = bisect.bisect_left(times, timestamp)
                candidates = []
                for candidate_position in (position - 1, position):
                    if 0 <= candidate_position < len(entries):
                        candidates.append(entries[candidate_position])

                if candidates:
                    # Preserve the old lowest-index tie break when several
                    # actions share the nearest timestamp, including a query
                    # that falls just beside a duplicate timestamp group.
                    anchor_time = min(
                        candidates,
                        key=lambda item: abs(item[0] - timestamp),
                    )[0]
                    left = bisect.bisect_left(times, anchor_time)
                    right = bisect.bisect_right(times, anchor_time)
                    candidates.extend(entries[left:right])
                    closest_time, closest_idx = min(
                        candidates,
                        key=lambda item: (abs(item[0] - timestamp), item[1]),
                    )
                    if abs(closest_time - timestamp) <= 0.001:
                        return closest_idx

        try:
            ref_index = int(reference.get('index', -1))
        except (TypeError, ValueError, AttributeError):
            ref_index = -1
        if 0 <= ref_index < len(actions):
            return ref_index
        return None

    def _resolve_vision_payload_range(self, actions, payload):
        start_reference = {
            'index': payload.get('range_start_index', payload.get('index', -1)),
            'timestamp': payload.get('range_start_timestamp', payload.get('timestamp')),
        }
        end_reference = {
            'index': payload.get('range_end_index', payload.get('index', -1)),
            'timestamp': payload.get('range_end_timestamp', payload.get('timestamp')),
        }
        start_index = self._resolve_action_reference_index(actions, start_reference)
        end_index = self._resolve_action_reference_index(actions, end_reference)
        if start_index is None or end_index is None:
            return None

        range_start = min(start_index, end_index)
        range_end = max(start_index, end_index)
        excluded_indices = set()
        excluded_refs = payload.get('range_excluded', []) if isinstance(payload, dict) else []
        if isinstance(excluded_refs, (list, tuple)):
            for ref in excluded_refs:
                if isinstance(ref, dict):
                    excluded_index = self._resolve_action_reference_index(actions, ref)
                else:
                    excluded_index = None
                    try:
                        raw_index = int(ref)
                    except (TypeError, ValueError):
                        raw_index = -1
                    if 0 <= raw_index < len(actions):
                        excluded_index = raw_index
                if excluded_index is not None and range_start <= excluded_index <= range_end:
                    excluded_indices.add(excluded_index)

        return range_start, range_end, excluded_indices

    def _activate_vision_execution_range(self, actions, payload):
        range_info = self._resolve_vision_payload_range(actions, payload)
        if not range_info:
            self._vision_execution_range_start_index = None
            self._vision_execution_range_end_index = None
            self._vision_execution_excluded_indices = set()
            return False

        range_start, range_end, excluded_indices = range_info
        self._vision_execution_range_start_index = range_start
        self._vision_execution_range_end_index = range_end
        self._vision_execution_excluded_indices = excluded_indices
        return True

    def _activate_vision_skip_range(self, actions, payload):
        range_info = self._resolve_vision_payload_range(actions, payload)
        if not range_info:
            self._vision_skip_range_start_index = None
            self._vision_skip_range_end_index = None
            self._vision_skip_excluded_indices = set()
            return False

        range_start, range_end, excluded_indices = range_info
        self._vision_skip_range_start_index = range_start
        self._vision_skip_range_end_index = range_end
        self._vision_skip_excluded_indices = excluded_indices
        return True

    def _vision_selection_skip_current_index(self, index: int) -> bool:
        exec_start = self._vision_execution_range_start_index
        exec_end = self._vision_execution_range_end_index
        if exec_start is not None and exec_end is not None:
            if index > exec_end:
                self._vision_execution_range_start_index = None
                self._vision_execution_range_end_index = None
                self._vision_execution_excluded_indices = set()
            elif index >= exec_start and index in self._vision_execution_excluded_indices:
                return True

        skip_start = self._vision_skip_range_start_index
        skip_end = self._vision_skip_range_end_index
        if skip_start is not None and skip_end is not None:
            if index > skip_end or index < skip_start:
                self._vision_skip_range_start_index = None
                self._vision_skip_range_end_index = None
                self._vision_skip_excluded_indices = set()
            elif index not in self._vision_skip_excluded_indices:
                return True

        return False

    def _resolve_vision_jump_index(self, actions, jump_result, current_index: Optional[int] = None) -> Optional[int]:
        jump_type = jump_result.get('type')
        resolved_index = self._resolve_action_reference_index(actions, jump_result)
        if resolved_index is None:
            return None
        if jump_type == 'after_action':
            range_info = self._resolve_vision_payload_range(actions, jump_result)
            if range_info:
                _range_start, range_end, excluded_indices = range_info
                if excluded_indices and current_index is not None:
                    for excluded_index in sorted(excluded_indices):
                        if excluded_index > current_index and excluded_index <= range_end:
                            return excluded_index
            return min(len(actions), resolved_index + 1)
        return resolved_index

    def _resolve_vision_anchor_range(self, actions, payload) -> bool:
        start_reference = {
            'index': payload.get('start_index', -1),
            'timestamp': payload.get('start_timestamp'),
        }
        end_reference = {
            'index': payload.get('end_index', -1),
            'timestamp': payload.get('end_timestamp'),
        }
        start_index = self._resolve_action_reference_index(actions, start_reference)
        end_index = self._resolve_action_reference_index(actions, end_reference)
        if start_index is None or end_index is None:
            self._anchor_range_start_index = None
            self._anchor_range_end_index = None
            self._anchor_range_excluded_indices = set()
            return False
        range_start = min(start_index, end_index)
        range_end = max(start_index, end_index)
        excluded_indices = set()
        excluded_refs = payload.get('excluded', []) if isinstance(payload, dict) else []
        if isinstance(excluded_refs, (list, tuple)):
            for ref in excluded_refs:
                excluded_index = self._resolve_action_reference_index(actions, ref) if isinstance(ref, dict) else None
                if excluded_index is not None and range_start <= excluded_index <= range_end:
                    excluded_indices.add(excluded_index)
        self._anchor_range_start_index = range_start
        self._anchor_range_end_index = range_end
        self._anchor_range_excluded_indices = excluded_indices
        return True

    def _consume_vision_repeat(self, action, current_index: int, target_index: int, jump_result) -> bool:
        if target_index > current_index:
            return True
        try:
            limit = max(1, int(action.data.get('repeat_limit', 1) or 1))
        except (TypeError, ValueError):
            limit = 1
        repeat_key = jump_result.get('repeat_key', 'default') if isinstance(jump_result, dict) else 'default'
        counter_key = (current_index, repeat_key)
        used = int(self._vision_repeat_counts.get(counter_key, 0) or 0)
        if used >= limit:
            logger.info(
                "vision action at index %s reached repeat limit %s for %s",
                current_index,
                limit,
                repeat_key,
            )
            return False
        self._vision_repeat_counts[counter_key] = used + 1
        return True

    def find_target_window(self, title: str, class_name: str):
        """Host-window targeting is unavailable; local backends own their target session."""
        return None

    def _release_all_inputs(self):
        if self.input_backend is not None:
            try:
                self.input_backend.release_all()
            except Exception as e:
                logger.debug(f"Failed to release isolated backend inputs: {e}")
            self._pressed_keys.clear()
            self._pressed_mouse_buttons.clear()
            return

        try:
            from linuxio import system as _system
            _system.release_all_if_active()
        except Exception:
            pass
        pressed_keys = list(self._pressed_keys)
        pressed_buttons = list(self._pressed_mouse_buttons)
        self._pressed_keys.clear()
        self._pressed_mouse_buttons.clear()

        for button_name in pressed_buttons:
            try:
                send_mouse_click(button_name, pressed=False)
            except Exception as e:
                logger.debug(f"Failed emergency mouse release for {button_name}: {e}")

            try:
                physical_button = self._logical_to_physical_button(button_name)
                btn = getattr(mouse.Button, physical_button, None)
                if btn is not None:
                    self.mouse_controller.release(btn)
            except Exception as e:
                logger.debug(f"Failed standard mouse release for {button_name}: {e}")

        for key_str in pressed_keys:
            try:
                key_obj = self._parse_key(key_str)
                if key_obj:
                    self.keyboard_controller.release(key_obj)
            except Exception:
                pass

        for modifier_key in _MODIFIER_KEYS:
            try:
                key_obj = self._parse_key(modifier_key)
                if key_obj:
                    self.keyboard_controller.release(key_obj)
            except Exception:
                pass

    def play(
        self,
        actions: List[Action],
        loops: int = 1,
        speed: float = 1.0,
        background_mode: bool = False,
        override_hwnd: Optional[int] = None,
        game_mode: bool = False,
        allow_focus_fallback: bool = False,
        on_finish: Optional[Callable] = None,
        on_loop: Optional[Callable] = None,
        loop_delay: float = 0.0,
    ):
        """
        Start macro playback
        
        Args:
            actions: List of actions to execute
            loops: Number of loops (0 = infinite)
            speed: Speed multiplier
            background_mode: Whether background mode should be used
            override_hwnd: Specific target window handle
            game_mode: Whether game/hardware-style injection should be used during playback
            allow_focus_fallback: Allow a fallback that activates the target window
            on_finish: Callback invoked when playback finishes
            on_loop: Callback invoked for each loop (receives current, total)
            
        Raises:
            ValueError: If parameters are invalid
            RuntimeError: If playback is already running
        """
        # Validate parameters
        if not actions:
            raise ValueError("Actions list cannot be empty")
        
        if not all(isinstance(a, Action) for a in actions):
            raise TypeError("All items in actions list must be Action instances")
        
        if loops < 0:
            raise ValueError(f"Loops must be >= 0, got {loops}")
        
        if speed <= 0 or not math.isfinite(speed):
            raise ValueError(f"Speed must be positive finite number, got {speed}")
        try:
            loop_delay = float(loop_delay)
        except (TypeError, ValueError):
            raise ValueError("Loop delay must be a non-negative finite number")
        if loop_delay < 0 or not math.isfinite(loop_delay):
            raise ValueError("Loop delay must be a non-negative finite number")

        if background_mode:
            if self.input_backend is None:
                logger.info("Background mode is not available on Linux; using foreground playback")
                background_mode = False
                allow_focus_fallback = False
            else:
                # An isolated backend already owns a dedicated input and
                # capture target; never activate a host desktop window as a
                # fallback for this run.
                allow_focus_fallback = False

        # Fail early only when using the default global /dev/uinput backend.
        # A player-local backend must not instantiate or probe that device.
        if self.input_backend is None:
            from linuxio import system as _system
            _system.get_injector()

        actions_snapshot = self._snapshot_actions(actions)
        initial_variables = copy.deepcopy(getattr(self, '_variables', {}))
        
        # Check if already playing
        logger.info(
            f"Starting playback: {len(actions_snapshot)} actions, {loops} loops, speed={speed}x, bg_mode={background_mode}, game_mode={game_mode}, focus_fallback={allow_focus_fallback}"
        )

        with self.lock:
            if self.playing or (self._worker is not None and self._worker.is_alive()):
                raise RuntimeError("Player is already running. Call stop() and wait for completion first.")
            
            self.playing = True
            self.paused = False
            self.stop_event.clear()
            self.pause_event.set()  # Start unpaused
            self.override_hwnd = override_hwnd
            self.error_count = 0
            self.last_run_result = None
            self._playback_game_mode = bool(game_mode)
            self.allow_focus_fallback = bool(allow_focus_fallback)

            worker = threading.Thread(
                target=self._play_thread,
                args=(actions_snapshot, loops, speed, background_mode, initial_variables, on_finish, on_loop, loop_delay),
                daemon=True
            )
            self._worker = worker

            try:
                worker.start()
            except Exception:
                self._worker = None
                self.playing = False
                self.paused = False
                self.override_hwnd = None
                self._playback_game_mode = False
                self.allow_focus_fallback = False
                self.stop_event.set()
                self.pause_event.set()
                raise

    def stop(self):
        """Stop playback"""
        with self.lock:
            worker_active = self._worker is not None and self._worker.is_alive()
            stop_already_requested = self.stop_event.is_set()

            if not worker_active:
                self.playing = False
                self.paused = False
                self.override_hwnd = None
            else:
                self.paused = False

            self.pause_event.set()  # Unblock pause wait if paused
            self.stop_event.set()

        if worker_active and not stop_already_requested:
            logger.info("Playback stop requested by user")
    
    def pause(self):
        """Pause playback (can be resumed with resume())"""
        with self.lock:
            if not self.playing or self.paused or self.stop_event.is_set():
                return False

            self.paused = True
            self.pause_event.clear()  # Block the playback thread

        logger.info("Playback paused by user")
        return True
    
    def resume(self):
        """Resume paused playback"""
        with self.lock:
            if not self.playing or not self.paused or self.stop_event.is_set():
                return False

            self.paused = False
            self.pause_event.set()  # Unblock the playback thread

        logger.info("Playback resumed by user")
        return True
    
    def toggle_pause(self):
        """Toggle between paused and running playback"""
        with self.lock:
            if not self.playing or self.stop_event.is_set():
                return False

            should_resume = self.paused

        if should_resume:
            return self.resume()

        return self.pause()

    def _play_thread(
        self,
        actions: List[Action],
        loops: int,
        speed: float,
        background_mode: bool,
        initial_variables: Optional[dict],
        on_finish: Optional[Callable],
        on_loop: Optional[Callable],
        loop_delay: float = 0.0,
    ):
        """Macro playback worker thread (uses a while loop with index-based jump/skip support)"""
        current_loop = 0
        finish_reason = 'stopped'
        
        try:
            # Reset variables at the start of playback (persist across loops)
            self._reset_variables()
            if initial_variables:
                self._variables.update(copy.deepcopy(initial_variables))
                logger.debug(f"Seeded playback with {len(initial_variables)} initial variable(s)")
            
            # Build label index once (labels don't change during playback)
            label_index = self._build_label_index(actions)
            self._action_timestamp_index = None
            
            # Track progress state for real progress bar
            self._total_actions = len(actions)
            self._total_loops = loops
            self._current_loop = 0
            self._current_action_index = 0
            
            while not self.stop_event.is_set():
                if loops > 0 and current_loop >= loops:
                    finish_reason = 'completed'
                    break

                if current_loop > 0 and loop_delay > 0:
                    can_continue, _paused_duration = self._wait_for_runtime(loop_delay)
                    if not can_continue:
                        finish_reason = 'stopped'
                        break
                
                # Loop callback
                if on_loop:
                    try:
                        on_loop(current_loop + 1, loops)
                    except Exception as e:
                        logger.error(f"Error in on_loop callback: {e}")
                
                start_play_time = time.monotonic()
                
                # Reset anchor offset at the start of each loop
                self._anchor_offset = (0, 0)
                self._anchor_scope = 'until_next'
                self._anchor_remaining = -1
                self._anchor_range_start_index = None
                self._anchor_range_end_index = None
                self._anchor_range_excluded_indices = set()
                self._vision_execution_range_start_index = None
                self._vision_execution_range_end_index = None
                self._vision_execution_excluded_indices = set()
                self._vision_skip_range_start_index = None
                self._vision_skip_range_end_index = None
                self._vision_skip_excluded_indices = set()
                self._vision_repeat_counts = {}
                self._last_vision_if_match = None
                
                # Use while loop with index to support jump and skip logic
                i = 0
                self._current_action_index = 0
                jump_count = 0  # Infinite loop protection
                skip_timing = False  # Skip timing after a jump
                
                while i < len(actions):
                    action = actions[i]
                    self._current_action_index = i
                    if self._vision_selection_skip_current_index(i):
                        i += 1
                        self._current_action_index = i
                        continue
                    
                    if self.stop_event.is_set():
                        logger.info("Playback stopped by stop event")
                        break

                    can_continue, paused_duration = self._wait_for_runtime()
                    start_play_time += paused_duration
                    if not can_continue:
                        break
                    
                    # ═══════════════════════════════════════════════════════════
                    # FLOW CONTROL: label, jump, if_condition (Feature 6)
                    # These are handled before timing to allow instant jumps
                    # ═══════════════════════════════════════════════════════════
                    if action.type == 'label':
                        self._execute_label(action)
                        i += 1
                        skip_timing = False
                        continue
                    
                    elif action.type == 'jump':
                        jump_target = self._execute_jump(action, label_index)
                        if jump_target is not None:
                            i = jump_target
                            jump_count += 1
                            skip_timing = True
                            # Reset timing reference so subsequent actions
                            # execute relative to current time
                            start_play_time = time.monotonic()
                            if jump_count > 10000:
                                logger.warning("Infinite loop protection: exceeded 10000 jumps in one loop iteration")
                                break
                            continue
                        i += 1
                        continue
                    
                    elif action.type == 'if_condition':
                        jump_target = self._execute_if_condition(action, label_index)
                        if jump_target is not None:
                            i = jump_target
                            jump_count += 1
                            skip_timing = True
                            # Reset timing reference
                            start_play_time = time.monotonic()
                            if jump_count > 10000:
                                logger.warning("Infinite loop protection: exceeded 10000 jumps in one loop iteration")
                                break
                            continue
                        i += 1
                        continue
                    
                    # ═══════════════════════════════════════════════════════════
                    # TIMING: Wait for the right moment to execute action
                    # ═══════════════════════════════════════════════════════════
                    if not skip_timing:
                        target_time = action.timestamp / speed
                        elapsed = time.monotonic() - start_play_time
                        wait = target_time - elapsed
                        
                        if wait > 0:
                            can_continue, paused_duration = self._wait_for_runtime(wait)
                            start_play_time += paused_duration
                            if not can_continue:
                                break
                    else:
                        # After a jump, reset timing so next sequential actions
                        # are timed correctly relative to current position
                        skip_timing = False

                    if self.stop_event.is_set():
                        break
                    
                    # ═══════════════════════════════════════════════════════════
                    # EXECUTION: Run the action
                    # ═══════════════════════════════════════════════════════════
                    try:
                        self._track_input_press(action)
                        if action.type in ALL_VISION_TYPES:
                            vision_result = self._execute_vision_action(action)
                            if vision_result and isinstance(vision_result, str) and vision_result in label_index:
                                i = label_index[vision_result]
                                jump_count += 1
                                skip_timing = True
                                start_play_time = time.monotonic()
                                if jump_count > 10000:
                                    logger.warning("Infinite loop protection: exceeded 10000 jumps in one loop iteration")
                                    break
                                continue
                            elif isinstance(vision_result, dict) and vision_result.get('type') == 'relative_jump':
                                offset = int(vision_result.get('offset', 0) or 0)
                                if offset != 0:
                                    target_index = max(0, min(len(actions) - 1, i + offset))
                                    if not self._consume_vision_repeat(action, i, target_index, vision_result):
                                        i += 1
                                        self._current_action_index = i
                                        continue
                                    i = target_index
                                    jump_count += 1
                                    skip_timing = True
                                    start_play_time = time.monotonic() - (actions[target_index].timestamp / speed)
                                    if jump_count > 10000:
                                        logger.warning("Infinite loop protection: exceeded 10000 jumps in one loop iteration")
                                        break
                                    continue
                            elif isinstance(vision_result, dict) and vision_result.get('type') == 'anchor_range':
                                self._resolve_vision_anchor_range(actions, vision_result)
                            elif isinstance(vision_result, dict) and vision_result.get('type') == 'if_block':
                                branch = vision_result.get('branch', 'then')
                                selected_range = vision_result.get(branch, {})
                                skipped_range = vision_result.get('else' if branch == 'then' else 'then', {})
                                selected_info = self._resolve_vision_payload_range(actions, selected_range)
                                skipped_info = self._resolve_vision_payload_range(actions, skipped_range)
                                if skipped_info:
                                    start, end, excluded = skipped_info
                                    self._vision_skip_range_start_index = start
                                    self._vision_skip_range_end_index = end
                                    self._vision_skip_excluded_indices = excluded
                                if selected_info:
                                    start, end, excluded = selected_info
                                    self._vision_execution_range_start_index = start
                                    self._vision_execution_range_end_index = end
                                    self._vision_execution_excluded_indices = excluded
                            elif isinstance(vision_result, dict) and vision_result.get('type') in {'absolute_jump', 'after_action'}:
                                target_index = self._resolve_vision_jump_index(actions, vision_result, current_index=i)
                                if target_index is not None:
                                    if not self._consume_vision_repeat(action, i, target_index, vision_result):
                                        i += 1
                                        self._current_action_index = i
                                        continue
                                    if vision_result.get('type') == 'after_action':
                                        self._activate_vision_skip_range(actions, vision_result)
                                    else:
                                        self._activate_vision_execution_range(actions, vision_result)
                                    i = target_index
                                    jump_count += 1
                                    skip_timing = True
                                    if target_index < len(actions):
                                        start_play_time = time.monotonic() - (actions[target_index].timestamp / speed)
                                    else:
                                        start_play_time = time.monotonic()
                                    if jump_count > 10000:
                                        logger.warning("Infinite loop protection: exceeded 10000 jumps in one loop iteration")
                                        break
                                    continue
                            elif isinstance(vision_result, int) and vision_result > 0:
                                logger.info(
                                    "vision action at index %s: skipping next %s action(s)",
                                    i,
                                    vision_result,
                                )
                                i += vision_result
                        elif action.type == 'image_anchor':
                            img_result = self._execute_image_anchor(action)
                            if img_result and isinstance(img_result, str) and img_result in label_index:
                                i = label_index[img_result]
                                jump_count += 1
                                skip_timing = True
                                start_play_time = time.monotonic()
                                if jump_count > 10000:
                                    logger.warning("Infinite loop protection: exceeded 10000 jumps in one loop iteration")
                                    break
                                continue
                        elif action.type in FOREGROUND_IMAGE_TYPES:
                            # Foreground image actions (need screen capture)
                            # Feature 7: all return Optional[str] — None=continue, str=jump label
                            img_result = None
                            if action.type == 'image_click':
                                img_result = self._execute_image_click(action)
                            elif action.type == 'image_wait':
                                img_result = self._execute_image_wait(action)
                            elif action.type == 'image_key':
                                img_result = self._execute_image_key(action)
                            
                            # Handle jump return from image methods (Feature 7)
                            if img_result and isinstance(img_result, str) and img_result in label_index:
                                i = label_index[img_result]
                                jump_count += 1
                                skip_timing = True
                                start_play_time = time.monotonic()
                                if jump_count > 10000:
                                    logger.warning("Infinite loop protection: exceeded 10000 jumps in one loop iteration")
                                    break
                                continue
                        elif action.type == 'set_variable':
                            self._execute_set_variable(action)
                        elif action.type == 'increment_variable':
                            self._execute_increment_variable(action)
                        else:
                            self._execute_standard(action)
                        self._track_input_release(action)
                    except Exception as e:
                        logger.error(f"Error executing action {i} ({action.type}): {e}")
                        self.error_count += 1
                        # Continue execution even if one action fails
                    
                    i += 1
                    self._current_action_index = i

                if self.stop_event.is_set():
                    finish_reason = 'stopped'
                    break
                
                current_loop += 1
                self._current_loop = current_loop

                if loops > 0 and current_loop >= loops:
                    finish_reason = 'completed'
                    break
                
            
            logger.info(f"Playback {finish_reason}: {current_loop} loops completed, {self.error_count} errors")
            
        except Exception as e:
            finish_reason = 'failed'
            logger.critical(f"Fatal error in playback thread: {e}", exc_info=True)
        finally:
            self._finish_playback(finish_reason, current_loop, on_finish)

    def _execute_standard(self, action: Action):
        """
        Execute an action in standard mode (foreground)
        
        When the action has game_mode_hybrid=True, uses SendInput for hardware-level
        injection so games (Roblox, etc.) that read DirectInput/RawInput see it as
        real input. Otherwise uses pynput (standard path).
        
        Args:
            action: Action to execute
        """
        data = action.data
        is_game_mode = bool(self._playback_game_mode or data.get('game_mode_hybrid'))
        
        # Get anchor offset (temporary, never modifies original data)
        x_offset, y_offset = self._get_anchor_offset()
        
        # Resolve coordinates (handles window-relative -> absolute conversion)
        resolved_x, resolved_y = self._resolve_coordinates(action)
        
        try:
            if self.input_backend is not None:
                self._execute_with_input_backend(
                    action,
                    resolved_x=resolved_x,
                    resolved_y=resolved_y,
                    x_offset=x_offset,
                    y_offset=y_offset,
                    is_game_mode=is_game_mode,
                )
                return

            if action.type == 'move':
                if is_game_mode and data.get('game_mode_anchor'):
                    if data.get('pointer_locked'):
                        # A cursor captured by the app has no replayable
                        # absolute position. Applying this anchor can release
                        # the constraint or jump the camera.
                        self._decrement_anchor_scope()
                        return
                    # Free-cursor anchors restore the recorded start position
                    # in both playback modes, including hybrid Game Mode.
                    x = resolved_x + x_offset
                    y = resolved_y + y_offset
                    self.mouse_controller.position = (x, y)
                    self._decrement_anchor_scope()
                    return

                x = resolved_x + x_offset
                y = resolved_y + y_offset
                if is_game_mode:
                    send_mouse_move_absolute(x, y)
                else:
                    self.mouse_controller.position = (x, y)
                self._decrement_anchor_scope()
            
            elif action.type == 'click':
                btn_name = data.get('button', 'left')
                if is_game_mode:
                    # SendInput path: hardware-level click
                    if data.get('input_mode') != 'relative':
                        x = resolved_x + x_offset
                        y = resolved_y + y_offset
                        send_mouse_move_absolute(x, y)
                    send_mouse_click(btn_name, pressed=True)
                else:
                    physical_button = self._logical_to_physical_button(btn_name)
                    btn = getattr(mouse.Button, physical_button, mouse.Button.left)
                    if data.get('input_mode') != 'relative':
                        x = resolved_x + x_offset
                        y = resolved_y + y_offset
                        self.mouse_controller.position = (x, y)
                    self.mouse_controller.press(btn)
                self._decrement_anchor_scope()

            elif action.type == 'release':
                btn_name = data.get('button', 'left')
                if is_game_mode:
                    if data.get('input_mode') != 'relative':
                        x = resolved_x + x_offset
                        y = resolved_y + y_offset
                        send_mouse_move_absolute(x, y)
                    send_mouse_click(btn_name, pressed=False)
                else:
                    physical_button = self._logical_to_physical_button(btn_name)
                    btn = getattr(mouse.Button, physical_button, mouse.Button.left)
                    if data.get('input_mode') != 'relative':
                        x = resolved_x + x_offset
                        y = resolved_y + y_offset
                        self.mouse_controller.position = (x, y)
                    self.mouse_controller.release(btn)
                self._decrement_anchor_scope()
            
            elif action.type == 'press':
                if is_game_mode:
                    vk = self._resolve_action_vk(data)
                    sc = data.get('scan_code', 0)
                    if self._should_use_vk_key_path(data):
                        send_key_vk(vk or linux_keycodes.VK_PRINT_SCREEN, is_down=True)
                    elif vk or sc:
                        send_key(vk=vk, scan_code=sc, is_down=True)
                    else:
                        key = self._parse_key(data.get('key', ''))
                        if key:
                            self.keyboard_controller.press(key)
                else:
                    key = self._parse_key(data.get('key', ''))
                    if key:
                        self.keyboard_controller.press(key)
                    else:
                        logger.warning(f"Invalid key for press: {data.get('key')}")
            
            elif action.type == 'key_release':
                if is_game_mode:
                    vk = self._resolve_action_vk(data)
                    sc = data.get('scan_code', 0)
                    if self._should_use_vk_key_path(data):
                        send_key_vk(vk or linux_keycodes.VK_PRINT_SCREEN, is_down=False)
                    elif vk or sc:
                        send_key(vk=vk, scan_code=sc, is_down=False)
                    else:
                        key = self._parse_key(data.get('key', ''))
                        if key:
                            self.keyboard_controller.release(key)
                else:
                    key = self._parse_key(data.get('key', ''))
                    if key:
                        self.keyboard_controller.release(key)
                    else:
                        logger.warning(f"Invalid key for release: {data.get('key')}")
            
            elif action.type == 'scroll':
                dx = data.get('dx', 0)
                dy = data.get('dy', 0)
                if is_game_mode:
                    if data.get('input_mode') != 'relative':
                        x = resolved_x + x_offset
                        y = resolved_y + y_offset
                        send_mouse_move_absolute(x, y)
                    send_mouse_scroll(dx=dx, dy=dy)
                else:
                    if data.get('input_mode') != 'relative':
                        x = resolved_x + x_offset
                        y = resolved_y + y_offset
                        self.mouse_controller.position = (x, y)
                    self.mouse_controller.scroll(dx, dy)
                self._decrement_anchor_scope()
            
            elif action.type == 'mouse_delta':
                dx = data.get('dx', 0)
                dy = data.get('dy', 0)
                if dx != 0 or dy != 0:
                    send_mouse_delta(dx, dy)
        
        except Exception as e:
            logger.error(f"Error executing standard action {action.type}: {e}")
            raise

    def _execute_with_input_backend(
        self,
        action: Action,
        *,
        resolved_x: int,
        resolved_y: int,
        x_offset: int,
        y_offset: int,
        is_game_mode: bool,
    ) -> None:
        """Execute one action through this player's isolated input backend."""
        backend = self.input_backend
        if backend is None:
            return

        data = action.data if isinstance(action.data, dict) else {}
        def map_position(x, y):
            mapper = getattr(backend, 'map_coordinates', None)
            if callable(mapper):
                return mapper(x, y)
            return x, y

        if action.type == 'move':
            if data.get('game_mode_anchor') and data.get('pointer_locked'):
                self._decrement_anchor_scope()
                return
            x, y = map_position(resolved_x + x_offset, resolved_y + y_offset)
            backend.move_absolute(x, y)
            self._decrement_anchor_scope()
        elif action.type in {'click', 'release'}:
            if data.get('input_mode') != 'relative':
                x, y = map_position(resolved_x + x_offset, resolved_y + y_offset)
                backend.move_absolute(x, y)
            backend.button(
                str(data.get('button', 'left') or 'left').lower(),
                pressed=action.type == 'click',
            )
            self._decrement_anchor_scope()
        elif action.type in {'press', 'key_release'}:
            vk = self._resolve_action_vk(data)
            scan_code = int(data.get('scan_code', 0) or 0)
            code = linux_keycodes.resolve_evdev_code(
                vk=vk,
                scan_code=scan_code,
                key=str(data.get('key', '') or ''),
            )
            if code is None:
                logger.warning("No Linux key for isolated playback action %r", data.get('key'))
                return
            backend.key(code, pressed=action.type == 'press')
        elif action.type == 'scroll':
            if data.get('input_mode') != 'relative':
                x, y = map_position(resolved_x + x_offset, resolved_y + y_offset)
                backend.move_absolute(x, y)
            backend.scroll(dx=data.get('dx', 0), dy=data.get('dy', 0))
            self._decrement_anchor_scope()
        elif action.type == 'mouse_delta':
            dx, dy = data.get('dx', 0), data.get('dy', 0)
            if dx != 0 or dy != 0:
                backend.move_relative(dx, dy)
    
    def _parse_key(self, key_str: str):
        """
        Convert a key string to a pynput object
        
        Args:
            key_str: Key string (for example: 'a', 'Key.enter')
            
        Returns:
            Key object or string, or None if invalid
        """
        if not key_str:
            return None
        
        if key_str.startswith('Key.'):
            try:
                key_name = key_str.split('.', 1)[1]
                return getattr(keyboard.Key, key_name, None)
            except (IndexError, AttributeError) as e:
                logger.warning(f"Invalid key string: {key_str}: {e}")
                return None
        
        return key_str
