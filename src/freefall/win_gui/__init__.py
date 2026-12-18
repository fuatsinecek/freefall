"""Windows 11 Desktop GUI for Freefall (Skydive alternative for Windows)."""

__all__ = ["create_server", "run_desktop_app"]

from .desktop import run_desktop_app
from .server import create_server
