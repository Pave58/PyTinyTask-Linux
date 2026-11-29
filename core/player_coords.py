"""
CoordResolverMixin - Resolves window-relative coordinates to absolute screen coordinates at playback.

Feature 3: Window-Relative Coordinates
"""

import logging

logger = logging.getLogger(__name__)


class CoordResolverMixin:
    """Resolves window-relative coordinates to absolute screen coordinates at playback."""

    def _resolve_coordinates(self, action):
        """Given an action, return resolved (x, y) absolute screen coordinates.

        If action has coord_mode='relative', find the target window and
        convert relative coords back to absolute using the window's current position.
        If coord_mode='absolute' or not set, return (x, y) as-is.

        Args:
            action: An Action instance with data dict containing x, y and optionally
                    coord_mode, rel_window_title, rel_window_class.

        Returns:
            Tuple (x, y) of absolute screen coordinates.
        """
        data = action.data
        x = data.get('x', 0)
        y = data.get('y', 0)

        if data.get('coord_mode') == 'relative':
            title = data.get('rel_window_title', '')
            cls = data.get('rel_window_class', '')
            window = self._find_relative_window(title, cls)
            if window:
                abs_x = x + window['x']  # x + window_left
                abs_y = y + window['y']  # y + window_top
                logger.debug(
                    f"Resolved relative ({x}, {y}) -> absolute ({abs_x}, {abs_y}) "
                    f"via window '{title}' at ({window['x']}, {window['y']})"
                )
                return abs_x, abs_y
            else:
                logger.warning(
                    f"Target window not found (title='{title}', class='{cls}'). "
                    f"Using raw relative coords as absolute fallback."
                )

        return x, y

    def _find_relative_window(self, title, cls):
        """Find a window (KWin, KDE only) by title and/or class name.

        Returns a dict with ``x``, ``y``, ``w``, ``h`` (logical screen coordinates),
        or None when the window (or KWin) is not available.
        """
        from utils.platform_utils import find_window_by_title

        window = find_window_by_title(title, cls)
        if window is None and title:
            window = find_window_by_title(title, "")
        if window is None and cls:
            window = find_window_by_title("", cls)
        return window
