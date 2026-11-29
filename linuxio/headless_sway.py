"""Private headless Sway session and its isolated Wayland input backend."""

from __future__ import annotations

import logging
import json
import os
import select
import signal
import shutil
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Mapping, Optional, Sequence
import uuid

from linuxio.headless_capture import HeadlessWaylandCapture

logger = logging.getLogger(__name__)

_BUTTON_CODES = {
    "left": 0x110,
    "right": 0x111,
    "middle": 0x112,
    "button8": 0x113,
    "x1": 0x113,
    "button9": 0x114,
    "x2": 0x114,
}


def _find_sway_path(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Prefer the private pointer-lock-capable Sway when it has been built."""
    env = os.environ if env is None else env
    override = env.get("PYTINYTASK_SWAY", "").strip()
    if override:
        resolved = shutil.which(override, path=env.get("PATH")) if os.path.sep not in override else override
        if resolved and os.path.isfile(resolved) and os.access(resolved, os.X_OK):
            return resolved

    data_home = Path(env.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    private_sway = data_home / "pytinytask" / "sway" / "install" / "bin" / "sway"
    if private_sway.is_file() and os.access(private_sway, os.X_OK):
        return str(private_sway)
    return shutil.which("sway", path=env.get("PATH"))


def _process_group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _wait_for_process_group_exit(pgid: int, timeout: float) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    while _process_group_exists(pgid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.025)
    return True


class HeadlessSwayError(RuntimeError):
    """The isolated Sway compositor or its virtual input client failed."""


def private_sway_build_command() -> str:
    """Shell command that builds the pointer-lock Sway for the running app.

    Inside the AppImage the packaging script, container file and patches are
    shipped, so the command runs from there. From a source checkout it is the
    script's usual path. Used verbatim by the setup guidance shown when the
    private compositor is missing.
    """
    app_dir = Path(__file__).resolve().parent.parent
    packaged = app_dir / "packaging" / "build-pytinytask-sway.sh"
    return shlex.quote(str(packaged))


def private_sway_missing_error() -> str:
    """Actionable error for the missing private Sway build."""
    return (
        "The private Sway compositor is not installed. It is what lets the "
        "isolated target use pointer lock (games) without locking your real "
        "desktop. Build it with:\n"
        f"    {private_sway_build_command()}\n"
        "This needs podman and network access, takes a few minutes, and "
        "installs to ~/.local/share/pytinytask/sway. Then close and reopen "
        "the isolated target."
    )


class _DetachedAppProcess:
    """Process handle for an app started by Sway's IPC exec command."""

    def __init__(self, pid: int):
        self.pid = int(pid)
        self.returncode = None
        try:
            self._pidfd = os.pidfd_open(self.pid, 0)
        except (AttributeError, OSError):
            self._pidfd = None

    def _is_zombie_only_group(self) -> bool:
        """Return True when the group leader is an unreaped zombie with no live members."""
        try:
            stat_text = Path(f"/proc/{self.pid}/stat").read_text(encoding="ascii", errors="replace")
        except OSError:
            return False
        rparen = stat_text.rfind(")")
        if rparen == -1:
            return False
        fields = stat_text[rparen + 2:].split()
        if not fields or fields[0] != "Z":
            return False
        target_pgrp = str(self.pid)
        for entry in Path("/proc").iterdir():
            name = entry.name
            if not name.isdigit() or int(name) == self.pid:
                continue
            try:
                child_stat = (entry / "stat").read_text(encoding="ascii", errors="replace")
            except OSError:
                continue
            child_rparen = child_stat.rfind(")")
            if child_rparen == -1:
                continue
            child_fields = child_stat[child_rparen + 2:].split()
            if len(child_fields) >= 3 and child_fields[2] == target_pgrp and child_fields[0] != "Z":
                return False
        return True

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        try:
            # Sway's `exec` child can be a short-lived launcher (Flatpak is a
            # common example) whose actual app keeps running as a descendant.
            # The launcher creates a private process group before exec, so
            # group liveness represents the entire app tree.
            os.killpg(self.pid, 0)
            if self._is_zombie_only_group():
                self.returncode = -1
                return self.returncode
            return None
        except ProcessLookupError:
            self.returncode = -1
            return self.returncode
        except PermissionError:
            return None

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while self.poll() is None:
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired("Sway-launched app", timeout)
            time.sleep(0.025)
        return self.returncode

    def _signal(self, signum):
        try:
            os.killpg(self.pid, signum)
        except (ProcessLookupError, PermissionError):
            pass

    def terminate(self):
        self._signal(signal.SIGTERM)

    def kill(self):
        self._signal(signal.SIGKILL)

    def close(self):
        if self._pidfd is not None:
            os.close(self._pidfd)
            self._pidfd = None


class WaylandVirtualInputBackend:
    """Send input only to one private Wayland display."""

    def __init__(
        self,
        runtime_dir: str,
        wayland_display: str,
        *,
        width: int = 1280,
        height: int = 720,
        coordinate_origin: tuple[int, int] = (0, 0),
        output: str = "HEADLESS-1",
        env: Optional[Mapping[str, str]] = None,
        helper_path: Optional[str] = None,
        startup_timeout: float = 5.0,
    ):
        self.runtime_dir = os.path.abspath(runtime_dir)
        self.wayland_display = wayland_display
        self.width, self.height = int(width), int(height)
        self.coordinate_origin = (int(coordinate_origin[0]), int(coordinate_origin[1]))
        self.output = output
        self.env = dict(env or os.environ)
        self.env["XDG_RUNTIME_DIR"] = self.runtime_dir
        self.env["WAYLAND_DISPLAY"] = self.wayland_display
        self.env.pop("DISPLAY", None)
        self.helper_path = helper_path or str(
            Path(__file__).with_name("native") / "wayland-input"
        )
        self._lock = threading.RLock()
        self._process: Optional[subprocess.Popen] = None
        self._closing = False
        self._pressed_keys: set[int] = set()
        self._pressed_buttons: set[int] = set()

        if not os.path.isfile(self.helper_path) or not os.access(self.helper_path, os.X_OK):
            raise HeadlessSwayError(
                "Wayland virtual-input helper is missing; run ./build-wayland-input.sh"
            )
        try:
            process = subprocess.Popen(
                [self.helper_path, str(self.width), str(self.height)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=self.env,
            )
        except OSError as exc:
            raise HeadlessSwayError(f"Could not start virtual-input helper: {exc}") from exc
        self._process = process

        ready = False
        deadline = time.monotonic() + startup_timeout
        try:
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                remaining = max(0.0, deadline - time.monotonic())
                readable, _, _ = select.select([process.stdout], [], [], remaining)
                if not readable:
                    break
                line = process.stdout.readline()
                if line.strip() == "READY":
                    ready = True
                    break
            if not ready:
                detail = ""
                if process.poll() is not None:
                    detail = process.stdout.read().strip()
                raise HeadlessSwayError(
                    "Virtual-input helper did not become ready"
                    + (f": {detail}" if detail else "")
                )
        except Exception:
            self.close()
            raise

        self.capture = HeadlessWaylandCapture(
            self.runtime_dir, self.wayland_display, output,
            coordinate_origin=self.coordinate_origin,
            env=self.env,
        )

    def _send(self, command: str) -> None:
        with self._lock:
            self._send_locked(command)

    def _send_locked(self, command: str, *, allow_closing: bool = False) -> None:
        process = self._process
        if self._closing and not allow_closing:
            raise HeadlessSwayError("Virtual-input helper is closing")
        if process is None or process.poll() is not None or process.stdin is None:
            raise HeadlessSwayError("Virtual-input helper is not running")
        try:
            process.stdin.write(command + "\n")
            process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise HeadlessSwayError("Virtual-input helper stopped unexpectedly") from exc

    def move_absolute(self, x: int, y: int) -> None:
        x = min(max(int(x), 0), self.width)
        y = min(max(int(y), 0), self.height)
        self._send_pointer(f"M {x} {y}")

    def map_coordinates(self, x: int, y: int) -> tuple[int, int]:
        """Translate host desktop coordinates into private output coordinates."""
        return int(x) - self.coordinate_origin[0], int(y) - self.coordinate_origin[1]

    def move_relative(self, dx: float, dy: float) -> None:
        self._send_pointer(f"R {float(dx):.6f} {float(dy):.6f}")

    def _send_pointer(self, command: str) -> None:
        """Send pointer input to this session's private Sway compositor."""
        self._send(command)

    @staticmethod
    def _button_code(name_or_code) -> int:
        if isinstance(name_or_code, int):
            return name_or_code
        try:
            return _BUTTON_CODES[str(name_or_code).lower()]
        except KeyError as exc:
            raise ValueError(f"Unsupported mouse button: {name_or_code!r}") from exc

    def button(self, name_or_code, pressed: bool) -> None:
        code = self._button_code(name_or_code)
        with self._lock:
            command = f"B {code} {1 if pressed else 0}"
            self._send_locked(command)
            (self._pressed_buttons.add if pressed else self._pressed_buttons.discard)(code)

    def scroll(self, dx: float = 0, dy: float = 0) -> None:
        self._send_pointer(f"S {int(round(dx))} {int(round(dy))}")

    def key(self, code: int, pressed: bool) -> None:
        code = int(code)
        with self._lock:
            self._send_locked(f"K {code} {1 if pressed else 0}")
            (self._pressed_keys.add if pressed else self._pressed_keys.discard)(code)

    def capture_screen(self, region=None):
        return self.capture.capture_screen(region)

    def release_all(self) -> None:
        with self._lock:
            self._release_all_locked()

    def _release_all_locked(self, *, allow_closing: bool = False) -> None:
        for code in tuple(self._pressed_keys):
            try:
                self._send_locked(f"K {code} 0", allow_closing=allow_closing)
            except HeadlessSwayError:
                logger.debug("Could not release virtual key %s", code)
            finally:
                self._pressed_keys.discard(code)
        for code in tuple(self._pressed_buttons):
            try:
                self._send_locked(f"B {code} 0", allow_closing=allow_closing)
            except HeadlessSwayError:
                logger.debug("Could not release virtual button %s", code)
            finally:
                self._pressed_buttons.discard(code)

    def close(self) -> None:
        with self._lock:
            process = self._process
            if process is None or self._closing:
                return
            self._closing = True
            self._release_all_locked(allow_closing=True)
            if process.poll() is None and process.stdin is not None:
                try:
                    self._send_locked("Q", allow_closing=True)
                except HeadlessSwayError:
                    pass
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        with self._lock:
            if process.stdin:
                process.stdin.close()
            if process.stdout:
                process.stdout.close()
            self._process = None


class HeadlessSwaySession:
    """Own a private headless Sway compositor, optional app, and input client.

    Applications launched with :meth:`launch_app` receive this session's
    Wayland socket and cannot send virtual input to the host desktop.
    """

    def __init__(
        self,
        *,
        width: int = 1280,
        height: int = 720,
        coordinate_origin: tuple[int, int] = (0, 0),
        visible: bool = False,
        sway_path: Optional[str] = None,
        helper_path: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        startup_timeout: float = 10.0,
        swaymsg_path: Optional[str] = None,
    ):
        if width <= 0 or height <= 0:
            raise ValueError("Headless output dimensions must be positive")
        self.width, self.height = int(width), int(height)
        self.coordinate_origin = (int(coordinate_origin[0]), int(coordinate_origin[1]))
        self.visible = bool(visible)
        self.host_window: Optional[dict] = None
        self.parent_env = dict(env or os.environ)
        self.sway_path = sway_path or _find_sway_path(self.parent_env)
        self.swaymsg_path = swaymsg_path or shutil.which("swaymsg")
        self.helper_path = helper_path
        self.startup_timeout = startup_timeout
        self.runtime_dir: Optional[str] = None
        self.wayland_display: Optional[str] = None
        self.sway_socket: Optional[str] = None
        self.output = "HEADLESS-1"
        self.env: Optional[dict[str, str]] = None
        self._process: Optional[subprocess.Popen] = None
        self._process_group = True
        self._log = None
        self._backend: Optional[WaylandVirtualInputBackend] = None
        self._apps = []

    def start(self):
        if self._process is not None:
            raise HeadlessSwayError("Sway session is already started")
        if not self.sway_path:
            raise HeadlessSwayError(private_sway_missing_error())
        if not self.swaymsg_path:
            raise HeadlessSwayError("swaymsg is required to launch apps into the isolated session")

        preferred_runtime = self.parent_env.get("XDG_RUNTIME_DIR")
        if preferred_runtime and os.access(preferred_runtime, os.W_OK | os.X_OK):
            base_dir = preferred_runtime
        else:
            base_dir = tempfile.gettempdir()
        self.runtime_dir = tempfile.mkdtemp(prefix="pytinytask-sway-", dir=base_dir)
        os.chmod(self.runtime_dir, 0o700)
        runtime = Path(self.runtime_dir)
        config = runtime / "sway.conf"
        cursor_theme = (self.parent_env.get("XCURSOR_THEME") or "default").strip()
        if not cursor_theme or not all(char.isalnum() or char in "_.-" for char in cursor_theme):
            cursor_theme = "default"
        try:
            cursor_size = int(self.parent_env.get("XCURSOR_SIZE", "24"))
        except (TypeError, ValueError):
            cursor_size = 24
        cursor_size = min(max(cursor_size, 16), 64)
        config.write_text(
            f"output * mode {self.width}x{self.height}\n"
            # The nested Wayland backend already receives desktop-transformed
            # motion. A second acceleration curve makes relative drags and
            # pointer-lock movement faster than the same movement outside.
            "input type:pointer {\n"
            "    accel_profile flat\n"
            "}\n"
            f"seat * xcursor_theme {cursor_theme} {cursor_size}\n"
            "seat * hide_cursor when-typing disable\n",
            encoding="utf-8",
        )

        child_env = self.parent_env.copy()
        sway_prefix = Path(self.sway_path).resolve().parent.parent
        private_wlroots = next((path for path in (
            sway_prefix / "lib64", sway_prefix / "lib"
        ) if (path / "libwlroots-0.19.so").exists()), None)
        if private_wlroots is not None:
            existing_library_path = child_env.get("LD_LIBRARY_PATH", "")
            child_env["LD_LIBRARY_PATH"] = os.pathsep.join(
                part for part in (str(private_wlroots), existing_library_path) if part
            )
        host_wayland = child_env.get("WAYLAND_DISPLAY")
        host_runtime = child_env.get("XDG_RUNTIME_DIR")
        if self.visible:
            if not host_wayland or not host_runtime:
                raise HeadlessSwayError("A Wayland desktop is required for a visible nested Sway session")
            try:
                from linuxio import compositor
                if compositor.get_bridge() is None:
                    raise HeadlessSwayError(
                        "Visible Sway target windows require KDE/KWin or the GNOME Shell bridge extension"
                    )
            except HeadlessSwayError:
                raise
            except Exception as exc:
                raise HeadlessSwayError(f"Could not connect to the compositor bridge for the visible Sway window: {exc}") from exc

        child_env.update({
            "XDG_RUNTIME_DIR": self.runtime_dir,
            "WLR_LIBINPUT_NO_DEVICES": "1",
            "XDG_SESSION_TYPE": "wayland",
        })
        if self.visible:
            # GPU apps (Vulkan/OpenGL) need a compositor renderer that can
            # import their accelerated Wayland buffers. Pixman made ordinary
            # widgets visible but caused GPU surfaces (notably Sober) to fail
            # presentation inside the nested compositor.
            child_env["WLR_RENDERER"] = "gles2"
        else:
            # Headless playback has no visible clients; keep its predictable,
            # low-dependency software renderer.
            child_env["WLR_RENDERER"] = "pixman"
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "SWAYSOCK", "WAYLAND_SOCKET"):
            child_env.pop(key, None)
        if self.visible:
            child_env.update({
                "WLR_BACKENDS": "wayland",
                "WLR_WL_OUTPUTS": "1",
                # wlroots connects to this absolute host socket while Sway
                # publishes its own socket inside the private runtime dir.
                "WAYLAND_DISPLAY": os.path.join(host_runtime, host_wayland),
            })
        else:
            child_env.update({
                "WLR_BACKENDS": "headless",
                "WLR_HEADLESS_OUTPUTS": "1",
                "WLR_HEADLESS_WIDTH": str(self.width),
                "WLR_HEADLESS_HEIGHT": str(self.height),
            })
        log_path = runtime / "sway.log"
        self._log = open(log_path, "wb")
        try:
            debug_sway = self.parent_env.get("PYTINYTASK_SWAY_DEBUG") == "1"
            launch_command = [self.sway_path]
            if debug_sway:
                launch_command.append("-d")
            launch_command.extend(("-c", str(config)))
            launch_env = child_env
            self._process = subprocess.Popen(
                launch_command,
                env=launch_env,
                stdin=subprocess.DEVNULL,
                stdout=self._log,
                stderr=subprocess.STDOUT,
                close_fds=True,
                start_new_session=self._process_group,
            )
            deadline = time.monotonic() + self.startup_timeout
            while time.monotonic() < deadline:
                if self._process.poll() is not None:
                    break
                ipc_sockets = [p for p in runtime.glob("sway-ipc.*.sock")
                               if stat.S_ISSOCK(p.stat().st_mode)]
                if ipc_sockets:
                    self.sway_socket = str(ipc_sockets[0])
                    sockets = [p for p in runtime.glob("wayland-*")
                               if stat.S_ISSOCK(p.stat().st_mode)]
                    if sockets:
                        self.wayland_display = sorted(sockets, key=lambda p: p.name)[0].name
                        break
                time.sleep(0.025)
            if self.wayland_display is None:
                detail = ""
                try:
                    detail = log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
                except OSError:
                    pass
                raise HeadlessSwayError(
                    "Sway did not create a private Wayland socket"
                    + (f": {detail.strip()}" if detail.strip() else "")
                )
            if self.sway_socket is None:
                raise HeadlessSwayError("Sway did not create its private IPC socket")
            if self.visible:
                self._prepare_visible_host_window()
            self.env = self.parent_env.copy()
            self.env.update({
                "XDG_RUNTIME_DIR": self.runtime_dir,
                "WAYLAND_DISPLAY": self.wayland_display,
                "XDG_SESSION_TYPE": "wayland",
                "GDK_BACKEND": "wayland",
                "QT_QPA_PLATFORM": "wayland",
                "SDL_VIDEODRIVER": "wayland",
            })
            for key in ("DISPLAY", "WAYLAND_SOCKET"):
                self.env.pop(key, None)
            if self.sway_socket:
                self.env["SWAYSOCK"] = self.sway_socket
            return self
        except Exception:
            self.close()
            raise

    def _prepare_visible_host_window(self) -> None:
        """Fit the nested compositor window to the desktop work area and map it."""
        from linuxio import compositor

        bridge = compositor.get_bridge()
        if bridge is None:
            raise HeadlessSwayError("Compositor bridge stopped responding while opening the visible target")
        deadline = time.monotonic() + min(self.startup_timeout, 8.0)
        host_window = None
        while time.monotonic() < deadline:
            for window in bridge.windows():
                if int(window.get("pid", 0) or 0) == int(self._process.pid):
                    host_window = window
                    break
            if host_window is not None:
                break
            if self._process.poll() is not None:
                break
            time.sleep(0.05)
        if host_window is None:
            raise HeadlessSwayError("The compositor did not expose the nested Sway window")

        bridge.activate_window(host_window["id"])
        time.sleep(0.15)
        host_window = next(
            (window for window in bridge.windows()
             if int(window.get("pid", 0) or 0) == int(self._process.pid)),
            host_window,
        )
        frame_x = int(host_window.get("x", 0))
        frame_y = int(host_window.get("y", 0))
        frame_w = int(host_window.get("w", self.width))
        frame_h = int(host_window.get("h", self.height))
        client_x = int(host_window.get("client_x", frame_x))
        client_y = int(host_window.get("client_y", frame_y))
        client_w = int(host_window.get("client_w", frame_w))
        client_h = int(host_window.get("client_h", frame_h))
        area_w = int(host_window.get("area_w", frame_w))
        area_h = int(host_window.get("area_h", frame_h))
        left_inset = max(0, client_x - frame_x)
        right_inset = max(0, frame_x + frame_w - client_x - client_w)
        top_inset = max(0, client_y - frame_y)
        bottom_inset = max(0, frame_y + frame_h - client_y - client_h)
        target_width = max(1, area_w - left_inset - right_inset)
        target_height = max(1, area_h - top_inset - bottom_inset)

        sway_env = self.parent_env.copy()
        sway_env.update({"XDG_RUNTIME_DIR": self.runtime_dir})
        if self.wayland_display:
            sway_env["WAYLAND_DISPLAY"] = self.wayland_display
        for key in ("DISPLAY", "SWAYSOCK", "WAYLAND_SOCKET"):
            sway_env.pop(key, None)
        try:
            subprocess.run(
                [self.swaymsg_path, "-s", self.sway_socket, "output", "*", "mode",
                 f"{target_width}x{target_height}"],
                env=sway_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            logger.debug("Could not fit nested Sway to the KDE work area", exc_info=True)
        time.sleep(0.15)
        bridge.maximize_window(host_window["id"])
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            current = next(
                (window for window in bridge.windows()
                 if int(window.get("pid", 0) or 0) == int(self._process.pid)),
                None,
            )
            if current:
                host_window = current
                if (
                    int(current.get("x", 0)) == int(current.get("area_x", 0))
                    and int(current.get("y", 0)) == int(current.get("area_y", 0))
                    and int(current.get("w", 0)) == int(current.get("area_w", 0))
                    and int(current.get("h", 0)) == int(current.get("area_h", 0))
                ):
                    break
            time.sleep(0.05)
        self.host_window = host_window
        self.coordinate_origin = (
            int(host_window.get("client_x", host_window.get("x", 0))),
            int(host_window.get("client_y", host_window.get("y", 0))),
        )
        try:
            output_result = subprocess.run(
                [self.swaymsg_path, "-s", self.sway_socket, "-t", "get_outputs", "-r"],
                env=sway_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
                check=False,
            )
            outputs = json.loads(output_result.stdout or "[]")
            active_output = next((item for item in outputs if item.get("active")), None)
            if active_output:
                rect = active_output.get("rect") or {}
                self.output = str(active_output.get("name") or self.output)
                self.width = max(1, int(rect.get("width", self.width)))
                self.height = max(1, int(rect.get("height", self.height)))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            logger.debug("Could not read nested Sway output geometry", exc_info=True)

    @property
    def input_backend(self) -> WaylandVirtualInputBackend:
        if self._backend is None:
            if not self.env or not self.runtime_dir or not self.wayland_display:
                raise HeadlessSwayError("Call start() before using the session backend")
            self._backend = WaylandVirtualInputBackend(
                self.runtime_dir,
                self.wayland_display,
                width=self.width,
                height=self.height,
                # Visible recording already stores target-local coordinates.
                # Keep host origin only for recorder/capture translation;
                # applying it again during playback offsets every pointer event.
                coordinate_origin=(0, 0) if self.visible else self.coordinate_origin,
                output=self.output,
                env=self.env,
                helper_path=self.helper_path,
            )
        return self._backend

    def close_input_backend(self) -> None:
        """Disconnect the injected pointer and keyboard while keeping Sway open."""
        backend = self._backend
        self._backend = None
        if backend is not None:
            backend.close()

    def focused_surface_origin(self) -> Optional[tuple[int, int]]:
        """Return the focused Wayland surface origin in Sway output coordinates."""
        if not self.swaymsg_path or not self.sway_socket or not self.env:
            return None
        try:
            result = subprocess.run(
                [self.swaymsg_path, "-s", self.sway_socket, "-t", "get_tree", "-r"],
                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, timeout=2, check=False,
            )
            if result.returncode != 0:
                return None
            root = json.loads(result.stdout or "{}")
        except (OSError, ValueError, subprocess.SubprocessError):
            logger.debug("Could not read focused Sway surface origin", exc_info=True)
            return None

        focused = None

        def visit(node):
            nonlocal focused
            if not isinstance(node, dict):
                return
            if node.get("focused") and (node.get("app_id") or node.get("window")):
                focused = node
            for child in node.get("nodes", []) + node.get("floating_nodes", []):
                visit(child)

        visit(root)
        if focused is None:
            return None
        rect = focused.get("rect") or {}
        window_rect = focused.get("window_rect") or {}
        try:
            return (
                int(rect.get("x", 0)) + int(window_rect.get("x", 0)),
                int(rect.get("y", 0)) + int(window_rect.get("y", 0)),
            )
        except (TypeError, ValueError):
            return None

    @property
    def target_running(self) -> bool:
        return any(app.poll() is None for app in self._apps)

    def launch_app(self, argv: Sequence[str], *, env: Optional[Mapping[str, str]] = None):
        if not self.env or not self._process or self._process.poll() is not None:
            raise HeadlessSwayError("Start the Sway session before launching an app")
        if not argv:
            raise ValueError("argv cannot be empty")
        app_env = self.env.copy()
        if env:
            app_env.update(env)

        # Launch through Sway so XWayland applications inherit the DISPLAY that
        # the compositor creates after startup. Native Wayland apps also work.
        token = uuid.uuid4().hex
        runtime = Path(self.runtime_dir)
        launcher = runtime / f"launch-{token}.py"
        pidfile = runtime / f"launch-{token}.pid"
        overrides = runtime / f"launch-{token}.env.json"
        launcher.write_text(
            "import json,os,sys\n"
            "pidfile,envfile=sys.argv[1:3]\n"
            "argv=json.loads(sys.argv[3])\n"
            "overrides=json.load(open(envfile,encoding='utf-8'))\n"
            # Keep the app and wrappers such as `flatpak run` in a private
            # process group so closing the target can reap the whole tree.
            "try:\n"
            "    os.setsid()\n"
            "except OSError:\n"
            "    if os.getpgrp() != os.getpid():\n"
            "        raise\n"
            "open(pidfile,'w',encoding='ascii').write(str(os.getpid()))\n"
            "for k,v in overrides.items():\n"
            "    os.environ.pop(k,None) if v is None else os.environ.__setitem__(k,str(v))\n"
            "os.execvpe(argv[0],argv,os.environ)\n",
            encoding="utf-8",
        )
        # Preserve Sway's generated DISPLAY while applying the private
        # session settings and caller-provided app overrides.
        overrides.write_text(json.dumps(app_env), encoding="utf-8")
        command = "exec --no-startup-id " + shlex.join([
            sys.executable, str(launcher), str(pidfile), str(overrides),
            json.dumps(list(argv)),
        ])
        try:
            result = subprocess.run(
                [self.swaymsg_path, "-s", self.sway_socket, command],
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise HeadlessSwayError(f"Could not launch app through Sway: {exc}") from exc
        if result.returncode != 0 or '"success": true' not in result.stdout.lower():
            raise HeadlessSwayError(
                "Sway rejected the app launch"
                + (f": {result.stderr.strip() or result.stdout.strip()}"
                   if result.stderr.strip() or result.stdout.strip() else "")
            )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not pidfile.exists():
            time.sleep(0.01)
        if not pidfile.exists():
            raise HeadlessSwayError("Sway accepted the launch but the app did not start")
        try:
            pid = int(pidfile.read_text(encoding="ascii").strip())
        except (OSError, ValueError) as exc:
            raise HeadlessSwayError("Could not read the launched app process ID") from exc
        app = _DetachedAppProcess(pid)
        launcher.unlink(missing_ok=True)
        pidfile.unlink(missing_ok=True)
        overrides.unlink(missing_ok=True)
        self._apps.append(app)
        return app

    def close(self) -> None:
        if self._backend is not None:
            self._backend.close()
            self._backend = None
        for app in reversed(self._apps):
            if app.poll() is None:
                try:
                    app.terminate()
                except (ProcessLookupError, OSError):
                    pass
                try:
                    app.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    try:
                        app.kill()
                    except (ProcessLookupError, OSError):
                        pass
                    try:
                        app.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        logger.warning(
                            "App process group %s remained after SIGKILL", app.pid
                        )
            if isinstance(app, _DetachedAppProcess):
                app.close()
        self._apps.clear()
        process = self._process
        if process is not None:
            if process.poll() is None and self.swaymsg_path and self.sway_socket and self.env:
                try:
                    subprocess.run(
                        [self.swaymsg_path, "-s", self.sway_socket, "exit"],
                        env=self.env,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=2,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    logger.debug("Could not request graceful Sway shutdown", exc_info=True)
            try:
                if process.poll() is None:
                    process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass

            if self._process_group:
                # Sway may exit while an Xwayland or renderer child remains.
                # Give those helpers a short grace period, then reap the
                # compositor's entire private process group.
                if not _wait_for_process_group_exit(process.pid, 0.5):
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    if process.poll() is None:
                        try:
                            process.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            pass
                    if not _wait_for_process_group_exit(process.pid, 1.0):
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        if process.poll() is None:
                            try:
                                process.wait(timeout=2)
                            except subprocess.TimeoutExpired:
                                logger.error("Sway process %s did not exit after SIGKILL", process.pid)
                        if not _wait_for_process_group_exit(process.pid, 1.0):
                            logger.error("Sway process group %s remained after SIGKILL", process.pid)
            elif process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
        self._process = None
        if self._log is not None:
            self._log.close()
            self._log = None
        runtime_dir = self.runtime_dir
        self.runtime_dir = None
        self.wayland_display = None
        self.sway_socket = None
        self.env = None
        if runtime_dir:
            shutil.rmtree(runtime_dir, ignore_errors=True)

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

