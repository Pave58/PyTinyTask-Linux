import os
import sys
import unittest


TESTS_DIR = os.path.dirname(__file__)
PROJECT_DIR = os.path.abspath(os.path.join(TESTS_DIR, '..'))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)


# Import the real module (same identity as core.blocks' Action), not a
# separately loaded copy: isinstance() checks in the validator must match
# actions produced by compile_blocks_to_actions().
from core.action import (  # noqa: E402
    Action,
    collect_action_validation_issues,
    deserialize_actions_payload,
    relative_mouse_path,
)
from core.macro_format import MACRO_FORMAT, MACRO_SCHEMA_VERSION  # noqa: E402


class TestActionValidation(unittest.TestCase):
    def test_relative_mouse_path_removes_legacy_absolute_teleports(self):
        actions = [
            Action('move', 0.0, x=700, y=600, game_mode_anchor=True, pointer_locked=True),
            Action('click', 0.2, x=705, y=597, button='left', game_mode_hybrid=True),
            Action('release', 0.3, x=705, y=597, button='left', game_mode_hybrid=True),
            Action('press', 0.4, key='a'),
        ]

        converted = relative_mouse_path(actions)

        self.assertEqual([action.type for action in converted], [
            'move', 'mouse_delta', 'click', 'release', 'press',
        ])
        self.assertEqual((converted[1].data['dx'], converted[1].data['dy']), (5, -3))
        self.assertTrue(converted[1].data['game_mode_hybrid'])
        self.assertTrue(all(action.data['input_mode'] == 'relative' for action in converted[2:4]))
        self.assertEqual(actions[1].data['x'], 705)

    def test_relative_mouse_path_keeps_hybrid_start_anchor(self):
        actions = [
            Action('move', 0.0, x=0, y=0, game_mode_anchor=True, game_mode_hybrid=True),
            Action('mouse_delta', 0.1, dx=100, dy=0, game_mode_hybrid=True),
        ]

        converted = relative_mouse_path(actions)

        self.assertEqual([action.type for action in converted], ['move', 'move'])
        self.assertEqual((converted[0].data['x'], converted[0].data['y']), (0, 0))
        self.assertEqual(converted[0].data['input_mode'], 'absolute')
        self.assertNotIn('game_mode_anchor', converted[0].data)
        self.assertEqual((converted[1].data['x'], converted[1].data['y']), (100, 0))
        self.assertEqual(converted[1].data['input_mode'], 'absolute')

        locked_path = relative_mouse_path(actions, preserve_anchors=True)
        self.assertTrue(locked_path[0].data['game_mode_anchor'])
        self.assertEqual(locked_path[0].data['x'], 0)

    def test_action_clone_is_detached_without_revalidation(self):
        source = Action('move', 0.5, x=10, y=20, metadata={'nested': [1]})
        clone = source.clone()

        self.assertIsNot(source, clone)
        self.assertEqual(source, clone)
        clone.data['metadata']['nested'].append(2)
        self.assertEqual(source.data['metadata']['nested'], [1])

    def test_validation_flags_missing_variable_names(self):
        actions = [
            Action('set_variable', 0.0, value=1, value_type='integer'),
            Action('increment_variable', 0.1, delta=2),
        ]

        issues = collect_action_validation_issues(actions)

        self.assertTrue(any('set_variable at action #1 is missing variable_name' == issue for issue in issues))
        self.assertTrue(any('increment_variable at action #2 is missing variable_name' == issue for issue in issues))

    def test_deserialize_actions_payload_collects_invalid_entries(self):
        payload = {
            'format': MACRO_FORMAT,
            'version': MACRO_SCHEMA_VERSION,
            'actions': [
                {'type': 'click', 'timestamp': 0.0, 'data': {'x': 1, 'y': 2, 'button': 'left'}},
                'not-an-action',
                {'type': 'missing_data', 'timestamp': 1.0, 'data': {}},
            ],
        }

        actions, errors, total = deserialize_actions_payload(payload, source='unit-test')

        self.assertEqual(total, 3)
        self.assertEqual(len(actions), 1)
        self.assertEqual(len(errors), 2)

    def test_deserialize_actions_payload_rejects_invalid_top_level_shape(self):
        with self.assertRaises(ValueError):
            deserialize_actions_payload({'wrong': 'shape'}, source='unit-test')

    def test_deserialize_actions_payload_rejects_legacy_list_payload(self):
        with self.assertRaises(ValueError):
            deserialize_actions_payload([], source='unit-test')


