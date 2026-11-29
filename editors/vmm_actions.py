"""Action creation workflows for VisualMacroMaker (click, drag, key, move)."""

import tkinter as tk
from core.action import Action

try:
    from utils.platform_utils import clamp_point_to_monitor_rects
except Exception:
    def clamp_point_to_monitor_rects(x, y):
        return max(0, int(x)), max(0, int(y))


def clamp_creation_point_to_screen(self, x, y, preferred_rect=None):
    """Clamp an editor point onto the screen rects, preferring ``preferred_rect``.

    Returns ``(x, y, active_rect)`` where ``active_rect`` is the rect the point
    landed in (or the preferred one when it could not be resolved).
    """
    if hasattr(self, '_clamp_point_to_screen_rects') and hasattr(self, '_get_screen_boundary_rects'):
        screen_rects = self._get_screen_boundary_rects('none')
        clamped = self._clamp_point_to_screen_rects(
            (x, y),
            screen_rects,
            preferred_rect=preferred_rect,
        )
        if clamped is not None:
            active_rect = (
                self._screen_rect_for_point(clamped, screen_rects)
                if hasattr(self, '_screen_rect_for_point')
                else None
            )
            return clamped[0], clamped[1], active_rect or preferred_rect

    clamped_x, clamped_y = clamp_point_to_monitor_rects(x, y)
    return clamped_x, clamped_y, preferred_rect


