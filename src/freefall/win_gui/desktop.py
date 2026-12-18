"""Launches Freefall Windows Desktop UI via Edge/Chrome `--app` mode."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path

from .server import create_server
from .tray import FreefallTrayIcon


def _find_app_browser() -> str | None:
    if sys.platform == "win32":
        candidates = [
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
            / "Microsoft"
            / "Edge"
            / "Application"
            / "msedge.exe",
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
            / "Microsoft"
            / "Edge"
            / "Application"
            / "msedge.exe",
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
            / "Google"
            / "Chrome"
            / "Application"
            / "chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
            / "Google"
            / "Chrome"
            / "Application"
            / "chrome.exe",
        ]
        for c in candidates:
            if c.is_file():
                return str(c)
        return shutil.which("msedge") or shutil.which("chrome")
    return shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("microsoft-edge")


def _open_browser_window(browser_bin: str | None, url: str, profile_dir: str, *, compact: bool) -> subprocess.Popen | None:
    target_url = f"{url}/?compact=1" if compact else url
    size_flag = "--window-size=448,720" if compact else "--window-size=1280,820"
    if browser_bin:
        return subprocess.Popen(
            [
                browser_bin,
                f"--app={target_url}",
                size_flag,
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
            ]
        )
    webbrowser.open(target_url)
    return None


def run_desktop_app(
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    no_window: bool = False,
    compact: bool = False,
    tray: bool = False,
) -> int:
    """Start the local GUI HTTP/SSE server and open the desktop window (optionally with system tray)."""
    server, state = create_server(host=host, port=port)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"

    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    if no_window and not tray:
        print(f"Freefall Windows GUI listening at {url}", flush=True)
        try:
            state.shutdown_event.wait()
        except KeyboardInterrupt:
            pass
        finally:
            state.runner.overlay.close()
            state.shutdown_event.set()
            server.shutdown()
            server.server_close()
        return 0

    profile_dir = tempfile.mkdtemp(prefix="freefall-win-ui-")
    browser_bin = _find_app_browser()
    tray_icon: FreefallTrayIcon | None = None

    def open_popover() -> None:
        _open_browser_window(browser_bin, url, profile_dir, compact=True)

    def open_full() -> None:
        _open_browser_window(browser_bin, url, profile_dir, compact=False)

    try:
        if tray:
            tray_icon = FreefallTrayIcon(
                on_open_popover=open_popover,
                on_open_full=open_full,
                on_stop_task=lambda: state.runner.stop("Stopped from system tray"),
                on_quit=lambda: state.shutdown_event.set(),
            )
            tray_icon.start()
            if not no_window:
                _open_browser_window(browser_bin, url, profile_dir, compact=compact)
            print(f"Freefall Windows Tray running at {url}", flush=True)
            state.shutdown_event.wait()
        else:
            proc = _open_browser_window(browser_bin, url, profile_dir, compact=compact)
            if proc is not None:
                proc.wait()
            else:
                state.shutdown_event.wait()
    finally:
        if tray_icon is not None:
            tray_icon.stop()
        state.runner.overlay.close()
        state.runner.stop("Window closed")
        state.shutdown_event.set()
        server.shutdown()
        server.server_close()
        shutil.rmtree(profile_dir, ignore_errors=True)
    return 0
