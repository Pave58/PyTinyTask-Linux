"""Macro variable management for Player (Feature 11)."""
import logging

logger = logging.getLogger(__name__)


class VariablesMixin:
    """Variable storage and manipulation during macro playback.
    
    Variables persist across loop iterations but are reset at the start
    of each new play() call. They are the foundation for conditional
    branching (Feature 6) and error recovery (Feature 7).
    """

    def _init_variables(self):
        """Initialize the variable storage. Called from Player.__init__()."""
        self._variables = {}

    def _reset_variables(self):
        """Reset all variables. Called at start of playback (not per-loop)."""
        self._variables.clear()
        logger.debug("Variables reset")

    def _get_variable(self, name, default=0):
        """Get a variable value, returning default if not set.
        
        Args:
            name: Variable name
            default: Default value if variable not set
            
        Returns:
            Variable value or default
        """
        return self._variables.get(name, default)

    def _set_variable(self, name, value):
        """Set a variable to a value.
        
        Args:
            name: Variable name
            value: Value to set
        """
        self._variables[name] = value
        logger.debug(f"Variable '{name}' = {value}")

    def _execute_set_variable(self, action):
        """Execute a set_variable action.
        
        Data fields:
            variable_name (str): Name of the variable
            value (int/str): Value to set
            value_type (str): 'integer' or 'string' (default: 'integer')
        """
        data = action.data
        name = data.get('variable_name', '')
        value = data.get('value', 0)
        value_type = data.get('value_type', 'integer')
        if name:
            if value_type == 'integer':
                try:
                    value = int(value)
                except (ValueError, TypeError):
                    value = 0
            self._set_variable(name, value)

    def _execute_increment_variable(self, action):
        """Execute an increment_variable action.
        
        Data fields:
            variable_name (str): Name of the variable
            delta (int): Amount to add (negative for decrement)
        """
        data = action.data
        name = data.get('variable_name', '')
        delta = data.get('delta', 1)
        if name:
            try:
                delta = int(delta)
            except (ValueError, TypeError):
                delta = 1
            current = self._get_variable(name, 0)
            if not isinstance(current, (int, float)) or isinstance(current, bool):
                logger.warning(
                    f"Cannot increment variable '{name}': stored value {current!r} is not numeric"
                )
                return
            new_value = current + delta
            self._set_variable(name, new_value)
            logger.debug(f"Variable '{name}' = {new_value} (delta {delta:+d})")
