#!/usr/bin/env bash
# PyTinyTask unified setup & uninstaller for Linux (Fedora, Ubuntu, Debian, Arch, and derivatives).
# Installs system packages, creates a virtualenv, builds the Wayland input helper,
# configures udev/uinput permissions, and installs the desktop launcher (plus GNOME extension on GNOME).
# Usage:
#   ./install.sh             Install / update PyTinyTask
#   ./install.sh --uninstall Remove system rules, desktop entry, GNOME extension, and local .venv
set -euo pipefail
APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$APP_DIR"

if [[ $EUID -eq 0 ]]; then
    echo "Run this as your normal user (it will ask for sudo when needed)." >&2
    exit 1
fi

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

_notify_desktop() {
    local title="$1"
    local body="$2"
    if command -v notify-send >/dev/null 2>&1; then
        notify-send "$title" "$body" || true
    elif command -v kdialog >/dev/null 2>&1; then
        kdialog --title "$title" --passivepopup "$body" 8 || true
    fi
}

_on_exit() {
    local rc=$?
    if [[ $rc -ne 0 && ! -t 0 ]]; then
        _notify_desktop "PyTinyTask Setup Failed" "Installation stopped with exit code $rc. Run ./install.sh in a terminal to see details."
    fi
}
trap _on_exit EXIT

run_sudo() {
    if sudo -n true 2>/dev/null; then
        sudo "$@"
        return $?
    fi
    if [[ -t 0 ]]; then
        sudo "$@"
        return $?
    fi
    if command -v pkexec >/dev/null 2>&1; then
        pkexec "$@"
        return $?
    fi
    if [[ -n "${SSH_ASKPASS:-}" && -x "${SSH_ASKPASS:-}" ]]; then
        SUDO_ASKPASS="$SSH_ASKPASS" sudo -A "$@"
        return $?
    fi
    if command -v ksshaskpass >/dev/null 2>&1; then
        SUDO_ASKPASS="$(command -v ksshaskpass)" sudo -A "$@"
        return $?
    fi
    echo "Administrator authentication requires a terminal or pkexec." >&2
    return 1
}

detect_distro_family() {
    local id="" id_like=""
    if [[ -r /etc/os-release ]]; then
        # shellcheck disable=SC1091
        source /etc/os-release
        id="${ID:-}"
        id_like="${ID_LIKE:-}"
    fi
    local combined=" ${id,,} ${id_like,,} "
    if [[ "$combined" == *" fedora "* || "$combined" == *" rhel "* ]] && command -v dnf >/dev/null 2>&1; then
        echo "fedora"
    elif [[ "$combined" == *" ubuntu "* || "$combined" == *" debian "* ]] && command -v apt-get >/dev/null 2>&1; then
        echo "debian"
    elif [[ "$combined" == *" arch "* ]] && command -v pacman >/dev/null 2>&1; then
        echo "arch"
    elif command -v dnf >/dev/null 2>&1; then
        echo "fedora"
    elif command -v apt-get >/dev/null 2>&1; then
        echo "debian"
    elif command -v pacman >/dev/null 2>&1; then
        echo "arch"
    else
        echo "unknown"
    fi
}

install_system_packages() {
    local family
    family="$(detect_distro_family)"
    say "1/6 System packages ($family)"
    case "$family" in
        fedora)
            run_sudo dnf install -y python3 python3-pip python3-tkinter libxkbcommon \
                xdg-desktop-portal grim sway wlr-randr xorg-x11-server-Xwayland \
                gcc wayland-devel libxkbcommon-devel
            if [[ "${XDG_CURRENT_DESKTOP:-}" == *KDE* ]] && ! command -v kscreen-doctor >/dev/null 2>&1; then
                run_sudo dnf install -y kscreen || run_sudo dnf install -y libkscreen-qt6 || true
            fi
            ;;
        debian)
            run_sudo apt-get update
            run_sudo apt-get install -y python3 python3-pip python3-venv python3-tk libxkbcommon0 \
                xdg-desktop-portal grim sway wlr-randr xwayland \
                gcc pkg-config libwayland-dev libwayland-bin libxkbcommon-dev
            ;;
        arch)
            run_sudo pacman -S --needed --noconfirm python python-pip tk libxkbcommon \
                xdg-desktop-portal grim sway wlr-randr xorg-xwayland \
                gcc pkgconf wayland
            ;;
        *)
            echo "Unsupported or unrecognized package manager." >&2
            echo "Install manually: python3 (with venv & tkinter), pip, libxkbcommon, xdg-desktop-portal, grim, sway, wlr-randr, Xwayland, gcc, wayland & xkbcommon dev headers." >&2
            return 1
            ;;
    esac
}

