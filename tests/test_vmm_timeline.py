import unittest

from core.action import Action
from editors.vmm_timeline import TimelineMixin


class _DummyTimelineCanvas:
    def winfo_width(self):
        return 100

    def winfo_height(self):
        return 100


class _TimelineDragEvent:
    def __init__(self, x):
        self.x = x
        self.y = 35


class _DragTimeline(TimelineMixin):
    def __init__(self, actions, drag_idx):
        self.actions = actions
        self.timeline_canvas = _DummyTimelineCanvas()
        self.timeline_dragging = True
        self.timeline_drag_idx = drag_idx
        self.timeline_drag_frozen_max_time = None
        self.timeline_zoom = 1.0
        self.timeline_offset = 0.0
        self.timeline_ruler_dragging = False
        self.timeline_ruler_drag_start = None
        self.timeline_selecting = False
        self.timeline_focus_selecting = False
        self.selected_indices = []
        self.saved_history = False
        self.draw_count = 0

    def save_history(self):
        self.saved_history = True

    def draw_timeline(self):
        self.draw_count += 1


class _HelperTimeline(TimelineMixin):
    def __init__(self, actions):
        self.actions = actions
        self._actions_revision = 0
        self.timeline_show_clicks = True
        self.timeline_show_keys = True
        self.timeline_show_moves = True
        self.timeline_show_images = True
        self.timeline_show_flow = True


