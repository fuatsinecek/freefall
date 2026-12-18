"""Background-mode Win32 input dispatcher (PostMessageW without moving the real cursor).

Security rules:
- Refuses blocked multi-tab container processes (`ApplicationFrameHost.exe`, `WindowsTerminal.exe`).
- Refuses coordinates outside the bound target HWND.
- Refuses typing into Win32 password edit controls (`ES_PASSWORD` = 0x0020).
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import time
from typing import Any

from .windows_util import BLOCKED_PRIVATE_EXES, _exe_name, _get_rect

IS_WINDOWS = os.name == "nt"

WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
GWL_STYLE = -16
ES_PASSWORD = 0x0020
CWP_SKIPINVISIBLE = 0x0001
CWP_SKIPDISABLED = 0x0002

_KEY_VK: dict[str, int] = {
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}

if IS_WINDOWS:
    _user32 = ctypes.windll.user32

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class _GUITHREADINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("hwndActive", wintypes.HWND),
            ("hwndFocus", wintypes.HWND),
            ("hwndCapture", wintypes.HWND),
            ("hwndMenuOwner", wintypes.HWND),
            ("hwndMoveSize", wintypes.HWND),
            ("hwndCaret", wintypes.HWND),
            ("rcCaret", wintypes.RECT),
        ]


def _make_lparam(x: int, y: int) -> int:
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


def validate_target_hwnd(hwnd: int) -> tuple[int, tuple[int, int, int, int]]:
    """Validate that `hwnd` is a visible, non-blocked top-level window and return its screen rect."""
    if not IS_WINDOWS:
        raise RuntimeError("Background mode requires Windows.")
    if not hwnd or not _user32.IsWindow(wintypes.HWND(hwnd)):
        raise RuntimeError("Selected target window no longer exists.")
    if not _user32.IsWindowVisible(wintypes.HWND(hwnd)) or _user32.IsIconic(wintypes.HWND(hwnd)):
        raise RuntimeError("Selected target window is hidden or minimized.")
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    exe = _exe_name(int(pid.value)).lower()
    if exe in BLOCKED_PRIVATE_EXES:
        raise RuntimeError(f"Background mode refuses {exe} (multi-tab/host container).")
    rect = _get_rect(hwnd)
    if not rect:
        raise RuntimeError("Could not read target window bounds.")
    return int(hwnd), rect


def is_password_control(hwnd: int) -> bool:
    """Return True if a child Win32 edit control carries the ES_PASSWORD style flag."""
    if not IS_WINDOWS or not hwnd:
        return False
    style = _user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_STYLE)
    return bool(style & ES_PASSWORD)


def _find_input_target(root_hwnd: int) -> int:
    """Locate the target thread's focused/caret window, falling back to the root HWND."""
    tid = _user32.GetWindowThreadProcessId(wintypes.HWND(root_hwnd), None)
    info = _GUITHREADINFO()
    info.cbSize = ctypes.sizeof(_GUITHREADINFO)
    if tid and _user32.GetGUIThreadInfo(tid, ctypes.byref(info)):
        for candidate in (info.hwndFocus, info.hwndCaret, info.hwndActive):
            if candidate:
                return int(candidate)
    return int(root_hwnd)


def _deepest_child_at(root_hwnd: int, screen_x: int, screen_y: int) -> tuple[int, int, int]:
    """Walk down child windows inside `root_hwnd` and return (target_hwnd, client_x, client_y)."""
    cur = int(root_hwnd)
    for _ in range(8):
        pt = _POINT(screen_x, screen_y)
        if not _user32.ScreenToClient(wintypes.HWND(cur), ctypes.byref(pt)):
            break
        child = _user32.ChildWindowFromPointEx(
            wintypes.HWND(cur), pt, CWP_SKIPINVISIBLE | CWP_SKIPDISABLED
        )
        if not child or int(child) == cur:
            return cur, int(pt.x), int(pt.y)
        cur = int(child)
    pt = _POINT(screen_x, screen_y)
    _user32.ScreenToClient(wintypes.HWND(cur), ctypes.byref(pt))
    return cur, int(pt.x), int(pt.y)


