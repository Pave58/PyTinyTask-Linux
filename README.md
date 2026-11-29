# PyTinyTask — Linux / Wayland port

A macro recorder and player for **Linux Wayland** (KDE Plasma and GNOME, across **Fedora**, **Ubuntu**, **Debian**, **Arch Linux**, and derivatives). It records your mouse and keyboard actions and replays them automatically. Plasma, GNOME, and wlroots desktops have compositor-specific cursor, window, monitor, and capture backends; run `--doctor` to see which capabilities are available.

This is a port of [Pave58/PyTinyTask](https://github.com/Pave58/PyTinyTask) (Windows) to Linux.
Wayland is the primary target; the Windows-only parts (pynput, pywin32, Win32 raw input and
SendInput, GDI screen capture) were replaced by Wayland-capable backends. Macro files stay
compatible in both directions (they keep storing Windows virtual-key codes and scan codes).

Main features:

- Record mouse movement, clicks, drags, scrolls and keystrokes — globally, in any app.
- Replay macros with loop count, adjustable speed and a delay before the first loop and between later loops.
- Image recognition actions can click once, wait, or keep watching and click once each time a chosen image appears. A repeated click with Watch duration `0` waits for the first appearance, clicks once, then continues; a positive duration watches repeatedly for that long, while “Until stopped” enables continuous monitoring.
- Image action properties let you replace the template, edit match settings and search region, and set the click point on an image preview. Image conditions support matching any configured image (OR) or all configured images (AND).
- Vision If actions can run selected timeline actions in Then/Else blocks: multi-select the IF with its branch actions and assign the selection in Properties. The IF Properties panel also has a shortcut to add a click of the matched image to Then, without repeating the IF targets.
- A visual editor to create and edit macros by hand.
- Playlists to play several macros in sequence.
- Customizable hotkeys.

---

## Download & Install (Fedora, Ubuntu, Debian, Arch)

> **Note:** `install-fedora.sh` has been replaced by the unified `install.sh` script and removed.

### Option 1: 1-Click AppImage (Recommended for End Users)

1. Download `PyTinyTask-x86_64.AppImage` from **GitHub Releases**.
2. Make it executable (or enable *Allow executing file as program* in your file manager) and double-click it:
   ```bash
   chmod +x PyTinyTask-x86_64.AppImage
   ./PyTinyTask-x86_64.AppImage
   ```
3. On first launch, PyTinyTask opens a **First-Run Setup** window so you can grant global input access (`pkexec` password prompt), install the GNOME Shell bridge extension (on GNOME), and add the app to your application menu — all without opening a terminal.
   - *Fallback if FUSE is missing (some Ubuntu/Debian setups):* `./PyTinyTask-x86_64.AppImage --appimage-extract-and-run`.
   - **Updating:** Download the new `PyTinyTask-x86_64.AppImage` and replace the old file. Your macros, templates, keybinds, and settings are stored in `~/.local/share/pytinytask` and are preserved across updates.

To build the AppImage yourself from source (bundles only runtime code, never local macros, templates, logs, or tests):

```bash
./packaging/build-appimage.sh
```

Build-host requirements: python3 (with venv, pip and tkinter), gcc, wayland-scanner,
pkg-config, patchelf and curl. Build on the oldest distro you support (the bundled
binaries require that host's glibc or newer at runtime) — CI builds on Ubuntu 22.04
so the released AppImage also runs on Debian/Ubuntu, Arch and Fedora.

### Option 2: From Source (`install.sh`)

1. Download or clone the repository and enter the `PyTinyTask-LINUX` folder:

```bash
git clone https://github.com/Pave58/PyTinyTask-LINUX.git
cd PyTinyTask-LINUX
./install.sh
```

2. Or, if you already downloaded the folder, simply run `./pytinytask.sh` (or `./install.sh`).
The launcher opens setup in a terminal when dependencies are missing, so the administrator password
prompt is visible. `install.sh` automatically detects your distribution (`dnf` on Fedora/derivatives,
`apt-get` on Ubuntu/Debian, `pacman` on Arch/derivatives), installs system packages, creates `.venv`,
builds the isolated Wayland input helper, configures global input access (`udev` + `uinput`),
installs the bundled GNOME Shell bridge extension when running on GNOME, and adds PyTinyTask to
the application menu.

```bash
./pytinytask.sh            # or launch "PyTinyTask" from the application menu
./pytinytask.sh --doctor   # diagnose permissions, KWin/GNOME bridge, screenshots, keyboard layout
```

If you are on **GNOME Wayland (GNOME 45+)** and this is your first install, log out and log back in
once so GNOME Shell loads `pytinytask-bridge@pytinytask.org`.

### Uninstall / Remove

To cleanly remove PyTinyTask's system integration (desktop menu entry, GNOME Shell extension,
`/etc/udev/rules.d/70-pytinytask-uinput.rules`, `/etc/modules-load.d/pytinytask-uinput.conf`,
`.venv`, and the compiled `wayland-input` binary):

```bash
./install.sh --uninstall
```

Afterwards, you can delete the `PyTinyTask-LINUX` folder.

`./pytinytask.sh --doctor --test-input` also moves your mouse to verify that absolute
positioning lands on the right pixels.

### Why special permissions?

Wayland deliberately does not let ordinary programs watch or fake global input. PyTinyTask
therefore talks to the kernel input layer directly:

| What | How | Permission |
|---|---|---|
| Record keys / buttons / scroll, global hotkeys | reads `/dev/input/event*` | active-seat udev ACL |
| Replay macros | virtual keyboard+mouse via `/dev/uinput` | active-seat udev ACL + `uinput` module |
| Where the cursor is | a tiny script loaded into KWin (`workspace.cursorPos`) that reports over D-Bus | none |
| Screenshots (image search, footage) | KWin's D-Bus screenshot interface first; portal and other tools are fallbacks | desktop permission |

**Privacy note:** global macro recording must be able to read physical keyboard events, which
is also a capability used by keyloggers. Setup grants device ACLs to the active local desktop
session through udev/logind instead of adding the account permanently to the broad `input` group.
The access ends when the user logs out.

---

## How to use

Recording:

1. Press the record hotkey (default **F8**) to start.
2. Do the actions you want to capture.
3. Press the record hotkey again to stop, then save the macro.

Playing:

1. Open a saved macro and set your options (loops, speed, delay).
2. Press the play hotkey (default **F12**) to start / stop.
3. Press the pause hotkey (default **F9**) to pause or resume.

Hotkeys are configurable in the app (and in `config.json`). A single character such as `\`
is resolved against your **actual keyboard layout** (ABNT2 is supported), so `[` or `'` land
on the key that really types them.

---

## What changed compared to Windows

| Feature | Linux behavior |
|---|---|
| Mouse path / clicks | Positions come from KWin, i.e. exactly what you saw on screen. Playback uses an absolute virtual pointer, with an automatic calibration on first use. |
| Game mode (cursor locked by a game) | Detected automatically: raw deltas are stored as `mouse_delta` only while the compositor is *not* moving the cursor. |
| Keyboard | Physical keys (scan codes) are recorded and replayed, so layouts do not matter. |
| Hidden input to an already-running desktop window | Not supported by Wayland; macros play on the active desktop. |
| Isolated Sway target | Experimental. Launches a new app in a visible nested Sway window or a hidden headless session; visible recording currently requires KDE/KWin. |
| Screen footage | Low rate: screenshots are requested directly from KWin when available, avoiding a new Spectacle process for each frame. |
| Window capture in the editor | Raises the window through KWin and crops a screenshot. |
| `Run.bat`, `precision_bench` | Replaced by `pytinytask.sh` / `install.sh` (`install-fedora.sh` removed); benchmark tool removed. |

Wayland is the target across Fedora desktops. Monitor geometry comes from KWin on Plasma,
Mutter's display configuration on GNOME, and `wlr-randr` on wlroots desktops, with system
metadata as fallback. Screenshots use the
desktop portal, with `grim` and other installed backends as fallbacks. Fractional scaling is
handled for screenshots as long as all monitors share the same scale.

### Isolated Sway target (experimental)

PyTinyTask can launch a fresh app inside its own Sway session. It cannot attach to a window that
is already open on the normal desktop. The target receives macro input through a private Wayland
connection; the normal desktop does not receive playback clicks or keys.

Settings offers two modes. **Visible window** opens a nested Sway window so you can prepare and
watch the app, record while it is active, then play into that same still-open session. This mode
uses KWin to size the nested window and map the host cursor to the target; visible recording is
currently KDE-specific. **Hidden headless** keeps the earlier off-screen playback mode and cannot
be used to interactively prepare or record the target.
The visible compositor uses wlroots' GLES2 renderer so Vulkan/OpenGL apps can present GPU buffers;
the hidden mode continues to use Pixman software rendering.
Mouse movement recorded in a visible target is stored as relative deltas, and older absolute paths
are converted during isolated playback to avoid pointer-lock teleports. Clicks, releases, and
scrolling stay at the current virtual-pointer position, so a button release cannot restore a stale
absolute cursor location. The cursor restore warp on unlock is treated as a state change, not
recorded movement.
Game Mode records raw device deltas; with Game Mode off, free-cursor motion follows the visible
cursor path instead.

Use **Choose app…** to search installed desktop applications by name, or enter a command and
arguments manually. The list reads launchers installed in the user's Fedora desktop, including
Flatpak apps when Fedora has registered their `.desktop` files. **Browse executable…** is also
available for standalone binaries. The visible target stays open after recording and playback;
**Close target** closes the app and private compositor. To avoid recording window-switch shortcuts,
focus the target and start/stop recording with the configured recording hotkey. Return to
PyTinyTask after stopping.

The Fedora setup installs Sway and builds the small Wayland protocol client. For an existing
development environment, build it with:

```bash
./build-wayland-input.sh
```

Open Settings (gear), enable **Use an isolated Sway target**, select **Visible window**, and enter
the application command or use **Choose app…**. Press **Open target** to start it before recording. The visible window
is fit to the KDE work area, and its client area supplies the coordinate origin for recording and
playback. Apps are started through Sway so XWayland targets inherit that compositor's private
`DISPLAY`. Visible targets use a private Sway/wlroots build that forwards the app's pointer-lock request to
the host compositor. It locks only while the app asks for a lock, keeps the real compositor cursor
visible at the locked position if the app hides its own cursor, and releases the lock when the app
unlocks or loses focus. When the parent compositor exports `pointer-warp-v1`, Sway also moves the
real cursor to the app's resolved lock point before locking. The normal system Sway remains untouched. Build and install the private
compositor with:

```bash
packaging/build-pytinytask-sway.sh
```

The script builds pinned Sway 1.11 and wlroots 0.19.3 in a Fedora Podman container and installs
them under `$XDG_DATA_HOME/pytinytask/sway/install`. PyTinyTask selects that private Sway
automatically. A currently open target needs to be closed and reopened after the build so it uses
the new compositor; restart PyTinyTask first so it loads the updated session code.

The nested Sway input uses a flat acceleration profile to avoid applying a second acceleration
curve to host motion. Hidden headless sessions never capture the desktop pointer. The virtual input
client is created only for macro playback and disconnected when playback ends, so manual
interaction and recording use the target's normal pointer path. Playlists are not supported in
isolated mode.

`linuxio.headless_sway.HeadlessSwaySession` also exposes the same session and `InputBackend` API
for scripts. Applications that require a physical GPU may not render in the software output; games
with GPU requirements need a separate compatibility check on the target hardware.

#### Manual isolated-playback check

To verify the feature through the app without involving a game, use the small Tk target included
in `examples/headless_sway_test_target.py`:

1. Start PyTinyTask. Open Settings, enable **Use an isolated Sway target**, choose **Visible window**, and set the application
   command to `/absolute/path/to/PyTinyTask/.venv/bin/python /absolute/path/to/PyTinyTask/examples/headless_sway_test_target.py`.
   Set the target startup wait to **2 seconds**, then press **Open target**.
2. Prepare the test app while its window is open. With the target focused, start recording with the
   configured recording hotkey, click inside the app and type a key, then press the hotkey again to
   stop. Return to PyTinyTask and press **Play**. The target remains open after playback.
3. Check `~/.cache/pytinytask/headless-sway-test.jsonl`. It is cleared when the test target starts
   and logs pointer motion, button presses/releases, wheel input, and key presses/releases as JSONL.
   An empty file means the target opened but did not receive the macro input.

This verifies the visible session, coordinate mapping, app-launch flow, and isolated input path. It
does not establish that a particular game supports software rendering or accepts input through
this compositor.

Visible-target recordings now keep an absolute cursor anchor before their relative mouse deltas.
Playback restores that anchor first, so replaying a free-cursor path starts at its recorded origin
instead of adding the path to the cursor position left by the previous play.

For a pointer-lock check, open the target in **Visible window** mode, use its normal control to lock
the pointer, and move toward each edge of the display. The host pointer should remain at the lock
position and the real desktop cursor should stay visible there; unlocking or switching focus should
release it.

For a physical integration check that does not depend on a particular game's camera settings, run:

```bash
PYTHONPATH=. .venv/bin/python tools/test_wayland_pointer_lock.py
```

The test waits for the outer compositor's actual pointer-lock event, injects balanced X and Y
movement through `/dev/uinput`, confirms the real host cursor remains stationary, checks relative
movement direction and mouse buttons, and verifies unlock/relock. It also confirms the private Sway
selected its visible cursor while the client requested a hidden one. It requires a KDE/Wayland
desktop, `wayland-scanner`, a C compiler, and permission to use `/dev/uinput`.
To save a screenshot while the lock is active, set `PYTINYTASK_TEST_LOCK_SCREENSHOT=/tmp/lock.png`
before running it. For a screenshot during Player replay, set
`PYTINYTASK_TEST_REPLAY_SCREENSHOT=/tmp/replay.png` for the playback test below.

To verify the real host cursor moves to the requested lock point instead of locking at its old
position, run:

```bash
PYTHONPATH=. .venv/bin/python tools/test_wayland_pointer_lock.py --test-lock-region-center
```

This starts the cursor away from the requested point and checks KWin's lock acknowledgement and
the resulting cursor position. The parent compositor must export `pointer-warp-v1`; pointer-lock
requests alone do not reposition a cursor that starts outside the app's lock region.

To verify isolated playback event delivery and cursor anchoring, run:

```bash
PYTHONPATH=. .venv/bin/python tools/test_isolated_playback_direct.py
```

### Known limitations

- **Touchpad tap-to-click is not recorded** (the kernel only sees the raw touch; libinput
  synthesizes the click). Physical touchpad clicks and any external mouse work.
- **Left-handed button swap** configured in the desktop is not mirrored; buttons are replayed as recorded.
- **Mixed-scale multi-monitor setups** can misalign screenshots (image search / footage).
- Tk currently runs through XWayland, which the Fedora setup installs for minimal Wayland
  desktops. Native Wayland UI support is not implemented.
- Image search uses the same screenshot backend as footage. On Plasma, KWin is preferred; other
  desktops use the XDG screenshot portal or available compositor tools.
- Plasma 6 provides a live cursor feed and KWin window tools. On GNOME, install the bundled
  Shell bridge extension for the cursor feed; mouse recording requires it and is refused when
  the feed is unavailable. Keyboard recording and playback work through evdev/uinput without
  the bridge. Other desktops can record keyboard input, but mouse recording needs a compositor
  cursor feed.

---

## Troubleshooting

Run `./pytinytask.sh --doctor`; every failing line says how to fix it. Typical cases:

- *"No permission to read /dev/input"* → launch PyTinyTask setup and restart the app; if udev
  did not update the device ACL, log out and back in once.
- *"/dev/uinput not writable"* → same; or `sudo modprobe uinput`.
- Clicks land a few pixels off → `--doctor --test-input`; try `PYTINYTASK_UINPUT_SPLIT=1`.
- Useful environment variables: `PYTINYTASK_CAPTURE=kwin|portal|grim|gnome|imagegrab|spectacle`,
  `PYTINYTASK_NO_CAL=1` (skip pointer calibration), `PYTINYTASK_SCREEN=1920x1080`.

Log file: `pytinytask.log`.

## Uninstall

```bash
sudo rm /etc/udev/rules.d/70-pytinytask-uinput.rules /etc/modules-load.d/pytinytask-uinput.conf
sudo gpasswd -d $USER input          # optional
rm ~/.local/share/applications/pytinytask.desktop
```

## Development

```bash
./.venv/bin/python -m unittest discover -s tests -t .
```

Use the project virtualenv for the complete dependency set (OpenCV and Pillow's Tk bridge).
In a restricted container, only the D-Bus integration tests require a real session bus; the
remaining suite is self-contained.

Backend layout (`linuxio/`): `evdev_input` (global capture), `uinput` (injection), `kwin`
(cursor/monitors/windows through KWin scripts), `minidbus` (dependency-free D-Bus client),
`screen` (monitors + screenshots), `xkb` (layout-aware keys), `compat` (the small pynput-style
API the UI uses), `doctor` (diagnostics).

### Rust helpers and path-rendering benchmark

The editor uses an optional Rust cursor trajectory index. It packs the action list once per
revision, then preview scrubbing uses a binary search instead of scanning every action. If the
library is absent, the Python implementation remains active automatically.

The Rust path renderer is still an isolated prototype used to compare the hot path against
Pillow's Python integration. Current measurements include FFI packing cost and show that it is
slower end to end, so it is not used for the canvas yet. Build both helpers with:

```bash
./build-rust.sh
python benchmarks/benchmark_path_render.py
```

The benchmark reports the median for 1,000, 10,000 and 50,000 path segments and includes the
Python-to-Rust data packing time in the Rust result.

The timeline hover index has its own benchmark, which compares the previous full visible-range
scan with the pixel-window index and checks that both return the same selected action:

```bash
python benchmarks/benchmark_timeline_hit_test.py
```

The cursor trajectory helper is measured separately because it builds once and serves many
timeline scrubs:

```bash
python benchmarks/benchmark_cursor_index.py
```

The properties/undo path now clones validated `Action` objects directly instead of deep-copying
their entire Python object graph.  Its cost can be checked with:

```bash
python benchmarks/benchmark_history_snapshot.py
```

Move dragging uses retained canvas edges: a changed `move` invalidates only its two incident
path segments and marker.  The headless benchmark below compares that operation model with a
full foreground rebuild (it does not require a display):

```bash
python benchmarks/benchmark_canvas_incremental.py
```

Playback flow references also build a reusable timestamp index.  This keeps label/vision range
resolution logarithmic after the first lookup while preserving the old duplicate-timestamp
tie-break rule:

```bash
python benchmarks/benchmark_player_reference_index.py
```

Footage scrubbing uses a cached timestamp-order-to-primary-key map, avoiding a growing
`LIMIT/OFFSET` scan for random seeks. Its small SQLite benchmark is:

```bash
python benchmarks/benchmark_footage_seek.py
```

Raster preview layers are optional optimizations.  If Pillow/PhotoImage or a canvas backend
fails while rebuilding one, the renderer disables that raster layer for the current revision and
retries with individual items, preserving visible `move` markers instead of silently dropping
them.

Timeline edits and preview scrubbing share explicit document revisions.  A timestamp change
therefore invalidates the cursor trajectory and timeline indexes even while the retained canvas
layer is kept on screen.  Footage frame seeks use a cached timestamp-order-to-SQLite-id map, so
scrubbing does not repeatedly scan all earlier frames with `OFFSET`.

Image matching benchmarks compare the original full-resolution grayscale matcher with the
current candidate on the exact same generated frames. The moving-target benchmark samples a
small, complex image in eight directions at multiple speeds. It reports recall, false positives,
position error, and detection latency against the selected frame-rate budget:

```bash
.venv/bin/python benchmarks/benchmark_moving_image_recognition.py
```

Use a real macro template with `--template /path/to/template.png`. The detector ranks candidates
at reduced resolution for ordinary-sized templates, then validates them at full resolution with
the configured normalized-correlation threshold. Templates smaller than 8 pixels retain full-resolution ranking.
The benchmark is headless and deterministic; it times matching after each synthetic frame is ready,
not desktop capture.

For a harder side-by-side check, run the clutter and near-duplicate stress suite:

```bash
.venv/bin/python benchmarks/benchmark_vision_stress.py --template /path/to/template.png
```

Both versions process identical frames with moving clutter, confusing patterns, and decoys changed
by 1%–30%. The suite sweeps similarity thresholds and reports wrong-location matches, false
accepts, position error, latency, and decoy similarity scores. Screenshot capture remains outside
these timings. It also compares repeated original searches with grouped candidate searches for 2,
4, and 8 targets, verifying that one captured frame and its grayscale/RGB conversions are shared.

The reference uses OpenCV's full-resolution grayscale normalized correlation; the candidate ranks
at reduced resolution and verifies in the original frame. This follows the coarse-to-fine direction
without accepting the approximate coarse score as the final match. OpenCV documents the matching
scores and normalized correlation modes in its [template-matching reference](https://docs.opencv.org/4.x/df/dfb/group__imgproc__object.html).

The detector's expensive matching operations are already native OpenCV calls; a Rust wrapper would
not accelerate the correlation itself. The Python side now avoids repeated template copies and
reuses one captured frame for image groups. Rust remains an option only if end-to-end profiling
shows a remaining Python-bound hot path.

### Rust candidacy audit

Rust is currently used only where its reusable native index wins end-to-end (cursor trajectory
scrubbing).  The other measured areas are deliberately left in Python or existing native
libraries:

| Area | Result | Decision |
| --- | --- | --- |
| Cursor trajectory index | ~3x faster for repeated scrubbing | Rust integrated |
| Timeline hit testing | Python index already ~15–19x faster than the old scan | Keep Python |
| Canvas path rasterizer | Rust varies ~0.6–1.1x of Python including packing; slower at 10k–50k segments | Do not integrate |
| Undo/property snapshots | Python `Action.clone()` ~3.2x faster than `deepcopy` | Keep Python |
| evdev parser | Low per-batch cost; callbacks and kernel I/O dominate | No FFI |
| OpenCV image matching / Pillow / SQLite | Already native C/C++ implementations | No Rust rewrite |

---

## Original author's note

> **Well, all this code was made with AI, I don't plan to keep or change this program, I made it purely for fun as a birthday present for my friend (I think I overdid it a bit), I want to make it very clear that anyone can fork this and keep updating/maintaining this program, My goal is a good macro recorder/maker.**
>
> **I did not program this program manually because I am at the beginning of the University of software engineering, I still do not have the knowledge or time to achieve it, so keep in mind that this problem can and will surely break some time.**
>
> **This disclaimer was the only thing written by a human in this whole program and that's sad, but no machine will be like you, do amazing things, now, have a good day, a good week, a good month and a good life**
