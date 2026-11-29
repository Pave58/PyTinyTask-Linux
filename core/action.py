"""
Action class - Represents an individual macro action
"""

from typing import Any, Dict, Iterable, List, Set, Tuple
import copy
import logging
import math

from core.image_matcher import canonicalize_template_path, resolve_template_path
from core.macro_format import MACRO_FORMAT, MACRO_SCHEMA_VERSION

logger = logging.getLogger(__name__)

# All image-related action types (used for consistent handling across modules)
ALL_IMAGE_TYPES: Set[str] = {
    'image_click',
    'image_wait',
    'image_key',
    'image_anchor',
}

ALL_VISION_TYPES: Set[str] = {
    'vision_click',
    'vision_wait',
    'vision_if',
    'vision_until',
    'vision_anchor',
}

# Image types that execute in foreground (require screen capture)
FOREGROUND_IMAGE_TYPES: Set[str] = {
    'image_click',
    'image_wait',
    'image_key',
} | ALL_VISION_TYPES

# Valid action types
VALID_ACTION_TYPES: Set[str] = {
    'move',
    'click',
    'release',
    'press',
    'key_release',
    'scroll',
    'mouse_delta',  # Relative mouse movement captured from raw input
    'set_variable',  # Set a variable to a value (Feature 11)
    'increment_variable',  # Increment/decrement a variable (Feature 11)
    'label',  # Named marker position in macro (Feature 6)
    'jump',  # Unconditional jump to a named label (Feature 6)
    'if_condition',  # Conditional branching (Feature 6)
} | ALL_IMAGE_TYPES | ALL_VISION_TYPES

# Flow control action types (Feature 6)
FLOW_CONTROL_TYPES: Set[str] = {'label', 'jump', 'if_condition'}

_VALID_VARIABLE_OPERATORS: Set[str] = {'==', '!=', '>', '<', '>=', '<='}
_VALID_TIMEOUT_BEHAVIORS: Set[str] = {'continue', 'jump', 'retry', 'stop'}
_VALID_MOUSE_BUTTONS: Set[str] = {'left', 'right', 'middle'}
_VALID_ANCHOR_SCOPES: Set[str] = {'until_next', 'count', 'all'}
_VALID_VISION_METHODS: Set[str] = {'template'}
_VALID_VISION_CONDITIONS: Set[str] = {'visible', 'hidden'}
_VALID_VISION_BEHAVIORS: Set[str] = {'continue', 'skip_next', 'skip_selection', 'jump_to_action', 'wait_until', 'stop'}
_VALID_VISION_REPEAT_BEHAVIORS: Set[str] = {'jump_to_action', 'wait_until', 'stop', 'continue'}


def _clean_text(value: Any) -> str:
    if value is None:
        return ''
    return str(value).strip()


def _coerce_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _coerce_float(value: Any, default: float) -> float:
    try:
        number = float(value)
        if math.isfinite(number):
            return number
    except (TypeError, ValueError, OverflowError):
        pass
    return default


def _coerce_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {'1', 'true', 'yes', 'on'}:
            return True
        if lowered in {'0', 'false', 'no', 'off', ''}:
            return False
        return default

    if isinstance(value, (int, float)):
        return bool(value)

    return default


def _normalize_search_region(value: Any):
    if value in (None, ''):
        return None

    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None

    coords = []
    for item in value:
        try:
            coords.append(int(item))
        except (TypeError, ValueError):
            return None

    left, top, right, bottom = coords
    if right <= left or bottom <= top:
        return None

    return coords


def get_image_match_confidence(data: Dict[str, Any], default: float = 0.8) -> float:
    """Return the canonical confidence value for image matching payloads."""
    raw_value = data.get('confidence', data.get('threshold', default))
    return max(0.0, min(1.0, _coerce_float(raw_value, default)))


def _normalize_scale_range(value: Any) -> List[float]:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        low = max(0.2, min(3.0, _coerce_float(value[0], 1.0)))
        high = max(0.2, min(3.0, _coerce_float(value[1], 1.0)))
        return [min(low, high), max(low, high)]
    return [1.0, 1.0]


def _normalize_hold_duration(data: Dict[str, Any], default: float = 0.05) -> float:
    raw_value = data.get('hold_duration', data.get('click_hold', data.get('key_hold', data.get('hold', default))))
    return max(0.0, _coerce_float(raw_value, default))


def _normalize_vision_target(data: Dict[str, Any], default_confidence: float = 0.88) -> Dict[str, Any]:
    target = data.get('target') if isinstance(data.get('target'), dict) else {}
    method = _clean_text(target.get('method', data.get('method', 'template'))).lower() or 'template'
    # Only inject the default after consulting the aliases: a target with just
    # threshold=0.95 must not silently fall back to 0.88.
    confidence_source = {
        'confidence': target.get('confidence', data.get('confidence')),
        'threshold': target.get('threshold', data.get('threshold')),
    }
    confidence = get_image_match_confidence(confidence_source, default=default_confidence)

    return {
        'name': _clean_text(target.get('name', data.get('target_name', ''))),
        'template_path': canonicalize_template_path(target.get('template_path', data.get('template_path', ''))),
        'method': method if method in _VALID_VISION_METHODS else 'template',
        'confidence': confidence,
        'threshold': confidence,
        'search_region': _normalize_search_region(target.get('search_region', data.get('search_region'))),
        'scale_range': _normalize_scale_range(target.get('scale_range', data.get('scale_range'))),
        'scale_steps': max(1, min(9, _coerce_int(target.get('scale_steps', data.get('scale_steps', 1)), 1))),
        'use_edges': _coerce_bool(target.get('use_edges', data.get('use_edges', False)), False),
    }


def _normalize_timeout_behavior(value: Any) -> str:
    behavior = _clean_text(value).lower() or 'continue'
    return behavior if behavior in _VALID_TIMEOUT_BEHAVIORS else 'continue'


def _normalize_vision_behavior(value: Any, default: str = 'continue') -> str:
    behavior = _clean_text(value).lower() or default
    return behavior if behavior in _VALID_VISION_BEHAVIORS else default


def _normalize_vision_repeat_behavior(value: Any, default: str = 'jump_to_action') -> str:
    behavior = _clean_text(value).lower() or default
    return behavior if behavior in _VALID_VISION_REPEAT_BEHAVIORS else default


