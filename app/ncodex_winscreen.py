"""ncodex: экран агента для Windows (экспериментально).

Отдельный невидимый рабочий стол "ncodex-agent" (CreateDesktop) в той же оконной станции: программы
запускаются туда (STARTUPINFO.lpDesktop), пользователь их не видит, его мышь и клавиатура не трогаются.
Снимок — PrintWindow(PW_RENDERFULLCONTENT) каждого окна, склеенный в один кадр; ввод — сообщениями
окнам (PostMessage), как это делают инструменты автоматизации. OCR и отчёты — общие из ncodex.py.

install(globals()) подменяет X11-часть ncodex.py; вне Windows ничего не делает.
"""
from __future__ import annotations

import os
import sys
import time
import zlib
import queue
import threading
import subprocess
from collections import OrderedDict

IS_WIN = sys.platform == "win32"
DESK_NAME = "ncodex-agent"
BG = (38, 42, 50)

if IS_WIN:
    import ctypes
    from ctypes import wintypes as wt
    import _winapi

    U32 = ctypes.WinDLL("user32", use_last_error=True)
    G32 = ctypes.WinDLL("gdi32", use_last_error=True)
    K32 = ctypes.WinDLL("kernel32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t
    WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def _sig(dll, name, res, *args):
        f = getattr(dll, name)
        f.restype, f.argtypes = res, list(args)
        return f

    _sig(U32, "CreateDesktopW", wt.HANDLE, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p)
    _sig(U32, "OpenDesktopW", wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.BOOL, wt.DWORD)
    _sig(U32, "CloseDesktop", wt.BOOL, wt.HANDLE)
    _sig(U32, "SetThreadDesktop", wt.BOOL, wt.HANDLE)
    _sig(U32, "GetProcessWindowStation", wt.HANDLE)
    _sig(U32, "GetUserObjectInformationW", wt.BOOL, wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD))
    _sig(U32, "EnumDesktopWindows", wt.BOOL, wt.HANDLE, WNDENUMPROC, wt.LPARAM)
    _sig(U32, "IsWindowVisible", wt.BOOL, wt.HWND)
    _sig(U32, "IsWindow", wt.BOOL, wt.HWND)
    _sig(U32, "IsIconic", wt.BOOL, wt.HWND)
    _sig(U32, "IsZoomed", wt.BOOL, wt.HWND)
    _sig(U32, "GetWindowTextW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
    _sig(U32, "GetClassNameW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
    _sig(U32, "GetWindowRect", wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
    _sig(U32, "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
    _sig(U32, "GetWindow", wt.HWND, wt.HWND, wt.UINT)
    _sig(U32, "GetWindowLongW", ctypes.c_long, wt.HWND, ctypes.c_int)
    _sig(U32, "SetWindowPos", wt.BOOL, wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT)
    _sig(U32, "ShowWindow", wt.BOOL, wt.HWND, ctypes.c_int)
    _sig(U32, "SetForegroundWindow", wt.BOOL, wt.HWND)
    _sig(U32, "PrintWindow", wt.BOOL, wt.HWND, wt.HDC, wt.UINT)
    _sig(U32, "PostMessageW", wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    _sig(U32, "SendMessageTimeoutW", LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ctypes.c_void_p)
    _sig(U32, "ScreenToClient", wt.BOOL, wt.HWND, ctypes.POINTER(wt.POINT))
    _sig(U32, "ChildWindowFromPointEx", wt.HWND, wt.HWND, wt.POINT, wt.UINT)
    _sig(U32, "GetDC", wt.HDC, wt.HWND)
    _sig(U32, "ReleaseDC", ctypes.c_int, wt.HWND, wt.HDC)
    _sig(U32, "AttachThreadInput", wt.BOOL, wt.DWORD, wt.DWORD, wt.BOOL)
    _sig(U32, "GetKeyboardState", wt.BOOL, ctypes.c_void_p)
    _sig(U32, "SetKeyboardState", wt.BOOL, ctypes.c_void_p)
    _sig(U32, "MapVirtualKeyW", wt.UINT, wt.UINT, wt.UINT)
    _sig(U32, "VkKeyScanW", ctypes.c_short, wt.WCHAR)
    _sig(U32, "GetFocus", wt.HWND)
    _sig(U32, "OpenClipboard", wt.BOOL, wt.HWND)
    _sig(U32, "CloseClipboard", wt.BOOL)
    _sig(U32, "GetClipboardData", wt.HANDLE, wt.UINT)
    _sig(K32, "GlobalLock", ctypes.c_void_p, wt.HGLOBAL)
    _sig(K32, "GlobalUnlock", wt.BOOL, wt.HGLOBAL)
    _sig(K32, "GetCurrentThreadId", wt.DWORD)
    _sig(K32, "CreateProcessW", wt.BOOL, wt.LPCWSTR, wt.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wt.BOOL, wt.DWORD,
         ctypes.c_void_p, wt.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p)
    _sig(G32, "CreateCompatibleDC", wt.HDC, wt.HDC)
    _sig(G32, "DeleteDC", wt.BOOL, wt.HDC)
    _sig(G32, "CreateDIBSection", wt.HBITMAP, wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD)
    _sig(G32, "SelectObject", wt.HGDIOBJ, wt.HDC, wt.HGDIOBJ)
    _sig(G32, "DeleteObject", wt.BOOL, wt.HGDIOBJ)
    _sig(G32, "BitBlt", wt.BOOL, wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
         ctypes.c_int, wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD)
    _sig(G32, "GdiFlush", wt.BOOL)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                    ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                    ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wt.DWORD), ("lpReserved", wt.LPWSTR), ("lpDesktop", wt.LPWSTR), ("lpTitle", wt.LPWSTR),
                    ("dwX", wt.DWORD), ("dwY", wt.DWORD), ("dwXSize", wt.DWORD), ("dwYSize", wt.DWORD),
                    ("dwXCountChars", wt.DWORD), ("dwYCountChars", wt.DWORD), ("dwFillAttribute", wt.DWORD),
                    ("dwFlags", wt.DWORD), ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD),
                    ("lpReserved2", ctypes.c_void_p), ("hStdInput", wt.HANDLE), ("hStdOutput", wt.HANDLE),
                    ("hStdError", wt.HANDLE)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE), ("dwProcessId", wt.DWORD),
                    ("dwThreadId", wt.DWORD)]

# ── состояние ──
ST: dict = {"desk": None, "path": "", "size": (1280, 800), "mouse": (640, 400), "focus": 0, "active": 0,
            "thread": None, "q": None, "err": ""}
TL = threading.local()
_LIFECYCLE_LOCK = threading.RLock()
_ACTION_LOCK = threading.RLock()


class _LiveG:
    """Глобалы ncodex.py: читаются в момент обращения, запись идёт прямо в них."""
    src: dict = {}

    def __getitem__(self, k):
        return _LiveG.src[k]

    def __setitem__(self, k, v):
        _LiveG.src[k] = v

    def __contains__(self, k):
        return k in _LiveG.src

    def get(self, k, d=None):
        return _LiveG.src.get(k, d)


G = _LiveG()

WM_CLOSE, WM_CHAR, WM_KEYDOWN, WM_KEYUP = 0x0010, 0x0102, 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP, WM_ACTIVATE, WM_SETFOCUS = 0x0104, 0x0105, 0x0006, 0x0007
WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x0200, 0x020A, 0x020E
BTN_MSG = {"left": (0x0201, 0x0202, 0x0203, 0x0001), "right": (0x0204, 0x0205, 0x0206, 0x0002),
           "middle": (0x0207, 0x0208, 0x0209, 0x0010)}
VK = {"return": 0x0D, "enter": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B, "backspace": 0x08,
      "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23, "page_up": 0x21, "prior": 0x21,
      "pageup": 0x21, "page_down": 0x22, "next": 0x22, "pagedown": 0x22, "left": 0x25, "up": 0x26,
      "right": 0x27, "down": 0x28, "space": 0x20, "ctrl": 0x11, "control": 0x11, "control_l": 0x11,
      "shift": 0x10, "shift_l": 0x10, "alt": 0x12, "alt_l": 0x12, "super": 0x5B, "win": 0x5B, "meta": 0x5B,
      "menu": 0x5D, "capslock": 0x14, "print": 0x2C, "minus": 0xBD, "plus": 0xBB, "equal": 0xBB,
      "comma": 0xBC, "period": 0xBE, "slash": 0xBF}
VK.update({f"f{i}": 0x6F + i for i in range(1, 13)})
EXT_KEYS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E}


