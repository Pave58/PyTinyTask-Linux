import importlib.util
import os
import sys
import threading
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
    mouse_stub = types.ModuleType('pynput.mouse')
    mouse_stub.Listener = object
    mouse_stub.Button = types.SimpleNamespace(left='left', right='right', middle='middle')
    keyboard_stub = types.ModuleType('pynput.keyboard')
    keyboard_stub.Listener = object
    keyboard_stub.GlobalHotKeys = object
    keyboard_stub.Key = object
    pynput_stub.mouse = mouse_stub
    pynput_stub.keyboard = keyboard_stub
    sys.modules['pynput'] = pynput_stub
    sys.modules['pynput.mouse'] = mouse_stub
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


ui_module = _load_module('ui.modern_tinytask_hotkeys', os.path.join('ui', 'modern_tinytask.py'))
ModernTinyTask = ui_module.ModernTinyTask

if previous_action_module is not None:
    sys.modules['core.action'] = previous_action_module
else:
    del sys.modules['core.action']


class _DummyVar:
    def __init__(self, value):
        self.value = str(value)

    def get(self):
        return self.value

    def set(self, value):
        self.value = str(value)


class _DummyConfigurable:
    def __init__(self):
        self.state = None
        self.text = None
        self.calls = []

    def configure(self, **kwargs):
        self.calls.append(kwargs)
        if 'state' in kwargs:
            self.state = kwargs['state']
        if 'text' in kwargs:
            self.text = kwargs['text']


class _DummyGridWidget:
    def __init__(self):
        self.visible = True
        self.grid_calls = []

    def grid(self, **kwargs):
        self.grid_calls.append(kwargs)
        self.visible = True

    def grid_remove(self):
        self.visible = False


class TestHotkeyGuards(unittest.TestCase):
    def _make_app(self):
        app = types.SimpleNamespace(
            _hotkey_guard_lock=threading.Lock(),
            _hotkey_debounce_seconds=0.15,
            _hotkey_pressed=set(),
            _last_hotkey_at={},
            _binding_hotkey=False,
            settings={
                'rec_hotkey': 'x',
                'play_hotkey': '<f12>',
                'pause_hotkey': "'",
            },
        )
        app._run_on_ui_thread = lambda callback: callback()
        app._clear_hotkey_state = lambda: ModernTinyTask._clear_hotkey_state(app)
        app._release_hotkey = lambda hotkey_name: ModernTinyTask._release_hotkey(app, hotkey_name)
        app._resolve_hotkey_vk = lambda hotkey_str: ModernTinyTask._resolve_hotkey_vk(hotkey_str)
        return app

    def test_edge_triggered_hotkey_ignores_repeat_until_release(self):
        app = self._make_app()
        calls = []

        callback = lambda: calls.append('hit')

        ModernTinyTask._dispatch_hotkey(app, 'rec_hotkey', callback, edge_trigger=True)
        ModernTinyTask._dispatch_hotkey(app, 'rec_hotkey', callback, edge_trigger=True)
        self.assertEqual(calls, ['hit'])

        ModernTinyTask._release_hotkey(app, 'rec_hotkey')
        ModernTinyTask._dispatch_hotkey(app, 'rec_hotkey', callback, edge_trigger=True)
        self.assertEqual(calls, ['hit', 'hit'])

    def test_binding_mode_blocks_hotkey_dispatch(self):
        app = self._make_app()
        app._binding_hotkey = True
        calls = []

        ModernTinyTask._dispatch_hotkey(app, 'play_hotkey', lambda: calls.append('hit'), edge_trigger=True)
        self.assertEqual(calls, [])

    def test_release_callbacks_clear_each_matching_hotkey(self):
        app = self._make_app()
        app._hotkey_pressed = {'rec_hotkey', 'play_hotkey', 'pause_hotkey'}

        callbacks = ModernTinyTask._get_hotkey_release_callbacks(app)

        rec_vk = ModernTinyTask._resolve_hotkey_vk('x')
        play_vk = ModernTinyTask._resolve_hotkey_vk('<f12>')
        pause_vk = ModernTinyTask._resolve_hotkey_vk("'")

        self.assertIn(rec_vk, callbacks)
        self.assertIn(play_vk, callbacks)
        self.assertIn(pause_vk, callbacks)

        callbacks[rec_vk]()
        callbacks[play_vk]()
        callbacks[pause_vk]()

        self.assertEqual(app._hotkey_pressed, set())

    def test_backslash_hotkey_includes_oem102_raw_input_fallback(self):
        app = self._make_app()
        app.settings['rec_hotkey'] = '\\'

        vk_codes = ModernTinyTask._get_hotkey_vk_codes(app)
        key_strings = ModernTinyTask._get_hotkey_key_strings(app)

        self.assertIn(0xE2, vk_codes)
        self.assertIn('<vk:226>', key_strings)

    def test_pynput_key_to_hotkey_string_handles_function_keys(self):
        self.assertEqual(
            ModernTinyTask._pynput_key_to_hotkey_string(types.SimpleNamespace(name='f12')),
            '<f12>',
        )
        self.assertEqual(
            ModernTinyTask._pynput_key_to_hotkey_string(types.SimpleNamespace(char='x')),
            'x',
        )