def _normalize_action_index(value: Any, default: int = -1) -> int:
    return max(-1, _coerce_int(value, default))


def _normalize_action_timestamp(value: Any):
    if value in (None, ''):
        return None
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        return None
    return timestamp if math.isfinite(timestamp) and timestamp >= 0 else None


def _normalize_action_references(value: Any) -> List[Dict[str, Any]]:
    if not isinstance(value, (list, tuple)):
        return []

    refs: List[Dict[str, Any]] = []
    seen = set()
    for item in value:
        if isinstance(item, dict):
            ref_index = _normalize_action_index(item.get('index', -1))
            ref_timestamp = _normalize_action_timestamp(item.get('timestamp'))
        else:
            ref_index = _normalize_action_index(item, -1)
            ref_timestamp = None

        if ref_index < 0 and ref_timestamp is None:
            continue

        key = (ref_index, ref_timestamp)
        if key in seen:
            continue
        seen.add(key)
        refs.append({'index': ref_index, 'timestamp': ref_timestamp})

    return refs


def _normalize_action_data(action_type: str, data: Dict[str, Any]) -> Dict[str, Any]:
    normalized = copy.deepcopy(dict(data))

    if action_type == 'label':
        normalized['label_name'] = _clean_text(normalized.get('label_name', ''))
        return normalized

    if action_type == 'jump':
        normalized['target_label'] = _clean_text(normalized.get('target_label', ''))
        return normalized

    if action_type == 'if_condition':
        condition_type = _clean_text(normalized.get('condition_type', 'variable')) or 'variable'
        normalized['condition_type'] = condition_type
        normalized['true_label'] = _clean_text(normalized.get('true_label', ''))
        normalized['false_label'] = _clean_text(normalized.get('false_label', ''))

        if condition_type == 'variable':
            operator = _clean_text(normalized.get('operator', '==')) or '=='
            normalized['variable_name'] = _clean_text(normalized.get('variable_name', ''))
            normalized['operator'] = operator if operator in _VALID_VARIABLE_OPERATORS else '=='
            normalized['compare_value'] = _coerce_int(normalized.get('compare_value', 0), 0)
        elif condition_type == 'image_found':
            confidence = get_image_match_confidence(normalized)
            normalized['template_path'] = canonicalize_template_path(normalized.get('template_path', ''))
            normalized['confidence'] = confidence
            normalized['threshold'] = confidence
            normalized['search_region'] = _normalize_search_region(normalized.get('search_region'))
            raw_targets = normalized.get('image_targets', [])
            targets = []
            if isinstance(raw_targets, list):
                for raw_target in raw_targets:
                    if not isinstance(raw_target, dict):
                        continue
                    path = canonicalize_template_path(raw_target.get('template_path', ''))
                    if not path:
                        continue
                    target_confidence = get_image_match_confidence(raw_target, default=confidence)
                    targets.append({
                        'template_path': path,
                        'confidence': target_confidence,
                        'search_region': _normalize_search_region(raw_target.get('search_region', normalized['search_region'])),
                    })
            if not targets and normalized['template_path']:
                targets = [{
                    'template_path': normalized['template_path'],
                    'confidence': confidence,
                    'search_region': normalized['search_region'],
                }]
            normalized['image_targets'] = targets
            logic = _clean_text(normalized.get('image_logic', 'any')).lower()
            normalized['image_logic'] = logic if logic in {'any', 'all'} else 'any'
        elif condition_type == 'pixel_color':
            expected_color = _clean_text(normalized.get('expected_color', '#000000')) or '#000000'
            if not expected_color.startswith('#'):
                expected_color = f"#{expected_color}"

            normalized['px_x'] = _coerce_int(normalized.get('px_x', 0), 0)
            normalized['px_y'] = _coerce_int(normalized.get('px_y', 0), 0)
            normalized['expected_color'] = expected_color.upper()
            normalized['tolerance'] = max(0, min(255, _coerce_int(normalized.get('tolerance', 30), 30)))

        return normalized

    if action_type in ALL_IMAGE_TYPES:
        target = _normalize_vision_target(normalized, default_confidence=0.8)
        normalized['template_path'] = canonicalize_template_path(normalized.get('template_path', ''))
        normalized['confidence'] = get_image_match_confidence(normalized)
        normalized['search_region'] = _normalize_search_region(normalized.get('search_region'))
        normalized['method'] = target['method']
        normalized['scale_range'] = target['scale_range']
        normalized['scale_steps'] = target['scale_steps']
        normalized['use_edges'] = target['use_edges']
        normalized['on_timeout'] = _normalize_timeout_behavior(normalized.get('on_timeout', 'continue'))
        normalized['timeout_label'] = _clean_text(normalized.get('timeout_label', ''))
        normalized['retry_count'] = max(1, _coerce_int(normalized.get('retry_count', 3), 3))
        normalized['retry_delay'] = max(0.0, _coerce_float(normalized.get('retry_delay', 1.0), 1.0))

        if action_type != 'image_anchor':
            normalized['relative_mode'] = _coerce_bool(normalized.get('relative_mode', False), False)

        if action_type == 'image_click':
            button = _clean_text(normalized.get('button', 'left')).lower() or 'left'
            normalized['click_offset_x'] = _coerce_int(normalized.get('click_offset_x', 0), 0)
            normalized['click_offset_y'] = _coerce_int(normalized.get('click_offset_y', 0), 0)
            normalized['timeout'] = max(0.0, _coerce_float(normalized.get('timeout', 5.0), 5.0))
            normalized['button'] = button if button in _VALID_MOUSE_BUTTONS else 'left'
            normalized['hold_duration'] = _normalize_hold_duration(normalized)
            normalized['repeat_on_appearance'] = _coerce_bool(
                normalized.get('repeat_on_appearance', False), False
            )
            normalized['monitor_until_stopped'] = _coerce_bool(
                normalized.get('monitor_until_stopped', False), False
            )
            normalized['monitor_duration'] = max(
                0.0, _coerce_float(normalized.get('monitor_duration', 0.0), 0.0)
            )
            normalized['poll_interval'] = max(
                0.05, _coerce_float(normalized.get('poll_interval', 0.2), 0.2)
            )
        elif action_type == 'image_wait':
            normalized['timeout'] = max(0.0, _coerce_float(normalized.get('timeout', 30.0), 30.0))
        elif action_type == 'image_key':
            normalized['timeout'] = max(0.0, _coerce_float(normalized.get('timeout', 5.0), 5.0))
            normalized['key'] = _clean_text(normalized.get('key', ''))
            normalized['hold_duration'] = _normalize_hold_duration(normalized)
        elif action_type == 'image_anchor':
            scope = _clean_text(normalized.get('scope', 'until_next')).lower() or 'until_next'
            normalized['timeout'] = max(0.0, _coerce_float(normalized.get('timeout', 5.0), 5.0))
            normalized['original_x'] = _coerce_int(normalized.get('original_x', 0), 0)
            normalized['original_y'] = _coerce_int(normalized.get('original_y', 0), 0)
            normalized['scope'] = scope if scope in _VALID_ANCHOR_SCOPES else 'until_next'
            normalized['scope_count'] = max(0, _coerce_int(normalized.get('scope_count', 0), 0))

        return normalized

    if action_type in ALL_VISION_TYPES:
        target = _normalize_vision_target(normalized)
        normalized['target'] = target
        # Keep flat aliases for older editor surfaces and validation messages.
        normalized['template_path'] = target['template_path']
        normalized['confidence'] = target['confidence']
        normalized['threshold'] = target['threshold']
        normalized['search_region'] = target['search_region']
        normalized['method'] = target['method']
        normalized['scale_range'] = target['scale_range']
        normalized['scale_steps'] = target['scale_steps']
        normalized['use_edges'] = target['use_edges']
        normalized['condition'] = _clean_text(normalized.get('condition', 'visible')).lower() or 'visible'
        if normalized['condition'] not in _VALID_VISION_CONDITIONS:
            normalized['condition'] = 'visible'

        normalized['timeout'] = max(0.0, _coerce_float(normalized.get('timeout', 0.0), 0.0))
        normalized['on_timeout'] = _normalize_timeout_behavior(normalized.get('on_timeout', 'continue'))
        normalized['timeout_label'] = _clean_text(normalized.get('timeout_label', ''))
        normalized['retry_count'] = max(1, _coerce_int(normalized.get('retry_count', 3), 3))
        normalized['retry_delay'] = max(0.0, _coerce_float(normalized.get('retry_delay', 1.0), 1.0))

        if action_type == 'vision_click':
            target_source = _clean_text(normalized.get('target_source', 'search')).lower()
            normalized['target_source'] = target_source if target_source in {'search', 'if_match'} else 'search'
            button = _clean_text(normalized.get('button', 'left')).lower() or 'left'
            normalized['click_offset_x'] = _coerce_int(normalized.get('click_offset_x', 0), 0)
            normalized['click_offset_y'] = _coerce_int(normalized.get('click_offset_y', 0), 0)
            normalized['button'] = button if button in _VALID_MOUSE_BUTTONS else 'left'
            normalized['hold_duration'] = _normalize_hold_duration(normalized)
            normalized['repeat_on_appearance'] = _coerce_bool(
                normalized.get('repeat_on_appearance', False), False
            )
            normalized['monitor_until_stopped'] = _coerce_bool(
                normalized.get('monitor_until_stopped', False), False
            )
            normalized['monitor_duration'] = max(
                0.0, _coerce_float(normalized.get('monitor_duration', 0.0), 0.0)
            )
            normalized['poll_interval'] = max(
                0.05, _coerce_float(normalized.get('poll_interval', 0.2), 0.2)
            )
            normalized['condition'] = 'visible'
            if normalized['timeout'] == 0.0:
                normalized['timeout'] = 5.0
        elif action_type == 'vision_wait':
            # 0 = wait forever: the player passes zero_timeout_means_forever=True
            # for vision_wait, and the blocks editor exposes "0 = ∞" explicitly,
            # so a user-chosen 0 must survive normalization untouched.
            pass
        elif action_type == 'vision_if':
            raw_targets = normalized.get('image_targets', [])
            targets = []
            if isinstance(raw_targets, list):
                for raw_target in raw_targets:
                    if not isinstance(raw_target, dict):
                        continue
                    target = _normalize_vision_target({'target': raw_target})
                    if target['template_path']:
                        targets.append(target)
            if not targets and normalized['target']['template_path']:
                targets = [copy.deepcopy(normalized['target'])]
            normalized['image_targets'] = targets
            logic = _clean_text(normalized.get('image_logic', 'any')).lower()
            normalized['image_logic'] = logic if logic in {'any', 'all'} else 'any'
            for branch in ('then', 'else'):
                normalized[f'{branch}_block_start_index'] = _normalize_action_index(normalized.get(f'{branch}_block_start_index', -1))
                normalized[f'{branch}_block_start_timestamp'] = _normalize_action_timestamp(normalized.get(f'{branch}_block_start_timestamp'))
                normalized[f'{branch}_block_end_index'] = _normalize_action_index(normalized.get(f'{branch}_block_end_index', -1))
                normalized[f'{branch}_block_end_timestamp'] = _normalize_action_timestamp(normalized.get(f'{branch}_block_end_timestamp'))
                normalized[f'{branch}_block_excluded'] = _normalize_action_references(normalized.get(f'{branch}_block_excluded', []))
            normalized['true_label'] = _clean_text(normalized.get('true_label', ''))
            normalized['false_label'] = _clean_text(normalized.get('false_label', ''))
            normalized['true_behavior'] = _normalize_vision_behavior(normalized.get('true_behavior', 'continue'))
            normalized['false_behavior'] = _normalize_vision_behavior(normalized.get('false_behavior', 'continue'))
            normalized['skip_count'] = max(0, _coerce_int(normalized.get('skip_count', 1), 1))
            normalized['repeat_limit'] = _normalize_repeat_limit(normalized.get('repeat_limit', 1), 1)
            for prefix in ('true', 'false'):
                normalized[f'{prefix}_skip_count'] = max(
                    1,
                    _coerce_int(normalized.get(f'{prefix}_skip_count', normalized['skip_count'] or 1), 1),
                )
                normalized[f'{prefix}_action_index'] = _normalize_action_index(normalized.get(f'{prefix}_action_index', -1))
                normalized[f'{prefix}_action_timestamp'] = _normalize_action_timestamp(normalized.get(f'{prefix}_action_timestamp'))
                normalized[f'{prefix}_range_start_index'] = _normalize_action_index(normalized.get(f'{prefix}_range_start_index', -1))
                normalized[f'{prefix}_range_start_timestamp'] = _normalize_action_timestamp(normalized.get(f'{prefix}_range_start_timestamp'))
                normalized[f'{prefix}_range_end_index'] = _normalize_action_index(normalized.get(f'{prefix}_range_end_index', -1))
                normalized[f'{prefix}_range_end_timestamp'] = _normalize_action_timestamp(normalized.get(f'{prefix}_range_end_timestamp'))
                normalized[f'{prefix}_range_excluded'] = _normalize_action_references(normalized.get(f'{prefix}_range_excluded', []))
        elif action_type == 'vision_until':
            normalized['loop_label'] = _clean_text(normalized.get('loop_label', ''))
            normalized['done_label'] = _clean_text(normalized.get('done_label', ''))
            normalized['repeat_behavior'] = _normalize_vision_repeat_behavior(normalized.get('repeat_behavior', 'jump_to_action'))
            normalized['repeat_offset'] = max(1, _coerce_int(normalized.get('repeat_offset', 1), 1))
            normalized['done_behavior'] = _normalize_vision_behavior(normalized.get('done_behavior', 'continue'))
            normalized['repeat_limit'] = _normalize_repeat_limit(normalized.get('repeat_limit', 1), 1)
            normalized['repeat_action_index'] = _normalize_action_index(normalized.get('repeat_action_index', -1))
            normalized['repeat_action_timestamp'] = _normalize_action_timestamp(normalized.get('repeat_action_timestamp'))
            normalized['repeat_range_start_index'] = _normalize_action_index(normalized.get('repeat_range_start_index', -1))
            normalized['repeat_range_start_timestamp'] = _normalize_action_timestamp(normalized.get('repeat_range_start_timestamp'))
            normalized['repeat_range_end_index'] = _normalize_action_index(normalized.get('repeat_range_end_index', -1))
            normalized['repeat_range_end_timestamp'] = _normalize_action_timestamp(normalized.get('repeat_range_end_timestamp'))
            normalized['repeat_range_excluded'] = _normalize_action_references(normalized.get('repeat_range_excluded', []))
            normalized['done_action_index'] = _normalize_action_index(normalized.get('done_action_index', -1))
            normalized['done_action_timestamp'] = _normalize_action_timestamp(normalized.get('done_action_timestamp'))
            normalized['done_range_start_index'] = _normalize_action_index(normalized.get('done_range_start_index', -1))
            normalized['done_range_start_timestamp'] = _normalize_action_timestamp(normalized.get('done_range_start_timestamp'))
            normalized['done_range_end_index'] = _normalize_action_index(normalized.get('done_range_end_index', -1))
            normalized['done_range_end_timestamp'] = _normalize_action_timestamp(normalized.get('done_range_end_timestamp'))
            normalized['done_range_excluded'] = _normalize_action_references(normalized.get('done_range_excluded', []))
            normalized['done_skip_count'] = max(1, _coerce_int(normalized.get('done_skip_count', 1), 1))
        elif action_type == 'vision_anchor':
            scope = _clean_text(normalized.get('scope', 'until_next')).lower() or 'until_next'
            normalized['condition'] = 'visible'
            normalized['timeout'] = normalized['timeout'] or 5.0
            normalized['original_x'] = _coerce_int(normalized.get('original_x', 0), 0)
            normalized['original_y'] = _coerce_int(normalized.get('original_y', 0), 0)
            normalized['scope'] = scope if scope in _VALID_ANCHOR_SCOPES else 'until_next'
            normalized['scope_count'] = max(0, _coerce_int(normalized.get('scope_count', 0), 0))
            normalized['repeat_limit'] = _normalize_repeat_limit(normalized.get('repeat_limit', 1), 1)
            normalized['anchor_range_start_index'] = _normalize_action_index(normalized.get('anchor_range_start_index', -1))
            normalized['anchor_range_start_timestamp'] = _normalize_action_timestamp(normalized.get('anchor_range_start_timestamp'))
            normalized['anchor_range_end_index'] = _normalize_action_index(normalized.get('anchor_range_end_index', -1))
            normalized['anchor_range_end_timestamp'] = _normalize_action_timestamp(normalized.get('anchor_range_end_timestamp'))
            normalized['anchor_range_excluded'] = _normalize_action_references(normalized.get('anchor_range_excluded', []))

        return normalized

    return normalized


