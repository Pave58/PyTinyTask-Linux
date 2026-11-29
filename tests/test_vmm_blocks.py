"""Tests for Scratch-style block layout, hit-testing, culling, and live highlight."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.blocks import BlockNode  # noqa: E402
from editors.vmm_blocks import (  # noqa: E402
    BlocksWorkspaceMixin,
    C_FOOTER_H,
    compute_block_layout,
    find_block_by_id,
    find_parent_template,
    format_block_title,
    hit_test_block,
    inherit_parent_template,
    resolve_drop_action,
    visible_block_rects,
)


class BlocksWorkspaceTests(unittest.TestCase):
    def test_nested_c_block_layout_and_hit_testing(self):
        inner = BlockNode(kind="click_vision", params={"template_path": "templates/ok.png"})
        else_blk = BlockNode(kind="wait", params={"seconds": 0.5})
        outer = BlockNode(
            kind="if_vision",
            params={"template_path": "templates/ok.png", "confidence": 0.9},
            children=[inner],
            else_children=[else_blk],
        )

        rects, total_h = compute_block_layout([outer], base_width=440)
        self.assertEqual(len(rects), 3)
        self.assertGreater(total_h, 120)

        inner_rect = next(r for r in rects if r.block_id == inner.id)
        hit = hit_test_block(rects, inner_rect.x + 10, inner_rect.y + 10)
        self.assertIsNotNone(hit)
        self.assertEqual(hit.block_id, inner.id)

        outer_rect = next(r for r in rects if r.block_id == outer.id)
        hit_header = hit_test_block(rects, outer_rect.x + 10, outer_rect.y + 10)
        self.assertEqual(hit_header.block_id, outer.id)

    def test_virtualized_culling_filters_offscreen_blocks(self):
        nodes = [BlockNode(kind="wait", params={"seconds": 0.1}) for _ in range(200)]
        rects, _ = compute_block_layout(nodes)
        vis = visible_block_rects(rects, 0, 300)
        self.assertLess(len(vis), 15)
        self.assertGreater(len(vis), 4)

    def test_find_block_and_live_highlight_action_mapping(self):
        child = BlockNode(kind="key_press", params={"key": "a"})
        root = BlockNode(kind="repeat_times", params={"count": 2}, children=[child])

        found = find_block_by_id([root], child.id)
        self.assertIsNotNone(found)
        self.assertIs(found[2], child)
        self.assertIn("a", format_block_title(child))

        ws = BlocksWorkspaceMixin()
        ws._init_blocks_state()
        ws.blocks = [root]
        ws._block_ranges = {child.id: (2, 3)}
        ws.highlight_action_index(2, status="running", detail="95%")
        self.assertEqual(ws._block_status[child.id], ("running", "95%"))

    def test_parent_image_inheritance_and_else_slot_insertion(self):
        ws = BlocksWorkspaceMixin()
        ws._init_blocks_state()
        if_node = BlockNode(kind="if_vision", params={"template_path": "templates/parent.png"})
        ws.blocks = [if_node]

        # Clicking the empty ELSE slot targets else_children and inherits parent.png
        ws._selected_slot = (if_node.id, "else")
        ws._insert_palette_block("click_vision", {"confidence": 0.88})
        self.assertEqual(len(if_node.else_children), 1)
        self.assertEqual(if_node.else_children[0].params["template_path"], "templates/parent.png")

        # Existing child image is never overwritten by parent inheritance
        custom = BlockNode(kind="click_vision", params={"template_path": "templates/custom.png"})
        inherit_parent_template(custom, "templates/parent.png")
        self.assertEqual(custom.params["template_path"], "templates/custom.png")
        self.assertEqual(find_parent_template(ws.blocks, if_node.else_children[0].id), "templates/parent.png")

    def test_drag_child_out_to_root_below_parent_and_footer(self):
        ws = BlocksWorkspaceMixin()
        ws._init_blocks_state()
        child = BlockNode(kind="wait", params={"seconds": 0.2})
        parent = BlockNode(kind="if_vision", params={"template_path": "templates/a.png"}, children=[child])
        ws.blocks = [parent]
        rects, _ = compute_block_layout(ws.blocks)
        parent_rect = next(r for r in rects if r.block_id == parent.id)

        # 1) Drop in empty space below parent -> moves to root_bottom outside parent
        decision = resolve_drop_action(ws.blocks, rects, child.id, parent_rect.x + 20, parent_rect.y + parent_rect.height + 40)
        self.assertIsNotNone(decision)
        self.assertEqual(decision.kind, "root_bottom")
        ws._apply_drop_decision(child.id, decision)
        self.assertEqual([b.id for b in ws.blocks], [parent.id, child.id])
        self.assertEqual(parent.children, [])

        # 2) Put child back inside parent, then drop on parent's bottom footer -> moves outside after parent
        parent.children.append(ws.blocks.pop(1))
        rects, _ = compute_block_layout(ws.blocks)
        parent_rect = next(r for r in rects if r.block_id == parent.id)
        footer_y = parent_rect.y + parent_rect.height - max(1, C_FOOTER_H // 2)
        footer_decision = resolve_drop_action(ws.blocks, rects, child.id, parent_rect.x + 20, footer_y)
        self.assertIsNotNone(footer_decision)
        self.assertEqual(footer_decision.kind, "after")
        ws._apply_drop_decision(child.id, footer_decision)
        self.assertEqual([b.id for b in ws.blocks], [parent.id, child.id])
        self.assertEqual(parent.children, [])

        # 3) Parent cannot be dropped inside itself
        self.assertIsNone(resolve_drop_action(ws.blocks, rects, parent.id, parent_rect.x + 20, parent_rect.y + 10))

    def test_adding_block_from_preview_preserves_existing_macro_actions(self):
        from core.action import Action
        ws = BlocksWorkspaceMixin()
        ws._init_blocks_state()
        ws.actions = [
            Action("move", 0.0, x=10, y=10),
            Action("click", 0.1, x=10, y=10, button="left"),
        ]
        ws.view_toolbar_mode = "preview"
        switched = []
        ws._set_view_toolbar_mode = lambda mode: switched.append(mode)

        ws.add_vision_block_from_capture("if_vision", "templates/btn.png")

        self.assertEqual([b.kind for b in ws.blocks], ["recorded_group", "if_vision"])
        self.assertEqual(len(ws.actions), 3)
        self.assertEqual(switched, ["blocks"])

    def test_convert_selection_to_block_from_timeline(self):
        from core.action import Action
        ws = BlocksWorkspaceMixin()
        ws._init_blocks_state()
        ws.actions = [
            Action("move", 0.0, x=1, y=1),
            Action("click", 0.1, x=2, y=2, button="left"),
            Action("press", 0.2, key="a"),
        ]
        ws.selected_indices = [1]
        switched = []
        ws._set_view_toolbar_mode = lambda mode: switched.append(mode)

        ws.convert_selection_to_block()

        self.assertEqual(len(ws.blocks), 3)
        self.assertFalse(ws._blocks_dirty)
        self.assertIn("Selected group", ws.blocks[1].label)
        self.assertEqual(switched, ["blocks"])
        self.assertEqual(len(ws.actions), 3)

    def test_delete_and_duplicate_keyboard_handlers_respect_entry_focus(self):
        ws = BlocksWorkspaceMixin()
        ws._init_blocks_state()
        b1 = BlockNode(kind="wait", params={"seconds": 0.5})
        ws.blocks = [b1]
        ws._selected_block_id = b1.id

        # Typing in Entry must not delete the block
        ws._is_typing_in_entry = lambda: True
        ws._handle_blocks_delete_key()
        self.assertEqual(len(ws.blocks), 1)

    def test_timeline_vision_meta_and_tooltip_extracts_nested_targets(self):
        from core.action import Action
        from editors.vmm_timeline import TimelineMixin

        act = Action(
            "vision_if", 1.25,
            target={"template_path": "templates/play.png", "confidence": 0.91},
            image_targets=[
                {"template_path": "templates/play.png", "confidence": 0.91},
                {"template_path": "templates/ready.png", "confidence": 0.84},
            ],
            image_logic="all",
            condition="visible",
        )
        name, conf, extra_count, logic_op = TimelineMixin._vision_action_meta(act)
        self.assertEqual(name, "play.png")
        self.assertAlmostEqual(conf, 0.91)
        self.assertEqual(extra_count, 1)
        self.assertEqual(logic_op, "AND")

        dummy = TimelineMixin()
        tip = dummy._vision_timeline_tooltip(act)
        self.assertIn("play.png (AND +1)", tip)
        self.assertIn("91%", tip)

    def test_internal_blk_labels_are_hidden_from_timeline(self):
        from core.action import Action
        from editors.vmm_timeline import TimelineMixin

        dummy = TimelineMixin()
        self.assertFalse(dummy._timeline_action_type_visible(Action("label", 0.0, label_name="__blk_wait_1")))
        self.assertTrue(dummy._timeline_action_type_visible(Action("label", 0.0, label_name="user_marker")))

    def test_timeline_block_spans_and_hitbox_selection(self):
        from core.action import Action
        from editors.vmm_timeline import TimelineMixin

        dummy = TimelineMixin()
        b1 = BlockNode(kind="recorded_group", params={"actions": [
            Action("move", 0.0, x=10, y=10).to_dict(),
            Action("click", 0.2, x=10, y=10, button="left").to_dict(),
        ]})
        b2 = BlockNode(kind="if_vision", params={"template_path": "templates/ok.png"}, children=[
            BlockNode(kind="key_press", params={"key": "a"}),
        ])
        from core.blocks import compile_blocks_to_actions
        actions, ranges = compile_blocks_to_actions([b1, b2], return_ranges=True)
        dummy.actions = actions
        dummy.blocks = [b1, b2]
        dummy._block_ranges = ranges

        spans = dummy._compute_readonly_block_spans()
        self.assertEqual(len(spans), 2)
        self.assertEqual((spans[0][1], spans[0][2]), (0, 1))
        self.assertEqual(spans[1][0].id, b2.id)

        dummy._timeline_block_hitboxes = [(40, 14, 120, 22, b2.id, 2, 4)]
        self.assertEqual(dummy._hit_timeline_block_span(80, 18), (b2.id, 2, 4))
        self.assertIsNone(dummy._hit_timeline_block_span(80, 8))

    def test_timeline_reorder_invalidates_stale_block_spans(self):
        from core.action import Action
        from core.blocks import blocks_from_actions
        from editors.visual_macro_maker import VisualMacroMaker
        from editors.vmm_timeline import TimelineMixin

        dummy = TimelineMixin()
        dummy._clamp_timestamp_value = lambda v: max(0.0, float(v))
        dummy._get_selected_action_refs = lambda: []
        dummy.timeline_context_time = None
        dummy.view_toolbar_mode = "timeline"

        a_move = Action("move", 0.0, x=10, y=10)
        a_if = Action("vision_if", 0.5, target={"template_path": "templates/a.png"})
        dummy.actions = [a_move, a_if]
        dummy.blocks = blocks_from_actions(dummy.actions)
        dummy._block_ranges = {dummy.blocks[0].id: (0, 0), dummy.blocks[1].id: (1, 1)}
        dummy._blocks_dirty = False

        # Simulate dragging a_if earlier than a_move on the Timeline
        a_if.timestamp = 0.0
        a_move.timestamp = 0.5
        VisualMacroMaker._sort_actions_by_timestamp(dummy, [])

        self.assertTrue(dummy._blocks_dirty)
        self.assertIsNone(dummy._block_ranges)
        spans = dummy._compute_readonly_block_spans()
        self.assertEqual(spans[0][0].kind, "if_vision")
        self.assertEqual((spans[0][1], spans[0][2]), (0, 0))
        self.assertEqual(spans[1][0].kind, "recorded_group")
        self.assertEqual((spans[1][1], spans[1][2]), (1, 1))

    def test_timeline_image_and_actions_use_non_overlapping_lanes(self):
        from core.action import Action
        from editors.vmm_timeline import TimelineMixin

        dummy = TimelineMixin()
        y_img = dummy._timeline_action_hit_center_y(Action("vision_if", 0.0, target={"template_path": "templates/a.png"}), 72)
        y_clk = dummy._timeline_action_hit_center_y(Action("click", 0.0, x=1, y=1, button="left"), 72)
        y_rel = dummy._timeline_action_hit_center_y(Action("release", 0.0, x=1, y=1, button="left"), 72)
        self.assertEqual((y_img, y_clk, y_rel), (29, 47, 59))
        self.assertGreaterEqual(y_clk - y_img, 16)

    def test_cleanup_unused_session_templates_removes_only_discarded_images(self):
        import tempfile
        ws = BlocksWorkspaceMixin()
        ws._init_blocks_state()
        with tempfile.TemporaryDirectory() as tmp:
            kept = os.path.join(tmp, "template_unused_991.png")
            discarded = os.path.join(tmp, "template_unused_992.png")
            preexisting = os.path.join(tmp, "template_unused_990.png")
            for path in (kept, discarded, preexisting):
                with open(path, "wb") as fh:
                    fh.write(b"png")

            ws._record_session_template("templates/template_unused_991.png")
            ws._record_session_template("templates/template_unused_992.png")
            ws.blocks = [BlockNode(kind="if_vision", params={"template_path": "templates/template_unused_991.png"})]

            removed = ws._cleanup_unused_session_templates(include_current_doc=True, templates_dir=tmp)
            self.assertEqual(removed, 1)
            self.assertTrue(os.path.isfile(kept))
            self.assertFalse(os.path.isfile(discarded))
            self.assertTrue(os.path.isfile(preexisting))

            # Discarding unsaved changes removes remaining session-created image, never preexisting
            removed_discard = ws._cleanup_unused_session_templates(include_current_doc=False, templates_dir=tmp)
            self.assertEqual(removed_discard, 1)
            self.assertFalse(os.path.isfile(kept))
            self.assertTrue(os.path.isfile(preexisting))

        # Outside Entry: duplicate then delete
        ws._is_typing_in_entry = lambda: False
        ws._handle_blocks_duplicate_key()
        self.assertEqual(len(ws.blocks), 2)
        ws._handle_blocks_delete_key()
        self.assertEqual(len(ws.blocks), 1)

    def test_timeline_vision_meta_and_tooltip_extracts_nested_targets(self):
        from core.action import Action
        from editors.vmm_timeline import TimelineMixin

        act = Action(
            "vision_if", 1.25,
            target={"template_path": "templates/play.png", "confidence": 0.91},
            image_targets=[
                {"template_path": "templates/play.png", "confidence": 0.91},
                {"template_path": "templates/ready.png", "confidence": 0.84},
            ],
            image_logic="all",
            condition="visible",
        )
        name, conf, extra_count, logic_op = TimelineMixin._vision_action_meta(act)
        self.assertEqual(name, "play.png")
        self.assertAlmostEqual(conf, 0.91)
        self.assertEqual(extra_count, 1)
        self.assertEqual(logic_op, "AND")

        dummy = TimelineMixin()
        tip = dummy._vision_timeline_tooltip(act)
        self.assertIn("play.png (AND +1)", tip)
        self.assertIn("91%", tip)

    def test_internal_blk_labels_are_hidden_from_timeline(self):
        from core.action import Action
        from editors.vmm_timeline import TimelineMixin

        dummy = TimelineMixin()
        self.assertFalse(dummy._timeline_action_type_visible(Action("label", 0.0, label_name="__blk_wait_1")))
        self.assertTrue(dummy._timeline_action_type_visible(Action("label", 0.0, label_name="user_marker")))

    def test_timeline_block_spans_and_hitbox_selection(self):
        from core.action import Action
        from editors.vmm_timeline import TimelineMixin

        dummy = TimelineMixin()
        b1 = BlockNode(kind="recorded_group", params={"actions": [
            Action("move", 0.0, x=10, y=10).to_dict(),
            Action("click", 0.2, x=10, y=10, button="left").to_dict(),
        ]})
        b2 = BlockNode(kind="if_vision", params={"template_path": "templates/ok.png"}, children=[
            BlockNode(kind="key_press", params={"key": "a"}),
        ])
        from core.blocks import compile_blocks_to_actions
        actions, ranges = compile_blocks_to_actions([b1, b2], return_ranges=True)
        dummy.actions = actions
        dummy.blocks = [b1, b2]
        dummy._block_ranges = ranges

        spans = dummy._compute_readonly_block_spans()
        self.assertEqual(len(spans), 2)
        self.assertEqual((spans[0][1], spans[0][2]), (0, 1))
        self.assertEqual(spans[1][0].id, b2.id)

        dummy._timeline_block_hitboxes = [(40, 14, 120, 22, b2.id, 2, 4)]
        self.assertEqual(dummy._hit_timeline_block_span(80, 18), (b2.id, 2, 4))
        self.assertIsNone(dummy._hit_timeline_block_span(80, 8))

    def test_timeline_reorder_invalidates_stale_block_spans(self):
        from core.action import Action
        from core.blocks import blocks_from_actions
        from editors.visual_macro_maker import VisualMacroMaker
        from editors.vmm_timeline import TimelineMixin

        dummy = TimelineMixin()
        dummy._clamp_timestamp_value = lambda v: max(0.0, float(v))
        dummy._get_selected_action_refs = lambda: []
        dummy.timeline_context_time = None
        dummy.view_toolbar_mode = "timeline"

        a_move = Action("move", 0.0, x=10, y=10)
        a_if = Action("vision_if", 0.5, target={"template_path": "templates/a.png"})
        dummy.actions = [a_move, a_if]
        dummy.blocks = blocks_from_actions(dummy.actions)
        dummy._block_ranges = {dummy.blocks[0].id: (0, 0), dummy.blocks[1].id: (1, 1)}
        dummy._blocks_dirty = False

        # Simulate dragging a_if earlier than a_move on the Timeline
        a_if.timestamp = 0.0
        a_move.timestamp = 0.5
        VisualMacroMaker._sort_actions_by_timestamp(dummy, [])

        self.assertTrue(dummy._blocks_dirty)
        self.assertIsNone(dummy._block_ranges)
        spans = dummy._compute_readonly_block_spans()
        self.assertEqual(spans[0][0].kind, "if_vision")
        self.assertEqual((spans[0][1], spans[0][2]), (0, 0))
        self.assertEqual(spans[1][0].kind, "recorded_group")
        self.assertEqual((spans[1][1], spans[1][2]), (1, 1))

    def test_timeline_image_and_actions_use_non_overlapping_lanes(self):
        from core.action import Action
        from editors.vmm_timeline import TimelineMixin

        dummy = TimelineMixin()
        y_img = dummy._timeline_action_hit_center_y(Action("vision_if", 0.0, target={"template_path": "templates/a.png"}), 72)
        y_clk = dummy._timeline_action_hit_center_y(Action("click", 0.0, x=1, y=1, button="left"), 72)
        y_rel = dummy._timeline_action_hit_center_y(Action("release", 0.0, x=1, y=1, button="left"), 72)
        self.assertEqual((y_img, y_clk, y_rel), (29, 47, 59))
        self.assertGreaterEqual(y_clk - y_img, 16)

    def test_cleanup_unused_session_templates_removes_only_discarded_images(self):
        import tempfile
        ws = BlocksWorkspaceMixin()
        ws._init_blocks_state()
        with tempfile.TemporaryDirectory() as tmp:
            kept = os.path.join(tmp, "template_unused_991.png")
            discarded = os.path.join(tmp, "template_unused_992.png")
            preexisting = os.path.join(tmp, "template_unused_990.png")
            for path in (kept, discarded, preexisting):
                with open(path, "wb") as fh:
                    fh.write(b"png")

            ws._record_session_template("templates/template_unused_991.png")
            ws._record_session_template("templates/template_unused_992.png")
            ws.blocks = [BlockNode(kind="if_vision", params={"template_path": "templates/template_unused_991.png"})]

            removed = ws._cleanup_unused_session_templates(include_current_doc=True, templates_dir=tmp)
            self.assertEqual(removed, 1)
            self.assertTrue(os.path.isfile(kept))
            self.assertFalse(os.path.isfile(discarded))
            self.assertTrue(os.path.isfile(preexisting))

            # Discarding unsaved changes removes remaining session-created image, never preexisting
            removed_discard = ws._cleanup_unused_session_templates(include_current_doc=False, templates_dir=tmp)
            self.assertEqual(removed_discard, 1)
            self.assertFalse(os.path.isfile(kept))
            self.assertTrue(os.path.isfile(preexisting))

    def test_timeline_band_metrics_and_movement_hitbox_match(self):
        from core.action import Action
        from editors.vmm_timeline import TimelineMixin

        dummy = TimelineMixin()
        metrics = dummy._timeline_band_metrics(180)
        self.assertGreater(metrics["movement_y"], metrics["lane_divider_y"])
        self.assertLess(metrics["movement_y"], metrics["select_zone_y"])
        y_move = dummy._timeline_action_hit_center_y(
            Action("move", 0.0, x=10, y=10),
            metrics["lane_divider_y"],
            movement_y=metrics["movement_y"],
        )
        self.assertEqual(y_move, metrics["movement_y"])

    def test_commit_blocks_change_updates_timeline_immediately_in_blocks_mode(self):
        ws = BlocksWorkspaceMixin()
        ws._init_blocks_state()
        ws.view_toolbar_mode = "blocks"
        ws._blocks_dirty = True
        ws._timeline_block_spans_cache = (1, [])
        calls = []
        ws.draw_timeline = lambda: calls.append("timeline")
        ws._invalidate_timeline_render_cache = lambda: calls.append("invalidate")
        ws._render_blocks_canvas = lambda: None
        ws._render_block_inspector = lambda: None
        ws._refresh_inspector_title = lambda: None
        ws.blocks = [BlockNode(kind="wait", params={"seconds": 0.5})]

        ws._commit_blocks_change(rebuild_inspector=False)
        self.assertFalse(ws._blocks_dirty)
        self.assertIsNone(ws._timeline_block_spans_cache)
        self.assertIn("invalidate", calls)
        self.assertIn("timeline", calls)

    def test_cleanup_unused_session_templates_ignores_dirty_blocks(self):
        import tempfile
        ws = BlocksWorkspaceMixin()
        ws._init_blocks_state()
        with tempfile.TemporaryDirectory() as tmp:
            stale = os.path.join(tmp, "template_unused_993.png")
            with open(stale, "wb") as fh:
                fh.write(b"png")
            ws._record_session_template("templates/template_unused_993.png")
            ws.blocks = [BlockNode(kind="if_vision", params={"template_path": "templates/template_unused_993.png"})]
            ws.actions = []
            ws._blocks_dirty = True

            removed = ws._cleanup_unused_session_templates(include_current_doc=True, templates_dir=tmp)
            self.assertEqual(removed, 1)
            self.assertFalse(os.path.isfile(stale))


class TestConfidenceInheritance(unittest.TestCase):
    """Regression tests for parent-confidence inheritance when inserting child blocks."""

    def test_insert_palette_block_into_if_vision_inherits_parent_confidence(self):
        """Dropping a click_vision into an if_vision block must inherit the parent's confidence."""
        from editors.vmm_blocks import BlocksWorkspaceMixin, inherit_parent_confidence, find_parent_confidence

        ws = BlocksWorkspaceMixin()
        ws._init_blocks_state()
        # Parent if_vision has confidence 0.75
        if_node = BlockNode(
            kind="if_vision",
            params={"template_path": "templates/parent.png", "confidence": 0.75},
        )
        ws.blocks = [if_node]

        # Insert a click_vision into the THEN slot
        ws._selected_slot = (if_node.id, "then")
        ws._insert_palette_block("click_vision", {"confidence": 0.88})
        self.assertEqual(len(if_node.children), 1)

        child = if_node.children[0]
        self.assertAlmostEqual(
            child.params.get("confidence", 0.88),
            0.75,
            places=4,
            msg="Inserted child should inherit parent if_vision's confidence=0.75",
        )

    def test_find_parent_confidence_returns_parent_value(self):
        """find_parent_confidence walks the tree and returns the parent's confidence."""
        from editors.vmm_blocks import find_parent_confidence

        child = BlockNode(kind="click_vision", params={"template_path": "t.png"})
        parent = BlockNode(
            kind="if_vision",
            params={"template_path": "t.png", "confidence": 0.65},
            children=[child],
        )
        result = find_parent_confidence([parent], child.id)
        self.assertAlmostEqual(result, 0.65, places=4)

    def test_find_parent_confidence_returns_none_for_root_block(self):
        """find_parent_confidence returns None for a top-level block with no parent."""
        from editors.vmm_blocks import find_parent_confidence

        node = BlockNode(kind="click_vision", params={"template_path": "t.png"})
        result = find_parent_confidence([node], node.id)
        self.assertIsNone(result)

    def test_insert_palette_block_does_not_override_explicit_confidence(self):
        """A new block dropped into a slot where the CHILD already has custom confidence keeps its own."""
        from editors.vmm_blocks import BlocksWorkspaceMixin

        ws = BlocksWorkspaceMixin()
        ws._init_blocks_state()
        if_node = BlockNode(
            kind="if_vision",
            params={"template_path": "templates/parent.png", "confidence": 0.75},
        )
        ws.blocks = [if_node]

        # Pass _custom_confidence=True to signal the user deliberately chose 0.5
        ws._selected_slot = (if_node.id, "then")
        ws._insert_palette_block("click_vision", {"confidence": 0.5, "_custom_confidence": True})
        child = if_node.children[0]
        # With _custom_confidence=True, the custom value should NOT be overwritten by parent
        # (inherit_parent_confidence skips when _custom_confidence is True)
        self.assertAlmostEqual(
            child.params.get("confidence", 0.88),
            0.5,
            places=4,
            msg="Custom confidence must not be overwritten by parent inheritance",
        )