def _err(msg: str):
    return G["ToolError"](msg)


# ── поток рабочего стола: все оконные вызовы делаются из потока, привязанного к "ncodex-agent" ──
def _worker(desk, q: "queue.Queue", started=None) -> None:
    # A failed binding must never run work on the interactive desktop.
    attached = U32.SetThreadDesktop(desk)
    if started is not None:
        ready, outcome = started
        outcome["attached"] = bool(attached)
        outcome["error"] = ctypes.get_last_error() if not attached else 0
        ready.set()
    if not attached:
        return
    try:
        _worker_loop(q)
    finally:
        _drop_capture_state()


def _worker_loop(q):
    while True:
        # A retired queue may contain only rejected producers; do not block
        # forever when a racing producer filled it before the stop sentinel.
        if q is not ST["q"]:
            return
        item = q.get()
        if item is None:
            return
        fn, a, box, ev = item
        with box["lock"]:
            if box["state"] != "queued" or time.monotonic() >= box["deadline"] or q is not ST["q"]:
                box["state"] = "cancelled"
                ev.set()
                continue
            box["state"] = "running"
        try:
            result = fn(*a)
        except BaseException as e:  # noqa: BLE001
            with box["lock"]:
                box["e"] = e
        else:
            with box["lock"]:
                box["r"] = result
        finally:
            with box["lock"]:
                box["state"] = "done"
                ev.set()


def _cancel_queued(q):
    """Cancel queued work during teardown, not the worker's in-flight call."""
    while True:
        try:
            item = q.get_nowait()
        except queue.Empty:
            break
        if item is not None:
            _, _, box, ev = item
            with box["lock"]:
                box["state"] = "cancelled"
                ev.set()
    try:
        q.put_nowait(None)
    except queue.Full:
        # Racing producers cannot commit to the retired queue; worker exits on retirement.
        pass


def call(fn, *a, timeout: float = 30.0):
    if threading.current_thread() is ST["thread"]:
        return fn(*a)

    def timeout_error(started: bool, detail="deadline expired"):
        state = "outcome unknown" if started else "not started"
        e = _err(f"Agent screen: {detail} ({state})" +
                 ("; do not repeat without verifying" if started else ""))
        status = getattr(e, "status", None)
        if isinstance(status, dict):
            status.update(error_code="screen_outcome_unknown" if started else "screen_not_started",
                          outcome_unknown=started, retryable=not started, phase=state)
        return e

    q = ST["q"]
    if q is None:
        raise timeout_error(False, "the agent screen is not running")
    deadline = time.monotonic() + timeout
    box = {"lock": threading.Lock(), "state": "queued", "deadline": deadline}
    ev = threading.Event()
    try:
        q.put_nowait((fn, a, box, ev))
    except queue.Full:
        raise timeout_error(False, "the agent screen queue is full")
    if q is not ST["q"]:
        with box["lock"]:
            if box["state"] == "queued":
                box["state"] = "cancelled"
                raise timeout_error(False, "the agent screen stopped")
    ev.wait(max(0, deadline - time.monotonic()))
    with box["lock"]:
        state = box["state"]
        if state == "done":
            if "e" in box:
                raise box["e"]
            return box.get("r")
        if state == "running":
            raise timeout_error(True)
        box["state"] = "cancelled"
        raise timeout_error(False)


def _station_name() -> str:
    buf = ctypes.create_unicode_buffer(256)
    n = wt.DWORD()
    if U32.GetUserObjectInformationW(U32.GetProcessWindowStation(), 2, buf, 512, ctypes.byref(n)):
        return buf.value or "WinSta0"
    return "WinSta0"


def screen_running() -> bool:
    return bool(ST["desk"]) and ST["q"] is not None and bool(ST["thread"]) and ST["thread"].is_alive()


def screen_ensure(wait_wm: bool = True, quick: bool = False) -> None:
    with _LIFECYCLE_LOCK:
        _ensure_desktop(wait_wm, quick)


