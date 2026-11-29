#!/usr/bin/env bash
# Build a clean, redistributable AppImage for PyTinyTask-LINUX.
# Uses a strict allowlist so local macros, templates, configs, logs, and tests
# are NEVER bundled into the user-facing AppImage.
#
# The AppImage is SELF-CONTAINED: it ships its own Python interpreter, standard
# library, Tk/Tcl and every third-party module. Nothing is loaded from the
# host's /usr, so the same file runs on Arch, Fedora and Debian/Ubuntu.
#
# Build-host requirements: python3 with the venv, pip and tkinter modules, gcc,
# wayland-scanner, pkg-config, patchelf, and curl (if appimagetool is missing).
# Build on the OLDEST distro you intend to support: every binary inside the
# AppImage needs the build host's glibc version or newer at runtime.
#
# Usage:
#   ./packaging/build-appimage.sh               Build dist/PyTinyTask-x86_64.AppImage
#   ./packaging/build-appimage.sh --stage-only  Stage build/AppDir without running appimagetool
set -euo pipefail

APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
cd "$APP_DIR"

STAGE_ONLY=0
if [[ "${1:-}" == "--stage-only" ]]; then
    STAGE_ONLY=1
fi

BUILD_ROOT="$APP_DIR/build/appimage"
APPDIR="$BUILD_ROOT/PyTinyTask.AppDir"
DIST_DIR="$APP_DIR/dist"
ARCH="$(uname -m)"

die() { echo "build-appimage: $*" >&2; exit 1; }

for tool in python3 patchelf; do
    command -v "$tool" >/dev/null 2>&1 || die "Missing build tool: $tool (install patchelf)"
done
# Always stage from the base interpreter, even when the build is started from
# an active virtualenv: a venv has no lib-dynload or libpython of its own.
BUILD_PY="$(python3 -c 'import sys; print(sys.executable if sys.base_prefix == sys.prefix else sys.base_prefix + "/bin/python3")')"
"$BUILD_PY" -c 'import venv, pip, tkinter; import sys; assert sys.version_info >= (3, 9), sys.version' 2>/dev/null \
    || die "$BUILD_PY needs the venv, pip and tkinter modules"
py() { "$BUILD_PY" "$@"; }

rm -rf "$APPDIR"
mkdir -p "$APPDIR/app" "$APPDIR/usr/bin" "$APPDIR/usr/lib" "$DIST_DIR"

# 1. Ensure native Wayland helper is built
if [[ ! -x "$APP_DIR/linuxio/native/wayland-input" ]]; then
    "$APP_DIR/build-wayland-input.sh"
fi

# 2. Copy ONLY allowlisted runtime Python modules & packaging assets
copy_py_package() {
    local pkg="$1"
    mkdir -p "$APPDIR/app/$pkg"
    find "$APP_DIR/$pkg" -maxdepth 1 -type f -name '*.py' -exec cp {} "$APPDIR/app/$pkg/" \;
}

cp "$APP_DIR/main.py" "$APPDIR/app/"
cp "$APP_DIR/requirements.txt" "$APPDIR/app/"
for pkg in core editors linuxio ui utils; do
    copy_py_package "$pkg"
done

