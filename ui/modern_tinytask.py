"""
ModernTinyTask - Main PyTinyTask interface
Extracted and refactored from the original main.py
"""

import customtkinter as ctk
import tkinter as tk
from tkinter import filedialog, messagebox
import threading
import queue
import json
import math
import os
import re
import ctypes
import ctypes.util
import shlex
import time
import logging
from linuxio.compat import keyboard
from linuxio import system as linux_system
from linuxio import screen as linux_screen
from linuxio import applications as linux_applications

from linuxio import compositor as linux_compositor
from linuxio.headless_sway import HeadlessSwaySession

from core import Action, Recorder, Player
from core.action import (
    clone_actions,
    relative_mouse_path,
    collect_action_validation_issues,
    deserialize_actions_payload,
    summarize_validation_issues,
)
from core.footage import (
    FOOTAGE_COMPRESSED_STORAGE,
    FOOTAGE_EXTERNAL_SCHEMA_VERSION,
    FootageStore,
    build_external_footage_payload,
    build_macro_payload,
    clone_footage_frames,
    copy_footage_source_to_temp,
    create_temp_footage_store,
    delete_footage_store,
    export_footage_store,
    get_external_footage_path,
    get_sidecar_path_for_macro,
    read_compressed_footage_header,
)
from core.playlist_player import PlaylistPlayer
from editors import VisualMacroMaker
from editors.playlist_editor import PlaylistEditor
from utils.platform_utils import get_open_windows, get_scan_code

logger = logging.getLogger(__name__)

# Configuration
ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

CONFIG_FILE = "config.json"
MACROS_DIR_NAME = "macros"
AUTOSAVES_DIR_NAME = "autosaves"
UNSAVED_RECORDING_PREFIX = "unsaved_recording_"
UNSAVED_RECORDING_MIN_LIMIT = 1
UNSAVED_RECORDING_LIMIT = 3
UNSAVED_RECORDING_MAX_LIMIT = 25

UI_FONT_FAMILY = "Noto Sans"  # KDE default; fontconfig falls back to any sans-serif
FONT_STATUS = (UI_FONT_FAMILY, 24, "bold")
FONT_SUBSTATUS = (UI_FONT_FAMILY, 12)
FONT_ACTION_BUTTON = (UI_FONT_FAMILY, 16, "bold")
FONT_CONTROL = (UI_FONT_FAMILY, 12)
FONT_CONTROL_BOLD = (UI_FONT_FAMILY, 12, "bold")
FONT_HELP = (UI_FONT_FAMILY, 10)
FONT_CAPTION = (UI_FONT_FAMILY, 9)


def get_app_base_dir():
    """Return writable base directory for user data (macros, configs).

    Inside an AppImage the source tree is read-only (squashfs), so we
    return the runtime data directory (``~/.local/share/pytinytask``)
    that ``main.py`` set as CWD.  For a normal from-source run both
    directories are the same.
    """
    data_dir = os.environ.get("PYTINYTASK_DATA_DIR")
    if data_dir:
        return data_dir
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def get_macros_dir(base_dir=None):
    """Return absolute macros directory path."""
    root_dir = os.path.abspath(base_dir) if base_dir else get_app_base_dir()
    return os.path.join(root_dir, MACROS_DIR_NAME)


def ensure_macros_dir(base_dir=None):
    """Ensure default macros directory exists and return its path."""
    macros_dir = get_macros_dir(base_dir)
    os.makedirs(macros_dir, exist_ok=True)
    return macros_dir


def get_unsaved_recordings_dir(base_dir=None):
    """Return the recovery folder for unsaved recorded macros."""
    return os.path.join(get_macros_dir(base_dir), AUTOSAVES_DIR_NAME)


def ensure_unsaved_recordings_dir(base_dir=None):
    """Ensure the recovery folder exists and return it."""
    autosaves_dir = get_unsaved_recordings_dir(base_dir)
    os.makedirs(autosaves_dir, exist_ok=True)
    return autosaves_dir


def _iter_unsaved_recording_macro_paths(base_dir=None):
    autosaves_dir = get_unsaved_recordings_dir(base_dir)
    if not os.path.isdir(autosaves_dir):
        return []

    paths = []
    for name in os.listdir(autosaves_dir):
        if not name.startswith(UNSAVED_RECORDING_PREFIX) or not name.lower().endswith(".json"):
            continue
        path = os.path.join(autosaves_dir, name)
        if os.path.isfile(path):
            paths.append(path)
    return paths


def _remove_macro_file_with_sidecar(macro_path):
    for path in (macro_path, get_sidecar_path_for_macro(macro_path)):
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except OSError:
            logger.debug("Failed to remove recovery macro file %s", path, exc_info=True)


def normalize_unsaved_recording_limit(value, default=UNSAVED_RECORDING_LIMIT):
    """Return a valid temporary unsaved-recording limit in the supported range."""
    def parse_integer(raw_value):
        if isinstance(raw_value, bool):
            return None
        if isinstance(raw_value, int):
            return raw_value
        if isinstance(raw_value, float):
            return int(raw_value) if raw_value.is_integer() else None
        if isinstance(raw_value, str):
            text = raw_value.strip()
            if not text:
                return None
            digits = text[1:] if text[:1] in {"+", "-"} else text
            if not digits.isdecimal():
                return None
            return int(text, 10)
        return None

    parsed_limit = parse_integer(value)
    if parsed_limit is None:
        parsed_limit = parse_integer(default)
    if parsed_limit is None:
        parsed_limit = UNSAVED_RECORDING_LIMIT

    return max(UNSAVED_RECORDING_MIN_LIMIT, min(UNSAVED_RECORDING_MAX_LIMIT, parsed_limit))


def prune_unsaved_recording_autosaves(limit=UNSAVED_RECORDING_LIMIT, base_dir=None):
    """Keep only the newest unsaved recording recovery files."""
    limit = normalize_unsaved_recording_limit(limit)
    paths = _iter_unsaved_recording_macro_paths(base_dir)
    paths.sort(key=lambda path: (os.path.getmtime(path), path), reverse=True)

    for old_path in paths[limit:]:
        _remove_macro_file_with_sidecar(old_path)

    return paths[:limit]


def _write_macro_payload_file(
    macro_path,
    actions,
    *,
    footage_store_path=None,
    footage_frames=None,
    editor_state=None,
    extra_payload=None,
):
    """Write a macro JSON and optional footage sidecar using the app's normal format."""
    action_payload = [action.to_dict() for action in actions]
    footage_ref = None
    footage_count = 0
    sidecar_path = get_sidecar_path_for_macro(macro_path)
    memory_frames = footage_frames or []

    if footage_store_path and os.path.exists(footage_store_path):
        if export_footage_store(footage_store_path, sidecar_path):
            footage_ref = build_external_footage_payload(macro_path, sidecar_path)
    elif memory_frames:
        store = create_temp_footage_store(memory_frames)
        try:
            if export_footage_store(store.path, sidecar_path):
                footage_ref = build_external_footage_payload(macro_path, sidecar_path)
        finally:
            temp_store_path = store.path
            store.close()
            delete_footage_store(temp_store_path)

    if footage_ref:
        footage_count = int(footage_ref.get("frames", 0) or 0)

    data = build_macro_payload(
        action_payload,
        footage_ref=footage_ref,
        editor_state=editor_state,
    )
    if isinstance(extra_payload, dict) and extra_payload:
        data.update(extra_payload)

    with open(macro_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)

    return {
        "path": macro_path,
        "footage_count": footage_count,
        "footage_path": sidecar_path if footage_ref else None,
    }


DEFAULT_CONFIG = {
    "rec_hotkey": "<f8>",
    "play_hotkey": "<f12>",
    "pause_hotkey": "<f9>",
    "loops": "1",
    "speed": 1.0,
    "start_delay": 0,
    "bg_mode": False,
    "compat_mode": False,
    "isolated_playback": False,
    "isolated_app_command": "",
    "isolated_session_mode": "visible",
    "isolated_start_delay": 2.0,
    "game_mode": True,
    "rec_mode": "All",
    "record_footage": True,
    "footage_scope": "all",
    "footage_monitor": "",
    "unsaved_recording_recovery": True,
    "unsaved_recording_limit": UNSAVED_RECORDING_LIMIT,
    "window_geometry": "",
    "always_on_top": True
}

FOOTAGE_SCOPE_ALL = "all"
FOOTAGE_SCOPE_SCREEN = "screen"
FOOTAGE_SCOPE_LABELS = {
    FOOTAGE_SCOPE_ALL: "All screens",
    FOOTAGE_SCOPE_SCREEN: "One screen",
}
FOOTAGE_SCOPE_VALUES = {label: value for value, label in FOOTAGE_SCOPE_LABELS.items()}


def _get_footage_monitor_rects():
    try:
        from utils.platform_utils import get_monitor_rects

        return get_monitor_rects()
    except Exception:
        logger.debug("Failed to query monitor rectangles for footage options", exc_info=True)

    try:
        from utils.platform_utils import get_virtual_screen_rect

        return [get_virtual_screen_rect()]
    except Exception:
        return [(0, 0, 1, 1)]

WINDOW_ICON_PALETTES = {
    'idle': {
        'border': '#162033',
        'background': '#22314f',
        'fill': '#3B8ED0',
        'highlight': '#8dc5f2',
    },
    'recording': {
        'border': '#3e1414',
        'background': '#6b1d1d',
        'fill': '#D03B3B',
        'highlight': '#f08a8a',
    },
    'playing': {
        'border': '#16351d',
        'background': '#1f5a2a',
        'fill': '#2B8039',
        'highlight': '#86d995',
    },
    'paused': {
        'border': '#4f3b12',
        'background': '#7a5c1e',
        'fill': '#B08D27',
        'highlight': '#f0d273',
    },
}


def resolve_window_icon_state(
    recorder_recording: bool = False,
    recorder_paused: bool = False,
    player_playing: bool = False,
    player_paused: bool = False,
    playlist_active: bool = False,
    playlist_paused: bool = False,
) -> str:
    """Return the effective app icon state from the current recorder/player flags."""
    if recorder_recording:
        return 'paused' if recorder_paused else 'recording'

    if player_playing or playlist_active:
        return 'paused' if player_paused or playlist_paused else 'playing'

    return 'idle'

