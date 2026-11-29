"""Flow control (labels, jumps, conditions) for Player (Feature 6)."""
import logging

from core.action import get_image_match_confidence

logger = logging.getLogger(__name__)


class FlowControlMixin:
    """Label, jump, and conditional branching during macro playback.
    
    Provides:
    - _build_label_index(): Build label_name → action_index mapping
    - _execute_label(): No-op at runtime
    - _execute_jump(): Jump to a named label
    - _execute_if_condition(): Evaluate condition and jump accordingly
    """

    def _build_label_index(self, actions):
        """Build a dict mapping label_name → action_index for fast lookup.
        
        Called once at start of each loop iteration.
        
        Args:
            actions: List of Action objects
            
        Returns:
            dict: {label_name: action_index}
        """
        index = {}
        for i, action in enumerate(actions):
            if action.type == 'label':
                name = action.data.get('label_name', '')
                if name:
                    if name in index:
                        logger.warning(f"Duplicate label '{name}' at index {i} (first at {index[name]})")
                    index[name] = i
                    logger.debug(f"Label '{name}' at index {i}")
        return index

    def _execute_label(self, action):
        """Labels are no-ops at execution time."""
        pass

    def _execute_jump(self, action, label_index):
        """Return the action index to jump to, or None to continue normally.
        
        Args:
            action: Action with type='jump'
            label_index: dict mapping label names to indices
            
        Returns:
            int or None — target action index, or None if label not found
        """
        target = action.data.get('target_label', '')
        if target in label_index:
            logger.debug(f"Jump to label '{target}' (index {label_index[target]})")
            return label_index[target]
        else:
            logger.warning(f"Jump target label '{target}' not found")
            return None

    def _execute_if_condition(self, action, label_index):
        """Evaluate condition and return jump target index, or None for sequential.
        
        Args:
            action: Action with type='if_condition'
            label_index: dict mapping label names to indices
            
        Returns:
            int or None — the action index to jump to
        """
        data = action.data
        condition_type = data.get('condition_type', 'variable')
        result = False

        if condition_type == 'variable':
            result = self._eval_variable_condition(data)
        elif condition_type == 'image_found':
            result = self._eval_image_condition(data)
        elif condition_type == 'pixel_color':
            result = self._eval_pixel_condition(data)
        else:
            logger.warning(f"Unknown condition_type: {condition_type}")

        logger.debug(f"Condition ({condition_type}) evaluated to {result}")

        # Determine which label to jump to
        if result:
            target = data.get('true_label', '')
        else:
            target = data.get('false_label', '')

        if target:
            if target in label_index:
                logger.debug(f"Condition branch → label '{target}' (index {label_index[target]})")
                return label_index[target]
            logger.warning(f"Condition branch target label '{target}' not found")
        return None  # Continue sequentially

    def _eval_variable_condition(self, data):
        """Evaluate variable comparison condition.
        
        Args:
            data: Action data dict with variable_name, operator, compare_value
            
        Returns:
            bool: Result of the comparison
        """
        var_name = data.get('variable_name', '')
        operator = data.get('operator', '==')
        compare_value = data.get('compare_value', 0)
        
        # Ensure compare_value is numeric
        try:
            compare_value = int(compare_value)
        except (ValueError, TypeError):
            compare_value = 0
        
        current = self._get_variable(var_name, 0)  # From VariablesMixin

        # Comparing a string variable against a numeric operand raises TypeError
        # in Python 3; treat incomparable operands as "condition not met".
        if isinstance(current, str) != isinstance(compare_value, str):
            logger.debug(
                f"Variable condition: {var_name}({current!r}) {operator} {compare_value!r} = False (incomparable types)"
            )
            return False

        ops = {
            '==': lambda a, b: a == b,
            '!=': lambda a, b: a != b,
            '>': lambda a, b: a > b,
            '<': lambda a, b: a < b,
            '>=': lambda a, b: a >= b,
            '<=': lambda a, b: a <= b,
        }
        result = ops.get(operator, lambda a, b: False)(current, compare_value)
        logger.debug(f"Variable condition: {var_name}({current}) {operator} {compare_value} = {result}")
        return result

    def _eval_image_condition(self, data):
        """Check if a template image is visible on screen.
        
        Args:
            data: Action data dict with template_path, confidence/threshold, search_region
            
        Returns:
            bool: True if template found on screen
        """
        if hasattr(self, '_image_matcher') and self._image_matcher and self._image_matcher.is_available():
            raw_targets = data.get('image_targets')
            if not isinstance(raw_targets, list) or not raw_targets:
                raw_targets = [{'template_path': data.get('template_path', ''),
                                'confidence': data.get('confidence', data.get('threshold', 0.8)),
                                'search_region': data.get('search_region')}]
            logic = str(data.get('image_logic', 'any')).lower()
            results = []
            for target in raw_targets:
                if not isinstance(target, dict) or not target.get('template_path'):
                    logger.warning("Image condition contains a target without a template_path")
                    results.append(False)
                    continue
                confidence = get_image_match_confidence(target, default=get_image_match_confidence(data, default=0.8))
                search_region = target.get('search_region', data.get('search_region'))
                if search_region and isinstance(search_region, list):
                    search_region = tuple(search_region)
                try:
                    result = self._image_matcher.find_template_path(
                        target['template_path'], search_region=search_region, confidence=confidence,
                    )
                    found = result is not None
                    results.append(found)
                    logger.debug(
                        "Image condition: template=%r confidence=%.3f search_region=%r found=%s",
                        target['template_path'], confidence, search_region, found,
                    )
                except Exception as e:
                    logger.warning("Image condition evaluation failed for %s: %s", target['template_path'], e)
                    results.append(False)
            if not results:
                logger.warning("Image condition: no templates configured")
                return False
            return all(results) if logic == 'all' else any(results)
        
        logger.warning("Image condition: ImageMatcher not available")
        return False

    def _eval_pixel_condition(self, data):
        """Check if pixel at (x,y) matches expected color within tolerance.
        
        Args:
            data: Action data dict with px_x, px_y, expected_color, tolerance
            
        Returns:
            bool: True if pixel color matches within tolerance
        """
        px_x = data.get('px_x', 0)
        px_y = data.get('px_y', 0)
        expected = data.get('expected_color', '#000000')
        tolerance = data.get('tolerance', 30)

        try:
            px_x = int(px_x)
            px_y = int(px_y)
            tolerance = int(tolerance)
        except (ValueError, TypeError):
            px_x, px_y, tolerance = 0, 0, 30

        # Get pixel color from a screenshot (Wayland has no direct GetPixel)
        try:
            from linuxio import screen
            r, g, b = screen.get_pixel(px_x, px_y)

            # Parse expected hex color
            expected_hex = str(expected).lstrip('#')
            if len(expected_hex) != 6:
                logger.warning(f"Invalid expected_color format: '{expected}'")
                return False
            
            er = int(expected_hex[0:2], 16)
            eg = int(expected_hex[2:4], 16)
            eb = int(expected_hex[4:6], 16)

            # Check within tolerance
            match = (abs(r - er) <= tolerance and
                     abs(g - eg) <= tolerance and
                     abs(b - eb) <= tolerance)
            
            logger.debug(f"Pixel condition: ({px_x},{px_y}) RGB=({r},{g},{b}) vs expected=({er},{eg},{eb}) tol={tolerance} match={match}")
            return match
        except Exception as e:
            logger.warning(f"Pixel condition evaluation failed: {e}")
            return False
