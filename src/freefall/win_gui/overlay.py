"""Floating click-through transparent Freefall companion overlay for Windows.

Uses pure ctypes Win32 layered window (`UpdateLayeredWindow`) + Pillow ARGB rendering:
- Always-on-top (`WS_EX_TOPMOST`)
- Click-through (`WS_EX_TRANSPARENT`)
- Never steals keyboard focus (`WS_EX_NOACTIVATE`)
- Hidden from Alt+Tab (`WS_EX_TOOLWINDOW`)
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import queue
import threading
import time
from typing import Any

from PIL import Image, ImageDraw, ImageFont

IS_WINDOWS = os.name == "nt"

OVERLAY_W = 240
OVERLAY_H = 68

_STATE_COLORS: dict[str, tuple[int, int, int]] = {
    "idle": (239, 100, 67),
    "listening": (239, 100, 67),
    "thinking": (239, 100, 67),
    "working": (239, 100, 67),
    "paused": (245, 176, 37),
    "error": (239, 68, 92),
    "done": (79, 211, 154),
}


def render_companion_image(state: str = "working", label: str = "Working") -> Image.Image:
    """Render the iconic Freefall coral teardrop + rounded status pill as RGBA image."""
    img = Image.new("RGBA", (OVERLAY_W, OVERLAY_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    color = _STATE_COLORS.get(state.lower(), (239, 100, 67))

    # Subtle glow ring behind teardrop
    draw.ellipse([2, 2, 42, 42], fill=(*color, 48))
    # Teardrop pointer shape
    drop = [(6, 6), (34, 16), (25, 34), (11, 27)]
    draw.polygon(drop, fill=(*color, 255), outline=(255, 255, 255, 255))
    draw.ellipse([16, 15, 25, 26], fill=(255, 255, 255, 92))

    # Status pill next to pointer
    short = (label or state.title())[:24]
    try:
        font = ImageFont.truetype("segoeui.ttf", 13)
    except Exception:
        font = ImageFont.load_default()
    pill_w = min(OVERLAY_W - 46, max(82, len(short) * 8 + 34))
    px1, py1, px2, py2 = 42, 18, 42 + pill_w, 50
    draw.rounded_rectangle([px1, py1, px2, py2], radius=16, fill=(23, 25, 31, 236), outline=(255, 255, 255, 38), width=1)
    draw.ellipse([px1 + 11, py1 + 12, px1 + 19, py1 + 20], fill=(*color, 255))
    draw.text((px1 + 25, py1 + 8), short, fill=(243, 244, 247, 255), font=font)
    return img


def _premultiply_bgra(img: Image.Image) -> bytes:
    """Convert RGBA Pillow image to premultiplied BGRA bytes expected by UpdateLayeredWindow."""
    rgba = img.convert("RGBA").tobytes()
    out = bytearray(len(rgba))
    for i in range(0, len(rgba), 4):
        r, g, b, a = rgba[i], rgba[i + 1], rgba[i + 2], rgba[i + 3]
        out[i] = (b * a) // 255
        out[i + 1] = (g * a) // 255
        out[i + 2] = (r * a) // 255
        out[i + 3] = a
    return bytes(out)


class CompanionOverlay:
    """Non-blocking floating Freefall pointer overlay running on its own Win32 message thread."""

    def __init__(self) -> None:
        self._cmd_q: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cur_x = 920.0
        self._cur_y = 500.0
        self._enabled = IS_WINDOWS

    def start(self) -> None:
        if not self._enabled or self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_win32, name="freefall-overlay", daemon=True)
        self._thread.start()

    def move_to(self, x: int, y: int, state: str = "working", label: str = "Working") -> None:
        if not self._enabled:
            return
        if self._thread is None:
            self.start()
        self._cmd_q.put(("move", (int(x), int(y), str(state), str(label))))

    def hide(self) -> None:
        if self._enabled and self._thread is not None:
            self._cmd_q.put(("hide", None))

    def close(self) -> None:
        self._stop.set()
        self._cmd_q.put(("close", None))
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def _run_win32(self) -> None:
        try:
            user32 = ctypes.windll.user32
            gdi32 = ctypes.windll.gdi32
            kernel32 = ctypes.windll.kernel32

            class _BITMAPINFOHEADER(ctypes.Structure):
                _fields_ = [
                    ("biSize", wintypes.DWORD),
                    ("biWidth", wintypes.LONG),
                    ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD),
                    ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD),
                    ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG),
                    ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD),
                ]

            class _BLENDFUNCTION(ctypes.Structure):
                _fields_ = [
                    ("BlendOp", ctypes.c_ubyte),
                    ("BlendFlags", ctypes.c_ubyte),
                    ("SourceConstantAlpha", ctypes.c_ubyte),
                    ("AlphaFormat", ctypes.c_ubyte),
                ]

            class _SIZE(ctypes.Structure):
                _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]

            class _POINT(ctypes.Structure):
                _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

            WNDPROC = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
            )

            class _WNDCLASSEXW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.UINT),
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                    ("hIconSm", wintypes.HICON),
                ]

            def wnd_proc(hwnd, msg, wp, lp):
                return user32.DefWindowProcW(hwnd, msg, wp, lp)

            proc_cb = WNDPROC(wnd_proc)
            hinst = kernel32.GetModuleHandleW(None)
            cls_name = f"FreefallOverlay_{os.getpid()}_{id(self)}"
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.lpfnWndProc = proc_cb
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            user32.RegisterClassExW(ctypes.byref(wc))

            ex_style = 0x00080000 | 0x00000020 | 0x00000008 | 0x00000080 | 0x08000000
            hwnd = user32.CreateWindowExW(
                ex_style, cls_name, "Freefall Companion", 0x80000000, 0, 0, OVERLAY_W, OVERLAY_H, 0, 0, hinst, 0
            )
            if not hwnd:
                return

            screen_dc = user32.GetDC(0)
            mem_dc = gdi32.CreateCompatibleDC(screen_dc)
            bmi = _BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.biWidth = OVERLAY_W
            bmi.biHeight = -OVERLAY_H  # top-down DIB
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0

            bits_ptr = ctypes.c_void_p()
            hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), 0, 0)
            old_bmp = gdi32.SelectObject(mem_dc, hbmp)

            def paint(x: int, y: int, state: str, label: str) -> None:
                raw = _premultiply_bgra(render_companion_image(state, label))
                ctypes.memmove(bits_ptr, raw, len(raw))
                dst_pt = _POINT(x - 6, y - 6)
                src_pt = _POINT(0, 0)
                sz = _SIZE(OVERLAY_W, OVERLAY_H)
                blend = _BLENDFUNCTION(0, 0, 255, 1)
                user32.UpdateLayeredWindow(
                    hwnd, screen_dc, ctypes.byref(dst_pt), ctypes.byref(sz), mem_dc, ctypes.byref(src_pt), 0, ctypes.byref(blend), 2
                )
                user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE

            try:
                while not self._stop.is_set():
                    try:
                        kind, payload = self._cmd_q.get(timeout=0.1)
                    except queue.Empty:
                        msg = wintypes.MSG()
                        while user32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, 1):
                            user32.TranslateMessage(ctypes.byref(msg))
                            user32.DispatchMessageW(ctypes.byref(msg))
                        continue
                    if kind == "close":
                        break
                    if kind == "hide":
                        user32.ShowWindow(hwnd, 0)
                        continue
                    if kind == "move":
                        tx, ty, st, lbl = payload
                        # Smooth 8-step flight animation like Freefall macOS companion
                        sx, sy = self._cur_x, self._cur_y
                        for i in range(1, 9):
                            t = i / 8.0
                            ease = 1.0 - (1.0 - t) ** 3
                            nx = int(round(sx + (tx - sx) * ease))
                            ny = int(round(sy + (ty - sy) * ease))
                            paint(nx, ny, st, lbl)
                            time.sleep(0.018)
                        self._cur_x, self._cur_y = float(tx), float(ty)
            finally:
                gdi32.SelectObject(mem_dc, old_bmp)
                gdi32.DeleteObject(hbmp)
                gdi32.DeleteDC(mem_dc)
                user32.ReleaseDC(0, screen_dc)
                user32.DestroyWindow(hwnd)
                user32.UnregisterClassW(cls_name, hinst)
        except Exception:
            return
