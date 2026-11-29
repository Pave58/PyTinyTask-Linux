#!/usr/bin/env python3
"""Measure locked Wayland pointer deltas against REL_X injected through uinput.

Run from the project root on a KDE/Wayland desktop with /dev/uinput access:
    PYTHONPATH=. .venv/bin/python tools/test_wayland_pointer_lock.py
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import statistics

from linuxio.headless_sway import HeadlessSwaySession
from linuxio.uinput import VirtualDevice
from linuxio import keycodes as kc, kwin


ROOT = Path(__file__).resolve().parents[1]
PROBE_SOURCE = ROOT / "tools" / "wayland_pointer_lock_probe.c"


def build_probe(build_dir: Path) -> Path:
    scanner = shutil.which("wayland-scanner")
    compiler = shutil.which("cc") or shutil.which("gcc")
    pkg_config = shutil.which("pkg-config")
    if not scanner or not compiler or not pkg_config:
        raise RuntimeError("Install wayland-scanner, a C compiler, and pkg-config first")

    data_dir = subprocess.check_output(
        [pkg_config, "--variable=pkgdatadir", "wayland-protocols"], text=True
    ).strip()
    protocols = {
        "xdg-shell": Path(data_dir) / "stable/xdg-shell/xdg-shell.xml",
        "pointer-constraints-unstable-v1": Path(data_dir)
        / "unstable/pointer-constraints/pointer-constraints-unstable-v1.xml",
        "relative-pointer-unstable-v1": Path(data_dir)
        / "unstable/relative-pointer/relative-pointer-unstable-v1.xml",
    }
    generated = []
    for name, xml in protocols.items():
        header = build_dir / f"{name}-client-protocol.h"
        code = build_dir / f"{name}-protocol.c"
        subprocess.run([scanner, "client-header", str(xml), str(header)], check=True)
        subprocess.run([scanner, "private-code", str(xml), str(code)], check=True)
        generated.append(code)

    flags = subprocess.check_output(
        [pkg_config, "--cflags", "--libs", "wayland-client"], text=True
    ).split()
    binary = build_dir / "wayland-pointer-lock-probe"
    subprocess.run(
        [compiler, "-O2", "-Wall", "-Wextra", "-Wno-unused-parameter",
         f"-I{build_dir}", str(PROBE_SOURCE), *map(str, generated),
         *flags, "-o", str(binary)],
        check=True,
    )
    return binary


def read_measurements(log_path: Path):
    rows = []
    state = []
    buttons = []
    motions = []
    for line in log_path.read_text(errors="replace").splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[1] in {
            "LOCKED", "UNLOCKED", "LOCK_REQUESTED", "LOCK_TOGGLE_KEY", "DONE",
            "POINTER_ENTER_CURSOR_HIDDEN", "SURFACE_CONFIGURED",
        }:
            state.append(fields[1])
        elif len(fields) == 7 and fields[1] == "REL":
            rows.append((float(fields[2]), float(fields[3]),
                         float(fields[5]), float(fields[6])))
        elif len(fields) == 4 and fields[1] == "BUTTON":
            buttons.append((int(fields[2]), int(fields[3])))
        elif len(fields) == 4 and fields[1] == "MOTION":
            motions.append((float(fields[2]), float(fields[3])))
    return state, rows, buttons, motions


def relative_event_times(log_path: Path) -> list[int]:
    if not log_path.exists():
        return []
    times = []
    for line in log_path.read_text(errors="replace").splitlines():
        fields = line.split()
        if len(fields) == 7 and fields[1] == "REL":
            times.append(int(fields[0]))
    return times


def emit_and_measure_relative(mouse, log_path: Path, axis: int, delta: int):
    before = len(relative_event_times(log_path))
    injected_ns = time.monotonic_ns()
    mouse.emit([(kc.EV_REL, axis, delta)])
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        times = relative_event_times(log_path)
        if len(times) > before:
            return times[before] - injected_ns
        time.sleep(0.001)
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pulses", type=int, default=12,
                        help="number of +12/-12 kernel motion events per direction")
    parser.add_argument("--test-lock-region-center", action="store_true",
                        help="verify Sway warps the host cursor to the app's requested lock point")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="pytinytask-pointer-lock-") as temp:
        temp_path = Path(temp)
        probe = build_probe(temp_path)
        log_path = temp_path / "relative-events.log"
        session = HeadlessSwaySession(
            width=1280, height=720, visible=True,
            startup_timeout=25,
            env={**os.environ, "PYTINYTASK_SWAY_DEBUG": "1"},
        )
        mouse = None
        tracker = None
        host_positions = []
        lock_position_actual = None
        host_pointer_before_lock = None
        relock_positions = []
        expected_locked_motion = []
        unlock_jump = 0.0
        unlocked_motion = 0.0
        cursor_release_jump = 0.0
        button_events = []
        motions = []
        input_to_relative_ms = []
        input_to_host_cursor_ms = []
        relative_event_ranges = []
        try:
            session.start()
            tracker = kwin.get_tracker()
            if tracker is None or not tracker.acquire(wait=1.0):
                raise RuntimeError("Could not observe the host pointer through KWin")
            mouse = VirtualDevice(
                "PyTinyTask Pointer Lock Measurement",
                keys=[kc.BTN_LEFT, kc.BTN_RIGHT, kc.KEY_NAME_TO_CODE["F12"]],
                rel=[kc.REL_X, kc.REL_Y],
            )
            bridge = kwin.get_bridge()
            screens = bridge.screens() if bridge else []
            screen = next((s for s in screens if s["x"] <= tracker.pos[0] < s["x"] + s["w"]
                           and s["y"] <= tracker.pos[1] < s["y"] + s["h"]), None)
            if screen is None and screens:
                screen = screens[0]
            if screen is None:
                raise RuntimeError("KWin did not report a screen for pointer centering")
            if args.test_lock_region_center:
                lock_center = (
                    session.coordinate_origin[0] + 640,
                    session.coordinate_origin[1] + 360,
                )
                target = (lock_center[0] + 80, lock_center[1] + 40)
            else:
                lock_center = (screen["x"] + screen["w"] // 2,
                               screen["y"] + screen["h"] // 2)
                target = lock_center
            for _ in range(12):
                current = tracker.pos
                dx, dy = target[0] - current[0], target[1] - current[1]
                if abs(dx) <= 2 and abs(dy) <= 2:
                    break
                before = tracker.count
                mouse.emit([(kc.EV_REL, kc.REL_X, dx), (kc.EV_REL, kc.REL_Y, dy)])
                deadline = time.monotonic() + 0.5
                while tracker.count == before and time.monotonic() < deadline:
                    time.sleep(0.005)
            if tracker.pos is None or abs(tracker.pos[0] - target[0]) > 60 or abs(tracker.pos[1] - target[1]) > 60:
                raise RuntimeError(f"Could not center host pointer: target={target}, actual={tracker.pos}")
            host_pointer_before_lock = tracker.pos
            initial_distance_from_lock = ((host_pointer_before_lock[0] - lock_center[0]) ** 2
                                          + (host_pointer_before_lock[1] - lock_center[1]) ** 2) ** 0.5
            if args.test_lock_region_center and initial_distance_from_lock < 30:
                raise RuntimeError(
                    "Pointer-warp test did not begin away from the requested lock point: "
                    f"start={host_pointer_before_lock}, lock_point={lock_center}"
                )
            time.sleep(0.15)
            session.launch_app(
                [str(probe)], env={
                    "PYTINYTASK_RELATIVE_LOG": str(log_path),
                    **({"PYTINYTASK_PROBE_LOCK_CENTER": "1"}
                       if args.test_lock_region_center else {}),
                }
            )
            deadline = time.monotonic() + 15
            state = []
            while time.monotonic() < deadline:
                if log_path.exists():
                    state, _, _, _ = read_measurements(log_path)
                    if "LOCKED" in state:
                        break
                time.sleep(0.05)
            if "LOCKED" not in state:
                raise RuntimeError(f"The native Wayland client did not acquire lock: {state}")

            screenshot_path = os.environ.get("PYTINYTASK_TEST_LOCK_SCREENSHOT")
            if screenshot_path and shutil.which("spectacle"):
                subprocess.run(
                    ["spectacle", "--background", "--nonotify", "--pointer",
                     "--output", screenshot_path],
                    check=True, timeout=10,
                )
                print(f"locked_pointer_screenshot={screenshot_path}", flush=True)

            host_positions.append(tracker.pos)
            time.sleep(0.3)
            lock_position_actual = tracker.pos
            host_positions[0] = lock_position_actual
            lock_position_ok = (
                lock_position_actual is not None
                and ((lock_position_actual[0] - lock_center[0]) ** 2
                     + (lock_position_actual[1] - lock_center[1]) ** 2) ** 0.5 <= 3.0
            ) if args.test_lock_region_center else True

            def send_locked_motion(axis, delta):
                start_index = len(relative_event_times(log_path))
                latency = emit_and_measure_relative(mouse, log_path, axis, delta)
                # One physical packet can produce multiple Wayland relative
                # callbacks while wlroots settles a locked cursor. Drain the
                # complete batch before attributing it to the next packet.
                quiet_since = time.monotonic()
                previous_count = len(relative_event_times(log_path))
                deadline = time.monotonic() + 0.15
                while time.monotonic() < deadline:
                    time.sleep(0.005)
                    count = len(relative_event_times(log_path))
                    if count != previous_count:
                        previous_count = count
                        quiet_since = time.monotonic()
                    elif time.monotonic() - quiet_since >= 0.02:
                        break
                relative_event_ranges.append((
                    start_index, previous_count,
                    (delta, 0) if axis == kc.REL_X else (0, delta),
                ))
                return latency

            locked_events = (
                [(kc.REL_X, dx) for dx in [12] * args.pulses + [-12] * args.pulses]
                + [(kc.REL_Y, dy) for dy in [8] * args.pulses + [-8] * args.pulses]
            )
            for axis, delta in locked_events:
                expected_locked_motion.append((delta, 0) if axis == kc.REL_X else (0, delta))
                latency_ns = send_locked_motion(axis, delta)
                if latency_ns is not None:
                    input_to_relative_ms.append(latency_ns / 1_000_000)
                host_positions.append(tracker.pos)

            # Exercise ordinary clicks and right-button camera dragging while
            # the native Wayland client holds the pointer lock.
            mouse.emit([(kc.EV_KEY, kc.BTN_LEFT, 1)])
            time.sleep(0.05)
            mouse.emit([(kc.EV_KEY, kc.BTN_LEFT, 0)])
            mouse.emit([(kc.EV_KEY, kc.BTN_RIGHT, 1)])
            for dx in (7, -4, 6):
                expected_locked_motion.append((dx, 0))
                latency_ns = send_locked_motion(kc.REL_X, dx)
                if latency_ns is not None:
                    input_to_relative_ms.append(latency_ns / 1_000_000)
                host_positions.append(tracker.pos)
            mouse.emit([(kc.EV_KEY, kc.BTN_RIGHT, 0)])
            time.sleep(0.5)

            # Toggle the same lock used by shift-lock and camera drag. Unlock
            # must leave the host cursor where it was; ordinary motion should
            # then move it, and re-locking must capture it again.
            before_unlock = tracker.pos
            toggle_key = kc.KEY_NAME_TO_CODE["F12"]
            mouse.emit([(kc.EV_KEY, toggle_key, 1)])
            mouse.emit([(kc.EV_KEY, toggle_key, 0)])
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                state, rows, button_events, motions = read_measurements(log_path)
                if state.count("UNLOCKED") >= 1:
                    break
                time.sleep(0.02)
            if state.count("UNLOCKED") < 1:
                raise RuntimeError(f"The probe did not release pointer lock: {state}")
            time.sleep(0.1)
            unlocked_pos = tracker.pos
            unlock_jump = ((unlocked_pos[0] - before_unlock[0]) ** 2
                           + (unlocked_pos[1] - before_unlock[1]) ** 2) ** 0.5

            motion_count = len(motions)
            host_event_count = tracker.count
            host_injected_ns = time.monotonic_ns()
            mouse.emit([(kc.EV_REL, kc.REL_X, 8), (kc.EV_REL, kc.REL_Y, 0)])
            host_deadline = time.monotonic() + 0.5
            while tracker.count == host_event_count and time.monotonic() < host_deadline:
                time.sleep(0.001)
            if tracker.count > host_event_count:
                input_to_host_cursor_ms.append((tracker.pos_ns - host_injected_ns) / 1_000_000)
            time.sleep(0.2)
            unlocked_end = tracker.pos
            unlocked_motion = ((unlocked_end[0] - unlocked_pos[0]) ** 2
                               + (unlocked_end[1] - unlocked_pos[1]) ** 2) ** 0.5
            state, rows, button_events, motions = read_measurements(log_path)
            saw_unlocked_motion = len(motions) > motion_count
            if saw_unlocked_motion and motion_count > 0:
                prior = motions[motion_count - 1]
                first_after_unlock = motions[motion_count]
                cursor_release_jump = ((first_after_unlock[0] - prior[0]) ** 2
                                       + (first_after_unlock[1] - prior[1]) ** 2) ** 0.5

            mouse.emit([(kc.EV_KEY, toggle_key, 1)])
            mouse.emit([(kc.EV_KEY, toggle_key, 0)])
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                state, rows, button_events, motions = read_measurements(log_path)
                if state.count("LOCKED") >= 2:
                    break
                time.sleep(0.02)
            if state.count("LOCKED") < 2:
                raise RuntimeError(f"The probe did not reacquire pointer lock: {state}")
            relock_positions.append(tracker.pos)
            for dx in (6, -6):
                expected_locked_motion.append((dx, 0))
                latency_ns = send_locked_motion(kc.REL_X, dx)
                if latency_ns is not None:
                    input_to_relative_ms.append(latency_ns / 1_000_000)
                relock_positions.append(tracker.pos)
            time.sleep(0.3)
            state, rows, button_events, motions = read_measurements(log_path)
        finally:
            if log_path.exists():
                probe_diagnostic = Path(tempfile.gettempdir()) / "pytinytask-probe-test.log"
                shutil.copyfile(log_path, probe_diagnostic)
                print(f"probe_log={probe_diagnostic}", flush=True)
            if session.runtime_dir:
                sway_log = Path(session.runtime_dir) / "sway.log"
                if sway_log.exists():
                    diagnostic = Path(tempfile.gettempdir()) / "pytinytask-sway-pointer-test.log"
                    shutil.copyfile(sway_log, diagnostic)
                    print(f"sway_log={diagnostic}", flush=True)
            if mouse:
                mouse.close()
            if tracker:
                tracker.release()
            session.close()

    input_abs = args.pulses * 24 + 17 + 12
    input_abs_y = args.pulses * 16
    received_abs_x = sum(abs(row[2]) for row in rows)
    received_abs_y = sum(abs(row[3]) for row in rows)
    accelerated_abs_x = sum(abs(row[0]) for row in rows)
    accelerated_abs_y = sum(abs(row[1]) for row in rows)
    received_net_x = sum(row[2] for row in rows)
    received_net_y = sum(row[3] for row in rows)
    accelerated_net_x = sum(row[0] for row in rows)
    accelerated_net_y = sum(row[1] for row in rows)
    ratio_x = received_abs_x / input_abs if input_abs else 0.0
    valid_positions = [point for point in host_positions if point is not None]
    host_cursor_motion = 0.0
    for positions in (valid_positions, relock_positions):
        points = [point for point in positions if point is not None]
        if points:
            start_x, start_y = points[0]
            host_cursor_motion = max(
                host_cursor_motion,
                max(((x - start_x) ** 2 + (y - start_y) ** 2) ** 0.5
                    for x, y in points),
            )
    ratio_y = received_abs_y / input_abs_y if input_abs_y else 0.0
    expected_buttons = {(kc.BTN_LEFT, 1), (kc.BTN_LEFT, 0),
                        (kc.BTN_RIGHT, 1), (kc.BTN_RIGHT, 0)}
    button_ok = (
        len(button_events) == len(expected_buttons)
        and set(button_events) == expected_buttons
        and all(button_events.count(event) == 1 for event in expected_buttons)
    )
    direction_ok = len(relative_event_ranges) == len(expected_locked_motion)
    for start, end, (expected_x, expected_y) in relative_event_ranges:
        packet_rows = rows[start:end]
        packet_x = sum(row[2] for row in packet_rows)
        packet_y = sum(row[3] for row in packet_rows)
        if not packet_rows or (expected_x and packet_x * expected_x <= 0) or (expected_y and packet_y * expected_y <= 0):
            direction_ok = False
            break
    relative_latency_p50 = statistics.median(input_to_relative_ms) if input_to_relative_ms else 0.0
    relative_latency_p95 = sorted(input_to_relative_ms)[int((len(input_to_relative_ms) - 1) * 0.95)] if input_to_relative_ms else 0.0
    sway_diagnostic = Path("/tmp/pytinytask-sway-pointer-test.log")
    sway_log_text = sway_diagnostic.read_text(errors="replace") if sway_diagnostic.exists() else ""
    host_lock_confirmed = "Host compositor locked pointer" in sway_log_text
    locked_cursor_forced_visible = "Pointer lock active; keeping the real compositor cursor visible" in sway_log_text
    passed = (len(rows) >= 50 and received_abs_x > 0 and received_abs_y > 0 and direction_ok
              and host_cursor_motion <= 1.0 and unlock_jump <= 1.0
              and 1.0 <= unlocked_motion <= 40.0 and saw_unlocked_motion
              and button_ok and state.count("LOCKED") >= 2
              and state.count("UNLOCKED") >= 1
              and host_lock_confirmed and locked_cursor_forced_visible
              and lock_position_ok)
    print(f"lock_acquired={'LOCKED' in state}")
    print(f"input_motion_abs_rel_x={input_abs} input_motion_net_rel_x=9")
    print(f"wayland_events={len(rows)} output_abs_raw_x={received_abs_x:.3f} output_net_raw_x={received_net_x:.3f}")
    print(f"output_abs_raw_y={received_abs_y:.3f} output_net_raw_y={received_net_y:.3f}")
    print(f"output_abs_accelerated_x={accelerated_abs_x:.3f} output_net_accelerated_x={accelerated_net_x:.3f}")
    print(f"output_abs_accelerated_y={accelerated_abs_y:.3f} output_net_accelerated_y={accelerated_net_y:.3f}")
    print(f"output_to_input_ratio_x={ratio_x:.3f}")
    print(f"output_to_input_ratio_y={ratio_y:.3f}")
    print(f"relative_motion_directions_match={direction_ok}")
    print(f"host_cursor_max_displacement_px={host_cursor_motion:.3f}")
    print(f"unlock_cursor_jump_px={unlock_jump:.3f}")
    print(f"in_app_cursor_release_jump_px={cursor_release_jump:.3f}")
    print("in_app_cursor_release_jump_is_diagnostic_only=True")
    print(f"host_pointer_lock_confirmed={host_lock_confirmed}")
    print(f"locked_cursor_forced_visible={locked_cursor_forced_visible}")
    print(f"requested_lock_position_reached={lock_position_ok}")
    if args.test_lock_region_center:
        print(f"host_pointer_before_lock={host_pointer_before_lock}")
        print(f"requested_lock_center={lock_center} actual={lock_position_actual}")
    print(f"unlocked_cursor_motion_px={unlocked_motion:.3f} unlocked_pointer_motion_event={saw_unlocked_motion}")
    print(f"input_to_relative_event_ms_count={len(input_to_relative_ms)} p50={relative_latency_p50:.3f} p95={relative_latency_p95:.3f} max={max(input_to_relative_ms, default=0.0):.3f}")
    print(f"input_to_host_cursor_update_ms={input_to_host_cursor_ms}")
    print(f"mouse_button_events={button_events!r} mouse_buttons_pass={button_ok}")
    print("first_raw_deltas=" + repr([row[2:] for row in rows[:8]]))
    print("first_accelerated_deltas=" + repr([row[:2] for row in rows[:8]]))
    print(f"result={'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
