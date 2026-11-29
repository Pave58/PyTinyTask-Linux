import importlib.util
import os
import sys
import types
import unittest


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

core_stub = sys.modules['core']
core_stub.Action = object
core_stub.Recorder = object
core_stub.Player = object

action_stub = types.ModuleType('core.action')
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
windows_utils_stub.get_scan_code = lambda vk: 0
sys.modules['utils.windows_utils'] = windows_utils_stub


ui_module = _load_module('ui.modern_tinytask', os.path.join('ui', 'modern_tinytask.py'))
ModernTinyTask = ui_module.ModernTinyTask
resolve_window_icon_state = ui_module.resolve_window_icon_state
WINDOW_ICON_PALETTES = ui_module.WINDOW_ICON_PALETTES


class TestUiIconState(unittest.TestCase):
    def test_recording_has_priority(self):
        self.assertEqual(
            resolve_window_icon_state(
                recorder_recording=True,
                recorder_paused=False,
                player_playing=True,
            ),
            'recording',
        )

    def test_paused_state_wins_for_recording(self):
        self.assertEqual(
            resolve_window_icon_state(
                recorder_recording=True,
                recorder_paused=True,
            ),
            'paused',
        )

    def test_playing_and_idle_states(self):
        self.assertEqual(
            resolve_window_icon_state(player_playing=True, player_paused=False),
            'playing',
        )
        self.assertEqual(resolve_window_icon_state(), 'idle')

    def test_palette_contains_expected_states(self):
        self.assertEqual(set(WINDOW_ICON_PALETTES.keys()), {'idle', 'recording', 'playing', 'paused'})

    def test_initialize_window_icons_sets_idle_as_default_icon(self):
        calls = []
        app = types.SimpleNamespace(
            _window_icon_state=None,
            _window_icon_images={},
        )
        app._create_window_icon = lambda size, state: f"{state}-{size}"
        app.iconphoto = lambda default, *images: calls.append((default, images))
        app.update_idletasks = lambda: calls.append(("flush", ()))
        app._apply_window_icon_state = lambda state, force=False: ModernTinyTask._apply_window_icon_state(app, state, force)

        ModernTinyTask._initialize_window_icons(app)

        idle_images = ("idle-16", "idle-32", "idle-64")
        self.assertEqual(calls[0], (True, idle_images))
        self.assertIn((False, idle_images), calls)
        self.assertEqual(app._window_icon_state, 'idle')

    def test_start_rec_applies_recording_icon_before_recorder_start(self):
        calls = []
        app = types.SimpleNamespace()
        app._playback_runtime_active = lambda: False
        app.seg_rec_mode = types.SimpleNamespace(get=lambda: "All")
        app.switch_game_mode = types.SimpleNamespace(get=lambda: True)
        app._arm_macro_play_target = lambda: calls.append("arm_target")
        app._snapshot_recording_restore_history = lambda: calls.append("snapshot")
        app.switch_append = types.SimpleNamespace(get=lambda: False)
        app.switch_record_footage = types.SimpleNamespace(get=lambda: False)
        app.editor_view_state = object()
        app.settings = {"rec_hotkey": "<f8>", "pause_hotkey": "<f9>"}
        app._get_hotkey_vk_codes = lambda: set()
        app._get_hotkey_scan_codes = lambda: set()
        app._get_hotkey_key_strings = lambda: set()
        app._get_hotkey_callbacks = lambda: {}
        app._get_hotkey_release_callbacks = lambda: {}
        app._apply_window_icon_state = lambda state, force=False: calls.append(("icon", state, force))
        app._refresh_recording_restore_controls = lambda: calls.append("restore_controls")
        app.lbl_status = types.SimpleNamespace(configure=lambda **kwargs: calls.append(("status", kwargs)))
        app.lbl_substatus = types.SimpleNamespace(configure=lambda **kwargs: calls.append(("substatus", kwargs)))
        app.btn_rec = types.SimpleNamespace(configure=lambda **kwargs: calls.append(("rec_button", kwargs)))
        app.btn_play = types.SimpleNamespace(configure=lambda **kwargs: calls.append(("play_button", kwargs)))
        app.btn_pause = types.SimpleNamespace(configure=lambda **kwargs: calls.append(("pause_button", kwargs)))
        app._refresh_window_icon = lambda: calls.append("refresh_icon")
        app._update_rec_counter = lambda: calls.append("rec_counter")

        def start_recorder(*args, **kwargs):
            calls.append("recorder.start")

        app.recorder = types.SimpleNamespace(
            actions=[],
            start=start_recorder,
            capture_backend='raw_input',
        )

        ModernTinyTask.start_rec(app)

        self.assertLess(calls.index(("icon", "recording", True)), calls.index("snapshot"))
        self.assertLess(calls.index(("icon", "recording", True)), calls.index("recorder.start"))
