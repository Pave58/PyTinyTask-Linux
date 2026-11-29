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


_STUBBED_MODULES = (
    'core', 'core.action', 'core.player_coords', 'core.player_background', 'core.player_image',
    'core.player_variables', 'core.player_flow', 'core.player_sendinput',
    'pynput', 'pynput.mouse', 'pynput.keyboard',
)
_SAVED_MODULES = {name: sys.modules.get(name) for name in _STUBBED_MODULES}

_ensure_package('core', 'core')

if 'pynput' not in sys.modules:
    pynput_stub = types.ModuleType('pynput')
    sys.modules['pynput'] = pynput_stub
else:
    pynput_stub = sys.modules['pynput']

if 'pynput.mouse' not in sys.modules:
    mouse_stub = types.ModuleType('pynput.mouse')
    sys.modules['pynput.mouse'] = mouse_stub
else:
    mouse_stub = sys.modules['pynput.mouse']

if 'pynput.keyboard' not in sys.modules:
    keyboard_stub = types.ModuleType('pynput.keyboard')
    sys.modules['pynput.keyboard'] = keyboard_stub
else:
    keyboard_stub = sys.modules['pynput.keyboard']


class _DummyMouseController:
    def __init__(self):
        self.released = []

    def release(self, button):
        self.released.append(button)


class _DummyKeyboardController:
    def __init__(self):
        self.released = []

    def release(self, key):
        self.released.append(key)


mouse_stub.Controller = _DummyMouseController
mouse_stub.Button = types.SimpleNamespace(
    left='left_btn',
    right='right_btn',
    middle='middle_btn',
)
keyboard_stub.Controller = _DummyKeyboardController
keyboard_stub.Key = types.SimpleNamespace(
    ctrl='ctrl_key',
    ctrl_l='ctrl_l_key',
    ctrl_r='ctrl_r_key',
    shift='shift_key',
    shift_l='shift_l_key',
    shift_r='shift_r_key',
    alt='alt_key',
    alt_l='alt_l_key',
    alt_r='alt_r_key',
    cmd='cmd_key',
    cmd_l='cmd_l_key',
    cmd_r='cmd_r_key',
)
pynput_stub.mouse = mouse_stub
pynput_stub.keyboard = keyboard_stub


action_stub = types.ModuleType('core.action')


class DummyAction:
    def __init__(self, action_type='press', timestamp=0.0, **kwargs):
        self.type = action_type
        self.timestamp = timestamp
        self.data = kwargs

    def to_dict(self):
        return {
            'type': self.type,
            'timestamp': self.timestamp,
            'data': dict(self.data),
        }

    @staticmethod
    def from_dict(data):
        return DummyAction(
            data.get('type', 'press'),
            data.get('timestamp', 0.0),
            **dict(data.get('data', {})),
        )


action_stub.Action = DummyAction
action_stub.ALL_IMAGE_TYPES = set()
action_stub.FOREGROUND_IMAGE_TYPES = set()
action_stub.FLOW_CONTROL_TYPES = set()
sys.modules['core.action'] = action_stub

coords_stub = types.ModuleType('core.player_coords')
coords_stub.CoordResolverMixin = type('CoordResolverMixin', (), {})
sys.modules['core.player_coords'] = coords_stub

background_stub = types.ModuleType('core.player_background')
background_stub.BackgroundPlayerMixin = type('BackgroundPlayerMixin', (), {})
sys.modules['core.player_background'] = background_stub

image_stub = types.ModuleType('core.player_image')
image_stub.ImagePlayerMixin = type('ImagePlayerMixin', (), {})
image_stub.IMAGE_MATCHING_AVAILABLE = False
image_stub.ImageMatcher = None
sys.modules['core.player_image'] = image_stub

variables_stub = types.ModuleType('core.player_variables')


class VariablesMixin:
    def _init_variables(self):
        self._variables = {}


variables_stub.VariablesMixin = VariablesMixin
sys.modules['core.player_variables'] = variables_stub

flow_stub = types.ModuleType('core.player_flow')
flow_stub.FlowControlMixin = type('FlowControlMixin', (), {})
sys.modules['core.player_flow'] = flow_stub

sendinput_stub = types.ModuleType('core.player_sendinput')
sendinput_stub.send_mouse_delta = lambda *args, **kwargs: None
_mouse_move_calls = []
sendinput_stub.send_mouse_move_absolute = lambda *args, **kwargs: _mouse_move_calls.append((args, kwargs))
sendinput_stub.send_mouse_scroll = lambda *args, **kwargs: None
_send_key_calls = []
_send_key_vk_calls = []


def _record_send_key(*args, **kwargs):
    _send_key_calls.append((args, kwargs))


def _record_send_key_vk(*args, **kwargs):
    _send_key_vk_calls.append((args, kwargs))


sendinput_stub.send_key = _record_send_key
sendinput_stub.send_key_vk = _record_send_key_vk
_released_mouse = []
sendinput_stub.send_mouse_click = lambda button='left', pressed=True: _released_mouse.append((button, pressed))
sys.modules['core.player_sendinput'] = sendinput_stub