class Action:
    """
    Represents an individual action in the macro (click, keypress, move, etc.)
    
    Attributes:
        type (str): Action type ('click', 'press', 'move', 'release', 'key_release', 'scroll')
        timestamp (float): Execution time in seconds (>= 0)
        data (dict): Action-specific data (coordinates, keys, buttons, etc.)
    """
    
    def __init__(self, action_type: str, timestamp: float, **kwargs: Any):
        """
        Initialize an action
        
        Args:
            action_type: Action type (must be in VALID_ACTION_TYPES)
            timestamp: Execution time (>= 0)
            **kwargs: Additional data (x, y, button, key, etc.)
            
        Raises:
            ValueError: If action_type is invalid or timestamp is negative
            TypeError: If parameter types are incorrect
        """
        # Validate action_type
        if not isinstance(action_type, str):
            raise TypeError(f"action_type must be str, got {type(action_type).__name__}")
        
        if action_type not in VALID_ACTION_TYPES:
            raise ValueError(
                f"Invalid action_type: '{action_type}'. "
                f"Must be one of: {', '.join(sorted(VALID_ACTION_TYPES))}"
            )
        
        # Validate timestamp
        if not isinstance(timestamp, (int, float)):
            raise TypeError(f"timestamp must be numeric, got {type(timestamp).__name__}")
        
        if timestamp < 0:
            raise ValueError(f"timestamp must be >= 0, got {timestamp}")
        
        # Validate data is dict-like
        if not all(isinstance(k, str) for k in kwargs.keys()):
            raise TypeError("All data keys must be strings")
        
        self.type = action_type
        self.timestamp = float(timestamp)
        self.data = _normalize_action_data(action_type, kwargs)
    
    def to_dict(self) -> Dict[str, Any]:
        """
        Serialize the action to a dictionary
        
        Returns:
            Dict with 'type', 'timestamp', and 'data'
        """
        return {
            "type": self.type,
            "timestamp": self.timestamp,
            "data": self.data
        }

    def clone(self) -> 'Action':
        """Create an independent action copy for editor history/clipboard.

        Re-running the full constructor normalization for every action is
        unnecessarily expensive when the source is already a validated
        ``Action``.  Keep the scalar fields and deep-copy only the mutable
        payload so large undo snapshots do not stall the UI.
        """
        cloned = object.__new__(type(self))
        cloned.type = self.type
        cloned.timestamp = self.timestamp
        cloned.data = copy.deepcopy(self.data)
        return cloned
    
    @staticmethod
    def from_dict(d: Dict[str, Any]) -> 'Action':
        """
        Deserialize an action from a dictionary with validation
        
        Args:
            d: Dictionary with action data (must contain 'type', 'timestamp', and 'data')
            
        Returns:
            Action instance
            
        Raises:
            ValueError: If the dictionary is invalid or the data is corrupted
            TypeError: If types are incorrect
        """
        # Validate input is dict
        if not isinstance(d, dict):
            raise TypeError(f"Input must be dict, got {type(d).__name__}")
        
        # Validate required keys
        required_keys = {'type', 'timestamp', 'data'}
        missing_keys = required_keys - set(d.keys())
        if missing_keys:
            raise ValueError(f"Missing required keys: {', '.join(sorted(missing_keys))}")
        
        # Extract and validate data
        action_type = d['type']
        timestamp = d['timestamp']
        data = d['data']
        
        # Validate data is dict
        if not isinstance(data, dict):
            raise TypeError(f"data must be dict, got {type(data).__name__}")
        
        try:
            return Action(action_type, timestamp, **data)
        except (ValueError, TypeError) as e:
            logger.error(f"Failed to create Action from dict: {e}")
            raise ValueError(f"Invalid action data: {e}") from e
    
    def __repr__(self) -> str:
        return f"Action(type={self.type}, timestamp={self.timestamp:.3f}, data={self.data})"
    
    def __eq__(self, other) -> bool:
        """Compare two actions."""
        if not isinstance(other, Action):
            return False
        return (
            self.type == other.type and
            abs(self.timestamp - other.timestamp) < 0.001 and
            self.data == other.data
        )


