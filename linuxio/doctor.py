"""Diagnostics: ``python -m linuxio.doctor`` (or ``./pytinytask.sh --doctor``).

Checks every capability PyTinyTask needs on *this* machine and prints how to fix
what is missing.  ``--test-input`` additionally moves the pointer to verify that
absolute positioning lands on the right pixels.
"""

from __future__ import annotations

import argparse
import glob
import grp
import os
import shutil
import sys
import time

OK, WARN, FAIL = "\033[32mOK  \033[0m", "\033[33mWARN\033[0m", "\033[31mFAIL\033[0m"
_results = {"ok": 0, "warn": 0, "fail": 0}


def report(level, title, detail=""):
    tag = level
    key = "ok" if level is OK else "warn" if level is WARN else "fail"
    _results[key] += 1
    print(f"[{tag}] {title}")
    if detail:
        for line in str(detail).splitlines():
            print(f"       {line}")


def check_session():
    session = os.environ.get("XDG_SESSION_TYPE") or ("wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11")
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "?")
    level = OK if session == "wayland" else WARN
    report(level, f"Session: {session} / {desktop}",
           "Wayland is the primary target; compositor-specific features are probed separately."
           if session != "wayland" else "")
    if os.environ.get("DISPLAY"):
        report(OK, f"DISPLAY={os.environ['DISPLAY']} (XWayland available for the Tk window)")
    else:
        report(FAIL, "No DISPLAY: Tk needs an X11 display (usually provided by XWayland on Wayland sessions)")


def check_evdev():
    from linuxio.evdev_input import InputHub
    hub = InputHub()
    hub.start()
    time.sleep(0.3)
    names = hub.device_names
    try:
        groups = [grp.getgrgid(g).gr_name for g in os.getgroups()]
    except Exception:
        groups = []
    if names:
        report(OK, f"Reading {len(names)} input devices", "\n".join(names[:12]))
    else:
        found = glob.glob("/dev/input/event*")
        report(FAIL, "No input device can be read",
               f"{len(found)} event nodes exist. Groups: {', '.join(groups)}\n"
               "Fix: launch PyTinyTask once and accept the permission setup, or run ./install.sh "
               "from the source tree (installs the udev rule that grants the active session access).")
    hub.stop()


def check_uinput():
    from linuxio.uinput import Injector, UInputError
    if not os.path.exists("/dev/uinput"):
        report(FAIL, "/dev/uinput missing",
               "Fix: load the uinput kernel module (sudo modprobe uinput) and launch PyTinyTask "
               "once to accept the permission setup; from a source checkout, run ./install.sh.")
        return None
    if not os.access("/dev/uinput", os.W_OK):
        report(FAIL, "/dev/uinput not writable",
               "Fix: launch PyTinyTask once and accept the permission setup (udev rule via pkexec); "
               "from a source checkout, run ./install.sh.")
        return None
    try:
        inj = Injector()
        report(OK, "Virtual input device created (playback will work)")
        return inj
    except UInputError as exc:
        report(FAIL, "Could not create the virtual device", str(exc))
        return None


def check_kwin():
    from linuxio import kwin
    bridge = kwin.get_bridge()
    if bridge is None:
        desktop = (os.environ.get("XDG_CURRENT_DESKTOP", "") + ":" +
                   os.environ.get("XDG_SESSION_DESKTOP", "")).upper()
        level = FAIL if "KDE" in desktop or "PLASMA" in desktop else WARN
        report(level, "KWin bridge unavailable",
               kwin.bridge_error() if level is FAIL else
               "Mouse recording needs this bridge for the exact pointer "
               "position; keyboard recording still works.")
        return None
    report(OK, f"KWin reachable on D-Bus (our service: {bridge.service})")
    try:
        pos = bridge.cursor_once(2.0)
        if pos:
            report(OK, f"Cursor position via KWin script: {pos}")
        else:
            report(FAIL, "KWin script loaded but no cursor position arrived",
                   "Check: journalctl --user -b | grep -i kwin ; Plasma 6 is required for cursorPosChanged.")
    except Exception as exc:
        report(FAIL, "Could not run the KWin cursor script", str(exc))
    try:
        screens = bridge.screens()
        if screens:
            report(OK, f"{len(screens)} monitor(s) from KWin",
                   "\n".join(f"{s['name']}: {s['w']}x{s['h']}+{s['x']}+{s['y']} scale {s['scale']}" for s in screens))
        else:
            report(WARN, "KWin returned no monitor info (falling back to kscreen-doctor/xrandr)")
        report(OK, f"{len(bridge.windows())} windows listed")
    except Exception as exc:
        report(WARN, "Monitor/window query failed", str(exc))
    return bridge


