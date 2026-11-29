import tkinter as tk
import unittest

from editors.vmm_context_menu import ContextMenuMixin


class _Menu:
    def __init__(self, *, fail_to_post=False):
        self.bindings = {}
        self.fail_to_post = fail_to_post
        self.posted_at = None
        self.unposted = False
        self.destroyed = False
        self.grab_released = False

    def bind(self, sequence, callback, add=None):
        self.bindings[sequence] = callback

    def tk_popup(self, x, y):
        if self.fail_to_post:
            raise tk.TclError("cannot post")
        self.posted_at = (x, y)

    def unpost(self):
        self.unposted = True

    def grab_release(self):
        self.grab_released = True

    def destroy(self):
        self.destroyed = True


class _Editor(ContextMenuMixin):
    def __init__(self):
        self._grab = None

    def grab_current(self):
        return self._grab


class ContextMenuLifecycleTests(unittest.TestCase):
    def test_post_replaces_and_destroys_the_previous_menu(self):
        editor = _Editor()
        first = _Menu()
        second = _Menu()

        editor._post_context_menu(first, 10, 20)
        editor._grab = first
        editor._post_context_menu(second, 30, 40)

        self.assertTrue(first.unposted)
        self.assertTrue(first.grab_released)
        self.assertTrue(first.destroyed)
        self.assertIs(editor._active_context_menu, second)
        self.assertEqual(second.posted_at, (30, 40))

    def test_escape_dismisses_the_current_menu(self):
        editor = _Editor()
        menu = _Menu()
        editor._post_context_menu(menu, 5, 7)

        result = menu.bindings["<Escape>"](None)

        self.assertEqual(result, "break")
        self.assertTrue(menu.unposted)
        self.assertTrue(menu.destroyed)
        self.assertIsNone(editor._active_context_menu)

    def test_failed_post_clears_and_destroys_the_menu(self):
        editor = _Editor()
        menu = _Menu(fail_to_post=True)

        editor._post_context_menu(menu, 1, 2)

        self.assertTrue(menu.destroyed)
        self.assertIsNone(editor._active_context_menu)

    def test_stale_escape_callback_cannot_close_a_newer_menu(self):
        editor = _Editor()
        first = _Menu()
        second = _Menu()
        editor._post_context_menu(first, 1, 2)
        old_escape = first.bindings["<Escape>"]
        editor._post_context_menu(second, 3, 4)

        old_escape(None)

        self.assertFalse(second.destroyed)
        self.assertIs(editor._active_context_menu, second)


if __name__ == "__main__":
    unittest.main()