mkdir -p "$APPDIR/app/linuxio/native"
cp "$APP_DIR/linuxio/native/wayland-input" "$APPDIR/app/linuxio/native/"
chmod +x "$APPDIR/app/linuxio/native/wayland-input"
shopt -s nullglob
for so_file in "$APP_DIR"/linuxio/native/*.so; do
    cp "$so_file" "$APPDIR/app/linuxio/native/"
done
shopt -u nullglob

mkdir -p "$APPDIR/app/packaging"
cp "$APP_DIR/packaging/70-pytinytask-uinput.rules" "$APPDIR/app/packaging/"
cp "$APP_DIR/packaging/pytinytask-uinput.conf" "$APPDIR/app/packaging/"
cp "$APP_DIR/packaging/pytinytask.desktop.in" "$APPDIR/app/packaging/"
cp "$APP_DIR/packaging/build-pytinytask-sway.sh" "$APPDIR/app/packaging/"
cp "$APP_DIR/packaging/pytinytask-sway-build.Containerfile" "$APPDIR/app/packaging/"
cp "$APP_DIR/packaging/wlroots-pointer-lock.patch" "$APPDIR/app/packaging/"
cp "$APP_DIR/packaging/sway-pointer-lock.patch" "$APPDIR/app/packaging/"
mkdir -p "$APPDIR/app/packaging/gnome-extension"
cp -r "$APP_DIR/packaging/gnome-extension/pytinytask-bridge@pytinytask.org" \
    "$APPDIR/app/packaging/gnome-extension/"

# 3. Self-contained Python runtime
#
# A plain `python3 -m venv` only creates an 11 KB launcher linked against the
# host's libpython that reads the host's stdlib; neither exists on other
# distros. So the whole runtime is copied here instead: interpreter, libpython,
# standard library and its C extension modules.
PY_BASE="$(py -c 'import sys; print(sys.base_prefix)')"
PY_VER="$(py -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
PY_STDLIB="$(py -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"
# platstdlib points at where distros install packages (/usr/local/...), not at
# where the interpreter's own C extensions live, so ask a real module instead.
PY_DYNLOAD="$(py -c 'import os, _tkinter; print(os.path.dirname(_tkinter.__file__))')"
PY_LIBDIR="$(py -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))')"
PY_INSTSONAME="$(py -c 'import sysconfig; print(sysconfig.get_config_var("INSTSONAME"))')"
[[ -d "$PY_DYNLOAD" && -f "$PY_LIBDIR/$PY_INSTSONAME" ]] \
    || die "$BUILD_PY has no C extension modules or libpython; install the full python3 package"

# The interpreter looks for its stdlib under <prefix>/<platlibdir>/pythonX.Y,
# where platlibdir is baked in at compile time ("lib" on Arch/Debian/Ubuntu,
# "lib64" on Fedora). Mirror that exact layout so PYTHONHOME alone is enough
# to relocate it; no hard-coded path can be right on every distro.
PY_PLATLIBDIR="$(py -c 'import sysconfig; print(sysconfig.get_config_var("platlibdir") or "lib")')"

PYHOME="$APPDIR/usr/python"
PYHOME_LIB="$PYHOME/$PY_PLATLIBDIR/python$PY_VER"
mkdir -p "$PYHOME_LIB/lib-dynload"

# 3a. Interpreter and libpython
cp -L "$PY_BASE/bin/python3" "$APPDIR/usr/bin/python3"
chmod +x "$APPDIR/usr/bin/python3"
if [[ -f "$PY_LIBDIR/$PY_INSTSONAME" ]]; then
    cp -L "$PY_LIBDIR/$PY_INSTSONAME" "$APPDIR/usr/lib/"
else
    die "libpython ($PY_INSTSONAME) not found under $PY_LIBDIR"
fi

# 3b. Standard library: top-level .py modules plus every pure-Python package
#     except the ones the app never uses. No .pyc is shipped: the bundle is
#     read-only, Python regenerates them under PYTINYTASK_DATA_DIR.
find "$PY_STDLIB" -maxdepth 1 -name '*.py' -exec cp {} "$PYHOME_LIB/" \;
find "$PY_STDLIB" -mindepth 1 -maxdepth 1 -type d \
    ! -name 'site-packages' ! -name 'lib-dynload' ! -name '__pycache__' \
    ! -name 'config-*' ! -name 'idlelib' ! -name 'lib2to3' ! -name 'turtledemo' \
    ! -name 'test' ! -name 'tests' ! -name 'tkinter' \
    -exec cp -r {} "$PYHOME_LIB/" \;
cp -r "$PY_STDLIB/tkinter" "$PYHOME_LIB/tkinter"
find "$PYHOME_LIB" -name '__pycache__' -type d -prune -exec rm -rf {} +

# 3c. C extension modules of the standard library (_tkinter, _ctypes, zlib...)
cp "$PY_DYNLOAD"/*.so "$PYHOME_LIB/lib-dynload/"

# 3d. Tk/Tcl script libraries and shared libraries. Paths come from the
#     running interpreter, so Tcl/Tk 8.6 (Debian/Ubuntu) and 9.x (Fedora)
#     are both handled without hard-coded names.
#     All probes run headless: tkinter.Tcl() needs no display, and tk_library
#     sits beside tcl_library on every distro family (verified on Fedora 45
#     and Ubuntu 22.04).
TCL_LIBRARY_DIR="$(py -c 'import tkinter; print(tkinter.Tcl().eval("info library"))')"
TK_LIBRARY_DIR="$(py -c '
import os, tkinter
tcl_library = tkinter.Tcl().eval("info library")
print(os.path.join(os.path.dirname(tcl_library), "tk" + str(tkinter.TkVersion)))
')"
[[ -d "$TCL_LIBRARY_DIR" && -d "$TK_LIBRARY_DIR" ]] \
    || die "Tcl/Tk script libraries not found ($TCL_LIBRARY_DIR, $TK_LIBRARY_DIR)"
cp -r "$TCL_LIBRARY_DIR" "$APPDIR/usr/lib/"
cp -r "$TK_LIBRARY_DIR" "$APPDIR/usr/lib/"
# Shared Tk/Tcl objects: exactly the ones _tkinter links against.
TK_SOS="$(ldd "$PY_DYNLOAD"/_tkinter*.so | sed -nE 's#^\s*lib(tk|tcl)[^ ]*\.so[^ ]* => (\S+) .*#\2#p')"
[[ -n "$TK_SOS" ]] || die "could not find the libtk/libtcl that _tkinter links against"
while read -r so; do
    cp -L "$so" "$APPDIR/usr/lib/"
done <<< "$TK_SOS"

# 3e. Bundle every non-glibc shared library that Tk/Tcl and the Python C
#     extensions depend on (libX11, libXft, libfreetype, ...). Each bundled
#     binary gets an $ORIGIN-relative RPATH so the AppImage stays relocatable.
SKIP_LIBS='^(libc\.so\.6|libm\.so\.6|libdl\.so\.2|libpthread\.so\.0|librt\.so\.1|libgcc_s\.so\.1|libresolv\.so\.2|libutil\.so\.1|ld-linux-x86-64\.so\.2|libpython[0-9.]+\.so[.0-9]*)$'
collect_deps() {
    # Prints the transitive closure of NEEDED entries of the ELF files given
    # as arguments, excluding glibc, the loader and libpython (bundled above).
    local pending=("$@") current out target
    declare -A seen=()
    while [[ ${#pending[@]} -gt 0 ]]; do
        current="${pending[-1]}"
        unset 'pending[-1]'
        [[ -n "${seen[$current]:-}" ]] && continue
        seen["$current"]=1
        out="$(ldd "$current" 2>/dev/null || true)"
        while read -r target; do
            [[ -z "$target" ]] && continue
            [[ "$(basename "$target")" =~ $SKIP_LIBS ]] && continue
            [[ -n "${seen[$target]:-}" ]] || pending+=("$target")
        done < <(sed -nE 's#.*=> (\S+) \(0x[0-9a-f]+\)$#\1#p; s#^\s*(/\S+)$#\1#p' <<< "$out")
    done
    printf '%s\n' "${!seen[@]}"
}

mapfile -t EXTRA_DEPS < <(collect_deps "$APPDIR/usr/lib"/libtk*.so* "$APPDIR/usr/lib"/libtcl*.so* \
    "$PYHOME_LIB"/lib-dynload/*.so | sort -u)
for dep in "${EXTRA_DEPS[@]}"; do
    [[ -e "$dep" ]] || continue
    [[ -e "$APPDIR/usr/lib/$(basename "$dep")" ]] && continue
    cp -L "$dep" "$APPDIR/usr/lib/"
done

# 3f. Relocate: every ELF in usr/ looks for its libraries relative to itself.
#     usr/bin/* needs ../lib, everything that already lives in usr/lib needs
#     $ORIGIN, and the stdlib's lib-dynload sits deeper, so its offset back to
#     usr/lib is computed instead of hard-coded (lib/ vs lib64/ layouts).
#     Distributions ship some system libraries (Arch/CachyOS: libtcl8.6.so,
#     libtk8.6.so) without the owner write bit; patchelf rewrites files in
#     place, so make every bundled ELF writable first.
find "$APPDIR/usr" -type f \( -name '*.so*' -o -name 'python3' \) -exec chmod u+w {} +
for elf in "$APPDIR/usr/bin"/*; do
    [[ -f "$elf" ]] && patchelf --set-rpath '$ORIGIN/../lib' "$elf"
done
find "$APPDIR/usr/lib" -maxdepth 1 -type f -name '*.so*' -exec patchelf --set-rpath '$ORIGIN' {} +
DYNLOAD_TO_LIB="$(realpath --relative-to="$PYHOME_LIB/lib-dynload" "$APPDIR/usr/lib")"
find "$PYHOME_LIB/lib-dynload" -type f -name '*.so' \
    -exec patchelf --set-rpath "\$ORIGIN:\$ORIGIN/$DYNLOAD_TO_LIB" {} +

# 4. Third-party Python packages (Pillow, numpy, opencv, customtkinter...)
#
# Everything is installed into usr/python/site-packages through --target so
# the result never depends on where the build host's distro puts platlib
# (Fedora uses lib64/, Arch and Debian use lib/).
# Debian/Ubuntu patch site.py so that a custom prefix only ever gets
# dist-packages directories added to sys.path, never site-packages. The
# bundled packages therefore have to be exported through PYTHONPATH, which
# works identically on every distro family.
SITE_PACKAGES_REL="usr/python/$PY_PLATLIBDIR/python$PY_VER/site-packages"
SITE_PACKAGES="$APPDIR/$SITE_PACKAGES_REL"
mkdir -p "$SITE_PACKAGES"
py -m pip install --no-cache-dir --target "$SITE_PACKAGES" --upgrade pip \
    || die "pip could not be installed"
py -m pip install --no-cache-dir --target "$SITE_PACKAGES" -r "$APP_DIR/requirements.txt" \
    || die "requirements.txt could not be installed"
# pip's --target lays binaries in <target>/bin and leaves a stray lib64 on Fedora.
rm -rf "$SITE_PACKAGES/bin"
if [[ -d "$SITE_PACKAGES/lib64" ]]; then
    cp -an "$SITE_PACKAGES/lib64/." "$SITE_PACKAGES/" 2>/dev/null || true
    rm -rf "$SITE_PACKAGES/lib64"
fi
# C extensions shipped in *.libs/ (numpy, opencv, pillow) carry an RPATH that
# is relative to where the wheel was installed. Rebase it on the .so's actual
# location inside site-packages, so each one resolves its own bundled libs
# (numpy.libs/, pillow.libs/, opencv_python_headless.libs/) from anywhere.
# Any other bundled .so in site-packages can be found from $ORIGIN as well.
# Same owner-write fix as in 3f: patchelf rewrites in place.
find "$SITE_PACKAGES" -type f \( -name '*.so' -o -name '*.so.*' \) -exec chmod u+w {} +
find "$SITE_PACKAGES" -type f \( -name '*.so' -o -name '*.so.*' \) | while read -r so; do
    rel="$(realpath --relative-to="$(dirname "$so")" "$SITE_PACKAGES")"
    rpath="\$ORIGIN:\$ORIGIN/$rel"
    for libs_dir in "$SITE_PACKAGES"/*.libs; do
        [[ -d "$libs_dir" ]] || continue
        rpath+=":\$ORIGIN/$rel/$(basename "$libs_dir")"
    done
    patchelf --set-rpath "$rpath" "$so" 2>/dev/null || true
done
find "$SITE_PACKAGES" -type d \( -name '__pycache__' -o -name 'tests' \) -prune -exec rm -rf {} +
find "$SITE_PACKAGES" -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete

# 5. Desktop entry, icon, and AppRun
cat > "$APPDIR/pytinytask.desktop" << 'EOF'
[Desktop Entry]
Type=Application
Name=PyTinyTask
Comment=Macro recorder and player for Linux Wayland
Exec=pytinytask
Icon=pytinytask
Terminal=false
Categories=Utility;
StartupWMClass=PyTinyTask
EOF

cat > "$APPDIR/pytinytask.svg" << 'EOF'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <rect width="128" height="128" rx="24" fill="#1E2430"/>
  <circle cx="64" cy="64" r="34" fill="#3B8ED0"/>
  <polygon points="54,46 86,64 54,82" fill="#FFFFFF"/>
</svg>
EOF

cat > "$APPDIR/AppRun" << EOF
#!/usr/bin/env bash
# Launches PyTinyTask with the private Python runtime bundled in this AppImage.
# There is deliberately no fallback to the host's python: the bundled packages
# are compiled for the bundled interpreter and would fail to import otherwise.
set -euo pipefail
HERE="\$(dirname "\$(readlink -f "\$0")")"
if [[ ! -x "\$HERE/usr/bin/python3" ]]; then
    echo "PyTinyTask: bundled interpreter missing at \$HERE/usr/bin/python3" >&2
    echo "The AppImage is incomplete; download it again." >&2
    exit 1
fi
export PYTHONNOUSERSITE=1
# app/ has the project packages; site-packages has the third-party ones.
# site-packages goes through PYTHONPATH because Debian/Ubuntu's patched
# site.py never adds a custom prefix's site-packages to sys.path.
export PYTHONPATH="\$HERE/app:\$HERE/$SITE_PACKAGES_REL"
export PYTHONDONTWRITEBYTECODE=1
# The bundled interpreter is told where its own stdlib and site-packages are;
# it must never look at a python installed on the host.
export PYTHONHOME="\$HERE/usr/python"
# Always the bundled Tcl/Tk script libraries: inheriting TCL_LIBRARY/TK_LIBRARY
# from the host would mix host scripts with the bundled libtcl/libtk.
export TCL_LIBRARY="\$HERE/usr/lib/\$(basename "\$(find "\$HERE/usr/lib" -maxdepth 1 -type d -name 'tcl[0-9]*' | head -1)")"
export TK_LIBRARY="\$HERE/usr/lib/\$(basename "\$(find "\$HERE/usr/lib" -maxdepth 1 -type d -name 'tk[0-9]*' | head -1)")"
export LD_LIBRARY_PATH="\$HERE/usr/lib\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
exec "\$HERE/usr/bin/python3" "\$HERE/app/main.py" "\$@"
EOF
chmod +x "$APPDIR/AppRun"

# 6. Verify the AppDir is really self-contained before packing it.
#    The check runs with an empty environment against the bundled interpreter,
#    using exactly the variables AppRun sets, so it validates what users launch
#    and cannot be rescued by a python or library installed on the build host.
bundled_check() {
    (cd /tmp && env -i HOME=/tmp PATH=/usr/bin:/bin \
        PYTHONNOUSERSITE=1 PYTHONPATH="$APPDIR/app:$APPDIR/$SITE_PACKAGES_REL" PYTHONDONTWRITEBYTECODE=1 \
        PYTHONHOME="$PYHOME" \
        TCL_LIBRARY="$(find "$APPDIR/usr/lib" -maxdepth 1 -type d -name 'tcl[0-9]*' | head -1)" \
        TK_LIBRARY="$(find "$APPDIR/usr/lib" -maxdepth 1 -type d -name 'tk[0-9]*' | head -1)" \
        LD_LIBRARY_PATH="$APPDIR/usr/lib" \
        "$APPDIR/usr/bin/python3" -c "$1" 2>&1)
}
check_imports="$(bundled_check '
import os
os.environ["PYTINYTASK_DATA_DIR"] = "/tmp/pytinytask-buildcheck"
import PIL, numpy, cv2, customtkinter, tkinter
print("ok")
')" || { echo "$check_imports" >&2; die "bundled Python cannot import the app dependencies"; }
[[ "$check_imports" == "ok" ]] || { echo "$check_imports" >&2; die "bundled runtime self-check failed"; }
# Every stdlib C extension the app may import must be present and loadable.
check_exts="$(bundled_check '
import importlib
missing = []
for name in ("_tkinter", "_ctypes", "zlib", "_ssl", "_socket", "select", "fcntl",
             "mmap", "sqlite3", "_lzma", "_bz2", "_hashlib", "readline", "termios"):
    try:
        importlib.import_module(name)
    except ImportError as exc:
        missing.append(f"{name} ({exc})")
if missing:
    raise SystemExit("missing stdlib extensions: " + "; ".join(missing))
print("ok")
')" || { echo "$check_exts" >&2; die "bundled standard library is incomplete"; }
[[ "$check_exts" == "ok" ]] || { echo "$check_exts" >&2; die "bundled standard library self-check failed"; }
mapfile -t LEAKS < <(find "$APPDIR/usr" -type f \( -name '*.so*' -o -name 'python3' \) | while read -r elf; do
    ldd "$elf" 2>/dev/null | sed -nE 's#^\s*(\S+) => not found$#\1#p'
done | sort -u)
if [[ ${#LEAKS[@]} -gt 0 ]]; then
    printf 'build-appimage: unresolved shared libraries (AppImage would not be self-contained):\n' >&2
    printf '  %s\n' "${LEAKS[@]}" >&2
    exit 1
fi

echo "Staged clean AppDir at $APPDIR"
if [[ "$STAGE_ONLY" -eq 1 ]]; then
    exit 0
fi

APPIMAGETOOL="$(command -v appimagetool || true)"
if [[ -z "$APPIMAGETOOL" ]]; then
    APPIMAGETOOL="$BUILD_ROOT/appimagetool-$ARCH.AppImage"
    if [[ ! -x "$APPIMAGETOOL" ]]; then
        URL="https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-$ARCH.AppImage"
        echo "Downloading appimagetool from $URL..."
        curl -fL "$URL" -o "$APPIMAGETOOL"
        chmod +x "$APPIMAGETOOL"
    fi
fi

OUT_FILE="$DIST_DIR/PyTinyTask-$ARCH.AppImage"
ARCH="$ARCH" "$APPIMAGETOOL" --appimage-extract-and-run "$APPDIR" "$OUT_FILE"
chmod +x "$OUT_FILE"
echo "Built $OUT_FILE"
