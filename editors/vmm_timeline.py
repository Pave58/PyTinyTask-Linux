"""Timeline rendering and interaction logic for VisualMacroMaker."""
import bisect
import math
import tkinter as tk
import types
from tkinter import messagebox
import os
import logging

from core.action import ALL_IMAGE_TYPES, ALL_VISION_TYPES, FLOW_CONTROL_TYPES
from utils.key_names import format_key_display

logger = logging.getLogger(__name__)


TIMELINE_FONT_FAMILY = "Noto Sans"
TIMELINE_FONT_SCRUB = (TIMELINE_FONT_FAMILY, 9)
TIMELINE_FONT_SCRUB_BOLD = (TIMELINE_FONT_FAMILY, 9, "bold")
TIMELINE_MIN_VISIBLE_DURATION = 1e-9


TIMELINE_INTERACTIVE_TYPES = {
    'click',
    'press',
    'release',
    'key_release',
    'move',
    'scroll',
    'mouse_delta',
    'set_variable',
    'increment_variable',
} | ALL_IMAGE_TYPES | ALL_VISION_TYPES | FLOW_CONTROL_TYPES

TIMELINE_COUNTABLE_TYPES = {
    'click',
    'press',
    'release',
    'key_release',
    'scroll',
    'mouse_delta',
    'set_variable',
    'increment_variable',
} | ALL_IMAGE_TYPES | ALL_VISION_TYPES | FLOW_CONTROL_TYPES