class ModernTinyTask(ctk.CTk):
    def __init__(self):
        # className = WM_CLASS, lets KDE match the window to pytinytask.desktop (icon, taskbar)
        super().__init__(className="pytinytask")
        # Build the complete first frame before mapping the window. The icon
        # setup calls Tk idle processing, which used to expose a blank shell.
        self.withdraw()
        
        logger.info("Initializing ModernTinyTask")
        
        self.title("PyTinyTask")
        self.geometry("360x680")
        self.minsize(340, 480)
        self.resizable(True, True)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.recorder = Recorder()
        self.player = Player()
        self.hotkey_listener = None
        self._fallback_listener = None  # Fallback pynput Listener for single-char hotkeys
        self._bind_listener = None  # Track bind_key listener to prevent leaks
        self._play_pending = False  # Prevent race condition in toggle_play / on_play_finished
        self._play_starting = False  # Prevent duplicate start requests before Player.play() stabilizes
        self._play_restart_after_pending = False
        self._isolated_session = None
        self._isolated_session_ready = False
        self._isolated_session_kind = None
        self._isolated_start_thread = None
        self._isolated_start_cancelled = False
        self.open_windows_map = {}
        self.visual_editor = None  # Track visual editor instance
        self.editor_view_state = None
        self.playlist_editor = None  # Track playlist editor instance
        self.playlist_player = PlaylistPlayer()  # Playlist execution engine
        self._playlist_active = False  # Whether a playlist is currently playing
        self._playlist_start_pending = False  # Waiting for standalone playback to fully stop before playlist start
        self._active_playlist = None  # Last playlist armed for normal play/hotkey control
        self._play_target_mode = 'macro'  # 'macro' or 'playlist'
        self.previous_actions = None  # Compatibility mirror for top undo entry
        self.future_actions = None  # Compatibility mirror for top redo entry
        self.previous_footage = None
        self.future_footage = None
        self._recording_restore_undo_stack = []
        self._recording_restore_redo_stack = []
        self._current_recording_autosave_path = None
        self._rec_timer_id = None  # Timer for live recording counter
        self._countdown_id = None  # Timer for start delay countdown
        self._hotkey_guard_lock = threading.Lock()
        self._hotkey_debounce_seconds = 0.15
        self._hotkey_pressed = set()
        self._last_hotkey_at = {}
        self._binding_hotkey = False
        self._window_icon_state = None
        self._window_icon_images = {}
        self._window_icon_argb = {}
        self._settings_tab_open = False
        self._info_popup = None
        self._info_tooltip_show_id = None
        self._info_tooltip_hide_id = None
        self._active_info_widget = None
        self._info_button_help = {}
        self._main_scroll_update_id = None
        
        # Wire up playlist player callbacks
        self.playlist_player.on_entry_start = self._on_playlist_entry_start
        self.playlist_player.on_entry_finished = self._on_playlist_entry_finished
        self.playlist_player.on_entry_status = self._on_playlist_entry_status
        self.playlist_player.on_playlist_finished = self._on_playlist_finished
        self.playlist_player.on_progress = self._on_playlist_progress
        
        # Start with defaults, then load config
        self.settings = DEFAULT_CONFIG.copy()
        self.load_config()
        self._restore_saved_geometry()
        
        self.attributes("-topmost", self.settings["always_on_top"])
        self.bind("<Button-1>", self.clear_focus)
        self.bind_all("<Motion>", self._track_info_tooltip_pointer, add="+")
        
        self.setup_ui()
        self._initialize_window_icons()
        self._refresh_window_icon()
        self.deiconify()
        self._schedule_main_scrollbar_update()
        self.after(120, self._finish_startup)
        
        logger.info("ModernTinyTask initialized successfully")

    def _finish_startup(self):
        """Run nonessential recovery and device setup after the first paint."""
        if not self.winfo_exists():
            return
        self._initialize_hotkeys_with_retry()
        try:
            self._fit_initial_window_height()
        except Exception:
            logger.warning("Could not size the main window during startup", exc_info=True)
        try:
            self._start_unsaved_recording_recovery()
        except Exception:
            logger.debug("Unsaved recording recovery failed during startup", exc_info=True)
        self.after(1500, self._start_backend_health_check)

    def _initialize_hotkeys_with_retry(self, attempt=1):
        if not self.winfo_exists():
            return
        try:
            self.update_hotkeys()
        except Exception:
            logger.warning("Hotkey initialization failed (attempt %s)", attempt, exc_info=True)
        listeners = (
            getattr(self, "hotkey_listener", None),
            getattr(self, "_fallback_listener", None),
        )
        if any(getattr(listener, "running", False) for listener in listeners if listener):
            return
        if attempt < 5:
            logger.warning("No global hotkey listener is active; retrying startup registration (%s/5)", attempt)
            try:
                self.after(750, lambda next_attempt=attempt + 1:
                           self._initialize_hotkeys_with_retry(next_attempt))
            except tk.TclError:
                logger.debug("Could not schedule another hotkey registration attempt", exc_info=True)
        else:
            logger.error("Global hotkeys remain inactive after %s startup attempts", attempt)

    def _fit_initial_window_height(self):
        """Use available screen height before introducing a scrollbar."""
        self._fit_window_height_to_visible_content()

    def _fit_window_height_to_visible_content(self):
        """Expand the window to fit the active page when the monitor allows."""
        try:
            self.update_idletasks()
            frame = self.main_scroll_frame
            current_width = max(340, self.winfo_width())
            current_height = self.winfo_height()
            bounds = frame._parent_canvas.bbox("all")
            canvas_content_height = (bounds[3] - bounds[1]) if bounds else 0
            content_height = max(frame.winfo_reqheight(), canvas_content_height) + 18
            screen_limit = max(self.winfo_screenheight() - 96, tk.Tk.minsize(self)[1])
            target_height = min(max(current_height, content_height), screen_limit)
            if target_height > current_height + 3 or current_height > screen_limit + 3:
                self.geometry(f"{current_width}x{target_height}")
            self._schedule_main_scrollbar_update()
        except (AttributeError, tk.TclError):
            logger.debug("Could not fit the initial window to the screen", exc_info=True)

    def _schedule_main_scrollbar_update(self, _event=None):
        if getattr(self, "_main_scroll_update_id", None) is not None:
            return
        try:
            self._main_scroll_update_id = self.after(140, self._update_main_scrollbar_visibility)
        except (AttributeError, tk.TclError):
            self._main_scroll_update_id = None

    def _update_main_scrollbar_visibility(self):
        self._main_scroll_update_id = None
        frame = getattr(self, "main_scroll_frame", None)
        if frame is None:
            return
        try:
            if not frame.winfo_exists():
                return
            canvas = frame._parent_canvas
            scrollbar = frame._scrollbar
            if canvas.winfo_height() <= 1:
                return
            # Measure the actual canvas scroll region, not its requested size;
            # the latter can differ by a few pixels after a resize.
            bounds = canvas.bbox("all")
            if not bounds:
                return
            canvas.configure(scrollregion=bounds)
            content_height = bounds[3] - bounds[1]
            viewport_height = canvas.winfo_height()
            needs_scroll = content_height > viewport_height + 6
            if needs_scroll:
                current_height = self.winfo_height()
                screen_limit = max(self.winfo_screenheight() - 96, tk.Tk.minsize(self)[1])
                overflow = content_height - viewport_height + 14
                target_height = min(screen_limit, current_height + overflow)
                if target_height > current_height + 3:
                    if scrollbar.winfo_ismapped():
                        scrollbar.grid_remove()
                    self.geometry(f"{max(340, self.winfo_width())}x{target_height}")
                    self._schedule_main_scrollbar_update()
                    return
            if needs_scroll and not scrollbar.winfo_ismapped():
                scrollbar.grid()
            elif not needs_scroll and scrollbar.winfo_ismapped():
                scrollbar.grid_remove()
        except (AttributeError, tk.TclError):
            pass

    def _start_unsaved_recording_recovery(self):
        if not ModernTinyTask._unsaved_recording_recovery_enabled(self):
            return
        limit = ModernTinyTask._unsaved_recording_limit(self)

        def load_entries():
            try:
                paths = prune_unsaved_recording_autosaves(limit=limit)
                entries = [
                    entry for path in paths
                    if (entry := ModernTinyTask._load_unsaved_recording_autosave(self, path))
                ]
            except Exception:
                logger.debug("Could not scan unsaved recording recovery files", exc_info=True)
                entries = []
            try:
                self.after(0, lambda recovered=entries: self._restore_unsaved_recording_autosaves(
                    recovered_entries=recovered
                ))
            except (RuntimeError, tk.TclError):
                logger.debug("Discarding recovery result after the window closed")

        threading.Thread(target=load_entries, name="RecordingRecovery", daemon=True).start()

    def _start_backend_health_check(self):
        """Detect missing Linux permissions early and open the setup assistant when needed."""
        def work():
            problems = []
            try:
                if os.environ.get("APPIMAGE"):
                    from linuxio import first_run
                    try:
                        first_run.ensure_desktop_entry()
                    except Exception:
                        logger.debug("Could not update AppImage desktop entry", exc_info=True)
                err = linux_system.input_problem()
                if err:
                    problems.append(err)
                if not os.access('/dev/uinput', os.W_OK):
                    problems.append(
                        "Cannot write to /dev/uinput, so macros cannot be played. "
                        "Run ./install.sh, then log out and back in."
                    )
                if not linux_system.cursor_feed_available():
                    # Mouse recording is refused without the live pointer feed:
                    # raw deltas cannot reproduce where the pointer really was.
                    problems.append(linux_compositor.cursor_feed_required_error())
                problems.extend(self._gnome_capture_problems())
            except Exception as e:
                logger.debug("Backend health check failed: %s", e, exc_info=True)
            if problems:
                logger.warning("Linux backend problems: %s", problems)
                try:
                    self.after(0, self._open_setup_assistant)
                except Exception:
                    pass
        threading.Thread(target=work, name="BackendHealth", daemon=True).start()

    def _open_setup_assistant(self):
        from ui.setup_dialog import SetupAssistantDialog
        dialog = getattr(self, "_setup_dialog", None)
        if dialog is not None:
            try:
                if dialog.winfo_exists():
                    dialog.lift()
                    dialog.focus_force()
                    return
            except Exception:
                pass
        self._setup_dialog = SetupAssistantDialog(self)

    @staticmethod
    def _gnome_capture_problems():
        """Screen-capture problems worth opening the setup assistant for.

        On GNOME the extension is the only capture path, and the one state the
        user cannot discover alone is "already updated, session not restarted":
        there is no button left to press, so the assistant has to say it.
        """
        try:
            message = linux_compositor.capture_setup_problem()
        except Exception:
            logger.debug("Could not check GNOME screen capture setup", exc_info=True)
            return []
        return [message] if message else []

    def _create_info_button(self, parent, title, body):
        """Create a compact hover hint shown inside the main window."""
        button = ctk.CTkButton(
            parent,
            text="i",
            width=23,
            height=23,
            corner_radius=12,
            border_width=1,
            border_color="#596579",
            fg_color="transparent",
            hover_color="#34445d",
            font=(UI_FONT_FAMILY, 11, "bold"),
            cursor="hand2",
        )
        self._info_button_help[button] = (title, body)
        button.bind(
            "<Leave>",
            lambda _event, owner=button: self._schedule_info_tooltip_hide(owner),
        )
        return button

    def _schedule_info_tooltip(self, widget, title, body):
        try:
            self._active_info_widget = widget
            if self._info_tooltip_hide_id is not None:
                self.after_cancel(self._info_tooltip_hide_id)
                self._info_tooltip_hide_id = None
            if self._info_tooltip_show_id is not None:
                self.after_cancel(self._info_tooltip_show_id)
            self._info_tooltip_show_id = self.after(
                280, lambda: self._show_info_tooltip(widget, title, body)
            )
        except tk.TclError:
            self._info_tooltip_show_id = None

    def _show_info_tooltip(self, widget, title, body):
        self._info_tooltip_show_id = None
        try:
            if not widget.winfo_exists() or not self._pointer_over_info_widget(widget):
                return
        except tk.TclError:
            return
        tooltip = getattr(self, "_info_tooltip_frame", None)
        if tooltip is None or not tooltip.winfo_exists():
            tooltip = ctk.CTkFrame(
                self,
                fg_color="#202938",
                border_width=1,
                border_color="#617089",
                corner_radius=7,
            )
            self._info_tooltip_frame = tooltip
            self._info_tooltip_label = ctk.CTkLabel(
                tooltip,
                text="",
                width=252,
                wraplength=252,
                justify="left",
                anchor="w",
                font=FONT_HELP,
            )
            self._info_tooltip_label.pack(fill="x", padx=10, pady=8)
            tooltip.bind("<Enter>", self._cancel_info_tooltip_hide, add="+")
            tooltip.bind("<Leave>", lambda _event: self._schedule_info_tooltip_hide(), add="+")
            self._info_tooltip_label.bind("<Enter>", self._cancel_info_tooltip_hide, add="+")
            self._info_tooltip_label.bind("<Leave>", lambda _event: self._schedule_info_tooltip_hide(), add="+")

        self._info_tooltip_label.configure(text=f"{title}\n{body}")
        tooltip.update_idletasks()
        root_x, root_y = self.winfo_rootx(), self.winfo_rooty()
        x = widget.winfo_rootx() - root_x
        y = widget.winfo_rooty() - root_y + widget.winfo_height() + 4
        width, height = tooltip.winfo_reqwidth(), tooltip.winfo_reqheight()
        if x + width > self.winfo_width() - 6:
            x = self.winfo_width() - width - 6
        if y + height > self.winfo_height() - 6:
            y = widget.winfo_rooty() - root_y - height - 4
        x = max(6, x)
        y = max(6, y)
        if tooltip.winfo_ismapped():
            tooltip.place_configure(x=x, y=y)
        else:
            # Map the overlay at its final location to avoid a visible flash
            # at the top-left corner while its requested size is calculated.
            tooltip.place(in_=self, x=x, y=y)
        tooltip.tkraise()

    def _pointer_over_info_widget(self, widget):
        """Return whether the pointer is over the help button or its tooltip."""
        pointer = self.winfo_containing(self.winfo_pointerx(), self.winfo_pointery())
        tooltip = getattr(self, "_info_tooltip_frame", None)
        while pointer is not None:
            if pointer is widget or (tooltip is not None and pointer is tooltip):
                return True
            pointer = getattr(pointer, "master", None)
        return False

    def _track_info_tooltip_pointer(self, _event=None):
        try:
            pointer = self.winfo_containing(self.winfo_pointerx(), self.winfo_pointery())
            tooltip = getattr(self, "_info_tooltip_frame", None)
            while pointer is not None:
                help_text = self._info_button_help.get(pointer)
                if help_text is not None:
                    if pointer is not self._active_info_widget:
                        self._schedule_info_tooltip(pointer, *help_text)
                    else:
                        self._cancel_info_tooltip_hide()
                    return
                if pointer is tooltip:
                    self._cancel_info_tooltip_hide()
                    return
                pointer = getattr(pointer, "master", None)

            widget = getattr(self, "_active_info_widget", None)
            if widget is not None:
                self._schedule_info_tooltip_hide(widget)
        except tk.TclError:
            widget = getattr(self, "_active_info_widget", None)
            if widget is not None:
                self._cancel_info_tooltip_hide()

    def _cancel_info_tooltip_hide(self, _event=None):
        if self._info_tooltip_hide_id is not None:
            try:
                self.after_cancel(self._info_tooltip_hide_id)
            except tk.TclError:
                pass
            self._info_tooltip_hide_id = None

    def _schedule_info_tooltip_hide(self, widget=None):
        try:
            if self._info_tooltip_hide_id is not None:
                return
            self._info_tooltip_hide_id = self.after(
                220, lambda owner=widget: self._hide_info_tooltip_if_pointer_left(owner)
            )
        except tk.TclError:
            self._info_tooltip_hide_id = None

    def _hide_info_tooltip_if_pointer_left(self, widget=None):
        self._info_tooltip_hide_id = None
        active_widget = widget or getattr(self, "_active_info_widget", None)
        try:
            if active_widget is not None and active_widget.winfo_exists():
                if self._pointer_over_info_widget(active_widget):
                    return
        except tk.TclError:
            pass
        if self._info_tooltip_show_id is not None:
            try:
                self.after_cancel(self._info_tooltip_show_id)
            except tk.TclError:
                pass
            self._info_tooltip_show_id = None
        self._active_info_widget = None
        self._hide_info_tooltip()

    def _hide_info_tooltip(self):
        self._info_tooltip_hide_id = None
        tooltip = getattr(self, "_info_tooltip_frame", None)
        if tooltip is not None:
            try:
                tooltip.place_forget()
            except tk.TclError:
                pass

    def _create_window_icon(self, size: int, state: str):
        """Create a state-colored icon with a small activity badge."""
        palette = WINDOW_ICON_PALETTES.get(state, WINDOW_ICON_PALETTES['idle'])
        photo = tk.PhotoImage(width=size, height=size)
        pixels = [0xff000000] * (size * size)

        def argb(color):
            value = str(color).lstrip("#")
            red, green, blue = (int(value[index:index + 2], 16) for index in (0, 2, 4))
            return 0xff000000 | (red << 16) | (green << 8) | blue

        def fill_pixels(color, rect):
            x1, y1, x2, y2 = rect
            value = argb(color)
            for row in range(max(0, y1), min(size, y2)):
                start = row * size + max(0, x1)
                stop = row * size + min(size, x2)
                pixels[start:stop] = [value] * max(0, stop - start)

        photo.put(palette['border'], to=(0, 0, size, size))
        fill_pixels(palette['border'], (0, 0, size, size))

        outer = max(1, size // 16)
        photo.put(palette['background'], to=(outer, outer, size - outer, size - outer))
        fill_pixels(palette['background'], (outer, outer, size - outer, size - outer))

        inset = max(2, size // 5)
        photo.put(palette['fill'], to=(inset, inset, size - inset, size - inset))
        fill_pixels(palette['fill'], (inset, inset, size - inset, size - inset))

        highlight_height = max(1, size // 8)
        highlight_rect = (inset, inset, size - inset, min(size - inset, inset + highlight_height))
        photo.put(
            palette['highlight'],
            to=highlight_rect,
        )
        fill_pixels(palette['highlight'], highlight_rect)

        core = inset + max(2, size // 6)
        if core < size - core:
            core_rect = (core, core, size - core, size - core)
            photo.put(
                palette['background'],
                to=core_rect,
            )
            fill_pixels(palette['background'], core_rect)

        badge_colors = {
            'recording': '#ff3b30',
            'playing': '#32c759',
            'paused': '#ffcc00',
        }
        badge_color = badge_colors.get(state)
        if badge_color:
            center_x = size - max(3, size // 5)
            center_y = max(3, size // 5)
            radius = max(2, size // 8)
            for y in range(max(0, center_y - radius - 1), min(size, center_y + radius + 2)):
                for x in range(max(0, center_x - radius - 1), min(size, center_x + radius + 2)):
                    distance_sq = (x - center_x) ** 2 + (y - center_y) ** 2
                    if distance_sq <= (radius + 1) ** 2:
                        photo.put('#10151f', to=(x, y, x + 1, y + 1))
                        pixels[y * size + x] = argb('#10151f')
                    if distance_sq <= radius ** 2:
                        photo.put(badge_color, to=(x, y, x + 1, y + 1))
                        pixels[y * size + x] = argb(badge_color)

        self._window_icon_argb.setdefault(state, []).append((size, pixels))

        return photo

    def _publish_taskbar_icon(self, state):
        """Set EWMH _NET_WM_ICON so KDE's task manager gets live state colors."""
        variants = getattr(self, "_window_icon_argb", {}).get(state, ())
        if not variants or not os.environ.get("DISPLAY"):
            return
        try:
            x11_path = ctypes.util.find_library("X11")
            if not x11_path:
                return
            x11 = getattr(self, "_x11_library", None)
            if x11 is None:
                x11 = ctypes.CDLL(x11_path)
                x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
                x11.XOpenDisplay.restype = ctypes.c_void_p
                x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
                x11.XInternAtom.restype = ctypes.c_ulong
                x11.XChangeProperty.argtypes = [
                    ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
                    ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_int,
                ]
                x11.XFlush.argtypes = [ctypes.c_void_p]
                x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
                self._x11_library = x11
            display = x11.XOpenDisplay(None)
            if not display:
                return
            try:
                window_id = int(self.winfo_id())
                icon_atom = x11.XInternAtom(display, b"_NET_WM_ICON", 0)
                cardinal_atom = x11.XInternAtom(display, b"CARDINAL", 0)
                values = []
                for size, argb_pixels in variants:
                    values.extend((size, size))
                    values.extend(argb_pixels)
                packed = (ctypes.c_ulong * len(values))(*values)
                x11.XChangeProperty(
                    display, window_id, icon_atom, cardinal_atom, 32, 0,
                    ctypes.cast(packed, ctypes.POINTER(ctypes.c_ubyte)), len(values),
                )
                x11.XFlush(display)
            finally:
                x11.XCloseDisplay(display)
        except Exception:
            logger.debug("Could not publish the live taskbar icon", exc_info=True)

    def _initialize_window_icons(self):
        """Create and apply all in-memory icon variants used by the app states."""
        try:
            self._window_icon_images = {
                state: tuple(self._create_window_icon(size, state) for size in (16, 32, 64))
                for state in WINDOW_ICON_PALETTES
            }
            idle_images = self._window_icon_images.get('idle')
            if idle_images:
                self.iconphoto(True, *idle_images)
            self._apply_window_icon_state('idle', force=True)
        except Exception as e:
            logger.warning(f"Failed to initialize window icons: {e}")

    def _apply_window_icon_state(self, state: str, force: bool = False):
        """Apply the icon images for the requested UI state."""
        if not force and state == self._window_icon_state:
            return

        images = self._window_icon_images.get(state)
        if not images:
            return

        try:
            self.iconphoto(False, *images)
            self._window_icon_state = state
            try:
                self.after_idle(lambda icon_state=state: self._publish_taskbar_icon(icon_state))
            except (AttributeError, tk.TclError):
                pass
        except Exception as e:
            logger.debug(f"Failed to update window icon to state '{state}': {e}")

    def _refresh_window_icon(self):
        """Synchronize the window/taskbar icon with the current app activity state."""
        state = resolve_window_icon_state(
            recorder_recording=self.recorder.recording,
            recorder_paused=self.recorder.paused,
            player_playing=self.player.playing,
            player_paused=self.player.paused,
            playlist_active=self._playlist_active or self.playlist_player.running,
            playlist_paused=self.playlist_player.paused,
        )
        self._apply_window_icon_state(state)

    def clear_focus(self, event):
        try:
            widget = event.widget
            if "entry" in str(widget).lower():
                return
        except Exception as e:
            logger.debug(f"Error in clear_focus: {e}")
        self.focus()

    def _run_on_ui_thread(self, callback):
        """Run listener-triggered callbacks on the Tk thread."""
        if threading.current_thread() is threading.main_thread():
            callback()
            return

        try:
            self.after(0, callback)
        except RuntimeError:
            logger.debug("Ignoring callback dispatch while UI is closing")

    def _clear_hotkey_state(self):
        with self._hotkey_guard_lock:
            self._hotkey_pressed.clear()
            self._last_hotkey_at.clear()

    def _release_hotkey(self, hotkey_name: str):
        with self._hotkey_guard_lock:
            self._hotkey_pressed.discard(hotkey_name)
            self._last_hotkey_at.pop(hotkey_name, None)

    @staticmethod
    def _resolve_hotkey_vk(hotkey_str: str):
        """VK (Windows numbering, assigned from the physical key) of a hotkey string."""
        if not hotkey_str:
            return None
        try:
            vks = sorted(linux_system.hotkey_vks(hotkey_str))
            return vks[0] if vks else None
        except Exception:
            logger.debug("Failed to resolve VK code for hotkey %r", hotkey_str, exc_info=True)
        return None

    @staticmethod
    def _hotkey_vk_alternates(hotkey_str: str) -> set:
        """Extra physical keys for a hotkey (layouts that place a character elsewhere)."""
        try:
            return set(linux_system.hotkey_vks(hotkey_str))
        except Exception:
            return set()

    def _resolve_hotkey_vks(self, hotkey_str: str) -> set:
        vk_codes = set()
        vk = self._resolve_hotkey_vk(hotkey_str)
        if vk is not None:
            vk_codes.add(vk)
        vk_codes.update(ModernTinyTask._hotkey_vk_alternates(hotkey_str))
        return {int(code) & 0xFF for code in vk_codes if code is not None}

    def _dispatch_hotkey(self, hotkey_name: str, callback, edge_trigger: bool = False):
        """Coalesce duplicate hotkey events emitted by multiple listener backends."""
        now = time.monotonic()

        with self._hotkey_guard_lock:
            if self._binding_hotkey:
                logger.debug("Ignored hotkey %s while binding a new shortcut", hotkey_name)
                return

            if edge_trigger and hotkey_name in self._hotkey_pressed:
                logger.debug("Ignored repeated hotkey press for %s until release", hotkey_name)
                return

            last_trigger = self._last_hotkey_at.get(hotkey_name, 0.0)
            if now - last_trigger < self._hotkey_debounce_seconds:
                logger.debug("Ignored duplicate hotkey trigger for %s", hotkey_name)
                return

            self._last_hotkey_at[hotkey_name] = now
            if edge_trigger:
                self._hotkey_pressed.add(hotkey_name)

        self._run_on_ui_thread(callback)

    def _restore_saved_geometry(self):
        """Restore the last window position/size when the monitor still shows it.

        Without this, placement is up to the compositor on every launch, which
        users experience as the window teleporting to another spot (or another
        monitor) each start. A saved rectangle that no longer intersects any
        current monitor (resolution or layout changed) is ignored on purpose.
        """
        saved = str(self.settings.get("window_geometry") or "")
        match = re.match(r"^(\d+)x(\d+)([+-]\d+)([+-]\d+)$", saved)
        if not match:
            return
        width, height, x, y = (int(part) for part in match.groups())
        # customtkinter's minsize() is setter-only (a no-arg call stores None
        # and then compares int < None), so the minimums come from state, not
        # a getter.
        if width < 340 or height < 480:  # keep in sync with self.minsize(340, 480)
            return
        for left, top, right, bottom in linux_screen.get_monitor_rects():
            overlap_x = min(x + width, right) - max(x, left)
            overlap_y = min(y + height, bottom) - max(y, top)
            if overlap_x > 60 and overlap_y > 40:
                self.geometry(f"{width}x{height}{x:+d}{y:+d}")
                return

    def load_config(self):
        """Load configuration from file with validation"""
        if not os.path.exists(CONFIG_FILE):
            logger.info(f"Config file not found, using defaults")
            return
        
        try:
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            
            if not isinstance(data, dict):
                logger.warning(f"Invalid config format, using defaults")
                return
            
            # Validate and update settings
            for key, value in data.items():
                if key in DEFAULT_CONFIG:
                    if key == "unsaved_recording_limit":
                        self.settings[key] = normalize_unsaved_recording_limit(value)
                        continue
                    # Type validation - allow compatible types
                    expected_type = type(DEFAULT_CONFIG[key])
                    # Special case: int and float are compatible numeric types
                    if isinstance(value, (int, float)) and expected_type in (int, float):
                        # Coerce to expected type
                        self.settings[key] = expected_type(value)
                    elif not isinstance(value, expected_type):
                        logger.warning(f"Invalid type for config '{key}': expected {expected_type.__name__}, got {type(value).__name__}")
                        continue
                    else:
                        self.settings[key] = value
                else:
                    logger.debug(f"Unknown config key '{key}' ignored")
            
            logger.info(f"Configuration loaded from {CONFIG_FILE}")

            if self.settings.get('bg_mode') or self.settings.get('compat_mode'):
                logger.info("Background playback settings are parked and were reset to disabled values")
            self.settings['bg_mode'] = False
            self.settings['compat_mode'] = False
            self.settings['unsaved_recording_limit'] = normalize_unsaved_recording_limit(
                self.settings.get('unsaved_recording_limit', UNSAVED_RECORDING_LIMIT)
            )
            self.settings['unsaved_recording_recovery'] = bool(
                self.settings.get('unsaved_recording_recovery', True)
            )
            
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse config file: {e}")
            messagebox.showwarning(
                "Config Error",
                f"Configuration file is corrupted. Using defaults.\nError: {e}"
            )
        except Exception as e:
            logger.error(f"Failed to load config: {e}")

    def save_config(self):
        """Save configuration to file with backup"""
        self.update_settings_from_ui()

        try:
            # Remember where the user put the window so the next launch does
            # not depend on the compositor's placement mood.
            self.settings['window_geometry'] = self.geometry()
            # Create backup if config exists
            if os.path.exists(CONFIG_FILE):
                backup_file = CONFIG_FILE + '.bak'
                try:
                    with open(CONFIG_FILE, 'r') as src:
                        with open(backup_file, 'w') as dst:
                            dst.write(src.read())
                except Exception as e:
                    logger.warning(f"Failed to create config backup: {e}")
            
            # Save config
            with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
                json.dump(self.settings, f, indent=4)
            
            logger.info(f"Configuration saved to {CONFIG_FILE}")
            
        except Exception as e:
            logger.error(f"Failed to save config: {e}")
            messagebox.showerror("Save Error", f"Failed to save configuration: {e}")

    def update_settings_from_ui(self):
        try:
            self.settings['loops'] = self.var_loops.get()
        except (tk.TclError, ValueError):
            pass
        try:
            self.settings['speed'] = float(self.var_speed.get())
        except (tk.TclError, ValueError):
            pass
        try:
            self.settings['start_delay'] = int(self.var_start_delay.get())
        except (tk.TclError, ValueError):
            pass
        self.settings['bg_mode'] = False
        self.settings['compat_mode'] = False
        self.settings['isolated_playback'] = bool(
            self.switch_isolated_playback.get() if hasattr(self, 'switch_isolated_playback') else False
        )
        self.settings['isolated_app_command'] = str(
            self.var_isolated_app_command.get() if hasattr(self, 'var_isolated_app_command') else ''
        ).strip()
        if hasattr(self, 'combo_isolated_mode'):
            self.settings['isolated_session_mode'] = (
                'headless' if self.combo_isolated_mode.get() == 'Hidden headless' else 'visible'
            )
        try:
            delay = float(self.var_isolated_start_delay.get())
            if math.isfinite(delay) and 0 <= delay <= 600:
                self.settings['isolated_start_delay'] = delay
        except (AttributeError, TypeError, ValueError, tk.TclError):
            pass
        self.settings['game_mode'] = bool(self.switch_game_mode.get())
        self.settings.pop('relative_mode', None)
        if hasattr(self, 'switch_record_footage'):
            self.settings['record_footage'] = bool(self.switch_record_footage.get())
        if hasattr(self, 'seg_footage_scope'):
            self.settings['footage_scope'] = self._selected_footage_scope()
        if hasattr(self, 'combo_footage_monitor'):
            self.settings['footage_monitor'] = self._selected_footage_monitor_key()
        if hasattr(self, 'switch_unsaved_recovery'):
            self.settings['unsaved_recording_recovery'] = bool(self.switch_unsaved_recovery.get())
        if hasattr(self, 'var_unsaved_recording_limit'):
            self.settings['unsaved_recording_limit'] = ModernTinyTask._sanitize_unsaved_recording_limit_var(self)
        self.settings['rec_mode'] = self.seg_rec_mode.get()
        self.settings['always_on_top'] = bool(self.switch_top.get())

    def _unsaved_recording_recovery_enabled(self):
        if hasattr(self, 'switch_unsaved_recovery'):
            try:
                return bool(self.switch_unsaved_recovery.get())
            except Exception:
                pass
        return bool(getattr(self, 'settings', {}).get('unsaved_recording_recovery', True))

    def _unsaved_recording_limit(self):
        settings = getattr(self, 'settings', {})
        default = normalize_unsaved_recording_limit(settings.get('unsaved_recording_limit', UNSAVED_RECORDING_LIMIT))
        if hasattr(self, 'var_unsaved_recording_limit'):
            try:
                return normalize_unsaved_recording_limit(self.var_unsaved_recording_limit.get(), default=default)
            except Exception:
                pass
        return default

    def _recording_restore_undo_limit(self):
        return max(1, ModernTinyTask._unsaved_recording_limit(self) - 1)

    def _sanitize_unsaved_recording_limit_var(self):
        limit = ModernTinyTask._unsaved_recording_limit(self)
        getattr(self, 'settings', {})['unsaved_recording_limit'] = limit
        if hasattr(self, 'var_unsaved_recording_limit'):
            try:
                self.var_unsaved_recording_limit.set(str(limit))
            except Exception:
                pass
        return limit

    def on_unsaved_recording_limit_change(self, event=None):
        ModernTinyTask._sanitize_unsaved_recording_limit_var(self)
        return "break"

    def toggle_unsaved_recovery_ui(self):
        enabled = ModernTinyTask._unsaved_recording_recovery_enabled(self)
        getattr(self, 'settings', {})['unsaved_recording_recovery'] = enabled
        if hasattr(self, 'entry_unsaved_recording_limit'):
            self.entry_unsaved_recording_limit.configure(state="normal" if enabled else "disabled")

    def _set_main_view_visible(self, visible):
        for widget in getattr(self, '_main_view_frames', ()):
            try:
                if visible:
                    widget.grid()
                else:
                    widget.grid_remove()
            except Exception:
                pass
        ModernTinyTask._schedule_main_scrollbar_update(self)

    def open_settings_tab(self):
        self._settings_tab_open = True
        ModernTinyTask._set_main_view_visible(self, False)
        configure_row = getattr(getattr(self, 'main_scroll_frame', None), 'grid_rowconfigure', None)
        if callable(configure_row):
            configure_row(1, weight=1)
        if hasattr(self, 'settings_tab_frame'):
            self.settings_tab_frame.grid(sticky="nsew")
        if hasattr(self, 'after') and hasattr(self, '_fit_window_height_to_visible_content'):
            self.after(100, self._fit_window_height_to_visible_content)
        ModernTinyTask._schedule_main_scrollbar_update(self)

    def close_settings_tab(self):
        try:
            self.update_settings_from_ui()
        except Exception:
            logger.debug("Failed to sync settings while closing settings tab", exc_info=True)
        self._settings_tab_open = False
        if hasattr(self, 'settings_tab_frame'):
            self.settings_tab_frame.grid_remove()
        configure_row = getattr(getattr(self, 'main_scroll_frame', None), 'grid_rowconfigure', None)
        if callable(configure_row):
            configure_row(1, weight=0)
        ModernTinyTask._set_main_view_visible(self, True)
        ModernTinyTask._schedule_main_scrollbar_update(self)

    def toggle_settings_tab(self):
        if getattr(self, '_settings_tab_open', False):
            ModernTinyTask.close_settings_tab(self)
        else:
            ModernTinyTask.open_settings_tab(self)

    def on_closing(self):
        try:
            if self._countdown_id:
                self.after_cancel(self._countdown_id)
                self._countdown_id = None
            if self._rec_timer_id:
                self.after_cancel(self._rec_timer_id)
                self._rec_timer_id = None

            self._binding_hotkey = False
            self._clear_hotkey_state()

            for attr_name in ('hotkey_listener', '_fallback_listener', '_bind_listener'):
                listener = getattr(self, attr_name, None)
                if not listener:
                    continue
                try:
                    listener.stop()
                except Exception as e:
                    logger.debug(f"Error stopping {attr_name}: {e}")
                if attr_name == '_bind_listener':
                    try:
                        listener.join(timeout=0.5)
                    except Exception:
                        pass
                setattr(self, attr_name, None)

            if self.recorder.recording:
                try:
                    self.recorder.stop()
                    autosave_recording = getattr(self, '_autosave_current_unsaved_recording', None)
                    if callable(autosave_recording):
                        autosave_recording(reason="shutdown")
                except Exception as e:
                    logger.warning(f"Error stopping recorder during shutdown: {e}")

            self.playlist_player.stop()
            self.playlist_player.wait(timeout=2.0)

            self.player.stop()
            self.player.wait(timeout=2.0)

            self._isolated_start_cancelled = True
            startup_thread = getattr(self, '_isolated_start_thread', None)
            if not (startup_thread and startup_thread.is_alive()):
                session = getattr(self, '_isolated_session', None)
                if session is not None:
                    session.keep_open = False
                self._close_isolated_session()

            self.save_config()
            cleanup_footage = getattr(self, '_cleanup_temp_footage_sources', None)
            if callable(cleanup_footage):
                cleanup_footage(include_current=True)
        finally:
            try:
                linux_system.shutdown()
            except Exception:
                logger.debug("Linux backend shutdown failed", exc_info=True)
            self.destroy()

    def setup_ui(self):
        self.protocol("WM_DELETE_WINDOW", self.on_closing)
        self.main_scroll_frame = ctk.CTkScrollableFrame(
            self, fg_color="transparent", corner_radius=0
        )
        self.main_scroll_frame.grid(row=0, column=0, padx=6, pady=4, sticky="nsew")
        self.main_scroll_frame.grid_columnconfigure(0, weight=1)
        self.main_scroll_frame._scrollbar.grid_remove()
        self.main_scroll_frame.bind("<Configure>", self._schedule_main_scrollbar_update, add="+")
        self.main_scroll_frame._parent_canvas.bind(
            "<Configure>", self._schedule_main_scrollbar_update, add="+"
        )

        # 1. Header
        self.status_frame = ctk.CTkFrame(self.main_scroll_frame, fg_color="transparent")
        self.status_frame.grid(row=0, column=0, padx=10, pady=(15, 5), sticky="ew")
        self.status_frame.grid_columnconfigure(1, weight=1)

        self.btn_settings = ctk.CTkButton(
            self.status_frame,
            text="⚙",
            command=self.toggle_settings_tab,
            width=32,
            height=28,
            font=(UI_FONT_FAMILY, 16, "bold"),
            fg_color="#333",
            hover_color="#444",
        )
        self.btn_settings.grid(row=0, column=0, rowspan=2, padx=(0, 8), sticky="nw")

        self.status_text_frame = ctk.CTkFrame(self.status_frame, fg_color="transparent")
        self.status_text_frame.grid(row=0, column=1, sticky="ew")

        self.lbl_status = ctk.CTkLabel(self.status_text_frame, text="READY", font=FONT_STATUS, text_color="#3B8ED0")
        self.lbl_status.pack()
        self.lbl_substatus = ctk.CTkLabel(self.status_text_frame, text="0 actions", font=FONT_SUBSTATUS, text_color="gray")
        self.lbl_substatus.pack()

        self.status_header_spacer = ctk.CTkLabel(self.status_frame, text="", width=40)
        self.status_header_spacer.grid(row=0, column=2, rowspan=2, padx=(8, 0))

        # 2. Main Actions
        self.action_frame = ctk.CTkFrame(self.main_scroll_frame)
        self.action_frame.grid(row=1, column=0, padx=10, pady=5, sticky="ew")
        self.action_frame.grid_columnconfigure((0, 1, 2), weight=1)
        
        self.btn_rec = ctk.CTkButton(self.action_frame, text="REC", fg_color="#D03B3B", hover_color="#A02B2B",
                                     font=FONT_ACTION_BUTTON, height=45, command=self.toggle_rec)
        self.btn_rec.grid(row=0, column=0, padx=5, pady=10, sticky="ew")
        
        self.btn_play = ctk.CTkButton(self.action_frame, text="PLAY", fg_color="#2B8039", hover_color="#1E5928",
                                      font=FONT_ACTION_BUTTON, height=45, command=self.toggle_play)
        self.btn_play.grid(row=0, column=1, padx=5, pady=10, sticky="ew")
        
        self.btn_pause = ctk.CTkButton(self.action_frame, text="PAUSE", fg_color="#B08D27", hover_color="#8A6D1E",
                                       font=FONT_ACTION_BUTTON, height=45, command=self.toggle_pause,
                                       state="disabled")
        self.btn_pause.grid(row=0, column=2, padx=5, pady=10, sticky="ew")

        # 3. Recording Filter
        self.filter_frame = ctk.CTkFrame(self.main_scroll_frame)
        self.filter_frame.grid(row=2, column=0, padx=10, pady=5, sticky="ew")
        ctk.CTkLabel(self.filter_frame, text="Record Mode:", font=FONT_CONTROL).pack(side="left", padx=10)
        self.seg_rec_mode = ctk.CTkSegmentedButton(self.filter_frame, values=["All", "Mouse", "Keys"], font=FONT_CONTROL)
        self.seg_rec_mode.set(self.settings.get("rec_mode", "All"))
        self.seg_rec_mode.pack(side="right", padx=10, pady=5, fill="x", expand=True)

        # 4. Sway target: keep its essential controls on the main screen.
        self.sway_main_frame = ctk.CTkFrame(self.main_scroll_frame)
        self.sway_main_frame.grid(row=3, column=0, padx=10, pady=5, sticky="ew")
        self.sway_main_frame.grid_columnconfigure(0, weight=1)
        self.var_isolated_playback = ctk.BooleanVar(
            value=bool(self.settings.get("isolated_playback", False))
        )
        ctk.CTkLabel(
            self.sway_main_frame, text="Sway target", font=FONT_CONTROL_BOLD
        ).grid(row=0, column=0, padx=(10, 4), pady=(8, 2), sticky="w")
        self._create_info_button(
            self.sway_main_frame,
            "Sway target",
            "Runs the selected app in a separate Sway session. Choose the app and window mode in Settings.",
        ).grid(row=0, column=1, padx=3, pady=(7, 2), sticky="w")
        self.lbl_isolated_main_status = ctk.CTkLabel(
            self.sway_main_frame, text="Off", font=FONT_HELP, text_color="gray"
        )
        self.lbl_isolated_main_status.grid(row=0, column=2, padx=(4, 10), pady=(7, 2), sticky="e")
        self.switch_isolated_main = ctk.CTkSwitch(
            self.sway_main_frame,
            text="Isolated Sway",
            variable=self.var_isolated_playback,
            command=self.toggle_isolated_playback_ui,
            font=FONT_CONTROL,
        )
        self.switch_isolated_main.grid(row=1, column=0, padx=10, pady=(2, 8), sticky="w")
        self.btn_isolated_session_main = ctk.CTkButton(
            self.sway_main_frame,
            text="Open",
            width=70,
            height=29,
            font=FONT_CAPTION,
            command=self.toggle_isolated_session,
        )
        self.btn_isolated_session_main.grid(row=1, column=1, padx=(4, 3), pady=(2, 8), sticky="e")
        self.btn_sway_settings = ctk.CTkButton(
            self.sway_main_frame,
            text="Setup",
            width=56,
            height=29,
            font=FONT_CAPTION,
            fg_color="#333",
            hover_color="#444",
            command=self.open_settings_tab,
        )
        self.btn_sway_settings.grid(row=1, column=2, padx=(3, 8), pady=(2, 8), sticky="e")

        # 5. Playback settings
        self.settings_frame = ctk.CTkFrame(self.main_scroll_frame)
        self.settings_frame.grid(row=4, column=0, padx=10, pady=5, sticky="ew")
        self.settings_frame.grid_columnconfigure(0, minsize=94)
        self.settings_frame.grid_columnconfigure(1, minsize=68)
        self.settings_frame.grid_columnconfigure(2, minsize=30)
        self.settings_frame.grid_columnconfigure(3, weight=1)
        
        # Loops
        ctk.CTkLabel(self.settings_frame, text="Loops:", font=FONT_CONTROL).grid(row=0, column=0, padx=10, pady=5, sticky="w")
        self.var_loops = ctk.StringVar(value=self.settings["loops"])
        self.entry_loops = ctk.CTkEntry(self.settings_frame, textvariable=self.var_loops, width=60, font=FONT_CONTROL)
        self.entry_loops.grid(row=0, column=1, padx=5, pady=5, sticky="w")
        self.entry_loops.bind("<Return>", self._commit_settings_entry_on_return)
        self._create_info_button(
            self.settings_frame, "Loops", "Set to 0 to repeat until you stop playback."
        ).grid(row=0, column=2, padx=5, sticky="w")
        
        # Speed
        ctk.CTkLabel(self.settings_frame, text="Speed:", font=FONT_CONTROL).grid(row=1, column=0, padx=10, pady=5, sticky="w")
        try:
            initial_speed = float(self.settings["speed"])
            if not (initial_speed > 0 and initial_speed < float("inf")):
                raise ValueError
        except (TypeError, ValueError):
            initial_speed = 1.0

        self.var_speed = ctk.StringVar(value=str(initial_speed))
        self.entry_speed = ctk.CTkEntry(self.settings_frame, textvariable=self.var_speed, width=60, font=FONT_CONTROL)
        self.entry_speed.grid(row=1, column=1, padx=5, pady=5, sticky="w")
        self.entry_speed.bind("<FocusOut>", self.on_speed_entry_change)
        self.entry_speed.bind("<Return>", lambda e: self._commit_settings_entry_on_return(e, self.on_speed_entry_change))
        
        self._speed_slider_min = 0.1
        self._speed_slider_max = 5.0
        self.slider_speed = ctk.CTkSlider(
            self.settings_frame,
            from_=self._speed_slider_min,
            to=self._speed_slider_max,
            number_of_steps=49,
            command=self.update_speed_from_slider,
        )
        self.slider_speed.set(min(self._speed_slider_max, max(self._speed_slider_min, initial_speed)))
        self.slider_speed.grid(row=1, column=3, padx=(5, 10), pady=5, sticky="ew")
        
        # Start Delay
        ctk.CTkLabel(self.settings_frame, text="Start Delay:", font=FONT_CONTROL).grid(row=2, column=0, padx=10, pady=5, sticky="w")
        self.var_start_delay = ctk.StringVar(value=str(self.settings.get("start_delay", 0)))
        self.entry_start_delay = ctk.CTkEntry(self.settings_frame, textvariable=self.var_start_delay, width=60, font=FONT_CONTROL)
        self.entry_start_delay.grid(row=2, column=1, padx=5, pady=5, sticky="w")
        self.entry_start_delay.bind("<Return>", self._commit_settings_entry_on_return)
        self._create_info_button(
            self.settings_frame,
            "Start delay",
            "Wait this many seconds before playback starts and before each later loop.",
        ).grid(row=2, column=2, padx=5, sticky="w")

        self.settings_tab_frame = ctk.CTkFrame(self.main_scroll_frame)
        self.settings_tab_frame.grid(row=1, column=0, padx=10, pady=5, sticky="ew")
        self.settings_tab_frame.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(self.settings_tab_frame, text="Settings", font=FONT_CONTROL_BOLD).grid(row=0, column=0, padx=10, pady=(10, 6), sticky="w")

        self.switch_top = ctk.CTkSwitch(self.settings_tab_frame, text="Always on Top", command=self.toggle_topmost, font=FONT_CONTROL)
        if self.settings.get("always_on_top", True): self.switch_top.select()
        self.switch_top.grid(row=1, column=0, padx=10, pady=(4, 8), sticky="w")

        self.game_mode_settings_frame = ctk.CTkFrame(self.settings_tab_frame, fg_color="transparent")
        self.game_mode_settings_frame.grid(row=2, column=0, padx=10, pady=(4, 8), sticky="ew")
        self.switch_game_mode = ctk.CTkSwitch(
            self.game_mode_settings_frame,
            text="Game mode",
            command=self.toggle_game_mode_ui,
            font=FONT_CONTROL,
        )
        if self.settings.get("game_mode", True):
            self.switch_game_mode.select()
        self.switch_game_mode.grid(row=0, column=0, sticky="w")
        self._create_info_button(
            self.game_mode_settings_frame,
            "Game mode",
            "Sends keyboard input by physical scan code for games that ignore ordinary key input.",
        ).grid(row=0, column=1, padx=(4, 8), sticky="w")
        self.toggle_game_mode_ui()

        self.isolated_settings_frame = ctk.CTkFrame(self.settings_tab_frame, fg_color="transparent")
        self.isolated_settings_frame.grid(row=3, column=0, padx=10, pady=(4, 4), sticky="ew")
        self.isolated_settings_frame.grid_columnconfigure(0, weight=1)
        self.isolated_settings_header = ctk.CTkFrame(
            self.isolated_settings_frame, fg_color="transparent"
        )
        self.isolated_settings_header.grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 4)
        )
        self.switch_isolated_playback = ctk.CTkSwitch(
            self.isolated_settings_header,
            text="Use isolated Sway target",
            command=self.toggle_isolated_playback_ui,
            font=FONT_CONTROL,
            variable=self.var_isolated_playback,
        )
        self.switch_isolated_playback.pack(side="left")
        self._create_info_button(
            self.isolated_settings_header,
            "Isolated Sway target",
            "Open the app here, prepare it once, then record and play against that same session.",
        ).pack(side="left", padx=(5, 0))
        self.var_isolated_app_command = ctk.StringVar(
            value=str(self.settings.get("isolated_app_command", "") or "")
        )
        self.entry_isolated_app_command = ctk.CTkEntry(
            self.isolated_settings_frame,
            textvariable=self.var_isolated_app_command,
            placeholder_text="App command",
            font=FONT_CONTROL,
        )
        self.entry_isolated_app_command.grid(row=1, column=0, sticky="ew", pady=(0, 3))
        self.btn_isolated_browse = ctk.CTkButton(
            self.isolated_settings_frame,
            text="Choose app…",
            width=94,
            height=28,
            font=FONT_CAPTION,
            command=self.browse_isolated_app,
        )
        self.btn_isolated_browse.grid(row=1, column=1, sticky="e", padx=(5, 0), pady=(0, 3))
        self.combo_isolated_mode = ctk.CTkOptionMenu(
            self.isolated_settings_frame,
            values=["Visible window", "Hidden headless"],
            width=150,
            height=28,
            font=FONT_CAPTION,
            command=self.on_isolated_mode_change,
        )
        mode = str(self.settings.get("isolated_session_mode", "visible") or "visible").lower()
        self.combo_isolated_mode.set("Hidden headless" if mode == "headless" else "Visible window")
        self.combo_isolated_mode.grid(row=2, column=0, sticky="w", pady=(0, 3))
        self.btn_isolated_session = ctk.CTkButton(
            self.isolated_settings_frame,
            text="Open target",
            width=94,
            height=28,
            font=FONT_CAPTION,
            command=self.toggle_isolated_session,
        )
        self.btn_isolated_session.grid(row=2, column=1, sticky="e", padx=(5, 0), pady=(0, 3))
        self.isolated_start_delay_label_frame = ctk.CTkFrame(
            self.isolated_settings_frame, fg_color="transparent"
        )
        self.isolated_start_delay_label_frame.grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(5, 0)
        )
        self.isolated_start_delay_title = ctk.CTkFrame(
            self.isolated_start_delay_label_frame, fg_color="transparent"
        )
        self.isolated_start_delay_title.pack(side="left")
        ctk.CTkLabel(
            self.isolated_start_delay_title, text="Startup wait", font=FONT_CONTROL,
        ).pack(side="left")
        self._create_info_button(
            self.isolated_start_delay_title,
            "Startup wait",
            "Seconds to wait after opening the app before playback begins.",
        ).pack(side="left", padx=(5, 0))
        self.var_isolated_start_delay = ctk.StringVar(
            value=str(self.settings.get("isolated_start_delay", 2.0))
        )
        self.entry_isolated_start_delay = ctk.CTkEntry(
            self.isolated_start_delay_label_frame,
            textvariable=self.var_isolated_start_delay,
            width=70,
            font=FONT_CONTROL,
        )
        self.entry_isolated_start_delay.pack(side="left", padx=(8, 3))
        ctk.CTkLabel(
            self.isolated_start_delay_label_frame, text="s", font=FONT_CAPTION,
        ).pack(side="left")
        self.toggle_isolated_playback_ui()
        
        # Progress Bar (hidden until playback)
        self.progress_frame = ctk.CTkFrame(self.main_scroll_frame, fg_color="transparent")
        self.progress_bar = ctk.CTkProgressBar(self.progress_frame, width=300, height=8)
        self.progress_bar.set(0)
        self.progress_label = ctk.CTkLabel(self.progress_frame, text="", font=FONT_HELP, text_color="gray")
        
        # 4.5 Recording Options
        self.rec_options_frame = ctk.CTkFrame(self.main_scroll_frame)
        self.rec_options_frame.grid(row=5, column=0, padx=10, pady=2, sticky="ew")
        self.rec_options_frame.grid_columnconfigure((0, 1), weight=1)

        self.rec_switches_frame = ctk.CTkFrame(self.rec_options_frame, fg_color="transparent")
        self.rec_switches_frame.pack(side="left", padx=10, pady=3, anchor="w")
        self.append_option_frame = ctk.CTkFrame(self.rec_switches_frame, fg_color="transparent")
        self.append_option_frame.pack(anchor="w")
        self.switch_append = ctk.CTkSwitch(
            self.append_option_frame,
            text="Append recording",
            font=FONT_CONTROL,
            onvalue=True,
            offvalue=False,
        )
        self.switch_append.pack(side="left", pady=(0, 3))
        self._create_info_button(
            self.append_option_frame,
            "Append recording",
            "Adds new actions to the current macro instead of replacing it.",
        ).pack(side="left", padx=(4, 0))

        self.footage_switch_frame = ctk.CTkFrame(self.rec_switches_frame, fg_color="transparent")
        self.footage_switch_frame.pack(anchor="w", pady=(3, 0))
        self.switch_record_footage = ctk.CTkSwitch(
            self.footage_switch_frame,
            text="Footage",
            font=FONT_CONTROL,
            command=self.toggle_record_footage_ui,
            onvalue=True,
            offvalue=False,
        )
        self.switch_record_footage.pack(side="left")
        self._create_info_button(
            self.footage_switch_frame,
            "Footage",
            "Keeps a screen recording with the macro so the editor can show what happened during capture.",
        ).pack(side="left", padx=(4, 0))
        if self.settings.get("record_footage", True):
            self.switch_record_footage.select()

        self.footage_options_frame = ctk.CTkFrame(self.rec_switches_frame, fg_color="transparent")
        self.footage_options_frame.pack(anchor="w", pady=(2, 0), fill="x")
        self.seg_footage_scope = ctk.CTkSegmentedButton(
            self.footage_options_frame,
            values=list(FOOTAGE_SCOPE_LABELS.values()),
            command=self.on_footage_scope_change,
            width=170,
            height=24,
            font=FONT_CAPTION,
        )
        self.seg_footage_scope.pack(anchor="w", fill="x")
        self.combo_footage_monitor = ctk.CTkComboBox(
            self.footage_options_frame,
            values=["Screen 1"],
            command=self.on_footage_monitor_change,
            width=170,
            height=24,
            state="readonly",
            font=FONT_CAPTION,
            dropdown_font=FONT_CAPTION,
        )
        self.combo_footage_monitor.pack(anchor="w", pady=(3, 0), fill="x")
        self._footage_monitor_options = []
        self._refresh_footage_monitor_options()
        self.seg_footage_scope.set(FOOTAGE_SCOPE_LABELS[self._normalize_footage_scope(self.settings.get("footage_scope"))])
        self.toggle_record_footage_ui()

        self.recovery_options_frame = ctk.CTkFrame(self.settings_tab_frame, fg_color="transparent")
        self.recovery_options_frame.grid(row=4, column=0, padx=10, pady=(4, 10), sticky="ew")

        self.recovery_header_frame = ctk.CTkFrame(
            self.recovery_options_frame, fg_color="transparent"
        )
        self.recovery_header_frame.pack(anchor="w")
        self.switch_unsaved_recovery = ctk.CTkSwitch(
            self.recovery_header_frame,
            text="Recovery",
            command=self.toggle_unsaved_recovery_ui,
            font=FONT_CONTROL,
            onvalue=True,
            offvalue=False,
        )
        if self.settings.get("unsaved_recording_recovery", True):
            self.switch_unsaved_recovery.select()
        self.switch_unsaved_recovery.pack(side="left")
        self._create_info_button(
            self.recovery_header_frame,
            "Recovery",
            "Keeps recent unsaved recordings available after restarting PyTinyTask.",
        ).pack(side="left", padx=(4, 0))

        self.recovery_limit_frame = ctk.CTkFrame(self.recovery_options_frame, fg_color="transparent")
        self.recovery_limit_frame.pack(anchor="w", pady=(2, 0), fill="x")
        ctk.CTkLabel(self.recovery_limit_frame, text="Keep", font=FONT_CAPTION).pack(side="left")
        self.var_unsaved_recording_limit = ctk.StringVar(value=str(self._unsaved_recording_limit()))
        self.entry_unsaved_recording_limit = ctk.CTkEntry(
            self.recovery_limit_frame,
            textvariable=self.var_unsaved_recording_limit,
            width=42,
            height=24,
            font=FONT_CAPTION,
        )
        self.entry_unsaved_recording_limit.pack(side="left", padx=4)
        self.entry_unsaved_recording_limit.bind("<FocusOut>", self.on_unsaved_recording_limit_change)
        self.entry_unsaved_recording_limit.bind(
            "<Return>",
            lambda e: self._commit_settings_entry_on_return(e, self.on_unsaved_recording_limit_change),
        )
        ctk.CTkLabel(self.recovery_limit_frame, text="macros", font=FONT_CAPTION).pack(side="left")
        self.toggle_unsaved_recovery_ui()

        self.rec_history_frame = ctk.CTkFrame(self.rec_options_frame, fg_color="transparent")
        self.rec_history_frame.pack(side="right", padx=10, pady=3, anchor="e")

        self.btn_undo_rec = ctk.CTkButton(
            self.rec_history_frame,
            text="Undo",
            command=self.undo_last_recording,
            height=24,
            width=70,
            fg_color="#555",
            font=FONT_CONTROL_BOLD,
            state="disabled",
        )
        self.btn_undo_rec.pack(fill="x")

        self.btn_redo_rec = ctk.CTkButton(
            self.rec_history_frame,
            text="Redo",
            command=self.redo_last_recording,
            height=24,
            width=70,
            fg_color="#444",
            font=FONT_CONTROL_BOLD,
            state="disabled",
        )
        self.btn_redo_rec.pack(fill="x", pady=(4, 0))

        self._refresh_recording_restore_controls()
        self.bind("<Control-y>", self._handle_recording_redo_shortcut, add="+")

        # 5. Advanced (Game Playback + Relative Mode)
        self.adv_frame = ctk.CTkFrame(self.main_scroll_frame)
        
        # Background controls are parked for a later phase.
        self.switch_bg = ctk.CTkSwitch(self.adv_frame, text="True Background (no focus steal)", command=self.toggle_bg_ui, font=FONT_CONTROL)
        self.switch_bg.deselect()

        self.switch_bg_compat = ctk.CTkSwitch(self.adv_frame, text="Compatibility Assist (may steal focus)", command=self.toggle_bg_ui, font=FONT_CONTROL)
        self.switch_bg_compat.deselect()

        self.lbl_bg_mode_info = ctk.CTkLabel(
            self.adv_frame,
            text="True Background sends hidden-window messages only.\n    Compatibility Assist may briefly activate the target window when the app refuses hidden input.",
            font=FONT_HELP, text_color="gray"
        )
        
        self.frame_target = ctk.CTkFrame(self.adv_frame, fg_color="transparent")
        ctk.CTkLabel(self.frame_target, text="Target Window:", font=FONT_CONTROL).pack(anchor="w")
        self.combo_windows = ctk.CTkComboBox(self.frame_target, values=["Refresh to list..."], width=250, state="readonly", font=FONT_CONTROL, dropdown_font=FONT_CONTROL)
        self.combo_windows.pack(pady=2, fill="x")
        self.btn_refresh = ctk.CTkButton(self.frame_target, text="Refresh Windows", command=self.refresh_window_list, height=25, fg_color="#555", font=FONT_CONTROL_BOLD)
        self.btn_refresh.pack(pady=5, fill="x")
        
        self.toggle_bg_ui()

        # 6. Hotkeys & IO
        self.io_frame = ctk.CTkFrame(self.main_scroll_frame)
        self.io_frame.grid(row=6, column=0, padx=10, pady=5, sticky="ew")
        self.io_frame.grid_columnconfigure((0, 1, 2), weight=1)

        self.btn_save = ctk.CTkButton(self.io_frame, text="Save Macro", command=self.save_macro, height=28, fg_color="#444", font=FONT_CONTROL_BOLD)
        self.btn_save.grid(row=0, column=0, padx=5, pady=5, sticky="ew")
        self.btn_load = ctk.CTkButton(self.io_frame, text="Load Macro", command=self.load_macro, height=28, fg_color="#444", font=FONT_CONTROL_BOLD)
        self.btn_load.grid(row=0, column=1, padx=5, pady=5, sticky="ew", columnspan=2)
        
        self.btn_edit = ctk.CTkButton(self.io_frame, text="Edit Macro", command=self.open_editor, height=28, fg_color="#5A2E91", hover_color="#4A1E71", font=FONT_CONTROL_BOLD)
        self.btn_edit.grid(row=1, column=0, padx=5, pady=5, columnspan=2, sticky="ew")
        
        self.btn_playlist = ctk.CTkButton(self.io_frame, text="Playlist", command=self.open_playlist_editor, height=28, fg_color="#0e7490", hover_color="#0c5e75", font=FONT_CONTROL_BOLD)
        self.btn_playlist.grid(row=1, column=2, padx=5, pady=5, sticky="ew")

        self.btn_bind_rec = ctk.CTkButton(self.io_frame, text=f"Rec: {self.settings['rec_hotkey']}", command=lambda: self.bind_key('rec'), height=28, fg_color="#333", border_width=1, border_color="#555", font=FONT_CONTROL)
        self.btn_bind_rec.grid(row=2, column=0, padx=5, pady=5, sticky="ew")
        self.btn_bind_play = ctk.CTkButton(self.io_frame, text=f"Play: {self.settings['play_hotkey']}", command=lambda: self.bind_key('play'), height=28, fg_color="#333", border_width=1, border_color="#555", font=FONT_CONTROL)
        self.btn_bind_play.grid(row=2, column=1, padx=5, pady=5, sticky="ew")
        self.btn_bind_pause = ctk.CTkButton(self.io_frame, text=f"Pause: {self.settings['pause_hotkey']}", command=lambda: self.bind_key('pause'), height=28, fg_color="#333", border_width=1, border_color="#555", font=FONT_CONTROL)
        self.btn_bind_pause.grid(row=2, column=2, padx=5, pady=5, sticky="ew")

        # Footer (row 8 — after progress bar slot at row 7)
        self.footer_frame = ctk.CTkFrame(self.main_scroll_frame, fg_color="transparent")
        self.footer_frame.grid(row=8, column=0, pady=(5, 10))

        self.lbl_footer = ctk.CTkLabel(self.footer_frame, text="PyTinyTask", font=FONT_CAPTION, text_color="#555")
        self.lbl_footer.pack()

        self._main_view_frames = (
            self.action_frame,
            self.filter_frame,
            self.sway_main_frame,
            self.settings_frame,
            self.rec_options_frame,
            self.io_frame,
            self.footer_frame,
        )
        self.settings_tab_frame.grid_remove()

    def open_editor(self):
        # Check if editor is already open
        if self.visual_editor and self.visual_editor.winfo_exists():
            self.visual_editor.lift()  # Bring existing window to front
            self.visual_editor.focus_force()
            return
        
        # Open Visual Macro Maker and track the instance, even for blank macros
        editor_actions = clone_actions(self.recorder.actions or [])
        editor_footage = self.recorder.get_footage_source()
        self.visual_editor = VisualMacroMaker(
            editor_actions,
            self.on_editor_save,
            footage=editor_footage,
            view_state=self.editor_view_state,
        )
        self.visual_editor.bind("<Destroy>", self._on_visual_editor_destroy, add="+")

    def _on_visual_editor_destroy(self, event):
        if self.visual_editor and event.widget is self.visual_editor:
            self._capture_open_editor_view_state()
            self.visual_editor = None

    def _capture_open_editor_view_state(self):
        editor = getattr(self, 'visual_editor', None)
        if not editor:
            return

        get_view_state = getattr(editor, 'get_editor_view_state', None)
        if callable(get_view_state):
            try:
                self.editor_view_state = get_view_state()
            except Exception:
                logger.debug("Failed to capture editor view state", exc_info=True)

    def _playlist_target_status_text(self):
        playlist = getattr(self, '_active_playlist', None)
        if playlist is None:
            return "No playlist armed"

        entry_count = len(getattr(playlist, 'entries', []) or [])
        playlist_name = getattr(playlist, 'name', '') or 'Untitled Playlist'
        entry_label = 'entry' if entry_count == 1 else 'entries'
        return (
            f"Playlist armed: {playlist_name} ({entry_count} {entry_label}) | "
            f"Press {self.settings['play_hotkey']} to play"
        )

    def _arm_playlist_play_target(self, playlist, announce: bool = True):
        """Make the given playlist the normal target for Play/hotkey playback."""
        self._active_playlist = playlist
        self._play_target_mode = 'playlist'

        if announce and not (
            self.recorder.recording
            or self._play_starting
            or self.player.playing
            or self.player.has_active_worker()
            or self._playlist_active
            or self.playlist_player.running
            or self.playlist_player.has_active_worker()
        ):
            self.lbl_substatus.configure(text=self._playlist_target_status_text())

    def _arm_macro_play_target(self):
        """Return Play/hotkey behavior to the standalone macro timeline."""
        self._play_target_mode = 'macro'

    def _get_playlist_play_target(self):
        if getattr(self, '_play_target_mode', 'macro') != 'playlist':
            return None
        return getattr(self, '_active_playlist', None)

    def on_editor_save(self, new_actions, editor_view_state=None):
        getattr(self, '_arm_macro_play_target', lambda: None)()
        self.recorder.actions = clone_actions(new_actions)
        if isinstance(editor_view_state, dict):
            self.editor_view_state = editor_view_state
        if getattr(self, '_current_recording_autosave_path', None):
            self._autosave_current_unsaved_recording(reason="editor_saved", reuse_current=True)
        self._clear_recording_restore_history()
        self.visual_editor = None  # Clear reference when editor closes
        
        # Paused playback continues from its frozen runtime snapshot.
        if self.player.playing and self.player.paused:
            self.lbl_status.configure(text="PLAY PAUSED", text_color="#B08D27")
            self.lbl_substatus.configure(text="Macro updated — changes apply on next play")
            self.btn_pause.configure(text="▶ RESUME", fg_color="#2B8039", hover_color="#1E5928")
            self.btn_edit.configure(state="normal")
            logger.info(f"Macro updated during paused playback: {len(new_actions)} actions (applies next run)")
            return

        self.lbl_status.configure(text="READY", text_color="#3B8ED0")
        self.lbl_substatus.configure(text=f"{len(new_actions)} actions")

    def toggle_topmost(self):
        is_top = bool(self.switch_top.get())
        self.attributes("-topmost", is_top)
        self.settings['always_on_top'] = is_top

    def update_speed_from_slider(self, value):
        self.var_speed.set(f"{value:.1f}")

    def on_speed_entry_change(self, event=None):
        try:
            val = float(self.var_speed.get())
            if not (val > 0 and val < float("inf")):
                raise ValueError
            self.var_speed.set(f"{val:.1f}")
            self.slider_speed.set(min(self._speed_slider_max, max(self._speed_slider_min, val)))
        except (ValueError, tk.TclError):
            pass

    def _commit_settings_entry_on_return(self, event=None, callback=None):
        if callback is not None:
            callback(event)
        else:
            self.update_settings_from_ui()

        widget = getattr(event, 'widget', None)
        try:
            if widget is not None:
                widget.selection_clear()
        except Exception:
            pass

        try:
            self.focus_set()
        except tk.TclError:
            pass
        return "break"

    @staticmethod
    def _normalize_footage_scope(value):
        value = str(value or "").strip().lower()
        if value in {FOOTAGE_SCOPE_SCREEN, "one", "one screen", "single", "monitor"}:
            return FOOTAGE_SCOPE_SCREEN
        return FOOTAGE_SCOPE_ALL

    @staticmethod
    def _coerce_screen_rect(rect):
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            return None
        try:
            left, top, right, bottom = [int(value) for value in rect]
        except (TypeError, ValueError):
            return None
        if right <= left or bottom <= top:
            return None
        return left, top, right, bottom

    @staticmethod
    def _footage_monitor_key(rect):
        coerced = ModernTinyTask._coerce_screen_rect(rect)
        if not coerced:
            return ""
        return ",".join(str(value) for value in coerced)

    @staticmethod
    def _footage_monitor_label(index, rect):
        left, top, right, bottom = rect
        return f"Screen {index} ({right - left}x{bottom - top} @ {left},{top})"

    def _selected_footage_scope(self):
        if hasattr(self, 'seg_footage_scope'):
            try:
                label = self.seg_footage_scope.get()
                return FOOTAGE_SCOPE_VALUES.get(label, self._normalize_footage_scope(label))
            except Exception:
                pass
        return self._normalize_footage_scope(getattr(self, 'settings', {}).get("footage_scope"))

    def _selected_footage_monitor_option(self):
        options = getattr(self, '_footage_monitor_options', []) or []
        if not options:
            return None

        selected_label = ""
        if hasattr(self, 'combo_footage_monitor'):
            try:
                selected_label = self.combo_footage_monitor.get()
            except Exception:
                selected_label = ""
        for option in options:
            if option.get("label") == selected_label:
                return option

        selected_key = str(getattr(self, 'settings', {}).get("footage_monitor", "") or "")
        for option in options:
            if option.get("key") == selected_key:
                return option
        return options[0]

    def _selected_footage_monitor_key(self):
        option = self._selected_footage_monitor_option()
        return option.get("key", "") if option else ""

    def _selected_footage_capture_rect(self):
        if self._selected_footage_scope() != FOOTAGE_SCOPE_SCREEN:
            return None
        option = self._selected_footage_monitor_option()
        return option.get("rect") if option else None

    def _refresh_footage_monitor_options(self, preserve_current=True):
        current_key = ""
        if preserve_current:
            current_key = self._selected_footage_monitor_key()
        if not current_key:
            current_key = str(self.settings.get("footage_monitor", "") or "")

        options = []
        for index, rect in enumerate(_get_footage_monitor_rects(), start=1):
            coerced = self._coerce_screen_rect(rect)
            if not coerced:
                continue
            options.append({
                "key": self._footage_monitor_key(coerced),
                "label": self._footage_monitor_label(index, coerced),
                "rect": coerced,
            })
        self._footage_monitor_options = options

        if not hasattr(self, 'combo_footage_monitor'):
            return

        if not options:
            self.combo_footage_monitor.configure(values=["No screen"])
            self.combo_footage_monitor.set("No screen")
            return

        selected = next((option for option in options if option["key"] == current_key), options[0])
        self.combo_footage_monitor.configure(values=[option["label"] for option in options])
        self.combo_footage_monitor.set(selected["label"])

    def toggle_record_footage_ui(self):
        enabled = bool(self.switch_record_footage.get()) if hasattr(self, 'switch_record_footage') else True
        scope = self._selected_footage_scope()
        scope_state = "normal" if enabled else "disabled"
        monitor_options = getattr(self, '_footage_monitor_options', []) or []
        monitor_state = "readonly" if enabled and scope == FOOTAGE_SCOPE_SCREEN and monitor_options else "disabled"

        if hasattr(self, 'seg_footage_scope'):
            self.seg_footage_scope.configure(state=scope_state)
        if hasattr(self, 'combo_footage_monitor'):
            self.combo_footage_monitor.configure(state=monitor_state)
        if hasattr(self, 'main_scroll_frame'):
            self._schedule_main_scrollbar_update()

    def on_footage_scope_change(self, value=None):
        self._refresh_footage_monitor_options(preserve_current=True)
        self.settings["footage_scope"] = self._selected_footage_scope()
        self.toggle_record_footage_ui()

    def on_footage_monitor_change(self, value=None):
        self.settings["footage_monitor"] = self._selected_footage_monitor_key()

    def toggle_bg_ui(self):
        self.switch_bg.deselect()
        self.switch_bg_compat.deselect()
        self.switch_bg.configure(state="disabled")
        self.switch_bg_compat.configure(state="disabled")
        self.lbl_bg_mode_info.pack_forget()
        self.frame_target.pack_forget()

    def toggle_isolated_playback_ui(self):
        enabled = bool(self.switch_isolated_playback.get())
        if hasattr(self, 'entry_isolated_app_command'):
            self.entry_isolated_app_command.configure(state="normal" if enabled else "disabled")
        if hasattr(self, 'entry_isolated_start_delay'):
            self.entry_isolated_start_delay.configure(state="normal" if enabled else "disabled")
        if hasattr(self, 'combo_isolated_mode'):
            self.combo_isolated_mode.configure(
                state="disabled" if not enabled or self._isolated_session is not None else "normal"
            )
        if hasattr(self, 'btn_isolated_browse'):
            self.btn_isolated_browse.configure(state="normal" if enabled else "disabled")
        refresh_target_button = getattr(self, '_refresh_isolated_session_button', None)
        if callable(refresh_target_button):
            refresh_target_button()

    def _refresh_isolated_session_button(self):
        button = getattr(self, 'btn_isolated_session', None)
        session = getattr(self, '_isolated_session', None)
        ready = bool(getattr(self, '_isolated_session_ready', False))
        opening = bool(getattr(self, '_isolated_start_thread', None) and self._isolated_start_thread.is_alive())
        busy = bool(
            getattr(getattr(self, 'recorder', None), 'recording', False)
            or getattr(self, '_playback_runtime_active', lambda: False)()
        )
        try:
            if session is not None and ready:
                text, state = "Close target", "disabled" if busy else "normal"
            elif opening:
                text, state = "Cancel open", "normal"
            else:
                enabled = bool(getattr(self, 'switch_isolated_playback', None) and self.switch_isolated_playback.get())
                text, state = "Open target", "normal" if enabled else "disabled"
            if button is not None:
                button.configure(text=text, state=state)
            main_button = getattr(self, 'btn_isolated_session_main', None)
            if main_button is not None:
                main_text = {
                    "Open target": "Open",
                    "Close target": "Close",
                    "Cancel open": "Cancel",
                }.get(text, text)
                main_button.configure(text=main_text, state=state)
            status = getattr(self, 'lbl_isolated_main_status', None)
            if status is not None:
                if ready:
                    status.configure(text="Target ready", text_color="#3B8ED0")
                elif opening:
                    status.configure(text="Starting…", text_color="#B08D27")
                elif bool(getattr(self, 'switch_isolated_playback', None) and self.switch_isolated_playback.get()):
                    status.configure(text="On · closed", text_color="gray")
                else:
                    status.configure(text="Off", text_color="gray")
        except tk.TclError:
            pass

    def browse_isolated_app(self):
        dialog = ctk.CTkToplevel(self)
        dialog.title("Choose an application")
        dialog.geometry("560x620")
        dialog.minsize(420, 360)
        dialog.transient(self)
        dialog.grab_set()

        ctk.CTkLabel(
            dialog,
            text="Choose an installed desktop application to open inside the Sway target.",
            wraplength=500,
            justify="left",
            font=FONT_CONTROL,
        ).pack(fill="x", padx=16, pady=(16, 8))
        search_var = ctk.StringVar(value="")
        search = ctk.CTkEntry(dialog, textvariable=search_var, placeholder_text="Search applications…")
        search.pack(fill="x", padx=16, pady=(0, 8))
        app_list = ctk.CTkScrollableFrame(dialog, label_text="Installed applications")
        app_list.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        status = ctk.CTkLabel(dialog, text="Loading installed applications…", anchor="w", text_color="gray")
        status.pack(fill="x", padx=18, pady=(0, 6))

        # Desktop entry discovery can traverse thousands of files on Fedora.
        # Keep it off Tk's event loop and reuse the result briefly when the
        # picker is opened again. The UI only creates a small, fixed row pool.
        cached = getattr(self, "_isolated_apps_cache", None)
        if cached and time.monotonic() - cached[0] < 60:
            apps = cached[1]
        else:
            apps = None
        result_queue = queue.Queue(maxsize=1)
        if apps is None:
            def discover_apps():
                try:
                    result_queue.put((linux_applications.list_desktop_applications(), None))
                except Exception as exc:
                    result_queue.put((None, str(exc)))

            threading.Thread(target=discover_apps, name="DesktopAppDiscovery", daemon=True).start()

        visible_limit = 24
        row_buttons = []
        row_apps = [None] * visible_limit

        def choose(app):
            if app is not None:
                self.var_isolated_app_command.set(app.command_text)
                dialog.destroy()

        for index in range(visible_limit):
            button = ctk.CTkButton(app_list, text="", anchor="w", font=FONT_CONTROL)
            row_buttons.append(button)

        def render_apps():
            if apps is None:
                return
            query = search_var.get().strip().casefold()
            matches = [
                app for app in apps
                if query in app.name.casefold()
                or query in app.comment.casefold()
                or query in app.desktop_id.casefold()
            ]
            if not matches:
                for button in row_buttons:
                    button.pack_forget()
                status.configure(text="No matches. Browse for an executable or enter a command manually.")
                return
            shown = matches[:visible_limit]
            for index, button in enumerate(row_buttons):
                if index >= len(shown):
                    button.pack_forget()
                    row_apps[index] = None
                    continue
                app = shown[index]
                row_apps[index] = app
                label = app.name + (f"  ·  {app.comment}" if app.comment else "")
                button.configure(text=label, command=lambda slot=index: choose(row_apps[slot]))
                if not button.winfo_manager():
                    button.pack(fill="x", padx=3, pady=2)
            if len(matches) > visible_limit:
                status.configure(text=f"Showing {visible_limit} of {len(matches)} apps. Type to narrow the list.")
            else:
                status.configure(text=f"{len(matches)} installed app{'s' if len(matches) != 1 else ''}")

        render_after = None

        def schedule_render(*_):
            nonlocal render_after
            if apps is None:
                return
            if render_after is not None:
                try:
                    dialog.after_cancel(render_after)
                except tk.TclError:
                    pass
            render_after = dialog.after(120, render_apps)

        search_var.trace_add("write", schedule_render)

        def poll_discovery():
            nonlocal apps
            if not dialog.winfo_exists():
                return
            try:
                discovered, error = result_queue.get_nowait()
            except queue.Empty:
                dialog.after(50, poll_discovery)
                return
            if error:
                status.configure(text=f"Could not load installed applications: {error}")
                return
            apps = discovered or []
            self._isolated_apps_cache = (time.monotonic(), apps)
            render_apps()

        if apps is not None:
            render_apps()
        else:
            dialog.after(50, poll_discovery)

        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        search.focus_set()
        footer = ctk.CTkFrame(dialog, fg_color="transparent")
        footer.pack(fill="x", padx=16, pady=(0, 14))

        def browse_executable():
            path = filedialog.askopenfilename(parent=dialog, title="Select application executable")
            if path:
                self.var_isolated_app_command.set(shlex.quote(path))
                dialog.destroy()

        ctk.CTkButton(
            footer,
            text="Browse executable…",
            width=150,
            command=browse_executable,
        ).pack(side="left")
        ctk.CTkButton(footer, text="Cancel", width=90, command=dialog.destroy).pack(side="right")

    def on_isolated_mode_change(self, value=None):
        mode = 'headless' if str(value or self.combo_isolated_mode.get()) == 'Hidden headless' else 'visible'
        self.settings['isolated_session_mode'] = mode
        self.toggle_isolated_playback_ui()

    def toggle_isolated_session(self):
        if getattr(self.recorder, 'recording', False) or self._playback_runtime_active():
            return
        if self._isolated_start_thread and self._isolated_start_thread.is_alive():
            self._isolated_start_cancelled = True
            self._refresh_isolated_session_button()
            return
        if self._isolated_session is not None and self._isolated_session_ready:
            self._close_isolated_session(force=True)
            self.lbl_substatus.configure(text="Isolated target closed")
            self.toggle_isolated_playback_ui()
            return
        self._open_isolated_session()

    def _open_isolated_session(self):
        command_text = str(self.var_isolated_app_command.get() or '').strip()
        try:
            app_argv = shlex.split(command_text)
        except ValueError as exc:
            messagebox.showerror("Isolated target", f"Invalid application command:\n{exc}")
            return
        if not app_argv:
            messagebox.showerror("Isolated target", "Choose an application or enter its command first.")
            return
        try:
            app_start_delay = float(self.var_isolated_start_delay.get())
            if not math.isfinite(app_start_delay) or not 0 <= app_start_delay <= 600:
                raise ValueError("Enter a delay from 0 to 600 seconds.")
        except (TypeError, ValueError, tk.TclError) as exc:
            messagebox.showerror("Isolated target", f"Invalid target startup delay:\n{exc}")
            return

        visible = self.combo_isolated_mode.get() == "Visible window"
        try:
            if visible:
                monitors = linux_screen.get_monitors(refresh=True)
                if not monitors:
                    raise RuntimeError("Could not read a monitor to size the visible Sway target.")
                left, top, right, bottom = monitors[0]['rect']
            else:
                left, top, right, bottom = linux_screen.get_virtual_screen_rect()
            width, height = max(1, right - left), max(1, bottom - top)
        except Exception as exc:
            messagebox.showerror("Isolated target", str(exc))
            return

        session = HeadlessSwaySession(
            width=width,
            height=height,
            coordinate_origin=(left, top),
            visible=visible,
        )
        session.keep_open = True
        self._isolated_session = session
        self._isolated_session_ready = False
        self._isolated_session_kind = 'visible' if visible else 'headless'
        self._isolated_start_cancelled = False
        self.lbl_status.configure(text="OPENING ISOLATED TARGET", text_color="#B08D27")
        self.lbl_substatus.configure(text=f"Starting {'visible' if visible else 'headless'} Sway target…")
        self.toggle_isolated_playback_ui()

        def prepare_target():
            try:
                session.start()
                app_process = session.launch_app(app_argv)
                wait_until = time.monotonic() + app_start_delay
                while time.monotonic() < wait_until:
                    if self._isolated_start_cancelled:
                        session.close()
                        self.after(0, self._isolated_start_cancelled_ui)
                        return
                    if app_process.poll() is not None:
                        raise RuntimeError("The target application exited during its startup wait.")
                    time.sleep(min(0.05, wait_until - time.monotonic()))
                if app_process.poll() is not None:
                    raise RuntimeError("The target application exited during startup.")
                self.after(0, lambda: self._isolated_target_opened(session))
            except Exception as exc:
                session.close()
                try:
                    self.after(0, lambda error=str(exc): self._isolated_target_open_failed(session, error))
                except (RuntimeError, tk.TclError):
                    logger.debug("UI was closed while isolated target startup failed: %s", exc)

        thread = threading.Thread(
            target=prepare_target,
            name="IsolatedSwayTargetStartup",
            daemon=False,
        )
        self._isolated_start_thread = thread
        thread.start()

    def _isolated_target_opened(self, session):
        if session is not self._isolated_session or self._isolated_start_cancelled:
            session.close()
            if session is self._isolated_session:
                self._isolated_start_cancelled_ui()
            return
        self._isolated_session_ready = True
        self._isolated_start_thread = None
        self.lbl_status.configure(text="ISOLATED TARGET READY", text_color="#3B8ED0")
        self.lbl_substatus.configure(
            text=f"Target ready · {session.width}×{session.height}"
        )
        self.toggle_isolated_playback_ui()

    def _isolated_target_open_failed(self, session, error):
        if session is not self._isolated_session:
            return
        self._isolated_session = None
        self._isolated_session_ready = False
        self._isolated_session_kind = None
        self._isolated_start_thread = None
        self.lbl_status.configure(text="READY", text_color="#3B8ED0")
        self.lbl_substatus.configure(text="Could not open isolated target")
        self.toggle_isolated_playback_ui()
        self._show_isolated_failure_dialog(error)

    def _show_isolated_failure_dialog(self, error):
        """Show why the isolated target failed, with the fix one copy away.

        The most common failure is the missing private Sway build, whose fix
        is a shell command. A plain error box forces the user to retype it
        from a screenshot; offering a copy button turns the error into the
        instruction it should have been.
        """
        fixable = 'Build it with:' in error
        if not fixable:
            messagebox.showerror("Isolated target", error)
            return
        dialog = ctk.CTkToplevel(self)
        dialog.title("Isolated target needs setup")
        dialog.geometry("640x260")
        dialog.transient(self)
        dialog.grab_set()
        dialog.attributes("-topmost", True)
        ctk.CTkLabel(
            dialog,
            text="The isolated target could not start because the private Sway compositor is missing.",
            wraplength=600,
            justify="left",
        ).pack(padx=20, pady=(20, 8), anchor="w")
        command_text = error.split('Build it with:\n', 1)[1].split('\n', 1)[0].strip()
        command_box = ctk.CTkTextbox(dialog, height=64)
        command_box.pack(padx=20, pady=8, fill="x")
        command_box.insert("1.0", command_text)
        command_box.configure(state="disabled")

        def copy_command():
            self.clipboard_clear()
            self.clipboard_append(command_text)
            copy_button.configure(text="Copied ✓")

        def close():
            dialog.grab_release()
            dialog.destroy()

        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(padx=20, pady=(8, 20), fill="x")
        copy_button = ctk.CTkButton(buttons, text="Copy build command", command=copy_command)
        copy_button.pack(side="left")
        ctk.CTkButton(buttons, text="Close", command=close).pack(side="right")
        ctk.CTkLabel(
            buttons,
            text="Needs podman + network. Installs to ~/.local/share/pytinytask/sway.",
            wraplength=320,
            justify="left",
        ).pack(side="left", padx=12)
        dialog.protocol("WM_DELETE_WINDOW", close)
    
    def toggle_game_mode_ui(self):
        """Keep the compact game-mode control in sync with its setting."""
        self.settings['game_mode'] = bool(self.switch_game_mode.get())
    
    def refresh_window_list(self):
        raw_windows = get_open_windows()
        self.open_windows_map = {title: hwnd for hwnd, title in raw_windows}
        titles = list(self.open_windows_map.keys())
        self.combo_windows.configure(values=titles)
        if titles: self.combo_windows.set(titles[0])

    @staticmethod
    def _recording_restore_entry_has_data(entry):
        if not isinstance(entry, dict):
            return False
        return entry.get("actions") is not None or entry.get("footage") is not None

    def _recording_restore_stack(self, attr_name, legacy_actions_attr, legacy_footage_attr):
        stack = getattr(self, attr_name, None)
        if isinstance(stack, list):
            return stack

        stack = []
        legacy_actions = getattr(self, legacy_actions_attr, None)
        legacy_footage = getattr(self, legacy_footage_attr, None)
        entry = {
            "actions": clone_actions(legacy_actions) if legacy_actions is not None else None,
            "footage": legacy_footage,
        }
        if ModernTinyTask._recording_restore_entry_has_data(entry):
            stack.append(entry)
        setattr(self, attr_name, stack)
        return stack

    def _sync_recording_restore_legacy_fields(self):
        undo_stack = getattr(self, "_recording_restore_undo_stack", None)
        redo_stack = getattr(self, "_recording_restore_redo_stack", None)
        undo_entry = undo_stack[-1] if isinstance(undo_stack, list) and undo_stack else None
        redo_entry = redo_stack[-1] if isinstance(redo_stack, list) and redo_stack else None

        previous_actions = undo_entry.get("actions") if undo_entry else None
        future_actions = redo_entry.get("actions") if redo_entry else None
        self.previous_actions = clone_actions(previous_actions) if previous_actions is not None else None
        self.future_actions = clone_actions(future_actions) if future_actions is not None else None
        self.previous_footage = undo_entry.get("footage") if undo_entry else None
        self.future_footage = redo_entry.get("footage") if redo_entry else None

    def _release_recording_restore_entry(self, entry, preserve=None):
        if not isinstance(entry, dict):
            return
        source = entry.get("footage")
        release = getattr(self, "_release_temp_footage_source", None)
        if callable(release):
            release(source, preserve=preserve)
        else:
            delete_footage_store(source)
        entry["footage"] = None

    def _release_recording_restore_stack(self, entries, preserve=None):
        for entry in list(entries or []):
            ModernTinyTask._release_recording_restore_entry(self, entry, preserve=preserve)

    def _capture_current_recording_restore_entry(self, *, include_empty_actions=False):
        recorder = getattr(self, "recorder", None)
        current_actions = getattr(recorder, "actions", None) if recorder is not None else None
        actions = clone_actions(current_actions or [])
        footage = None
        clone_footage = getattr(self, "_clone_current_footage_to_temp", None)
        if callable(clone_footage):
            footage = clone_footage()
        else:
            frames = getattr(recorder, "footage_frames", []) if recorder is not None else []
            footage = clone_footage_frames(frames) if frames else None

        if actions or footage or include_empty_actions:
            return {
                "actions": actions if (actions or include_empty_actions) else None,
                "footage": footage,
            }
        return None

    def _clear_recording_restore_redo(self):
        redo_stack = ModernTinyTask._recording_restore_stack(
            self,
            "_recording_restore_redo_stack",
            "future_actions",
            "future_footage",
        )
        ModernTinyTask._release_recording_restore_stack(self, redo_stack)
        redo_stack.clear()
        ModernTinyTask._sync_recording_restore_legacy_fields(self)

    def _push_recording_restore_undo(self, entry):
        if not ModernTinyTask._recording_restore_entry_has_data(entry):
            return

        undo_stack = ModernTinyTask._recording_restore_stack(
            self,
            "_recording_restore_undo_stack",
            "previous_actions",
            "previous_footage",
        )
        undo_stack.append(entry)
        undo_limit = ModernTinyTask._recording_restore_undo_limit(self)
        while len(undo_stack) > undo_limit:
            dropped = undo_stack.pop(0)
            ModernTinyTask._release_recording_restore_entry(self, dropped)
        ModernTinyTask._sync_recording_restore_legacy_fields(self)

    def _apply_recording_restore_entry(self, entry):
        recorder = getattr(self, "recorder", None)
        if recorder is None:
            return

        actions = entry.get("actions") if isinstance(entry, dict) else None
        recorder.actions = clone_actions(actions or [])
        set_footage = getattr(self, "_set_recorder_footage_source", None)
        if callable(set_footage):
            set_footage(entry.get("footage") if isinstance(entry, dict) else None)
        else:
            recorder.footage_frames = clone_footage_frames(entry.get("footage") if isinstance(entry, dict) else None)

    def _refresh_recording_restore_controls(self):
        undo_stack = ModernTinyTask._recording_restore_stack(
            self,
            "_recording_restore_undo_stack",
            "previous_actions",
            "previous_footage",
        )
        redo_stack = ModernTinyTask._recording_restore_stack(
            self,
            "_recording_restore_redo_stack",
            "future_actions",
            "future_footage",
        )
        ModernTinyTask._sync_recording_restore_legacy_fields(self)

        recording_locked = bool(getattr(getattr(self, 'recorder', None), 'recording', False))
        undo_available = bool(undo_stack)
        redo_available = bool(redo_stack)
        undo_state = "normal" if undo_available and not recording_locked else "disabled"
        redo_state = "normal" if redo_available and not recording_locked else "disabled"

        if hasattr(self, 'btn_undo_rec'):
            self.btn_undo_rec.configure(state=undo_state)
        if hasattr(self, 'btn_redo_rec'):
            self.btn_redo_rec.configure(state=redo_state)

    def _clear_recording_restore_history(self):
        undo_stack = ModernTinyTask._recording_restore_stack(
            self,
            "_recording_restore_undo_stack",
            "previous_actions",
            "previous_footage",
        )
        redo_stack = ModernTinyTask._recording_restore_stack(
            self,
            "_recording_restore_redo_stack",
            "future_actions",
            "future_footage",
        )
        ModernTinyTask._release_recording_restore_stack(self, undo_stack)
        ModernTinyTask._release_recording_restore_stack(self, redo_stack)
        undo_stack.clear()
        redo_stack.clear()
        self.previous_actions = None
        self.future_actions = None
        self.previous_footage = None
        self.future_footage = None
        refresh_controls = getattr(self, "_refresh_recording_restore_controls", None)
        if callable(refresh_controls):
            refresh_controls()
        else:
            ModernTinyTask._refresh_recording_restore_controls(self)

    def _release_temp_footage_source(self, source, preserve=None):
        if not isinstance(source, str):
            return False

        preserve = preserve or []
        try:
            source_abs = os.path.abspath(source)
            for preserved_source in preserve:
                if isinstance(preserved_source, str) and os.path.abspath(preserved_source) == source_abs:
                    return False
        except Exception:
            return False

        return delete_footage_store(source)

    def _cleanup_temp_footage_sources(self, include_current=False):
        current_source = getattr(self.recorder, 'footage_store_path', None) if include_current else None
        undo_stack = ModernTinyTask._recording_restore_stack(
            self,
            "_recording_restore_undo_stack",
            "previous_actions",
            "previous_footage",
        )
        redo_stack = ModernTinyTask._recording_restore_stack(
            self,
            "_recording_restore_redo_stack",
            "future_actions",
            "future_footage",
        )
        ModernTinyTask._release_recording_restore_stack(self, undo_stack, preserve=[current_source])
        ModernTinyTask._release_recording_restore_stack(self, redo_stack, preserve=[current_source])
        undo_stack.clear()
        redo_stack.clear()
        self.previous_actions = None
        self.future_actions = None
        self.previous_footage = None
        self.future_footage = None

        if include_current and self._release_temp_footage_source(current_source):
            self.recorder.footage_store_path = None
            self.recorder._footage_frame_count = 0

    def _clone_current_footage_to_temp(self):
        source = getattr(self.recorder, 'footage_store_path', None)
        if not source:
            source = getattr(self.recorder, 'footage_frames', [])
        store = copy_footage_source_to_temp(source)
        if not store:
            return None
        path = store.path
        store.close()
        return path

    def _set_recorder_footage_source(self, source):
        previous_source = getattr(self.recorder, 'footage_store_path', None)
        self.recorder.footage_frames = []
        self.recorder.footage_store_path = None
        self.recorder._footage_frame_count = 0
        if isinstance(source, str) and os.path.exists(source):
            self.recorder.footage_store_path = source
            footage_header = read_compressed_footage_header(source)
            if footage_header:
                try:
                    self.recorder._footage_frame_count = int(footage_header.get("frames", 0) or 0)
                except (TypeError, ValueError):
                    self.recorder._footage_frame_count = 0
            else:
                store = FootageStore(source)
                try:
                    self.recorder._footage_frame_count = store.frame_count()
                finally:
                    store.close()
        elif source:
            frames = clone_footage_frames(source)
            self.recorder.footage_frames = frames
            self.recorder._footage_frame_count = len(frames)
        self._release_temp_footage_source(previous_source, preserve=[self.recorder.footage_store_path])

    @staticmethod
    def _extract_editor_view_state(data):
        if not isinstance(data, dict):
            return None

        editor = data.get("editor")
        if not isinstance(editor, dict):
            return None
        viewport = editor.get("viewport")
        if not isinstance(viewport, dict):
            return None

        try:
            zoom = float(viewport.get("zoom", 1.0))
            pan_x = float(viewport.get("pan_x", 0.0))
            pan_y = float(viewport.get("pan_y", 0.0))
        except (TypeError, ValueError):
            return None

        if not (zoom > 0 and zoom < float("inf")):
            return None
        if not (abs(pan_x) < float("inf") and abs(pan_y) < float("inf")):
            return None

        return {
            "viewport": {
                "zoom": max(0.3, min(3.0, zoom)),
                "pan_x": pan_x,
                "pan_y": pan_y,
            }
        }

    def _snapshot_recording_restore_history(self):
        ModernTinyTask._clear_recording_restore_redo(self)
        entry = ModernTinyTask._capture_current_recording_restore_entry(self)
        ModernTinyTask._push_recording_restore_undo(self, entry)
        refresh_controls = getattr(self, "_refresh_recording_restore_controls", None)
        if callable(refresh_controls):
            refresh_controls()
        else:
            ModernTinyTask._refresh_recording_restore_controls(self)

    def _handle_recording_redo_shortcut(self, event=None):
        if self.redo_last_recording():
            return "break"
        return None

    # --- Logic Connectors ---
    
    def toggle_rec(self):
        if self.recorder.recording: self.stop_rec()
        else: self.start_rec()

    def _playback_runtime_active(self):
        return bool(
            getattr(self, '_play_starting', False)
            or getattr(self, '_play_pending', False)
            or self.player.playing
            or self.player.has_active_worker()
            or getattr(self, '_playlist_start_pending', False)
            or getattr(self, '_playlist_active', False)
            or self.playlist_player.running
            or self.playlist_player.has_active_worker()
        )
        
    def start_rec(self):
        if self._playback_runtime_active():
            logger.info("Recording start ignored while playback is active")
            self.lbl_substatus.configure(text="Stop playback before recording")
            return

        isolated_enabled = bool(getattr(self, 'switch_isolated_playback', None) and self.switch_isolated_playback.get())
        isolated_session = getattr(self, '_isolated_session', None)
        isolated_visible = isolated_enabled and getattr(self, '_isolated_session_kind', None) == 'visible'
        if isolated_enabled and (
            not getattr(self, '_isolated_session_ready', False) or not isolated_visible
        ):
            messagebox.showinfo(
                "Isolated recording",
                "Open the target in Visible window mode before recording. Start and stop recording with the configured hotkey while the target is active, then switch back to PyTinyTask.",
            )
            return

        mode = self.seg_rec_mode.get()
        rec_mouse = mode in ["All", "Mouse"]
        rec_keys = mode in ["All", "Keys"]
        relative_mode = False
        game_mode = bool(self.switch_game_mode.get())
        use_raw_input = bool(rec_mouse or rec_keys)

        target_window_title = ''
        target_window_class = ''

        self._apply_window_icon_state('recording', force=True)

        getattr(self, '_arm_macro_play_target', lambda: None)()
        
        # Save current actions for one-step restore/redo history
        self._snapshot_recording_restore_history()
        
        # Append mode: keep existing actions
        append_mode = bool(self.switch_append.get())
        record_footage = bool(self.switch_record_footage.get())
        if record_footage:
            self._refresh_footage_monitor_options(preserve_current=True)
        footage_capture_rect = self._selected_footage_capture_rect() if record_footage else None
        cursor_origin = (0, 0)
        cursor_bounds = None
        cursor_source_size = None
        if isolated_visible and isolated_session is not None:
            cursor_origin = tuple(isolated_session.coordinate_origin)
            cursor_bounds = (0, 0, isolated_session.width, isolated_session.height)
            host_window = getattr(isolated_session, 'host_window', None) or {}
            try:
                source_width = int(host_window.get('client_w') or host_window.get('w') or 0)
                source_height = int(host_window.get('client_h') or host_window.get('h') or 0)
                if source_width > 0 and source_height > 0:
                    cursor_source_size = (source_width, source_height)
            except (TypeError, ValueError):
                cursor_source_size = None
            if record_footage:
                origin_x, origin_y = cursor_origin
                footage_capture_rect = (
                    origin_x,
                    origin_y,
                    origin_x + isolated_session.width,
                    origin_y + isolated_session.height,
                )
        append_actions = list(self.recorder.actions) if append_mode and self.recorder.actions else None
        append_footage = None
        if not append_mode:
            self.editor_view_state = None
        if append_mode:
            append_footage = getattr(self.recorder, 'footage_store_path', None) or clone_footage_frames(getattr(self.recorder, 'footage_frames', []))
        # Collect VK codes for hotkeys so the raw input thread skips them
        # (allows pynput GlobalHotKeys to still fire rec/play/pause hotkeys)
        hotkey_vk_codes = set()
        hotkey_callbacks = {}
        hotkey_release_callbacks = {}
        if use_raw_input:
            hotkey_vk_codes = self._get_hotkey_vk_codes()
            hotkey_scan_codes = self._get_hotkey_scan_codes()
            hotkey_key_strings = self._get_hotkey_key_strings()
            hotkey_callbacks = self._get_hotkey_callbacks()
            hotkey_release_callbacks = self._get_hotkey_release_callbacks()
        else:
            hotkey_scan_codes = set()
            hotkey_key_strings = set()
        
        try:
            self.recorder.start(rec_mouse, rec_keys, game_mode=game_mode,
                              relative_mode=relative_mode,
                              target_window_title=target_window_title,
                              target_window_class=target_window_class,
                              append_actions=append_actions,
                              append_footage=append_footage,
                              hotkey_vk_codes=hotkey_vk_codes,
                              hotkey_scan_codes=hotkey_scan_codes,
                              hotkey_key_strings=hotkey_key_strings,
                              hotkey_callbacks=hotkey_callbacks,
                              hotkey_release_callbacks=hotkey_release_callbacks,
                              use_raw_input=use_raw_input,
                              record_footage=record_footage,
                              footage_capture_rect=footage_capture_rect,
                              cursor_origin=cursor_origin,
                              cursor_bounds=cursor_bounds,
                              cursor_source_size=cursor_source_size,
                              relative_mouse_capture=bool(isolated_visible),
                              relative_mouse_raw=False,
                              )
        except Exception as e:
            logger.error("Could not start recording: %s", e, exc_info=True)
            self._apply_window_icon_state('idle', force=True)
            self.lbl_status.configure(text="READY", text_color="#3B8ED0")
            self.lbl_substatus.configure(text="Recording could not start")
            messagebox.showerror("Recording unavailable", str(e))
            return
        self._refresh_recording_restore_controls()
        
        self.lbl_status.configure(text="RECORDING", text_color="#D03B3B")
        if self.recorder.capture_backend in ('evdev+kwin', 'evdev+gnome'):
            backend_hint = " | Wayland capture active"
        else:
            backend_hint = ""
        self.lbl_substatus.configure(text=f"Press {self.settings['rec_hotkey']} to stop | {self.settings['pause_hotkey']} to pause{backend_hint}")
        self.btn_rec.configure(text="STOP")
        self.btn_play.configure(state="disabled")
        self.btn_pause.configure(state="normal", text="PAUSE", fg_color="#B08D27", hover_color="#8A6D1E")
        self._refresh_window_icon()
        refresh_target_button = getattr(self, '_refresh_isolated_session_button', None)
        if callable(refresh_target_button):
            refresh_target_button()
        
        # Start live recording counter
        self._update_rec_counter()

    def stop_rec(self):
        # Cancel live counter
        if self._rec_timer_id:
            self.after_cancel(self._rec_timer_id)
            self._rec_timer_id = None

        self._apply_window_icon_state('idle', force=True)
        
        self.recorder.stop()
        self._refresh_recording_restore_controls()
        
        actions = self.recorder.actions
        try:
            autosave_result = self._autosave_current_unsaved_recording(reason="recording_stopped")
        except Exception:
            logger.warning("Autosave failed during stop_rec", exc_info=True)
            autosave_result = None
        
        self.lbl_status.configure(text="READY", text_color="#3B8ED0")
        recovery_text = " | recovery saved" if autosave_result else ""
        self.lbl_substatus.configure(text=f"{len(actions)} actions{recovery_text}")
        self.btn_rec.configure(text="REC")
        self.btn_play.configure(state="normal")
        self.btn_pause.configure(state="disabled", text="PAUSE", fg_color="#B08D27", hover_color="#8A6D1E")
        self.btn_edit.configure(state="normal")
        self._refresh_window_icon()
        self._refresh_isolated_session_button()

    def _new_unsaved_recording_autosave_path(self):
        autosaves_dir = ensure_unsaved_recordings_dir()
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        millis = int((time.time() % 1) * 1000)
        base_name = f"{UNSAVED_RECORDING_PREFIX}{timestamp}_{millis:03d}"
        path = os.path.join(autosaves_dir, f"{base_name}.json")
        suffix = 1
        while os.path.exists(path):
            path = os.path.join(autosaves_dir, f"{base_name}_{suffix}.json")
            suffix += 1
        return path

    def _autosave_current_unsaved_recording(self, *, reason="recording_stopped", reuse_current=False):
        if not ModernTinyTask._unsaved_recording_recovery_enabled(self):
            return None

        actions = getattr(getattr(self, 'recorder', None), 'actions', None) or []
        if not actions:
            return None

        try:
            self._capture_open_editor_view_state()
        except Exception:
            logger.debug("Failed to capture editor state for recording recovery autosave", exc_info=True)

        autosave_path = None
        if reuse_current:
            autosave_path = getattr(self, '_current_recording_autosave_path', None)
            if autosave_path:
                try:
                    ensure_unsaved_recordings_dir()
                except Exception:
                    autosave_path = None
        if not autosave_path:
            autosave_path = self._new_unsaved_recording_autosave_path()

        try:
            result = _write_macro_payload_file(
                autosave_path,
                actions,
                footage_store_path=getattr(self.recorder, 'footage_store_path', None),
                footage_frames=getattr(self.recorder, 'footage_frames', None),
                editor_state=getattr(self, 'editor_view_state', None),
                extra_payload={
                    "autosave": {
                        "kind": "unsaved_recording",
                        "reason": reason,
                        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "actions": len(actions),
                    }
                },
            )
            self._current_recording_autosave_path = autosave_path
            prune_unsaved_recording_autosaves(limit=ModernTinyTask._unsaved_recording_limit(self))
            logger.info("Unsaved recording recovery copy written to %s", autosave_path)
            return result
        except Exception as exc:
            logger.warning("Failed to write unsaved recording recovery copy: %s", exc, exc_info=True)
            return None

    def _clear_current_recording_autosave(self):
        autosave_path = getattr(self, '_current_recording_autosave_path', None)
        self._current_recording_autosave_path = None
        if autosave_path:
            _remove_macro_file_with_sidecar(autosave_path)
            prune_unsaved_recording_autosaves(limit=ModernTinyTask._unsaved_recording_limit(self))

    def _load_unsaved_recording_autosave(self, autosave_path):
        try:
            with open(autosave_path, "r", encoding="utf-8") as file_obj:
                data = json.load(file_obj)
        except (OSError, json.JSONDecodeError) as exc:
            logger.debug("Failed to read unsaved recording autosave %s: %s", autosave_path, exc, exc_info=True)
            return None

        if not isinstance(data, dict):
            return None

        autosave_meta = data.get("autosave")
        if isinstance(autosave_meta, dict) and autosave_meta.get("kind") != "unsaved_recording":
            return None

        try:
            actions, errors, action_count = deserialize_actions_payload(data, source=autosave_path)
        except Exception as exc:
            logger.debug("Failed to deserialize unsaved recording autosave %s: %s", autosave_path, exc, exc_info=True)
            return None

        if not actions:
            return None
        if errors:
            logger.info(
                "Recovered %d/%d actions from unsaved recording autosave %s",
                len(actions),
                action_count,
                autosave_path,
            )

        extract_editor_state = getattr(self, "_extract_editor_view_state", None)
        if callable(extract_editor_state):
            editor_state = extract_editor_state(data)
        else:
            editor_state = ModernTinyTask._extract_editor_view_state(data)

        footage_path = None
        footage_count = 0
        footage_payload = data.get("footage")
        if (
            isinstance(footage_payload, dict)
            and footage_payload.get("version") == FOOTAGE_EXTERNAL_SCHEMA_VERSION
            and footage_payload.get("storage") == FOOTAGE_COMPRESSED_STORAGE
        ):
            candidate_path = get_external_footage_path(data, macro_path=autosave_path)
            footage_header = read_compressed_footage_header(candidate_path) if candidate_path else None
            if candidate_path and footage_header:
                footage_path = candidate_path
                try:
                    footage_count = int(footage_header.get("frames", 0) or 0)
                except (TypeError, ValueError):
                    footage_count = 0

        try:
            mtime = os.path.getmtime(autosave_path)
        except OSError:
            mtime = 0

        return {
            "path": autosave_path,
            "mtime": mtime,
            "actions": actions,
            "editor_state": editor_state,
            "footage": footage_path,
            "footage_count": footage_count,
        }

    def _restore_unsaved_recording_autosaves(self, base_dir=None, recovered_entries=None):
        if not ModernTinyTask._unsaved_recording_recovery_enabled(self):
            return None

        autosave_limit = ModernTinyTask._unsaved_recording_limit(self)
        if recovered_entries is None:
            try:
                autosave_paths = prune_unsaved_recording_autosaves(limit=autosave_limit, base_dir=base_dir)
            except Exception as exc:
                logger.debug("Failed to enumerate unsaved recording autosaves: %s", exc, exc_info=True)
                return None

            recovered_entries = []
            for autosave_path in autosave_paths:
                entry = ModernTinyTask._load_unsaved_recording_autosave(self, autosave_path)
                if entry:
                    recovered_entries.append(entry)

        if not recovered_entries:
            return None

        recovered_entries.sort(key=lambda entry: (entry["mtime"], entry["path"]))
        current_entry = recovered_entries[-1]
        undo_limit = max(0, autosave_limit - 1)
        undo_entries = recovered_entries[:-1][-undo_limit:] if undo_limit else []

        clear_history = getattr(self, "_clear_recording_restore_history", None)
        if callable(clear_history):
            clear_history()
        else:
            ModernTinyTask._clear_recording_restore_history(self)

        undo_stack = []
        for entry in undo_entries:
            undo_stack.append({
                "actions": clone_actions(entry["actions"]),
                "footage": entry.get("footage"),
            })
        setattr(self, "_recording_restore_undo_stack", undo_stack)
        setattr(self, "_recording_restore_redo_stack", [])

        getattr(self, "_arm_macro_play_target", lambda: None)()
        self.recorder.actions = clone_actions(current_entry["actions"])
        set_footage = getattr(self, "_set_recorder_footage_source", None)
        if callable(set_footage):
            set_footage(current_entry.get("footage"))
        else:
            self.recorder.footage_frames = []
            self.recorder.footage_store_path = current_entry.get("footage")
            self.recorder._footage_frame_count = int(current_entry.get("footage_count", 0) or 0)
        self.editor_view_state = current_entry.get("editor_state")
        self._current_recording_autosave_path = current_entry["path"]

        ModernTinyTask._sync_recording_restore_legacy_fields(self)
        refresh_controls = getattr(self, "_refresh_recording_restore_controls", None)
        if callable(refresh_controls):
            refresh_controls()
        else:
            ModernTinyTask._refresh_recording_restore_controls(self)

        if hasattr(self, "lbl_substatus"):
            self.lbl_substatus.configure(text=f"Recovered unsaved recording: {len(self.recorder.actions)} actions")
        if hasattr(self, "btn_edit"):
            self.btn_edit.configure(state="normal")

        logger.info(
            "Recovered unsaved recording autosaves: current=%s undo_entries=%d",
            current_entry["path"],
            len(undo_stack),
        )
        return current_entry
    
    def _update_rec_counter(self):
        """Update live recording counter every 500ms"""
        if not self.recorder.recording:
            return
        
        count = len(self.recorder.actions)
        elapsed = self.recorder._current_recording_timestamp()
        status = "PAUSED" if self.recorder.paused else "REC"
        self.lbl_substatus.configure(text=f"{status} | {count} actions | {elapsed:.1f}s")
        
        self._rec_timer_id = self.after(500, self._update_rec_counter)
    
    def undo_last_recording(self):
        """Restore previous actions before last recording"""
        undo_stack = ModernTinyTask._recording_restore_stack(
            self,
            "_recording_restore_undo_stack",
            "previous_actions",
            "previous_footage",
        )
        if self.recorder.recording or not undo_stack:
            return False

        redo_stack = ModernTinyTask._recording_restore_stack(
            self,
            "_recording_restore_redo_stack",
            "future_actions",
            "future_footage",
        )
        current_entry = ModernTinyTask._capture_current_recording_restore_entry(self, include_empty_actions=True)
        if ModernTinyTask._recording_restore_entry_has_data(current_entry):
            redo_stack.append(current_entry)

        restore_entry = undo_stack.pop()
        ModernTinyTask._apply_recording_restore_entry(self, restore_entry)
        ModernTinyTask._sync_recording_restore_legacy_fields(self)
        refresh_controls = getattr(self, "_refresh_recording_restore_controls", None)
        if callable(refresh_controls):
            refresh_controls()
        else:
            ModernTinyTask._refresh_recording_restore_controls(self)
        if hasattr(self, "lbl_substatus"):
            self.lbl_substatus.configure(text=f"{len(self.recorder.actions)} actions")
        logger.info(f"Undo last recording: restored {len(self.recorder.actions)} actions")
        return True

    def redo_last_recording(self):
        """Re-apply the recording that was just undone."""
        redo_stack = ModernTinyTask._recording_restore_stack(
            self,
            "_recording_restore_redo_stack",
            "future_actions",
            "future_footage",
        )
        if self.recorder.recording or not redo_stack:
            return False

        current_entry = ModernTinyTask._capture_current_recording_restore_entry(self, include_empty_actions=True)
        ModernTinyTask._push_recording_restore_undo(self, current_entry)

        restore_entry = redo_stack.pop()
        ModernTinyTask._apply_recording_restore_entry(self, restore_entry)
        ModernTinyTask._sync_recording_restore_legacy_fields(self)
        refresh_controls = getattr(self, "_refresh_recording_restore_controls", None)
        if callable(refresh_controls):
            refresh_controls()
        else:
            ModernTinyTask._refresh_recording_restore_controls(self)
        if hasattr(self, "lbl_substatus"):
            self.lbl_substatus.configure(text=f"{len(self.recorder.actions)} actions")
        logger.info(f"Redo last recording: restored {len(self.recorder.actions)} actions")
        return True

    def _confirm_action_validation(self, actions, title, intro, limit=8):
        """Ask before continuing with macros that have semantic flow/image issues."""
        issues = collect_action_validation_issues(actions)
        if not issues:
            return True, []

        logger.warning("%s detected %d semantic validation issue(s)", title, len(issues))
        should_continue = messagebox.askyesno(
            title,
            f"{intro}\n\n{summarize_validation_issues(issues, limit=limit)}\n\nContinue anyway?",
        )
        return should_continue, issues
    
    def toggle_play(self):
        # Cancel countdown if active
        if self._countdown_id:
            self.after_cancel(self._countdown_id)
            self._countdown_id = None
            self._play_starting = False
            self._playlist_start_pending = False
            self._play_pending = False
            self._play_restart_after_pending = False
            self._ui_reset_play()
            return
        
        # If playlist is active, stop the playlist player
        if (
            self._playlist_start_pending
            or self._playlist_active
            or self.playlist_player.running
            or self.playlist_player.has_active_worker()
        ):
            self._playlist_start_pending = False
            self._play_pending = False
            self.playlist_player.stop()

            if (
                not self.player.playing
                and not self.player.has_active_worker()
                and not self.playlist_player.running
                and not self.playlist_player.has_active_worker()
            ):
                self._ui_reset_play()
            return

        isolated_start_thread = getattr(self, '_isolated_start_thread', None)
        if isolated_start_thread is not None and isolated_start_thread.is_alive():
            self._isolated_start_cancelled = True
            self.lbl_substatus.configure(text="Cancelling isolated session startup…")
            return
        
        if self._play_pending:
            if self.player.playing or self.player.has_active_worker():
                self._play_restart_after_pending = True
                return
            self._play_pending = False
            self._ui_reset_play()

        if self._play_starting:
            logger.debug("toggle_play() ignored: playback start already in progress")
            return
        
        if self.player.playing or self.player.has_active_worker():
            self.player.stop()
        else:
            playlist_target = getattr(self, '_get_playlist_play_target', lambda: None)()
            if playlist_target is not None:
                self._on_playlist_play(playlist_target)
                return
            self.start_play()
    
    def toggle_pause(self):
        """Toggle pause/resume during recording or playback"""
        # Recording pause takes priority
        if self.recorder.recording:
            self.recorder.toggle_pause()
            
            if self.recorder.paused:
                self.lbl_status.configure(text="REC PAUSED", text_color="#B08D27")
                self.lbl_substatus.configure(
                    text=f"Paused ({len(self.recorder.actions)} actions) — Edit or press {self.settings['pause_hotkey']} to resume"
                )
                self.btn_pause.configure(text="RESUME", fg_color="#2B8039", hover_color="#1E5928")
                self.btn_edit.configure(state="normal")  # Allow editing while paused
            else:
                self.lbl_status.configure(text="RECORDING", text_color="#D03B3B")
                self.lbl_substatus.configure(
                    text=f"Recording resumed | {self.settings['rec_hotkey']} to stop | {self.settings['pause_hotkey']} to pause"
                )
                self.btn_pause.configure(text="PAUSE", fg_color="#B08D27", hover_color="#8A6D1E")
                self.btn_edit.configure(state="disabled")
            self._refresh_window_icon()
            return
        
        # Playlist pause takes priority over regular playback
        if self._playlist_active and self.playlist_player.running:
            toggled = self.playlist_player.toggle_pause()
            if not toggled:
                return
            
            if self.playlist_player.paused:
                self.lbl_status.configure(text="PLAYLIST PAUSED", text_color="#B08D27")
                self.lbl_substatus.configure(text="Paused — press Pause to resume")
                self.btn_pause.configure(text="RESUME", fg_color="#2B8039", hover_color="#1E5928")
            else:
                self.lbl_status.configure(text="PLAYLIST", text_color="#0e7490")
                self.lbl_substatus.configure(text="Resumed playlist playback")
                self.btn_pause.configure(text="PAUSE", fg_color="#B08D27", hover_color="#8A6D1E")
            self._refresh_window_icon()
            return
        
        # Playback pause
        if self.player.playing:
            toggled = self.player.toggle_pause()
            if not toggled:
                return
            
            if self.player.paused:
                self.lbl_status.configure(text="PLAY PAUSED", text_color="#B08D27")
                self.lbl_substatus.configure(text="Paused — edits apply on next play; press Pause to resume")
                self.btn_pause.configure(text="RESUME", fg_color="#2B8039", hover_color="#1E5928")
                self.btn_edit.configure(state="normal")
            else:
                self.lbl_status.configure(text="PLAYING", text_color="#2B8039")
                self.lbl_substatus.configure(text="Resumed playback")
                self.btn_pause.configure(text="PAUSE", fg_color="#B08D27", hover_color="#8A6D1E")
                self.btn_edit.configure(state="disabled")
            self._refresh_window_icon()

    def start_play(self):
        """Start macro playback with validation"""
        if self._play_starting:
            logger.debug("start_play() ignored: playback start already in progress")
            return

        if self.player.has_active_worker():
            logger.debug("start_play() ignored: worker still alive")
            return

        getattr(self, '_arm_macro_play_target', lambda: None)()
        
        if not self.recorder.actions:
            logger.warning("Attempted to play empty macro")
            messagebox.showwarning("Empty Macro", "No macro recorded! Record something first.")
            return
        
        # Validate and parse loops
        try:
            loops_str = self.var_loops.get().strip()
            if not loops_str:
                loops = 1
            else:
                loops = int(loops_str)
                if loops < 0:
                    raise ValueError("Loops cannot be negative")
        except ValueError as e:
            logger.warning(f"Invalid loops value '{self.var_loops.get()}': {e}")
            messagebox.showwarning("Invalid Input", f"Invalid loops value. Using 1.\nError: {e}")
            loops = 1
            self.var_loops.set("1")
        
        # Validate and parse speed
        try:
            speed_str = self.var_speed.get().strip()
            if not speed_str:
                speed = 1.0
            else:
                speed = float(speed_str)
                if not (speed > 0 and speed < float("inf")):
                    raise ValueError("Speed must be positive")
        except ValueError as e:
            logger.warning(f"Invalid speed value '{self.var_speed.get()}': {e}")
            messagebox.showwarning("Invalid Input", f"Invalid speed value. Using 1.0.\nError: {e}")
            speed = 1.0
            self.var_speed.set("1.0")

        should_play, validation_issues = self._confirm_action_validation(
            self.recorder.actions,
            "Macro Validation",
            "The current macro has flow/image issues that may break playback.",
        )
        if not should_play:
            self.lbl_substatus.configure(
                text=f"Playback cancelled — {len(validation_issues)} validation issue(s) need attention"
            )
            return

        isolated_switch = getattr(self, 'switch_isolated_playback', None)
        bg_mode = bool(isolated_switch.get()) if isolated_switch is not None else False
        compat_mode = False
        game_mode = bool(self.switch_game_mode.get())
        
        target_hwnd = None

        self._play_starting = True

        try:
            logger.info(
                f"Starting playback: {len(self.recorder.actions)} actions, loops={loops}, speed={speed}x, bg_mode={bg_mode}, compat_mode={compat_mode}, game_mode={game_mode}"
            )

            actions = self.recorder.actions
            self.lbl_substatus.configure(text=f"{len(actions)} actions")

            # Check start delay
            try:
                start_delay = int(self.var_start_delay.get())
            except (ValueError, tk.TclError):
                start_delay = 0

            if start_delay > 0:
                # Show countdown and defer actual playback
                self._start_play_countdown(
                    start_delay, loops, speed, bg_mode, target_hwnd,
                    game_mode, compat_mode, loop_delay=start_delay,
                )
            else:
                self._execute_play(
                    loops, speed, bg_mode, target_hwnd, game_mode, compat_mode,
                    loop_delay=start_delay,
                )
        except Exception:
            self._play_starting = False
            raise
    
    def _start_play_countdown(self, remaining, loops, speed, bg_mode, target_hwnd,
                              game_mode, compat_mode, loop_delay=None):
        """Countdown before playback starts"""
        if not self._play_starting:
            return

        if remaining <= 0:
            self._execute_play(
                loops, speed, bg_mode, target_hwnd, game_mode, compat_mode,
                loop_delay=remaining if loop_delay is None else loop_delay,
            )
            return
        
        self.lbl_status.configure(text=f"STARTING IN {remaining}...", text_color="#B08D27")
        self.lbl_substatus.configure(text=f"Playback begins in {remaining} seconds...")
        self.btn_play.configure(text="CANCEL")
        self.btn_rec.configure(state="disabled")
        
        self._countdown_id = self.after(1000, lambda: self._start_play_countdown(
            remaining - 1, loops, speed, bg_mode, target_hwnd, game_mode,
            compat_mode, loop_delay=loop_delay))
    
    def _execute_play(self, loops, speed, bg_mode, target_hwnd, game_mode,
                      compat_mode, loop_delay=None):
        """Actually start playback after optional delay"""
        self._countdown_id = None

        if not self._play_starting:
            logger.debug("_execute_play() ignored: playback start was cancelled before launch")
            return

        if bg_mode:
            self._start_isolated_playback(
                loops, speed, game_mode,
                loop_delay=0.0 if loop_delay is None else loop_delay,
            )
            return
        
        # Update UI
        self.lbl_status.configure(text="PLAYING", text_color="#2B8039")
        self.btn_play.configure(text="■ STOP")
        self.btn_rec.configure(state="disabled")
        self.btn_pause.configure(state="normal", text="PAUSE", fg_color="#B08D27", hover_color="#8A6D1E")
        self.btn_edit.configure(state="disabled")
        
        # Show progress bar (row 7 — before footer at row 8)
        self.progress_frame.grid(row=7, column=0, padx=10, pady=2, sticky="ew")
        self.progress_bar.pack(fill="x", padx=10, pady=2)
        self.progress_label.pack(padx=10)
        self.progress_bar.set(0)
        
        # Start playback with error handling
        try:
            self.player.play(
                self.recorder.actions,
                loops,
                speed,
                bg_mode,
                target_hwnd,
                game_mode=game_mode,
                allow_focus_fallback=compat_mode,
                on_finish=self.on_play_finished,
                on_loop=self.on_loop_update,
                loop_delay=0.0 if loop_delay is None else loop_delay,
            )
            self._play_starting = False
            self._refresh_window_icon()
            # Start progress update loop
            self._update_progress()
        except Exception as e:
            self._play_starting = False
            logger.error(f"Failed to start playback: {e}", exc_info=True)
            messagebox.showerror("Playback Error", f"Failed to start playback:\n{e}")
            self._ui_reset_play()

    def _start_isolated_playback(self, loops, speed, game_mode, loop_delay=0.0):
        """Reuse an open target, or create one before starting isolated playback."""
        session = getattr(self, '_isolated_session', None)
        if session is not None and getattr(self, '_isolated_session_ready', False):
            if session.target_running:
                session.keep_open = True
                self._start_player_in_isolated_session(
                    session, clone_actions(self.recorder.actions), loops, speed,
                    game_mode, loop_delay=loop_delay,
                )
                return
            self._close_isolated_session(force=True)

        command_text = str(self.var_isolated_app_command.get() or "").strip()
        try:
            app_argv = shlex.split(command_text)
        except ValueError as exc:
            self._play_starting = False
            messagebox.showerror("Isolated playback", f"Invalid application command:\n{exc}")
            self._ui_reset_play()
            return
        if not app_argv:
            self._play_starting = False
            messagebox.showerror(
                "Isolated playback",
                "Enter the command for the application to start in the isolated Sway session.",
            )
            self._ui_reset_play()
            return
        try:
            app_start_delay = float(self.var_isolated_start_delay.get())
            if not math.isfinite(app_start_delay) or not 0 <= app_start_delay <= 600:
                raise ValueError("Enter a delay from 0 to 600 seconds.")
        except (TypeError, ValueError, tk.TclError) as exc:
            self._play_starting = False
            messagebox.showerror("Isolated playback", f"Invalid target startup delay:\n{exc}")
            self._ui_reset_play()
            return

        visible = self.combo_isolated_mode.get() == "Visible window"
        try:
            if visible:
                monitors = linux_screen.get_monitors(refresh=True)
                if not monitors:
                    raise RuntimeError("Could not read a monitor to size the visible Sway target.")
                left, top, right, bottom = monitors[0]['rect']
            else:
                left, top, right, bottom = linux_screen.get_virtual_screen_rect()
            width, height = max(1, right - left), max(1, bottom - top)
        except Exception as exc:
            self._play_starting = False
            messagebox.showerror("Isolated playback", f"Could not read desktop dimensions:\n{exc}")
            self._ui_reset_play()
            return

        actions = clone_actions(self.recorder.actions)
        self._isolated_start_cancelled = False
        self.lbl_status.configure(text="STARTING ISOLATED APP", text_color="#B08D27")
        self.lbl_substatus.configure(
            text=f"Starting {'visible' if visible else 'headless'} {width}×{height} Sway target; wait {app_start_delay:g}s…"
        )
        self.btn_play.configure(text="CANCEL START")
        self.btn_rec.configure(state="disabled")
        self.btn_pause.configure(state="disabled")
        self.btn_edit.configure(state="disabled")
        self._isolated_session = HeadlessSwaySession(
            width=width,
            height=height,
            coordinate_origin=(left, top),
            visible=visible,
        )
        session = self._isolated_session
        session.keep_open = visible
        self._isolated_session_ready = False
        self._isolated_session_kind = 'visible' if visible else 'headless'
        self.toggle_isolated_playback_ui()

        def prepare_session():
            try:
                session.start()
                if self._isolated_start_cancelled:
                    session.close()
                    self.after(0, self._isolated_start_cancelled_ui)
                    return
                app_process = session.launch_app(app_argv)
                wait_until = time.monotonic() + app_start_delay
                while time.monotonic() < wait_until:
                    if self._isolated_start_cancelled:
                        session.close()
                        self.after(0, self._isolated_start_cancelled_ui)
                        return
                    if app_process.poll() is not None:
                        raise RuntimeError("The target application exited during its startup wait.")
                    time.sleep(min(0.05, wait_until - time.monotonic()))
                if app_process.poll() is not None:
                    raise RuntimeError("The target application exited before playback began.")
                self.after(0, lambda: self._start_player_in_isolated_session(
                    session, actions, loops, speed, game_mode,
                    loop_delay=loop_delay,
                ))
            except Exception as exc:
                session.close()
                try:
                    self.after(0, lambda error=str(exc): self._isolated_start_failed_ui(error))
                except (RuntimeError, tk.TclError):
                    logger.debug("UI was closed while isolated startup failed: %s", exc)

        thread = threading.Thread(
            target=prepare_session,
            name="IsolatedSwayStartup",
            # Keep the process alive until an in-flight child compositor has
            # observed cancellation and cleaned itself up during app shutdown.
            daemon=False,
        )
        self._isolated_start_thread = thread
        thread.start()

    def _start_player_in_isolated_session(self, session, actions, loops, speed,
                                          game_mode, loop_delay=0.0):
        if self._isolated_start_cancelled or session is not self._isolated_session:
            session.close()
            self._isolated_start_cancelled_ui()
            return
        try:
            if getattr(session, 'visible', False):
                # Free-cursor anchors restore their recorded origin. Anchors
                # captured during an actual pointer lock remain marked so the
                # player can skip only those lock-state warps in Game Mode.
                actions = relative_mouse_path(
                    actions, preserve_anchors=False
                )
            self._isolated_session_ready = True
            self._isolated_start_thread = None
            self.player.set_input_backend(session.input_backend)
            self.lbl_status.configure(text="PLAYING ISOLATED", text_color="#2B8039")
            self.lbl_substatus.configure(
                text=f"{'Visible' if session.visible else 'Hidden'} Sway target: {session.width}×{session.height}"
            )
            self.toggle_isolated_playback_ui()
            self.btn_play.configure(text="■ STOP")
            self.btn_rec.configure(state="disabled")
            self.btn_pause.configure(state="normal", text="PAUSE", fg_color="#B08D27", hover_color="#8A6D1E")
            self.btn_edit.configure(state="disabled")
            self.progress_frame.grid(row=7, column=0, padx=10, pady=2, sticky="ew")
            self.progress_bar.pack(fill="x", padx=10, pady=2)
            self.progress_label.pack(padx=10)
            self.progress_bar.set(0)
            self.player.play(
                actions,
                loops,
                speed,
                background_mode=True,
                game_mode=game_mode,
                allow_focus_fallback=False,
                on_finish=self.on_play_finished,
                on_loop=self.on_loop_update,
                loop_delay=loop_delay,
            )
            self._play_starting = False
            self._refresh_window_icon()
            self._update_progress()
        except Exception as exc:
            self._play_starting = False
            self._close_isolated_session(force=not bool(getattr(session, 'keep_open', False)))
            logger.error("Failed to start isolated playback: %s", exc, exc_info=True)
            messagebox.showerror("Isolated playback", str(exc))
            self._ui_reset_play()

    def _isolated_start_failed_ui(self, error):
        self._play_starting = False
        self._isolated_session = None
        self._isolated_session_ready = False
        self._isolated_session_kind = None
        self._isolated_start_thread = None
        self.lbl_status.configure(text="READY", text_color="#3B8ED0")
        self.lbl_substatus.configure(text="Could not start isolated target")
        self.btn_play.configure(text="PLAY")
        self.btn_rec.configure(state="normal")
        self.btn_pause.configure(state="disabled", text="PAUSE")
        self.btn_edit.configure(state="normal")
        self._refresh_isolated_session_button()
        messagebox.showerror("Isolated playback", error)

    def _isolated_start_cancelled_ui(self):
        self._play_starting = False
        if self._isolated_session is not None:
            self._isolated_session = None
        self._isolated_session_ready = False
        self._isolated_session_kind = None
        self._isolated_start_thread = None
        self.toggle_isolated_playback_ui()
        self._ui_reset_play()

    def _close_isolated_session(self, *, force=False):
        session = getattr(self, '_isolated_session', None)
        if session is not None and getattr(session, 'keep_open', False) and not force:
            try:
                self.player.set_input_backend(None)
            except RuntimeError:
                logger.debug("Player still active while detaching isolated backend")
            try:
                session.close_input_backend()
            except Exception:
                logger.warning("Failed to disconnect isolated input backend", exc_info=True)
            return
        self._isolated_session = None
        self._isolated_session_ready = False
        self._isolated_session_kind = None
        if hasattr(self, 'combo_isolated_mode'):
            try:
                enabled = bool(self.switch_isolated_playback.get())
                self.combo_isolated_mode.configure(state="normal" if enabled else "disabled")
            except tk.TclError:
                pass
        if session is not None:
            try:
                session.close()
            except Exception:
                logger.warning("Failed to close isolated Sway session", exc_info=True)
            try:
                self.player.set_input_backend(None)
            except RuntimeError:
                logger.debug("Player still active while closing isolated backend")
        self._refresh_isolated_session_button()
    
    def _update_progress(self):
        """Update progress bar during playback using real action index from Player"""
        if not self.player.playing:
            return

        if self.player.paused or self.player.stop_event.is_set():
            self.after(100, self._update_progress)
            return
        
        # Real progress based on current action index and loop info from Player
        total_actions = self.player._total_actions
        if total_actions > 0:
            action_progress = min(1.0, self.player._current_action_index / total_actions)
            
            total_loops = self.player._total_loops
            current_loop = self.player._current_loop
            
            if total_loops > 0 and total_loops > 1:
                # Combine loop progress with action progress within current loop
                loop_fraction = 1.0 / total_loops
                progress = (current_loop * loop_fraction) + (action_progress * loop_fraction)
                progress = min(1.0, progress)
            else:
                progress = action_progress
            
            self.progress_bar.set(progress)
            
            # Update progress label
            if total_loops > 0 and total_loops > 1:
                self.progress_label.configure(
                    text=f"Action {self.player._current_action_index}/{total_actions} — Loop {current_loop + 1}/{total_loops}"
                )
            else:
                loop_text = f" — Loop {current_loop + 1}" if total_loops == 0 else ""
                self.progress_label.configure(
                    text=f"Action {self.player._current_action_index}/{total_actions}{loop_text}"
                )
        
        self.after(100, self._update_progress)

    def on_play_finished(self):
        self._close_isolated_session()
        self._play_starting = False
        self._play_pending = True

        def _reset_if_idle():
            if (
                self.player.playing
                or self.player.has_active_worker()
                or self._playlist_start_pending
                or self._playlist_active
                or self.playlist_player.running
                or self.playlist_player.has_active_worker()
            ):
                self.after(50, _reset_if_idle)
                return
            restart_after_pending = bool(getattr(self, '_play_restart_after_pending', False))
            self._play_restart_after_pending = False
            self._play_pending = False
            self._ui_reset_play()
            if restart_after_pending:
                self.start_play()

        self.after(0, _reset_if_idle)

    def _ui_reset_play(self):
        self._play_starting = False
        self.lbl_status.configure(text="FINISHED", text_color="#3B8ED0")
        playlist_target = getattr(self, '_get_playlist_play_target', lambda: None)()
        if playlist_target is not None:
            self.lbl_substatus.configure(text=self._playlist_target_status_text())
        else:
            self.lbl_substatus.configure(text=f"{len(self.recorder.actions)} actions")
        self.btn_play.configure(text="PLAY")
        self.btn_rec.configure(state="normal")
        self.btn_pause.configure(state="disabled", text="PAUSE", fg_color="#B08D27", hover_color="#8A6D1E")
        self.btn_edit.configure(state="normal")
        self._refresh_window_icon()
        
        # Hide progress bar
        self.progress_bar.pack_forget()
        self.progress_label.pack_forget()
        self.progress_frame.grid_forget()
        self._refresh_isolated_session_button()

    def on_loop_update(self, current, total):
        msg = f"Loop {current}"
        if total > 0: msg += f" / {total}"
        self.after(0, lambda: self.lbl_substatus.configure(text=msg))

    # --- Hotkeys ---

    def _get_hotkey_callbacks(self) -> dict:
        """Build VK code -> callback map for direct hotkey detection in raw input thread."""
        callbacks = {}
        hotkey_map = {
            'rec_hotkey': self.toggle_rec,
            'play_hotkey': self.toggle_play,
            'pause_hotkey': self.toggle_pause,
        }
        for key_name, callback in hotkey_map.items():
            hotkey_str = self.settings.get(key_name, '')
            if not hotkey_str:
                continue
            for vk in ModernTinyTask._resolve_hotkey_vks(self, hotkey_str):
                callbacks[vk] = lambda key_name=key_name, cb=callback: self._dispatch_hotkey(
                    key_name,
                    cb,
                    edge_trigger=True,
                )
        return callbacks

    def _get_hotkey_release_callbacks(self) -> dict:
        """Build VK code -> release callback map for raw-input hotkey edge tracking."""
        callbacks = {}
        for key_name in ('rec_hotkey', 'play_hotkey', 'pause_hotkey'):
            hotkey_str = self.settings.get(key_name, '')
            if not hotkey_str:
                continue

            for vk in ModernTinyTask._resolve_hotkey_vks(self, hotkey_str):
                callbacks[vk] = lambda key_name=key_name: self._release_hotkey(key_name)

        return callbacks

    def _get_hotkey_vk_codes(self) -> set:
        """Get VK codes for all configured hotkeys so raw input can skip them."""
        vk_codes = set()
        for key_name in ('rec_hotkey', 'play_hotkey', 'pause_hotkey'):
            hotkey_str = self.settings.get(key_name, '')
            if not hotkey_str:
                continue
            vk_codes.update(ModernTinyTask._resolve_hotkey_vks(self, hotkey_str))
        return vk_codes

    def _get_hotkey_scan_codes(self) -> set:
        """Get scan codes for all configured hotkeys so raw input can skip them."""
        scan_codes = set()
        for key_name in ('rec_hotkey', 'play_hotkey', 'pause_hotkey'):
            hotkey_str = self.settings.get(key_name, '')
            if not hotkey_str:
                continue
            for vk in ModernTinyTask._resolve_hotkey_vks(self, hotkey_str):
                try:
                    scan_code = int(get_scan_code(vk) or 0)
                except Exception:
                    scan_code = 0
                if scan_code:
                    scan_codes.add(scan_code)
            if hotkey_str == '\\':
                scan_codes.add(0x56)
        return scan_codes

    def _get_hotkey_key_strings(self) -> set:
        """Get stored key names that should be filtered from recordings."""
        key_strings = set()
        try:
            from utils.key_names import vk_to_key_string
        except Exception:
            vk_to_key_string = None

        for key_name in ('rec_hotkey', 'play_hotkey', 'pause_hotkey'):
            hotkey_str = self.settings.get(key_name, '')
            if not hotkey_str:
                continue
            key_strings.add(str(hotkey_str))
            for vk in ModernTinyTask._resolve_hotkey_vks(self, hotkey_str):
                if callable(vk_to_key_string):
                    key_strings.add(vk_to_key_string(vk))
                key_strings.add(f'<vk:{int(vk) & 0xFF}>')
        return {value for value in key_strings if value}

    @staticmethod
    def _pynput_key_to_hotkey_string(key) -> str:
        char = getattr(key, 'char', None)
        if char:
            return str(char)

        name = getattr(key, 'name', None)
        if name:
            return f"<{name}>".lower()

        key_text = str(key or '')
        if key_text.startswith('Key.'):
            return f"<{key_text.split('.', 1)[1]}>".lower()
        return key_text

    def update_hotkeys(self):
        # Stop existing GlobalHotKeys listener
        if self.hotkey_listener:
            try:
                self.hotkey_listener.stop()
            except Exception:
                pass
        
        # Stop existing fallback listener
        if self._fallback_listener:
            try:
                self._fallback_listener.stop()
            except Exception:
                pass
            self._fallback_listener = None

        self._clear_hotkey_state()
        
        try:
            hotkey_map = {
                'rec_hotkey': self.toggle_rec,
                'play_hotkey': self.toggle_play,
                'pause_hotkey': self.toggle_pause,
            }
            hk = {}
            for key_name, callback in hotkey_map.items():
                hotkey_str = self.settings.get(key_name, '')
                if not hotkey_str or len(hotkey_str) == 1:
                    continue
                hk[hotkey_str] = lambda key_name=key_name, cb=callback: self._dispatch_hotkey(key_name, cb)

            if hk:
                self.hotkey_listener = keyboard.GlobalHotKeys(hk)
                self.hotkey_listener.start()
            else:
                self.hotkey_listener = None
        except Exception as e:
            logger.warning(f"Failed to register hotkeys: {e}")
            self.hotkey_listener = None
        
        # Fallback keyboard.Listener for unmodified hotkeys.
        # The fallback listener also catches configured F-keys while macro
        # playback is holding other keys that can confuse GlobalHotKeys.
        fallback_map = {}  # normalized key -> (hotkey_name, callback)
        hotkey_map = {
            'rec_hotkey': self.toggle_rec,
            'play_hotkey': self.toggle_play,
            'pause_hotkey': self.toggle_pause,
        }
        for key_name in ('rec_hotkey', 'play_hotkey', 'pause_hotkey'):
            hotkey_str = self.settings.get(key_name, '')
            if not hotkey_str:
                continue
            fallback_key = str(hotkey_str)
            if fallback_key.startswith('<') and fallback_key.endswith('>'):
                fallback_key = fallback_key.lower()
            callback = hotkey_map[key_name]
            fallback_map[fallback_key] = (key_name, callback)
        
        if fallback_map:
            def _on_fallback_press(key):
                try:
                    hotkey_key = self._pynput_key_to_hotkey_string(key)
                    if hotkey_key in fallback_map:
                        hotkey_name, callback = fallback_map[hotkey_key]
                        self._dispatch_hotkey(hotkey_name, callback, edge_trigger=True)
                except Exception as e:
                    logger.debug(f"Fallback hotkey listener error: {e}")

            def _on_fallback_release(key):
                try:
                    hotkey_key = self._pynput_key_to_hotkey_string(key)
                    if hotkey_key in fallback_map:
                        hotkey_name, _callback = fallback_map[hotkey_key]
                        self._release_hotkey(hotkey_name)
                except Exception as e:
                    logger.debug(f"Fallback hotkey release listener error: {e}")
            
            try:
                self._fallback_listener = keyboard.Listener(
                    on_press=_on_fallback_press,
                    on_release=_on_fallback_release,
                )
                self._fallback_listener.start()
                logger.info("Fallback keyboard.Listener started for hotkeys: %s", list(fallback_map.keys()))
            except Exception as e:
                logger.warning(f"Failed to start fallback hotkey listener: {e}")
        
        self.btn_bind_rec.configure(text=f"Rec: {self.settings['rec_hotkey']}")
        self.btn_bind_play.configure(text=f"Play: {self.settings['play_hotkey']}")
        self.btn_bind_pause.configure(text=f"Pause: {self.settings['pause_hotkey']}")
        logger.info(
            "Hotkeys configured: rec=%r play=%r pause=%r (global_listener=%s, raw_listener=%s)",
            self.settings.get("rec_hotkey"),
            self.settings.get("play_hotkey"),
            self.settings.get("pause_hotkey"),
            bool(getattr(self.hotkey_listener, "running", False)),
            bool(getattr(self._fallback_listener, "running", False)),
        )

    def bind_key(self, target):
        self.lbl_status.configure(text="PRESS KEY...", text_color="orange")
        self._binding_hotkey = True
        self._clear_hotkey_state()

        if self.hotkey_listener:
            self.hotkey_listener.stop()
            self.hotkey_listener = None

        if self._fallback_listener:
            try:
                self._fallback_listener.stop()
            except Exception:
                pass
            self._fallback_listener = None
        
        # Stop previous bind listener if still running (prevent thread leak)
        if self._bind_listener:
            try:
                self._bind_listener.stop()
                self._bind_listener.join(timeout=0.5)
            except Exception:
                pass
            self._bind_listener = None
        
        def on_release(key):
            try:
                k = f"<{key.name}>" if isinstance(key, keyboard.Key) else key.char
            except AttributeError:
                k = str(key)
            self.after(0, lambda: self.finish_bind(target, k))
            return False
        
        # pynput Listeners are already threads — no need to wrap in threading.Thread
        self._bind_listener = keyboard.Listener(on_release=on_release)
        self._bind_listener.start()

    def finish_bind(self, target, key):
        self._bind_listener = None
        if target == 'rec':
            self.settings['rec_hotkey'] = key
        elif target == 'play':
            self.settings['play_hotkey'] = key
        elif target == 'pause':
            self.settings['pause_hotkey'] = key
        self._binding_hotkey = False
        self._clear_hotkey_state()
        self.lbl_status.configure(text="READY", text_color="#3B8ED0")
        self.update_hotkeys()
        self.save_config()

    # --- File IO ---
    def save_macro(self):
        """Save macro to file with validation"""
        if not self.recorder.actions:
            messagebox.showwarning("Empty Macro", "No macro to save! Record something first.")
            return
        
        try:
            self._capture_open_editor_view_state()
            macros_dir = ensure_macros_dir()
            fn = filedialog.asksaveasfilename(
                defaultextension=".json",
                filetypes=[("JSON", "*.json"), ("All Files", "*.*")],
                title="Save Macro",
                initialdir=macros_dir,
            )
            
            if not fn:  # User cancelled
                return
            
            result = _write_macro_payload_file(
                fn,
                self.recorder.actions,
                footage_store_path=getattr(self.recorder, 'footage_store_path', None),
                footage_frames=getattr(self.recorder, 'footage_frames', None),
                editor_state=getattr(self, 'editor_view_state', None),
            )
            footage_count = int(result.get("footage_count", 0) or 0)
            saved_footage_path = result.get("footage_path")

            if saved_footage_path:
                previous_source = getattr(self.recorder, 'footage_store_path', None)
                self.recorder.footage_frames = []
                self.recorder.footage_store_path = saved_footage_path
                self.recorder._footage_frame_count = footage_count
                self._release_temp_footage_source(previous_source, preserve=[saved_footage_path])
            self._clear_current_recording_autosave()
            
            footage_text = f"\n{footage_count} footage frames saved." if footage_count else ""
            logger.info(f"Macro saved to {fn} ({len(self.recorder.actions)} actions, {footage_count} footage frames)")
            messagebox.showinfo("Success", f"Macro saved successfully!\n{len(self.recorder.actions)} actions saved to:\n{fn}{footage_text}")
            
        except Exception as e:
            logger.error(f"Failed to save macro: {e}", exc_info=True)
            messagebox.showerror("Save Error", f"Failed to save macro:\n{e}")

    def load_macro(self):
        """Load macro from file with validation"""
        try:
            macros_dir = ensure_macros_dir()
            fn = filedialog.askopenfilename(
                filetypes=[("JSON", "*.json"), ("All Files", "*.*")],
                title="Load Macro",
                initialdir=macros_dir,
            )
            
            if not fn:  # User cancelled
                return
            
            # Load file
            with open(fn, 'r', encoding='utf-8') as f:
                data = json.load(f)

            actions, errors, action_count = deserialize_actions_payload(data, source=fn)

            if action_count == 0:
                messagebox.showwarning("Empty File", "The macro file is empty!")
                return

            if not actions:
                raise ValueError("No valid actions found in file")

            should_load, validation_issues = self._confirm_action_validation(
                actions,
                "Macro Validation",
                "The selected macro contains flow/image issues that may break playback.",
            )
            if not should_load:
                logger.info("Macro load cancelled for %s after validation warning", fn)
                return

            # Show warning if some actions failed
            if errors:
                error_summary = "\n".join(errors[:5])  # Show first 5 errors
                if len(errors) > 5:
                    error_summary += f"\n... and {len(errors) - 5} more errors"
                
                messagebox.showwarning(
                    "Partial Load",
                    f"Loaded {len(actions)}/{action_count} actions.\n\n"
                    f"{len(errors)} actions failed to load:\n{error_summary}"
                )
            
            # Update recorder
            getattr(self, '_arm_macro_play_target', lambda: None)()
            self.recorder.actions = actions
            self.editor_view_state = self._extract_editor_view_state(data)
            previous_source = getattr(self.recorder, 'footage_store_path', None)
            self.recorder.footage_frames = []
            self.recorder.footage_store_path = None
            self.recorder._footage_frame_count = 0
            footage_payload = data.get("footage") if isinstance(data, dict) else None
            footage_path = None
            footage_header = None
            if (
                isinstance(footage_payload, dict)
                and footage_payload.get("version") == FOOTAGE_EXTERNAL_SCHEMA_VERSION
                and footage_payload.get("storage") == FOOTAGE_COMPRESSED_STORAGE
            ):
                footage_path = get_external_footage_path(data, macro_path=fn)
                footage_header = read_compressed_footage_header(footage_path) if footage_path else None
            if footage_path and footage_header:
                self.recorder.footage_store_path = footage_path
                try:
                    self.recorder._footage_frame_count = int(footage_header.get("frames", 0) or 0)
                except (TypeError, ValueError):
                    self.recorder._footage_frame_count = 0
            self._release_temp_footage_source(previous_source, preserve=[self.recorder.footage_store_path])
            self._current_recording_autosave_path = None
            self._clear_recording_restore_history()
            self.lbl_substatus.configure(text=f"{len(actions)} actions")

            logger.info(
                f"Macro loaded from {fn} ({len(actions)} actions, {len(errors)} errors, {len(validation_issues)} validation issues)"
            )
            
            if not errors and not validation_issues:
                messagebox.showinfo("Success", f"Macro loaded successfully!\n{len(actions)} actions loaded from:\n{fn}")
            
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse macro file: {e}")
            messagebox.showerror("Load Error", f"Invalid JSON file:\n{e}")
        except Exception as e:
            logger.error(f"Failed to load macro: {e}", exc_info=True)
            messagebox.showerror("Load Error", f"Failed to load macro:\n{e}")

    # --- Playlist Methods ---

    def open_playlist_editor(self):
        """Open the playlist editor window."""
        if self.playlist_editor and self.playlist_editor.winfo_exists():
            self.playlist_editor.lift()
            self.playlist_editor.focus_force()
            return
        
        self.playlist_editor = PlaylistEditor(
            self,
            on_play_callback=self._on_playlist_play,
            on_playlist_change_callback=self._arm_playlist_play_target,
        )

    def _start_playlist_playback(self, playlist, bg_mode, target_hwnd=None, target_title='', target_class='', game_mode=False, compat_mode=False):
        """Update the UI and start playlist execution once standalone playback is idle."""
        if self.playlist_player.running or self.playlist_player.has_active_worker():
            logger.info("Playlist start ignored because the playlist player is still active")
            return

        self._playlist_start_pending = False
        self._playlist_active = True

        # Update UI for playlist playback
        self.lbl_status.configure(text="PLAYLIST", text_color="#0e7490")
        self.lbl_substatus.configure(text=f"Starting playlist: {playlist.name}")
        self.btn_play.configure(text="STOP")
        self.btn_rec.configure(state="disabled")
        self.btn_pause.configure(state="normal", text="PAUSE", fg_color="#B08D27", hover_color="#8A6D1E")
        self.btn_edit.configure(state="disabled")
        self._refresh_window_icon()

        # Show progress bar
        self.progress_frame.grid(row=7, column=0, padx=10, pady=2, sticky="ew")
        self.progress_bar.pack(fill="x", padx=10, pady=2)
        self.progress_label.pack(padx=10)
        self.progress_bar.set(0)

        started = self.playlist_player.play(
            playlist,
            background_mode=bg_mode,
            override_hwnd=target_hwnd,
            target_title=target_title,
            target_class=target_class,
            game_mode=game_mode,
            allow_focus_fallback=compat_mode,
        )

        if not started:
            self._playlist_active = False
            self._ui_reset_play()

    def _wait_for_player_then_start_playlist(self, playlist, bg_mode, target_hwnd=None, target_title='', target_class='', game_mode=False, compat_mode=False):
        """Defer playlist start until the standalone player worker has fully exited."""
        if not self._playlist_start_pending:
            return

        if self.player.wait(timeout=0):
            self._start_playlist_playback(playlist, bg_mode, target_hwnd, target_title, target_class, game_mode, compat_mode)
            return

        self.after(50, lambda: self._wait_for_player_then_start_playlist(
            playlist,
            bg_mode,
            target_hwnd,
            target_title,
            target_class,
            game_mode,
            compat_mode,
        ))

    def _on_playlist_play(self, playlist):
        """Callback from PlaylistEditor when user clicks Play Playlist."""
        getattr(self, '_arm_playlist_play_target', lambda *args, **kwargs: None)(playlist, announce=False)

        if bool(getattr(self, 'switch_isolated_playback', None) and self.switch_isolated_playback.get()):
            messagebox.showinfo(
                "Isolated playback",
                "Isolated Sway playback currently supports one macro at a time, not playlists.",
            )
            return

        if self._countdown_id:
            self.after_cancel(self._countdown_id)
            self._countdown_id = None

        if self._playlist_start_pending:
            self._playlist_start_pending = False
            if not self.player.playing and not self.player.has_active_worker():
                self._ui_reset_play()
            return

        if self._playlist_active or self.playlist_player.running or self.playlist_player.has_active_worker():
            self.playlist_player.stop()
            return

        bg_mode = False
        compat_mode = False
        game_mode = bool(self.switch_game_mode.get())
        target_hwnd = None
        target_title = ''
        target_class = ''

        if self.player.playing or self.player.has_active_worker():
            self._playlist_start_pending = True
            self.player.stop()
            self._wait_for_player_then_start_playlist(playlist, bg_mode, target_hwnd, target_title, target_class, game_mode, compat_mode)
            return

        self._start_playlist_playback(playlist, bg_mode, target_hwnd, target_title, target_class, game_mode, compat_mode)

    def _on_playlist_entry_start(self, entry_index, entry):
        """Called when a playlist entry starts playing."""
        self.after(0, lambda: self.lbl_substatus.configure(
            text=f"Playing entry {entry_index + 1}: {entry.name}"
        ))

    def _on_playlist_entry_finished(self, entry_index, entry):
        """Called when a playlist entry finishes."""
        logger.info(f"Playlist entry {entry_index + 1} finished: {entry.name}")

    def _on_playlist_entry_status(self, event):
        """Called when playlist playback skips, warns, or fails for an entry."""
        if getattr(event, 'severity', 'info') == 'info':
            return

        prefix = "Warning:" if event.severity == 'warning' else "Error:"
        self.after(0, lambda: self.lbl_substatus.configure(text=f"{prefix} {event.message}"))

    def _on_playlist_progress(self, entry_index, total_entries, loop_num):
        """Called with progress updates during playlist playback."""
        def _update():
            if total_entries > 0:
                progress = (entry_index + 1) / total_entries
                self.progress_bar.set(progress)
            self.progress_label.configure(
                text=f"Entry {entry_index + 1} of {total_entries} — Loop {loop_num}"
            )
        self.after(0, _update)

    def _on_playlist_finished(self):
        """Called when the entire playlist finishes."""
        self._playlist_active = False
        self._playlist_start_pending = False
        summary = self.playlist_player.last_run_summary

        def _reset_if_idle():
            if (
                self._playlist_start_pending
                or self.player.playing
                or self.player.has_active_worker()
                or self.playlist_player.running
                or self.playlist_player.has_active_worker()
            ):
                self.after(50, _reset_if_idle)
                return
            self._ui_reset_play()

            if summary:
                reason_label = {
                    'completed': 'completed',
                    'stopped': 'stopped',
                    'error': 'failed',
                }.get(summary.reason, summary.reason)
                summary_text = (
                    f"Playlist {reason_label} — "
                    f"{summary.executed_entries} played, "
                    f"{summary.failed_entries} failed, "
                    f"{summary.skipped_entries} skipped"
                )
                if summary.warnings:
                    summary_text += f", {summary.warnings} warning(s)"

                self.lbl_substatus.configure(text=summary_text)

                if summary.reason != 'stopped' and summary.issues:
                    issue_lines = [f"• {issue.message}" for issue in summary.issues[:5]]
                    if len(summary.issues) > 5:
                        issue_lines.append(f"• ... and {len(summary.issues) - 5} more issue(s)")

                    title = (
                        "Playlist Completed With Errors"
                        if summary.failed_entries or summary.reason == 'error'
                        else "Playlist Completed With Warnings"
                    )
                    messagebox.showwarning(title, f"{summary_text}\n\n" + "\n".join(issue_lines))

        self.after(0, _reset_if_idle)
