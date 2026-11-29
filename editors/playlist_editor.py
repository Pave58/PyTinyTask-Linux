"""Playlist editor window for creating and managing macro sequences."""
import copy
import customtkinter as ctk
import tkinter as tk
from tkinter import filedialog, messagebox
import os
import logging

from core.playlist import Playlist, PlaylistEntry

logger = logging.getLogger(__name__)


class PlaylistEditor(ctk.CTkToplevel):
    """Playlist editor window for creating and managing macro playlists."""
    
    def __init__(self, parent, on_play_callback=None, on_playlist_change_callback=None):
        super().__init__(parent)
        self.title("Playlist Editor")
        self.geometry("700x550")
        self.minsize(600, 400)
        
        self.playlist = Playlist()
        self.on_play_callback = on_play_callback  # callback(playlist)
        self.on_playlist_change_callback = on_playlist_change_callback  # callback(playlist)
        self._current_filepath = None
        
        self.setup_ui()
    
    def setup_ui(self):
        """Build the playlist editor UI."""
        
        # --- Top toolbar ---
        toolbar = ctk.CTkFrame(self)
        toolbar.pack(fill='x', padx=5, pady=5)
        
        ctk.CTkButton(toolbar, text="Open", width=80, command=self.open_playlist).pack(side='left', padx=2)
        ctk.CTkButton(toolbar, text="Save", width=80, command=self.save_playlist).pack(side='left', padx=2)
        ctk.CTkButton(toolbar, text="Save As", width=80, command=self.save_playlist_as).pack(side='left', padx=2)
        
        # Separator
        ctk.CTkFrame(toolbar, width=2, height=25).pack(side='left', padx=10)
        
        ctk.CTkButton(toolbar, text="Add Macro", width=100, 
                       fg_color="#10b981", hover_color="#059669",
                       command=self.add_macro).pack(side='left', padx=2)
        ctk.CTkButton(toolbar, text="Remove", width=80,
                       fg_color="#ef4444", hover_color="#dc2626",
                       command=self.remove_selected).pack(side='left', padx=2)
        ctk.CTkButton(toolbar, text="Duplicate", width=85,
                       command=self.duplicate_selected).pack(side='left', padx=2)
        
        # Separator
        ctk.CTkFrame(toolbar, width=2, height=25).pack(side='left', padx=10)
        
        ctk.CTkButton(toolbar, text="⬆", width=35, command=self.move_up).pack(side='left', padx=1)
        ctk.CTkButton(toolbar, text="⬇", width=35, command=self.move_down).pack(side='left', padx=1)
        
        # Play button on right
        ctk.CTkButton(toolbar, text="▶ Play Playlist", width=120,
                       fg_color="#3b82f6", hover_color="#2563eb",
                       command=self.play_playlist).pack(side='right', padx=2)
        
        # --- Playlist settings ---
        settings_frame = ctk.CTkFrame(self)
        settings_frame.pack(fill='x', padx=5, pady=(0, 5))
        
        ctk.CTkLabel(settings_frame, text="Playlist Name:").pack(side='left', padx=5)
        self.name_entry = ctk.CTkEntry(settings_frame, width=200)
        self.name_entry.pack(side='left', padx=5)
        self.name_entry.insert(0, "Untitled Playlist")
        
        ctk.CTkLabel(settings_frame, text="Loop:").pack(side='left', padx=(20, 5))
        self.loop_entry = ctk.CTkEntry(settings_frame, width=50)
        self.loop_entry.pack(side='left', padx=5)
        self.loop_entry.insert(0, "1")
        
        self.share_vars_var = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(settings_frame, text="Share Variables", variable=self.share_vars_var).pack(side='left', padx=10)
        
        # --- Macro list (main area) ---
        list_frame = ctk.CTkFrame(self)
        list_frame.pack(fill='both', expand=True, padx=5, pady=5)
        
        # Use a scrollable frame for the entries
        self.entries_frame = ctk.CTkScrollableFrame(list_frame)
        self.entries_frame.pack(fill='both', expand=True)
        
        self._entry_widgets = []
        self._entry_field_widgets = []
        self._selected_index = -1
        
        # --- Status bar ---
        self.status_label = ctk.CTkLabel(self, text="No macros in playlist", 
                                          text_color="gray")
        self.status_label.pack(fill='x', padx=5, pady=2)
    
    def refresh_list(self):
        """Rebuild the entry list UI from self.playlist.entries."""
        # Clear existing widgets
        for widget in self._entry_widgets:
            widget.destroy()
        self._entry_widgets.clear()
        self._entry_field_widgets.clear()

        validations = self.playlist.validate_entries()
        
        for i, entry in enumerate(self.playlist.entries):
            row = self._create_entry_row(i, entry, validations[i])
            row.pack(fill='x', padx=2, pady=2)
            self._entry_widgets.append(row)

        count = len(self.playlist.entries)
        if not count:
            self.status_label.configure(text="No macros in playlist", text_color="gray")
            return

        enabled = sum(1 for e in self.playlist.entries if e.enabled)
        runnable = sum(1 for validation in validations if validation.can_run)
        broken = sum(1 for validation in validations if validation.severity == 'error')
        warnings = sum(1 for validation in validations if validation.severity == 'warning')

        status_parts = [f"{count} macros", f"{enabled} enabled", f"{runnable} runnable"]
        if broken:
            status_parts.append(f"{broken} broken")
        if warnings:
            status_parts.append(f"{warnings} warnings")

        if broken:
            status_color = "#ef4444"
        elif warnings:
            status_color = "#f59e0b"
        else:
            status_color = "#10b981"

        self.status_label.configure(text="• ".join(status_parts), text_color=status_color)
    
    def _notify_playlist_change(self):
        """Notify the main window that this playlist is now the active play target."""
        if self.on_playlist_change_callback:
            self.on_playlist_change_callback(self.playlist)

    def _create_entry_row(self, index, entry, validation):
        """Create a single entry row widget."""
        frame = ctk.CTkFrame(self.entries_frame)

        if validation.severity == 'error':
            name_color = "#fecaca"
            status_color = "#ef4444"
            frame.configure(border_color="#ef4444", border_width=1)
        elif validation.severity == 'warning':
            name_color = "#fde68a"
            status_color = "#f59e0b"
            frame.configure(border_color="#f59e0b", border_width=1)
        elif validation.severity == 'info':
            name_color = "#94a3b8"
            status_color = "#94a3b8"
        else:
            name_color = "#f8fafc"
            status_color = "#10b981"

        display_name = (
            entry.name
            or os.path.basename(validation.resolved_path or validation.raw_path or entry.macro_path)
            or f"Entry {index + 1}"
        )
        
        # Index number
        ctk.CTkLabel(frame, text=f"#{index + 1}", width=30, 
                      text_color="gray").pack(side='left', padx=5)
        
        # Enable checkbox
        enabled_var = tk.BooleanVar(value=entry.enabled)
        cb = ctk.CTkCheckBox(frame, text="", variable=enabled_var, width=20,
                             command=lambda e=entry, v=enabled_var: self._set_entry_enabled(e, v.get()))
        cb.pack(side='left', padx=2)
        
        # Macro name/path
        name_label = ctk.CTkLabel(frame, text=display_name, width=170, anchor='w',
                                   cursor="hand2", text_color=name_color)
        name_label.pack(side='left', padx=5)
        name_label.bind("<Button-1>", lambda e, idx=index: self._select_entry(idx))

        status_label = ctk.CTkLabel(
            frame,
            text=validation.message,
            width=110,
            anchor='w',
            text_color=status_color,
        )
        status_label.pack(side='left', padx=(0, 5))
        status_label.bind("<Button-1>", lambda e, idx=index: self._select_entry(idx))
        
        # Loops
        ctk.CTkLabel(frame, text="Loops:", text_color="gray").pack(side='left', padx=(10, 2))
        loops_entry = ctk.CTkEntry(frame, width=40)
        loops_entry.pack(side='left', padx=2)
        loops_entry.insert(0, str(entry.loops))
        loops_entry.bind("<FocusOut>", lambda e, ent=entry, w=loops_entry: self._update_entry_field(ent, 'loops', w))
        loops_entry.bind("<Return>", lambda e, ent=entry, w=loops_entry: self._update_entry_field(ent, 'loops', w))
        
        # Speed
        ctk.CTkLabel(frame, text="Speed:", text_color="gray").pack(side='left', padx=(10, 2))
        speed_entry = ctk.CTkEntry(frame, width=50)
        speed_entry.pack(side='left', padx=2)
        speed_entry.insert(0, str(entry.speed))
        speed_entry.bind("<FocusOut>", lambda e, ent=entry, w=speed_entry: self._update_entry_field(ent, 'speed', w))
        speed_entry.bind("<Return>", lambda e, ent=entry, w=speed_entry: self._update_entry_field(ent, 'speed', w))
        
        # Delay after
        ctk.CTkLabel(frame, text="Delay:", text_color="gray").pack(side='left', padx=(10, 2))
        delay_entry = ctk.CTkEntry(frame, width=50)
        delay_entry.pack(side='left', padx=2)
        delay_entry.insert(0, str(entry.delay_after))
        delay_entry.bind("<FocusOut>", lambda e, ent=entry, w=delay_entry: self._update_entry_field(ent, 'delay_after', w))
        delay_entry.bind("<Return>", lambda e, ent=entry, w=delay_entry: self._update_entry_field(ent, 'delay_after', w))
        
        ctk.CTkLabel(frame, text="s", text_color="gray").pack(side='left')
        ctk.CTkButton(frame, text="File", width=45,
                      command=lambda idx=index: self.replace_entry_file(idx)).pack(side='left', padx=(8, 5))

        self._entry_field_widgets.append({
            'entry': entry,
            'loops': loops_entry,
            'speed': speed_entry,
            'delay_after': delay_entry,
        })
        
        # Highlight if selected
        if index == self._selected_index:
            frame.configure(border_color="#3b82f6", border_width=2)
        
        return frame

    def _set_entry_enabled(self, entry, enabled):
        """Toggle an entry and immediately refresh validation state."""
        entry.enabled = enabled
        self._notify_playlist_change()
        self.refresh_list()
    
    def _update_entry_field(self, entry, field, widget):
        """Update an entry field from a widget value."""
        previous = getattr(entry, field)
        try:
            value = widget.get().strip()
            if field == 'loops':
                setattr(entry, field, int(value))
            elif field in ('speed', 'delay_after'):
                setattr(entry, field, float(value))
        except ValueError:
            logger.warning(f"Invalid playlist entry value for {field}: {widget.get()!r}")
        finally:
            widget.delete(0, 'end')
            widget.insert(0, str(getattr(entry, field)))
            if getattr(entry, field) != previous:
                self._notify_playlist_change()
            self.refresh_list()

    def _sync_entry_widgets(self):
        """Persist currently focused row edits before save/play/move operations."""
        changed = False
        for fields in list(self._entry_field_widgets):
            entry = fields.get('entry')
            if entry not in self.playlist.entries:
                continue

            for field in ('loops', 'speed', 'delay_after'):
                widget = fields.get(field)
                if widget is None:
                    continue
                try:
                    if not widget.winfo_exists():
                        continue
                    raw_value = widget.get().strip()
                    old_value = getattr(entry, field)
                    new_value = int(raw_value) if field == 'loops' else float(raw_value)
                    if new_value != old_value:
                        setattr(entry, field, new_value)
                        changed = True
                except (tk.TclError, ValueError):
                    logger.warning(f"Invalid playlist entry value for {field}: {widget.get()!r}")

        if changed:
            self._notify_playlist_change()
        return changed
    
    def _select_entry(self, index):
        """Select an entry by index."""
        self._selected_index = index
        self.refresh_list()
    
    def add_macro(self):
        """Open file dialog to add a macro file."""
        filepaths = filedialog.askopenfilenames(
            title="Select Macro Files",
            filetypes=[("JSON Macros", "*.json"), ("All Files", "*.*")],
            parent=self
        )
        for fp in filepaths:
            entry = PlaylistEntry(macro_path=fp)
            self.playlist.add_entry(entry)
        if filepaths:
            self._selected_index = len(self.playlist.entries) - 1
            self._notify_playlist_change()
        self.refresh_list()
    
    def remove_selected(self):
        """Remove the selected entry."""
        if 0 <= self._selected_index < len(self.playlist.entries):
            self.playlist.remove_entry(self._selected_index)
            self._selected_index = min(self._selected_index, len(self.playlist.entries) - 1)
            self._notify_playlist_change()
            self.refresh_list()

    def duplicate_selected(self):
        """Duplicate the selected entry to make variants faster to build."""
        if 0 <= self._selected_index < len(self.playlist.entries):
            source = self.playlist.entries[self._selected_index]
            clone = copy.deepcopy(source)
            if clone.name:
                clone.name = f"{clone.name} copy"
            insert_at = self._selected_index + 1
            self.playlist.entries.insert(insert_at, clone)
            self._selected_index = insert_at
            self._notify_playlist_change()
            self.refresh_list()

    def replace_entry_file(self, index):
        """Replace a playlist entry's macro file without rebuilding the row."""
        if not (0 <= index < len(self.playlist.entries)):
            return

        filepath = filedialog.askopenfilename(
            title="Replace Macro File",
            filetypes=[("JSON Macros", "*.json"), ("All Files", "*.*")],
            parent=self
        )
        if not filepath:
            return

        entry = self.playlist.entries[index]
        entry.macro_path = filepath
        entry.name = os.path.basename(filepath)
        self._selected_index = index
        self._notify_playlist_change()
        self.refresh_list()
    
    def move_up(self):
        """Move selected entry up."""
        if self._selected_index > 0:
            self._sync_entry_widgets()
            self.playlist.move_entry(self._selected_index, self._selected_index - 1)
            self._selected_index -= 1
            self._notify_playlist_change()
            self.refresh_list()
    
    def move_down(self):
        """Move selected entry down."""
        if 0 <= self._selected_index < len(self.playlist.entries) - 1:
            self._sync_entry_widgets()
            self.playlist.move_entry(self._selected_index, self._selected_index + 1)
            self._selected_index += 1
            self._notify_playlist_change()
            self.refresh_list()
    
    def open_playlist(self):
        """Load a playlist file."""
        filepath = filedialog.askopenfilename(
            title="Open Playlist",
            filetypes=[("Playlist Files", "*.pytpl"), ("JSON Files", "*.json"), ("All Files", "*.*")],
            parent=self
        )
        if filepath:
            try:
                self.playlist = Playlist.load(filepath)
                self._current_filepath = self.playlist.filepath or filepath
                self._notify_playlist_change()
                self.name_entry.delete(0, 'end')
                self.name_entry.insert(0, self.playlist.name)
                self.loop_entry.delete(0, 'end')
                self.loop_entry.insert(0, str(self.playlist.loop_playlist))
                self.share_vars_var.set(self.playlist.share_variables)
                self._selected_index = -1
                self.refresh_list()
            except Exception as e:
                messagebox.showerror("Error", f"Failed to load playlist: {e}", parent=self)
    
    def save_playlist(self):
        """Save the current playlist."""
        self._sync_entry_widgets()
        self._sync_playlist_settings()
        try:
            if self._current_filepath:
                self.playlist.save(self._current_filepath)
                self._notify_playlist_change()
                self.refresh_list()
            else:
                self.save_playlist_as()
        except Exception as e:
            messagebox.showerror("Error", f"Failed to save playlist: {e}", parent=self)
    
    def save_playlist_as(self):
        """Save playlist with a new filename."""
        self._sync_entry_widgets()
        self._sync_playlist_settings()
        filepath = filedialog.asksaveasfilename(
            title="Save Playlist",
            defaultextension=".pytpl",
            filetypes=[("Playlist Files", "*.pytpl"), ("All Files", "*.*")],
            parent=self
        )
        if filepath:
            try:
                self.playlist.save(filepath)
                self._current_filepath = self.playlist.filepath or filepath
                self._notify_playlist_change()
                self.refresh_list()
            except Exception as e:
                messagebox.showerror("Error", f"Failed to save playlist: {e}", parent=self)
    
    def _sync_playlist_settings(self):
        """Sync UI values back to playlist object."""
        old_name = self.playlist.name
        old_loop = self.playlist.loop_playlist
        old_share_variables = self.playlist.share_variables
        self.playlist.name = self.name_entry.get()
        try:
            loop_value = int(self.loop_entry.get())
            self.playlist.loop_playlist = loop_value if loop_value >= 0 else 1
        except ValueError:
            self.playlist.loop_playlist = 1
        self.loop_entry.delete(0, 'end')
        self.loop_entry.insert(0, str(self.playlist.loop_playlist))
        self.playlist.share_variables = self.share_vars_var.get()
        if (
            self.playlist.name != old_name
            or self.playlist.loop_playlist != old_loop
            or self.playlist.share_variables != old_share_variables
        ):
            self._notify_playlist_change()
    
    def play_playlist(self):
        """Start playing the playlist."""
        self._sync_entry_widgets()
        self._sync_playlist_settings()
        self._notify_playlist_change()
        self.refresh_list()
        if not self.playlist.entries:
            messagebox.showwarning("Warning", "Playlist is empty!", parent=self)
            return

        validations = self.playlist.validate_entries()
        runnable_count = sum(1 for validation in validations if validation.can_run)
        if runnable_count <= 0:
            problems = []
            for i, validation in enumerate(validations):
                if validation.code == 'disabled':
                    continue
                entry_name = (
                    self.playlist.entries[i].name
                    or os.path.basename(validation.resolved_path or validation.raw_path)
                    or f"Entry {i + 1}"
                )
                problems.append(f"#{i + 1} {entry_name}: {validation.detail}")

            detail = "\n".join(problems[:6]) if problems else "All entries are disabled."
            if len(problems) > 6:
                detail += f"\n... and {len(problems) - 6} more"

            messagebox.showwarning(
                "No Runnable Entries",
                f"This playlist has no runnable entries.\n\n{detail}",
                parent=self,
            )
            return

        if self.on_play_callback:
            self.on_play_callback(self.playlist)
