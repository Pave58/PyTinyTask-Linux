"""Screen capture for an explicitly selected private Wayland session.

Unlike :mod:`linuxio.screen`, this module never falls back to the host desktop.
It is intended for a macro running in an isolated compositor such as headless
Sway, where vision must inspect the same screen that receives virtual input.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
from typing import Mapping, Optional, Tuple

from PIL import Image

logger = logging.getLogger(__name__)


class HeadlessWaylandCapture:
    """Capture only the Wayland display named in the supplied environment."""

    def __init__(
        self,
        runtime_dir: str,
        wayland_display: str,
        output: Optional[str] = None,
        *,
        coordinate_origin: Tuple[int, int] = (0, 0),
        env: Optional[Mapping[str, str]] = None,
        grim_path: Optional[str] = None,
    ):
        if not runtime_dir or not wayland_display:
            raise ValueError("runtime_dir and wayland_display are required")
        self.runtime_dir = os.path.abspath(runtime_dir)
        self.wayland_display = wayland_display
        self.output = output
        self.coordinate_origin = (int(coordinate_origin[0]), int(coordinate_origin[1]))
        self._base_env = dict(env or os.environ)
        self._grim = grim_path or shutil.which("grim")

    def _command(self, region: Optional[Tuple[int, int, int, int]]) -> list[str]:
        if not self._grim:
            raise FileNotFoundError("grim is required to capture the isolated Wayland output")

        command = [self._grim]
        if region is not None:
            if len(region) != 4:
                raise ValueError("region must be (x1, y1, x2, y2)")
            x1, y1, x2, y2 = (int(value) for value in region)
            x1 -= self.coordinate_origin[0]
            x2 -= self.coordinate_origin[0]
            y1 -= self.coordinate_origin[1]
            y2 -= self.coordinate_origin[1]
            width, height = x2 - x1, y2 - y1
            if width <= 0 or height <= 0:
                raise ValueError("region must have positive width and height")
            command.extend(("-g", f"{x1},{y1} {width}x{height}"))
        elif self.output:
            command.extend(("-o", self.output))
        command.append("-")
        return command

    def capture_screen(self, region=None):
        """Return an RGB PIL image, or None when the selected session is down."""
        try:
            command = self._command(tuple(region) if region is not None else None)
            env = self._base_env.copy()
            env["XDG_RUNTIME_DIR"] = self.runtime_dir
            env["WAYLAND_DISPLAY"] = self.wayland_display
            # Explicitly prevent grim from silently using a host XWayland display.
            env.pop("DISPLAY", None)
            result = subprocess.run(
                command,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=5,
            )
            if result.returncode != 0 or not result.stdout:
                message = result.stderr.decode("utf-8", errors="replace").strip()
                logger.debug("Isolated Wayland capture failed: %s", message or result.returncode)
                return None
            with Image.open(io.BytesIO(result.stdout)) as captured:
                return captured.convert("RGB")
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            logger.debug("Isolated Wayland capture unavailable: %s", exc)
            return None