def _is_valid_label_name(label_name: str) -> bool:
    return bool(label_name) and all(c.isalnum() or c == '_' for c in label_name)


def _is_valid_variable_name(variable_name: str) -> bool:
    return _is_valid_label_name(variable_name)


def _is_valid_probability(value: Any) -> bool:
    try:
        probability = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(probability) and 0.0 <= probability <= 1.0


def _is_valid_hex_color(value: Any) -> bool:
    color_text = _clean_text(value)
    if color_text.startswith('#'):
        color_text = color_text[1:]
    return len(color_text) == 6 and all(c in '0123456789abcdefABCDEF' for c in color_text)


def _append_template_issue(issues: List[str], prefix: str, template_path: Any):
    canonical_path = canonicalize_template_path(template_path)
    if not canonical_path:
        issues.append(f"{prefix} is missing template_path")
        return

    if resolve_template_path(canonical_path) is None:
        issues.append(f"{prefix} references missing template '{canonical_path}'")


def _append_vision_target_issues(issues: List[str], prefix: str, data: Dict[str, Any]):
    raw_targets = data.get('image_targets')
    group = [t for t in raw_targets if isinstance(t, dict)] if isinstance(raw_targets, list) else []
    if group:
        # A vision_if group replaces the singular target; validate each
        # member and keep the singular validation as a fallback only.
        for target_index, image_target in enumerate(group, 1):
            _append_vision_target_issues(
                issues, f"{prefix} image target #{target_index}", {'target': image_target}
            )
        return

    target = data.get('target') if isinstance(data.get('target'), dict) else data
    _append_template_issue(issues, prefix, target.get('template_path', data.get('template_path', '')))

    raw_confidence = target.get('confidence', data.get('confidence', data.get('threshold', 0.88)))
    if not _is_valid_probability(raw_confidence):
        issues.append(f"{prefix} has invalid confidence '{raw_confidence}'")

    method = _clean_text(target.get('method', data.get('method', 'template'))).lower() or 'template'
    if method not in _VALID_VISION_METHODS:
        issues.append(f"{prefix} uses unsupported method '{method}'")

    search_region = target.get('search_region', data.get('search_region'))
    if search_region not in (None, '') and _normalize_search_region(search_region) is None:
        issues.append(f"{prefix} has an invalid search_region")