class TestConfidenceDisplayFormat(unittest.TestCase):
    """Regression tests for confidence % display in block titles."""

    def test_format_block_title_shows_percent_not_decimal(self):
        """Block title for click_vision should show '90%' not '0.9'."""
        node = BlockNode(kind="click_vision", params={"template_path": "t.png", "confidence": 0.9})
        title = format_block_title(node)
        self.assertIn("90%", title, f"Expected '90%' in title, got: {title!r}")
        self.assertNotIn("0.9", title, f"Raw float '0.9' must not appear in title: {title!r}")

    def test_format_block_title_confidence_100_clamps(self):
        """confidence=1.0 → '100%' (clamped correctly)."""
        node = BlockNode(kind="click_vision", params={"template_path": "t.png", "confidence": 1.0})
        title = format_block_title(node)
        self.assertIn("100%", title, f"Expected '100%' in title, got: {title!r}")

    def test_format_wait_vision_zero_timeout_shows_infinity(self):
        """wait_vision with timeout=0 should show '∞' in block title."""
        node = BlockNode(kind="wait_vision", params={"template_path": "t.png", "timeout": 0.0})
        title = format_block_title(node)
        self.assertIn("∞", title, f"Expected '∞' symbol in title for timeout=0, got: {title!r}")

    def test_format_wait_vision_nonzero_timeout_shows_seconds(self):
        """wait_vision with timeout=30 should show '30s' in block title."""
        node = BlockNode(kind="wait_vision", params={"template_path": "t.png", "timeout": 30.0})
        title = format_block_title(node)
        self.assertIn("30s", title, f"Expected '30s' in title, got: {title!r}")


if __name__ == "__main__":
    unittest.main()
