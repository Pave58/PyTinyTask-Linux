#!/usr/bin/env python3
"""Exercise isolated Player clicks, pointer lock, and cursor paths.

This test exercises real pointer lock through PyTinyTask's Player. The physical
host capture assertion comes from test_wayland_pointer_lock.py.

Run from the project root on a KDE/Wayland desktop with uinput permissions:
    PYTHONPATH=. .venv/bin/python tools/test_isolated_playback_direct.py
"""

from __future__ import annotations

from pathlib import Path
import json
import os
import shutil
import subprocess
import tempfile
import time

from core.action import Action, relative_mouse_path
from core.player import Player
from linuxio import keycodes as kc, kwin, system
from linuxio.headless_sway import HeadlessSwaySession

from test_wayland_pointer_lock import build_probe, read_measurements


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="pytinytask-direct-playback-") as temp:
        temp_path = Path(temp)
        probe = build_probe(temp_path)
        event_log = temp_path / "events.log"
        session = HeadlessSwaySession(
            width=1280, height=720, visible=True,
            startup_timeout=25,
            env={**os.environ, "PYTINYTASK_SWAY_DEBUG": "1"},
        )
        tracker = None
        try:
            session.start()
            tracker = kwin.get_tracker()
            if tracker is None or not tracker.acquire(wait=1.0):
                raise RuntimeError("Could not observe the real host cursor through KWin")
            host_cursor_path = []
            tracker_callback = lambda x, y, _t: host_cursor_path.append((x, y))
            tracker.listeners.append(tracker_callback)
            sway_env = session.env or {}
            rule = 'for_window [app_id="pytinytask-pointer-lock-probe"] floating enable'
            subprocess.run(
                [session.swaymsg_path, "-s", session.sway_socket, rule],
                env=sway_env, check=True, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=3,
            )
            session.launch_app([str(probe)], env={
                "PYTINYTASK_RELATIVE_LOG": str(event_log),
                "PYTINYTASK_PROBE_WINDOWED": "1",
            })
            deadline = time.monotonic() + 12
            state = []
            while time.monotonic() < deadline:
                if event_log.exists():
                    state, _, _, _ = read_measurements(event_log)
                    if "SURFACE_CONFIGURED" in state:
                        break
                time.sleep(0.03)
            if "SURFACE_CONFIGURED" not in state:
                raise RuntimeError(f"Probe did not start: {state}")

            result = subprocess.run(
                [session.swaymsg_path, "-s", session.sway_socket, "-t", "get_tree", "-r"],
                env=sway_env, check=True, capture_output=True, text=True, timeout=3,
            )
            tree = json.loads(result.stdout or "{}")

            def find_probe(node):
                if not isinstance(node, dict):
                    return None
                if node.get("app_id") == "pytinytask-pointer-lock-probe":
                    return node
                for child in node.get("nodes", []) + node.get("floating_nodes", []):
                    found = find_probe(child)
                    if found:
                        return found
                return None

            node = find_probe(tree)
            if not node:
                raise RuntimeError("Probe window missing from Sway tree")
            rect = node.get("rect") or {}
            origin_x = int(rect.get("x", 0))
            origin_y = int(rect.get("y", 0))
            system.move_to(
                session.coordinate_origin[0] + origin_x + int(rect.get("width", 0)) // 2,
                session.coordinate_origin[1] + origin_y + int(rect.get("height", 0)) // 2,
            )
            time.sleep(0.25)
            backend = session.input_backend
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                state, _, _, _ = read_measurements(event_log)
                if "LOCKED" in state:
                    break
                time.sleep(0.02)

            baseline_state, baseline_rows, baseline_buttons, baseline_motions = read_measurements(event_log)
            playback = relative_mouse_path([
                Action("move", 0.0, x=640, y=360,
                       game_mode_anchor=True, pointer_locked=True),
                Action("mouse_delta", 0.0, dx=12, dy=0),
                Action("click", 0.0, button="left", input_mode="relative"),
                Action("release", 0.0, button="left", input_mode="relative"),
                Action("mouse_delta", 0.75, dx=1, dy=0),
            ], preserve_anchors=True)
            player = Player(input_backend=backend)
            player.play(playback, 1, 1.0, background_mode=True, game_mode=True)
            time.sleep(0.2)
            screenshot_during_replay = False
            screenshot_path = os.environ.get("PYTINYTASK_TEST_REPLAY_SCREENSHOT")
            if screenshot_path and shutil.which("spectacle") and player.playing:
                subprocess.run(
                    ["spectacle", "--background", "--nonotify", "--pointer",
                     "--output", screenshot_path],
                    check=True, timeout=10,
                )
                screenshot_during_replay = True
                print(f"replay_pointer_screenshot={screenshot_path}", flush=True)
            finished = player.wait(timeout=5)
            time.sleep(0.12)
            final_state, final_rows, final_buttons, final_motions = read_measurements(event_log)
            click_events = final_buttons[len(baseline_buttons):]
            rel_events = final_rows[len(baseline_rows):]
            locked_playback_passed = (
                "LOCKED" in baseline_state and finished
                and click_events == [(kc.BTN_LEFT, 1), (kc.BTN_LEFT, 0)]
                and [row[2:] for row in rel_events] == [(12.0, 0.0), (1.0, 0.0)]
                and (not screenshot_path or screenshot_during_replay)
            )

            backend.key(kc.KEY_NAME_TO_CODE["F12"], True)
            backend.key(kc.KEY_NAME_TO_CODE["F12"], False)
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                free_state, _, _, _ = read_measurements(event_log)
                if "UNLOCKED" in free_state:
                    break
                time.sleep(0.02)

            visible_cursor_paths = {}
            path_points_by_mode = {
                False: [(500, 300), (540, 320), (580, 340), (620, 360)],
                True: [(660, 380), (700, 400), (740, 420), (780, 440)],
            }
            for game_mode, points in path_points_by_mode.items():
                before_samples = len(host_cursor_path)
                path_actions = [
                    Action("move", index * 0.18, x=x, y=y)
                    for index, (x, y) in enumerate(points)
                ]
                player.play(path_actions, 1, 1.0, background_mode=True,
                            game_mode=game_mode)
                path_finished = player.wait(timeout=5)
                expected_host_points = [
                    (session.coordinate_origin[0] + x,
                     session.coordinate_origin[1] + y)
                    for x, y in points
                ]
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    observed = host_cursor_path[before_samples:]
                    if observed and all(any(abs(actual[0] - expected[0]) <= 2
                                            and abs(actual[1] - expected[1]) <= 2
                                            for actual in observed)
                                        for expected in expected_host_points):
                        break
                    time.sleep(0.01)
                observed = host_cursor_path[before_samples:]
                path_visible = path_finished and all(
                    any(abs(actual[0] - expected[0]) <= 2
                        and abs(actual[1] - expected[1]) <= 2
                        for actual in observed)
                    for expected in expected_host_points
                )
                visible_cursor_paths[game_mode] = {
                    "passed": path_visible,
                    "expected": expected_host_points,
                    "observed": observed,
                }

            before_free_buttons = len(read_measurements(event_log)[2])
            before_free_motions = len(read_measurements(event_log)[3])
            free_actions = relative_mouse_path([
                Action("move", 0.0, x=640, y=360,
                       game_mode_anchor=True, game_mode_hybrid=True),
                Action("click", 0.0, x=640, y=360, button="left"),
                Action("release", 0.0, x=640, y=360, button="left"),
            ])
            player.play(free_actions, 1, 1.0, background_mode=True, game_mode=False)
            free_finished = player.wait(timeout=5)
            time.sleep(0.12)
            end_state, _, end_buttons, end_motions = read_measurements(event_log)
            free_clicks = end_buttons[before_free_buttons:]
            free_cursor = end_motions[-1] if len(end_motions) > before_free_motions else None
            expected_free_cursor = (
                640 - origin_x - int((node.get("window_rect") or {}).get("x", 0)),
                360 - origin_y - int((node.get("window_rect") or {}).get("y", 0)),
            )
            free_anchor_restored = bool(
                free_cursor is not None
                and abs(free_cursor[0] - expected_free_cursor[0]) <= 2
                and abs(free_cursor[1] - expected_free_cursor[1]) <= 2
            )
            free_cursor_passed = (
                free_finished and free_anchor_restored
                and free_clicks == [(kc.BTN_LEFT, 1), (kc.BTN_LEFT, 0)]
            )
            sway_log = Path(session.runtime_dir) / "sway.log"
            sway_log_text = sway_log.read_text(errors="replace") if sway_log.exists() else ""
            host_lock_confirmed = "Host compositor locked pointer" in sway_log_text
            locked_cursor_forced_visible = "Pointer lock active; keeping the real compositor cursor visible" in sway_log_text
            passed = (locked_playback_passed and free_cursor_passed
                      and host_lock_confirmed and locked_cursor_forced_visible
                      and all(result["passed"]
                              for result in visible_cursor_paths.values()))
            print(f"sway_binary={session.sway_path}")
            print(f"nested_app_lock_acquired={'LOCKED' in baseline_state}")
            print(f"player_finished={finished}")
            print(f"locked_playback_passed={locked_playback_passed} screenshot_during_replay={screenshot_during_replay}")
            print(f"playback_relative_events={rel_events}")
            print(f"playback_click_events={click_events}")
            print(f"host_pointer_lock_confirmed={host_lock_confirmed}")
            print(f"locked_cursor_forced_visible_during_replay={locked_cursor_forced_visible}")
            print(f"cursor_motions={baseline_motions} -> {final_motions}")
            print(f"free_cursor_playback_finished={free_finished}")
            print(f"free_cursor_expected={expected_free_cursor} actual={free_cursor}")
            print(f"free_cursor_anchor_restored={free_anchor_restored}")
            print(f"free_cursor_click_events={free_clicks}")
            for game_mode, result in visible_cursor_paths.items():
                print(f"free_cursor_path_game_mode_{game_mode}="
                      f"{result['passed']} expected={result['expected']} "
                      f"observed={result['observed']}")
            print(f"states={baseline_state} -> {final_state} -> {end_state}")
            print(f"result={'PASS' if passed else 'FAIL'}")
            return 0 if passed else 1
        finally:
            if tracker:
                tracker.release()
            session.close()


if __name__ == "__main__":
    raise SystemExit(main())
