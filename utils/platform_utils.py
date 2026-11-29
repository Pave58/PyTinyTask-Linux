"""Platform helpers (Linux / Wayland).

Replaces the former ``windows_utils`` module and keeps the same function names
so the recorder, player and editors keep working.  Window handles are KWin
window ids (strings) instead of Win32 HWNDs.
"""

from typing import List, Optional, Tuple
import logging

from linuxio import screen as _screen

logger = logging.getLogger(__name__)


def get_virtual_screen_rect() -> Tuple[int, int, int, int]:
    """Return the full virtual desktop rectangle as (left, top, right, bottom)."""
    try:
        return _screen.get_virtual_screen_rect()
    except Exception as e:
        logger.debug(f"Failed to query virtual screen: {e}")
        return 0, 0, 1920, 1080


def get_monitor_rects() -> List[Tuple[int, int, int, int]]:
    """Return one rectangle per connected monitor in virtual desktop coordinates."""
    try:
        return _screen.get_monitor_rects()
    except Exception as e:
        logger.debug(f"Failed to enumerate monitors: {e}")
        return [get_virtual_screen_rect()]


def _clamp_point_to_rect(x: int, y: int, rect: Tuple[int, int, int, int]) -> Tuple[int, int]:
    left, top, right, bottom = rect
    return max(left, min(int(x), right - 1)), max(top, min(int(y), bottom - 1))


def clamp_point_to_monitor_rects(
    x: int,
    y: int,
    rects: Optional[List[Tuple[int, int, int, int]]] = None,
) -> Tuple[int, int]:
    """Clamp a screen point to the nearest real monitor rectangle."""
    try:
        point_x = int(x)
        point_y = int(y)
    except (TypeError, ValueError):
        point_x = 0
        point_y = 0

    monitor_rects = rects if rects is not None else get_monitor_rects()
    valid_rects: List[Tuple[int, int, int, int]] = []
    for rect in monitor_rects or []:
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            continue
        try:
            left, top, right, bottom = [int(value) for value in rect]
        except (TypeError, ValueError):
            continue
        if right <= left or bottom <= top:
            continue
        valid_rects.append((left, top, right, bottom))

    if not valid_rects:
        return clamp_point_to_virtual_screen(point_x, point_y)

    for rect in valid_rects:
        left, top, right, bottom = rect
        if left <= point_x < right and top <= point_y < bottom:
            return point_x, point_y

    horizontal_matches = [rect for rect in valid_rects if rect[0] <= point_x < rect[2]]
    vertical_matches = [rect for rect in valid_rects if rect[1] <= point_y < rect[3]]
    candidates = horizontal_matches or vertical_matches or valid_rects

    best_point = None
    best_score = None
    for rect in candidates:
        clamped_x, clamped_y = _clamp_point_to_rect(point_x, point_y, rect)
        dx = point_x - clamped_x
        dy = point_y - clamped_y
        score = (dx * dx) + (dy * dy)
        if best_score is None or score < best_score:
            best_score = score
            best_point = (clamped_x, clamped_y)

    return best_point if best_point is not None else clamp_point_to_virtual_screen(point_x, point_y)


def clamp_point_to_virtual_screen(x: int, y: int) -> Tuple[int, int]:
    """Clamp a screen point to the virtual desktop bounds."""
    left, top, right, bottom = get_virtual_screen_rect()
    max_x = max(left, right - 1)
    max_y = max(top, bottom - 1)
    return max(left, min(int(x), max_x)), max(top, min(int(y), max_y))


def is_mouse_button_swapped() -> bool:
    """Left-handed button swapping is applied per device by the compositor.

    Our virtual device is not affected by it, so recorded and replayed buttons
    are treated as physical == logical.
    """
    return False


def physical_to_logical_mouse_button(button_name: str) -> str:
    return str(button_name or 'left').lower()


def logical_to_physical_mouse_button(button_name: str) -> str:
    return str(button_name or 'left').lower()


