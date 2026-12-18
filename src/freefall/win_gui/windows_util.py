"""Windows window listing, live screenshot preview annotation, and Escx2 stop watcher."""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wintypes
import io
import os
import threading
import time
from typing import Any

from PIL import Image, ImageDraw, ImageGrab

from freefall._win32 import ensure_dpi_aware

IS_WINDOWS = os.name == "nt"
BLOCKED_PRIVATE_EXES = {"applicationframehost.exe", "windowsterminal.exe"}

if IS_WINDOWS:
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _dwmapi = ctypes.windll.dwmapi
    _EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _get_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    if not IS_WINDOWS:
        return None
    r = wintypes.RECT()
    if _dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        if not _user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
            return None
    if r.right <= r.left or r.bottom <= r.top:
        return None
    return (int(r.left), int(r.top), int(r.right), int(r.bottom))


def _is_cloaked(hwnd: int) -> bool:
    if not IS_WINDOWS:
        return False
    cloaked = wintypes.DWORD(0)
    res = _dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return res == 0 and cloaked.value != 0


def _exe_name(pid: int) -> str:
    if not IS_WINDOWS or pid <= 0:
        return ""
    hproc = _kernel32.OpenProcess(0x1000, False, pid)
    if not hproc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        if _kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
    finally:
        _kernel32.CloseHandle(hproc)
    return ""


def list_windows() -> list[dict[str, Any]]:
    """Return visible top-level desktop windows with process metadata."""
    if not IS_WINDOWS:
        return []
    ensure_dpi_aware()
    out: list[dict[str, Any]] = []

    def cb(hwnd: int, _lp: int) -> bool:
        if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd) or _is_cloaked(hwnd):
            return True
        length = _user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        rect = _get_rect(hwnd)
        if not rect or (rect[2] - rect[0]) < 80 or (rect[3] - rect[1]) < 60:
            return True
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = _exe_name(int(pid.value))
        blocked = exe.lower() in BLOCKED_PRIVATE_EXES
        out.append(
            {
                "hwnd": int(hwnd),
                "pid": int(pid.value),
                "exe": exe or "unknown",
                "title": title,
                "rect": list(rect),
                "blocked": blocked,
            }
        )
        return True

    _user32.EnumWindows(_EnumWindowsProc(cb), 0)
    return out


def capture_preview(
    max_width: int = 1280,
    marker: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Capture a scaled JPEG preview of the desktop and optionally overlay an action crosshair."""
    if IS_WINDOWS:
        ensure_dpi_aware()
    try:
        img = ImageGrab.grab(all_screens=True).convert("RGB")
    except Exception:
        img = ImageGrab.grab().convert("RGB")

    cap_w, cap_h = img.size
    if max_width > 0 and cap_w > max_width:
        scale = max_width / float(cap_w)
        img = img.resize((max_width, max(1, int(round(cap_h * scale)))), Image.Resampling.LANCZOS)

    w, h = img.size
    if marker and marker.get("x") is not None and marker.get("y") is not None:
        draw = ImageDraw.Draw(img)
        fw = max(1, int(marker.get("frame_w") or w))
        fh = max(1, int(marker.get("frame_h") or h))
        px = int(round((float(marker["x"]) / fw) * (w - 1)))
        py = int(round((float(marker["y"]) / fh) * (h - 1)))
        px = max(0, min(w - 1, px))
        py = max(0, min(h - 1, py))
        # Signature Freefall coral teardrop pointer overlay
        coral = (239, 100, 67)
        white = (255, 255, 255)
        draw.ellipse([px - 22, py - 22, px + 22, py + 22], outline=(239, 100, 67), width=2)
        draw.ellipse([px - 14, py - 14, px + 14, py + 14], outline=(255, 255, 255), width=2)
        drop = [(px, py), (px + 18, py + 7), (px + 12, py + 18), (px + 3, py + 14)]
        draw.polygon(drop, fill=coral, outline=white)
        label = str(marker.get("label") or "TARGET")[:38]
        bx = min(max(8, px + 26), max(8, w - 260))
        by = min(max(8, py - 28), max(8, h - 38))
        lw = min(250, max(110, len(label) * 7 + 22))
        draw.rounded_rectangle([bx, by, bx + lw, by + 28], radius=14, fill=(23, 25, 31), outline=(58, 62, 72), width=1)
        draw.ellipse([bx + 10, by + 10, bx + 18, by + 18], fill=coral)
        draw.text((bx + 24, by + 7), label, fill=(243, 244, 247))

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return b64, {"capture_w": cap_w, "capture_h": cap_h, "preview_w": w, "preview_h": h}


class EscTwiceWatcher:
    """Invokes `on_stop` when Esc is pressed twice within 650 ms on Windows."""

    def __init__(self, on_stop) -> None:
        self._on_stop = on_stop
        self._done = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not IS_WINDOWS or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._done.set()

    def _loop(self) -> None:
        was_down = False
        last_press = 0.0
        while not self._done.is_set():
            is_down = bool(_user32.GetAsyncKeyState(0x1B) & 0x8000)
            if is_down and not was_down:
                now = time.monotonic()
                if (now - last_press) <= 0.65:
                    self._on_stop("Esc x 2 acil durdurma tetiklendi")
                    return
                last_press = now
            was_down = is_down
            time.sleep(0.04)
