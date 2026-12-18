"""Tests for the Windows Desktop GUI (`freefall gui`) wired into real Freefall."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from pathlib import Path

from freefall.audio.utterance import is_stop
from freefall.cli import build_parser
from freefall.win_gui.bridge import (
    PROVIDERS_CATALOG,
    build_provider_spec,
    get_public_config,
    load_gui_config,
    update_gui_config,
)
from freefall.win_gui.hardware import detect_hardware, score_model_fit
from freefall.win_gui.server import create_server


def test_cli_registers_gui_subcommand() -> None:
    parser = build_parser()
    args = parser.parse_args(["gui", "--no-window", "--port", "0"])
    assert args.cmd == "gui"
    assert args.no_window is True


def test_real_utterance_turkish_stop_words() -> None:
    for phrase in ("Dur", "durdur!", "İptal et", "vazgeç", "bırak", "Yeter", "Lütfen dur"):
        assert is_stop(phrase), phrase


def test_gui_config_masks_keys_and_builds_specs(tmp_path: Path, monkeypatch) -> None:
    cfg_file = tmp_path / "win_gui_config.json"
    monkeypatch.setenv("FREEFALL_WIN_GUI_CONFIG", str(cfg_file))

    update_gui_config(
        {
            "provider": "anthropic",
            "models": {"anthropic": "claude-sonnet-4-6", "gemini": "gemini-2.5-flash"},
            "api_keys": {"anthropic": "sk-ant-api03-supersecret9876"},
        }
    )
    pub = get_public_config(load_gui_config())
    assert pub["provider"] == "anthropic"
    assert pub["has_keys"]["anthropic"] is True
    assert "supersecret" not in pub["api_keys"]["anthropic"]
    assert "..." in pub["api_keys"]["anthropic"]

    # Masked value must not overwrite real secret
    update_gui_config({"mode": "live", "api_keys": {"anthropic": pub["api_keys"]["anthropic"]}})
    raw = load_gui_config()
    assert raw["api_keys"]["anthropic"] == "sk-ant-api03-supersecret9876"
    assert build_provider_spec(raw, "anthropic") == "anthropic:claude-sonnet-4-6"
    assert {"fake", "ollama", "gemini", "anthropic", "openai", "openrouter", "deepseek", "lmstudio"} <= set(
        PROVIDERS_CATALOG
    )


def test_hardware_detection_and_scoring() -> None:
    hw = detect_hardware()
    assert hw["ram_gb"] > 0
    assert hw["cpu_threads"] >= 1
    assert any(k in score_model_fit(2.8, hw) for k in ("Optimal", "Runnable", "Heavy"))


def test_http_gui_server_e2e_with_real_freefall_fake(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FREEFALL_WIN_GUI_CONFIG", str(tmp_path / "win_gui_config.json"))
    server, state = create_server(host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5) as resp:
            status = json.loads(resp.read().decode("utf-8"))
        assert status["ok"] is True
        assert "providers" in status["config"]

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hardware/recommendations", timeout=8) as resp:
            hw = json.loads(resp.read().decode("utf-8"))
        assert hw["hardware"]["ram_gb"] > 0
        assert len(hw["vision_models"]) >= 5

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/run",
            data=json.dumps({"goal": "click center", "mode": "dry-run", "provider": "fake"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            started = json.loads(resp.read().decode("utf-8"))
        assert started["ok"] is True
        assert started["spec"] == "fake:demo"

        deadline = time.time() + 15.0
        while state.runner.is_running() and time.time() < deadline:
            time.sleep(0.1)
        snap = state.runner.get_snapshot()
        assert snap["running"] is False
        assert any("dry run" in ln.lower() for ln in snap["logs"]), snap["logs"]
        if os.name == "nt":
            assert len(snap["screenshot_b64"]) > 500
    finally:
        state.shutdown_event.set()
        server.shutdown()
        server.server_close()
