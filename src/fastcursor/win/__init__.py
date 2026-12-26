"""Everything that calls the Windows API, except the styles of our own windows in ui/win_style.py."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..interfaces import Desktop


def create_desktop() -> Desktop:
    """Call it before tkinter creates a window."""
    from .desktop import WindowsDesktop

    return WindowsDesktop()
