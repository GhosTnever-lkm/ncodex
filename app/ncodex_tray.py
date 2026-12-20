"""Lightweight native Windows System Tray icon for ncodex (pure ctypes, zero external deps).

Runs a tiny Win32 message-only window on a daemon thread (<2 MB RAM) so the user can safely
close the Edge panel window (saving ~280 MB RAM) while keeping ncodex accessible in 1 click.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading
import time
from pathlib import Path

try:
    from core.i18n import t as _i18n_t
except Exception:  # pragma: no cover
    def _i18n_t(key: str, lang: str | None = None, default: str | None = None, **fmt) -> str:
        val = default if default is not None else key
        return val.format(**fmt) if fmt else val

IS_WIN = sys.platform == "win32"

if IS_WIN:
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    WM_DESTROY = 0x0002
    WM_CLOSE = 0x0010
    WM_COMMAND = 0x0111
    WM_USER = 0x0400
    WM_TRAY = WM_USER + 42
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    WM_CONTEXTMENU = 0x007B

    NIM_ADD = 0x00000000
    NIM_MODIFY = 0x00000001
    NIM_DELETE = 0x00000002

    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004

    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x00000010
    LR_DEFAULTSIZE = 0x00000040
    IDI_APPLICATION = 32512

    MF_STRING = 0x00000000
    MF_SEPARATOR = 0x00000800
    MF_CHECKED = 0x00000008
    TPM_RIGHTBUTTON = 0x0002
    TPM_BOTTOMALIGN = 0x0020

    ID_OPEN = 1001
    ID_COPY = 1002
    ID_PAUSE = 1003
    ID_RESTART = 1004
    ID_EXIT = 1005
    ID_STOP_SWARM = 1006
    ID_OPEN_BROWSER = 1007
    ID_CLOSE_WINDOW = 1008

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wt.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wt.HINSTANCE),
            ("hIcon", wt.HICON),
            ("hCursor", wt.HANDLE),
            ("hbrBackground", wt.HBRUSH),
            ("lpszMenuName", wt.LPCWSTR),
            ("lpszClassName", wt.LPCWSTR),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("hWnd", wt.HWND),
            ("uID", wt.UINT),
            ("uFlags", wt.UINT),
            ("uCallbackMessage", wt.UINT),
            ("hIcon", wt.HICON),
            ("szTip", wt.WCHAR * 128),
            ("dwState", wt.DWORD),
            ("dwStateMask", wt.DWORD),
            ("szInfo", wt.WCHAR * 256),
            ("uVersion", wt.UINT),
            ("szInfoTitle", wt.WCHAR * 64),
            ("dwInfoFlags", wt.DWORD),
            ("guidItem", ctypes.c_byte * 16),
            ("hBalloonIcon", wt.HICON),
        ]

    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wt.ATOM
    user32.CreateWindowExW.argtypes = [
        wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
    ]
    user32.CreateWindowExW.restype = wt.HWND
    user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.LoadImageW.restype = wt.HANDLE
    user32.LoadIconW.argtypes = [wt.HINSTANCE, wt.LPCWSTR]
    user32.LoadIconW.restype = wt.HICON
    user32.DestroyIcon.argtypes = [wt.HICON]
    user32.DestroyIcon.restype = wt.BOOL
    user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wt.UINT
    user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    user32.GetMessageW.restype = wt.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.TranslateMessage.restype = wt.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.CreatePopupMenu.restype = wt.HMENU
    user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
    user32.AppendMenuW.restype = wt.BOOL
    user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID]
    user32.TrackPopupMenu.restype = wt.BOOL
    user32.DestroyMenu.argtypes = [wt.HMENU]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DestroyWindow.argtypes = [wt.HWND]
    shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wt.BOOL
    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wt.HINSTANCE


class NcodexTray:
    """Native Windows notification-area icon for ncodex."""

    def __init__(
        self,
        icon_path: Path | None,
        on_open,
        on_copy_link,
        on_toggle_pause,
        is_paused,
        on_restart,
        on_exit,
        get_tooltip=None,
        on_stop_swarm=None,
        is_swarm_active=None,
        on_open_browser=None,
        on_close_window=None,
        get_lang=None,
    ) -> None:
        self._icon_path = icon_path
        self._on_open = on_open
        self._on_open_browser = on_open_browser
        self._on_close_window = on_close_window
        self._get_lang = get_lang
        self._on_copy_link = on_copy_link
        self._on_toggle_pause = on_toggle_pause
        self._is_paused = is_paused
        self._on_restart = on_restart
        self._on_exit = on_exit
        self._get_tooltip = get_tooltip
        self._on_stop_swarm = on_stop_swarm
        self._is_swarm_active = is_swarm_active
        self._hwnd: int | None = None
        self._hicon = None
        self._hicon_owned = False
        self._thread: threading.Thread | None = None
        self._stop_evt = threading.Event()
        self._wndproc = None
        self._last_open_ts = 0.0
        self._wm_taskbar_created = int(user32.RegisterWindowMessageW("TaskbarCreated")) if IS_WIN else 0
        self._class_name = f"NcodexTrayWnd_{os.getpid()}"

    def start(self) -> bool:
        if not IS_WIN or self._thread is not None:
            return False
        self._thread = threading.Thread(target=self._run, daemon=True, name="ncodex-tray")
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_evt.set()
        if IS_WIN and self._hwnd:
            try:
                user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=1.5)
            except Exception:
                pass

    def update_tooltip(self, text: str) -> None:
        if not IS_WIN or not self._hwnd:
            return
        try:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self._hwnd
            nid.uID = 1
            nid.uFlags = NIF_TIP
            nid.szTip = str(text or "ncodex")[:127]
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
        except Exception:
            pass

    def _load_icon(self):
        self._hicon_owned = False
        if self._icon_path and self._icon_path.is_file():
            h = user32.LoadImageW(None, str(self._icon_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            if h:
                self._hicon_owned = True
                return h
        return user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wt.LPCWSTR))

    def _add_notify_icon(self, hwnd) -> None:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._hicon
        lang = self._get_lang() if self._get_lang else None
        tip = (self._get_tooltip() if self._get_tooltip else _i18n_t("tray.tooltip_online", lang, "ncodex — online")) or "ncodex"
        nid.szTip = str(tip)[:127]
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    def _open_debounced(self) -> None:
        now = time.monotonic()
        if now - self._last_open_ts < 0.7:
            return
        self._last_open_ts = now
        self._dispatch_async(self._on_open)

    def _show_menu(self, hwnd) -> None:
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            lang = self._get_lang() if self._get_lang else None
            paused = bool(self._is_paused())
            swarm_on = bool(self._is_swarm_active()) if self._is_swarm_active else False
            user32.AppendMenuW(menu, MF_STRING, ID_OPEN, _i18n_t("tray.open_panel", lang, "Open ncodex panel"))
            if self._on_open_browser:
                user32.AppendMenuW(menu, MF_STRING, ID_OPEN_BROWSER, _i18n_t("tray.open_browser", lang, "Open in browser"))
            if self._on_close_window:
                user32.AppendMenuW(menu, MF_STRING, ID_CLOSE_WINDOW, _i18n_t("tray.close_window", lang, "Close panel window"))
            user32.AppendMenuW(menu, MF_STRING, ID_COPY, _i18n_t("tray.copy_link", lang, "Copy MCP link"))
            user32.AppendMenuW(
                menu,
                MF_STRING | (MF_CHECKED if paused else 0),
                ID_PAUSE,
                _i18n_t("tray.resume_ai", lang, "Resume AI") if paused else _i18n_t("tray.pause_ai", lang, "Stop / Pause AI"),
            )
            if swarm_on and self._on_stop_swarm:
                user32.AppendMenuW(menu, MF_STRING, ID_STOP_SWARM, _i18n_t("tray.stop_swarm", lang, "Stop Swarm"))
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, ID_RESTART, _i18n_t("tray.restart", lang, "Restart ncodex"))
            user32.AppendMenuW(menu, MF_STRING, ID_EXIT, _i18n_t("tray.exit", lang, "Quit (stop ncodex)"))

            pt = wt.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_BOTTOMALIGN, pt.x, pt.y, 0, hwnd, None)
            user32.PostMessageW(hwnd, 0, 0, 0)
        finally:
            user32.DestroyMenu(menu)

    def _dispatch_async(self, fn) -> None:
        if fn:
            threading.Thread(target=fn, daemon=True).start()

    def _run(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)

        def wndproc(hwnd, msg, wparam, lparam):
            if self._wm_taskbar_created and msg == self._wm_taskbar_created:
                # explorer.exe перезапустился — восстанавливаем иконку в трее
                self._add_notify_icon(hwnd)
                return 0
            if msg == WM_TRAY:
                ev = lparam & 0xFFFF
                if ev == WM_LBUTTONUP:
                    self._open_debounced()
                    return 0
                if ev == WM_LBUTTONDBLCLK:
                    # Игнорируем второй клик, чтобы не открывать два окна браузера
                    return 0
                if ev in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_menu(hwnd)
                    return 0
            elif msg == WM_COMMAND:
                cmd = wparam & 0xFFFF
                if cmd == ID_OPEN:
                    self._open_debounced()
                elif cmd == ID_OPEN_BROWSER:
                    self._dispatch_async(self._on_open_browser)
                elif cmd == ID_CLOSE_WINDOW:
                    self._dispatch_async(self._on_close_window)
                elif cmd == ID_COPY:
                    self._dispatch_async(self._on_copy_link)
                elif cmd == ID_PAUSE:
                    self._dispatch_async(self._on_toggle_pause)
                elif cmd == ID_STOP_SWARM:
                    self._dispatch_async(self._on_stop_swarm)
                elif cmd == ID_RESTART:
                    self._dispatch_async(self._on_restart)
                elif cmd == ID_EXIT:
                    self._dispatch_async(self._on_exit)
                return 0
            elif msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            elif msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc = WNDPROC(wndproc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = self._class_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            0, self._class_name, "ncodex-tray", 0,
            0, 0, 0, 0, None, None, hinst, None,
        )
        if not hwnd:
            return
        self._hwnd = hwnd
        self._hicon = self._load_icon()
        self._add_notify_icon(hwnd)

        nid_del = NOTIFYICONDATAW()
        nid_del.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid_del.hWnd = hwnd
        nid_del.uID = 1

        msg = wt.MSG()
        try:
            while not self._stop_evt.is_set():
                r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            try:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid_del))
            except Exception:
                pass
            if self._hicon and self._hicon_owned:
                try:
                    user32.DestroyIcon(self._hicon)
                except Exception:
                    pass
                self._hicon = None
                self._hicon_owned = False
            self._hwnd = None
