"""Quick Drag system for VisualMacroMaker."""

import tkinter as tk

from core.action import Action
from editors.vmm_actions import clamp_creation_point_to_screen


class QuickDragMixin:
    """Mixin providing the Quick Drag workflow (Q→click→W→click)."""

    # Same clamp as regular action creation; kept under this name for callers.
    _clamp_quick_drag_point_to_screen = clamp_creation_point_to_screen

    def start_quick_drag(self):
        """Start Quick Drag mode: Q → click start position"""
        if self._active_tool_name() not in (None, "quick_drag", "quick_drag_start", "quick_drag_end"):
            self.cancel_active_tool_mode()

        if self.quick_drag_state == "idle":
            self.quick_drag_state = "awaiting_start"
            self.quick_drag_active_screen_rect = None
            
            def build(panel):
                tk.Label(panel, text="Quick Drag Started!",
                        fg="#a371f7", bg="#1a1a1a", font=("Arial", 14, "bold")).pack(pady=10)
                tk.Label(panel, text="Click anywhere for START position",
                        fg="#58a6ff", bg="#1a1a1a", font=("Arial", 11)).pack(pady=5)
                tk.Label(panel,
                        text=f"Then press {self._get_action_shortcut_hint('quick_drag_confirm', fallback='the confirm shortcut')} and click END position",
                        fg="#8b949e", bg="#1a1a1a", font=("Arial", 9)).pack(pady=5)
                tk.Label(panel,
                        text=f"Press {self._get_quick_drag_cancel_hint()} to cancel",
                        fg="#6e7681", bg="#1a1a1a", font=("Arial", 8, "italic")).pack(pady=5)

            self._render_properties_content(build, header_hint="Quick Drag awaiting start")
            
            # Bind canvas click for start position
            self.set_canvas_primary_click_handler(self._quick_drag_set_start, mode="quick_drag_start", cursor="crosshair")

    def _quick_drag_set_start(self, event):
        """Handle click for Quick Drag start position"""
        if self.quick_drag_state == "awaiting_start":
            # Get canvas coordinates
            canvas_x = self.canvas.canvasx(event.x)
            canvas_y = self.canvas.canvasy(event.y)
            
            # Convert to screen coordinates
            screen_x = int((canvas_x - self.pan_x) / self.zoom)
            screen_y = int((canvas_y - self.pan_y) / self.zoom)
            screen_x, screen_y, active_rect = self._clamp_quick_drag_point_to_screen(screen_x, screen_y)
            
            self.quick_drag_start_pos = (screen_x, screen_y)
            self.quick_drag_active_screen_rect = active_rect
            self.quick_drag_state = "awaiting_end"
            
            def build(panel):
                tk.Label(panel, text="Start Position Set!",
                        fg="#3fb950", bg="#1a1a1a", font=("Arial", 12, "bold")).pack(pady=10)
                tk.Label(panel, text=f"Start: ({screen_x}, {screen_y})",
                        fg="#c9d1d9", bg="#1a1a1a", font=("Arial", 10)).pack(pady=5)
                tk.Label(panel,
                        text=f"Now press {self._get_action_shortcut_hint('quick_drag_confirm', fallback='the confirm shortcut')} to confirm",
                        fg="#58a6ff", bg="#1a1a1a", font=("Arial", 11, "bold")).pack(pady=10)
                tk.Label(panel, text="Then click END position",
                        fg="#a371f7", bg="#1a1a1a", font=("Arial", 11)).pack(pady=5)

            self._render_properties_content(build, header_hint="Quick Drag awaiting confirmation")
            
            # Visual feedback on canvas
            self.draw_path()
            x_canvas = screen_x * self.zoom + self.pan_x
            y_canvas = screen_y * self.zoom + self.pan_y
            self.canvas.create_oval(x_canvas-8, y_canvas-8, x_canvas+8, y_canvas+8,
                                  fill="#a371f7", outline="#58a6ff", width=3,
                                  tags="quick_drag_preview")

    def confirm_quick_drag(self):
        """Confirm Quick Drag: W → ready for end click"""
        if self.quick_drag_state == "awaiting_end":
            def build(panel):
                tk.Label(panel, text="Quick Drag Confirmed!",
                        fg="#3fb950", bg="#1a1a1a", font=("Arial", 12, "bold")).pack(pady=10)
                tk.Label(panel, text=f"Start: {self.quick_drag_start_pos}",
                        fg="#8b949e", bg="#1a1a1a", font=("Arial", 9)).pack(pady=2)
                tk.Label(panel, text="Click anywhere for END position",
                        fg="#f85149", bg="#1a1a1a", font=("Arial", 11, "bold")).pack(pady=10)

            self._render_properties_content(build, header_hint="Quick Drag awaiting end")
            
            # Rebind canvas to set end position
            self.set_canvas_primary_click_handler(self._quick_drag_set_end, mode="quick_drag_end")

    def _quick_drag_set_end(self, event):
        """Handle click for Quick Drag end position and create the drag action"""
        if self.quick_drag_state == "awaiting_end" and self.quick_drag_start_pos:
            # Get canvas coordinates
            canvas_x = self.canvas.canvasx(event.x)
            canvas_y = self.canvas.canvasy(event.y)
            
            # Convert to screen coordinates
            screen_x = int((canvas_x - self.pan_x) / self.zoom)
            screen_y = int((canvas_y - self.pan_y) / self.zoom)
            screen_x, screen_y, _end_active_rect = self._clamp_quick_drag_point_to_screen(
                screen_x,
                screen_y,
                preferred_rect=getattr(self, 'quick_drag_active_screen_rect', None),
            )
            
            # Create drag action (click at start, release at end)
            self.save_history()
            
            start_x, start_y = self.quick_drag_start_pos
            delay = self.preset_drag_delay.get() if hasattr(self, 'preset_drag_delay') else 0.1
            start_timestamp = self._preferred_insert_timestamp(delay, prefer_timeline_context=True)
            release_timestamp = start_timestamp + self.quick_drag_duration

            # Create click action at start position
            click_action = Action('click', start_timestamp,
                                x=start_x, y=start_y,
                                button=self.quick_drag_button,
                                client_x=start_x, client_y=start_y,
                                window=0)

            new_actions = [click_action]
            steps = self._get_drag_steps(self.quick_drag_duration)
            interpolation_active_rect = getattr(self, 'quick_drag_active_screen_rect', None)
            for i in range(1, steps):
                progress = i / steps
                intermediate_time = start_timestamp + (self.quick_drag_duration * progress)
                intermediate_x = int(start_x + (screen_x - start_x) * progress)
                intermediate_y = int(start_y + (screen_y - start_y) * progress)
                intermediate_x, intermediate_y, interpolation_active_rect = self._clamp_quick_drag_point_to_screen(
                    intermediate_x,
                    intermediate_y,
                    preferred_rect=interpolation_active_rect,
                )
                new_actions.append(
                    Action('move', intermediate_time, x=intermediate_x, y=intermediate_y,
                           client_x=intermediate_x, client_y=intermediate_y)
                )

            # Create release action at end position
            release_action = Action('release', release_timestamp,
                                   x=screen_x, y=screen_y,
                                   button=self.quick_drag_button,
                                   client_x=screen_x, client_y=screen_y,
                                   window=0)
            new_actions.append(release_action)
            
            # Reset Quick Drag state
            self.quick_drag_state = "idle"
            self.quick_drag_start_pos = None
            self.quick_drag_active_screen_rect = None
            self.canvas.delete("quick_drag_preview")
            
            # Rebind normal canvas click
            self.restore_default_canvas_primary_click_handler()

            self._finalize_inserted_actions(new_actions)
            
            def build(panel):
                tk.Label(panel, text="Drag Action Created!",
                        fg="#3fb950", bg="#1a1a1a", font=("Arial", 14, "bold")).pack(pady=10)
                tk.Label(panel, text=f"Start: ({start_x}, {start_y})",
                        fg="#c9d1d9", bg="#1a1a1a", font=("Arial", 10)).pack(pady=2)
                tk.Label(panel, text=f"End: ({screen_x}, {screen_y})",
                        fg="#c9d1d9", bg="#1a1a1a", font=("Arial", 10)).pack(pady=2)
                tk.Label(panel, text=f"Duration: {self.quick_drag_duration}s",
                        fg="#8b949e", bg="#1a1a1a", font=("Arial", 9)).pack(pady=2)
                tk.Label(panel, text=f"Interpolations: {steps-1} moves",
                        fg="#8b949e", bg="#1a1a1a", font=("Arial", 9)).pack(pady=2)
                tk.Label(panel,
                        text=f"Press {self._get_action_shortcut_hint('quick_drag_start', fallback='the Quick Drag shortcut')} for another Quick Drag",
                        fg="#6e7681", bg="#1a1a1a", font=("Arial", 8, "italic")).pack(pady=10)

            self._render_properties_content(build, header_hint="Drag action created")

    def cancel_quick_drag(self):
        """Cancel Quick Drag mode"""
        if self.quick_drag_state != "idle":
            self.quick_drag_state = "idle"
            self.quick_drag_start_pos = None
            self.quick_drag_active_screen_rect = None
            self.canvas.delete("quick_drag_preview")
            
            # Rebind normal canvas click
            self.restore_default_canvas_primary_click_handler()
            
            def build(panel):
                tk.Label(panel, text="Quick Drag Cancelled",
                        fg="#f85149", bg="#1a1a1a", font=("Arial", 12, "bold")).pack(pady=20)
                tk.Label(panel,
                        text=f"Press {self._get_action_shortcut_hint('quick_drag_start', fallback='the Quick Drag shortcut')} to start again",
                        fg="#8b949e", bg="#1a1a1a", font=("Arial", 9)).pack(pady=5)

            self._render_properties_content(build, header_hint="Quick Drag cancelled")
