"""Preview mode and window capture for VisualMacroMaker."""
import tkinter as tk
from tkinter import messagebox
import logging

from utils.platform_utils import get_open_windows

logger = logging.getLogger(__name__)


class PreviewMixin:
    """Preview mode and window capture methods."""

    @staticmethod
    def _normalize_capture_rect(rect):
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            return None
        try:
            left, top, right, bottom = [int(value) for value in rect]
        except (TypeError, ValueError):
            return None
        if right <= left or bottom <= top:
            return None
        return left, top, right, bottom

    def _get_window_capture_rect(self, hwnd):
        """Geometry of a KWin window id (``hwnd`` is a string id on Linux)."""
        if not hwnd:
            return None
        try:
            from utils.platform_utils import get_window_rect
            return self._normalize_capture_rect(get_window_rect(hwnd))
        except Exception:
            return None

    def _set_canvas_background_mode(self, mode):
        if mode not in {'footage', 'preview', 'none'}:
            mode = 'none'
        self.canvas_background_mode = mode
        if hasattr(self, '_sync_background_mode_ui'):
            self._sync_background_mode_ui()

    def _sync_background_mode_ui(self):
        mode = getattr(self, '_resolve_canvas_background_mode', lambda: getattr(self, 'canvas_background_mode', 'none'))()
        self.canvas_background_mode = mode

        button = getattr(self, 'btn_background_mode', None)
        if button is not None:
            text = {
                'footage': 'BG: Footage',
                'preview': 'BG: Preview',
            }.get(mode, 'BG: None')

            state = 'normal'
            try:
                button.config(text=text, state=state)
            except Exception:
                pass

        opacity_frame = getattr(self, 'opacity_frame', None)
        if opacity_frame is not None:
            try:
                if mode == 'preview':
                    if not opacity_frame.winfo_ismapped():
                        opacity_frame.pack(side="left", padx=4, pady=2)
                else:
                    opacity_frame.pack_forget()
            except Exception:
                pass

        if hasattr(self, '_schedule_toolbar_reflow'):
            self._schedule_toolbar_reflow()

    def toggle_canvas_background_mode(self):
        """Switch between recording footage, captured preview screenshot, or none."""
        current_mode = getattr(self, '_resolve_canvas_background_mode', lambda: 'none')()
        has_footage = getattr(self, '_has_recording_footage', lambda: False)()
        has_preview = getattr(self, '_has_preview_background', lambda: False)()

        if current_mode == 'preview' and has_footage:
            self._set_canvas_background_mode('footage')
            self.draw_path()
            return

        if has_preview:
            if current_mode == 'preview' and not has_footage:
                self.toggle_preview_mode()
                return
            self._set_canvas_background_mode('preview')
            self.draw_path()
            return

        self.toggle_preview_mode()

    def toggle_preview_mode(self):
        """
        Toggle preview mode to show target window as canvas background.
        
        Features:
            - Raises the target window through the compositor and crops a
              desktop screenshot to its geometry
            - Displays as background with zoom/pan synchronization
            - Adjustable opacity via slider
            
        User Flow:
            1. Shows window selector dialog
            2. Captures selected window
            3. Displays with adjustable transparency
            4. Maintains sync with zoom/pan operations
            
        Error Handling:
            - Shows warning if capture fails (DRM protection, etc.)
            - Gracefully disables preview mode on errors
            - Continues normal editing workflow
        """
        current_mode = getattr(self, '_resolve_canvas_background_mode', lambda: 'none')()
        has_preview = getattr(self, '_has_preview_background', lambda: False)()

        if has_preview and current_mode != 'preview':
            self._set_canvas_background_mode('preview')
            self.title("Visual Macro Maker PRO v5.0 - PREVIEW MODE")
            self.draw_path()
            return

        turning_preview_on = not has_preview

        if turning_preview_on:
            self.preview_mode = True
            # Always show window selector for user to choose
            target_hwnd = self.show_window_selector()
            
            if target_hwnd:
                try:
                    self._last_capture_window_rect = self._get_window_capture_rect(target_hwnd)
                    # Capture window screenshot
                    screenshot = self.capture_window_screenshot(target_hwnd)
                    
                    if screenshot:
                        # Store screenshot and target
                        self.target_window = target_hwnd
                        self.target_screenshot = screenshot
                        self.target_preview_rect = (
                            getattr(self, '_last_capture_window_rect', None)
                            or self._get_window_capture_rect(target_hwnd)
                        )
                        self._set_canvas_background_mode('preview')
                        if getattr(self, 'view_toolbar_mode', 'preview') != 'preview' and hasattr(self, '_set_view_toolbar_mode'):
                            self._set_view_toolbar_mode('preview')
                        
                        # Update title
                        self.title("Visual Macro Maker - PREVIEW MODE")
                        
                        # Redraw with background
                        self.draw_path()
                    else:
                        messagebox.showwarning("Preview Failed",
                            "Could not capture window. Some apps (with DRM/protection) cannot be captured.",
                            parent=self)
                        self.preview_mode = False
                        self.target_preview_rect = None
                        self._set_canvas_background_mode('footage' if self._has_recording_footage() else 'none')
                    
                except Exception as e:
                    logger.warning(f"Preview mode error: {e}")
                    self.preview_mode = False
                    self.target_preview_rect = None
                    self._set_canvas_background_mode('footage' if self._has_recording_footage() else 'none')
            else:
                # No target found, disable preview
                self.preview_mode = False
                self.target_preview_rect = None
                self._set_canvas_background_mode('footage' if self._has_recording_footage() else 'none')
        else:
            # Exit preview mode
            # Update title
            self.title("Visual Macro Maker PRO v5.0 - Revamped Edition")
            
            # Clear background
            self.target_window = None
            self.target_screenshot = None
            self.target_preview_rect = None
            self.preview_mode = False
            self._set_canvas_background_mode('footage' if self._has_recording_footage() else 'none')
            
            # Redraw without background
            self.draw_path()
    
    def capture_window_screenshot(self, hwnd):
        """
        Capture a screenshot of a target window (KDE/Wayland).

        Wayland does not allow reading another application's window contents, so
        the window is raised through KWin and the desktop screenshot is cropped
        to its geometry.

        Args:
            hwnd (str): KWin window id of the target window

        Returns:
            PIL.Image on success, None if capture failed (window closed, blank image...)
        """
        if not hwnd:
            return None
        return self._capture_with_screenshot_crop(hwnd)

    def _capture_with_screenshot_crop(self, hwnd):
        """Raise the window through the compositor, take a desktop screenshot and crop it."""
        was_withdrawn = False
        try:
            import time as _time
            from linuxio import compositor, screen as _screen
            from utils.platform_utils import get_window_rect

            rect = get_window_rect(hwnd)
            capture_rect = self._normalize_capture_rect(rect)
            if capture_rect is None:
                return None

            try:
                self.withdraw()
                self.update_idletasks()
                was_withdrawn = True
            except Exception:
                pass

            bridge = compositor.get_bridge()
            if bridge is not None:
                try:
                    bridge.activate_window(hwnd)
                    _time.sleep(0.30)  # let the compositor repaint the raised window
                except Exception:
                    pass
            else:
                _time.sleep(0.15)

            img = _screen.grab(capture_rect)

            if not self._is_image_blank(img):
                self._last_capture_window_rect = capture_rect
                return img
            return None
        except Exception as exc:
            logger.warning("Window screenshot capture failed: %s", exc, exc_info=True)
            return None
        finally:
            if was_withdrawn:
                try:
                    self.deiconify()
                except Exception:
                    pass
            try:
                self.lift()
                self.focus_force()
            except Exception:
                pass

    def _is_image_blank(self, img):
        """Check if image is mostly black/blank (failed capture)"""
        try:
            # Convert to grayscale and sample pixels to check brightness
            # Uses PIL only (no numpy dependency)
            grayscale = img.convert('L')
            pixels = list(grayscale.getdata())
            if not pixels:
                return True
            # Sample every Nth pixel for performance on large images
            step = max(1, len(pixels) // 1000)
            sampled = pixels[::step]
            avg_brightness = sum(sampled) / len(sampled)
            # If average brightness is very low, likely a failed capture
            return avg_brightness < 10
        except Exception:
            # If analysis fails, assume image is okay
            return False
    
    def show_window_selector(self):
        """Show dialog to select target window with search"""
        
        windows = get_open_windows()
        if not windows:
            messagebox.showwarning("No Windows", "No target windows found. Preview mode disabled.", parent=self)
            return None
        
        # Create enhanced selection dialog
        dialog = tk.Toplevel(self)
        dialog.title("Select Target Window for Preview")
        dialog.geometry("600x450")
        dialog.configure(bg="#0d1117")
        dialog.transient(self)
        dialog.grab_set()
        
        # Title
        title_frame = tk.Frame(dialog, bg="#161b22", relief="ridge", bd=2)
        title_frame.pack(fill="x", padx=10, pady=10)
        
        tk.Label(title_frame, text="Select Window to Preview",
                fg="#58a6ff", bg="#161b22", font=("Noto Sans", 14, "bold")).pack(pady=8)
        tk.Label(title_frame, text="Choose the application window that will be displayed as background",
                fg="#8b949e", bg="#161b22", font=("Noto Sans", 9)).pack(pady=(0, 8))
        
        # Search box
        search_frame = tk.Frame(dialog, bg="#0d1117")
        search_frame.pack(fill="x", padx=10, pady=(5, 0))
        
        tk.Label(search_frame, text="Search:", fg="#c9d1d9", bg="#0d1117",
                font=("Noto Sans", 10)).pack(side="left", padx=(0, 5))
        
        search_var = tk.StringVar()
        search_entry = tk.Entry(search_frame, textvariable=search_var, bg="#21262d", fg="#c9d1d9",
                               font=("Noto Sans", 10), relief="flat", insertbackground="#c9d1d9")
        search_entry.pack(side="left", fill="x", expand=True, ipady=4)
        
        # Listbox with scrollbar
        list_frame = tk.Frame(dialog, bg="#0d1117")
        list_frame.pack(fill="both", expand=True, padx=10, pady=10)
        
        scrollbar = tk.Scrollbar(list_frame, bg="#30363d", troughcolor="#161b22")
        scrollbar.pack(side="right", fill="y")
        
        listbox = tk.Listbox(list_frame, bg="#161b22", fg="#c9d1d9",
                            font=("Noto Sans", 10), selectmode="single",
                            yscrollcommand=scrollbar.set, relief="flat",
                            highlightthickness=1, highlightbackground="#30363d",
                            selectbackground="#1f6feb", selectforeground="white")
        listbox.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=listbox.yview)
        
        # Store original windows list
        all_windows = windows.copy()
        selected_hwnd = [None]
        
        def update_list(filter_text=""):
            """Update listbox based on search filter"""
            listbox.delete(0, "end")
            filtered = []
            
            for hwnd, title in all_windows:
                if filter_text.lower() in title.lower():
                    filtered.append((hwnd, title))
                    listbox.insert("end", f"  {title}")
            
            return filtered
        
        # Initial population
        filtered_windows = update_list()
        
        def on_search(*args):
            """Filter windows as user types"""
            nonlocal filtered_windows
            filtered_windows = update_list(search_var.get())
        
        if hasattr(search_var, "trace_add"):
            search_var.trace_add("write", on_search)
        else:
            search_var.trace("w", on_search)
        
        def on_select():
            selection = listbox.curselection()
            if selection:
                selected_hwnd[0] = filtered_windows[selection[0]][0]
                dialog.destroy()
            else:
                messagebox.showinfo("No Selection", "Please select a window first.", parent=dialog)
        
        def on_double_click(event):
            """Select on double-click"""
            on_select()
        
        def on_cancel():
            dialog.destroy()
        
        listbox.bind("<Double-Button-1>", on_double_click)
        
        # Info label
        info_label = tk.Label(dialog, text=f"{len(windows)} windows available",
                             fg="#6e7681", bg="#0d1117", font=("Noto Sans", 8))
        info_label.pack(pady=(0, 5))
        
        # Buttons
        btn_frame = tk.Frame(dialog, bg="#0d1117")
        btn_frame.pack(pady=10)
        
        tk.Button(btn_frame, text="Select", command=on_select,
                 bg="#238636", fg="white", font=("Noto Sans", 10, "bold"),
                 relief="flat", cursor="hand2", width=12, height=1).pack(side="left", padx=5)
        tk.Button(btn_frame, text="Cancel", command=on_cancel,
                 bg="#6e7681", fg="white", font=("Noto Sans", 10),
                 relief="flat", cursor="hand2", width=12, height=1).pack(side="left", padx=5)
        
        # Focus search box
        search_entry.focus_set()
        
        # Bind Enter key to select
        dialog.bind("<Return>", lambda e: on_select())
        dialog.bind("<Escape>", lambda e: on_cancel())
        
        dialog.wait_window()
        return selected_hwnd[0]
    
    def update_opacity(self, value):
        """Update background image opacity in preview mode"""
        opacity = int(value) / 100.0
        self.preview_alpha = opacity
        self.opacity_label.config(text=f"α: {int(value)}%")
        # Redraw to update background opacity
        if getattr(self, '_resolve_canvas_background_mode', lambda: 'none')() == 'preview':
            self.draw_path()
