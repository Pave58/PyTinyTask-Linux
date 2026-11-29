"""Lightweight 1-click / drag screen picker and live template tester.

Replaces the legacy 2,100-line modal image wizard with a fast inline capture
flow designed for Scratch-style macro blocks.
"""

from __future__ import annotations

import logging
import os
import time
import tkinter as tk
from dataclasses import dataclass
from typing import Any, Callable, Optional, Tuple

from core.image_matcher import TEMPLATES_DIR, canonicalize_template_path, resolve_template_path

logger = logging.getLogger(__name__)

DEFAULT_PICK_SIZE = 56
MIN_PICK_SIZE = 12


def fit_overlay_to_screen(
    image_size: Tuple[int, int],
    root_size: Tuple[int, int],
) -> Tuple[int, int]:
    """Return the overlay size for a screenshot so it always fits the display.

    Tk sizes toplevel windows in raw X pixels and never clips them to the
    screen. When the monitor layout is unknown the capture falls back to a
    guessed size (1920x1080), and an overlay that large on a smaller display
    spills past the edges: the user sees only a corner of the screenshot,
    magnified, and clicks land in the wrong place. A capture that already
    fits is never upscaled.
    """
    img_w, img_h = int(image_size[0]), int(image_size[1])
    root_w, root_h = int(root_size[0]), int(root_size[1])
    if img_w <= 0 or img_h <= 0 or root_w <= 0 or root_h <= 0:
        return img_w, img_h
    if img_w <= root_w and img_h <= root_h:
        return img_w, img_h
    ratio = min(root_w / img_w, root_h / img_h)
    return max(1, int(img_w * ratio)), max(1, int(img_h * ratio))


def to_logical_bounds(
    bounds: Tuple[int, int, int, int],
    view_size: Tuple[int, int],
    logical_size: Tuple[int, int],
) -> Tuple[int, int, int, int]:
    """Convert a rectangle picked on the (possibly scaled) overlay view back
    to the untouched capture's logical pixel space."""
    vw, vh = int(view_size[0]), int(view_size[1])
    lw, lh = int(logical_size[0]), int(logical_size[1])
    if vw <= 0 or vh <= 0 or lw <= 0 or lh <= 0:
        return tuple(int(v) for v in bounds)
    sx, sy = lw / vw, lh / vh
    x0, y0 = int(round(bounds[0] * sx)), int(round(bounds[1] * sy))
    x1, y1 = max(x0 + 1, int(round(bounds[2] * sx))), max(y0 + 1, int(round(bounds[3] * sy)))
    x1, y1 = min(x1, lw), min(y1, lh)
    return x0, y0, x1, y1


@dataclass(frozen=True)
class TemplateTestResult:
    """Result of testing a template image against the current screen."""

    found: bool
    confidence: float
    x: Optional[int]
    y: Optional[int]
    elapsed_ms: float
    error: str = ""


def compute_pick_bounds(
    center_x: int,
    center_y: int,
    size: int,
    screen_w: int,
    screen_h: int,
) -> Tuple[int, int, int, int]:
    """Return a clamped ``(left, top, right, bottom)`` square around a click."""
    clamped_size = max(MIN_PICK_SIZE, min(int(size), max(MIN_PICK_SIZE, int(screen_w)), max(MIN_PICK_SIZE, int(screen_h))))
    half = clamped_size // 2
    left = max(0, min(int(center_x) - half, int(screen_w) - clamped_size))
    top = max(0, min(int(center_y) - half, int(screen_h) - clamped_size))
    return left, top, left + clamped_size, top + clamped_size


def compute_drag_bounds(
    x1: int, y1: int, x2: int, y2: int, screen_w: int, screen_h: int
) -> Optional[Tuple[int, int, int, int]]:
    """Normalize and clamp a drag rectangle; return None if too small."""
    left = max(0, min(int(x1), int(x2)))
    top = max(0, min(int(y1), int(y2)))
    right = min(int(screen_w), max(int(x1), int(x2)))
    bottom = min(int(screen_h), max(int(y1), int(y2)))
    if (right - left) < 4 or (bottom - top) < 4:
        return None
    return left, top, right, bottom


