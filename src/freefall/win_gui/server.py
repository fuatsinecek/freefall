"""Local HTTP + SSE server backing the Freefall Windows Desktop GUI."""

from __future__ import annotations

import json
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from freefall import __version__

from .bridge import (
    FreefallGuiRunner,
    clear_history,
    get_public_config,
    load_gui_config,
    load_history,
    ping_provider,
    run_freefall_doctor,
    update_gui_config,
)
from .hardware import get_hardware_recommendations, pull_ollama_model
from .windows_util import capture_preview, list_windows


class GuiServerState:
    """Shared server state."""

    def __init__(self) -> None:
        self.runner = FreefallGuiRunner()
        self.shutdown_event = threading.Event()


def _load_ui_html() -> str:
    return Path(__file__).with_name("ui.html").read_text(encoding="utf-8")


class FreefallGuiHandler(BaseHTTPRequestHandler):
    server_version = f"FreefallWinGUI/{__version__}"
    protocol_version = "HTTP/1.1"

    @property
    def state(self) -> GuiServerState:
        return self.server.gui_state  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, code: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            raise ValueError("JSON object expected")
        return data

    def do_GET(self) -> None:
        path = urlparse(self.path).path

        if path == "/":
            html = _load_ui_html().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(html)
            return

        if path == "/api/status":
            cfg = load_gui_config()
            self._send_json(
                200,
                {
                    "ok": True,
                    "version": __version__,
                    "config": get_public_config(cfg),
                    "agent": self.state.runner.get_snapshot(),
                },
            )
            return

        if path == "/api/config":
            self._send_json(200, {"ok": True, "config": get_public_config(load_gui_config())})
            return

        if path == "/api/windows":
            self._send_json(200, {"ok": True, "windows": list_windows()})
            return

        if path == "/api/history":
            self._send_json(200, {"ok": True, "items": load_history()})
            return

        if path == "/api/screenshot":
            try:
                b64, meta = capture_preview()
                self._send_json(200, {"ok": True, "screenshot_b64": b64, "meta": meta})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/doctor":
            try:
                res = run_freefall_doctor(load_gui_config())
                self._send_json(200, {"ok": True, **res})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/hardware/recommendations":
            cfg = load_gui_config()
            self._send_json(200, get_hardware_recommendations(str(cfg.get("ollama_base") or "http://127.0.0.1:11434")))
            return

        if path == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            sub = self.state.runner.subscribe()
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while not self.state.shutdown_event.is_set():
                    try:
                        ev = sub.get(timeout=15.0)
                        line = f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")
                        self.wfile.write(line)
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                self.state.runner.unsubscribe(sub)
            return

        self._send_json(404, {"ok": False, "error": f"Not found: {path}"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._read_json()
        except Exception as exc:
            self._send_json(400, {"ok": False, "error": f"Invalid JSON: {exc}"})
            return

        if path == "/api/config":
            cfg = update_gui_config(body)
            self._send_json(200, {"ok": True, "config": get_public_config(cfg)})
            return

        if path == "/api/providers/test":
            cfg = load_gui_config()
            provider = str(body.get("provider") or cfg.get("provider") or "fake")
            model = body.get("model") if isinstance(body.get("model"), str) else None
            api_key = body.get("api_key") if isinstance(body.get("api_key"), str) else None
            res = ping_provider(cfg, provider, model=model, api_key=api_key)
            self._send_json(200 if res.get("ok") else 400, res)
            return

        if path == "/api/run":
            try:
                raw_hwnd = body.get("target_hwnd")
                target_hwnd = int(raw_hwnd) if raw_hwnd else None
                res = self.state.runner.start(
                    goal=str(body.get("goal") or ""),
                    mode=str(body.get("mode") or "") or None,
                    provider_override=str(body.get("provider") or "").strip() or None,
                    target_hwnd=target_hwnd,
                    use_overlay=bool(body.get("use_overlay", True)),
                )
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/history/clear":
            clear_history()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/overlay/test":
            self.state.runner.overlay.move_to(960, 480, "working", "Freefall Companion")
            threading.Timer(2.0, self.state.runner.overlay.hide).start()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/stop":
            self.state.runner.stop(str(body.get("reason") or "Stopped by user"))
            self._send_json(200, {"ok": True})
            return

        if path == "/api/ollama/pull":
            model_name = str(body.get("model") or "").strip()
            if not model_name:
                self._send_json(400, {"ok": False, "error": "Model name is required."})
                return
            cfg = load_gui_config()
            try:
                res = pull_ollama_model(model_name, str(cfg.get("ollama_base") or "http://127.0.0.1:11434"))
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if path == "/api/shutdown":
            self.state.runner.stop("Shutting down")
            self.state.shutdown_event.set()
            self._send_json(200, {"ok": True})
            return

        self._send_json(404, {"ok": False, "error": f"Not found: {path}"})


def create_server(host: str = "127.0.0.1", port: int = 0) -> tuple[ThreadingHTTPServer, GuiServerState]:
    state = GuiServerState()
    httpd = ThreadingHTTPServer((host, port), FreefallGuiHandler)
    httpd.daemon_threads = True
    httpd.gui_state = state  # type: ignore[attr-defined]
    return httpd, state