class TimelineHelperTests(unittest.TestCase):
    def test_footage_time_label_uses_current_over_total(self):
        label = TimelineMixin._format_footage_scrub_time_label(None, 3.456, 12.0)

        self.assertEqual(label, "3.46s / 12.00s")

    def test_footage_time_label_clamps_current_to_total(self):
        label = TimelineMixin._format_footage_scrub_time_label(None, 20.0, 12.0)

        self.assertEqual(label, "12.00s / 12.00s")

    def test_footage_scrub_x_to_time_clamps_to_real_total_not_view_end(self):
        viewport = {
            "left_px": 0,
            "track_width": 100,
            "view_start": 0.0,
            "visible_duration": 30.0,
            "total_time": 12.0,
        }

        scrub_time = TimelineMixin._footage_scrub_x_to_time(None, 100, viewport)

        self.assertEqual(scrub_time, 12.0)

    def test_timeline_click_filter_hides_click_and_release(self):
        editor = type("DummyTimeline", (), {
            "timeline_show_clicks": False,
            "timeline_show_keys": True,
            "timeline_show_moves": True,
            "timeline_show_images": True,
            "timeline_show_flow": True,
        })()

        self.assertFalse(TimelineMixin._timeline_action_type_visible(editor, Action('click', 0.0, x=1, y=1)))
        self.assertFalse(TimelineMixin._timeline_action_type_visible(editor, Action('release', 0.1, x=1, y=1)))
        self.assertTrue(TimelineMixin._timeline_action_type_visible(editor, Action('press', 0.2, key='a')))

    def test_timeline_move_filter_hides_moves_deltas_and_scroll(self):
        editor = type("DummyTimeline", (), {
            "timeline_show_clicks": True,
            "timeline_show_keys": True,
            "timeline_show_moves": False,
            "timeline_show_images": True,
            "timeline_show_flow": True,
        })()

        self.assertFalse(TimelineMixin._timeline_action_type_visible(editor, Action('move', 0.0, x=1, y=1)))
        self.assertFalse(TimelineMixin._timeline_action_type_visible(editor, Action('mouse_delta', 0.1, dx=1, dy=1)))
        self.assertFalse(TimelineMixin._timeline_action_type_visible(editor, Action('scroll', 0.2, x=1, y=1, dx=0, dy=-1)))

    def test_key_icon_font_size_is_slightly_smaller(self):
        self.assertEqual(TimelineMixin._timeline_key_icon_font_size('A'), 6)
        self.assertEqual(TimelineMixin._timeline_key_icon_font_size('F12'), 5)

    def test_visible_action_index_keeps_original_draw_order(self):
        editor = _HelperTimeline([
            Action('click', 5.0, x=1, y=1),
            Action('click', 1.0, x=1, y=1),
            Action('press', 3.0, key='a'),
            Action('move', 2.0, x=2, y=2),
        ])
        viewport = {"view_start": 1.5, "view_end": 3.5}

        indices = editor._timeline_visible_action_indices(viewport)

        self.assertEqual(indices, [2, 3])

    def test_timeline_counts_cache_respects_visibility_flags(self):
        editor = _HelperTimeline([
            Action('click', 0.0, x=1, y=1),
            Action('release', 0.1, x=1, y=1),
            Action('press', 0.2, key='a'),
            Action('move', 0.3, x=2, y=2),
            Action('mouse_delta', 0.4, dx=1, dy=1),
        ])

        self.assertEqual(editor._timeline_get_action_counts(), (4, 2, 4))

        editor.timeline_show_moves = False

        self.assertEqual(editor._timeline_get_action_counts(), (3, 0, 4))

    def test_compact_render_plan_clusters_movement_without_drawing_each_move(self):
        editor = _HelperTimeline([
            Action('move', 1.0, x=1, y=1),
            Action('mouse_delta', 1.1, dx=1, dy=1),
            Action('click', 1.2, x=1, y=1),
            Action('move', 1.3, x=2, y=2),
        ])
        viewport = {
            "left_px": 0,
            "track_width": 100,
            "view_start": 0.0,
            "view_end": 2.0,
            "visible_duration": 2.0,
        }

        plan = editor._timeline_get_render_plan(viewport, aggregate_movement=True)
        cached_plan = editor._timeline_get_render_plan(viewport, aggregate_movement=True)
        move_count = sum(bucket['move'] for bucket in plan["movement_bins"].values())
        delta_count = sum(bucket['mouse_delta'] for bucket in plan["movement_bins"].values())

        self.assertIs(plan, cached_plan)
        self.assertEqual(plan["indices"], [2])
        self.assertEqual(move_count, 2)
        self.assertEqual(delta_count, 1)

    def test_timeline_cache_invalidation_handles_mid_edit_timestamp_changes(self):
        editor = _HelperTimeline([Action('click', 1.0, x=1, y=1)])
        viewport = {"view_start": 0.0, "view_end": 2.0}

        self.assertEqual(editor._timeline_visible_action_indices(viewport), [0])

        editor.actions[0].timestamp = 5.0
        editor._invalidate_timeline_render_cache()

        self.assertEqual(editor._timeline_visible_action_indices(viewport), [])

    def test_timeline_cache_key_tracks_document_revision_during_drag(self):
        editor = _HelperTimeline([Action('click', 1.0, x=1, y=1)])
        editor._timeline_revision = 3
        editor._actions_revision = 8

        first_key = editor._timeline_action_cache_key()
        editor._actions_revision += 1

        self.assertNotEqual(first_key, editor._timeline_action_cache_key())

    def test_dragging_click_keeps_internal_movement_timestamps(self):
        editor = _DragTimeline([
            Action('click', 1.0, x=1, y=1, button='left'),
            Action('move', 1.5, x=2, y=2),
            Action('mouse_delta', 1.75, dx=3, dy=4),
            Action('release', 2.0, x=3, y=3, button='left'),
        ], drag_idx=0)

        editor.timeline_drag(_TimelineDragEvent(54))

        self.assertAlmostEqual(editor.actions[0].timestamp, 1.2)
        self.assertAlmostEqual(editor.actions[1].timestamp, 1.5)
        self.assertAlmostEqual(editor.actions[2].timestamp, 1.75)
        self.assertAlmostEqual(editor.actions[3].timestamp, 2.0)

    def test_dragging_release_keeps_internal_movement_timestamps(self):
        editor = _DragTimeline([
            Action('click', 1.0, x=1, y=1, button='left'),
            Action('move', 1.5, x=2, y=2),
            Action('mouse_delta', 1.75, dx=3, dy=4),
            Action('release', 2.0, x=3, y=3, button='left'),
        ], drag_idx=3)

        editor.timeline_drag(_TimelineDragEvent(66))

        self.assertAlmostEqual(editor.actions[0].timestamp, 0.8)
        self.assertAlmostEqual(editor.actions[1].timestamp, 1.5)
        self.assertAlmostEqual(editor.actions[2].timestamp, 1.75)
        self.assertAlmostEqual(editor.actions[3].timestamp, 1.8)


if __name__ == '__main__':
    unittest.main()