player_module = _load_module('core.player_cleanup', os.path.join('core', 'player.py'))
Player = player_module.Player
# The player talks to linuxio.compat; swap in the recording dummies for these tests.
player_module.mouse = mouse_stub
player_module.keyboard = keyboard_stub

# The stubs were only needed while core/player.py was being imported; restore sys.modules
# so other test modules see the real packages.
for _name, _module in _SAVED_MODULES.items():
    if _module is None:
        sys.modules.pop(_name, None)
    else:
        sys.modules[_name] = _module


class TestInputCleanup(unittest.TestCase):
    def test_release_all_inputs_releases_pressed_keys_and_buttons(self):
        _released_mouse.clear()
        player = Player()
        player._pressed_keys = {'a', 'Key.ctrl'}
        player._pressed_mouse_buttons = {'left', 'right'}

        player._release_all_inputs()

        self.assertEqual(player._pressed_keys, set())
        self.assertEqual(player._pressed_mouse_buttons, set())
        self.assertIn(('left', False), _released_mouse)
        self.assertIn(('right', False), _released_mouse)
        self.assertIn('a', player.keyboard_controller.released)
        self.assertIn('ctrl_key', player.keyboard_controller.released)
        self.assertIn('left_btn', player.mouse_controller.released)
        self.assertIn('right_btn', player.mouse_controller.released)

    def test_release_all_inputs_does_not_release_untracked_mouse_buttons(self):
        _released_mouse.clear()
        player = Player()

        player._release_all_inputs()

        self.assertEqual(_released_mouse, [])
        self.assertEqual(player.mouse_controller.released, [])

    def test_track_input_press_and_release_updates_state(self):
        player = Player()

        player._track_input_press(DummyAction('press', 0.0, key='Key.shift'))
        player._track_input_press(DummyAction('click', 0.0, button='middle'))
        self.assertIn('Key.shift', player._pressed_keys)
        self.assertIn('middle', player._pressed_mouse_buttons)

        player._track_input_release(DummyAction('key_release', 0.0, key='Key.shift'))
        player._track_input_release(DummyAction('release', 0.0, button='middle'))
        self.assertNotIn('Key.shift', player._pressed_keys)
        self.assertNotIn('middle', player._pressed_mouse_buttons)

    def test_playback_buttons_are_not_swapped_on_linux(self):
        # The virtual uinput device is not affected by per-device left-handed
        # settings, so recorded and replayed buttons map 1:1.
        player = Player()
        self.assertEqual(player._logical_to_physical_button('left'), 'left')
        self.assertEqual(player._logical_to_physical_button('right'), 'right')
        self.assertEqual(player._logical_to_physical_button('middle'), 'middle')

    def test_snapshot_preserves_original_action_sequence(self):
        player = Player()
        actions = [
            DummyAction('press', 0.2, key='a'),
            DummyAction('press', 0.1, key='b'),
        ]

        snapshot = player._snapshot_actions(actions)

        self.assertEqual(
            [action.data.get('key') for action in snapshot],
            ['a', 'b'],
        )

    def test_legacy_vk_255_print_screen_uses_vk_injection_path(self):
        _send_key_calls.clear()
        _send_key_vk_calls.clear()

        player = Player()
        player._playback_game_mode = False
        player._get_anchor_offset = lambda: (0, 0)
        player._resolve_coordinates = lambda action: (0, 0)
        player._decrement_anchor_scope = lambda: None

        player._execute_standard(
            DummyAction(
                'press',
                0.0,
                key='<vk:255>',
                vk=0xFF,
                scan_code=0xE037,
                game_mode_hybrid=True,
            )
        )
        player._execute_standard(
            DummyAction(
                'key_release',
                0.0,
                key='<vk:255>',
                vk=0xFF,
                scan_code=0xE037,
                game_mode_hybrid=True,
            )
        )

        self.assertEqual(_send_key_calls, [])
        self.assertEqual(
            _send_key_vk_calls,
            [
                ((0x2C,), {'is_down': True}),
                ((0x2C,), {'is_down': False}),
            ],
        )

    def test_game_mode_anchor_move_is_not_injected_as_absolute_mouse_move(self):
        _mouse_move_calls.clear()
        player = Player()
        player._playback_game_mode = True
        player._get_anchor_offset = lambda: (0, 0)
        player._resolve_coordinates = lambda action: (683, 371)
        decrement_calls = []
        player._decrement_anchor_scope = lambda: decrement_calls.append(True)

        player._execute_standard(
            DummyAction(
                'move',
                0.0,
                x=683,
                y=371,
                game_mode_hybrid=True,
                game_mode_anchor=True,
            )
        )

        self.assertEqual(_mouse_move_calls, [])
        self.assertEqual(decrement_calls, [True])

    def test_game_mode_normal_move_still_uses_absolute_mouse_move(self):
        _mouse_move_calls.clear()
        player = Player()
        player._playback_game_mode = True
        player._get_anchor_offset = lambda: (0, 0)
        player._resolve_coordinates = lambda action: (100, 200)
        player._decrement_anchor_scope = lambda: None

        player._execute_standard(
            DummyAction(
                'move',
                0.0,
                x=100,
                y=200,
                game_mode_hybrid=True,
            )
        )

        self.assertEqual(_mouse_move_calls, [((100, 200), {})])