class TestVisionIfValidation(unittest.TestCase):
    """Regression tests for vision_if 'has no visible effect' false positive."""

    def _make_vision_if_with_blocks(self, then_start, then_end, else_start, else_end):
        """Return a minimal compiled action list: vision_if + click + wait."""
        # Build using the blocks compiler to get realistic data
        from core.blocks import BlockNode, compile_blocks_to_actions

        click = BlockNode(kind="click_vision", params={"template_path": "t.png", "confidence": 0.9})
        wait = BlockNode(kind="wait_vision", params={"template_path": "t.png", "confidence": 0.9, "timeout": 30.0})
        if_node = BlockNode(
            kind="if_vision",
            params={"template_path": "t.png", "confidence": 0.9},
            children=[click],
            else_children=[wait],
        )
        return compile_blocks_to_actions([if_node])

    def test_vision_if_with_then_and_else_blocks_no_visible_effect_warning(self):
        """vision_if blocks with assigned then/else children must NOT trigger 'has no visible effect'."""
        actions = self._make_vision_if_with_blocks(1, 1, 2, 2)

        # Find vision_if action and confirm then_block_start_index is set
        if_action = next(a for a in actions if a.type == "vision_if")
        self.assertGreaterEqual(if_action.data.get("then_block_start_index", -1), 0,
                                "then_block_start_index should be set after compile")

        issues = collect_action_validation_issues(actions)
        # Only template-missing issues are expected (no real png file in test); NOT 'has no visible effect'
        no_effect_issues = [i for i in issues if "has no visible effect" in i]
        self.assertEqual(no_effect_issues, [],
                         f"vision_if with blocks should not emit 'has no visible effect'; got: {no_effect_issues}")

    def test_vision_if_without_any_config_emits_no_visible_effect(self):
        """vision_if with no blocks, no labels, and continue behaviors MUST emit the warning."""
        a = Action("vision_if", 0.0,
                   template_path="t.png",
                   confidence=0.9,
                   true_behavior="continue",
                   false_behavior="continue")
        issues = collect_action_validation_issues([a])
        no_effect_issues = [i for i in issues if "has no visible effect" in i]
        self.assertGreater(len(no_effect_issues), 0,
                           "vision_if with no config should still emit 'has no visible effect'")

    def test_vision_if_with_two_if_blocks_inside_recorded_group(self):
        """Simulate the screenshot scenario: recorded group + 2× vision_if each with click+wait."""
        from core.blocks import BlockNode, compile_blocks_to_actions

        def make_if(tmpl):
            click = BlockNode(kind="click_vision", params={"template_path": tmpl, "confidence": 0.9})
            wait = BlockNode(kind="wait_vision", params={"template_path": tmpl, "confidence": 0.9, "timeout": 30.0})
            return BlockNode(
                kind="if_vision",
                params={"template_path": tmpl, "confidence": 0.9},
                children=[click],
                else_children=[wait],
            )

        # 8 "recorded" actions wrapped in a recorded_group, then 2 vision_if blocks
        recorded = BlockNode(
            kind="recorded_group",
            params={"actions": [{"type": "move", "timestamp": float(i) * 0.1, "x": 100, "y": 100}
                                for i in range(8)]},
        )
        if1 = make_if("template_002.png")
        if2 = make_if("template_001.png")

        actions = compile_blocks_to_actions([recorded, if1, if2])

        # Validate: no "has no visible effect" for either vision_if
        issues = collect_action_validation_issues(actions)
        no_effect_issues = [i for i in issues if "has no visible effect" in i]
        self.assertEqual(no_effect_issues, [],
                         f"Neither vision_if should emit 'has no visible effect'; got: {no_effect_issues}")


class TestVisionIfTimeoutRoundTrip(unittest.TestCase):
    """Regression tests for timeout=0 (infinite wait) surviving blocks round-trip."""

    def test_wait_vision_timeout_zero_survives_blocks_roundtrip(self):
        """timeout=0 (∞) set by user must NOT be reset to 10.0 after save/load."""
        from core.blocks import BlockNode, compile_blocks_to_actions, blocks_from_actions

        node = BlockNode(kind="wait_vision", params={"template_path": "t.png", "timeout": 0.0})
        actions = compile_blocks_to_actions([node])

        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].type, "vision_wait")
        self.assertEqual(actions[0].data["timeout"], 0.0,
                         "timeout=0 (infinite) must survive compile step")

        # Round-trip back to blocks
        blocks = blocks_from_actions(actions)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].kind, "wait_vision")
        self.assertEqual(blocks[0].params.get("timeout"), 0.0,
                         "timeout=0 must survive blocks_from_actions round-trip")

    def test_wait_vision_nonzero_timeout_survives_roundtrip(self):
        """Non-zero timeout is preserved exactly through compile + blocks_from_actions."""
        from core.blocks import BlockNode, compile_blocks_to_actions, blocks_from_actions

        node = BlockNode(kind="wait_vision", params={"template_path": "t.png", "timeout": 30.0})
        actions = compile_blocks_to_actions([node])
        blocks = blocks_from_actions(actions)
        self.assertEqual(blocks[0].params.get("timeout"), 30.0)

    def test_vision_if_group_validation_ignores_missing_singular_template(self):
        act = Action(
            'vision_if',
            0.0,
            image_targets=[
                {'template_path': 'templates/a.png', 'confidence': 0.9},
                {'template_path': 'templates/b.png', 'confidence': 0.85},
            ],
            then_block_start_index=1,
            then_block_end_index=1,
            else_block_start_index=2,
            else_block_end_index=2,
        )
        then_act = Action('move', 0.1, x=10, y=10)
        else_act = Action('move', 0.2, x=20, y=20)
        issues = collect_action_validation_issues([act, then_act, else_act])
        # Group targets are validated individually; singular target is not required.
        self.assertEqual(len(issues), 2)
        self.assertTrue(all('image target #' in issue for issue in issues))

    def test_vision_target_threshold_and_default(self):
        for target, expected in [({'threshold': 0.71}, 0.71), ({}, 0.88)]:
            with self.subTest(target=target):
                action = Action('vision_click', 0.0, target=target)
                self.assertEqual(action.data['target']['confidence'], expected)

    def test_action_threshold_alias_validated_as_confidence(self):
        actions, errors, _ = deserialize_actions_payload({
            'format': MACRO_FORMAT,
            'version': MACRO_SCHEMA_VERSION,
            'actions': [{
                'type': 'image_click',
                'timestamp': 0.0,
                'data': {
                    'template_path': 'templates/a.png',
                    'threshold': 0.77,
                },
            }],
        })
        self.assertEqual(errors, [])
        self.assertEqual(actions[0].data['confidence'], 0.77)


if __name__ == '__main__':
    unittest.main()
