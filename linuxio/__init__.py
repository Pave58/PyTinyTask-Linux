"""Linux (Wayland-first) input/output backend for PyTinyTask."""

from . import compositor, gnome, keycodes, kwin, screen, system  # noqa: F401
from .compat import keyboard, mouse  # noqa: F401
from .evdev_input import get_hub  # noqa: F401
from .uinput import UInputError  # noqa: F401
