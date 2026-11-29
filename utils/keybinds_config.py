"""
Keybinds Configuration Manager
Manage customizable keyboard shortcuts for the Visual Macro Maker
"""

import json
import os
import logging
from typing import Dict, Optional

logger = logging.getLogger(__name__)


class KeybindsManager:
    """
    Manager for customizable keybinds
    
    Features:
        - Configurable shortcuts per action
        - JSON save/load
        - Conflict validation
        - Default shortcuts
    """
    
    DEFAULT_KEYBINDS = {
        # Basic actions
        "add_click": "a",
        "add_click_mouse": "<Alt-Button-1>",
        "add_drag": "d",
        "add_drag_mouse": "<Alt-Button-3>",
        "add_key": "k",
        "delete": "<Delete>",
        "undo": "<Control-z>",
        "redo": "<Control-y>",
        "copy": "<Control-c>",
        "paste": "<Control-v>",
        "select_all": "<Control-a>",
        "save": "<Control-s>",
        
        # Quick drag click
        "quick_drag_start": "q",  # Press Q to start drag
        "quick_drag_confirm": "w",  # Press W to confirm
        "quick_drag_cancel": "<Escape>",
        
        # Navigation
        "toggle_grid": "g",
        "toggle_snap": "s",
        "toggle_path": "p",
        "zoom_in": "<Control-plus>",
        "zoom_out": "<Control-minus>",
        "zoom_reset": "<Control-0>",
        
        # Window
        "fullscreen": "<F11>",
        "topmost": "<F10>",
        "preview_mode": "v",
        "close": "<Escape>",
        
        # Selection
        "move_up": "<Up>",
        "move_down": "<Down>",
        "duplicate": "<Control-d>",
    }

    SHARED_KEYBIND_ACTIONS = {
        "<Escape>": {"close", "quick_drag_cancel"},
    }

    RESERVED_MOUSE_BINDS = {
        "<Button-1>",
        "<Button-2>",
        "<Button-3>",
    }

    MODIFIER_ORDER = ("Control", "Alt", "Shift")

    KEY_NAME_ALIASES = {
        "ctrl": "Control",
        "control": "Control",
        "alt": "Alt",
        "shift": "Shift",
        "esc": "Escape",
        "escape": "Escape",
        "enter": "Return",
        "return": "Return",
        "tab": "Tab",
        "backspace": "BackSpace",
        "delete": "Delete",
        "up": "Up",
        "down": "Down",
        "left": "Left",
        "right": "Right",
        "space": "space",
        "plus": "plus",
        "minus": "minus",
        "mouseleft": "Button-1",
        "mouseright": "Button-3",
        "mousemiddle": "Button-2",
        "button-1": "Button-1",
        "button-2": "Button-2",
        "button-3": "Button-3",
    }
    
    def __init__(self, config_file: str = "keybinds.json"):
        """
        Initialize the manager
        
        Args:
            config_file: Configuration file name
        """
        self.config_file = config_file
        self.keybinds: Dict[str, str] = self.DEFAULT_KEYBINDS.copy()
        self.load()
    
    def load(self) -> bool:
        """
        Load keybinds from the file
        
        Returns:
            True if loading succeeded
        """
        if not os.path.exists(self.config_file):
            return False
        
        try:
            with open(self.config_file, 'r', encoding='utf-8') as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    # Merge with defaults (add new default keybinds)
                    self.keybinds.update(self._normalize_bindings(loaded))
                else:
                    logger.warning(f"Invalid keybinds file format, expected dict")
                    return False
            return True
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as e:
            logger.error(f"Failed to load keybinds: {e}")
            return False
    
    def save(self) -> bool:
        """
        Save keybinds to the file
        
        Returns:
            True if saving succeeded
        """
        try:
            with open(self.config_file, 'w', encoding='utf-8') as f:
                json.dump(self.keybinds, f, indent=2)
            return True
        except OSError as e:
            logger.error(f"Failed to save keybinds: {e}")
            return False
    
    def get(self, action: str) -> Optional[str]:
        """
        Get the keybind for an action
        
        Args:
            action: Action name
            
        Returns:
            Keybind or None if it does not exist
        """
        return self.keybinds.get(action)

    def clone_bindings(self) -> Dict[str, str]:
        """Return a shallow copy of the current keybinds."""
        return dict(self.keybinds)

    def replace_keybinds(self, keybinds: Dict[str, str]):
        """Replace all current keybinds with a normalized version."""
        self.keybinds = self.DEFAULT_KEYBINDS.copy()
        self.keybinds.update(self._normalize_bindings(keybinds))
    
    def set(self, action: str, keybind: str) -> bool:
        """
        Set the keybind for an action
        
        Args:
            action: Action name
            keybind: New keybind (empty string removes it)
            
        Returns:
            True if it was configured successfully
        """
        normalized = self.normalize_keybind(keybind)
        is_valid, _ = self.validate_binding(action, normalized)
        if not is_valid:
            return False

        self.keybinds[action] = normalized
        return True

    def validate_binding(
        self,
        action: str,
        keybind: str,
        bindings: Optional[Dict[str, str]] = None,
        reserved_bindings: Optional[Dict[str, str]] = None,
    ):
        """
        Validate a keybind against the provided set.

        Returns:
            (bool, message)
        """
        if not action:
            return False, "Invalid action."

        normalized = self.normalize_keybind(keybind)
        if normalized == "":
            return True, ""

        if normalized in self.RESERVED_MOUSE_BINDS:
            return False, f"'{self.format_keybind(normalized)}' is reserved for basic editor interactions. Use modifiers such as Ctrl/Alt/Shift + mouse."

        allowed_shared = self.SHARED_KEYBIND_ACTIONS.get(normalized)
        if allowed_shared and action not in allowed_shared:
            return False, f"'{self.format_keybind(normalized)}' is reserved for close/cancel commands."

        current_bindings = self.keybinds if bindings is None else bindings
        for other_action, other_keybind in current_bindings.items():
            if other_action == action:
                continue

            if self.normalize_keybind(other_keybind) != normalized:
                continue

            if self._is_safe_shared_binding(normalized, {action, other_action}):
                continue

            return False, f"'{self.format_keybind(normalized)}' is already in use by '{other_action}'."

        if reserved_bindings:
            for reserved_action, reserved_keybind in reserved_bindings.items():
                if self.normalize_keybind(reserved_keybind) != normalized:
                    continue

                return False, f"'{self.format_keybind(normalized)}' is reserved for '{reserved_action}'."

        return True, ""
    
    def reset_to_defaults(self):
        """Restore default keybinds"""
        self.keybinds = self.DEFAULT_KEYBINDS.copy()
    
    def get_conflicts(
        self,
        bindings: Optional[Dict[str, str]] = None,
        reserved_bindings: Optional[Dict[str, str]] = None,
    ) -> Dict[str, list]:
        """
        Detect keybind conflicts
        
        Returns:
            Dictionary of keybind -> list of actions
        """
        conflicts = {}
        active_bindings = self.keybinds if bindings is None else bindings

        for action, keybind in active_bindings.items():
            normalized = self.normalize_keybind(keybind)
            if not normalized:
                continue

            conflicts.setdefault(normalized, []).append(action)

        if reserved_bindings:
            for action, keybind in reserved_bindings.items():
                normalized = self.normalize_keybind(keybind)
                if not normalized:
                    continue

                conflicts.setdefault(normalized, []).append(action)

        issues = {}
        for keybind, actions in conflicts.items():
            action_set = set(actions)

            if len(actions) > 1 and not self._is_safe_shared_binding(keybind, action_set):
                issues[keybind] = sorted(actions)
                continue

            if len(actions) == 1:
                allowed_shared = self.SHARED_KEYBIND_ACTIONS.get(keybind)
                if allowed_shared and actions[0] not in allowed_shared:
                    issues[keybind] = actions

        return issues
    
    def format_keybind(self, keybind: str) -> str:
        """
        Format a keybind for friendly display
        
        Args:
            keybind: Raw keybind
            
        Returns:
            Formatted keybind
        """
        normalized = self.normalize_keybind(keybind)
        if not normalized:
            return ""

        formatted = normalized.replace("<", "").replace(">", "")
        formatted = formatted.replace("Control-", "Ctrl+")
        formatted = formatted.replace("Alt-", "Alt+")
        formatted = formatted.replace("Shift-", "Shift+")

        replacements = {
            "Escape": "Esc",
            "Return": "Enter",
            "BackSpace": "Backspace",
            "space": "Space",
            "minus": "-",
            "plus": "+",
            "Button-1": "Mouse Left",
            "Button-2": "Mouse Middle",
            "Button-3": "Mouse Right",
        }

        for old, new in replacements.items():
            formatted = formatted.replace(old, new)

        if len(formatted) == 1:
            formatted = formatted.upper()

        return formatted

    def normalize_keybind(self, keybind: Optional[str]) -> str:
        """Normalize the keybind for consistent comparison/storage."""
        if keybind is None:
            return ""

        normalized = str(keybind).strip()
        if not normalized:
            return ""

        if normalized.startswith("<Key-") and normalized.endswith(">"):
            normalized = f"<{normalized[5:-1]}>"

        if normalized.startswith("<") and normalized.endswith(">"):
            body = normalized[1:-1].strip()
            if not body:
                return ""

            raw_parts = [part for part in body.split("-") if part]
            parts = []
            idx = 0
            while idx < len(raw_parts):
                current = raw_parts[idx]
                if current.lower() == "button" and idx + 1 < len(raw_parts) and raw_parts[idx + 1].isdigit():
                    parts.append(f"button-{raw_parts[idx + 1]}")
                    idx += 2
                    continue
                parts.append(current)
                idx += 1
            modifiers = []
            key_parts = []

            for part in parts:
                canonical = self._canonical_key_name(part)
                if canonical in self.MODIFIER_ORDER:
                    if canonical not in modifiers:
                        modifiers.append(canonical)
                else:
                    key_parts.append(canonical)

            if not key_parts:
                return ""

            ordered_modifiers = [modifier for modifier in self.MODIFIER_ORDER if modifier in modifiers]
            key_name = "-".join(key_parts)
            if ordered_modifiers:
                return f"<{'-'.join(ordered_modifiers + [key_name])}>"
            if self._requires_brackets(key_name):
                return f"<{key_name}>"
            return key_name

        key_name = self._canonical_key_name(normalized)
        if self._requires_brackets(key_name):
            return f"<{key_name}>"
        return key_name

    def parse_keybind(self, event_string: str) -> str:
        """
        Convert a keyboard event to keybind format
        
        Args:
            event_string: Event string (for example: "<Key-a>")
            
        Returns:
            Formatted keybind
        """
        return self.normalize_keybind(event_string)

    def _normalize_bindings(self, bindings: Dict[str, str]) -> Dict[str, str]:
        """Normalize an entire keybind dictionary."""
        return {
            action: self.normalize_keybind(keybind)
            for action, keybind in bindings.items()
        }

    def _canonical_key_name(self, key_name: str) -> str:
        """Convert aliases and capitalization to a canonical name."""
        candidate = str(key_name).strip()
        if not candidate:
            return ""

        alias = self.KEY_NAME_ALIASES.get(candidate.lower())
        if alias:
            return alias

        if len(candidate) == 1:
            return candidate.lower()

        lowered = candidate.lower()
        if lowered.startswith("button-") and lowered[7:].isdigit():
            return f"Button-{lowered[7:]}"

        if candidate.upper().startswith("F") and candidate[1:].isdigit():
            return candidate.upper()

        return candidate

    def _requires_brackets(self, key_name: str) -> bool:
        """Determine whether the key requires the <...> format."""
        return len(key_name) > 1

    def _is_safe_shared_binding(self, keybind: str, actions) -> bool:
        """Return True when a shared shortcut is explicitly allowed."""
        allowed = self.SHARED_KEYBIND_ACTIONS.get(keybind)
        return bool(allowed) and set(actions).issubset(allowed)
