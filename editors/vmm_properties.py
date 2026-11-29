"""Property panel rendering for VisualMacroMaker."""
import tkinter as tk
from tkinter import messagebox, filedialog, simpledialog
import logging
import math
import os

from core.action import Action, ALL_IMAGE_TYPES, ALL_VISION_TYPES
from utils.key_names import format_key_display

# Import ImageMatcher with graceful fallback
try:
    from core.image_matcher import (
        ImageMatcher,
        CV2_AVAILABLE as IMAGE_MATCHING_AVAILABLE,
        TEMPLATES_DIR,
        canonicalize_template_path,
        resolve_template_path,
    )
except ImportError:
    IMAGE_MATCHING_AVAILABLE = False
    ImageMatcher = None

logger = logging.getLogger(__name__)


def _load_template_preview(path):
    """Load a template thumbnail with Pillow, even if OpenCV is unavailable."""
    from PIL import Image
    resolved = resolve_template_path(path) if path else None
    return Image.open(resolved or path).convert('RGBA')


class PropertiesMixin:
    """Property panel rendering methods."""

    def _get_existing_labels(self):
        """Return the distinct ``label`` names defined in the macro, in order."""
        names = []
        for action in getattr(self, 'actions', None) or []:
            if action.type != 'label':
                continue
            name = str(action.data.get('label_name', '') or '').strip()
            if name and name not in names:
                names.append(name)
        return names

    def _assign_vision_if_block(self, if_index, branch, selected_indices):
        """Store a selected action set as one branch of a vision_if block."""
        if not (0 <= if_index < len(self.actions)) or self.actions[if_index].type != 'vision_if':
            return False, "Select one Vision If action together with its branch actions."
        indices = sorted({int(i) for i in selected_indices if 0 <= int(i) < len(self.actions) and int(i) != if_index})
        if not indices:
            return False, "Select at least one action for this branch."
        if any(i <= if_index for i in indices):
            return False, "Branch actions must appear after the Vision If action in the timeline."

        action = self.actions[if_index]
        start, end = indices[0], indices[-1]
        other = 'else' if branch == 'then' else 'then'
        other_start = action.data.get(f'{other}_block_start_index', -1)
        other_end = action.data.get(f'{other}_block_end_index', -1)
        if other_start >= 0 and other_end >= 0 and not (end < other_start or start > other_end):
            return False, f"The {branch.title()} and {other.title()} blocks cannot overlap."

        def reference(index):
            timestamp = float(self.actions[index].timestamp)
            duplicates = sum(float(item.timestamp) == timestamp for item in self.actions)
            return {'index': index, 'timestamp': timestamp if duplicates == 1 else None}

        start_reference = reference(start)
        end_reference = reference(end)
        action.data[f'{branch}_block_start_index'] = start
        action.data[f'{branch}_block_start_timestamp'] = start_reference['timestamp']
        action.data[f'{branch}_block_end_index'] = end
        action.data[f'{branch}_block_end_timestamp'] = end_reference['timestamp']
        selected = set(indices)
        action.data[f'{branch}_block_excluded'] = [reference(i) for i in range(start, end + 1) if i not in selected]
        return True, f"Assigned {len(indices)} action(s) to the {branch.title()} block."

    def _add_vision_if_match_click(self, if_index):
        if not (0 <= if_index < len(self.actions)) or self.actions[if_index].type != 'vision_if':
            return False, "Vision If action is no longer available."
        if_action = self.actions[if_index]
        if if_action.data.get('then_block_start_index', -1) >= 0:
            return False, "A Then block is already assigned. Add a click action and assign it with the block selection controls."
        if_conf = if_action.data.get('confidence', (if_action.data.get('target') or {}).get('confidence', 0.88))
        click_action = Action(
            'vision_click', float(if_action.timestamp),
            target_source='if_match', button='left', click_offset_x=0, click_offset_y=0,
            hold_duration=0.05, confidence=if_conf,
        )
        self.actions.insert(if_index + 1, click_action)
        new_if_index = if_index
        click_index = if_index + 1
        ok, message = self._assign_vision_if_block(new_if_index, 'then', [new_if_index, click_index])
        # Equal timestamps are common for immediate actions. Use the explicit
        # index reference for this just-inserted child so lookup does not tie
        # back to the IF action at the same timestamp.
        if_action.data['then_block_start_timestamp'] = None
        if_action.data['then_block_end_timestamp'] = None
        self.selected_indices = [new_if_index, click_index]
        self.draw_path()
        self.show_properties(click_index, reset_scroll=False)
        return ok, message

    def show_properties(self, idx, reset_scroll=True):
        """Roblox Studio-inspired Properties Panel - Clean, organized, professional"""
        if hasattr(self, '_sync_action_list_selection'):
            self._sync_action_list_selection()

        if hasattr(self, 'props_header_hint'):
            if len(getattr(self, 'selected_indices', [])) > 1:
                self.props_header_hint.configure(text=f"{len(self.selected_indices)} actions selected")
            else:
                self.props_header_hint.configure(text="Inspect and edit selected action")

        panel_frame, commit_props, abort_props = self._begin_properties_render()
        if panel_frame is None:
            return
        
        if idx < 0 or idx >= len(self.actions):
            abort_props()
            if hasattr(self, '_show_properties_placeholder'):
                self._show_properties_placeholder()
            return

        if hasattr(self, '_sanitize_action_timestamps'):
            self._sanitize_action_timestamps()
        
        action = self.actions[idx]
        panel_width = max(280, int(getattr(self, 'props_canvas', self).winfo_width() or 320))
        prop_label_width = 12 if panel_width >= 360 else 9
        info_wrap = max(220, panel_width - 36)
        
        # Colors & Styling (Roblox Studio-inspired dark theme)
        BG_SECTION = "#252526"
        BG_ROW_A = "#2d2d30"
        BG_ROW_B = "#333337"
        BG_INPUT = "#1e1e1e"
        
        # Text colors by type
        CLR_LABEL = "#9cdcfe"    # Property names (blue)
        CLR_VALUE = "#ce9178"    # String values (orange)
        CLR_NUM = "#b5cea8"      # Numbers (green)
        CLR_KEY = "#c586c0"      # Keys (purple)
        
        # Action type colors
        TYPE_COLORS = {
            'click': "#e06c75",
            'release': "#d19a66",
            'press': "#98c379",
            'key_release': "#56b6c2",
            'move': "#61afef",
            'mouse_delta': "#14b8a6",
            'image_click': "#f97316",
            'image_wait': "#eab308",
            'image_key': "#22c55e",
            'image_anchor': "#8b5cf6",
            'vision_click': "#f97316",
            'vision_wait': "#eab308",
            'vision_if': "#06b6d4",
            'vision_until': "#10b981",
            'vision_anchor': "#8b5cf6",
            'set_variable': "#ec4899",
            'increment_variable': "#f472b6",
            'label': "#f59e0b",
            'jump': "#3b82f6",
            'if_condition': "#10b981",
            'scroll': "#f59e0b",
        }
        type_color = TYPE_COLORS.get(action.type, "#888888")

        # Edits made through these record undo history (used by every section below).
        def tracked_entry_edit(callback, initial_value=""):
            last_submitted = {'value': str(initial_value)}

            def handler(raw_value):
                raw_value = str(raw_value)
                if raw_value == last_submitted['value']:
                    return
                last_submitted['value'] = raw_value
                self._track_document_change(lambda: callback(raw_value))
            return handler

        def tracked_command(callback):
            def handler():
                return self._track_document_change(callback)
            return handler
        
        # ═══════════════════════════════════════════════════════════════════════
        # MULTI-SELECTION MODE
        # ═══════════════════════════════════════════════════════════════════════
        if len(self.selected_indices) > 1:
            selected_vision_ifs = [i for i in self.selected_indices
                                   if 0 <= i < len(self.actions) and self.actions[i].type == 'vision_if']
            if len(selected_vision_ifs) == 1:
                if_index = selected_vision_ifs[0]
                selected_actions = [i for i in self.selected_indices if i != if_index]
                tk.Label(self.props_frame, text="Vision IF Block Contents",
                         fg="white", bg="#06b6d4", font=("Arial", 11, "bold"), pady=10).pack(fill="x")
                tk.Label(self.props_frame,
                         text="Keep the IF and its child actions selected. Assign the selection to Then or Else.",
                         fg="#c9d1d9", bg=BG_SECTION, font=("Arial", 9), wraplength=info_wrap,
                         justify="left").pack(fill="x", padx=10, pady=8)
                tk.Label(self.props_frame, text=f"Selected branch actions: {len(selected_actions)}",
                         fg="#b5cea8", bg=BG_SECTION, font=("Monospace", 9)).pack(anchor="w", padx=10, pady=3)
                def assign_branch(branch):
                    ok, message = self._assign_vision_if_block(if_index, branch, self.selected_indices)
                    if hasattr(self, 'show_status_message'):
                        self.show_status_message(message, level="success" if ok else "warning")
                    if ok:
                        self.draw_path()
                        self.show_properties(if_index, reset_scroll=False)
                button_frame = tk.Frame(self.props_frame, bg=BG_SECTION)
                button_frame.pack(fill="x", padx=10, pady=5)
                tk.Button(button_frame, text="Assign selection to THEN", command=tracked_command(lambda: assign_branch('then')),
                          bg="#238636", fg="white", relief="flat", cursor="hand2", pady=6).pack(fill="x", pady=2)
                tk.Button(button_frame, text="Assign selection to ELSE", command=tracked_command(lambda: assign_branch('else')),
                          bg="#a33b2f", fg="white", relief="flat", cursor="hand2", pady=6).pack(fill="x", pady=2)
                if self.actions[if_index].data.get('then_block_start_index', -1) < 0:
                    def add_match_click():
                        ok, message = self._add_vision_if_match_click(if_index)
                        if hasattr(self, 'show_status_message'):
                            self.show_status_message(message, level="success" if ok else "warning")
                    tk.Button(self.props_frame, text="Add click of the matched image to THEN",
                              command=tracked_command(add_match_click), bg="#f97316", fg="white",
                              relief="flat", cursor="hand2", pady=6).pack(fill="x", padx=10, pady=(4, 8))
                commit_props(reset_scroll=reset_scroll)
                return
            tk.Label(self.props_frame, text=f"{len(self.selected_indices)} Selected",
                    fg="white", bg="#007acc", font=("Arial", 11, "bold"),
                    pady=10).pack(fill="x")
            
            tk.Button(self.props_frame, text="Delete All Selected",
                     command=self.delete_selected, bg="#c42b1c", fg="white",
                     font=("Arial", 10, "bold"), pady=8).pack(fill="x", padx=10, pady=5)
            
            tk.Button(self.props_frame, text="Batch Edit",
                     command=self.show_batch_edit_panel, bg="#0078d4", fg="white",
                     font=("Arial", 10, "bold"), pady=8).pack(fill="x", padx=10, pady=5)
            commit_props(reset_scroll=reset_scroll)
            return
        
        # ═══════════════════════════════════════════════════════════════════════
        # HEADER
        # ═══════════════════════════════════════════════════════════════════════
        tk.Label(self.props_frame, text=action.type.upper(),
                fg="white", bg=type_color, font=("Arial", 12, "bold"),
                pady=10).pack(fill="x")
        
        # ═══════════════════════════════════════════════════════════════════════
        # HELPER: Property Row
        # ═══════════════════════════════════════════════════════════════════════
        self._prop_row_idx = 0
        
        def prop_row(label, value, color=CLR_VALUE, editable=False, on_edit=None):
            """Create a property row with label and value"""
            bg = BG_ROW_A if self._prop_row_idx % 2 == 0 else BG_ROW_B
            self._prop_row_idx += 1
            
            row = tk.Frame(self.props_frame, bg=bg)
            row.pack(fill="x", pady=1)
            
            tk.Label(row, text=label, fg=CLR_LABEL, bg=bg,
                    font=("Arial", 9), width=prop_label_width, anchor="w").pack(side="left", padx=5, pady=4)
            value_frame = tk.Frame(row, bg=bg)
            value_frame.pack(side="right", fill="x", expand=True, padx=5, pady=2)
            
            if editable and on_edit:
                entry = tk.Entry(value_frame, width=12, font=("Monospace", 9),
                               bg=BG_INPUT, fg=color, relief="flat",
                               insertbackground=color)
                entry.insert(0, str(value))
                entry.pack(fill="x")
                edit_handler = tracked_entry_edit(on_edit, str(value))
                def submit_entry(event=None, entry=entry, edit_handler=edit_handler):
                    edit_handler(entry.get())
                    if hasattr(self, '_unfocus_committed_entry'):
                        return self._unfocus_committed_entry(entry)
                    try:
                        entry.master.focus_set()
                    except tk.TclError:
                        pass
                    return "break"

                entry.bind("<Return>", submit_entry)
                entry.bind("<FocusOut>", lambda e: edit_handler(entry.get()))
            else:
                tk.Label(value_frame, text=str(value), fg=color, bg=bg,
                        font=("Monospace", 9), anchor="e", justify="right", wraplength=info_wrap).pack(anchor="e")

        def prop_dropdown(label, value, options, on_select):
            """Create a compact color-coded dropdown property row."""
            bg = BG_ROW_A if self._prop_row_idx % 2 == 0 else BG_ROW_B
            self._prop_row_idx += 1

            row = tk.Frame(self.props_frame, bg=bg)
            row.pack(fill="x", pady=1)

            tk.Label(row, text=label, fg=CLR_LABEL, bg=bg,
                    font=("Arial", 9), width=prop_label_width, anchor="w").pack(side="left", padx=5, pady=4)
            value_frame = tk.Frame(row, bg=bg)
            value_frame.pack(side="right", fill="x", expand=True, padx=5, pady=2)

            option_map = {opt_value: (opt_label, opt_color) for opt_value, opt_label, opt_color in options}
            btn = tk.Menubutton(
                value_frame,
                bg=BG_INPUT,
                fg=option_map.get(value, (value, CLR_VALUE))[1],
                activebackground="#2d333b",
                activeforeground="white",
                font=("Monospace", 9),
                relief="flat",
                cursor="hand2",
                anchor="e",
                padx=6,
                pady=2,
            )
            menu = tk.Menu(
                btn,
                tearoff=0,
                bg=BG_INPUT,
                fg="#c9d1d9",
                activebackground="#2d333b",
                activeforeground="white",
                borderwidth=0,
            )
            btn.configure(menu=menu)

            def set_dropdown_value(new_value):
                opt_label, opt_color = option_map.get(new_value, (new_value, CLR_VALUE))
                btn.configure(text=f"{opt_label} v", fg=opt_color)
                self._track_document_change(lambda: on_select(new_value))

            for opt_value, opt_label, opt_color in options:
                menu.add_command(
                    label=opt_label,
                    foreground=opt_color,
                    activeforeground=opt_color,
                    command=lambda new_value=opt_value: set_dropdown_value(new_value),
                )

            current_label, current_color = option_map.get(value, (value, CLR_VALUE))
            btn.configure(text=f"{current_label} v", fg=current_color)
            btn.pack(fill="x")

        vision_condition_options = [
            ('visible', 'Visible', '#22c55e'),
            ('hidden', 'Hidden', '#ef4444'),
        ]
        
        def section_header(title):
            """Create a section header"""
            tk.Label(self.props_frame, text=f"{title}",
                    fg="#888888", bg=BG_SECTION, font=("Arial", 8, "bold"),
                    anchor="w", pady=4).pack(fill="x", pady=(8, 2))

        advanced_flow_types = {'set_variable', 'increment_variable', 'label', 'jump', 'if_condition'}
        if action.type in advanced_flow_types:
            section_header("ADVANCED FLOW ACTION")
            prop_row("Type", action.type, type_color)
            tk.Label(
                self.props_frame,
                text="This action type is still supported for compatibility, but it is hidden from the normal editing workflow.",
                fg="#6e7681",
                bg=BG_SECTION,
                font=("Arial", 8),
                wraplength=info_wrap,
                justify="left",
            ).pack(fill="x", padx=10, pady=6)
            commit_props(reset_scroll=reset_scroll)
            return
        
        # ═══════════════════════════════════════════════════════════════════════
        # IDENTITY SECTION
        # ═══════════════════════════════════════════════════════════════════════
        section_header("IDENTITY")
        prop_row("Type", action.type.upper(), type_color)
        
        # ═══════════════════════════════════════════════════════════════════════
        # POSITION SECTION (if applicable)
        # ═══════════════════════════════════════════════════════════════════════
        if 'x' in action.data and 'y' in action.data:
            section_header("POSITION")
            
            def update_x(val):
                try:
                    action.data['x'] = int(val)
                    if 'client_x' in action.data:
                        action.data['client_x'] = int(val)
                    self.draw_path()
                except Exception: pass
            
            def update_y(val):
                try:
                    action.data['y'] = int(val)
                    if 'client_y' in action.data:
                        action.data['client_y'] = int(val)
                    self.draw_path()
                except Exception: pass
            
            prop_row("X", action.data['x'], CLR_NUM, editable=True, on_edit=update_x)
            prop_row("Y", action.data['y'], CLR_NUM, editable=True, on_edit=update_y)
        
        # ═══════════════════════════════════════════════════════════════════════
        # MOUSE BUTTON SECTION (if applicable)
        # ═══════════════════════════════════════════════════════════════════════
        if 'button' in action.data:
            section_header("MOUSE")
            
            btn_colors = {"left": "#e06c75", "right": "#61afef", "middle": "#c678dd"}
            current_btn = action.data['button']
            
            btn_frame = tk.Frame(self.props_frame, bg=BG_ROW_A)
            btn_frame.pack(fill="x", pady=1)
            
            tk.Label(btn_frame, text="Button", fg=CLR_LABEL, bg=BG_ROW_A,
                    font=("Arial", 9), width=10, anchor="w").pack(side="left", padx=5, pady=4)
            
            btn_container = tk.Frame(btn_frame, bg=BG_ROW_A)
            btn_container.pack(side="right", padx=5, pady=2)
            button_widgets = {}

            def refresh_button_styles():
                selected_button = action.data.get('button', current_btn)
                for name, widget in button_widgets.items():
                    is_widget_selected = name == selected_button
                    widget.configure(
                        bg=btn_colors[name] if is_widget_selected else BG_INPUT,
                        fg="white" if is_widget_selected else "#666666",
                    )
            
            for btn_name in ['left', 'right', 'middle']:
                is_selected = btn_name == current_btn
                bg_color = btn_colors[btn_name] if is_selected else BG_INPUT
                fg_color = "white" if is_selected else "#666666"
                
                def make_handler(b):
                    def handler():
                        if action.data.get('button') == b:
                            return
                        old_button = action.data.get('button', 'left')
                        linked_release_idx = None
                        if hasattr(self, 'find_action_pairs'):
                            try:
                                pairs = self.find_action_pairs()
                                if action.type == 'release':
                                    # find_action_pairs() maps click -> release;
                                    # for a release, look up its own click partner.
                                    linked_release_idx = next(
                                        (press_idx for press_idx, release_idx in pairs.items()
                                         if release_idx == idx),
                                        None,
                                    )
                                else:
                                    linked_release_idx = pairs.get(idx)
                            except Exception:
                                linked_release_idx = None
                        partner_type = 'click' if action.type == 'release' else 'release'
                        action.data['button'] = b
                        if (linked_release_idx is not None
                                and 0 <= linked_release_idx < len(self.actions)
                                and self.actions[linked_release_idx].type == partner_type):
                            self.actions[linked_release_idx].data['button'] = b
                        elif linked_release_idx is None and action.type == 'click':
                            for i in range(idx + 1, len(self.actions)):
                                candidate = self.actions[i]
                                if (candidate.type == 'release'
                                        and candidate.data.get('button', 'left') == old_button):
                                    candidate.data['button'] = b
                                    break
                        self.draw_path()
                        refresh_button_styles()
                    return handler
                
                btn = tk.Button(btn_container, text=btn_name[0].upper(), width=3,
                               bg=bg_color, fg=fg_color, font=("Arial", 8, "bold"),
                               relief="flat", cursor="hand2", command=tracked_command(make_handler(btn_name)))
                btn.pack(side="left", padx=1)
                button_widgets[btn_name] = btn
        
        # ═══════════════════════════════════════════════════════════════════════
        # KEYBOARD SECTION (if applicable)
        # ═══════════════════════════════════════════════════════════════════════
        if action.type in ['press', 'key_release']:
            section_header("KEYBOARD")
            
            current_key = format_key_display(action.data)
            prop_row("Key", current_key, CLR_KEY)

            selector_frame = tk.Frame(self.props_frame, bg=BG_SECTION)
            selector_frame.pack(fill="x", pady=2)

            tk.Label(
                selector_frame,
                text="Open full key picker used by Add Key",
                fg="#8b949e",
                bg=BG_SECTION,
                font=("Arial", 8),
            ).pack(anchor="w", padx=10, pady=(6, 2))

            def open_key_picker():
                def apply_selected_key(selected_key):
                    def apply_change():
                        self._apply_key_to_action_pair(idx, selected_key)
                        self.draw_path()
                        self.show_properties(idx, reset_scroll=False)
                    self._track_document_change(apply_change)

                self._open_key_picker_popup(
                    apply_selected_key,
                    title="Change Key",
                    header_text="Change Key",
                    subtitle_text="Press a key or choose from list to replace current key",
                    idle_status_text="Waiting for key selection...",
                    continue_status_text="Waiting for key selection...",
                    keep_open=False,
                    done_button_text="Cancel",
                )

            tk.Button(
                selector_frame,
                text=f"Change Key ({current_key.upper()})",
                bg=CLR_KEY,
                fg="white",
                font=("Arial", 9, "bold"),
                relief="flat",
                cursor="hand2",
                padx=10,
                pady=6,
                command=open_key_picker,
            ).pack(fill="x", padx=10, pady=(0, 8))
        
        # ═══════════════════════════════════════════════════════════════════════
        # MOUSE DELTA SECTION (Game Mode raw input)
        # ═══════════════════════════════════════════════════════════════════════
        if action.type == 'mouse_delta':
            section_header("MOUSE DELTA")
            
            def update_dx(val):
                try:
                    action.data['dx'] = int(val)
                    self.draw_path()
                except Exception: pass
            
            def update_dy(val):
                try:
                    action.data['dy'] = int(val)
                    self.draw_path()
                except Exception: pass
            
            prop_row("dx", action.data.get('dx', 0), CLR_NUM, editable=True, on_edit=update_dx)
            prop_row("dy", action.data.get('dy', 0), CLR_NUM, editable=True, on_edit=update_dy)
            prop_row("Info", "Relative mouse movement", "#8b949e")
        
        # ═══════════════════════════════════════════════════════════════════════
        # SCROLL SECTION
        # ═══════════════════════════════════════════════════════════════════════
        if action.type == 'scroll':
            section_header("SCROLL")
            
            def update_scroll_dx(val):
                try:
                    action.data['dx'] = int(val)
                    self.draw_path()
                except Exception: pass
            
            def update_scroll_dy(val):
                try:
                    action.data['dy'] = int(val)
                    self.draw_path()
                except Exception: pass
            
            prop_row("dx", action.data.get('dx', 0), CLR_NUM, editable=True, on_edit=update_scroll_dx)
            prop_row("dy", action.data.get('dy', 0), CLR_NUM, editable=True, on_edit=update_scroll_dy)
        
        # ═══════════════════════════════════════════════════════════════════════
        # IMAGE CLICK SECTION (if applicable)
        # ═══════════════════════════════════════════════════════════════════════
        if action.type in ALL_VISION_TYPES:
            VISION_TYPE_LABELS = {
                'vision_click': "VISION CLICK",
                'vision_wait': "VISION WAIT",
                'vision_if': "VISION IF",
                'vision_until': "VISION UNTIL",
                'vision_anchor': "VISION ANCHOR",
            }
            section_header(VISION_TYPE_LABELS.get(action.type, "VISION"))

            def change_vision_type(value):
                action.type = value
                action.data.setdefault('target', {})
                self.draw_path()
                self.show_properties(idx, reset_scroll=False)
            prop_dropdown("Type", action.type, [
                ('vision_click', 'Click', '#f97316'), ('vision_wait', 'Wait', '#eab308'),
                ('vision_if', 'If', '#06b6d4'), ('vision_until', 'Until', '#10b981'),
                ('vision_anchor', 'Anchor', '#8b5cf6'),
            ], change_vision_type)

            if action.type == 'vision_click':
                prop_dropdown("Target source", action.data.get('target_source', 'search'), [
                    ('search', 'Search for template', '#f97316'),
                    ('if_match', 'Use enclosing IF match', '#22c55e'),
                ], lambda value: (action.data.__setitem__('target_source', value),
                                  self.draw_path(), self.show_properties(idx, reset_scroll=False)))
                if action.data.get('target_source') == 'if_match':
                    tk.Label(self.props_frame,
                             text="Uses the image found by the enclosing Vision If block; no duplicate image search is needed.",
                             fg="#22c55e", bg=BG_SECTION, font=("Arial", 8),
                             wraplength=info_wrap, justify="left").pack(fill="x", padx=10, pady=3)

            target = action.data.get('target') if isinstance(action.data.get('target'), dict) else {}
            if action.type == 'vision_if':
                vision_targets = action.data.get('image_targets')
                if not isinstance(vision_targets, list) or not vision_targets:
                    vision_targets = [dict(target)] if target.get('template_path') else []
                action.data['image_targets'] = vision_targets
                if vision_targets:
                    target = vision_targets[0]

                def sync_vision_targets():
                    action.data['image_targets'] = vision_targets
                    if vision_targets:
                        action.data['target'] = dict(vision_targets[0])
                        action.data['template_path'] = vision_targets[0].get('template_path', '')
                        action.data['confidence'] = vision_targets[0].get('confidence', 0.88)
                        action.data['search_region'] = vision_targets[0].get('search_region')

                def refresh_vision_targets():
                    sync_vision_targets()
                    self.draw_path()
                    self.show_properties(idx, reset_scroll=False)

                section_header("IMAGE CONDITION LOGIC")
                prop_dropdown("Match", action.data.get('image_logic', 'any'), [
                    ('any', 'Any image (OR)', '#f97316'),
                    ('all', 'All images (AND)', '#f97316'),
                ], lambda value: (action.data.__setitem__('image_logic', value), refresh_vision_targets()))
                for target_index, image_target in enumerate(vision_targets):
                    path = image_target.get('template_path', '') if isinstance(image_target, dict) else ''
                    row = tk.Frame(self.props_frame, bg=BG_ROW_B)
                    row.pack(fill="x", padx=6, pady=2)
                    tk.Label(row, text=f"Image {target_index + 1}: {os.path.basename(path) or 'None'}",
                             fg="#f97316", bg=BG_ROW_B, font=("Arial", 8), anchor="w").pack(side="left", fill="x", expand=True, padx=5, pady=4)
                    if len(vision_targets) > 1:
                        def remove_vision_target(image_target=image_target):
                            if image_target in vision_targets and len(vision_targets) > 1:
                                vision_targets.remove(image_target)
                            refresh_vision_targets()
                        tk.Button(row, text="Remove", command=tracked_command(remove_vision_target),
                                  bg="#5b2525", fg="white", relief="flat", cursor="hand2").pack(side="right", padx=3)
                    def update_target_confidence(value, image_target=image_target):
                        try:
                            image_target['confidence'] = max(0.0, min(1.0, float(value)))
                            refresh_vision_targets()
                        except (ValueError, TypeError):
                            pass
                    prop_row(f"Image {target_index + 1} confidence",
                             f"{float(image_target.get('confidence', 0.88)):.2f}", CLR_NUM,
                             editable=True, on_edit=update_target_confidence)

                def add_vision_target():
                    path = filedialog.askopenfilename(
                        parent=self, title="Add Image Condition",
                        filetypes=[("Image files", "*.png *.jpg *.jpeg *.bmp"), ("All files", "*.*")],
                        initialdir=TEMPLATES_DIR,
                    )
                    if path:
                        vision_targets.append({
                            **dict(target),
                            'template_path': canonicalize_template_path(path),
                            'confidence': 0.88,
                        })
                        refresh_vision_targets()
                tk.Button(self.props_frame, text="Add Image…", command=tracked_command(add_vision_target),
                          bg="#21262d", fg="#f97316", font=("Noto Sans", 8),
                          relief="flat", cursor="hand2", padx=8, pady=3).pack(fill="x", padx=10, pady=2)
                if not vision_targets:
                    tk.Label(self.props_frame, text="Choose a template below, then add more images here.",
                             fg="#8b949e", bg=BG_SECTION, font=("Arial", 8)).pack(anchor="w", padx=10, pady=3)
            template_path = target.get('template_path', action.data.get('template_path', ''))
            template_name = os.path.basename(template_path) if template_path else 'None'
            prop_row("Template", template_name, "#f97316")
            def browse_vision_template():
                path = filedialog.askopenfilename(
                    parent=self, title="Select Template Image",
                    filetypes=[("Image files", "*.png *.jpg *.jpeg *.bmp"), ("All files", "*.*")],
                    initialdir=TEMPLATES_DIR,
                )
                if path:
                    canonical = canonicalize_template_path(path)
                    action.data['template_path'] = canonical
                    target['template_path'] = canonical
                    action.data.setdefault('target', {})['template_path'] = canonical
                    self.draw_path()
                    self.show_properties(idx, reset_scroll=False)
            tk.Button(self.props_frame, text="Choose / Replace Template…", command=tracked_command(browse_vision_template),
                      bg="#21262d", fg="#f97316", font=("Noto Sans", 8),
                      relief="flat", cursor="hand2", padx=8, pady=3).pack(fill="x", padx=10, pady=2)
            if template_path and action.data.get('target_source') != 'if_match':
                try:
                    preview = _load_template_preview(template_path)
                    if preview:
                        from PIL import ImageTk
                        source_w, source_h = preview.size
                        scale = min(220 / max(1, source_w), 140 / max(1, source_h), 1.0)
                        preview = preview.resize((max(1, int(source_w * scale)), max(1, int(source_h * scale))))
                        photo = ImageTk.PhotoImage(preview)
                        canvas = tk.Canvas(self.props_frame, width=preview.width, height=preview.height,
                                           bg="#1a1a1a", highlightthickness=0,
                                           cursor="crosshair" if action.type == 'vision_click' else "arrow")
                        canvas.pack(pady=4)
                        canvas.create_image(0, 0, image=photo, anchor="nw")
                        canvas.image = photo
                        if action.type == 'vision_click':
                            px = preview.width / 2 + int(action.data.get('click_offset_x', 0) or 0) * scale
                            py = preview.height / 2 + int(action.data.get('click_offset_y', 0) or 0) * scale
                            canvas.create_line(px - 7, py, px + 7, py, fill="#ff3b30", width=2)
                            canvas.create_line(px, py - 7, px, py + 7, fill="#ff3b30", width=2)
                            def set_vision_click_point(event):
                                action.data['click_offset_x'] = int(round((event.x - preview.width / 2) / scale))
                                action.data['click_offset_y'] = int(round((event.y - preview.height / 2) / scale))
                                self.draw_path()
                                self.show_properties(idx, reset_scroll=False)
                            canvas.bind("<Button-1>", set_vision_click_point)
                except Exception:
                    pass

            action.data['method'] = 'template'
            target['method'] = 'template'

            confidence = target.get('confidence', action.data.get('confidence', 0.88))
            def update_vision_confidence(val):
                try:
                    conf_val = max(0.0, min(1.0, float(val)))
                    action.data['confidence'] = conf_val
                    target['confidence'] = conf_val
                    action.data.setdefault('target', {})['confidence'] = conf_val
                    self.draw_path()
                except Exception:
                    pass
            prop_row("Confidence", f"{float(confidence):.2f}", "#b5cea8", editable=True, on_edit=update_vision_confidence)

            scale_range = target.get('scale_range', action.data.get('scale_range', [1.0, 1.0]))
            def update_vision_scale_range(value):
                try:
                    low, high = [max(0.2, min(3.0, float(part.strip()))) for part in value.split(',')]
                    action.data['scale_range'] = [min(low, high), max(low, high)]
                    action.data.setdefault('target', {})['scale_range'] = action.data['scale_range']
                    target['scale_range'] = action.data['scale_range']
                    self.draw_path()
                except (ValueError, TypeError):
                    pass
            prop_row("Scale range", f"{scale_range[0]:.2f}, {scale_range[1]:.2f}",
                     "#b5cea8", editable=True, on_edit=update_vision_scale_range)
            def update_vision_scale_steps(value):
                try:
                    steps = max(1, min(9, int(value)))
                    action.data['scale_steps'] = steps
                    action.data.setdefault('target', {})['scale_steps'] = steps
                    target['scale_steps'] = steps
                    self.draw_path()
                except (ValueError, TypeError):
                    pass
            prop_row("Scale steps", str(target.get('scale_steps', action.data.get('scale_steps', 1))),
                     "#b5cea8", editable=True, on_edit=update_vision_scale_steps)
            def toggle_vision_edges():
                enabled = not bool(action.data.get('use_edges', False))
                action.data['use_edges'] = enabled
                action.data.setdefault('target', {})['use_edges'] = enabled
                self.draw_path()
                self.show_properties(idx, reset_scroll=False)
            prop_row("Edge matching", "On" if action.data.get('use_edges', False) else "Off", "#b5cea8")
            tk.Button(self.props_frame, text="Toggle Edge Matching", command=tracked_command(toggle_vision_edges),
                      bg="#21262d", fg="#b5cea8", font=("Noto Sans", 8),
                      relief="flat", cursor="hand2", padx=8, pady=3).pack(fill="x", padx=10, pady=2)

            condition = action.data.get('condition', 'visible')
            def update_condition(val):
                cleaned = str(val or '').strip().lower()
                if cleaned in {'visible', 'hidden'}:
                    action.data['condition'] = cleaned
                    self.draw_path()
            prop_dropdown("Condition", condition, vision_condition_options, update_condition)

            timeout = action.data.get('timeout', 0.0)
            def update_vision_timeout(val):
                try:
                    action.data['timeout'] = max(0.0, float(val))
                    self.draw_path()
                except Exception:
                    pass
            if not (action.type == 'vision_click' and action.data.get('repeat_on_appearance', False)):
                prop_row("Timeout", f"{float(timeout):.1f}", "#b5cea8", editable=True, on_edit=update_vision_timeout)

            sr = target.get('search_region', action.data.get('search_region', None))
            sr_text = f"({sr[0]},{sr[1]},{sr[2]},{sr[3]})" if sr else "Full Screen"
            prop_row("Search", sr_text, "#9cdcfe")
            def edit_vision_search_region():
                current = ', '.join(str(v) for v in sr) if sr else ''
                answer = simpledialog.askstring(
                    "Image Search Region", "Enter left, top, right, bottom screen coordinates.\nLeave empty to search the full screen.",
                    initialvalue=current, parent=self,
                )
                if answer is None:
                    return
                try:
                    values = [int(part.strip()) for part in answer.split(',')] if answer.strip() else []
                    if not values:
                        region = None
                    elif len(values) == 4 and values[2] > values[0] and values[3] > values[1]:
                        region = values
                    else:
                        raise ValueError
                    action.data['search_region'] = region
                    target['search_region'] = region
                    action.data.setdefault('target', {})['search_region'] = region
                    self.draw_path()
                    self.show_properties(idx, reset_scroll=False)
                except ValueError:
                    messagebox.showerror("Invalid Region", "Use four integers: left, top, right, bottom.", parent=self)
            tk.Button(self.props_frame, text="Set / Clear Search Region…", command=tracked_command(edit_vision_search_region),
                      bg="#21262d", fg="#9cdcfe", font=("Noto Sans", 8),
                      relief="flat", cursor="hand2", padx=8, pady=3).pack(fill="x", padx=10, pady=2)

            if action.type in {'vision_if', 'vision_until'}:
                def update_repeat_limit(val):
                    try:
                        action.data['repeat_limit'] = max(1, int(val))
                        self.draw_path()
                    except Exception:
                        pass
                prop_row("Repeat Limit", str(action.data.get('repeat_limit', 1)), "#b5cea8", editable=True, on_edit=update_repeat_limit)

            def vision_action_ref_text(prefix):
                ref_index = action.data.get(f'{prefix}_action_index', -1)
                ref_time = action.data.get(f'{prefix}_action_timestamp', None)
                try:
                    ref_index = int(ref_index)
                except (TypeError, ValueError):
                    ref_index = -1
                if ref_time not in (None, ''):
                    try:
                        return f"#{ref_index + 1 if ref_index >= 0 else '?'} at {float(ref_time):.3f}s"
                    except (TypeError, ValueError):
                        pass
                return f"#{ref_index + 1}" if ref_index >= 0 else "Not set"

            def vision_exclusion_text(prefix):
                excluded = action.data.get(f'{prefix}_range_excluded', [])
                if not isinstance(excluded, (list, tuple)) or not excluded:
                    return ""
                labels = []
                for item in excluded[:4]:
                    try:
                        ref_index = int(item.get('index', -1)) if isinstance(item, dict) else int(item)
                    except (TypeError, ValueError):
                        ref_index = -1
                    labels.append(f"#{ref_index + 1}" if ref_index >= 0 else "#?")
                if len(excluded) > 4:
                    labels.append(f"+{len(excluded) - 4}")
                return f"; except {', '.join(labels)}"

            def vision_range_ref_text(prefix, endpoint='end'):
                suffix = 'range_start' if endpoint == 'start' else 'range_end'
                ref_index = action.data.get(f'{prefix}_{suffix}_index', -1)
                ref_time = action.data.get(f'{prefix}_{suffix}_timestamp', None)
                try:
                    ref_index = int(ref_index)
                except (TypeError, ValueError):
                    ref_index = -1
                label = "from" if endpoint == 'start' else "through"
                if ref_time not in (None, ''):
                    try:
                        return f"{label} #{ref_index + 1 if ref_index >= 0 else '?'} at {float(ref_time):.3f}s{vision_exclusion_text(prefix)}"
                    except (TypeError, ValueError):
                        pass
                return f"{label} #{ref_index + 1}{vision_exclusion_text(prefix)}" if ref_index >= 0 else "Not set"

            if action.type == 'vision_click':
                def update_offset_x(val):
                    try:
                        action.data['click_offset_x'] = int(val)
                        self.draw_path()
                        self.show_properties(idx, reset_scroll=False)
                    except Exception:
                        pass
                def update_offset_y(val):
                    try:
                        action.data['click_offset_y'] = int(val)
                        self.draw_path()
                        self.show_properties(idx, reset_scroll=False)
                    except Exception:
                        pass
                prop_row("Offset X", str(action.data.get('click_offset_x', 0)), "#b5cea8", editable=True, on_edit=update_offset_x)
                prop_row("Offset Y", str(action.data.get('click_offset_y', 0)), "#b5cea8", editable=True, on_edit=update_offset_y)
                prop_dropdown("Button", action.data.get('button', 'left'), [
                    ('left', 'Left', '#ce9178'), ('right', 'Right', '#ce9178'), ('middle', 'Middle', '#ce9178'),
                ], lambda value: (action.data.__setitem__('button', value), self.draw_path()))
                hold_duration = float(action.data.get('hold_duration', 0.05) or 0.0)
                def update_hold_duration(val):
                    try:
                        action.data['hold_duration'] = max(0.0, float(val))
                        self.draw_path()
                    except Exception:
                        pass
                prop_row("Hold", f"{hold_duration:.3f}", "#b5cea8", editable=True, on_edit=update_hold_duration)
                def update_repeat_click(val):
                    action.data['repeat_on_appearance'] = str(val).strip().lower() in {'1', 'true', 'yes', 'on'}
                    self.draw_path()
                    self.refresh_properties_panel()
                if action.data.get('target_source') != 'if_match':
                    prop_row("Click each appearance",
                             "Yes" if action.data.get('repeat_on_appearance', False) else "No",
                             "#b5cea8", editable=True, on_edit=update_repeat_click)
                if action.data.get('target_source') != 'if_match' and action.data.get('repeat_on_appearance', False):
                    def update_watch_until_stopped(val):
                        action.data['monitor_until_stopped'] = str(val).strip().lower() in {'1', 'true', 'yes', 'on'}
                        self.draw_path()
                        self.show_properties(idx, reset_scroll=False)
                    def update_watch_duration(val):
                        try:
                            action.data['monitor_duration'] = max(0.0, float(val))
                            self.draw_path()
                        except Exception:
                            pass
                    def update_watch_poll(val):
                        try:
                            action.data['poll_interval'] = max(0.05, float(val))
                            self.draw_path()
                        except Exception:
                            pass
                    prop_row("Until stopped",
                             "Yes" if action.data.get('monitor_until_stopped', False) else "No",
                             "#b5cea8", editable=True, on_edit=update_watch_until_stopped)
                    if not action.data.get('monitor_until_stopped', False):
                        prop_row("Watch duration (0 = first appearance)",
                                 f"{float(action.data.get('monitor_duration', 0.0) or 0.0):.2f}",
                                 "#b5cea8", editable=True, on_edit=update_watch_duration)
                    prop_row("Check interval",
                             f"{float(action.data.get('poll_interval', 0.2) or 0.2):.2f}",
                             "#b5cea8", editable=True, on_edit=update_watch_poll)
            elif action.type == 'vision_if':
                branch_behaviors = {'continue', 'skip_next', 'skip_selection', 'jump_to_action', 'wait_until', 'stop'}
                branch_behavior_options = [
                    ('jump_to_action', 'Repeat selected', '#58a6ff'),
                    ('skip_selection', 'Skip selected', '#f97316'),
                    ('wait_until', 'Wait until', '#eab308'),
                    ('skip_next', 'Skip next', '#f59e0b'),
                    ('continue', 'Continue', '#22c55e'),
                    ('stop', 'Stop', '#ef4444'),
                ]
                passive_first_branch_behavior_options = [
                    ('continue', 'Continue', '#22c55e'),
                    ('wait_until', 'Wait until', '#eab308'),
                    ('jump_to_action', 'Repeat selected', '#58a6ff'),
                    ('skip_selection', 'Skip selected', '#f97316'),
                    ('skip_next', 'Skip next', '#f59e0b'),
                    ('stop', 'Stop', '#ef4444'),
                ]

                def vision_action_ref_text(prefix):
                    ref_index = action.data.get(f'{prefix}_action_index', -1)
                    ref_time = action.data.get(f'{prefix}_action_timestamp', None)
                    try:
                        ref_index = int(ref_index)
                    except (TypeError, ValueError):
                        ref_index = -1
                    if ref_time not in (None, ''):
                        try:
                            return f"#{ref_index + 1 if ref_index >= 0 else '?'} at {float(ref_time):.3f}s"
                        except (TypeError, ValueError):
                            pass
                    return f"#{ref_index + 1}" if ref_index >= 0 else "Not set"

                def vision_range_ref_text(prefix):
                    ref_index = action.data.get(f'{prefix}_range_end_index', -1)
                    ref_time = action.data.get(f'{prefix}_range_end_timestamp', None)
                    try:
                        ref_index = int(ref_index)
                    except (TypeError, ValueError):
                        ref_index = -1
                    if ref_time not in (None, ''):
                        try:
                            return f"through #{ref_index + 1 if ref_index >= 0 else '?'} at {float(ref_time):.3f}s{vision_exclusion_text(prefix)}"
                        except (TypeError, ValueError):
                            pass
                    return f"through #{ref_index + 1}{vision_exclusion_text(prefix)}" if ref_index >= 0 else "Not set"

                def update_true_behavior(val):
                    cleaned = str(val or '').strip().lower()
                    if cleaned in branch_behaviors:
                        action.data['true_behavior'] = cleaned
                        self.draw_path()
                def update_false_behavior(val):
                    cleaned = str(val or '').strip().lower()
                    if cleaned in branch_behaviors:
                        action.data['false_behavior'] = cleaned
                        self.draw_path()
                prop_dropdown("Then", action.data.get('true_behavior', 'continue'), branch_behavior_options, update_true_behavior)
                if action.data.get('true_behavior') == 'jump_to_action':
                    prop_row("Then Target", vision_action_ref_text('true'), "#58a6ff")
                    prop_row("Then Range", vision_range_ref_text('true'), "#58a6ff")
                elif action.data.get('true_behavior') == 'skip_selection':
                    prop_row("Then Range", vision_range_ref_text('true'), "#f97316")
                prop_dropdown("Else", action.data.get('false_behavior', 'continue'), passive_first_branch_behavior_options, update_false_behavior)
                if action.data.get('false_behavior') == 'jump_to_action':
                    prop_row("Else Target", vision_action_ref_text('false'), "#58a6ff")
                    prop_row("Else Range", vision_range_ref_text('false'), "#58a6ff")
                elif action.data.get('false_behavior') == 'skip_selection':
                    prop_row("Else Range", vision_range_ref_text('false'), "#f97316")

                section_header("THEN / ELSE ACTION BLOCKS")
                tk.Label(self.props_frame,
                         text="Select this IF plus the actions in the timeline, then assign them to Then or Else in the Properties panel.",
                         fg="#8b949e", bg=BG_SECTION, font=("Arial", 8), wraplength=info_wrap,
                         justify="left").pack(fill="x", padx=10, pady=4)
                for block_name in ('then', 'else'):
                    start_ref = action.data.get(f'{block_name}_block_start_index', -1)
                    end_ref = action.data.get(f'{block_name}_block_end_index', -1)
                    start_time = action.data.get(f'{block_name}_block_start_timestamp')
                    if start_ref >= 0 or start_time is not None:
                        block_text = f"#{start_ref + 1} through #{end_ref + 1}"
                    else:
                        block_text = "Not assigned"
                    prop_row(f"{block_name.title()} block", block_text,
                             "#22c55e" if block_name == 'then' else "#f97316")
                    if start_ref >= 0 or start_time is not None:
                        def clear_block(name=block_name):
                            for suffix, default in [('start_index', -1), ('start_timestamp', None),
                                                    ('end_index', -1), ('end_timestamp', None), ('excluded', [])]:
                                action.data[f'{name}_block_{suffix}'] = default
                            self.draw_path()
                            self.show_properties(idx, reset_scroll=False)
                        tk.Button(self.props_frame, text=f"Clear {block_name.title()} block",
                                  command=tracked_command(clear_block), bg="#21262d", fg="#c9d1d9",
                                  relief="flat", cursor="hand2").pack(fill="x", padx=10, pady=2)
                if action.data.get('then_block_start_index', -1) < 0:
                    def add_matched_image_click():
                        ok, message = self._add_vision_if_match_click(idx)
                        if hasattr(self, 'show_status_message'):
                            self.show_status_message(message, level="success" if ok else "warning")
                    tk.Button(self.props_frame, text="Add click of matched image to THEN",
                              command=tracked_command(add_matched_image_click), bg="#f97316", fg="white",
                              relief="flat", cursor="hand2", pady=6).pack(fill="x", padx=10, pady=4)
            elif action.type == 'vision_until':
                branch_behaviors = {'continue', 'skip_next', 'skip_selection', 'jump_to_action', 'wait_until', 'stop'}
                repeat_behaviors = {'jump_to_action', 'wait_until', 'continue', 'stop'}
                branch_behavior_options = [
                    ('continue', 'Continue', '#22c55e'),
                    ('wait_until', 'Wait until', '#eab308'),
                    ('jump_to_action', 'Repeat selected', '#58a6ff'),
                    ('skip_selection', 'Skip selected', '#f97316'),
                    ('skip_next', 'Skip next', '#f59e0b'),
                    ('stop', 'Stop', '#ef4444'),
                ]
                repeat_behavior_options = [
                    ('jump_to_action', 'Repeat selected', '#58a6ff'),
                    ('wait_until', 'Wait until', '#eab308'),
                    ('continue', 'Continue', '#22c55e'),
                    ('stop', 'Stop', '#ef4444'),
                ]

                def vision_action_ref_text(prefix):
                    ref_index = action.data.get(f'{prefix}_action_index', -1)
                    ref_time = action.data.get(f'{prefix}_action_timestamp', None)
                    try:
                        ref_index = int(ref_index)
                    except (TypeError, ValueError):
                        ref_index = -1
                    if ref_time not in (None, ''):
                        try:
                            return f"#{ref_index + 1 if ref_index >= 0 else '?'} at {float(ref_time):.3f}s"
                        except (TypeError, ValueError):
                            pass
                    return f"#{ref_index + 1}" if ref_index >= 0 else "Not set"

                def vision_range_ref_text(prefix):
                    ref_index = action.data.get(f'{prefix}_range_end_index', -1)
                    ref_time = action.data.get(f'{prefix}_range_end_timestamp', None)
                    try:
                        ref_index = int(ref_index)
                    except (TypeError, ValueError):
                        ref_index = -1
                    if ref_time not in (None, ''):
                        try:
                            return f"through #{ref_index + 1 if ref_index >= 0 else '?'} at {float(ref_time):.3f}s{vision_exclusion_text(prefix)}"
                        except (TypeError, ValueError):
                            pass
                    return f"through #{ref_index + 1}{vision_exclusion_text(prefix)}" if ref_index >= 0 else "Not set"

                def update_repeat_behavior(val):
                    cleaned = str(val or '').strip().lower()
                    if cleaned in repeat_behaviors:
                        action.data['repeat_behavior'] = cleaned
                        self.draw_path()
                def update_done_behavior(val):
                    cleaned = str(val or '').strip().lower()
                    if cleaned in branch_behaviors:
                        action.data['done_behavior'] = cleaned
                        self.draw_path()
                prop_dropdown("Until Done", action.data.get('repeat_behavior', 'jump_to_action'), repeat_behavior_options, update_repeat_behavior)
                if action.data.get('repeat_behavior') == 'jump_to_action':
                    prop_row("Repeat Target", vision_action_ref_text('repeat'), "#58a6ff")
                    prop_row("Repeat Range", vision_range_ref_text('repeat'), "#58a6ff")
                prop_dropdown("When Done", action.data.get('done_behavior', 'continue'), branch_behavior_options, update_done_behavior)
                if action.data.get('done_behavior') == 'jump_to_action':
                    prop_row("Done Target", vision_action_ref_text('done'), "#58a6ff")
                    prop_row("Done Range", vision_range_ref_text('done'), "#58a6ff")
                elif action.data.get('done_behavior') == 'skip_selection':
                    prop_row("Done Range", vision_range_ref_text('done'), "#f97316")
            elif action.type == 'vision_anchor':
                def update_orig_x(val):
                    try:
                        action.data['original_x'] = int(val)
                    except Exception:
                        pass
                def update_orig_y(val):
                    try:
                        action.data['original_y'] = int(val)
                    except Exception:
                        pass
                prop_row("Original X", str(action.data.get('original_x', 0)), "#b5cea8", editable=True, on_edit=update_orig_x)
                prop_row("Original Y", str(action.data.get('original_y', 0)), "#b5cea8", editable=True, on_edit=update_orig_y)
                prop_row("Range Start", vision_range_ref_text('anchor', 'start'), "#8b5cf6")
                prop_row("Range End", vision_range_ref_text('anchor'), "#8b5cf6")

        if action.type in ALL_IMAGE_TYPES:
            # Section header varies by type
            IMAGE_TYPE_LABELS = {
                'image_click': " IMAGE CLICK",
                'image_wait': " IMAGE WAIT",
                'image_key': " IMAGE KEY",
                'image_anchor': " IMAGE ANCHOR",
            }
            section_header(IMAGE_TYPE_LABELS.get(action.type, " IMAGE"))
            
            # ─── Type Switcher ───────────────────────────────────────────
            def switch_image_type(new_type):
                """Switch image action type, preserving shared data"""
                if new_type == action.type:
                    return
                
                # Shared fields to preserve (including relative mode)
                shared_fields = [
                    'template_path', 'confidence', 'search_region', 'relative_mode', 'original_x', 'original_y',
                    'on_timeout', 'timeout_label', 'retry_count', 'retry_delay', 'hold_duration',
                    'repeat_on_appearance', 'monitor_duration', 'monitor_until_stopped', 'poll_interval', 'method', 'scale_range',
                    'scale_steps', 'use_edges', 'click_offset_x', 'click_offset_y', 'button', 'key',
                    'scope', 'scope_count', 'timeout'
                ]
                new_data = {}
                for field in shared_fields:
                    if field in action.data:
                        new_data[field] = action.data[field]
                
                # Type-specific defaults
                TYPE_DEFAULTS = {
                    'image_click': {'timeout': 5.0, 'click_offset_x': 0, 'click_offset_y': 0, 'button': 'left', 'hold_duration': 0.05, 'repeat_on_appearance': False, 'monitor_duration': 0.0, 'monitor_until_stopped': False, 'poll_interval': 0.2},
                    'image_wait': {'timeout': 30.0},
                    'image_key': {'timeout': 5.0, 'key': '', 'hold_duration': 0.05},
                    'image_anchor': {'timeout': 5.0, 'original_x': 0, 'original_y': 0, 'scope': 'until_next', 'scope_count': 0},
                }
                
                # Add type-specific fields, carrying over values from old data when possible
                for field, default in TYPE_DEFAULTS.get(new_type, {}).items():
                    new_data[field] = action.data.get(field, default)
                
                action.type = new_type
                action.data = new_data
                self.draw_path()
                self.show_properties(idx, reset_scroll=False)
            
            type_sel_frame = tk.Frame(self.props_frame, bg=BG_ROW_A)
            type_sel_frame.pack(fill="x", pady=1)
            
            tk.Label(type_sel_frame, text="Type", fg=CLR_LABEL, bg=BG_ROW_A,
                    font=("Arial", 9), width=10, anchor="w").pack(side="left", padx=5, pady=4)
            
            type_btn_container = tk.Frame(type_sel_frame, bg=BG_ROW_A)
            type_btn_container.pack(side="right", padx=5, pady=2)
            
            IMAGE_TYPE_BUTTONS = [
                ('image_click', 'Click', '#f97316'),
                ('image_wait', 'Wait', '#eab308'),
                ('image_key', 'Key', '#22c55e'),
                ('image_anchor', 'Anchor', '#8b5cf6'),
            ]
            
            for type_val, type_label, type_btn_color in IMAGE_TYPE_BUTTONS:
                is_current = type_val == action.type
                _bg = type_btn_color if is_current else BG_INPUT
                _fg = "white" if is_current else "#666666"
                
                def make_type_handler(t):
                    def handler():
                        switch_image_type(t)
                    return handler
                
                tbtn = tk.Button(type_btn_container, text=type_label, width=5,
                               bg=_bg, fg=_fg, font=("Arial", 7, "bold"),
                               relief="flat", cursor="hand2",
                               command=tracked_command(make_type_handler(type_val)))
                tbtn.pack(side="left", padx=1)
            
            template_path = action.data.get('template_path', '')
            resolved_template_path = resolve_template_path(template_path) if template_path else None
            template_name = os.path.basename(template_path) if template_path else 'None'
            type_color_map = {
                'image_click': "#f97316", 'image_wait': "#eab308",
                'image_key': "#22c55e", 'image_anchor': "#8b5cf6",
            }
            prop_row("Template", template_name, type_color_map.get(action.type, "#f97316"))
            prop_row("Action", action.type.replace('image_', '').upper(), type_color_map.get(action.type, "#f97316"))

            def browse_action_template():
                path = filedialog.askopenfilename(
                    parent=self, title="Select Template Image",
                    filetypes=[("Image files", "*.png *.jpg *.jpeg *.bmp"), ("All files", "*.*")],
                    initialdir=TEMPLATES_DIR,
                )
                if path:
                    action.data['template_path'] = canonicalize_template_path(path)
                    self.draw_path()
                    self.show_properties(idx, reset_scroll=False)
            tk.Button(self.props_frame, text="Choose / Replace Template…", command=tracked_command(browse_action_template),
                      bg="#21262d", fg="#f97316", font=("Noto Sans", 8),
                      relief="flat", cursor="hand2", padx=8, pady=3).pack(fill="x", padx=10, pady=2)

            if template_path and not resolved_template_path:
                tk.Label(
                    self.props_frame,
                    text="Template file cannot be resolved from this macro. Save validation will warn before runtime.",
                    fg="#f59e0b",
                    bg=BG_SECTION,
                    font=("Arial", 8),
                    wraplength=300,
                    justify="left",
                ).pack(fill="x", padx=10, pady=2)
            
            # Template preview doubles as a click-point editor for image_click.
            if template_path:
                try:
                    tpl_img = _load_template_preview(template_path)
                    if tpl_img:
                        from PIL import ImageTk
                        source_w, source_h = tpl_img.size
                        scale = min(220 / max(1, source_w), 140 / max(1, source_h), 1.0)
                        preview_img = tpl_img.resize((max(1, int(source_w * scale)), max(1, int(source_h * scale))))
                        preview_photo = ImageTk.PhotoImage(preview_img)
                        preview_canvas = tk.Canvas(self.props_frame, width=preview_img.width,
                                                   height=preview_img.height, bg="#1a1a1a",
                                                   highlightthickness=0, cursor="crosshair" if action.type == 'image_click' else "arrow")
                        preview_canvas.pack(pady=5)
                        preview_canvas.create_image(0, 0, image=preview_photo, anchor="nw")
                        preview_canvas.image = preview_photo
                        if action.type == 'image_click':
                            ox = int(action.data.get('click_offset_x', 0) or 0)
                            oy = int(action.data.get('click_offset_y', 0) or 0)
                            px = preview_img.width / 2 + ox * scale
                            py = preview_img.height / 2 + oy * scale
                            preview_canvas.create_line(px - 7, py, px + 7, py, fill="#ff3b30", width=2)
                            preview_canvas.create_line(px, py - 7, px, py + 7, fill="#ff3b30", width=2)
                            preview_canvas.create_oval(px - 3, py - 3, px + 3, py + 3, outline="white", width=1)
                            tk.Label(self.props_frame, text="Click the preview to set the click point (relative to image center).",
                                     fg="#8b949e", bg=BG_SECTION, font=("Arial", 8)).pack(anchor="w", padx=10)
                            def set_click_point(event):
                                action.data['click_offset_x'] = int(round((event.x - preview_img.width / 2) / scale))
                                action.data['click_offset_y'] = int(round((event.y - preview_img.height / 2) / scale))
                                self.draw_path()
                                self.show_properties(idx, reset_scroll=False)
                            preview_canvas.bind("<Button-1>", set_click_point)
                except Exception:
                    pass
            
            # Confidence (shared for all image types)
            conf = action.data.get('confidence', 0.8)
            def update_confidence(val):
                try:
                    action.data['confidence'] = max(0.0, min(1.0, float(val)))
                    self.draw_path()
                except Exception: pass
            prop_row("Confidence", f"{conf:.2f}", "#b5cea8", editable=True, on_edit=update_confidence)

            action.data['method'] = 'template'
            scale_range = action.data.get('scale_range', [1.0, 1.0])
            def update_scale_range(value):
                try:
                    low, high = [max(0.2, min(3.0, float(part.strip()))) for part in value.split(',')]
                    action.data['scale_range'] = [min(low, high), max(low, high)]
                    self.draw_path()
                except (ValueError, TypeError):
                    pass
            prop_row("Scale range", f"{scale_range[0]:.2f}, {scale_range[1]:.2f}",
                     "#b5cea8", editable=True, on_edit=update_scale_range)
            def update_scale_steps(value):
                try:
                    action.data['scale_steps'] = max(1, min(9, int(value)))
                    self.draw_path()
                except (ValueError, TypeError):
                    pass
            prop_row("Scale steps", str(action.data.get('scale_steps', 1)),
                     "#b5cea8", editable=True, on_edit=update_scale_steps)
            def toggle_edges():
                action.data['use_edges'] = not bool(action.data.get('use_edges', False))
                self.draw_path()
                self.show_properties(idx, reset_scroll=False)
            prop_row("Edge matching", "On" if action.data.get('use_edges', False) else "Off", "#b5cea8")
            tk.Button(self.props_frame, text="Toggle Edge Matching", command=tracked_command(toggle_edges),
                      bg="#21262d", fg="#b5cea8", font=("Noto Sans", 8),
                      relief="flat", cursor="hand2", padx=8, pady=3).pack(fill="x", padx=10, pady=2)
            
            # Relative Mode toggle (for all types except image_anchor which has its own scope system)
            if action.type != 'image_anchor':
                rel_mode = action.data.get('relative_mode', False)
                rel_bg = BG_ROW_A if self._prop_row_idx % 2 == 0 else BG_ROW_B
                self._prop_row_idx += 1
                
                rel_row = tk.Frame(self.props_frame, bg=rel_bg)
                rel_row.pack(fill="x", pady=1)
                
                tk.Label(rel_row, text="Relative", fg=CLR_LABEL, bg=rel_bg,
                        font=("Arial", 9), width=10, anchor="w").pack(side="left", padx=5, pady=4)
                
                rel_btn_frame = tk.Frame(rel_row, bg=rel_bg)
                rel_btn_frame.pack(side="right", padx=5, pady=2)
                
                def toggle_relative():
                    current = action.data.get('relative_mode', False)
                    action.data['relative_mode'] = not current
                    if not current:
                        # Auto-detect original position by finding the template on screen NOW
                        # Minimize editor first so it doesn't cover the screen
                        if IMAGE_MATCHING_AVAILABLE and ImageMatcher is not None:
                            try:
                                # Minimize editor windows to expose the screen
                                self.withdraw()
                                import time as _time
                                _time.sleep(0.3)  # Wait for window to hide
                                
                                matcher = ImageMatcher()
                                tpl_path = action.data.get('template_path', '')
                                tpl = matcher.load_template(tpl_path)
                                if tpl:
                                    sr = action.data.get('search_region', None)
                                    if sr and isinstance(sr, list):
                                        sr = tuple(sr)
                                    result = matcher.find_template(tpl, sr, action.data.get('confidence', 0.8))
                                    if result:
                                        fx, fy, _ = result
                                        action.data['original_x'] = fx
                                        action.data['original_y'] = fy
                                        logger.info(f"Relative mode: auto-detected origin at ({fx}, {fy})")
                                    else:
                                        # Template not found on screen - use click offset as hint
                                        action.data.setdefault('original_x', action.data.get('click_offset_x', 0))
                                        action.data.setdefault('original_y', action.data.get('click_offset_y', 0))
                                        messagebox.showinfo("Origin Not Detected",
                                            "Template not found on screen right now.\n"
                                            "Please set Origin X/Y manually to the position\n"
                                            "where the image was when you recorded the macro.",
                                            parent=self)
                            except Exception as e:
                                logger.warning(f"Failed to auto-detect origin: {e}")
                                action.data.setdefault('original_x', 0)
                                action.data.setdefault('original_y', 0)
                            finally:
                                # Always restore editor window
                                self.deiconify()
                                __import__('utils.platform_utils', fromlist=['maximize_window']).maximize_window(self)
                        else:
                            action.data.setdefault('original_x', 0)
                            action.data.setdefault('original_y', 0)
                    self.draw_path()
                    self.show_properties(idx, reset_scroll=False)
                
                on_color = "#22c55e" if rel_mode else "#6e7681"
                on_text = "ON" if rel_mode else "OFF"
                tk.Button(rel_btn_frame, text=on_text, width=8,
                         bg=on_color, fg="white", font=("Arial", 8, "bold"),
                         relief="flat", cursor="hand2",
                         command=tracked_command(toggle_relative)).pack(side="left", padx=2)
                
                if rel_mode:
                    # Show hint about relative mode
                    hint_bg = BG_ROW_B if self._prop_row_idx % 2 == 0 else BG_ROW_A
                    self._prop_row_idx += 1
                    hint_row = tk.Frame(self.props_frame, bg=hint_bg)
                    hint_row.pack(fill="x", pady=1)
                    tk.Label(hint_row, text="Offsets subsequent actions relative to image position",
                            fg="#22c55e", bg=hint_bg, font=("Arial", 7, "italic"),
                            anchor="w").pack(fill="x", padx=5, pady=2)
                    
                    # Original position fields
                    orig_x = action.data.get('original_x', 0)
                    orig_y = action.data.get('original_y', 0)
                    
                    def update_orig_x(val):
                        try:
                            action.data['original_x'] = int(val)
                        except Exception: pass
                    def update_orig_y(val):
                        try:
                            action.data['original_y'] = int(val)
                        except Exception: pass
                    
                    prop_row("Origin X", orig_x, CLR_NUM, editable=True, on_edit=update_orig_x)
                    prop_row("Origin Y", orig_y, CLR_NUM, editable=True, on_edit=update_orig_y)
            
            # Search region (shared for all image types)
            sr = action.data.get('search_region', None)
            sr_text = f"({sr[0]},{sr[1]},{sr[2]},{sr[3]})" if sr else "Full Screen"
            prop_row("Search", sr_text, "#9cdcfe")
            def edit_search_region():
                current = ', '.join(str(v) for v in sr) if sr else ''
                answer = simpledialog.askstring(
                    "Image Search Region", "Enter left, top, right, bottom screen coordinates.\nLeave empty to search the full screen.",
                    initialvalue=current, parent=self,
                )
                if answer is None:
                    return
                try:
                    values = [int(part.strip()) for part in answer.split(',')] if answer.strip() else []
                    if not values:
                        action.data['search_region'] = None
                    elif len(values) == 4 and values[2] > values[0] and values[3] > values[1]:
                        action.data['search_region'] = values
                    else:
                        raise ValueError
                    self.draw_path()
                    self.show_properties(idx, reset_scroll=False)
                except ValueError:
                    messagebox.showerror("Invalid Region", "Use four integers: left, top, right, bottom.", parent=self)
            tk.Button(self.props_frame, text="Set / Clear Search Region…", command=tracked_command(edit_search_region),
                      bg="#21262d", fg="#9cdcfe", font=("Noto Sans", 8),
                      relief="flat", cursor="hand2", padx=8, pady=3).pack(fill="x", padx=10, pady=2)
            
            # Type-specific properties
            if action.type == 'image_click':
                timeout = action.data.get('timeout', 5.0)
                def update_timeout(val):
                    try:
                        action.data['timeout'] = max(0, float(val))
                        self.draw_path()
                    except Exception: pass
                if not action.data.get('repeat_on_appearance', False):
                    prop_row("Timeout", f"{timeout:.1f}", "#b5cea8", editable=True, on_edit=update_timeout)
                
                offset_x = action.data.get('click_offset_x', 0)
                offset_y = action.data.get('click_offset_y', 0)
                def update_offset_x(val):
                    try:
                        action.data['click_offset_x'] = int(val)
                        self.draw_path()
                        self.show_properties(idx, reset_scroll=False)
                    except Exception: pass
                def update_offset_y(val):
                    try:
                        action.data['click_offset_y'] = int(val)
                        self.draw_path()
                        self.show_properties(idx, reset_scroll=False)
                    except Exception: pass
                prop_row("Offset X", str(offset_x), "#b5cea8", editable=True, on_edit=update_offset_x)
                prop_row("Offset Y", str(offset_y), "#b5cea8", editable=True, on_edit=update_offset_y)
                
                btn_name = action.data.get('button', 'left')
                prop_dropdown("Button", btn_name, [
                    ('left', 'Left', '#ce9178'), ('right', 'Right', '#ce9178'), ('middle', 'Middle', '#ce9178'),
                ], lambda value: (action.data.__setitem__('button', value), self.draw_path()))

                hold_duration = float(action.data.get('hold_duration', 0.05) or 0.0)
                def update_image_click_hold(val):
                    try:
                        action.data['hold_duration'] = max(0.0, float(val))
                        self.draw_path()
                    except Exception: pass
                prop_row("Hold", f"{hold_duration:.3f}", "#b5cea8", editable=True, on_edit=update_image_click_hold)
                def update_repeat_click(val):
                    action.data['repeat_on_appearance'] = str(val).strip().lower() in {'1', 'true', 'yes', 'on'}
                    self.draw_path()
                    self.refresh_properties_panel()
                prop_row("Click each appearance",
                         "Yes" if action.data.get('repeat_on_appearance', False) else "No",
                         "#b5cea8", editable=True, on_edit=update_repeat_click)
                if action.data.get('repeat_on_appearance', False):
                    def update_watch_until_stopped(val):
                        action.data['monitor_until_stopped'] = str(val).strip().lower() in {'1', 'true', 'yes', 'on'}
                        self.draw_path()
                        self.show_properties(idx, reset_scroll=False)
                    def update_watch_duration(val):
                        try:
                            action.data['monitor_duration'] = max(0.0, float(val))
                            self.draw_path()
                        except Exception:
                            pass
                    def update_watch_poll(val):
                        try:
                            action.data['poll_interval'] = max(0.05, float(val))
                            self.draw_path()
                        except Exception:
                            pass
                    prop_row("Until stopped",
                             "Yes" if action.data.get('monitor_until_stopped', False) else "No",
                             "#b5cea8", editable=True, on_edit=update_watch_until_stopped)
                    if not action.data.get('monitor_until_stopped', False):
                        prop_row("Watch duration (0 = first appearance)",
                                 f"{float(action.data.get('monitor_duration', 0.0) or 0.0):.2f}",
                                 "#b5cea8", editable=True, on_edit=update_watch_duration)
                    prop_row("Check interval",
                             f"{float(action.data.get('poll_interval', 0.2) or 0.2):.2f}",
                             "#b5cea8", editable=True, on_edit=update_watch_poll)
            
            elif action.type == 'image_wait':
                timeout = action.data.get('timeout', 30.0)
                def update_timeout_wait(val):
                    try:
                        action.data['timeout'] = max(0, float(val))
                        self.draw_path()
                    except Exception: pass
                prop_row("Timeout", f"{timeout:.1f}", "#b5cea8", editable=True, on_edit=update_timeout_wait)
            
            elif action.type == 'image_key':
                timeout = action.data.get('timeout', 5.0)
                def update_timeout_key(val):
                    try:
                        action.data['timeout'] = max(0, float(val))
                        self.draw_path()
                    except Exception: pass
                prop_row("Timeout", f"{timeout:.1f}", "#b5cea8", editable=True, on_edit=update_timeout_key)
                
                prop_row("Key", format_key_display(action.data), CLR_KEY)

                selector_frame = tk.Frame(self.props_frame, bg=BG_SECTION)
                selector_frame.pack(fill="x", pady=2)

                tk.Label(
                    selector_frame,
                    text="Open full key picker used by Add Key",
                    fg="#8b949e",
                    bg=BG_SECTION,
                    font=("Arial", 8),
                ).pack(anchor="w", padx=10, pady=(6, 2))

                def open_image_key_picker():
                    def apply_selected_key(selected_key):
                        def apply_change():
                            if hasattr(self, '_display_key_to_storage_key'):
                                action.data['key'] = self._display_key_to_storage_key(selected_key)
                            else:
                                action.data['key'] = str(selected_key or '').lower()
                            self.draw_path()
                            self.show_properties(idx, reset_scroll=False)
                        self._track_document_change(apply_change)

                    self._open_key_picker_popup(
                        apply_selected_key,
                        title="Change Image Key",
                        header_text="Change Image Key",
                        subtitle_text="Press a key or choose from list to replace current key",
                        idle_status_text="Waiting for key selection...",
                        continue_status_text="Waiting for key selection...",
                        keep_open=False,
                        done_button_text="Cancel",
                    )

                tk.Button(
                    selector_frame,
                    text=f"Change Key ({format_key_display(action.data).upper()})",
                    bg=CLR_KEY,
                    fg="white",
                    font=("Arial", 9, "bold"),
                    relief="flat",
                    cursor="hand2",
                    padx=10,
                    pady=6,
                    command=open_image_key_picker,
                ).pack(fill="x", padx=10, pady=(0, 8))

                hold_duration = float(action.data.get('hold_duration', 0.05) or 0.0)
                def update_image_key_hold(val):
                    try:
                        action.data['hold_duration'] = max(0.0, float(val))
                        self.draw_path()
                    except Exception: pass
                prop_row("Hold", f"{hold_duration:.3f}", "#b5cea8", editable=True, on_edit=update_image_key_hold)
            
            elif action.type == 'image_anchor':
                timeout = action.data.get('timeout', 5.0)
                def update_timeout_anchor(val):
                    try:
                        action.data['timeout'] = max(0, float(val))
                        self.draw_path()
                    except Exception: pass
                prop_row("Timeout", f"{timeout:.1f}", "#b5cea8", editable=True, on_edit=update_timeout_anchor)
                
                orig_x = action.data.get('original_x', 0)
                orig_y = action.data.get('original_y', 0)
                def update_orig_x(val):
                    try:
                        action.data['original_x'] = int(val)
                    except Exception: pass
                def update_orig_y(val):
                    try:
                        action.data['original_y'] = int(val)
                    except Exception: pass
                prop_row("Original X", str(orig_x), "#b5cea8", editable=True, on_edit=update_orig_x)
                prop_row("Original Y", str(orig_y), "#b5cea8", editable=True, on_edit=update_orig_y)
                
                scope = action.data.get('scope', 'until_next')
                prop_row("Scope", scope, "#8b5cf6")
                
                # Scope selector buttons
                scope_frame = tk.Frame(self.props_frame, bg=BG_ROW_B)
                scope_frame.pack(fill="x", pady=1)
                tk.Label(scope_frame, text="Set Scope", fg="#6e7681", bg=BG_ROW_B,
                        font=("Arial", 8), width=10, anchor="w").pack(side="left", padx=5, pady=2)
                scope_btn_container = tk.Frame(scope_frame, bg=BG_ROW_B)
                scope_btn_container.pack(side="right", padx=5, pady=2)
                for scope_val, scope_label in [('until_next', 'Next'), ('count', 'Count'), ('all', 'All')]:
                    is_current = scope_val == scope
                    def make_scope_handler(sv):
                        def handler():
                            action.data['scope'] = sv
                            self.draw_path()
                            self.show_properties(idx, reset_scroll=False)
                        return handler
                    sc_btn = tk.Button(scope_btn_container, text=scope_label, width=5,
                                     bg="#8b5cf6" if is_current else BG_INPUT,
                                     fg="white" if is_current else "#666666",
                                     font=("Arial", 7, "bold"), relief="flat", cursor="hand2",
                                     command=tracked_command(make_scope_handler(scope_val)))
                    sc_btn.pack(side="left", padx=1)
                
                if scope == 'count':
                    scope_count = action.data.get('scope_count', 0)
                    def update_scope_count(val):
                        try:
                            action.data['scope_count'] = max(0, int(val))
                            self.draw_path()
                        except Exception: pass
                    prop_row("Count", str(scope_count), "#b5cea8", editable=True, on_edit=update_scope_count)
        
            # ═══════════════════════════════════════════════════════════════════
            # ERROR RECOVERY SECTION (Feature 7)
            # Applies to ALL image action types
            # ═══════════════════════════════════════════════════════════════════
            section_header("ERROR RECOVERY")
            
            er_on_timeout = action.data.get('on_timeout', 'continue')
            er_timeout_label = action.data.get('timeout_label', '')
            er_retry_count = action.data.get('retry_count', 3)
            er_retry_delay = action.data.get('retry_delay', 1.0)
            
            # On Timeout selector buttons
            ot_bg = BG_ROW_A if self._prop_row_idx % 2 == 0 else BG_ROW_B
            self._prop_row_idx += 1
            
            ot_row = tk.Frame(self.props_frame, bg=ot_bg)
            ot_row.pack(fill="x", pady=1)
            
            tk.Label(ot_row, text="On Timeout", fg=CLR_LABEL, bg=ot_bg,
                    font=("Arial", 9), width=10, anchor="w").pack(side="left", padx=5, pady=4)
            
            ot_btn_frame = tk.Frame(ot_row, bg=ot_bg)
            ot_btn_frame.pack(side="right", padx=5, pady=2)
            
            for ot_val, ot_label, ot_color in [
                ('continue', 'Continue', '#22c55e'),
                ('jump', 'Jump', '#3b82f6'),
                ('retry', 'Retry', '#f59e0b'),
                ('stop', 'Stop', '#ef4444'),
            ]:
                is_current = ot_val == er_on_timeout
                def make_ot_handler(t):
                    def handler():
                        action.data['on_timeout'] = t
                        self.draw_path()
                        self.show_properties(idx, reset_scroll=False)
                    return handler
                tk.Button(ot_btn_frame, text=ot_label, width=5,
                         bg=ot_color if is_current else BG_INPUT,
                         fg="white" if is_current else "#666666",
                         font=("Arial", 7, "bold"), relief="flat", cursor="hand2",
                         command=tracked_command(make_ot_handler(ot_val))).pack(side="left", padx=1)
            
            # Jump target label (only shown when on_timeout='jump')
            if er_on_timeout == 'jump':
                def update_er_timeout_label(val):
                    action.data['timeout_label'] = val.strip()
                    self.draw_path()
                
                prop_row("Jump to", er_timeout_label or "(none)", "#3b82f6",
                        editable=True, on_edit=update_er_timeout_label)
                
                # Existing labels as quick buttons
                existing_labels = self._get_existing_labels() if hasattr(self, '_get_existing_labels') else []
                if existing_labels:
                    er_labels_frame = tk.Frame(self.props_frame, bg=BG_SECTION)
                    er_labels_frame.pack(fill="x", pady=2)
                    tk.Label(er_labels_frame, text="Labels", fg="#6e7681", bg=BG_SECTION,
                            font=("Arial", 8), width=10, anchor="w").pack(side="left", padx=5, pady=2)
                    er_lbl_container = tk.Frame(er_labels_frame, bg=BG_SECTION)
                    er_lbl_container.pack(side="right", padx=5, pady=2)
                    for lbl in existing_labels[:6]:
                        is_current_lbl = lbl == er_timeout_label
                        def make_er_lbl_handler(l):
                            def handler():
                                action.data['timeout_label'] = l
                                self.draw_path()
                                self.show_properties(idx, reset_scroll=False)
                            return handler
                        tk.Button(er_lbl_container, text=lbl, width=max(4, len(lbl) + 1),
                                 bg="#3b82f6" if is_current_lbl else BG_INPUT,
                                 fg="white" if is_current_lbl else "#666666",
                                 font=("Arial", 7, "bold"), relief="flat", cursor="hand2",
                                 command=tracked_command(make_er_lbl_handler(lbl))).pack(side="left", padx=1)
            
            # Retry options (only shown when on_timeout='retry')
            if er_on_timeout == 'retry':
                def update_er_retry_count(val):
                    try:
                        action.data['retry_count'] = max(1, int(val))
                        self.draw_path()
                    except Exception:
                        pass
                
                def update_er_retry_delay(val):
                    try:
                        action.data['retry_delay'] = max(0.1, float(val))
                        self.draw_path()
                    except Exception:
                        pass
                
                prop_row("Retries", str(er_retry_count), CLR_NUM,
                        editable=True, on_edit=update_er_retry_count)
                prop_row("Retry Delay", f"{er_retry_delay:.1f}s", CLR_NUM,
                        editable=True, on_edit=update_er_retry_delay)
                
                # Quick-set retry count buttons
                retry_quick_frame = tk.Frame(self.props_frame, bg=BG_SECTION)
                retry_quick_frame.pack(fill="x", pady=1)
                tk.Label(retry_quick_frame, text="Quick Set", fg="#6e7681", bg=BG_SECTION,
                        font=("Arial", 8), width=10, anchor="w").pack(side="left", padx=5, pady=2)
                retry_btn_container = tk.Frame(retry_quick_frame, bg=BG_SECTION)
                retry_btn_container.pack(side="right", padx=5, pady=2)
                for rv in [1, 3, 5, 10]:
                    is_current_rv = rv == er_retry_count
                    def make_rv_handler(r):
                        def handler():
                            action.data['retry_count'] = r
                            self.draw_path()
                            self.show_properties(idx, reset_scroll=False)
                        return handler
                    tk.Button(retry_btn_container, text=str(rv), width=3,
                             bg="#f59e0b" if is_current_rv else BG_INPUT,
                             fg="white" if is_current_rv else "#666666",
                             font=("Arial", 7, "bold"), relief="flat", cursor="hand2",
                             command=tracked_command(make_rv_handler(rv))).pack(side="left", padx=1)
            
            # Info hint based on selected mode
            hint_texts = {
                'continue': "ℹ On timeout: skip this action and continue\nto the next action in sequence.",
                'jump': "ℹ On timeout: jump to the specified label.\nRequires a label action in the macro.",
                'retry': f"ℹ On timeout: retry up to {er_retry_count} times with\n{er_retry_delay:.1f}s delay. Falls through to 'continue' if all fail.",
                'stop': "ℹ On timeout: stop macro execution entirely.",
            }
            tk.Label(self.props_frame, text=hint_texts.get(er_on_timeout, ""),
                    fg="#6e7681", bg=BG_SECTION, font=("Arial", 8), wraplength=300,
                    justify="left").pack(fill="x", padx=10, pady=5)
        
        # ═══════════════════════════════════════════════════════════════════════
        # TIMING SECTION
        # ═══════════════════════════════════════════════════════════════════════
        section_header("TIMING")
        
        action_ts = self._clamp_timestamp_value(action.timestamp) if hasattr(self, '_clamp_timestamp_value') else max(0.0, action.timestamp)
        previous_times = [
            (self._clamp_timestamp_value(other.timestamp) if hasattr(self, '_clamp_timestamp_value') else max(0.0, other.timestamp))
            for other_idx, other in enumerate(self.actions)
            if other_idx != idx and (self._clamp_timestamp_value(other.timestamp) if hasattr(self, '_clamp_timestamp_value') else max(0.0, other.timestamp)) <= action_ts
        ]
        prev_ts = max(previous_times, default=0.0)
        delay = max(0.0, action_ts - prev_ts)
        
        def update_time(val):
            try:
                # An empty or malformed field must not be read as "move the
                # action to 0.0"; _clamp_timestamp_value() would hide that.
                parsed_time = float(str(val).strip())
                if not math.isfinite(parsed_time):
                    return
                new_time = self._clamp_timestamp_value(parsed_time) if hasattr(self, '_clamp_timestamp_value') else max(0.0, parsed_time)
                current_time = self._clamp_timestamp_value(action.timestamp) if hasattr(self, '_clamp_timestamp_value') else max(0.0, float(action.timestamp))
                if abs(new_time - current_time) < 0.0005:
                    return
                if hasattr(self, '_set_action_timestamp'):
                    self._set_action_timestamp(action, new_time)
                else:
                    action.timestamp = new_time
                    if hasattr(self, '_sort_actions_by_timestamp'):
                        self._sort_actions_by_timestamp([action])
                self.draw_path()
            except Exception: pass
        
        prop_row("Time", f"{action_ts:.3f}", CLR_NUM, editable=True, on_edit=update_time)
        prop_row("Delay", f"{delay:.3f}s", CLR_NUM)
        
        # Hold duration for clicks
        if action.type == 'click':
            release_idx = None
            for i in range(idx + 1, len(self.actions)):
                if (self.actions[i].type == 'release' and
                    self.actions[i].data.get('button') == action.data.get('button')):
                    release_idx = i
                    break
            
            if release_idx is not None:
                release_action = self.actions[release_idx]
                hold_duration = max(0.0, release_action.timestamp - action.timestamp)
                
                def update_hold(val):
                    try:
                        new_duration = max(0.01, float(val))
                        release_action.timestamp = action.timestamp + new_duration
                        if hasattr(self, '_sort_actions_by_timestamp'):
                            self._sort_actions_by_timestamp(
                                self._get_selected_action_refs()
                                if hasattr(self, '_get_selected_action_refs') else None
                            )
                        self.draw_path()
                    except Exception: pass
                
                # Color based on duration
                if hold_duration < 0.1:
                    hold_color = "#fbbf24"
                elif hold_duration < 0.5:
                    hold_color = "#f97316"
                else:
                    hold_color = "#ef4444"
                
                prop_row("Hold", f"{hold_duration:.3f}", hold_color, editable=True, on_edit=update_hold)
        
        # Hold duration for keys
        if action.type == 'press':
            press_key = action.data.get('key', '')
            press_vk = action.data.get('vk')
            release_idx = None
            for i in range(idx + 1, len(self.actions)):
                if self.actions[i].type == 'key_release':
                    rel_key = self.actions[i].data.get('key', '')
                    rel_vk = self.actions[i].data.get('vk')
                    if rel_key == press_key or (press_vk and rel_vk == press_vk):
                        release_idx = i
                        break
            
            if release_idx is not None:
                release_action = self.actions[release_idx]
                hold_duration = max(0.0, release_action.timestamp - action.timestamp)
                
                def update_key_hold(val):
                    try:
                        new_duration = max(0.01, float(val))
                        release_action.timestamp = action.timestamp + new_duration
                        if hasattr(self, '_sort_actions_by_timestamp'):
                            self._sort_actions_by_timestamp(
                                self._get_selected_action_refs()
                                if hasattr(self, '_get_selected_action_refs') else None
                            )
                        self.draw_path()
                    except Exception: pass
                
                prop_row("Hold", f"{hold_duration:.3f}", CLR_KEY, editable=True, on_edit=update_key_hold)
        
        # ═══════════════════════════════════════════════════════════════════════
        # ACTIONS SECTION
        # ═══════════════════════════════════════════════════════════════════════
        section_header("ACTIONS")
        
        btn_row = tk.Frame(self.props_frame, bg=BG_SECTION)
        btn_row.pack(fill="x", pady=3, padx=5)
        
        tk.Button(btn_row, text="Delete", command=self.delete_selected,
                 bg="#c42b1c", fg="white", font=("Arial", 8, "bold"),
                 relief="flat", cursor="hand2", padx=8, pady=4).pack(side="left", expand=True, fill="x", padx=2)
        
        tk.Button(btn_row, text="Clone", command=lambda: self.duplicate_action(idx),
                 bg="#0078d4", fg="white", font=("Arial", 8, "bold"),
                 relief="flat", cursor="hand2", padx=8, pady=4).pack(side="left", expand=True, fill="x", padx=2)
        
        btn_row2 = tk.Frame(self.props_frame, bg=BG_SECTION)
        btn_row2.pack(fill="x", pady=3, padx=5)
        
        tk.Button(btn_row2, text="⬆ Up", command=self.move_up,
                 bg="#3d3d40", fg="white", font=("Arial", 8, "bold"),
                 relief="flat", cursor="hand2", padx=8, pady=4).pack(side="left", expand=True, fill="x", padx=2)
        
        tk.Button(btn_row2, text="⬇ Down", command=self.move_down,
                 bg="#3d3d40", fg="white", font=("Arial", 8, "bold"),
                 relief="flat", cursor="hand2", padx=8, pady=4).pack(side="left", expand=True, fill="x", padx=2)
        commit_props(reset_scroll=reset_scroll)
    
    def show_batch_edit_panel(self):
        """
        Show batch edit panel for multiple selected actions
        """
        if len(self.selected_indices) < 2:
            return

        if hasattr(self, '_sanitize_action_timestamps'):
            self._sanitize_action_timestamps()
        
        panel_frame, commit_props, _abort_props = self._begin_properties_render()
        if panel_frame is None:
            return
        
        # Header
        tk.Label(self.props_frame, text=f"Batch Edit ({len(self.selected_indices)} actions)",
                fg="#fbbf24", bg="#1a1a1a", font=("Arial", 12, "bold")).pack(pady=10)
        
        # Time offset section
        offset_frame = tk.Frame(self.props_frame, bg="#1a1a1a")
        offset_frame.pack(fill="x", padx=10, pady=5)
        
        tk.Label(offset_frame, text="Time Offset:", fg="white", bg="#1a1a1a",
                font=("Arial", 10, "bold")).pack(anchor="w")
        
        offset_var = tk.DoubleVar(value=0.0)
        offset_entry = tk.Entry(offset_frame, textvariable=offset_var, width=10,
                               font=("Arial", 10), bg="#2a2a2a", fg="white", insertbackground="white")
        offset_entry.pack(side="left", padx=5)
        
        tk.Label(offset_frame, text="seconds", fg="#8b949e", bg="#1a1a1a",
                font=("Arial", 9)).pack(side="left")
        
        def apply_offset():
            offset = offset_var.get()
            if offset == 0:
                return
            
            selected_refs = self._get_selected_action_refs()
            self.save_history()
            selected_actions = [
                self.actions[idx]
                for idx in self.selected_indices
                if idx < len(self.actions)
            ]
            if not selected_actions:
                return

            min_result_time = min(action.timestamp + offset for action in selected_actions)
            corrected_offset = offset - min(0.0, min_result_time)
            for action in selected_actions:
                action.timestamp = max(0.0, action.timestamp + corrected_offset)
            
            self._sort_actions_by_timestamp(selected_refs)
            self.draw_path()
            self.refresh_properties_panel()
            self.show_status_message(f"Applied {offset:+.2f}s to {len(self.selected_indices)} action(s)", level="success")
        
        tk.Button(offset_frame, text="Apply Offset", command=apply_offset,
                 bg="#58a6ff", fg="white", font=("Arial", 9, "bold"),
                 relief="flat", cursor="hand2", padx=10, pady=5).pack(pady=5)
        offset_entry.bind(
            "<Return>",
            lambda e: (
                apply_offset(),
                self._unfocus_committed_entry(offset_entry) if hasattr(self, '_unfocus_committed_entry') else "break",
            )[-1],
        )
        
        tk.Label(offset_frame, text="Positive = move forward, Negative = move backward",
                fg="#6e7681", bg="#1a1a1a", font=("Arial", 8), wraplength=250).pack(pady=2)
        
        # Speed multiplier section
        speed_frame = tk.Frame(self.props_frame, bg="#1a1a1a")
        speed_frame.pack(fill="x", padx=10, pady=10)
        
        tk.Label(speed_frame, text="Speed Multiplier:", fg="white", bg="#1a1a1a",
                font=("Arial", 10, "bold")).pack(anchor="w")
        
        speed_var = tk.DoubleVar(value=1.0)
        speed_entry = tk.Entry(speed_frame, textvariable=speed_var, width=10,
                              font=("Arial", 10), bg="#2a2a2a", fg="white", insertbackground="white")
        speed_entry.pack(side="left", padx=5)
        
        tk.Label(speed_frame, text="x", fg="#8b949e", bg="#1a1a1a",
                font=("Arial", 9)).pack(side="left")
        
        def apply_speed():
            multiplier = speed_var.get()
            if not math.isfinite(multiplier) or multiplier <= 0 or multiplier == 1.0:
                return
            
            # Get time range of selected actions
            selected_actions = [self.actions[i] for i in self.selected_indices if i < len(self.actions)]
            if not selected_actions:
                return
            
            min_time = min(a.timestamp for a in selected_actions)
            
            # Validate every result before touching history or the actions: an
            # extreme multiplier can overflow the second timestamp to inf,
            # which _clamp_timestamp_value would silently turn into 0.
            new_timestamps = {}
            for idx in self.selected_indices:
                if idx < len(self.actions):
                    action = self.actions[idx]
                    time_offset = action.timestamp - min_time
                    new_time = min_time + (time_offset / multiplier)
                    if not math.isfinite(new_time):
                        if hasattr(self, 'show_status_message'):
                            self.show_status_message(
                                "Speed multiplier produces an invalid timestamp",
                                level="warning",
                            )
                        return
                    new_timestamps[idx] = new_time
            
            selected_refs = self._get_selected_action_refs()
            self.save_history()
            
            # Apply speed multiplier relative to first selected action
            for idx, new_time in new_timestamps.items():
                self.actions[idx].timestamp = new_time
            
            self._sort_actions_by_timestamp(selected_refs)
            self.draw_path()
            self.refresh_properties_panel()
            
            if multiplier > 1:
                self.show_status_message(f"Made {len(self.selected_indices)} action(s) {multiplier}x faster", level="success")
            else:
                self.show_status_message(f"Made {len(self.selected_indices)} action(s) {1/multiplier}x slower", level="success")
        
        tk.Button(speed_frame, text="Apply Speed", command=apply_speed,
                 bg="#58a6ff", fg="white", font=("Arial", 9, "bold"),
                 relief="flat", cursor="hand2", padx=10, pady=5).pack(pady=5)
        speed_entry.bind(
            "<Return>",
            lambda e: (
                apply_speed(),
                self._unfocus_committed_entry(speed_entry) if hasattr(self, '_unfocus_committed_entry') else "break",
            )[-1],
        )
        
        tk.Label(speed_frame, text="2.0 = twice as fast, 0.5 = half speed",
                fg="#6e7681", bg="#1a1a1a", font=("Arial", 8), wraplength=250).pack(pady=2)
        
        # Move actions section
        move_frame = tk.Frame(self.props_frame, bg="#1a1a1a")
        move_frame.pack(fill="x", padx=10, pady=10)
        
        tk.Label(move_frame, text="Move Actions:", fg="white", bg="#1a1a1a",
                font=("Arial", 10, "bold")).pack(anchor="w")
        
        move_buttons = tk.Frame(move_frame, bg="#1a1a1a")
        move_buttons.pack(fill="x", pady=5)
        
        def move_to_start():
            if not self.selected_indices:
                return
            selected_refs = self._get_selected_action_refs()
            self.save_history()
            
            selected_actions = [(i, self.actions[i]) for i in self.selected_indices if i < len(self.actions)]
            if not selected_actions:
                return
            min_time = min(max(0.0, a.timestamp) for _, a in selected_actions)
            
            # Move all selected to start at 0
            for _idx, action in selected_actions:
                action.timestamp -= min_time
            
            self._sort_actions_by_timestamp(selected_refs)
            self.draw_path()
            self.refresh_properties_panel()
            self.show_status_message(f"Moved {len(selected_actions)} action(s) to timeline start", level="success")
        
        def move_to_end():
            if not self.selected_indices or not self.actions:
                return
            selected_refs = self._get_selected_action_refs()
            self.save_history()
            
            selected_actions = [(i, self.actions[i]) for i in self.selected_indices if i < len(self.actions)]
            if not selected_actions:
                return
            min_selected = min(max(0.0, a.timestamp) for _, a in selected_actions)
            max_overall = max(max(0.0, a.timestamp) for a in self.actions)
            
            # Move all selected to end
            offset = max_overall - min_selected + 0.5
            for _idx, action in selected_actions:
                action.timestamp += offset
            
            self._sort_actions_by_timestamp(selected_refs)
            self.draw_path()
            self.refresh_properties_panel()
            self.show_status_message(f"Moved {len(selected_actions)} action(s) to timeline end", level="success")
        
        tk.Button(move_buttons, text="Move to Start", command=move_to_start,
                 bg="#22c55e", fg="white", font=("Arial", 9, "bold"),
                 relief="flat", cursor="hand2", padx=10, pady=5).pack(side="left", padx=2)
        
        tk.Button(move_buttons, text="Move to End", command=move_to_end,
                 bg="#3b82f6", fg="white", font=("Arial", 9, "bold"),
                 relief="flat", cursor="hand2", padx=10, pady=5).pack(side="left", padx=2)
        commit_props()
