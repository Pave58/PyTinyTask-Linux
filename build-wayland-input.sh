#!/usr/bin/env bash
set -euo pipefail
APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$APP_DIR"

for tool in wayland-scanner gcc pkg-config; do
    command -v "$tool" >/dev/null 2>&1 || {
        echo "Missing build tool: $tool (install gcc, wayland-devel, libxkbcommon-devel)" >&2
        exit 1
    }
done
pkg-config --exists wayland-client xkbcommon || {
    echo "Missing development libraries: wayland-client and xkbcommon" >&2
    exit 1
}

TMP_BUILD="$(mktemp -d)"
trap 'rm -rf "$TMP_BUILD"' EXIT
PROTO_DIR="$APP_DIR/linuxio/native"
wayland-scanner client-header "$PROTO_DIR/wlr-virtual-pointer-unstable-v1.xml" \
    "$TMP_BUILD/wlr-virtual-pointer-unstable-v1-client-protocol.h"
wayland-scanner private-code "$PROTO_DIR/wlr-virtual-pointer-unstable-v1.xml" \
    "$TMP_BUILD/wlr-virtual-pointer-unstable-v1-protocol.c"
wayland-scanner client-header "$PROTO_DIR/virtual-keyboard-unstable-v1.xml" \
    "$TMP_BUILD/virtual-keyboard-unstable-v1-client-protocol.h"
wayland-scanner private-code "$PROTO_DIR/virtual-keyboard-unstable-v1.xml" \
    "$TMP_BUILD/virtual-keyboard-unstable-v1-protocol.c"

gcc -O2 -Wall -Wextra -I"$TMP_BUILD" \
    $(pkg-config --cflags wayland-client xkbcommon) \
    "$PROTO_DIR/wayland-input.c" \
    "$TMP_BUILD/wlr-virtual-pointer-unstable-v1-protocol.c" \
    "$TMP_BUILD/virtual-keyboard-unstable-v1-protocol.c" \
    -o "$PROTO_DIR/wayland-input" \
    $(pkg-config --libs wayland-client xkbcommon)
echo "Built linuxio/native/wayland-input"