class TestRecordingRestoreHistory(unittest.TestCase):
    def _make_app(self):
        app = types.SimpleNamespace(
            recorder=types.SimpleNamespace(recording=False, actions=[]),
            previous_actions=None,
            future_actions=None,
            btn_undo_rec=_DummyConfigurable(),
            btn_redo_rec=_DummyConfigurable(),
            lbl_substatus=_DummyConfigurable(),
        )
        app._refresh_recording_restore_controls = lambda: ModernTinyTask._refresh_recording_restore_controls(app)
        app._clear_recording_restore_history = lambda: ModernTinyTask._clear_recording_restore_history(app)
        app._snapshot_recording_restore_history = lambda: ModernTinyTask._snapshot_recording_restore_history(app)
        return app

    def test_snapshot_history_tracks_previous_actions_and_clears_redo(self):
        app = self._make_app()
        app.recorder.actions = ['before-1', 'before-2']
        app.future_actions = ['stale-redo']

        ModernTinyTask._snapshot_recording_restore_history(app)

        self.assertEqual(app.previous_actions, ['before-1', 'before-2'])
        self.assertIsNone(app.future_actions)
        self.assertEqual(app.btn_undo_rec.state, 'normal')
        self.assertEqual(app.btn_redo_rec.state, 'disabled')

    def test_undo_and_redo_swap_recording_snapshots(self):
        app = self._make_app()
        app.recorder.actions = ['after-1', 'after-2']
        app.previous_actions = ['before']

        self.assertTrue(ModernTinyTask.undo_last_recording(app))
        self.assertEqual(app.recorder.actions, ['before'])
        self.assertIsNone(app.previous_actions)
        self.assertEqual(app.future_actions, ['after-1', 'after-2'])
        self.assertEqual(app.btn_undo_rec.state, 'disabled')
        self.assertEqual(app.btn_redo_rec.state, 'normal')
        self.assertEqual(app.lbl_substatus.text, '1 actions')

        self.assertTrue(ModernTinyTask.redo_last_recording(app))
        self.assertEqual(app.recorder.actions, ['after-1', 'after-2'])
        self.assertEqual(app.previous_actions, ['before'])
        self.assertIsNone(app.future_actions)
        self.assertEqual(app.btn_undo_rec.state, 'normal')
        self.assertEqual(app.btn_redo_rec.state, 'disabled')
        self.assertEqual(app.lbl_substatus.text, '2 actions')

    def test_restored_autosaves_provide_two_undo_steps(self):
        app = self._make_app()
        app.recorder.actions = ['newest']
        app._recording_restore_undo_stack = [
            {'actions': ['oldest'], 'footage': None},
            {'actions': ['middle'], 'footage': None},
        ]
        app._recording_restore_redo_stack = []
        ModernTinyTask._sync_recording_restore_legacy_fields(app)

        self.assertEqual(app.previous_actions, ['middle'])

        self.assertTrue(ModernTinyTask.undo_last_recording(app))
        self.assertEqual(app.recorder.actions, ['middle'])
        self.assertEqual(app.previous_actions, ['oldest'])
        self.assertEqual(app.future_actions, ['newest'])

        self.assertTrue(ModernTinyTask.undo_last_recording(app))
        self.assertEqual(app.recorder.actions, ['oldest'])
        self.assertIsNone(app.previous_actions)
        self.assertEqual(app.future_actions, ['middle'])

        self.assertTrue(ModernTinyTask.redo_last_recording(app))
        self.assertEqual(app.recorder.actions, ['middle'])
        self.assertEqual(app.previous_actions, ['oldest'])
        self.assertEqual(app.future_actions, ['newest'])

    def test_restore_controls_disable_while_recording_and_actions_do_not_change(self):
        app = self._make_app()
        app.recorder.recording = True
        app.recorder.actions = ['current']
        app.previous_actions = ['before']
        app.future_actions = ['after']

        ModernTinyTask._refresh_recording_restore_controls(app)

        self.assertEqual(app.btn_undo_rec.state, 'disabled')
        self.assertEqual(app.btn_redo_rec.state, 'disabled')
        self.assertFalse(ModernTinyTask.undo_last_recording(app))
        self.assertFalse(ModernTinyTask.redo_last_recording(app))
        self.assertEqual(app.recorder.actions, ['current'])

    def test_unsaved_recording_limit_entry_is_sanitized(self):
        app = types.SimpleNamespace(
            settings={'unsaved_recording_limit': 3},
            var_unsaved_recording_limit=_DummyVar('99'),
        )

        self.assertEqual(ModernTinyTask._sanitize_unsaved_recording_limit_var(app), 25)
        self.assertEqual(app.var_unsaved_recording_limit.get(), '25')

        app.var_unsaved_recording_limit.set('abc')
        self.assertEqual(ModernTinyTask._sanitize_unsaved_recording_limit_var(app), 25)
        self.assertEqual(app.var_unsaved_recording_limit.get(), '25')


