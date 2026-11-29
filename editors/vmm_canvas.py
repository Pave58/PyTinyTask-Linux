"""Canvas rendering and interaction logic for VisualMacroMaker."""
import bisect
import io
import math
import tkinter as tk
import logging
from functools import lru_cache

from core.action import ALL_IMAGE_TYPES, ALL_VISION_TYPES
from utils.key_names import format_key_display

try:
    from utils.platform_utils import get_monitor_rects, get_virtual_screen_rect
except Exception:
    def get_virtual_screen_rect():
        return 0, 0, 1, 1

    def get_monitor_rects():
        return [get_virtual_screen_rect()]

logger = logging.getLogger(__name__)

CANVAS_MIN_ZOOM = 0.05


class CanvasMixin:
    """Canvas rendering and interaction methods."""

    def _space_pan_key_down(self, event=None):
        if self.focus_get() is not getattr(self, 'canvas', None):
            return None
        self._space_pan_held = True
        try:
            self.canvas.config(cursor="fleur")
        except tk.TclError:
            pass
        return "break"

    def _space_pan_key_up(self, event=None):
        if not getattr(self, '_space_pan_held', False):
            return None
        self._space_pan_held = False
        if not getattr(self, 'panning', False):
            try:
                self.canvas.config(cursor="crosshair")
            except tk.TclError:
                pass
        return "break"

    def _pan_canvas_from_arrow_key(self, dx, dy):
        """Pan only when the canvas owns focus; preserve arrows in other widgets."""
        if self.focus_get() is not self.canvas:
            return None
        step = 40 if max(abs(dx), abs(dy)) <= 1 else 160
        pan_dx = 0 if dx == 0 else (-step if dx > 0 else step)
        pan_dy = 0 if dy == 0 else (-step if dy > 0 else step)
        self._pan_view_by(pan_dx, pan_dy)
        return "break"

    def _get_action_stats(self):
        total_clicks = 0
        total_keys = 0
        total_img = 0
        total_delta = 0
        duration = 0.0

        for action in self.actions:
            if action.type == 'click':
                total_clicks += 1
            elif action.type == 'press':
                total_keys += 1
            elif action.type == 'mouse_delta':
                total_delta += 1
            elif action.type in ALL_IMAGE_TYPES or action.type in ALL_VISION_TYPES:
                total_img += 1

            try:
                timestamp = max(0.0, float(action.timestamp))
            except (TypeError, ValueError):
                timestamp = 0.0
            if timestamp > duration:
                duration = timestamp

        return {
            'total_clicks': total_clicks,
            'total_keys': total_keys,
            'total_img': total_img,
            'total_delta': total_delta,
            'duration': duration,
        }

    def _format_stats_label(self, stats):
        clicks = int(stats.get('total_clicks', 0) or 0)
        keys = int(stats.get('total_keys', 0) or 0)
        imgs = int(stats.get('total_img', 0) or 0)
        deltas = int(stats.get('total_delta', 0) or 0)
        duration = float(stats.get('duration', 0.0) or 0.0)
        parts = [
            f"{clicks} {'click' if clicks == 1 else 'clicks'}",
            f"{keys} {'key' if keys == 1 else 'keys'}",
        ]
        if imgs > 0:
            parts.append(f"{imgs} {'image' if imgs == 1 else 'images'}")
        if deltas > 0:
            parts.append(f"{deltas} {'delta' if deltas == 1 else 'deltas'}")
        parts.append(f"{duration:.2f}s")
        return " · ".join(parts)

    def _refresh_stats_label(self):
        stats = self._get_action_stats()
        if hasattr(self, 'stats_label') and self.stats_label:
            self.stats_label.configure(text=self._format_stats_label(stats), fg="#8b949e")
        return stats

    def _canvas_action_type_visible(self, action):
        if action.type in {'click', 'release'}:
            return bool(getattr(self, 'show_clicks', True))
        if action.type in {'move', 'mouse_delta'}:
            return bool(getattr(self, 'show_moves', True))
        return True

    def draw_grid(self):
        """Draw alignment grid"""
        if not self.show_grid:
            return
        
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()
        
        for x in range(0, width, self.grid_size):
            self.canvas.create_line(x, 0, x, height, fill="#1a1a1a", tags="grid")
        
        for y in range(0, height, self.grid_size):
            self.canvas.create_line(0, y, width, y, fill="#1a1a1a", tags="grid")
    
    def snap_to_grid_coords(self, x, y):
        """Snap coordinates to grid if enabled"""
        if self.snap_to_grid:
            x = round(x / self.grid_size) * self.grid_size
            y = round(y / self.grid_size) * self.grid_size
        return x, y

    def _has_recording_footage(self):
        return bool(getattr(self, '_footage_timestamps', None))

    def _set_footage_scrub_time(self, timestamp, redraw=False):
        self.footage_scrub_time = max(0.0, float(timestamp or 0.0))
        if redraw:
            self.draw_path(redraw_timeline=False, refresh_list=False)
        if hasattr(self, '_draw_footage_scrubber'):
            self._draw_footage_scrubber()
        if hasattr(self, '_draw_footage_position_guide'):
            self._draw_footage_position_guide()

    def _get_current_footage_time(self):
        return float(getattr(self, 'footage_scrub_time', 0.0) or 0.0)

    def _select_footage_frame_index(self, timestamp):
        timestamps = getattr(self, '_footage_timestamps', None)
        if not timestamps:
            store = getattr(self, 'footage_store', None)
            if store is not None:
                timestamps = store.list_timestamps()
            else:
                frames = getattr(self, 'footage_frames', None) or []
                timestamps = [float(frame.get('timestamp', 0.0) or 0.0) for frame in frames]
            self._footage_timestamps = timestamps

        if not timestamps:
            return None

        timestamp = max(0.0, float(timestamp or 0.0))
        insert_at = bisect.bisect_left(timestamps, timestamp)
        if insert_at <= 0:
            return 0
        if insert_at >= len(timestamps):
            return len(timestamps) - 1

        before_idx = insert_at - 1
        after_idx = insert_at
        before_distance = abs(timestamp - timestamps[before_idx])
        after_distance = abs(timestamps[after_idx] - timestamp)
        return before_idx if before_distance <= after_distance else after_idx

    def _get_footage_background(self):
        frame_idx = self._select_footage_frame_index(self._get_current_footage_time())
        if frame_idx is None:
            return None, None

        cache = getattr(self, '_footage_image_cache', None)
        if cache is None:
            cache = {}
            self._footage_image_cache = cache
        metadata_cache = getattr(self, '_footage_frame_metadata_cache', None)
        if metadata_cache is None:
            metadata_cache = {}
            self._footage_frame_metadata_cache = metadata_cache

        def decode_frame(idx):
            if idx in cache:
                return cache[idx], metadata_cache.get(idx, {})

            try:
                from PIL import Image

                frame = self._get_footage_frame(idx)
                if not frame:
                    return None, None
                image_data = frame.get('image')
                if not isinstance(image_data, (bytes, bytearray)):
                    return None, None
                cache[idx] = Image.open(io.BytesIO(bytes(image_data))).convert("RGB")
                metadata_cache[idx] = {key: value for key, value in frame.items() if key != 'image'}
                if len(cache) > 6:
                    for key in [key for key in sorted(cache.keys()) if key != idx][:-5]:
                        cache.pop(key, None)
                        metadata_cache.pop(key, None)
                self._last_footage_frame_idx = idx
                return cache[idx], metadata_cache[idx]
            except Exception:
                logger.debug("Failed to decode footage frame", exc_info=True)
                return None, None

        img, frame = decode_frame(frame_idx)
        if img is not None:
            return img, frame

        # Keep the preview stable if one captured frame is corrupt/missing.
        frame_count = self._get_footage_frame_count()
        for distance in range(1, min(frame_count, 12)):
            for candidate_idx in (frame_idx - distance, frame_idx + distance):
                if 0 <= candidate_idx < frame_count:
                    img, frame = decode_frame(candidate_idx)
                    if img is not None:
                        return img, frame

        last_idx = getattr(self, '_last_footage_frame_idx', None)
        if last_idx in cache and 0 <= last_idx < frame_count:
            return cache[last_idx], metadata_cache.get(last_idx, {})

        return None, None

    def _get_footage_frame_count(self):
        timestamps = getattr(self, '_footage_timestamps', None)
        if timestamps:
            return len(timestamps)
        store = getattr(self, 'footage_store', None)
        if store is not None:
            return store.frame_count()
        return len(getattr(self, 'footage_frames', None) or [])

    def _get_footage_frame(self, idx):
        store = getattr(self, 'footage_store', None)
        if store is not None:
            return store.get_frame(idx)
        frames = getattr(self, 'footage_frames', None) or []
        if 0 <= idx < len(frames):
            return frames[idx]
        return None

    def _get_initial_footage_source_rect(self):
        if not self._has_recording_footage():
            return None

        candidate_indices = []
        current_idx = self._select_footage_frame_index(self._get_current_footage_time())
        if current_idx is not None:
            candidate_indices.append(current_idx)
        if 0 not in candidate_indices:
            candidate_indices.append(0)

        for idx in candidate_indices:
            frame = self._get_footage_frame(idx)
            if not isinstance(frame, dict):
                continue
            rect = self._valid_screen_rect(frame.get('source_rect'))
            if rect:
                return rect
        return None

    def _has_preview_background(self):
        return bool(getattr(self, 'preview_mode', False) and getattr(self, 'target_screenshot', None))

    def _resolve_canvas_background_mode(self):
        preferred = getattr(self, 'canvas_background_mode', None)
        has_footage = self._has_recording_footage()
        has_preview = self._has_preview_background()

        if preferred == 'preview' and has_preview:
            return 'preview'
        if preferred == 'footage' and has_footage:
            return 'footage'
        if has_footage:
            return 'footage'
        if has_preview:
            return 'preview'
        return 'none'

    @staticmethod
    def _valid_screen_rect(rect):
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            return None
        try:
            left, top, right, bottom = [int(value) for value in rect]
        except (TypeError, ValueError):
            return None
        if right <= left or bottom <= top:
            return None
        return left, top, right, bottom

    def _get_screen_boundary_rect(self, background_mode='none', background_img=None, source_rect=None):
        rect = self._valid_screen_rect(source_rect)
        if rect:
            return rect

        if background_mode in {'footage', 'preview'} and background_img is not None:
            size = getattr(background_img, 'size', None)
            if isinstance(size, (list, tuple)) and len(size) == 2:
                try:
                    width, height = [int(value) for value in size]
                except (TypeError, ValueError):
                    width, height = 0, 0
                if width > 0 and height > 0:
                    return 0, 0, width, height

        return self._valid_screen_rect(get_virtual_screen_rect()) or (0, 0, 1, 1)

    @staticmethod
    def _rect_union(rects):
        valid_rects = [rect for rect in rects if CanvasMixin._valid_screen_rect(rect)]
        if not valid_rects:
            return None
        return (
            min(rect[0] for rect in valid_rects),
            min(rect[1] for rect in valid_rects),
            max(rect[2] for rect in valid_rects),
            max(rect[3] for rect in valid_rects),
        )

    @staticmethod
    def _rect_intersection(a, b):
        rect_a = CanvasMixin._valid_screen_rect(a)
        rect_b = CanvasMixin._valid_screen_rect(b)
        if not rect_a or not rect_b:
            return None

        left = max(rect_a[0], rect_b[0])
        top = max(rect_a[1], rect_b[1])
        right = min(rect_a[2], rect_b[2])
        bottom = min(rect_a[3], rect_b[3])
        if right <= left or bottom <= top:
            return None
        return left, top, right, bottom

    @staticmethod
    def _point_in_rect(point, rect):
        rect = CanvasMixin._valid_screen_rect(rect)
        if not rect or not isinstance(point, (list, tuple)) or len(point) != 2:
            return False
        try:
            x = float(point[0])
            y = float(point[1])
        except (TypeError, ValueError):
            return False
        return rect[0] <= x < rect[2] and rect[1] <= y < rect[3]

    @staticmethod
    def _screen_rect_key(rect):
        rect = CanvasMixin._valid_screen_rect(rect)
        return tuple(rect) if rect else None

    @staticmethod
    def _point_in_any_rect(point, rects):
        return any(CanvasMixin._point_in_rect(point, rect) for rect in rects or [])

    @classmethod
    def _screen_rect_for_point(cls, point, rects):
        for rect in rects or []:
            rect = cls._valid_screen_rect(rect)
            if rect and cls._point_in_rect(point, rect):
                return rect
        return None

    @classmethod
    def _screen_rects_are_usable(cls, rects):
        key = tuple(cls._screen_rect_key(rect) for rect in rects or [])
        return cls._screen_rects_are_usable_from_key(key)

    @staticmethod
    @lru_cache(maxsize=128)
    def _screen_rects_are_usable_from_key(key):
        valid_rects = [rect for rect in key if rect]
        union = CanvasMixin._rect_union(valid_rects)
        if not union:
            return False
        return (union[2] - union[0]) > 1 and (union[3] - union[1]) > 1

    @staticmethod
    def _clamp_point_to_rect(point, rect):
        rect = CanvasMixin._valid_screen_rect(rect)
        if not rect or not isinstance(point, (list, tuple)) or len(point) != 2:
            return None
        try:
            x = int(round(float(point[0])))
            y = int(round(float(point[1])))
        except (TypeError, ValueError):
            return None

        left, top, right, bottom = rect
        return max(left, min(x, right - 1)), max(top, min(y, bottom - 1))

    @classmethod
    def _clamp_point_to_screen_rects(cls, point, rects, preferred_rect=None):
        valid_rects = [rect for rect in (cls._valid_screen_rect(rect) for rect in rects or []) if rect]
        if not valid_rects or not isinstance(point, (list, tuple)) or len(point) != 2:
            return None
        try:
            x = int(round(float(point[0])))
            y = int(round(float(point[1])))
        except (TypeError, ValueError):
            return None
        if not cls._screen_rects_are_usable(valid_rects):
            return x, y

        preferred_rect = cls._valid_screen_rect(preferred_rect)
        if preferred_rect in valid_rects:
            if cls._point_in_rect((x, y), preferred_rect):
                return x, y

            pref_left, pref_top, pref_right, pref_bottom = preferred_rect
            x_inside_preferred = pref_left <= x < pref_right
            y_inside_preferred = pref_top <= y < pref_bottom
            if not x_inside_preferred and not y_inside_preferred:
                clamped = cls._clamp_point_to_rect((x, y), preferred_rect)
                if clamped is not None:
                    return clamped

            for rect in valid_rects:
                if rect != preferred_rect and cls._point_in_rect((x, y), rect):
                    return x, y

        horizontal_matches = [
            rect for rect in valid_rects
            if rect[0] <= x < rect[2]
        ]
        if not horizontal_matches and preferred_rect in valid_rects:
            clamped = cls._clamp_point_to_rect((x, y), preferred_rect)
            if clamped is not None:
                return clamped

        vertical_matches = [
            rect for rect in valid_rects
            if rect[1] <= y < rect[3]
        ]
        candidates = horizontal_matches or vertical_matches or valid_rects

        best_point = None
        best_score = None
        for rect in candidates:
            clamped = cls._clamp_point_to_rect((x, y), rect)
            if clamped is None:
                continue
            dx = x - clamped[0]
            dy = y - clamped[1]
            score = (dx * dx) + (dy * dy)
            if best_score is None or score < best_score:
                best_score = score
                best_point = clamped
        return best_point

    @staticmethod
    def _clip_line_to_rect(start, end, rect):
        rect = CanvasMixin._valid_screen_rect(rect)
        if not rect:
            return None
        try:
            x1, y1 = float(start[0]), float(start[1])
            x2, y2 = float(end[0]), float(end[1])
        except (TypeError, ValueError, IndexError):
            return None

        left, top, right, bottom = rect
        dx = x2 - x1
        dy = y2 - y1
        p_values = (-dx, dx, -dy, dy)
        q_values = (x1 - left, right - x1, y1 - top, bottom - y1)
        u1 = 0.0
        u2 = 1.0

        for p_value, q_value in zip(p_values, q_values):
            if p_value == 0:
                if q_value < 0:
                    return None
                continue
            ratio = q_value / p_value
            if p_value < 0:
                if ratio > u2:
                    return None
                u1 = max(u1, ratio)
            else:
                if ratio < u1:
                    return None
                u2 = min(u2, ratio)

        return (
            x1 + (u1 * dx),
            y1 + (u1 * dy),
            x1 + (u2 * dx),
            y1 + (u2 * dy),
        )

    def _get_screen_boundary_rects(self, background_mode='none', background_img=None, source_rect=None):
        fallback_rect = self._get_screen_boundary_rect(background_mode, background_img, source_rect)

        preview_source_rect = self._valid_screen_rect(source_rect) if background_mode == 'preview' else None
        if background_mode == 'preview' and preview_source_rect is None:
            return [fallback_rect]

        try:
            monitor_rects = [
                rect
                for rect in (self._valid_screen_rect(rect) for rect in get_monitor_rects())
                if rect
            ]
        except Exception:
            monitor_rects = []

        if not monitor_rects:
            return [fallback_rect]

        if preview_source_rect is not None:
            return monitor_rects

        if source_rect is not None:
            monitor_union = self._rect_union(monitor_rects)
            if monitor_union != fallback_rect:
                return [fallback_rect]

        return monitor_rects

    def _filter_enabled_screen_rects(self, rects):
        valid_rects = [rect for rect in (self._valid_screen_rect(rect) for rect in rects or []) if rect]
        if not valid_rects:
            return []

        enabled = getattr(self, 'enabled_screen_rects', None)
        if not enabled:
            return valid_rects

        enabled_keys = {
            self._screen_rect_key(rect)
            for rect in enabled
            if self._screen_rect_key(rect) is not None
        }
        filtered = [rect for rect in valid_rects if self._screen_rect_key(rect) in enabled_keys]
        return filtered or valid_rects

    def _select_screen_boundary_rects(self, rects, footage_frame=None):
        valid_rects = [rect for rect in (self._valid_screen_rect(rect) for rect in rects or []) if rect]
        if not valid_rects:
            return []
        return self._filter_enabled_screen_rects(valid_rects)

    def _canvas_point_for_screen_point(self, point):
        return (
            int(point[0] * self.zoom + self.pan_x),
            int(point[1] * self.zoom + self.pan_y),
        )

    def _canvas_view_screen_rect(self, pad_px=80):
        canvas = getattr(self, 'canvas', None)
        if canvas is None:
            return None
        try:
            width = max(1, int(canvas.winfo_width()))
            height = max(1, int(canvas.winfo_height()))
            zoom = max(0.001, float(getattr(self, 'zoom', 1.0) or 1.0))
            pan_x = float(getattr(self, 'pan_x', 0.0) or 0.0)
            pan_y = float(getattr(self, 'pan_y', 0.0) or 0.0)
            pad = max(0.0, float(pad_px))
        except (TypeError, ValueError, tk.TclError):
            return None
        return (
            (-pan_x - pad) / zoom,
            (-pan_y - pad) / zoom,
            (width - pan_x + pad) / zoom,
            (height - pan_y + pad) / zoom,
        )

    @staticmethod
    def _outward_int_rect(rect):
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            return None
        try:
            left, top, right, bottom = [float(value) for value in rect]
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(value) for value in (left, top, right, bottom)):
            return None
        left = math.floor(left)
        top = math.floor(top)
        right = math.ceil(right)
        bottom = math.ceil(bottom)
        if right <= left or bottom <= top:
            return None
        return left, top, right, bottom

    @staticmethod
    def _segment_bounds_intersect_rect(start, end, rect):
        if not isinstance(start, (list, tuple)) or not isinstance(end, (list, tuple)):
            return True
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            return True
        try:
            x1, y1 = float(start[0]), float(start[1])
            x2, y2 = float(end[0]), float(end[1])
            left, top, right, bottom = [float(value) for value in rect]
        except (TypeError, ValueError, IndexError):
            return True
        return not (
            max(x1, x2) < left
            or min(x1, x2) > right
            or max(y1, y2) < top
            or min(y1, y2) > bottom
        )

    def _effective_screen_point(self, point, screen_rects, preferred_rect=None):
        return self._clamp_point_to_screen_rects(point, screen_rects, preferred_rect=preferred_rect) or point

    def _screen_line_segments_for_screen_path(self, start, end, visible_rects, screen_rects=None):
        source_rects = [
            rect
            for rect in (self._valid_screen_rect(rect) for rect in (screen_rects or visible_rects or []))
            if rect
        ]
        visible_rects = [rect for rect in (self._valid_screen_rect(rect) for rect in visible_rects or []) if rect]
        if not visible_rects:
            return []

        if not self._screen_rects_are_usable(visible_rects) or not self._screen_rects_are_usable(source_rects):
            try:
                x1, y1 = float(start[0]), float(start[1])
                x2, y2 = float(end[0]), float(end[1])
            except (TypeError, ValueError, IndexError):
                return []
            if abs(x2 - x1) < 0.001 and abs(y2 - y1) < 0.001:
                return []
            return [(x1, y1, x2, y2)]

        start = self._effective_screen_point(start, source_rects)
        end = self._effective_screen_point(end, source_rects)
        if not start or not end:
            return []

        segments = []
        seen = set()
        for rect in visible_rects:
            clipped = self._clip_line_to_rect(start, end, rect)
            if not clipped:
                continue
            x1, y1, x2, y2 = clipped
            if abs(x2 - x1) < 0.001 and abs(y2 - y1) < 0.001:
                continue
            key = tuple(round(value, 3) for value in clipped)
            if key in seen:
                continue
            seen.add(key)
            progress = ((x1 - float(start[0])) ** 2) + ((y1 - float(start[1])) ** 2)
            segments.append((progress, x1, y1, x2, y2))

        segments.sort(key=lambda item: item[0])
        return [(x1, y1, x2, y2) for _progress, x1, y1, x2, y2 in segments]

    def _canvas_line_segments_for_screen_path(self, start, end, visible_rects, screen_rects=None):
        canvas_segments = []
        for x1, y1, x2, y2 in self._screen_line_segments_for_screen_path(
            start,
            end,
            visible_rects,
            screen_rects,
        ):
            sx1, sy1 = self._canvas_point_for_screen_point((x1, y1))
            sx2, sy2 = self._canvas_point_for_screen_point((x2, y2))
            if sx1 == sx2 and sy1 == sy2:
                continue
            canvas_segments.append((sx1, sy1, sx2, sy2))
        return canvas_segments

    def _draw_canvas_screen_path_line(
        self,
        start,
        end,
        *,
        color,
        width,
        tags,
        visible_rects,
        screen_rects=None,
        dash=None,
        arrow=None,
        raster_segments=None,
        raster_dashed=False,
    ):
        if raster_segments is not None:
            view_rect = self._canvas_view_screen_rect(pad_px=120)
            if view_rect and not self._segment_bounds_intersect_rect(start, end, view_rect):
                return False

        segments = self._canvas_line_segments_for_screen_path(start, end, visible_rects, screen_rects)
        if raster_segments is not None:
            for x1, y1, x2, y2 in segments:
                raster_segments.append((x1, y1, x2, y2, color, int(width), bool(raster_dashed)))
            return bool(segments)

        for index, (x1, y1, x2, y2) in enumerate(segments):
            kwargs = {
                "fill": color,
                "width": int(width),
                "tags": tags,
            }
            if dash:
                kwargs["dash"] = dash
            if arrow and index == len(segments) - 1:
                kwargs["arrow"] = arrow
            self.canvas.create_line(x1, y1, x2, y2, **kwargs)
        return bool(segments)

    def _draw_screen_boundary(self, rect):
        rect = self._valid_screen_rect(rect)
        if not rect:
            return False

        left, top, right, bottom = rect
        x1 = int(left * self.zoom + self.pan_x)
        y1 = int(top * self.zoom + self.pan_y)
        x2 = int(right * self.zoom + self.pan_x)
        y2 = int(bottom * self.zoom + self.pan_y)

        self.canvas.create_rectangle(
            x1 + 1,
            y1 + 1,
            x2 + 1,
            y2 + 1,
            outline="#020617",
            width=3,
            tags="screen_boundary",
        )
        self.canvas.create_rectangle(
            x1,
            y1,
            x2,
            y2,
            outline="#7dd3fc",
            width=2,
            tags="screen_boundary",
        )
        return True

    def _draw_screen_boundaries(self, rects):
        valid_rects = [rect for rect in (self._valid_screen_rect(rect) for rect in rects or []) if rect]
        if not valid_rects:
            return False

        drawn = False
        for rect in valid_rects:
            drawn = self._draw_screen_boundary(rect) or drawn
        return drawn

    def _draw_background_image(self, img, opacity, source_rect=None, visible_rects=None):
        try:
            from PIL import Image, ImageTk

            canvas_width = self.canvas.winfo_width()
            canvas_height = self.canvas.winfo_height()
            if canvas_width <= 1 or canvas_height <= 1:
                return False

            source_left = 0
            source_top = 0
            source_width, source_height = img.size

            if source_rect and isinstance(source_rect, (list, tuple)) and len(source_rect) == 4:
                try:
                    source_left, source_top, source_right, source_bottom = [int(v) for v in source_rect]
                    source_width = max(1, source_right - source_left)
                    source_height = max(1, source_bottom - source_top)
                except (TypeError, ValueError):
                    source_left = 0
                    source_top = 0
                    source_width, source_height = img.size

            source_rect_tuple = (
                int(source_left),
                int(source_top),
                int(source_left + source_width),
                int(source_top + source_height),
            )
            base_regions = []
            for candidate in visible_rects or [source_rect_tuple]:
                intersection = self._rect_intersection(candidate, source_rect_tuple)
                if intersection:
                    base_regions.append(intersection)
            if not base_regions:
                return False

            zoom = max(0.001, float(getattr(self, 'zoom', 1.0) or 1.0))
            projected_area = sum(
                max(1, int((right - left) * zoom)) * max(1, int((bottom - top) * zoom))
                for left, top, right, bottom in base_regions
            )
            canvas_area = max(1, int(canvas_width) * int(canvas_height))
            regions = base_regions
            view_rect = None
            if projected_area > max(canvas_area * 2, 250_000):
                view_rect = CanvasMixin._outward_int_rect(self._canvas_view_screen_rect(pad_px=32))
            if view_rect:
                clipped_regions = []
                for region in base_regions:
                    clipped = self._rect_intersection(region, view_rect)
                    if clipped:
                        clipped_regions.append(clipped)
                regions = clipped_regions
            if not regions:
                return False

            opacity = max(0.0, min(1.0, float(opacity)))
            source_img = CanvasMixin._background_image_for_opacity(self, img, opacity)
            try:
                resample_filter = Image.Resampling.BILINEAR
            except AttributeError:
                resample_filter = Image.BILINEAR
            cache_key = (
                id(img),
                getattr(img, "size", None),
                source_rect_tuple,
                tuple(regions),
                round(zoom, 4),
                round(opacity, 3),
            )
            cached_regions = getattr(self, '_background_photo_cache', None)
            if getattr(self, '_background_photo_cache_key', None) == cache_key and cached_regions is not None:
                photos = cached_regions
            else:
                image_width, image_height = img.size
                photos = []
                for region in regions:
                    left, top, right, bottom = region
                    crop_left = int(((left - source_left) / max(1, source_width)) * image_width)
                    crop_top = int(((top - source_top) / max(1, source_height)) * image_height)
                    crop_right = int(((right - source_left) / max(1, source_width)) * image_width)
                    crop_bottom = int(((bottom - source_top) / max(1, source_height)) * image_height)
                    crop_left = max(0, min(image_width, crop_left))
                    crop_top = max(0, min(image_height, crop_top))
                    crop_right = max(0, min(image_width, crop_right))
                    crop_bottom = max(0, min(image_height, crop_bottom))
                    if crop_right <= crop_left or crop_bottom <= crop_top:
                        continue

                    display_width = max(1, int((right - left) * self.zoom))
                    display_height = max(1, int((bottom - top) * self.zoom))
                    display_img = source_img.crop((crop_left, crop_top, crop_right, crop_bottom))
                    display_img = display_img.resize((display_width, display_height), resample_filter)

                    photos.append((region, ImageTk.PhotoImage(display_img)))

                if not photos:
                    return False
                self._background_photo_cache_key = cache_key
                self._background_photo_cache = photos

            self.bg_photos = [photo for _region, photo in photos]
            for region, photo in photos:
                canvas_x = int(region[0] * self.zoom + self.pan_x)
                canvas_y = int(region[1] * self.zoom + self.pan_y)
                self.canvas.create_image(canvas_x, canvas_y, image=photo, anchor="nw", tags="background")
            return bool(photos)
        except Exception:
            logger.debug("Failed to draw background image", exc_info=True)
            return False

    def _background_image_for_opacity(self, img, opacity):
        opacity = max(0.0, min(1.0, float(opacity)))
        if opacity >= 0.999:
            return img

        key = (
            id(img),
            getattr(img, "size", None),
            getattr(img, "mode", None),
            round(opacity, 3),
        )
        if getattr(self, '_background_opacity_source_cache_key', None) == key:
            cached = getattr(self, '_background_opacity_source_cache', None)
            if cached is not None:
                return cached

        alpha_value = int(opacity * 255)
        adjusted = img.convert("RGBA")
        adjusted.putalpha(alpha_value)
        self._background_opacity_source_cache_key = key
        self._background_opacity_source_cache = adjusted
        return adjusted

    def _get_macro_cursor_position_at(self, timestamp):
        """Return cursor position at timestamp from the current edited actions."""
        try:
            target_time = max(0.0, float(timestamp or 0.0))
        except (TypeError, ValueError):
            target_time = 0.0

        native_index_builder = getattr(self, '_get_native_cursor_index', None)
        native_index = (
            native_index_builder()
            if callable(native_index_builder)
            else None
        )
        if native_index is not None:
            timestamps, positions = native_index
            action_index = bisect.bisect_right(timestamps, target_time) - 1
            if action_index < 0:
                return None
            x, y = positions[action_index]
            return None if x == -(1 << 63) or y == -(1 << 63) else (x, y)

        # Real editors maintain ``_canvas_revision`` on every mutation.  Tiny
        # headless test doubles (and third-party integrations) may edit the
        # action dictionaries directly, so do not retain a stale result for
        # those objects.
        cache_enabled = hasattr(self, '_canvas_revision')
        # Timeline edits intentionally avoid invalidating the retained canvas
        # while a drag is in progress, but they still change timestamps and
        # therefore the cursor trajectory. Include the document revision so a
        # scrub never reuses a position from the previous timeline ordering.
        actions = getattr(self, 'actions', []) or []
        cache_key = (
            int(getattr(self, '_canvas_revision', 0) or 0),
            int(getattr(self, '_actions_revision', 0) or 0),
            id(actions),
            len(actions),
            round(target_time, 4),
        )
        cursor_cache = getattr(self, '_macro_cursor_cache', None)
        if cache_enabled:
            if cursor_cache is None:
                cursor_cache = {}
                self._macro_cursor_cache = cursor_cache
            if cache_key in cursor_cache:
                return cursor_cache[cache_key]

        def action_time(action):
            try:
                return max(0.0, float(action.timestamp))
            except (TypeError, ValueError):
                return 0.0

        cursor_x = None
        cursor_y = None
        for action in getattr(self, 'actions', []) or []:
            if action_time(action) > target_time:
                continue

            data = getattr(action, 'data', {}) or {}
            if action.type == 'mouse_delta':
                if cursor_x is None or cursor_y is None:
                    if 'cursor_x' in data and 'cursor_y' in data:
                        try:
                            cursor_x = int(data.get('cursor_x'))
                            cursor_y = int(data.get('cursor_y'))
                        except (TypeError, ValueError):
                            continue
                    else:
                        continue
                try:
                    cursor_x += int(data.get('dx', 0) or 0)
                    cursor_y += int(data.get('dy', 0) or 0)
                except (TypeError, ValueError):
                    continue
            elif action.type in {'move', 'click', 'release', 'scroll'} and 'x' in data and 'y' in data:
                try:
                    cursor_x = int(data.get('x'))
                    cursor_y = int(data.get('y'))
                except (TypeError, ValueError):
                    continue

        if cursor_x is None or cursor_y is None:
            result = None
        else:
            result = (int(cursor_x), int(cursor_y))

        if cache_enabled:
            cursor_cache[cache_key] = result
            if len(cursor_cache) > 128:
                for stale_key in list(cursor_cache)[:32]:
                    cursor_cache.pop(stale_key, None)
        return result

    def _get_native_cursor_index(self):
        """Build the Rust cursor prefix index once per edited action revision."""
        actions = getattr(self, 'actions', []) or []
        # A timeline timestamp edit can keep the canvas revision stable. The
        # native trajectory index must follow document edits as well.
        revision = (
            int(getattr(self, '_canvas_revision', 0) or 0),
            int(getattr(self, '_actions_revision', 0) or 0),
            id(actions),
            len(actions),
        )
        cached = getattr(self, '_native_cursor_index', None)
        if cached is not None and cached[0] == revision:
            return cached[1]

        try:
            from linuxio.native import build_cursor_index
            actions = [
                (
                    float(getattr(action, 'timestamp', 0.0) or 0.0),
                    str(getattr(action, 'type', '') or ''),
                    getattr(action, 'data', {}) or {},
                )
                for action in (getattr(self, 'actions', []) or [])
            ]
            timestamps = [entry[0] for entry in actions]
            if any(right < left for left, right in zip(timestamps, timestamps[1:])):
                index = None
            else:
                index = build_cursor_index(actions)
        except Exception:
            index = None

        self._native_cursor_index = (revision, index)
        return index

    def _draw_cursor_marker(self, cursor_position, source_rect=None, *, clip_to_source=True):
        if not getattr(self, 'show_footage_cursor', True):
            return False

        if not isinstance(cursor_position, (list, tuple)) or len(cursor_position) != 2:
            return False

        try:
            cursor_x, cursor_y = [int(value) for value in cursor_position]
        except (TypeError, ValueError):
            return False

        if clip_to_source and isinstance(source_rect, (list, tuple)) and len(source_rect) == 4:
            try:
                left, top, right, bottom = [int(value) for value in source_rect]
            except (TypeError, ValueError):
                left, top, right, bottom = (0, 0, 0, 0)
            if right > left and bottom > top and not (left <= cursor_x <= right and top <= cursor_y <= bottom):
                return False

        x = int(cursor_x * self.zoom + self.pan_x)
        y = int(cursor_y * self.zoom + self.pan_y)
        r = 6

        self.canvas.create_polygon(
            x + 1,
            y - r + 1,
            x + r + 1,
            y + 1,
            x + 1,
            y + r + 1,
            x - r + 1,
            y + 1,
            fill="#1f1235",
            outline="",
            tags="footage_cursor",
        )
        self.canvas.create_polygon(
            x,
            y - r,
            x + r,
            y,
            x,
            y + r,
            x - r,
            y,
            fill="#8b5cf6",
            outline="#f5f3ff",
            width=1,
            tags="footage_cursor",
        )
        return True

    def _draw_footage_cursor_marker(self, frame):
        if not getattr(self, 'show_footage_cursor', True):
            return False

        macro_cursor = self._get_macro_cursor_position_at(self._get_current_footage_time())
        if macro_cursor is not None:
            return self._draw_cursor_marker(macro_cursor, clip_to_source=False)

        if not isinstance(frame, dict):
            return False

        return self._draw_cursor_marker(
            frame.get('cursor_position'),
            source_rect=frame.get('source_rect'),
            clip_to_source=True,
        )

    def _canvas_raster_supported(self):
        supported = getattr(self, '_canvas_raster_supported_cache', None)
        if supported is not None:
            return supported
        try:
            from PIL import Image, ImageDraw, ImageTk  # noqa: F401
            supported = True
        except Exception:
            supported = False
        self._canvas_raster_supported_cache = supported
        return supported

    def _should_rasterize_canvas_path(self):
        """Use one bitmap layer for movement-heavy macros instead of many Tk items."""
        actions = getattr(self, 'actions', []) or []
        revision = int(getattr(self, '_canvas_revision', getattr(self, '_actions_revision', 0)) or 0)
        cache_key = (id(actions), len(actions), revision,
                     bool(getattr(self, 'show_path', True)), bool(getattr(self, 'show_moves', False)))
        cached = getattr(self, '_canvas_raster_path_decision', None)
        if getattr(self, '_canvas_raster_path_disabled_key', None) == cache_key:
            self._canvas_raster_path_decision = (cache_key, False)
            return False
        if cached and cached[0] == cache_key:
            return cached[1]

        if len(actions) < 350:
            self._canvas_raster_path_decision = (cache_key, False)
            return False
        if not (getattr(self, 'show_path', True) or getattr(self, 'show_moves', False)):
            self._canvas_raster_path_decision = (cache_key, False)
            return False

        threshold = 300
        count = 0
        for action in actions:
            data = getattr(action, 'data', {}) or {}
            if getattr(self, 'show_path', True):
                if 'x' in data and 'y' in data:
                    count += 1
                elif action.type == 'mouse_delta':
                    count += 1
            if getattr(self, 'show_moves', False) and action.type in {'move', 'mouse_delta'}:
                count += 1
            if count >= threshold:
                self._canvas_raster_path_decision = (cache_key, True)
                return True
        self._canvas_raster_path_decision = (cache_key, False)
        return False

    def _should_rasterize_canvas_markers(self):
        """Use one bitmap layer for dense click/release markers."""
        actions = getattr(self, 'actions', []) or []
        revision = int(getattr(self, '_canvas_revision', getattr(self, '_actions_revision', 0)) or 0)
        cache_key = (id(actions), len(actions), revision, bool(getattr(self, 'show_clicks', True)))
        cached = getattr(self, '_canvas_raster_marker_decision', None)
        if getattr(self, '_canvas_raster_marker_disabled_key', None) == cache_key:
            self._canvas_raster_marker_decision = (cache_key, False)
            return False
        if cached and cached[0] == cache_key:
            return cached[1]
        if not getattr(self, 'show_clicks', True):
            self._canvas_raster_marker_decision = (cache_key, False)
            return False
        if len(actions) < 500:
            self._canvas_raster_marker_decision = (cache_key, False)
            return False

        threshold = 250
        count = 0
        for action in actions:
            if action.type in {'click', 'release'}:
                count += 1
                if count >= threshold:
                    self._canvas_raster_marker_decision = (cache_key, True)
                    return True
        self._canvas_raster_marker_decision = (cache_key, False)
        return False

    @staticmethod
    def _hex_to_rgba(color, alpha=255):
        color = str(color or "#ffffff").lstrip("#")
        if len(color) != 6:
            return (255, 255, 255, alpha)
        try:
            return (
                int(color[0:2], 16),
                int(color[2:4], 16),
                int(color[4:6], 16),
                alpha,
            )
        except ValueError:
            return (255, 255, 255, alpha)

    @staticmethod
    def _draw_dashed_pil_line(draw, x1, y1, x2, y2, *, fill, width, dash=(6, 4)):
        total = ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5
        if total <= 0:
            return

        dash_on, dash_off = dash
        step = max(1.0, float(dash_on + dash_off))
        distance = 0.0
        while distance < total:
            end = min(total, distance + dash_on)
            start_ratio = distance / total
            end_ratio = end / total
            sx = x1 + ((x2 - x1) * start_ratio)
            sy = y1 + ((y2 - y1) * start_ratio)
            ex = x1 + ((x2 - x1) * end_ratio)
            ey = y1 + ((y2 - y1) * end_ratio)
            draw.line((sx, sy, ex, ey), fill=fill, width=width)
            distance += step

    def _make_canvas_path_raster_key(self, width, height, visible_rects, screen_rects):
        focus_key = None
        if getattr(self, 'focus_region_active', False):
            focus_key = (
                round(float(getattr(self, 'focus_region_start', 0.0) or 0.0), 4),
                None if getattr(self, 'focus_region_end', None) is None else round(float(getattr(self, 'focus_region_end')), 4),
            )

        return (
            int(width),
            int(height),
            round(float(getattr(self, 'zoom', 1.0) or 1.0), 5),
            round(float(getattr(self, 'pan_x', 0.0) or 0.0), 2),
            round(float(getattr(self, 'pan_y', 0.0) or 0.0), 2),
            bool(getattr(self, 'show_path', True)),
            bool(getattr(self, 'show_moves', False)),
            self._canvas_action_cache_key(),
            focus_key,
            tuple(self._screen_rect_key(rect) for rect in visible_rects or []),
            tuple(self._screen_rect_key(rect) for rect in screen_rects or []),
            tuple(self._screen_rect_key(rect) for rect in getattr(self, 'enabled_screen_rects', None) or []),
        )

    def _make_canvas_marker_raster_key(self, width, height, visible_rects, screen_rects):
        return (
            int(width),
            int(height),
            round(float(getattr(self, 'zoom', 1.0) or 1.0), 5),
            round(float(getattr(self, 'pan_x', 0.0) or 0.0), 2),
            round(float(getattr(self, 'pan_y', 0.0) or 0.0), 2),
            bool(getattr(self, 'show_clicks', True)),
            bool(getattr(self, 'show_holds', True)),
            self._canvas_action_cache_key(),
            tuple(self._screen_rect_key(rect) for rect in visible_rects or []),
            tuple(self._screen_rect_key(rect) for rect in screen_rects or []),
            tuple(self._screen_rect_key(rect) for rect in getattr(self, 'enabled_screen_rects', None) or []),
        )

    def _canvas_action_cache_key(self):
        actions = getattr(self, 'actions', []) or []
        return (
            id(actions),
            len(actions),
            int(getattr(self, '_canvas_revision', getattr(self, '_actions_revision', 0)) or 0),
            # Timeline edits can change timestamps/order without touching the
            # canvas revision used by retained-mode preview dragging.  Keep
            # geometry/raster caches coherent with those document edits too.
            int(getattr(self, '_actions_revision', 0) or 0),
        )

    def _canvas_focus_geometry_key(self):
        if not getattr(self, 'focus_region_active', False):
            return None
        return (
            round(float(getattr(self, 'focus_region_start', 0.0) or 0.0), 4),
            None if getattr(self, 'focus_region_end', None) is None else round(float(getattr(self, 'focus_region_end')), 4),
        )

    def _canvas_delta_fallback_origin(self):
        canvas = getattr(self, 'canvas', None)
        if canvas is None:
            return (0.0, 0.0)
        try:
            canvas_width = max(1, int(canvas.winfo_width()))
            canvas_height = max(1, int(canvas.winfo_height()))
            zoom = max(float(getattr(self, 'zoom', 1.0) or 1.0), 0.001)
            pan_x = float(getattr(self, 'pan_x', 0.0) or 0.0)
            pan_y = float(getattr(self, 'pan_y', 0.0) or 0.0)
        except (TypeError, ValueError, tk.TclError):
            return (0.0, 0.0)
        return (
            (canvas_width / 2 - pan_x) / zoom,
            (canvas_height / 2 - pan_y) / zoom,
        )

    def _canvas_path_needs_delta_fallback(self):
        key = (
            self._canvas_action_cache_key(),
            self._canvas_focus_geometry_key(),
        )
        if getattr(self, '_canvas_path_delta_fallback_key', None) == key:
            return bool(getattr(self, '_canvas_path_delta_fallback_needed', False))

        needs_fallback = False
        has_pointer_position = False
        focus_active = getattr(self, 'focus_region_active', False)
        focus_start = float(getattr(self, 'focus_region_start', 0.0) or 0.0) if focus_active else 0.0
        focus_end = getattr(self, 'focus_region_end', None)
        focus_end = float(focus_end) if focus_end is not None else None

        for action in getattr(self, 'actions', []) or []:
            if focus_active:
                if action.timestamp < focus_start:
                    continue
                if focus_end is not None and action.timestamp > focus_end:
                    continue

            data = getattr(action, 'data', {}) or {}
            if action.type == 'mouse_delta':
                needs_fallback = not has_pointer_position
                break
            if 'x' in data and 'y' in data:
                has_pointer_position = True

        self._canvas_path_delta_fallback_key = key
        self._canvas_path_delta_fallback_needed = needs_fallback
        return needs_fallback

    def _make_canvas_path_geometry_key(self, visible_rects, screen_rects):
        fallback_origin = None
        if self._canvas_path_needs_delta_fallback():
            fallback_origin = tuple(round(value, 3) for value in self._canvas_delta_fallback_origin())

        return (
            self._canvas_action_cache_key(),
            self._canvas_focus_geometry_key(),
            bool(getattr(self, 'show_path', True)),
            bool(getattr(self, 'show_moves', False)),
            tuple(self._screen_rect_key(rect) for rect in visible_rects or []),
            tuple(self._screen_rect_key(rect) for rect in screen_rects or []),
            tuple(self._screen_rect_key(rect) for rect in getattr(self, 'enabled_screen_rects', None) or []),
            fallback_origin,
        )

    def _get_canvas_path_geometry(self, visible_rects, screen_rects):
        key = self._make_canvas_path_geometry_key(visible_rects, screen_rects)
        if getattr(self, '_canvas_path_geometry_key', None) == key:
            cached = getattr(self, '_canvas_path_geometry', None)
            if cached is not None:
                return cached

        geometry = self._build_canvas_path_geometry(visible_rects, screen_rects)
        self._canvas_path_geometry_key = key
        self._canvas_path_geometry = geometry
        return geometry

    def _get_canvas_draw_action_indices(self, use_raster_path, use_raster_markers=False):
        """Return action indices the Tk canvas still needs to draw individually."""
        selected = tuple(sorted(int(idx) for idx in getattr(self, 'selected_indices', []) or []))
        key = (
            self._canvas_action_cache_key(),
            self._canvas_focus_geometry_key(),
            bool(use_raster_path),
            bool(use_raster_markers),
            selected,
        )
        if getattr(self, '_canvas_draw_action_indices_key', None) == key:
            cached = getattr(self, '_canvas_draw_action_indices', None)
            if cached is not None:
                return cached

        focus_active = getattr(self, 'focus_region_active', False)
        focus_start = float(getattr(self, 'focus_region_start', 0.0) or 0.0) if focus_active else 0.0
        focus_end = getattr(self, 'focus_region_end', None)
        focus_end = float(focus_end) if focus_end is not None else None
        skip_movement = bool(use_raster_path)
        skip_markers = bool(use_raster_markers)
        selected_set = set(selected)

        indices = []
        for idx, action in enumerate(getattr(self, 'actions', []) or []):
            if focus_active:
                if action.timestamp < focus_start:
                    continue
                if focus_end is not None and action.timestamp > focus_end:
                    continue
            if skip_movement and action.type in {'move', 'mouse_delta'}:
                continue
            if skip_markers and action.type in {'click', 'release'} and idx not in selected_set:
                continue
            indices.append(idx)

        self._canvas_draw_action_indices_key = key
        self._canvas_draw_action_indices = indices
        return indices

    def _build_canvas_path_geometry(self, visible_rects, screen_rects):
        path_segments = []
        move_points = []
        delta_points = []
        if not (getattr(self, 'show_path', True) or getattr(self, 'show_moves', False)):
            return {
                "path_segments": path_segments,
                "move_points": move_points,
                "delta_points": delta_points,
            }

        valid_screen_rects = [
            rect for rect in (self._valid_screen_rect(rect) for rect in screen_rects or []) if rect
        ]
        valid_visible_rects = [
            rect for rect in (self._valid_screen_rect(rect) for rect in visible_rects or []) if rect
        ]
        single_screen_rect = valid_screen_rects[0] if len(valid_screen_rects) == 1 else None
        single_visible_rect = valid_visible_rects[0] if len(valid_visible_rects) == 1 else None
        visible_rects_usable = self._screen_rects_are_usable(valid_visible_rects)

        def display_point(raw_x, raw_y, preferred_rect=None):
            if single_screen_rect is not None:
                try:
                    x = int(round(float(raw_x)))
                    y = int(round(float(raw_y)))
                except (TypeError, ValueError):
                    x, y = raw_x, raw_y
                else:
                    left, top, right, bottom = single_screen_rect
                    x = max(left, min(x, right - 1))
                    y = max(top, min(y, bottom - 1))
                effective = (x, y)
            else:
                effective = self._effective_screen_point(
                    (raw_x, raw_y),
                    screen_rects,
                    preferred_rect=preferred_rect,
                )
                if effective is None:
                    effective = (raw_x, raw_y)

            if not visible_rects_usable:
                visible = True
            elif single_visible_rect is not None:
                left, top, right, bottom = single_visible_rect
                visible = left <= effective[0] < right and top <= effective[1] < bottom
            else:
                visible = self._point_in_any_rect(effective, valid_visible_rects)
            return effective[0], effective[1], visible

        def active_rect_for_point(point, fallback):
            if single_screen_rect is not None:
                return single_screen_rect
            return self._screen_rect_for_point(point, screen_rects) or fallback

        actions = getattr(self, 'actions', []) or []
        dense_path_geometry = len(actions) > 10000
        raw_path_min_distance = 8.0 if len(actions) > 40000 else 5.0
        last_emitted_path = {"point": None, "style": None}

        def add_path_segment(start, end, color, width, dashed=False):
            draw_start = start
            style = (color, int(width), bool(dashed))
            if dense_path_geometry:
                last_point = last_emitted_path["point"]
                last_style = last_emitted_path["style"]
                if last_point is not None and last_style == style:
                    try:
                        gap = ((float(start[0]) - last_point[0]) ** 2 + (float(start[1]) - last_point[1]) ** 2) ** 0.5
                        distance = ((float(end[0]) - last_point[0]) ** 2 + (float(end[1]) - last_point[1]) ** 2) ** 0.5
                    except (TypeError, ValueError, IndexError):
                        gap = raw_path_min_distance + 1.0
                        distance = raw_path_min_distance + 1.0
                    if gap <= 48.0:
                        if distance < raw_path_min_distance:
                            return
                        draw_start = last_point

            for x1, y1, x2, y2 in self._screen_line_segments_for_screen_path(
                draw_start,
                end,
                visible_rects,
                screen_rects,
            ):
                path_segments.append((x1, y1, x2, y2, color, int(width), bool(dashed)))
            try:
                last_emitted_path["point"] = (float(end[0]), float(end[1]))
                last_emitted_path["style"] = style
            except (TypeError, ValueError, IndexError):
                last_emitted_path["point"] = None
                last_emitted_path["style"] = None

        prev_path_raw_x, prev_path_raw_y = None, None
        last_action_raw_x, last_action_raw_y = None, None
        active_screen_rect = None
        click_stack = []
        focus_active = getattr(self, 'focus_region_active', False)
        focus_start = float(getattr(self, 'focus_region_start', 0.0) or 0.0) if focus_active else 0.0
        focus_end = getattr(self, 'focus_region_end', None)
        focus_end = float(focus_end) if focus_end is not None else None

        for idx, action in enumerate(actions):
            if focus_active:
                if action.timestamp < focus_start:
                    continue
                if focus_end is not None and action.timestamp > focus_end:
                    continue

            if action.type == 'mouse_delta':
                dx = int(action.data.get('dx', 0) or 0)
                dy = int(action.data.get('dy', 0) or 0)

                if last_action_raw_x is None or last_action_raw_y is None:
                    last_action_raw_x, last_action_raw_y = self._canvas_delta_fallback_origin()
                    last_action_raw_x, last_action_raw_y, _visible = display_point(
                        last_action_raw_x,
                        last_action_raw_y,
                        preferred_rect=active_screen_rect,
                    )
                    active_screen_rect = active_rect_for_point(
                        (last_action_raw_x, last_action_raw_y), active_screen_rect
                    )
                    prev_path_raw_x, prev_path_raw_y = last_action_raw_x, last_action_raw_y

                raw_x = last_action_raw_x + dx
                raw_y = last_action_raw_y + dy
                raw_x, raw_y, point_visible = display_point(
                    raw_x,
                    raw_y,
                    preferred_rect=active_screen_rect,
                )
                active_screen_rect = active_rect_for_point((raw_x, raw_y), active_screen_rect)

                if prev_path_raw_x is not None and getattr(self, 'show_path', True):
                    add_path_segment(
                        (prev_path_raw_x, prev_path_raw_y),
                        (raw_x, raw_y),
                        "#14b8a6",
                        2,
                        dashed=True,
                    )

                if getattr(self, 'show_moves', False) and point_visible:
                    delta_points.append((idx, raw_x, raw_y))

                prev_path_raw_x, prev_path_raw_y = raw_x, raw_y
                last_action_raw_x, last_action_raw_y = raw_x, raw_y
                continue

            if 'x' not in action.data or 'y' not in action.data:
                continue

            raw_x = action.data['x']
            raw_y = action.data['y']
            raw_x, raw_y, point_visible = display_point(
                raw_x,
                raw_y,
                preferred_rect=active_screen_rect,
            )
            active_screen_rect = active_rect_for_point((raw_x, raw_y), active_screen_rect)
            last_action_raw_x, last_action_raw_y = raw_x, raw_y

            if prev_path_raw_x is not None and getattr(self, 'show_path', True):
                draw_this_path = True
                if action.type == 'release':
                    button = action.data.get('button', 'left')
                    curr_x, curr_y = action.data.get('x'), action.data.get('y')
                    matching_click = None
                    for pending_click in reversed(click_stack):
                        if pending_click.get('button') == button:
                            matching_click = pending_click
                            break

                    if (
                        matching_click
                        and (
                            (matching_click.get('raw_x') == curr_x and matching_click.get('raw_y') == curr_y)
                            or (dense_path_geometry and getattr(self, 'show_holds', True))
                        )
                    ):
                        draw_this_path = False

                if draw_this_path:
                    add_path_segment(
                        (prev_path_raw_x, prev_path_raw_y),
                        (raw_x, raw_y),
                        "#00FF00",
                        min(1 + idx * 0.01, 3),
                    )

            if action.type == 'move' and getattr(self, 'show_moves', False) and point_visible:
                move_points.append((idx, raw_x, raw_y))

            if action.type == 'click':
                click_stack.append({
                    'button': action.data.get('button', 'left'),
                    'raw_x': action.data.get('x'),
                    'raw_y': action.data.get('y'),
                })
            elif action.type == 'release' and click_stack:
                click_stack.pop()

            prev_path_raw_x, prev_path_raw_y = raw_x, raw_y

        return {
            "path_segments": path_segments,
            "move_points": move_points,
            "delta_points": delta_points,
        }

    @staticmethod
    def _unpack_canvas_geometry_point(point):
        if isinstance(point, (list, tuple)):
            if len(point) >= 3:
                return point[0], point[1], point[2]
            if len(point) == 2:
                return None, point[0], point[1]
        return None, None, None

    def _get_canvas_movement_geometry_point_map(self, visible_rects, screen_rects):
        key = self._make_canvas_path_geometry_key(visible_rects, screen_rects)
        if getattr(self, '_canvas_movement_point_map_key', None) == key:
            cached = getattr(self, '_canvas_movement_point_map', None)
            if cached is not None:
                return cached

        geometry = self._get_canvas_path_geometry(visible_rects, screen_rects)
        point_map = {}
        for point_type, point_list in (
            ('move', geometry.get("move_points", [])),
            ('mouse_delta', geometry.get("delta_points", [])),
        ):
            for point in point_list:
                idx, raw_x, raw_y = self._unpack_canvas_geometry_point(point)
                if idx is None:
                    continue
                point_map[idx] = (point_type, raw_x, raw_y)

        self._canvas_movement_point_map_key = key
        self._canvas_movement_point_map = point_map
        return point_map

    def _make_canvas_marker_geometry_key(self, visible_rects, screen_rects):
        return (
            self._canvas_action_cache_key(),
            self._canvas_focus_geometry_key(),
            bool(getattr(self, 'show_clicks', True)),
            bool(getattr(self, 'show_holds', True)),
            tuple(self._screen_rect_key(rect) for rect in visible_rects or []),
            tuple(self._screen_rect_key(rect) for rect in screen_rects or []),
            tuple(self._screen_rect_key(rect) for rect in getattr(self, 'enabled_screen_rects', None) or []),
        )

    def _get_canvas_marker_geometry(self, visible_rects, screen_rects):
        key = self._make_canvas_marker_geometry_key(visible_rects, screen_rects)
        if getattr(self, '_canvas_marker_geometry_key', None) == key:
            cached = getattr(self, '_canvas_marker_geometry', None)
            if cached is not None:
                return cached

        geometry = self._build_canvas_marker_geometry(visible_rects, screen_rects)
        self._canvas_marker_geometry_key = key
        self._canvas_marker_geometry = geometry
        return geometry

    def _build_canvas_marker_geometry(self, visible_rects, screen_rects):
        markers = []
        if not (getattr(self, 'show_clicks', True) or getattr(self, 'show_holds', True)):
            return markers
        actions = getattr(self, 'actions', []) or []
        suppress_dense_hold_endpoints = False
        if len(actions) > 10000 and getattr(self, 'show_holds', True):
            click_count = 0
            release_count = 0
            for marker_action in actions:
                if marker_action.type == 'click':
                    click_count += 1
                elif marker_action.type == 'release':
                    release_count += 1
            paired_endpoint_count = min(click_count, release_count) * 2
            suppress_dense_hold_endpoints = (
                paired_endpoint_count > 6000
                and paired_endpoint_count > len(actions) * 0.35
            )

        def display_point(raw_x, raw_y, preferred_rect=None):
            effective = self._effective_screen_point(
                (raw_x, raw_y),
                screen_rects,
                preferred_rect=preferred_rect,
            )
            if effective is None:
                effective = (raw_x, raw_y)
            visible = (
                not self._screen_rects_are_usable(visible_rects)
                or self._point_in_any_rect(effective, visible_rects)
            )
            return effective[0], effective[1], visible

        active_screen_rect = None
        click_stack = []
        focus_active = getattr(self, 'focus_region_active', False)
        focus_start = float(getattr(self, 'focus_region_start', 0.0) or 0.0) if focus_active else 0.0
        focus_end = getattr(self, 'focus_region_end', None)
        focus_end = float(focus_end) if focus_end is not None else None

        for idx, action in enumerate(actions):
            if focus_active:
                if action.timestamp < focus_start:
                    continue
                if focus_end is not None and action.timestamp > focus_end:
                    continue

            data = getattr(action, 'data', {}) or {}
            if 'x' not in data or 'y' not in data:
                continue

            raw_x, raw_y, point_visible = display_point(
                data.get('x'),
                data.get('y'),
                preferred_rect=active_screen_rect,
            )
            active_screen_rect = (
                self._screen_rect_for_point((raw_x, raw_y), screen_rects)
                or active_screen_rect
            )

            if action.type == 'click':
                button = data.get('button', 'left')
                click_stack.append({
                    'idx': idx,
                    'button': button,
                    'raw_x': data.get('x'),
                    'raw_y': data.get('y'),
                    'effective_raw_x': raw_x,
                    'effective_raw_y': raw_y,
                    'timestamp': action.timestamp,
                })
                if getattr(self, 'show_clicks', True) and point_visible and not suppress_dense_hold_endpoints:
                    markers.append((idx, 'click', raw_x, raw_y, button))
                continue

            if action.type != 'release' or not click_stack:
                continue

            # Pair each release with the pending press of the same button:
            # L-down, R-down, L-up must not consume the right-button press.
            release_button = action.data.get('button', 'left')
            click_index = None
            for i in range(len(click_stack) - 1, -1, -1):
                if click_stack[i].get('button', 'left') == release_button:
                    click_index = i
                    break
            if click_index is None:
                continue
            click_info = click_stack.pop(click_index)
            hold_duration = max(0.0, action.timestamp - click_info['timestamp'])
            if hold_duration < 0.1:
                color = "#FFA500"
                hold_width = 3
            elif hold_duration < 0.5:
                color = "#FF6B00"
                hold_width = 5
            else:
                color = "#FF0000"
                hold_width = 7

            if getattr(self, 'show_holds', True):
                markers.append((
                    idx,
                    'hold',
                    click_info.get('effective_raw_x', click_info.get('raw_x')),
                    click_info.get('effective_raw_y', click_info.get('raw_y')),
                    raw_x,
                    raw_y,
                    color,
                    hold_width,
                    hold_duration,
                ))

            if getattr(self, 'show_clicks', True) and point_visible and not suppress_dense_hold_endpoints:
                markers.append((idx, 'release', raw_x, raw_y, data.get('button', 'left')))

        return markers

    def _canvas_marker_geometry_to_raster_items(self, geometry, width, height):
        marker_points = []
        view_rect = self._canvas_view_screen_rect(pad_px=120)
        pad = 80
        view_bounds = tuple(float(value) for value in view_rect) if view_rect else None
        zoom = float(getattr(self, 'zoom', 1.0) or 1.0)
        pan_x = float(getattr(self, 'pan_x', 0.0) or 0.0)
        pan_y = float(getattr(self, 'pan_y', 0.0) or 0.0)
        dense_marker_layer = len(geometry or []) > 3000
        marker_cell_size = max(8, min(28, int(12 * max(zoom, 0.75))))
        if len(geometry or []) > 10000:
            marker_cell_size = max(marker_cell_size, min(48, int(20 * max(zoom, 1.0))))
        occupied_marker_cells = set()
        hold_cell_size = max(12, min(36, int(18 * max(zoom, 0.75))))
        if len(geometry or []) > 10000:
            hold_cell_size = max(hold_cell_size, min(96, int(42 * max(zoom, 1.0))))
        occupied_hold_cells = set()

        for point in geometry or []:
            action_type = point[1] if isinstance(point, (list, tuple)) and len(point) > 1 else None
            if action_type == 'hold':
                idx, _kind, raw_x1, raw_y1, raw_x2, raw_y2, color, line_width, hold_duration = point
                if view_bounds:
                    view_left, view_top, view_right, view_bottom = view_bounds
                    if max(raw_x1, raw_x2) < view_left or min(raw_x1, raw_x2) > view_right:
                        continue
                    if max(raw_y1, raw_y2) < view_top or min(raw_y1, raw_y2) > view_bottom:
                        continue
                x1 = int(raw_x1 * zoom + pan_x)
                y1 = int(raw_y1 * zoom + pan_y)
                x2 = int(raw_x2 * zoom + pan_x)
                y2 = int(raw_y2 * zoom + pan_y)
                if max(x1, x2) < -pad or min(x1, x2) > width + pad:
                    continue
                if max(y1, y2) < -pad or min(y1, y2) > height + pad:
                    continue
                mid_x = (x1 + x2) / 2
                mid_y = (y1 + y2) / 2
                if dense_marker_layer:
                    cell_key = (
                        int(float(mid_x) // hold_cell_size),
                        int(float(mid_y) // hold_cell_size),
                    )
                    if cell_key in occupied_hold_cells:
                        continue
                    occupied_hold_cells.add(cell_key)
                marker_points.append((
                    idx,
                    'hold',
                    x1,
                    y1,
                    x2,
                    y2,
                    color,
                    line_width,
                    hold_duration,
                    mid_x,
                    mid_y,
                ))
                continue

            idx, action_type, raw_x, raw_y, button = point
            if view_bounds:
                view_left, view_top, view_right, view_bottom = view_bounds
                if not (view_left <= raw_x < view_right and view_top <= raw_y < view_bottom):
                    continue
            x = int(raw_x * zoom + pan_x)
            y = int(raw_y * zoom + pan_y)
            if x < -pad or x > width + pad or y < -pad or y > height + pad:
                continue
            if dense_marker_layer and action_type in {'click', 'release'}:
                cell_key = (
                    action_type,
                    button,
                    int(float(x) // marker_cell_size),
                    int(float(y) // marker_cell_size),
                )
                if cell_key in occupied_marker_cells:
                    continue
                occupied_marker_cells.add(cell_key)
            marker_points.append((idx, action_type, x, y, button))

        return marker_points

    @staticmethod
    def _canvas_should_add_raster_point(canvas_x, canvas_y, previous_point, min_distance=5):
        if previous_point is None:
            return True
        dx = float(canvas_x) - float(previous_point[0])
        dy = float(canvas_y) - float(previous_point[1])
        return (dx * dx) + (dy * dy) >= float(min_distance * min_distance)

    def _canvas_path_geometry_to_raster_items(self, geometry, width, height):
        path_segments = []
        move_points = []
        delta_points = []
        hit_move_points = []
        hit_delta_points = []
        view_rect = self._canvas_view_screen_rect(pad_px=120)
        pad = 80
        view_bounds = tuple(float(value) for value in view_rect) if view_rect else None
        zoom = float(getattr(self, 'zoom', 1.0) or 1.0)
        pan_x = float(getattr(self, 'pan_x', 0.0) or 0.0)
        pan_y = float(getattr(self, 'pan_y', 0.0) or 0.0)
        raw_path_segments = geometry.get("path_segments", [])
        simplify_path_segments = len(raw_path_segments) > 5000
        path_min_distance = 7.0 if len(raw_path_segments) > 12000 else 3.0
        last_path_end = None
        last_path_style = None

        for x1, y1, x2, y2, color, line_width, dashed in raw_path_segments:
            if view_bounds:
                view_left, view_top, view_right, view_bottom = view_bounds
                if max(x1, x2) < view_left or min(x1, x2) > view_right:
                    continue
                if max(y1, y2) < view_top or min(y1, y2) > view_bottom:
                    continue
            sx1 = int(x1 * zoom + pan_x)
            sy1 = int(y1 * zoom + pan_y)
            sx2 = int(x2 * zoom + pan_x)
            sy2 = int(y2 * zoom + pan_y)
            if sx1 == sx2 and sy1 == sy2:
                continue
            if max(sx1, sx2) < -pad or min(sx1, sx2) > width + pad:
                continue
            if max(sy1, sy2) < -pad or min(sy1, sy2) > height + pad:
                continue
            if simplify_path_segments:
                style = (color, int(line_width), bool(dashed))
                if (
                    last_path_end is not None
                    and last_path_style == style
                    and ((sx1 - last_path_end[0]) ** 2 + (sy1 - last_path_end[1]) ** 2) <= 1024
                ):
                    distance = ((sx2 - last_path_end[0]) ** 2 + (sy2 - last_path_end[1]) ** 2) ** 0.5
                    if distance < path_min_distance:
                        continue
                    path_segments.append((last_path_end[0], last_path_end[1], sx2, sy2, color, line_width, dashed))
                    last_path_end = (sx2, sy2)
                    continue

                last_path_style = style
                last_path_end = (sx2, sy2)
            path_segments.append((sx1, sy1, sx2, sy2, color, line_width, dashed))

        last_move_point = None
        raw_move_points = geometry.get("move_points", [])
        move_radius = max(2, int(4 * zoom))
        move_min_distance = max(4, move_radius * 2)
        if len(raw_move_points) > 5000:
            move_min_distance = max(move_min_distance, 14)
        for point in raw_move_points:
            idx, raw_x, raw_y = self._unpack_canvas_geometry_point(point)
            if raw_x is None or raw_y is None:
                continue
            x = int(raw_x * zoom + pan_x)
            y = int(raw_y * zoom + pan_y)
            if x < -pad or x > width + pad or y < -pad or y > height + pad:
                continue
            hit_move_points.append((idx, x, y, move_radius))
            if not self._canvas_should_add_raster_point(x, y, last_move_point, min_distance=move_min_distance):
                continue
            move_points.append((idx, x, y, move_radius))
            last_move_point = (x, y)

        last_delta_point = None
        raw_delta_points = geometry.get("delta_points", [])
        delta_radius = max(3, int(3 * zoom))
        delta_min_distance = max(4, delta_radius * 2)
        if len(raw_delta_points) > 5000:
            delta_min_distance = max(delta_min_distance, 12)
        for point in raw_delta_points:
            idx, raw_x, raw_y = self._unpack_canvas_geometry_point(point)
            if raw_x is None or raw_y is None:
                continue
            x = int(raw_x * zoom + pan_x)
            y = int(raw_y * zoom + pan_y)
            if x < -pad or x > width + pad or y < -pad or y > height + pad:
                continue
            hit_delta_points.append((idx, x, y, delta_radius))
            if not self._canvas_should_add_raster_point(x, y, last_delta_point, min_distance=delta_min_distance):
                continue
            delta_points.append((idx, x, y, delta_radius))
            last_delta_point = (x, y)

        self._canvas_last_raster_hit_points = (hit_move_points, hit_delta_points)
        return path_segments, move_points, delta_points

    @staticmethod
    def _unpack_canvas_raster_point(point):
        if isinstance(point, (list, tuple)):
            if len(point) >= 4:
                return point[0], point[1], point[2], point[3]
            if len(point) == 3:
                return None, point[0], point[1], point[2]
        return None, None, None, None

    def _store_canvas_movement_hit_index(self, raster_key, move_points, delta_points):
        if raster_key is None or not getattr(self, 'show_moves', False):
            self._canvas_movement_hit_index_key = None
            self._canvas_movement_hit_index = None
            return None

        bucket_size = 32
        buckets = {}
        points_by_index = {}

        def add_point(point_type, point):
            idx, x, y, radius = self._unpack_canvas_raster_point(point)
            if idx is None or x is None or y is None:
                return
            entry = (idx, float(x), float(y), point_type, max(1.0, float(radius or 1)))
            bucket_x = int(float(x) // bucket_size)
            bucket_y = int(float(y) // bucket_size)
            buckets.setdefault((bucket_x, bucket_y), []).append(entry)
            points_by_index[idx] = entry

        for point in move_points or []:
            add_point('move', point)
        for point in delta_points or []:
            add_point('mouse_delta', point)

        hit_index = {
            "bucket_size": bucket_size,
            "buckets": buckets,
            "points_by_index": points_by_index,
        }
        self._canvas_movement_hit_index_key = raster_key
        self._canvas_movement_hit_index = hit_index
        return hit_index

    def _get_canvas_movement_hit_index(self, width, height, visible_rects, screen_rects, raster_key=None):
        if not getattr(self, 'show_moves', False):
            return None
        if raster_key is None:
            raster_key = self._make_canvas_path_raster_key(width, height, visible_rects, screen_rects)
        if getattr(self, '_canvas_movement_hit_index_key', None) == raster_key:
            return getattr(self, '_canvas_movement_hit_index', None)

        geometry = self._get_canvas_path_geometry(visible_rects, screen_rects)
        _path_segments, move_points, delta_points = self._canvas_path_geometry_to_raster_items(
            geometry,
            width,
            height,
        )
        move_points, delta_points = getattr(
            self,
            '_canvas_last_raster_hit_points',
            (move_points, delta_points),
        )
        return self._store_canvas_movement_hit_index(raster_key, move_points, delta_points)

    def _find_rasterized_movement_action_at_point(self, screen_x, screen_y):
        if not (
            getattr(self, '_canvas_has_rasterized_movement_layer', False)
            and getattr(self, 'show_moves', False)
        ):
            return None

        context = getattr(self, '_canvas_last_movement_hit_context', None)
        if context:
            width, height, visible_rects, screen_rects, raster_key = context
        else:
            canvas = getattr(self, 'canvas', None)
            if canvas is None:
                return None
            width = canvas.winfo_width()
            height = canvas.winfo_height()
            screen_rects = self._get_screen_boundary_rects('none')
            visible_rects = self._select_screen_boundary_rects(screen_rects)
            raster_key = self._make_canvas_path_raster_key(width, height, visible_rects, screen_rects)

        hit_index = self._get_canvas_movement_hit_index(
            width,
            height,
            visible_rects,
            screen_rects,
            raster_key=raster_key,
        )
        if not hit_index:
            return None

        bucket_size = hit_index.get("bucket_size", 32)
        buckets = hit_index.get("buckets", {})
        threshold = max(8, min(18, int(12 * max(float(getattr(self, 'zoom', 1.0)), 0.75))))
        bucket_x = int(float(screen_x) // bucket_size)
        bucket_y = int(float(screen_y) // bucket_size)
        span = int((threshold // bucket_size) + 2)

        closest_idx = None
        closest_score = None
        for bx in range(bucket_x - span, bucket_x + span + 1):
            for by in range(bucket_y - span, bucket_y + span + 1):
                for idx, x, y, _point_type, radius in buckets.get((bx, by), []):
                    distance = ((float(screen_x) - x) ** 2 + (float(screen_y) - y) ** 2) ** 0.5
                    max_distance = max(threshold, radius + 4)
                    if distance > max_distance:
                        continue
                    if closest_score is None or distance < closest_score:
                        closest_idx = idx
                        closest_score = distance
        return closest_idx

    def _draw_rasterized_movement_selection_overlays(self, width, height, visible_rects, screen_rects):
        if not getattr(self, 'show_moves', False):
            return

        selected = {
            idx for idx in getattr(self, 'selected_indices', []) or []
            if 0 <= idx < len(getattr(self, 'actions', []) or [])
            and self.actions[idx].type in {'move', 'mouse_delta'}
        }
        if not selected:
            return

        point_map = self._get_canvas_movement_geometry_point_map(visible_rects, screen_rects)
        pad = 80
        move_radius = max(2, int(4 * float(getattr(self, 'zoom', 1.0) or 1.0)))
        delta_radius = max(3, int(3 * float(getattr(self, 'zoom', 1.0) or 1.0)))

        for idx in selected:
            point = point_map.get(idx)
            if not point:
                continue
            point_type, raw_x, raw_y = point
            x, y = self._canvas_point_for_screen_point((raw_x, raw_y))
            if x < -pad or x > width + pad or y < -pad or y > height + pad:
                continue

            action = self.actions[idx]
            if point_type == 'mouse_delta':
                radius = delta_radius
                self.delta_items[idx] = {
                    'oval': None,
                    'action': action,
                    'preview_x': raw_x,
                    'preview_y': raw_y,
                }
                self.canvas.create_oval(
                    x - radius - 2,
                    y - radius - 2,
                    x + radius + 2,
                    y + radius + 2,
                    fill="",
                    outline="#fbbf24",
                    width=2,
                    tags=(f"delta_{idx}", "action_marker"),
                )
                self.canvas.tag_bind(f"delta_{idx}", "<Enter>", lambda e, i=idx: self.on_delta_hover(i))
                self.canvas.tag_bind(f"delta_{idx}", "<Leave>", lambda e: self.on_leave())
            else:
                radius = move_radius
                self.move_items[idx] = {'oval': None, 'action': action}
                self.canvas.create_oval(
                    x - radius - 2,
                    y - radius - 2,
                    x + radius + 2,
                    y + radius + 2,
                    fill="",
                    outline="#FFFF00",
                    width=2,
                    tags=(f"move_{idx}", "action_marker"),
                )
                self.canvas.tag_bind(f"move_{idx}", "<Enter>", lambda e, i=idx: self.on_move_hover(i))
                self.canvas.tag_bind(f"move_{idx}", "<Leave>", lambda e: self.on_leave())

    def _draw_cached_canvas_path_raster(self):
        photo = getattr(self, '_canvas_path_photo', None)
        if photo is None:
            return False
        self.canvas.create_image(0, 0, image=photo, anchor="nw", tags=("path_raster", "canvas_path_visual"))
        if self.canvas.find_withtag("action_marker"):
            self.canvas.tag_lower("path_raster", "action_marker")
        return True

    def _draw_cached_canvas_marker_raster(self):
        photo = getattr(self, '_canvas_marker_photo', None)
        if photo is None:
            return False
        self.canvas.create_image(0, 0, image=photo, anchor="nw", tags=("marker_raster", "action_marker_raster"))
        if self.canvas.find_withtag("action_marker"):
            self.canvas.tag_lower("marker_raster", "action_marker")
        return True

    def _draw_rasterized_canvas_path(self, width, height, path_segments, move_points, delta_points, raster_key=None):
        if not (path_segments or move_points or delta_points):
            return False

        try:
            from PIL import Image, ImageDraw, ImageTk
        except Exception:
            return False

        try:
            width = max(1, int(width))
            height = max(1, int(height))
            img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            pad = 80

            for segment in path_segments:
                x1, y1, x2, y2, color, line_width, dashed = segment
                if max(x1, x2) < -pad or min(x1, x2) > width + pad:
                    continue
                if max(y1, y2) < -pad or min(y1, y2) > height + pad:
                    continue
                fill = self._hex_to_rgba(color, 220)
                line_width = max(1, int(line_width))
                if dashed:
                    self._draw_dashed_pil_line(
                        draw,
                        x1,
                        y1,
                        x2,
                        y2,
                        fill=fill,
                        width=line_width,
                        dash=(5, 4),
                    )
                else:
                    draw.line((x1, y1, x2, y2), fill=fill, width=line_width)

            for point in move_points:
                _idx, x, y, radius = self._unpack_canvas_raster_point(point)
                if x is None or y is None:
                    continue
                if x < -pad or x > width + pad or y < -pad or y > height + pad:
                    continue
                r = max(2, int(radius))
                draw.ellipse((x - r, y - r, x + r, y + r), fill=(0, 255, 0, 210), outline=(255, 255, 255, 220))

            for point in delta_points:
                _idx, x, y, radius = self._unpack_canvas_raster_point(point)
                if x is None or y is None:
                    continue
                if x < -pad or x > width + pad or y < -pad or y > height + pad:
                    continue
                r = max(2, int(radius))
                draw.ellipse((x - r, y - r, x + r, y + r), fill=(20, 184, 166, 210), outline=(255, 255, 255, 220))

            self._canvas_path_photo = ImageTk.PhotoImage(img)
            self._canvas_path_raster_key = raster_key
            self.canvas.create_image(0, 0, image=self._canvas_path_photo, anchor="nw", tags=("path_raster", "canvas_path_visual"))
            if self.canvas.find_withtag("action_marker"):
                self.canvas.tag_lower("path_raster", "action_marker")
            return True
        except Exception:
            logger.debug("Failed to draw rasterized canvas path", exc_info=True)
            return False

    def _draw_rasterized_canvas_markers(self, width, height, marker_points, raster_key=None):
        if not marker_points:
            return False

        try:
            from PIL import Image, ImageDraw, ImageTk
        except Exception:
            return False

        try:
            width = max(1, int(width))
            height = max(1, int(height))
            img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            pad = 80
            draw_hold_labels = len(marker_points) <= 1500

            for point in marker_points:
                action_type = point[1] if isinstance(point, (list, tuple)) and len(point) > 1 else None
                if action_type == 'hold':
                    _idx, _kind, x1, y1, x2, y2, color, line_width, hold_duration, mid_x, mid_y = point
                    if max(x1, x2) < -pad or min(x1, x2) > width + pad:
                        continue
                    if max(y1, y2) < -pad or min(y1, y2) > height + pad:
                        continue
                    fill = self._hex_to_rgba(color, 220)
                    draw.line((x1, y1, x2, y2), fill=fill, width=max(1, int(line_width)))
                    if draw_hold_labels and hold_duration > 0.05:
                        draw.text((mid_x, mid_y - 10), f"{hold_duration:.2f}s", fill=(255, 255, 0, 220))
                    continue

                _idx, action_type, x, y, button = point
                if x < -pad or x > width + pad or y < -pad or y > height + pad:
                    continue

                if action_type == 'release':
                    radius = max(4, int(8 * float(getattr(self, 'zoom', 1.0) or 1.0)))
                    color = {
                        "left": (255, 102, 102, 220),
                        "right": (102, 102, 255, 220),
                        "middle": (170, 102, 170, 220),
                    }.get(button, (255, 102, 102, 220))
                    draw.ellipse((x - radius, y - radius, x + radius, y + radius), outline=color, width=3)
                    draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=color)
                else:
                    radius = max(5, int(10 * float(getattr(self, 'zoom', 1.0) or 1.0)))
                    color = {
                        "left": (239, 68, 68, 220),
                        "right": (59, 130, 246, 220),
                        "middle": (168, 85, 247, 220),
                    }.get(button, (239, 68, 68, 220))
                    draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color, outline=(255, 255, 255, 220), width=2)

            self._canvas_marker_photo = ImageTk.PhotoImage(img)
            self._canvas_marker_raster_key = raster_key
            self.canvas.create_image(0, 0, image=self._canvas_marker_photo, anchor="nw", tags=("marker_raster", "action_marker_raster"))
            if self.canvas.find_withtag("action_marker"):
                self.canvas.tag_lower("marker_raster", "action_marker")
            return True
        except Exception:
            logger.debug("Failed to draw rasterized canvas markers", exc_info=True)
            return False

    def _get_action_bounds(self):
        min_x = None
        min_y = None
        max_x = None
        max_y = None
        cursor_x = None
        cursor_y = None

        def include_point(raw_x, raw_y):
            nonlocal min_x, min_y, max_x, max_y
            try:
                x = float(raw_x)
                y = float(raw_y)
            except (TypeError, ValueError):
                return
            min_x = x if min_x is None else min(min_x, x)
            min_y = y if min_y is None else min(min_y, y)
            max_x = x if max_x is None else max(max_x, x)
            max_y = y if max_y is None else max(max_y, y)

        for action in getattr(self, 'actions', []) or []:
            data = getattr(action, 'data', {}) or {}
            if action.type == 'mouse_delta':
                if cursor_x is None or cursor_y is None:
                    if 'cursor_x' in data and 'cursor_y' in data:
                        try:
                            cursor_x = float(data.get('cursor_x'))
                            cursor_y = float(data.get('cursor_y'))
                        except (TypeError, ValueError):
                            cursor_x = None
                            cursor_y = None
                            continue
                        include_point(cursor_x, cursor_y)
                    else:
                        continue
                try:
                    cursor_x += float(data.get('dx', 0) or 0)
                    cursor_y += float(data.get('dy', 0) or 0)
                except (TypeError, ValueError):
                    continue
                include_point(cursor_x, cursor_y)
            elif action.type in {'move', 'click', 'release', 'scroll'} and 'x' in data and 'y' in data:
                cursor_x = data.get('x')
                cursor_y = data.get('y')
                include_point(cursor_x, cursor_y)

        if min_x is None or min_y is None or max_x is None or max_y is None:
            return None

        if max_x <= min_x:
            max_x = min_x + 1.0
        if max_y <= min_y:
            max_y = min_y + 1.0
        return min_x, min_y, max_x, max_y

    def _action_bounds_visible_ratio(self, bounds):
        if not bounds:
            return 1.0

        canvas_width = max(1, int(self.canvas.winfo_width()))
        canvas_height = max(1, int(self.canvas.winfo_height()))
        zoom = max(0.001, float(getattr(self, 'zoom', 1.0) or 1.0))
        pan_x = float(getattr(self, 'pan_x', 0.0) or 0.0)
        pan_y = float(getattr(self, 'pan_y', 0.0) or 0.0)

        left, top, right, bottom = bounds
        view_left = (0.0 - pan_x) / zoom
        view_top = (0.0 - pan_y) / zoom
        view_right = (float(canvas_width) - pan_x) / zoom
        view_bottom = (float(canvas_height) - pan_y) / zoom

        overlap_width = max(0.0, min(right, view_right) - max(left, view_left))
        overlap_height = max(0.0, min(bottom, view_bottom) - max(top, view_top))
        bounds_area = max(1.0, (right - left) * (bottom - top))
        return (overlap_width * overlap_height) / bounds_area

    def _fit_view_to_action_bounds(self, bounds):
        if not bounds:
            return False

        canvas_width = max(1, int(self.canvas.winfo_width()))
        canvas_height = max(1, int(self.canvas.winfo_height()))
        if canvas_width <= 1 or canvas_height <= 1:
            return False

        left, top, right, bottom = bounds
        bounds_width = max(1.0, right - left)
        bounds_height = max(1.0, bottom - top)
        margin = min(80.0, max(24.0, min(canvas_width, canvas_height) * 0.12))
        fit_width = max(1.0, canvas_width - (margin * 2.0))
        fit_height = max(1.0, canvas_height - (margin * 2.0))
        try:
            current_zoom = float(getattr(self, 'zoom', 1.0) or 1.0)
        except (TypeError, ValueError):
            current_zoom = 1.0
        if not math.isfinite(current_zoom):
            current_zoom = 1.0
        current_zoom = max(CANVAS_MIN_ZOOM, current_zoom)
        fit_zoom = max(CANVAS_MIN_ZOOM, min(fit_width / bounds_width, fit_height / bounds_height))
        self.zoom = min(current_zoom, fit_zoom)

        center_x = left + (bounds_width / 2.0)
        center_y = top + (bounds_height / 2.0)
        self.pan_x = (canvas_width / 2.0) - (center_x * self.zoom)
        self.pan_y = (canvas_height / 2.0) - (center_y * self.zoom)
        if hasattr(self, "zoom_label"):
            self.zoom_label.config(text=f"{int(self.zoom * 100)}%")
        return True

    def _ensure_initial_view_contains_footage_source(self):
        rect = self._get_initial_footage_source_rect()
        if not rect:
            return False
        return self._fit_view_to_action_bounds(rect)

    def _ensure_initial_view_contains_actions(self):
        bounds = self._get_action_bounds()
        if not bounds:
            return False

        if self._action_bounds_visible_ratio(bounds) >= 0.05:
            return False

        return self._fit_view_to_action_bounds(bounds)

    def _find_canvas_action_at_point(self, screen_x, screen_y):
        """Fallback hit-test for rasterized movement points."""
        movement_idx = self._find_rasterized_movement_action_at_point(screen_x, screen_y)
        if movement_idx is not None:
            return movement_idx

        closest_idx = None
        closest_score = None
        threshold = max(8, min(18, int(12 * max(float(getattr(self, 'zoom', 1.0)), 0.75))))
        screen_rects = self._get_screen_boundary_rects('none')
        visible_rects = self._select_screen_boundary_rects(screen_rects)
        active_screen_rect = None
        use_raster_path = bool(getattr(self, '_canvas_has_rasterized_movement_layer', False))

        def display_point(raw_x, raw_y, preferred_rect=None):
            effective = self._effective_screen_point((raw_x, raw_y), screen_rects, preferred_rect=preferred_rect)
            if effective is None:
                return None
            if self._screen_rects_are_usable(visible_rects) and not self._point_in_any_rect(effective, visible_rects):
                return None
            return self._canvas_point_for_screen_point(effective)

        last_action_raw_x = None
        last_action_raw_y = None
        for idx in self._get_canvas_draw_action_indices(use_raster_path):
            if idx >= len(getattr(self, 'actions', []) or []):
                continue
            action = self.actions[idx]

            if action.type == 'mouse_delta':
                if last_action_raw_x is None or last_action_raw_y is None:
                    canvas_width = max(1, self.canvas.winfo_width())
                    canvas_height = max(1, self.canvas.winfo_height())
                    last_action_raw_x = (canvas_width / 2 - self.pan_x) / max(self.zoom, 0.001)
                    last_action_raw_y = (canvas_height / 2 - self.pan_y) / max(self.zoom, 0.001)

                last_action_raw_x += int(action.data.get('dx', 0) or 0)
                last_action_raw_y += int(action.data.get('dy', 0) or 0)
                effective = self._effective_screen_point(
                    (last_action_raw_x, last_action_raw_y),
                    screen_rects,
                    preferred_rect=active_screen_rect,
                )
                if effective is not None:
                    last_action_raw_x, last_action_raw_y = effective
                    active_screen_rect = self._screen_rect_for_point(effective, screen_rects) or active_screen_rect
                if not self._canvas_action_type_visible(action):
                    continue
                point = display_point(last_action_raw_x, last_action_raw_y, preferred_rect=active_screen_rect)
                if point is None:
                    continue
                x, y = point
            elif 'x' in action.data and 'y' in action.data:
                last_action_raw_x = action.data['x']
                last_action_raw_y = action.data['y']
                effective = self._effective_screen_point(
                    (last_action_raw_x, last_action_raw_y),
                    screen_rects,
                    preferred_rect=active_screen_rect,
                )
                if effective is not None:
                    last_action_raw_x, last_action_raw_y = effective
                    active_screen_rect = self._screen_rect_for_point(effective, screen_rects) or active_screen_rect
                if not self._canvas_action_type_visible(action):
                    continue
                point = display_point(last_action_raw_x, last_action_raw_y, preferred_rect=active_screen_rect)
                if point is None:
                    continue
                x, y = point
            else:
                continue

            distance = ((screen_x - x) ** 2 + (screen_y - y) ** 2) ** 0.5
            if distance > threshold:
                continue
            if closest_score is None or distance < closest_score:
                closest_idx = idx
                closest_score = distance

        return closest_idx
     
    def draw_path(self, redraw_timeline=True, refresh_list=True, update_dirty=None):
        if update_dirty is None:
            update_dirty = bool(redraw_timeline or refresh_list)

        background_mode = self._resolve_canvas_background_mode()
        canvas_width = self.canvas.winfo_width()
        canvas_height = self.canvas.winfo_height()
        footage_img = None
        footage_frame = None
        preview_img = None
        background_source_rect = None
        if background_mode == 'footage':
            footage_img, footage_frame = self._get_footage_background()
            if isinstance(footage_frame, dict):
                background_source_rect = footage_frame.get('source_rect')
        elif background_mode == 'preview':
            preview_img = getattr(self, 'target_screenshot', None)
            background_source_rect = self._valid_screen_rect(getattr(self, 'target_preview_rect', None))

        background_key = (
            background_mode,
            id(footage_img or preview_img),
            tuple(background_source_rect) if isinstance(background_source_rect, (list, tuple)) else None,
            int(canvas_width),
            int(canvas_height),
            round(float(getattr(self, 'zoom', 1.0) or 1.0), 4),
            round(float(getattr(self, 'pan_x', 0.0) or 0.0), 2),
            round(float(getattr(self, 'pan_y', 0.0) or 0.0), 2),
            round(float(getattr(self, 'preview_alpha', 0.7) or 0.7), 3),
            footage_frame.get('timestamp') if isinstance(footage_frame, dict) else None,
        )
        background_changed = getattr(self, '_background_visual_key', None) != background_key
        if background_changed:
            self.canvas.delete("background")
            self._background_visual_key = background_key

        # Keep the video layer alive while rebuilding paths, markers and
        # selection overlays. This is the key difference from delete("all"):
        # editing a move no longer blanks the preview while the foreground is
        # being regenerated.
        if all(hasattr(self.canvas, name) for name in ("addtag_all", "dtag")):
            self.canvas.addtag_all("render_old")
            self.canvas.dtag("background", "render_old")
            self.canvas.delete("render_old")
        else:
            # Lightweight canvas doubles used by headless checks may not
            # implement tag operations; retain the old behavior there.
            self.canvas.delete("all")

        footage_cursor_frame = None
        screen_boundary_rects = None
        all_screen_boundary_rects = None

        if background_mode == 'footage':
            if footage_img is not None and background_changed:
                source_rect = background_source_rect
                all_screen_boundary_rects = self._get_screen_boundary_rects('footage', footage_img, source_rect)
                screen_boundary_rects = self._select_screen_boundary_rects(all_screen_boundary_rects, footage_frame)
                self._draw_background_image(
                    footage_img,
                    0.92,
                    source_rect=source_rect,
                    visible_rects=screen_boundary_rects,
                )
                footage_cursor_frame = footage_frame
        elif background_mode == 'preview':
            if preview_img is not None and background_changed:
                preview_source_rect = background_source_rect
                all_screen_boundary_rects = self._get_screen_boundary_rects(
                    'preview',
                    preview_img,
                    preview_source_rect,
                )
                screen_boundary_rects = self._select_screen_boundary_rects(all_screen_boundary_rects)
                self._draw_background_image(
                    preview_img,
                    self.preview_alpha,
                    source_rect=preview_source_rect,
                    visible_rects=screen_boundary_rects,
                )
        
        if self.show_grid:
            self.draw_grid()
        
        self.click_items = {}
        self.move_items = {}
        self.delta_items = {}
        use_raster_path = self._should_rasterize_canvas_path() and self._canvas_raster_supported()
        path_segments = []
        move_points = []
        delta_points = []
        self._canvas_has_rasterized_movement_layer = bool(use_raster_path)

        prev_path_raw_x, prev_path_raw_y = None, None
        prev_path_idx = None
        last_action_raw_x, last_action_raw_y = None, None
        active_screen_rect = None
        click_stack = []
        
        
        if screen_boundary_rects is None:
            all_screen_boundary_rects = self._get_screen_boundary_rects(background_mode)
            screen_boundary_rects = self._select_screen_boundary_rects(all_screen_boundary_rects)
        if all_screen_boundary_rects is None:
            all_screen_boundary_rects = screen_boundary_rects
        coordinate_screen_rects = self._get_screen_boundary_rects('none')
        if not self._screen_rects_are_usable(coordinate_screen_rects):
            coordinate_screen_rects = all_screen_boundary_rects
        self._draw_screen_boundaries(screen_boundary_rects)

        if not (
            getattr(self, 'show_path', True)
            or getattr(self, 'show_moves', False)
            or getattr(self, 'show_clicks', True)
            or getattr(self, 'show_holds', True)
        ):
            self._draw_footage_cursor_marker(footage_cursor_frame)
            if self.rubber_band_active and self.rubber_band_rect:
                x1, y1, x2, y2 = self.rubber_band_rect
                self.canvas.create_rectangle(x1, y1, x2, y2, outline="cyan", width=2, dash=(5, 5), tags="rubberband")
            if update_dirty and hasattr(self, '_update_dirty_state'):
                self._update_dirty_state()
            elif hasattr(self, '_refresh_stats_label'):
                self._refresh_stats_label()
            if refresh_list and hasattr(self, 'refresh_action_list'):
                self.refresh_action_list()
            if redraw_timeline:
                self.draw_timeline()
            self.update_zoom_label()
            return

        raster_key = None
        reuse_raster_path = False
        if use_raster_path:
            raster_key = self._make_canvas_path_raster_key(
                canvas_width,
                canvas_height,
                screen_boundary_rects,
                coordinate_screen_rects,
            )
            reuse_raster_path = (
                getattr(self, '_canvas_path_raster_key', None) == raster_key
                and getattr(self, '_canvas_path_photo', None) is not None
            )
        self._canvas_last_movement_hit_context = (
            canvas_width,
            canvas_height,
            screen_boundary_rects,
            coordinate_screen_rects,
            raster_key,
        ) if use_raster_path else None

        should_rasterize_markers = getattr(self, '_should_rasterize_canvas_markers', lambda: False)
        use_raster_markers = should_rasterize_markers() and self._canvas_raster_supported()
        marker_raster_key = None
        reuse_marker_raster = False
        marker_points = []
        self._canvas_has_rasterized_marker_layer = bool(use_raster_markers)
        if use_raster_markers:
            marker_raster_key = self._make_canvas_marker_raster_key(
                canvas_width,
                canvas_height,
                screen_boundary_rects,
                coordinate_screen_rects,
            )
            reuse_marker_raster = (
                getattr(self, '_canvas_marker_raster_key', None) == marker_raster_key
                and getattr(self, '_canvas_marker_photo', None) is not None
            )
            if not reuse_marker_raster:
                marker_geometry = self._get_canvas_marker_geometry(
                    screen_boundary_rects,
                    coordinate_screen_rects,
                )
                marker_points = self._canvas_marker_geometry_to_raster_items(
                    marker_geometry,
                    canvas_width,
                    canvas_height,
                )

        if (
            use_raster_path
            and reuse_raster_path
            and use_raster_markers
            and reuse_marker_raster
            and not getattr(self, 'selected_indices', [])
        ):
            self._draw_cached_canvas_path_raster()
            self._draw_cached_canvas_marker_raster()
            self._draw_footage_cursor_marker(footage_cursor_frame)
            if self.rubber_band_active and self.rubber_band_rect:
                x1, y1, x2, y2 = self.rubber_band_rect
                self.canvas.create_rectangle(x1, y1, x2, y2, outline="cyan", width=2, dash=(5, 5), tags="rubberband")
            if update_dirty and hasattr(self, '_update_dirty_state'):
                self._update_dirty_state()
            elif hasattr(self, '_refresh_stats_label'):
                self._refresh_stats_label()
            if refresh_list and hasattr(self, 'refresh_action_list'):
                self.refresh_action_list()
            if redraw_timeline:
                self.draw_timeline()
            self.update_zoom_label()
            return

        def display_point(raw_x, raw_y, preferred_rect=None):
            effective = self._effective_screen_point(
                (raw_x, raw_y),
                coordinate_screen_rects,
                preferred_rect=preferred_rect,
            )
            if effective is None:
                effective = (raw_x, raw_y)
            canvas_x, canvas_y = self._canvas_point_for_screen_point(effective)
            visible = (
                not self._screen_rects_are_usable(screen_boundary_rects)
                or self._point_in_any_rect(effective, screen_boundary_rects)
            )
            return effective[0], effective[1], canvas_x, canvas_y, visible

        def canvas_point_visible(canvas_x, canvas_y, pad=80):
            return (
                -pad <= canvas_x <= canvas_width + pad
                and -pad <= canvas_y <= canvas_height + pad
            )

        for idx in self._get_canvas_draw_action_indices(use_raster_path, use_raster_markers):
            if idx >= len(self.actions):
                continue
            action = self.actions[idx]

            if action.type == 'mouse_delta':
                dx = int(action.data.get('dx', 0) or 0)
                dy = int(action.data.get('dy', 0) or 0)

                if last_action_raw_x is None or last_action_raw_y is None:
                    canvas_width = max(1, self.canvas.winfo_width())
                    canvas_height = max(1, self.canvas.winfo_height())
                    last_action_raw_x = (canvas_width / 2 - self.pan_x) / max(self.zoom, 0.001)
                    last_action_raw_y = (canvas_height / 2 - self.pan_y) / max(self.zoom, 0.001)
                    last_action_raw_x, last_action_raw_y, _prev_cx, _prev_cy, _initial_visible = display_point(
                        last_action_raw_x,
                        last_action_raw_y,
                        preferred_rect=active_screen_rect,
                    )
                    active_screen_rect = (
                        self._screen_rect_for_point((last_action_raw_x, last_action_raw_y), coordinate_screen_rects)
                        or active_screen_rect
                    )
                    prev_path_raw_x, prev_path_raw_y = last_action_raw_x, last_action_raw_y

                raw_x = last_action_raw_x + dx
                raw_y = last_action_raw_y + dy
                raw_x, raw_y, x, y, point_visible = display_point(
                    raw_x,
                    raw_y,
                    preferred_rect=active_screen_rect,
                )
                point_visible = point_visible and canvas_point_visible(x, y)
                active_screen_rect = (
                    self._screen_rect_for_point((raw_x, raw_y), coordinate_screen_rects)
                    or active_screen_rect
                )

                if prev_path_raw_x is not None and self.show_path:
                    if not use_raster_path:
                        self._draw_canvas_screen_path_line(
                            (prev_path_raw_x, prev_path_raw_y),
                            (raw_x, raw_y),
                            color="#14b8a6",
                            width=2,
                            dash=(3, 2),
                            tags=("delta_path", f"path_from_{prev_path_idx}", f"path_to_{idx}"),
                            visible_rects=screen_boundary_rects,
                            screen_rects=coordinate_screen_rects,
                        )

                radius = max(3, int(3 * self.zoom))
                if not self.show_moves:
                    prev_path_raw_x, prev_path_raw_y = raw_x, raw_y
                    last_action_raw_x, last_action_raw_y = raw_x, raw_y
                    continue

                if use_raster_path and point_visible:
                    self.delta_items[idx] = {
                        'oval': None,
                        'action': action,
                        'preview_x': raw_x,
                        'preview_y': raw_y,
                    }
                    if idx in self.selected_indices:
                        self.canvas.create_oval(
                            x-radius-2,
                            y-radius-2,
                            x+radius+2,
                            y+radius+2,
                            fill="",
                            outline="#fbbf24",
                            width=2,
                            tags=(f"delta_{idx}", "action_marker"),
                        )
                elif point_visible:
                    if idx in self.selected_indices:
                        self.canvas.create_oval(
                            x-radius-2,
                            y-radius-2,
                            x+radius+2,
                            y+radius+2,
                            fill="",
                            outline="#fbbf24",
                            width=2,
                            tags=(f"delta_{idx}", "action_marker"),
                        )

                    oval = self.canvas.create_oval(
                        x-radius,
                        y-radius,
                        x+radius,
                        y+radius,
                        fill="#14b8a6",
                        outline="white",
                        width=1,
                        tags=(f"delta_{idx}", "action_marker"),
                    )
                    self.canvas.create_text(
                        x,
                        y,
                        text="Δ",
                        fill="#ecfeff",
                        font=("Arial", max(7, int(8*self.zoom)), "bold"),
                        tags=(f"delta_{idx}", "action_marker"),
                    )

                    self.delta_items[idx] = {
                        'oval': oval,
                        'action': action,
                        'preview_x': raw_x,
                        'preview_y': raw_y,
                    }
                    self.canvas.tag_bind(f"delta_{idx}", "<Enter>", lambda e, i=idx: self.on_delta_hover(i))
                    self.canvas.tag_bind(f"delta_{idx}", "<Leave>", lambda e: self.on_leave())

                prev_path_raw_x, prev_path_raw_y = raw_x, raw_y
                prev_path_idx = idx
                last_action_raw_x, last_action_raw_y = raw_x, raw_y
                continue

            if 'x' in action.data and 'y' in action.data:
                raw_x = action.data['x']
                raw_y = action.data['y']
                raw_x, raw_y, x, y, point_visible = display_point(
                    raw_x,
                    raw_y,
                    preferred_rect=active_screen_rect,
                )
                point_visible = point_visible and canvas_point_visible(x, y)
                active_screen_rect = (
                    self._screen_rect_for_point((raw_x, raw_y), coordinate_screen_rects)
                    or active_screen_rect
                )
                last_action_raw_x, last_action_raw_y = raw_x, raw_y
                
                # Draw move lines (path visible) - NEVER draw between hold click and its release
                if prev_path_raw_x is not None and self.show_path:
                    draw_this_path = True
                    
                    # CRITICAL CHECK: If drawing to a release, find its click and check position
                    if action.type == 'release':
                        button = action.data.get('button', 'left')
                        curr_x, curr_y = action.data.get('x'), action.data.get('y')
                        matching_click = None
                        for pending_click in reversed(click_stack):
                            if pending_click.get('button') == button:
                                matching_click = pending_click
                                break

                        if matching_click and matching_click.get('raw_x') == curr_x and matching_click.get('raw_y') == curr_y:
                            # This is a hold; don't draw the green movement path.
                            draw_this_path = False
                    
                    # Draw if not a hold
                    if draw_this_path:
                        line_width = min(1 + idx * 0.01, 3)
                        if not use_raster_path:
                            self._draw_canvas_screen_path_line(
                                (prev_path_raw_x, prev_path_raw_y),
                                (raw_x, raw_y),
                                color="#00FF00",
                                width=line_width,
                                tags=("path", f"path_from_{prev_path_idx}", f"path_to_{idx}"),
                                visible_rects=screen_boundary_rects,
                                screen_rects=coordinate_screen_rects,
                            )
                
                # Draw move action points (if enabled)
                if action.type == 'move' and self.show_moves and point_visible:
                    r = max(2, int(4 * self.zoom))
                    if use_raster_path:
                        self.move_items[idx] = {'oval': None, 'action': action}
                        if idx in self.selected_indices:
                            self.canvas.create_oval(
                                x-r-2,
                                y-r-2,
                                x+r+2,
                                y+r+2,
                                fill="",
                                outline="#FFFF00",
                                width=2,
                                tags=(f"move_{idx}", "action_marker"),
                            )
                    else:
                        if idx in self.selected_indices:
                            self.canvas.create_oval(
                                x-r-2,
                                y-r-2,
                                x+r+2,
                                y+r+2,
                                fill="",
                                outline="#FFFF00",
                                width=2,
                                tags=(f"move_{idx}", "action_marker"),
                            )

                        oval = self.canvas.create_oval(
                            x-r,
                            y-r,
                            x+r,
                            y+r,
                            fill="#00FF00",
                            outline="white",
                            width=1,
                            tags=(f"move_{idx}", "action_marker"),
                        )
                        self.move_items[idx] = {'oval': oval, 'action': action}
                        self.canvas.tag_bind(f"move_{idx}", "<Enter>", lambda e, i=idx: self.on_move_hover(i))
                        self.canvas.tag_bind(f"move_{idx}", "<Leave>", lambda e: self.on_leave())
                
                # Hold visualization with duration info
                if action.type == 'click':
                    click_stack.append({'idx': idx, 'x': x, 'y': y, 'button': action.data.get('button', 'left'),
                                       'raw_x': action.data.get('x'), 'raw_y': action.data.get('y'),
                                       'effective_raw_x': raw_x, 'effective_raw_y': raw_y,
                                       'timestamp': action.timestamp})
                elif action.type == 'release' and click_stack:
                    # Pair each release with the pending press of the same
                    # button (L-down, R-down, L-up must not consume R).
                    release_button = action.data.get('button', 'left')
                    click_index = None
                    for i in range(len(click_stack) - 1, -1, -1):
                        if click_stack[i].get('button', 'left') == release_button:
                            click_index = i
                            break
                    if click_index is None:
                        continue
                    click_info = click_stack.pop(click_index)
                    # Calculate hold duration
                    hold_duration = max(0.0, action.timestamp - click_info['timestamp'])
                    
                    # Color and thickness based on duration
                    if hold_duration < 0.1:
                        color = "#FFA500"  # Orange - quick
                        hold_width = 3
                    elif hold_duration < 0.5:
                        color = "#FF6B00"  # Orange-red - medium
                        hold_width = 5
                    else:
                        color = "#FF0000"  # Red - long hold
                        hold_width = 7
                    
                    if getattr(self, 'show_holds', True):
                        mid_x = (click_info['x'] + x) / 2
                        mid_y = (click_info['y'] + y) / 2
                        if use_raster_markers and idx not in self.selected_indices:
                            if not reuse_marker_raster:
                                marker_points.append((
                                    None,
                                    'hold',
                                    click_info['x'],
                                    click_info['y'],
                                    x,
                                    y,
                                    color,
                                    hold_width,
                                    hold_duration,
                                    mid_x,
                                    mid_y,
                                ))
                        else:
                            # Draw hold line with arrow
                            self._draw_canvas_screen_path_line(
                                (click_info.get('effective_raw_x', click_info.get('raw_x')), click_info.get('effective_raw_y', click_info.get('raw_y'))),
                                (raw_x, raw_y),
                                color=color,
                                width=hold_width,
                                dash=(8, 4),
                                tags=("hold", "action_marker"),
                                arrow=tk.LAST,
                                visible_rects=screen_boundary_rects,
                                screen_rects=coordinate_screen_rects,
                            )

                            # Add duration label
                            if hold_duration > 0.05:  # Only show label for meaningful holds
                                self.canvas.create_text(mid_x, mid_y - 10, text=f"{hold_duration:.2f}s",
                                                      fill="yellow", font=("Arial", 10, "bold"),
                                                      tags=("hold_label", "action_marker"))
                    
                    # Draw release point (hollow circle) - NOW SELECTABLE!
                    if getattr(self, 'show_clicks', True) and point_visible:
                        r = max(4, int(8 * self.zoom))
                        r_hitbox = max(6, int(10 * self.zoom))  # Precise hitbox aligned with visuals
                        release_color = {"left": "#FF6666", "right": "#6666FF", "middle": "#AA66AA"}.get(
                            action.data.get('button', 'left'), "#FF6666")

                        if use_raster_markers and idx not in self.selected_indices:
                            if not reuse_marker_raster:
                                marker_points.append((idx, 'release', x, y, action.data.get('button', 'left')))
                            prev_path_raw_x, prev_path_raw_y = raw_x, raw_y
                            continue
                        
                        # Selection glow for release
                        if idx in self.selected_indices:
                            self.canvas.create_oval(x-r-4, y-r-4, x+r+4, y+r+4,
                                                  fill="", outline="#FFFF00", width=3,
                                                  tags=(f"release_{idx}", "action_marker"))
                        
                        # Larger invisible hitbox
                        self.canvas.create_oval(x-r_hitbox, y-r_hitbox, x+r_hitbox, y+r_hitbox,
                                                fill="", outline="", tags=(f"release_{idx}", "action_marker"))
                        
                        # Release point (hollow)
                        oval = self.canvas.create_oval(x-r, y-r, x+r, y+r,
                                                       fill="", outline=release_color,
                                                       width=3, tags=(f"release_{idx}", "action_marker"))
                        # Small center dot
                        self.canvas.create_oval(x-2, y-2, x+2, y+2,
                                              fill=release_color, outline="",
                                              tags=(f"release_{idx}", "action_marker"))
                        self.click_items[idx] = {'oval': oval, 'action': action}
                        self.canvas.tag_bind(f"release_{idx}", "<Enter>",
                                            lambda e, i=idx: self.on_release_hover(i))
                        self.canvas.tag_bind(f"release_{idx}", "<Leave>",
                                            lambda e: self.on_leave())
                
                # Click points
                if action.type == 'click' and getattr(self, 'show_clicks', True) and point_visible:
                    r = max(5, int(10 * self.zoom))
                    r_hitbox = max(7, int(12 * self.zoom))  # Precise hitbox aligned with visuals
                    btn = action.data.get('button', 'left')
                    color = {"left": "red", "right": "blue", "middle": "purple"}.get(btn, "red")

                    if use_raster_markers and idx not in self.selected_indices:
                        if not reuse_marker_raster:
                            marker_points.append((idx, 'click', x, y, btn))
                        prev_path_raw_x, prev_path_raw_y = raw_x, raw_y
                        continue
                    
                    # Selection glow
                    if idx in self.selected_indices:
                        self.canvas.create_oval(x-r-5, y-r-5, x+r+5, y+r+5, fill="", outline="#FFFF00",
                                               width=4, tags=(f"glow_{idx}", "action_marker"))
                    
                    # Larger invisible hitbox
                    self.canvas.create_oval(x-r_hitbox, y-r_hitbox, x+r_hitbox, y+r_hitbox,
                                            fill="", outline="", tags=(f"click_{idx}", "action_marker"))
                    
                    oval = self.canvas.create_oval(x-r, y-r, x+r, y+r, fill=color, outline="white",
                                                   width=2, tags=(f"click_{idx}", "action_marker"))
                    self.click_items[idx] = {'oval': oval, 'action': action}
                    self.canvas.tag_bind(f"click_{idx}", "<Enter>", lambda e, i=idx: self.on_hover(i))
                    self.canvas.tag_bind(f"click_{idx}", "<Leave>", lambda e: self.on_leave())
                
                prev_path_raw_x, prev_path_raw_y = raw_x, raw_y
                prev_path_idx = idx

        raster_path_ok = True
        if use_raster_path:
            if reuse_raster_path:
                raster_path_ok = bool(self._draw_cached_canvas_path_raster())
            else:
                geometry = self._get_canvas_path_geometry(
                    screen_boundary_rects,
                    coordinate_screen_rects,
                )
                path_segments, move_points, delta_points = self._canvas_path_geometry_to_raster_items(
                    geometry,
                    canvas_width,
                    canvas_height,
                )
                hit_move_points, hit_delta_points = getattr(
                    self,
                    '_canvas_last_raster_hit_points',
                    (move_points, delta_points),
                )
                self._store_canvas_movement_hit_index(raster_key, hit_move_points, hit_delta_points)
                raster_path_ok = bool(self._draw_rasterized_canvas_path(
                    canvas_width,
                    canvas_height,
                    path_segments,
                    move_points,
                    delta_points,
                    raster_key=raster_key,
                ))
            if raster_path_ok:
                self._draw_rasterized_movement_selection_overlays(
                    canvas_width,
                    canvas_height,
                    screen_boundary_rects,
                    coordinate_screen_rects,
                )

        raster_marker_ok = True
        if use_raster_markers:
            if reuse_marker_raster:
                raster_marker_ok = bool(self._draw_cached_canvas_marker_raster())
            else:
                raster_marker_ok = bool(self._draw_rasterized_canvas_markers(
                    canvas_width,
                    canvas_height,
                    marker_points,
                    raster_key=marker_raster_key,
                ))

        # Rasterization is an optimization, never a correctness requirement.
        # If PhotoImage/Pillow/Tk fails during a rebuild, immediately retry the
        # same frame with individual canvas items so moves cannot disappear.
        if (use_raster_path and not raster_path_ok) or (use_raster_markers and not raster_marker_ok):
            if use_raster_path and not raster_path_ok:
                decision = getattr(self, '_canvas_raster_path_decision', None)
                self._canvas_raster_path_disabled_key = decision[0] if decision else None
            if use_raster_markers and not raster_marker_ok:
                decision = getattr(self, '_canvas_raster_marker_decision', None)
                self._canvas_raster_marker_disabled_key = decision[0] if decision else None
            return self.draw_path(
                redraw_timeline=redraw_timeline,
                refresh_list=refresh_list,
                update_dirty=update_dirty,
            )

        self._draw_footage_cursor_marker(footage_cursor_frame)

        # Draw rubber band if active
        if self.rubber_band_active and self.rubber_band_rect:
            x1, y1, x2, y2 = self.rubber_band_rect
            self.canvas.create_rectangle(x1, y1, x2, y2, outline="cyan", width=2, dash=(5, 5), tags="rubberband")

        if update_dirty and hasattr(self, '_update_dirty_state'):
            self._update_dirty_state()
        elif hasattr(self, '_refresh_stats_label'):
            self._refresh_stats_label()

        if refresh_list and hasattr(self, 'refresh_action_list'):
            self.refresh_action_list()
        
        if redraw_timeline:
            self.draw_timeline()
        self.update_zoom_label()
    
    def update_zoom_label(self):
        self.zoom_label.config(text=f"{int(self.zoom*100)}%")

    def _canvas_event_to_real_position(self, event):
        return (
            (float(event.x) - float(self.pan_x)) / max(float(self.zoom), 0.001),
            (float(event.y) - float(self.pan_y)) / max(float(self.zoom), 0.001),
        )

    def _start_canvas_action_drag(self, start_real_x, start_real_y):
        self.drag_offsets = {}
        self.drag_preferred_screen_rects = {}
        screen_rects = self._get_screen_boundary_rects('none')
        for idx in self.selected_indices:
            if idx < len(self.actions) and 'x' in self.actions[idx].data and 'y' in self.actions[idx].data:
                self.drag_offsets[idx] = (
                    int(self.actions[idx].data['x']),
                    int(self.actions[idx].data['y']),
                )
                self.drag_preferred_screen_rects[idx] = self._screen_rect_for_point(
                    self.drag_offsets[idx],
                    screen_rects,
                )

        self.drag_start_real_x = float(start_real_x)
        self.drag_start_real_y = float(start_real_y)

    def _apply_canvas_action_drag(self, current_real_x, current_real_y):
        if not getattr(self, 'drag_offsets', None):
            return False

        start_x = float(getattr(self, 'drag_start_real_x', current_real_x))
        start_y = float(getattr(self, 'drag_start_real_y', current_real_y))
        delta_x = float(current_real_x) - start_x
        delta_y = float(current_real_y) - start_y
        changed = False
        changed_indices = []
        screen_rects = self._get_screen_boundary_rects('none')

        for idx in self.selected_indices:
            if idx >= len(self.actions) or idx not in self.drag_offsets:
                continue

            action = self.actions[idx]
            if 'x' not in action.data or 'y' not in action.data:
                continue

            orig_x, orig_y = self.drag_offsets[idx]
            new_x = int(round(orig_x + delta_x))
            new_y = int(round(orig_y + delta_y))
            if self.snap_to_grid:
                new_x, new_y = self.snap_to_grid_coords(new_x, new_y)
            preferred_rect = getattr(self, 'drag_preferred_screen_rects', {}).get(idx)
            clamped = self._clamp_point_to_screen_rects(
                (new_x, new_y),
                screen_rects,
                preferred_rect=preferred_rect,
            )
            if clamped is not None:
                new_x, new_y = clamped
                self.drag_preferred_screen_rects[idx] = (
                    self._screen_rect_for_point((new_x, new_y), screen_rects)
                    or preferred_rect
                )

            if action.data.get('x') == new_x and action.data.get('y') == new_y:
                continue

            action.data['x'] = new_x
            action.data['y'] = new_y

            if 'client_x' in action.data:
                action.data['client_x'] = action.data['x']
                action.data['client_y'] = action.data['y']

            changed = True
            changed_indices.append(idx)

        self._last_canvas_drag_indices = changed_indices
        return changed

    def _update_move_drag_incrementally(self):
        """Update only moved markers and their adjacent path edges.

        A normal canvas redraw rebuilds the complete foreground. During a move
        drag that is unnecessary: one action changes at most the two path edges
        incident to it. Return False for cases such as rasterized paths or raw
        mouse deltas, so the caller can use the safe full redraw path.
        """
        changed_indices = list(getattr(self, '_last_canvas_drag_indices', []) or [])
        if not changed_indices or not all(
            0 <= idx < len(getattr(self, 'actions', []) or [])
            and self.actions[idx].type == 'move'
            for idx in changed_indices
        ):
            return False
        if getattr(self, '_canvas_has_rasterized_movement_layer', False):
            return False

        actions = self.actions
        screen_rects = self._get_screen_boundary_rects('none')
        visible_rects = self._select_screen_boundary_rects(screen_rects)

        def point_for(index):
            if index is None or index < 0 or index >= len(actions):
                return None
            data = getattr(actions[index], 'data', {}) or {}
            if 'x' not in data or 'y' not in data:
                return None
            effective = self._effective_screen_point((data['x'], data['y']), screen_rects)
            if effective is None:
                return None
            return effective

        def neighbor(index, direction):
            cursor = index + direction
            while 0 <= cursor < len(actions):
                action_type = getattr(actions[cursor], 'type', '')
                if action_type == 'mouse_delta':
                    return None
                if point_for(cursor) is not None:
                    return cursor
                cursor += direction
            return None

        # Resolve the complete affected set before touching the canvas.  If a
        # sequence contains a mouse-delta boundary (or a malformed point), the
        # caller can fall back to one coherent full redraw without leaving a
        # half-deleted edge visible for one frame.
        updates = []
        for idx in changed_indices:
            previous_idx = neighbor(idx, -1)
            next_idx = neighbor(idx, 1)
            current_point = point_for(idx)
            if current_point is None:
                return False

            def edge_exists(left_idx, right_idx):
                if left_idx is None or right_idx is None:
                    return False
                find_withtag = getattr(self.canvas, 'find_withtag', None)
                if find_withtag is None:
                    # Tk canvases expose find_withtag; a lightweight test
                    # canvas may not, so retain the safe redraw behavior.
                    return True
                try:
                    return bool(
                        find_withtag(f"path_from_{left_idx}")
                        or find_withtag(f"path_to_{right_idx}")
                    )
                except Exception:
                    return True

            updates.append({
                'idx': idx,
                'previous_idx': previous_idx,
                'next_idx': next_idx,
                'current_point': current_point,
                'previous_point': point_for(previous_idx),
                'next_point': point_for(next_idx),
                # Hold releases intentionally have no normal path edge. Keep
                # that topology unchanged while the move is dragged.
                'previous_edge': edge_exists(previous_idx, idx),
                'next_edge': edge_exists(idx, next_idx),
            })

        for update in updates:
            idx = update['idx']
            previous_idx = update['previous_idx']
            next_idx = update['next_idx']
            current_point = update['current_point']
            previous_point = update['previous_point']
            next_point = update['next_point']
            self.canvas.delete(f"path_from_{idx}")
            self.canvas.delete(f"path_to_{idx}")

            if (
                getattr(self, 'show_path', True)
                and update['previous_edge']
                and previous_idx is not None
                and previous_point is not None
            ):
                self._draw_canvas_screen_path_line(
                    previous_point,
                    current_point,
                    color="#00FF00",
                    width=min(1 + idx * 0.01, 3),
                    tags=("path", f"path_from_{previous_idx}", f"path_to_{idx}"),
                    visible_rects=visible_rects,
                    screen_rects=screen_rects,
                )

            if (
                getattr(self, 'show_path', True)
                and update['next_edge']
                and next_idx is not None
                and next_point is not None
            ):
                self._draw_canvas_screen_path_line(
                    current_point,
                    next_point,
                    color="#00FF00",
                    width=min(1 + next_idx * 0.01, 3),
                    tags=("path", f"path_from_{idx}", f"path_to_{next_idx}"),
                    visible_rects=visible_rects,
                    screen_rects=screen_rects,
                )

            self.canvas.delete(f"move_{idx}")
            self.move_items.pop(idx, None)
            if not getattr(self, 'show_moves', False):
                continue
            if self._screen_rects_are_usable(visible_rects) and not self._point_in_any_rect(current_point, visible_rects):
                continue
            x, y = self._canvas_point_for_screen_point(current_point)
            radius = max(2, int(4 * float(getattr(self, 'zoom', 1.0) or 1.0)))
            if idx in getattr(self, 'selected_indices', []):
                self.canvas.create_oval(
                    x - radius - 2, y - radius - 2,
                    x + radius + 2, y + radius + 2,
                    fill="", outline="#FFFF00", width=2,
                    tags=(f"move_{idx}", "action_marker"),
                )
            oval = self.canvas.create_oval(
                x - radius, y - radius, x + radius, y + radius,
                fill="#00FF00", outline="white", width=1,
                tags=(f"move_{idx}", "action_marker"),
            )
            self.move_items[idx] = {'oval': oval, 'action': actions[idx]}
            self.canvas.tag_bind(f"move_{idx}", "<Enter>", lambda e, i=idx: self.on_move_hover(i))
            self.canvas.tag_bind(f"move_{idx}", "<Leave>", lambda e: self.on_leave())

        return True
    
    def on_canvas_click(self, event):
        custom_click_handler = getattr(self, '_canvas_primary_click_handler', None)
        if custom_click_handler is not None:
            custom_click_handler(event)
            return

        try:
            self.canvas.focus_set()
        except tk.TclError:
            pass

        # Check for Shift (pan mode)
        shift_pressed = (event.state & 0x0001) != 0
        ctrl_pressed = (event.state & 0x0004) != 0

        if (
            getattr(self, 'preview_mode', False)
            and getattr(self, 'canvas_background_mode', None) == 'preview'
            and not shift_pressed
            and not ctrl_pressed
        ):
            self.pan_start_x = event.x
            self.pan_start_y = event.y
            self.panning = True
            self.dragging = False
            self.rubber_band_active = False
            self.canvas.config(cursor="fleur")
            return
        
        if shift_pressed or getattr(self, '_space_pan_held', False):
            # Space+drag is the primary pan gesture; Shift remains supported.
            self.pan_start_x = event.x
            self.pan_start_y = event.y
            self.panning = True
            self.canvas.config(cursor="fleur")
            return
        
        # Adjust for zoom and pan
        real_x, real_y = self._canvas_event_to_real_position(event)
        
        hit_radius = max(6, min(14, int(10 / max(self.zoom, 0.75))))
        items = self.canvas.find_overlapping(event.x - hit_radius, event.y - hit_radius, event.x + hit_radius, event.y + hit_radius)
        
        # Find all clicked elements and choose the closest one
        candidates = []
        for item in items:
            tags = self.canvas.gettags(item)
            for tag in tags:
                idx = None
                if tag.startswith("click_"):
                    idx = int(tag.split("_")[1])
                elif tag.startswith("release_"):
                    idx = int(tag.split("_")[1])
                elif tag.startswith("move_") and self.show_moves:
                    idx = int(tag.split("_")[1])
                elif tag.startswith("delta_") and self.show_moves:
                    idx = int(tag.split("_")[1])
                
                if idx is not None and idx < len(self.actions):
                    bbox = self.canvas.bbox(item)
                    if not bbox:
                        continue
                    center_x = (bbox[0] + bbox[2]) / 2
                    center_y = (bbox[1] + bbox[3]) / 2
                    distance = ((event.x - center_x) ** 2 + (event.y - center_y) ** 2) ** 0.5
                    area = max(1, (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]))
                    score = distance + min(area, 400) * 0.01
                    candidates.append((idx, score))
                    break
        
        # Choose the closest element
        clicked_idx = None
        if candidates:
            candidates.sort(key=lambda c: c[1])  # Sort by distance
            clicked_idx = candidates[0][0]  # Get closest
        else:
            clicked_idx = self._find_canvas_action_at_point(event.x, event.y)
        
        if clicked_idx is not None:
            # Clicked on an item - normal selection
            if ctrl_pressed:
                if clicked_idx in self.selected_indices:
                    self.selected_indices.remove(clicked_idx)
                else:
                    self.selected_indices.append(clicked_idx)
            else:
                # If clicking on already selected item, keep selection for multi-drag
                if clicked_idx not in self.selected_indices:
                    self.selected_indices = [clicked_idx]

            if clicked_idx < len(self.actions) and hasattr(self, '_set_footage_scrub_time'):
                self._set_footage_scrub_time(self.actions[clicked_idx].timestamp, redraw=False)
            
            self.dragging = True
            self.drag_start_real_x = real_x
            self.drag_start_real_y = real_y
            self.rubber_band_active = False
            self.panning = False
            self.draw_path()
            if len(self.selected_indices) == 1:
                self.show_properties(self.selected_indices[0])
            elif self.selected_indices:
                self.show_properties(self.selected_indices[0])  # Show multi-select info
            else:
                # Ctrl-click removed the last selected item
                self.show_properties(None)
        else:
            # Clicked on empty space - start rubber band
            if not ctrl_pressed:
                self.selected_indices = []
            
            self.rubber_band_active = True
            self.rubber_band_start = (event.x, event.y)
            self.rubber_band_rect = None
            self.dragging = False
            self.panning = False
            
            self.draw_path()
            self._show_properties_placeholder("Drag to select multiple", color="cyan")
    
    def on_drag(self, event):
        # Panning with Space+drag (Shift+drag remains supported)
        if self.panning:
            dx = event.x - self.pan_start_x
            dy = event.y - self.pan_start_y
            self.pan_start_x = event.x
            self.pan_start_y = event.y
            if hasattr(self, '_pan_view_by'):
                self._pan_view_by(dx, dy)
            elif hasattr(self, 'request_canvas_redraw'):
                self.pan_x += dx
                self.pan_y += dy
                self.request_canvas_redraw(redraw_timeline=False, refresh_list=False)
            else:
                self.pan_x += dx
                self.pan_y += dy
                self.draw_path(redraw_timeline=False, refresh_list=False)
            return
        
        if self.rubber_band_active:
            # Update rubber band rectangle
            if self.rubber_band_start:
                x1, y1 = self.rubber_band_start
                x2, y2 = event.x, event.y
                self.rubber_band_rect = (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
                if hasattr(self, 'request_canvas_redraw'):
                    self.request_canvas_redraw(redraw_timeline=False, refresh_list=False)
                else:
                    self.draw_path(redraw_timeline=False, refresh_list=False)
        
        elif self.dragging and self.selected_indices:
            if not self._drag_started:
                self.save_history()
                self._drag_started = True
                start_x = getattr(self, 'drag_start_real_x', None)
                start_y = getattr(self, 'drag_start_real_y', None)
                if start_x is None or start_y is None:
                    start_x, start_y = self._canvas_event_to_real_position(event)
                self._start_canvas_action_drag(start_x, start_y)
            
            real_x, real_y = self._canvas_event_to_real_position(event)
            changed = self._apply_canvas_action_drag(real_x, real_y)

            # Decide whether this drag can stay in retained mode before
            # invalidating the canvas revision.  Incremental moves keep the
            # geometry/cache revision stable for the whole drag; release
            # invalidates it once, after the final coordinates are committed.
            incrementally_updated = bool(
                changed and self._update_move_drag_incrementally()
            )
            if changed and hasattr(self, '_mark_actions_changed'):
                try:
                    self._mark_actions_changed(
                        invalidate_canvas=not incrementally_updated,
                        invalidate_timeline=False,
                    )
                except TypeError:
                    self._mark_actions_changed()
            if incrementally_updated:
                # The preview canvas already contains every unaffected edge.
                # Only the moved marker and its two incident edges changed.
                return
            if hasattr(self, 'request_canvas_redraw'):
                self.request_canvas_redraw(redraw_timeline=False, refresh_list=False)
            else:
                self.draw_path(redraw_timeline=False, refresh_list=False)
    
    def on_release(self, event):
        was_action_drag = self.dragging and self._drag_started

        # Reset panning
        if self.panning:
            self.panning = False
            self.canvas.config(cursor="crosshair")
            return
        
        if self.rubber_band_active:
            # Finalize rubber band selection
            if self.rubber_band_rect:
                x1, y1, x2, y2 = self.rubber_band_rect
                
                # Check Ctrl for additive selection
                ctrl_pressed = (event.state & 0x0004) != 0
                if not ctrl_pressed:
                    self.selected_indices = []
                
                # Find all items within rectangle
                for idx, action in enumerate(self.actions):
                    if not self._canvas_action_type_visible(action):
                        continue
                    if 'x' in action.data and 'y' in action.data:
                        # Convert to screen coords
                        sx = int(action.data['x'] * self.zoom + self.pan_x)
                        sy = int(action.data['y'] * self.zoom + self.pan_y)
                        
                        # Check if within rectangle
                        if x1 <= sx <= x2 and y1 <= sy <= y2:
                            if idx not in self.selected_indices:
                                self.selected_indices.append(idx)
            
            self.rubber_band_active = False
            self.rubber_band_start = None
            self.rubber_band_rect = None
            
            self.draw_path()
            
            # Update properties panel
            if self.selected_indices:
                self.refresh_properties_panel()
            else:
                self._show_properties_placeholder("No items selected")
        
        self.dragging = False
        self._drag_started = False
        self.drag_offsets = {}
        self.drag_start_real_x = None
        self.drag_start_real_y = None
        self.canvas.config(cursor="crosshair")

        if was_action_drag:
            # The incremental path update kept the cached geometry alive while
            # dragging. Invalidate it once after release so the next full draw
            # and hit-test use the final action positions.
            self._canvas_revision = int(getattr(self, '_canvas_revision', 0) or 0) + 1
            if hasattr(self, '_invalidate_canvas_render_cache'):
                self._invalidate_canvas_render_cache()

        if was_action_drag and len(self.selected_indices) == 1:
            self.show_properties(self.selected_indices[0], reset_scroll=False)

    def on_canvas_motion(self, event):
        """Keep hover text working for rasterized movement points."""
        if getattr(self, 'dragging', False) or getattr(self, 'panning', False) or getattr(self, 'rubber_band_active', False):
            return
        if not (
            getattr(self, '_canvas_has_rasterized_movement_layer', False)
            and getattr(self, 'show_moves', False)
        ):
            return

        idx = self._find_rasterized_movement_action_at_point(event.x, event.y)
        previous_idx = getattr(self, '_canvas_raster_hover_idx', None)
        if idx == previous_idx:
            return
        self._canvas_raster_hover_idx = idx

        if idx is None:
            if previous_idx is not None:
                self.on_leave()
            return

        if idx >= len(getattr(self, 'actions', []) or []):
            return
        action = self.actions[idx]
        if action.type == 'mouse_delta':
            self.delta_items.setdefault(idx, {'oval': None, 'action': action})
            self.on_delta_hover(idx)
        elif action.type == 'move':
            self.move_items.setdefault(idx, {'oval': None, 'action': action})
            self.on_move_hover(idx)
    
    def on_hover(self, idx):
        if idx in self.click_items:
            action = self.click_items[idx]['action']
            info = f"Click: ({action.data['x']}, {action.data['y']})"
            # Safe check if info_label exists and is valid
            if hasattr(self, 'info_label') and self.info_label.winfo_exists():
                try:
                    self.info_label.config(text=info)
                except Exception:
                    pass  # Widget was destroyed
    
    def on_leave(self):
        if not self.selected_indices and hasattr(self, 'info_label'):
            try:
                if self.info_label.winfo_exists():
                    self.info_label.config(text="Select an action to edit")
            except Exception:
                pass  # Widget was destroyed
    
    def on_move_hover(self, idx):
        """Hover over move action"""
        if idx in self.move_items:
            action = self.move_items[idx]['action']
            info = f"Move: ({action.data['x']}, {action.data['y']})"
            if hasattr(self, 'info_label'):
                try:
                    if self.info_label.winfo_exists():
                        self.info_label.config(text=info)
                except Exception:
                    pass  # Widget was destroyed

    def on_delta_hover(self, idx):
        """Hover over mouse delta action preview."""
        if idx in self.delta_items:
            action = self.delta_items[idx]['action']
            dx = action.data.get('dx', 0)
            dy = action.data.get('dy', 0)
            info = f"Mouse Delta: dx={dx}, dy={dy}"
            if hasattr(self, 'info_label'):
                try:
                    if self.info_label.winfo_exists():
                        self.info_label.config(text=info)
                except Exception:
                    pass  # Widget was destroyed

    def on_release_hover(self, idx):
        """Hover over release action"""
        if idx in self.click_items:
            action = self.click_items[idx]['action']
            info = f"Release: ({action.data.get('x', '?')}, {action.data.get('y', '?')})"
            if hasattr(self, 'info_label'):
                try:
                    if self.info_label.winfo_exists():
                        self.info_label.config(text=info)
                except Exception:
                    pass
    
    def on_mousewheel(self, event):
        """Zoom or pan the preview area depending on modifiers."""
        delta_units = 1 if event.delta > 0 else -1
        shift_pressed = bool(event.state & 0x0001)
        ctrl_pressed = bool(event.state & 0x0004)

        if getattr(self, 'preview_mode', False):
            if shift_pressed:
                self._pan_view_by(40 * delta_units, 0)
                return

            factor = self._preview_zoom_step_factor(event.delta > 0)
            self._apply_simple_zoom(factor, event=event)
            return

        if shift_pressed:
            if hasattr(self, '_pan_view_by'):
                self._pan_view_by(40 * delta_units, 0)
            elif hasattr(self, 'request_canvas_redraw'):
                self.pan_x += 40 * delta_units
                self.request_canvas_redraw(redraw_timeline=False, refresh_list=False)
            else:
                self.pan_x += 40 * delta_units
                self.draw_path(redraw_timeline=False, refresh_list=False)
            return

        if not ctrl_pressed:
            if hasattr(self, '_pan_view_by'):
                self._pan_view_by(0, 40 * delta_units)
            elif hasattr(self, 'request_canvas_redraw'):
                self.pan_y += 40 * delta_units
                self.request_canvas_redraw(redraw_timeline=False, refresh_list=False)
            else:
                self.pan_y += 40 * delta_units
                self.draw_path(redraw_timeline=False, refresh_list=False)
            return

        factor = self._preview_zoom_step_factor(event.delta > 0)
        self._apply_simple_zoom(factor, event=event)
    
    def start_pan(self, event):
        """Start panning with middle mouse."""
        self.pan_start_x = event.x
        self.pan_start_y = event.y
        self.canvas.config(cursor="fleur")
    
    def do_pan(self, event):
        """Pan the view"""
        dx = event.x - self.pan_start_x
        dy = event.y - self.pan_start_y
        self._pan_view_by(dx, dy)
        self.pan_start_x = event.x
        self.pan_start_y = event.y

    def _get_zoom_anchor(self, event=None):
        """Use mouse position as zoom anchor, or center when it is not valid."""
        canvas = getattr(self, 'canvas', None)
        if canvas is None or not canvas.winfo_exists():
            return 0, 0

        width = max(1, canvas.winfo_width())
        height = max(1, canvas.winfo_height())

        if event is not None:
            ex = getattr(event, 'x', None)
            ey = getattr(event, 'y', None)
            if ex is not None and ey is not None and 0 <= ex <= width and 0 <= ey <= height:
                return ex, ey

        try:
            pointer_x = canvas.winfo_pointerx() - canvas.winfo_rootx()
            pointer_y = canvas.winfo_pointery() - canvas.winfo_rooty()
            if 0 <= pointer_x <= width and 0 <= pointer_y <= height:
                return pointer_x, pointer_y
        except Exception:
            pass

        return width / 2, height / 2

    def _apply_simple_zoom(self, factor, event=None):
        """Simple cursor-centered zoom with center fallback."""
        old_zoom = max(CANVAS_MIN_ZOOM, float(self.zoom))
        new_zoom = max(CANVAS_MIN_ZOOM, old_zoom * float(factor))
        if abs(new_zoom - old_zoom) <= 0.0001:
            return

        anchor_x, anchor_y = self._get_zoom_anchor(event)
        world_x = (anchor_x - self.pan_x) / old_zoom
        world_y = (anchor_y - self.pan_y) / old_zoom

        self.zoom = new_zoom
        self.pan_x = anchor_x - (world_x * new_zoom)
        self.pan_y = anchor_y - (world_y * new_zoom)
        if hasattr(self, "zoom_label"):
            self.zoom_label.config(text=f"{int(self.zoom * 100)}%")
        if hasattr(self, 'request_canvas_redraw'):
            action_count = len(getattr(self, 'actions', []) or [])
            wheel_zoom = event is not None and hasattr(event, 'delta')
            # Zoom changes invalidate the background tiles and all transformed
            # markers. Coalesce the whole gesture, otherwise every wheel tick
            # clears the canvas and recreates the preview.
            coalesce_zoom = bool(wheel_zoom)
            delay_ms = 140 if action_count > 5000 else 90
            self.request_canvas_redraw(
                redraw_timeline=False,
                refresh_list=False,
                delay_ms=delay_ms if coalesce_zoom else 16,
                restart=coalesce_zoom,
            )
        else:
            self.draw_path(redraw_timeline=False, refresh_list=False)

    def _preview_zoom_step_factor(self, zoom_in=True):
        try:
            strength = float(getattr(self, 'preset_preview_zoom_strength').get())
        except Exception:
            strength = 1.10
        strength = max(1.01, min(2.0, strength))
        return strength if zoom_in else (1.0 / strength)

    def zoom_change(self, delta):
        """Change zoom using a simple cursor-centered step."""
        self._apply_simple_zoom(self._preview_zoom_step_factor(delta > 0))
    
    def zoom_reset(self):
        """Reset zoom to 100%"""
        self.zoom = 1.0
        rect = self._get_screen_boundary_rect()
        self.pan_x = -rect[0] if rect else 0
        self.pan_y = -rect[1] if rect else 0
        if hasattr(self, "zoom_label"):
            self.zoom_label.config(text="100%")
        if hasattr(self, 'request_canvas_redraw'):
            self.request_canvas_redraw(
                redraw_timeline=False,
                refresh_list=False,
                delay_ms=90,
                restart=True,
            )
        else:
            self.draw_path(redraw_timeline=False, refresh_list=False)