def _has_action_reference(data: Dict[str, Any], prefix: str) -> bool:
    return (
        _normalize_action_index(data.get(f'{prefix}_action_index', -1)) >= 0
        or _normalize_action_timestamp(data.get(f'{prefix}_action_timestamp')) is not None
    )


def _has_range_reference(data: Dict[str, Any], prefix: str) -> bool:
    return (
        _normalize_action_index(data.get(f'{prefix}_range_end_index', -1)) >= 0
        or _normalize_action_timestamp(data.get(f'{prefix}_range_end_timestamp')) is not None
    )


def _normalize_repeat_limit(value: Any, default: int = 1) -> int:
    return max(1, _coerce_int(value, default))


def collect_action_validation_issues(actions: Iterable[Action]) -> List[str]:
    """Collect high-value flow/image issues that should be surfaced before runtime."""
    action_list = list(actions)
    issues: List[str] = []
    labels: Dict[str, int] = {}

    for index, action in enumerate(action_list):
        if not isinstance(action, Action):
            issues.append(f"Action #{index + 1} is not a valid Action instance")
            continue

        if action.type == 'label':
            label_name = _clean_text(action.data.get('label_name', ''))
            if not label_name:
                issues.append(f"Label at action #{index + 1} is missing a name")
                continue

            if not _is_valid_label_name(label_name):
                issues.append(
                    f"Label '{label_name}' at action #{index + 1} must use only letters, numbers, or underscores"
                )

            if label_name in labels:
                issues.append(
                    f"Duplicate label '{label_name}' at actions #{labels[label_name] + 1} and #{index + 1}"
                )
            else:
                labels[label_name] = index

    for index, action in enumerate(action_list):
        if not isinstance(action, Action):
            continue

        data = action.data if isinstance(action.data, dict) else {}

        if action.type == 'jump':
            target_label = _clean_text(data.get('target_label', ''))
            if not target_label:
                issues.append(f"Jump at action #{index + 1} is missing target_label")
            elif target_label not in labels:
                issues.append(f"Jump at action #{index + 1} targets missing label '{target_label}'")

        elif action.type == 'if_condition':
            condition_type = _clean_text(data.get('condition_type', 'variable')) or 'variable'
            true_label = _clean_text(data.get('true_label', ''))
            false_label = _clean_text(data.get('false_label', ''))

            if not true_label and not false_label:
                issues.append(f"Condition at action #{index + 1} has no true_label or false_label target")

            for field_name, label_name in (('true_label', true_label), ('false_label', false_label)):
                if label_name and label_name not in labels:
                    issues.append(
                        f"Condition at action #{index + 1} {field_name} targets missing label '{label_name}'"
                    )

            if condition_type == 'variable':
                variable_name = _clean_text(data.get('variable_name', ''))
                operator = _clean_text(data.get('operator', '==')) or '=='
                if not variable_name:
                    issues.append(f"Variable condition at action #{index + 1} is missing variable_name")
                if operator not in _VALID_VARIABLE_OPERATORS:
                    issues.append(
                        f"Variable condition at action #{index + 1} uses unsupported operator '{operator}'"
                    )
            elif condition_type == 'image_found':
                image_targets = data.get('image_targets')
                if not isinstance(image_targets, list) or not image_targets:
                    image_targets = [{'template_path': data.get('template_path', ''),
                                      'confidence': data.get('confidence', data.get('threshold', 0.8)),
                                      'search_region': data.get('search_region')}]
                for target_index, target in enumerate(image_targets, 1):
                    if not isinstance(target, dict):
                        issues.append(f"Image condition at action #{index + 1} target #{target_index} is invalid")
                        continue
                    prefix = f"Image condition at action #{index + 1} target #{target_index}"
                    _append_template_issue(issues, prefix, target.get('template_path', ''))
                    if not _is_valid_probability(target.get('confidence', data.get('confidence', 0.8))):
                        issues.append(f"{prefix} has invalid confidence")
                    region = target.get('search_region', data.get('search_region'))
                    if region not in (None, '') and _normalize_search_region(region) is None:
                        issues.append(f"{prefix} has an invalid search_region")
            elif condition_type == 'pixel_color':
                if not _is_valid_hex_color(data.get('expected_color', '')):
                    issues.append(f"Pixel condition at action #{index + 1} has invalid expected_color")
            else:
                issues.append(
                    f"Condition at action #{index + 1} uses unsupported condition_type '{condition_type}'"
                )

        elif action.type == 'set_variable':
            variable_name = _clean_text(data.get('variable_name', ''))
            if not variable_name:
                issues.append(f"set_variable at action #{index + 1} is missing variable_name")
            elif not _is_valid_variable_name(variable_name):
                issues.append(
                    f"set_variable at action #{index + 1} uses invalid variable_name '{variable_name}'"
                )

        elif action.type == 'increment_variable':
            variable_name = _clean_text(data.get('variable_name', ''))
            if not variable_name:
                issues.append(f"increment_variable at action #{index + 1} is missing variable_name")
            elif not _is_valid_variable_name(variable_name):
                issues.append(
                    f"increment_variable at action #{index + 1} uses invalid variable_name '{variable_name}'"
                )

        if action.type in ALL_IMAGE_TYPES:
            _append_template_issue(issues, f"{action.type} at action #{index + 1}", data.get('template_path', ''))

            if not _is_valid_probability(data.get('confidence', 0.8)):
                issues.append(f"{action.type} at action #{index + 1} has invalid confidence '{data.get('confidence')}'")

            if data.get('search_region') not in (None, '') and _normalize_search_region(data.get('search_region')) is None:
                issues.append(f"{action.type} at action #{index + 1} has an invalid search_region")

            on_timeout = _clean_text(data.get('on_timeout', 'continue')).lower() or 'continue'
            if on_timeout not in _VALID_TIMEOUT_BEHAVIORS:
                issues.append(
                    f"{action.type} at action #{index + 1} uses unsupported on_timeout '{on_timeout}'"
                )
            elif on_timeout == 'jump':
                timeout_label = _clean_text(data.get('timeout_label', ''))
                if not timeout_label:
                    issues.append(f"{action.type} at action #{index + 1} is missing timeout_label for jump recovery")
                elif timeout_label not in labels:
                    issues.append(
                        f"{action.type} at action #{index + 1} timeout_label targets missing label '{timeout_label}'"
                    )

            if action.type == 'image_click':
                button = _clean_text(data.get('button', 'left')).lower() or 'left'
                if button not in _VALID_MOUSE_BUTTONS:
                    issues.append(f"image_click at action #{index + 1} uses unsupported button '{button}'")

            elif action.type == 'image_key':
                if not _clean_text(data.get('key', '')):
                    issues.append(f"image_key at action #{index + 1} is missing a key")

            elif action.type == 'image_anchor':
                scope = _clean_text(data.get('scope', 'until_next')).lower() or 'until_next'
                if scope not in _VALID_ANCHOR_SCOPES:
                    issues.append(f"image_anchor at action #{index + 1} uses unsupported scope '{scope}'")
                elif scope == 'count':
                    try:
                        scope_count = int(data.get('scope_count', 0))
                    except (TypeError, ValueError):
                        scope_count = 0
                    if scope_count <= 0:
                        issues.append(f"image_anchor at action #{index + 1} requires scope_count > 0 when scope='count'")

        if action.type in ALL_VISION_TYPES:
            prefix = f"{action.type} at action #{index + 1}"
            if action.type == 'vision_click' and data.get('target_source') == 'if_match':
                target = data.get('target') if isinstance(data.get('target'), dict) else data
                confidence = target.get('confidence', data.get('confidence', 0.88))
                if not _is_valid_probability(confidence):
                    issues.append(f"{prefix} has invalid confidence '{confidence}'")
                method = _clean_text(target.get('method', data.get('method', 'template'))).lower() or 'template'
                if method not in _VALID_VISION_METHODS:
                    issues.append(f"{prefix} uses unsupported method '{method}'")
            else:
                _append_vision_target_issues(issues, prefix, data)

            condition = _clean_text(data.get('condition', 'visible')).lower() or 'visible'
            if condition not in _VALID_VISION_CONDITIONS:
                issues.append(f"{prefix} uses unsupported condition '{condition}'")

            on_timeout = _clean_text(data.get('on_timeout', 'continue')).lower() or 'continue'
            if on_timeout not in _VALID_TIMEOUT_BEHAVIORS:
                issues.append(f"{prefix} uses unsupported on_timeout '{on_timeout}'")
            elif on_timeout == 'jump':
                timeout_label = _clean_text(data.get('timeout_label', ''))
                if not timeout_label:
                    issues.append(f"{prefix} is missing timeout_label for jump recovery")
                elif timeout_label not in labels:
                    issues.append(f"{prefix} timeout_label targets missing label '{timeout_label}'")

            if action.type == 'vision_click':
                button = _clean_text(data.get('button', 'left')).lower() or 'left'
                if button not in _VALID_MOUSE_BUTTONS:
                    issues.append(f"{prefix} uses unsupported button '{button}'")
            elif action.type == 'vision_if':
                true_label = _clean_text(data.get('true_label', ''))
                false_label = _clean_text(data.get('false_label', ''))
                true_behavior = _clean_text(data.get('true_behavior', 'continue')).lower() or 'continue'
                false_behavior = _clean_text(data.get('false_behavior', 'continue')).lower() or 'continue'
                if true_behavior not in _VALID_VISION_BEHAVIORS:
                    issues.append(f"{prefix} uses unsupported true_behavior '{true_behavior}'")
                if false_behavior not in _VALID_VISION_BEHAVIORS:
                    issues.append(f"{prefix} uses unsupported false_behavior '{false_behavior}'")
                for branch_name, behavior in (('true', true_behavior), ('false', false_behavior)):
                    if behavior == 'jump_to_action' and not _has_action_reference(data, branch_name):
                        issues.append(f"{prefix} {branch_name}_behavior is missing an action target")
                    if behavior == 'skip_selection' and not _has_range_reference(data, branch_name):
                        issues.append(f"{prefix} {branch_name}_behavior is missing a selected range")
                for block_name in ('then', 'else'):
                    start_index = _normalize_action_index(data.get(f'{block_name}_block_start_index', -1))
                    end_index = _normalize_action_index(data.get(f'{block_name}_block_end_index', -1))
                    start_time = _normalize_action_timestamp(data.get(f'{block_name}_block_start_timestamp'))
                    end_time = _normalize_action_timestamp(data.get(f'{block_name}_block_end_timestamp'))
                    if (start_index >= 0 or start_time is not None) != (end_index >= 0 or end_time is not None):
                        issues.append(f"{prefix} has an incomplete {block_name} block range")
                    if start_index >= 0 and start_index <= index:
                        issues.append(f"{prefix} {block_name} block must follow the IF action")
                has_block = any(
                    _normalize_action_index(data.get(f'{block_name}_block_start_index', -1)) >= 0
                    or _normalize_action_timestamp(data.get(f'{block_name}_block_start_timestamp')) is not None
                    for block_name in ('then', 'else')
                )
                if (
                    not has_block
                    and not true_label and not false_label
                    and true_behavior == 'continue'
                    and false_behavior == 'continue'
                ):
                    issues.append(f"{prefix} has no visible effect")
                for field_name, label_name in (('true_label', true_label), ('false_label', false_label)):
                    if label_name and label_name not in labels:
                        issues.append(f"{prefix} {field_name} targets missing label '{label_name}'")
            elif action.type == 'vision_until':
                loop_label = _clean_text(data.get('loop_label', ''))
                done_label = _clean_text(data.get('done_label', ''))
                repeat_behavior = _clean_text(data.get('repeat_behavior', 'jump_to_action')).lower() or 'jump_to_action'
                done_behavior = _clean_text(data.get('done_behavior', 'continue')).lower() or 'continue'
                if repeat_behavior not in _VALID_VISION_REPEAT_BEHAVIORS:
                    issues.append(f"{prefix} uses unsupported repeat_behavior '{repeat_behavior}'")
                if done_behavior not in _VALID_VISION_BEHAVIORS:
                    issues.append(f"{prefix} uses unsupported done_behavior '{done_behavior}'")
                if repeat_behavior == 'jump_to_action' and not _has_action_reference(data, 'repeat'):
                    issues.append(f"{prefix} repeat_behavior is missing an action target")
                if done_behavior == 'jump_to_action' and not _has_action_reference(data, 'done'):
                    issues.append(f"{prefix} done_behavior is missing an action target")
                if done_behavior == 'skip_selection' and not _has_range_reference(data, 'done'):
                    issues.append(f"{prefix} done_behavior is missing a selected range")
                if loop_label and loop_label not in labels:
                    issues.append(f"{prefix} loop_label targets missing label '{loop_label}'")
                if done_label and done_label not in labels:
                    issues.append(f"{prefix} done_label targets missing label '{done_label}'")
            elif action.type == 'vision_anchor':
                scope = _clean_text(data.get('scope', 'until_next')).lower() or 'until_next'
                if scope not in _VALID_ANCHOR_SCOPES:
                    issues.append(f"{prefix} uses unsupported scope '{scope}'")
                elif scope == 'count':
                    try:
                        scope_count = int(data.get('scope_count', 0))
                    except (TypeError, ValueError):
                        scope_count = 0
                    if scope_count <= 0:
                        issues.append(f"{prefix} requires scope_count > 0 when scope='count'")
                if (
                    _normalize_action_index(data.get('anchor_range_start_index', -1)) < 0
                    and _normalize_action_timestamp(data.get('anchor_range_start_timestamp')) is None
                ):
                    issues.append(f"{prefix} is missing a selected range start")
                if not _has_range_reference(data, 'anchor'):
                    issues.append(f"{prefix} is missing a selected range end")

    return issues


