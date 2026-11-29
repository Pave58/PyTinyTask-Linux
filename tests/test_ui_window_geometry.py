"""Window geometry persistence: the window must reopen where the user left it.

Placement used to be left to the compositor on every launch, which users saw
as the window teleporting to another spot (or another monitor) each start.
"""

import importlib.util
import os
import sys
import types
import unittest
from unittest import mock


TESTS_DIR = os.path.dirname(__file__)
PROJECT_DIR = os.path.abspath(os.path.join(TESTS_DIR, '..'))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)


def _ensure_package(name, relative_dir):
    pkg = sys.modules.get(name)
    if pkg is None:
        pkg = types.ModuleType(name)
        pkg.__path__ = [os.path.join(PROJECT_DIR, relative_dir)]
        sys.modules[name] = pkg
    return pkg


def _load_module(module_name, relative_path):
    module_path = os.path.join(PROJECT_DIR, relative_path)
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_ensure_package('ui', 'ui')
_ensure_package('core', 'core')
_ensure_package('editors', 'editors')
_ensure_package('utils', 'utils')

if 'customtkinter' not in sys.modules:
    ctk_stub = types.ModuleType('customtkinter')

    class _DummyWidget:
        def __init__(self, *args, **kwargs):
            pass

    ctk_stub.CTk = _DummyWidget
    ctk_stub.set_appearance_mode = lambda *args, **kwargs: None
    ctk_stub.set_default_color_theme = lambda *args, **kwargs: None
    sys.modules['customtkinter'] = ctk_stub

if 'pynput' not in sys.modules:
    pynput_stub = types.ModuleType('pynput')
    keyboard_stub = types.ModuleType('pynput.keyboard')
    keyboard_stub.Listener = object
    keyboard_stub.GlobalHotKeys = object
    keyboard_stub.Key = object
    pynput_stub.keyboard = keyboard_stub
    sys.modules['pynput'] = pynput_stub
    sys.modules['pynput.keyboard'] = keyboard_stub

if 'win32api' not in sys.modules:
    win32api_stub = types.ModuleType('win32api')
    win32api_stub.VkKeyScan = lambda ch: ord(ch) if isinstance(ch, str) and len(ch) == 1 else 0xFF
    sys.modules['win32api'] = win32api_stub

core_stub = sys.modules['core']
core_stub.Action = object
core_stub.Recorder = object
core_stub.Player = object

previous_action_module = sys.modules.get('core.action')
action_stub = types.ModuleType('core.action')
action_stub.Action = object
action_stub.clone_actions = lambda actions: list(actions)
action_stub.relative_mouse_path = lambda actions: list(actions)
action_stub.collect_action_validation_issues = lambda actions: []
action_stub.deserialize_actions_payload = lambda data, source='': ([], [], 0)
action_stub.summarize_validation_issues = lambda issues, limit=5: ''
sys.modules['core.action'] = action_stub

playlist_player_stub = types.ModuleType('core.playlist_player')
playlist_player_stub.PlaylistPlayer = object
sys.modules['core.playlist_player'] = playlist_player_stub

editors_stub = sys.modules['editors']
editors_stub.VisualMacroMaker = object

playlist_editor_stub = types.ModuleType('editors.playlist_editor')
playlist_editor_stub.PlaylistEditor = object
sys.modules['editors.playlist_editor'] = playlist_editor_stub

windows_utils_stub = types.ModuleType('utils.windows_utils')
windows_utils_stub.get_open_windows = lambda: []
windows_utils_stub.get_window_at_point = lambda x, y: (0, '', '')
windows_utils_stub.get_scan_code = lambda vk: 0
sys.modules['utils.windows_utils'] = windows_utils_stub


ui_module = _load_module('ui.modern_tinytask_geometry', os.path.join('ui', 'modern_tinytask.py'))
ModernTinyTask = ui_module.ModernTinyTask
DEFAULT_CONFIG = ui_module.DEFAULT_CONFIG

if previous_action_module is not None:
    sys.modules['core.action'] = previous_action_module
