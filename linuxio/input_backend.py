"""Input backend contract used by a single macro player instance.

The default Linux player still uses the existing ``/dev/uinput`` path. A
player-specific backend can instead own an isolated compositor connection and
receive all events from that player without changing process-global input
state.
"""

from typing import Protocol


class InputBackend(Protocol):
    """Operations required to execute and safely release macro input."""

    def move_absolute(self, x: int, y: int) -> None: ...

    def move_relative(self, dx: float, dy: float) -> None: ...

    def button(self, name_or_code, pressed: bool) -> None: ...

    def scroll(self, dx: float = 0, dy: float = 0) -> None: ...

    def key(self, code: int, pressed: bool) -> None: ...

    def capture_screen(self, region=None): ...

    def release_all(self) -> None: ...