def compute_click_offset(
    click_x: int, click_y: int, preview_w: int, preview_h: int, template_w: int, template_h: int
) -> Tuple[int, int]:
    """Map a click on a scaled thumbnail to a center-relative pixel offset."""
    if preview_w <= 0 or preview_h <= 0 or template_w <= 0 or template_h <= 0:
        return 0, 0
    tx = (float(click_x) / float(preview_w)) * float(template_w)
    ty = (float(click_y) / float(preview_h)) * float(template_h)
    return int(round(tx - template_w / 2.0)), int(round(ty - template_h / 2.0))


def save_template_image(image, templates_dir: str = TEMPLATES_DIR, prefix: str = "template") -> str:
    """Save a PIL template image with a unique name and return its canonical path."""
    os.makedirs(templates_dir, exist_ok=True)
    idx = 1
    while True:
        candidate = os.path.join(templates_dir, f"{prefix}_{idx:03d}.png")
        if not os.path.exists(candidate):
            break
        idx += 1
    image.save(candidate, "PNG")
    return canonicalize_template_path(candidate)


def test_template_on_screen(
    template_path: str,
    *,
    confidence: float = 0.88,
    search_region: Optional[Tuple[int, int, int, int]] = None,
    templates_dir: str = TEMPLATES_DIR,
    capture_provider: Optional[Callable[[Any], Any]] = None,
) -> TemplateTestResult:
    """Run one VisionEngine detection pass and return confidence + latency in ms."""
    t0 = time.perf_counter()
    try:
        from core.vision_engine import VISION_AVAILABLE, VisionEngine, VisionTarget
    except Exception as exc:
        return TemplateTestResult(False, 0.0, None, None, 0.0, str(exc))

    if not VISION_AVAILABLE:
        return TemplateTestResult(False, 0.0, None, None, 0.0, "OpenCV/Pillow unavailable")

    resolved = resolve_template_path(template_path, templates_dir)
    if not resolved or not os.path.isfile(resolved):
        return TemplateTestResult(False, 0.0, None, None, 0.0, "Template file not found")

    engine = VisionEngine(templates_dir, capture_provider=capture_provider)
    target = VisionTarget(
        template_path=resolved,
        confidence=max(0.1, min(1.0, float(confidence))),
        search_region=tuple(search_region) if search_region else None,
    )
    res = engine.detect(target)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return TemplateTestResult(
        found=bool(res.found),
        confidence=float(res.confidence or 0.0),
        x=res.x,
        y=res.y,
        elapsed_ms=elapsed_ms,
    )


test_template_on_screen.__test__ = False


