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


def run_desktop_app(*, host: str = "127.0.0.1", port: int = 0, no_window: bool = False) -> int:
    """Start the local GUI HTTP/SSE server and open the desktop app window."""
    server, state = create_server(host=host, port=port)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"

    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    if no_window:
        print(f"Freefall Windows GUI listening at {url}", flush=True)
        try:
            state.shutdown_event.wait()
        except KeyboardInterrupt:
            pass
        finally:
            state.shutdown_event.set()
            server.shutdown()
            server.server_close()
        return 0

    profile_dir = tempfile.mkdtemp(prefix="freefall-win-ui-")
    try:
        browser_bin = _find_app_browser()
        if browser_bin:
            proc = subprocess.Popen(
                [
                    browser_bin,
                    f"--app={url}",
                    "--window-size=1280,840",
                    f"--user-data-dir={profile_dir}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-extensions",
                ]
            )
            proc.wait()
        else:
            webbrowser.open(url)
            state.shutdown_event.wait()
    finally:
        state.runner.stop("Window closed")
        state.shutdown_event.set()
        server.shutdown()
        server.server_close()
        shutil.rmtree(profile_dir, ignore_errors=True)
    return 0
