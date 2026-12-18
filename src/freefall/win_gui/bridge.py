"""Bridge between the Windows Desktop UI and the real Freefall core engine."""

from __future__ import annotations

import copy
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from freefall import __version__
from freefall.audio.utterance import is_stop as is_stop_command
from freefall.config import DEFAULT_KEY_ENVS, Config, split_spec

from .background import dispatch_background_command, map_frame_to_screen, validate_target_hwnd
from .overlay import CompanionOverlay
from .windows_util import EscTwiceWatcher, capture_preview

PROVIDERS_CATALOG: dict[str, dict[str, Any]] = {
    "fake": {
        "label": "Demo Mode (No API Key)",
        "needs_key": False,
        "env_var": None,
        "default_model": "demo",
        "suggested_models": ["demo"],
    },
    "ollama": {
        "label": "Ollama (Local / Offline)",
        "needs_key": False,
        "env_var": None,
        "default_model": "qwen2.5vl:3b",
        "suggested_models": [
            "qwen2.5vl:3b",
            "gemma3:4b",
            "qwen2.5vl:7b",
            "minicpm-v:8b",
            "llama3.2-vision:11b",
        ],
    },
    "gemini": {
        "label": "Google Gemini",
        "needs_key": True,
        "env_var": "GEMINI_API_KEY",
        "default_model": "gemini-2.5-flash",
        "suggested_models": [
            "gemini-2.5-flash",
            "gemini-2.5-pro",
            "gemini-3.1-flash-lite",
            "gemini-2.0-flash",
        ],
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "needs_key": True,
        "env_var": "ANTHROPIC_API_KEY",
        "default_model": "claude-sonnet-4-6",
        "suggested_models": [
            "claude-sonnet-4-6",
            "claude-opus-4-6",
            "claude-haiku-4-5",
            "claude-sonnet-4-5",
        ],
    },
    "openai": {
        "label": "OpenAI (ChatGPT API)",
        "needs_key": True,
        "env_var": "OPENAI_API_KEY",
        "default_model": "gpt-4.1-mini",
        "suggested_models": [
            "gpt-4.1-mini",
            "gpt-4.1",
            "gpt-4o",
            "gpt-6-luna",
        ],
    },
    "openrouter": {
        "label": "OpenRouter (Any Model)",
        "needs_key": True,
        "env_var": "OPENROUTER_API_KEY",
        "default_model": "anthropic/claude-haiku-5.5",
        "suggested_models": [
            "anthropic/claude-haiku-5.5",
            "google/gemini-3.1-flash-lite",
            "google/gemini-2.5-flash",
            "openai/gpt-4.1-mini",
        ],
    },
    "deepseek": {
        "label": "DeepSeek",
        "needs_key": True,
        "env_var": "DEEPSEEK_API_KEY",
        "default_model": "deepseek-chat",
        "suggested_models": ["deepseek-chat", "deepseek-reasoner"],
    },
    "lmstudio": {
        "label": "LM Studio (Local)",
        "needs_key": False,
        "env_var": None,
        "default_model": "qwen2.5-vl-7b-instruct",
        "suggested_models": ["qwen2.5-vl-7b-instruct", "qwen2.5-vl-3b-instruct"],
    },
}


def get_gui_config_path() -> Path:
    override = os.environ.get("FREEFALL_WIN_GUI_CONFIG")
    if override:
        p = Path(override)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    d = Path.home() / ".freefall"
    d.mkdir(parents=True, exist_ok=True)
    return d / "win_gui_config.json"


def mask_secret(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}...{s[-4:]}"


