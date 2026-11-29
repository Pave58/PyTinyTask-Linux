"""Small Tk tooltip helper with explicit cancellation and window ownership."""

import tkinter as tk


class Tooltip:
    """A tooltip that cannot outlive its widget or its containing window."""

    def __init__(self, widget, text, *, delay=350, background="#21262d", foreground="#c9d1d9", font=None):
        self.widget = widget
        self.text = text
        self.delay = delay
        self.background = background
        self.foreground = foreground
        self.font = font
        self._timer = None
        self.window = None
        widget._codex_tooltip = self
        widget.bind("<Enter>", self._schedule, add="+")
        for sequence in ("<Leave>", "<ButtonPress>", "<FocusOut>", "<Unmap>", "<Destroy>"):
            widget.bind(sequence, self._dismiss, add="+")

    def set_text(self, text):
        self.text = text
        if self.window is not None:
            self._dismiss()

    def _schedule(self, event=None):
        self._dismiss()
        try:
            self._timer = self.widget.after(self.delay, self._show)
        except tk.TclError:
            self._timer = None

    def _show(self):
        self._timer = None
        try:
            if not self.widget.winfo_exists() or not self.text:
                return
            owner = self.widget.winfo_toplevel()
            window = tk.Toplevel(owner)
            self.window = window
            window.wm_overrideredirect(True)
            window.wm_attributes("-topmost", True)
            window.wm_geometry(f"+{self.widget.winfo_pointerx() + 12}+{self.widget.winfo_pointery() + 16}")
            options = {"text": self.text, "bg": self.background, "fg": self.foreground,
                       "relief": "solid", "borderwidth": 1, "padx": 8, "pady": 4}
            if self.font:
                options["font"] = self.font
            tk.Label(window, **options).pack()
            window.bind("<Escape>", self._dismiss, add="+")
            window.bind("<ButtonPress>", self._dismiss, add="+")
            window.bind("<Destroy>", self._window_destroyed, add="+")
        except tk.TclError:
            self.window = None

    def _window_destroyed(self, event=None):
        if event is None or event.widget is self.window:
            self.window = None

    def _dismiss(self, event=None):
        if self._timer is not None:
            try:
                self.widget.after_cancel(self._timer)
            except tk.TclError:
                pass
            self._timer = None
        window, self.window = self.window, None
        if window is not None:
            try:
                if window.winfo_exists():
                    window.destroy()
            except tk.TclError:
                pass