def send_background_click(
    hwnd: int,
    screen_x: int,
    screen_y: int,
    *,
    button: str = "left",
    double: bool = False,
) -> str:
    """Post mouse click message strictly inside `hwnd` without moving the user's cursor."""
    valid_hwnd, rect = validate_target_hwnd(hwnd)
    if not (rect[0] <= screen_x <= rect[2] and rect[1] <= screen_y <= rect[3]):
        return f"skipped outside target window ({screen_x}, {screen_y})"
    target, cx, cy = _deepest_child_at(valid_hwnd, screen_x, screen_y)
    lp = _make_lparam(cx, cy)
    if button == "right":
        _user32.PostMessageW(wintypes.HWND(target), WM_RBUTTONDOWN, MK_RBUTTON, lp)
        time.sleep(0.02)
        _user32.PostMessageW(wintypes.HWND(target), WM_RBUTTONUP, 0, lp)
        return f"bg right-click hwnd={target} ({cx},{cy})"
    if double:
        _user32.PostMessageW(wintypes.HWND(target), WM_LBUTTONDOWN, MK_LBUTTON, lp)
        _user32.PostMessageW(wintypes.HWND(target), WM_LBUTTONUP, 0, lp)
        time.sleep(0.02)
        _user32.PostMessageW(wintypes.HWND(target), WM_LBUTTONDBLCLK, MK_LBUTTON, lp)
        _user32.PostMessageW(wintypes.HWND(target), WM_LBUTTONUP, 0, lp)
        return f"bg double-click hwnd={target} ({cx},{cy})"
    _user32.PostMessageW(wintypes.HWND(target), WM_LBUTTONDOWN, MK_LBUTTON, lp)
    time.sleep(0.02)
    _user32.PostMessageW(wintypes.HWND(target), WM_LBUTTONUP, 0, lp)
    return f"bg click hwnd={target} ({cx},{cy})"


def send_background_type(hwnd: int, text: str) -> str:
    """Post Unicode WM_CHAR messages to the target window's input control."""
    valid_hwnd, _ = validate_target_hwnd(hwnd)
    target = _find_input_target(valid_hwnd)
    if is_password_control(target):
        return "refused: password field protected"
    if len(text) > 1000:
        raise ValueError("Background typing limited to 1000 characters per command.")
    for ch in text:
        if ch == "\n":
            _user32.PostMessageW(wintypes.HWND(target), WM_KEYDOWN, 0x0D, 0)
            _user32.PostMessageW(wintypes.HWND(target), WM_KEYUP, 0x0D, 0)
        else:
            _user32.PostMessageW(wintypes.HWND(target), WM_CHAR, ord(ch), 0)
        time.sleep(0.008)
    return f"bg type ({len(text)} chars) hwnd={target}"


def send_background_key(hwnd: int, key_name: str) -> str:
    """Post a single virtual key press/release to the bound target window."""
    valid_hwnd, _ = validate_target_hwnd(hwnd)
    target = _find_input_target(valid_hwnd)
    key = key_name.strip().lower().split("+")[-1]
    vk = _KEY_VK.get(key)
    if vk is None and len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    if vk is None:
        return f"skipped unsupported bg key: {key_name}"
    _user32.PostMessageW(wintypes.HWND(target), WM_KEYDOWN, vk, 0)
    time.sleep(0.02)
    _user32.PostMessageW(wintypes.HWND(target), WM_KEYUP, vk, 0)
    return f"bg key {key_name} hwnd={target}"


def map_frame_to_screen(fx: int, fy: int, frame_w: int, frame_h: int, screen_w: int, screen_h: int) -> tuple[int, int]:
    """Scale Freefall frame coordinates into Windows physical virtual-screen pixels."""
    sx = int(round((max(0, fx) / max(1, frame_w)) * screen_w))
    sy = int(round((max(0, fy) / max(1, frame_h)) * screen_h))
    return sx, sy


def dispatch_background_command(
    hwnd: int,
    op: str,
    arg: str,
    *,
    frame_w: int = 1280,
    frame_h: int = 720,
    screen_w: int = 1920,
    screen_h: int = 1080,
) -> str | None:
    """Translate a planned Freefall command line into a background PostMessage action."""
    op_low = op.strip().lower()
    if op_low in {"click", "double_click", "right_click"}:
        parts = arg.split()
        if len(parts) < 2:
            return None
        try:
            fx, fy = int(parts[0]), int(parts[1])
        except ValueError:
            return None
        sx, sy = map_frame_to_screen(fx, fy, frame_w, frame_h, screen_w, screen_h)
        return send_background_click(
            hwnd,
            sx,
            sy,
            button="right" if op_low == "right_click" else "left",
            double=(op_low == "double_click"),
        )
    if op_low == "type":
        text = arg.strip().strip('"')
        return send_background_type(hwnd, text)
    if op_low == "press":
        return send_background_key(hwnd, arg.strip().strip('"'))
    return None
