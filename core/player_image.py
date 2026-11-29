"""
Image-based action execution for Player (click, wait, key, anchor).

Contains ImagePlayerMixin with methods for template matching and executing
image-triggered actions during macro playback.

Feature 7 (Error Recovery) adds optional timeout/retry/recovery fields to all
image action types. Methods return None (continue) or a label name string (jump).
"""

import logging
import time
from typing import Optional, Tuple

from linuxio.compat import mouse

from core.action import Action

# Import unified vision engine with graceful fallback
try:
    from core.vision_engine import VisionEngine, VISION_AVAILABLE as IMAGE_MATCHING_AVAILABLE
    ImageMatcher = VisionEngine
except ImportError:
    IMAGE_MATCHING_AVAILABLE = False
    ImageMatcher = None

logger = logging.getLogger(__name__)


class ImagePlayerMixin:
    """Image recognition action execution.
    
    This mixin provides methods for image-based actions like image_click,
    image_wait, image_key, and image_anchor.
    
    Feature 7 (Error Recovery) adds optional fields to all image actions:
        - on_timeout (str): 'continue' | 'jump' | 'retry' | 'stop'
        - timeout_label (str): Label to jump to when on_timeout='jump'
        - retry_count (int): Max retries when on_timeout='retry' (default 3)
        - retry_delay (float): Delay between retries in seconds (default 1.0)
    
    All _execute_image_* methods return:
        - None: Continue to next action (default / success)
        - str: A label name to jump to (timeout with jump behavior)
    Expects the following attributes on self (set by Player.__init__):
        - _image_matcher: Optional[ImageMatcher]
        - _anchor_offset: tuple (x, y)
        - _anchor_scope: str ('until_next', 'count', 'all')
        - _anchor_remaining: int (-1 = unlimited, 0 = expired, >0 = count)
        - mouse_controller: mouse.Controller
        - keyboard_controller: keyboard.Controller
        - stop_event: threading.Event
        - pause_event: threading.Event (optional, for pause-aware waits)
    """

    def _get_anchor_offset(self):
        """
        Get the current anchor offset, respecting scope rules.
        
        Returns:
            Tuple (x_offset, y_offset) to apply to coordinates.
            Returns (0, 0) if no anchor is active or scope is expired.
        """
        if self._anchor_offset == (0, 0):
            return (0, 0)
        
        if self._anchor_remaining == 0:
            # Scope expired
            return (0, 0)

        range_start = getattr(self, '_anchor_range_start_index', None)
        range_end = getattr(self, '_anchor_range_end_index', None)
        range_excluded = getattr(self, '_anchor_range_excluded_indices', set()) or set()
        current_index = getattr(self, '_current_action_index', None)
        if range_start is not None and range_end is not None:
            if current_index is None or current_index < range_start or current_index > range_end:
                return (0, 0)
            if current_index in range_excluded:
                return (0, 0)
        
        return self._anchor_offset
    
    def _decrement_anchor_scope(self):
        """Decrement anchor remaining count if scope is 'count'."""
        if self._anchor_scope == 'count' and self._anchor_remaining > 0:
            self._anchor_remaining -= 1

    def _wait_interruptibly(self, duration: float) -> bool:
        """Wait while honoring playback stop/pause requests."""
        try:
            delay = max(0.0, float(duration))
        except (TypeError, ValueError):
            delay = 0.0

        if delay == 0:
            return not self.stop_event.is_set()

        deadline = time.monotonic() + delay
        pause_event = getattr(self, 'pause_event', None)
        pause_supported = pause_event is not None and hasattr(pause_event, 'is_set')

        while True:
            if self.stop_event.is_set():
                return False

            if pause_supported and not pause_event.is_set():
                pause_started = time.monotonic()
                while not pause_event.is_set():
                    if self.stop_event.is_set():
                        return False
                    time.sleep(0.05)
                deadline += time.monotonic() - pause_started

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True

            time.sleep(min(remaining, 0.05))

    def _perform_image_click(self, x: int, y: int, button: str, hold_duration: float) -> bool:
        """Click through this player's backend when one owns its session."""
        backend = getattr(self, 'input_backend', None)
        if backend is not None:
            mapper = getattr(backend, 'map_coordinates', None)
            if callable(mapper):
                x, y = mapper(x, y)
            backend.move_absolute(int(x), int(y))
            if not self._wait_interruptibly(0.01):
                return False
            backend.button(str(button or 'left').lower(), True)
            try:
                return self._wait_interruptibly(hold_duration)
            finally:
                backend.button(str(button or 'left').lower(), False)

        physical_button = button
        convert_button = getattr(self, '_logical_to_physical_button', None)
        if callable(convert_button):
            physical_button = convert_button(button)
        btn = getattr(mouse.Button, physical_button, mouse.Button.left)
        self.mouse_controller.position = (int(x), int(y))
        if not self._wait_interruptibly(0.025):
            return False
        self.mouse_controller.press(btn)
        try:
            return self._wait_interruptibly(hold_duration)
        finally:
            self.mouse_controller.release(btn)

    def _perform_image_key(self, key_str: str, key_obj, hold_duration: float) -> bool:
        """Press/release an image action key through the selected backend."""
        backend = getattr(self, 'input_backend', None)
        if backend is not None:
            from linuxio import keycodes

            code = keycodes.key_string_to_evdev(key_str)
            if code is None:
                logger.error("image_key: No Linux key code for %r", key_str)
                return False
            backend.key(code, True)
            try:
                return self._wait_interruptibly(hold_duration)
            finally:
                backend.key(code, False)

        self.keyboard_controller.press(key_obj)
        try:
            return self._wait_interruptibly(hold_duration)
        finally:
            self.keyboard_controller.release(key_obj)

    def _resolve_relative_origin(self, data: dict, found_x: int, found_y: int) -> Tuple[int, int]:
        """Resolve a relative origin without treating (0, 0) as a missing value."""
        if 'original_x' in data and 'original_y' in data:
            return data.get('original_x', 0), data.get('original_y', 0)

        logger.debug(
            "Relative origin missing for image action; using match position (%s, %s)",
            found_x,
            found_y,
        )
        return found_x, found_y

    def _set_relative_anchor_from_match(self, data: dict, found_x: int, found_y: int, method_name: str):
        """Set a temporary anchor offset for relative image actions."""
        if not data.get('relative_mode', False):
            return

        orig_x, orig_y = self._resolve_relative_origin(data, found_x, found_y)
        self._anchor_offset = (found_x - orig_x, found_y - orig_y)
        self._anchor_scope = 'until_next'
        self._anchor_remaining = -1
        # A new relative anchor replaces any range installed by an earlier
        # vision_anchor; otherwise actions outside that old range keep
        # receiving (0, 0) and lose the correction.
        self._anchor_range_start_index = None
        self._anchor_range_end_index = None
        self._anchor_range_excluded_indices = set()
        logger.info(
            "%s relative mode: anchor offset set to %s (origin=(%s, %s))",
            method_name,
            self._anchor_offset,
            orig_x,
            orig_y,
        )

    def _handle_image_timeout(self, action: Action, method_name: str) -> Optional[str]:
        """Handle timeout for an image action based on error recovery settings (Feature 7).
        
        Reads on_timeout from the action data and returns the appropriate result
        for the player dispatch loop.
        
        Args:
            action: The image action that timed out
            method_name: Name of the calling method (for logging)
        
        Returns:
            None — continue to next action
            str — label name to jump to
        """
        data = action.data
        on_timeout = data.get('on_timeout', 'continue')
        timeout_label = data.get('timeout_label', '')
        
        if on_timeout == 'jump' and timeout_label:
            logger.info(f"{method_name}: timeout → jumping to label '{timeout_label}'")
            return timeout_label
        elif on_timeout == 'stop':
            logger.info(f"{method_name}: timeout → stopping macro execution")
            self.stop_event.set()
            return None
        else:  # 'continue' or fallthrough from exhausted retries
            return None

    def _vision_engine_ready(self) -> bool:
        return bool(
            getattr(self, '_image_matcher', None)
            and IMAGE_MATCHING_AVAILABLE
            and hasattr(self._image_matcher, 'detect_data')
        )

    @staticmethod
    def _vision_condition_met(result, condition: str) -> bool:
        if result is None:
            return False
        visible = bool(result is not None and getattr(result, 'found', False))
        return not visible if condition == 'hidden' else visible

    def _detect_vision_once(self, data: dict):
        # Results stay in host desktop coordinates: that is the space the macro
        # was recorded in, where original_x/original_y and the anchor offset
        # live. Only the input-injection helpers translate host -> private
        # output, exactly once, through the backend's map_coordinates.
        if not self._vision_engine_ready():
            logger.warning("VisionEngine not available")
            return None
        try:
            return self._image_matcher.detect_data(data)
        except Exception as exc:
            logger.warning("Vision detection failed: %s", exc)
            return None

    def _detect_vision_many(self, payloads):
        """Evaluate a group against the same desktop frame for consistent timing."""
        if not self._vision_engine_ready():
            return [None for _ in payloads]
        detector = getattr(self._image_matcher, 'detect_many_data', None)
        if not callable(detector):
            return [self._detect_vision_once(payload) for payload in payloads]
        try:
            return detector(payloads)
        except Exception as exc:
            logger.warning("Vision group detection failed: %s", exc)
            return [None for _ in payloads]

    def _find_image_action_match(self, data: dict, template=None):
        """Run image matching for legacy image_* actions through VisionEngine when available."""
        if self._vision_engine_ready():
            result = self._detect_vision_once(data)
            if not result or not getattr(result, 'found', False):
                return None
            return (
                int(getattr(result, 'x', 0) or 0),
                int(getattr(result, 'y', 0) or 0),
                float(getattr(result, 'confidence', 0.0) or 0.0),
            )

        if template is None or not getattr(self, '_image_matcher', None):
            return None

        search_region = data.get('search_region', None)
        if isinstance(search_region, list):
            search_region = tuple(search_region)

        confidence = data.get('confidence', 0.8)
        method = data.get('method', 'template')
        try:
            result = self._image_matcher.find_template(template, search_region, confidence, method=method)
        except TypeError:
            result = self._image_matcher.find_template(template, search_region, confidence)
        return result

    def _wait_for_vision_condition(
        self,
        action: Action,
        default_condition='visible',
        zero_timeout_means_forever=False,
    ):
        data = action.data
        condition = data.get('condition', default_condition)
        timeout = float(data.get('timeout', 0.0) or 0.0)
        on_timeout = data.get('on_timeout', 'continue')
        retry_count = data.get('retry_count', 3) if on_timeout == 'retry' else 1
        retry_delay = float(data.get('retry_delay', 1.0) or 1.0)
        interval = float(data.get('interval', 0.2) or 0.2)

        last_result = None
        for attempt in range(max(1, int(retry_count))):
            start_time = time.monotonic()

            while True:
                if self.stop_event.is_set():
                    return False, last_result

                last_result = self._detect_vision_once(data)
                if self._vision_condition_met(last_result, condition):
                    return True, last_result

                elapsed = time.monotonic() - start_time
                if timeout <= 0 and not zero_timeout_means_forever:
                    break
                if timeout > 0 and elapsed >= timeout:
                    break

                wait_time = interval
                if timeout > 0:
                    wait_time = min(interval, max(0.0, timeout - elapsed))
                if not self._wait_interruptibly(wait_time):
                    return False, last_result
                # Never start another capture after the deadline.
                if timeout > 0 and time.monotonic() - start_time >= timeout:
                    break

            if attempt < retry_count - 1:
                if not self._wait_interruptibly(retry_delay):
                    return False, last_result

        return False, last_result

    def _execute_vision_wait(self, action: Action) -> Optional[str]:
        matched, result = self._wait_for_vision_condition(action, zero_timeout_means_forever=True)
        if matched:
            if result and getattr(result, 'found', False):
                self._set_relative_anchor_from_match(action.data, result.x, result.y, "vision_wait")
            return None
        return self._handle_image_timeout(action, "vision_wait")

    def _execute_vision_click(self, action: Action) -> Optional[str]:
        if action.data.get('target_source') == 'if_match':
            match = getattr(self, '_last_vision_if_match', None)
            if not match:
                logger.warning("vision_click has target_source='if_match' but no preceding IF match is available")
                return self._handle_image_timeout(action, "vision_click")
            _matched_target, result = match
            found_x, found_y = int(result.x), int(result.y)
            data = action.data
            click_x = found_x + int(data.get('click_offset_x', 0) or 0)
            click_y = found_y + int(data.get('click_offset_y', 0) or 0)
            self._set_relative_anchor_from_match(data, found_x, found_y, "vision_click")
            self._perform_image_click(
                click_x, click_y, data.get('button', 'left'),
                max(0.0, float(data.get('hold_duration', 0.05) or 0.0)),
            )
            return None

        if action.data.get('repeat_on_appearance', False):
            return self._execute_image_click_repeat(action)

        matched, result = self._wait_for_vision_condition(action, default_condition='visible')
        if not matched or not result or not getattr(result, 'found', False):
            return self._handle_image_timeout(action, "vision_click")

        data = action.data
        found_x, found_y = int(result.x), int(result.y)
        click_x = found_x + int(data.get('click_offset_x', 0) or 0)
        click_y = found_y + int(data.get('click_offset_y', 0) or 0)
        button = data.get('button', 'left')
        hold_duration = max(0.0, float(data.get('hold_duration', 0.05) or 0.0))
        self._set_relative_anchor_from_match(data, found_x, found_y, "vision_click")

        logger.info(
            "vision_click: %s target at (%s, %s), confidence=%.3f, clicking (%s, %s)",
            getattr(result, 'method', 'vision'),
            found_x,
            found_y,
            getattr(result, 'confidence', 0.0),
            click_x,
            click_y,
        )

        self._perform_image_click(click_x, click_y, button, hold_duration)
        return None

    def _action_jump_payload(self, action: Action, prefix: str, jump_type: str = 'absolute_jump'):
        data = action.data
        action_index = data.get(f'{prefix}_action_index', -1)
        action_timestamp = data.get(f'{prefix}_action_timestamp')
        range_start_index = data.get(f'{prefix}_range_start_index', -1)
        range_start_timestamp = data.get(f'{prefix}_range_start_timestamp')
        range_end_index = data.get(f'{prefix}_range_end_index', -1)
        range_end_timestamp = data.get(f'{prefix}_range_end_timestamp')
        if range_start_index in (None, -1) and range_start_timestamp is None:
            range_start_index = action_index
            range_start_timestamp = action_timestamp
        if range_end_index in (None, -1) and range_end_timestamp is None:
            range_end_index = action_index
            range_end_timestamp = action_timestamp
        return {
            'type': jump_type,
            'index': action_index,
            'timestamp': action_timestamp,
            'range_start_index': range_start_index,
            'range_start_timestamp': range_start_timestamp,
            'range_end_index': range_end_index,
            'range_end_timestamp': range_end_timestamp,
            'range_excluded': data.get(f'{prefix}_range_excluded', []),
            'repeat_key': prefix or 'default',
        }

    def _range_jump_payload(self, action: Action, prefix: str):
        data = action.data
        return {
            'type': 'after_action',
            'range_start_index': data.get(f'{prefix}_range_start_index', -1),
            'range_start_timestamp': data.get(f'{prefix}_range_start_timestamp'),
            'index': data.get(f'{prefix}_range_end_index', -1),
            'timestamp': data.get(f'{prefix}_range_end_timestamp'),
            'range_end_index': data.get(f'{prefix}_range_end_index', -1),
            'range_end_timestamp': data.get(f'{prefix}_range_end_timestamp'),
            'range_excluded': data.get(f'{prefix}_range_excluded', []),
            'repeat_key': f'{prefix}_range' if prefix else 'range',
        }

    def _anchor_range_payload(self, action: Action):
        data = action.data
        return {
            'type': 'anchor_range',
            'start_index': data.get('anchor_range_start_index', -1),
            'start_timestamp': data.get('anchor_range_start_timestamp'),
            'end_index': data.get('anchor_range_end_index', -1),
            'end_timestamp': data.get('anchor_range_end_timestamp'),
            'excluded': data.get('anchor_range_excluded', []),
        }

    def _apply_vision_behavior(self, action: Action, behavior: str, prefix: str = '', skip_count: int = 1):
        behavior = str(behavior or 'continue').lower()
        if behavior == 'wait_until':
            matched, result = self._wait_for_vision_condition(
                action,
                default_condition=action.data.get('condition', 'visible'),
                zero_timeout_means_forever=True,
            )
            if matched and result and getattr(result, 'found', False):
                self._set_relative_anchor_from_match(action.data, result.x, result.y, "vision_wait_until")
            return None
        if behavior == 'skip_next':
            data = action.data
            branch_skip = data.get(f'{prefix}_skip_count', skip_count) if prefix else skip_count
            return max(1, int(branch_skip or 1))
        if behavior == 'skip_selection':
            return self._range_jump_payload(action, prefix)
        if behavior == 'jump_to_action':
            return self._action_jump_payload(action, prefix)
        if behavior == 'stop':
            self.stop_event.set()
        return None

    def _execute_vision_if(self, action: Action):
        self._last_vision_if_match = None
        targets = action.data.get('image_targets')
        if isinstance(targets, list) and len(targets) > 1:
            matched, result, matched_target = self._wait_for_vision_group(action, targets)
        else:
            matched, result = self._wait_for_vision_condition(action, default_condition='visible')
            matched_target = action.data.get('target', {})
        if matched and result and getattr(result, 'found', False):
            self._last_vision_if_match = (matched_target, result)
            self._set_relative_anchor_from_match(action.data, result.x, result.y, "vision_if")

        if any(action.data.get(f'{branch}_block_start_index', -1) >= 0
               or action.data.get(f'{branch}_block_start_timestamp') is not None
               for branch in ('then', 'else')):
            branch = 'then' if matched else 'else'
            return {
                'type': 'if_block',
                'branch': branch,
                'then': {
                    'range_start_index': action.data.get('then_block_start_index', -1),
                    'range_start_timestamp': action.data.get('then_block_start_timestamp'),
                    'range_end_index': action.data.get('then_block_end_index', -1),
                    'range_end_timestamp': action.data.get('then_block_end_timestamp'),
                    'range_excluded': action.data.get('then_block_excluded', []),
                },
                'else': {
                    'range_start_index': action.data.get('else_block_start_index', -1),
                    'range_start_timestamp': action.data.get('else_block_start_timestamp'),
                    'range_end_index': action.data.get('else_block_end_index', -1),
                    'range_end_timestamp': action.data.get('else_block_end_timestamp'),
                    'range_excluded': action.data.get('else_block_excluded', []),
                },
            }
        legacy_label = action.data.get('true_label' if matched else 'false_label', '') or None
        if legacy_label:
            return legacy_label
        behavior_key = 'true_behavior' if matched else 'false_behavior'
        return self._apply_vision_behavior(
            action,
            action.data.get(behavior_key, 'continue'),
            'true' if matched else 'false',
            action.data.get('skip_count', 1),
        )

    def _wait_for_vision_group(self, action: Action, targets):
        """Evaluate a vision_if image group with the configured OR/AND logic."""
        data = action.data
        logic = str(data.get('image_logic', 'any')).lower()
        condition = data.get('condition', 'visible')
        timeout = max(0.0, float(data.get('timeout', 0.0) or 0.0))
        interval = max(0.05, float(data.get('interval', 0.2) or 0.2))
        deadline = time.monotonic() + timeout

        while True:
            if self.stop_event.is_set():
                return False, None, None
            matches = []
            found_result = None
            found_target = None
            valid_targets = []
            payloads = []
            for target in targets:
                if not isinstance(target, dict):
                    payloads.append({})
                    valid_targets.append(None)
                    continue
                target_data = dict(data)
                target_data['target'] = target
                payloads.append(target_data)
                valid_targets.append(target)
            results = self._detect_vision_many(payloads)
            for target, result in zip(valid_targets, results):
                target_match = self._vision_condition_met(result, condition)
                matches.append(target_match)
                if target_match and result is not None and getattr(result, 'found', False) and found_result is None:
                    found_result = result
                    found_target = target
                if logic != 'all' and target_match:
                    break
                if logic == 'all' and not target_match:
                    break

            matched = bool(matches) and (all(matches) if logic == 'all' else any(matches))
            if matched:
                return True, found_result, found_target
            if timeout <= 0 or time.monotonic() >= deadline:
                return False, found_result, found_target
            if not self._wait_interruptibly(min(interval, max(0.0, deadline - time.monotonic()))):
                return False, found_result, found_target

    def _execute_vision_until(self, action: Action):
        matched, result = self._wait_for_vision_condition(action, default_condition='visible')
        if matched and result and getattr(result, 'found', False):
            self._set_relative_anchor_from_match(action.data, result.x, result.y, "vision_until")
        if matched:
            legacy_label = action.data.get('done_label', '') or None
            if legacy_label:
                return legacy_label
            return self._apply_vision_behavior(
                action,
                action.data.get('done_behavior', 'continue'),
                'done',
                action.data.get('done_skip_count', 1),
            )

        legacy_label = action.data.get('loop_label', '') or None
        if legacy_label:
            return legacy_label

        repeat_behavior = str(action.data.get('repeat_behavior', 'jump_to_action') or 'jump_to_action').lower()
        if repeat_behavior == 'jump_to_action':
            return self._action_jump_payload(action, 'repeat')
        if repeat_behavior == 'wait_until':
            matched, result = self._wait_for_vision_condition(
                action,
                default_condition=action.data.get('condition', 'visible'),
                zero_timeout_means_forever=True,
            )
            if matched and result and getattr(result, 'found', False):
                self._set_relative_anchor_from_match(action.data, result.x, result.y, "vision_until")
            if matched:
                return self._apply_vision_behavior(
                    action,
                    action.data.get('done_behavior', 'continue'),
                    'done',
                    action.data.get('done_skip_count', 1),
                )
            return None
        if repeat_behavior == 'stop':
            self.stop_event.set()
        return None

    def _execute_vision_anchor(self, action: Action) -> Optional[str]:
        matched, result = self._wait_for_vision_condition(action, default_condition='visible')
        if not matched or not result or not getattr(result, 'found', False):
            self._anchor_offset = (0, 0)
            self._anchor_remaining = 0
            self._anchor_range_start_index = None
            self._anchor_range_end_index = None
            self._anchor_range_excluded_indices = set()
            return self._handle_image_timeout(action, "vision_anchor")

        data = action.data
        found_x, found_y = int(result.x), int(result.y)
        original_x = int(data.get('original_x', 0) or 0)
        original_y = int(data.get('original_y', 0) or 0)
        self._anchor_offset = (found_x - original_x, found_y - original_y)
        self._anchor_scope = data.get('scope', 'until_next')
        if self._anchor_scope == 'count':
            self._anchor_remaining = int(data.get('scope_count', 0) or 0)
        else:
            self._anchor_remaining = -1
        logger.info("vision_anchor: offset=%s scope=%s", self._anchor_offset, self._anchor_scope)
        return self._anchor_range_payload(action)

    def _execute_vision_action(self, action: Action) -> Optional[str]:
        if action.type == 'vision_click':
            return self._execute_vision_click(action)
        if action.type == 'vision_wait':
            return self._execute_vision_wait(action)
        if action.type == 'vision_if':
            return self._execute_vision_if(action)
        if action.type == 'vision_until':
            return self._execute_vision_until(action)
        if action.type == 'vision_anchor':
            return self._execute_vision_anchor(action)
        return None

    def _execute_image_anchor(self, action: Action) -> Optional[str]:
        """
        Execute an image_anchor action: find template on screen and calculate offset.
        
        When found, all subsequent actions' coordinates are offset relative to
        where the image was found vs where it was originally captured.
        
        Formula:
            offset_x = found_x - original_x
            offset_y = found_y - original_y
        
        Action data fields:
            template_path (str): Path to template image file
            confidence (float): Match confidence threshold (0.0-1.0)
            timeout (float): Max seconds to retry (0 = single attempt)
            search_region (tuple|None): (x1,y1,x2,y2) or None for full screen
            original_x (int): X position where the image center was when captured
            original_y (int): Y position where the image center was when captured
            scope (str): 'until_next' | 'count' | 'all'
            scope_count (int): Number of actions to offset (only for scope='count')
            on_timeout (str): Error recovery behavior (Feature 7)
            timeout_label (str): Jump target on timeout (Feature 7)
            retry_count (int): Max retries when on_timeout='retry' (Feature 7)
            retry_delay (float): Delay between retries (Feature 7)
        
        Returns:
            None — continue to next action (success or continue-on-timeout)
            str — label name to jump to (on_timeout='jump')
        """
        if not self._image_matcher or not IMAGE_MATCHING_AVAILABLE:
            logger.warning("Image matching not available - skipping image_anchor action")
            self._anchor_offset = (0, 0)
            return None
        
        data = action.data
        template_path = data.get('template_path', '')
        timeout = data.get('timeout', 5.0)
        original_x = data.get('original_x', 0)
        original_y = data.get('original_y', 0)
        scope = data.get('scope', 'until_next')
        scope_count = data.get('scope_count', 0)
        
        # Error recovery fields (Feature 7)
        on_timeout = data.get('on_timeout', 'continue')
        retry_count = data.get('retry_count', 3) if on_timeout == 'retry' else 1
        retry_delay_val = data.get('retry_delay', 1.0)
        
        # Legacy fallback needs a preloaded template; VisionEngine can resolve the path itself.
        template = None
        if not self._vision_engine_ready():
            template = self._image_matcher.load_template(template_path)
            if template is None:
                logger.error(f"image_anchor: Failed to load template: {template_path}")
                self._anchor_offset = (0, 0)
                return None
        
        # Retry loop (Feature 7: multiple attempts when on_timeout='retry')
        for attempt in range(retry_count):
            # Per-attempt search loop
            start_time = time.monotonic()
            retry_interval = 0.2
            
            while True:
                if self.stop_event.is_set():
                    logger.info("image_anchor cancelled - playback stopped")
                    return None
                
                result = self._find_image_action_match(data, template)
                
                if result is not None:
                    found_x, found_y, match_confidence = result
                    
                    # Calculate offset
                    offset_x = found_x - original_x
                    offset_y = found_y - original_y
                    
                    self._anchor_offset = (offset_x, offset_y)
                    self._anchor_scope = scope
                    
                    if scope == 'count':
                        self._anchor_remaining = scope_count
                    elif scope == 'all':
                        self._anchor_remaining = -1  # Unlimited
                    else:  # 'until_next'
                        self._anchor_remaining = -1  # Unlimited until next anchor
                    
                    logger.info(
                        f"image_anchor: template found at ({found_x}, {found_y}) "
                        f"confidence={match_confidence:.3f}, "
                        f"original=({original_x}, {original_y}), "
                        f"offset=({offset_x}, {offset_y}), scope={scope}"
                    )
                    return None  # Success
                
                # Check timeout
                elapsed = time.monotonic() - start_time
                if timeout <= 0 or elapsed >= timeout:
                    break  # This attempt timed out
                
                if not self._wait_interruptibly(retry_interval):
                    return None
            
            # This attempt failed — retry? (Feature 7)
            if attempt < retry_count - 1:
                logger.info(f"image_anchor: retry {attempt + 1}/{retry_count}")
                if not self._wait_interruptibly(retry_delay_val):
                    return None
        
        # All attempts failed
        logger.warning(
            f"image_anchor: template not found after {retry_count} attempt(s) "
            f"— keeping offset at (0, 0)"
        )
        self._anchor_offset = (0, 0)
        self._anchor_remaining = 0
        return self._handle_image_timeout(action, "image_anchor")

    def _execute_image_click(self, action: Action) -> Optional[str]:
        """
        Execute an image_click action: find template on screen and click if found.
        
        Retries every 200ms until timeout, then skips if not found.
        
        Action data fields:
            template_path (str): Path to template image file
            click_offset_x (int): X offset from template center to click point
            click_offset_y (int): Y offset from template center to click point
            confidence (float): Match confidence threshold (0.0-1.0)
            timeout (float): Max seconds to retry (0 = no retry)
            search_region (tuple|None): (x1,y1,x2,y2) or None for full screen
            button (str): Mouse button ('left', 'right', 'middle')
            on_timeout (str): Error recovery behavior (Feature 7)
            timeout_label (str): Jump target on timeout (Feature 7)
            retry_count (int): Max retries when on_timeout='retry' (Feature 7)
            retry_delay (float): Delay between retries (Feature 7)
        
        Returns:
            None — continue to next action (success or continue-on-timeout)
            str — label name to jump to (on_timeout='jump')
        """
        if not self._image_matcher or not IMAGE_MATCHING_AVAILABLE:
            logger.warning("Image matching not available - skipping image_click action")
            return None
        
        data = action.data
        if data.get('repeat_on_appearance', False):
            return self._execute_image_click_repeat(action)
        template_path = data.get('template_path', '')
        click_offset_x = data.get('click_offset_x', 0)
        click_offset_y = data.get('click_offset_y', 0)
        timeout = data.get('timeout', 5.0)
        button = data.get('button', 'left')
        hold_duration = max(0.0, float(data.get('hold_duration', 0.05) or 0.0))
        
        # Error recovery fields (Feature 7)
        on_timeout = data.get('on_timeout', 'continue')
        retry_count = data.get('retry_count', 3) if on_timeout == 'retry' else 1
        retry_delay_val = data.get('retry_delay', 1.0)
        
        # Legacy fallback needs a preloaded template; VisionEngine can resolve the path itself.
        template = None
        if not self._vision_engine_ready():
            template = self._image_matcher.load_template(template_path)
            if template is None:
                logger.error(f"Failed to load template: {template_path}")
                return None
        
        # Retry loop (Feature 7: multiple attempts when on_timeout='retry')
        for attempt in range(retry_count):
            # Per-attempt search loop
            start_time = time.monotonic()
            retry_interval = 0.2  # 200ms between retries
            
            while True:
                # Check if stopped
                if self.stop_event.is_set():
                    logger.info("image_click cancelled - playback stopped")
                    return None
                
                result = self._find_image_action_match(data, template)
                
                if result is not None:
                    # Template found - click at position + offset
                    found_x, found_y, match_confidence = result
                    click_x = found_x + click_offset_x
                    click_y = found_y + click_offset_y
                    
                    self._set_relative_anchor_from_match(data, found_x, found_y, "image_click")
                    
                    logger.info(
                        f"image_click: template found at ({found_x}, {found_y}) "
                        f"confidence={match_confidence:.3f}, "
                        f"clicking at ({click_x}, {click_y})"
                    )
                    
                    # Perform the click through the player's selected session.
                    self._perform_image_click(click_x, click_y, button, hold_duration)
                    return None  # Success
                
                # Check timeout
                elapsed = time.monotonic() - start_time
                if timeout <= 0 or elapsed >= timeout:
                    break  # This attempt timed out
                
                # Wait before retrying
                if not self._wait_interruptibly(retry_interval):
                    return None
            
            # This attempt failed — retry? (Feature 7)
            if attempt < retry_count - 1:
                logger.info(f"image_click: retry {attempt + 1}/{retry_count}")
                if not self._wait_interruptibly(retry_delay_val):
                    return None
        
        # All attempts failed
        logger.warning(
            f"image_click: template not found after {retry_count} attempt(s) - skipping"
        )
        return self._handle_image_timeout(action, "image_click")

    def _execute_image_click_repeat(self, action: Action) -> Optional[str]:
        """Click once each time the selected image transitions into view.

        The action monitors until ``monitor_duration`` expires unless
        ``monitor_until_stopped`` is enabled. A zero duration waits for the
        first appearance, clicks once, then continues the macro. It rearms only after the
        template is no longer visible, so a stable image is not clicked on
        every polling tick.
        """
        if not self._image_matcher or not IMAGE_MATCHING_AVAILABLE:
            logger.warning("Image matching not available - skipping repeat image click")
            return None

        data = action.data
        template = None
        if not self._vision_engine_ready():
            template = self._image_matcher.load_template(data.get('template_path', ''))
            if template is None:
                logger.error("image_click: Failed to load template for repeated click")
                return None

        try:
            duration = max(0.0, float(data.get('monitor_duration', 0.0) or 0.0))
            until_stopped = bool(data.get('monitor_until_stopped', False))
            poll_interval = max(0.05, float(data.get('poll_interval', 0.2) or 0.2))
            hold_duration = max(0.0, float(data.get('hold_duration', 0.05) or 0.0))
        except (TypeError, ValueError):
            duration, until_stopped, poll_interval, hold_duration = 0.0, False, 0.2, 0.05

        single_appearance = duration <= 0 and not until_stopped
        deadline = None if until_stopped or single_appearance else time.monotonic() + duration
        was_visible = False
        click_count = 0
        button = str(data.get('button', 'left') or 'left').lower()

        while not self.stop_event.is_set():
            result = self._find_image_action_match(data, template)
            visible = result is not None
            if visible and not was_visible:
                found_x, found_y, confidence = result
                click_x = found_x + int(data.get('click_offset_x', 0) or 0)
                click_y = found_y + int(data.get('click_offset_y', 0) or 0)
                self._set_relative_anchor_from_match(data, found_x, found_y,
                                                     "image_click_repeat")
                logger.info(
                    "image_click_repeat: appearance %d at (%d, %d), confidence=%.3f; "
                    "clicking (%d, %d)",
                    click_count + 1, found_x, found_y, confidence, click_x, click_y,
                )
                if not self._perform_image_click(click_x, click_y, button, hold_duration):
                    return None
                click_count += 1
                if single_appearance:
                    break
            was_visible = visible

            if deadline is not None and time.monotonic() >= deadline:
                break
            if not self._wait_interruptibly(poll_interval):
                break

        logger.info("image_click_repeat finished after %d click(s)", click_count)
        return None

    def _execute_image_wait(self, action: Action) -> Optional[str]:
        """
        Execute an image_wait action: block until template appears on screen or timeout.
        
        Similar to image_click but only waits — no click is performed.
        
        Action data fields:
            template_path (str): Path to template image file
            confidence (float): Match confidence threshold (0.0-1.0)
            timeout (float): Max seconds to wait (0 = wait forever)
            search_region (tuple|None): (x1,y1,x2,y2) or None for full screen
            on_timeout (str): Error recovery behavior (Feature 7)
            timeout_label (str): Jump target on timeout (Feature 7)
            retry_count (int): Max retries when on_timeout='retry' (Feature 7)
            retry_delay (float): Delay between retries (Feature 7)
        
        Returns:
            None — continue to next action (success or continue-on-timeout)
            str — label name to jump to (on_timeout='jump')
        """
        if not self._image_matcher or not IMAGE_MATCHING_AVAILABLE:
            logger.warning("Image matching not available - skipping image_wait action")
            return None
        
        data = action.data
        template_path = data.get('template_path', '')
        timeout = data.get('timeout', 30.0)
        
        # Error recovery fields (Feature 7)
        on_timeout = data.get('on_timeout', 'continue')
        retry_count = data.get('retry_count', 3) if on_timeout == 'retry' else 1
        retry_delay_val = data.get('retry_delay', 1.0)
        
        # Legacy fallback needs a preloaded template; VisionEngine can resolve the path itself.
        template = None
        if not self._vision_engine_ready():
            template = self._image_matcher.load_template(template_path)
            if template is None:
                logger.error(f"image_wait: Failed to load template: {template_path}")
                return None
        
        # Retry loop (Feature 7: multiple attempts when on_timeout='retry')
        for attempt in range(retry_count):
            # Per-attempt search loop — wait until image appears
            start_time = time.monotonic()
            retry_interval = 0.2
            search_attempt = 0
            
            while True:
                if self.stop_event.is_set():
                    logger.info("image_wait cancelled - playback stopped")
                    return None
                
                search_attempt += 1
                result = self._find_image_action_match(data, template)
                
                if result is not None:
                    found_x, found_y, match_confidence = result
                    
                    self._set_relative_anchor_from_match(data, found_x, found_y, "image_wait")
                    
                    logger.info(
                        f"image_wait: template found at ({found_x}, {found_y}) "
                        f"confidence={match_confidence:.3f} after {search_attempt} attempts — continuing"
                    )
                    return None  # Success
                
                # Check timeout (0 = wait forever)
                elapsed = time.monotonic() - start_time
                if timeout > 0 and elapsed >= timeout:
                    break  # This attempt timed out
                
                if not self._wait_interruptibly(retry_interval):
                    return None
            
            # This attempt failed — retry? (Feature 7)
            if attempt < retry_count - 1:
                logger.info(f"image_wait: retry {attempt + 1}/{retry_count}")
                if not self._wait_interruptibly(retry_delay_val):
                    return None
        
        # All attempts failed
        logger.warning(
            f"image_wait: template not found after {retry_count} attempt(s) — timeout"
        )
        return self._handle_image_timeout(action, "image_wait")

    def _execute_image_key(self, action: Action) -> Optional[str]:
        """
        Execute an image_key action: find template on screen, then press a key.
        
        Similar to image_click but presses a key instead of clicking.
        
        Action data fields:
            template_path (str): Path to template image file
            confidence (float): Match confidence threshold (0.0-1.0)
            timeout (float): Max seconds to retry (0 = no retry)
            search_region (tuple|None): (x1,y1,x2,y2) or None for full screen
            key (str): Key to press (e.g. 'Key.enter', 'a', 'Key.space')
            on_timeout (str): Error recovery behavior (Feature 7)
            timeout_label (str): Jump target on timeout (Feature 7)
            retry_count (int): Max retries when on_timeout='retry' (Feature 7)
            retry_delay (float): Delay between retries (Feature 7)
        
        Returns:
            None — continue to next action (success or continue-on-timeout)
            str — label name to jump to (on_timeout='jump')
        """
        if not self._image_matcher or not IMAGE_MATCHING_AVAILABLE:
            logger.warning("Image matching not available - skipping image_key action")
            return None
        
        data = action.data
        template_path = data.get('template_path', '')
        timeout = data.get('timeout', 5.0)
        key_str = data.get('key', '')
        hold_duration = max(0.0, float(data.get('hold_duration', 0.05) or 0.0))
        
        # Error recovery fields (Feature 7)
        on_timeout = data.get('on_timeout', 'continue')
        retry_count = data.get('retry_count', 3) if on_timeout == 'retry' else 1
        retry_delay_val = data.get('retry_delay', 1.0)
        
        # Legacy fallback needs a preloaded template; VisionEngine can resolve the path itself.
        template = None
        if not self._vision_engine_ready():
            template = self._image_matcher.load_template(template_path)
            if template is None:
                logger.error(f"image_key: Failed to load template: {template_path}")
                return None
        
        # Resolve the key according to the selected backend. An isolated
        # backend must not fall through to pynput's desktop-wide controller.
        if getattr(self, 'input_backend', None) is not None:
            from linuxio import keycodes

            key_code = keycodes.key_string_to_evdev(key_str)
            if key_code is None:
                logger.error("image_key: No Linux key code for %r", key_str)
                return None
            key_obj = None
        else:
            key_obj = self._parse_key(key_str)
            if not key_obj:
                logger.error(f"image_key: Invalid key: {key_str}")
                return None
        
        # Retry loop (Feature 7: multiple attempts when on_timeout='retry')
        for attempt in range(retry_count):
            # Per-attempt search loop
            start_time = time.monotonic()
            retry_interval = 0.2
            
            while True:
                if self.stop_event.is_set():
                    logger.info("image_key cancelled - playback stopped")
                    return None
                
                result = self._find_image_action_match(data, template)
                
                if result is not None:
                    found_x, found_y, match_confidence = result

                    # Re-check Stop before injecting: if the user pressed Stop
                    # while the search was running, the key must not be sent.
                    if self.stop_event.is_set():
                        logger.info("image_key: stop requested during search; key not injected")
                        break

                    self._set_relative_anchor_from_match(data, found_x, found_y, "image_key")
                    
                    logger.info(
                        f"image_key: template found at ({found_x}, {found_y}) "
                        f"confidence={match_confidence:.3f}, pressing key '{key_str}'"
                    )
                    
                    # Press and release within the selected input session.
                    self._perform_image_key(key_str, key_obj, hold_duration)
                    return None  # Success
                
                # Check timeout
                elapsed = time.monotonic() - start_time
                if timeout <= 0 or elapsed >= timeout:
                    break  # This attempt timed out
                
                if not self._wait_interruptibly(retry_interval):
                    return None
            
            # This attempt failed — retry? (Feature 7)
            if attempt < retry_count - 1:
                logger.info(f"image_key: retry {attempt + 1}/{retry_count}")
                if not self._wait_interruptibly(retry_delay_val):
                    return None
        
        # All attempts failed
        logger.warning(
            f"image_key: template not found after {retry_count} attempt(s) - skipping"
        )
        return self._handle_image_timeout(action, "image_key")
