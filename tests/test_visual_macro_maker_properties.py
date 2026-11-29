import types
import unittest
from unittest import mock

from core.action import Action
from editors.visual_macro_maker import VisualMacroMaker
import editors.vmm_properties as vmm_properties
from editors.vmm_canvas import CanvasMixin
from editors.vmm_actions import ActionCreationMixin
from editors.vmm_path_mode import PathModeMixin
from editors.vmm_timeline import TimelineMixin


class _DummyLabel:
    def __init__(self):
        self.text = None
        self.fg = None

    def configure(self, **kwargs):
        self.text = kwargs.get('text', self.text)
        self.fg = kwargs.get('fg', self.fg)


class _DummyVar:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class _DummyButton:
    def __init__(self):
        self.text = None
        self.state = None
        self._tooltip_text = None
        self.config_values = {}

    def config(self, **kwargs):
        self.config_values.update(kwargs)
        self.text = kwargs.get('text', self.text)
        self.state = kwargs.get('state', self.state)


class _DummyFrame:
    def __init__(self):
        self.packed = False
        self.pack_calls = []
        self.exists = True
        self.binds = []
        self.children = []

    def pack(self, **kwargs):
        self.packed = True
        self.pack_calls.append(kwargs)

    def pack_forget(self):
        self.packed = False

    def winfo_ismapped(self):
        return self.packed

    def winfo_exists(self):
        return self.exists

    def bind(self, sequence, callback, add=None):
        self.binds.append((sequence, callback, add))

    def winfo_children(self):
        return self.children


class _DummyCanvas:
    def __init__(self, width=900, height=600):
        self.rectangles = []
        self.lines = []
        self.ovals = []
        self.texts = []
        self.images = []
        self.width = width
        self.height = height

    def winfo_width(self):
        return self.width

    def winfo_height(self):
        return self.height

    def create_rectangle(self, *args, **kwargs):
        self.rectangles.append((args, kwargs))
        return len(self.rectangles)

    def create_line(self, *args, **kwargs):
        self.lines.append((args, kwargs))
        return len(self.lines)

    def create_oval(self, *args, **kwargs):
        self.ovals.append((args, kwargs))
        return len(self.ovals)

    def create_text(self, *args, **kwargs):
        self.texts.append((args, kwargs))
        return len(self.texts)

    def create_image(self, *args, **kwargs):
        self.images.append((args, kwargs))
        return len(self.images)

    def find_withtag(self, *args, **kwargs):
        return []

    def delete(self, *args, **kwargs):
        return None

    def tag_bind(self, *args, **kwargs):
        return None


class _TraceCanvas(_DummyCanvas):
    """Small tag-aware canvas double for retained-layer redraw tests."""

    def __init__(self, width=900, height=600):
        super().__init__(width=width, height=height)
        self._next_id = 1
        self.items = {}

    def _record(self, kind, args, kwargs):
        item_id = self._next_id
        self._next_id += 1
        raw_tags = kwargs.get("tags", ())
        if isinstance(raw_tags, str):
            tags = {raw_tags}
        else:
            tags = set(raw_tags or ())
        self.items[item_id] = {"kind": kind, "tags": tags, "args": args}
        getattr(self, f"{kind}s").append((args, kwargs))
        return item_id

    def create_rectangle(self, *args, **kwargs):
        return self._record("rectangle", args, kwargs)

    def create_line(self, *args, **kwargs):
        return self._record("line", args, kwargs)

    def create_oval(self, *args, **kwargs):
        return self._record("oval", args, kwargs)

    def create_text(self, *args, **kwargs):
        return self._record("text", args, kwargs)

    def create_image(self, *args, **kwargs):
        return self._record("image", args, kwargs)

    def create_polygon(self, *args, **kwargs):
        return self._record("polygon", args, kwargs)

    def find_withtag(self, tag):
        return [item_id for item_id, item in self.items.items() if tag in item["tags"]]

    def gettags(self, item_id):
        return tuple(self.items.get(item_id, {}).get("tags", ()))

    def addtag_all(self, tag):
        for item in self.items.values():
            item["tags"].add(tag)

    def dtag(self, tag, remove_tag):
        for item_id in self.find_withtag(tag):
            self.items[item_id]["tags"].discard(remove_tag)

    def delete(self, target):
        if target == "all":
            self.items.clear()
            return
        if isinstance(target, int):
            self.items.pop(target, None)
            return
        for item_id in list(self.find_withtag(target)):
            self.items.pop(item_id, None)

    def tag_lower(self, *args, **kwargs):
        return None

    def find_overlapping(self, *args, **kwargs):
        return []


class _DummyPropsCanvas:
    def __init__(self):
        self.scroll_calls = []
        self.binds = []

    def yview_scroll(self, units, what):
        self.scroll_calls.append((units, what))

    def bind(self, sequence, callback, add=None):
        self.binds.append((sequence, callback, add))

    def winfo_width(self):
        return 400


class _DummyWidget:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.master = args[0] if args else None
        self.binds = []
        self.value = ''

    def pack(self, **kwargs):
        return None

    def bind(self, sequence, callback, add=None):
        self.binds.append((sequence, callback, add))

    def insert(self, *args):
        if len(args) >= 2:
            self.value = str(args[1])

    def get(self):
        return self.value

    def focus_set(self):
        return None

    def configure(self, **kwargs):
        self.kwargs.update(kwargs)


class _DummyImage:
    def __init__(self, size):
        self.size = size


class _DummyKeybindsManager:
    def __init__(self, bindings):
        self.bindings = dict(bindings)

    def get(self, action):
        return self.bindings.get(action, "")

    def format_keybind(self, keybind):
        normalized = str(keybind or "")
        formatted = normalized.replace("<", "").replace(">", "")
        formatted = formatted.replace("Control-", "Ctrl+")
        formatted = formatted.replace("Alt-", "Alt+")
        formatted = formatted.replace("Shift-", "Shift+")
        formatted = formatted.replace("Button-1", "Mouse Left")
        if len(formatted) == 1:
            return formatted.upper()
        return formatted


class _DummyEditor:
    def __init__(self):
        self.actions = [Action('move', 0.0, x=10, y=20)]
        self.history = []
        self.redo_history = []
        self.selected_indices = []
        self.stats_label = _DummyLabel()
        self.status_messages = []
        self._saved = True
        self._dirty = False
        self._actions_revision = 0
        self._original_actions_snapshot = []
        self.last_shown_idx = None
        self.timeline_context_time = None
        self._timeline_context_active = False
        self.range_visible_calls = []
        self.snap_to_grid = False
        self.preview_mode = False
        self.target_screenshot = None
        self.canvas_background_mode = 'none'
        self._footage_timestamps = []
        self.enabled_screen_rects = None
        self.zoom = 1.0
        self.pan_x = 0
        self.pan_y = 0

    def _get_action_stats(self):
        return {
            'total_clicks': 0,
            'total_keys': 0,
            'total_img': 0,
            'total_delta': 0,
            'duration': 0.0,
            'action_count': len(self.actions),
        }

    def _format_stats_label(self, stats):
        return f"stats:{stats['action_count']}"

    def show_status_message(self, message, level="info"):
        self.status_messages.append((level, message))

    def show_properties(self, idx):
        self.last_shown_idx = idx

    def draw_path(self, *args, **kwargs):
        pass

    def save_history(self):
        self.history.append([Action.from_dict(action.to_dict()) for action in self.actions])
        self.redo_history.clear()

    def timeline_ensure_range_visible(self, start_time, end_time=None, redraw=True):
        self.range_visible_calls.append((start_time, end_time, redraw))
        return True