class TestSettingsTabNavigation(unittest.TestCase):
    def test_settings_gear_toggles_tab_and_syncs_on_close(self):
        main_frames = [_DummyGridWidget(), _DummyGridWidget()]
        settings_tab_frame = _DummyGridWidget()
        settings_tab_frame.visible = False
        calls = []
        app = types.SimpleNamespace(
            _main_view_frames=tuple(main_frames),
            settings_tab_frame=settings_tab_frame,
            update_settings_from_ui=lambda: calls.append('sync'),
            main_scroll_frame=types.SimpleNamespace(
                grid_rowconfigure=lambda row, weight=0: calls.append(('row', row, weight)),
            ),
        )

        ModernTinyTask.toggle_settings_tab(app)

        self.assertTrue(app._settings_tab_open)
        self.assertTrue(settings_tab_frame.visible)
        self.assertEqual(settings_tab_frame.grid_calls[-1], {'sticky': 'nsew'})
        self.assertTrue(all(not frame.visible for frame in main_frames))

        ModernTinyTask.toggle_settings_tab(app)

        self.assertFalse(app._settings_tab_open)
        self.assertFalse(settings_tab_frame.visible)
        self.assertTrue(all(frame.visible for frame in main_frames))
        self.assertEqual(calls, [('row', 1, 1), 'sync', ('row', 1, 0)])


