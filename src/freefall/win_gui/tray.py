"""Native Windows System Tray icon (pure ctypes Shell_NotifyIconW, zero extra deps)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import threading
from typing import Callable

from PIL import Image, ImageDraw

IS_WINDOWS = os.name == "nt"

WM_APP = 0x8000
WM_TRAY = WM_APP + 42
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_COMMAND = 0x0111
WM_DESTROY = 0x0002

NIM_ADD = 0x00000000
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
TPM_RETURNCMD = 0x0100
TPM_NONOTIFY = 0x0080

ID_POPOVER = 1001
ID_FULL = 1002
ID_STOP = 1003
ID_QUIT = 1004


def _create_coral_icon_handle() -> int:
    """Create a 32x32 Win32 HICON displaying the Freefall coral teardrop pointer."""
    img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.polygon([(5, 4), (27, 13), (20, 28), (9, 22)], fill=(239, 100, 67, 255), outline=(255, 255, 255, 255))
    draw.ellipse([14, 12, 21, 21], fill=(255, 255, 255, 90))

    raw = img.tobytes("raw", "BGRA")
    gdi32 = ctypes.windll.gdi32
    user32 = ctypes.windll.user32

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

    class _ICONINFO(ctypes.Structure):
        _fields_ = [
            ("fIcon", wintypes.BOOL),
            ("xHotspot", wintypes.DWORD),
            ("yHotspot", wintypes.DWORD),
            ("hbmMask", wintypes.HBITMAP),
            ("hbmColor", wintypes.HBITMAP),
        ]

    bmi = _BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.biWidth = 32
    bmi.biHeight = -32
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    ptr = ctypes.c_void_p()
    hbm_color = gdi32.CreateDIBSection(0, ctypes.byref(bmi), 0, ctypes.byref(ptr), 0, 0)
    ctypes.memmove(ptr, raw, len(raw))
    hbm_mask = gdi32.CreateBitmap(32, 32, 1, 1, None)

    info = _ICONINFO(True, 0, 0, hbm_mask, hbm_color)
    hicon = user32.CreateIconIndirect(ctypes.byref(info))
    gdi32.DeleteObject(hbm_color)
    gdi32.DeleteObject(hbm_mask)
    return int(hicon)


class FreefallTrayIcon:
    """Runs a native Windows taskbar notification icon next to the clock."""

    def __init__(
        self,
        *,
        on_open_popover: Callable[[], None],
        on_open_full: Callable[[], None],
        on_stop_task: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._on_open_popover = on_open_popover
        self._on_open_full = on_open_full
        self._on_stop_task = on_stop_task
        self._on_quit = on_quit
        self._hwnd = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not IS_WINDOWS or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="freefall-tray", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if IS_WINDOWS and self._hwnd:
            ctypes.windll.user32.PostMessageW(wintypes.HWND(self._hwnd), 0x0010, 0, 0)  # WM_CLOSE
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def _run(self) -> None:
        try:
            user32 = ctypes.windll.user32
            shell32 = ctypes.windll.shell32
            kernel32 = ctypes.windll.kernel32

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

            class _NOTIFYICONDATAW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("hWnd", wintypes.HWND),
                    ("uID", wintypes.UINT),
                    ("uFlags", wintypes.UINT),
                    ("uCallbackMessage", wintypes.UINT),
                    ("hIcon", wintypes.HICON),
                    ("szTip", wintypes.WCHAR * 128),
                ]

            class _POINT(ctypes.Structure):
                _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

            def show_menu(hwnd: int) -> None:
                menu = user32.CreatePopupMenu()
                user32.AppendMenuW(menu, MF_STRING, ID_POPOVER, "Open Freefall Popover")
                user32.AppendMenuW(menu, MF_STRING, ID_FULL, "Open Full Window")
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                user32.AppendMenuW(menu, MF_STRING, ID_STOP, "Stop Active Task (Esc x 2)")
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                user32.AppendMenuW(menu, MF_STRING, ID_QUIT, "Quit Freefall")
                pt = _POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                user32.SetForegroundWindow(wintypes.HWND(hwnd))
                cmd = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_NONOTIFY, pt.x, pt.y, 0, wintypes.HWND(hwnd), None)
                user32.DestroyMenu(menu)
                if cmd == ID_POPOVER:
                    self._on_open_popover()
                elif cmd == ID_FULL:
                    self._on_open_full()
                elif cmd == ID_STOP:
                    self._on_stop_task()
                elif cmd == ID_QUIT:
                    self._on_quit()

            def wnd_proc(hwnd, msg, wp, lp):
                if msg == WM_TRAY:
                    if lp in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                        self._on_open_popover()
                    elif lp == WM_RBUTTONUP:
                        show_menu(hwnd)
                    return 0
                if msg == WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wp, lp)

            proc_cb = WNDPROC(wnd_proc)
            hinst = kernel32.GetModuleHandleW(None)
            cls_name = f"FreefallTray_{os.getpid()}_{id(self)}"
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.lpfnWndProc = proc_cb
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            user32.RegisterClassExW(ctypes.byref(wc))

            hwnd = user32.CreateWindowExW(0, cls_name, "FreefallTray", 0, 0, 0, 0, 0, 0, 0, hinst, 0)
            self._hwnd = int(hwnd)
            hicon = _create_coral_icon_handle()

            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAY
            nid.hIcon = hicon
            nid.szTip = "Freefall for Windows"
            shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

            msg = wintypes.MSG()
            while not self._stop.is_set() and user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            user32.DestroyIcon(hicon)
            user32.UnregisterClassW(cls_name, hinst)
        except Exception:
            return