def _bind_editor_helpers(editor):
    editor._clamp_timestamp_value = VisualMacroMaker._clamp_timestamp_value
    editor._serialize_actions_snapshot = types.MethodType(VisualMacroMaker._serialize_actions_snapshot, editor)
    editor._sanitize_action_timestamps = types.MethodType(VisualMacroMaker._sanitize_action_timestamps, editor)
    editor._get_timeline_end_time = types.MethodType(VisualMacroMaker._get_timeline_end_time, editor)
    editor._get_selected_action_refs = types.MethodType(VisualMacroMaker._get_selected_action_refs, editor)
    editor._sort_actions_by_timestamp = types.MethodType(VisualMacroMaker._sort_actions_by_timestamp, editor)
    editor._preferred_insert_timestamp = types.MethodType(VisualMacroMaker._preferred_insert_timestamp, editor)
    editor._insert_actions_at_timestamp = types.MethodType(VisualMacroMaker._insert_actions_at_timestamp, editor)
    editor._set_action_timestamp = types.MethodType(VisualMacroMaker._set_action_timestamp, editor)
    editor._invalidate_canvas_render_cache = types.MethodType(VisualMacroMaker._invalidate_canvas_render_cache, editor)
    editor._mark_actions_changed = types.MethodType(VisualMacroMaker._mark_actions_changed, editor)
    editor._mark_actions_saved = types.MethodType(VisualMacroMaker._mark_actions_saved, editor)
    editor._canvas_has_ready_size = types.MethodType(VisualMacroMaker._canvas_has_ready_size, editor)
    editor._ensure_initial_view_when_canvas_ready = types.MethodType(VisualMacroMaker._ensure_initial_view_when_canvas_ready, editor)
    editor._normalize_selection_indices = types.MethodType(VisualMacroMaker._normalize_selection_indices, editor)
    editor._make_history_entry = types.MethodType(VisualMacroMaker._make_history_entry, editor)
    editor._unpack_history_entry = types.MethodType(VisualMacroMaker._unpack_history_entry, editor)
    editor.undo = types.MethodType(VisualMacroMaker.undo, editor)
    editor.redo = types.MethodType(VisualMacroMaker.redo, editor)
    editor._has_unsaved_changes = types.MethodType(VisualMacroMaker._has_unsaved_changes, editor)
    editor._refresh_stats_label = types.MethodType(VisualMacroMaker._refresh_stats_label, editor)
    editor._update_dirty_state = types.MethodType(VisualMacroMaker._update_dirty_state, editor)
    editor._track_document_change = types.MethodType(VisualMacroMaker._track_document_change, editor)
    editor.refresh_properties_panel = types.MethodType(VisualMacroMaker.refresh_properties_panel, editor)
    editor.paste = types.MethodType(VisualMacroMaker.paste, editor)
    editor._should_rasterize_canvas_path = types.MethodType(VisualMacroMaker._should_rasterize_canvas_path, editor)
    editor._make_canvas_path_raster_key = types.MethodType(VisualMacroMaker._make_canvas_path_raster_key, editor)
    editor._canvas_action_cache_key = types.MethodType(VisualMacroMaker._canvas_action_cache_key, editor)
    editor._canvas_focus_geometry_key = types.MethodType(VisualMacroMaker._canvas_focus_geometry_key, editor)
    editor._canvas_delta_fallback_origin = types.MethodType(VisualMacroMaker._canvas_delta_fallback_origin, editor)
    editor._canvas_path_needs_delta_fallback = types.MethodType(VisualMacroMaker._canvas_path_needs_delta_fallback, editor)
    editor._make_canvas_path_geometry_key = types.MethodType(VisualMacroMaker._make_canvas_path_geometry_key, editor)
    editor._get_canvas_path_geometry = types.MethodType(VisualMacroMaker._get_canvas_path_geometry, editor)
    editor._get_canvas_draw_action_indices = types.MethodType(VisualMacroMaker._get_canvas_draw_action_indices, editor)
    editor._build_canvas_path_geometry = types.MethodType(VisualMacroMaker._build_canvas_path_geometry, editor)
    editor._unpack_canvas_geometry_point = VisualMacroMaker._unpack_canvas_geometry_point
    editor._get_canvas_movement_geometry_point_map = types.MethodType(VisualMacroMaker._get_canvas_movement_geometry_point_map, editor)
    editor._canvas_should_add_raster_point = VisualMacroMaker._canvas_should_add_raster_point
    editor._canvas_path_geometry_to_raster_items = types.MethodType(VisualMacroMaker._canvas_path_geometry_to_raster_items, editor)
    editor._unpack_canvas_raster_point = VisualMacroMaker._unpack_canvas_raster_point
    editor._store_canvas_movement_hit_index = types.MethodType(VisualMacroMaker._store_canvas_movement_hit_index, editor)
    editor._get_canvas_movement_hit_index = types.MethodType(VisualMacroMaker._get_canvas_movement_hit_index, editor)
    editor._find_rasterized_movement_action_at_point = types.MethodType(VisualMacroMaker._find_rasterized_movement_action_at_point, editor)
    editor._draw_rasterized_movement_selection_overlays = types.MethodType(VisualMacroMaker._draw_rasterized_movement_selection_overlays, editor)
    editor._find_canvas_action_at_point = types.MethodType(VisualMacroMaker._find_canvas_action_at_point, editor)
    editor._draw_cached_canvas_path_raster = types.MethodType(VisualMacroMaker._draw_cached_canvas_path_raster, editor)
    editor._get_action_bounds = types.MethodType(VisualMacroMaker._get_action_bounds, editor)
    editor._action_bounds_visible_ratio = types.MethodType(VisualMacroMaker._action_bounds_visible_ratio, editor)
    editor._fit_view_to_action_bounds = types.MethodType(VisualMacroMaker._fit_view_to_action_bounds, editor)
    editor._ensure_initial_view_contains_actions = types.MethodType(VisualMacroMaker._ensure_initial_view_contains_actions, editor)
    editor._get_macro_cursor_position_at = types.MethodType(VisualMacroMaker._get_macro_cursor_position_at, editor)
    editor._start_canvas_action_drag = types.MethodType(VisualMacroMaker._start_canvas_action_drag, editor)
    editor._apply_canvas_action_drag = types.MethodType(VisualMacroMaker._apply_canvas_action_drag, editor)
    editor._has_recording_footage = types.MethodType(VisualMacroMaker._has_recording_footage, editor)
    editor._select_footage_frame_index = types.MethodType(VisualMacroMaker._select_footage_frame_index, editor)
    editor._get_footage_frame_count = types.MethodType(VisualMacroMaker._get_footage_frame_count, editor)
    editor._get_footage_frame = types.MethodType(VisualMacroMaker._get_footage_frame, editor)
    editor._get_initial_footage_source_rect = types.MethodType(VisualMacroMaker._get_initial_footage_source_rect, editor)
    editor._ensure_initial_view_contains_footage_source = types.MethodType(VisualMacroMaker._ensure_initial_view_contains_footage_source, editor)
    editor._has_preview_background = types.MethodType(VisualMacroMaker._has_preview_background, editor)
    editor._resolve_canvas_background_mode = types.MethodType(VisualMacroMaker._resolve_canvas_background_mode, editor)
    editor._valid_screen_rect = VisualMacroMaker._valid_screen_rect
    editor._rect_union = VisualMacroMaker._rect_union
    editor._rect_intersection = VisualMacroMaker._rect_intersection
    editor._point_in_rect = VisualMacroMaker._point_in_rect
    editor._point_in_any_rect = VisualMacroMaker._point_in_any_rect
    editor._screen_rect_for_point = VisualMacroMaker._screen_rect_for_point
    editor._screen_rects_are_usable = VisualMacroMaker._screen_rects_are_usable
    editor._screen_rect_key = VisualMacroMaker._screen_rect_key
    editor._clamp_point_to_rect = VisualMacroMaker._clamp_point_to_rect
    editor._clamp_point_to_screen_rects = VisualMacroMaker._clamp_point_to_screen_rects
    editor._clip_line_to_rect = VisualMacroMaker._clip_line_to_rect
    editor._get_current_footage_time = types.MethodType(VisualMacroMaker._get_current_footage_time, editor)
    editor._get_screen_boundary_rect = types.MethodType(VisualMacroMaker._get_screen_boundary_rect, editor)
    editor._get_screen_boundary_rects = types.MethodType(VisualMacroMaker._get_screen_boundary_rects, editor)
    editor._filter_enabled_screen_rects = types.MethodType(VisualMacroMaker._filter_enabled_screen_rects, editor)
    editor._select_screen_boundary_rects = types.MethodType(VisualMacroMaker._select_screen_boundary_rects, editor)
    editor._canvas_point_for_screen_point = types.MethodType(VisualMacroMaker._canvas_point_for_screen_point, editor)
    editor._canvas_view_screen_rect = types.MethodType(VisualMacroMaker._canvas_view_screen_rect, editor)
    editor._segment_bounds_intersect_rect = VisualMacroMaker._segment_bounds_intersect_rect
    editor._effective_screen_point = types.MethodType(VisualMacroMaker._effective_screen_point, editor)
    editor._screen_line_segments_for_screen_path = types.MethodType(VisualMacroMaker._screen_line_segments_for_screen_path, editor)
    editor._canvas_line_segments_for_screen_path = types.MethodType(VisualMacroMaker._canvas_line_segments_for_screen_path, editor)
    editor._draw_canvas_screen_path_line = types.MethodType(VisualMacroMaker._draw_canvas_screen_path_line, editor)
    editor._draw_screen_boundary = types.MethodType(VisualMacroMaker._draw_screen_boundary, editor)
    editor._draw_screen_boundaries = types.MethodType(VisualMacroMaker._draw_screen_boundaries, editor)
    editor._draw_background_image = types.MethodType(VisualMacroMaker._draw_background_image, editor)
    editor._set_canvas_background_mode = types.MethodType(VisualMacroMaker._set_canvas_background_mode, editor)
    editor._sync_background_mode_ui = types.MethodType(VisualMacroMaker._sync_background_mode_ui, editor)
    editor._preview_zoom_step_factor = types.MethodType(VisualMacroMaker._preview_zoom_step_factor, editor)
    editor._timeline_zoom_strength = types.MethodType(VisualMacroMaker._timeline_zoom_strength, editor)
    editor._timeline_zoom_base = types.MethodType(VisualMacroMaker._timeline_zoom_base, editor)
    editor._timeline_zoom_factor = types.MethodType(VisualMacroMaker._timeline_zoom_factor, editor)
    editor._timeline_zoomed_in_value = types.MethodType(VisualMacroMaker._timeline_zoomed_in_value, editor)
    editor._timeline_zoomed_out_value = types.MethodType(VisualMacroMaker._timeline_zoomed_out_value, editor)
    editor._timeline_zoom_step = types.MethodType(VisualMacroMaker._timeline_zoom_step, editor)
    editor.zoom_reset = types.MethodType(VisualMacroMaker.zoom_reset, editor)
    editor._on_props_mousewheel = types.MethodType(VisualMacroMaker._on_props_mousewheel, editor)
    editor._bind_props_mousewheel_tree = types.MethodType(VisualMacroMaker._bind_props_mousewheel_tree, editor)
    editor._set_view_toolbar_mode = types.MethodType(VisualMacroMaker._set_view_toolbar_mode, editor)
    editor._show_toolbar_content = types.MethodType(VisualMacroMaker._show_toolbar_content, editor)
    editor._set_toolbar_category = types.MethodType(VisualMacroMaker._set_toolbar_category, editor)
    editor._toggle_toolbar_collapsed = types.MethodType(VisualMacroMaker._toggle_toolbar_collapsed, editor)
    editor._format_action_button_label = types.MethodType(VisualMacroMaker._format_action_button_label, editor)
    editor._format_insert_action_tooltip = types.MethodType(VisualMacroMaker._format_insert_action_tooltip, editor)
    editor._get_action_shortcut_hint = types.MethodType(VisualMacroMaker._get_action_shortcut_hint, editor)
    editor._get_quick_drag_cancel_hint = types.MethodType(VisualMacroMaker._get_quick_drag_cancel_hint, editor)
    editor._format_menu_label = types.MethodType(VisualMacroMaker._format_menu_label, editor)
    editor._set_widget_tooltip_text = types.MethodType(VisualMacroMaker._set_widget_tooltip_text, editor)
    editor.update_button_keybind_labels = types.MethodType(VisualMacroMaker.update_button_keybind_labels, editor)
    editor._display_key_to_storage_key = types.MethodType(ActionCreationMixin._display_key_to_storage_key, editor)
    editor._clamp_creation_point_to_screen = types.MethodType(ActionCreationMixin._clamp_creation_point_to_screen, editor)
    editor._finalize_inserted_actions = types.MethodType(ActionCreationMixin._finalize_inserted_actions, editor)
    editor._find_linked_key_action_index = types.MethodType(ActionCreationMixin._find_linked_key_action_index, editor)
    editor._apply_key_to_action_pair = types.MethodType(ActionCreationMixin._apply_key_to_action_pair, editor)
    editor._clamp_path_point_to_screen = types.MethodType(PathModeMixin._clamp_path_point_to_screen, editor)
    editor._original_actions_snapshot = editor._serialize_actions_snapshot()
    return editor