def default_gui_config() -> dict[str, Any]:
    api_keys: dict[str, str] = {}
    for vendor, meta in PROVIDERS_CATALOG.items():
        if meta["needs_key"]:
            found = ""
            for env_name in DEFAULT_KEY_ENVS.get(vendor, []):
                if os.environ.get(env_name, "").strip():
                    found = os.environ[env_name].strip()
                    break
            api_keys[vendor] = found

    return {
        "provider": "fake",
        "mode": "dry-run",
        "language": "tr",
        "max_turns": 6,
        "speak_replies": True,
        "ollama_base": os.environ.get("FREEFALL_OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1"),
        "lmstudio_base": os.environ.get("FREEFALL_LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1"),
        "models": {k: v["default_model"] for k, v in PROVIDERS_CATALOG.items()},
        "api_keys": api_keys,
    }


def load_gui_config() -> dict[str, Any]:
    cfg = default_gui_config()
    p = get_gui_config_path()
    if not p.exists():
        return cfg
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return cfg
        for key in ("provider", "mode", "language", "max_turns", "speak_replies", "ollama_base", "lmstudio_base"):
            if key in raw:
                cfg[key] = raw[key]
        if isinstance(raw.get("models"), dict):
            cfg["models"].update({str(k): str(v) for k, v in raw["models"].items() if v})
        if isinstance(raw.get("api_keys"), dict):
            for k, v in raw["api_keys"].items():
                if k in cfg["api_keys"] and isinstance(v, str) and v.strip():
                    cfg["api_keys"][k] = v.strip()
    except Exception:
        return cfg
    return cfg