class TimelineMixin:
    """Timeline rendering and interaction methods."""

    def _timeline_get_actual_max_time(self):
        if self.timeline_drag_frozen_max_time is not None:
            return max(0.0, float(self.timeline_drag_frozen_max_time))
        if not self.actions:
            return 0.0
        return self._timeline_get_time_index_data()["max_time"]

    def _timeline_get_visible_duration(self, max_time=None):
        actual_max_time = self._timeline_get_actual_max_time() if max_time is None else max(0.0, float(max_time))
        base_duration = actual_max_time if actual_max_time > 0 else 1.0
        return max(base_duration / max(self.timeline_zoom, 0.01), TIMELINE_MIN_VISIBLE_DURATION)

    def _timeline_clamp_offset(self, offset, max_time=None):
        actual_max_time = self._timeline_get_actual_max_time() if max_time is None else max(0.0, float(max_time))
        visible_duration = self._timeline_get_visible_duration(actual_max_time)
        max_offset = max(0.0, actual_max_time - visible_duration)
        return max(0.0, min(float(offset), max_offset))

    def _timeline_get_viewport(self, max_time=None):
        width = self.timeline_canvas.winfo_width()
        height = self.timeline_canvas.winfo_height()
        if width <= 1:
            width = 800
        if height <= 1:
            height = 100

        left_px = 30
        right_px = max(left_px + 1, width - 30)
        track_width = max(1, right_px - left_px)

        actual_max_time = self._timeline_get_actual_max_time() if max_time is None else max(0.0, float(max_time))
        visible_duration = self._timeline_get_visible_duration(actual_max_time)
        view_start = self._timeline_clamp_offset(self.timeline_offset, actual_max_time)

        if abs(view_start - self.timeline_offset) > 1e-9:
            self.timeline_offset = view_start

        return {
            "width": width,
            "height": height,
            "left_px": left_px,
            "right_px": right_px,
            "track_width": track_width,
            "max_time": actual_max_time,
            "visible_duration": visible_duration,
            "view_start": view_start,
            "view_end": view_start + visible_duration,
        }

    def _timeline_canvas_x_to_time(self, canvas_x, viewport=None, clamp=True):
        viewport = self._timeline_get_viewport() if viewport is None else viewport
        normalized = (canvas_x - viewport["left_px"]) / viewport["track_width"]
        time_value = viewport["view_start"] + (normalized * viewport["visible_duration"])

        if clamp:
            return max(viewport["view_start"], min(time_value, viewport["view_end"]))
        return time_value

    def _timeline_time_to_canvas_x(self, timestamp, viewport=None):
        viewport = self._timeline_get_viewport() if viewport is None else viewport
        return viewport["left_px"] + (((timestamp - viewport["view_start"]) / viewport["visible_duration"]) * viewport["track_width"])

    def _timeline_action_is_visible(self, action, viewport=None, padding=0.0):
        viewport = self._timeline_get_viewport() if viewport is None else viewport
        return (viewport["view_start"] - padding) <= action.timestamp <= (viewport["view_end"] + padding)

    def _timeline_action_type_visible(self, action):
        if action.type in {'click', 'release'}:
            return bool(getattr(self, 'timeline_show_clicks', True))
        if action.type in {'press', 'key_release'}:
            return bool(getattr(self, 'timeline_show_keys', True))
        if action.type in {'move', 'mouse_delta', 'scroll'}:
            return bool(getattr(self, 'timeline_show_moves', True))
        if action.type in ALL_IMAGE_TYPES or action.type in ALL_VISION_TYPES:
            return bool(getattr(self, 'timeline_show_images', True))
        if action.type == 'label' and str((action.data or {}).get('label_name', '')).startswith('__blk_'):
            return False
        if action.type in FLOW_CONTROL_TYPES or action.type in {'set_variable', 'increment_variable'}:
            return bool(getattr(self, 'timeline_show_flow', True))
        return True

    def _timeline_visibility_flags(self):
        return (
            bool(getattr(self, 'timeline_show_clicks', True)),
            bool(getattr(self, 'timeline_show_keys', True)),
            bool(getattr(self, 'timeline_show_moves', True)),
            bool(getattr(self, 'timeline_show_images', True)),
            bool(getattr(self, 'timeline_show_flow', True)),
        )

    def _timeline_action_cache_key(self):
        actions = getattr(self, 'actions', []) or []
        return (
            id(actions),
            len(actions),
            int(getattr(self, '_timeline_revision', getattr(self, '_actions_revision', 0)) or 0),
            # Timeline drags deliberately defer the expensive timeline
            # invalidation flag, but they still increment the document
            # revision. Include it so cached positions cannot survive a
            # timestamp edit made during that drag.
            int(getattr(self, '_actions_revision', 0) or 0),
        )

    def _invalidate_timeline_render_cache(self):
        for attr in (
            '_timeline_time_index_data',
            '_timeline_action_counts_key',
            '_timeline_action_counts',
            '_timeline_action_pairs_key',
            '_timeline_action_pairs',
            '_timeline_render_plan_cache_key',
            '_timeline_render_plan_cache',
        ):
            if hasattr(self, attr):
                setattr(self, attr, None)

    def _timeline_safe_timestamp(self, action):
        timestamp = getattr(action, 'timestamp', 0.0)
        if hasattr(self, '_clamp_timestamp_value'):
            timestamp = self._clamp_timestamp_value(timestamp)
        else:
            try:
                timestamp = float(timestamp)
            except (TypeError, ValueError):
                timestamp = 0.0
            if not math.isfinite(timestamp):
                timestamp = 0.0
            timestamp = max(0.0, timestamp)

        if getattr(action, 'timestamp', None) != timestamp:
            action.timestamp = timestamp
        return timestamp

    def _timeline_get_time_index_data(self):
        key = self._timeline_action_cache_key()
        cached = getattr(self, '_timeline_time_index_data', None)
        if cached is not None and cached.get("key") == key:
            return cached

        entries = []
        max_time = 0.0
        for idx, action in enumerate(getattr(self, 'actions', []) or []):
            timestamp = self._timeline_safe_timestamp(action)
            entries.append((timestamp, idx))
            if timestamp > max_time:
                max_time = timestamp

        entries.sort(key=lambda item: (item[0], item[1]))
        data = {
            "key": key,
            "entries": entries,
            "times": [timestamp for timestamp, _ in entries],
            "max_time": max(0.0, max_time),
        }
        self._timeline_time_index_data = data
        return data

    def _timeline_visible_action_indices(self, viewport=None, padding=0.0):
        viewport = self._timeline_get_viewport() if viewport is None else viewport
        index_data = self._timeline_get_time_index_data()
        entries = index_data["entries"]
        if not entries:
            return []

        start = float(viewport["view_start"]) - float(padding or 0.0)
        end = float(viewport["view_end"]) + float(padding or 0.0)
        if start > end:
            start, end = end, start

        times = index_data["times"]
        left = bisect.bisect_left(times, start)
        right = bisect.bisect_right(times, end)
        indices = [idx for _, idx in entries[left:right]]
        indices.sort()
        return indices

    def _timeline_get_action_counts(self):
        key = (self._timeline_action_cache_key(), self._timeline_visibility_flags())
        cached_key = getattr(self, '_timeline_action_counts_key', None)
        if cached_key == key:
            return getattr(self, '_timeline_action_counts', (0, 0, 0))

        action_count = 0
        path_count = 0
        total_action_count = 0
        for action in getattr(self, 'actions', []) or []:
            visible = self._timeline_action_type_visible(action)
            if action.type in TIMELINE_COUNTABLE_TYPES:
                total_action_count += 1
                if visible:
                    action_count += 1
            if action.type in {'move', 'mouse_delta'} and visible:
                path_count += 1

        counts = (action_count, path_count, total_action_count)
        self._timeline_action_counts_key = key
        self._timeline_action_counts = counts
        return counts

    def _timeline_find_action_pairs_cached(self):
        key = self._timeline_action_cache_key()
        cached_key = getattr(self, '_timeline_action_pairs_key', None)
        if cached_key == key:
            return getattr(self, '_timeline_action_pairs', {})

        pairs = self.find_action_pairs()
        self._timeline_action_pairs_key = key
        self._timeline_action_pairs = pairs
        return pairs

    def _timeline_render_plan_key(self, viewport, aggregate_movement):
        return (
            self._timeline_action_cache_key(),
            self._timeline_visibility_flags(),
            bool(aggregate_movement),
            int(viewport["left_px"]),
            int(viewport["track_width"]),
            float(viewport["view_start"]),
            float(viewport["visible_duration"]),
        )

    def _timeline_get_render_plan(self, viewport, aggregate_movement):
        key = self._timeline_render_plan_key(viewport, aggregate_movement)
        cached_key = getattr(self, '_timeline_render_plan_cache_key', None)
        if cached_key == key:
            return getattr(self, '_timeline_render_plan_cache', {"indices": [], "movement_bins": {}})

        visible_indices = self._timeline_visible_action_indices(viewport)
        if not aggregate_movement:
            plan = {"indices": visible_indices, "movement_bins": {}}
            self._timeline_render_plan_cache_key = key
            self._timeline_render_plan_cache = plan
            return plan

        drawable_indices = []
        movement_bins = {}
        actions = getattr(self, 'actions', []) or []
        for idx in visible_indices:
            if idx >= len(actions):
                continue
            action = actions[idx]
            if not self._timeline_action_type_visible(action):
                continue
            if action.type in {'move', 'mouse_delta'}:
                x = self._timeline_time_to_canvas_x(action.timestamp, viewport)
                bucket_x = int(round(x))
                bucket = movement_bins.setdefault(bucket_x, {'move': 0, 'mouse_delta': 0})
                bucket[action.type] += 1
                continue
            drawable_indices.append(idx)

        plan = {"indices": drawable_indices, "movement_bins": movement_bins}
        self._timeline_render_plan_cache_key = key
        self._timeline_render_plan_cache = plan
        return plan

    def _timeline_subtract_movement_bin(self, movement_bins, action, viewport):
        if action.type not in {'move', 'mouse_delta'}:
            return
        x = self._timeline_time_to_canvas_x(action.timestamp, viewport)
        bucket_x = int(round(x))
        bucket = movement_bins.get(bucket_x)
        if not bucket:
            return
        bucket[action.type] = max(0, bucket.get(action.type, 0) - 1)

    def _timeline_selection_threshold(self):
        return max(18, min(56, int(28 / max(self.timeline_zoom, 0.5))))

    def _timeline_action_hit_center_y(self, action, lane_divider_y, movement_y=None):
        if action.type in {'move', 'mouse_delta', 'scroll'}:
            return (lane_divider_y + 14) if movement_y is None else movement_y
        if action.type in ALL_VISION_TYPES or action.type in ALL_IMAGE_TYPES:
            return 29
        if action.type in {'release', 'key_release'}:
            return 59
        return 47

    @staticmethod
    def _timeline_key_icon_font_size(key_text):
        return 6 if len(str(key_text or '')) <= 2 else 5

    def _timeline_band_metrics(self, height):
        actions_lane_h = max(76, int(height * 0.48))
        paths_lane_h = max(24, int(height * 0.16))
        interaction_h = max(32, height - actions_lane_h - paths_lane_h)
        selection_h = max(16, int(interaction_h * 0.54))
        lane_divider_y = actions_lane_h
        select_zone_y = actions_lane_h + paths_lane_h
        focus_zone_y = min(height - 14, select_zone_y + selection_h)
        movement_y = lane_divider_y + max(13, int(paths_lane_h * 0.58))
        return {
            "lane_divider_y": lane_divider_y,
            "select_zone_y": select_zone_y,
            "focus_zone_y": focus_zone_y,
            "paths_lane_h": paths_lane_h,
            "movement_y": movement_y,
        }

    def _timeline_find_action_at_x(self, canvas_x, viewport=None, threshold_px=15, canvas_y=None):
        viewport = self._timeline_get_viewport() if viewport is None else viewport
        closest_idx = None
        closest_score = None

        metrics = self._timeline_band_metrics(viewport["height"])
        lane_divider_y = metrics["lane_divider_y"]
        select_zone_y = metrics["select_zone_y"]
        movement_y = metrics["movement_y"]
        paths_lane_h = metrics["paths_lane_h"]
        if canvas_y is not None:
            in_action_lane = 21 <= canvas_y <= lane_divider_y
            in_movement_lane = (lane_divider_y + 1) <= canvas_y < select_zone_y
            if not (in_action_lane or in_movement_lane):
                return None

        # Restrict hit-testing to the time interval covered by the pixel hit radius.
        # The previous implementation visited every action in the visible timeline
        # on every pointer-motion event, even when only a handful were near the cursor.
        threshold_px = max(0.0, float(threshold_px))
        visible_duration = max(float(viewport["visible_duration"]), TIMELINE_MIN_VISIBLE_DURATION)
        pixel_time = visible_duration / max(1, int(viewport["track_width"]))
        hit_start = max(
            float(viewport["view_start"]),
            self._timeline_canvas_x_to_time(canvas_x - threshold_px, viewport, clamp=False),
        )
        hit_end = min(
            float(viewport["view_end"]),
            self._timeline_canvas_x_to_time(canvas_x + threshold_px, viewport, clamp=False),
        )
        if hit_end < hit_start:
            return None

        index_data = self._timeline_get_time_index_data()
        times = index_data["times"]
        epsilon = max(1e-12, pixel_time * 1e-6)
        left = bisect.bisect_left(times, hit_start - epsilon)
        right = bisect.bisect_right(times, hit_end + epsilon)

        for _, idx in index_data["entries"][left:right]:
            if idx >= len(self.actions):
                continue
            action = self.actions[idx]
            if action.type not in TIMELINE_INTERACTIVE_TYPES:
                continue
            if not self._timeline_action_type_visible(action):
                continue

            action_x = self._timeline_time_to_canvas_x(action.timestamp, viewport)
            distance_x = abs(canvas_x - action_x)
            if distance_x > threshold_px:
                continue

            if canvas_y is None:
                score = float(distance_x)
            else:
                action_y = self._timeline_action_hit_center_y(action, lane_divider_y, movement_y=movement_y)
                distance_y = abs(canvas_y - action_y)
                max_dy = max(10, paths_lane_h // 2 + 2) if action.type in {'move', 'mouse_delta', 'scroll'} else 18
                if distance_y > max_dy:
                    continue
                score = float(distance_x) + (distance_y * 0.35)

            if (
                closest_score is None
                or score < closest_score
                or (score == closest_score and idx < closest_idx)
            ):
                closest_idx = idx
                closest_score = score

        return closest_idx

    def _timeline_store_context_time(self, time_value, sync_footage=True):
        if hasattr(self, '_clamp_timestamp_value'):
            self.timeline_context_time = self._clamp_timestamp_value(time_value)
        else:
            try:
                self.timeline_context_time = max(0.0, float(time_value))
            except (TypeError, ValueError):
                self.timeline_context_time = 0.0
        self._timeline_context_active = True
        if sync_footage and hasattr(self, '_set_footage_scrub_time'):
            self._set_footage_scrub_time(self.timeline_context_time, redraw=False)
        return self.timeline_context_time

    def _timeline_scrub_footage_from_x(self, canvas_x, viewport=None, redraw=True):
        viewport = self._timeline_get_viewport() if viewport is None else viewport
        scrub_time = self._timeline_canvas_x_to_time(canvas_x, viewport)
        self._timeline_store_context_time(scrub_time)
        if redraw:
            self.draw_path()
        return scrub_time

    def _footage_scrub_duration(self):
        return max(0.05, self._footage_scrub_total_time())

    def _footage_scrub_total_time(self):
        max_time = self._timeline_get_actual_max_time()
        timestamps = getattr(self, '_footage_timestamps', None) or []
        if timestamps:
            max_time = max(max_time, max(timestamps))
        return max(0.0, max_time)

    def _format_footage_scrub_time_label(self, scrub_time, total_time):
        try:
            current_time = max(0.0, float(scrub_time or 0.0))
        except (TypeError, ValueError):
            current_time = 0.0
        try:
            total_time = max(0.0, float(total_time or 0.0))
        except (TypeError, ValueError):
            total_time = 0.0

        if total_time <= 0.0:
            current_time = 0.0
        else:
            current_time = min(current_time, total_time)
        return f"{current_time:.2f}s / {total_time:.2f}s"

    def _footage_scrub_viewport(self):
        canvas = getattr(self, 'footage_scrub_canvas', None)
        if canvas is None:
            return None

        width = max(120, canvas.winfo_width())
        height = max(24, canvas.winfo_height())
        left_px = 72
        right_px = max(left_px + 20, width - 18)
        timeline_viewport = self._timeline_get_viewport()
        view_start = max(0.0, float(timeline_viewport.get("view_start", 0.0) or 0.0))
        visible_duration = max(0.05, float(timeline_viewport.get("visible_duration", 0.05) or 0.05))
        view_end = view_start + visible_duration
        total_time = self._footage_scrub_total_time()
        duration = max(self._footage_scrub_duration(), view_end)
        return {
            "width": width,
            "height": height,
            "left_px": left_px,
            "right_px": right_px,
            "track_width": max(1, right_px - left_px),
            "duration": duration,
            "total_time": total_time,
            "view_start": view_start,
            "view_end": view_end,
            "visible_duration": visible_duration,
        }

    def _footage_scrub_x_to_time(self, canvas_x, viewport=None):
        viewport = self._footage_scrub_viewport() if viewport is None else viewport
        if viewport is None:
            return 0.0

        normalized = (canvas_x - viewport["left_px"]) / viewport["track_width"]
        normalized = max(0.0, min(1.0, normalized))
        total_time = max(0.0, float(viewport.get("total_time", 0.0) or 0.0))
        if total_time <= 0.0:
            return 0.0
        scrub_time = viewport["view_start"] + normalized * viewport["visible_duration"]
        return min(total_time, max(0.0, scrub_time))

    def _footage_scrub_time_to_x(self, timestamp, viewport=None):
        viewport = self._footage_scrub_viewport() if viewport is None else viewport
        if viewport is None:
            return 0.0

        total_time = max(0.0, float(viewport.get("total_time", 0.0) or 0.0))
        if total_time <= 0.0:
            timestamp = 0.0
        else:
            timestamp = max(0.0, min(float(timestamp or 0.0), total_time))
        normalized = (timestamp - viewport["view_start"]) / viewport["visible_duration"]
        normalized = max(0.0, min(1.0, normalized))
        return viewport["left_px"] + (normalized * viewport["track_width"])

    def _scrub_footage_bar_from_x(self, canvas_x, redraw=True):
        scrub_time = self._footage_scrub_x_to_time(canvas_x)
        self._timeline_store_context_time(scrub_time)
        if redraw:
            self.draw_path(redraw_timeline=False, refresh_list=False)
            self._draw_footage_scrubber()
        return scrub_time

    def _footage_scrub_hit_test(self, canvas_x, canvas_y):
        viewport = self._footage_scrub_viewport()
        if viewport is None:
            return False

        mid_y = viewport["height"] // 2
        return (
            viewport["left_px"] - 8 <= canvas_x <= viewport["right_px"] + 8
            and abs(canvas_y - mid_y) <= 10
        )

    def _draw_footage_scrubber(self):
        canvas = getattr(self, 'footage_scrub_canvas', None)
        if canvas is None:
            return

        canvas.delete("all")
        if not getattr(self, '_has_recording_footage', lambda: False)():
            return

        viewport = self._footage_scrub_viewport()
        width = viewport["width"]
        height = viewport["height"]
        left_px = viewport["left_px"]
        right_px = viewport["right_px"]
        mid_y = height // 2
        scrub_time = max(0.0, float(getattr(self, 'footage_scrub_time', 0.0) or 0.0))
        scrub_x = self._footage_scrub_time_to_x(scrub_time, viewport)

        canvas.create_rectangle(0, 0, width, height, fill="#0f172a", outline="")
        canvas.create_text(10, mid_y, text="Footage", fill="#fed7aa", font=TIMELINE_FONT_SCRUB_BOLD, anchor="w")
        canvas.create_line(left_px, mid_y, right_px, mid_y, fill="#7c2d12", width=7, capstyle="round")
        canvas.create_line(left_px, mid_y, scrub_x, mid_y, fill="#f97316", width=7, capstyle="round")
        canvas.create_line(scrub_x, mid_y, scrub_x, -1, fill="#f97316", width=2)
        canvas.create_oval(scrub_x - 6, mid_y - 6, scrub_x + 6, mid_y + 6, fill="#ffedd5", outline="#fb923c", width=2)
        canvas.create_text(
            right_px,
            mid_y,
            text=self._format_footage_scrub_time_label(scrub_time, viewport.get("total_time", 0.0)),
            fill="#fed7aa",
            font=TIMELINE_FONT_SCRUB,
            anchor="e",
        )

    def _draw_footage_position_guide(self):
        timeline_canvas = getattr(self, 'timeline_canvas', None)
        if timeline_canvas is None:
            return False

        timeline_canvas.delete("footage_position_guide")
        if not getattr(self, '_has_recording_footage', lambda: False)():
            return False

        viewport = self._footage_scrub_viewport()
        if viewport is None:
            return False

        height = max(1, timeline_canvas.winfo_height())
        scrub_time = max(0.0, float(getattr(self, 'footage_scrub_time', 0.0) or 0.0))
        # The guide is drawn on the timeline canvas, so it must use the
        # timeline's own time -> x mapping (the footage bar has a different
        # left edge). The footage bar keeps using _footage_scrub_time_to_x.
        scrub_x = self._timeline_time_to_canvas_x(scrub_time)
        timeline_canvas.create_line(
            scrub_x,
            0,
            scrub_x,
            height + 1,
            fill="#f97316",
            width=2,
            tags="footage_position_guide",
        )
        return True

    def timeline_canvas_configure(self, event=None):
        """Redraw after Tk finishes sizing the timeline canvases."""
        widget = getattr(event, 'widget', None)
        if widget is not None:
            width = max(0, int(getattr(event, 'width', 0) or 0))
            height = max(0, int(getattr(event, 'height', 0) or 0))
            size_key = None
            if widget is getattr(self, 'timeline_canvas', None):
                size_key = '_timeline_canvas_last_size'
            elif widget is getattr(self, 'timeline_nav_canvas', None):
                size_key = '_timeline_nav_canvas_last_size'
            elif widget is getattr(self, 'footage_scrub_canvas', None):
                size_key = '_footage_scrub_canvas_last_size'

            if size_key:
                size = (width, height)
                if getattr(self, size_key, None) == size:
                    return
                setattr(self, size_key, size)

        pending_id = getattr(self, '_timeline_layout_redraw_id', None)
        if pending_id is not None:
            try:
                self.after_cancel(pending_id)
            except tk.TclError:
                pass

        try:
            self._timeline_layout_redraw_id = self.after_idle(self._timeline_redraw_after_layout)
        except tk.TclError:
            self._timeline_layout_redraw_id = None

    def _timeline_redraw_after_layout(self):
        self._timeline_layout_redraw_id = None
        if not hasattr(self, 'timeline_canvas'):
            return

        try:
            self.draw_timeline()
        except tk.TclError:
            pass

    def _timeline_get_view_center_time(self):
        viewport = self._timeline_get_viewport()
        return viewport["view_start"] + (viewport["visible_duration"] / 2)

    def _set_timeline_offset(self, offset, max_time=None, redraw=True):
        clamped_offset = self._timeline_clamp_offset(offset, max_time)
        changed = abs(clamped_offset - self.timeline_offset) > 1e-9
        self.timeline_offset = clamped_offset
        if redraw:
            self.draw_timeline()
        return changed

    def _set_timeline_zoom(self, zoom_level, anchor_time=None):
        actual_max_time = self._timeline_get_actual_max_time()
        viewport = self._timeline_get_viewport(actual_max_time)
        if anchor_time is None:
            anchor_time = viewport["view_start"] + (viewport["visible_duration"] / 2)

        try:
            next_zoom = float(zoom_level)
        except (TypeError, ValueError):
            next_zoom = self.timeline_zoom
        if not math.isfinite(next_zoom):
            next_zoom = self.timeline_zoom

        self.timeline_zoom = max(0.5, next_zoom)
        visible_duration = self._timeline_get_visible_duration(actual_max_time)
        new_offset = anchor_time - (visible_duration / 2)
        self.timeline_offset = self._timeline_clamp_offset(new_offset, actual_max_time)
        self.draw_timeline()

    def timeline_ensure_range_visible(self, start_time, end_time=None, redraw=True):
        if start_time is None:
            return False

        if end_time is None:
            end_time = start_time

        start_time = float(start_time)
        end_time = float(end_time)
        if start_time > end_time:
            start_time, end_time = end_time, start_time

        viewport = self._timeline_get_viewport()
        visible_duration = viewport["visible_duration"]
        padding = min(visible_duration * 0.1, 0.25)
        start_time = max(0.0, start_time - padding)
        end_time = max(start_time, end_time + padding)

        new_offset = viewport["view_start"]
        current_end = viewport["view_end"]

        if (end_time - start_time) >= visible_duration:
            new_offset = ((start_time + end_time) / 2) - (visible_duration / 2)
        else:
            if start_time < viewport["view_start"]:
                new_offset = start_time
            elif end_time > current_end:
                new_offset = end_time - visible_duration

        return self._set_timeline_offset(new_offset, viewport["max_time"], redraw=redraw)

    def draw_timeline(self):
        """Draw enhanced timeline with better visuals and info"""
        self.timeline_canvas.delete("all")

        viewport = self._timeline_get_viewport()
        width = viewport["width"]
        height = viewport["height"]
        max_time = viewport["max_time"]
        visible_time = viewport["visible_duration"]
        view_start = viewport["view_start"]
        view_end = viewport["view_end"]

        # Update info label
        if self.actions:
            action_count, path_count, total_action_count = self._timeline_get_action_counts()

            compact_timeline = action_count > 500 or path_count > 500
            show_action_labels = (not compact_timeline) or self.timeline_zoom >= 1.25
            show_marker_labels = (not compact_timeline) or visible_time <= 8
            # Pair links carry the duration of held buttons/keys. Keep them at
            # every zoom level; use a thin stroke in compact mode to bound the
            # visual cost when many actions are present.
            info_text = f"Timeline | Duration: {max_time:.2f}s | {action_count} actions | {path_count} movement"
            if action_count != total_action_count:
                info_text += f" | {action_count}/{total_action_count} shown"
            if self.timeline_zoom != 1.0 or view_start > 0:
                info_text += f" | View: {view_start:.2f}-{view_end:.2f}s"

            self.timeline_info_label.config(text=info_text)
        else:
            self.timeline_info_label.config(text="Timeline | Duration: 0.0s | 0 actions")
            self.timeline_canvas.create_text(width / 2, 50, text="No actions in timeline",
                                            fill="#6e7681", font=("Arial", 11))
            self._draw_footage_position_guide()
            self._draw_timeline_nav_scrubber()
            self._draw_footage_scrubber()
            return

        # Draw background grid
        self.timeline_canvas.create_rectangle(0, 0, width, height, fill="#0a0a0a", outline="")
        
        # Define 4 visual bands:
        #   1. Actions
        #   2. Movement
        #   3. Temporary drag-to-select range
        #   4. Persistent focus range preview
        metrics = self._timeline_band_metrics(height)
        lane_divider_y = metrics["lane_divider_y"]
        select_zone_y = metrics["select_zone_y"]
        focus_zone_y = metrics["focus_zone_y"]
        movement_y = metrics["movement_y"]
        
        # Draw lane dividers
        self.timeline_canvas.create_line(0, 38, width, 38,
                                        fill="#262b33", width=1, dash=(2, 3))
        self.timeline_canvas.create_line(0, lane_divider_y, width, lane_divider_y,
                                        fill="#374151", width=1)
        self.timeline_canvas.create_line(0, select_zone_y, width, select_zone_y,
                                        fill="#1f6feb", width=1, dash=(4, 4))
        self.timeline_canvas.create_line(0, focus_zone_y, width, focus_zone_y,
                                        fill="#0ea5e9", width=1, dash=(2, 3))
        
        # Draw lane labels
        self.timeline_canvas.create_text(10, 29, text="Image", fill="#fb923c",
                                        font=("Arial", 7, "bold"), anchor="w")
        self.timeline_canvas.create_text(10, 47, text="Actions", fill="#9ca3af",
                                        font=("Arial", 7, "bold"), anchor="w")
        self.timeline_canvas.create_text(10, lane_divider_y + 8, text="Movement", fill="#9ca3af",
                                         font=("Arial", 7, "bold"), anchor="w")
        
        # Selection zone background
        self.timeline_canvas.create_rectangle(0, select_zone_y + 1, width, focus_zone_y,
                                              fill="#0d1117", outline="")
        self.timeline_canvas.create_text(10, select_zone_y + 9, text="Drag to select",
                                        fill="#30363d", font=("Arial", 7), anchor="w")

        # Persistent focus band background
        self.timeline_canvas.create_rectangle(0, focus_zone_y + 1, width, height,
                                             fill="#111827", outline="")
        self.timeline_canvas.create_text(10, focus_zone_y + 9, text="Focus preview",
                                        fill="#4b5563", font=("Arial", 7, "bold"), anchor="w")

        self._draw_timeline_block_boundaries(viewport, height)

        if getattr(self, 'focus_region_active', False):
            focus_start = max(0.0, float(getattr(self, 'focus_region_start', 0.0) or 0.0))
            focus_end = getattr(self, 'focus_region_end', None)
            if focus_end is not None:
                focus_end = max(focus_start, float(focus_end))
                x1 = self._timeline_time_to_canvas_x(focus_start, viewport)
                x2 = self._timeline_time_to_canvas_x(focus_end, viewport)
                self.timeline_canvas.create_rectangle(
                    x1,
                    focus_zone_y + 4,
                    x2,
                    height - 4,
                    fill="#2563eb",
                    outline="#93c5fd",
                    width=2,
                    stipple="gray50",
                )
                self.timeline_canvas.create_text(
                    x1 + 6,
                    focus_zone_y + 12,
                    text=f"{focus_start:.2f}s → {focus_end:.2f}s",
                    fill="white",
                    font=("Arial", 8, "bold"),
                    anchor="w",
                )

        # Draw time markers with better spacing
        marker_interval = self.calculate_time_interval(visible_time, width)
        first_marker = max(0.0, int(view_start / marker_interval) * marker_interval)
        if first_marker > view_start:
            first_marker -= marker_interval

        time_val = first_marker
        while time_val <= view_end + (marker_interval * 0.5):
            if time_val >= view_start - 1e-9:
                x = self._timeline_time_to_canvas_x(time_val, viewport)

                # Major grid line (full height)
                self.timeline_canvas.create_line(x, 20, x, height-5, fill="#1f2937", width=1)

                # Time label
                if show_marker_labels:
                    if time_val < 1:
                        label = f"{int(time_val*1000)}ms"
                    else:
                        label = f"{time_val:.1f}s"
                    self.timeline_canvas.create_text(x, 10, text=label, fill="#6e7681", font=("Arial", 8))

            time_val += marker_interval

        # Draw bookmarks
        for bookmark_time, bookmark_data in self.bookmarks.items():
            if bookmark_time < view_start or bookmark_time > view_end:
                continue
            x = self._timeline_time_to_canvas_x(bookmark_time, viewport)
            color = bookmark_data.get("color", "#fbbf24")
            name = bookmark_data.get("name", "Bookmark")
            
            # Draw vertical line
            self.timeline_canvas.create_line(x, 0, x, height, fill=color, width=2, dash=(4, 2))
            # Draw flag icon
            self.timeline_canvas.create_polygon(x, 5, x+15, 12, x, 19, fill=color, outline=color)
            # Draw name
            if show_marker_labels:
                self.timeline_canvas.create_text(x+8, 12, text=name[:3], fill="black", font=("Arial", 6, "bold"))

        self._draw_footage_position_guide()
        
        # FIRST PASS: Find action pairs and draw connection bars
        action_pairs = self._timeline_find_action_pairs_cached()
        compact_pair_buckets = {}
        for press_idx, release_idx in action_pairs.items():
            if press_idx >= len(self.actions) or release_idx >= len(self.actions):
                continue
                
            press_action = self.actions[press_idx]
            release_action = self.actions[release_idx]
            if not self._timeline_action_type_visible(press_action) or not self._timeline_action_type_visible(release_action):
                continue

            pair_start = min(press_action.timestamp, release_action.timestamp)
            pair_end = max(press_action.timestamp, release_action.timestamp)
            if pair_end < view_start or pair_start > view_end:
                continue

            # Calculate x positions
            x1 = self._timeline_time_to_canvas_x(press_action.timestamp, viewport)
            x2 = self._timeline_time_to_canvas_x(release_action.timestamp, viewport)
                
            # Determine color and y position based on action type
            if press_action.type == 'click':
                button = press_action.data.get('button', 'left')
                color = {"left": "#ef4444", "right": "#3b82f6", "middle": "#a855f7"}.get(button, "#ef4444")
                y_press = 47
                y_release = 59
            elif press_action.type == 'press':
                color = "#22c55e"
                y_press = 47
                y_release = 59
            else:
                continue

            if compact_timeline:
                # At overview zoom many pair starts occupy the same pixel.
                # Merge those links into one thin envelope per pixel/lane,
                # preserving the longest visible duration without creating
                # thousands of indistinguishable Tk canvas items.
                key = (int(round(x1)), color, y_press, y_release)
                prior = compact_pair_buckets.get(key)
                if prior is None or abs(x2 - x1) > abs(prior[0] - x1):
                    compact_pair_buckets[key] = (x2, x1, y_press, y_release)
            else:
                self.timeline_canvas.create_line(x1, y_press, x2, y_release,
                                                fill=color, width=2,
                                                tags="connection_bar")

        for (bucket_x, color, _y_press, _y_release), (x2, x1, y_press, y_release) in compact_pair_buckets.items():
            self.timeline_canvas.create_line(
                bucket_x, y_press, x2, y_release,
                fill=color, width=1, tags="connection_bar",
            )
        
        # SECOND PASS: Draw actions with better visuals (two-lane system)
        aggregate_movement = compact_timeline and self.timeline_zoom < 1.25
        render_plan = self._timeline_get_render_plan(viewport, aggregate_movement)
        movement_bins = {
            bucket_x: counts.copy()
            for bucket_x, counts in render_plan.get("movement_bins", {}).items()
        }
        selected_indices = set(getattr(self, 'selected_indices', []) or [])
        timeline_hover_idx = getattr(self, 'timeline_hover_idx', None)
        draw_indices = list(render_plan.get("indices", []))

        if aggregate_movement:
            forced_movement_indices = []
            force_selected_movement = (
                len(selected_indices) <= 500
                or self.timeline_zoom >= 2.5
            )
            candidate_indices = set(selected_indices) if force_selected_movement else set()
            if timeline_hover_idx is not None:
                candidate_indices.add(timeline_hover_idx)
            for idx in sorted(candidate_indices):
                if idx < 0 or idx >= len(self.actions):
                    continue
                action = self.actions[idx]
                if action.type not in {'move', 'mouse_delta'}:
                    continue
                if not self._timeline_action_type_visible(action):
                    continue
                if not self._timeline_action_is_visible(action, viewport):
                    continue
                self._timeline_subtract_movement_bin(movement_bins, action, viewport)
                forced_movement_indices.append(idx)
            if forced_movement_indices:
                draw_indices = sorted(set(draw_indices).union(forced_movement_indices))

        for idx in draw_indices:
            if idx >= len(self.actions):
                continue
            action = self.actions[idx]
            if not self._timeline_action_type_visible(action):
                continue
            if not self._timeline_action_is_visible(action, viewport):
                continue

            x = self._timeline_time_to_canvas_x(action.timestamp, viewport)
            
            # Create hover area tag
            hover_tag = f"action_{idx}"
            if (
                aggregate_movement
                and action.type in {'move', 'mouse_delta'}
                and idx not in selected_indices
                and timeline_hover_idx != idx
            ):
                bucket_x = int(round(x))
                bucket = movement_bins.setdefault(bucket_x, {'move': 0, 'mouse_delta': 0})
                bucket[action.type] += 1
                continue
            
            # UPPER LANE: Actions (clicks, keys, releases)
            if action.type == 'click':
                button = action.data.get('button', 'left')
                color = {"left": "#ef4444", "right": "#3b82f6", "middle": "#a855f7"}.get(button, "#ef4444")
                
                # Draw click marker in upper lane
                y_base = 47
                if idx in self.selected_indices:
                    # Selected: larger with glow
                    self.timeline_canvas.create_oval(x-6, y_base-6, x+6, y_base+6, fill=color, outline="#fbbf24", width=3, tags=hover_tag)
                elif self.timeline_hover_idx == idx:
                    # Hovered: medium with highlight
                    self.timeline_canvas.create_oval(x-5, y_base-5, x+5, y_base+5, fill=color, outline="#60a5fa", width=2, tags=hover_tag)
                else:
                    # Normal
                    self.timeline_canvas.create_oval(x-4, y_base-4, x+4, y_base+4, fill=color, outline=color, tags=hover_tag)
                
                # Label
                button_icon = {"left": "L", "right": "R", "middle": "M"}.get(button, "L")
                self.timeline_canvas.create_text(x, y_base, text=button_icon, fill="white",
                                                font=("Arial", 7, "bold"), tags=hover_tag)
                
                
            elif action.type == 'press':
                # Draw key press as diamond in upper lane
                y_base = 47
                key_short = format_key_display(action.data, max_chars=3)
                key_font_size = self._timeline_key_icon_font_size(key_short)
                
                if idx in self.selected_indices:
                    # Selected: larger with glow
                    self.timeline_canvas.create_polygon(x, y_base-8, x+6, y_base, x, y_base+8, x-6, y_base,
                                                       fill="#22c55e", outline="#fbbf24", width=3, tags=hover_tag)
                elif self.timeline_hover_idx == idx:
                    # Hovered
                    self.timeline_canvas.create_polygon(x, y_base-7, x+5, y_base, x, y_base+7, x-5, y_base,
                                                       fill="#22c55e", outline="#60a5fa", width=2, tags=hover_tag)
                else:
                    # Normal
                    self.timeline_canvas.create_polygon(x, y_base-6, x+4, y_base, x, y_base+6, x-4, y_base,
                                                       fill="#22c55e", outline="#22c55e", tags=hover_tag)
                
                # Key label
                self.timeline_canvas.create_text(x, y_base, text=key_short, fill="black",
                                                font=("Arial", key_font_size, "bold"), tags=hover_tag)
                
            
            elif action.type == 'release':
                # Draw release marker (slightly below in upper lane)
                button = action.data.get('button', 'left')
                color = {"left": "#ef4444", "right": "#3b82f6", "middle": "#a855f7"}.get(button, "#ef4444")
                y_base = 59
                
                if idx in self.selected_indices:
                    # Selected: larger with glow
                    self.timeline_canvas.create_rectangle(x-6, y_base-5, x+6, y_base+5, fill=color, outline="#fbbf24", width=3, tags=hover_tag)
                elif self.timeline_hover_idx == idx:
                    # Hovered: medium with highlight
                    self.timeline_canvas.create_rectangle(x-5, y_base-4, x+5, y_base+4, fill=color, outline="#60a5fa", width=2, tags=hover_tag)
                else:
                    # Normal
                    self.timeline_canvas.create_rectangle(x-4, y_base-3, x+4, y_base+3, fill=color, outline=color, tags=hover_tag)
                
                # Label
                self.timeline_canvas.create_text(x, y_base, text="↑", fill="white",
                                                font=("Arial", 8, "bold"), tags=hover_tag)
                
                
            elif action.type == 'key_release':
                # Draw key release as inverted diamond (slightly below in upper lane)
                y_base = 59
                key_short = format_key_display(action.data, max_chars=3)
                key_font_size = self._timeline_key_icon_font_size(key_short)
                
                if idx in self.selected_indices:
                    # Selected: larger with glow
                    self.timeline_canvas.create_polygon(x, y_base+7, x+6, y_base, x, y_base-7, x-6, y_base,
                                                       fill="#22c55e", outline="#fbbf24", width=3, tags=hover_tag)
                elif self.timeline_hover_idx == idx:
                    # Hovered
                    self.timeline_canvas.create_polygon(x, y_base+6, x+5, y_base, x, y_base-6, x-5, y_base,
                                                       fill="#22c55e", outline="#60a5fa", width=2, tags=hover_tag)
                else:
                    # Normal
                    self.timeline_canvas.create_polygon(x, y_base+5, x+4, y_base, x, y_base-5, x-4, y_base,
                                                       fill="#22c55e", outline="#22c55e", tags=hover_tag)
                
                # Key label
                self.timeline_canvas.create_text(x, y_base, text=key_short, fill="black",
                                                font=("Arial", key_font_size, "bold"), tags=hover_tag)
                
            
            # LOWER LANE: Movement actions (absolute moves and mouse deltas)
            elif action.type == 'move':
                # Draw move as dot in lower lane
                y_pos = movement_y
                
                normal_fill = "#6e7681"
                
                if idx in self.selected_indices:
                    # Selected: larger with glow
                    self.timeline_canvas.create_oval(x-3, y_pos-3, x+3, y_pos+3,
                                                    fill="#fbbf24", outline="#fbbf24", width=2, tags=hover_tag)
                elif self.timeline_hover_idx == idx:
                    # Hovered
                    self.timeline_canvas.create_oval(x-2, y_pos-2, x+2, y_pos+2,
                                                    fill="#60a5fa", outline="#60a5fa", width=1, tags=hover_tag)
                else:
                    # Normal
                    self.timeline_canvas.create_oval(x-1.5, y_pos-1.5, x+1.5, y_pos+1.5,
                                                    fill=normal_fill, outline="", tags=hover_tag)
                

            elif action.type == 'mouse_delta':
                y_pos = movement_y
                normal_fill = "#14b8a6"

                if idx in self.selected_indices:
                    self.timeline_canvas.create_oval(x-4, y_pos-4, x+4, y_pos+4,
                                                    fill=normal_fill, outline="#fbbf24", width=2, tags=hover_tag)
                elif self.timeline_hover_idx == idx:
                    self.timeline_canvas.create_oval(x-3, y_pos-3, x+3, y_pos+3,
                                                    fill=normal_fill, outline="#60a5fa", width=2, tags=hover_tag)
                else:
                    self.timeline_canvas.create_oval(x-2.5, y_pos-2.5, x+2.5, y_pos+2.5,
                                                    fill=normal_fill, outline="", tags=hover_tag)

                self.timeline_canvas.create_text(x, y_pos, text="Δ", fill="white",
                                                font=("Arial", 6, "bold"), tags=hover_tag)
        
            # UPPER LANE: Unified vision & image actions
            elif action.type in ALL_VISION_TYPES or action.type in ALL_IMAGE_TYPES:
                self._draw_timeline_vision_marker(
                    idx, action, x, viewport,
                    show_action_labels=show_action_labels,
                    hover_tag=hover_tag,
                )
            
            # UPPER LANE: Set Variable actions (hexagon, pink)
            elif action.type == 'set_variable':
                y_base = 47
                color = "#ec4899"
                
                # Hexagon shape
                hex_r = 8 if idx in self.selected_indices else (7 if self.timeline_hover_idx == idx else 6)
                hex_points = self._hexagon_points(x, y_base, hex_r)
                
                if idx in self.selected_indices:
                    self.timeline_canvas.create_polygon(*hex_points,
                                                        fill=color, outline="#fbbf24", width=3, tags=hover_tag)
                elif self.timeline_hover_idx == idx:
                    self.timeline_canvas.create_polygon(*hex_points,
                                                        fill=color, outline="#60a5fa", width=2, tags=hover_tag)
                else:
                    self.timeline_canvas.create_polygon(*hex_points,
                                                        fill=color, outline=color, tags=hover_tag)
                
                # Icon: "x=" to indicate set
                self.timeline_canvas.create_text(x, y_base, text="x=", fill="white",
                                                font=("Arial", 6, "bold"), tags=hover_tag)
                
            
            # UPPER LANE: Increment Variable actions (hexagon, light pink)
            elif action.type == 'increment_variable':
                y_base = 47
                color = "#f472b6"
                delta = action.data.get('delta', 1)
                icon_text = "±" if delta >= 0 else "−"
                
                # Hexagon shape
                hex_r = 8 if idx in self.selected_indices else (7 if self.timeline_hover_idx == idx else 6)
                hex_points = self._hexagon_points(x, y_base, hex_r)
                
                if idx in self.selected_indices:
                    self.timeline_canvas.create_polygon(*hex_points,
                                                        fill=color, outline="#fbbf24", width=3, tags=hover_tag)
                elif self.timeline_hover_idx == idx:
                    self.timeline_canvas.create_polygon(*hex_points,
                                                        fill=color, outline="#60a5fa", width=2, tags=hover_tag)
                else:
                    self.timeline_canvas.create_polygon(*hex_points,
                                                        fill=color, outline=color, tags=hover_tag)
                
                # Icon
                self.timeline_canvas.create_text(x, y_base, text=icon_text, fill="white",
                                                font=("Arial", 7, "bold"), tags=hover_tag)
                
            
            # ═══════════════════════════════════════════════════════════
            # FLOW CONTROL: Label (banner/flag shape, orange)
            # ═══════════════════════════════════════════════════════════
            elif action.type == 'label':
                color = "#f59e0b"
                label_name = action.data.get('label_name', '?')
                
                # Vertical banner spanning full timeline height
                self.timeline_canvas.create_line(x, 5, x, height - 5,
                                                fill=color, width=2, dash=(6, 3), tags=hover_tag)
                
                # Flag/banner shape at top
                flag_points = [x, 5, x + 16, 12, x, 19]
                if idx in self.selected_indices:
                    self.timeline_canvas.create_polygon(*flag_points,
                                                        fill=color, outline="#fbbf24", width=3, tags=hover_tag)
                elif self.timeline_hover_idx == idx:
                    self.timeline_canvas.create_polygon(*flag_points,
                                                        fill=color, outline="#60a5fa", width=2, tags=hover_tag)
                else:
                    self.timeline_canvas.create_polygon(*flag_points,
                                                        fill=color, outline=color, tags=hover_tag)
                
                # Label name tag
                tag_text = label_name[:8]
                self.timeline_canvas.create_text(x + 2, 28, text=tag_text, fill=color,
                                                font=("Arial", 7, "bold"), anchor="w", tags=hover_tag)
                
            
            # ═══════════════════════════════════════════════════════════
            # FLOW CONTROL: Jump (arrow shape, blue)
            # ═══════════════════════════════════════════════════════════
            elif action.type == 'jump':
                y_base = 47
                color = "#6366f1"
                target = action.data.get('target_label', '?')
                
                # Arrow shape pointing right →
                arrow_r = 8 if idx in self.selected_indices else (7 if self.timeline_hover_idx == idx else 6)
                arrow_points = [
                    x - arrow_r, y_base - arrow_r * 0.6,
                    x + arrow_r * 0.4, y_base - arrow_r * 0.6,
                    x + arrow_r * 0.4, y_base - arrow_r,
                    x + arrow_r, y_base,
                    x + arrow_r * 0.4, y_base + arrow_r,
                    x + arrow_r * 0.4, y_base + arrow_r * 0.6,
                    x - arrow_r, y_base + arrow_r * 0.6,
                ]
                
                if idx in self.selected_indices:
                    self.timeline_canvas.create_polygon(*arrow_points,
                                                        fill=color, outline="#fbbf24", width=3, tags=hover_tag)
                elif self.timeline_hover_idx == idx:
                    self.timeline_canvas.create_polygon(*arrow_points,
                                                        fill=color, outline="#60a5fa", width=2, tags=hover_tag)
                else:
                    self.timeline_canvas.create_polygon(*arrow_points,
                                                        fill=color, outline=color, tags=hover_tag)
                
                # Arrow icon
                self.timeline_canvas.create_text(x, y_base, text="→", fill="white",
                                                font=("Arial", 8, "bold"), tags=hover_tag)
                
                # Target label below
                if show_action_labels:
                    self.timeline_canvas.create_text(x, y_base + 15, text=f"→{target[:6]}", fill="#60a5fa",
                                                    font=("Arial", 6), tags=hover_tag)
                
            
            # ═══════════════════════════════════════════════════════════
            # FLOW CONTROL: If/Condition (diamond shape, green)
            # ═══════════════════════════════════════════════════════════
            elif action.type == 'if_condition':
                y_base = 47
                color = "#10b981"
                
                # Diamond shape ◇
                diamond_r = 9 if idx in self.selected_indices else (8 if self.timeline_hover_idx == idx else 7)
                diamond_points = [
                    x, y_base - diamond_r,
                    x + diamond_r, y_base,
                    x, y_base + diamond_r,
                    x - diamond_r, y_base,
                ]
                
                if idx in self.selected_indices:
                    self.timeline_canvas.create_polygon(*diamond_points,
                                                        fill=color, outline="#fbbf24", width=3, tags=hover_tag)
                elif self.timeline_hover_idx == idx:
                    self.timeline_canvas.create_polygon(*diamond_points,
                                                        fill=color, outline="#60a5fa", width=2, tags=hover_tag)
                else:
                    self.timeline_canvas.create_polygon(*diamond_points,
                                                        fill=color, outline=color, tags=hover_tag)
                
                # "?" icon
                self.timeline_canvas.create_text(x, y_base, text="?", fill="white",
                                                font=("Arial", 8, "bold"), tags=hover_tag)
                
                # Condition summary below
                ctype = action.data.get('condition_type', 'variable')
                if ctype == 'variable':
                    var = action.data.get('variable_name', '?')[:4]
                    op = action.data.get('operator', '==')
                    val = action.data.get('compare_value', 0)
                    summary = f"{var}{op}{val}"
                elif ctype == 'image_found':
                    summary = "img?"
                else:
                    summary = "px?"
                
                if show_action_labels:
                    self.timeline_canvas.create_text(x, y_base + 15, text=summary, fill="#34d399",
                                                    font=("Arial", 6), tags=hover_tag)
                
        
            # LOWER LANE: Scroll actions (↕ icon, amber)
            elif action.type == 'scroll':
                y_pos = movement_y
                color = "#f59e0b"
                
                if idx in self.selected_indices:
                    self.timeline_canvas.create_oval(x-5, y_pos-5, x+5, y_pos+5,
                                                    fill=color, outline="#fbbf24", width=3, tags=hover_tag)
                elif self.timeline_hover_idx == idx:
                    self.timeline_canvas.create_oval(x-4, y_pos-4, x+4, y_pos+4,
                                                    fill=color, outline="#60a5fa", width=2, tags=hover_tag)
                else:
                    self.timeline_canvas.create_oval(x-3, y_pos-3, x+3, y_pos+3,
                                                    fill=color, outline=color, tags=hover_tag)
                
                # Scroll icon
                self.timeline_canvas.create_text(x, y_pos, text="↕", fill="white",
                                                font=("Arial", 6, "bold"), tags=hover_tag)
                

        if movement_bins:
            y_pos = movement_y
            for bucket_x in sorted(movement_bins):
                bucket = movement_bins[bucket_x]
                count = bucket['move'] + bucket['mouse_delta']
                if count <= 0:
                    continue
                color = "#14b8a6" if bucket['mouse_delta'] > bucket['move'] else "#6e7681"
                radius = 1.5 if count < 6 else (2.5 if count < 24 else 3.5)
                if count >= 12:
                    self.timeline_canvas.create_line(
                        bucket_x,
                        y_pos - 9,
                        bucket_x,
                        y_pos + 9,
                        fill=color,
                        width=1,
                        tags="movement_cluster",
                    )
                self.timeline_canvas.create_oval(
                    bucket_x - radius,
                    y_pos - radius,
                    bucket_x + radius,
                    y_pos + radius,
                    fill=color,
                    outline="",
                    tags="movement_cluster",
                )
        
        # Draw playhead indicator at current time if playing
        # (This would be implemented if you add a play feature)
        
        if self.timeline_focus_selecting and self.timeline_focus_rect:
            x1, y1, x2, y2 = self.timeline_focus_rect
            self.timeline_canvas.create_rectangle(x1, y1, x2, y2,
                                                 fill="#3b82f6", stipple="gray50",
                                                 outline="#93c5fd", width=2, tags="focus_selection")

        # Draw selection rectangle if active
        if self.timeline_selecting and self.timeline_selection_rect:
            x1, y1, x2, y2 = self.timeline_selection_rect
            # Semi-transparent cyan rectangle
            self.timeline_canvas.create_rectangle(x1, y1, x2, y2,
                                                 fill="#00ffff", stipple="gray50",
                                                 outline="#00ffff", width=2, tags="selection")
        
        # Draw zoom indicator (in the selection zone area)
        if self.timeline_zoom != 1.0 or self.timeline_offset > 0:
            zoom_text = f"View {view_start:.2f}s-{view_end:.2f}s | Zoom {self.timeline_zoom:.1f}x"
            self.timeline_canvas.create_text(width-50, select_zone_y + 12, text=zoom_text,
                                           fill="#58a6ff", font=("Arial", 8))

        self._draw_timeline_nav_scrubber()
        self._draw_footage_scrubber()
    
    @staticmethod
    def _vision_action_meta(action):
        """Return ``(template_name, confidence, extra_count, logic_op)`` for any vision/image action."""
        data = action.data if isinstance(action.data, dict) else {}
        target = data.get('target') if isinstance(data.get('target'), dict) else {}
        path = target.get('template_path') or data.get('template_path') or ''
        # "or 0.88" would rewrite a legitimate confidence of 0.0; only fall
        # back when the value is missing/None.
        conf = target.get('confidence', data.get('confidence'))
        conf = float(conf) if conf is not None else 0.88
        targets = data.get('image_targets') if isinstance(data.get('image_targets'), list) else []
        if not path and targets and isinstance(targets[0], dict):
            path = targets[0].get('template_path', '')
            t_conf = targets[0].get('confidence')
            if t_conf is not None:
                conf = float(t_conf)
        name = os.path.basename(path) if path else 'no image'
        extra_count = max(0, len(targets) - 1)
        logic_op = 'AND' if str(data.get('image_logic', 'any')).lower() == 'all' else 'OR'
        return name, conf, extra_count, logic_op

    def _vision_timeline_tooltip(self, action):
        """Build an accurate, readable tooltip for vision and image actions."""
        name, conf, extra_count, logic_op = self._vision_action_meta(action)
        data = action.data if isinstance(action.data, dict) else {}
        er_on_timeout = data.get('on_timeout', 'continue')
        er_suffix = ""
        if er_on_timeout != 'continue':
            er_label = data.get('timeout_label', '')
            er_retry = data.get('retry_count', 3)
            if er_on_timeout == 'jump' and er_label:
                er_suffix = f"\nOn timeout -> jump to '{er_label}'"
            elif er_on_timeout == 'retry':
                er_suffix = f"\nOn timeout -> retry {er_retry}x"
            elif er_on_timeout == 'stop':
                er_suffix = "\nOn timeout -> stop macro"

        if action.type == 'vision_if':
            cond = data.get('condition', 'visible')
            tmpl_desc = f"{name} ({logic_op} +{extra_count})" if extra_count else name
            return (
                f"If Image ({cond})\n"
                f"Image: {tmpl_desc} ({conf:.0%})\n"
                f"Time: {action.timestamp:.3f}s{er_suffix}"
            )
        if action.type == 'vision_until':
            cond = data.get('condition', 'visible')
            return f"Repeat Until Image ({cond})\nImage: {name} ({conf:.0%})\nTime: {action.timestamp:.3f}s{er_suffix}"
        if action.type in {'vision_click', 'image_click'}:
            btn = data.get('button', 'left')
            return f"Click Image ({btn})\nImage: {name} ({conf:.0%})\nTime: {action.timestamp:.3f}s{er_suffix}"
        if action.type in {'vision_wait', 'image_wait'}:
            cond = data.get('condition', 'visible')
            timeout = float(data.get('timeout', 10.0) or 0.0)
            return f"Wait Image ({cond})\nImage: {name} ({conf:.0%}) | Timeout: {timeout:.1f}s\nTime: {action.timestamp:.3f}s{er_suffix}"
        if action.type == 'image_key':
            key = format_key_display(data.get('key', '?'))
            return f"Key on Image [{key}]\nImage: {name} ({conf:.0%})\nTime: {action.timestamp:.3f}s{er_suffix}"
        return f"{action.type}\nImage: {name} ({conf:.0%})\nTime: {action.timestamp:.3f}s{er_suffix}"

    def _draw_timeline_vision_marker(self, idx, action, x, viewport, *, show_action_labels, hover_tag):
        """Render a clear color-coded pill in the dedicated Image sub-lane (y=29)."""
        y_base = 29
        color_map = {
            'vision_click': '#ea580c', 'image_click': '#ea580c',
            'vision_wait': '#d97706', 'image_wait': '#d97706',
            'vision_if': '#ca8a04',
            'vision_until': '#0d9488',
            'image_key': '#15803d',
            'vision_anchor': '#8b5cf6', 'image_anchor': '#8b5cf6',
        }
        badge_map = {
            'vision_click': 'CLK', 'image_click': 'CLK',
            'vision_wait': 'WAIT', 'image_wait': 'WAIT',
            'vision_if': 'IF',
            'vision_until': 'UNTIL',
            'image_key': 'KEY',
            'vision_anchor': 'ANC', 'image_anchor': 'ANC',
        }
        color = color_map.get(action.type, '#0284c7')
        badge = badge_map.get(action.type, 'IMG')
        name, _conf, extra_count, _logic_op = self._vision_action_meta(action)
        selected = idx in self.selected_indices
        hovered = self.timeline_hover_idx == idx

        branch_count = 0
        if action.type == 'vision_if':
            for branch in ('then', 'else'):
                b_start = int(action.data.get(f'{branch}_block_start_index', -1) or -1)
                b_end = int(action.data.get(f'{branch}_block_end_index', -1) or -1)
                if 0 <= b_start <= b_end:
                    branch_count += (b_end - b_start + 1)

        half_w = 14 if len(badge) <= 2 else 18
        if selected or hovered or show_action_labels:
            short_name = name if len(name) <= 14 else name[:12] + ".."
            if extra_count:
                short_name = f"{short_name} +{extra_count}"
            if branch_count:
                short_name = f"{short_name} ({branch_count})"
            label_text = f"{badge}: {short_name}"
            pill_w = max(half_w * 2, min(165, len(label_text) * 6 + 12))
            x0, x1 = x - pill_w // 2, x + pill_w // 2
        else:
            label_text = badge
            x0, x1 = x - half_w, x + half_w

        outline = "#fbbf24" if selected else ("#38bdf8" if hovered else "#f8fafc")
        width = 2 if (selected or hovered) else 1
        self.timeline_canvas.create_rectangle(x0, y_base - 7, x1, y_base + 7,
                                              fill=color, outline=outline, width=width, tags=hover_tag)
        self.timeline_canvas.create_text((x0 + x1) // 2, y_base, text=label_text, fill="white",
                                         font=("Noto Sans", 7, "bold"), tags=hover_tag)
        if action.data.get('on_timeout', 'continue') != 'continue':
            self._draw_recovery_badge(x, y_base, hover_tag)

    def _hit_timeline_block_span(self, x, y):
        """Return ``(block_id, start_idx, end_idx)`` if ``(x, y)`` is on a Block Accent Bar."""
        if not (14 <= y <= 22):
            return None
        for x0, y0, x1, y1, block_id, start_idx, end_idx in getattr(self, "_timeline_block_hitboxes", []):
            if x0 <= x <= x1 and y0 <= y <= y1:
                return block_id, start_idx, end_idx
        return None

    def timeline_double_click(self, event):
        """Double-clicking a Block Span Bar or vision pill opens it in the Blocks editor."""
        if not getattr(self, "actions", None):
            return
        span_hit = self._hit_timeline_block_span(event.x, event.y)
        if span_hit is not None:
            block_id, _s, _e = span_hit
            if hasattr(self, "_set_view_toolbar_mode"):
                self._selected_block_id = block_id
                self._set_view_toolbar_mode("blocks")
                if hasattr(self, "_render_blocks_canvas"):
                    self._render_blocks_canvas()
                if hasattr(self, "_render_block_inspector"):
                    self._render_block_inspector()
            return
        viewport = self._timeline_get_viewport()
        idx = self._timeline_find_action_at_x(
            event.x,
            viewport,
            threshold_px=self._timeline_selection_threshold(),
            canvas_y=event.y,
        )
        if idx is None:
            return
        if not (0 <= idx < len(self.actions)):
            return
        act = self.actions[idx]
        if act.type in ALL_VISION_TYPES or act.type in ALL_IMAGE_TYPES:
            if hasattr(self, "_set_view_toolbar_mode"):
                self._set_view_toolbar_mode("blocks")
                if hasattr(self, "_block_ranges") and hasattr(self, "_selected_block_id"):
                    for bid, (s, e) in self._block_ranges.items():
                        if s <= idx <= e:
                            self._selected_block_id = bid
                            if hasattr(self, "_render_blocks_canvas"):
                                self._render_blocks_canvas()
                            if hasattr(self, "_render_block_inspector"):
                                self._render_block_inspector()
                            break

    def _compute_readonly_block_spans(self):
        """Return ``[(block_node, start_idx, end_idx), ...]`` covering all top-level blocks."""
        actions = getattr(self, "actions", None) or []
        if not actions:
            return []
        blocks = getattr(self, "blocks", None)
        ranges = getattr(self, "_block_ranges", None)
        if (
            blocks
            and ranges
            and not getattr(self, "_blocks_dirty", False)
            and all(b.id in ranges for b in blocks if b.enabled)
        ):
            spans = []
            for node in blocks:
                if not node.enabled:
                    continue
                span = ranges.get(node.id)
                if span and 0 <= span[0] <= span[1] < len(actions):
                    spans.append((node, span[0], span[1]))
            if spans:
                return spans

        rev = getattr(self, "_actions_revision", len(actions))
        cached = getattr(self, "_timeline_block_spans_cache", None)
        if cached is not None and cached[0] == rev:
            return cached[1]

        from core.blocks import blocks_from_actions
        derived = blocks_from_actions(actions)
        spans = []
        cursor = 0
        for node in derived:
            if cursor >= len(actions):
                break
            if node.kind == "recorded_group":
                count = len(node.params.get("actions") or [])
                end_idx = min(len(actions) - 1, cursor + max(1, count) - 1)
            elif node.kind == "if_vision":
                t_end = int(actions[cursor].data.get("then_block_end_index", -1) or -1)
                e_end = int(actions[cursor].data.get("else_block_end_index", -1) or -1)
                end_idx = min(len(actions) - 1, max(cursor, t_end, e_end))
            else:
                end_idx = cursor
            spans.append((node, cursor, end_idx))
            cursor = end_idx + 1
        self._timeline_block_spans_cache = (rev, spans)
        return spans


    def _draw_timeline_cursor_guide(self, canvas_x, viewport=None):
        """Draw a full-height vertical cut/time guide line across all Timeline lanes."""
        canvas = getattr(self, "timeline_canvas", None)
        if canvas is None:
            return
        canvas.delete("timeline_cursor_guide")
        viewport = self._timeline_get_viewport() if viewport is None else viewport
        if canvas_x < viewport["left_px"] or canvas_x > viewport["right_px"]:
            return
        height = max(1, canvas.winfo_height())
        t_val = self._timeline_canvas_x_to_time(canvas_x, viewport, clamp=True)
        canvas.create_line(
            canvas_x, 0, canvas_x, height + 1,
            fill="#38bdf8", width=1, dash=(3, 3), tags="timeline_cursor_guide",
        )
        canvas.create_rectangle(
            canvas_x - 20, 0, canvas_x + 20, 12,
            fill="#0284c7", outline="#38bdf8", width=1, tags="timeline_cursor_guide",
        )
        canvas.create_text(
            canvas_x, 6, text=f"{t_val:.2f}s", fill="white",
            font=("Noto Sans", 7, "bold"), tags="timeline_cursor_guide",
        )

    def _draw_timeline_block_boundaries(self, viewport, height):
        """Draw sleek 5px Block Accent Bars (y=15..20) without cluttering the Actions lane."""
        actions = getattr(self, "actions", None) or []
        self._timeline_block_hitboxes = []
        spans = self._compute_readonly_block_spans()
        if not spans or not actions:
            return

        from editors.vmm_blocks import BLOCK_COLORS, format_block_title

        metrics = self._timeline_band_metrics(height)
        select_zone_y = metrics["select_zone_y"]
        view_left = viewport["left_px"]
        view_right = viewport["right_px"]
        selected_set = set(getattr(self, "selected_indices", []) or [])
        selected_bid = getattr(self, "_selected_block_id", None)
        hover_bid = getattr(self, "_timeline_hover_block_id", None)

        for b_idx, (node, start_idx, end_idx) in enumerate(spans, start=1):
            x0 = self._timeline_time_to_canvas_x(actions[start_idx].timestamp, viewport)
            x1 = self._timeline_time_to_canvas_x(actions[end_idx].timestamp, viewport)
            if x1 < x0:
                x0, x1 = x1, x0
            if (x1 - x0) < 16:
                cx = (x0 + x1) * 0.5
                x0, x1 = cx - 8, cx + 8
            if x1 < view_left or x0 > view_right:
                continue

            x0_draw = max(view_left, x0)
            x1_draw = min(view_right, x1)
            fill, border = BLOCK_COLORS.get(node.kind, ("#334155", "#64748b"))
            block_indices = set(range(start_idx, end_idx + 1))
            is_selected = (selected_bid == node.id) or (bool(block_indices) and block_indices.issubset(selected_set))
            is_hovered = (hover_bid == node.id)

            if is_selected:
                self.timeline_canvas.create_rectangle(
                    x0_draw, 15, x1_draw, select_zone_y,
                    fill="", outline="#fbbf24", width=1, dash=(4, 2),
                )

            outline = "#fbbf24" if is_selected else ("#38bdf8" if is_hovered else border)
            self.timeline_canvas.create_rectangle(
                x0_draw, 15, x1_draw, 20,
                fill=fill, outline=outline, width=1,
            )

            # Show block label only on hover/selection so the Timeline stays clean
            if is_selected or is_hovered:
                short_title = format_block_title(node)
                label = f"B{b_idx}: {short_title}"
                if len(label) > 28:
                    label = label[:26] + ".."
                pill_w = max(44, min(200, len(label) * 6 + 12))
                cx = (x0_draw + x1_draw) * 0.5
                px0 = max(view_left, cx - pill_w / 2)
                px1 = min(view_right, px0 + pill_w)
                self.timeline_canvas.create_rectangle(
                    px0, 2, px1, 15, fill=fill, outline=outline, width=1,
                )
                self.timeline_canvas.create_text(
                    (px0 + px1) / 2, 8, text=label,
                    fill="white", font=("Noto Sans", 7, "bold"),
                )

            self._timeline_block_hitboxes.append((x0_draw, 14, x1_draw, 22, node.id, start_idx, end_idx))

    def _draw_recovery_badge(self, x, y_base, hover_tag):
        """Draw a small shield icon () overlay on timeline actions with error recovery configured (Feature 7).
        
        Only drawn when the action has on_timeout set to something other than 'continue',
        indicating error recovery is configured.
        
        Args:
            x: X position of the action on the timeline canvas
            y_base: Y position (vertical center) of the action shape
            hover_tag: Canvas tag for the action (for event binding)
        """
        badge_x = x - 7
        badge_y = y_base - 7
        # Badge background (amber circle for shield)
        self.timeline_canvas.create_oval(
            badge_x - 5, badge_y - 5, badge_x + 5, badge_y + 5,
            fill="#f59e0b", outline="#d97706", width=1, tags=hover_tag
        )
        # Shield icon approximated as "S" text
        self.timeline_canvas.create_text(
            badge_x, badge_y, text="S", fill="white",
            font=("Arial", 5, "bold"), tags=hover_tag
        )
    
    def _hexagon_points(self, cx, cy, r):
        """Calculate hexagon vertices for timeline rendering.
        
        Args:
            cx: Center X coordinate
            cy: Center Y coordinate
            r: Radius (distance from center to vertex)
            
        Returns:
            Flat list of coordinates [x1, y1, x2, y2, ...] for create_polygon
        """
        points = []
        for i in range(6):
            angle = math.radians(60 * i - 30)  # Start at -30° for flat-top hexagon
            points.append(cx + r * math.cos(angle))
            points.append(cy + r * math.sin(angle))
        return points
    
    def calculate_time_interval(self, visible_time, track_width=None):
        """Calculate appropriate time interval for markers.

        The interval is also scaled by the visible duration so a very large
        Time value cannot make the redraw emit an unbounded number of canvas
        items.
        """
        if visible_time < 1:
            interval = 0.1  # 100ms
        elif visible_time < 5:
            interval = 0.5  # 500ms
        elif visible_time < 10:
            interval = 1.0  # 1s
        elif visible_time < 30:
            interval = 2.0  # 2s
        elif visible_time < 60:
            interval = 5.0  # 5s
        else:
            interval = 10.0  # 10s

        if track_width is not None and track_width > 60:
            max_markers = max(2, min(120, int(track_width / 60)))
        else:
            max_markers = 120
        if visible_time > 0:
            interval = max(interval, visible_time / max_markers)
        return interval
    
    def timeline_click(self, event):
        """Click on timeline to select action and prepare for drag"""
        viewport = self._timeline_get_viewport()
        self._timeline_store_context_time(
            self._timeline_canvas_x_to_time(event.x, viewport, clamp=False),
            sync_footage=False,
        )

        # Check if clicking on a Block Accent Bar (y=14..22)
        span_hit = self._hit_timeline_block_span(event.x, event.y)
        if span_hit is not None:
            block_id, start_idx, end_idx = span_hit
            self._selected_block_id = block_id
            self.selected_indices = list(range(start_idx, end_idx + 1))
            self.draw_path()
            self.refresh_properties_panel()
            return

        # Check if clicking on ruler area (top 14 pixels)
        if event.y < 14:
            # Start ruler drag for horizontal scroll
            self.timeline_ruler_dragging = True
            self.timeline_ruler_drag_start = event.x
            self.timeline_ruler_drag_offset_start = viewport["view_start"]
            if getattr(self, '_has_recording_footage', lambda: False)():
                self.draw_path()
            return
        
        # Check if clicking in selection zone (bottom ~35% of timeline)
        canvas_height = self.timeline_canvas.winfo_height()
        if canvas_height > 1:
            metrics = self._timeline_band_metrics(canvas_height)
            select_zone_y = metrics["select_zone_y"]
            focus_zone_y = metrics["focus_zone_y"]
            if select_zone_y <= event.y < focus_zone_y:
                # Always start drag-to-select in selection zone
                self.timeline_selecting = True
                self.timeline_selection_start_x = event.x
                self.timeline_selection_band = (select_zone_y + 2, focus_zone_y - 2)
                return
            if event.y >= focus_zone_y:
                self.timeline_focus_selecting = True
                self.timeline_focus_start_x = event.x
                self.timeline_focus_band = (focus_zone_y + 2, canvas_height - 2)
                return
        
        if not self.actions:
            canvas_height = self.timeline_canvas.winfo_height()
            metrics = self._timeline_band_metrics(canvas_height)
            if event.y >= metrics["focus_zone_y"]:
                self.timeline_focus_selecting = True
                self.timeline_focus_start_x = event.x
                self.timeline_focus_band = (metrics["focus_zone_y"] + 2, canvas_height - 2)
            else:
                # Start drag-to-select even with no actions
                self.timeline_selecting = True
                self.timeline_selection_start_x = event.x
                self.timeline_selection_band = (metrics["select_zone_y"] + 2, metrics["focus_zone_y"] - 2)
            return

        closest_idx = self._timeline_find_action_at_x(event.x, viewport, threshold_px=self._timeline_selection_threshold(), canvas_y=event.y)
        if closest_idx is None:
            # Click is too far from any action - start drag-to-select
            canvas_height = self.timeline_canvas.winfo_height()
            metrics = self._timeline_band_metrics(canvas_height)
            self.timeline_selecting = True
            self.timeline_selection_start_x = event.x
            self.timeline_selection_band = (
                metrics["select_zone_y"] + 2,
                metrics["focus_zone_y"] - 2,
            )
            self.selected_indices = []
            self.draw_path()
            self.refresh_properties_panel()
            return
        
        # Check for Shift+Click (range selection)
        if event.state & 0x0001:  # Shift key pressed
            self.shift_click_range_selection(closest_idx)
            self.draw_path()
            self.refresh_properties_panel()
            return
        else:
            # Normal action selection and drag
            # If clicking on an already selected action, keep the multi-selection for dragging
            if closest_idx not in self.selected_indices:
                # Not selected yet - reset selection to just this one
                self.selected_indices = [closest_idx]
            # else: keep current selection (allows dragging multiple selected actions)
            
            self.timeline_dragging = True
            self.timeline_drag_idx = closest_idx
            # Freeze max_time at the start of drag to prevent timeline scale changes
            self.timeline_drag_frozen_max_time = self._timeline_get_actual_max_time()
            self.draw_path()
            self.refresh_properties_panel()

    def timeline_ctrl_click(self, event):
        """Ctrl+Click to multi-select actions"""
        if not self.actions:
            return

        viewport = self._timeline_get_viewport()
        self._timeline_store_context_time(
            self._timeline_canvas_x_to_time(event.x, viewport, clamp=False),
            sync_footage=False,
        )
        closest_idx = self._timeline_find_action_at_x(event.x, viewport, threshold_px=self._timeline_selection_threshold(), canvas_y=event.y)
        if closest_idx is None:
            return
        
        # Toggle selection
        if closest_idx in self.selected_indices:
            self.selected_indices.remove(closest_idx)
        else:
            self.selected_indices.append(closest_idx)
            self.selected_indices.sort()
        
        self.draw_path()
        self.refresh_properties_panel()
    
    def timeline_drag(self, event):
        """Drag action on timeline to change timing OR draw selection rectangle"""
        # Handle ruler drag for horizontal scrolling
        if self.timeline_ruler_dragging and self.timeline_ruler_drag_start is not None:
            viewport = self._timeline_get_viewport()
            delta_x = event.x - self.timeline_ruler_drag_start
            time_delta = (delta_x / viewport["track_width"]) * viewport["visible_duration"]
            self._set_timeline_offset(self.timeline_ruler_drag_offset_start - time_delta, viewport["max_time"], redraw=False)
            if hasattr(self, 'request_timeline_redraw'):
                self.request_timeline_redraw()
            else:
                self.draw_timeline()
            return
        
        # Handle drag-to-select mode
        if self.timeline_selecting:
            # Update selection rectangle
            if self.timeline_selection_start_x is not None:
                band_top, band_bottom = getattr(self, 'timeline_selection_band', (0, self.timeline_canvas.winfo_height()))
                self.timeline_selection_rect = (
                    min(self.timeline_selection_start_x, event.x),
                    band_top,
                    max(self.timeline_selection_start_x, event.x),
                    band_bottom
                )
                if hasattr(self, 'request_timeline_redraw'):
                    self.request_timeline_redraw()
                else:
                    self.draw_timeline()
            return

        if self.timeline_focus_selecting:
            if self.timeline_focus_start_x is not None:
                band_top, band_bottom = getattr(self, 'timeline_focus_band', (0, self.timeline_canvas.winfo_height()))
                self.timeline_focus_rect = (
                    min(self.timeline_focus_start_x, event.x),
                    band_top,
                    max(self.timeline_focus_start_x, event.x),
                    band_bottom,
                )
                if hasattr(self, 'request_timeline_redraw'):
                    self.request_timeline_redraw()
                else:
                    self.draw_timeline()
            return
        
        # Normal action dragging mode
        if not self.timeline_dragging or self.timeline_drag_idx is None:
            return
        
        if self.timeline_drag_idx >= len(self.actions):
            return
        
        action = self.actions[self.timeline_drag_idx]
        
        # Allow dragging all action types including paths (move), mouse_delta, image_click, variables
        if action.type not in TIMELINE_INTERACTIVE_TYPES:
            return
        
        viewport = self._timeline_get_viewport()

        # Calculate new timestamp
        new_time = self._timeline_canvas_x_to_time(event.x, viewport)
        if hasattr(self, '_clamp_timestamp_value'):
            new_time = self._clamp_timestamp_value(new_time)
        new_time = max(0.01, new_time)
        
        # Save to history on first drag
        if not hasattr(self, '_timeline_drag_started') or not self._timeline_drag_started:
            self.save_history()
            self._timeline_drag_started = True
        
        # Calculate time delta
        old_timestamp = action.timestamp
        time_delta = new_time - old_timestamp
        
        # If multiple actions selected, move them all together
        if len(self.selected_indices) > 1 and self.timeline_drag_idx in self.selected_indices:
            # Move all selected actions by the same time delta, preserving relative distances
            
            # Find the minimum timestamp that would result after applying time_delta
            min_result_time = min(self.actions[idx].timestamp + time_delta
                                 for idx in self.selected_indices if idx < len(self.actions))
            
            # If any would go below 0.01, adjust the delta to bring the minimum to exactly 0.01
            if min_result_time < 0.01:
                # Correction needed to avoid negative times while preserving spacing
                corrected_delta = time_delta + (0.01 - min_result_time)
            else:
                corrected_delta = time_delta
            
            # Apply corrected delta to all (preserves relative distances)
            for idx in self.selected_indices:
                if idx < len(self.actions):
                    self.actions[idx].timestamp += corrected_delta
        else:
            # Single action drag - update timestamp and handle related actions
            action.timestamp = new_time
            
            # Click/release timing can be edited without dragging internal movement actions.
            if action.type == 'click':
                button = action.data.get('button', 'left')
                # Find the matching release for this click
                release_idx = None
                for i in range(self.timeline_drag_idx + 1, len(self.actions)):
                    if self.actions[i].type == 'release' and self.actions[i].data.get('button') == button:
                        release_idx = i
                        break
                
                if release_idx is not None:
                    release_time = self.actions[release_idx].timestamp
                    if new_time >= release_time:
                        new_time = max(0.0, release_time - 0.01)
                        action.timestamp = new_time
            
            elif action.type == 'release':
                # Find matching click and move it by the same delta
                for i in range(self.timeline_drag_idx - 1, -1, -1):
                    if (self.actions[i].type == 'click' and
                        self.actions[i].data.get('button') == action.data.get('button')):
                        delta = new_time - old_timestamp
                        self.actions[i].timestamp = max(0, self.actions[i].timestamp + delta)
                        break
            
            elif action.type == 'press':
                key = action.data.get('key')
                for i in range(self.timeline_drag_idx + 1, len(self.actions)):
                    if (self.actions[i].type == 'key_release' and
                        self.actions[i].data.get('key') == key):
                        time_delta = new_time - old_timestamp
                        self.actions[i].timestamp = max(new_time + 0.01, self.actions[i].timestamp + time_delta)
                        break
            
            elif action.type == 'key_release':
                # When dragging a key_release, find and move the corresponding press
                key = action.data.get('key')
                press_idx = None
                
                # Find the matching press before this key_release
                for i in range(self.timeline_drag_idx - 1, -1, -1):
                    if self.actions[i].type == 'press' and self.actions[i].data.get('key') == key:
                        press_idx = i
                        break
                
                if press_idx is not None:
                    old_press_time = self.actions[press_idx].timestamp
                    hold_duration = max(0.01, old_timestamp - old_press_time)
                    new_press_time = new_time - hold_duration
                    if new_press_time < 0.0:
                        new_press_time = 0.0
                        new_time = hold_duration
                        action.timestamp = new_time

                    self.actions[press_idx].timestamp = new_press_time
            
            elif action.type == 'move':
                # Move actions can be dragged independently
                # No additional actions need to be moved with it
                pass

        if hasattr(self, '_sanitize_action_timestamps'):
            self._sanitize_action_timestamps()
        if hasattr(self, '_mark_actions_changed'):
            try:
                self._mark_actions_changed(invalidate_canvas=False)
            except TypeError:
                self._mark_actions_changed()
        
        if hasattr(self, 'request_timeline_redraw'):
            self.request_timeline_redraw()
        else:
            self.draw_timeline()

    def timeline_release(self, event):
        """Release drag on timeline OR finalize selection"""
        # Reset ruler drag
        if self.timeline_ruler_dragging:
            self.timeline_ruler_dragging = False
            self.timeline_ruler_drag_start = None
            self.timeline_ruler_drag_offset_start = 0.0
            return
        
        # Handle drag-to-select mode
        if self.timeline_selecting:
            if self.timeline_selection_rect and self.actions:
                viewport = self._timeline_get_viewport()

                # Convert X coordinates to time
                x1, _, x2, _ = self.timeline_selection_rect
                time1 = self._timeline_canvas_x_to_time(x1, viewport)
                time2 = self._timeline_canvas_x_to_time(x2, viewport)
                
                # Ensure time1 <= time2
                if time1 > time2:
                    time1, time2 = time2, time1

                self._timeline_store_context_time((time1 + time2) / 2, sync_footage=False)
                
                # Select all actions within time range
                selection_viewport = dict(viewport)
                selection_viewport["view_start"] = time1
                selection_viewport["view_end"] = time2
                self.selected_indices = [
                    i for i in self._timeline_visible_action_indices(selection_viewport)
                    if i < len(self.actions)
                    and (a := self.actions[i]).type in TIMELINE_INTERACTIVE_TYPES
                    and self._timeline_action_type_visible(a)
                ]
            
            # Exit selection mode
            self.timeline_selecting = False
            self.timeline_selection_start_x = None
            self.timeline_selection_band = None
            self.timeline_selection_rect = None
            self.draw_path()
            self.refresh_properties_panel()
            return

        if self.timeline_focus_selecting:
            if self.timeline_focus_rect:
                viewport = self._timeline_get_viewport()
                x1, _, x2, _ = self.timeline_focus_rect
                time1 = self._timeline_canvas_x_to_time(x1, viewport)
                time2 = self._timeline_canvas_x_to_time(x2, viewport)

                if time1 > time2:
                    time1, time2 = time2, time1

                self.focus_region_active = True
                self.focus_region_start = time1
                self.focus_region_end = time2

            self.timeline_focus_selecting = False
            self.timeline_focus_start_x = None
            self.timeline_focus_band = None
            self.timeline_focus_rect = None
            self.draw_path()
            self.refresh_properties_panel()
            return
        
        # Normal action drag release
        selected_refs = self._get_selected_action_refs()
        self.timeline_dragging = False
        self.timeline_drag_idx = None
        self._timeline_drag_started = False
        # Clear frozen max_time
        self.timeline_drag_frozen_max_time = None
        
        # Re-sort actions by timestamp after drag
        if self.actions:
            self._sort_actions_by_timestamp(selected_refs)

        self.draw_path()
        self.refresh_properties_panel()
    
    def timeline_hover(self, event):
        """Coalesce high-frequency pointer motion before rebuilding hover state."""
        pending = getattr(self, '_timeline_hover_pending', None)
        if pending is not None:
            pending.x = event.x
            pending.y = event.y
            pending.widget = event.widget
        else:
            self._timeline_hover_pending = types.SimpleNamespace(
                x=event.x,
                y=event.y,
                widget=event.widget,
            )

        if getattr(self, '_timeline_hover_after_id', None) is not None:
            return

        try:
            self._timeline_hover_after_id = self.after(24, self._run_pending_timeline_hover)
        except tk.TclError:
            self._timeline_hover_after_id = None
            self._timeline_hover_pending = None

    def _run_pending_timeline_hover(self):
        self._timeline_hover_after_id = None
        event = getattr(self, '_timeline_hover_pending', None)
        self._timeline_hover_pending = None
        if event is None:
            return
        self._timeline_hover_impl(event)

    def _timeline_hover_impl(self, event):
        """Resolve the latest hover position, update the cut guide line, and show tooltip."""
        if not self.actions:
            return

        viewport = self._timeline_get_viewport()
        self._draw_timeline_cursor_guide(event.x, viewport)
        span_hit = self._hit_timeline_block_span(event.x, event.y)
        new_hover_bid = span_hit[0] if span_hit is not None else None
        if getattr(self, "_timeline_hover_block_id", None) != new_hover_bid:
            self._timeline_hover_block_id = new_hover_bid
            self.draw_timeline()
            self._draw_timeline_cursor_guide(event.x, viewport)

        closest_idx = self._timeline_find_action_at_x(event.x, viewport, threshold_px=self._timeline_selection_threshold(), canvas_y=event.y)

        if closest_idx is not None:
            
            if self.timeline_hover_idx != closest_idx:
                self.timeline_hover_idx = closest_idx
                self.draw_timeline()
                
                # Show tooltip
                action = self.actions[closest_idx]
                if action.type == 'click':
                    button = action.data.get('button', 'left')
                    pos = action.data.get('x', 0), action.data.get('y', 0)
                    tooltip_text = f"Click {button.upper()} at ({pos[0]}, {pos[1]})\nTime: {action.timestamp:.3f}s"
                elif action.type == 'press':
                    key = format_key_display(action.data)
                    tooltip_text = f"Key: {key}\nTime: {action.timestamp:.3f}s"
                elif action.type == 'release':
                    button = action.data.get('button', 'left')
                    pos = action.data.get('x', 0), action.data.get('y', 0)
                    tooltip_text = f"Release {button.upper()} at ({pos[0]}, {pos[1]})\nTime: {action.timestamp:.3f}s"
                elif action.type == 'key_release':
                    key = format_key_display(action.data)
                    tooltip_text = f"Key Release: {key}\nTime: {action.timestamp:.3f}s"
                elif action.type == 'move':
                    pos = action.data.get('x', 0), action.data.get('y', 0)
                    tooltip_text = f"Move to ({pos[0]}, {pos[1]})\nTime: {action.timestamp:.3f}s"
                elif action.type == 'scroll':
                    pos = action.data.get('x', 0), action.data.get('y', 0)
                    sdx = action.data.get('dx', 0)
                    sdy = action.data.get('dy', 0)
                    tooltip_text = f"Scroll at ({pos[0]}, {pos[1]}) dx={sdx} dy={sdy}\nTime: {action.timestamp:.3f}s"
                elif action.type in ALL_IMAGE_TYPES or action.type in ALL_VISION_TYPES:
                    tooltip_text = self._vision_timeline_tooltip(action)
                elif action.type == 'mouse_delta':
                    dx = action.data.get('dx', 0)
                    dy = action.data.get('dy', 0)
                    tooltip_text = f"Mouse Delta\ndx={dx}, dy={dy}\nTime: {action.timestamp:.3f}s"
                elif action.type == 'set_variable':
                    var_name = action.data.get('variable_name', '?')
                    value = action.data.get('value', 0)
                    tooltip_text = f"Set Variable\n{var_name} = {value}\nTime: {action.timestamp:.3f}s"
                elif action.type == 'increment_variable':
                    var_name = action.data.get('variable_name', '?')
                    delta = action.data.get('delta', 1)
                    tooltip_text = f"Increment Variable\n{var_name} += {delta}\nTime: {action.timestamp:.3f}s"
                elif action.type == 'label':
                    label_name = action.data.get('label_name', '?')
                    tooltip_text = f"Label: {label_name}\nTime: {action.timestamp:.3f}s"
                elif action.type == 'jump':
                    target = action.data.get('target_label', '?')
                    tooltip_text = f"↪ Jump → {target}\nTime: {action.timestamp:.3f}s"
                elif action.type == 'if_condition':
                    ctype = action.data.get('condition_type', 'variable')
                    true_lbl = action.data.get('true_label', '')
                    false_lbl = action.data.get('false_label', '')
                    if ctype == 'variable':
                        var = action.data.get('variable_name', '?')
                        op = action.data.get('operator', '==')
                        val = action.data.get('compare_value', 0)
                        cond_str = f"{var} {op} {val}"
                    elif ctype == 'image_found':
                        tpl = os.path.basename(action.data.get('template_path', '?'))
                        cond_str = f"image found: {tpl}"
                    else:
                        px_x = action.data.get('px_x', 0)
                        px_y = action.data.get('px_y', 0)
                        cond_str = f"pixel ({px_x},{px_y})"
                    tooltip_text = (f" If {cond_str}\n"
                                   f"  TRUE → {true_lbl or '(continue)'}\n"
                                   f"  FALSE → {false_lbl or '(continue)'}\n"
                                   f"Time: {action.timestamp:.3f}s")
                else:
                    tooltip_text = f"{action.type}\nTime: {action.timestamp:.3f}s"
                
                # Create tooltip window
                if self.timeline_tooltip:
                    self.timeline_tooltip.destroy()
                
                self.timeline_tooltip = tk.Toplevel(self)
                self.timeline_tooltip.wm_overrideredirect(True)
                self.timeline_tooltip.wm_attributes("-topmost", True)
                
                label = tk.Label(self.timeline_tooltip, text=tooltip_text,
                               bg="#1f2937", fg="white", font=("Arial", 9),
                               padx=8, pady=4, relief="solid", borderwidth=1)
                label.pack()
                
                # Position tooltip
                x = self.timeline_canvas.winfo_rootx() + event.x + 10
                y = self.timeline_canvas.winfo_rooty() + event.y - 30
                self.timeline_tooltip.wm_geometry(f"+{x}+{y}")
        else:
            if self.timeline_hover_idx is not None:
                self.timeline_hover_idx = None
                self.draw_timeline()
            if self.timeline_tooltip:
                self.timeline_tooltip.destroy()
                self.timeline_tooltip = None
    
    def timeline_leave(self, event):
        """Hide tooltip when leaving timeline"""
        pending_id = getattr(self, '_timeline_hover_after_id', None)
        if pending_id is not None:
            try:
                self.after_cancel(pending_id)
            except tk.TclError:
                pass
            self._timeline_hover_after_id = None
        self._timeline_hover_pending = None
        if hasattr(self, "timeline_canvas") and self.timeline_canvas is not None:
            self.timeline_canvas.delete("timeline_cursor_guide")
        if self.timeline_hover_idx is not None or getattr(self, "_timeline_hover_block_id", None) is not None:
            self.timeline_hover_idx = None
            self._timeline_hover_block_id = None
            self.draw_timeline()
        if self.timeline_tooltip:
            self.timeline_tooltip.destroy()
            self.timeline_tooltip = None
    
    def timeline_mousewheel(self, event):
        """Scroll timeline with wheel by default; Ctrl+wheel zooms."""
        if not (event.state & 0x0004):
            direction = -0.15 if event.delta > 0 else 0.15
            self.timeline_scroll_viewport_fraction(direction)
            return

        viewport = self._timeline_get_viewport()
        anchor_time = self._timeline_canvas_x_to_time(event.x, viewport, clamp=False)

        if event.delta > 0:
            # Zoom IN (increase): instant
            self.timeline_zoom_in(anchor_time=anchor_time)
        else:
            # Zoom OUT (decrease): instant, symmetric with zoom in
            self.timeline_zoom_out(anchor_time=anchor_time)
    
    def _cancel_pending_timeline_zoom(self):
        if self.timeline_zoom_timer is not None:
            try:
                self.after_cancel(self.timeline_zoom_timer)
            except tk.TclError:
                pass
        self.timeline_zoom_timer = None
        self.timeline_zoom_pending = None
        self.timeline_zoom_anchor_time = None

    def _apply_pending_zoom(self):
        """Apply pending zoom out after scroll stops"""
        if self.timeline_zoom_pending is not None:
            pending_zoom = self.timeline_zoom_pending
            anchor_time = self.timeline_zoom_anchor_time
            self.timeline_zoom_pending = None
            self.timeline_zoom_timer = None
            self.timeline_zoom_anchor_time = None
            self._set_timeline_zoom(pending_zoom, anchor_time=anchor_time)
    
    def timeline_zoom_change(self, delta, anchor_time=None):
        """Change timeline zoom level"""
        self._cancel_pending_timeline_zoom()
        self._set_timeline_zoom(self.timeline_zoom + delta, anchor_time=anchor_time)

    def timeline_zoom_in(self, anchor_time=None):
        """Zoom timeline in using the configured multiplicative strength."""
        self._cancel_pending_timeline_zoom()
        self._set_timeline_zoom(self._timeline_zoomed_in_value(), anchor_time=anchor_time)

    def timeline_zoom_out(self, anchor_time=None):
        """Zoom timeline out using the inverse of the configured zoom-in strength."""
        self._cancel_pending_timeline_zoom()
        self._set_timeline_zoom(self._timeline_zoomed_out_value(), anchor_time=anchor_time)

    def _timeline_zoom_strength(self):
        try:
            strength = float(getattr(self, 'preset_timeline_zoom_strength').get())
        except Exception:
            strength = 0.20
        if not math.isfinite(strength):
            strength = 0.20
        return max(0.01, strength)

    def _timeline_zoom_base(self, zoom_level=None):
        try:
            base_zoom = float(self.timeline_zoom if zoom_level is None else zoom_level)
        except (TypeError, ValueError):
            base_zoom = 1.0
        if not math.isfinite(base_zoom):
            base_zoom = 1.0
        return max(0.5, base_zoom)

    def _timeline_zoom_factor(self):
        return 1.0 + self._timeline_zoom_strength()

    def _timeline_zoomed_in_value(self, zoom_level=None):
        return self._timeline_zoom_base(zoom_level) * self._timeline_zoom_factor()

    def _timeline_zoomed_out_value(self, zoom_level=None):
        return max(0.5, self._timeline_zoom_base(zoom_level) / self._timeline_zoom_factor())

    def _timeline_zoom_step(self, zoom_level=None):
        return max(0.05, self._timeline_zoom_strength() * self._timeline_zoom_base(zoom_level))
    
    def timeline_zoom_reset(self):
        """Reset timeline zoom to default"""
        self._cancel_pending_timeline_zoom()
        self._set_timeline_zoom(1.0)

    def timeline_clear_focus_region(self):
        self.focus_region_active = False
        self.focus_region_start = 0.0
        self.focus_region_end = None
        self.timeline_focus_selecting = False
        self.timeline_focus_start_x = None
        self.timeline_focus_band = None
        self.timeline_focus_rect = None
        self.draw_path()

    def timeline_scroll_viewport_fraction(self, fraction):
        """Scroll horizontally by a fraction of the current visible viewport."""
        viewport = self._timeline_get_viewport()
        self.timeline_scroll_horizontal(viewport["visible_duration"] * fraction)
    
    def timeline_scroll_horizontal(self, direction):
        """
        Scroll timeline horizontally
        Args:
            direction: float, positive for right, negative for left (in seconds)
        """
        if not self.actions:
            return

        self._set_timeline_offset(self.timeline_offset + direction, redraw=False)
        if hasattr(self, 'request_timeline_redraw'):
            self.request_timeline_redraw()
        else:
            self.draw_timeline()

    def _draw_timeline_nav_scrubber(self):
        if not hasattr(self, 'timeline_nav_canvas'):
            return

        canvas = self.timeline_nav_canvas
        canvas.delete("all")
        width = max(10, canvas.winfo_width())
        height = max(10, canvas.winfo_height())
        canvas.create_rectangle(2, 3, width - 2, height - 3, fill="#111827", outline="#374151")

        max_time = self._timeline_get_actual_max_time()
        if max_time <= 0:
            return

        viewport = self._timeline_get_viewport(max_time)
        track_width = max(1, width - 8)
        x1 = 4 + ((viewport["view_start"] / max_time) * track_width)
        x2 = 4 + ((viewport["view_end"] / max_time) * track_width)
        canvas.create_rectangle(x1, 4, max(x1 + 6, x2), height - 4, fill="#60a5fa", outline="#bfdbfe")

    def _set_timeline_offset_from_nav_x(self, x, redraw=True):
        if not self.actions:
            return

        canvas = self.timeline_nav_canvas
        width = max(10, canvas.winfo_width())
        max_time = self._timeline_get_actual_max_time()
        if max_time <= 0:
            return

        viewport = self._timeline_get_viewport(max_time)
        track_left = 4
        track_width = max(1, width - 8)
        visible_duration = viewport["visible_duration"]
        normalized = min(1.0, max(0.0, (x - track_left) / track_width))
        new_center = normalized * max_time
        self._set_timeline_offset(new_center - (visible_duration / 2), max_time, redraw=redraw)

    def timeline_nav_click(self, event):
        self.timeline_nav_dragging = True
        self._set_timeline_offset_from_nav_x(event.x)

    def timeline_nav_drag(self, event):
        if self.timeline_nav_dragging:
            self._set_timeline_offset_from_nav_x(event.x, redraw=False)
            if hasattr(self, 'request_timeline_redraw'):
                self.request_timeline_redraw()
            else:
                self.draw_timeline()

    def timeline_nav_release(self, event):
        self.timeline_nav_dragging = False

    def footage_scrub_click(self, event):
        if not self._footage_scrub_hit_test(event.x, event.y):
            self.timeline_footage_scrubbing = False
            return "break"

        self.timeline_footage_scrubbing = True
        self._scrub_footage_bar_from_x(event.x, redraw=True)
        return "break"

    def footage_scrub_drag(self, event):
        if getattr(self, 'timeline_footage_scrubbing', False):
            self._scrub_footage_bar_from_x(event.x, redraw=False)
            if hasattr(self, 'request_canvas_redraw'):
                self.request_canvas_redraw(redraw_timeline=False, refresh_list=False)
            else:
                self.draw_path(redraw_timeline=False, refresh_list=False)
        return "break"

    def footage_scrub_release(self, event):
        if getattr(self, 'timeline_footage_scrubbing', False):
            self.timeline_footage_scrubbing = False
            self._scrub_footage_bar_from_x(event.x, redraw=True)
        return "break"
    
    def find_action_pairs(self):
        """
        Find matching pairs of Click-Release and Press-KeyRelease
        Returns: dict {press_idx: release_idx}
        """
        pairs = {}
        
        # Track open clicks by button type
        open_clicks = {}  # {button: idx}
        # Track open key presses by key
        open_keys = {}  # {key: idx}
        
        for idx, action in enumerate(self.actions):
            if action.type == 'click':
                button = action.data.get('button', 'left')
                open_clicks[button] = idx
            
            elif action.type == 'release':
                button = action.data.get('button', 'left')
                if button in open_clicks:
                    pairs[open_clicks[button]] = idx
                    del open_clicks[button]
            
            elif action.type == 'press':
                key = action.data.get('key', '')
                open_keys[key] = idx
            
            elif action.type == 'key_release':
                key = action.data.get('key', '')
                if key in open_keys:
                    pairs[open_keys[key]] = idx
                    del open_keys[key]
        
        return pairs
    
    def shift_click_range_selection(self, click_idx):
        """
        Shift+Click range selection
        Selects all actions between last selected and clicked action
        """
        if not self.selected_indices:
            # No previous selection, just select clicked
            self.selected_indices = [click_idx]
            return
        
        # Get last selected index
        last_idx = self.selected_indices[-1] if self.selected_indices else 0
        
        # Select range between last and clicked
        start = min(last_idx, click_idx)
        end = max(last_idx, click_idx)
        
        # Add all indices in range
        for i in range(start, end + 1):
            if i not in self.selected_indices and self._timeline_action_type_visible(self.actions[i]):
                self.selected_indices.append(i)
        
        # Sort for consistency
        self.selected_indices.sort()
    
    def timeline_context_menu(self, event):
        """Right-click on timeline"""
        viewport = self._timeline_get_viewport()
        self._timeline_store_context_time(
            self._timeline_canvas_x_to_time(event.x, viewport, clamp=False),
            sync_footage=False,
        )

        menu = tk.Menu(self, tearoff=0, bg="#2a2a2a", fg="white",
                      activebackground="#3a3a3a", activeforeground="white")

        has_entries = False
        if self.clipboard:
            menu.add_command(label="Paste Here", command=lambda: self.paste(prefer_timeline_context=True))
            has_entries = True

        if not self.actions and not has_entries:
            menu.add_command(label="No actions", state="disabled")
        else:
            if has_entries and self.actions:
                menu.add_separator()
            menu.add_command(label="Sort by Time", command=self.sort_by_time)
            if hasattr(self, "convert_selection_to_block"):
                menu.add_command(
                    label="Convert Selection to Block",
                    state="normal" if getattr(self, "selected_indices", None) else "disabled",
                    command=self.convert_selection_to_block,
                )
            if hasattr(self, "_set_view_toolbar_mode"):
                menu.add_command(
                    label="Open in Blocks Editor",
                    command=lambda: self._set_view_toolbar_mode("blocks"),
                )
        
        self._post_context_menu(menu, event.x_root, event.y_root)
    
    def sort_by_time(self):
        """Sort all actions by timestamp"""
        selected_refs = self._get_selected_action_refs()
        self.save_history()
        self._sort_actions_by_timestamp(selected_refs)
        self.draw_path()
        self.refresh_properties_panel()
        self.show_status_message("Actions sorted by time", level="success")