def is_outward_edge_delta(
    point: Optional[Tuple[int, int]], dx: int, dy: int,
    bounds: Optional[Tuple[int, int, int, int]] = None,
) -> bool:
    """Return True when a raw delta only pushes a visible cursor beyond a screen edge."""
    if point is None:
        return False

    left, top, right, bottom = bounds or get_virtual_screen_rect()
    x, y = int(point[0]), int(point[1])
    max_x = right - 1
    max_y = bottom - 1

    return (
        (x <= left and int(dx) < 0)
        or (x >= max_x and int(dx) > 0)
        or (y <= top and int(dy) < 0)
        or (y >= max_y and int(dy) > 0)
    )


def get_window_at_point(x: int, y: int) -> Tuple[str, str, str]:
    """Window lookup by point is not available on Wayland (returns empty)."""
    return "", "", ""


def get_open_windows() -> List[Tuple[str, str]]:
    """List visible windows as ``(window_id, title)`` using the active compositor."""
    try:
        from linuxio import compositor
        bridge = compositor.get_bridge()
        if bridge is None:
            return []
        windows = bridge.windows()
        return sorted(((w["id"], w["title"]) for w in windows if w.get("title")), key=lambda item: item[1])
    except Exception as e:
        logger.debug(f"Failed to enumerate windows: {e}")
        return []


def get_window_rect(window_id: str) -> Optional[Tuple[int, int, int, int]]:
    """Return ``(left, top, right, bottom)`` for a compositor window id."""
    try:
        from linuxio import compositor
        bridge = compositor.get_bridge()
        if bridge is None:
            return None
        for w in bridge.windows():
            if w["id"] == window_id:
                return (w["x"], w["y"], w["x"] + w["w"], w["y"] + w["h"])
    except Exception as e:
        logger.debug(f"Failed to query window rect: {e}")
    return None


def find_window_by_title(title: str = "", cls: str = "") -> Optional[dict]:
    """Find a compositor window by exact title and/or class."""
    try:
        from linuxio import compositor
        bridge = compositor.get_bridge()
        if bridge is None:
            return None
        windows = bridge.windows()
    except Exception:
        return None
    for w in windows:
        if (not title or w["title"] == title) and (not cls or w["cls"] == cls):
            return w
    return None


def get_scan_code(vk: int) -> int:
    """Hardware (set-1) scan code for a Windows virtual-key code, 0 if unknown."""
    try:
        from linuxio import system
        return system.vk_to_scan(int(vk))
    except Exception as e:
        logger.debug(f"Failed to get scan code for VK {vk}: {e}")
        return 0


def get_cursor_position() -> Optional[Tuple[int, int]]:
    """Current cursor position in logical coordinates (None when unknown)."""
    try:
        from linuxio import system
        return system.cursor_position()
    except Exception:
        return None


def maximize_window(win) -> None:
    """Maximize a Tk window (Linux uses the ``-zoomed`` attribute)."""
    try:
        win.attributes('-zoomed', True)
        return
    except Exception:
        pass
    try:
        win.state('zoomed')
    except Exception:
        logger.debug("Failed to maximize window", exc_info=True)


def is_window_maximized(win) -> bool:
    try:
        return bool(win.attributes('-zoomed'))
    except Exception:
        try:
            return win.state() == 'zoomed'
        except Exception:
            return False


def window_id_at_point(x: int, y: int) -> Optional[str]:
    """Best-effort: smallest visible normal window containing a screen point."""
    try:
        from linuxio import compositor
        bridge = compositor.get_bridge()
        if bridge is None:
            return None
        best = None
        for w in bridge.windows():
            if w["x"] <= x < w["x"] + w["w"] and w["y"] <= y < w["y"] + w["h"]:
                area = w["w"] * w["h"]
                if best is None or area < best[0]:
                    best = (area, w["id"])
        return best[1] if best else None
    except Exception:
        return None