def check_gnome():
    from linuxio import gnome
    if gnome.extension_installed():
        enabled = gnome.extension_enabled()
        state_msg = "enabled" if enabled is True else "disabled" if enabled is False else "installed"
        report(OK if enabled is not False else WARN,
               f"GNOME bridge extension ({gnome.EXTENSION_UUID}) {state_msg}")
    else:
        report(WARN, f"GNOME bridge extension ({gnome.EXTENSION_UUID}) not installed",
               "Install it from PyTinyTask's settings, or copy packaging/gnome-extension/ "
               "to ~/.local/share/gnome-shell/extensions/.")
    bridge = gnome.get_bridge()
    if bridge is None:
        report(FAIL, "GNOME bridge unavailable", gnome.bridge_error() or "")
        return None
    if not gnome.capture_supported():
        # Reachable but exported by an older extension.js: GNOME Shell keeps
        # the module imported for the whole session even after the file on
        # disk is replaced, so only a new login loads the updated one.
        report(FAIL, "GNOME bridge is running an older extension (no CaptureScreen)",
               "The updated extension is on disk but GNOME Shell only loads it at login: "
               "log out and back in. Footage and image search are unavailable until then.")
        return bridge
    report(OK, f"GNOME Shell bridge reachable on D-Bus ({bridge.service})")
    try:
        pos = bridge.cursor_once(2.0)
        if pos:
            report(OK, f"Cursor position via GNOME bridge: {pos}")
        else:
            report(FAIL, "GNOME bridge did not return a cursor position")
    except Exception as exc:
        report(FAIL, "Could not query cursor position from GNOME bridge", str(exc))
    try:
        screens = bridge.screens()
        if screens:
            report(OK, f"{len(screens)} monitor(s) from GNOME Shell",
                   "\n".join(f"{s['name']}: {s['w']}x{s['h']}+{s['x']}+{s['y']} scale {s['scale']}" for s in screens))
        else:
            report(WARN, "GNOME bridge returned no monitor info (falling back to Mutter DisplayConfig)")
        report(OK, f"{len(bridge.windows())} windows listed")
    except Exception as exc:
        report(WARN, "Monitor/window query failed", str(exc))
    return bridge


def check_compositor():
    from linuxio import compositor
    if compositor.is_gnome():
        return check_gnome()
    return check_kwin()


def check_screen():
    from linuxio import compositor, screen
    rect = screen.get_virtual_screen_rect()
    report(OK, f"Virtual desktop: {rect[2]-rect[0]}x{rect[3]-rect[1]} at ({rect[0]},{rect[1]})")
    tools = ("busctl",) if compositor.is_gnome() else ("spectacle", "kscreen-doctor")
    for tool in tools:
        found = shutil.which(tool) is not None
        report(OK if found else WARN, f"{tool} {'found' if found else 'not found'}")
    t0 = time.perf_counter()
    try:
        img = screen.grab()
        dt = time.perf_counter() - t0
        report(OK, f"Screenshot via '{screen.capture_method()}': {img.size[0]}x{img.size[1]} in {dt:.2f}s")
    except Exception as exc:
        report(FAIL, "Screenshot failed (image recognition/footage will not work)", str(exc))


def check_layout():
    from linuxio.xkb import get_layout, detect_layout
    layout = get_layout()
    model, lay, var, _opt = detect_layout()
    if layout.available:
        keys = {c: layout.key_for_char(c) for c in ("\\", "[", "'")}
        report(OK, f"Keyboard layout: {lay}({var}) model {model}",
               "\n".join(f"{c!r} -> evdev {v[0]}" if v else f"{c!r} -> not on this layout" for c, v in keys.items()))
    else:
        report(WARN, "libxkbcommon not available: using the US layout for character keys")


