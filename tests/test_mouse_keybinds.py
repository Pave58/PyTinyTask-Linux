import os
import sys
import unittest
import importlib.util


TESTS_DIR = os.path.dirname(__file__)
PROJECT_DIR = os.path.abspath(os.path.join(TESTS_DIR, '..'))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)


def _load_module(module_name, relative_path):
    module_path = os.path.join(PROJECT_DIR, relative_path)
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


keybinds_module = _load_module('utils.keybinds_config_mouse', os.path.join('utils', 'keybinds_config.py'))
KeybindsManager = keybinds_module.KeybindsManager


class TestMouseKeybinds(unittest.TestCase):
    def setUp(self):
        self.manager = KeybindsManager(config_file=os.path.join(TESTS_DIR, 'tmp-keybinds-mouse.json'))
        self.manager.reset_to_defaults()

    def tearDown(self):
        try:
            os.remove(self.manager.config_file)
        except OSError:
            pass

    def test_default_mouse_keybinds_exist(self):
        self.assertEqual(self.manager.get('add_click_mouse'), '<Alt-Button-1>')
        self.assertEqual(self.manager.get('add_drag_mouse'), '<Alt-Button-3>')

    def test_mouse_keybind_formatting_is_user_friendly(self):
        self.assertEqual(self.manager.format_keybind('<Alt-Button-1>'), 'Alt+Mouse Left')
        self.assertEqual(self.manager.format_keybind('<Alt-Shift-Button-3>'), 'Alt+Shift+Mouse Right')

    def test_plain_mouse_buttons_are_rejected(self):
        is_valid, message = self.manager.validate_binding('add_click_mouse', '<Button-1>')
        self.assertFalse(is_valid)
        self.assertIn('reserved', message.lower())

    def test_modified_mouse_buttons_are_allowed(self):
        is_valid, message = self.manager.validate_binding('add_click_mouse', '<Shift-Button-1>')
        self.assertTrue(is_valid)
        self.assertEqual(message, '')

    def test_mouse_keybind_normalization_keeps_button_names(self):
        self.assertEqual(self.manager.normalize_keybind('<Control-button-1>'), '<Control-Button-1>')
        self.assertEqual(self.manager.normalize_keybind('mouseleft'), '<Button-1>')
