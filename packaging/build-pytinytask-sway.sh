#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
project_dir="$(cd -- "$script_dir/.." && pwd)"
data_home="${XDG_DATA_HOME:-$HOME/.local/share}"
root="$data_home/pytinytask/sway"
image="localhost/pytinytask-sway-build"
mkdir -p "$root"

if ! command -v podman >/dev/null 2>&1; then
    echo "Podman is required to build the private Sway/wlroots pair." >&2
    exit 1
fi

podman build -t "$image" -f "$script_dir/pytinytask-sway-build.Containerfile" "$project_dir"
podman run --rm -v "$root:/work:Z" -v "$project_dir:/project:ro,Z" "$image" bash -euc '
    cd /work
    if [[ ! -d wlroots-src/.git ]]; then
        git clone --filter=blob:none https://gitlab.freedesktop.org/wlroots/wlroots.git wlroots-src
    fi
    if [[ ! -d sway-src/.git ]]; then
        git clone --filter=blob:none https://github.com/swaywm/sway.git sway-src
    fi

    git -C wlroots-src fetch --depth 1 origin refs/tags/0.19.3:refs/tags/0.19.3
    git -C sway-src fetch --depth 1 origin refs/tags/1.11:refs/tags/1.11
    git -C wlroots-src reset --hard
    git -C sway-src reset --hard
    git -C wlroots-src checkout --detach 88a869855742281c98c22cab9641b317b8d065ef
    git -C sway-src checkout --detach 990b23c0e584114c3694447344d6bbf44b2d748f
    git -C wlroots-src apply --check /project/packaging/wlroots-pointer-lock.patch
    git -C sway-src apply --check /project/packaging/sway-pointer-lock.patch
    git -C wlroots-src apply /project/packaging/wlroots-pointer-lock.patch
    git -C sway-src apply /project/packaging/sway-pointer-lock.patch

    prefix=/work/install
    wlroots_args=(--prefix="$prefix" -Dbackends=auto -Dxwayland=enabled
        -Dexamples=false -Dwerror=false)
    if [[ -f /work/wlroots-build/meson-private/coredata.dat ]]; then
        meson setup --reconfigure /work/wlroots-build /work/wlroots-src "${wlroots_args[@]}"
    else
        meson setup /work/wlroots-build /work/wlroots-src "${wlroots_args[@]}"
    fi
    ninja -C /work/wlroots-build install

    export PKG_CONFIG_PATH="$prefix/lib64/pkgconfig:$prefix/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
    export LD_LIBRARY_PATH="$prefix/lib64:$prefix/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    if [[ -f /work/sway-build/meson-private/coredata.dat ]]; then
        meson setup --reconfigure /work/sway-build /work/sway-src --prefix="$prefix" -Dwerror=false
    else
        meson setup /work/sway-build /work/sway-src --prefix="$prefix" -Dwerror=false
    fi
    ninja -C /work/sway-build install
'

echo "Private pointer-lock Sway installed at: $root/install/bin/sway"
