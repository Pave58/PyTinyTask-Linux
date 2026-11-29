"""
Visual Macro Maker - Advanced visual editor for macros
Extracted and refactored from the original main.py
"""

import tkinter as tk
from tkinter import messagebox, filedialog
import time
import copy
import json
import logging
import os
import math

from core.action import Action, ALL_IMAGE_TYPES, FLOW_CONTROL_TYPES
from core.footage import FootageStore, clone_footage_frames, delete_footage_store
from utils.platform_utils import get_open_windows
from utils.keybinds_config import KeybindsManager
from editors.keybinds_dialog import KeybindsDialog
from editors.vmm_timeline import TimelineMixin
from editors.vmm_canvas import CANVAS_MIN_ZOOM, CanvasMixin
from editors.vmm_properties import PropertiesMixin
from editors.vmm_preview import PreviewMixin
from editors.vmm_actions import ActionCreationMixin
from editors.vmm_path_mode import PathModeMixin
from editors.vmm_quick_drag import QuickDragMixin
from editors.quick_capture import QuickImageMixin
from editors.vmm_blocks import BlocksWorkspaceMixin
from editors.vmm_context_menu import ContextMenuMixin
from utils.tooltips import Tooltip

# Import ImageMatcher with graceful fallback
try:
    from core.image_matcher import ImageMatcher, CV2_AVAILABLE as IMAGE_MATCHING_AVAILABLE
except ImportError:
    IMAGE_MATCHING_AVAILABLE = False
    ImageMatcher = None

logger = logging.getLogger(__name__)

EDITOR_FONT_FAMILY = "Noto Sans"
EDITOR_FONT_TITLE = (EDITOR_FONT_FAMILY, 16, "bold")
EDITOR_FONT_SECTION = (EDITOR_FONT_FAMILY, 12, "bold")
EDITOR_FONT_CONTROL = (EDITOR_FONT_FAMILY, 10)
EDITOR_FONT_CONTROL_BOLD = (EDITOR_FONT_FAMILY, 10, "bold")
EDITOR_FONT_HELP = (EDITOR_FONT_FAMILY, 9)
EDITOR_FONT_HELP_BOLD = (EDITOR_FONT_FAMILY, 9, "bold")
EDITOR_FONT_CAPTION = (EDITOR_FONT_FAMILY, 8)
EDITOR_FONT_CAPTION_BOLD = (EDITOR_FONT_FAMILY, 8, "bold")

TOOLBAR_CONTENT_HEIGHT = 44
TOOLBAR_TAB_WIDTH = 9
TOOLBAR_BUTTON_WIDTH = 7
TOOLBAR_BUTTON_PADX = 8
TOOLBAR_BUTTON_PADY = 4
TOOLBAR_GROUP_PADX = 4
TOOLBAR_GROUP_PADY = 4