class VisualMacroMakerPropertyHelperTests(unittest.TestCase):
    def test_opening_properties_preserves_relative_coordinate_metadata(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = [Action(
            'move', 0.0, x=20, y=30,
            coord_mode='relative', rel_window_title='Game', rel_window_class='game-window',
        )]
        editor.selected_indices = [0]
        editor.props_canvas = _DummyPropsCanvas()
        editor.props_frame = _DummyFrame()
        editor._begin_properties_render = lambda: (
            _DummyFrame(), lambda **kwargs: None, lambda: None,
        )
        editor.delete_selected = lambda: None
        editor.duplicate_action = lambda _idx: None
        editor.move_up = lambda: None
        editor.move_down = lambda: None
        before = dict(editor.actions[0].data)

        with mock.patch.object(vmm_properties.tk, 'Frame', _DummyWidget), \
             mock.patch.object(vmm_properties.tk, 'Label', _DummyWidget), \
             mock.patch.object(vmm_properties.tk, 'Entry', _DummyWidget), \
             mock.patch.object(vmm_properties.tk, 'Button', _DummyWidget):
            vmm_properties.PropertiesMixin.show_properties(editor, 0)

        self.assertEqual(editor.actions[0].data, before)
        self.assertEqual(editor.history, [])

    def test_editing_click_hold_sorts_actions_and_preserves_selection(self):
        editor = _bind_editor_helpers(_DummyEditor())
        click = Action('click', 0.0, x=10, y=20, button='left')
        move = Action('move', 0.5, x=30, y=40)
        release = Action('release', 1.0, x=10, y=20, button='left')
        editor.actions = [click, move, release]
        editor.selected_indices = [0]
        editor.props_canvas = _DummyPropsCanvas()
        editor.props_frame = _DummyFrame()
        editor._begin_properties_render = lambda: (
            _DummyFrame(), lambda **kwargs: None, lambda: None,
        )
        editor.delete_selected = lambda: None
        editor.duplicate_action = lambda _idx: None
        editor.move_up = lambda: None
        editor.move_down = lambda: None
        entries = []

        with mock.patch.object(vmm_properties.tk, 'Frame', _DummyWidget), \
             mock.patch.object(vmm_properties.tk, 'Label', _DummyWidget), \
             mock.patch.object(vmm_properties.tk, 'Entry', side_effect=lambda *a, **k: entries.append(_DummyWidget(*a, **k)) or entries[-1]), \
             mock.patch.object(vmm_properties.tk, 'Button', _DummyWidget):
            vmm_properties.PropertiesMixin.show_properties(editor, 0)

        hold_entry = next(entry for entry in entries if entry.value == '1.000')
        submit = next(callback for sequence, callback, *_ in hold_entry.binds if sequence == '<Return>')
        hold_entry.value = '0.100'
        submit()

        self.assertEqual([action.type for action in editor.actions], ['click', 'release', 'move'])
        self.assertEqual(editor.actions[1].timestamp, 0.1)
        self.assertEqual(editor.selected_indices, [0])
        self.assertEqual(len(editor.history), 1)
        self.assertEqual([action.type for action in editor.history[0]['actions']], ['click', 'move', 'release'])

        hold_entry.value = '0.800'
        submit()
        self.assertEqual([action.type for action in editor.actions], ['click', 'move', 'release'])
        self.assertEqual(editor.actions[1].timestamp, 0.5)
        self.assertEqual(editor.actions[2].timestamp, 0.8)
        self.assertEqual(editor.selected_indices, [0])
        self.assertEqual(len(editor.history), 2)
        self.assertEqual([action.type for action in editor.history[1]['actions']], ['click', 'release', 'move'])

    def test_changing_click_button_updates_its_matching_release_only(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = [
            Action('click', 0.0, x=1, y=1, button='left'),
            Action('click', 0.1, x=2, y=2, button='right'),
            Action('release', 0.2, x=2, y=2, button='right'),
            Action('release', 0.3, x=1, y=1, button='left'),
        ]
        editor.selected_indices = [0]
        editor.find_action_pairs = types.MethodType(TimelineMixin.find_action_pairs, editor)
        editor.props_canvas = _DummyPropsCanvas()
        editor.props_frame = _DummyFrame()
        editor._begin_properties_render = lambda: (
            _DummyFrame(), lambda **kwargs: None, lambda: None,
        )
        editor.delete_selected = lambda: None
        editor.duplicate_action = lambda _idx: None
        editor.move_up = lambda: None
        editor.move_down = lambda: None
        buttons = []

        with mock.patch.object(vmm_properties.tk, 'Frame', _DummyWidget), \
             mock.patch.object(vmm_properties.tk, 'Label', _DummyWidget), \
             mock.patch.object(vmm_properties.tk, 'Entry', _DummyWidget), \
             mock.patch.object(vmm_properties.tk, 'Button', side_effect=lambda *a, **k: buttons.append(_DummyWidget(*a, **k)) or buttons[-1]):
            vmm_properties.PropertiesMixin.show_properties(editor, 0)

        middle_button = next(button for button in buttons if button.kwargs.get('text') == 'M')
        middle_button.kwargs['command']()

        self.assertEqual(editor.actions[0].data['button'], 'middle')
        self.assertEqual(editor.actions[2].data['button'], 'right')
        self.assertEqual(editor.actions[3].data['button'], 'middle')
        self.assertEqual(editor.selected_indices, [0])
        self.assertEqual(len(editor.history), 1)

    def test_arrow_keys_pan_only_when_canvas_has_focus(self):
        editor = _DummyEditor()
        editor.canvas = object()
        editor.pan_calls = []
        editor._pan_view_by = lambda dx, dy: editor.pan_calls.append((dx, dy))

        editor.focus_get = lambda: object()
        self.assertIsNone(CanvasMixin._pan_canvas_from_arrow_key(editor, 0, -1))
        self.assertEqual(editor.pan_calls, [])

        editor.focus_get = lambda: editor.canvas
        self.assertEqual(CanvasMixin._pan_canvas_from_arrow_key(editor, 0, -1), "break")
        self.assertEqual(editor.pan_calls, [(0, 40)])
        self.assertEqual(CanvasMixin._pan_canvas_from_arrow_key(editor, 1, 0), "break")
        self.assertEqual(editor.pan_calls[-1], (-40, 0))

    def test_insert_action_labels_stay_simple_but_tooltips_use_current_keybinds(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.keybinds_manager = _DummyKeybindsManager({
            "add_click": "z",
            "add_click_mouse": "<Alt-Button-1>",
            "add_drag": "<Control-d>",
            "add_drag_mouse": "<Alt-Shift-Button-1>",
            "add_key": "x",
        })
        editor.btn_add_click = _DummyButton()
        editor.btn_add_drag = _DummyButton()
        editor.btn_add_path = _DummyButton()
        editor.btn_add_key = _DummyButton()
        editor.btn_add_image = _DummyButton()

        editor.update_button_keybind_labels()

        self.assertEqual(editor.btn_add_click.text, "Click")
        self.assertEqual(editor.btn_add_drag.text, "Drag")
        self.assertEqual(editor.btn_add_key.text, "Key")
        self.assertIn("Shortcut: Z", editor.btn_add_click._tooltip_text)
        self.assertIn("Mouse: Alt+Mouse Left", editor.btn_add_click._tooltip_text)

    def test_shortcut_helpers_handle_unassigned_keybinds(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.keybinds_manager = _DummyKeybindsManager({"add_click": ""})

        self.assertEqual(editor._format_action_button_label("Click", "add_click"), "Click")
        self.assertEqual(editor._get_action_shortcut_hint("add_click", fallback="missing"), "missing")
        self.assertEqual(editor._format_menu_label(" Toggle Grid", "toggle_grid"), " Toggle Grid")

    def test_zoom_strength_presets_drive_preview_and_timeline_steps(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.preset_preview_zoom_strength = _DummyVar(1.25)
        editor.preset_timeline_zoom_strength = _DummyVar(0.35)
        editor.timeline_zoom = 1.0

        self.assertEqual(editor._preview_zoom_step_factor(True), 1.25)
        self.assertEqual(editor._preview_zoom_step_factor(False), 0.8)
        self.assertEqual(editor._timeline_zoom_step(), 0.35)

        editor.timeline_zoom = 10.0
        self.assertEqual(editor._timeline_zoom_step(), 3.5)
        self.assertEqual(editor._timeline_zoomed_in_value(), 13.5)
        self.assertAlmostEqual(editor._timeline_zoomed_out_value(editor._timeline_zoomed_in_value()), 10.0)

        editor.preset_preview_zoom_strength.set(9.0)
        editor.preset_timeline_zoom_strength.set(9.0)
        self.assertEqual(editor._preview_zoom_step_factor(True), 2.0)
        self.assertEqual(editor._timeline_zoom_step(), 90.0)

        editor.preset_preview_zoom_strength.set(1.0)
        editor.preset_timeline_zoom_strength.set(0.01)
        editor.timeline_zoom = 1.0
        self.assertEqual(editor._preview_zoom_step_factor(True), 1.01)
        self.assertEqual(editor._timeline_zoom_step(), 0.05)

    def test_view_state_sanitization_has_no_max_zoom_cap(self):
        _bind_editor_helpers(_DummyEditor())

        sanitized = VisualMacroMaker._sanitize_view_state(
            {"viewport": {"zoom": 50.0, "pan_x": 1.0, "pan_y": 2.0}},
        )

        self.assertEqual(sanitized["viewport"]["zoom"], 50.0)

    def test_background_mode_prefers_user_selected_preview_over_footage(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor._footage_timestamps = [0.0]
        editor.preview_mode = True
        editor.target_screenshot = _DummyImage((320, 180))
        editor.canvas_background_mode = 'preview'

        self.assertEqual(editor._resolve_canvas_background_mode(), 'preview')

        editor.canvas_background_mode = 'footage'

        self.assertEqual(editor._resolve_canvas_background_mode(), 'footage')

    def test_background_mode_falls_back_to_footage_when_preview_missing(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor._footage_timestamps = [0.0]
        editor.preview_mode = True
        editor.target_screenshot = None
        editor.canvas_background_mode = 'preview'

        self.assertEqual(editor._resolve_canvas_background_mode(), 'footage')

    def test_screen_boundary_uses_footage_source_rect_then_preview_size(self):
        editor = _bind_editor_helpers(_DummyEditor())

        self.assertEqual(
            editor._get_screen_boundary_rect('footage', _DummyImage((640, 360)), [10, 20, 650, 380]),
            (10, 20, 650, 380),
        )
        self.assertEqual(
            editor._get_screen_boundary_rect('preview', _DummyImage((640, 360))),
            (0, 0, 640, 360),
        )

    def test_preview_source_rect_preserves_monitor_boundaries(self):
        editor = _bind_editor_helpers(_DummyEditor())
        monitors = [(0, 0, 1920, 1080)]

        with mock.patch('editors.vmm_canvas.get_monitor_rects', return_value=monitors):
            self.assertEqual(
                editor._get_screen_boundary_rects(
                    'preview',
                    _DummyImage((800, 600)),
                    [200, 100, 1000, 700],
                ),
                monitors,
            )

    def test_preview_background_draws_at_window_rect(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is not available")

        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=1920, height=1080)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        image = Image.new("RGB", (800, 600), "black")

        def fake_photo_image(image_obj):
            return types.SimpleNamespace(size=image_obj.size)

        with mock.patch('PIL.ImageTk.PhotoImage', side_effect=fake_photo_image):
            drawn = editor._draw_background_image(
                image,
                1.0,
                source_rect=(200, 100, 1000, 700),
                visible_rects=[(0, 0, 1920, 1080)],
            )

        self.assertTrue(drawn)
        self.assertEqual(editor.canvas.images[0][0], (200, 100))
        self.assertEqual([photo.size for photo in editor.bg_photos], [(800, 600)])

    def test_screen_boundary_rects_use_individual_monitors(self):
        editor = _bind_editor_helpers(_DummyEditor())
        monitors = [(-1920, 0, 0, 1080), (0, 0, 2560, 1440)]

        with mock.patch('editors.vmm_canvas.get_monitor_rects', return_value=monitors):
            self.assertEqual(editor._get_screen_boundary_rects('none'), monitors)

    def test_screen_boundary_rects_keep_source_rect_when_monitor_layout_differs(self):
        editor = _bind_editor_helpers(_DummyEditor())
        monitors = [(-1920, 0, 0, 1080), (0, 0, 2560, 1440)]

        with mock.patch('editors.vmm_canvas.get_monitor_rects', return_value=monitors):
            self.assertEqual(
                editor._get_screen_boundary_rects(
                    'footage',
                    _DummyImage((640, 360)),
                    [0, 0, 1920, 1080],
                ),
                [(0, 0, 1920, 1080)],
            )

    def test_screen_boundary_draws_canvas_outline_with_zoom_and_pan(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas()
        editor.zoom = 2.0
        editor.pan_x = 5
        editor.pan_y = 7

        drawn = editor._draw_screen_boundary((10, 20, 30, 40))

        self.assertTrue(drawn)
        self.assertEqual(editor.canvas.rectangles[-1][0], (25, 47, 65, 87))
        self.assertEqual(editor.canvas.rectangles[-1][1]['tags'], 'screen_boundary')

    def test_screen_boundaries_draw_only_monitor_rectangles(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas()
        editor.zoom = 0.5
        editor.pan_x = 960
        editor.pan_y = 0

        drawn = editor._draw_screen_boundaries([(-1920, 0, 0, 1080), (0, 0, 2560, 1440)])

        self.assertTrue(drawn)
        self.assertEqual(len(editor.canvas.rectangles), 4)
        self.assertNotIn('dash', editor.canvas.rectangles[0][1])
        self.assertEqual(editor.canvas.rectangles[-1][0], (960, 0, 2240, 720))

    def test_screen_selection_uses_enabled_monitor_filter(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.enabled_screen_rects = {(0, 0, 2560, 1440)}
        rects = [(-1920, 0, 0, 1080), (0, 0, 2560, 1440)]

        self.assertEqual(editor._select_screen_boundary_rects(rects), [(0, 0, 2560, 1440)])

    def test_clamp_point_uses_nearest_real_monitor_not_virtual_hole(self):
        editor = _bind_editor_helpers(_DummyEditor())
        rects = [(-100, -200, 0, 800), (0, -20, 100, 800)]

        self.assertEqual(editor._clamp_point_to_screen_rects((10, -200), rects), (10, -20))

    def test_clamp_point_keeps_preferred_monitor_when_x_leaves_all_screens(self):
        editor = _bind_editor_helpers(_DummyEditor())
        left = (-100, -200, 0, 800)
        right = (0, -20, 100, 800)
        rects = [left, right]

        self.assertEqual(
            editor._clamp_point_to_screen_rects((110, -200), rects, preferred_rect=right),
            (99, -20),
        )

    def test_clamp_point_does_not_jump_back_to_tall_monitor_when_outside_preferred_corner(self):
        editor = _bind_editor_helpers(_DummyEditor())
        tall_left = (-200, -200, 0, 100)
        short_right = (0, -20, 200, 100)
        rects = [tall_left, short_right]

        self.assertEqual(
            editor._clamp_point_to_screen_rects((-10, -200), rects, preferred_rect=short_right),
            (0, -20),
        )
        self.assertEqual(
            editor._clamp_point_to_screen_rects((-10, -20), rects, preferred_rect=short_right),
            (-10, -20),
        )

    def test_creation_point_clamp_keeps_active_monitor_across_virtual_hole(self):
        editor = _bind_editor_helpers(_DummyEditor())
        tall_left = (-200, -200, 0, 100)
        short_right = (0, -20, 200, 100)

        with mock.patch('editors.vmm_canvas.get_monitor_rects', return_value=[tall_left, short_right]):
            x, y, active = editor._clamp_creation_point_to_screen(10, -200)
            self.assertEqual((x, y), (10, -20))
            self.assertEqual(active, short_right)

            x, y, active = editor._clamp_creation_point_to_screen(-10, -200, preferred_rect=active)

        self.assertEqual((x, y), (0, -20))
        self.assertEqual(active, short_right)

    def test_path_mode_clamp_keeps_active_monitor_across_virtual_hole(self):
        editor = _bind_editor_helpers(_DummyEditor())
        tall_left = (-200, -200, 0, 100)
        short_right = (0, -20, 200, 100)
        editor.path_active_screen_rect = None

        with mock.patch('editors.vmm_canvas.get_monitor_rects', return_value=[tall_left, short_right]):
            self.assertEqual(editor._clamp_path_point_to_screen(10, -200), (10, -20))
            self.assertEqual(editor.path_active_screen_rect, short_right)
            self.assertEqual(editor._clamp_path_point_to_screen(-10, -200), (0, -20))

        self.assertEqual(editor.path_active_screen_rect, short_right)

    def test_canvas_path_segments_do_not_connect_through_monitor_holes(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        rects = [(-100, -200, 0, 800), (0, -20, 100, 800)]

        segments = editor._canvas_line_segments_for_screen_path(
            (-10, -200),
            (10, -20),
            visible_rects=rects,
            screen_rects=rects,
        )

        self.assertEqual(segments, [(-10, -200, 0, -110)])

    def test_dragging_actions_clamps_to_real_monitor_region(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = [Action('move', 0.0, x=-50, y=-200)]
        editor.selected_indices = [0]
        editor._start_canvas_action_drag(-50, -200)

        with mock.patch(
            'editors.vmm_canvas.get_monitor_rects',
            return_value=[(-100, -200, 0, 800), (0, -20, 100, 800)],
        ):
            changed = editor._apply_canvas_action_drag(10, -200)

        self.assertTrue(changed)
        self.assertEqual(editor.actions[0].data['x'], 10)
        self.assertEqual(editor.actions[0].data['y'], -20)

    def test_background_image_draws_only_visible_monitor_regions(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is not available")

        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas()
        editor.zoom = 0.1
        editor.pan_x = 0
        editor.pan_y = 0
        image = Image.new("RGB", (448, 144), "black")

        def fake_photo_image(image_obj):
            return types.SimpleNamespace(size=image_obj.size)

        with mock.patch('PIL.ImageTk.PhotoImage', side_effect=fake_photo_image):
            drawn = editor._draw_background_image(
                image,
                1.0,
                source_rect=(-1920, 0, 2560, 1440),
                visible_rects=[(-1920, 0, 0, 1080), (0, 0, 2560, 1440)],
            )

        self.assertTrue(drawn)
        self.assertEqual(len(editor.canvas.images), 2)
        self.assertEqual(editor.canvas.images[0][0], (-192, 0))
        self.assertEqual(editor.canvas.images[1][0], (0, 0))
        self.assertEqual([photo.size for photo in editor.bg_photos], [(192, 108), (256, 144)])

    def test_zoom_reset_aligns_virtual_desktop_origin(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas()
        editor.zoom = 0.25
        editor.pan_x = 123
        editor.pan_y = 456
        editor.zoom_label = types.SimpleNamespace(config=lambda **_kwargs: None)

        with mock.patch('editors.vmm_canvas.get_virtual_screen_rect', return_value=(-1920, -200, 2560, 1440)):
            editor.zoom_reset()

        self.assertEqual(editor.zoom, 1.0)
        self.assertEqual(editor.pan_x, 1920)
        self.assertEqual(editor.pan_y, 200)

    def test_background_mode_button_keeps_footage_toggle_enabled_when_footage_exists(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor._footage_timestamps = [0.0]
        editor.canvas_background_mode = 'footage'
        editor.btn_background_mode = _DummyButton()

        editor._sync_background_mode_ui()

        self.assertEqual(editor.btn_background_mode.text, "BG: Footage")
        self.assertEqual(editor.btn_background_mode.state, "normal")

    def test_view_toolbar_mode_shows_only_selected_panel(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.view_preview_row = _DummyFrame()
        editor.view_timeline_row = _DummyFrame()
        editor.view_toolbar_mode_buttons = {
            'preview': _DummyButton(),
            'timeline': _DummyButton(),
        }

        editor._set_view_toolbar_mode('timeline')

        self.assertEqual(editor.view_toolbar_mode, 'timeline')
        self.assertFalse(editor.view_preview_row.packed)
        self.assertTrue(editor.view_timeline_row.packed)
        self.assertEqual(editor.view_toolbar_mode_buttons['timeline'].config_values['bg'], "#58a6ff")

        editor._set_view_toolbar_mode('preview')

        self.assertTrue(editor.view_preview_row.packed)
        self.assertFalse(editor.view_timeline_row.packed)
        self.assertEqual(editor.view_toolbar_mode_buttons['preview'].config_values['bg'], "#58a6ff")

    def test_hide_toolbar_category_unmaps_toolbar_content(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.active_toolbar_category = 'project'
        editor.toolbar_content = _DummyFrame()
        editor.toolbar_content.packed = True
        editor.main_container = _DummyFrame()
        editor.toolbar_category_frames = {
            'home': _DummyFrame(),
            'view': _DummyFrame(),
        }
        editor.toolbar_category_frames['home'].packed = True
        editor.toolbar_mode_buttons = {
            'home': _DummyButton(),
            'view': _DummyButton(),
            'hide': _DummyButton(),
        }

        editor._set_toolbar_category('hide')

        self.assertFalse(editor.toolbar_content.packed)
        self.assertFalse(editor.toolbar_category_frames['home'].packed)
        self.assertEqual(editor.active_toolbar_category, 'hide')
        self.assertEqual(editor.toolbar_mode_buttons['hide'].config_values['bg'], "#58a6ff")

        editor._set_toolbar_category('view')

        self.assertTrue(editor.toolbar_content.packed)
        self.assertTrue(editor.toolbar_category_frames['view'].packed)
        self.assertIn('before', editor.toolbar_content.pack_calls[-1])

    def test_toggle_toolbar_collapsed_hides_and_restores_contextual_strip(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.toolbar_collapsed = False
        editor.toolbar_content = _DummyFrame()
        editor.toolbar_content.packed = True
        editor.main_container = _DummyFrame()
        editor.btn_toolbar_collapse = _DummyButton()

        self.assertTrue(editor._toggle_toolbar_collapsed())
        self.assertFalse(editor.toolbar_content.packed)
        self.assertEqual(editor.btn_toolbar_collapse.config_values['text'], "▼")

        self.assertFalse(editor._toggle_toolbar_collapsed())
        self.assertTrue(editor.toolbar_content.packed)
        self.assertEqual(editor.btn_toolbar_collapse.config_values['text'], "▲")

    def test_view_toolbar_mode_blocks_shows_only_blocks_contextual_row(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.view_preview_row = _DummyFrame()
        editor.view_timeline_row = _DummyFrame()
        editor.view_blocks_row = _DummyFrame()
        editor.view_toolbar_mode_buttons = {
            'preview': _DummyButton(),
            'timeline': _DummyButton(),
            'blocks': _DummyButton(),
        }

        editor._set_view_toolbar_mode('blocks')
        self.assertEqual(editor.view_toolbar_mode, 'blocks')
        self.assertFalse(editor.view_preview_row.packed)
        self.assertFalse(editor.view_timeline_row.packed)
        self.assertTrue(editor.view_blocks_row.packed)
        self.assertEqual(editor.view_toolbar_mode_buttons['blocks'].config_values['bg'], "#58a6ff")

    def test_canvas_format_stats_label_uses_singular_plural_and_labels(self):
        from editors.vmm_canvas import CanvasMixin
        formatted = CanvasMixin._format_stats_label(
            None,
            {'total_clicks': 1, 'total_keys': 1, 'total_img': 2, 'total_delta': 1, 'duration': 1.57},
        )
        self.assertEqual(formatted, "1 click · 1 key · 2 images · 1 delta · 1.57s")

    def test_undo_keeps_selected_action_when_reordering_is_reverted(self):
        editor = _bind_editor_helpers(_DummyEditor())
        first = Action('move', 0.0, x=10, y=10)
        second = Action('move', 1.0, x=20, y=20)
        editor.history = [editor._make_history_entry([first, second], [1])]
        editor.actions = [Action.from_dict(second.to_dict()), Action.from_dict(first.to_dict())]
        editor.selected_indices = [0]

        editor.undo()

        self.assertEqual([action.data['x'] for action in editor.actions], [10, 20])
        self.assertEqual(editor.selected_indices, [1])
        self.assertEqual(editor.last_shown_idx, 1)

        editor.redo()

        self.assertEqual([action.data['x'] for action in editor.actions], [20, 10])
        self.assertEqual(editor.selected_indices, [0])

    def test_undo_keeps_same_index_when_selected_action_content_changed(self):
        editor = _bind_editor_helpers(_DummyEditor())
        before = Action('move', 0.0, x=10, y=10)
        after = Action('move', 0.0, x=99, y=10)
        editor.history = [editor._make_history_entry([before], [0])]
        editor.actions = [Action.from_dict(after.to_dict())]
        editor.selected_indices = [0]

        editor.undo()

        self.assertEqual(editor.actions[0].data['x'], 10)
        self.assertEqual(editor.selected_indices, [0])

    def test_undo_uses_saved_selection_instead_of_matching_duplicate_actions(self):
        editor = _bind_editor_helpers(_DummyEditor())
        duplicate_a = Action('move', 0.0, x=10, y=10)
        duplicate_b = Action('move', 0.0, x=10, y=10)
        editor.history = [editor._make_history_entry([duplicate_a, duplicate_b], [1])]
        editor.actions = [Action.from_dict(duplicate_b.to_dict()), Action.from_dict(duplicate_a.to_dict())]
        editor.selected_indices = [0]

        editor.undo()

        self.assertEqual(editor.selected_indices, [1])

    def test_properties_mousewheel_scrolls_canvas_from_child_widgets(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.props_canvas = _DummyPropsCanvas()

        result = editor._on_props_mousewheel(types.SimpleNamespace(delta=-120, num=None))

        self.assertEqual(result, "break")
        self.assertEqual(editor.props_canvas.scroll_calls, [(1, "units")])

        editor._on_props_mousewheel(types.SimpleNamespace(delta=0, num=4))

        self.assertEqual(editor.props_canvas.scroll_calls[-1], (-1, "units"))

    def test_properties_mousewheel_binding_is_applied_recursively(self):
        editor = _bind_editor_helpers(_DummyEditor())
        parent = _DummyFrame()
        child = _DummyFrame()
        parent.children = [child]

        editor._bind_props_mousewheel_tree(parent)

        self.assertIn("<MouseWheel>", [bind[0] for bind in parent.binds])
        self.assertIn("<MouseWheel>", [bind[0] for bind in child.binds])

    def test_apply_key_to_action_pair_updates_press_and_release(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = [
            Action('press', 0.0, key='a'),
            Action('key_release', 0.1, key='a'),
        ]

        storage_key = editor._apply_key_to_action_pair(0, 'SPACE')

        self.assertEqual(storage_key, 'Key.space')
        self.assertEqual(editor.actions[0].data['key'], 'Key.space')
        self.assertEqual(editor.actions[1].data['key'], 'Key.space')

    def test_apply_key_to_action_pair_updates_release_and_previous_press(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = [
            Action('press', 0.0, key='a'),
            Action('key_release', 0.1, key='a'),
        ]

        storage_key = editor._apply_key_to_action_pair(1, 'F5')

        self.assertEqual(storage_key, 'Key.f5')
        self.assertEqual(editor.actions[0].data['key'], 'Key.f5')
        self.assertEqual(editor.actions[1].data['key'], 'Key.f5')

    def test_refresh_stats_label_returns_canvas_stats_shape(self):
        editor = _bind_editor_helpers(_DummyEditor())

        stats = editor._refresh_stats_label()

        self.assertIsInstance(stats, dict)
        self.assertEqual(stats['action_count'], 1)
        self.assertIn('stats:1', editor.stats_label.text)

    def test_track_document_change_saves_undo_only_when_action_changes(self):
        editor = _bind_editor_helpers(_DummyEditor())

        editor._track_document_change(lambda: editor.actions[0].data.__setitem__('x', 99))

        self.assertEqual(len(editor.history), 1)
        self.assertEqual(editor.history[0]['actions'][0].data['x'], 10)
        self.assertEqual(editor.actions[0].data['x'], 99)
        self.assertFalse(editor._saved)
        self.assertIn('modified', editor.stats_label.text)

    def test_track_document_change_skips_history_for_noop(self):
        editor = _bind_editor_helpers(_DummyEditor())

        editor._track_document_change(lambda: None)

        self.assertEqual(len(editor.history), 0)
        self.assertTrue(editor._saved)
        self.assertFalse(editor._has_unsaved_changes())

    def test_failed_property_edit_rolls_back_partial_document_changes(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.selected_indices = [0]
        before = editor._serialize_actions_snapshot()

        def partially_fail():
            editor.actions[0].data['x'] = 999
            editor.actions.append(Action('click', 1.0, x=1, y=1))
            editor.selected_indices = []
            raise ValueError('simulated late validation failure')

        result = editor._track_document_change(partially_fail)

        self.assertIsNone(result)
        self.assertEqual(editor._serialize_actions_snapshot(), before)
        self.assertEqual(editor.selected_indices, [0])
        self.assertEqual(editor.history, [])
        self.assertTrue(editor._saved)
        self.assertFalse(editor._dirty)
        self.assertEqual(editor.status_messages[-1][0], 'error')

    def test_refresh_stats_label_does_not_snapshot_macro(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor._mark_actions_changed()

        def fail_snapshot():
            raise AssertionError("stats refresh should not serialize all actions")

        editor._serialize_actions_snapshot = fail_snapshot

        editor._refresh_stats_label()

        self.assertIn('modified', editor.stats_label.text)

    def test_large_movement_macro_uses_rasterized_canvas_path(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.show_path = True
        editor.show_moves = False
        editor.actions = [
            Action('move', idx * 0.01, x=idx, y=idx)
            for idx in range(950)
        ]

        self.assertTrue(editor._should_rasterize_canvas_path())

        editor.actions = editor.actions[:100]

        self.assertFalse(editor._should_rasterize_canvas_path())

    def test_large_delta_macro_uses_rasterized_canvas_path_when_moves_are_hidden(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.show_path = True
        editor.show_moves = False
        editor.actions = [
            Action('mouse_delta', idx * 0.01, dx=1, dy=0)
            for idx in range(950)
        ]

        self.assertTrue(editor._should_rasterize_canvas_path())

        editor.show_path = False

        self.assertFalse(editor._should_rasterize_canvas_path())

    def test_rasterized_canvas_path_uses_canvas_size_after_hold_actions(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        editor.show_path = True
        editor.show_moves = False
        editor.show_grid = False
        editor.show_clicks = True
        editor.show_holds = True
        editor.show_footage_cursor = False
        editor.focus_region_active = False
        editor.rubber_band_active = False
        editor.rubber_band_rect = None
        editor.canvas_background_mode = 'none'
        editor._footage_timestamps = []
        editor._canvas_raster_supported = lambda: True
        editor._draw_footage_cursor_marker = lambda _frame: False
        editor.draw_timeline = lambda: None
        editor.update_zoom_label = lambda: None
        captured = {}

        def capture_raster(width, height, path_segments, move_points, delta_points, raster_key=None):
            captured['width'] = width
            captured['height'] = height
            captured['segments'] = len(path_segments)
            return True

        editor._draw_rasterized_canvas_path = capture_raster
        editor.actions = [
            Action('move', idx * 0.01, x=10 + (idx % 120), y=20 + (idx % 80))
            for idx in range(950)
        ]
        editor.actions.extend([
            Action('click', 10.0, x=50, y=50, button='left'),
            Action('release', 10.2, x=70, y=70, button='left'),
        ])

        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)

        self.assertEqual(captured['width'], 500)
        self.assertEqual(captured['height'], 400)
        self.assertGreater(captured['segments'], 700)

    def test_transient_canvas_redraw_does_not_refresh_dirty_state_by_default(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.actions = [Action('move', 0.0, x=10, y=20)]
        editor.show_grid = False
        editor.show_path = True
        editor.show_moves = False
        editor.show_clicks = True
        editor.show_holds = True
        editor.show_footage_cursor = False
        editor.focus_region_active = False
        editor.rubber_band_active = False
        editor.rubber_band_rect = None
        calls = []
        editor._update_dirty_state = lambda: calls.append("dirty")
        editor._draw_footage_cursor_marker = lambda _frame: False
        editor.update_zoom_label = lambda: None

        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False)

        self.assertEqual(calls, [])

    def test_canvas_path_raster_is_reused_when_view_and_actions_are_unchanged(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        editor.show_path = True
        editor.show_moves = False
        editor.show_grid = False
        editor.show_clicks = True
        editor.show_holds = True
        editor.show_footage_cursor = False
        editor.focus_region_active = False
        editor.rubber_band_active = False
        editor.rubber_band_rect = None
        editor.canvas_background_mode = 'none'
        editor._footage_timestamps = []
        editor._canvas_raster_supported = lambda: True
        editor._draw_footage_cursor_marker = lambda _frame: False
        editor.draw_timeline = lambda: None
        editor.update_zoom_label = lambda: None
        calls = []

        def capture_raster(width, height, path_segments, move_points, delta_points, raster_key=None):
            calls.append(("build", len(path_segments)))
            editor._canvas_path_photo = object()
            editor._canvas_path_raster_key = raster_key
            return True

        def draw_cached():
            calls.append(("cached", 0))
            return True

        editor._draw_rasterized_canvas_path = capture_raster
        editor._draw_cached_canvas_path_raster = draw_cached
        editor.actions = [
            Action('move', idx * 0.01, x=10 + (idx % 120), y=20 + (idx % 80))
            for idx in range(950)
        ]

        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)
        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)

        self.assertEqual(calls[0][0], "build")
        self.assertEqual(calls[1], ("cached", 0))

    def test_canvas_path_geometry_is_reused_when_only_view_changes(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        editor.show_path = True
        editor.show_moves = False
        editor.show_grid = False
        editor.show_clicks = True
        editor.show_holds = True
        editor.show_footage_cursor = False
        editor.focus_region_active = False
        editor.rubber_band_active = False
        editor.rubber_band_rect = None
        editor.canvas_background_mode = 'none'
        editor._footage_timestamps = []
        editor._canvas_raster_supported = lambda: True
        editor._draw_footage_cursor_marker = lambda _frame: False
        editor.draw_timeline = lambda: None
        editor.update_zoom_label = lambda: None
        raster_calls = []
        build_calls = []
        original_build_geometry = editor._build_canvas_path_geometry

        def capture_raster(width, height, path_segments, move_points, delta_points, raster_key=None):
            raster_calls.append(len(path_segments))
            editor._canvas_path_photo = object()
            editor._canvas_path_raster_key = raster_key
            return True

        def count_build_geometry(visible_rects, screen_rects):
            build_calls.append("build")
            return original_build_geometry(visible_rects, screen_rects)

        editor._draw_rasterized_canvas_path = capture_raster
        editor._build_canvas_path_geometry = count_build_geometry
        editor.actions = [
            Action('move', idx * 0.01, x=10 + (idx % 120), y=20 + (idx % 80))
            for idx in range(950)
        ]

        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)
        editor.pan_x = 30
        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)

        self.assertEqual(build_calls, ["build"])
        self.assertEqual(len(raster_calls), 2)

    def test_cached_rasterized_path_redraw_skips_per_move_geometry(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        editor.show_path = True
        editor.show_moves = False
        editor.show_grid = False
        editor.show_clicks = True
        editor.show_holds = True
        editor.show_footage_cursor = False
        editor.focus_region_active = False
        editor.rubber_band_active = False
        editor.rubber_band_rect = None
        editor.canvas_background_mode = 'none'
        editor._footage_timestamps = []
        editor._canvas_raster_supported = lambda: True
        editor._draw_footage_cursor_marker = lambda _frame: False
        editor.draw_timeline = lambda: None
        editor.update_zoom_label = lambda: None

        def capture_raster(width, height, path_segments, move_points, delta_points, raster_key=None):
            editor._canvas_path_photo = object()
            editor._canvas_path_raster_key = raster_key
            return True

        editor._draw_rasterized_canvas_path = capture_raster
        editor.actions = [
            Action('move', idx * 0.01, x=10 + (idx % 120), y=20 + (idx % 80))
            for idx in range(950)
        ]

        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)

        def fail_effective_point(*_args, **_kwargs):
            raise AssertionError("cached move-only path redraw should not recompute per-action geometry")

        editor.pan_x = 30
        editor._effective_screen_point = fail_effective_point

        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)

    def test_rasterized_moves_do_not_create_one_canvas_item_per_move(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        editor.show_path = True
        editor.show_moves = True
        editor.show_grid = False
        editor.show_clicks = True
        editor.show_holds = True
        editor.show_footage_cursor = False
        editor.focus_region_active = False
        editor.rubber_band_active = False
        editor.rubber_band_rect = None
        editor.canvas_background_mode = 'none'
        editor._footage_timestamps = []
        editor._canvas_raster_supported = lambda: True
        editor._draw_footage_cursor_marker = lambda _frame: False
        editor.draw_timeline = lambda: None
        editor.update_zoom_label = lambda: None

        def capture_raster(width, height, path_segments, move_points, delta_points, raster_key=None):
            editor._canvas_path_photo = object()
            editor._canvas_path_raster_key = raster_key
            return True

        editor._draw_rasterized_canvas_path = capture_raster
        editor.actions = [
            Action('move', idx * 0.01, x=10 + idx * 20, y=20)
            for idx in range(950)
        ]

        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)

        self.assertEqual(editor.move_items, {})
        self.assertLess(len(editor.canvas.ovals), 10)

    def test_raster_failure_falls_back_to_visible_move_items(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.draw_path = types.MethodType(VisualMacroMaker.draw_path, editor)
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        editor.show_path = True
        editor.show_moves = True
        editor.show_grid = False
        editor.show_clicks = True
        editor.show_holds = True
        editor.show_footage_cursor = False
        editor.focus_region_active = False
        editor.rubber_band_active = False
        editor.rubber_band_rect = None
        editor.canvas_background_mode = 'none'
        editor._footage_timestamps = []
        editor._canvas_raster_supported = lambda: True
        editor._draw_footage_cursor_marker = lambda _frame: False
        editor._get_screen_boundary_rects = lambda *_args, **_kwargs: [(0, 0, 2000, 1000)]
        editor.draw_timeline = lambda: None
        editor.update_zoom_label = lambda: None
        editor._draw_rasterized_canvas_path = lambda *_args, **_kwargs: False
        editor.actions = [
            Action('move', idx * 0.01, x=10 + idx, y=20)
            for idx in range(950)
        ]

        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)

        self.assertTrue(editor.move_items)
        self.assertIsNotNone(getattr(editor, '_canvas_raster_path_disabled_key', None))

    def test_raster_failure_fallback_keeps_retained_canvas_items_visible(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.draw_path = types.MethodType(VisualMacroMaker.draw_path, editor)
        editor.canvas = _TraceCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        editor.show_path = True
        editor.show_moves = True
        editor.show_grid = False
        editor.show_clicks = True
        editor.show_holds = True
        editor.show_footage_cursor = False
        editor.focus_region_active = False
        editor.rubber_band_active = False
        editor.rubber_band_rect = None
        editor.canvas_background_mode = 'none'
        editor._footage_timestamps = []
        editor._canvas_raster_supported = lambda: True
        editor._draw_footage_cursor_marker = lambda _frame: False
        editor._get_screen_boundary_rects = lambda *_args, **_kwargs: [(0, 0, 2000, 1000)]
        editor.draw_timeline = lambda: None
        editor.update_zoom_label = lambda: None
        editor._draw_rasterized_canvas_path = lambda *_args, **_kwargs: False
        editor.actions = [
            Action('move', idx * 0.01, x=10 + idx, y=20)
            for idx in range(950)
        ]

        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)

        move_tags = [
            item for item in editor.canvas.items.values()
            if any(tag.startswith('move_') for tag in item['tags'])
        ]
        self.assertTrue(move_tags)
        self.assertTrue(editor.move_items)
        self.assertFalse(editor.canvas.find_withtag('render_old'))

    def test_incremental_move_drag_updates_only_incident_edges(self):
        editor = _DummyEditor()
        editor.canvas = _TraceCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        editor.show_path = True
        editor.show_moves = True
        editor.selected_indices = [1]
        editor.move_items = {}
        editor.actions = [
            Action('move', 0.0, x=10, y=20),
            Action('move', 0.5, x=50, y=40),
            Action('move', 1.0, x=90, y=60),
        ]
        editor._last_canvas_drag_indices = [1]
        editor._canvas_has_rasterized_movement_layer = False
        editor._get_screen_boundary_rects = lambda *_args, **_kwargs: [(0, 0, 1000, 1000)]
        editor._valid_screen_rect = CanvasMixin._valid_screen_rect
        editor._clamp_point_to_screen_rects = CanvasMixin._clamp_point_to_screen_rects
        editor._filter_enabled_screen_rects = types.MethodType(CanvasMixin._filter_enabled_screen_rects, editor)
        editor._select_screen_boundary_rects = types.MethodType(CanvasMixin._select_screen_boundary_rects, editor)
        editor._effective_screen_point = types.MethodType(CanvasMixin._effective_screen_point, editor)
        editor._canvas_point_for_screen_point = types.MethodType(CanvasMixin._canvas_point_for_screen_point, editor)
        editor._clip_line_to_rect = CanvasMixin._clip_line_to_rect
        editor._screen_line_segments_for_screen_path = types.MethodType(CanvasMixin._screen_line_segments_for_screen_path, editor)
        editor._canvas_line_segments_for_screen_path = types.MethodType(CanvasMixin._canvas_line_segments_for_screen_path, editor)
        editor._draw_canvas_screen_path_line = types.MethodType(CanvasMixin._draw_canvas_screen_path_line, editor)
        editor._point_in_any_rect = CanvasMixin._point_in_any_rect
        editor._screen_rects_are_usable = CanvasMixin._screen_rects_are_usable

        unaffected_before = {}
        for idx, action in enumerate(editor.actions):
            x, y = action.data['x'], action.data['y']
            marker_id = editor.canvas.create_oval(
                x - 4, y - 4, x + 4, y + 4,
                tags=(f'move_{idx}', 'action_marker'),
            )
            editor.move_items[idx] = {'oval': marker_id, 'action': action}
            if idx != 1:
                unaffected_before[idx] = marker_id
        editor.canvas.create_line(10, 20, 50, 40, tags=('path', 'path_from_0', 'path_to_1'))
        editor.canvas.create_line(50, 40, 90, 60, tags=('path', 'path_from_1', 'path_to_2'))

        editor.actions[1].data['x'] = 120
        editor.actions[1].data['y'] = 140

        self.assertTrue(CanvasMixin._update_move_drag_incrementally(editor))
        self.assertTrue(editor.canvas.find_withtag('path_from_0'))
        self.assertTrue(editor.canvas.find_withtag('path_to_1'))
        self.assertTrue(editor.canvas.find_withtag('path_from_1'))
        self.assertTrue(editor.canvas.find_withtag('path_to_2'))
        for idx, marker_id in unaffected_before.items():
            self.assertIn(marker_id, editor.canvas.items)
        moved_marker_ids = editor.canvas.find_withtag('move_1')
        self.assertEqual(len(moved_marker_ids), 2)  # selection halo + marker
        self.assertEqual(editor.move_items[1]['oval'], moved_marker_ids[-1])

    def test_cursor_position_cache_tracks_timeline_document_revision(self):
        editor = _DummyEditor()
        editor._canvas_revision = 4
        editor._actions_revision = 7
        editor.actions = [
            Action('move', 0.0, x=10, y=20),
            Action('move', 1.0, x=30, y=40),
        ]
        editor._get_native_cursor_index = lambda: None

        first = CanvasMixin._get_macro_cursor_position_at(editor, 0.5)
        self.assertEqual(first, (10, 20))

        # A timeline edit changes document order/timestamps while retaining
        # the canvas layer during the drag.
        editor.actions[0].timestamp = 2.0
        editor._actions_revision += 1

        self.assertIsNone(CanvasMixin._get_macro_cursor_position_at(editor, 0.5))

    def test_native_cursor_index_rebuilds_after_timeline_revision(self):
        editor = _DummyEditor()
        editor._canvas_revision = 4
        editor._actions_revision = 7
        editor.actions = [
            Action('move', 0.0, x=10, y=20),
            Action('move', 1.0, x=30, y=40),
        ]
        editor._get_native_cursor_index = types.MethodType(CanvasMixin._get_native_cursor_index, editor)
        calls = []

        def fake_build(actions):
            calls.append(actions)
            return ([entry[0] for entry in actions], [
                (int(entry[2].get('x', -1)), int(entry[2].get('y', -1)))
                for entry in actions
            ])

        with mock.patch('linuxio.native.build_cursor_index', side_effect=fake_build):
            first = CanvasMixin._get_macro_cursor_position_at(editor, 0.25)
            self.assertEqual(first, (10, 20))
            self.assertEqual(len(calls), 1)

            editor.actions[0].timestamp = 0.5
            editor._actions_revision += 1
            second = CanvasMixin._get_macro_cursor_position_at(editor, 0.25)

        self.assertIsNone(second)
        self.assertEqual(len(calls), 2)

    def test_selected_rasterized_move_keeps_selection_overlay(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        editor.show_path = True
        editor.show_moves = True
        editor.show_grid = False
        editor.show_clicks = True
        editor.show_holds = True
        editor.show_footage_cursor = False
        editor.focus_region_active = False
        editor.rubber_band_active = False
        editor.rubber_band_rect = None
        editor.canvas_background_mode = 'none'
        editor._footage_timestamps = []
        editor._canvas_raster_supported = lambda: True
        editor._draw_footage_cursor_marker = lambda _frame: False
        editor.draw_timeline = lambda: None
        editor.update_zoom_label = lambda: None

        def capture_raster(width, height, path_segments, move_points, delta_points, raster_key=None):
            editor._canvas_path_photo = object()
            editor._canvas_path_raster_key = raster_key
            return True

        editor._draw_rasterized_canvas_path = capture_raster
        editor.actions = [
            Action('move', idx * 0.01, x=10 + idx * 20, y=20)
            for idx in range(950)
        ]
        editor.selected_indices = [5]

        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)

        self.assertIn(5, editor.move_items)
        self.assertEqual(len(editor.move_items), 1)
        self.assertGreaterEqual(len(editor.canvas.ovals), 1)

    def test_rasterized_move_hit_test_uses_cached_index(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        editor.show_path = True
        editor.show_moves = True
        editor.show_grid = False
        editor.show_clicks = True
        editor.show_holds = True
        editor.show_footage_cursor = False
        editor.focus_region_active = False
        editor.rubber_band_active = False
        editor.rubber_band_rect = None
        editor.canvas_background_mode = 'none'
        editor._footage_timestamps = []
        editor._canvas_raster_supported = lambda: True
        editor._draw_footage_cursor_marker = lambda _frame: False
        editor.draw_timeline = lambda: None
        editor.update_zoom_label = lambda: None

        def capture_raster(width, height, path_segments, move_points, delta_points, raster_key=None):
            editor._canvas_path_photo = object()
            editor._canvas_path_raster_key = raster_key
            return True

        editor._draw_rasterized_canvas_path = capture_raster
        editor.actions = [
            Action('move', idx * 0.01, x=10 + idx * 20, y=20)
            for idx in range(950)
        ]

        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)

        self.assertEqual(editor._find_canvas_action_at_point(110, 20), 5)

    def test_rasterized_move_hit_test_keeps_lod_skipped_points_selectable(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        editor.show_path = True
        editor.show_moves = True
        editor.show_grid = False
        editor.show_clicks = True
        editor.show_holds = True
        editor.show_footage_cursor = False
        editor.focus_region_active = False
        editor.rubber_band_active = False
        editor.rubber_band_rect = None
        editor.canvas_background_mode = 'none'
        editor._footage_timestamps = []
        editor._canvas_raster_supported = lambda: True
        editor._draw_footage_cursor_marker = lambda _frame: False
        editor.draw_timeline = lambda: None
        editor.update_zoom_label = lambda: None

        captured = {}

        def capture_raster(width, height, path_segments, move_points, delta_points, raster_key=None):
            captured['drawn_move_points'] = len(move_points)
            editor._canvas_path_photo = object()
            editor._canvas_path_raster_key = raster_key
            return True

        editor._draw_rasterized_canvas_path = capture_raster
        editor.actions = [
            Action('move', idx * 0.01, x=10 + idx, y=20)
            for idx in range(950)
        ]

        VisualMacroMaker.draw_path(editor, redraw_timeline=False, refresh_list=False, update_dirty=False)

        self.assertLess(captured['drawn_move_points'], 200)
        self.assertEqual(editor._find_canvas_action_at_point(15, 20), 5)

    def test_delta_fallback_geometry_tracks_view_dependent_origin(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        editor.show_path = True
        editor.show_moves = False
        editor.focus_region_active = False
        editor.actions = [
            Action('mouse_delta', idx * 0.01, dx=1, dy=0)
            for idx in range(950)
        ]
        visible_rects = [(0, 0, 1000, 1000)]
        screen_rects = [(0, 0, 1000, 1000)]

        first = editor._get_canvas_path_geometry(visible_rects, screen_rects)
        editor.pan_x = 20
        second = editor._get_canvas_path_geometry(visible_rects, screen_rects)

        self.assertIsNot(first, second)

    def test_raster_path_skips_segments_outside_canvas_view(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        raster_segments = []

        drawn = editor._draw_canvas_screen_path_line(
            (2000, 2000),
            (2100, 2100),
            color="#00FF00",
            width=2,
            tags="path",
            visible_rects=[(0, 0, 3000, 3000)],
            screen_rects=[(0, 0, 3000, 3000)],
            raster_segments=raster_segments,
        )

        self.assertFalse(drawn)
        self.assertEqual(raster_segments, [])

    def test_initial_view_recenters_when_action_bounds_are_offscreen(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=500, height=400)
        editor.zoom = 0.7513
        editor.pan_x = 138.77
        editor.pan_y = -91.99
        editor.actions = [
            Action('move', 0.0, x=604, y=323),
            Action('move', 0.1, x=936, y=412),
        ]

        self.assertEqual(editor._action_bounds_visible_ratio(editor._get_action_bounds()), 0.0)

        adjusted = editor._ensure_initial_view_contains_actions()

        self.assertTrue(adjusted)
        self.assertGreaterEqual(editor._action_bounds_visible_ratio(editor._get_action_bounds()), 0.05)

    def test_fit_view_can_zoom_out_for_wide_multi_monitor_paths(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=900, height=500)
        editor.zoom = 1.0

        adjusted = editor._fit_view_to_action_bounds((-1920, 0, 5760, 1440))

        self.assertTrue(adjusted)
        self.assertLess(editor.zoom, 0.3)
        self.assertGreaterEqual(editor.zoom, 0.05)

    def test_initial_view_waits_until_canvas_has_real_size(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=1, height=1)
        editor._initial_view_checked = False
        editor._initial_view_state_supplied = False
        editor.zoom = 0.7513
        editor.pan_x = 138.77
        editor.pan_y = -91.99
        editor.actions = [
            Action('move', 0.0, x=604, y=323),
            Action('move', 0.1, x=936, y=412),
        ]

        self.assertFalse(editor._ensure_initial_view_when_canvas_ready())
        self.assertFalse(editor._initial_view_checked)
        self.assertEqual(editor.pan_x, 138.77)
        self.assertEqual(editor.pan_y, -91.99)

        editor.canvas.width = 500
        editor.canvas.height = 400

        self.assertTrue(editor._ensure_initial_view_when_canvas_ready())
        self.assertTrue(editor._initial_view_checked)
        self.assertGreaterEqual(editor._action_bounds_visible_ratio(editor._get_action_bounds()), 0.05)

    def test_initial_view_centers_recorded_footage_source_rect(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=900, height=600)
        editor._initial_view_checked = False
        editor._initial_view_state_supplied = False
        editor.zoom = 1.0
        editor.pan_x = 0
        editor.pan_y = 0
        source_rect = (-1920, 0, -640, 720)
        editor._footage_timestamps = [0.0]
        editor.footage_frames = [{
            'timestamp': 0.0,
            'image': b'jpeg',
            'source_rect': source_rect,
        }]
        editor.actions = []

        self.assertTrue(editor._ensure_initial_view_when_canvas_ready())

        center_x = source_rect[0] + ((source_rect[2] - source_rect[0]) / 2.0)
        center_y = source_rect[1] + ((source_rect[3] - source_rect[1]) / 2.0)
        visible_center_x = (editor.canvas.winfo_width() / 2.0 - editor.pan_x) / editor.zoom
        visible_center_y = (editor.canvas.winfo_height() / 2.0 - editor.pan_y) / editor.zoom
        self.assertAlmostEqual(visible_center_x, center_x)
        self.assertAlmostEqual(visible_center_y, center_y)
        self.assertLess(editor.zoom, 1.0)

    def test_initial_view_state_keeps_saved_viewport(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=900, height=600)
        editor._initial_view_checked = False
        editor._initial_view_state_supplied = True
        editor.zoom = 0.42
        editor.pan_x = 138.77
        editor.pan_y = -91.99
        editor._footage_timestamps = [0.0]
        editor.footage_frames = [{
            'timestamp': 0.0,
            'image': b'jpeg',
            'source_rect': (-1920, 0, -640, 720),
        }]
        editor.actions = [
            Action('move', 0.0, x=-1600, y=300),
        ]

        self.assertFalse(editor._ensure_initial_view_when_canvas_ready())
        self.assertTrue(editor._initial_view_checked)
        self.assertEqual(editor.zoom, 0.42)
        self.assertEqual(editor.pan_x, 138.77)
        self.assertEqual(editor.pan_y, -91.99)

    def test_initial_view_keeps_visible_viewport(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.canvas = _DummyCanvas(width=900, height=600)
        editor.zoom = 0.7513
        editor.pan_x = 138.77
        editor.pan_y = -91.99
        editor.actions = [
            Action('move', 0.0, x=604, y=323),
            Action('move', 0.1, x=936, y=412),
        ]

        adjusted = editor._ensure_initial_view_contains_actions()

        self.assertFalse(adjusted)
        self.assertEqual(editor.pan_x, 138.77)
        self.assertEqual(editor.pan_y, -91.99)

    def test_macro_cursor_position_uses_edited_actions(self):
        editor = _bind_editor_helpers(_DummyEditor())
        delta = Action('mouse_delta', 1.0, dx=5, dy=-2)
        editor.actions = [
            Action('move', 0.0, x=10, y=20),
            delta,
            Action('move', 2.0, x=100, y=100),
        ]

        self.assertEqual(editor._get_macro_cursor_position_at(1.5), (15, 18))

        delta.data['dx'] = 20

        self.assertEqual(editor._get_macro_cursor_position_at(1.5), (30, 18))

    def test_macro_cursor_position_can_start_from_delta_metadata(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = [
            Action('mouse_delta', 1.0, dx=-4, dy=3, cursor_x=50, cursor_y=60),
        ]

        self.assertEqual(editor._get_macro_cursor_position_at(1.5), (46, 63))

    def test_canvas_multi_drag_uses_pointer_delta_not_first_selection_anchor(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = [
            Action('move', 0.0, x=10, y=10),
            Action('move', 0.1, x=100, y=100),
        ]
        editor.selected_indices = [0, 1]

        with mock.patch(
            'editors.vmm_canvas.get_monitor_rects',
            return_value=[(0, 0, 200, 200)],
        ):
            editor._start_canvas_action_drag(100, 100)
            changed = editor._apply_canvas_action_drag(105, 98)

        self.assertTrue(changed)
        self.assertEqual(editor.actions[0].data['x'], 15)
        self.assertEqual(editor.actions[0].data['y'], 8)
        self.assertEqual(editor.actions[1].data['x'], 105)
        self.assertEqual(editor.actions[1].data['y'], 98)

    def test_context_move_uses_move_delay_preset(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = []
        editor.preset_move_delay = _DummyVar(0.75)

        ActionCreationMixin.add_move_at(editor, 10, 20)

        self.assertEqual(len(editor.actions), 1)
        self.assertEqual(editor.actions[0].type, 'move')
        self.assertAlmostEqual(editor.actions[0].timestamp, 0.75)

    def test_context_scroll_uses_scroll_presets(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = []
        editor.preset_scroll_delay = _DummyVar(1.25)
        editor.preset_scroll_amount = _DummyVar(240)

        ActionCreationMixin.add_scroll_at(editor, 10, 20)

        self.assertEqual(len(editor.actions), 1)
        self.assertEqual(editor.actions[0].type, 'scroll')
        self.assertAlmostEqual(editor.actions[0].timestamp, 1.25)
        self.assertEqual(editor.actions[0].data['dy'], 240)

    def test_refresh_properties_panel_routes_single_selection_to_show_properties(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.selected_indices = [0]

        editor.refresh_properties_panel()

        self.assertEqual(editor.last_shown_idx, 0)

    def test_preferred_insert_uses_max_timestamp_not_last_list_item(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = [
            Action('move', 10.0, x=10, y=10),
            Action('move', 0.0, x=20, y=20),
        ]

        self.assertEqual(editor._preferred_insert_timestamp(0.5), 10.5)

    def test_selected_action_overrides_stale_timeline_context_for_insert(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = [
            Action('move', 10.0, x=10, y=10),
            Action('move', 0.0, x=20, y=20),
        ]
        editor.selected_indices = [0]
        editor.timeline_context_time = 0.0
        editor._timeline_context_active = True

        self.assertEqual(editor._preferred_insert_timestamp(0.5, prefer_timeline_context=True), 10.5)

    def test_insert_actions_sorts_selects_and_clears_context(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = [
            Action('move', 10.0, x=10, y=10),
            Action('move', 0.0, x=20, y=20),
        ]
        editor.timeline_context_time = 0.0
        editor._timeline_context_active = True
        new_action = Action('press', 10.5, key='a')

        inserted = editor._insert_actions_at_timestamp([new_action])

        self.assertEqual([action.timestamp for action in editor.actions], [0.0, 10.0, 10.5])
        self.assertEqual(inserted, [2])
        self.assertEqual(editor.selected_indices, [2])
        self.assertFalse(editor._timeline_context_active)
        self.assertEqual(editor.range_visible_calls[-1], (10.5, 10.5, False))

    def test_set_action_timestamp_edits_absolute_time_and_clamps_negative(self):
        editor = _bind_editor_helpers(_DummyEditor())
        target = Action('press', 10.0, key='a')
        editor.actions = [
            target,
            Action('move', 2.0, x=20, y=20),
        ]

        editor._set_action_timestamp(target, -5.0)

        self.assertEqual(target.timestamp, 0.0)
        self.assertEqual(editor.actions[0], target)
        self.assertEqual(editor.selected_indices, [0])

    def test_paste_here_accepts_timeline_context_and_preserves_offsets(self):
        editor = _bind_editor_helpers(_DummyEditor())
        editor.actions = [Action('move', 10.0, x=10, y=20)]
        editor.clipboard = [
            Action('press', 3.0, key='a'),
            Action('key_release', 3.2, key='a'),
        ]
        editor.timeline_context_time = 5.0
        editor._timeline_context_active = True

        with mock.patch('editors.visual_macro_maker.messagebox.showinfo'):
            editor.paste(prefer_timeline_context=True)

        pasted = editor.actions[:2]
        self.assertEqual([action.type for action in pasted], ['press', 'key_release'])
        self.assertEqual([action.timestamp for action in pasted], [5.0, 5.2])
        self.assertFalse(editor._timeline_context_active)

    def test_move_up_preserves_properties_scroll_position(self):
        editor = _DummyEditor()
        first = Action('move', 0.0, x=10, y=10)
        second = Action('move', 1.0, x=20, y=20)
        editor.actions = [first, second]
        editor.selected_indices = [1]
        shown = []
        editor.show_properties = lambda idx, reset_scroll=True: shown.append((idx, reset_scroll))

        ActionCreationMixin.move_up(editor)

        self.assertEqual(editor.actions, [second, first])
        self.assertEqual(editor.selected_indices, [0])
        self.assertEqual(shown, [(0, False)])
        self.assertEqual(len(editor.history), 1)

    def test_move_down_preserves_properties_scroll_position(self):
        editor = _DummyEditor()
        first = Action('move', 0.0, x=10, y=10)
        second = Action('move', 1.0, x=20, y=20)
        editor.actions = [first, second]
        editor.selected_indices = [0]
        shown = []
        editor.show_properties = lambda idx, reset_scroll=True: shown.append((idx, reset_scroll))

        ActionCreationMixin.move_down(editor)

        self.assertEqual(editor.actions, [second, first])
        self.assertEqual(editor.selected_indices, [1])
        self.assertEqual(shown, [(1, False)])
        self.assertEqual(len(editor.history), 1)


if __name__ == '__main__':
    unittest.main()
