"""Tests for Scratch-style block AST, compiler, and Player execution parity."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.action import Action  # noqa: E402
from core.blocks import (  # noqa: E402
    BlockNode,
    blocks_from_actions,
    blocks_from_payload,
    blocks_to_payload,
    compile_blocks_to_actions,
)
from core.player import Player  # noqa: E402
from tests.test_player_linux import RecordingInputBackend  # noqa: E402


class BlockAstAndCompilerTests(unittest.TestCase):
    def test_roundtrip_serialization_preserves_nested_tree(self):
        tree = [
            BlockNode(
                kind="if_vision",
                params={"template_path": "templates/btn.png", "confidence": 0.9, "condition": "visible"},
                children=[
                    BlockNode(kind="click_vision", params={"template_path": "templates/btn.png"}),
                ],
                else_children=[
                    BlockNode(kind="wait", params={"seconds": 0.25}),
                ],
            ),
            BlockNode(
                kind="repeat_times",
                params={"count": 3},
                children=[BlockNode(kind="key_press", params={"key": "space", "hold_duration": 0.01})],
            ),
        ]

        payload = blocks_to_payload(tree)
        loaded = blocks_from_payload(payload)

        self.assertEqual(len(loaded), 2)
        self.assertEqual(loaded[0].kind, "if_vision")
        self.assertEqual(loaded[0].children[0].kind, "click_vision")
        self.assertEqual(loaded[0].else_children[0].params["seconds"], 0.25)
        self.assertEqual(loaded[1].kind, "repeat_times")
        self.assertEqual(loaded[1].children[0].params["key"], "space")

    def test_disabled_blocks_are_skipped_by_compiler(self):
        tree = [
            BlockNode(kind="key_press", params={"key": "a"}, enabled=False),
            BlockNode(kind="key_press", params={"key": "b"}, enabled=True),
        ]
        actions = compile_blocks_to_actions(tree)
        self.assertEqual([a.type for a in actions], ["press", "key_release"])
        self.assertEqual(actions[0].data["key"], "b")

    def test_blocks_from_actions_groups_raw_inputs_and_preserves_if_vision(self):
        raw = [
            Action("move", 0.0, x=10, y=10),
            Action("move", 0.1, x=20, y=20),
            Action("click", 0.2, x=20, y=20, button="left"),
            Action("vision_if", 0.3, template_path="templates/ok.png",
                   then_block_start_index=4, then_block_end_index=4,
                   else_block_start_index=5, else_block_end_index=5),
            Action("vision_click", 0.4, template_path="templates/ok.png"),
            Action("set_variable", 0.5, variable_name="tries", value=1),
        ]
        blocks = blocks_from_actions(raw)
        self.assertEqual([b.kind for b in blocks], ["recorded_group", "if_vision"])
        self.assertEqual(len(blocks[0].params["actions"]), 3)
        self.assertEqual(blocks[1].children[0].kind, "click_vision")
        self.assertEqual(blocks[1].else_children[0].kind, "set_variable")

    def test_compiled_repeat_times_and_if_variable_execute_in_real_player(self):
        tree = [
            BlockNode(kind="set_variable", params={"variable_name": "hits", "value": 0}),
            BlockNode(
                kind="repeat_times",
                params={"count": 3},
                children=[
                    BlockNode(kind="increment_variable", params={"variable_name": "hits", "delta": 1}),
                    BlockNode(kind="key_press", params={"key": "a", "hold_duration": 0.005}),
                ],
            ),
            BlockNode(
                kind="if_variable",
                params={"variable_name": "hits", "operator": "==", "compare_value": 3},
                children=[BlockNode(kind="key_press", params={"key": "b", "hold_duration": 0.005})],
                else_children=[BlockNode(kind="key_press", params={"key": "c", "hold_duration": 0.005})],
            ),
        ]
        actions, ranges = compile_blocks_to_actions(tree, return_ranges=True)
        self.assertIn(tree[1].id, ranges)

        backend = RecordingInputBackend()
        player = Player(input_backend=backend)
        player.play(actions, speed=1.0, loops=1)
        player.wait()

        from linuxio import keycodes as kc
        key_downs = [ev[1] for ev in backend.events if ev[0] == "key" and ev[2] is True]
        self.assertEqual(key_downs, [kc.key_string_to_evdev("a")] * 3 + [kc.key_string_to_evdev("b")])

    def test_child_inherits_parent_template_when_empty_and_keeps_own_when_set(self):
        tree = [
            BlockNode(
                kind="if_vision",
                params={"template_path": "templates/parent.png", "confidence": 0.9},
                children=[
                    BlockNode(kind="click_vision", params={}),
                    BlockNode(kind="click_vision", params={"template_path": "templates/own.png"}),
                ],
            )
        ]
        actions = compile_blocks_to_actions(tree)
        clicks = [a for a in actions if a.type == "vision_click"]
        self.assertEqual(len(clicks), 2)
        self.assertEqual(clicks[0].data["target"]["template_path"], "templates/parent.png")
        self.assertEqual(clicks[1].data["target"]["template_path"], "templates/own.png")

    def test_if_vision_and_or_gates_compile_image_targets(self):
        tree = [
            BlockNode(
                kind="if_vision",
                params={
                    "template_path": "templates/a.png",
                    "extra_templates": ["templates/b.png"],
                    "logic_op": "all",
                    "condition": "hidden",
                },
                children=[BlockNode(kind="wait", params={"seconds": 0.1})],
            )
        ]
        actions = compile_blocks_to_actions(tree)
        self.assertEqual([a.type for a in actions], ["vision_if", "label"])
        self.assertEqual(actions[0].data["image_logic"], "all")
        self.assertEqual(actions[0].data["condition"], "hidden")
        self.assertEqual(len(actions[0].data["image_targets"]), 2)

    def test_if_vision_per_image_confidence(self):
        tree = [
            BlockNode(
                kind="if_vision",
                params={
                    "template_path": "templates/a.png",
                    "extra_templates": ["templates/b.png"],
                    "confidence": 0.85,
                    "image_confidences": {"templates/a.png": 0.95, "templates/b.png": 0.72},
                },
                children=[BlockNode(kind="wait", params={"seconds": 0.1})],
            )
        ]
        actions = compile_blocks_to_actions(tree)
        targets = actions[0].data["image_targets"]
        self.assertAlmostEqual(targets[0]["confidence"], 0.95)
        self.assertAlmostEqual(targets[1]["confidence"], 0.72)

    def test_stop_macro_skips_remaining_actions_in_player(self):
        from linuxio import keycodes as kc
        tree = [
            BlockNode(kind="key_press", params={"key": "a", "hold_duration": 0.005}),
            BlockNode(kind="stop_macro"),
            BlockNode(kind="key_press", params={"key": "b", "hold_duration": 0.005}),
        ]
        actions = compile_blocks_to_actions(tree)
        backend = RecordingInputBackend()
        player = Player(input_backend=backend)
        player.play(actions, speed=1.0, loops=1)
        player.wait()

        key_downs = [ev[1] for ev in backend.events if ev[0] == "key" and ev[2] is True]
        self.assertEqual(key_downs, [kc.key_string_to_evdev("a")])

    def test_recorded_group_and_action_blocks_compile_without_format_error(self):
        raw = [
            Action("move", 0.0, x=15, y=25),
            Action("click", 0.1, x=15, y=25, button="left"),
            Action("label", 0.2, label_name="checkpoint"),
        ]
        blocks = blocks_from_actions(raw)
        self.assertEqual([b.kind for b in blocks], ["recorded_group", "action"])
        compiled = compile_blocks_to_actions(blocks)
        self.assertEqual([a.type for a in compiled], ["move", "click", "label"])
        self.assertEqual((compiled[1].data["x"], compiled[1].data["y"]), (15, 25))

    def test_internal_wait_label_converts_back_to_wait_block(self):
        tree = [
            BlockNode(kind="wait", params={"seconds": 0.4}),
            BlockNode(kind="key_press", params={"key": "a"}),
        ]
        compiled = compile_blocks_to_actions(tree)
        rebuilt = blocks_from_actions(compiled)
        self.assertEqual([b.kind for b in rebuilt], ["wait", "recorded_group"])
        self.assertAlmostEqual(rebuilt[0].params["seconds"], 0.4, places=2)

    def test_empty_if_vision_emits_no_dummy_label(self):
        tree = [BlockNode(kind="if_vision", params={"template_path": "templates/btn.png"})]
        compiled = compile_blocks_to_actions(tree)
        self.assertEqual([a.type for a in compiled], ["vision_if"])

    def test_jump_to_block_skips_middle_block_in_real_player(self):
        from linuxio import keycodes as kc
        b_start = BlockNode(kind="key_press", params={"key": "a", "hold_duration": 0.005})
        b_skip = BlockNode(kind="key_press", params={"key": "b", "hold_duration": 0.005})
        b_end = BlockNode(kind="key_press", params={"key": "c", "hold_duration": 0.005})
        b_jump = BlockNode(kind="jump_to", params={"target_block_id": b_end.id})

        actions = compile_blocks_to_actions([b_start, b_jump, b_skip, b_end])
        backend = RecordingInputBackend()
        player = Player(input_backend=backend)
        player.play(actions, speed=1.0, loops=1)
        player.wait()

        key_downs = [ev[1] for ev in backend.events if ev[0] == "key" and ev[2] is True]
        self.assertEqual(key_downs, [kc.key_string_to_evdev("a"), kc.key_string_to_evdev("c")])

    def test_repeat_until_vision_loops_until_target_appears_in_real_player(self):
        import types
        from unittest import mock

        from linuxio import keycodes as kc

        body = BlockNode(kind="key_press", params={"key": "a", "hold_duration": 0.005})
        tree = [
            BlockNode(kind="repeat_until_vision", params={"template_path": "templates/btn.png"}, children=[body]),
            BlockNode(kind="key_press", params={"key": "z", "hold_duration": 0.005}),
        ]
        actions = compile_blocks_to_actions(tree)

        # Hidden for the first three checks, then visible. The body must run
        # once per hidden check and the macro must continue past the loop.
        results = [types.SimpleNamespace(found=False)] * 3 + [types.SimpleNamespace(found=True, x=1, y=2)]
        backend = RecordingInputBackend()
        player = Player(input_backend=backend)
        player._image_matcher = types.SimpleNamespace(detect_data=lambda _data: results.pop(0))
        with mock.patch('core.player_image.IMAGE_MATCHING_AVAILABLE', True):
            player.play(actions, speed=1.0, loops=1)
            player.wait()

        key_downs = [ev[1] for ev in backend.events if ev[0] == "key" and ev[2] is True]
        key_a = kc.key_string_to_evdev("a")
        key_z = kc.key_string_to_evdev("z")
        self.assertEqual(key_downs, [key_a, key_a, key_a, key_z])


if __name__ == "__main__":
    unittest.main()
