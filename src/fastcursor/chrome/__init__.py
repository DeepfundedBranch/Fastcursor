"""The dedicated Chrome, controlled over the Chrome DevTools Protocol."""

from .browser import Chrome
from .launch import find_chrome

__all__ = ["Chrome", "find_chrome"]