class TestPlaybackGuards(unittest.TestCase):
    def test_toggle_play_ignores_new_start_while_play_starting(self):
        calls = []
        app = types.SimpleNamespace(
            _countdown_id=None,
            _playlist_start_pending=False,
            _playlist_active=False,
            playlist_player=types.SimpleNamespace(
                running=False,
                has_active_worker=lambda: False,
                stop=lambda: calls.append('playlist_stop'),
            ),
            _play_pending=False,
            _play_starting=True,
            player=types.SimpleNamespace(
                playing=False,
                has_active_worker=lambda: False,
                stop=lambda: calls.append('player_stop'),
            ),
            start_play=lambda: calls.append('start_play'),
            _ui_reset_play=lambda: calls.append('ui_reset'),
        )

        ModernTinyTask.toggle_play(app)

        self.assertEqual(calls, [])

    def test_toggle_play_starts_armed_playlist_target(self):
        calls = []
        playlist = types.SimpleNamespace(name='Test Playlist', entries=[object()])
        app = types.SimpleNamespace(
            _countdown_id=None,
            _playlist_start_pending=False,
            _playlist_active=False,
            playlist_player=types.SimpleNamespace(
                running=False,
                has_active_worker=lambda: False,
                stop=lambda: calls.append('playlist_stop'),
            ),
            _play_pending=False,
            _play_starting=False,
            player=types.SimpleNamespace(
                playing=False,
                has_active_worker=lambda: False,
                stop=lambda: calls.append('player_stop'),
            ),
            start_play=lambda: calls.append('start_play'),
            _on_playlist_play=lambda selected: calls.append(('playlist_play', selected)),
            _get_playlist_play_target=lambda: playlist,
            _ui_reset_play=lambda: calls.append('ui_reset'),
        )

        ModernTinyTask.toggle_play(app)

        self.assertEqual(calls, [('playlist_play', playlist)])

    def test_start_play_clears_play_starting_on_launch_failure(self):
        app = types.SimpleNamespace(
            _play_starting=False,
            player=types.SimpleNamespace(has_active_worker=lambda: False),
            recorder=types.SimpleNamespace(actions=[types.SimpleNamespace(type='click', timestamp=1.0)]),
            var_loops=_DummyVar('1'),
            var_speed=_DummyVar('1.0'),
            var_start_delay=_DummyVar('0'),
            switch_game_mode=types.SimpleNamespace(get=lambda: False),
            _confirm_action_validation=lambda *args, **kwargs: (True, []),
            lbl_substatus=types.SimpleNamespace(configure=lambda **kwargs: None),
            _start_play_countdown=lambda *args, **kwargs: None,
            _execute_play=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('boom')),
        )

        with self.assertRaises(RuntimeError):
            ModernTinyTask.start_play(app)

        self.assertFalse(app._play_starting)

    def test_start_play_routes_opted_in_macro_to_isolated_backend(self):
        calls = []
        app = types.SimpleNamespace(
            _play_starting=False,
            player=types.SimpleNamespace(has_active_worker=lambda: False),
            recorder=types.SimpleNamespace(actions=[types.SimpleNamespace(type='click', timestamp=1.0)]),
            var_loops=_DummyVar('1'),
            var_speed=_DummyVar('1.0'),
            var_start_delay=_DummyVar('0'),
            switch_game_mode=types.SimpleNamespace(get=lambda: False),
            switch_isolated_playback=types.SimpleNamespace(get=lambda: True),
            _confirm_action_validation=lambda *args, **kwargs: (True, []),
            lbl_substatus=types.SimpleNamespace(configure=lambda **kwargs: None),
            _execute_play=lambda *args, **kwargs: calls.append(args),
        )

        ModernTinyTask.start_play(app)

        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][2])

    def test_execute_play_returns_when_launch_was_cancelled(self):
        calls = []
        app = types.SimpleNamespace(
            _countdown_id='countdown',
            _play_starting=False,
            player=types.SimpleNamespace(play=lambda *args, **kwargs: calls.append('player.play')),
        )

        ModernTinyTask._execute_play(app, 1, 1.0, False, None, False, False)

        self.assertIsNone(app._countdown_id)
        self.assertEqual(calls, [])

    def test_start_rec_is_ignored_while_playback_is_active(self):
        calls = []
        app = types.SimpleNamespace(
            _play_starting=False,
            _play_pending=False,
            player=types.SimpleNamespace(
                playing=True,
                has_active_worker=lambda: False,
            ),
            _playlist_start_pending=False,
            _playlist_active=False,
            playlist_player=types.SimpleNamespace(
                running=False,
                has_active_worker=lambda: False,
            ),
            lbl_substatus=types.SimpleNamespace(configure=lambda **kwargs: calls.append(kwargs)),
        )
        app._playback_runtime_active = lambda: ModernTinyTask._playback_runtime_active(app)

        ModernTinyTask.start_rec(app)

        self.assertEqual(calls, [{'text': 'Stop playback before recording'}])

    def test_start_rec_is_ignored_while_playback_finish_is_pending(self):
        calls = []
        app = types.SimpleNamespace(
            _play_starting=False,
            _play_pending=True,
            player=types.SimpleNamespace(
                playing=False,
                has_active_worker=lambda: False,
            ),
            _playlist_start_pending=False,
            _playlist_active=False,
            playlist_player=types.SimpleNamespace(
                running=False,
                has_active_worker=lambda: False,
            ),
            lbl_substatus=types.SimpleNamespace(configure=lambda **kwargs: calls.append(kwargs)),
        )
        app._playback_runtime_active = lambda: ModernTinyTask._playback_runtime_active(app)

        ModernTinyTask.start_rec(app)

        self.assertEqual(calls, [{'text': 'Stop playback before recording'}])

    def test_toggle_play_restarts_after_pending_finish_when_clicked_again(self):
        calls = []
        app = types.SimpleNamespace(
            _countdown_id=None,
            _playlist_start_pending=False,
            _playlist_active=False,
            playlist_player=types.SimpleNamespace(
                running=False,
                has_active_worker=lambda: False,
                stop=lambda: calls.append('playlist_stop'),
            ),
            _play_pending=True,
            _play_starting=False,
            player=types.SimpleNamespace(
                playing=False,
                has_active_worker=lambda: False,
                stop=lambda: calls.append('player_stop'),
            ),
            start_play=lambda: calls.append('start_play'),
            _ui_reset_play=lambda: calls.append('ui_reset'),
        )

        ModernTinyTask.toggle_play(app)

        self.assertEqual(calls, ['ui_reset', 'start_play'])


