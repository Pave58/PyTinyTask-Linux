"""Runtime compositor capability facade (KDE/KWin and GNOME/Mutter)."""

from __future__ import annotations

import os
from typing import Optional

from . import gnome, kwin


def desktop_kind() -> str:
    """Return ``'kde'``, ``'gnome'``, or ``'other'`` based on desktop env vars."""
    desktop = (
        os.environ.get("XDG_CURRENT_DESKTOP", "")
        + ":"
        + os.environ.get("XDG_SESSION_DESKTOP", "")
    ).upper()
    if any(token in desktop for token in ("KDE", "PLASMA")):
        return "kde"
    if any(token in desktop for token in ("GNOME", "MUTTER", "UBUNTU", "PANTHEON")):
        return "gnome"
    return "other"


def is_kde() -> bool:
    return desktop_kind() == "kde"


def is_gnome() -> bool:
    return desktop_kind() == "gnome"


def get_bridge():
    """Return the active compositor bridge (KWin or GNOME), or ``None``."""
    if is_gnome():
        return gnome.get_bridge()
    return kwin.get_bridge()


def get_tracker():
    """Return the active compositor cursor tracker, or ``None``."""
    if is_gnome():
        return gnome.get_tracker()
    return kwin.get_tracker()


def bridge_error() -> Optional[str]:
    """Return the most recent error message for the active compositor backend."""
    if is_gnome():
        return gnome.bridge_error()
    return kwin.bridge_error()


def cursor_feed_required_error() -> str:
    """Explain why mouse recording cannot start without the compositor cursor feed.

    The real pointer position is only known to the compositor. Raw device
    deltas cannot replace it: they are unaccelerated device units, not the
    on-screen pixels the user saw.
    """
    detail = bridge_error()
    if is_gnome():
        head = (
            "Mouse recording needs the PyTinyTask GNOME Shell extension, which gives "
            "the exact pointer position. Without it the recorded mouse path would start "
            "in the wrong place and replay in the wrong places."
        )
        tail = "Open Desktop Setup to install and enable it, then log out and back in."
    elif is_kde():
        head = (
            "Mouse recording needs the KWin desktop bridge, which gives the exact "
            "pointer position. Without it the recorded mouse path would start in the "
            "wrong place and replay in the wrong places."
        )
        tail = "Open Desktop Setup to set it up."
    else:
        head = (
            "Mouse recording is not supported on this desktop: it has no compositor "
            "bridge to report the exact pointer position, so the recorded path would "
            "start in the wrong place and replay in the wrong places."
        )
        tail = "Keyboard recording still works; mouse recording needs KDE or GNOME."
    message = head
    if detail:
        message += f" Details: {str(detail).rstrip('.')}."
    return f"{message} {tail}"


def capture_setup_problem() -> Optional[str]:
    """Startup health-check message for unavailable screen capture, or ``None``.

    Only GNOME routes capture exclusively through its extension; other
    desktops have working fallbacks and nothing to report here.
    """
    if not is_gnome():
        return None
    return gnome.capture_setup_problem()


def backend_name() -> str:
    """Short identifier for logging (``'gnome'``, ``'kwin'``, or ``'none'``)."""
    if is_gnome():
        return "gnome" if gnome.get_bridge() is not None else "none"
    return "kwin" if kwin.get_bridge() is not None else "none"


def shutdown() -> None:
    """Cleanly close whichever compositor bridge/tracker was initialized."""
    for mod in (kwin, gnome):
        try:
            tracker = getattr(mod, "_tracker", None)
            if tracker is not None:
                tracker._refs = 0
            bridge = getattr(mod, "_bridge", None)
            if bridge is not None:
                bridge.close()
        except Exception:
            pass