def _ensure_desktop(wait_wm: bool, quick: bool) -> None:
    if screen_running():
        return
    if ST["thread"] is not None:
        if ST["thread"].is_alive():
            raise _err("The previous agent desktop worker is still stopping. Try again after it exits.")
        if ST["desk"]:
            U32.CloseDesktop(ST["desk"])
        ST.update(desk=None, thread=None, q=None)
    if not G["screen_enabled"]():
        raise _err("The agent screen is turned off in ncodex settings (Экран агента).")
    desk = U32.OpenDesktopW(DESK_NAME, 0, False, 0x10000000) or \
        U32.CreateDesktopW(DESK_NAME, None, None, 0, 0x10000000, None)      # GENERIC_ALL
    if not desk:
        ST["err"] = f"CreateDesktop failed (error {ctypes.get_last_error()})"
        G["SCREEN"]["error"] = ST["err"]
        raise _err("could not create the agent desktop: " + ST["err"])
    ST["desk"], ST["path"] = desk, f"{_station_name()}\\{DESK_NAME}"
    ST["size"] = tuple(G["screen_size"]())
    ST["mouse"] = (ST["size"][0] // 2, ST["size"][1] // 2)
    ST["q"] = queue.Queue(maxsize=32)
    ready, outcome = threading.Event(), {}
    ST["thread"] = threading.Thread(target=_worker, args=(desk, ST["q"], (ready, outcome)),
                                    daemon=True, name="agent-desktop")
    ST["thread"].start()
    if not ready.wait(3) or not outcome.get("attached"):
        q, ST["q"] = ST["q"], None
        _cancel_queued(q)
        thread = ST["thread"]
        thread.join(3)
        if not thread.is_alive():
            U32.CloseDesktop(desk)
            ST.update(desk=None, thread=None)
        ST["err"] = f"SetThreadDesktop failed (error {outcome.get('error', 'timeout')})"
        G["SCREEN"]["error"] = ST["err"]
        raise _err("could not bind the agent desktop: " + ST["err"])
    S = G["SCREEN"]
    S.update({"display": DESK_NAME, "size": ST["size"], "wm_name": "Windows desktop", "started": time.time(),
              "error": "", "sandboxed": False})
    G["log"](f"экран агента запущен: отдельный рабочий стол {ST['path']} {ST['size'][0]}x{ST['size'][1]}")
    G["BUS"].emit("screen", G["screen_status"]())


def screen_stop(reason: str = "") -> bool:
    with _LIFECYCLE_LOCK:
        return _stop_desktop(reason)


def _stop_desktop(reason: str) -> bool:
    if not screen_running():
        if ST["desk"] and ST["thread"] is not None and not ST["thread"].is_alive():
            U32.CloseDesktop(ST["desk"])
            ST.update(desk=None, thread=None, q=None, focus=0, active=0)
        return False
    with G["JOBS_LOCK"]:
        jobs = [j for j in G["JOBS"].values() if getattr(j, "kind", "") == "screen"]
    for j in jobs:
        try:
            j.stop()
        except Exception:  # noqa: BLE001
            pass
    try:
        for w in call(_list_windows, timeout=10):
            U32.PostMessageW(w["id"], WM_CLOSE, 0, 0)
    except Exception:  # noqa: BLE001
        pass
    q, ST["q"] = ST["q"], None
    if q:
        _cancel_queued(q)
    if ST["thread"]:
        ST["thread"].join(3)
    if ST["thread"] is not None and ST["thread"].is_alive():
        ST["err"] = "Agent desktop worker is still stopping"
        G["SCREEN"]["error"] = ST["err"]
        return False
    U32.CloseDesktop(ST["desk"])
    ST.update({"desk": None, "thread": None, "focus": 0, "active": 0})
    G["SCREEN"]["user"] = 0.0
    G["log"]("экран агента остановлен" + (f": {reason}" if reason else ""))
    G["BUS"].emit("screen", G["screen_status"]())
    return True


def screen_restart() -> None:
    screen_stop("перезапуск")
    screen_ensure()


def tess_dirs() -> list[str]:
    out = []
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        if base and os.path.isfile(os.path.join(base, "Tesseract-OCR", "tesseract.exe")):
            out.append(os.path.join(base, "Tesseract-OCR"))
    return out


def browser_found() -> tuple[str, str]:
    pf, pf86, la = (os.environ.get(k, "") for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"))
    cands = [("chrome", r"Google\Chrome\Application\chrome.exe"), ("edge", r"Microsoft\Edge\Application\msedge.exe"),
             ("brave", r"BraveSoftware\Brave-Browser\Application\brave.exe"), ("chromium", r"Chromium\Application\chrome.exe")]
    for name, rel in cands:
        for base in (pf, pf86, la):
            p = os.path.join(base, rel) if base else ""
            if p and os.path.isfile(p):
                return name, p
    return "", ""


def screen_deps() -> dict:
    langs = G["tess_langs"]()
    return {"xvfb": True, "wm": "windows", "ocr": bool(langs),
            "ocr_langs": [lng for lng in ("rus", "eng") if lng in langs] or langs[:3], "dbus": True,
            "browser": browser_found()[0]}


# ── окна ──
def _text(fn, h) -> str:
    buf = ctypes.create_unicode_buffer(512)
    fn(h, buf, 512)
    return buf.value


def _rect(h) -> tuple[int, int, int, int]:
    r = wt.RECT()
    U32.GetWindowRect(h, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def _list_windows() -> list[dict]:
    hs: list[int] = []
    cb = WNDENUMPROC(lambda h, _l: hs.append(h) or True)
    U32.EnumDesktopWindows(ST["desk"], cb, 0)
    W, H = ST["size"]
    out = []
    for h in hs:                                   # уже в z-порядке: верхнее окно первым
        if not h or not U32.IsWindowVisible(h):
            continue
        ex = U32.GetWindowLongW(h, -20) & 0xFFFFFFFF
        x, y, w, hh = _rect(h)
        title = _text(U32.GetWindowTextW, h)
        if w <= 1 or hh <= 1 or (ex & 0x80 and not title):           # WS_EX_TOOLWINDOW без заголовка
            continue
        pid = wt.DWORD()
        U32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        owner = U32.GetWindow(h, 4)                                  # GW_OWNER
        mini = bool(U32.IsIconic(h))
        out.append({"id": int(h), "title": title, "class": _text(U32.GetClassNameW, h), "pid": pid.value,
                    "x": x, "y": y, "w": w, "h": hh, "minimized": mini, "maximized": bool(U32.IsZoomed(h)),
                    "fullscreen": (x, y, w, hh) == (0, 0, W, H), "type": "dialog" if owner else "normal"})
    return out


def screen_windows(x=None) -> tuple[list[dict], int]:
    wins = call(_list_windows)
    ids = {w["id"] for w in wins}
    active = ST["active"] if ST["active"] in ids else next((w["id"] for w in wins if not w["minimized"]), 0)
    return wins, active


class WinConn:
    """Заглушка вместо X-соединения: код ncodex.py пишет `with _XUse(...) as x`."""

    def __init__(self, mode="view", timeout=30, **kw):
        self.mode, self.timeout = mode, timeout
        self.acquired = False

    def __enter__(self):
        if self.mode == "act":
            self.acquired = _ACTION_LOCK.acquire(timeout=self.timeout)
            if not self.acquired:
                raise _err("the agent screen is busy (not started)")
        if not screen_running():
            if self.acquired:
                _ACTION_LOCK.release()
                self.acquired = False
            raise _err("the agent screen is not running")
        self.width, self.height = ST["size"]
        return self

    def __exit__(self, *exc):
        if self.acquired:
            _ACTION_LOCK.release()
            self.acquired = False
        return False

    def pointer(self):
        return ST["mouse"]


def _fit(h: int) -> None:
    W, H = ST["size"]
    if U32.IsIconic(h):
        U32.ShowWindow(h, 9)                                        # SW_RESTORE
    U32.SetWindowPos(h, 0, 0, 0, W, H, 0x0040 | 0x0004)              # SHOWWINDOW | NOZORDER


def _activate(h: int) -> None:
    if U32.IsIconic(h):
        U32.ShowWindow(h, 9)
    U32.SetWindowPos(h, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)      # HWND_TOP, NOSIZE|NOMOVE|SHOW
    U32.SetForegroundWindow(h)
    U32.PostMessageW(h, WM_ACTIVATE, 1, 0)
    ST["active"] = int(h)


# ── снимок ──
# All GDI surfaces are owned by the bound desktop worker. Cache allocations,
# never pixels: PrintWindow is always called for the windows contributing
# to this fresh region. Bounded retention keeps high-resolution windows
# from pinning hundreds of megabytes.
_CAPTURE_BUDGET = 32 * 1024 * 1024
_CAPTURE_CACHE_ITEMS = 5
_CAPTURE_HARD_LIMIT = 64 * 1024 * 1024


class _Dib:
    def __init__(self, width, height):
        self.size = width * height * 4
        self.dc = self.bmp = self.old = None
        self.bits = ctypes.c_void_p()
        self.dc = G32.CreateCompatibleDC(None)
        if not self.dc:
            raise OSError("CreateCompatibleDC failed")
        try:
            bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), width, -height,
                                   1, 32, 0, 0, 0, 0, 0, 0)
            self.bmp = G32.CreateDIBSection(self.dc, ctypes.byref(bmi), 0,
                                            ctypes.byref(self.bits), None, 0)
            if not self.bmp or not self.bits:
                raise OSError("CreateDIBSection failed")
            old = G32.SelectObject(self.dc, self.bmp)
            if not old or old == ctypes.c_void_p(-1).value:
                raise OSError("SelectObject failed")
            self.old = old
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.dc:
            G32.GdiFlush()
        if self.old and self.dc:
            G32.SelectObject(self.dc, self.old)
        if self.bmp:
            G32.DeleteObject(self.bmp)
        if self.dc:
            G32.DeleteDC(self.dc)
        self.dc = self.bmp = self.old = None


class _CaptureBuffers:
    def __init__(self):
        self.canvas = None
        self.windows = OrderedDict()
        self.bytes = 0

    def close(self):
        if self.canvas is not None:
            self.canvas[1].close()
            self.canvas = None
        for surface in self.windows.values():
            surface.close()
        self.windows.clear()
        self.bytes = 0

    def canvas_for(self, width, height):
        key = (width, height)
        if self.canvas is not None and self.canvas[0] == key:
            return self.canvas[1], False
        if self.canvas is not None:
            self.canvas[1].close()
            self.canvas = None
        size = width * height * 4
        if size > _CAPTURE_HARD_LIMIT:
            raise _err("capture is too large; choose a smaller screen region")
        if size <= _CAPTURE_BUDGET:
            while self.windows and self.bytes + size > _CAPTURE_BUDGET:
                _, old = self.windows.popitem(last=False)
                self.bytes -= old.size
                old.close()
        surface = _Dib(width, height)
        if surface.size > _CAPTURE_BUDGET:
            return surface, True
        self.canvas = key, surface
        return surface, False

    def window_for(self, width, height):
        key = (width, height)
        if key in self.windows:
            self.windows.move_to_end(key)
            return self.windows[key], False
        size = width * height * 4
        if size > _CAPTURE_HARD_LIMIT:
            raise _err("a window is too large to capture safely")
        canvas_bytes = self.canvas[1].size if self.canvas is not None else 0
        if canvas_bytes + size > _CAPTURE_BUDGET:
            return _Dib(width, height), True
        while self.windows and (self.bytes + canvas_bytes + size > _CAPTURE_BUDGET or
                                len(self.windows) >= _CAPTURE_CACHE_ITEMS):
            _, old = self.windows.popitem(last=False)
            self.bytes -= old.size
            old.close()
        surface = _Dib(width, height)
        self.windows[key] = surface
        self.bytes += surface.size
        return surface, False


def _drop_capture_state():
    buffers = getattr(TL, "capture_buffers", None)
    if buffers is not None:
        buffers.close()
        del TL.capture_buffers


def _capture(region) -> dict:
    W, H = ST["size"]
    rx, ry, rw, rh = region or (0, 0, W, H)
    if rw <= 0 or rh <= 0 or rx < 0 or ry < 0 or rx + rw > W or ry + rh > H:
        raise _err("capture region outside the agent screen")
    wins = []
    for w in reversed(_list_windows()):      # bottom to top; respect z-order
        if w["minimized"]:
            continue
        ww, wh = min(w["w"], 8192), min(w["h"], 8192)
        x0, y0 = max(rx, w["x"]), max(ry, w["y"])
        x1, y1 = min(rx + rw, w["x"] + ww), min(ry + rh, w["y"] + wh)
        if x0 < x1 and y0 < y1:              # off-region windows never block a crop
            wins.append((w, ww, wh, x0, y0, x1, y1))
    buffers = getattr(TL, "capture_buffers", None)
    if buffers is None:
        TL.capture_buffers = buffers = _CaptureBuffers()
    canvas, transient = buffers.canvas_for(rw, rh)
    try:
        # GDI -> CPU access requires flushing prior queued draws.
        G32.GdiFlush()
        ctypes.memmove(canvas.bits, bytes((BG[2], BG[1], BG[0], 255)) * (rw * rh), canvas.size)
        for w, ww, wh, x0, y0, x1, y1 in wins:
            try:
                scratch, disposable = buffers.window_for(ww, wh)
            except OSError:
                continue
            try:
                # A partially painted window must never reveal pixels from a
                # different window or an earlier capture.
                G32.GdiFlush()
                ctypes.memset(scratch.bits, 0, scratch.size)
                ok = U32.PrintWindow(w["id"], scratch.dc, 2)
                if not ok:
                    G32.GdiFlush()
                    ctypes.memset(scratch.bits, 0, scratch.size)
                    ok = U32.PrintWindow(w["id"], scratch.dc, 0)
                if ok:
                    if not G32.BitBlt(canvas.dc, x0-rx, y0-ry, x1-x0, y1-y0,
                                      scratch.dc, x0-w["x"], y0-w["y"], 0x00CC0020):
                        # Rare GDI compatibility failure: copy the same
                        # clipped BGRX rows directly, never retry PrintWindow.
                        G32.GdiFlush()
                        n = (x1-x0)*4
                        for yy in range(y0,y1):
                            src = scratch.bits.value + ((yy-w["y"])*ww + x0-w["x"])*4
                            dst = canvas.bits.value + ((yy-ry)*rw + x0-rx)*4
                            ctypes.memmove(dst, src, n)
            finally:
                if disposable:
                    G32.GdiFlush()
                    scratch.close()
        G32.GdiFlush()
        data = ctypes.string_at(canvas.bits, canvas.size)
    finally:
        if transient:
            canvas.close()
    try:
        from PIL import Image
        rgb = bytearray(Image.frombytes("RGB", (rw, rh), data, "raw", "BGRX").tobytes())
    except ImportError:                      # stdlib-only portable deployments
        rgb = bytearray(rw * rh * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = data[2::4], data[1::4], data[0::4]
    return {"x": rx, "y": ry, "w": rw, "h": rh, "W": W, "H": H, "rgb": rgb, "crc": zlib.crc32(rgb),
            "mouse": ST["mouse"], "time": time.time()}


def screen_grab(region=None) -> dict:
    if not screen_running():
        raise _err("the agent screen is not running")
    return call(_capture, region, timeout=60)


def _screen_bands(n: int = 25, timeout: float = 60.0) -> list[int]:
    if not screen_running():
        raise _err("the agent screen is not running")
    fr = call(_capture, None, timeout=timeout)
    data, step = fr["rgb"], max(1, (fr["H"] + n - 1) // n) * fr["W"] * 3
    view = memoryview(data)
    return [zlib.crc32(view[i:i + step]) for i in range(0, len(data), step)]


# ── ввод ──
def _lp(x: int, y: int) -> int:
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


def _target(sx: int, sy: int) -> tuple[int, int, int, int]:
    """(верхнее окно, дочернее окно под точкой, x, y в его клиентских координатах)."""
    top = next((w for w in _list_windows() if not w["minimized"]
                and w["x"] <= sx < w["x"] + w["w"] and w["y"] <= sy < w["y"] + w["h"]), None)
    if not top:
        raise _err(f"there is no window at {sx},{sy} on the agent screen")
    h = top["id"]
    for _ in range(12):
        p = wt.POINT(sx, sy)
        U32.ScreenToClient(h, ctypes.byref(p))
        c = U32.ChildWindowFromPointEx(h, p, 0x0001 | 0x0004)        # SKIPINVISIBLE | SKIPTRANSPARENT
        if not c or c == h:
            break
        h = c
    p = wt.POINT(sx, sy)
    U32.ScreenToClient(h, ctypes.byref(p))
    return top["id"], int(h), p.x, p.y


def _mods_state(mods: list[int]):
    st = (ctypes.c_ubyte * 256)()
    U32.GetKeyboardState(st)
    old = bytes(st)
    for vk in mods:
        st[vk] = 0x80
        st[{0x11: 0xA2, 0x10: 0xA0, 0x12: 0xA4}.get(vk, vk)] = 0x80
    U32.SetKeyboardState(st)
    return old


def _with_input(h: int, fn, mods: list[int] | None = None):
    """Подцепляемся к очереди ввода потока окна: тогда модификаторы (ctrl/shift/alt) видны ему через
    GetKeyState, и фокус ставится как при обычном вводе."""
    tid = U32.GetWindowThreadProcessId(h, None)
    me = K32.GetCurrentThreadId()
    attached = bool(tid) and tid != me and bool(U32.AttachThreadInput(me, tid, True))
    old = None
    try:
        if mods:
            old = _mods_state(mods)
        return fn()
    finally:
        if old is not None:
            time.sleep(0.05)
            buf = (ctypes.c_ubyte * 256).from_buffer_copy(old)
            U32.SetKeyboardState(buf)
        if attached:
            U32.AttachThreadInput(me, tid, False)


def _post_input(hwnd, message, wparam, lparam):
    if not U32.PostMessageW(hwnd, message, wparam, lparam):
        code = ctypes.get_last_error()
        error = _err(f"Windows rejected input message ({code}); outcome unknown, verify before repeating")
        status = getattr(error, "status", None)
        if isinstance(status, dict):
            status.update(error_code="screen_input_rejected", outcome_unknown=True, retryable=False)
        raise error


def _release_input_best_effort(hwnd, message, wparam, lparam):
    # Compensate an accepted down only. Do not retry a click/chord and do not
    # suppress the original failure or report that the application reacted.
    try:
        if U32.IsWindow(hwnd):
            U32.PostMessageW(hwnd, message, wparam, lparam)
    except Exception:
        pass


def _click(sx, sy, button="left", count=1, mods=None) -> None:
    top, h, cx, cy = _target(sx, sy)
    _activate(top)
    down, up, dbl, mk = BTN_MSG[button]
    mk |= (0x0008 if 0x11 in (mods or []) else 0) | (0x0004 if 0x10 in (mods or []) else 0)

    def go():
        _post_input(h, WM_MOUSEMOVE, 0, _lp(cx, cy))
        for i in range(count):
            _post_input(h, dbl if i == 1 else down, mk, _lp(cx, cy))
            try:
                _post_input(h, up, 0, _lp(cx, cy))
            except Exception:
                _release_input_best_effort(h, up, 0, _lp(cx, cy))
                raise
        _post_input(h, WM_SETFOCUS, 0, 0) if button == "left" else None
        time.sleep(0.05)
    _with_input(h, go, mods)
    ST["mouse"], ST["focus"] = (sx, sy), h


def _move(sx, sy) -> None:
    try:
        pressed = ST.get("press")
        if pressed and U32.IsWindow(pressed[0]):
            p = wt.POINT(sx, sy)
            U32.ScreenToClient(pressed[0], ctypes.byref(p))
            _post_input(pressed[0], WM_MOUSEMOVE, pressed[1], _lp(p.x, p.y))
        else:
            _top, h, cx, cy = _target(sx, sy)
            _post_input(h, WM_MOUSEMOVE, 0, _lp(cx, cy))
    except Exception:  # noqa: BLE001
        pass
    ST["mouse"] = (sx, sy)


def _press(sx, sy, button: str, down: bool) -> None:
    """Нажатие/отпускание кнопки по отдельности (панель присылает down/up отдельно)."""
    dn, up, _dbl, mk = BTN_MSG[button]
    if down:
        top, h, cx, cy = _target(sx, sy)
        _activate(top)
        now = time.time()
        last = ST.get("last_down") or (0, 0, 0, "")
        msg = _dbl if (h == last[0] and button == last[3] and now - last[1] < 0.45) else dn
        _post_input(h, msg, mk, _lp(cx, cy))
        ST["press"], ST["last_down"] = (h, mk), (h, now, 0, button)
        if button == "left":
            ST["focus"] = h
    else:
        pressed = ST.pop("press", None)
        h = pressed[0] if pressed and U32.IsWindow(pressed[0]) else _target(sx, sy)[1]
        p = wt.POINT(sx, sy)
        U32.ScreenToClient(h, ctypes.byref(p))
        try:
            _post_input(h, up, 0, _lp(p.x, p.y))
        except Exception:
            _release_input_best_effort(h, up, 0, _lp(p.x, p.y))
            raise
    ST["mouse"] = (sx, sy)


def _drag(sx, sy, tx, ty, button="left") -> None:
    top, h, cx, cy = _target(sx, sy)
    _activate(top)
    down, up, _dbl, mk = BTN_MSG[button]
    _post_input(h, down, mk, _lp(cx, cy))
    last_lparam = _lp(cx, cy)
    try:
        for i in range(1, 11):
            px, py = sx + (tx - sx) * i // 10, sy + (ty - sy) * i // 10
            p = wt.POINT(px, py)
            U32.ScreenToClient(h, ctypes.byref(p))
            last_lparam = _lp(p.x, p.y)
            _post_input(h, WM_MOUSEMOVE, mk, last_lparam)
            time.sleep(0.02)
        _post_input(h, up, 0, last_lparam)
    except Exception:
        _release_input_best_effort(h, up, 0, last_lparam)
        raise
    ST["mouse"] = (tx, ty)


def _scroll(sx, sy, direction="down", amount=3) -> None:
    _top, h, _cx, _cy = _target(sx, sy)
    msg = WM_MOUSEHWHEEL if direction in ("left", "right") else WM_MOUSEWHEEL
    delta = 120 if direction in ("up", "right") else -120
    for _ in range(max(1, min(int(amount), 50))):
        _post_input(h, msg, (delta & 0xFFFF) << 16, _lp(sx, sy))
        time.sleep(0.02)
    ST["mouse"] = (sx, sy)


def _focus_target() -> int:
    h = ST["focus"]
    if h and U32.IsWindow(h):
        return h
    wins, active = screen_windows()
    if not active:
        raise _err("no window to type into - open something with screen_open and click a text field first")
    return active


def _type(text: str) -> None:
    h = _focus_target()
    data = text.replace("\r\n", "\n").encode("utf-16-le")
    units = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]

    def go():
        for u in units:
            if u == 10:
                _key_vk(h, 0x0D)
            else:
                _post_input(h, WM_CHAR, u, 1)
            time.sleep(0.004)
    _with_input(h, go)


def _key_lp(vk: int, up: bool, alt: bool) -> int:
    sc = U32.MapVirtualKeyW(vk, 0)
    lp = 1 | (sc << 16) | ((1 << 24) if vk in EXT_KEYS else 0) | ((1 << 29) if alt else 0)
    return lp | ((3 << 30) if up else 0)


def _key_vk(h: int, vk: int, mods: list[int] | None = None) -> None:
    alt = 0x12 in (mods or [])
    dn, upm = (WM_SYSKEYDOWN, WM_SYSKEYUP) if alt else (WM_KEYDOWN, WM_KEYUP)
    owed = []
    try:
        for key in [*(mods or []), vk]:
            _post_input(h, dn, key, _key_lp(key, False, alt))
            owed.append(key)
        while owed:
            key = owed[-1]
            _post_input(h, upm, key, _key_lp(key, True, alt))
            owed.pop()
    finally:
        # If an input post failed, release only already accepted downs.
        for key in reversed(owed):
            _release_input_best_effort(h, upm, key, _key_lp(key, True, alt))


def _parse_combo(combo: str) -> tuple[list[int], int]:
    parts = [p for p in combo.replace("-", "+").split("+") if p] if combo not in ("+", "-") else [combo]
    mods, key = [], 0
    for i, p in enumerate(parts):
        low = p.lower()
        if i < len(parts) - 1 and low in ("ctrl", "control", "shift", "alt", "super", "win", "meta"):
            mods.append(VK[low])
            continue
        if low in VK:
            key = VK[low]
        elif len(p) == 1:
            r = U32.VkKeyScanW(p)
            if r == -1:
                raise _err(f"unknown key {p!r}")
            key = r & 0xFF
            if r & 0x100 and 0x10 not in mods:
                mods.append(0x10)
        else:
            raise _err(f"unknown key {p!r} (use names like Return, Tab, Escape, ctrl+a, alt+F4)")
    if not key:
        raise _err(f"no key in {combo!r}")
    return mods, key


def _keys(keys: str, repeat: int = 1) -> None:
    h = _focus_target()
    for _ in range(max(1, min(repeat, 100))):
        for combo in keys.split():
            mods, vk = _parse_combo(combo)
            if vk == 0x73 and mods == [0x12]:                     # alt+F4: закрыть активное окно
                top = ST["active"] or h
                _post_input(top, WM_CLOSE, 0, 0)
                continue
            _with_input(h, lambda: (_key_vk(h, vk, mods), time.sleep(0.03)), mods)


def _clipboard() -> str:
    for _ in range(10):
        if U32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise _err("the clipboard is busy")
    try:
        hd = U32.GetClipboardData(13)                              # CF_UNICODETEXT
        if not hd:
            return ""
        p = K32.GlobalLock(hd)
        try:
            return ctypes.wstring_at(p) if p else ""
        finally:
            K32.GlobalUnlock(hd)
    finally:
        U32.CloseClipboard()


def _num(a: dict, k: str, default, lo, hi, cast=int):
    try:
        v = cast(a.get(k) if a.get(k) is not None else default)
    except (TypeError, ValueError):
        raise _err(f"{k} must be a number")
    return max(lo, min(hi, v))


def _screen_action(x, a: dict) -> str:
    act = str(a.get("action") or a.get("type") or "").strip().lower()
    xy = G["_xy"]

    def agent_call(fn, *args, timeout=30.0):
        def guarded():
            checker = G.get("_check_user_control")
            if checker is not None:
                checker()
            return fn(*args)
        return call(guarded, timeout=timeout)

    mods = [VK[m] for m in str(a.get("modifiers") or "").lower().replace("-", "+").split("+") if m in VK]
    if a.get("selector") and act in ("click", "type"):
        return _cdp_screen_action("cdp_" + act, a)
    if act in ("click", "double_click", "triple_click", "right_click", "middle_click"):
        px, py = xy(a)
        btn = {"right_click": "right", "middle_click": "middle"}.get(act, str(a.get("button") or "left"))
        cnt = {"double_click": 2, "triple_click": 3}.get(act, _num(a, "count", 1, 1, 3))
        agent_call(_click, px, py, btn if btn in BTN_MSG else "left", cnt, mods)
        return f"{act} at {px},{py}"
    if act == "move":
        px, py = xy(a)
        agent_call(_move, px, py)
        return f"mouse moved to {px},{py}"
    if act == "drag":
        px, py = xy(a)
        tx, ty = xy(a, "to_x", "to_y")
        agent_call(_drag, px, py, tx, ty, str(a.get("button") or "left"))
        return f"dragged {px},{py} → {tx},{ty}"
    if act == "scroll":
        p = xy(a, required=False) or ST["mouse"]
        d = str(a.get("direction") or "down").lower()
        n = _num(a, "amount", 3, 1, 50)
        agent_call(_scroll, p[0], p[1], d, n)
        return f"scrolled {d} x{n} at {p[0]},{p[1]}"
    if act == "type":
        text = str(a.get("text") or "")
        if not text:
            raise _err("text is required")
        if len(text) > 20000:
            raise _err("text is too long (max 20000 characters per action)")
        agent_call(_type, text, timeout=120)
        return f"typed {len(text)} characters"
    if act == "click_type":
        px, py = xy(a)
        text = a.get("text")
        if not isinstance(text, str) or not text:
            raise _err("click_type needs text")
        if len(text) > 20000:
            raise _err("text is too long (max 20000 characters per action)")
        clear = G["_bool"](a, "clear", False)
        submit = G["_bool"](a, "submit", False)

        def click_type():
            # One queue entry: other desktop calls cannot redirect this text
            # between the click and the typing operations.
            _click(px, py, "left", 1, mods)
            if clear:
                _keys("ctrl+a", 1)
                _keys("BackSpace", 1)
            _type(text)
            if submit:
                _keys("Return", 1)
        agent_call(click_type, timeout=120)
        return (f"clicked {px},{py}, typed {len(text)} chars"
                + (" (cleared)" if clear else "") + (" + Enter" if submit else ""))
    if act == "wait_change":
        timeout = _num(a, "timeout", a.get("seconds") or 5.0, 0.5, 30.0, float)
        t0 = time.monotonic()
        deadline = t0 + timeout
        ref = _screen_bands(25, timeout)
        while time.monotonic() < deadline:
            time.sleep(min(0.15, max(0.0, deadline - time.monotonic())))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            cur = _screen_bands(25, remaining)
            if len(ref) != len(cur) or sum(b1 != b2 for b1, b2 in zip(ref, cur)) > 1:
                return f"screen changed after {time.monotonic() - t0:.2f}s"
        return f"screen did not change within {timeout:g}s"
    if act == "key":
        keys = str(a.get("keys") or a.get("text") or "").strip()
        if not keys:
            raise _err("keys is required, e.g. 'Return' or 'ctrl+l'")
        agent_call(_keys, keys, _num(a, "repeat", 1, 1, 100))
        return f"pressed {keys}"
    if act == "wait":
        s = _num(a, "seconds", 1.0, 0.0, 30.0, float)
        time.sleep(s)
        return f"waited {s:g}s"
    if act in ("click_text", "wait_text"):
        q = str(a.get("text") or "").strip()
        if not q:
            raise _err("text is required")
        region = G["_region_arg"](a.get("region"))
        end = time.time() + (_num(a, "timeout", 15.0, 0.0, 120.0, float) if act == "wait_text" else 0)
        while True:
            items = G["screen_ocr"](screen_grab(region))
            if items is None:
                raise _err("OCR is not available - install Tesseract (winget install UB-Mannheim.TesseractOCR)")
            hits = G["screen_find"](items, q)
            if hits or time.time() >= end:
                break
            time.sleep(0.7)
        if not hits:
            raise _err(f"{q!r} was not found on the screen")
        if act == "wait_text":
            return f"{q!r} appeared at {hits[0]['x']},{hits[0]['y']}"
        idx = _num(a, "index", 1, 1, len(hits))
        hit = hits[idx - 1]
        agent_call(_click, hit["x"], hit["y"], "left", 1, mods)
        return f"clicked \"{hit['text']}\" at {hit['x']},{hit['y']}"
    if act in ("focus_window", "close_window", "maximize_window"):
        w = G["_find_window"](x, a.get("window"))
        fn = {"focus_window": _activate, "maximize_window": lambda h: (_fit(h), _activate(h)),
              "close_window": lambda h: _post_input(h, WM_CLOSE, 0, 0)}[act]
        agent_call(fn, w["id"])
        return f"{act.split('_')[0]} 0x{w['id']:x} \"{w['title'][:60]}\""
    if act == "read_clipboard":
        t = _clipboard()
        return "clipboard: " + (repr(t[:4000]) if t else "(empty)")
    if act in ("cdp_eval", "cdp_click", "cdp_type", "cdp_navigate", "cdp_text"):
        return _cdp_screen_action(act, a)
    raise _err(f"unknown action {act!r}")


# ── Chrome DevTools Protocol (CDP) для надёжной работы с браузером на скрытом экране ──
def _cdp_port() -> int:
    port = int(ST.get("cdp_port") or 0)
    if port:
        return port
    import socket as _sock
    with _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    ST["cdp_port"] = port
    return port


def _cdp_targets(timeout: float = 1.5) -> list[dict]:
    port = int(ST.get("cdp_port") or 0)
    if not port:
        return []
    import http.client as _hc
    import json as _js
    try:
        conn = _hc.HTTPConnection("127.0.0.1", port, timeout=timeout)
        conn.request("GET", "/json/list")
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        if resp.status != 200:
            return []
        data = _js.loads(body.decode("utf-8", "replace"))
        return [t for t in data if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
    except Exception:
        return []


def _cdp_call(ws_url: str, method: str, params: dict | None = None, timeout: float = 15.0) -> dict:
    import json as _js
    WSConn = G.get("WSConn")
    if WSConn is None:
        raise _err("WSConn недоступен для CDP")
    ws = WSConn.connect(ws_url, timeout=timeout)
    try:
        ws.send_text(_js.dumps({"id": 1, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            op, data = ws.recv()
            if op != 1:
                continue
            msg = _js.loads(data.decode("utf-8", "replace"))
            if msg.get("id") == 1:
                if "error" in msg:
                    raise _err(f"CDP {method}: {msg['error']}")
                return msg.get("result") or {}
        raise _err(f"CDP {method} timeout ({timeout}s)")
    finally:
        try:
            ws.close()
        except Exception:
            pass


def _cdp_active_ws() -> str | None:
    targets = _cdp_targets()
    return targets[0]["webSocketDebuggerUrl"] if targets else None


def _cdp_navigate(url: str) -> bool:
    ws_url = _cdp_active_ws()
    if not ws_url:
        return False
    try:
        _cdp_call(ws_url, "Page.navigate", {"url": url}, timeout=15.0)
        return True
    except Exception:
        return False


def _cdp_screen_action(act: str, a: dict) -> str:
    import json as _js
    ws_url = _cdp_active_ws()
    if not ws_url:
        raise _err("CDP браузера на скрытом экране не активен (сначала открой URL через screen_open)")
    if act == "cdp_navigate":
        url = str(a.get("url") or a.get("text") or "").strip()
        if not url:
            raise _err("cdp_navigate requires url")
        _cdp_call(ws_url, "Page.navigate", {"url": url}, timeout=15.0)
        return f"CDP navigated to {url}"
    if act == "cdp_text":
        res = _cdp_call(ws_url, "Runtime.evaluate", {
            "expression": "JSON.stringify({title:document.title,url:location.href,text:(document.body?document.body.innerText:'').slice(0,8000)})",
            "returnByValue": True,
        })
        return str(((res.get("result") or {}).get("value")) or "")
    if act == "cdp_eval":
        expr = str(a.get("expression") or a.get("code") or a.get("text") or "").strip()
        if not expr:
            raise _err("cdp_eval requires expression/text")
        res = _cdp_call(ws_url, "Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        val = (res.get("result") or {}).get("value")
        return _js.dumps(val, ensure_ascii=False) if not isinstance(val, str) else val
    sel = str(a.get("selector") or "").strip()
    if act == "cdp_click":
        if not sel:
            raise _err("cdp_click requires selector (CSS)")
        js = f"(() => {{ const el = document.querySelector({_js.dumps(sel)}); if(!el) return 'NOT_FOUND'; el.scrollIntoView({{block:'center'}}); el.click(); return 'OK:' + (el.innerText||el.tagName).slice(0,60); }})()"
        res = _cdp_call(ws_url, "Runtime.evaluate", {"expression": js, "returnByValue": True})
        out = str(((res.get("result") or {}).get("value")) or "")
        if out == "NOT_FOUND":
            raise _err(f"CDP selector not found: {sel}")
        return f"CDP click {sel} -> {out}"
    if act == "cdp_type":
        text = str(a.get("text") or "")
        if not sel:
            raise _err("cdp_type requires selector (CSS) and text")
        js = (
            f"(() => {{ const el = document.querySelector({_js.dumps(sel)}); if(!el) return 'NOT_FOUND'; "
            f"el.focus(); const v = {_js.dumps(text)}; "
            f"if ('value' in el) {{ el.value = v; el.dispatchEvent(new Event('input', {{bubbles:true}})); el.dispatchEvent(new Event('change', {{bubbles:true}})); }} "
            f"else {{ el.textContent = v; }} return 'OK'; }})()"
        )
        res = _cdp_call(ws_url, "Runtime.evaluate", {"expression": js, "returnByValue": True})
        out = str(((res.get("result") or {}).get("value")) or "")
        if out == "NOT_FOUND":
            raise _err(f"CDP selector not found: {sel}")
        return f"CDP typed {len(text)} chars into {sel}"
    raise _err(f"unknown CDP action {act!r}")


# ── запуск программ на рабочем столе агента ──
def _env_block(env) -> ctypes.Array | None:
    if env is None:
        return None
    if isinstance(env, str):
        s = env
    else:
        items = sorted(env.items(), key=lambda kv: kv[0].upper())
        s = "".join(f"{k}={v}\0" for k, v in items) + "\0"
    return ctypes.create_unicode_buffer(s, len(s))


class _WinapiShim:
    """subprocess вызывает _winapi.CreateProcess; для процессов экрана подставляем свой вызов с
    lpDesktop (у subprocess.STARTUPINFO такого поля нет). Всё остальное — настоящий _winapi."""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def CreateProcess(self, exe, cmdline, pa, ta, inherit, flags, env, cwd, si):  # noqa: N802
        if not getattr(TL, "desk", ""):
            return self._real.CreateProcess(exe, cmdline, pa, ta, inherit, flags, env, cwd, si)
        s = STARTUPINFOW()
        s.cb = ctypes.sizeof(STARTUPINFOW)
        desk = ctypes.create_unicode_buffer(TL.desk)
        s.lpDesktop = ctypes.cast(desk, wt.LPWSTR)
        s.dwFlags = getattr(si, "dwFlags", 0) if si is not None else 0
        s.wShowWindow = getattr(si, "wShowWindow", 0) if si is not None else 0
        for f in ("hStdInput", "hStdOutput", "hStdError"):
            v = getattr(si, f, None) if si is not None else None
            setattr(s, f, int(v) if v else None)
        pi = PROCESS_INFORMATION()
        cl = ctypes.create_unicode_buffer(cmdline)
        blk = _env_block(env)
        flags = (int(flags) | 0x400) & ~0x08000000                   # UNICODE_ENVIRONMENT, окна разрешены
        if not K32.CreateProcessW(exe, cl, None, None, bool(inherit), flags,
                                  ctypes.cast(blk, ctypes.c_void_p) if blk is not None else None, cwd,
                                  ctypes.byref(s), ctypes.byref(pi)):
            raise ctypes.WinError(ctypes.get_last_error())
        return pi.hProcess, pi.hThread, pi.dwProcessId, pi.dwThreadId


def _spawn_wrap(orig):
    def spawn(*a, **kw):
        if getattr(TL, "desk", ""):
            kw["creationflags"] = kw.get("creationflags", 0) & ~0x08000000
            return subprocess.Popen(*a, **kw)          # в этом же потоке: флаг TL виден в CreateProcess
        return orig(*a, **kw)
    return spawn


def desk_job(command: str, cwd: str, argv: list[str] | None = None):
    Job = G["Job"]
    with G["JOBS_LOCK"]:
        running = sum(1 for j in G["JOBS"].values() if j.proc.poll() is None)
    if running >= 12:
        raise _err("12 background jobs are already running. Stop some with job_kill first.")
    TL.desk = ST["path"]
    try:
        argv_override = (argv, cwd) if argv else None
        job = Job(command, cwd, env=G["command_env"](), kind="screen", argv_override=argv_override)
    finally:
        TL.desk = ""
    with G["JOBS_LOCK"]:
        G["JOBS"][job.id] = job
    G["BUS"].emit("job", job.info())
    return job


def _screen_new_job(command: str, cwd: str):
    screen_ensure()
    return desk_job(command, cwd)


def _browser_argv(url: str) -> list[str]:
    name, exe = browser_found()
    if not exe:
        raise _err("no Chromium-based browser found (Chrome, Edge, Brave). Edge is normally built into Windows.")
    prof = os.path.join(str(G["STATE_DIR"]), "screen-browser")
    os.makedirs(prof, exist_ok=True)
    W, H = ST["size"]
    cdp_port = _cdp_port()
    return [exe, f"--user-data-dir={prof}", f"--remote-debugging-port={cdp_port}", "--remote-allow-origins=*",
            "--no-first-run", "--no-default-browser-check", "--disable-gpu",
            "--disable-gpu-compositing", "--disable-features=CalculateNativeWinOcclusion",
            "--disable-backgrounding-occluded-windows", "--window-position=0,0", f"--window-size={W},{H}", url]


def tool_screen_open(args: dict):
    bool_ = G["_bool"]
    url = str(args.get("url") or "").strip()
    command = str(args.get("command") or "").strip()
    if not url and not command:
        raise _err("pass url (a web page) or command (a program to start)")
    if G["command_mode"]() == "off":
        raise _err("terminal commands are turned off in ncodex settings, so the agent screen cannot start programs")
    screen_ensure()
    G["_check_user_control"]()
    try:
        wait = max(1, min(60, int(args.get("wait_sec") or 15)))
    except (TypeError, ValueError):
        wait = 15
    cwd = str(args.get("cwd") or "").strip()
    roots = list(getattr(G.get("WS"), "roots", []) or [])
    if not cwd or not os.path.isdir(os.path.expanduser(cwd)):
        cwd = str(roots[0]) if roots else os.path.expanduser("~")
    cwd = os.path.expanduser(cwd)
    argv = None
    if url:
        if "://" not in url:
            url = ("http://" if url.startswith(("localhost", "127.")) else "https://") + url
        # Если браузер на скрытом экране уже слушает CDP — мгновенная навигация без второго процесса
        if _cdp_navigate(url):
            G["screen_settle"](min(8.0, wait), 0.6)
            text, images = G["screen_report"](None, bool_(args, "ocr", True), G["_screen_image_default"](args))
            return f"Navigated hidden browser via CDP (port {ST.get('cdp_port')}) to {url}\n\n" + text, images
        argv = _browser_argv(url)
        cmd = subprocess.list2cmdline(argv)
    else:
        cmd = command
    before = {w["id"] for w in screen_windows()[0]}
    tr = G["CmdTrack"](cmd, cwd) if "CmdTrack" in G and G["CFG"].get("track_commands", True) else None
    job = desk_job(cmd, cwd, argv)
    if tr is not None and "track_job" in G:
        G["track_job"](job, tr)
    deadline, main, exited = time.time() + wait, None, None
    while time.time() < deadline:
        new = [w for w in screen_windows()[0] if w["id"] not in before and w["type"] == "normal"
               and w["w"] > 80 and w["h"] > 60]
        if new:
            main = new[0]
            break
        rc = job.proc.poll()
        if rc is not None:
            exited = exited or time.time()
            if time.time() - exited > (6 if url else 2):
                break
        time.sleep(0.3)
    lines = []
    if main:
        if bool_(args, "maximize", True):
            call(_fit, main["id"])
        call(_activate, main["id"])
        G["screen_settle"](min(12.0, max(3.0, deadline - time.time())), 0.8)
        title = next((w["title"] for w in screen_windows()[0] if w["id"] == main["id"]), main["title"])
        lines.append(f"Opened on the agent screen ({job.id}): new window 0x{main['id']:x} \"{title[:100]}\"")
    elif job.proc.poll() not in (None, 0):
        out = job.read(0, 3000)["text"].strip()
        lines.append(f"{job.id} exited with code {job.proc.returncode} without opening a window."
                     + (f"\n--- output ---\n{out}" if out else ""))
    elif url and job.proc.poll() == 0:
        G["screen_settle"](6.0, 0.8)
        lines.append(f"Sent {url} to the agent's browser (it was already open).")
    else:
        lines.append(f"Started {job.id} but no new window appeared within {wait}s (it may still be loading; "
                     "check with screen_look, output with job_output).")
    lines.append(f"$ {cmd}")
    lines.append("(Windows agent screen is experimental: if a window stays black/empty in screenshots, the "
                 "program draws with the GPU in a way that cannot be captured off-screen.)")
    text, images = G["screen_report"](None, bool_(args, "ocr", True), G["_screen_image_default"](args))
    return "\n".join(lines) + "\n\n" + text, images


# ── панель ncodex: «Взять управление», кнопки окон, адресная строка ──
def win_focus(x, wid: int) -> None:
    call(_activate, int(wid))


def win_close(x, wid: int) -> None:
    _post_input(int(wid), WM_CLOSE, 0, 0)


def win_maximize(x, wid: int) -> None:
    call(lambda h: (_fit(h), _activate(h)), int(wid))


def _has_wm(x) -> bool:
    return True


def _ui_screen_input(d: dict) -> dict:
    UIError, S = G["UIError"], G["SCREEN"]
    if not screen_running():
        raise UIError("экран агента не запущен")
    if not S.get("user"):
        raise UIError("сначала нажми «Взять управление»", 409)
    S["user"] = time.time()
    kind = str(d.get("type") or "")
    W, H = ST["size"]
    try:
        px = max(0, min(W - 1, int(float(d.get("x") or 0))))
        py = max(0, min(H - 1, int(float(d.get("y") or 0))))
    except (TypeError, ValueError):
        raise UIError("неверные координаты")
    try:
        if kind == "move":
            call(_move, px, py)
        elif kind in ("down", "up"):
            btn = {1: "left", 2: "middle", 3: "right"}.get(int(d.get("button") or 1))
            if btn:
                call(_press, px, py, btn, kind == "down")
        elif kind == "wheel":
            dy, dx = float(d.get("dy") or 0), float(d.get("dx") or 0)
            if abs(dy) >= abs(dx) and dy:
                call(_scroll, px, py, "down" if dy > 0 else "up", max(1, min(10, int(abs(dy)))))
            elif dx:
                call(_scroll, px, py, "right" if dx > 0 else "left", max(1, min(10, int(abs(dx)))))
        elif kind == "key":
            call(_keys, str(d.get("combo") or ""), 1)
        elif kind == "text":
            text = str(d.get("text") or "")[:2000]
            if text:
                call(_type, text, timeout=60)
        else:
            raise UIError("неизвестное действие")
    except G["ToolError"] as e:
        raise UIError(str(e))
    return {"ok": True}


def _ui_screen_open(d: dict) -> dict:
    UIError = G["UIError"]
    url = str(d.get("url") or "").strip()
    if not url:
        raise UIError("впиши адрес страницы")
    try:
        screen_ensure()
    except G["ToolError"] as e:
        raise UIError(str(e))

    def go():
        try:
            tool_screen_open({"url": url, "ocr": False, "image": False, "wait_sec": 20})
        except Exception as e:  # noqa: BLE001
            G["log"](f"панель: не удалось открыть {url}: {e}")
    threading.Thread(target=go, daemon=True, name="screen-open").start()
    G["log"](f"панель: открываю {url} на экране агента")
    return {"ok": True}


def install(g: dict) -> bool:
    """Подменяет X11-часть ncodex.py на Windows-реализацию. Возвращает True, если подменено."""
    if not IS_WIN:
        return False
    _LiveG.src = g                                  # G читает живые глобалы ncodex.py (CFG, build_argv...)
    for d in tess_dirs():
        if d.lower() not in os.environ.get("PATH", "").lower():
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
    if not isinstance(subprocess._winapi, _WinapiShim):
        subprocess._winapi = _WinapiShim(_winapi)
    over = {
        "screen_running": screen_running, "screen_ensure": screen_ensure, "screen_stop": screen_stop,
        "screen_restart": screen_restart, "screen_deps": screen_deps, "screen_windows": screen_windows,
        "screen_grab": screen_grab, "_screen_bands": _screen_bands, "_XUse": WinConn,
        "_screen_action": _screen_action, "_screen_new_job": _screen_new_job, "tool_screen_open": tool_screen_open,
        "spawn": _spawn_wrap(g["spawn"]), "win_focus": win_focus, "win_close": win_close,
        "win_maximize": win_maximize, "_has_wm": _has_wm, "_ui_screen_input": _ui_screen_input,
        "_ui_screen_open": _ui_screen_open,
    }
    olds = {id(g[k]): v for k, v in over.items() if callable(g.get(k))}
    g.update(over)
    # таблицы маршрутов панели и пр. уже держат старые функции — перепривязываем
    for v in list(g.values()):
        if isinstance(v, dict) and v is not g:
            for k2, f in list(v.items()):
                if callable(f) and id(f) in olds:
                    v[k2] = olds[id(f)]
    return True
