"""Lifecycle helpers for transient VisualMacroMaker context menus."""

import tkinter as tk


class ContextMenuMixin:
    """Keep editor context menus mutually exclusive and dismissible."""

    def _dismiss_context_menu(self, expected_menu=None):
        menu = getattr(self, "_active_context_menu", None)
        if menu is None or (expected_menu is not None and menu is not expected_menu):
            return False

        # Clear the reference first so callbacks caused by unposting cannot
        # accidentally dismiss a newer menu.
        self._active_context_menu = None
        try:
            menu.unpost()
        except tk.TclError:
            pass
        try:
            if self.grab_current() == menu:
                menu.grab_release()
        except (tk.TclError, AttributeError):
            pass
        try:
            menu.destroy()
        except tk.TclError:
            pass
        return True

    def _post_context_menu(self, menu, x_root, y_root):
        """Replace any existing context menu, then post this one."""
        self._dismiss_context_menu()
        self._active_context_menu = menu

        def dismiss_from_escape(_event=None):
            self._dismiss_context_menu(menu)
            return "break"

        menu.bind("<Escape>", dismiss_from_escape, add="+")
        try:
            menu.tk_popup(x_root, y_root)
        except tk.TclError:
            self._dismiss_context_menu(menu)

