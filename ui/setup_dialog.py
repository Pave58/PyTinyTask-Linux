"""Graphical first-run setup assistant for Linux permissions and GNOME integration."""

from __future__ import annotations

import threading
import tkinter as tk
import customtkinter as ctk

from linuxio import first_run, gnome


class SetupAssistantDialog(ctk.CTkToplevel):
    """Modal/non-blocking setup dialog with 1-click Polkit permission setup."""

    def __init__(self, parent):
        super().__init__(parent)
        self.title("PyTinyTask - First-Run Setup")
        self.geometry("540x380")
        self.resizable(False, False)
        self.transient(parent)

        self._busy = False
        self._build_ui()
        self.refresh_status()

    def _build_ui(self):
        container = ctk.CTkFrame(self, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=20, pady=18)

        ctk.CTkLabel(
            container,
            text="Desktop Setup",
            font=("Noto Sans", 18, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 4))

        ctk.CTkLabel(
            container,
            text="Wayland requires one-time permission setup for global macro recording and playback.",
            font=("Noto Sans", 12),
            text_color="#A0A8B8",
            wraplength=490,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(0, 14))

        # Input permissions card
        input_card = ctk.CTkFrame(container)
        input_card.pack(fill="x", pady=(0, 10))
        self.lbl_input_status = ctk.CTkLabel(
            input_card, text="Checking input permissions...", font=("Noto Sans", 12), anchor="w"
        )
        self.lbl_input_status.pack(side="left", fill="x", expand=True, padx=12, pady=12)
        self.btn_input = ctk.CTkButton(
            input_card, text="Enable Global Input", width=165, command=self._on_enable_input
        )
        self.btn_input.pack(side="right", padx=12, pady=10)

        # GNOME extension card (shown only on GNOME)
        self.gnome_card = ctk.CTkFrame(container)
        self.lbl_gnome_status = ctk.CTkLabel(
            self.gnome_card, text="Checking GNOME Shell bridge...", font=("Noto Sans", 12), anchor="w"
        )
        self.lbl_gnome_status.pack(side="left", fill="x", expand=True, padx=12, pady=12)
        self.btn_gnome = ctk.CTkButton(
            self.gnome_card, text="Install GNOME Extension", width=165, command=self._on_install_gnome
        )
        self.btn_gnome.pack(side="right", padx=12, pady=10)

        # Desktop entry card
        menu_card = ctk.CTkFrame(container)
        menu_card.pack(fill="x", pady=(0, 12))
        self.lbl_menu_status = ctk.CTkLabel(
            menu_card, text="Application menu shortcut", font=("Noto Sans", 12), anchor="w"
        )
        self.lbl_menu_status.pack(side="left", fill="x", expand=True, padx=12, pady=12)
        self.btn_menu = ctk.CTkButton(
            menu_card, text="Add to Menu", width=165, command=self._on_add_menu
        )
        self.btn_menu.pack(side="right", padx=12, pady=10)

        self.lbl_feedback = ctk.CTkLabel(
            container,
            text="",
            font=("Noto Sans", 11),
            text_color="#90C2FF",
            wraplength=490,
            justify="left",
            anchor="w",
        )
        self.lbl_feedback.pack(fill="x", pady=(2, 10))

        footer = ctk.CTkFrame(container, fg_color="transparent")
        footer.pack(fill="x", side="bottom")
        ctk.CTkButton(footer, text="Re-check", width=110, command=self.refresh_status).pack(side="left")
        ctk.CTkButton(footer, text="Close", width=110, command=self.destroy).pack(side="right")

    def refresh_status(self):
        status = first_run.check_setup_status()
        if status.needs_input_setup:
            self.lbl_input_status.configure(
                text="Global input: Setup needed (/dev/uinput or /dev/input)",
                text_color="#F5B041",
            )
            self.btn_input.configure(state="normal")
        else:
            self.lbl_input_status.configure(
                text="Global input: Ready",
                text_color="#58D68D",
            )
            self.btn_input.configure(state="disabled")

        if status.is_gnome:
            self.gnome_card.pack(fill="x", pady=(0, 10), before=self.lbl_feedback)
            if status.gnome_bridge_active and status.gnome_capture_supported:
                self.lbl_gnome_status.configure(text="GNOME Shell bridge: Active", text_color="#58D68D")
                self.btn_gnome.configure(state="disabled", text="Install GNOME Extension")
            else:
                state = gnome.extension_state()
                if not status.gnome_extension_installed:
                    label = "GNOME Shell bridge: Not installed"
                elif status.gnome_bridge_active and not status.gnome_capture_supported and not status.gnome_extension_outdated:
                    # Loaded and answering, but from a previous session's
                    # extension.js: GNOME reports ACTIVE, capture is missing.
                    label = "GNOME Shell bridge: Update installed — log out and back in to activate it"
                elif status.gnome_extension_outdated:
                    label = "GNOME Shell bridge: Update needed (older version installed)"
                elif state in ("INCOMPATIBLE", "OUT_OF_DATE"):
                    label = f"GNOME Shell bridge: Update needed ({state.title()})"
                elif state == "ERROR":
                    label = "GNOME Shell bridge: Failed to load (reinstall)"
                elif status.gnome_extension_enabled is False:
                    label = "GNOME Shell bridge: Disabled"
                else:
                    label = "GNOME Shell bridge: Installed (re-login to activate)"
                self.lbl_gnome_status.configure(text=label, text_color="#F5B041")
                # The file on disk is already current: reinstalling changes
                # nothing, so the button says what actually has to happen
                # instead of offering a no-op update. An outdated on-disk
                # extension must be updated first; logging out alone would
                # reload the same stale file.
                relogin_only = (
                    status.gnome_bridge_active
                    and not status.gnome_capture_supported
                    and not status.gnome_extension_outdated
                )
                self.btn_gnome.configure(
                    state="normal",
                    text="Log out to activate" if relogin_only else (
                        "Update" if status.gnome_extension_installed else "Install GNOME Extension"
                    ),
                )
        else:
            self.gnome_card.pack_forget()

        if status.desktop_entry_installed:
            self.lbl_menu_status.configure(text="Application menu shortcut: Installed", text_color="#58D68D")
            self.btn_menu.configure(text="Update Shortcut")
        else:
            self.lbl_menu_status.configure(text="Application menu shortcut: Not installed", text_color="#A0A8B8")
            self.btn_menu.configure(text="Add to Menu")

    def _run_async(self, fn):
        if self._busy:
            return
        self._busy = True
        self.lbl_feedback.configure(text="Working...", text_color="#90C2FF")

        def worker():
            try:
                ok, msg = fn()
            except Exception as exc:
                # fn() may fail before its internal try (e.g. mkdtemp in
                # first_run). Always schedule completion so _busy is released.
                ok, msg = False, f"Setup failed: {exc}"
            try:
                self.after(0, lambda: self._finish_async(ok, msg))
            except tk.TclError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _finish_async(self, ok: bool, msg: str):
        self._busy = False
        self.lbl_feedback.configure(text=msg, text_color="#58D68D" if ok else "#F5B041")
        self.refresh_status()

    def _on_enable_input(self):
        self._run_async(first_run.apply_input_rules)

    def _on_install_gnome(self):
        self._run_async(first_run.install_gnome_extension)

    def _on_add_menu(self):
        try:
            path = first_run.ensure_desktop_entry()
            self.lbl_feedback.configure(text=f"Menu shortcut updated: {path}", text_color="#58D68D")
            self.refresh_status()
        except Exception as exc:
            self.lbl_feedback.configure(text=f"Could not create shortcut: {exc}", text_color="#F5B041")
