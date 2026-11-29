"""Renders the real Properties panel (hidden Tk window) for paths the fakes cannot cover."""

import os
import sys
import tkinter as tk
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.action import Action  # noqa: E402
from editors.vmm_properties import PropertiesMixin  # noqa: E402


class _Panel(PropertiesMixin):
    def __init__(self, root):
        self.props_frame = tk.Frame(root)
        self.props_canvas = self.props_frame
        self.actions = []
        self.selected_indices = []
        self.tracked = []
        self.assigned = []
        self.status_messages = []

    def _begin_properties_render(self):
        for child in self.props_frame.winfo_children():
            child.destroy()
        return self.props_frame, lambda reset_scroll=True: None, lambda: None

    def _track_document_change(self, callback):
        self.tracked.append(callback)
        return callback()

    def _assign_vision_if_block(self, if_index, branch, selected_indices):
        self.assigned.append((if_index, branch, list(selected_indices)))
        return False, "not assigned in this test"

    def show_status_message(self, message, level="info"):
        self.status_messages.append((level, message))

    # Only referenced as button commands by the ACTIONS section of the panel.
    delete_selected = duplicate_action = move_up = move_down = staticmethod(lambda *args, **kwargs: None)


class VisionIfSelectionPanelTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk is not available: {exc}")
        self.root.withdraw()

    def tearDown(self):
        self.root.destroy()

    def _buttons(self, panel):
        found = {}
        pending = list(panel.props_frame.winfo_children())
        while pending:
            widget = pending.pop()
            pending.extend(widget.winfo_children())
            if isinstance(widget, tk.Button):
                found[widget.cget("text")] = widget
        return found

    def test_vision_if_with_branch_actions_offers_assign_buttons(self):
        panel = _Panel(self.root)
        panel.actions = [
            Action('vision_if', 0.0, template_path='templates/template_001.png'),
            Action('click', 0.1, x=10, y=20, button='left'),
        ]
        panel.selected_indices = [0, 1]

        panel.show_properties(0)  # used to raise UnboundLocalError (tracked_command)

        buttons = self._buttons(panel)
        self.assertIn("Assign selection to THEN", buttons)
        self.assertIn("Assign selection to ELSE", buttons)
        buttons["Assign selection to ELSE"].invoke()
        self.assertEqual(len(panel.tracked), 1)
        self.assertEqual(panel.assigned, [(0, 'else', [0, 1])])

    def test_error_recovery_jump_offers_existing_labels_as_quick_buttons(self):
        panel = _Panel(self.root)
        panel.draw_path = lambda *args, **kwargs: None
        panel.refresh_properties_panel = lambda *args, **kwargs: None
        panel.actions = [
            Action('label', 0.0, label_name='retry'),
            Action('label', 0.0, label_name='give_up'),
            Action('image_click', 0.5, template_path='templates/template_001.png',
                   on_timeout='jump', timeout_label=''),
        ]
        panel.selected_indices = [2]

        self.assertEqual(panel._get_existing_labels(), ['retry', 'give_up'])
        panel.show_properties(2)

        buttons = self._buttons(panel)
        # The macro's labels must be one click away; the lookup used to be a
        # hasattr() on a method that did not exist, so no button was ever shown.
        self.assertIn("retry", buttons)
        self.assertIn("give_up", buttons)
        buttons["give_up"].invoke()
        self.assertEqual(panel.actions[2].data['timeout_label'], 'give_up')


if __name__ == "__main__":
    unittest.main()