def save_gui_config(cfg: dict[str, Any]) -> None:
    p = get_gui_config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def get_public_config(cfg: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(cfg)
    raw_keys = out.get("api_keys") or {}
    out["api_keys"] = {k: mask_secret(str(v)) for k, v in raw_keys.items()}
    out["has_keys"] = {k: bool(str(v).strip()) for k, v in raw_keys.items()}
    out["providers"] = PROVIDERS_CATALOG
    return out


def update_gui_config(patch: dict[str, Any]) -> dict[str, Any]:
    cfg = load_gui_config()
    if patch.get("provider") in PROVIDERS_CATALOG:
        cfg["provider"] = str(patch["provider"])
    if patch.get("mode") in {"dry-run", "background", "live"}:
        cfg["mode"] = str(patch["mode"])
    if patch.get("language") in {"tr", "en", "auto"}:
        cfg["language"] = str(patch["language"])
    if "max_turns" in patch:
        try:
            cfg["max_turns"] = max(1, min(15, int(patch["max_turns"])))
        except (TypeError, ValueError):
            pass
    if "speak_replies" in patch:
        cfg["speak_replies"] = bool(patch["speak_replies"])
    for key in ("ollama_base", "lmstudio_base"):
        if isinstance(patch.get(key), str) and patch[key].strip():
            cfg[key] = patch[key].strip().rstrip("/")
    if isinstance(patch.get("models"), dict):
        for k, v in patch["models"].items():
            if k in cfg["models"] and isinstance(v, str) and v.strip():
                cfg["models"][k] = v.strip()
    if isinstance(patch.get("api_keys"), dict):
        for k, v in patch["api_keys"].items():
            if k in cfg["api_keys"] and isinstance(v, str):
                s = v.strip()
                if s and "..." not in s and set(s) != {"*"}:
                    cfg["api_keys"][k] = s
    if isinstance(patch.get("clear_keys"), list):
        for k in patch["clear_keys"]:
            if k in cfg["api_keys"]:
                cfg["api_keys"][k] = ""
    save_gui_config(cfg)
    return cfg


def build_child_env(cfg: dict[str, Any]) -> dict[str, str]:
    """Build subprocess environment passing configured API keys only to the Freefall child process."""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    for vendor, meta in PROVIDERS_CATALOG.items():
        env_var = meta.get("env_var")
        val = str((cfg.get("api_keys") or {}).get(vendor) or "").strip()
        if env_var and val:
            env[env_var] = val
    if cfg.get("ollama_base"):
        base = str(cfg["ollama_base"]).rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
        env["FREEFALL_OLLAMA_BASE_URL"] = base
    if cfg.get("lmstudio_base"):
        base = str(cfg["lmstudio_base"]).rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
        env["FREEFALL_LMSTUDIO_BASE_URL"] = base
    return env


def build_provider_spec(cfg: dict[str, Any], provider_override: str | None = None) -> str:
    vendor = (provider_override or str(cfg.get("provider") or "fake")).strip().lower()
    model = str((cfg.get("models") or {}).get(vendor) or PROVIDERS_CATALOG.get(vendor, {}).get("default_model", "demo")).strip()
    return f"{vendor}:{model}"


def run_freefall_doctor(cfg: dict[str, Any], ping_spec: str | None = None) -> dict[str, Any]:
    """Run real `freefall doctor` (optionally with `--ping-spec`) and capture clean output."""
    cmd = [sys.executable, "-m", "freefall.cli", "doctor"]
    if ping_spec:
        cmd += ["--ping-spec", ping_spec]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(
        cmd,
        env=build_child_env(cfg),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=25,
        creationflags=creationflags,
    )
    return {"ok": res.returncode == 0, "returncode": res.returncode, "output": (res.stdout + "\n" + res.stderr).strip()}


def ping_provider(cfg: dict[str, Any], provider: str, model: str | None = None, api_key: str | None = None) -> dict[str, Any]:
    """Test a provider using Freefall's own `cli._ping` function or local server check."""
    temp = copy.deepcopy(cfg)
    if model:
        temp["models"][provider] = model
    if api_key and "..." not in api_key:
        temp["api_keys"][provider] = api_key

    if provider == "fake":
        return {"ok": True, "provider": provider, "message": "Demo provider ready (fake:demo)."}

    if provider in {"ollama", "lmstudio"}:
        from .hardware import list_ollama_models
        if provider == "ollama":
            info = list_ollama_models(str(temp.get("ollama_base") or "http://127.0.0.1:11434"))
            if not info["ok"]:
                return {"ok": False, "provider": provider, "message": f"Ollama unreachable: {info.get('error')}"}
            return {"ok": True, "provider": provider, "message": f"Ollama reachable ({len(info['models'])} local models)."}

    spec = build_provider_spec(temp, provider)
    doc = run_freefall_doctor(temp, ping_spec=spec)
    lines = [ln.strip() for ln in doc["output"].splitlines() if "ping " in ln.lower() or spec.lower() in ln.lower() or "error" in ln.lower()]
    tail = lines[-1] if lines else doc["output"].splitlines()[-1]
    ok = doc["ok"] and ("error" not in tail.lower() and "fail" not in tail.lower() and "missing" not in tail.lower())
    return {"ok": ok, "provider": provider, "message": tail}


_FRAME_RE = re.compile(r"frame #\d+.*?(\d+)x(\d+)")
_COORD_CMD_RE = re.compile(r"cmd \d+\.\d+\s+(click|double_click|right_click|move)\s+(\d+)\s+(\d+)")
_ANY_CMD_RE = re.compile(r"cmd \d+\.\d+\s+(click|double_click|right_click|type|press)\s+(.*)")
_SAY_RE = re.compile(r'say:\s+"(.*)"$')
_RESULT_RE = re.compile(r"result:\s+(.*)$")


def get_history_path() -> Path:
    override = os.environ.get("FREEFALL_WIN_GUI_HISTORY")
    if override:
        p = Path(override)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    d = Path.home() / ".freefall"
    d.mkdir(parents=True, exist_ok=True)
    return d / "win_gui_history.json"


def load_history() -> list[dict[str, Any]]:
    p = get_history_path()
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def append_history(entry: dict[str, Any]) -> None:
    items = load_history()
    items.insert(0, entry)
    items = items[:50]
    get_history_path().write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")


def clear_history() -> None:
    p = get_history_path()
    if p.exists():
        p.write_text("[]", encoding="utf-8")


class FreefallGuiRunner:
    """Streams real `freefall run` subprocess execution to SSE clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._running = False
        self._subscribers: list[queue.Queue[dict[str, Any]]] = []
        self._last_screenshot_b64 = ""
        self._logs: list[str] = []
        self.overlay = CompanionOverlay()

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "version": __version__,
                "screenshot_b64": self._last_screenshot_b64,
                "logs": list(self._logs[-50:]),
            }

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _publish(self, event_type: str, data: dict[str, Any]) -> None:
        payload = {"type": event_type, "ts": time.time(), **data}
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                pass

    def stop(self, reason: str = "Stopped by user") -> None:
        with self._lock:
            proc = self._proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        self._publish("stopped", {"message": reason})

    def start(
        self,
        goal: str,
        mode: str | None = None,
        provider_override: str | None = None,
        cfg_override: dict[str, Any] | None = None,
        target_hwnd: int | None = None,
        use_overlay: bool = True,
    ) -> dict[str, Any]:
        cleaned = (goal or "").strip()
        if not cleaned:
            raise ValueError("Task prompt cannot be empty.")

        if is_stop_command(cleaned):
            self.stop(f"Spoken/typed stop command recognized: '{cleaned}'")
            return {"ok": True, "stopped": True, "message": "Stopped via stop command."}

        cfg = copy.deepcopy(cfg_override or load_gui_config())
        chosen_mode = (mode or str(cfg.get("mode") or "dry-run")).strip().lower()
        if chosen_mode not in {"dry-run", "background", "live"}:
            chosen_mode = "dry-run"
        spec = build_provider_spec(cfg, provider_override)
        vendor, _ = split_spec(spec)
        if chosen_mode == "live" and vendor == "fake":
            raise ValueError("Demo mode (fake:demo) runs in dry-run or background mode only. Select a real model for Drive.")
        bound_hwnd: int | None = None
        if chosen_mode == "background":
            if not target_hwnd:
                raise ValueError("Select a target window for Background mode first.")
            bound_hwnd, _ = validate_target_hwnd(int(target_hwnd))

        with self._lock:
            if self._running:
                raise RuntimeError("A Freefall session is already running. Stop it first (Esc x 2).")
            self._running = True
            self._logs = []

        t = threading.Thread(
            target=self._worker,
            args=(cleaned, chosen_mode, spec, cfg, bound_hwnd, bool(use_overlay)),
            daemon=True,
        )
        t.start()
        return {"ok": True, "mode": chosen_mode, "spec": spec, "target_hwnd": bound_hwnd}

    def _worker(
        self,
        goal: str,
        mode: str,
        spec: str,
        cfg: dict[str, Any],
        target_hwnd: int | None = None,
        use_overlay: bool = True,
    ) -> None:
        watcher = EscTwiceWatcher(self.stop)
        watcher.start()
        started_at = time.time()
        cmd = [
            sys.executable,
            "-m",
            "freefall.cli",
            "run",
            "--provider",
            spec,
            "--text",
            goal,
            "--max-turns",
            str(int(cfg.get("max_turns") or 6)),
        ]
        lang = str(cfg.get("language") or "tr").strip()
        if lang:
            cmd += ["--stt-language", lang]
        if mode == "live":
            cmd += ["--live", "--yes-live"]
        else:
            # Both dry-run and background use Freefall's non-injecting planner;
            # background dispatches actions exclusively to `target_hwnd` via PostMessageW.
            cmd += ["--dry-run"]

        self._publish("started", {"goal": goal, "mode": mode, "spec": spec, "target_hwnd": target_hwnd})
        if use_overlay:
            self.overlay.move_to(940, 120, "thinking", "Thinking...")

        frame_w, frame_h = 1280, 720
        screen_w, screen_h = 1920, 1080
        try:
            _, preview_meta = capture_preview(max_width=640)
            screen_w = int(preview_meta.get("capture_w") or 1920)
            screen_h = int(preview_meta.get("capture_h") or 1080)
        except Exception:
            pass
        last_marker: dict[str, Any] | None = None
        last_say = ""
        final_result = ""
        run_status = "error"
        step_count = 0

        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=build_child_env(cfg),
                creationflags=creationflags,
            )
            with self._lock:
                self._proc = proc

            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.rstrip("\r\n")
                if not line:
                    continue
                with self._lock:
                    self._logs.append(line)

                fm = _FRAME_RE.search(line)
                if fm:
                    frame_w, frame_h = int(fm.group(1)), int(fm.group(2))

                cm = _COORD_CMD_RE.search(line)
                if cm:
                    act_name, cx, cy = cm.group(1), int(cm.group(2)), int(cm.group(3))
                    last_marker = {
                        "x": cx,
                        "y": cy,
                        "frame_w": frame_w,
                        "frame_h": frame_h,
                        "label": f"{act_name.upper()} ({cx}, {cy})",
                    }
                    if use_overlay:
                        sx, sy = map_frame_to_screen(cx, cy, frame_w, frame_h, screen_w, screen_h)
                        self.overlay.move_to(sx, sy, "working", f"{act_name.title()} ({cx},{cy})")
                    b64, _ = capture_preview(marker=last_marker)
                    with self._lock:
                        self._last_screenshot_b64 = b64
                    self._publish("preview", {"screenshot_b64": b64, "marker": last_marker})

                am = _ANY_CMD_RE.search(line)
                if am:
                    step_count += 1
                    if mode == "background" and target_hwnd:
                        bg_note = dispatch_background_command(
                            target_hwnd,
                            am.group(1),
                            am.group(2),
                            frame_w=frame_w,
                            frame_h=frame_h,
                            screen_w=screen_w,
                            screen_h=screen_h,
                        )
                        if bg_note:
                            self._publish("log", {"line": f"[background] {bg_note}"})

                sm = _SAY_RE.search(line)
                if sm:
                    last_say = sm.group(1)

                rm = _RESULT_RE.search(line)
                if rm:
                    final_result = rm.group(1)

                self._publish("log", {"line": line})

            rc = proc.wait()
            if not self._last_screenshot_b64 or last_marker is None:
                b64, _ = capture_preview(marker=last_marker)
                with self._lock:
                    self._last_screenshot_b64 = b64
            if rc == 0:
                run_status = "done"
                reply = final_result or last_say or "Freefall run completed."
                if use_overlay:
                    self.overlay.move_to(
                        int(self.overlay._cur_x), int(self.overlay._cur_y), "done", "Done"
                    )
                self._publish("done", {"reply": reply, "say": last_say, "screenshot_b64": self._last_screenshot_b64})
            else:
                if use_overlay:
                    self.overlay.move_to(
                        int(self.overlay._cur_x), int(self.overlay._cur_y), "error", f"Stopped ({rc})"
                    )
                self._publish("error", {"message": f"Freefall exited with code {rc}. Check logs."})
        except Exception as exc:
            if use_overlay:
                self.overlay.move_to(940, 120, "error", "Error")
            self._publish("error", {"message": str(exc)})
        finally:
            watcher.stop()
            duration_s = round(time.time() - started_at, 1)
            try:
                append_history(
                    {
                        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "goal": goal,
                        "mode": mode,
                        "spec": spec,
                        "status": run_status,
                        "steps": step_count,
                        "duration_s": duration_s,
                        "summary": final_result or last_say or "",
                    }
                )
            except Exception:
                pass
            if use_overlay:
                def _auto_hide() -> None:
                    time.sleep(1.8)
                    if not self.is_running():
                        self.overlay.hide()
                threading.Thread(target=_auto_hide, daemon=True).start()
            with self._lock:
                self._proc = None
                self._running = False
            self._publish("finished", {})