class VisualMacroMaker(tk.Toplevel, TimelineMixin, CanvasMixin, PropertiesMixin,
                        PreviewMixin, ActionCreationMixin, PathModeMixin,
                        QuickDragMixin, QuickImageMixin, BlocksWorkspaceMixin,
                        ContextMenuMixin):
    """
    Visual Macro Maker
    
    Features:
    - Modern GitHub-inspired dark theme with smooth animations
    - Enhanced visual feedback and intuitive controls
    - Full keyboard shortcuts support
    - Advanced editing capabilities (position, timing, properties)
    - Multi-selection with rubber band and Ctrl
    - Timeline editor with drag-to-adjust timing
    - Zoom & Pan controls for large macros
    - Grid & snap to grid functionality
    - Undo/Redo history
    - Context menus everywhere
    - Beautiful property panels with live editing
    """
    
    def __init__(self, actions, on_save=None, footage=None, view_state=None):
        super().__init__()
        self.withdraw()
        self.title("Visual Macro Maker")
        self.actions = actions
        self.footage_store = None
        if isinstance(footage, FootageStore):
            self.footage_store = footage
            self.footage_frames = []
        elif isinstance(footage, str) and os.path.exists(footage):
            self.footage_store = FootageStore(footage)
            self.footage_frames = []
        else:
            self.footage_frames = clone_footage_frames(footage)
        self.footage_scrub_time = 0.0
        self._footage_image_cache = {}
        if self.footage_store:
            self._footage_timestamps = self.footage_store.list_timestamps()
        else:
            self._footage_timestamps = [float(frame.get('timestamp', 0.0) or 0.0) for frame in self.footage_frames]
        self.canvas_background_mode = 'footage' if self._footage_timestamps else 'none'
        self.target_screenshot = None
        self.target_preview_rect = None
        self.view_toolbar_mode = 'preview'
        self._original_action_count = len(actions)  # Track for unsaved changes detection
        self.on_save = on_save
        self.selected_indices = []
        
        # Keybinds management
        self.keybinds_manager = KeybindsManager()
        
        # View state
        self.zoom = 1.0
        self.pan_x = 0
        self.pan_y = 0
        self._pending_view_state = self._sanitize_view_state(view_state)
        self._initial_view_state_supplied = self._pending_view_state is not None
        self._initial_view_checked = False
        self._canvas_configure_redraw_id = None
        self._canvas_redraw_id = None
        self._canvas_redraw_request = None
        self._canvas_last_size = None
        self.show_grid = False
        self.snap_to_grid = False
        self.show_path = True
        self.show_moves = False
        self.show_clicks = True
        self.show_holds = True
        self.show_footage_cursor = True
        self.enabled_screen_rects = None
        self.timeline_show_moves = True
        self.timeline_show_clicks = True
        self.timeline_show_keys = True
        self.timeline_show_images = True
        self.timeline_show_flow = True
        self.grid_size = 20
        
        # Interaction state
        self.dragging = False
        self.panning = False
        self._space_pan_held = False
        self.rubber_band_active = False
        self.rubber_band_start = None
        self.rubber_band_rect = None
        self.timeline_dragging = False
        self.timeline_drag_idx = None
        self._drag_started = False
        self.timeline_drag_frozen_max_time = None  # Freeze timeline scale during drag
        self.timeline_zoom = 1.0  # Timeline zoom level
        self.timeline_offset = 0.0  # Timeline horizontal scroll offset (in seconds)
        self.timeline_hover_idx = None  # Track hovered action for tooltip
        self.timeline_ruler_dragging = False  # Dragging ruler to scroll
        self.timeline_ruler_drag_start = None  # Start position for ruler drag
        self.timeline_nav_dragging = False
        
        # Drag-to-select state for timeline
        self.timeline_selecting = False
        self.timeline_selection_start_x = None
        self.timeline_selection_rect = None
        self.timeline_focus_selecting = False
        self.timeline_footage_scrubbing = False
        self.timeline_focus_start_x = None
        self.timeline_focus_rect = None
        self.focus_region_active = False
        self.focus_region_start = 0.0
        self.focus_region_end = None
        self.timeline_context_time = None
        self._timeline_context_active = False
        
        # Zoom delay state (for smooth zoom out)
        self.timeline_zoom_pending = None
        self.timeline_zoom_timer = None
        self._timeline_layout_redraw_id = None
        self._timeline_redraw_id = None
        self._timeline_canvas_last_size = None
        self._timeline_nav_canvas_last_size = None
        self._footage_scrub_canvas_last_size = None
        
        # Action creation presets (configurable defaults for new actions)
        self.presets = self._load_presets()
        
        # Preset tk variables (bound to UI controls)
        self.preset_click_delay = tk.DoubleVar(value=self.presets.get("click_delay", 0.5))
        self.preset_click_hold = tk.DoubleVar(value=self.presets.get("click_hold", 0.1))
        self.preset_click_button = tk.StringVar(value=self.presets.get("click_button", "left"))
        self.preset_drag_delay = tk.DoubleVar(value=self.presets.get("drag_delay", 0.5))
        self.preset_drag_duration = tk.DoubleVar(value=self.presets.get("drag_duration", 0.5))
        self.preset_drag_button = tk.StringVar(value=self.presets.get("drag_button", "left"))
        self.preset_drag_steps = tk.IntVar(value=self.presets.get("drag_steps", 10))
        self.preset_drag_steps_mode = tk.StringVar(value=self.presets.get("drag_steps_mode", "auto"))  # "auto" or "manual"
        self.preset_key_delay = tk.DoubleVar(value=self.presets.get("key_delay", 0.5))
        self.preset_key_hold = tk.DoubleVar(value=self.presets.get("key_hold", 0.1))
        self.preset_move_delay = tk.DoubleVar(value=self.presets.get("move_delay", 0.1))
        self.preset_scroll_delay = tk.DoubleVar(value=self.presets.get("scroll_delay", 0.5))
        self.preset_scroll_amount = tk.IntVar(value=self.presets.get("scroll_amount", -120))
        self.preset_path_delay = tk.DoubleVar(value=self.presets.get("path_delay", 0.5))
        self.preset_path_interval = tk.DoubleVar(value=self.presets.get("path_interval", 0.1))
        self.preset_quick_drag_duration = tk.DoubleVar(value=self.presets.get("quick_drag_duration", 0.5))
        self.preset_image_confidence = tk.DoubleVar(value=self.presets.get("image_confidence", 0.88))
        self.preset_image_timeout = tk.DoubleVar(value=self.presets.get("image_timeout", 5.0))
        self.preset_image_wait_timeout = tk.DoubleVar(value=self.presets.get("image_wait_timeout", 30.0))
        self.preset_image_search_mode = tk.StringVar(value=self.presets.get("image_search_mode", "fullscreen"))
        self.preset_preview_zoom_strength = tk.DoubleVar(value=self.presets.get("preview_zoom_strength", 1.10))
        self.preset_timeline_zoom_strength = tk.DoubleVar(value=self.presets.get("timeline_zoom_strength", 0.20))
        
        # Quick Drag state (Q-click-W workflow)
        self.quick_drag_state = "idle"  # idle, awaiting_start, awaiting_end
        self.quick_drag_start_pos = None
        self.quick_drag_button = self.preset_drag_button.get()
        self.quick_drag_duration = self.preset_quick_drag_duration.get()
        
        # Drag mode state (for place_drag_point method)
        self.drag_start_pos = None
        self.keyboard_drag_start = None
        self.drag_duration_var = self.preset_drag_duration  # Reuse preset var
        self.drag_button_var = self.preset_drag_button  # Reuse preset var
        self._canvas_primary_click_handler = None
        self._active_tool_mode_name = None
        
        # Path mode state
        self.path_mode_active = False  # True when path recording is active
        self.path_mode_type = None  # "follow" or "point"
        self.path_points = []  # Store path points
        self.path_recording = False  # For follow mode: currently recording
        self.path_start_time = 0  # Start time for path recording
        
        # Bookmarks and markers
        self.bookmarks = {}  # {timestamp: {"name": str, "color": str}}
        self.multi_track_view = True  # Enable multi-track view (separate lanes)
        
        # Data tracking
        self.click_items = {}
        self.move_items = {}
        self.history = []
        self.redo_history = []
        self.clipboard = []
        self._saved = True
        self._dirty = False
        self._actions_revision = 0
        self._canvas_revision = 0
        self._timeline_revision = 0
        self._original_actions_snapshot = self._serialize_actions_snapshot()
        
        # Window settings
        self.is_fullscreen = False
        self.is_topmost = False
        self.preview_mode = False
        self.preview_alpha = 0.7
        self.target_window = None  # Will be set for preview mode
        self.configure(bg="#0d1117")
        self.protocol("WM_DELETE_WINDOW", self.close)  # Confirmation on window close
        try:
            __import__('utils.platform_utils', fromlist=['maximize_window']).maximize_window(self)  # Maximize window (not fullscreen)
            self.setup_ui()
            self.setup_keybindings()
            if self._pending_view_state:
                self._apply_view_state(self._pending_view_state)
            self.timeline_canvas_configure()
            self.update_idletasks()
        finally:
            self.deiconify()
        self.after_idle(self._redraw_canvas_after_layout)

    def show_status_message(self, message, level="info"):
        """Show lightweight editor feedback in the toolbar stats label."""
        if not hasattr(self, 'stats_label') or not self.stats_label:
            return

        colors = {
            "info": "#8b949e",
            "success": "#3fb950",
            "warning": "#d29922",
            "error": "#f85149",
        }
        self.stats_label.configure(text=message, fg=colors.get(level, "#8b949e"))
        self.after(1800, self._restore_default_status_message)

    def _restore_default_status_message(self):
        if hasattr(self, '_refresh_stats_label'):
            self._refresh_stats_label()

    @staticmethod
    def _merge_optional_dirty_flag(current, incoming):
        if current is True or incoming is True:
            return True
        if current is False or incoming is False:
            return False
        return None

    def request_canvas_redraw(
        self,
        *,
        redraw_timeline=True,
        refresh_list=True,
        update_dirty=None,
        delay_ms=16,
        restart=False,
    ):
        """Coalesce expensive canvas redraws triggered by high-frequency input."""
        request = getattr(self, '_canvas_redraw_request', None)
        incoming = {
            "redraw_timeline": bool(redraw_timeline),
            "refresh_list": bool(refresh_list),
            "update_dirty": update_dirty,
        }
        if request is None:
            self._canvas_redraw_request = incoming
        else:
            request["redraw_timeline"] = bool(request.get("redraw_timeline")) or incoming["redraw_timeline"]
            request["refresh_list"] = bool(request.get("refresh_list")) or incoming["refresh_list"]
            request["update_dirty"] = self._merge_optional_dirty_flag(
                request.get("update_dirty"),
                incoming["update_dirty"],
            )

        if getattr(self, '_canvas_redraw_id', None) is not None:
            if not restart:
                return
            try:
                self.after_cancel(self._canvas_redraw_id)
            except Exception:
                pass
            self._canvas_redraw_id = None

        try:
            if delay_ms and delay_ms > 0:
                self._canvas_redraw_id = self.after(int(delay_ms), self._run_pending_canvas_redraw)
            else:
                self._canvas_redraw_id = self.after_idle(self._run_pending_canvas_redraw)
        except tk.TclError:
            self._canvas_redraw_id = None

    def _run_pending_canvas_redraw(self):
        self._canvas_redraw_id = None
        request = getattr(self, '_canvas_redraw_request', None) or {}
        self._canvas_redraw_request = None
        try:
            self.draw_path(
                redraw_timeline=bool(request.get("redraw_timeline", True)),
                refresh_list=bool(request.get("refresh_list", True)),
                update_dirty=request.get("update_dirty", None),
            )
        except tk.TclError:
            pass

    def request_timeline_redraw(self, *, delay_ms=16):
        """Coalesce timeline redraws produced by drag, wheel, and nav motion."""
        if getattr(self, '_timeline_redraw_id', None) is not None:
            return

        try:
            if delay_ms and delay_ms > 0:
                self._timeline_redraw_id = self.after(int(delay_ms), self._run_pending_timeline_redraw)
            else:
                self._timeline_redraw_id = self.after_idle(self._run_pending_timeline_redraw)
        except tk.TclError:
            self._timeline_redraw_id = None

    def _run_pending_timeline_redraw(self):
        self._timeline_redraw_id = None
        try:
            self.draw_timeline()
        except tk.TclError:
            pass

    def _pan_view_by(self, dx, dy):
        """Pan the current editor/preview viewport by a pixel delta."""
        dx = int(dx)
        dy = int(dy)
        self.pan_x += dx
        self.pan_y += dy
        canvas = getattr(self, 'canvas', None)
        if canvas is not None:
            try:
                canvas.move("all", dx, dy)
            except tk.TclError:
                pass
        if hasattr(self, 'request_canvas_redraw'):
            # Keep the transformed canvas visible while a burst of pan events is
            # arriving. Rebuilding the full preview for every motion event causes
            # the old canvas to be deleted repeatedly and produces visible flashes.
            self.request_canvas_redraw(
                redraw_timeline=False,
                refresh_list=False,
                delay_ms=140,
                restart=True,
            )
        else:
            self.draw_path(redraw_timeline=False, refresh_list=False)

    @staticmethod
    def _sanitize_view_state(view_state):
        if not isinstance(view_state, dict):
            return None

        viewport = view_state.get("viewport") if isinstance(view_state.get("viewport"), dict) else view_state
        try:
            zoom = float(viewport.get("zoom", 1.0))
            pan_x = float(viewport.get("pan_x", 0.0))
            pan_y = float(viewport.get("pan_y", 0.0))
        except (TypeError, ValueError, AttributeError):
            return None

        if not math.isfinite(zoom) or not math.isfinite(pan_x) or not math.isfinite(pan_y):
            return None

        return {
            "viewport": {
                "zoom": max(CANVAS_MIN_ZOOM, zoom),
                "pan_x": pan_x,
                "pan_y": pan_y,
            }
        }

    def _apply_view_state(self, view_state):
        sanitized = self._sanitize_view_state(view_state)
        if not sanitized:
            return False

        viewport = sanitized["viewport"]
        self.zoom = viewport["zoom"]
        self.pan_x = viewport["pan_x"]
        self.pan_y = viewport["pan_y"]
        if hasattr(self, "zoom_label"):
            self.zoom_label.config(text=f"{int(self.zoom * 100)}%")
        return True

    def get_editor_view_state(self):
        return {
            "viewport": {
                "zoom": round(float(getattr(self, "zoom", 1.0)), 4),
                "pan_x": round(float(getattr(self, "pan_x", 0.0)), 2),
                "pan_y": round(float(getattr(self, "pan_y", 0.0)), 2),
            }
        }

    def _redraw_canvas_after_layout(self):
        try:
            self.update_idletasks()
        except tk.TclError:
            return
        self._ensure_initial_view_when_canvas_ready()
        self._canvas_last_size = None
        self.draw_path(redraw_timeline=False, refresh_list=False, update_dirty=False)

    def _canvas_has_ready_size(self):
        canvas = getattr(self, 'canvas', None)
        if canvas is None:
            return False
        try:
            return canvas.winfo_width() > 1 and canvas.winfo_height() > 1
        except tk.TclError:
            return False

    def _ensure_initial_view_when_canvas_ready(self):
        if getattr(self, '_initial_view_checked', False):
            return False
        if not self._canvas_has_ready_size():
            return False

        if getattr(self, '_initial_view_state_supplied', False):
            self._initial_view_checked = True
            return False

        adjusted = False
        if hasattr(self, '_ensure_initial_view_contains_footage_source'):
            adjusted = bool(self._ensure_initial_view_contains_footage_source())
        if hasattr(self, '_ensure_initial_view_contains_actions'):
            adjusted = adjusted or bool(self._ensure_initial_view_contains_actions())
        self._initial_view_checked = True
        return adjusted

    def _on_canvas_configure(self, event=None):
        size = (getattr(event, "width", None), getattr(event, "height", None))
        if size == self._canvas_last_size:
            return
        self._canvas_last_size = size

        if self._canvas_configure_redraw_id is not None:
            try:
                self.after_cancel(self._canvas_configure_redraw_id)
            except tk.TclError:
                pass
        self._canvas_configure_redraw_id = self.after_idle(self._finish_canvas_configure_redraw)

    def _finish_canvas_configure_redraw(self):
        self._canvas_configure_redraw_id = None
        self._ensure_initial_view_when_canvas_ready()
        self.draw_path(redraw_timeline=False, refresh_list=False, update_dirty=False)

    def _serialize_actions_snapshot(self):
        """Return an isolated, comparable snapshot for dirty-state checks.

        Action equality compares type, timestamp and payload, so retaining
        cloned ``Action`` instances avoids serializing every nested dictionary
        twice during a property edit.  The snapshot remains independent from
        the live action list.
        """
        return VisualMacroMaker._clone_action_list(self.actions)

    @staticmethod
    def _clone_action_list(actions):
        """Clone actions without deepcopying the Python object graph twice.

        ``copy.deepcopy(Action(...))`` is convenient but becomes a visible UI
        pause for large macros.  A validated ``Action`` can copy its scalar
        fields directly while deep-copying only the mutable payload; legacy
        action-like objects still use the validated wire representation.
        """
        cloned = []
        for action in actions or []:
            clone_method = getattr(action, 'clone', None)
            if callable(clone_method):
                try:
                    cloned.append(clone_method())
                    continue
                except Exception:
                    pass
            try:
                cloned.append(Action.from_dict(action.to_dict()))
            except (AttributeError, TypeError, ValueError):
                # Keep compatibility with legacy integrations that may put a
                # compatible object in the action list.
                cloned.append(copy.deepcopy(action))
        return cloned

    def _invalidate_canvas_render_cache(self):
        """Drop visual caches that depend on action geometry or viewport state."""
        for attr in (
            "_canvas_path_photo",
            "_canvas_path_raster_key",
            "_canvas_path_geometry",
            "_canvas_path_geometry_key",
            "_canvas_path_delta_fallback_key",
            "_canvas_path_delta_fallback_needed",
            "_canvas_draw_action_indices",
            "_canvas_draw_action_indices_key",
            "_canvas_movement_point_map",
            "_canvas_movement_point_map_key",
            "_canvas_movement_hit_index",
            "_canvas_movement_hit_index_key",
            "_canvas_last_raster_hit_points",
            "_canvas_last_movement_hit_context",
            "_canvas_has_rasterized_movement_layer",
            "_canvas_raster_path_disabled_key",
            "_canvas_raster_hover_idx",
            "_canvas_marker_photo",
            "_canvas_marker_raster_key",
            "_canvas_marker_geometry",
            "_canvas_marker_geometry_key",
            "_canvas_has_rasterized_marker_layer",
            "_canvas_raster_marker_disabled_key",
            "_background_photo_cache",
            "_background_photo_cache_key",
            "_background_opacity_source_cache",
            "_background_opacity_source_cache_key",
            "_macro_cursor_cache",
            "_native_cursor_index",
            "bg_photos",
        ):
            if hasattr(self, attr):
                # The preview image is independent of edited action geometry.
                # Keep its decoded PhotoImage cache alive when only an action
                # changes; rebuilding it was the source of the visible flash.
                if attr in {
                    "_background_photo_cache",
                    "_background_photo_cache_key",
                    "_background_opacity_source_cache",
                    "_background_opacity_source_cache_key",
                    "bg_photos",
                }:
                    continue
                setattr(self, attr, None)

    def _mark_actions_changed(self, *, invalidate_canvas=True, invalidate_timeline=True):
        """Mark document state as modified without serializing the full macro."""
        self._dirty = True
        self._saved = False
        self._actions_revision = int(getattr(self, "_actions_revision", 0) or 0) + 1
        if invalidate_canvas:
            self._canvas_revision = int(getattr(self, "_canvas_revision", 0) or 0) + 1
            self._invalidate_canvas_render_cache()
        if invalidate_timeline:
            self._timeline_revision = int(getattr(self, "_timeline_revision", 0) or 0) + 1
        if invalidate_timeline and hasattr(self, '_invalidate_timeline_render_cache'):
            self._invalidate_timeline_render_cache()
        if getattr(self, "view_toolbar_mode", "preview") != "blocks":
            self._blocks_dirty = True

    def _mark_actions_saved(self):
        """Mark the current action list as the saved baseline."""
        self._dirty = False
        self._saved = True

    @staticmethod
    def _clamp_timestamp_value(value, default=0.0):
        """Return a finite non-negative timestamp for editor-side calculations."""
        try:
            timestamp = float(value)
        except (TypeError, ValueError):
            return max(0.0, float(default))

        if not math.isfinite(timestamp):
            return max(0.0, float(default))
        return max(0.0, timestamp)

    def _sanitize_action_timestamps(self):
        """Clamp impossible editor timestamps without changing action order."""
        changed = False
        for action in getattr(self, 'actions', []) or []:
            clamped = self._clamp_timestamp_value(getattr(action, 'timestamp', 0.0))
            if getattr(action, 'timestamp', None) != clamped:
                action.timestamp = clamped
                changed = True
        return changed

    def _get_timeline_end_time(self):
        """Return the largest timestamp in the macro, independent of list order."""
        self._sanitize_action_timestamps()
        if not self.actions:
            return 0.0
        return max(self._clamp_timestamp_value(action.timestamp) for action in self.actions)

    def _get_selected_action_refs(self):
        """Return selected action objects so selection can survive re-sorting."""
        return [
            self.actions[idx]
            for idx in getattr(self, 'selected_indices', []) or []
            if 0 <= idx < len(self.actions)
        ]

    def _sort_actions_by_timestamp(self, selected_refs=None):
        """Stable-sort actions by time, clamp invalid negatives, and restore selection."""
        if selected_refs is None:
            selected_refs = self._get_selected_action_refs()

        selected_ids = {id(action) for action in selected_refs or []}
        indexed_actions = list(enumerate(getattr(self, 'actions', []) or []))
        for _, action in indexed_actions:
            action.timestamp = self._clamp_timestamp_value(getattr(action, 'timestamp', 0.0))

        indexed_actions.sort(key=lambda item: (item[1].timestamp, item[0]))
        self.actions = [action for _, action in indexed_actions]

        if selected_ids:
            self.selected_indices = [
                idx for idx, action in enumerate(self.actions)
                if id(action) in selected_ids
            ]
        else:
            self.selected_indices = []

        if self.timeline_context_time is not None:
            self.timeline_context_time = self._clamp_timestamp_value(self.timeline_context_time)

        self._actions_revision = int(getattr(self, "_actions_revision", 0) or 0) + 1
        if getattr(self, "view_toolbar_mode", "preview") != "blocks":
            self._blocks_dirty = True
            self._block_ranges = None

        return self.selected_indices

    def _preferred_insert_timestamp(self, default_delay=0.1, prefer_timeline_context=False):
        """Choose a sane timestamp for newly inserted actions."""
        delay = self._clamp_timestamp_value(default_delay)
        selected_refs = self._get_selected_action_refs()
        if selected_refs:
            return max(self._clamp_timestamp_value(action.timestamp) for action in selected_refs) + delay

        if prefer_timeline_context and getattr(self, '_timeline_context_active', False):
            return self._clamp_timestamp_value(self.timeline_context_time)

        return self._get_timeline_end_time() + delay

    def _insert_actions_at_timestamp(self, new_actions, selected_refs=None):
        """Append new actions, sort by time, select them, and keep their range visible."""
        new_actions = [action for action in new_actions if action is not None]
        if not new_actions:
            return []

        for action in new_actions:
            action.timestamp = self._clamp_timestamp_value(getattr(action, 'timestamp', 0.0))

        self.actions.extend(new_actions)
        self._sort_actions_by_timestamp(selected_refs or new_actions)
        self._timeline_context_active = False
        if hasattr(self, '_mark_actions_changed'):
            self._mark_actions_changed()

        try:
            start_time = min(action.timestamp for action in new_actions)
            end_time = max(action.timestamp for action in new_actions)
            self.timeline_ensure_range_visible(start_time, end_time, redraw=False)
        except Exception:
            pass

        return self.selected_indices

    def _set_action_timestamp(self, action, new_time):
        """Set one action's absolute timeline time and keep editor ordering valid."""
        if action not in self.actions:
            return None

        action.timestamp = self._clamp_timestamp_value(new_time)
        self._sort_actions_by_timestamp([action])
        if hasattr(self, '_mark_actions_changed'):
            self._mark_actions_changed()
        return action.timestamp

    def _has_unsaved_changes(self, exact=False):
        """Return True when editor state differs from loaded snapshot."""
        if not exact:
            return bool(getattr(self, '_dirty', False) or not getattr(self, '_saved', True))

        original_snapshot = getattr(self, '_original_actions_snapshot', None)
        if original_snapshot is None:
            return bool(self.history)
        changed = self._serialize_actions_snapshot() != original_snapshot
        self._dirty = changed
        self._saved = not changed
        return changed

    def _refresh_stats_label(self):
        """Refresh toolbar stats while preserving canvas draw expectations."""
        if hasattr(self, '_get_action_stats'):
            stats = self._get_action_stats()
        else:
            action_count = len(getattr(self, 'actions', []))
            stats = {
                'total_clicks': 0,
                'total_keys': 0,
                'total_img': 0,
                'total_delta': 0,
                'duration': 0.0,
                'action_count': action_count,
            }

        if 'action_count' not in stats:
            stats['action_count'] = len(getattr(self, 'actions', []))

        if hasattr(self, 'stats_label') and self.stats_label:
            selected_count = len(getattr(self, 'selected_indices', []))
            has_changes = self._has_unsaved_changes(exact=False)
            unsaved_badge = getattr(self, 'unsaved_badge', None)

            parts = []
            if hasattr(self, '_format_stats_label'):
                parts.append(self._format_stats_label(stats))
            else:
                parts.append(f"{stats['action_count']} action{'s' if stats['action_count'] != 1 else ''}")

            if selected_count:
                parts.append(f"{selected_count} selected")
            if unsaved_badge is None:
                parts.append("modified" if has_changes else "saved")

            self.stats_label.configure(
                text=" · ".join(parts),
                fg="#8b949e" if unsaved_badge is not None else ("#d29922" if has_changes else "#8b949e"),
            )
            if unsaved_badge is not None:
                if has_changes:
                    unsaved_badge.configure(text="Unsaved", bg="#92400e", fg="#fef3c7")
                else:
                    unsaved_badge.configure(text="Saved", bg="#1f2937", fg="#8b949e")

        return stats

    def _update_dirty_state(self):
        """Keep save state in sync with current action snapshot."""
        self._saved = not self._has_unsaved_changes(exact=False)
        self._refresh_stats_label()
        return not self._saved

    def _show_properties_placeholder(self, message="Select an action to edit", color="gray"):
        """Render default placeholder in properties panel."""
        if not hasattr(self, 'props_frame'):
            return

        def build(panel):
            self.info_label = tk.Label(
                panel,
                text=message,
                fg=color,
                bg="#1a1a1a",
                font=EDITOR_FONT_CONTROL,
                justify="center",
            )
            self.info_label.pack(pady=15)

        if hasattr(self, '_render_properties_content'):
            self._render_properties_content(build, reset_scroll=True)
        else:
            for widget in self.props_frame.winfo_children():
                widget.destroy()
            build(self.props_frame)

        if hasattr(self, 'props_header_hint'):
            self.props_header_hint.configure(text="Select an action to inspect and edit")

    def refresh_properties_panel(self):
        """Refresh properties panel from current selection safely."""
        valid_indices = [idx for idx in self.selected_indices if 0 <= idx < len(self.actions)]
        self.selected_indices = valid_indices

        if not valid_indices:
            self._show_properties_placeholder()
            return

        if hasattr(self, 'props_header_hint'):
            if len(valid_indices) > 1:
                self.props_header_hint.configure(text=f"{len(valid_indices)} actions selected")
            else:
                self.props_header_hint.configure(text="Inspect and edit selected action")

        show_properties = self.show_properties
        show_func = getattr(show_properties, "__func__", show_properties)
        show_code = getattr(show_func, "__code__", None)
        if show_code and "reset_scroll" in show_code.co_varnames:
            show_properties(valid_indices[0], reset_scroll=False)
        else:
            show_properties(valid_indices[0])

    def _track_document_change(self, callback):
        """Run one property edit, saving undo history only when data actually changes."""
        if not callable(callback):
            return None

        # The history entry and the dirty-state comparison need the same
        # detached pre-edit state. Reusing this clone avoids copying every
        # nested action payload twice for one property edit.
        before_actions = VisualMacroMaker._clone_action_list(self.actions)
        before_selection = list(getattr(self, 'selected_indices', []) or [])
        before_snapshot = before_actions

        try:
            if hasattr(self, '_invalidate_timeline_render_cache'):
                self._invalidate_timeline_render_cache()
            result = callback()
        except Exception as exc:
            logger.error(f"Property edit failed: {exc}", exc_info=True)
            # A property callback may update several fields before one of its
            # later operations fails. Restore the complete detached snapshot
            # so a failed edit can never leave an untracked partial document.
            self.actions = before_actions
            self.selected_indices = self._normalize_selection_indices(
                before_selection, len(before_actions)
            )
            if hasattr(self, '_invalidate_timeline_render_cache'):
                self._invalidate_timeline_render_cache()
            try:
                self.draw_path()
            except Exception:
                logger.debug("Could not redraw after rolling back a property edit", exc_info=True)
            try:
                self.refresh_properties_panel()
            except Exception:
                logger.debug("Could not refresh properties after rollback", exc_info=True)
            if hasattr(self, '_has_unsaved_changes'):
                self._has_unsaved_changes(exact=True)
            if hasattr(self, '_refresh_stats_label'):
                self._refresh_stats_label()
            self.show_status_message(f"Property edit failed: {exc}", level="error")
            return None

        after_snapshot = self._serialize_actions_snapshot()
        if after_snapshot != before_snapshot:
            if len(self.history) >= 20:
                self.history.pop(0)
            self.history.append(self._make_history_entry(before_actions, self.selected_indices))
            self.redo_history.clear()
            if hasattr(self, '_mark_actions_changed'):
                self._mark_actions_changed()
            self._update_dirty_state()

        return result
    
    def setup_keybindings(self):
        """Setup all keyboard shortcuts using keybinds manager"""
        kb = self.keybinds_manager

        for class_tag, sequence, func_id in getattr(self, "_vmm_copy_class_bindings", []):
            try:
                self.unbind_class(class_tag, sequence)
            except Exception:
                pass
            try:
                self.deletecommand(func_id)
            except Exception:
                pass
        old_tag = getattr(self, "_vmm_copy_bindtag", None)
        if old_tag:
            def remove_copy_tag(widget):
                try:
                    widget.bindtags(tuple(tag for tag in widget.bindtags() if tag != old_tag))
                    for child in widget.winfo_children():
                        remove_copy_tag(child)
                except tk.TclError:
                    pass
            remove_copy_tag(self)
        self._vmm_copy_class_bindings = []

        for sequence in list(self.bind() or []):
            if sequence.startswith("<"):
                try:
                    self.unbind(sequence)
                except Exception:
                    pass

        self.bind("<Return>", self._commit_focused_entry_on_return, add="+")
        
        # Helper function to only bind if keybind exists and is not empty
        def safe_bind(action_name, callback):
            keybind = kb.get(action_name)
            if keybind and keybind.strip():  # Only bind if not empty
                self.bind(keybind, callback)
        
        # Action keybinds
        safe_bind("add_click", lambda e: self.add_click_mode())
        safe_bind("add_click_mouse", lambda e: self.add_click_mode())
        safe_bind("add_drag", lambda e: self.add_drag_mode())
        safe_bind("add_drag_mouse", lambda e: self.add_drag_mode())
        safe_bind("add_key", lambda e: self.add_key_mode())
        safe_bind("delete", lambda e: self.delete_selected())
        safe_bind("duplicate", lambda e: self._duplicate_selected())
        
        # Quick Drag keybinds (Q-click-W-click workflow)
        safe_bind("quick_drag_start", lambda e: self.start_quick_drag())
        safe_bind("quick_drag_confirm", lambda e: self.confirm_quick_drag())
        safe_bind("quick_drag_cancel", lambda e: self.cancel_quick_drag())
        
        # Edit keybinds
        safe_bind("undo", lambda e: self.undo())
        safe_bind("redo", lambda e: self.redo())
        safe_bind("copy", lambda e: self.copy_selected())
        safe_bind("paste", lambda e: self.paste())
        safe_bind("select_all", lambda e: self.select_all())
        safe_bind("save", lambda e: self.save_changes())

        # Put an editor-only bindtag before Tk's Entry/Text class bindings,
        # which otherwise consume Ctrl+C before the Toplevel shortcut runs.
        # Normal text copy continues when no macro rows are selected.
        copy_sequence = kb.get("copy")
        if copy_sequence and copy_sequence.strip():
            try:
                self._vmm_copy_bindtag = f"VisualMacroMakerCopy{id(self)}"
                func_id = self.bind_class(
                    self._vmm_copy_bindtag, copy_sequence,
                    self._copy_selected_shortcut,
                )
                self._vmm_copy_class_bindings.append(
                    (self._vmm_copy_bindtag, copy_sequence, func_id)
                )

                def install_copy_tag(widget):
                    try:
                        tags = widget.bindtags()
                        if self._vmm_copy_bindtag not in tags:
                            widget.bindtags((tags[0], self._vmm_copy_bindtag, *tags[1:]))
                        for child in widget.winfo_children():
                            install_copy_tag(child)
                    except tk.TclError:
                        pass

                install_copy_tag(self)
            except Exception:
                logger.debug("Could not bind macro copy shortcut across editor widgets",
                             exc_info=True)
        self.bind("<Destroy>", self._cleanup_copy_class_bindings, add="+")
        
        # View keybinds - toggle checkbox vars before calling toggle methods
        safe_bind("toggle_grid", lambda e: (self.grid_var.set(not self.grid_var.get()), self.toggle_grid()))
        safe_bind("toggle_snap", lambda e: (self.snap_var.set(not self.snap_var.get()), self.toggle_snap()))
        safe_bind("toggle_path", lambda e: (self.path_var.set(not self.path_var.get()), self.toggle_path()))
        safe_bind("fullscreen", lambda e: self.toggle_fullscreen())
        safe_bind("topmost", lambda e: self.toggle_topmost())
        safe_bind("preview_mode", lambda e: self.toggle_preview_mode())
        safe_bind("zoom_in", lambda e: self.zoom_change(0.1))
        safe_bind("zoom_out", lambda e: self.zoom_change(-0.1))
        safe_bind("zoom_reset", lambda e: self.zoom_reset())
        
        # Arrow keys pan only when the canvas itself owns focus, so listboxes
        # and other property controls keep their normal keyboard navigation.
        def safe_timeline_scroll(direction):
            """Scroll timeline only if focus is not on an Entry widget"""
            focused = self.focus_get()
            if not isinstance(focused, tk.Entry):
                self.timeline_scroll_horizontal(direction)
        
        # Alt + Arrow for timeline navigation (horizontal scroll)
        self.bind("<Alt-Left>", lambda e: safe_timeline_scroll(-0.5))
        self.bind("<Alt-Right>", lambda e: safe_timeline_scroll(0.5))
        
        # Regular arrows for canvas movement
        self.bind("<Up>", lambda e: self._pan_canvas_from_arrow_key(0, -1))
        self.bind("<Down>", lambda e: self._pan_canvas_from_arrow_key(0, 1))
        self.bind("<Left>", lambda e: self._pan_canvas_from_arrow_key(-1, 0))
        self.bind("<Right>", lambda e: self._pan_canvas_from_arrow_key(1, 0))
        self.bind("<KeyPress-space>", self._space_pan_key_down, add="+")
        self.bind("<KeyRelease-space>", self._space_pan_key_up, add="+")
        
        # Shift + Arrow for faster movement (10px steps)
        self.bind("<Shift-Up>", lambda e: self._pan_canvas_from_arrow_key(0, -10))
        self.bind("<Shift-Down>", lambda e: self._pan_canvas_from_arrow_key(0, 10))
        self.bind("<Shift-Left>", lambda e: self._pan_canvas_from_arrow_key(-10, 0))
        self.bind("<Shift-Right>", lambda e: self._pan_canvas_from_arrow_key(10, 0))

        def path_mode_dispatch(event=None):
            if isinstance(getattr(event, 'widget', None), tk.Entry):
                return None
            if getattr(self, 'path_mode_active', False):
                if getattr(self, 'path_mode_type', None) == 'follow':
                    self.toggle_path_recording()
                    return "break"
                if getattr(self, 'path_mode_type', None) == 'point':
                    self.finish_path_point()
                    return "break"
            return None

        def cancel_transient_modes(event=None):
            if getattr(self, 'path_mode_active', False):
                self.cancel_path_mode()
                return "break"
            if getattr(self, 'quick_drag_state', 'idle') != 'idle':
                self.cancel_quick_drag()
                return "break"
            return None

        self.bind('<space>', path_mode_dispatch, add="+")
        self.bind('<Return>', path_mode_dispatch, add="+")
        self.bind('<Escape>', cancel_transient_modes, add="+")
        if hasattr(self, "canvas"):
            self.canvas.bind('<space>', path_mode_dispatch, add="+")
            self.canvas.bind('<Return>', path_mode_dispatch, add="+")
        
        # Navigation keybinds
        safe_bind("close", lambda e: self.close())

    def _commit_focused_entry_on_return(self, event=None):
        widget = getattr(event, 'widget', None)
        if not isinstance(widget, tk.Entry):
            return None
        return self._unfocus_committed_entry(widget)

    def _unfocus_committed_entry(self, widget=None, focus_target=None):
        widget = widget or self.focus_get()
        try:
            if isinstance(widget, tk.Entry):
                widget.selection_clear()
                widget.icursor(tk.END)
        except tk.TclError:
            pass

        target = focus_target or self
        try:
            target.focus_set()
        except tk.TclError:
            pass
        return "break"
    
    def setup_ui(self):
        # === 2-TIER STUDIO HEADER ===
        self.toolbar = tk.Frame(self, bg="#0d1117", relief="flat")
        self.toolbar.pack(side="top", fill="x", pady=(4, 0))

        header_row = tk.Frame(self.toolbar, bg="#0d1117")
        header_row.pack(fill="x", padx=10, pady=(4, 5))

        # Left: Title + Unsaved Badge + Stats
        left_section = tk.Frame(header_row, bg="#0d1117")
        left_section.pack(side="left", padx=(0, 14))

        title_row = tk.Frame(left_section, bg="#0d1117")
        title_row.pack(anchor="w")

        title_label = tk.Label(title_row, text="Visual Macro Maker",
                              fg="#58a6ff", bg="#0d1117",
                              font=("Noto Sans", 14, "bold"))
        title_label.pack(side="left")

        self.unsaved_badge = tk.Label(
            title_row,
            text="Saved",
            fg="#8b949e",
            bg="#1f2937",
            font=EDITOR_FONT_CAPTION_BOLD,
            padx=6,
            pady=1,
        )
        self.unsaved_badge.pack(side="left", padx=(8, 0))

        self.stats_label = tk.Label(left_section, text="0 clicks · 0 keys · 0.00s",
                                    fg="#8b949e", bg="#0d1117",
                                    font=EDITOR_FONT_HELP)
        self.stats_label.pack(anchor="w")

        # Center-Left: Always-visible Mode Switcher (Preview | Timeline | Blocks)
        mode_wrap = tk.Frame(header_row, bg="#161b22", relief="ridge", bd=1, padx=2, pady=2)
        mode_wrap.pack(side="left", padx=(4, 12))
        self.view_toolbar_mode_buttons = {}
        self._create_view_toolbar_mode_button(mode_wrap, "preview", "Preview")
        self._create_view_toolbar_mode_button(mode_wrap, "timeline", "Timeline")
        self._create_view_toolbar_mode_button(mode_wrap, "blocks", "Blocks")

        # Center-Right: Quick History, Settings, Collapse
        utility_row = tk.Frame(header_row, bg="#0d1117")
        utility_row.pack(side="left", padx=(0, 8))

        self._create_modern_button(utility_row, "Undo", self.undo,
                                   "#21262d", "#30363d", width=6, tooltip="Undo last action (Ctrl+Z)").pack(side="left", padx=2)
        self._create_modern_button(utility_row, "Redo", self.redo,
                                   "#21262d", "#30363d", width=6, tooltip="Redo last undone action (Ctrl+Y)").pack(side="left", padx=2)
        self._create_modern_button(utility_row, "Clear", self.clear_all,
                                   "#21262d", "#da3633", width=6, tooltip="Clear all actions").pack(side="left", padx=2)

        settings_btn = tk.Menubutton(
            utility_row,
            text="Settings ▾",
            bg="#21262d",
            fg="#c9d1d9",
            activebackground="#30363d",
            activeforeground="white",
            font=EDITOR_FONT_HELP_BOLD,
            relief="groove",
            bd=1,
            cursor="hand2",
            padx=8,
            pady=TOOLBAR_BUTTON_PADY,
        )
        settings_menu = tk.Menu(settings_btn, tearoff=0, bg="#21262d", fg="#c9d1d9",
                                activebackground="#388bfd", activeforeground="white")
        settings_menu.add_command(label="Presets...", command=self.open_presets_dialog)
        settings_menu.add_command(label="Keybinds...", command=self.open_keybinds_dialog)
        settings_menu.add_separator()
        settings_menu.add_command(label="Space+Drag: Pan  ·  Wheel: Zoom  ·  Right-Click: Menu", state="disabled")
        settings_btn.configure(menu=settings_menu)
        settings_btn.pack(side="left", padx=(4, 2))
        self._add_tooltip(settings_btn, "Configure presets and keyboard shortcuts")

        self.toolbar_collapsed = False
        self.btn_toolbar_collapse = self._create_modern_button(
            utility_row,
            "▲",
            self._toggle_toolbar_collapsed,
            "#161b22",
            "#30363d",
            width=3,
            tooltip="Collapse or expand contextual action bar",
        )
        self.btn_toolbar_collapse.pack(side="left", padx=(4, 0))

        # Right: Save & Close
        right_section = tk.Frame(header_row, bg="#0d1117")
        right_section.pack(side="right")

        self._create_modern_button(right_section, "Save", self.save_changes,
                                   "#238636", "#2ea043", width=7, tooltip="Save changes and close").pack(side="left", padx=3)
        self._create_modern_button(right_section, "Close", self.close,
                                   "#21262d", "#da3633", width=7, tooltip="Discard changes and close").pack(side="left", padx=(3, 0))

        # Legacy category dicts kept empty for compatibility
        self.toolbar_category_frames = {}
        self.toolbar_mode_buttons = {}
        self.active_toolbar_category = "contextual"

        # === TIER 2: COMPACT CONTEXTUAL ACTION STRIP ===
        self.toolbar_content = tk.Frame(self, bg="#161b22", relief="ridge", bd=1)
        self.toolbar_content.configure(height=TOOLBAR_CONTENT_HEIGHT)
        self.toolbar_content.pack_propagate(False)
        self.toolbar_content.pack(side="top", fill="x", padx=5, pady=(0, 5))

        insert_tools = tk.Frame(self.toolbar_content, bg="#161b22")
        insert_tools.pack(side="left", padx=(8, 4), pady=4)

        self.btn_add_click = self._create_modern_button(insert_tools, "Click", self.add_click_mode,
                                   "#238636", "#2ea043", width=7,
                                   tooltip=self._format_insert_action_tooltip(
                                       "Add Click action",
                                       "add_click",
                                       "add_click_mouse",
                                   ))
        self.btn_add_click.pack(side="left", padx=2)

        self.btn_add_drag = self._create_modern_button(insert_tools, "Drag", self.add_drag_mode,
                                   "#8957e5", "#a371f7", width=7,
                                   tooltip=self._format_insert_action_tooltip(
                                       "Add Drag action",
                                       "add_drag",
                                       "add_drag_mouse",
                                   ))
        self.btn_add_drag.pack(side="left", padx=2)

        self.btn_add_path = self._create_modern_button(insert_tools, "Path", self.show_path_mode_menu,
                                   "#d29922", "#e3b341", width=7, tooltip="Add Path (Follow or Point-to-Point)")
        self.btn_add_path.pack(side="left", padx=2)

        self.btn_add_key = self._create_modern_button(insert_tools, "Key", self.add_key_mode,
                                   "#1f6feb", "#388bfd", width=7,
                                   tooltip=self._format_insert_action_tooltip("Add Key press", "add_key"))
        self.btn_add_key.pack(side="left", padx=2)

        self.btn_add_image = self._create_modern_button(insert_tools, "Image", self.add_image_click_mode,
                                   "#f97316", "#fb923c", width=7, tooltip="Capture an image and add an If Image block")
        self.btn_add_image.pack(side="left", padx=2)

        tk.Frame(self.toolbar_content, bg="#30363d", width=1).pack(side="left", fill="y", padx=6, pady=6)

        contextual_host = tk.Frame(self.toolbar_content, bg="#161b22")
        contextual_host.pack(side="left", fill="both", expand=True, padx=(2, 8), pady=4)

        self.view_preview_row = tk.Frame(contextual_host, bg="#161b22")
        self.view_timeline_row = tk.Frame(contextual_host, bg="#161b22")
        self.view_blocks_row = tk.Frame(contextual_host, bg="#161b22")

        preview_tools = self.view_preview_row
        timeline_view_tools = self.view_timeline_row
        self.grid_var = tk.BooleanVar(value=False)
        self.snap_var = tk.BooleanVar(value=False)
        self.path_var = tk.BooleanVar(value=True)
        self.moves_var = tk.BooleanVar(value=False)
        self.clicks_var = tk.BooleanVar(value=True)
        self.footage_cursor_var = tk.BooleanVar(value=True)
        self.timeline_moves_var = tk.BooleanVar(value=True)
        self.timeline_clicks_var = tk.BooleanVar(value=True)
        self.timeline_keys_var = tk.BooleanVar(value=True)
        self.timeline_images_var = tk.BooleanVar(value=True)
        self.timeline_flow_var = tk.BooleanVar(value=True)

        self.zoom_label = tk.Label(preview_tools, text="100%", fg="#58a6ff", bg="#21262d",
                                   font=EDITOR_FONT_HELP_BOLD, width=5, pady=4)
        self.zoom_label.pack(side="left", padx=(0, 2))
        tk.Button(preview_tools, text="-", command=lambda: self.zoom_change(-0.1),
                 bg="#30363d", fg="#c9d1d9", font=EDITOR_FONT_HELP_BOLD,
                 relief="flat", width=3, cursor="hand2", padx=0, pady=3).pack(side="left", padx=1)
        tk.Button(preview_tools, text="+", command=lambda: self.zoom_change(0.1),
                 bg="#30363d", fg="#c9d1d9", font=EDITOR_FONT_HELP_BOLD,
                 relief="flat", width=3, cursor="hand2", padx=0, pady=3).pack(side="left", padx=1)
        tk.Button(preview_tools, text="Reset", command=self.zoom_reset,
                 bg="#30363d", fg="#c9d1d9", font=EDITOR_FONT_HELP,
                 relief="flat", width=5, cursor="hand2",
                 padx=2, pady=3).pack(side="left", padx=(2, 6))
        self._create_modern_checkbox(preview_tools, "Grid", self.grid_var, self.toggle_grid).pack(side="left", padx=2)
        self._create_modern_checkbox(preview_tools, "Snap", self.snap_var, self.toggle_snap).pack(side="left", padx=2)
        self._create_modern_checkbox(preview_tools, "Paths", self.path_var, self.toggle_path).pack(side="left", padx=2)

        display_btn = tk.Menubutton(
            preview_tools,
            text="Display ▾",
            bg="#30363d",
            fg="#c9d1d9",
            activebackground="#475569",
            activeforeground="white",
            font=EDITOR_FONT_HELP_BOLD,
            relief="groove",
            bd=1,
            cursor="hand2",
            padx=7,
            pady=3,
        )
        display_menu = tk.Menu(display_btn, tearoff=0, bg="#21262d", fg="#c9d1d9",
                               activebackground="#388bfd", activeforeground="white")
        display_menu.add_checkbutton(label="Show Moves", variable=self.moves_var, command=self.toggle_moves)
        display_menu.add_checkbutton(label="Show Clicks", variable=self.clicks_var, command=self.toggle_clicks)
        display_menu.add_checkbutton(label="Footage Cursor", variable=self.footage_cursor_var, command=self.toggle_footage_cursor)
        screen_submenu = tk.Menu(
            display_menu,
            tearoff=0,
            bg="#21262d",
            fg="#c9d1d9",
            activebackground="#388bfd",
            activeforeground="white",
            postcommand=self._refresh_screen_filter_menu,
        )
        self.screen_filter_menu = screen_submenu
        self.screen_filter_vars = {}
        self._refresh_screen_filter_menu()
        display_menu.add_cascade(label="Screens", menu=screen_submenu)
        display_btn.configure(menu=display_menu)
        display_btn.pack(side="left", padx=4)
        self._add_tooltip(display_btn, "Toggle Moves, Clicks, Cursor, and visible monitors")

        self.btn_background_mode = self._create_modern_button(
            preview_tools,
            "BG: None",
            self.toggle_canvas_background_mode,
            "#30363d",
            "#475569",
            width=10,
            tooltip="Switch canvas background between recording footage and preview",
        )
        self.btn_background_mode.pack(side="left", padx=3)

        self.opacity_frame = tk.Frame(preview_tools, bg="#21262d", relief="ridge", bd=1)
        self.opacity_label = tk.Label(self.opacity_frame, text="Opacity: 70%",
                                     fg="#c9d1d9", bg="#21262d", font=EDITOR_FONT_HELP)
        self.opacity_label.pack(side="left", padx=4)
        self.opacity_slider = tk.Scale(self.opacity_frame, from_=10, to=100, orient="horizontal",
                                      command=self.update_opacity, bg="#30363d", fg="#c9d1d9",
                                      highlightthickness=0, length=80, width=10,
                                      troughcolor="#161b22", activebackground="#58a6ff",
                                      showvalue=False)
        self.opacity_slider.set(70)
        self.opacity_slider.pack(side="left", padx=4)
        self._sync_background_mode_ui()

        self._create_modern_button(preview_tools, "Preview", self.toggle_preview_mode,
                                   "#8957e5", "#a371f7", width=7,
                                   tooltip="Toggle preview overlay mode").pack(side="left", padx=3)

        tk.Button(timeline_view_tools, text="-", command=self.timeline_zoom_out,
                 bg="#30363d", fg="#c9d1d9", font=EDITOR_FONT_HELP_BOLD,
                 relief="flat", width=3, cursor="hand2", padx=0, pady=3).pack(side="left", padx=1)
        tk.Button(timeline_view_tools, text="+", command=self.timeline_zoom_in,
                 bg="#30363d", fg="#c9d1d9", font=EDITOR_FONT_HELP_BOLD,
                 relief="flat", width=3, cursor="hand2", padx=0, pady=3).pack(side="left", padx=1)
        tk.Button(timeline_view_tools, text="Reset", command=self.timeline_zoom_reset,
                 bg="#30363d", fg="#c9d1d9", font=EDITOR_FONT_HELP,
                 relief="flat", width=5, cursor="hand2",
                 padx=2, pady=3).pack(side="left", padx=(2, 6))
        self._create_modern_checkbox(timeline_view_tools, "Moves", self.timeline_moves_var, self.toggle_timeline_moves).pack(side="left", padx=3)
        self._create_modern_checkbox(timeline_view_tools, "Clicks", self.timeline_clicks_var, self.toggle_timeline_clicks).pack(side="left", padx=3)
        self._create_modern_checkbox(timeline_view_tools, "Keys", self.timeline_keys_var, self.toggle_timeline_keys).pack(side="left", padx=3)
        self._create_modern_checkbox(timeline_view_tools, "Images", self.timeline_images_var, self.toggle_timeline_images).pack(side="left", padx=3)
        self._create_modern_checkbox(timeline_view_tools, "Logic", self.timeline_flow_var, self.toggle_timeline_flow).pack(side="left", padx=3)

        tk.Label(
            self.view_blocks_row,
            text="Drag blocks to reorder  ·  Click a block to inspect  ·  Del to delete",
            fg="#8b949e",
            bg="#161b22",
            font=EDITOR_FONT_HELP,
        ).pack(side="left", padx=6)

        self._set_view_toolbar_mode(self.view_toolbar_mode)

        # Update button labels with current keybinds
        self.update_button_keybind_labels()

        # Main container
        self.main_container = tk.Frame(self, bg="#0a0a0a")
        self.main_container.pack(fill="both", expand=True)

        self.canvas_host = tk.Frame(self.main_container, bg="#0a0a0a")
        self.canvas_host.pack(side="left", fill="both", expand=True)

        self.panel = tk.Frame(self.main_container, bg="#161b22", width=360, relief="ridge", bd=1)
        self.panel.pack(side="right", fill="y", padx=(6, 0))
        self.panel.pack_propagate(False)

        self._init_blocks_state()
        self._build_blocks_workspace(self.main_container)

        # Canvas
        self.canvas = tk.Canvas(self.canvas_host, bg="#0a0a0a", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(side="left", fill="both", expand=True)
        
        # === CANVAS EVENT BINDINGS (CRITICAL FOR FUNCTIONALITY) ===
        self.canvas.bind("<Button-1>", self.on_canvas_click)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.canvas.bind("<Motion>", self.on_canvas_motion)
        self.canvas.bind("<Button-3>", self.show_context_menu)
        self.canvas.bind("<MouseWheel>", self.on_mousewheel)
        self.canvas.bind("<Button-2>", self.start_pan)
        self.canvas.bind("<B2-Motion>", self.do_pan)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        
        # Panel Header
        panel_header = tk.Frame(self.panel, bg="#111827", height=54)
        panel_header.pack(fill="x", padx=6, pady=6)
        panel_header.pack_propagate(False)

        tk.Label(panel_header, text="Properties", fg="white", bg="#111827",
                font=EDITOR_FONT_SECTION).pack(anchor="w", padx=10, pady=(8, 0))
        self.props_header_hint = tk.Label(panel_header, text="Select an action to inspect and edit", fg="#9ca3af", bg="#111827",
                font=EDITOR_FONT_CAPTION)
        self.props_header_hint.pack(anchor="w", padx=10)
        
        # Properties Frame (scrollable)
        props_container = tk.Frame(self.panel, bg="#1a1a1a")
        props_container.pack(fill="both", expand=True)
        
        self.props_canvas = tk.Canvas(props_container, bg="#1a1a1a", highlightthickness=0)
        props_scrollbar = tk.Scrollbar(props_container, orient="vertical", command=self.props_canvas.yview)
        
        self.props_frame = self._new_props_frame()
        self.props_canvas_window = self.props_canvas.create_window((0, 0), window=self.props_frame, anchor="nw")
        
        self.props_canvas.bind("<Configure>", self._sync_props_panel_width)
        self.props_canvas.configure(yscrollcommand=props_scrollbar.set)
        
        # Enable mousewheel scrolling for properties
        self.props_canvas.bind("<MouseWheel>", self._on_props_mousewheel)
        self.props_canvas.bind("<Button-4>", self._on_props_mousewheel)
        self.props_canvas.bind("<Button-5>", self._on_props_mousewheel)
        
        self.props_canvas.pack(side="left", fill="both", expand=True, padx=5)
        props_scrollbar.pack(side="right", fill="y")
        
        self.info_label = tk.Label(self.props_frame, text="Select an action to edit",
                                   fg="gray", bg="#1a1a1a", font=EDITOR_FONT_CONTROL, justify="center")
        self.info_label.pack(pady=15)
        
        # Bottom Timeline (expanded with selection zone)
        has_footage = bool(getattr(self, '_footage_timestamps', None))
        self.timeline_frame = tk.Frame(self, bg="#1a1a1a", height=210 if has_footage else 180)
        self.timeline_frame.pack(side="bottom", fill="x")
        self.timeline_frame.pack_propagate(False)
        
        # Timeline header with info and controls (compact)
        timeline_header = tk.Frame(self.timeline_frame, bg="#0d1117", height=25)
        timeline_header.pack(side="top", fill="x", padx=3, pady=1)
        
        # Left side: Duration info (compact)
        self.timeline_info_label = tk.Label(timeline_header, text="Timeline | 0.0s | 0 actions",
                                           fg="#8b949e", bg="#0d1117", font=EDITOR_FONT_HELP)
        self.timeline_info_label.pack(side="left", padx=5)

        tk.Button(timeline_header, text="<", command=lambda: self.timeline_scroll_viewport_fraction(-0.5),
                 bg="#21262d", fg="#c9d1d9", font=EDITOR_FONT_HELP_BOLD,
                 relief="flat", width=3, cursor="hand2", padx=0, pady=1).pack(side="left", padx=(4, 1))

        self.timeline_nav_canvas = tk.Canvas(timeline_header, bg="#0d1117", height=18, width=170, highlightthickness=0, cursor="hand2")
        self.timeline_nav_canvas.pack(side="left", fill="x", expand=True, padx=2)
        self.timeline_nav_canvas.bind("<Button-1>", self.timeline_nav_click)
        self.timeline_nav_canvas.bind("<B1-Motion>", self.timeline_nav_drag)
        self.timeline_nav_canvas.bind("<ButtonRelease-1>", self.timeline_nav_release)
        self.timeline_nav_canvas.bind("<Configure>", self.timeline_canvas_configure)

        tk.Button(timeline_header, text=">", command=lambda: self.timeline_scroll_viewport_fraction(0.5),
                 bg="#21262d", fg="#c9d1d9", font=EDITOR_FONT_HELP_BOLD,
                 relief="flat", width=3, cursor="hand2", padx=0, pady=1).pack(side="left", padx=(1, 4))
        tk.Button(timeline_header, text="Clear Focus", command=self.timeline_clear_focus_region,
                 bg="#1e3a8a", fg="white", font=EDITOR_FONT_CAPTION_BOLD,
                 relief="flat", width=11, cursor="hand2", padx=0, pady=2).pack(side="left", padx=4)
        
        # Right side: Zoom controls (compact)
        tk.Label(timeline_header, text="Zoom:", fg="#8b949e", bg="#0d1117",
                font=EDITOR_FONT_HELP).pack(side="right", padx=2)
        
        zoom_out_btn = tk.Button(timeline_header, text="-", command=self.timeline_zoom_out,
                                bg="#21262d", fg="white", font=EDITOR_FONT_CONTROL_BOLD,
                                relief="flat", width=3, cursor="hand2", padx=0, pady=1)
        zoom_out_btn.pack(side="right", padx=1)
        
        zoom_in_btn = tk.Button(timeline_header, text="+", command=self.timeline_zoom_in,
                               bg="#21262d", fg="white", font=EDITOR_FONT_CONTROL_BOLD,
                               relief="flat", width=3, cursor="hand2", padx=0, pady=1)
        zoom_in_btn.pack(side="right", padx=1)
        
        reset_zoom_btn = tk.Button(timeline_header, text="1x", command=self.timeline_zoom_reset,
                                   bg="#21262d", fg="#58a6ff", font=EDITOR_FONT_HELP_BOLD,
                                   relief="flat", width=3, cursor="hand2", padx=0, pady=1)
        reset_zoom_btn.pack(side="right", padx=1)
        
        # Timeline canvas (expanded with selection zone at bottom)
        self.timeline_canvas = tk.Canvas(self.timeline_frame, bg="#0a0a0a", height=145, highlightthickness=0)
        self.timeline_canvas.pack(fill="both", expand=True, padx=5, pady=(0, 0))
        
        # === TIMELINE EVENT BINDINGS ===
        self.timeline_canvas.bind("<Button-1>", self.timeline_click)
        self.timeline_canvas.bind("<Double-Button-1>", self.timeline_double_click)
        self.timeline_canvas.bind("<Control-Button-1>", self.timeline_ctrl_click)
        self.timeline_canvas.bind("<B1-Motion>", self.timeline_drag)
        self.timeline_canvas.bind("<ButtonRelease-1>", self.timeline_release)
        self.timeline_canvas.bind("<Button-3>", self.timeline_context_menu)
        self.timeline_canvas.bind("<Motion>", self.timeline_hover)
        self.timeline_canvas.bind("<Leave>", self.timeline_leave)
        self.timeline_canvas.bind("<MouseWheel>", self.timeline_mousewheel)
        self.timeline_canvas.bind("<Configure>", self.timeline_canvas_configure)

        self.footage_scrub_canvas = None
        if has_footage:
            self.footage_scrub_canvas = tk.Canvas(
                self.timeline_frame,
                bg="#0f172a",
                height=28,
                highlightthickness=0,
                cursor="hand2",
            )
            self.footage_scrub_canvas.pack(fill="x", padx=5, pady=(0, 4))
            self.footage_scrub_canvas.bind("<Button-1>", self.footage_scrub_click)
            self.footage_scrub_canvas.bind("<B1-Motion>", self.footage_scrub_drag)
            self.footage_scrub_canvas.bind("<ButtonRelease-1>", self.footage_scrub_release)
            self.footage_scrub_canvas.bind("<MouseWheel>", self.timeline_mousewheel)
            self.footage_scrub_canvas.bind("<Configure>", self.timeline_canvas_configure)
        
        # Tooltip for timeline
        self.timeline_tooltip = None

    def _create_toolbar_tab_button(self, parent, category_key, label):
        btn = tk.Button(
            parent,
            text=label,
            command=lambda c=category_key: self._set_toolbar_category(c),
            bg="#1f2937",
            fg="#dbe4ee",
            font=EDITOR_FONT_CONTROL_BOLD,
            relief="groove",
            bd=1,
            width=TOOLBAR_TAB_WIDTH,
            padx=0,
            pady=6,
            cursor="hand2",
            activebackground="#30363d",
            activeforeground="white",
            highlightthickness=1,
            highlightbackground="#0f172a",
            highlightcolor="#60a5fa",
        )
        btn.pack(side="left", padx=3)
        self.toolbar_mode_buttons[category_key] = btn
        return btn

    def _build_toolbar_group(self, parent, title, padx=TOOLBAR_GROUP_PADX, pady=TOOLBAR_GROUP_PADY):
        group = tk.Frame(parent, bg="#161b22", relief="flat")
        group.pack(side="left", padx=padx, pady=pady, anchor="w")

        label = tk.Label(group, text=title, fg="#8b949e", bg="#161b22", font=EDITOR_FONT_HELP_BOLD)
        label.pack(anchor="w", padx=4)

        tools = tk.Frame(group, bg="#21262d", relief="ridge", bd=1)
        tools.pack(fill="x", padx=2, pady=(3, 0))
        return group, tools

    def _create_view_toolbar_mode_button(self, parent, mode, label):
        btn = tk.Button(
            parent,
            text=label,
            command=lambda m=mode: self._set_view_toolbar_mode(m),
            bg="#30363d",
            fg="#c9d1d9",
            font=EDITOR_FONT_HELP_BOLD,
            relief="flat",
            bd=1,
            width=TOOLBAR_BUTTON_WIDTH,
            padx=0,
            pady=TOOLBAR_BUTTON_PADY,
            cursor="hand2",
            activebackground="#475569",
            activeforeground="white",
        )
        btn.pack(side="left", padx=2)
        self.view_toolbar_mode_buttons[mode] = btn
        return btn

    def _set_view_toolbar_mode(self, mode):
        if mode not in ("preview", "timeline", "blocks"):
            mode = "preview"

        self.view_toolbar_mode = mode
        preview_row = getattr(self, "view_preview_row", None)
        timeline_row = getattr(self, "view_timeline_row", None)
        blocks_row = getattr(self, "view_blocks_row", None)

        if preview_row is not None and timeline_row is not None:
            if blocks_row is not None:
                blocks_row.pack_forget()
            if mode == "preview":
                timeline_row.pack_forget()
                preview_row.pack(side="left", fill="both", expand=True)
            elif mode == "blocks" and blocks_row is not None:
                preview_row.pack_forget()
                timeline_row.pack_forget()
                blocks_row.pack(side="left", fill="both", expand=True)
            else:
                preview_row.pack_forget()
                timeline_row.pack(side="left", fill="both", expand=True)

        blocks_ws = getattr(self, "blocks_workspace_frame", None)
        canvas_host = getattr(self, "canvas_host", None)
        panel = getattr(self, "panel", None)
        timeline_frame = getattr(self, "timeline_frame", None)
        if blocks_ws is not None and canvas_host is not None and panel is not None:
            if mode == "blocks":
                canvas_host.pack_forget()
                panel.pack_forget()
                if timeline_frame is not None:
                    timeline_frame.pack_forget()
                blocks_ws.pack(fill="both", expand=True)
                if not getattr(self, "blocks", None) or getattr(self, "_blocks_dirty", False):
                    self._sync_blocks_from_actions()
                else:
                    self._render_blocks_canvas()
                    self._render_block_inspector()
            else:
                blocks_ws.pack_forget()
                canvas_host.pack(side="left", fill="both", expand=True)
                panel.pack(side="right", fill="y", padx=(6, 0))
                if timeline_frame is not None:
                    timeline_frame.pack(side="bottom", fill="x")
                if hasattr(self, "request_canvas_redraw"):
                    self.request_canvas_redraw(
                        redraw_timeline=True,
                        refresh_list=False,
                        update_dirty=False,
                        delay_ms=1,
                    )
                elif hasattr(self, "draw_path"):
                    self.draw_path()
                elif hasattr(self, "draw_timeline"):
                    self.draw_timeline()

        for key, btn in getattr(self, "view_toolbar_mode_buttons", {}).items():
            if key == mode:
                btn.config(bg="#58a6ff", fg="#0d1117", activebackground="#79c0ff", activeforeground="#0d1117")
            else:
                btn.config(bg="#161b22", fg="#c9d1d9", activebackground="#30363d", activeforeground="white")

    def _toggle_toolbar_collapsed(self, collapsed=None):
        """Collapse or expand the Tier 2 contextual action strip."""
        next_state = (not getattr(self, "toolbar_collapsed", False)) if collapsed is None else bool(collapsed)
        self.toolbar_collapsed = next_state
        toolbar_content = getattr(self, "toolbar_content", None)
        if toolbar_content is not None:
            if next_state:
                toolbar_content.pack_forget()
            else:
                self._show_toolbar_content()
        btn = getattr(self, "btn_toolbar_collapse", None)
        if btn is not None:
            try:
                btn.config(text="▼" if next_state else "▲")
            except tk.TclError:
                pass
        return next_state

    def _show_toolbar_content(self):
        toolbar_content = getattr(self, "toolbar_content", None)
        if toolbar_content is None:
            return

        pack_options = {"side": "top", "fill": "x", "padx": 5, "pady": (0, 5)}
        main_container = getattr(self, "main_container", None)

        try:
            if main_container is not None and main_container.winfo_exists():
                pack_options["before"] = main_container
            toolbar_content.pack(**pack_options)
        except tk.TclError:
            pack_options.pop("before", None)
            toolbar_content.pack(**pack_options)

    def _set_toolbar_category(self, category_key):
        if self.active_toolbar_category == category_key:
            return

        if category_key == "hide":
            for frame in self.toolbar_category_frames.values():
                frame.pack_forget()
            if hasattr(self, "toolbar_content"):
                self.toolbar_content.pack_forget()
        else:
            self._show_toolbar_content()

        for key, frame in self.toolbar_category_frames.items():
            if category_key != "hide" and key == category_key:
                frame.pack(fill="both", expand=True, padx=6, pady=0)
            else:
                frame.pack_forget()

        for key, btn in self.toolbar_mode_buttons.items():
            if key == category_key:
                btn.config(bg="#58a6ff", fg="#0d1117", activebackground="#79c0ff", activeforeground="#0d1117")
            else:
                btn.config(bg="#21262d", fg="#c9d1d9", activebackground="#30363d", activeforeground="white")

        self.active_toolbar_category = category_key

    def _sync_props_panel_width(self, event=None):
        if not hasattr(self, 'props_canvas_window'):
            return

        try:
            current_width = self.props_canvas.winfo_width()
            if current_width > 40:
                self.props_canvas.itemconfigure(self.props_canvas_window, width=current_width - 12)
        except tk.TclError:
            pass

    def _on_props_mousewheel(self, event):
        if not hasattr(self, 'props_canvas'):
            return "break"

        try:
            event_num = getattr(event, "num", None)
            if event_num == 4:
                units = -1
            elif event_num == 5:
                units = 1
            else:
                delta = getattr(event, "delta", 0)
                units = int(-1 * (delta / 120)) if delta else 0
                if units == 0 and delta:
                    units = -1 if delta > 0 else 1

            if units:
                self.props_canvas.yview_scroll(units, "units")
        except tk.TclError:
            pass
        return "break"

    def _bind_props_mousewheel_tree(self, widget=None):
        widget = widget or getattr(self, 'props_frame', None)
        if widget is None:
            return

        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            try:
                widget.bind(sequence, self._on_props_mousewheel, add="+")
            except tk.TclError:
                pass

        try:
            children = widget.winfo_children()
        except tk.TclError:
            return

        for child in children:
            self._bind_props_mousewheel_tree(child)

    def _new_props_frame(self):
        frame = tk.Frame(self.props_canvas, bg="#1a1a1a")

        def update_scrollregion(_event=None, owner=frame):
            if getattr(self, 'props_frame', None) is not owner:
                return
            try:
                self.props_canvas.configure(scrollregion=self.props_canvas.bbox("all"))
            except tk.TclError:
                pass

        frame.bind("<Configure>", update_scrollregion)
        return frame

    def _replace_props_frame(self, frame, reset_scroll=True, previous_frame=None):
        if not hasattr(self, 'props_canvas'):
            return

        old_frame = previous_frame if previous_frame is not None else getattr(self, 'props_frame', None)
        previous_yview = None
        if not reset_scroll:
            try:
                previous_yview = self.props_canvas.yview()[0]
            except tk.TclError:
                previous_yview = None

        self.props_frame = frame

        try:
            if hasattr(self, 'props_canvas_window'):
                self.props_canvas.itemconfigure(self.props_canvas_window, window=frame)
            else:
                self.props_canvas_window = self.props_canvas.create_window((0, 0), window=frame, anchor="nw")
            self._sync_props_panel_width()
            self.props_canvas.configure(scrollregion=self.props_canvas.bbox("all"))
            self._bind_props_mousewheel_tree(frame)
            if reset_scroll:
                self.props_canvas.yview_moveto(0)
            elif previous_yview is not None:
                self.props_canvas.yview_moveto(previous_yview)

                def restore_yview():
                    try:
                        self.props_canvas.yview_moveto(previous_yview)
                    except tk.TclError:
                        pass

                self.after_idle(restore_yview)
        except tk.TclError:
            pass

        if old_frame is not None and old_frame is not frame:
            def destroy_old():
                try:
                    if old_frame.winfo_exists():
                        old_frame.destroy()
                except tk.TclError:
                    pass

            self.after_idle(destroy_old)

    def _begin_properties_render(self):
        if not hasattr(self, 'props_canvas') or not hasattr(self, 'props_frame'):
            return None, lambda reset_scroll=True: None, lambda: None

        previous_frame = self.props_frame
        next_frame = self._new_props_frame()
        self.props_frame = next_frame
        finished = False
        render_token = object()
        self._props_render_token = render_token

        def commit(reset_scroll=True):
            nonlocal finished
            if finished:
                return
            self._replace_props_frame(next_frame, reset_scroll=reset_scroll, previous_frame=previous_frame)
            if getattr(self, '_props_render_token', None) is render_token:
                self._props_render_token = None
            finished = True

        def abort():
            nonlocal finished
            if finished:
                return
            self.props_frame = previous_frame
            try:
                if next_frame.winfo_exists():
                    next_frame.destroy()
            except tk.TclError:
                pass
            if getattr(self, '_props_render_token', None) is render_token:
                self._props_render_token = None
            finished = True

        def abort_if_unfinished():
            if not finished and getattr(self, '_props_render_token', None) is render_token:
                abort()

        try:
            self.after_idle(abort_if_unfinished)
        except tk.TclError:
            pass

        return next_frame, commit, abort

    def _render_properties_content(self, builder, header_hint=None, reset_scroll=True):
        frame, commit, abort = self._begin_properties_render()
        if frame is None:
            return None

        try:
            result = builder(frame)
        except Exception:
            abort()
            raise

        commit(reset_scroll=reset_scroll)
        if header_hint is not None and hasattr(self, 'props_header_hint'):
            self.props_header_hint.configure(text=header_hint)
        return result

    def _active_tool_name(self):
        return getattr(self, '_active_tool_mode_name', None)

    def set_canvas_primary_click_handler(self, handler, mode=None, cursor=None):
        self._canvas_primary_click_handler = handler
        self._active_tool_mode_name = mode
        if cursor and hasattr(self, 'canvas'):
            self.canvas.config(cursor=cursor)

    def restore_default_canvas_primary_click_handler(self):
        self._canvas_primary_click_handler = None
        self._active_tool_mode_name = None
        if hasattr(self, 'canvas'):
            self.canvas.config(cursor="crosshair")

    def cancel_active_tool_mode(self):
        active = self._active_tool_name()
        if active in {"quick_drag", "quick_drag_start", "quick_drag_end"} and hasattr(self, 'cancel_quick_drag'):
            self.cancel_quick_drag()
            return
        if active in {"path_follow", "path_point"} and hasattr(self, 'cancel_path_mode'):
            self.cancel_path_mode()
            return

        self.drag_start_pos = None
        self.keyboard_drag_start = None
        self.quick_drag_state = "idle"
        self.quick_drag_start_pos = None
        self.path_mode_active = False
        self.path_mode_type = None
        self.path_recording = False
        self.path_points = []

        if hasattr(self, 'canvas'):
            self.canvas.delete("keyboard_drag_marker")
            self.canvas.delete("temp_drag_marker")
            self.canvas.delete("quick_drag_preview")
            self.canvas.delete("path_preview")

        self.restore_default_canvas_primary_click_handler()

    def toggle_grid(self):
        self.show_grid = self.grid_var.get()
        self.draw_path()
    
    def toggle_snap(self):
        self.snap_to_grid = self.snap_var.get()
    
    def toggle_path(self):
        self.show_path = self.path_var.get()
        self.draw_path()
    
    def toggle_moves(self):
        self.show_moves = self.moves_var.get()
        self.draw_path()

    def toggle_clicks(self):
        self.show_clicks = self.clicks_var.get()
        self.show_holds = self.show_clicks
        self.draw_path()

    def toggle_footage_cursor(self):
        self.show_footage_cursor = self.footage_cursor_var.get()
        self.draw_path()

    def _toggle_screen_filter(self, rect_key):
        selected = {
            key
            for key, variable in getattr(self, 'screen_filter_vars', {}).items()
            if variable.get()
        }
        if not selected and rect_key in getattr(self, 'screen_filter_vars', {}):
            self.screen_filter_vars[rect_key].set(True)
            selected = {rect_key}

        self.enabled_screen_rects = selected or None
        self._update_screen_filter_button_label()
        self._invalidate_canvas_render_cache()
        self.draw_path()

    def toggle_holds(self):
        self.show_holds = self.clicks_var.get()
        self.draw_path()

    def toggle_timeline_moves(self):
        self.timeline_show_moves = self.timeline_moves_var.get()
        self.draw_timeline()

    def toggle_timeline_clicks(self):
        self.timeline_show_clicks = self.timeline_clicks_var.get()
        self.draw_timeline()

    def toggle_timeline_keys(self):
        self.timeline_show_keys = self.timeline_keys_var.get()
        self.draw_timeline()

    def toggle_timeline_images(self):
        self.timeline_show_images = self.timeline_images_var.get()
        self.draw_timeline()

    def toggle_timeline_flow(self):
        self.timeline_show_flow = self.timeline_flow_var.get()
        self.draw_timeline()
    
    def toggle_fullscreen(self):
        """Toggle fullscreen mode with F11"""
        self.is_fullscreen = not self.is_fullscreen
        self.attributes("-fullscreen", self.is_fullscreen)
        if not self.is_fullscreen:
            # Restore windowed size
            self.geometry("1200x800")
    
    def toggle_topmost(self):
        """Toggle always on top with F10"""
        self.is_topmost = not self.is_topmost
        self.attributes("-topmost", self.is_topmost)
    
    def _create_modern_button(self, parent, text, command, bg_color, hover_color, width=None, tooltip=None):
        """Create a polished toolbar button with hover feedback."""
        if width is None:
            width = TOOLBAR_BUTTON_WIDTH

        btn = tk.Button(parent, text=text, command=command,
                       bg=bg_color, fg="white",
                       font=EDITOR_FONT_CONTROL_BOLD,
                       relief="groove", bd=1,
                       width=width,
                       activebackground=hover_color,
                       activeforeground="white",
                       highlightthickness=1,
                       highlightbackground="#111827",
                       highlightcolor=hover_color,
                       cursor="hand2",
                       padx=TOOLBAR_BUTTON_PADX, pady=TOOLBAR_BUTTON_PADY)
        
        # Hover effects
        def on_enter(e):
            btn.config(bg=hover_color, relief="raised", bd=1)
        def on_leave(e):
            btn.config(bg=bg_color, relief="groove", bd=1)
        
        btn.bind("<Enter>", on_enter)
        btn.bind("<Leave>", on_leave)
        
        # Tooltip
        if tooltip:
            self._add_tooltip(btn, tooltip)
        
        return btn
    
    def _create_modern_checkbox(self, parent, text, variable, command):
        """Create modern styled checkbox (responsive)"""
        cb = tk.Checkbutton(parent, text=text, variable=variable, command=command,
                           fg="#c9d1d9", bg="#21262d",
                           selectcolor="#0d1117",
                           font=EDITOR_FONT_CONTROL,
                           activebackground="#21262d",
                           activeforeground="#58a6ff",
                           cursor="hand2",
                           relief="flat",
                           bd=1,
                           padx=5,
                           pady=TOOLBAR_BUTTON_PADY)
        return cb

    def _format_screen_filter_label(self, index, rect):
        left, top, right, bottom = rect
        return f"Screen {index + 1} ({right - left}x{bottom - top} @ {left},{top})"

    def _create_screen_filter_dropdown(self, parent):
        button = tk.Menubutton(
            parent,
            text="Screens",
            bg="#30363d",
            fg="#c9d1d9",
            activebackground="#475569",
            activeforeground="white",
            font=EDITOR_FONT_CONTROL,
            relief="groove",
            bd=1,
            cursor="hand2",
            padx=TOOLBAR_BUTTON_PADX,
            pady=TOOLBAR_BUTTON_PADY,
        )
        menu = tk.Menu(
            button,
            tearoff=0,
            bg="#21262d",
            fg="#c9d1d9",
            activebackground="#388bfd",
            activeforeground="white",
            postcommand=self._refresh_screen_filter_menu,
        )
        button.configure(menu=menu)
        self.btn_screen_filter = button
        self.screen_filter_menu = menu
        self.screen_filter_vars = {}
        self._refresh_screen_filter_menu()
        self._add_tooltip(button, "Choose which monitors are visible in the preview")
        return button

    def _refresh_screen_filter_menu(self):
        menu = getattr(self, 'screen_filter_menu', None)
        if menu is None:
            return

        try:
            menu.delete(0, "end")
        except tk.TclError:
            return

        rects = [
            rect
            for rect in (self._valid_screen_rect(rect) for rect in self._get_screen_boundary_rects('none'))
            if rect
        ]
        keys = [self._screen_rect_key(rect) for rect in rects]
        previous = getattr(self, 'enabled_screen_rects', None)
        if previous:
            enabled = {key for key in previous if key in keys}
            if not enabled:
                enabled = set(keys)
        else:
            enabled = set(keys)

        self.enabled_screen_rects = enabled if enabled != set(keys) else None
        self.screen_filter_vars = {}

        for index, rect in enumerate(rects):
            key = self._screen_rect_key(rect)
            variable = tk.BooleanVar(value=key in enabled)
            self.screen_filter_vars[key] = variable
            menu.add_checkbutton(
                label=self._format_screen_filter_label(index, rect),
                variable=variable,
                command=lambda rect_key=key: self._toggle_screen_filter(rect_key),
            )

        if not rects:
            menu.add_command(label="No screens found", state="disabled")

        self._update_screen_filter_button_label(rect_count=len(rects), enabled_count=len(enabled))

    def _update_screen_filter_button_label(self, rect_count=None, enabled_count=None):
        button = getattr(self, 'btn_screen_filter', None)
        if button is None:
            return

        if rect_count is None:
            rect_count = len(getattr(self, 'screen_filter_vars', {}) or {})
        if enabled_count is None:
            enabled_count = sum(1 for variable in getattr(self, 'screen_filter_vars', {}).values() if variable.get())

        if rect_count <= 0:
            text = "Screens"
        else:
            text = f"Screens: {enabled_count}/{rect_count}"
        button.config(text=text)

    def _format_action_button_label(self, label, action_name):
        shortcut = self._get_action_shortcut_hint(action_name, fallback="")
        if not shortcut:
            return label
        return f"{label} ({shortcut})"

    def _format_insert_action_tooltip(self, label, action_name, mouse_action_name=None):
        lines = [label]
        shortcut = self._get_action_shortcut_hint(action_name, fallback="")
        if shortcut:
            lines.append(f"Shortcut: {shortcut}")

        if mouse_action_name:
            mouse_shortcut = self._get_action_shortcut_hint(mouse_action_name, fallback="")
            if mouse_shortcut:
                lines.append(f"Mouse: {mouse_shortcut}")

        return "\n".join(lines)

    def _get_action_shortcut_hint(self, action_name, fallback=""):
        manager = getattr(self, 'keybinds_manager', None)
        if manager is None:
            return fallback

        get_keybind = getattr(manager, 'get', None)
        raw_keybind = get_keybind(action_name) if callable(get_keybind) else None
        if not raw_keybind:
            return fallback

        format_keybind = getattr(manager, 'format_keybind', None)
        try:
            formatted = format_keybind(raw_keybind) if callable(format_keybind) else str(raw_keybind)
        except Exception:
            formatted = str(raw_keybind)
        return formatted or fallback

    def _get_quick_drag_cancel_hint(self):
        return self._get_action_shortcut_hint('quick_drag_cancel', fallback='the cancel shortcut')

    def _format_menu_label(self, label, action_name):
        shortcut = self._get_action_shortcut_hint(action_name, fallback="")
        if shortcut:
            return f"{label}\t{shortcut}"
        return label

    def _set_widget_tooltip_text(self, widget, text):
        if not widget:
            return
        widget._tooltip_text = text
        controller = getattr(widget, '_tooltip_controller', None)
        if controller is not None:
            controller.set_text(text)

    def toggle_grid_command(self):
        self.grid_var.set(not self.grid_var.get())
        self.toggle_grid()

    def toggle_snap_command(self):
        self.snap_var.set(not self.snap_var.get())
        self.toggle_snap()

    def toggle_path_command(self):
        self.path_var.set(not self.path_var.get())
        self.toggle_path()
    
    def _add_tooltip(self, widget, text):
        self._set_widget_tooltip_text(widget, text)
        widget._tooltip_controller = Tooltip(widget, text, font=EDITOR_FONT_HELP)
    
    def copy_selected(self):
        """Copy selected actions"""
        if self.selected_indices:
            self.clipboard = [self.actions[i].clone() for i in sorted(self.selected_indices)]

    def _copy_selected_shortcut(self, event=None):
        """Copy macro actions from controls whose class binding eats Ctrl+C."""
        try:
            if event is None or event.widget.winfo_toplevel() is not self:
                return None
        except (AttributeError, tk.TclError):
            return None
        if not self.selected_indices:
            return None
        self.copy_selected()
        return "break"

    def _cleanup_copy_class_bindings(self, event=None):
        if event is not None and getattr(event, "widget", None) is not self:
            return
        for class_tag, sequence, func_id in getattr(self, "_vmm_copy_class_bindings", []):
            try:
                self.unbind_class(class_tag, sequence)
            except Exception:
                pass
            try:
                self.deletecommand(func_id)
            except Exception:
                pass
        self._vmm_copy_class_bindings = []
    
    def paste(self, prefer_timeline_context=False):
        """Paste clipboard actions"""
        if not self.clipboard:
            return
        
        self.save_history()

        source_start = min(
            self._clamp_timestamp_value(getattr(action, 'timestamp', 0.0))
            for action in self.clipboard
        )
        base_time = self._preferred_insert_timestamp(0.5, prefer_timeline_context=prefer_timeline_context)
        new_actions = []

        for action in self.clipboard:
            new_action = action.clone()
            source_time = self._clamp_timestamp_value(getattr(action, 'timestamp', 0.0))
            new_action.timestamp = base_time + (source_time - source_start)
            new_actions.append(new_action)

        self._insert_actions_at_timestamp(new_actions)
        self.draw_path()
        self.refresh_properties_panel()
    
    def select_all(self):
        """Select all actions"""
        self.selected_indices = list(range(len(self.actions)))
        self.draw_path()
        self.refresh_properties_panel()
    
    def save_history(self):
        if len(self.history) >= 20:
            self.history.pop(0)
        self.history.append(self._make_history_entry())
        # Clear redo history when new change is made
        self.redo_history.clear()
        if hasattr(self, '_mark_actions_changed'):
            self._mark_actions_changed()

    def _normalize_selection_indices(self, selected_indices, action_count=None):
        if action_count is None:
            action_count = len(getattr(self, 'actions', []))

        normalized = []
        for idx in selected_indices or []:
            try:
                idx = int(idx)
            except (TypeError, ValueError):
                continue
            if 0 <= idx < action_count and idx not in normalized:
                normalized.append(idx)
        return normalized

    def _make_history_entry(self, actions=None, selected_indices=None):
        actions = self.actions if actions is None else actions
        selected_indices = self.selected_indices if selected_indices is None else selected_indices
        return {
            'actions': VisualMacroMaker._clone_action_list(actions),
            'selected_indices': self._normalize_selection_indices(selected_indices, len(actions)),
        }

    def _unpack_history_entry(self, entry, fallback_selection=None):
        if isinstance(entry, dict) and 'actions' in entry:
            actions = VisualMacroMaker._clone_action_list(entry.get('actions', []))
            selected_indices = entry.get('selected_indices', [])
        else:
            actions = VisualMacroMaker._clone_action_list(entry)
            selected_indices = fallback_selection

        return actions, self._normalize_selection_indices(selected_indices, len(actions))
    
    def undo(self):
        if self.history:
            # Save current state to redo history before undoing
            self.redo_history.append(self._make_history_entry())
            if len(self.redo_history) > 20:
                self.redo_history.pop(0)
            
            # Restore previous state
            fallback_selection = list(getattr(self, 'selected_indices', []))
            self.actions, self.selected_indices = self._unpack_history_entry(
                self.history.pop(),
                fallback_selection=fallback_selection,
            )
            if hasattr(self, '_mark_actions_changed'):
                self._mark_actions_changed()
            if not self.history:
                self._has_unsaved_changes(exact=True)
            if getattr(self, "view_toolbar_mode", "preview") == "blocks" and hasattr(self, "_sync_blocks_from_actions"):
                self._sync_blocks_from_actions()
            else:
                self.draw_path()
                self.refresh_properties_panel()
    
    def redo(self):
        if self.redo_history:
            # Save current state to history before redoing
            self.history.append(self._make_history_entry())
            if len(self.history) > 20:
                self.history.pop(0)
            
            # Restore next state
            fallback_selection = list(getattr(self, 'selected_indices', []))
            self.actions, self.selected_indices = self._unpack_history_entry(
                self.redo_history.pop(),
                fallback_selection=fallback_selection,
            )
            if hasattr(self, '_mark_actions_changed'):
                self._mark_actions_changed()
            if getattr(self, "view_toolbar_mode", "preview") == "blocks" and hasattr(self, "_sync_blocks_from_actions"):
                self._sync_blocks_from_actions()
            else:
                self.draw_path()
                self.refresh_properties_panel()
    
    def clear_all(self):
        if messagebox.askyesno("Clear All", "Delete all actions?"):
            self.save_history()
            self.actions.clear()
            self.selected_indices = []
            self.draw_path()
            self.refresh_properties_panel()
    
    def delete_selected(self):
        if getattr(self, "view_toolbar_mode", "preview") == "blocks":
            if hasattr(self, "_handle_blocks_delete_key"):
                self._handle_blocks_delete_key()
            return
        if not self.selected_indices:
            return
        
        self.save_history()

        selected = set(self._normalize_selection_indices(self.selected_indices))
        delete_indices = set(selected)
        pairs = self.find_action_pairs() if hasattr(self, 'find_action_pairs') else {}

        for idx in selected:
            if idx >= len(self.actions):
                continue
            action = self.actions[idx]
            if action.type in {'click', 'press'}:
                linked_idx = pairs.get(idx)
                if linked_idx is not None:
                    delete_indices.add(linked_idx)

        for idx in sorted(delete_indices, reverse=True):
            if 0 <= idx < len(self.actions):
                del self.actions[idx]
        
        self.selected_indices = []
        self.draw_path()
        self.refresh_properties_panel()
    
    def move_selected(self, dx, dy):
        """Move selected elements by dx, dy pixels"""
        if not self.selected_indices:
            return
        
        # Save history for undo
        self.save_history()
        
        # Move each selected action
        for idx in self.selected_indices:
            if idx >= len(self.actions):
                continue
            
            action = self.actions[idx]
            
            # Update coordinates for actions that have position
            if action.type in ['click', 'release', 'move', 'scroll']:
                # Update main coordinates
                if 'x' in action.data:
                    action.data['x'] += dx
                if 'y' in action.data:
                    action.data['y'] += dy
                
                # Update client coordinates if they exist
                if 'client_x' in action.data:
                    action.data['client_x'] += dx
                if 'client_y' in action.data:
                    action.data['client_y'] += dy
                
                # For clicks, also move their corresponding release
                if action.type == 'click':
                    button = action.data.get('button', 'left')
                    # Find matching release
                    for i in range(idx + 1, len(self.actions)):
                        if (self.actions[i].type == 'release' and
                            self.actions[i].data.get('button') == button):
                            self.actions[i].data['x'] += dx
                            self.actions[i].data['y'] += dy
                            if 'client_x' in self.actions[i].data:
                                self.actions[i].data['client_x'] += dx
                            if 'client_y' in self.actions[i].data:
                                self.actions[i].data['client_y'] += dy
                            break
        
        # Redraw canvas
        self.draw_path()
        
        # Update properties panel if showing single selection
        if len(self.selected_indices) == 1:
            self.show_properties(self.selected_indices[0], reset_scroll=False)
    
    def _offset_duplicated_action(self, action, *, time_offset=0.1, position_offset=20):
        new_action = action.clone()
        new_action.timestamp = self._clamp_timestamp_value(getattr(action, 'timestamp', 0.0)) + time_offset

        if 'x' in new_action.data and 'y' in new_action.data:
            new_action.data['x'] += position_offset
            new_action.data['y'] += position_offset
            if 'client_x' in new_action.data:
                new_action.data['client_x'] += position_offset
            if 'client_y' in new_action.data:
                new_action.data['client_y'] += position_offset

        return new_action

    def _duplicate_indices_once(self, indices):
        indices = self._normalize_selection_indices(indices)
        if not indices:
            return []

        self.save_history()
        selected = set(indices)
        pairs = self.find_action_pairs() if hasattr(self, 'find_action_pairs') else {}
        duplicates = []

        for idx in indices:
            action = self.actions[idx]
            new_action = self._offset_duplicated_action(action)
            duplicates.append(new_action)

            linked_idx = pairs.get(idx)
            if linked_idx is not None and linked_idx not in selected and linked_idx < len(self.actions):
                linked = self.actions[linked_idx]
                linked_copy = self._offset_duplicated_action(linked)
                linked_copy.timestamp = new_action.timestamp + max(
                    0.01,
                    self._clamp_timestamp_value(getattr(linked, 'timestamp', 0.0))
                    - self._clamp_timestamp_value(getattr(action, 'timestamp', 0.0)),
                )
                duplicates.append(linked_copy)

        if hasattr(self, '_insert_actions_at_timestamp'):
            inserted = self._insert_actions_at_timestamp(duplicates)
        else:
            inserted_ids = {id(action) for action in duplicates}
            self.actions.extend(duplicates)
            self.actions.sort(key=lambda action: max(0.0, float(action.timestamp)))
            inserted = [idx for idx, action in enumerate(self.actions) if id(action) in inserted_ids]
            self.selected_indices = inserted

        self.draw_path()
        if inserted:
            self.show_properties(inserted[0])
        return inserted

    def duplicate_action(self, idx):
        if 0 <= idx < len(self.actions):
            self._duplicate_indices_once([idx])
    
    def save_changes(self):
        self._save_presets()  # Save presets on save
        self._sanitize_action_timestamps()
        self._original_actions_snapshot = self._serialize_actions_snapshot()
        self._mark_actions_saved()
        if self.on_save:
            self.on_save(self.actions, self.get_editor_view_state())
        self._force_close()
    
    def close(self):
        """Close with unsaved changes confirmation"""
        # Check for unsaved changes
        has_changes = self._has_unsaved_changes(exact=True)
        
        if has_changes and not getattr(self, '_saved', False):
            result = messagebox.askyesnocancel(
                "Unsaved Changes",
                "You have unsaved changes.\n\n"
                "• Yes = Save and close\n"
                "• No = Discard and close\n"
                "• Cancel = Keep editing",
                parent=self
            )
            
            if result is True:  # Yes - save
                self.save_changes()
                return
            elif result is False:  # No - discard
                self._force_close()
                return
            else:  # Cancel
                return
        
        self._force_close()
    
    def _force_close(self):
        """Close without confirmation"""
        if hasattr(self, "_cleanup_unused_session_templates"):
            self._cleanup_unused_session_templates(include_current_doc=bool(getattr(self, "_saved", False)))
        self._save_presets()  # Auto-save presets on close
        self._dismiss_context_menu()

        pending_redraw = getattr(self, '_timeline_layout_redraw_id', None)
        if pending_redraw is not None:
            try:
                self.after_cancel(pending_redraw)
            except tk.TclError:
                pass
            self._timeline_layout_redraw_id = None

        canvas_redraw = getattr(self, '_canvas_configure_redraw_id', None)
        if canvas_redraw is not None:
            try:
                self.after_cancel(canvas_redraw)
            except tk.TclError:
                pass
            self._canvas_configure_redraw_id = None

        pending_canvas_redraw = getattr(self, '_canvas_redraw_id', None)
        if pending_canvas_redraw is not None:
            try:
                self.after_cancel(pending_canvas_redraw)
            except tk.TclError:
                pass
            self._canvas_redraw_id = None
            self._canvas_redraw_request = None

        pending_timeline_redraw = getattr(self, '_timeline_redraw_id', None)
        if pending_timeline_redraw is not None:
            try:
                self.after_cancel(pending_timeline_redraw)
            except tk.TclError:
                pass
            self._timeline_redraw_id = None
        
        # Clean up any open tooltips before destroying
        if hasattr(self, 'timeline_tooltip') and self.timeline_tooltip:
            try:
                self.timeline_tooltip.destroy()
            except tk.TclError:
                pass
            self.timeline_tooltip = None
        
        # Explicitly cancel tooltip timers throughout nested toolbar/property
        # frames before Tk destroys their owned child windows.
        pending_widgets = list(self.winfo_children())
        while pending_widgets:
            widget = pending_widgets.pop()
            try:
                pending_widgets.extend(widget.winfo_children())
            except tk.TclError:
                pass
            tooltip = getattr(widget, '_tooltip_controller', None)
            if tooltip is not None and hasattr(tooltip, '_dismiss'):
                tooltip._dismiss()
            if hasattr(widget, '_tooltip') and widget._tooltip:
                try:
                    widget._tooltip.destroy()
                except tk.TclError:
                    pass
            if hasattr(widget, 'tooltip') and widget.tooltip:
                try:
                    widget.tooltip.destroy()
                except (tk.TclError, AttributeError):
                    pass

        footage_store = getattr(self, 'footage_store', None)
        if footage_store is not None:
            footage_store_path = getattr(footage_store, 'path', None)
            delete_on_close = bool(getattr(footage_store, '_delete_on_close', False))
            try:
                footage_store.close()
            except Exception:
                pass
            if delete_on_close:
                delete_footage_store(footage_store_path)
            self.footage_store = None
        
        self.destroy()
    
    # ===== PRESETS SYSTEM =====
    
    DEFAULT_PRESETS = {
        "click_delay": 0.5,       # Delay from last action (seconds)
        "click_hold": 0.1,        # Click hold duration (seconds)
        "click_button": "left",   # Default mouse button
        "drag_delay": 0.5,        # Delay from last action for drags
        "drag_duration": 0.5,     # Drag duration (seconds)
        "drag_button": "left",    # Default drag button
        "drag_steps": 10,         # Interpolation steps for drag path (manual mode)
        "drag_steps_mode": "auto",  # "auto" or "manual"
        "key_delay": 0.5,         # Delay from last action for keys
        "key_hold": 0.1,          # Key hold duration (seconds)
        "move_delay": 0.1,        # Delay from last action for move points
        "scroll_delay": 0.5,      # Delay from last action for scrolls
        "scroll_amount": -120,    # Default vertical scroll wheel delta
        "path_delay": 0.5,        # Delay before inserted path starts
        "path_interval": 0.1,     # Time between path points (seconds)
        "quick_drag_duration": 0.5,  # Quick drag duration (seconds)
        "image_confidence": 0.88,  # Default vision/image confidence
        "image_timeout": 5.0,      # Default timeout for click/key/anchor vision actions
        "image_wait_timeout": 30.0,  # Default wait timeout
        "image_search_mode": "fullscreen",  # fullscreen or custom
        "preview_zoom_strength": 1.10,  # Preview zoom multiplier per step
        "timeline_zoom_strength": 0.20,  # Fraction of current timeline zoom per wheel/button step
    }
    
    PRESETS_FILE = "presets.json"
    
    def _load_presets(self) -> dict:
        """Load presets from file, falling back to defaults"""
        try:
            if os.path.exists(self.PRESETS_FILE):
                with open(self.PRESETS_FILE, 'r', encoding='utf-8') as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    # Merge with defaults (new presets get default values)
                    merged = self.DEFAULT_PRESETS.copy()
                    merged.update(loaded)
                    return merged
        except Exception as e:
            logger.warning(f"Failed to load presets: {e}")
        return self.DEFAULT_PRESETS.copy()
    
    def _save_presets(self):
        """Save current presets to file"""
        try:
            presets = {
                "click_delay": self.preset_click_delay.get(),
                "click_hold": self.preset_click_hold.get(),
                "click_button": self.preset_click_button.get(),
                "drag_delay": self.preset_drag_delay.get(),
                "drag_duration": self.preset_drag_duration.get(),
                "drag_button": self.preset_drag_button.get(),
                "drag_steps": self.preset_drag_steps.get(),
                "drag_steps_mode": self.preset_drag_steps_mode.get(),
                "key_delay": self.preset_key_delay.get(),
                "key_hold": self.preset_key_hold.get(),
                "move_delay": self.preset_move_delay.get(),
                "scroll_delay": self.preset_scroll_delay.get(),
                "scroll_amount": self.preset_scroll_amount.get(),
                "path_delay": self.preset_path_delay.get(),
                "path_interval": self.preset_path_interval.get(),
                "quick_drag_duration": self.preset_quick_drag_duration.get(),
                "image_confidence": self.preset_image_confidence.get(),
                "image_timeout": self.preset_image_timeout.get(),
                "image_wait_timeout": self.preset_image_wait_timeout.get(),
                "image_search_mode": self.preset_image_search_mode.get(),
                "preview_zoom_strength": self.preset_preview_zoom_strength.get(),
                "timeline_zoom_strength": self.preset_timeline_zoom_strength.get(),
            }
            with open(self.PRESETS_FILE, 'w', encoding='utf-8') as f:
                json.dump(presets, f, indent=2)
        except Exception as e:
            logger.warning(f"Failed to save presets: {e}")
    
    def _get_drag_steps(self, duration: float) -> int:
        """
        Calculate the number of interpolation steps for a drag action.
        
        In 'auto' mode: calculates steps from duration (duration * 20, min 5).
        In 'manual' mode: uses the user-defined preset_drag_steps value.
        
        Args:
            duration: Drag duration in seconds (used for auto mode)
            
        Returns:
            Number of interpolation steps (minimum 2)
        """
        mode = self.preset_drag_steps_mode.get()
        if mode == "manual":
            return max(2, self.preset_drag_steps.get())
        else:
            # Auto: scale steps by duration
            return max(5, int(duration * 20))
    
    def open_presets_dialog(self):
        """Open the presets configuration dialog."""
        dialog = tk.Toplevel(self)
        dialog.title("Presets")
        dialog.geometry("760x700")
        dialog.minsize(680, 560)
        dialog.configure(bg="#0d1117")
        dialog.transient(self)
        dialog.grab_set()

        BG = "#0d1117"
        BG_PANEL = "#161b22"
        BG_ROW = "#21262d"
        BG_ALT = "#1c2128"
        BG_INPUT = "#0d1117"
        CLR_TEXT = "#c9d1d9"
        CLR_MUTED = "#8b949e"
        CLR_DIM = "#6e7681"
        CLR_ACCENT = "#58a6ff"
        CLR_GREEN = "#238636"
        CLR_DANGER = "#da3633"

        numeric_controls = []
        option_refreshers = []

        def _preset_values():
            return {
                "click_delay": self.preset_click_delay.get(),
                "click_hold": self.preset_click_hold.get(),
                "click_button": self.preset_click_button.get(),
                "drag_delay": self.preset_drag_delay.get(),
                "drag_duration": self.preset_drag_duration.get(),
                "drag_button": self.preset_drag_button.get(),
                "drag_steps": self.preset_drag_steps.get(),
                "drag_steps_mode": self.preset_drag_steps_mode.get(),
                "key_delay": self.preset_key_delay.get(),
                "key_hold": self.preset_key_hold.get(),
                "move_delay": self.preset_move_delay.get(),
                "scroll_delay": self.preset_scroll_delay.get(),
                "scroll_amount": self.preset_scroll_amount.get(),
                "path_delay": self.preset_path_delay.get(),
                "path_interval": self.preset_path_interval.get(),
                "quick_drag_duration": self.preset_quick_drag_duration.get(),
                "image_confidence": self.preset_image_confidence.get(),
                "image_timeout": self.preset_image_timeout.get(),
                "image_wait_timeout": self.preset_image_wait_timeout.get(),
                "image_search_mode": self.preset_image_search_mode.get(),
                "preview_zoom_strength": self.preset_preview_zoom_strength.get(),
                "timeline_zoom_strength": self.preset_timeline_zoom_strength.get(),
            }

        def _apply_preset_values(values):
            self.preset_click_delay.set(values["click_delay"])
            self.preset_click_hold.set(values["click_hold"])
            self.preset_click_button.set(values["click_button"])
            self.preset_drag_delay.set(values["drag_delay"])
            self.preset_drag_duration.set(values["drag_duration"])
            self.preset_drag_button.set(values["drag_button"])
            self.preset_drag_steps.set(values["drag_steps"])
            self.preset_drag_steps_mode.set(values["drag_steps_mode"])
            self.preset_key_delay.set(values["key_delay"])
            self.preset_key_hold.set(values["key_hold"])
            self.preset_move_delay.set(values["move_delay"])
            self.preset_scroll_delay.set(values["scroll_delay"])
            self.preset_scroll_amount.set(values["scroll_amount"])
            self.preset_path_delay.set(values["path_delay"])
            self.preset_path_interval.set(values["path_interval"])
            self.preset_quick_drag_duration.set(values["quick_drag_duration"])
            self.preset_image_confidence.set(values["image_confidence"])
            self.preset_image_timeout.set(values["image_timeout"])
            self.preset_image_wait_timeout.set(values["image_wait_timeout"])
            self.preset_image_search_mode.set(values["image_search_mode"])
            self.preset_preview_zoom_strength.set(values["preview_zoom_strength"])
            self.preset_timeline_zoom_strength.set(values["timeline_zoom_strength"])

        initial_values = _preset_values()

        def _refresh_numeric_controls():
            for variable, entry, _min_val, _max_val, is_int in numeric_controls:
                try:
                    value = variable.get()
                    text = str(int(value)) if is_int else f"{float(value):.2f}"
                    entry.delete(0, tk.END)
                    entry.insert(0, text)
                except tk.TclError:
                    pass

        def _commit_numeric_controls():
            for variable, entry, min_val, max_val, is_int in numeric_controls:
                try:
                    val = _clamp_numeric(entry.get(), min_val, max_val, is_int)
                    if val is not None:
                        variable.set(val)
                except tk.TclError:
                    pass

        def _refresh_options():
            for refresh in option_refreshers:
                refresh()

        def _refresh_all_controls():
            _refresh_numeric_controls()
            _refresh_options()

        header = tk.Frame(dialog, bg=BG_PANEL, height=72)
        header.pack(fill="x", padx=10, pady=(10, 6))
        header.pack_propagate(False)

        tk.Label(
            header,
            text="Macro Maker Presets",
            fg=CLR_ACCENT,
            bg=BG_PANEL,
            font=("Noto Sans", 15, "bold"),
        ).pack(anchor="w", padx=14, pady=(10, 0))
        tk.Label(
            header,
            text="Defaults used when new actions are created from toolbar, canvas tools, context menu, quick drag, paths, and image actions.",
            fg=CLR_MUTED,
            bg=BG_PANEL,
            font=("Noto Sans", 9),
        ).pack(anchor="w", padx=14, pady=(3, 0))

        body = tk.Frame(dialog, bg=BG)
        body.pack(fill="both", expand=True, padx=10, pady=(0, 6))

        nav = tk.Frame(body, bg=BG_PANEL, width=140)
        nav.pack(side="left", fill="y", padx=(0, 8))
        nav.pack_propagate(False)

        content_host = tk.Frame(body, bg=BG)
        content_host.pack(side="left", fill="both", expand=True)

        content_canvas = tk.Canvas(content_host, bg=BG, highlightthickness=0)
        scrollbar = tk.Scrollbar(content_host, orient="vertical", command=content_canvas.yview)
        content_frame = tk.Frame(content_canvas, bg=BG)
        content_window = content_canvas.create_window((0, 0), window=content_frame, anchor="nw")

        def _update_scrollregion(event=None):
            content_canvas.configure(scrollregion=content_canvas.bbox("all"))

        def _fit_content_width(event):
            content_canvas.itemconfigure(content_window, width=event.width)

        content_frame.bind("<Configure>", _update_scrollregion)
        content_canvas.bind("<Configure>", _fit_content_width)
        content_canvas.configure(yscrollcommand=scrollbar.set)

        content_canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        def _on_mousewheel(event):
            direction = -1 if event.delta > 0 else 1
            content_canvas.yview_scroll(direction * 3, "units")

        content_canvas.bind("<MouseWheel>", _on_mousewheel)
        content_frame.bind("<MouseWheel>", _on_mousewheel)

        sections = {}

        def make_nav_button(title, target):
            def jump():
                content_canvas.update_idletasks()
                full = content_canvas.bbox("all")
                if not full:
                    return
                denom = max(1, full[3] - full[1])
                target_y = target.winfo_y()
                content_canvas.yview_moveto(max(0.0, min(1.0, target_y / denom)))

            btn = tk.Button(
                nav,
                text=title,
                command=jump,
                bg=BG_PANEL,
                fg=CLR_TEXT,
                activebackground="#30363d",
                activeforeground="white",
                relief="flat",
                anchor="w",
                cursor="hand2",
                font=("Noto Sans", 9, "bold"),
                padx=10,
                pady=8,
            )
            btn.pack(fill="x", padx=8, pady=(8 if not nav.winfo_children() else 0, 2))

        def section(key, title, subtitle):
            frame = tk.Frame(content_frame, bg=BG_PANEL, bd=0, highlightthickness=1, highlightbackground="#30363d")
            frame.pack(fill="x", pady=(0, 10))
            sections[key] = frame

            tk.Label(
                frame,
                text=title,
                fg=CLR_ACCENT,
                bg=BG_PANEL,
                font=("Noto Sans", 12, "bold"),
                anchor="w",
            ).pack(fill="x", padx=12, pady=(10, 0))
            tk.Label(
                frame,
                text=subtitle,
                fg=CLR_MUTED,
                bg=BG_PANEL,
                font=("Noto Sans", 8),
                anchor="w",
            ).pack(fill="x", padx=12, pady=(2, 8))
            make_nav_button(title, frame)
            return frame

        def _clamp_numeric(value, min_val, max_val, is_int):
            try:
                value = int(float(value)) if is_int else float(value)
            except (TypeError, ValueError):
                return None
            return max(min_val, min(max_val, value))

        def reset_single_preset(variable, preset_key):
            if not preset_key:
                return
            if preset_key not in self.DEFAULT_PRESETS:
                return
            variable.set(self.DEFAULT_PRESETS[preset_key])
            _refresh_all_controls()

        def numeric_row(parent, label, variable, unit="", min_val=0.0, max_val=10.0, step=0.1, is_int=False, default_key=None):
            bg = BG_ROW if len(numeric_controls) % 2 == 0 else BG_ALT
            row = tk.Frame(parent, bg=bg)
            row.pack(fill="x", padx=8, pady=1)

            label_frame = tk.Frame(row, bg=bg)
            label_frame.pack(side="left", fill="x", expand=True, padx=10, pady=7)
            tk.Label(
                label_frame,
                text=label,
                fg=CLR_TEXT,
                bg=bg,
                font=("Noto Sans", 10, "bold"),
                anchor="w",
            ).pack(anchor="w")
            if unit:
                tk.Label(
                    label_frame,
                    text=unit,
                    fg=CLR_DIM,
                    bg=bg,
                    font=("Noto Sans", 8),
                    anchor="w",
                ).pack(anchor="w")

            control_frame = tk.Frame(row, bg=bg)
            control_frame.pack(side="right", padx=10, pady=6)

            entry = tk.Entry(
                control_frame,
                width=8,
                font=("Monospace", 10),
                bg=BG_INPUT,
                fg="#b5cea8",
                relief="flat",
                insertbackground="#b5cea8",
                justify="center",
            )
            entry.pack(side="left", padx=(0, 4), ipady=3)
            numeric_controls.append((variable, entry, min_val, max_val, is_int))

            def on_change(event=None):
                val = _clamp_numeric(entry.get(), min_val, max_val, is_int)
                if val is None:
                    _refresh_numeric_controls()
                    return
                variable.set(val)
                _refresh_numeric_controls()

            def bump(direction):
                current = _clamp_numeric(variable.get(), min_val, max_val, is_int)
                if current is None:
                    current = min_val
                value = current + (step * direction)
                value = _clamp_numeric(value, min_val, max_val, is_int)
                variable.set(value)
                _refresh_numeric_controls()

            tk.Button(
                control_frame,
                text="-",
                command=lambda: bump(-1),
                width=3,
                bg="#30363d",
                fg=CLR_TEXT,
                activebackground="#475569",
                activeforeground="white",
                relief="flat",
                cursor="hand2",
            ).pack(side="left", padx=1)
            tk.Button(
                control_frame,
                text="+",
                command=lambda: bump(1),
                width=3,
                bg="#30363d",
                fg=CLR_TEXT,
                activebackground="#475569",
                activeforeground="white",
                relief="flat",
                cursor="hand2",
            ).pack(side="left", padx=1)
            tk.Button(
                control_frame,
                text="Default",
                command=lambda: reset_single_preset(variable, default_key),
                width=8,
                bg="#30363d",
                fg=CLR_TEXT,
                activebackground="#475569",
                activeforeground="white",
                font=("Noto Sans", 9, "bold"),
                relief="flat",
                cursor="hand2",
            ).pack(side="left", padx=(5, 0))

            entry.bind("<Return>", on_change)
            entry.bind("<FocusOut>", on_change)

        def option_row(parent, label, variable, options, default_key=None):
            bg = BG_ROW if len(option_refreshers) % 2 == 0 else BG_ALT
            row = tk.Frame(parent, bg=bg)
            row.pack(fill="x", padx=8, pady=1)

            tk.Label(
                row,
                text=label,
                fg=CLR_TEXT,
                bg=bg,
                font=("Noto Sans", 10, "bold"),
                anchor="w",
            ).pack(side="left", fill="x", expand=True, padx=10, pady=9)

            btn_frame = tk.Frame(row, bg=bg)
            btn_frame.pack(side="right", padx=10, pady=7)
            buttons = []

            def refresh():
                current = variable.get()
                for value, _text, color, button in buttons:
                    active = current == value
                    button.configure(
                        bg=color if active else BG_INPUT,
                        fg="white" if active else CLR_DIM,
                    )

            for value, text, color in options:
                button = tk.Button(
                    btn_frame,
                    text=text,
                    width=max(6, min(12, len(text) + 2)),
                    bg=BG_INPUT,
                    fg=CLR_DIM,
                    activebackground=color,
                    activeforeground="white",
                    font=("Noto Sans", 9, "bold"),
                    relief="flat",
                    cursor="hand2",
                    command=lambda v=value: (variable.set(v), _refresh_options()),
                )
                button.pack(side="left", padx=2)
                buttons.append((value, text, color, button))

            tk.Button(
                btn_frame,
                text="Default",
                command=lambda: reset_single_preset(variable, default_key),
                width=8,
                bg="#30363d",
                fg=CLR_TEXT,
                activebackground="#475569",
                activeforeground="white",
                font=("Noto Sans", 9, "bold"),
                relief="flat",
                cursor="hand2",
            ).pack(side="left", padx=(5, 0))

            option_refreshers.append(refresh)

        timing = section("timing", "Timing", "Default spacing for actions inserted from different creation tools.")
        numeric_row(timing, "Click delay", self.preset_click_delay, "seconds after timeline context", 0.0, 30.0, 0.05, default_key="click_delay")
        numeric_row(timing, "Drag delay", self.preset_drag_delay, "seconds before drag press", 0.0, 30.0, 0.05, default_key="drag_delay")
        numeric_row(timing, "Key delay", self.preset_key_delay, "seconds before key press", 0.0, 30.0, 0.05, default_key="key_delay")
        numeric_row(timing, "Move delay", self.preset_move_delay, "context-menu move action", 0.0, 30.0, 0.05, default_key="move_delay")
        numeric_row(timing, "Scroll delay", self.preset_scroll_delay, "context-menu scroll action", 0.0, 30.0, 0.05, default_key="scroll_delay")
        numeric_row(timing, "Path start delay", self.preset_path_delay, "before point path starts", 0.0, 30.0, 0.05, default_key="path_delay")

        mouse = section("mouse", "Mouse", "Defaults for click, drag, quick drag, and scroll actions.")
        numeric_row(mouse, "Click hold", self.preset_click_hold, "seconds between press and release", 0.01, 10.0, 0.05, default_key="click_hold")
        option_row(mouse, "Click button", self.preset_click_button, [
            ("left", "Left", "#ef4444"),
            ("right", "Right", "#3b82f6"),
            ("middle", "Middle", "#a855f7"),
        ], default_key="click_button")
        numeric_row(mouse, "Drag duration", self.preset_drag_duration, "seconds from press to release", 0.05, 30.0, 0.05, default_key="drag_duration")
        numeric_row(mouse, "Quick drag duration", self.preset_quick_drag_duration, "seconds from start to end", 0.05, 30.0, 0.05, default_key="quick_drag_duration")
        option_row(mouse, "Drag button", self.preset_drag_button, [
            ("left", "Left", "#ef4444"),
            ("right", "Right", "#3b82f6"),
            ("middle", "Middle", "#a855f7"),
        ], default_key="drag_button")
        numeric_row(mouse, "Scroll amount", self.preset_scroll_amount, "wheel delta; negative scrolls down", -2400, 2400, 120, is_int=True, default_key="scroll_amount")

        drag = section("drag", "Drag Path", "Interpolation settings shared by drag and quick drag.")
        option_row(drag, "Interpolation", self.preset_drag_steps_mode, [
            ("auto", "Auto", "#22c55e"),
            ("manual", "Manual", "#f97316"),
        ], default_key="drag_steps_mode")
        numeric_row(drag, "Manual steps", self.preset_drag_steps, "used when interpolation is Manual", 2, 200, 1, is_int=True, default_key="drag_steps")
        numeric_row(drag, "Path interval", self.preset_path_interval, "seconds between point-path moves", 0.01, 5.0, 0.01, default_key="path_interval")

        keyboard = section("keyboard", "Keyboard", "Defaults for key press actions and image-key actions.")
        numeric_row(keyboard, "Key hold", self.preset_key_hold, "seconds between key down and key up", 0.01, 10.0, 0.05, default_key="key_hold")

        vision = section("vision", "Vision / Image", "Defaults used by the image action wizard.")
        numeric_row(vision, "Confidence", self.preset_image_confidence, "0.00 to 1.00 match threshold", 0.01, 1.0, 0.01, default_key="image_confidence")
        numeric_row(vision, "Action timeout", self.preset_image_timeout, "seconds for click, key, and anchor", 0.0, 300.0, 0.5, default_key="image_timeout")
        numeric_row(vision, "Wait timeout", self.preset_image_wait_timeout, "seconds for wait actions", 0.0, 600.0, 1.0, default_key="image_wait_timeout")
        option_row(vision, "Search area", self.preset_image_search_mode, [
            ("fullscreen", "Full", "#58a6ff"),
            ("custom", "Region", "#f97316"),
        ], default_key="image_search_mode")

        zoom = section("zoom", "Zoom", "Sensitivity for preview and timeline zoom controls.")
        numeric_row(zoom, "Preview zoom strength", self.preset_preview_zoom_strength, "multiplier per step; 1.10 = 10%", 1.01, 2.0, 0.01, default_key="preview_zoom_strength")
        numeric_row(zoom, "Timeline zoom strength", self.preset_timeline_zoom_strength, "fraction of current zoom per step; 0.20 = 20%", 0.05, 2.0, 0.05, default_key="timeline_zoom_strength")

        footer = tk.Frame(dialog, bg=BG)
        footer.pack(fill="x", padx=10, pady=(0, 10))

        def reset_defaults():
            if messagebox.askyesno("Reset Presets", "Reset all presets to defaults?", parent=dialog):
                _apply_preset_values(self.DEFAULT_PRESETS.copy())
                _refresh_all_controls()

        def save_and_close():
            _commit_numeric_controls()
            _refresh_numeric_controls()
            self._save_presets()
            self.quick_drag_button = self.preset_drag_button.get()
            self.quick_drag_duration = self.preset_quick_drag_duration.get()
            dialog.destroy()

        def cancel():
            _apply_preset_values(initial_values)
            dialog.destroy()

        def commit_dialog_entry(event=None):
            widget = getattr(event, 'widget', None)
            if not isinstance(widget, tk.Entry):
                return None
            return self._unfocus_committed_entry(widget, focus_target=dialog)

        tk.Button(
            footer,
            text="Reset Defaults",
            command=reset_defaults,
            bg="#30363d",
            fg=CLR_TEXT,
            activebackground="#475569",
            activeforeground="white",
            font=("Noto Sans", 10),
            relief="flat",
            cursor="hand2",
            padx=12,
            pady=7,
        ).pack(side="left")

        tk.Button(
            footer,
            text="Cancel",
            command=cancel,
            bg=CLR_DANGER,
            fg="white",
            activebackground="#f85149",
            activeforeground="white",
            font=("Noto Sans", 10),
            relief="flat",
            cursor="hand2",
            padx=14,
            pady=7,
        ).pack(side="right", padx=(6, 0))
        tk.Button(
            footer,
            text="Save",
            command=save_and_close,
            bg=CLR_GREEN,
            fg="white",
            activebackground="#2ea043",
            activeforeground="white",
            font=("Noto Sans", 10, "bold"),
            relief="flat",
            cursor="hand2",
            padx=18,
            pady=7,
        ).pack(side="right")

        dialog.protocol("WM_DELETE_WINDOW", cancel)
        dialog.bind("<Return>", commit_dialog_entry, add="+")
        _refresh_all_controls()
    
    # ===== KEYBINDS SYSTEM METHODS =====
    
    def open_keybinds_dialog(self):
        """Open the keybinds customization dialog"""
        dialog = KeybindsDialog(self, self.keybinds_manager)
        self.wait_window(dialog)
        # Refresh keybindings after dialog closes
        self.setup_keybindings()
        # Update button labels to show new keybinds
        self.update_button_keybind_labels()
    
    def update_button_keybind_labels(self):
        """Refresh Insert toolbar tooltips from current keybinds while keeping labels stable."""
        if hasattr(self, 'btn_add_click') and self.btn_add_click:
            self.btn_add_click.config(text="Click")
            self._set_widget_tooltip_text(
                self.btn_add_click,
                self._format_insert_action_tooltip("Add Click action", "add_click", "add_click_mouse"),
            )

        if hasattr(self, 'btn_add_drag') and self.btn_add_drag:
            self.btn_add_drag.config(text="Drag")
            self._set_widget_tooltip_text(
                self.btn_add_drag,
                self._format_insert_action_tooltip("Add Drag action", "add_drag", "add_drag_mouse"),
            )

        if hasattr(self, 'btn_add_path') and self.btn_add_path:
            self._set_widget_tooltip_text(
                self.btn_add_path,
                "Add Path (Follow or Point-to-Point)",
            )

        if hasattr(self, 'btn_add_key') and self.btn_add_key:
            self.btn_add_key.config(text="Key")
            self._set_widget_tooltip_text(
                self.btn_add_key,
                self._format_insert_action_tooltip("Add Key press", "add_key"),
            )

        if hasattr(self, 'btn_add_image') and self.btn_add_image:
            self.btn_add_image.config(text="Image")
            self._set_widget_tooltip_text(
                self.btn_add_image,
                "Capture an image and add an If Image block",
            )
    
    def _duplicate_selected(self):
        """Duplicate all selected actions"""
        if self.selected_indices:
            self._duplicate_indices_once(sorted(self.selected_indices))

