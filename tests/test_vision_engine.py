import threading
import tempfile
import unittest

from core.action import Action
from core.player import Player
from core.player_image import ImagePlayerMixin
from core.vision_engine import CV2_AVAILABLE, PIL_AVAILABLE, VisionEngine, VisionTarget

if CV2_AVAILABLE and PIL_AVAILABLE:
    import numpy as np
    from PIL import Image


class _FakeVisionResult:
    def __init__(self, found=True, x=100, y=200, confidence=0.91, method='template'):
        self.found = found
        self.x = x
        self.y = y
        self.confidence = confidence
        self.method = method


class _FakeVisionEngine:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def detect_data(self, data):
        self.calls.append(data)
        if self.results:
            return self.results.pop(0)
        return _FakeVisionResult(False)


class _DummyMouseController:
    def __init__(self):
        self.position = None
        self.pressed = []
        self.released = []

    def press(self, button):
        self.pressed.append(button)

    def release(self, button):
        self.released.append(button)


class _DummyKeyboardController:
    def __init__(self):
        self.pressed = []
        self.released = []

    def press(self, key):
        self.pressed.append(key)

    def release(self, key):
        self.released.append(key)


class _VisionPlayer(ImagePlayerMixin):
    def __init__(self, engine):
        self._image_matcher = engine
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.pause_event.set()
        self.mouse_controller = _DummyMouseController()
        self.keyboard_controller = _DummyKeyboardController()
        self.wait_durations = []
        self._anchor_offset = (0, 0)
        self._anchor_scope = 'until_next'
        self._anchor_remaining = -1
        self._anchor_range_start_index = None
        self._anchor_range_end_index = None

    def _logical_to_physical_button(self, button_name):
        return button_name

    def _vision_engine_ready(self):
        return True

    def _parse_key(self, key_str):
        return key_str if key_str else None

    def _wait_interruptibly(self, _seconds):
        self.wait_durations.append(_seconds)
        return not self.stop_event.is_set()


