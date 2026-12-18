"""Windows hardware detection & local Ollama vision model recommendations."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import urllib.request
from typing import Any

# Curated Vision-capable local models for Ollama computer-use agents
LOCAL_VISION_MODELS: list[dict[str, Any]] = [
    {
        "ollama_tag": "qwen2.5vl:3b",
        "name": "Qwen 2.5 VL 3B",
        "params_b": 3.0,
        "vram_gb": 2.8,
        "role": "Fastest local screen agent (laptop friendly)",
    },
    {
        "ollama_tag": "gemma3:4b",
        "name": "Gemma 3 4B Vision",
        "params_b": 4.0,
        "vram_gb": 3.4,
        "role": "Lightweight multimodal + strong multilingual support",
    },
    {
        "ollama_tag": "qwen2.5vl:7b",
        "name": "Qwen 2.5 VL 7B",
        "params_b": 7.0,
        "vram_gb": 5.8,
        "role": "Balanced UI grounding & coordinate accuracy",
    },
    {
        "ollama_tag": "minicpm-v:8b",
        "name": "MiniCPM-V 8B",
        "params_b": 8.0,
        "vram_gb": 5.6,
        "role": "Dense OCR and small desktop text reading",
    },
    {
        "ollama_tag": "llama3.2-vision:11b",
        "name": "Llama 3.2 Vision 11B",
        "params_b": 11.0,
        "vram_gb": 7.8,
        "role": "High accuracy (8+ GB VRAM recommended)",
    },
    {
        "ollama_tag": "gemma3:12b",
        "name": "Gemma 3 12B Vision",
        "params_b": 12.0,
        "vram_gb": 8.5,
        "role": "Workstation tier (12+ GB VRAM)",
    },
]


def detect_hardware() -> dict[str, Any]:
    """Detect Windows system RAM, CPU thread count, and GPU name + VRAM."""
    ram_gb = 8.0
    if os.name == "nt":
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_uint32),
                ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            ram_gb = round(stat.ullTotalPhys / (1024**3), 1)

    gpu_name = "Integrated GPU / CPU"
    vram_gb = 0.0
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            creationflags=creationflags,
        )
        if res.returncode == 0 and res.stdout.strip():
            parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
            gpu_name = parts[0]
            if len(parts) > 1:
                vram_gb = round(float(parts[1]) / 1024.0, 1)
    except Exception:
        pass

    return {
        "ram_gb": ram_gb,
        "gpu_name": gpu_name,
        "vram_gb": vram_gb,
        "cpu_threads": os.cpu_count() or 4,
    }


def list_ollama_models(ollama_base: str = "http://127.0.0.1:11434") -> dict[str, Any]:
    """Return locally installed Ollama models from `/api/tags`."""
    base = ollama_base.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    try:
        req = urllib.request.Request(f"{base}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = []
        for m in data.get("models") or []:
            name = str(m.get("name") or "")
            if not name:
                continue
            size_gb = round(int(m.get("size") or 0) / (1024**3), 2)
            models.append({"name": name, "size_gb": size_gb, "details": m.get("details") or {}})
        return {"ok": True, "models": models}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "models": []}


def pull_ollama_model(model_name: str, ollama_base: str = "http://127.0.0.1:11434") -> dict[str, Any]:
    """Pull a local Ollama model synchronously."""
    base = ollama_base.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    req = urllib.request.Request(
        f"{base}/api/pull",
        data=json.dumps({"model": model_name, "stream": False}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=900.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return {"ok": True, "model": model_name, "status": data.get("status", "success")}


def score_model_fit(vram_req: float, hw: dict[str, Any]) -> str:
    """Rate hardware compatibility for a local model."""
    vram = float(hw.get("vram_gb") or 0.0)
    ram = float(hw.get("ram_gb") or 8.0)
    if vram >= vram_req + 1.0:
        return "Optimal (Full GPU)"
    if vram >= vram_req - 0.5 or ram >= vram_req * 2.0 + 4.0:
        return "Runnable (Hybrid GPU/RAM)"
    return "Heavy (Slow on this hardware)"


def get_hardware_recommendations(ollama_base: str = "http://127.0.0.1:11434") -> dict[str, Any]:
    """Combine detected hardware, Ollama status, and scored vision model catalog."""
    hw = detect_hardware()
    ollama_info = list_ollama_models(ollama_base)
    installed = {m["name"].lower() for m in ollama_info.get("models") or []}

    vision_models = [
        {
            **m,
            "fit": score_model_fit(float(m["vram_gb"]), hw),
            "installed": m["ollama_tag"].lower() in installed,
        }
        for m in LOCAL_VISION_MODELS
    ]
    return {
        "hardware": hw,
        "ollama_ok": ollama_info["ok"],
        "installed_models": ollama_info.get("models") or [],
        "vision_models": vision_models,
    }