else:
    del sys.modules['core.action']


class FakeApp:
    """Just enough of the UI object for _restore_saved_geometry.

    ``minsize`` reproduces customtkinter's behaviour: it is setter-only, and
    a getter-style no-argument call raises TypeError (int < None internally).
    """

    def __init__(self, settings=None, monitors=None):
        self.settings = settings if settings is not None else dict(DEFAULT_CONFIG)
        self.applied = []
        if monitors is not None:
            self._monitors = monitors

    def minsize(self, width=None, height=None):
        if width is None or height is None:
            raise TypeError(
                "'<' not supported between instances of 'int' and 'NoneType'")
        return None

    def geometry(self, spec=None):
        if spec is None:
            return self.applied[-1] if self.applied else ''
        self.applied.append(spec)


def _with_monitors(monitors):
    return mock.patch.object(ui_module.linux_screen, 'get_monitor_rects', lambda: monitors)


class WindowGeometryTests(unittest.TestCase):
    def test_geometry_key_has_a_default(self):
        self.assertIn('window_geometry', DEFAULT_CONFIG)
        self.assertEqual(DEFAULT_CONFIG['window_geometry'], '')

    def test_restores_saved_geometry_on_the_same_monitor(self):
        app = FakeApp(settings={'window_geometry': '360x680+100+80'})
        with _with_monitors([(0, 0, 1920, 1080)]):
            ModernTinyTask._restore_saved_geometry(app)
        self.assertEqual(app.applied, ['360x680+100+80'])

    def test_restores_negative_positions(self):
        # A window on a monitor placed left of / above the primary has
        # negative coordinates; both must survive the roundtrip.
        app = FakeApp(settings={'window_geometry': '360x680-1920-400'})
        with _with_monitors([(-1920, -400, 0, 680), (0, 0, 1920, 1080)]):
            ModernTinyTask._restore_saved_geometry(app)
        self.assertEqual(app.applied, ['360x680-1920-400'])

    def test_ignores_geometry_that_no_longer_intersects_any_monitor(self):
        # Monitor unplugged / layout changed: fall back to compositor
        # placement instead of opening the window off-screen.
        app = FakeApp(settings={'window_geometry': '360x680+5000+5000'})
        with _with_monitors([(0, 0, 1920, 1080)]):
            ModernTinyTask._restore_saved_geometry(app)
        self.assertEqual(app.applied, [])

    def test_ignores_geometry_below_the_minimum_size(self):
        app = FakeApp(settings={'window_geometry': '100x50+10+10'})
        with _with_monitors([(0, 0, 1920, 1080)]):
            ModernTinyTask._restore_saved_geometry(app)
        self.assertEqual(app.applied, [])

    def test_ignores_malformed_saved_geometry(self):
        for bad in ('', '360x680', 'nonsense', '360x680+abc+def', None):
            app = FakeApp(settings={'window_geometry': bad})
            with _with_monitors([(0, 0, 1920, 1080)]):
                ModernTinyTask._restore_saved_geometry(app)
            self.assertEqual(app.applied, [], f'applied for {bad!r}')

    def test_accepts_geometry_mostly_on_a_second_monitor(self):
        # The "always opens on my second monitor" report is the mirror image
        # of this fix: a window intentionally on the second monitor must keep
        # reopening there, not be treated as invalid.
        app = FakeApp(settings={'window_geometry': '360x680+1920+100'})
        with _with_monitors([(0, 0, 1920, 1080), (1920, 0, 3840, 1080)]):
            ModernTinyTask._restore_saved_geometry(app)
        self.assertEqual(app.applied, ['360x680+1920+100'])

    def test_sliver_offscreen_is_rejected(self):
        # Overlap below the visibility threshold (60x40 px) counts as lost.
        app = FakeApp(settings={'window_geometry': '360x680+1865+1045'})
        with _with_monitors([(0, 0, 1920, 1080)]):
            ModernTinyTask._restore_saved_geometry(app)
        self.assertEqual(app.applied, [])


if __name__ == '__main__':
    unittest.main()