def check_isolated_playback():
    from .headless_sway import _find_sway_path

    helper = os.path.join(os.path.dirname(__file__), "native", "wayland-input")
    missing = []
    # Resolve sway exactly like the launcher does (PYTINYTASK_SWAY override and
    # the private pointer-lock build), otherwise the doctor warns about a
    # "missing" sway the launcher can start just fine.
    if not _find_sway_path():
        missing.append("sway")
    for tool in ("swaymsg", "grim"):
        if not shutil.which(tool):
            missing.append(tool)
    if not os.path.isfile(helper) or not os.access(helper, os.X_OK):
        missing.append("compiled Wayland input helper")
    if missing:
        report(WARN, "Isolated Sway playback API unavailable",
               "Missing: " + ", ".join(missing) + ". Install sway, swaymsg and grim with your system's "
               "package manager; the input helper ships inside the AppImage (./build-wayland-input.sh "
               "rebuilds it from a source checkout).")
    else:
        report(OK, "Isolated Sway playback available in Settings (experimental; single macro only)")


def _probe(inj, bridge, rect, x, y):
    """Move to (x, y) and read back twice; returns (pos, stable)."""
    for _attempt in range(3):
        inj.move_absolute(x, y, rect)
        time.sleep(0.15)
        first = bridge.cursor_once(1.5)
        time.sleep(0.25)
        second = bridge.cursor_once(1.5)
        if first is None or second is None:
            return None, False
        if first == second:
            return second, True
    return second, False


def test_input(inj, bridge):
    from linuxio import screen
    if inj is None or bridge is None:
        report(WARN, "Skipping the pointer test (needs both uinput and the compositor bridge)")
        return
    print("\nPointer test: do NOT touch the mouse or touchpad until it finishes...")
    rect = screen.get_virtual_screen_rect()
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    worst, unstable, stable_count = 0, 0, 0
    for fx, fy in ((0.1, 0.1), (0.5, 0.5), (0.9, 0.9), (0.9, 0.1), (0.1, 0.9)):
        x, y = rect[0] + int(w * fx), rect[1] + int(h * fy)
        got, stable = _probe(inj, bridge, rect, x, y)
        if got is None:
            report(FAIL, "Pointer did not report back")
            return
        err = max(abs(got[0] - x), abs(got[1] - y))
        if stable:
            stable_count += 1
            worst = max(worst, err)
        else:
            unstable += 1
        note = "" if stable else "   <- pointer kept moving (touched by hand / another program?)"
        print(f"       asked ({x},{y}) -> got {got}  error {err}px{note}")
    if unstable:
        report(WARN, f"{unstable} probe(s) were disturbed by something else moving the pointer",
               "Run it again without touching the mouse/touchpad (rest your hands off the laptop).")
    if worst == 0 and unstable and stable_count == 0:
        report(WARN, "Pointer positioning test inconclusive: every probe was disturbed",
               "Run it again without touching the mouse/touchpad.")
    elif worst <= 1:
        if not unstable:
            report(OK, "Absolute pointer positioning is exact")
        else:
            report(OK, "Stable probes were exact (within 1px)")
    elif worst <= 4:
        report(WARN, f"Pointer positioning off by up to {worst}px (auto-calibration will compensate)")
    else:
        report(FAIL, f"Pointer positioning off by {worst}px",
               "Try PYTINYTASK_UINPUT_SPLIT=1 (separate absolute device) and run again.")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="PyTinyTask Linux diagnostics")
    parser.add_argument("--test-input", action="store_true", help="move the pointer to verify positioning")
    args = parser.parse_args(argv)
    print("PyTinyTask diagnostics\n")
    check_session()
    check_evdev()
    inj = check_uinput()
    try:
        bridge = check_compositor()
        check_screen()
        check_layout()
        check_isolated_playback()
        if args.test_input:
            test_input(inj, bridge)
        else:
            print("\n(run with --test-input to also verify pointer positioning; it will move your mouse)")
    finally:
        if inj is not None:
            inj.close()
    print(f"\n{_results['ok']} ok, {_results['warn']} warnings, {_results['fail']} failures")
    return 1 if _results["fail"] else 0


if __name__ == "__main__":
    sys.exit(main())
