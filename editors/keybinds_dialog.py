"""
Keybinds Configuration Dialog
Interface for configuring keyboard shortcuts
"""

import tkinter as tk
from tkinter import messagebox
from linuxio.compat import mouse
from linuxio import system as linux_system
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.keybinds_config import KeybindsManager
from utils.tooltips import Tooltip


class KeybindsDialog(tk.Toplevel):
    """
    Keybind configuration dialog
    
    Features:
        - List all actions
        - Keybind editing
        - Conflict detection
        - Reset to defaults
        - Formatted keybind preview
    """
    
    def __init__(self, parent, keybinds_manager: KeybindsManager, reserved_keybinds=None, on_save=None):
        super().__init__(parent)
        
        self.keybinds_manager = keybinds_manager
        self.reserved_keybinds = reserved_keybinds or {}
        self.on_save = on_save
        self.editing_action = None
        self._edit_listener = None
        self._edit_session = None
        self.draft_keybinds = self.keybinds_manager.clone_bindings()
        self._conflicted_actions = set()
        self.saved = False
        
        self.title("Keyboard Shortcuts")
        self.geometry("780x700")
        self.minsize(700, 560)
        self.configure(bg="#0d1117")
        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.close)
        
        self.setup_ui()
    
    def setup_ui(self):
        """Configure the interface."""
        self.bg = "#0d1117"
        self.bg_panel = "#161b22"
        self.bg_row = "#21262d"
        self.bg_alt = "#1c2128"
        self.bg_input = "#0d1117"
        self.clr_text = "#c9d1d9"
        self.clr_muted = "#8b949e"
        self.clr_dim = "#6e7681"
        self.clr_accent = "#58a6ff"
        self.clr_green = "#238636"
        self.clr_danger = "#da3633"

        header = tk.Frame(self, bg=self.bg_panel, height=72)
        header.pack(fill="x", padx=10, pady=(10, 6))
        header.pack_propagate(False)

        tk.Label(
            header,
            text="Keyboard Shortcuts",
            fg=self.clr_accent,
            bg=self.bg_panel,
            font=("Noto Sans", 15, "bold"),
        ).pack(anchor="w", padx=14, pady=(10, 0))
        tk.Label(
            header,
            text="Click a shortcut to edit it. Press Delete while editing to clear it.",
            fg=self.clr_muted,
            bg=self.bg_panel,
            font=("Noto Sans", 9),
        ).pack(anchor="w", padx=14, pady=(3, 0))

        body = tk.Frame(self, bg=self.bg)
        body.pack(fill="both", expand=True, padx=10, pady=(0, 6))

        self.nav_frame = tk.Frame(body, bg=self.bg_panel, width=150)
        self.nav_frame.pack(side="left", fill="y", padx=(0, 8))
        self.nav_frame.pack_propagate(False)

        content_host = tk.Frame(body, bg=self.bg)
        content_host.pack(side="left", fill="both", expand=True)

        self.keybinds_canvas = tk.Canvas(content_host, bg=self.bg, highlightthickness=0)
        scrollbar = tk.Scrollbar(content_host, orient="vertical", command=self.keybinds_canvas.yview)

        self.keybinds_frame = tk.Frame(self.keybinds_canvas, bg=self.bg)
        self.keybinds_window = self.keybinds_canvas.create_window((0, 0), window=self.keybinds_frame, anchor="nw")

        self.keybinds_frame.bind(
            "<Configure>",
            lambda e: self.keybinds_canvas.configure(scrollregion=self.keybinds_canvas.bbox("all")),
        )
        self.keybinds_canvas.bind(
            "<Configure>",
            lambda e: self.keybinds_canvas.itemconfigure(self.keybinds_window, width=e.width),
        )
        self.keybinds_canvas.configure(yscrollcommand=scrollbar.set)

        self.keybinds_canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        def on_mousewheel(event):
            direction = -1 if event.delta > 0 else 1
            self.keybinds_canvas.yview_scroll(direction * 3, "units")

        self._mousewheel_handler = on_mousewheel
        self.keybinds_canvas.bind("<MouseWheel>", on_mousewheel)
        self.keybinds_frame.bind("<MouseWheel>", on_mousewheel)
        
        self.populate_keybinds()

        footer = tk.Frame(self, bg=self.bg)
        footer.pack(fill="x", padx=10, pady=(0, 10))

        tk.Button(
            footer,
            text="Restore Defaults",
            command=self.reset_defaults,
            bg="#30363d",
            fg=self.clr_text,
            font=("Noto Sans", 10),
            relief="flat",
            cursor="hand2",
            activebackground="#475569",
            activeforeground="white",
            padx=12,
            pady=7,
        ).pack(side="left")

        tk.Button(
            footer,
            text="Cancel",
            command=self.close,
            bg=self.clr_danger,
            fg="white",
            font=("Noto Sans", 10),
            relief="flat",
            cursor="hand2",
            activebackground="#f85149",
            activeforeground="white",
            padx=14,
            pady=7,
        ).pack(side="right", padx=(6, 0))

        tk.Button(
            footer,
            text="Save",
            command=self.save_and_close,
            bg=self.clr_green,
            fg="white",
            font=("Noto Sans", 10, "bold"),
            relief="flat",
            cursor="hand2",
            activebackground="#2ea043",
            activeforeground="white",
            padx=18,
            pady=7,
        ).pack(side="right")
    
    def populate_keybinds(self):
        """Populate the keybind list."""
        for widget in self.keybinds_frame.winfo_children():
            widget.destroy()
        for widget in self.nav_frame.winfo_children():
            widget.destroy()

        conflicts = self.keybinds_manager.get_conflicts(self.draft_keybinds, self.reserved_keybinds)
        self._conflicted_actions = {
            action
            for actions in conflicts.values()
            for action in actions
        }

        def make_nav_button(title, target):
            def jump():
                self.keybinds_canvas.update_idletasks()
                full = self.keybinds_canvas.bbox("all")
                if not full:
                    return
                denom = max(1, full[3] - full[1])
                target_y = target.winfo_y()
                self.keybinds_canvas.yview_moveto(max(0.0, min(1.0, target_y / denom)))

            first_button = not self.nav_frame.winfo_children()
            btn = tk.Button(
                self.nav_frame,
                text=title,
                command=jump,
                bg=self.bg_panel,
                fg=self.clr_text,
                activebackground="#30363d",
                activeforeground="white",
                relief="flat",
                anchor="w",
                cursor="hand2",
                font=("Noto Sans", 9, "bold"),
                padx=10,
                pady=8,
            )
            btn.pack(fill="x", padx=8, pady=(8 if first_button else 2, 2))
            if hasattr(self, "_mousewheel_handler"):
                btn.bind("<MouseWheel>", self._mousewheel_handler)

        def section(title, subtitle):
            frame = tk.Frame(
                self.keybinds_frame,
                bg=self.bg_panel,
                bd=0,
                highlightthickness=1,
                highlightbackground="#30363d",
            )
            frame.pack(fill="x", pady=(0, 10))

            tk.Label(
                frame,
                text=title,
                fg=self.clr_accent,
                bg=self.bg_panel,
                font=("Noto Sans", 12, "bold"),
                anchor="w",
            ).pack(fill="x", padx=12, pady=(10, 0))
            tk.Label(
                frame,
                text=subtitle,
                fg=self.clr_muted,
                bg=self.bg_panel,
                font=("Noto Sans", 8),
                anchor="w",
            ).pack(fill="x", padx=12, pady=(2, 8))

            if hasattr(self, "_mousewheel_handler"):
                frame.bind("<MouseWheel>", self._mousewheel_handler)
            make_nav_button(title, frame)
            return frame

        if conflicts:
            warning = tk.Frame(
                self.keybinds_frame,
                bg="#3d1f1f",
                bd=0,
                highlightthickness=1,
                highlightbackground="#7f1d1d",
            )
            warning.pack(fill="x", pady=(0, 10))

            tk.Label(
                warning,
                text="Resolve duplicate or unsafe shortcuts before saving.",
                fg="#fda4af",
                bg="#3d1f1f",
                font=("Noto Sans", 10, "bold"),
                anchor="w",
            ).pack(fill="x", padx=10, pady=(8, 2))

            summary_lines = []
            for keybind, actions in sorted(conflicts.items()):
                summary_lines.append(
                    f"- {self.keybinds_manager.format_keybind(keybind)}: {', '.join(actions)}"
                )

            tk.Label(
                warning,
                text="\n".join(summary_lines),
                fg="#fecdd3",
                bg="#3d1f1f",
                font=("Noto Sans", 9),
                justify="left",
                anchor="w",
            ).pack(fill="x", padx=10, pady=(0, 8))

            if hasattr(self, "_mousewheel_handler"):
                warning.bind("<MouseWheel>", self._mousewheel_handler)

        categories = [
            ("Main Actions", "Creation and removal shortcuts used while building a macro.", [
                "add_click", "add_click_mouse", "add_drag", "add_drag_mouse", "add_key", "delete"
            ]),
            ("Quick Drag", "Two-step drag workflow shortcuts.", [
                "quick_drag_start", "quick_drag_confirm", "quick_drag_cancel"
            ]),
            ("Editing", "Undo, clipboard, selection, and duplication.", [
                "undo", "redo", "copy", "paste", "select_all", "duplicate"
            ]),
            ("View", "Grid, snapping, path visibility, and preview zoom.", [
                "toggle_grid", "toggle_snap", "toggle_path",
                "zoom_in", "zoom_out", "zoom_reset"
            ]),
            ("Window", "Window state, preview mode, saving, and closing.", [
                "fullscreen", "topmost", "preview_mode", "close", "save"
            ]),
            ("Navigation", "Move the current selection through the action list.", [
                "move_up", "move_down"
            ]),
        ]
        
        action_names = {
            "add_click": "Add Click",
            "add_click_mouse": "Add Click (Mouse)",
            "add_drag": "Add Drag",
            "add_drag_mouse": "Add Drag (Mouse)",
            "add_key": "Add Key",
            "delete": "Delete Selected",
            "quick_drag_start": "Quick Drag: Start",
            "quick_drag_confirm": "Quick Drag: Confirm",
            "quick_drag_cancel": "Quick Drag: Cancel",
            "undo": "Undo",
            "redo": "Redo",
            "copy": "Copy",
            "paste": "Paste",
            "select_all": "Select All",
            "duplicate": "Duplicate",
            "toggle_grid": "Toggle Grid",
            "toggle_snap": "Toggle Snap",
            "toggle_path": "Toggle Path",
            "zoom_in": "Zoom In",
            "zoom_out": "Zoom Out",
            "zoom_reset": "Reset Zoom",
            "fullscreen": "Fullscreen",
            "topmost": "Always on Top",
            "preview_mode": "Preview Mode",
            "close": "Close",
            "save": "Save",
            "move_up": "Move Up",
            "move_down": "Move Down",
        }
        
        for title, subtitle, actions in categories:
            section_frame = section(title, subtitle)
            row_index = 0
            for action in actions:
                if action not in self.keybinds_manager.keybinds:
                    continue
                self.create_keybind_row(
                    action,
                    action_names.get(action, action),
                    parent=section_frame,
                    row_index=row_index,
                )
                row_index += 1
    
    def create_keybind_row(self, action: str, display_name: str, parent=None, row_index=0):
        """
        Create keybind row.
        
        Args:
            action: Action name.
            display_name: Display name.
        """
        parent = parent or self.keybinds_frame
        is_conflicted = action in self._conflicted_actions
        row_bg = "#3d1f1f" if is_conflicted else (self.bg_row if row_index % 2 == 0 else self.bg_alt)
        row = tk.Frame(parent, bg=row_bg, relief="flat", bd=0)
        row.pack(fill="x", pady=1, padx=8)
        
        label_frame = tk.Frame(row, bg=row_bg)
        label_frame.pack(side="left", fill="x", expand=True, padx=10, pady=8)
        tk.Label(
            label_frame,
            text=display_name,
            fg=self.clr_text,
            bg=row_bg,
            font=("Noto Sans", 10, "bold"),
            anchor="w",
        ).pack(anchor="w")
        
        keybind = self.draft_keybinds.get(action, "")
        formatted = self.keybinds_manager.format_keybind(keybind) if keybind else "[Unassigned]"
        button_bg = self.clr_danger if is_conflicted else (self.bg_input if not keybind else "#30363d")
        button_fg = "white" if is_conflicted else (self.clr_dim if not keybind else self.clr_accent)
        hover_bg = "#f85149" if is_conflicted else "#484f58"

        control_frame = tk.Frame(row, bg=row_bg)
        control_frame.pack(side="right", padx=10, pady=6)
        
        btn = tk.Button(
            control_frame,
            text=formatted,
            command=lambda: self.edit_keybind(action, btn, reset_btn),
            bg=button_bg,
            fg=button_fg,
            font=("Noto Sans", 10, "bold"),
            relief="flat",
            cursor="hand2",
            activebackground=hover_bg,
            activeforeground="white",
            width=22,
            padx=10,
            pady=5,
        )
        btn.pack(side="left", padx=(0, 4))
        
        reset_btn = tk.Button(
            control_frame,
            text="Default",
            command=lambda: self.reset_single_keybind(action, btn, reset_btn),
            bg="#30363d",
            fg=self.clr_text,
            font=("Noto Sans", 9, "bold"),
            relief="flat",
            cursor="hand2",
            activebackground="#475569",
            activeforeground="white",
            width=8,
            padx=6,
            pady=5,
        )
        reset_btn.pack(side="left")
        
        self._add_tooltip(reset_btn, "Reset to default")

        if hasattr(self, "_mousewheel_handler"):
            for widget in (row, label_frame, control_frame, btn, reset_btn):
                widget.bind("<MouseWheel>", self._mousewheel_handler)
        
        def on_enter(e):
            btn.config(bg=hover_bg, relief="raised")
        def on_leave(e):
            btn.config(bg=button_bg, relief="flat")
        
        btn.bind("<Enter>", on_enter)
        btn.bind("<Leave>", on_leave)

    def _current_modifier_state(self) -> int:
        """Return a lightweight Tk-like modifier bitmask for current keyboard modifiers."""
        state = 0
        try:
            ctrl, shift, alt = linux_system.modifier_state()
            if ctrl:
                state |= 0x0004
            if shift:
                state |= 0x0001
            if alt:
                state |= 0x0008
        except Exception:
            pass
        return state

    def _build_mouse_keybind(self, button_name: str, modifier_state: int = None) -> str:
        """Build a normalized keybind string for a mouse button + modifiers."""
        state = self._current_modifier_state() if modifier_state is None else int(modifier_state)
        modifiers = []
        if state & 0x0004:
            modifiers.append("Control")
        if state & 0x0001:
            modifiers.append("Shift")
        if state & (0x0008 | 0x20000):
            modifiers.append("Alt")

        if modifiers:
            return self.keybinds_manager.normalize_keybind(f"<{'-'.join(modifiers + [button_name])}>")
        return self.keybinds_manager.normalize_keybind(f"<{button_name}>")
    
    def edit_keybind(self, action: str, button: tk.Button, reset_btn: tk.Button):
        """
        Enter keybind edit mode
        
        Args:
            action: Action to edit
            button: Clicked button
            reset_btn: Reset button (unused here but kept for compatibility)
        """
        old_keybind = self.draft_keybinds.get(action, "")
        self.editing_action = action
        button.config(text="Key or mouse...", bg="#1f6feb")

        # A new capture invalidates any pending completion from the previous
        # one, even for the same action.
        self._stop_edit_listener()
        session = object()
        self._edit_session = session

        mouse_listener = {'listener': None}

        def finish_edit(normalized_keybind):
            if self._edit_session is not session:
                return
            self._edit_session = None

            is_valid, message = self.keybinds_manager.validate_binding(
                action,
                normalized_keybind,
                self.draft_keybinds,
                self.reserved_keybinds,
            )

            self.editing_action = None
            self.unbind("<Key>")

            listener = mouse_listener.get('listener')
            if listener is not None:
                try:
                    listener.stop()
                except Exception:
                    pass
                mouse_listener['listener'] = None
            self._edit_listener = None

            if is_valid:
                self.draft_keybinds[action] = normalized_keybind
                self.populate_keybinds()
            else:
                messagebox.showerror(
                    "Error",
                    message or "Could not set the shortcut.",
                    parent=self,
                )
                formatted = self.keybinds_manager.format_keybind(old_keybind) if old_keybind else "[Unassigned]"
                restore_bg = self.bg_input if not old_keybind else "#30363d"
                restore_fg = self.clr_dim if not old_keybind else self.clr_accent
                button.config(text=formatted, bg=restore_bg, fg=restore_fg)

        def on_key(event):
            if event.keysym in ["Control_L", "Control_R", "Shift_L", "Shift_R", "Alt_L", "Alt_R"]:
                return "break"

            # Build keybind string
            modifiers = []
            if event.state & 0x0004:  # Control
                modifiers.append("Control")
            if event.state & 0x0001:  # Shift
                modifiers.append("Shift")
            # Alt reaches Tk as Mod1 (0x0008) on X11; 0x20000 covers the
            # numeric Alt mask some platforms report (matches _build_mouse_keybind).
            if event.state & (0x0008 | 0x20000):  # Alt / Mod1
                modifiers.append("Alt")
            
            key = event.keysym
            
            # Delete without modifiers = remove keybind
            if key == "Delete" and not modifiers:
                finish_edit("")
                return "break"
            
            # Build final string
            if modifiers:
                keybind = f"<{'-'.join(modifiers)}-{key}>"
            elif key in ["Escape", "Tab", "Return", "BackSpace",
                        "Up", "Down", "Left", "Right", "F1", "F2", "F3", "F4",
                        "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12"]:
                keybind = f"<{key}>"
            else:
                keybind = key.lower()
            
            normalized = self.keybinds_manager.normalize_keybind(keybind)
            finish_edit(normalized)

            return "break"

        def on_mouse_click(_x, _y, button_obj, pressed):
            if not pressed or self.editing_action != action:
                return

            button_map = {
                mouse.Button.left: 'Button-1',
                mouse.Button.middle: 'Button-2',
                mouse.Button.right: 'Button-3',
            }
            key_name = button_map.get(button_obj)
            if not key_name:
                return

            normalized = self._build_mouse_keybind(key_name)

            try:
                self.after(0, lambda nk=normalized: finish_edit(nk))
            except tk.TclError:
                pass

        self.bind("<Key>", on_key)
        try:
            mouse_listener['listener'] = mouse.Listener(on_click=on_mouse_click)
            self._edit_listener = mouse_listener['listener']
            mouse_listener['listener'].start()
        except Exception:
            mouse_listener['listener'] = None
            self._edit_listener = None
    
    def reset_single_keybind(self, action: str, button: tk.Button, reset_btn: tk.Button):
        """
        Reset a single keybind to its default value
        
        Args:
            action: Action name
            button: Keybind button to update
            reset_btn: Reset button (not used but for consistency)
        """
        default_keybind = self.keybinds_manager.DEFAULT_KEYBINDS.get(action, "")
        is_valid, message = self.keybinds_manager.validate_binding(
            action,
            default_keybind,
            self.draft_keybinds,
            self.reserved_keybinds,
        )
        if not is_valid:
            messagebox.showerror("Error", message or "Could not restore the default shortcut.", parent=self)
            return

        self.draft_keybinds[action] = self.keybinds_manager.normalize_keybind(default_keybind)
        self.populate_keybinds()
    
    def _add_tooltip(self, widget, text):
        widget.tooltip_controller = Tooltip(
            widget, text, background="#1f2937", foreground="white", font=("Noto Sans", 9)
        )
    
    def reset_defaults(self):
        """Restore default keybinds"""
        if messagebox.askyesno("Restore Defaults",
                              "Do you want to restore all shortcuts to their defaults?",
                              parent=self):
            self.draft_keybinds = self.keybinds_manager.DEFAULT_KEYBINDS.copy()
            self.populate_keybinds()
            messagebox.showinfo("Success", "Shortcuts restored!", parent=self)
    
    def save_and_close(self):
        """Save the shortcuts and close the dialog."""
        conflicts = self.keybinds_manager.get_conflicts(self.draft_keybinds, self.reserved_keybinds)
        if conflicts:
            details = []
            for keybind, actions in sorted(conflicts.items()):
                details.append(f"- {self.keybinds_manager.format_keybind(keybind)}: {', '.join(actions)}")

            messagebox.showerror(
                "Conflicts Detected",
                "Resolve these shortcuts before saving:\n\n" + "\n".join(details),
                parent=self,
            )
            return

        previous_keybinds = self.keybinds_manager.clone_bindings()
        self.keybinds_manager.replace_keybinds(self.draft_keybinds)

        if self.keybinds_manager.save():
            self.saved = True
            if self.on_save:
                self.on_save()
            messagebox.showinfo("Saved", "Shortcuts saved successfully!", parent=self)
            self.close()
        else:
            self.keybinds_manager.replace_keybinds(previous_keybinds)
            messagebox.showerror("Error", "Failed to save shortcuts.", parent=self)
    
    def _stop_edit_listener(self):
        listener = getattr(self, '_edit_listener', None)
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
            self._edit_listener = None

    def close(self):
        """Close the dialog"""
        self._edit_session = None
        self._stop_edit_listener()
        if self.editing_action is not None:
            self.unbind("<Key>")
            self.editing_action = None
        self.destroy()
