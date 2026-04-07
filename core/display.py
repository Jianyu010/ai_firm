"""
core/display.py — thin re-export shim.

The Qt-based implementation lives in core/gui.py.
All existing imports (from core.display import ui) continue to work unchanged.
The original Rich/terminal implementation is preserved in core/display_terminal.py.
"""

from core.gui import ui, FirmDisplay  # noqa: F401

__all__ = ["ui", "FirmDisplay"]