class TestShutdownGuards(unittest.TestCase):
    def test_on_closing_stops_runtime_resources(self):
        calls = []

        class _Listener:
            def __init__(self, name, joinable=False):
                self.name = name
                self.joinable = joinable

            def stop(self):
                calls.append(f'{self.name}.stop')

            def join(self, timeout=None):
                calls.append((f'{self.name}.join', timeout))

        app = types.SimpleNamespace(
            _countdown_id='countdown',
            _rec_timer_id='rec_timer',
            _isolated_start_thread=None,
            _isolated_start_cancelled=False,
            after_cancel=lambda timer_id: calls.append(('after_cancel', timer_id)),
            _binding_hotkey=True,
            _clear_hotkey_state=lambda: calls.append('clear_hotkeys'),
            hotkey_listener=_Listener('hotkey'),
            _fallback_listener=_Listener('fallback'),
            _bind_listener=_Listener('bind', joinable=True),
            recorder=types.SimpleNamespace(recording=True, stop=lambda: calls.append('recorder.stop')),
            playlist_player=types.SimpleNamespace(
                stop=lambda: calls.append('playlist.stop'),
                wait=lambda timeout=None: calls.append(('playlist.wait', timeout)),
            ),
            player=types.SimpleNamespace(
                stop=lambda: calls.append('player.stop'),
                wait=lambda timeout=None: calls.append(('player.wait', timeout)),
            ),
            _close_isolated_session=lambda: calls.append('isolated.close'),
            save_config=lambda: calls.append('save_config'),
            destroy=lambda: calls.append('destroy'),
        )

        ModernTinyTask.on_closing(app)

        self.assertFalse(app._binding_hotkey)
        self.assertIsNone(app._countdown_id)
        self.assertIsNone(app._rec_timer_id)
        self.assertIsNone(app.hotkey_listener)
        self.assertIsNone(app._fallback_listener)
        self.assertIsNone(app._bind_listener)
        self.assertIn(('after_cancel', 'countdown'), calls)
        self.assertIn(('after_cancel', 'rec_timer'), calls)
        self.assertIn('recorder.stop', calls)
        self.assertIn(('playlist.wait', 2.0), calls)
        self.assertIn(('player.wait', 2.0), calls)
        self.assertEqual(calls[-1], 'destroy')


class TestPlaylistHandoffGuards(unittest.TestCase):
    def test_playlist_waits_for_player_worker_before_start(self):
        calls = []
        app = types.SimpleNamespace(
            _playlist_start_pending=True,
            player=types.SimpleNamespace(wait=lambda timeout=0: True),
            _start_playlist_playback=lambda *args: calls.append(args),
            after=lambda delay, callback: calls.append(('after', delay)),
        )

        ModernTinyTask._wait_for_player_then_start_playlist(
            app,
            'playlist',
            False,
            None,
            '',
            '',
            False,
            False,
        )

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], 'playlist')

    def test_playlist_play_requests_player_stop_before_handoff(self):
        calls = []
        app = types.SimpleNamespace(
            _countdown_id=None,
            _playlist_start_pending=False,
            _playlist_active=False,
            playlist_player=types.SimpleNamespace(
                running=False,
                has_active_worker=lambda: False,
                stop=lambda: calls.append('playlist.stop'),
            ),
            switch_game_mode=types.SimpleNamespace(get=lambda: False),
            player=types.SimpleNamespace(
                playing=True,
                has_active_worker=lambda: True,
                stop=lambda: calls.append('player.stop'),
            ),
            _wait_for_player_then_start_playlist=lambda *args: calls.append(('wait_for_player', args[0])),
            _start_playlist_playback=lambda *args: calls.append('start_playlist_now'),
            _ui_reset_play=lambda: calls.append('ui_reset'),
            after_cancel=lambda timer_id: calls.append(('after_cancel', timer_id)),
        )

        playlist = types.SimpleNamespace(name='Demo')
        ModernTinyTask._on_playlist_play(app, playlist)

        self.assertTrue(app._playlist_start_pending)
        self.assertIn('player.stop', calls)
        self.assertIn(('wait_for_player', playlist), calls)
        self.assertNotIn('start_playlist_now', calls)