def summarize_validation_issues(issues: Iterable[str], limit: int = 5) -> str:
    """Render validation issues into a concise preview for dialogs and logs."""
    issue_list = [str(issue).strip() for issue in issues if str(issue).strip()]
    if not issue_list:
        return ''

    max_items = max(1, int(limit))
    preview = [f"• {issue}" for issue in issue_list[:max_items]]
    if len(issue_list) > max_items:
        preview.append(f"• ... and {len(issue_list) - max_items} more issue(s)")
    return "\n".join(preview)


def extract_actions_payload(data: Any) -> List[Any]:
    """Extract the raw action list from the current macro payload."""
    if isinstance(data, dict):
        if data.get('format') != MACRO_FORMAT:
            raise ValueError(
                f"Invalid macro file format: expected '{MACRO_FORMAT}' format"
            )

        if data.get('version') != MACRO_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported macro version: expected {MACRO_SCHEMA_VERSION}"
            )

        actions = data.get('actions')
        if isinstance(actions, list):
            return actions

    raise ValueError(
        "Invalid macro file format: expected PyTinyTask macro object with 'actions' list"
    )


def deserialize_actions_payload(data: Any, source: str = "macro file") -> Tuple[List[Action], List[str], int]:
    """Deserialize a macro payload while collecting per-action load errors."""
    action_dicts = extract_actions_payload(data)

    if not action_dicts:
        return [], [], 0

    actions: List[Action] = []
    errors: List[str] = []

    for i, action_dict in enumerate(action_dicts):
        try:
            actions.append(Action.from_dict(action_dict))
        except Exception as e:
            errors.append(f"Action {i}: {e}")
            logger.warning(f"Failed to load action {i} from {source}: {e}")

    return actions, errors, len(action_dicts)


