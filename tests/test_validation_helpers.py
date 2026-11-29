import os
import sys
import threading
import types
import unittest
import importlib.util


TESTS_DIR = os.path.dirname(__file__)
PROJECT_DIR = os.path.abspath(os.path.join(TESTS_DIR, '..'))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)


def _ensure_core_package():
    core_pkg = sys.modules.get('core')
    if core_pkg is None:
        core_pkg = types.ModuleType('core')
        core_pkg.__path__ = [os.path.join(PROJECT_DIR, 'core')]
        sys.modules['core'] = core_pkg
    return core_pkg


def _load_module(module_name, relative_path):
    module_path = os.path.join(PROJECT_DIR, relative_path)
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_ensure_core_package()
action_module = _load_module('core.action', os.path.join('core', 'action.py'))
summarize_validation_issues = action_module.summarize_validation_issues


def _ensure_pynput_stub():
    pynput_module = sys.modules.get('pynput')
    if pynput_module is None:
        pynput_module = types.ModuleType('pynput')
        sys.modules['pynput'] = pynput_module

    if 'pynput.mouse' not in sys.modules:
        mouse_stub = types.ModuleType('pynput.mouse')
        mouse_stub.Button = types.SimpleNamespace(left='left')
        sys.modules['pynput.mouse'] = mouse_stub
    else:
        mouse_stub = sys.modules['pynput.mouse']
        if not hasattr(mouse_stub, 'Button'):
            mouse_stub.Button = types.SimpleNamespace(left='left')

    if 'pynput.keyboard' not in sys.modules:
        keyboard_stub = types.ModuleType('pynput.keyboard')
        keyboard_stub.Listener = object
        sys.modules['pynput.keyboard'] = keyboard_stub
    else:
        keyboard_stub = sys.modules['pynput.keyboard']
        if not hasattr(keyboard_stub, 'Listener'):
            keyboard_stub.Listener = object

    pynput_module.mouse = mouse_stub
    pynput_module.keyboard = keyboard_stub


_ensure_pynput_stub()


try:
    player_image_module = _load_module('core.player_image', os.path.join('core', 'player_image.py'))
    ImagePlayerMixin = player_image_module.ImagePlayerMixin
except Exception as exc:  # pragma: no cover - environment/dependency guard
    ImagePlayerMixin = None
    PLAYER_IMAGE_IMPORT_ERROR = exc
else:
    PLAYER_IMAGE_IMPORT_ERROR = None


class TestValidationSummary(unittest.TestCase):
    def test_summarize_validation_issues_truncates_output(self):
        summary = summarize_validation_issues(['one', 'two', 'three'], limit=2)
        self.assertIn('• one', summary)
        self.assertIn('• two', summary)
        self.assertIn('... and 1 more issue(s)', summary)


if ImagePlayerMixin is not None:
    class DummyImagePlayer(ImagePlayerMixin):
        def __init__(self):
            self.stop_event = threading.Event()
            self.pause_event = threading.Event()
            self.pause_event.set()
            self._anchor_offset = (0, 0)
            self._anchor_scope = 'until_next'
            self._anchor_remaining = -1


@unittest.skipIf(ImagePlayerMixin is None, f"player_image import failed: {PLAYER_IMAGE_IMPORT_ERROR}")
class TestImagePlayerRelativeOrigin(unittest.TestCase):
    def setUp(self):
        self.player = DummyImagePlayer()

    def test_explicit_zero_origin_is_preserved(self):
        self.player._set_relative_anchor_from_match(
            {'relative_mode': True, 'original_x': 0, 'original_y': 0},
            12,
            18,
            'image_wait',
        )
        self.assertEqual(self.player._anchor_offset, (12, 18))

    def test_missing_origin_falls_back_to_match_position(self):
        self.player._set_relative_anchor_from_match(
            {'relative_mode': True},
            12,
            18,
            'image_wait',
        )
        self.assertEqual(self.player._anchor_offset, (0, 0))