uninstall_pytinytask() {
    say "Uninstalling PyTinyTask system integration"
    local ext_uuid="pytinytask-bridge@pytinytask.org"
    local ext_dst="$HOME/.local/share/gnome-shell/extensions/$ext_uuid"
    if command -v gnome-extensions >/dev/null 2>&1; then
        gnome-extensions disable "$ext_uuid" 2>/dev/null || true
    fi
    rm -rf "$ext_dst"
    rm -f "$HOME/.local/share/applications/pytinytask.desktop"
    update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true

    run_sudo bash -c '
        set -euo pipefail
        rm -f /etc/udev/rules.d/70-pytinytask-uinput.rules
        rm -f /etc/modules-load.d/pytinytask-uinput.conf
        udevadm control --reload-rules || true
        udevadm trigger --subsystem-match=input || true
    '

    rm -rf "$APP_DIR/.venv"
    rm -f "$APP_DIR/linuxio/native/wayland-input"
    echo "Removed desktop entry, GNOME extension, udev/uinput rules, .venv, and native helper."
    echo "You can now delete $APP_DIR if you want to remove all project files."
}

if [[ "${1:-}" == "--uninstall" ]]; then
    uninstall_pytinytask
    exit 0
fi

install_system_packages

say "2/6 Python environment (.venv)"
python3 -m venv .venv
./.venv/bin/pip install --upgrade pip
./.venv/bin/pip install -r requirements.txt

if command -v cargo >/dev/null 2>&1; then
    say "Optional native helper (Rust cursor index)"
    if ! ./build-rust.sh; then
        echo "Optional Rust helper build failed; continuing with the Python cursor-index fallback."
    fi
else
    echo "Rust/cargo not found; continuing with the fully supported Python cursor-index fallback."
    echo "Install cargo later and run ./build-rust.sh to enable the measured native helper."
fi

say "3/6 Build isolated Wayland input helper"
./build-wayland-input.sh

say "4/6 Active-session input permissions (udev ACL, uinput module)"
run_sudo bash -c '
    set -euo pipefail
    install -m 0644 "$1/packaging/70-pytinytask-uinput.rules" /etc/udev/rules.d/70-pytinytask-uinput.rules
    install -m 0644 "$1/packaging/pytinytask-uinput.conf" /etc/modules-load.d/pytinytask-uinput.conf
    modprobe uinput
    udevadm control --reload-rules
    udevadm trigger --action=add --name-match=uinput || true
    udevadm trigger --subsystem-match=input || true
' _ "$APP_DIR"

say "5/6 One-click launcher + application menu entry"
chmod +x pytinytask.sh install.sh
mkdir -p "$HOME/.local/share/applications"
# Replace the placeholder from Python: sed would treat &, | and \ in the
# path specially, and Exec needs its own escaping for quoted arguments.
APP_DIR="$APP_DIR" ./.venv/bin/python - <<'PY'
import os
import pathlib

app_dir = os.environ["APP_DIR"]
exec_path = (
    app_dir.replace("\\", "\\\\")
    .replace("`", "\\`")
    .replace("$", "\\$")
    .replace('"', '\\"')
    .replace("%", "%%")
)
template = pathlib.Path("packaging/pytinytask.desktop.in").read_text(encoding="utf-8")
target = pathlib.Path(os.path.expanduser("~/.local/share/applications/pytinytask.desktop"))
target.write_text(template.replace("@APP_DIR@", exec_path), encoding="utf-8")
PY
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true

if [[ "${XDG_CURRENT_DESKTOP:-}" == *GNOME* ]] || command -v gnome-shell >/dev/null 2>&1; then
    say "GNOME Shell bridge extension"
    EXT_UUID="pytinytask-bridge@pytinytask.org"
    EXT_DST="$HOME/.local/share/gnome-shell/extensions/$EXT_UUID"
    mkdir -p "$EXT_DST"
    cp -r "$APP_DIR/packaging/gnome-extension/$EXT_UUID/"* "$EXT_DST/"
    if command -v gnome-extensions >/dev/null 2>&1; then
        if gnome-extensions enable "$EXT_UUID"; then
            echo "Installed $EXT_UUID to $EXT_DST (log out and back in if this is the first install)."
        else
            echo "Installed $EXT_UUID to $EXT_DST, but it could not be enabled in this session."
            echo "Log out and back in, then run: gnome-extensions enable $EXT_UUID"
        fi
    else
        echo "Installed $EXT_UUID to $EXT_DST."
        echo "Log out and back in, then enable it from GNOME Extensions."
    fi
fi

say "6/6 Checking available desktop backends"
./pytinytask.sh --doctor || true

_notify_desktop "PyTinyTask Setup Complete" "Installation finished! You can now launch PyTinyTask from the application menu."

echo
echo "Start with:  ./pytinytask.sh     (or from the application menu)"
