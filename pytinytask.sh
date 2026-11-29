#!/usr/bin/env bash
# Launcher for PyTinyTask (Linux / Wayland).
# Usage: ./pytinytask.sh            start the app
#        ./pytinytask.sh --doctor   diagnose permissions / KWin / screenshots
set -euo pipefail
APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$APP_DIR"

if [[ ! -x "$APP_DIR/.venv/bin/python" && "${PYTINYTASK_NO_BOOTSTRAP:-0}" != "1" ]]; then
    # A first launch from the desktop has no terminal attached. Open the
    # unified setup in the desktop's terminal so sudo can prompt normally.
    if [[ ! -t 0 ]]; then
        setup_cmd="cd $(printf '%q' "$APP_DIR") && ./install.sh && ./pytinytask.sh; rc=\$?; echo; read -r -p 'Press Enter to close this window...'; exit \$rc"
        if command -v kgx >/dev/null 2>&1; then
            exec kgx -- bash -lc "$setup_cmd"
        elif command -v ptyxis >/dev/null 2>&1; then
            exec ptyxis -- bash -lc "$setup_cmd"
        elif command -v gnome-terminal >/dev/null 2>&1; then
            exec gnome-terminal -- bash -lc "$setup_cmd"
        elif command -v konsole >/dev/null 2>&1; then
            exec konsole -e bash -lc "$setup_cmd"
        elif command -v foot >/dev/null 2>&1; then
            exec foot -- bash -lc "$setup_cmd"
        elif command -v kitty >/dev/null 2>&1; then
            exec kitty bash -lc "$setup_cmd"
        elif command -v alacritty >/dev/null 2>&1; then
            exec alacritty -e bash -lc "$setup_cmd"
        elif command -v x-terminal-emulator >/dev/null 2>&1; then
            exec x-terminal-emulator -e bash -lc "$setup_cmd"
        fi
        echo "PyTinyTask needs first-run setup, but no terminal emulator was found." >&2
        echo "Open a terminal in $APP_DIR and run ./install.sh." >&2
        exit 1
    fi
    exec "$APP_DIR/install.sh"
fi

if [[ -x "$APP_DIR/.venv/bin/python" ]]; then
    PY="$APP_DIR/.venv/bin/python"
else
    PY="$(command -v python3)"
fi

exec "$PY" "$APP_DIR/main.py" "$@"
