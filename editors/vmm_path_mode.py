"""Path recording modes (follow cursor, point-to-point) for VisualMacroMaker."""

import tkinter as tk
import time
from tkinter import messagebox

from core.action import Action

try:
    from utils.platform_utils import clamp_point_to_monitor_rects
except Exception:
    def clamp_point_to_monitor_rects(x, y):
        return max(0, int(x)), max(0, int(y))


class PathModeMixin:
    """Mixin providing path recording modes: follow cursor and point-to-point."""

    def _clamp_path_point_to_screen(self, x, y):
        preferred_rect = getattr(self, 'path_active_screen_rect', None)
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
                self.path_active_screen_rect = active_rect or preferred_rect
                return clamped

        clamped = clamp_point_to_monitor_rects(x, y)
        return clamped

    def show_path_mode_menu(self):
        """Show popup menu to choose between Follow and Point-to-Point path modes"""
        menu = tk.Menu(self, tearoff=0, bg="#21262d", fg="#c9d1d9",
                      activebackground="#388bfd", activeforeground="white",
                      font=("Noto Sans", 10))
        
        menu.add_command(label="Follow Mode (track mouse)",
                        command=self.start_path_follow_mode)
        menu.add_command(label="Point-to-Point Mode (click points)",
                        command=self.start_path_point_mode)
        
        # Show menu at button position
        try:
            x = self.btn_add_path.winfo_rootx()
            y = self.btn_add_path.winfo_rooty() + self.btn_add_path.winfo_height()
            self._post_context_menu(menu, x, y)
        except (tk.TclError, AttributeError):
            # Fallback to mouse position if button not available
            self._post_context_menu(menu, self.winfo_pointerx(), self.winfo_pointery())

    def start_path_follow_mode(self):
        """Start Follow Mode: records mouse movement in real-time"""
        if getattr(self, "view_toolbar_mode", "preview") == "blocks" and hasattr(self, "_set_view_toolbar_mode"):
            self._set_view_toolbar_mode("preview")
        if self._active_tool_name() not in (None, "path_follow"):
            self.cancel_active_tool_mode()

        self.path_mode_active = True
        self.path_mode_type = "follow"
        self.path_points = []
        self.path_recording = False
        self.path_active_screen_rect = None
        self._path_track_after_id = None
        self._path_last_toggle_at = 0.0
        # Register Follow as the active tool so switching modes cancels its
        # pending after() callback instead of leaving it appending points.
        self._active_tool_mode_name = "path_follow"
        try:
            self.canvas.focus_set()
        except Exception:
            pass
        
        def build(panel):
            tk.Label(panel, text="Follow Mode Active",
                    fg="#3fb950", bg="#1a1a1a", font=("Arial", 14, "bold")).pack(pady=10)
            tk.Label(panel, text="Press SPACE to start recording",
                    fg="#58a6ff", bg="#1a1a1a", font=("Arial", 11)).pack(pady=5)
            tk.Button(panel, text="Start Recording (Space)", command=self.toggle_path_recording,
                     bg="#238636", fg="white", font=("Arial", 10, "bold"), relief="flat",
                     padx=12, pady=6, cursor="hand2").pack(pady=8)
            tk.Label(panel, text="Press SPACE again to stop",
                    fg="#8b949e", bg="#1a1a1a", font=("Arial", 9)).pack(pady=5)
            tk.Label(panel, text="Press ESC to cancel",
                    fg="#6e7681", bg="#1a1a1a", font=("Arial", 8, "italic")).pack(pady=5)

        self._render_properties_content(build, header_hint="Follow mouse path mode")

    def toggle_path_recording(self, event=None):
        """Toggle recording in Follow Mode"""
        if not self.path_mode_active or self.path_mode_type != "follow":
            return
        now = time.monotonic()
        if now - getattr(self, "_path_last_toggle_at", 0.0) < 0.2:
            return  # ignore key auto-repeat bounce
        self._path_last_toggle_at = now
        
        if not self.path_recording:
            # Start recording
            self.path_recording = True
            self.path_start_time = time.monotonic()
            self.path_points = []
            self.path_active_screen_rect = None
            try:
                self.canvas.focus_set()
            except Exception:
                pass
            
            def build(panel):
                tk.Label(panel, text="RECORDING PATH",
                        fg="#f85149", bg="#1a1a1a", font=("Arial", 14, "bold")).pack(pady=10)
                tk.Label(panel, text="Move your mouse...",
                        fg="#58a6ff", bg="#1a1a1a", font=("Arial", 11)).pack(pady=5)
                self._path_points_label = tk.Label(panel, text=f"Points: {len(self.path_points)}",
                        fg="#8b949e", bg="#1a1a1a", font=("Arial", 9))
                self._path_points_label.pack(pady=5)
                tk.Button(panel, text="Stop & Save Path (Space)", command=self.toggle_path_recording,
                         bg="#da3633", fg="white", font=("Arial", 10, "bold"), relief="flat",
                         padx=12, pady=6, cursor="hand2").pack(pady=8)
                tk.Label(panel, text="Press SPACE to stop",
                        fg="#6e7681", bg="#1a1a1a", font=("Arial", 9)).pack(pady=5)

            self._render_properties_content(build, header_hint="Recording mouse path")
            
            # Start tracking mouse
            self._path_track_after_id = self.after(25, self.track_mouse_path)
        else:
            # Stop recording and create actions
            self.path_recording = False
            after_id = getattr(self, "_path_track_after_id", None)
            if after_id is not None:
                try:
                    self.after_cancel(after_id)
                except Exception:
                    pass
                self._path_track_after_id = None
            self.finish_path_follow()

    def track_mouse_path(self):
        """Track mouse position in real-time for Follow Mode"""
        self._path_track_after_id = None
        if not self.path_recording:
            return
        
        # Use Tk/XWayland pointer coordinates in the same coordinate space as
        # canvas.winfo_rootx/y so Follow Mode tracks the canvas accurately on Wayland.
        canvas_x = self.canvas.winfo_pointerx() - self.canvas.winfo_rootx()
        canvas_y = self.canvas.winfo_pointery() - self.canvas.winfo_rooty()
        
        # Convert to real coordinates
        real_x = int((canvas_x - self.pan_x) / self.zoom)
        real_y = int((canvas_y - self.pan_y) / self.zoom)
        real_x, real_y = self._clamp_path_point_to_screen(real_x, real_y)
        
        # Record point with timestamp (deduplicate stationary samples)
        elapsed = time.monotonic() - self.path_start_time
        if not self.path_points or (self.path_points[-1][0], self.path_points[-1][1]) != (real_x, real_y):
            self.path_points.append((real_x, real_y, elapsed))
            screen_x = int(real_x * self.zoom + self.pan_x)
            screen_y = int(real_y * self.zoom + self.pan_y)
            self.canvas.create_oval(screen_x-2, screen_y-2, screen_x+2, screen_y+2,
                                   fill="#00FF00", outline="", tags="path_preview")
            lbl = getattr(self, "_path_points_label", None)
            if lbl is not None:
                try:
                    lbl.config(text=f"Points: {len(self.path_points)}")
                except (tk.TclError, AttributeError):
                    pass
        
        # Continue tracking at ~40 Hz
        if self.path_recording:
            self._path_track_after_id = self.after(25, self.track_mouse_path)

    def finish_path_follow(self):
        """Finish Follow Mode recording and create move actions"""
        if len(self.path_points) < 2:
            messagebox.showwarning("Path Too Short", "Record at least 2 points for a path.")
            self.cancel_path_mode()
            return
        
        self.save_history()
        
        path_delay = self.preset_path_delay.get() if hasattr(self, 'preset_path_delay') else 0.5
        base_time = (
            self._preferred_insert_timestamp(path_delay)
            if hasattr(self, '_preferred_insert_timestamp')
            else max((max(0.0, action.timestamp) for action in self.actions), default=0.0) + path_delay
        )
        
        # Create move actions from recorded points
        new_actions = []
        for _i, (x, y, elapsed) in enumerate(self.path_points):
            timestamp = base_time + elapsed
            move_action = Action('move', timestamp, x=x, y=y, client_x=x, client_y=y)
            new_actions.append(move_action)

        if hasattr(self, '_insert_actions_at_timestamp'):
            self._insert_actions_at_timestamp(new_actions)
        else:
            self.actions.extend(new_actions)
        
        # Clear temporary visuals
        self.canvas.delete("path_preview")
        
        # Reset mode
        self.path_mode_active = False
        self.path_mode_type = None
        self.path_recording = False
        self.path_active_screen_rect = None
        if hasattr(self, 'restore_default_canvas_primary_click_handler'):
            self.restore_default_canvas_primary_click_handler()
        
        # Update display
        self.draw_path()
        
        def build(panel):
            tk.Label(panel, text="Path Created!",
                    fg="#3fb950", bg="#1a1a1a", font=("Arial", 14, "bold")).pack(pady=10)
            tk.Label(panel, text=f"Added {len(self.path_points)} move points",
                    fg="#c9d1d9", bg="#1a1a1a", font=("Arial", 10)).pack(pady=5)

        self._render_properties_content(build, header_hint="Path created")

    def start_path_point_mode(self):
        """Start Point-to-Point Mode: click multiple points"""
        if getattr(self, "view_toolbar_mode", "preview") == "blocks" and hasattr(self, "_set_view_toolbar_mode"):
            self._set_view_toolbar_mode("preview")
        if self._active_tool_name() not in (None, "path_point"):
            self.cancel_active_tool_mode()

        self.path_mode_active = True
        self.path_mode_type = "point"
        self.path_points = []
        self.path_active_screen_rect = None
        try:
            self.canvas.focus_set()
        except Exception:
            pass
        
        def build(panel):
            tk.Label(panel, text="Point-to-Point Mode",
                    fg="#a371f7", bg="#1a1a1a", font=("Arial", 14, "bold")).pack(pady=10)
            tk.Label(panel, text="Click to add points to path",
                    fg="#58a6ff", bg="#1a1a1a", font=("Arial", 11)).pack(pady=5)

            self.path_counter_label = tk.Label(panel, text=f"Points: 0",
                    fg="#8b949e", bg="#1a1a1a", font=("Arial", 9))
            self.path_counter_label.pack(pady=5)

            tk.Label(panel, text="Press ENTER to finish\nPress ESC to cancel",
                    fg="#6e7681", bg="#1a1a1a", font=("Arial", 8, "italic"), justify="center").pack(pady=5)

        self._render_properties_content(build, header_hint="Point-to-point path mode")
        
        # Bind canvas clicks to add points
        self.set_canvas_primary_click_handler(self.add_path_point, mode="path_point", cursor="crosshair")

    def add_path_point(self, event):
        """Add a point to the path in Point-to-Point Mode"""
        if not self.path_mode_active or self.path_mode_type != "point":
            return
        
        # Calculate real coordinates
        if self.zoom == 0:  # Safety check
            self.zoom = 1.0
        real_x = int((event.x - self.pan_x) / self.zoom)
        real_y = int((event.y - self.pan_y) / self.zoom)
        real_x, real_y = self._clamp_path_point_to_screen(real_x, real_y)
        
        # Add point
        self.path_points.append((real_x, real_y))
        
        # Draw point in real-time
        screen_x = int(real_x * self.zoom + self.pan_x)
        screen_y = int(real_y * self.zoom + self.pan_y)
        r = 5
        self.canvas.create_oval(screen_x-r, screen_y-r, screen_x+r, screen_y+r,
                               fill="#a371f7", outline="white", width=2, tags="path_preview")
        self.canvas.create_text(screen_x, screen_y-15, text=f"#{len(self.path_points)}",
                               fill="yellow", font=("Arial", 10, "bold"), tags="path_preview")
        
        # Draw line from previous point
        if len(self.path_points) > 1:
            prev_x, prev_y = self.path_points[-2]
            prev_screen_x = int(prev_x * self.zoom + self.pan_x)
            prev_screen_y = int(prev_y * self.zoom + self.pan_y)
            if hasattr(self, '_draw_canvas_screen_path_line') and hasattr(self, '_get_screen_boundary_rects'):
                screen_rects = self._get_screen_boundary_rects('none')
                visible_rects = self._select_screen_boundary_rects(screen_rects)
                self._draw_canvas_screen_path_line(
                    (prev_x, prev_y),
                    (real_x, real_y),
                    color="#00FF00",
                    width=2,
                    tags="path_preview",
                    arrow=tk.LAST,
                    visible_rects=visible_rects,
                    screen_rects=screen_rects,
                )
            else:
                self.canvas.create_line(prev_screen_x, prev_screen_y, screen_x, screen_y,
                                       fill="#00FF00", width=2, arrow=tk.LAST, tags="path_preview")
        
        # Update UI counter using stored reference
        if hasattr(self, 'path_counter_label') and self.path_counter_label.winfo_exists():
            self.path_counter_label.config(text=f"Points: {len(self.path_points)}")

    def finish_path_point(self):
        """Finish Point-to-Point Mode and create move actions"""
        if len(self.path_points) < 2:
            messagebox.showwarning("Path Too Short", "Add at least 2 points for a path.")
            return
        
        self.save_history()
        
        path_delay = self.preset_path_delay.get() if hasattr(self, 'preset_path_delay') else 0.5
        base_time = (
            self._preferred_insert_timestamp(path_delay)
            if hasattr(self, '_preferred_insert_timestamp')
            else max((max(0.0, action.timestamp) for action in self.actions), default=0.0) + path_delay
        )
        
        # Calculate time intervals between points using preset
        time_per_point = self.preset_path_interval.get()
        
        # Create move actions from points
        new_actions = []
        for i, (x, y) in enumerate(self.path_points):
            timestamp = base_time + (i * time_per_point)
            move_action = Action('move', timestamp, x=x, y=y, client_x=x, client_y=y)
            new_actions.append(move_action)

        if hasattr(self, '_insert_actions_at_timestamp'):
            self._insert_actions_at_timestamp(new_actions)
        else:
            self.actions.extend(new_actions)
        
        # Clear temporary visuals
        self.canvas.delete("path_preview")
        
        # Reset mode
        self.path_mode_active = False
        self.path_mode_type = None
        self.path_active_screen_rect = None
        self.restore_default_canvas_primary_click_handler()
        
        # Update display
        self.draw_path()
        
        def build(panel):
            tk.Label(panel, text="Path Created!",
                    fg="#3fb950", bg="#1a1a1a", font=("Arial", 14, "bold")).pack(pady=10)
            tk.Label(panel, text=f"Added {len(self.path_points)} move points",
                    fg="#c9d1d9", bg="#1a1a1a", font=("Arial", 10)).pack(pady=5)

        self._render_properties_content(build, header_hint="Path created")

    def cancel_path_mode(self):
        """Cancel path recording mode"""
        # Clear temporary visuals
        self.canvas.delete("path_preview")
        
        # Reset state
        self.path_mode_active = False
        self.path_mode_type = None
        self.path_recording = False
        after_id = getattr(self, "_path_track_after_id", None)
        if after_id is not None:
            try:
                self.after_cancel(after_id)
            except Exception:
                pass
            self._path_track_after_id = None
        self.path_points = []
        self.path_active_screen_rect = None
        
        # Restore bindings
        self.restore_default_canvas_primary_click_handler()
        
        def build(panel):
            tk.Label(panel, text="Path Cancelled",
                    fg="#f85149", bg="#1a1a1a", font=("Arial", 12, "bold")).pack(pady=20)

        self._render_properties_content(build, header_hint="Path mode cancelled")
