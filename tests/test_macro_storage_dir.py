import importlib.util
import json
import os
import sys
import shutil
import tempfile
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

_STUB_MODULES = ('core.action', 'core.playlist_player', 'editors.playlist_editor',
                 'utils.windows_utils', 'customtkinter', 'pynput', 'pynput.keyboard')
_saved_stub_modules = {name: sys.modules.get(name) for name in _STUB_MODULES}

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
_MISSING = object()
_saved_core_attrs = {
    name: getattr(core_stub, name, _MISSING)
    for name in ('Action', 'Recorder', 'Player')
}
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
_saved_editors_attr = getattr(editors_stub, 'VisualMacroMaker', _MISSING)
editors_stub.VisualMacroMaker = object

playlist_editor_stub = types.ModuleType('editors.playlist_editor')
playlist_editor_stub.PlaylistEditor = object
sys.modules['editors.playlist_editor'] = playlist_editor_stub

windows_utils_stub = types.ModuleType('utils.windows_utils')
windows_utils_stub.get_open_windows = lambda: []
windows_utils_stub.get_scan_code = lambda vk: 0
sys.modules['utils.windows_utils'] = windows_utils_stub


def _restore_stubs():
    """Undo the import stubs once the UI module has been loaded.

    Leaving them installed would hide the real ``core.action.Action`` from
    later test modules in the same process.
    """
    for name, module in _saved_stub_modules.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module
    for name, value in _saved_core_attrs.items():
        if value is _MISSING:
            if hasattr(core_stub, name):
                delattr(core_stub, name)
        else:
            setattr(core_stub, name, value)
    if _saved_editors_attr is _MISSING:
        if hasattr(editors_stub, 'VisualMacroMaker'):
            delattr(editors_stub, 'VisualMacroMaker')
    else:
        editors_stub.VisualMacroMaker = _saved_editors_attr


try:
    ui_module = _load_module('ui.modern_tinytask_storage', os.path.join('ui', 'modern_tinytask.py'))
finally:
    _restore_stubs()
MACROS_DIR_NAME = ui_module.MACROS_DIR_NAME
AUTOSAVES_DIR_NAME = ui_module.AUTOSAVES_DIR_NAME
UNSAVED_RECORDING_PREFIX = ui_module.UNSAVED_RECORDING_PREFIX
UNSAVED_RECORDING_MAX_LIMIT = ui_module.UNSAVED_RECORDING_MAX_LIMIT
ModernTinyTask = ui_module.ModernTinyTask
ensure_macros_dir = ui_module.ensure_macros_dir
ensure_unsaved_recordings_dir = ui_module.ensure_unsaved_recordings_dir
get_app_base_dir = ui_module.get_app_base_dir
get_macros_dir = ui_module.get_macros_dir
get_unsaved_recordings_dir = ui_module.get_unsaved_recordings_dir
normalize_unsaved_recording_limit = ui_module.normalize_unsaved_recording_limit
prune_unsaved_recording_autosaves = ui_module.prune_unsaved_recording_autosaves


class _DummyAction:
    def __init__(self, action_type, timestamp):
        self.action_type = action_type
        self.timestamp = timestamp

    def to_dict(self):
        return {
            "type": self.action_type,
            "timestamp": self.timestamp,
            "data": {"x": 10, "y": 20},
        }


class _DummyConfigurable:
    def configure(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)