class VisionEngineTests(unittest.TestCase):
    @unittest.skipUnless(CV2_AVAILABLE and PIL_AVAILABLE, "OpenCV and Pillow are required")
    def test_template_detection_caches_preprocessing_and_finds_exact_match(self):
        rng = np.random.default_rng(12)
        template_array = rng.integers(0, 255, (40, 52, 3), dtype=np.uint8)
        screen_array = rng.integers(0, 255, (180, 260, 3), dtype=np.uint8)
        screen_array[91:131, 133:185] = template_array
        template = Image.fromarray(template_array)
        screen = Image.fromarray(screen_array)

        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/button.png"
            template.save(path)
            engine = VisionEngine(directory, capture_provider=lambda _region: screen)
            target = VisionTarget(template_path=path, method="template", confidence=0.9)

            result = engine.detect(target)
            self.assertTrue(result.found)
            self.assertEqual((result.x, result.y), (159, 111))
            self.assertEqual(len(engine._prepared_templates), 1)
            engine.detect(target)
            self.assertEqual(len(engine._prepared_templates), 1)

    @unittest.skipUnless(CV2_AVAILABLE and PIL_AVAILABLE, "OpenCV and Pillow are required")
    def test_uniform_template_uses_defined_similarity_and_finds_exact_match(self):
        template = Image.new("RGB", (24, 24), (120, 120, 120))
        screen = Image.new("RGB", (100, 90), (0, 0, 0))
        screen.paste(template, (37, 28))
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/flat.png"
            template.save(path)
            engine = VisionEngine(directory, capture_provider=lambda _region: screen)
            result = engine.detect(VisionTarget(template_path=path, method="template", confidence=0.95))
        self.assertTrue(result.found)
        self.assertEqual((result.x, result.y), (49, 40))

    def test_timestamp_reference_index_preserves_duplicate_tie_break(self):
        player = Player.__new__(Player)
        actions = [
            Action('move', 1.0, x=1, y=1),
            Action('move', 1.0, x=2, y=2),
            Action('move', 2.0, x=3, y=3),
        ]

        self.assertEqual(
            player._resolve_action_reference_index(actions, {'timestamp': 1.0005}),
            0,
        )

    def test_action_normalizes_vision_target_with_template_method(self):
        action = Action(
            'vision_click',
            0.0,
            target={
                'template_path': r'templates\button.png',
                'method': 'template',
                'confidence': 0.77,
                'search_region': [1, 2, 30, 40],
                'scale_range': [1.2, 0.8],
            },
            button='right',
        )

        self.assertEqual(action.data['target']['template_path'], 'templates/button.png')
        self.assertEqual(action.data['target']['method'], 'template')
        self.assertEqual(action.data['confidence'], 0.77)
        self.assertEqual(action.data['search_region'], [1, 2, 30, 40])
        self.assertEqual(action.data['target']['scale_range'], [0.8, 1.2])
        self.assertEqual(action.data['button'], 'right')

    def test_image_actions_normalize_hold_duration_aliases(self):
        click_action = Action(
            'image_click',
            0.0,
            template_path='templates/button.png',
            click_hold=0.23,
        )
        key_action = Action(
            'image_key',
            0.0,
            template_path='templates/button.png',
            key='Key.enter',
            key_hold=0.31,
        )
        vision_action = Action(
            'vision_click',
            0.0,
            target={'template_path': 'templates/button.png'},
            hold_duration=0.41,
        )

        self.assertEqual(click_action.data['hold_duration'], 0.23)
        self.assertEqual(key_action.data['hold_duration'], 0.31)
        self.assertEqual(vision_action.data['hold_duration'], 0.41)

    def test_vision_engine_target_from_flat_legacy_data(self):
        engine = VisionEngine.__new__(VisionEngine)

        target = VisionEngine.target_from_data(engine, {
            'template_path': 'templates/play.png',
            'method': 'template',
            'confidence': 0.9,
            'search_region': [10, 20, 110, 120],
        })

        self.assertEqual(target.template_path, 'templates/play.png')
        self.assertEqual(target.method, 'template')
        self.assertEqual(target.confidence, 0.9)
        self.assertEqual(target.search_region, (10, 20, 110, 120))

    def test_vision_if_returns_configured_behavior(self):
        player = _VisionPlayer(_FakeVisionEngine([_FakeVisionResult(found=True)]))
        action = Action(
            'vision_if',
            0.0,
            target={'template_path': 'templates/button.png'},
            true_behavior='skip_next',
            false_behavior='continue',
        )

        self.assertEqual(player._execute_vision_if(action), 1)

    def test_vision_if_still_supports_legacy_branch_label(self):
        player = _VisionPlayer(_FakeVisionEngine([_FakeVisionResult(found=True)]))
        action = Action(
            'vision_if',
            0.0,
            target={'template_path': 'templates/button.png'},
            true_label='found',
        )

        self.assertEqual(player._execute_vision_if(action), 'found')

    def test_vision_until_jumps_to_selected_action_when_condition_not_met(self):
        player = _VisionPlayer(_FakeVisionEngine([_FakeVisionResult(found=False)]))
        action = Action(
            'vision_until',
            0.0,
            target={'template_path': 'templates/button.png'},
            repeat_behavior='jump_to_action',
            repeat_action_index=2,
            repeat_action_timestamp=1.5,
        )

        result = player._execute_vision_until(action)

        self.assertEqual(result['type'], 'absolute_jump')
        self.assertEqual(result['index'], 2)
        self.assertEqual(result['timestamp'], 1.5)
        self.assertEqual(result['repeat_key'], 'repeat')

    def test_vision_anchor_returns_selected_range_payload(self):
        player = _VisionPlayer(_FakeVisionEngine([_FakeVisionResult(found=True, x=75, y=125)]))
        action = Action(
            'vision_anchor',
            0.0,
            target={'template_path': 'templates/button.png'},
            original_x=70,
            original_y=120,
            anchor_range_start_index=1,
            anchor_range_start_timestamp=0.5,
            anchor_range_end_index=3,
            anchor_range_end_timestamp=2.0,
        )

        self.assertEqual(
            player._execute_vision_anchor(action),
            {
                'type': 'anchor_range',
                'start_index': 1,
                'start_timestamp': 0.5,
                'end_index': 3,
                'end_timestamp': 2.0,
                'excluded': [],
            },
        )
        self.assertEqual(player._anchor_offset, (5, 5))

    def test_vision_if_wait_until_branch_waits_for_condition(self):
        engine = _FakeVisionEngine([
            _FakeVisionResult(found=False),
            _FakeVisionResult(found=True, x=12, y=18),
        ])
        player = _VisionPlayer(engine)
        action = Action(
            'vision_if',
            0.0,
            target={'template_path': 'templates/button.png'},
            true_behavior='continue',
            false_behavior='wait_until',
        )

        self.assertIsNone(player._execute_vision_if(action))
        self.assertEqual(len(engine.calls), 2)

    def test_player_enforces_repeat_limit_for_backward_vision_jump(self):
        player = Player.__new__(Player)
        player._vision_repeat_counts = {}
        action = Action(
            'vision_if',
            0.0,
            target={'template_path': 'templates/button.png'},
            true_behavior='jump_to_action',
            true_action_index=1,
            repeat_limit=2,
        )
        jump_result = {'repeat_key': 'true'}

        self.assertTrue(player._consume_vision_repeat(action, 4, 1, jump_result))
        self.assertTrue(player._consume_vision_repeat(action, 4, 1, jump_result))
        self.assertFalse(player._consume_vision_repeat(action, 4, 1, jump_result))
        self.assertTrue(player._consume_vision_repeat(action, 4, 5, jump_result))

    def test_player_skips_excluded_actions_inside_repeated_selection(self):
        player = Player.__new__(Player)
        player._vision_execution_range_start_index = None
        player._vision_execution_range_end_index = None
        player._vision_execution_excluded_indices = set()
        player._vision_skip_range_start_index = None
        player._vision_skip_range_end_index = None
        player._vision_skip_excluded_indices = set()
        actions = [Action('move', float(idx), x=idx, y=idx) for idx in range(5)]
        payload = {
            'type': 'absolute_jump',
            'index': 0,
            'timestamp': 0.0,
            'range_start_index': 0,
            'range_start_timestamp': 0.0,
            'range_end_index': 4,
            'range_end_timestamp': 4.0,
            'range_excluded': [{'index': 2, 'timestamp': 2.0}],
        }

        self.assertEqual(player._resolve_vision_jump_index(actions, payload, current_index=4), 0)
        self.assertTrue(player._activate_vision_execution_range(actions, payload))
        self.assertFalse(player._vision_selection_skip_current_index(1))
        self.assertTrue(player._vision_selection_skip_current_index(2))

    def test_player_skip_selection_keeps_excluded_actions_executable(self):
        player = Player.__new__(Player)
        player._vision_execution_range_start_index = None
        player._vision_execution_range_end_index = None
        player._vision_execution_excluded_indices = set()
        player._vision_skip_range_start_index = None
        player._vision_skip_range_end_index = None
        player._vision_skip_excluded_indices = set()
        actions = [Action('move', float(idx), x=idx, y=idx) for idx in range(5)]
        payload = {
            'type': 'after_action',
            'index': 4,
            'timestamp': 4.0,
            'range_start_index': 0,
            'range_start_timestamp': 0.0,
            'range_end_index': 4,
            'range_end_timestamp': 4.0,
            'range_excluded': [{'index': 2, 'timestamp': 2.0}],
        }

        self.assertEqual(player._resolve_vision_jump_index(actions, payload, current_index=0), 2)
        self.assertTrue(player._activate_vision_skip_range(actions, payload))
        self.assertTrue(player._vision_selection_skip_current_index(1))
        self.assertFalse(player._vision_selection_skip_current_index(2))

    def test_vision_click_uses_detected_position_and_offset(self):
        player = _VisionPlayer(_FakeVisionEngine([_FakeVisionResult(found=True, x=50, y=60)]))
        action = Action(
            'vision_click',
            0.0,
            target={'template_path': 'templates/button.png'},
            click_offset_x=5,
            click_offset_y=-3,
            button='left',
        )

        player._execute_vision_click(action)

        self.assertEqual(player.mouse_controller.position, (55, 57))
        self.assertEqual(len(player.mouse_controller.pressed), 1)
        self.assertEqual(len(player.mouse_controller.released), 1)

    def test_vision_click_uses_configured_hold_duration(self):
        player = _VisionPlayer(_FakeVisionEngine([_FakeVisionResult(found=True, x=50, y=60)]))
        action = Action(
            'vision_click',
            0.0,
            target={'template_path': 'templates/button.png'},
            hold_duration=0.27,
        )

        player._execute_vision_click(action)

        self.assertIn(0.27, player.wait_durations)

    def test_image_key_uses_configured_hold_duration(self):
        player = _VisionPlayer(_FakeVisionEngine([_FakeVisionResult(found=True, x=50, y=60)]))
        action = Action(
            'image_key',
            0.0,
            template_path='templates/button.png',
            key='Key.enter',
            hold_duration=0.33,
        )

        player._execute_image_key(action)

        self.assertEqual(player.keyboard_controller.pressed, ['Key.enter'])
        self.assertEqual(player.keyboard_controller.released, ['Key.enter'])
        self.assertIn(0.33, player.wait_durations)

    def test_vision_wait_zero_timeout_waits_until_condition(self):
        engine = _FakeVisionEngine([
            _FakeVisionResult(found=False),
            _FakeVisionResult(found=True),
        ])
        player = _VisionPlayer(engine)
        action = Action(
            'vision_wait',
            0.0,
            target={'template_path': 'templates/button.png'},
            timeout=0.0,
        )

        self.assertIsNone(player._execute_vision_wait(action))
        self.assertEqual(len(engine.calls), 2)

    def test_zero_energy_all_black_template_distinguishes_black_from_white(self):
        import os
        import tempfile
        from PIL import Image
        from core.vision_engine import VisionEngine, VisionTarget, CV2_AVAILABLE
        if not CV2_AVAILABLE:
            self.skipTest('OpenCV not available')
        with tempfile.TemporaryDirectory() as tmp:
            tmpl_path = os.path.join(tmp, 'black.png')
            Image.new('RGB', (16, 16), (0, 0, 0)).save(tmpl_path)
            black_frame = Image.new('RGB', (64, 64), (0, 0, 0))
            white_frame = Image.new('RGB', (64, 64), (255, 255, 255))
            current = [black_frame]
            engine = VisionEngine(tmp, capture_provider=lambda _r: current[0])
            target = VisionTarget(template_path=tmpl_path, confidence=0.95)
            self.assertTrue(engine.detect(target).found)
            current[0] = white_frame
            self.assertFalse(engine.detect(target).found)


if __name__ == '__main__':
    unittest.main()