class QuickScreenPicker:
    """Fullscreen overlay: click once for a square template, or drag a rectangle."""

    def __init__(self, parent, on_picked: Callable[[Any, Tuple[int, int, int, int]], None], on_cancel: Optional[Callable[[], None]] = None):
        self.parent = parent
        self.on_picked = on_picked
        self.on_cancel = on_cancel
        self._box_size = DEFAULT_PICK_SIZE
        self._overlay: Optional[tk.Toplevel] = None
        self._drag_start: Optional[Tuple[int, int]] = None
        self._rect_id: Optional[int] = None

    def start(self, delay_ms: int = 180) -> None:
        try:
            self.parent.withdraw()
        except Exception:
            pass
        self.parent.after(delay_ms, self._open_overlay)

    @staticmethod
    def _root_size(widget) -> Tuple[int, int]:
        """Size of the display as the windowing system shows it to this widget."""
        try:
            return max(1, int(widget.winfo_screenwidth())), max(1, int(widget.winfo_screenheight()))
        except Exception:
            return 0, 0

    def _restore_parent(self) -> None:
        try:
            self.parent.deiconify()
            self.parent.lift()
            self.parent.focus_force()
        except Exception:
            pass

    def _open_overlay(self) -> None:
        from PIL import Image, ImageTk
        from linuxio import screen as linux_screen

        try:
            origin_x, origin_y, right, bottom = linux_screen.get_virtual_screen_rect()
            screenshot = linux_screen.grab((origin_x, origin_y, right, bottom))
        except Exception as exc:
            logger.error("QuickScreenPicker capture failed: %s", exc)
            self._restore_parent()
            if self.on_cancel:
                self.on_cancel()
            return

        sw, sh = fit_overlay_to_screen(screenshot.size, self._root_size(self.parent))
        # The overlay is only a view: the template is cropped from the
        # untouched capture (logical space, where image detection searches).
        view = screenshot if (sw, sh) == screenshot.size else screenshot.resize(
            (sw, sh), Image.Resampling.BILINEAR)
        try:
            overlay = tk.Toplevel(self.parent)
            self._overlay = overlay
            overlay.overrideredirect(True)
            overlay.geometry(f"{sw}x{sh}+{origin_x}+{origin_y}")
            overlay.attributes("-topmost", True)

            canvas = tk.Canvas(overlay, width=sw, height=sh, highlightthickness=0, cursor="crosshair")
            canvas.pack(fill="both", expand=True)
            photo = ImageTk.PhotoImage(view)
            canvas._bg_photo = photo
            canvas.create_image(0, 0, anchor="nw", image=photo)
            canvas.create_text(
                sw // 2, 24,
                text="Click to capture or drag a rectangle • Scroll resizes • Esc cancels",
                fill="#f8fafc", font=("Noto Sans", 11, "bold"),
            )
        except Exception:
            # A half-built overlay has no Escape binding and the editor stays
            # hidden: destroy it, restore the editor, then report the cancel.
            logger.exception("QuickScreenPicker overlay setup failed")
            try:
                if self._overlay is not None:
                    self._overlay.destroy()
            except Exception:
                pass
            self._overlay = None
            self._restore_parent()
            if self.on_cancel:
                self.on_cancel()
            return

        def close_overlay():
            try:
                overlay.destroy()
            except Exception:
                pass
            self._overlay = None
            self._restore_parent()

        def finish(bounds: Tuple[int, int, int, int]):
            logical = to_logical_bounds(bounds, (sw, sh), screenshot.size)
            cropped = screenshot.crop(logical)
            screen_box = (origin_x + logical[0], origin_y + logical[1],
                          origin_x + logical[2], origin_y + logical[3])
            close_overlay()
            self.on_picked(cropped, screen_box)

        def on_motion(event):
            if self._drag_start is not None:
                return
            bounds = compute_pick_bounds(event.x, event.y, self._box_size, sw, sh)
            self._draw_box(canvas, bounds)

        def on_press(event):
            self._drag_start = (event.x, event.y)

        def on_drag(event):
            if self._drag_start is None:
                return
            x1, y1 = self._drag_start
            bounds = compute_drag_bounds(x1, y1, event.x, event.y, sw, sh)
            if bounds:
                self._draw_box(canvas, bounds)

        def on_release(event):
            if self._drag_start is None:
                return
            x1, y1 = self._drag_start
            self._drag_start = None
            dragged = compute_drag_bounds(x1, y1, event.x, event.y, sw, sh)
            if dragged and (abs(event.x - x1) >= 6 or abs(event.y - y1) >= 6):
                finish(dragged)
            else:
                finish(compute_pick_bounds(event.x, event.y, self._box_size, sw, sh))

        def on_wheel(event):
            delta = 1 if getattr(event, "delta", 0) > 0 or getattr(event, "num", 0) == 4 else -1
            self._box_size = max(MIN_PICK_SIZE, min(280, self._box_size + delta * 8))
            on_motion(event)

        def on_cancel(_event=None):
            close_overlay()
            if self.on_cancel:
                self.on_cancel()

        canvas.bind("<Motion>", on_motion)
        canvas.bind("<Button-1>", on_press)
        canvas.bind("<B1-Motion>", on_drag)
        canvas.bind("<ButtonRelease-1>", on_release)
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            canvas.bind(seq, on_wheel)
        overlay.bind("<Escape>", on_cancel)
        overlay.bind("<Button-3>", on_cancel)
        overlay.focus_force()

    def _draw_box(self, canvas: tk.Canvas, bounds: Tuple[int, int, int, int]) -> None:
        if self._rect_id is not None:
            canvas.delete(self._rect_id)
        self._rect_id = canvas.create_rectangle(
            bounds[0], bounds[1], bounds[2], bounds[3],
            outline="#f97316", width=2,
        )


class QuickImageMixin:
    """Replaces the legacy ImageWizardMixin on VisualMacroMaker."""

    def add_image_click_mode(self):
        """Capture an image quickly and insert an ``if_vision`` block."""
        def on_picked(image, _box):
            path = save_template_image(image)
            if hasattr(self, "add_vision_block_from_capture"):
                self.add_vision_block_from_capture("if_vision", path)

        QuickScreenPicker(self, on_picked=on_picked).start()