class MacroStorageDirTests(unittest.TestCase):
    def test_normalize_unsaved_recording_limit_enforces_supported_range(self):
        self.assertEqual(normalize_unsaved_recording_limit("5"), 5)
        self.assertEqual(normalize_unsaved_recording_limit(0), 1)
        self.assertEqual(normalize_unsaved_recording_limit(99), UNSAVED_RECORDING_MAX_LIMIT)
        self.assertEqual(normalize_unsaved_recording_limit("2.5", default=7), 7)

    def test_get_app_base_dir_points_to_pytinytask_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {'PYTINYTASK_DATA_DIR': tmp}):
                base_dir = get_app_base_dir()
                self.assertEqual(os.path.abspath(base_dir), os.path.abspath(tmp))
                self.assertTrue(os.path.isdir(base_dir))

    def test_get_macros_dir_uses_macros_folder_name(self):
        macros_dir = get_macros_dir()

        self.assertEqual(os.path.basename(macros_dir), MACROS_DIR_NAME)

    def test_ensure_macros_dir_creates_folder_under_custom_base_dir(self):
        temp_dir = os.path.join(TESTS_DIR, 'tmp-macro-storage')
        if os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)

        try:
            macros_dir = ensure_macros_dir(temp_dir)

            self.assertEqual(macros_dir, os.path.join(temp_dir, MACROS_DIR_NAME))
            self.assertTrue(os.path.isdir(macros_dir))
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_ensure_unsaved_recordings_dir_creates_autosaves_under_macros(self):
        temp_dir = os.path.join(TESTS_DIR, 'tmp-macro-autosaves')
        if os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)

        try:
            autosaves_dir = ensure_unsaved_recordings_dir(temp_dir)

            self.assertEqual(
                autosaves_dir,
                os.path.join(temp_dir, MACROS_DIR_NAME, AUTOSAVES_DIR_NAME),
            )
            self.assertTrue(os.path.isdir(autosaves_dir))
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_prune_unsaved_recording_autosaves_keeps_newest_three_with_sidecars(self):
        temp_dir = os.path.join(TESTS_DIR, 'tmp-macro-autosave-prune')
        if os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)

        try:
            autosaves_dir = ensure_unsaved_recordings_dir(temp_dir)
            created = []
            for idx in range(5):
                macro_path = os.path.join(
                    autosaves_dir,
                    f"{UNSAVED_RECORDING_PREFIX}20260502_12000{idx}.json",
                )
                with open(macro_path, 'w', encoding='utf-8') as handle:
                    handle.write("{}")
                sidecar_path = ui_module.get_sidecar_path_for_macro(macro_path)
                with open(sidecar_path, 'w', encoding='utf-8') as handle:
                    handle.write("sidecar")
                os.utime(macro_path, (1000 + idx, 1000 + idx))
                os.utime(sidecar_path, (1000 + idx, 1000 + idx))
                created.append((macro_path, sidecar_path))

            kept = prune_unsaved_recording_autosaves(base_dir=temp_dir)

            self.assertEqual(len(kept), 3)
            for macro_path, sidecar_path in created[:2]:
                self.assertFalse(os.path.exists(macro_path))
                self.assertFalse(os.path.exists(sidecar_path))
            for macro_path, sidecar_path in created[2:]:
                self.assertTrue(os.path.exists(macro_path))
                self.assertTrue(os.path.exists(sidecar_path))
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_write_macro_payload_file_writes_recovery_payload(self):
        temp_dir = os.path.join(TESTS_DIR, 'tmp-macro-autosave-write')
        if os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)

        try:
            autosaves_dir = ensure_unsaved_recordings_dir(temp_dir)
            macro_path = os.path.join(
                autosaves_dir,
                f"{UNSAVED_RECORDING_PREFIX}20260502_120000.json",
            )

            result = ui_module._write_macro_payload_file(
                macro_path,
                [_DummyAction("click", 0.5)],
                extra_payload={"autosave": {"kind": "unsaved_recording"}},
            )

            self.assertEqual(result["path"], macro_path)
            self.assertEqual(result["footage_count"], 0)
            self.assertIsNone(result["footage_path"])
            with open(macro_path, 'r', encoding='utf-8') as handle:
                payload = json.load(handle)
            self.assertEqual(payload["actions"][0]["type"], "click")
            self.assertEqual(payload["autosave"]["kind"], "unsaved_recording")
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_restore_unsaved_recording_autosaves_loads_newest_and_two_undos(self):
        temp_dir = os.path.join(TESTS_DIR, 'tmp-macro-autosave-restore')
        if os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)

        original_deserialize = ui_module.deserialize_actions_payload

        def fake_deserialize(payload, source=''):
            raw_actions = payload.get("actions", []) if isinstance(payload, dict) else []
            actions = [item.get("data", {}).get("label") for item in raw_actions if isinstance(item, dict)]
            return actions, [], len(raw_actions)

        try:
            autosaves_dir = ensure_unsaved_recordings_dir(temp_dir)
            labels = ["oldest", "middle", "newest"]
            paths = []
            for idx, label in enumerate(labels):
                macro_path = os.path.join(
                    autosaves_dir,
                    f"{UNSAVED_RECORDING_PREFIX}20260502_12000{idx}.json",
                )
                payload = {
                    "schema_version": 2,
                    "actions": [
                        {
                            "type": "click",
                            "timestamp": idx,
                            "data": {"label": label},
                        }
                    ],
                    "autosave": {"kind": "unsaved_recording"},
                }
                with open(macro_path, 'w', encoding='utf-8') as handle:
                    json.dump(payload, handle)
                os.utime(macro_path, (1000 + idx, 1000 + idx))
                paths.append(macro_path)

            ui_module.deserialize_actions_payload = fake_deserialize
            app = types.SimpleNamespace(
                recorder=types.SimpleNamespace(
                    recording=False,
                    actions=[],
                    footage_frames=[],
                    footage_store_path=None,
                    _footage_frame_count=0,
                ),
                previous_actions=None,
                future_actions=None,
                previous_footage=None,
                future_footage=None,
                lbl_substatus=_DummyConfigurable(),
                btn_undo_rec=_DummyConfigurable(),
                btn_redo_rec=_DummyConfigurable(),
            )

            restored = ModernTinyTask._restore_unsaved_recording_autosaves(app, base_dir=temp_dir)

            self.assertEqual(restored["path"], paths[-1])
            self.assertEqual(app.recorder.actions, ["newest"])
            self.assertEqual(
                [entry["actions"] for entry in app._recording_restore_undo_stack],
                [["oldest"], ["middle"]],
            )
            self.assertEqual(app.previous_actions, ["middle"])
            self.assertIsNone(app.future_actions)
            self.assertEqual(app._current_recording_autosave_path, paths[-1])
            self.assertEqual(app.btn_undo_rec.state, "normal")
            self.assertEqual(app.btn_redo_rec.state, "disabled")
            self.assertEqual(app.lbl_substatus.text, "Recovered unsaved recording: 1 actions")
        finally:
            ui_module.deserialize_actions_payload = original_deserialize
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_restore_unsaved_recording_autosaves_respects_custom_limit(self):
        temp_dir = os.path.join(TESTS_DIR, 'tmp-macro-autosave-restore-limit')
        if os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)

        original_deserialize = ui_module.deserialize_actions_payload

        def fake_deserialize(payload, source=''):
            raw_actions = payload.get("actions", []) if isinstance(payload, dict) else []
            actions = [item.get("data", {}).get("label") for item in raw_actions if isinstance(item, dict)]
            return actions, [], len(raw_actions)

        try:
            autosaves_dir = ensure_unsaved_recordings_dir(temp_dir)
            paths = []
            for idx in range(5):
                macro_path = os.path.join(
                    autosaves_dir,
                    f"{UNSAVED_RECORDING_PREFIX}20260502_13000{idx}.json",
                )
                with open(macro_path, 'w', encoding='utf-8') as handle:
                    json.dump(
                        {
                            "schema_version": 2,
                            "actions": [
                                {
                                    "type": "click",
                                    "timestamp": idx,
                                    "data": {"label": f"macro-{idx}"},
                                }
                            ],
                            "autosave": {"kind": "unsaved_recording"},
                        },
                        handle,
                    )
                os.utime(macro_path, (1000 + idx, 1000 + idx))
                paths.append(macro_path)

            ui_module.deserialize_actions_payload = fake_deserialize
            app = types.SimpleNamespace(
                settings={
                    "unsaved_recording_recovery": True,
                    "unsaved_recording_limit": 4,
                },
                recorder=types.SimpleNamespace(
                    recording=False,
                    actions=[],
                    footage_frames=[],
                    footage_store_path=None,
                    _footage_frame_count=0,
                ),
                previous_actions=None,
                future_actions=None,
                previous_footage=None,
                future_footage=None,
                lbl_substatus=_DummyConfigurable(),
                btn_undo_rec=_DummyConfigurable(),
                btn_redo_rec=_DummyConfigurable(),
            )

            restored = ModernTinyTask._restore_unsaved_recording_autosaves(app, base_dir=temp_dir)

            self.assertEqual(restored["path"], paths[-1])
            self.assertFalse(os.path.exists(paths[0]))
            self.assertEqual(app.recorder.actions, ["macro-4"])
            self.assertEqual(
                [entry["actions"] for entry in app._recording_restore_undo_stack],
                [["macro-1"], ["macro-2"], ["macro-3"]],
            )
            self.assertEqual(app.previous_actions, ["macro-3"])
        finally:
            ui_module.deserialize_actions_payload = original_deserialize
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_restore_unsaved_recording_autosaves_skips_when_disabled(self):
        temp_dir = os.path.join(TESTS_DIR, 'tmp-macro-autosave-disabled')
        if os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)

        try:
            autosaves_dir = ensure_unsaved_recordings_dir(temp_dir)
            macro_path = os.path.join(
                autosaves_dir,
                f"{UNSAVED_RECORDING_PREFIX}20260502_140000.json",
            )
            with open(macro_path, 'w', encoding='utf-8') as handle:
                json.dump({"schema_version": 2, "actions": [], "autosave": {"kind": "unsaved_recording"}}, handle)

            app = types.SimpleNamespace(
                settings={
                    "unsaved_recording_recovery": False,
                    "unsaved_recording_limit": 3,
                },
                recorder=types.SimpleNamespace(actions=[]),
            )

            self.assertIsNone(ModernTinyTask._restore_unsaved_recording_autosaves(app, base_dir=temp_dir))
            self.assertEqual(app.recorder.actions, [])
            self.assertTrue(os.path.exists(macro_path))
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
