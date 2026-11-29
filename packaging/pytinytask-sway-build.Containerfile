FROM registry.fedoraproject.org/fedora:44
RUN dnf -y install \
    gcc gcc-c++ meson ninja-build pkgconf-pkg-config git \
    wayland-devel wayland-protocols-devel \
    pixman-devel libdrm-devel libxkbcommon-devel \
    mesa-libEGL-devel mesa-libGLES-devel libgbm-devel \
    libinput-devel libseat-devel libudev-devel \
    libdisplay-info-devel libliftoff-devel glslang \
    xorg-x11-server-Xwayland-devel \
    libxcb-devel xcb-util-devel xcb-util-wm-devel xcb-util-renderutil-devel \
    xcb-util-image-devel xcb-util-keysyms-devel xcb-util-xrm-devel \
    cairo-devel gdk-pixbuf2-devel json-c-devel libevdev-devel pcre2-devel \
    systemd-devel pango-devel scdoc \
    && dnf clean all
WORKDIR /work