class ActionCreationMixin:
    """Mixin providing action creation workflows: click, drag, key, move, context menu."""

    _clamp_creation_point_to_screen = clamp_creation_point_to_screen

    _KEYSYM_NORMALIZE = {
        'Return': 'ENTER', 'KP_Enter': 'ENTER',
        'BackSpace': 'BACKSPACE', 'Delete': 'DELETE',
        'Shift_L': 'SHIFT', 'Shift_R': 'SHIFT',
        'Control_L': 'CTRL', 'Control_R': 'CTRL',
        'Alt_L': 'ALT', 'Alt_R': 'ALT',
        'Tab': 'TAB', 'Caps_Lock': 'CAPS',
        'space': 'SPACE', 'Escape': 'ESC',
        'Up': 'UP', 'Down': 'DOWN', 'Left': 'LEFT', 'Right': 'RIGHT',
        'Home': 'HOME', 'End': 'END',
        'Prior': 'PGUP', 'Next': 'PGDN',
        'Insert': 'INSERT', 'Num_Lock': 'NUMLOCK',
        'KP_0': 'NP0', 'KP_1': 'NP1', 'KP_2': 'NP2', 'KP_3': 'NP3',
        'KP_4': 'NP4', 'KP_5': 'NP5', 'KP_6': 'NP6', 'KP_7': 'NP7',
        'KP_8': 'NP8', 'KP_9': 'NP9',
    }

    _KEY_PICKER_CATEGORIES = {
        "Letters": [chr(i) for i in range(ord('A'), ord('Z') + 1)],
        "Numbers": [str(i) for i in range(10)] + [f'NP{i}' for i in range(10)],
        "Arrows": ['UP', 'DOWN', 'LEFT', 'RIGHT'],
        "Function": [f'F{i}' for i in range(1, 25)],
        "Modifiers": ['SHIFT', 'CTRL', 'ALT', 'TAB', 'CAPS'],
        "Special": ['SPACE', 'ENTER', 'BACKSPACE', 'DELETE', 'ESC', 'INSERT',
                    'HOME', 'END', 'PGUP', 'PGDN', 'PAUSE', 'PRINT', 'SCROLL'],
        "Symbols": [';', '=', ',', '-', '.', '/', '`', '[', '\\', ']', "'"],
    }

    def _preferred_insert_timestamp(self, default_delay=0.1, prefer_timeline_context=False):
        if hasattr(self, '_get_selected_action_refs') and hasattr(self, '_get_timeline_end_time'):
            selected_refs = self._get_selected_action_refs()
            delay = self._clamp_timestamp_value(default_delay) if hasattr(self, '_clamp_timestamp_value') else max(0.0, float(default_delay))
            if selected_refs:
                return max(
                    self._clamp_timestamp_value(action.timestamp) if hasattr(self, '_clamp_timestamp_value') else max(0.0, action.timestamp)
                    for action in selected_refs
                ) + delay

            if prefer_timeline_context and getattr(self, '_timeline_context_active', False):
                return self._clamp_timestamp_value(self.timeline_context_time)

            return self._get_timeline_end_time() + delay

        if prefer_timeline_context:
            context_ts = getattr(self, 'timeline_context_time', None)
            if context_ts is not None:
                try:
                    return max(0.0, float(context_ts))
                except (TypeError, ValueError):
                    pass

        max_time = max((max(0.0, action.timestamp) for action in self.actions), default=0.0)
        return max_time + max(0.0, float(default_delay))

    def _finalize_inserted_actions(self, new_actions):
        if hasattr(self, '_insert_actions_at_timestamp'):
            inserted_indices = self._insert_actions_at_timestamp(new_actions)
        else:
            inserted_ids = {id(action) for action in new_actions}
            self.actions.extend(new_actions)
            self.actions.sort(key=lambda action: max(0.0, float(action.timestamp)))
            inserted_indices = [idx for idx, action in enumerate(self.actions) if id(action) in inserted_ids]

        self.draw_path()
        self.selected_indices = inserted_indices
        if inserted_indices:
            self.show_properties(inserted_indices[0])

    def _normalize_picker_key(self, key_name):
        """Normalize captured or clicked key name to picker display format."""
        if not key_name:
            return ''
        return self._KEYSYM_NORMALIZE.get(str(key_name), str(key_name).upper())

    def _display_key_to_storage_key(self, key_name):
        """Convert picker display key to stored pynput-style key string."""
        key_map = getattr(self, '_KEY_TO_PYNPUT', ActionCreationMixin._KEY_TO_PYNPUT)
        if key_name in key_map:
            return key_map[key_name]
        return str(key_name).lower()

    def _find_linked_key_action_index(self, idx):
        """Find matching press/release partner for key action at idx."""
        if idx < 0 or idx >= len(self.actions):
            return None

        action = self.actions[idx]
        if action.type not in {'press', 'key_release'}:
            return None

        current_key = action.data.get('key')
        current_vk = action.data.get('vk')

        if action.type == 'press':
            candidates = range(idx + 1, len(self.actions))
            target_type = 'key_release'
        else:
            candidates = range(idx - 1, -1, -1)
            target_type = 'press'

        fallback_idx = None
        for candidate_idx in candidates:
            candidate = self.actions[candidate_idx]
            if candidate.type != target_type:
                continue

            if current_key and candidate.data.get('key') == current_key:
                return candidate_idx
            if current_vk and candidate.data.get('vk') == current_vk:
                return candidate_idx

        # Never pair with an unrelated release/press: editing the fallback
        # would silently change a different key.
        return None

    def _apply_key_to_action_pair(self, idx, display_key):
        """Apply selected key to action and its linked press/release partner."""
        if idx < 0 or idx >= len(self.actions):
            return None

        action = self.actions[idx]
        if action.type not in {'press', 'key_release'}:
            return None

        storage_key = self._display_key_to_storage_key(display_key)
        # Resolve the partner with the OLD key identity before changing the
        # press; otherwise a press a/b/release b/release a sequence would pair
        # the edited press with the wrong release.
        linked_idx = self._find_linked_key_action_index(idx)
        action.data['key'] = storage_key
        if linked_idx is not None:
            self.actions[linked_idx].data['key'] = storage_key

        return storage_key

    def _open_key_picker_popup(
        self,
        on_key_selected,
        *,
        title="Select Key",
        header_text="Select Key",
        subtitle_text="Press key or choose from list",
        idle_status_text="Waiting for keyboard input...",
        continue_status_text="Press another key or click below...",
        keep_open=False,
        done_button_text="Done",
    ):
        """Open reusable key picker popup for add/edit workflows."""
        if not callable(on_key_selected):
            return None

        popup = tk.Toplevel(self)
        popup.title(title)
        popup.geometry("480x560")
        popup.configure(bg="#0d1117")
        popup.resizable(False, False)
        popup.transient(self)
        popup.grab_set()
        popup_closed = [False]

        def close_popup():
            if popup_closed[0]:
                return
            popup_closed[0] = True
            try:
                popup.grab_release()
            except Exception:
                pass
            try:
                popup.destroy()
            except Exception:
                pass

        popup.protocol("WM_DELETE_WINDOW", close_popup)

        popup.update_idletasks()
        x = self.winfo_x() + (self.winfo_width() - popup.winfo_width()) // 2
        y = self.winfo_y() + (self.winfo_height() - popup.winfo_height()) // 2
        popup.geometry(f"+{x}+{y}")

        selections_made = [0]

        header = tk.Frame(popup, bg="#161b22", height=60)
        header.pack(fill="x", pady=(0, 5))
        header.pack_propagate(False)

        tk.Label(header, text=header_text,
                fg="#58a6ff", bg="#161b22", font=("Arial", 13, "bold")).pack(pady=8)
        tk.Label(header, text=subtitle_text,
                fg="#8b949e", bg="#161b22", font=("Arial", 9)).pack(pady=0)

        status_frame = tk.Frame(popup, bg="#0d1117", height=45)
        status_frame.pack(fill="x", padx=15, pady=(5, 5))
        status_frame.pack_propagate(False)

        status_label = tk.Label(status_frame, text=idle_status_text,
                               fg="#58a6ff", bg="#1c2128", font=("Arial", 10, "bold"),
                               relief="flat", padx=15, pady=10)
        status_label.pack(fill="both", expand=True)

        counter_label = tk.Label(popup, text="Keys selected: 0",
                                fg="#6e7681", bg="#0d1117", font=("Arial", 9))
        counter_label.pack(pady=(0, 5))

        def _handle_selected_key(key_name):
            normalized = self._normalize_picker_key(key_name)
            on_key_selected(normalized)
            selections_made[0] += 1
            counter_label.config(text=f"Keys selected: {selections_made[0]}",
                               fg="#3fb950" if selections_made[0] > 0 else "#6e7681")
            status_label.config(text=f"Selected: {normalized}", fg="#3fb950", bg="#1a3a1a")
            if keep_open:
                popup.after(800, lambda: status_label.config(
                    text=continue_status_text,
                    fg="#58a6ff",
                    bg="#1c2128",
                ))
            else:
                popup.after(50, close_popup)

        def capture_key(event):
            if event.keysym == 'Escape':
                close_popup()
                return "break"
            _handle_selected_key(event.keysym)
            return "break"

        popup.bind("<Key>", capture_key)
        popup.focus_set()

        sep = tk.Frame(popup, bg="#30363d", height=1)
        sep.pack(fill="x", padx=15, pady=(0, 10))

        from tkinter import ttk
        style = ttk.Style()
        if "dark_unified" not in style.theme_names():
            style.theme_create("dark_unified", parent="alt", settings={
                "TNotebook": {"configure": {"background": "#0d1117", "borderwidth": 0}},
                "TNotebook.Tab": {
                    "configure": {"background": "#21262d", "foreground": "#c9d1d9",
                                  "padding": [18, 6], "font": ("Arial", 8, "bold")},
                    "map": {"background": [("selected", "#238636")],
                           "foreground": [("selected", "white")]}
                }
            })
        style.theme_use("dark_unified")

        notebook = ttk.Notebook(popup)
        notebook.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        for cat_name, keys in self._KEY_PICKER_CATEGORIES.items():
            frame = tk.Frame(notebook, bg="#0d1117")
            notebook.add(frame, text=cat_name)

            cols = 5
            for i, key in enumerate(keys):
                row = i // cols
                col = i % cols

                btn = tk.Button(frame, text=key, width=7,
                               bg="#21262d", fg="#c9d1d9", font=("Arial", 9, "bold"),
                               relief="flat", cursor="hand2", pady=6,
                               command=lambda k=key: _handle_selected_key(k))
                btn.grid(row=row, column=col, padx=3, pady=3, sticky="ew")
                btn.bind("<Enter>", lambda e, b=btn: b.config(bg="#30363d"))
                btn.bind("<Leave>", lambda e, b=btn: b.config(bg="#21262d"))

            for c in range(cols):
                frame.grid_columnconfigure(c, weight=1)

        bottom_frame = tk.Frame(popup, bg="#0d1117")
        bottom_frame.pack(fill="x", padx=15, pady=(0, 10))

        tk.Label(bottom_frame, text="Press key or click button from list. ESC closes picker.",
                fg="#6e7681", bg="#0d1117", font=("Arial", 8, "italic")).pack(side="left")

        tk.Button(bottom_frame, text=done_button_text, command=close_popup,
                 bg="#238636", fg="white", font=("Arial", 9, "bold"),
                 relief="flat", cursor="hand2", padx=20, pady=6).pack(side="right")

        return popup

    def add_click_mode(self):
        if self._active_tool_name() not in (None, "add_click"):
            self.cancel_active_tool_mode()

        def build(panel):
            tk.Label(panel, text="Click anywhere to add\na new click point",
                    fg="lime", bg="#1a1a1a", font=("Arial", 11, "bold")).pack(pady=20)

        self._render_properties_content(build, header_hint="Click to place a new click")
        self.set_canvas_primary_click_handler(self.place_new_click, mode="add_click", cursor="plus")

    def add_drag_mode(self):
        """Canvas drag mode: click press point, then click release point."""
        if self._active_tool_name() not in (None, "add_drag"):
            self.cancel_active_tool_mode()

        self.drag_start_pos = None
        self.canvas.delete("temp_drag_marker")

        def build(panel):
            tk.Label(panel, text="Click the PRESS point, then the RELEASE point",
                    fg="#3fb950", bg="#1a1a1a", font=("Arial", 12, "bold")).pack(pady=14)
            tk.Label(panel, text="The drag will be inserted where your current timeline context is",
                    fg="#8b949e", bg="#1a1a1a", font=("Arial", 9)).pack(pady=2)

        self._render_properties_content(build, header_hint="Click press and release points")
        self.set_canvas_primary_click_handler(self.place_drag_point, mode="add_drag", cursor="crosshair")

    def place_new_click(self, event):
        """
        Place a new click action at cursor position.
        
        Creates both click and release actions with 0.1s delay.
        Validates coordinates and restores normal editing mode.
        """
        self.save_history()
        
        # Calculate real coordinates with zoom/pan
        if self.zoom == 0:  # Safety check
            self.zoom = 1.0
        real_x = int((event.x - self.pan_x) / self.zoom)
        real_y = int((event.y - self.pan_y) / self.zoom)
        real_x, real_y = self.snap_to_grid_coords(real_x, real_y)
        
        real_x, real_y, _active_rect = self._clamp_creation_point_to_screen(real_x, real_y)
        
        # Calculate timestamp using preset delay
        delay = self.preset_click_delay.get()
        hold = self.preset_click_hold.get()
        button = self.preset_click_button.get()
        timestamp = self._preferred_insert_timestamp(delay, prefer_timeline_context=True)
        
        # Create click and release actions using presets
        new_click = Action('click', timestamp, x=real_x, y=real_y, button=button,
                          client_x=real_x, client_y=real_y)
        new_release = Action('release', timestamp + hold, x=real_x, y=real_y, button=button,
                            client_x=real_x, client_y=real_y)
        
        self._finalize_inserted_actions([new_click, new_release])

        # Restore normal mode
        self.restore_default_canvas_primary_click_handler()

    def place_drag_point(self, event):
        """
        Place drag points with two-click workflow: first click for press, second for release.
        
        Creates smooth drag operation with interpolated intermediate move actions.
        
        Args:
            event: Tkinter mouse event
            
        State Machine:
            - drag_start_pos == None: Store first click (press position)
            - drag_start_pos != None: Create drag with second click (release position)
            
        Generated Actions:
            1. Click action at press position
            2. Multiple move actions (interpolated path)
            3. Release action at release position
        """
        # Get real coordinates considering zoom and pan
        real_x = int((event.x - self.pan_x) / self.zoom)
        real_y = int((event.y - self.pan_y) / self.zoom)
        real_x, real_y = self.snap_to_grid_coords(real_x, real_y)
        
        preferred_rect = getattr(self, 'drag_active_screen_rect', None)
        real_x, real_y, active_rect = self._clamp_creation_point_to_screen(
            real_x,
            real_y,
            preferred_rect=preferred_rect,
        )
        
        if self.drag_start_pos is None:
            # First click - store press position
            self.drag_start_pos = (real_x, real_y)
            self.drag_active_screen_rect = active_rect
            
            def build(panel):
                tk.Label(panel, text="Press position set",
                        fg="#2ea043", bg="#1a1a1a", font=("Arial", 12, "bold")).pack(pady=10)
                tk.Label(panel, text=f"({real_x}, {real_y})",
                        fg="#58a6ff", bg="#1a1a1a", font=("Arial", 10)).pack(pady=5)
                tk.Label(panel, text="Now click where to\nrelease the button",
                        fg="#c9d1d9", bg="#1a1a1a", font=("Arial", 10)).pack(pady=10)

            self._render_properties_content(build, header_hint="Click the release point")
            
            # REAL-TIME VISUAL FEEDBACK: Draw temporary marker for press position on canvas
            screen_x = int(real_x * self.zoom + self.pan_x)
            screen_y = int(real_y * self.zoom + self.pan_y)
            r = int(10 * self.zoom)
            
            # Draw click marker (matches normal click visual style)
            self.canvas.create_oval(screen_x-r, screen_y-r, screen_x+r, screen_y+r,
                                   fill="red", outline="white", width=2, tags="temp_drag_marker")
            self.canvas.create_text(screen_x+20, screen_y-20, text="PRESS",
                                   fill="lime", font=("Arial", 12, "bold"), tags="temp_drag_marker")
        else:
            # Second click - create drag action with SEQUENTIAL visual feedback
            # FIRST: Show release marker BEFORE adding actions
            screen_release_x = int(real_x * self.zoom + self.pan_x)
            screen_release_y = int(real_y * self.zoom + self.pan_y)
            r = int(8 * self.zoom)
            
            # Keep the press marker and add release
            screen_press_x = int(self.drag_start_pos[0] * self.zoom + self.pan_x)
            screen_press_y = int(self.drag_start_pos[1] * self.zoom + self.pan_y)
            
            # Draw path line
            if hasattr(self, '_draw_canvas_screen_path_line') and hasattr(self, '_get_screen_boundary_rects'):
                screen_rects = self._get_screen_boundary_rects('none')
                visible_rects = self._select_screen_boundary_rects(screen_rects)
                self._draw_canvas_screen_path_line(
                    self.drag_start_pos,
                    (real_x, real_y),
                    color="#00FF00",
                    width=3,
                    tags="temp_drag_marker",
                    arrow=tk.LAST,
                    visible_rects=visible_rects,
                    screen_rects=screen_rects,
                )
            else:
                self.canvas.create_line(screen_press_x, screen_press_y, screen_release_x, screen_release_y,
                                       fill="#00FF00", width=3, arrow=tk.LAST, tags="temp_drag_marker")
            
            # Draw release point (hollow circle)
            self.canvas.create_oval(screen_release_x-r, screen_release_y-r, screen_release_x+r, screen_release_y+r,
                                   fill="", outline="#FF6666", width=3, tags="temp_drag_marker")
            self.canvas.create_oval(screen_release_x-2, screen_release_y-2, screen_release_x+2, screen_release_y+2,
                                   fill="#FF6666", outline="", tags="temp_drag_marker")
            self.canvas.create_text(screen_release_x+18, screen_release_y+18, text="RELEASE",
                                   fill="#FF8888", font=("Arial", 12, "bold"), tags="temp_drag_marker")
            
            # Update display to show the release
            self.update_idletasks()
            
            # NOW create the actions after brief delay
            self.save_history()
            
            press_x, press_y = self.drag_start_pos
            release_x, release_y = real_x, real_y
            
            # Get drag parameters from presets
            duration = self.preset_drag_duration.get()
            button = self.preset_drag_button.get()
            
            # Calculate timestamps using preset delay
            delay = self.preset_drag_delay.get()
            timestamp = self._preferred_insert_timestamp(delay, prefer_timeline_context=True)
            release_timestamp = timestamp + duration
            
            # Create click at press position
            new_click = Action('click', timestamp, x=press_x, y=press_y, button=button,
                              client_x=press_x, client_y=press_y)
            # Add intermediate move actions for smooth drag (auto/manual mode)
            new_actions = [new_click]
            steps = self._get_drag_steps(duration)
            interpolation_active_rect = getattr(self, 'drag_active_screen_rect', None)
            for i in range(1, steps):
                progress = i / steps
                intermediate_time = timestamp + (duration * progress)
                intermediate_x = int(press_x + (release_x - press_x) * progress)
                intermediate_y = int(press_y + (release_y - press_y) * progress)
                intermediate_x, intermediate_y, interpolation_active_rect = self._clamp_creation_point_to_screen(
                    intermediate_x,
                    intermediate_y,
                    preferred_rect=interpolation_active_rect,
                )
                
                move_action = Action('move', intermediate_time, x=intermediate_x, y=intermediate_y,
                                   client_x=intermediate_x, client_y=intermediate_y)
                new_actions.append(move_action)
            
            # Create release at final position
            new_release = Action('release', release_timestamp, x=release_x, y=release_y, button=button,
                                client_x=release_x, client_y=release_y)
            new_actions.append(new_release)
            
            # Insert together with the history entry so Undo/Save cannot run
            # before the drag exists. Only the marker removal is animated.
            self._finalize_inserted_actions(new_actions)

            def _clear_drag_marker():
                try:
                    if self.canvas.winfo_exists():
                        self.canvas.delete("temp_drag_marker")
                except (tk.TclError, AttributeError):
                    pass

            self.after(500, _clear_drag_marker)
            
            # Reset drag state
            self.drag_start_pos = None
            self.drag_active_screen_rect = None
            
            # Restore normal mode
            self.restore_default_canvas_primary_click_handler()

    def show_context_menu(self, event):
        menu = tk.Menu(self, tearoff=0, bg="#2a2a2a", fg="white",
                      activebackground="#3a3a3a", activeforeground="white")
        
        real_x = int((event.x - self.pan_x) / self.zoom)
        real_y = int((event.y - self.pan_y) / self.zoom)
        real_x, real_y, _active_rect = self._clamp_creation_point_to_screen(real_x, real_y)
        
        menu.add_command(label="Add Left Click", command=lambda: self.add_click_at(real_x, real_y, 'left'))
        menu.add_command(label="Add Right Click", command=lambda: self.add_click_at(real_x, real_y, 'right'))
        menu.add_command(label="Add Move", command=lambda: self.add_move_at(real_x, real_y))
        menu.add_command(label="Add Scroll", command=lambda: self.add_scroll_at(real_x, real_y))
        menu.add_command(label="Add Key Press", command=self.add_key_at_position)
        menu.add_command(label="Add Image Block (If)", command=self.add_image_click_mode)
        menu.add_separator()
        
        if self.selected_indices:
            menu.add_command(label="Delete Selected", command=self.delete_selected)
            menu.add_command(label="Copy", command=self.copy_selected)
            if len(self.selected_indices) == 1:
                menu.add_command(label="Duplicate", command=lambda: self.duplicate_action(self.selected_indices[0]))
                menu.add_separator()
                menu.add_command(label="⬆ Move Up", command=self.move_up)
                menu.add_command(label="⬇ Move Down", command=self.move_down)
        else:
            if self.clipboard:
                menu.add_command(label="Paste", command=self.paste)
            menu.add_command(label="↩ Undo", command=self.undo)
            menu.add_command(label="Clear All", command=self.clear_all)
        
        menu.add_separator()
        menu.add_command(label=self._format_menu_label(" Toggle Grid", "toggle_grid"), command=self.toggle_grid_command)
        menu.add_command(label=self._format_menu_label(" Toggle Snap", "toggle_snap"), command=self.toggle_snap_command)
        menu.add_command(label=self._format_menu_label(" Toggle Path", "toggle_path"), command=self.toggle_path_command)
        menu.add_command(label="Toggle Moves", command=lambda: (self.moves_var.set(not self.moves_var.get()), self.toggle_moves()))
        
        self._post_context_menu(menu, event.x_root, event.y_root)

    def move_up(self):
        if self.selected_indices and self.selected_indices[0] > 0:
            self.save_history()
            idx = self.selected_indices[0]
            self.actions[idx], self.actions[idx-1] = self.actions[idx-1], self.actions[idx]
            self.selected_indices = [idx-1]
            self.draw_path()
            self.show_properties(idx-1, reset_scroll=False)

    def move_down(self):
        if self.selected_indices and self.selected_indices[0] < len(self.actions) - 1:
            self.save_history()
            idx = self.selected_indices[0]
            self.actions[idx], self.actions[idx+1] = self.actions[idx+1], self.actions[idx]
            self.selected_indices = [idx+1]
            self.draw_path()
            self.show_properties(idx+1, reset_scroll=False)

    def add_click_at(self, x, y, button='left'):
        self.save_history()
        x, y, _active_rect = self._clamp_creation_point_to_screen(x, y)
        
        delay = self.preset_click_delay.get()
        hold = self.preset_click_hold.get()
        timestamp = self._preferred_insert_timestamp(delay, prefer_timeline_context=True)
        new_click = Action('click', timestamp, x=x, y=y, button=button, client_x=x, client_y=y)
        new_release = Action('release', timestamp + hold, x=x, y=y, button=button, client_x=x, client_y=y)

        self._finalize_inserted_actions([new_click, new_release])

    def add_key_mode(self):
        """Open unified key selection popup — supports adding MULTIPLE keys in sequence"""
        if self._active_tool_name() is not None:
            self.cancel_active_tool_mode()
        self._open_key_picker_popup(
            self.add_key_action,
            title="Add Key Press(es)",
            header_text="Add Key Press(es)",
            subtitle_text="Press keys or select from list — add multiple! ESC to close",
            idle_status_text="Waiting for keyboard input...",
            continue_status_text="Press another key or click below...",
            keep_open=True,
            done_button_text="Done",
        )

    # Map from display name → pynput key format for add_key_action
    _KEY_TO_PYNPUT = {
        'SPACE': 'Key.space', 'ENTER': 'Key.enter', 'TAB': 'Key.tab',
        'BACKSPACE': 'Key.backspace', 'DELETE': 'Key.delete', 'ESC': 'Key.esc',
        'SHIFT': 'Key.shift', 'CTRL': 'Key.ctrl', 'ALT': 'Key.alt',
        'CAPS': 'Key.caps_lock', 'NUMLOCK': 'Key.num_lock',
        'PAUSE': 'Key.pause', 'PRINT': 'Key.print_screen', 'SCROLL': 'Key.scroll_lock',
        'UP': 'Key.up', 'DOWN': 'Key.down', 'LEFT': 'Key.left', 'RIGHT': 'Key.right',
        'HOME': 'Key.home', 'END': 'Key.end',
        'PGUP': 'Key.page_up', 'PGDN': 'Key.page_down',
        'INSERT': 'Key.insert',
        'F1': 'Key.f1', 'F2': 'Key.f2', 'F3': 'Key.f3', 'F4': 'Key.f4',
        'F5': 'Key.f5', 'F6': 'Key.f6', 'F7': 'Key.f7', 'F8': 'Key.f8',
        'F9': 'Key.f9', 'F10': 'Key.f10', 'F11': 'Key.f11', 'F12': 'Key.f12',
        'F13': 'Key.f13', 'F14': 'Key.f14', 'F15': 'Key.f15', 'F16': 'Key.f16',
        'F17': 'Key.f17', 'F18': 'Key.f18', 'F19': 'Key.f19', 'F20': 'Key.f20',
        'F21': 'Key.f21', 'F22': 'Key.f22', 'F23': 'Key.f23', 'F24': 'Key.f24',
    }

    def add_key_action(self, key):
        """Add a key press action using presets"""
        self.save_history()
        
        delay = self.preset_key_delay.get()
        hold = self.preset_key_hold.get()
        timestamp = self._preferred_insert_timestamp(delay, prefer_timeline_context=True)
        
        # Convert display name to pynput format
        key_lower = self._display_key_to_storage_key(key)
        
        # Add press and release using preset hold duration
        new_press = Action('press', timestamp, key=key_lower)
        new_release = Action('key_release', timestamp + hold, key=key_lower)
        
        self._finalize_inserted_actions([new_press, new_release])

    def add_key_at_position(self):
        """Add key press from context menu"""
        self.add_key_mode()

    def add_scroll_at(self, x, y):
        """Add a scroll action at position"""
        self.save_history()
        x, y, _active_rect = self._clamp_creation_point_to_screen(x, y)
        delay = self.preset_scroll_delay.get() if hasattr(self, 'preset_scroll_delay') else 0.5
        scroll_amount = self.preset_scroll_amount.get() if hasattr(self, 'preset_scroll_amount') else -120
        timestamp = self._preferred_insert_timestamp(delay, prefer_timeline_context=True)
        new_scroll = Action('scroll', timestamp, x=x, y=y, dx=0, dy=scroll_amount)
        self._finalize_inserted_actions([new_scroll])

    def add_move_at(self, x, y):
        """Add a move action to path"""
        self.save_history()
        x, y, _active_rect = self._clamp_creation_point_to_screen(x, y)
        
        delay = self.preset_move_delay.get() if hasattr(self, 'preset_move_delay') else 0.1
        timestamp = self._preferred_insert_timestamp(delay, prefer_timeline_context=True)
        new_move = Action('move', timestamp, x=x, y=y)
        self._finalize_inserted_actions([new_move])
