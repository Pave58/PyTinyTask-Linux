#!/usr/bin/env python3
"""Tiny off-screen target for manually checking isolated Sway playback.

The target writes a fresh JSONL event log to
~/.cache/pytinytask/headless-sway-test.jsonl each time it starts. It is meant
to be launched by PyTinyTask inside its private headless Sway compositor.
Bindings use Tk's all-widget tag so events over child widgets are logged too.
"""

from __future__ import annotations

import json
import os
import time
import tkinter as tk
from pathlib import Path


LOG_PATH = Path(os.environ.get("PYTINYTASK_TEST_LOG", "")).expanduser() if os.environ.get("PYTINYTASK_TEST_LOG") else (
    Path.home() / ".cache" / "pytinytask" / "headless-sway-test.jsonl"
)


def main() -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("", encoding="utf-8")

    root = tk.Tk()
    root.overrideredirect(True)
    root.title("PyTinyTask isolated playback test target")
    root.configure(bg="#182235")
    root.geometry(f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}+0+0")

    status = tk.StringVar(value="Ready: waiting for macro input")
    tk.Label(
        root,
        text="PyTinyTask isolated target\nClick anywhere or press a key",
        font=("Sans", 24, "bold"),
        fg="white",
        bg="#182235",
        justify="center",
    ).pack(expand=True, fill="both", padx=24, pady=24)
    tk.Label(
        root,
        textvariable=status,
        font=("Sans", 14),
        fg="#9ecbff",
        bg="#182235",
    ).pack(fill="x", padx=16, pady=(0, 24))

    def record(kind: str, event: tk.Event) -> None:
        entry = {
            "time": round(time.time(), 3),
            "event": kind,
            "x": getattr(event, "x", None),
            "y": getattr(event, "y", None),
            "screen_x": getattr(event, "x_root", None),
            "screen_y": getattr(event, "y_root", None),
            "key": getattr(event, "keysym", None),
            "keycode": getattr(event, "keycode", None),
            "button": getattr(event, "num", None),
            "state": getattr(event, "state", None),
        }
        with LOG_PATH.open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if kind == "click":
            status.set(
                f"Received click at screen ({entry['screen_x']}, {entry['screen_y']})"
            )
        elif kind == "motion":
            status.set(f"Pointer at screen ({entry['screen_x']}, {entry['screen_y']})")
        else:
            status.set(f"Received key: {entry['key']} (code {entry['keycode']})")

    root.bind_all("<ButtonPress>", lambda event: record(
        "click" if event.num == 1 else "button_press", event
    ))
    root.bind_all("<ButtonRelease>", lambda event: record("button_release", event))
    root.bind_all("<Motion>", lambda event: record("motion", event))
    root.bind_all("<KeyPress>", lambda event: record("key_press", event))
    root.bind_all("<KeyRelease>", lambda event: record("key_release", event))
    root.bind_all("<MouseWheel>", lambda event: record("wheel", event))
    root.bind_all("<Button-4>", lambda event: record("wheel_up", event))
    root.bind_all("<Button-5>", lambda event: record("wheel_down", event))
    root.after(200, root.focus_force)
    root.mainloop()


if __name__ == "__main__":
    main()