def clone_action(action: Action) -> Action:
    """Create a fully detached clone of an action."""
    if not isinstance(action, Action):
        raise TypeError(f"action must be Action, got {type(action).__name__}")
    return action.clone()


def clone_actions(actions: Iterable[Action]) -> List[Action]:
    """Clone a sequence of actions with deep-copy semantics."""
    return [clone_action(action) for action in actions]


def relative_mouse_path(
    actions: Iterable[Action], *, preserve_anchors: bool = False
) -> List[Action]:
    """Adapt visible nested-Sway mouse paths to its virtual input backend.

    A visible nested game can report host cursor positions even while the game
    itself has locked the pointer. Preserve relative deltas inside those locked
    segments, but reconstruct absolute positions from deltas while the cursor
    is free. This keeps the free cursor on its recorded path if it is moved
    manually during playback. Explicit anchors make repeated plays start from
    the same recorded cursor position.
    """
    converted: List[Action] = []
    previous_position = None
    last_locked_anchor = None
    pointer_locked = False

    def append_delta(timestamp: float, dx: float, dy: float):
        if dx or dy:
            converted.append(Action(
                'mouse_delta', timestamp, dx=dx, dy=dy, game_mode_hybrid=True
            ))

    for action in actions:
        data = copy.deepcopy(action.data if isinstance(action.data, dict) else {})
        if action.type == 'move' and data.get('game_mode_anchor'):
            if preserve_anchors or data.get('pointer_locked'):
                try:
                    previous_position = (int(data['x']), int(data['y']))
                except (KeyError, TypeError, ValueError):
                    previous_position = None
                if data.get('pointer_locked'):
                    pointer_locked = True
                    if previous_position is not None and previous_position == last_locked_anchor:
                        continue
                    last_locked_anchor = previous_position
                else:
                    pointer_locked = False
                    last_locked_anchor = None
                converted.append(Action(action.type, action.timestamp, **data))
                continue
            # A hybrid relative segment still needs its recorded starting
            # position when the target has a free cursor. Keep the anchor as
            # an absolute move; dropping it makes every replay start from the
            # previous replay's ending position (for example 100 -> 200).
            try:
                previous_position = (int(data['x']), int(data['y']))
            except (KeyError, TypeError, ValueError):
                previous_position = None
            data.pop('game_mode_anchor', None)
            data['input_mode'] = 'absolute'
            data['game_mode_hybrid'] = True
            pointer_locked = False
            last_locked_anchor = None
            converted.append(Action(action.type, action.timestamp, **data))
            continue

        if action.type == 'move':
            pointer_locked = False
            last_locked_anchor = None
        if action.type == 'move' and data.get('input_mode') != 'relative':
            try:
                position = (int(data['x']), int(data['y']))
            except (KeyError, TypeError, ValueError):
                continue
            data['input_mode'] = 'absolute'
            data['game_mode_hybrid'] = True
            converted.append(Action(action.type, action.timestamp, **data))
            previous_position = position
            continue

        if action.type in {'click', 'release', 'scroll'} and data.get('input_mode') == 'absolute':
            pointer_locked = False
            last_locked_anchor = None
            try:
                previous_position = (int(data['x']), int(data['y']))
            except (KeyError, TypeError, ValueError):
                pass
            converted.append(Action(action.type, action.timestamp, **data))
            continue

        if action.type in {'click', 'release', 'scroll'} and data.get('input_mode') != 'relative':
            last_locked_anchor = None
            try:
                position = (int(data['x']), int(data['y']))
            except (KeyError, TypeError, ValueError):
                position = None
            if not pointer_locked:
                data['input_mode'] = 'absolute'
                data['game_mode_hybrid'] = True
                converted.append(Action(action.type, action.timestamp, **data))
                if position is not None:
                    previous_position = position
                continue
            if position is not None:
                if previous_position is not None:
                    append_delta(
                        action.timestamp,
                        position[0] - previous_position[0],
                        position[1] - previous_position[1],
                    )
                previous_position = position
            data.pop('x', None)
            data.pop('y', None)
            data['input_mode'] = 'relative'
            data['game_mode_hybrid'] = True
            converted.append(Action(action.type, action.timestamp, **data))
            continue

        if action.type == 'mouse_delta':
            try:
                if previous_position is not None:
                    next_position = (
                        previous_position[0] + float(data.get('dx', 0)),
                        previous_position[1] + float(data.get('dy', 0)),
                    )
                    if not pointer_locked:
                        previous_position = next_position
                        converted.append(Action(
                            'move', action.timestamp,
                            x=int(round(next_position[0])),
                            y=int(round(next_position[1])),
                            game_mode_hybrid=True,
                            input_mode='absolute',
                        ))
                        continue
                    previous_position = next_position
            except (TypeError, ValueError):
                pass
        converted.append(Action(action.type, action.timestamp, **data))

    return converted
