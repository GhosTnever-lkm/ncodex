"""ncodex_win: управление окнами на ПК пользователя. Только стандартная библиотека.

Экономия токенов: вместо скриншотов и OCR отдаётся короткий текстовый список элементов
(win_look, UI Automation), а действия идут пакетом (win_act) с однострочным ответом на каждое.
Защита: список запрещённых окон (win_block.txt), файл STOP_WIN и клавиша Pause/Break
прерывают работу. Каждый вызов инструмента ncodex и так пишет в своё окно и в аудит.
"""
from __future__ import annotations

import atexit
import base64
from collections import deque, OrderedDict
from contextlib import contextmanager, nullcontext
import queue
from ncodex_win_scheduler import Scheduler, SchedulingError, lane_id
from ncodex_win_input import INPUT_TAG, monitor as _INPUT_MONITOR, physical_key_down, take_emergency
import ctypes
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

if os.name != "nt":
    raise ImportError("ncodex_win работает только в Windows")

try:
    import ncodex_overlay as _OV_MOD
    _OVERLAY = _OV_MOD.OVERLAY
    _TakeoverAborted = _OV_MOD.TakeoverAborted
except Exception:  # noqa: BLE001
    _OVERLAY = None

    class _TakeoverAborted(Exception):
        pass

_CTX = threading.local()
_SCHED = Scheduler()
_CACHE_LOCK = threading.Lock()

class DesktopActionOutput(str):
    """Keep the historical text response while exposing machine-readable completion."""
    def __new__(cls, text, status):
        obj = super().__new__(cls, text)
        obj.status = status
        return obj


def _exact_match(args):
    match = str(args.get("match") or "fuzzy").lower()
    if match not in ("exact","fuzzy"):
        raise UIError("match: expected exact or fuzzy")
    return match == "exact"


def _agent(args):
    a, b = args.get("agent_id"), args.get("cursor_id")
    if a is not None and b is not None and a != b:
        raise UIError("agent_id and cursor_id do not match")
    try:
        return lane_id(a if a is not None else b)
    except SchedulingError as e:
        raise UIError(str(e)) from e


def release_agent(agent_id):
    identity = lane_id(agent_id)
    _SCHED.release(identity)
    if _OVERLAY is not None:
        _OVERLAY.release_cursor(identity)
    with _CACHE_LOCK:
        for key in list(_LAST_LOOK):
            if key[0] == identity:
                del _LAST_LOOK[key]


def _ensure_running():
    if _stopped():
        raise _TakeoverAborted("STOP_WIN, Pause, disconnect or user takeover")
    if time.monotonic() >= getattr(_CTX, "macro_deadline", float("inf")):
        raise UIError("atomic input time budget exceeded; inspect state before continuing")


def _wait_interruptible(sec):
    deadline = time.monotonic() + sec
    while True:
        _ensure_running()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(remaining, .05))


def _physical_monitor():
    return _INPUT_MONITOR.start()


def _begin_physical():
    mon = _physical_monitor()
    if mon.starting:
        # Don't race our own first injection against the hook's initial
        # held-state snapshot. A later explicit operation may proceed.
        raise UIError("physical input monitor is still initializing; no input sent")
    if getattr(_CTX,"physical",None) is not mon:
        _CTX.physical = mon
        _CTX.physical_baseline = mon.snapshot()[0]
    _CTX.ambiguous_baseline = mon.ambiguous_generation
    _CTX.owned_input = {}


def _observed_owner():
    mon = getattr(_CTX,"physical",None)
    return mon is not None and mon.available and mon.snapshot()[0] != _CTX.physical_baseline


def _physical_check(pressed=(), *, pointer=False):
    mon = getattr(_CTX,"physical",None)
    if mon is not None and mon.available:
        generation, held = mon.snapshot()
        if generation != _CTX.physical_baseline or held.intersection(pressed):
            _owner_takeover("external keyboard or mouse activity")
            raise _TakeoverAborted("external keyboard or mouse activity")
        if pointer and mon.ambiguous_generation != _CTX.ambiguous_baseline:
            raise UIError("external pointer warp; action stopped, inspect current window")
        last_before=getattr(_CTX,"last_own_before",None)
        if mon.confirmed and (last_before is None or mon.own_generation>last_before):
            return
    # Hooks unavailable or not yet confirmed on this input desktop. A high
    # asynchronous bit may be a queued release from our prior SendInput.
    # Give it a bounded chance to drain; never inject into a still-held key.
    if pressed:
        deadline = time.monotonic()+.04
        while any(user32.GetAsyncKeyState(v)&0x8000 for v in pressed):
            if time.monotonic() >= deadline:
                raise UIError("physical input state busy (owner or pending release); no input sent")
            _ensure_running()
            time.sleep(.004)


@contextmanager
def _input_gate(*, shared=False):
    job = getattr(_CTX, "lease", None)
    held = getattr(_CTX, "gate", None)
    if held == "shared" and not shared:
        raise UIError("cannot upgrade background input transaction")
    if job is None or held is not None:
        yield
        return
    try:
        with _SCHED.hardware(job, stopped=_stopped, shared=shared):
            _CTX.gate = "shared" if shared else "exclusive"
            try:
                _ensure_running()
                _check_target()
                if not shared:
                    _begin_physical()
                    _physical_check()
                yield
            finally:
                try:
                    if not shared:
                        _release_owned()
                finally:
                    _CTX.gate = None
    except SchedulingError as e:
        raise UIError(str(e)) from e


def _window_pid(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _check_target(*, foreground=False):
    expected = getattr(_CTX, "target", None)
    if expected is None:
        return
    h, pid = expected
    if not h or not pid or not user32.IsWindow(h) or _window_pid(h) != pid:
        raise UIError("target window closed or replaced; inspect again")
    _check(h)
    if foreground and user32.GetForegroundWindow() != h:
        raise UIError("focus changed; input not sent")


def _point_target(x, y, hwnd):
    h = user32.WindowFromPoint(wintypes.POINT(x, y))
    root = user32.GetAncestor(h, 2) or h if h else None
    if not root or (hwnd and root != hwnd):
        raise UIError("target is covered or moved; physical input not sent")
    _check(root)
    return root


def set_overlay_config(*, enabled=None, mode=None, speed=None, takeover_guard=None, idle_timeout_sec=None) -> None:
    if _OVERLAY is not None:
        _OVERLAY.configure(
            enabled=enabled, mode=mode, speed=speed,
            takeover_guard=takeover_guard, idle_timeout_sec=idle_timeout_sec,
        )


def get_overlay():
    return _OVERLAY


def _ov():
    """Возвращает контроллер оверлея только когда win_overlay включён; иначе None (0 нагрузки и 0 визуала)."""
    return _OVERLAY if (_OVERLAY is not None and _OVERLAY.enabled) else None


def _ctx_mode() -> str:
    return getattr(_CTX, "mode", "control") or "control"


def _ctx_speed() -> str | None:
    return getattr(_CTX, "speed", None)


def _move_cursor(x: int, y: int, label: str = "", drag_cb=None, straight: bool = False,
                 move_real_cursor: bool = False, instant: bool = False) -> None:
    ov = _ov()
    is_guide = _ctx_mode() == "guide"
    real = bool(move_real_cursor and not is_guide)
    if ov is not None:
        ov.smooth_move_to(
            x, y, label=label, speed=_ctx_speed(),
            move_real_cursor=real, drag_step_cb=drag_cb, straight=straight, instant=instant,
        )
    elif real:
        user32.SetCursorPos(x, y)

__all__ = ["UIError", "list_windows", "win_look", "win_act", "set_overlay_config", "get_overlay"]


class UIError(Exception):
    pass


class _ElementNotFound(UIError):
    """Provider explicitly reports lookup failed BEFORE any mutation."""


class _WindowNotFound(UIError):
    """No matching visible top-level window; distinct from policy denial."""


_PORTABLE_DATA = Path(__file__).resolve().parent.parent / "data"
_HAS_PORTABLE = (_PORTABLE_DATA / "config.json").is_file()
STATE_DIR = Path(
    os.environ.get("NCODEX_STATE")
    or (_PORTABLE_DATA / "state" if _HAS_PORTABLE else Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ncodex")
)
STOP_FILE = STATE_DIR / "STOP_WIN"
BLOCK_FILE = STATE_DIR / "win_block.txt"
DEFAULT_BLOCK = [
    "# Окна, в которые win_act/win_look не лезут. Одна фраза на строку, без учёта регистра,",
    "# ищется в тексте «программа заголовок». Строки с # игнорируются. Файл можно править.",
    "ncodex", "keepass", "bitwarden", "1password", "lastpass", "dashlane", "password", "пароль",
    "bank", "банк", "paypal", "wallet", "кошел", "credential", "учётные данные",
    "windows security", "безопасность windows", "regedit",
]
MAX_ACTIONS = 128
MAX_KEY_TAPS = 512
MAX_ATOMIC_WAIT = 8.0
MAX_ATOMIC_SECONDS = 20.0

# A foreground macro holds the existing cross-window hardware gate. Keep
# slow provider searches/dynamic target binding outside such a transaction.
_ATOMIC_ACTIONS = frozenset(("move","hover","click","double_click","triple_click",
    "right_click","middle_click","drag","scroll","key","type","paste","focus","wait"))
_ACTIONS = _ATOMIC_ACTIONS | frozenset(("click_el","click_text","invoke","set_value",
    "toggle","select","expand","collapse","focus_el","scroll_to","get","maximize",
    "minimize","restore","close","wait_for","highlight","arrow","annotate","clear_overlay"))

MAX_TYPE = 2000
CREATE_NO_WINDOW = 0x08000000

# ---------------------------------------------------------------- WinAPI

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
try:                                   # координаты в физических пикселях (Per-Monitor V2)
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
    if not user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:  # noqa: BLE001
    try:
        user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass

HWND = wintypes.HWND
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, HWND, wintypes.LPARAM)
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _INPUT_U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_U)]


user32.IsWindow.argtypes = [HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.GetClientRect.argtypes = [HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetForegroundWindow.restype = HWND
user32.GetWindowTextLengthW.argtypes = [HWND]
user32.GetWindowTextW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [HWND]
user32.IsIconic.argtypes = [HWND]
user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowLongW.argtypes = [HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [HWND]
user32.BringWindowToTop.argtypes = [HWND]
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.PostMessageW.argtypes = [HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.ScreenToClient.argtypes = [HWND, ctypes.POINTER(wintypes.POINT)]
user32.ScreenToClient.restype = wintypes.BOOL
user32.ChildWindowFromPointEx.argtypes = [HWND, wintypes.POINT, wintypes.UINT]
user32.ChildWindowFromPointEx.restype = HWND
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = HWND
user32.GetAncestor.argtypes = [HWND, wintypes.UINT]
user32.GetAncestor.restype = HWND
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.VkKeyScanW.argtypes = [wintypes.WCHAR]
user32.GetKeyboardLayout.argtypes = [wintypes.DWORD]
user32.GetKeyboardLayout.restype = ctypes.c_void_p
user32.VkKeyScanExW.argtypes = [wintypes.WCHAR,ctypes.c_void_p]
user32.VkKeyScanExW.restype = ctypes.c_short
user32.VkKeyScanW.restype = ctypes.c_short
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.MapVirtualKeyExW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
user32.MapVirtualKeyExW.restype = wintypes.UINT
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
dwmapi.DwmGetWindowAttribute.argtypes = [HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]


# ---------------------------------------------------------------- окна

def _title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _proc(hwnd) -> str:
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(0x1000, False, pid.value)      # QUERY_LIMITED_INFORMATION
    if not h:
        return "?"
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wintypes.DWORD(520)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return Path(buf.value).stem
    finally:
        kernel32.CloseHandle(h)
    return "?"


def _win_bounds(hwnd) -> wintypes.RECT:
    """Точные визуальные границы окна через DWM (без невидимой тени Win11 ±7 px)."""
    r = wintypes.RECT()
    hr = dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r))
    if hr == 0 and (r.right - r.left) > 0 and (r.bottom - r.top) > 0:
        return r
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r


def _window_info(hwnd, fg=None) -> dict | None:
    """Read one current, visible top-level HWND; never trust a cached geometry."""
    if not hwnd or not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
        return None
    if (user32.GetAncestor(hwnd, 2) or hwnd) != hwnd:
        return None
    title = _title(hwnd)
    if not title or title == "Program Manager":
        return None
    ex = user32.GetWindowLongW(hwnd, -20)
    if ex & 0x80 and not ex & 0x40000:
        return None
    cloaked = ctypes.c_int(0)
    dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
    if cloaked.value:
        return None
    r = _win_bounds(hwnd)
    if fg is None:
        fg = user32.GetForegroundWindow()
    return {"hwnd": hwnd, "title": title, "proc": _proc(hwnd), "active": hwnd == fg,
            "min": bool(user32.IsIconic(hwnd)), "l": r.left, "t": r.top,
            "w": r.right-r.left, "h": r.bottom-r.top}


def _windows() -> list[dict]:
    """Visible top-level windows in z-order."""
    res: list[dict] = []
    fg = user32.GetForegroundWindow()

    def cb(hwnd, _lparam):
        try:
            w = _window_info(hwnd, fg)
            if w is not None:
                res.append(w)
        except Exception:  # an app may close while enumerating
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return res

def _fmt_win(w: dict) -> str:
    mark = "*" if w["active"] else ("_" if w["min"] else "")
    geo = "" if w["min"] else f' {w["w"]}x{w["h"]}@{w["l"]},{w["t"]}'
    return f'{w["hwnd"]:#x}{mark} {w["proc"]} "{w["title"][:70]}"{geo}'


def list_windows(args: dict | None = None) -> str:
    ws = _windows()
    if not ws:
        return "Открытых окон не найдено."
    return "* активное, _ свёрнуто\n" + "\n".join(_fmt_win(w) for w in ws)


def _resolve(spec) -> dict:
    if spec in (None, ""):
        fg = user32.GetForegroundWindow()
        w = _window_info(fg, fg)
        if w is not None:
            return w
        raise _WindowNotFound("нет активного окна: укажи window")
    s = str(spec).strip()
    if s.lower().startswith("0x"):
        try:
            h = int(s, 16)
            if not 0 < h < 1 << (8 * ctypes.sizeof(ctypes.c_void_p)):
                raise ValueError()
        except ValueError:
            raise UIError(f"плохой id окна: {s}")
        w = _window_info(h)
        if w is not None:
            return w
        raise _WindowNotFound(f"окна {s} нет (см. list_windows)")
    low = s.lower()
    for w in _windows():
        if low in w["title"].lower() or low in w["proc"].lower():
            return w
    raise _WindowNotFound(f"окно «{s}» не найдено (см. list_windows)")

def _block_terms() -> list[str]:
    try:
        if not BLOCK_FILE.exists():
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            BLOCK_FILE.write_text("\n".join(DEFAULT_BLOCK) + "\n", encoding="utf-8")
        lines = BLOCK_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = DEFAULT_BLOCK
    return [ln.strip().lower() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def _check(w) -> None:
    """Бросает UIError, если окно в списке запрещённых. w: dict окна или hwnd."""
    if isinstance(w, dict):
        title, proc = w["title"], w["proc"]
    else:
        if not w:
            return
        title, proc = _title(w), _proc(w)
    hay = f"{proc} {title}".lower()
    for term in _block_terms():
        if term in hay:
            raise UIError(f"окно «{title[:40]}» запрещено ({term}); список: {BLOCK_FILE}")


def _check_point(x: int, y: int) -> None:
    h = user32.WindowFromPoint(wintypes.POINT(x, y))
    if h:
        _check(user32.GetAncestor(h, 2) or h)               # GA_ROOT


def _focus(hwnd) -> bool:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)                          # SW_RESTORE
    fg = user32.GetForegroundWindow()
    tid_fg = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tid_me = kernel32.GetCurrentThreadId()
    attached = bool(tid_fg) and user32.AttachThreadInput(tid_me, tid_fg, True)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(tid_me, tid_fg, False)
    time.sleep(0.15)
    return user32.GetForegroundWindow() == hwnd


def _active_line() -> str:
    try:
        w = _resolve(None)
        return f'активно: {w["proc"]} "{w["title"][:50]}"'
    except UIError:
        return "активного окна нет"


# ---------------------------------------------------------------- ввод

_NAMED = {"return": 0x0D, "enter": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B, "space": 0x20,
          "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
          "pageup": 0x21, "page_up": 0x21, "prior": 0x21, "pagedown": 0x22, "page_down": 0x22,
          "next": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "ctrl": 0x11,
          "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "super": 0x5B, "meta": 0x5B,
          "menu": 0x5D, "capslock": 0x14, "printscreen": 0x2C}
_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C}


# Named physical key to the left of 1; literal symbols still use target HKL.
_SCAN_ALIASES = {"grave": 0x29, "backtick": 0x29, "oem_3": 0x29}

def _keyboard_layout():
    expected = getattr(_CTX, "target", None)
    hwnd = expected[0] if expected else user32.GetForegroundWindow()
    tid = user32.GetWindowThreadProcessId(hwnd, None) if hwnd else 0
    layout = user32.GetKeyboardLayout(tid) if tid else None
    if not layout:
        raise UIError("target keyboard layout unavailable; no input sent")
    return tid, layout


def _validate_key_token(name: str) -> None:
    n = name.strip().lower()
    m = re.fullmatch(r"f(\d{1,2})", n)
    if n in _NAMED or n in _SCAN_ALIASES or (m and 1 <= int(m.group(1)) <= 24):
        return
    if n == "plus" or (len(name) == 1 and name.isprintable()):
        return
    raise UIError(f"неизвестная клавиша: {name}")


def _key_plan(name: str, layout=None) -> tuple[int, bool, int]:
    """Return VK, implicit Shift, and optional physical scan code."""
    _validate_key_token(name)
    n = name.strip().lower()
    if n in _NAMED:
        return _NAMED[n], False, 0
    m = re.fullmatch(r"f(\d{1,2})", n)
    if m and 1 <= int(m.group(1)) <= 24:
        return 0x6F + int(m.group(1)), False, 0
    if len(n) == 1 and ("a" <= n <= "z" or "0" <= n <= "9"):
        return ord(n.upper()), False, 0
    if layout is None:
        _, layout = _keyboard_layout()
    if n in _SCAN_ALIASES:
        scan = _SCAN_ALIASES[n]
        vk = user32.MapVirtualKeyExW(scan, 3, layout)
        if not 0 < vk <= 0xFF:
            raise UIError(f"physical key unavailable in target layout: {name}")
        return vk, False, scan
    ch = "+" if n == "plus" else name
    if len(ch.encode("utf-16-le")) != 2:
        raise UIError("key: use type for text outside one BMP character")
    r = user32.VkKeyScanExW(ch, layout)
    if r == -1 or ((r >> 8) & 0xFF) not in (0, 1):
        raise UIError(f"key {name!r} cannot be mapped in target layout without Ctrl/Alt; use type for literal text")
    return r & 0xFF, bool(r & 0x100), 0


def _vk(name: str) -> tuple[int, bool]:
    vk, shift, _ = _key_plan(name)
    return vk, shift


def _kb(vk=0, scan=0, flags=0) -> INPUT:
    i = INPUT()
    i.type = 1
    i.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


def _ms(flags: int, data: int = 0) -> INPUT:
    i = INPUT()
    i.type = 0
    i.u.mi = MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
    return i


def _kd(vk: int) -> INPUT:
    return _kb(vk, user32.MapVirtualKeyW(vk, 0), 1 if vk in _EXTENDED else 0)


def _ku(vk: int) -> INPUT:
    return _kb(vk, user32.MapVirtualKeyW(vk, 0), (1 if vk in _EXTENDED else 0) | 2)


_HELD_INPUTS = frozenset((1,2,4,5,6,0x10,0x11,0x12,0x5b,0x5c))


def _raw_send(events):
    for ev in events:
        if ev.type == 1:
            ev.u.ki.dwExtraInfo = INPUT_TAG
        elif ev.type == 0:
            ev.u.mi.dwExtraInfo = INPUT_TAG
    arr=(INPUT*len(events))(*events)
    mon=getattr(_CTX,"physical",None)
    before=mon.own_generation if mon is not None else None
    n=int(user32.SendInput(len(events),arr,ctypes.sizeof(INPUT)))
    if n and before is not None:
        _CTX.last_own_before=before
    return n


def _track_accepted(outstanding, events):
    mouse_ups = {2:4,8:16,32:64}
    for ev in events:
        if ev.type == 1:
            v=ev.u.ki
            key=("k",v.wVk,v.wScan,v.dwFlags&~2)
            if v.dwFlags&2:
                outstanding.pop(key,None)
            else:
                outstanding[key]=_kb(v.wVk,v.wScan,v.dwFlags|2)
        elif ev.type == 0:
            flag=ev.u.mi.dwFlags
            for dn,up in mouse_ups.items():
                if flag&dn:
                    outstanding[("m",up)]=_ms(up)
                if flag&up:
                    outstanding.pop(("m",up),None)


def _release_owned():
    outstanding=getattr(_CTX,"owned_input",None)
    if not outstanding:
        return
    ups=list(reversed(list(outstanding.values())))
    accepted=_raw_send(ups)
    _track_accepted(outstanding,ups[:accepted])
    if outstanding:
        # One bounded cleanup retry only, restricted to our accepted DOWNs.
        ups=list(reversed(list(outstanding.values())))
        accepted=_raw_send(ups)
        _track_accepted(outstanding,ups[:accepted])
    if outstanding:
        _owner_takeover("synthetic input cleanup failed; inspect desktop")
        raise UIError("could not release all synthetic inputs; stop desktop control")


def _send(events: list[INPUT]) -> None:
    if not events:
        return
    # The sole-UP cleanup path remains legal after cancellation. Moves, wheel
    # and DOWNs must never operate while the owner holds competing input.
    injects=any((e.type==1 and not e.u.ki.dwFlags&2) or
                (e.type==0 and e.u.mi.dwFlags&(1|2|8|32|0x800|0x1000)) for e in events)
    if injects and getattr(_CTX,"lease",None):
        _ensure_running()
        pressed=set(_HELD_INPUTS)
        pressed.update(e.u.ki.wVk for e in events if e.type==1 and e.u.ki.wVk)
        # Drag motion while holding our own synthetic DOWN is expected.
        held=getattr(_CTX,"owned_input",{})
        for mouse_up,vk in ((4,1),(16,2),(64,4)):
            if ("m",mouse_up) in held:
                pressed.discard(vk)
        _physical_check(pressed,pointer=any(e.type==0 for e in events))
    outstanding=getattr(_CTX,"owned_input",None)
    local=outstanding is None
    if local:
        outstanding={}
    n=_raw_send(events)
    _track_accepted(outstanding,events[:n])
    if n!=len(events):
        try:
            if local:
                _CTX.owned_input=outstanding
            _release_owned()
        finally:
            if local:
                del _CTX.owned_input
        raise UIError("input partially accepted; synthetic DOWNs released; do not replay")
    if injects and _observed_owner():
        if local:
            _CTX.owned_input=outstanding
        try:
            _release_owned()
        finally:
            if local:
                del _CTX.owned_input
        _owner_takeover("external keyboard or mouse activity")
        raise _TakeoverAborted("external keyboard or mouse activity")

def _mods(spec: str) -> list[int]:
    out = []
    for part in re.split(r"[+\s,]+", spec or ""):
        if not part:
            continue
        vk, shift, scan = _key_plan(part)
        if shift or scan:
            raise UIError("mouse modifiers must use explicit modifier key names")
        out.append(vk)
    return out


def _chord_events(combo: str, layout) -> list[INPUT]:
    parts = [p for p in combo.split("+") if p != ""] or ["+"]
    mods = [_key_plan(p, layout) for p in parts[:-1]]
    final = _key_plan(parts[-1], layout)
    if any(p[1] for p in mods):
        raise UIError("implicit Shift is not allowed on a held chord key")
    if final[1] and not any(p[0] == 0x10 for p in mods):
        mods.append((0x10, False, 0))

    def down(plan):
        vk, _, scan = plan
        return _kb(vk, scan, 0x8) if scan else _kd(vk)

    def up(plan):
        vk, _, scan = plan
        return _kb(vk, scan, 0x8 | 0x2) if scan else _ku(vk)

    return [down(p) for p in mods] + [down(final), up(final)] + [up(p) for p in reversed(mods)]


def _combo(combo: str) -> None:
    tid, layout = _keyboard_layout()
    events = _chord_events(combo, layout)
    if user32.GetKeyboardLayout(tid) != layout:
        raise UIError("target keyboard layout changed; no input sent")
    _send(events)


def _keys(spec: str, repeat: int = 1) -> None:
    combos = spec.split()*max(1,min(repeat,50))
    speed = _ctx_speed() or (_ov().mouse_speed if _ov() is not None else "fast")
    delay = {"instant":.004,"turbo":.006,"fast":.010}.get(speed,.03)
    _ensure_running()
    _check_target(foreground=True)
    tid, layout = _keyboard_layout()
    planned = [_chord_events(combo, layout) for combo in combos]
    for i, events in enumerate(planned):
        _ensure_running()
        _check_target(foreground=True)
        if user32.GetKeyboardLayout(tid) != layout:
            raise UIError("target keyboard layout changed during key action; do not replay")
        _send(events)
        if i+1<len(planned):
            time.sleep(delay)


def _type_hardware(text: str):
    """Explicit real-key ASCII fallback for apps ignoring KEYEVENTF_UNICODE.
    Preflight the entire string against the target's keyboard layout.
    """
    if len(text)>MAX_TYPE:
        raise UIError(f"type: limit {MAX_TYPE} characters")
    expected=getattr(_CTX,"target",None)
    hwnd=expected[0] if expected else user32.GetForegroundWindow()
    tid=user32.GetWindowThreadProcessId(hwnd,None)
    layout=user32.GetKeyboardLayout(tid)
    sequence=[]
    for ch in text:
        if ch=="\r":
            continue
        if ch in "\n\t":
            sequence.append((0x0d if ch=="\n" else 0x09,False))
            continue
        if not 32<=ord(ch)<=126:
            raise UIError("hardware type supports printable ASCII and newline/tab only")
        vk=user32.VkKeyScanExW(ch,layout)
        if vk==-1 or ((vk>>8)&0xff) not in (0,1):
            raise UIError("hardware type: text cannot be mapped using target layout without Ctrl/Alt")
        sequence.append((vk&0xff,bool(vk&0x100)))
    for start in range(0,len(sequence),12):
        _ensure_running()
        _check_target(foreground=True)
        if user32.GetKeyboardLayout(tid)!=layout:
            raise UIError("target keyboard layout changed during hardware type")
        events=[]
        for vk,shift in sequence[start:start+12]:
            if shift:
                events.append(_kd(0x10))
            events.extend((_kd(vk),_ku(vk)))
            if shift:
                events.append(_ku(0x10))
        _send(events)
        if start+12<len(sequence):
            time.sleep(.005)


def _type(text: str) -> None:
    if len(text) > MAX_TYPE:
        raise UIError(f"type: не больше {MAX_TYPE} символов за раз")
    evs: list[INPUT] = []
    for ch in text:
        if ch == "\r":
            continue
        if ch in "\n\t":
            vk = 0x0D if ch == "\n" else 0x09
            evs += [_kd(vk), _ku(vk)]
            continue
        b = ch.encode("utf-16-le")
        for i in range(0, len(b), 2):
            unit = int.from_bytes(b[i:i + 2], "little")
            evs += [_kb(0, unit, 0x4), _kb(0, unit, 0x4 | 0x2)]
    for i in range(0, len(evs), 60):
        _ensure_running()
        _check_target(foreground=True)
        _send(evs[i:i + 60])
        time.sleep(0.005)


_BTN = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40)}
_BG_SKIP_CLASSES = ("Chrome_RenderWidgetHostHWND", "Chrome_WidgetWin_0", "Chrome_WidgetWin_1",
                    "MozillaWindowClass", "ApplicationFrameWindow", "Windows.UI.Core.CoreWindow")


def _get_real_cursor() -> tuple[int, int] | None:
    pt = wintypes.POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


def _near_pointer(actual, expected):
    return actual is not None and expected is not None and max(
        abs(actual[0]-expected[0]),abs(actual[1]-expected[1])) <= 1


def _verify_pointer(expected):
    _ensure_running()
    _physical_check(pointer=True)
    actual=_get_real_cursor()
    if not _near_pointer(actual,expected):
        # A cursor clip, target-app warp, or delayed positioning is not proof
        # of physical owner activity. Refuse to click/restore; don't latch.
        raise UIError("pointer not at the requested location; no further input sent")
    return actual


def _move_physical(x,y):
    sx,sy,w,h=(user32.GetSystemMetrics(i) for i in (76,77,78,79))
    if w<=0 or h<=0 or not (sx<=x<sx+w and sy<=y<sy+h):
        raise UIError("pointer destination outside virtual desktop")
    event=_ms(0x1|0x8000|0x4000)  # MOVE, ABSOLUTE, VIRTUALDESK, own marker in _raw_send
    event.u.mi.dx=min(65535,((x-sx)*65536+w-1)//w)
    event.u.mi.dy=min(65535,((y-sy)*65536+h-1)//h)
    _send([event])
    end=time.monotonic()+.04
    while True:
        _ensure_running()
        _physical_check(pointer=True)
        actual=_get_real_cursor()
        if _near_pointer(actual,(x,y)):
            return actual
        if time.monotonic()>=end:
            raise UIError("Windows did not place the pointer at the requested location")
        time.sleep(.002)


def _with_real_mouse_restore(fn):
    # Restore only when our own pointer is still in place. App/OS warps and
    # genuine external activity never get overwritten by a restore.
    with _input_gate():
        mon=getattr(_CTX,"physical",None)
        if mon is not None:
            _CTX.ambiguous_baseline=mon.ambiguous_generation
        orig=_get_real_cursor()
        _CTX.anchor=orig
        _CTX.placed=None
        try:
            return fn()
        finally:
            try:
                if orig is not None and _CTX.placed is not None and not _stopped():
                    if _near_pointer(_get_real_cursor(),_CTX.placed):
                        try:
                            _move_physical(*orig)
                        except (UIError,_TakeoverAborted):
                            # The action might already have succeeded. Never
                            # retry it just because restoration wasn't possible.
                            pass
            finally:
                _CTX.placed=_CTX.anchor=None


def _place_cursor(x,y):
    expected=getattr(_CTX,"placed",None) or getattr(_CTX,"anchor",None)
    if expected is None:
        raise UIError("physical pointer location unavailable")
    _verify_pointer(expected)
    _CTX.placed=_move_physical(x,y)


def _owner_takeover(reason):
    if _OVERLAY is not None:
        _OVERLAY.trigger_abort(reason)
    _SCHED.interrupt_all()


def _require_cursor(x,y,hwnd):
    actual=_verify_pointer((x,y))
    # The *observed* coordinates must hit the pinned window even after rounding.
    _point_target(x,y,hwnd)
    _point_target(*actual,hwnd)

def _is_bg_host_window(hwnd) -> bool:
    if not hwnd:
        return True
    try:
        c = _cls(hwnd)
        if c in _BG_SKIP_CLASSES:
            return True
        root = user32.GetAncestor(hwnd, 2) or hwnd
        rc = _cls(root)
        if rc in _BG_SKIP_CLASSES:
            return True
    except Exception:
        return True
    return False


def _deep_child_at(x: int, y: int, root=None):
    # For a named target, descend from its HWND, not from the top window under
    # the physical pointer. A background post must never reach a covering app.
    h = root or user32.WindowFromPoint(wintypes.POINT(x, y))
    if not h:
        return None
    for _ in range(32):
        pt, rc = wintypes.POINT(x, y), wintypes.RECT()
        if not user32.ScreenToClient(h, ctypes.byref(pt)) or not user32.GetClientRect(h, ctypes.byref(rc)):
            return None
        if not (rc.left <= pt.x < rc.right and rc.top <= pt.y < rc.bottom):
            return None
        nxt = user32.ChildWindowFromPointEx(h, pt, 1 | 2 | 4)
        if not nxt or nxt == h:
            return h
        h = nxt
    return None


def _bg_post_click(x: int, y: int, button: str = "left", count: int = 1, hwnd=None) -> bool:
    with _input_gate(shared=True):
        target = _deep_child_at(x, y, hwnd)
        if not target or _is_bg_host_window(target):
            return False
        pt = wintypes.POINT(x, y)
        if not user32.ScreenToClient(target, ctypes.byref(pt)):
            return False
        lp = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
        msgs = {
            "left": (0x0201, 0x0202, 0x0203, 1),
            "right": (0x0204, 0x0205, 0x0206, 2),
            "middle": (0x0207, 0x0208, 0x0209, 16),
        }
        dn, up, dbl, wp = msgs[button]
        child_pid = _window_pid(target)
        if not child_pid or not user32.PostMessageW(target, 0x0200, 0, lp):
            return False
        for i in range(max(1, min(count, 3))):
            _ensure_running()
            _check_target()
            if child_pid != _window_pid(target) or (hwnd and (user32.GetAncestor(target, 2) or target) != hwnd):
                raise UIError("background target was replaced")
            if not user32.PostMessageW(target, dbl if i == 1 else dn, wp, lp):
                raise UIError("target rejected mouse down; not retrying")
            try:
                time.sleep(.015)
            finally:
                if not child_pid or _window_pid(target) != child_pid:
                    raise UIError("background target closed before release; no retry")
                if not user32.PostMessageW(target, up, 0, lp):
                    raise UIError("target rejected mouse up; not retrying")
            if i + 1 < count:
                _wait_interruptible(.03)
        return True


def _bg_post_scroll(x: int, y: int, direction: str, amount: int, hwnd=None) -> bool:
    with _input_gate(shared=True):
        target = _deep_child_at(x, y, hwnd)
        if not target or _is_bg_host_window(target):
            return False
        msg = 0x020E if direction in ("left", "right") else 0x020A
        delta = 120 if direction in ("up", "right") else -120
        wp = ((delta & 0xFFFF) << 16)
        lp = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
        for _ in range(max(1, min(amount, 50))):
            _ensure_running()
            _check_target()
            if hwnd and (user32.GetAncestor(target, 2) or target) != hwnd:
                raise UIError("background target was replaced")
            if not user32.PostMessageW(target, msg, wp, lp):
                raise UIError("target rejected scroll; not retrying")
        return True


def _click(x: int, y: int, button: str = "left", count: int = 1, mods: str = "",
           label: str = "", box: tuple[int, int, int, int] | None = None,
           strategy: str = "auto", hwnd=None) -> str:
    if button not in _BTN:
        raise UIError(f"кнопка мыши: left/right/middle, а не {button}")
    _check_point(x, y)
    act_lbl = label or ({"right": "ПКМ", "middle": "СКМ"}.get(button, "Двойной клик" if count == 2 else "Клик"))
    is_guide = _ctx_mode() == "guide"
    if _OVERLAY is not None:
        _OVERLAY.update_hud(f"{'Подсказка' if is_guide else 'Клик'}: {act_lbl}", act_lbl)
        if box is not None:
            bx, by, bw, bh = box
            _OVERLAY.add_highlight(bx, by, bw, bh, label=label, color="emerald" if is_guide else "cyan",
                                   duration=4.2 if is_guide else 1.4)
    # Virtual AI cursor glides smoothly in Rust without touching user's real mouse!
    _move_cursor(x, y, label=act_lbl, move_real_cursor=False)
    if _OVERLAY is not None:
        _OVERLAY.add_ripple(x, y, button=button, count=count)
    if is_guide:
        if _OVERLAY is not None:
            _OVERLAY.add_arrow(x, y, label=label or f"Нажми сюда ({button})", color="emerald", duration=4.5)
        return "guide"

    strat = (strategy or "auto").lower()
    if strat in ("auto", "background") and not mods:
        if _bg_post_click(x, y, button=button, count=count, hwnd=hwnd):
            return "bg"
        if strat == "background":
            raise UIError("фоновый клик (PostMessageW) не поддерживается этим окном; используй strategy='auto' или 'uia'")

    if strat not in ("auto", "hardware"):
        raise UIError("requested strategy has no safe coordinate fallback")
    def _hw():
        _point_target(x, y, hwnd)
        _place_cursor(x, y)
        mv = _mods(mods)
        down, up = _BTN[button]
        for i in range(count):
            _require_cursor(x, y, hwnd)
            # SendInput array is ordered atomically relative to other input.
            _send([_kd(m) for m in mv] + [_ms(down), _ms(up)] + [_ku(m) for m in reversed(mv)])
            if i + 1 < count:
                _wait_interruptible(.045)
    _with_real_mouse_restore(_hw)
    return "hw+restore"


def _drag(x1: int, y1: int, x2: int, y2: int) -> None:
    _check_point(x1, y1)
    _check_point(x2, y2)
    is_guide = _ctx_mode() == "guide"
    _move_cursor(x1, y1, label="Захват", move_real_cursor=False)
    if is_guide:
        if _ov() is not None:
            _OVERLAY.add_arrow(x2, y2, from_x=x1, from_y=y1, label="Перетащи сюда", color="emerald", duration=4.5)
        _move_cursor(x2, y2, label="Отпустить", straight=True)
        return
    expected = getattr(_CTX, "target", None)
    hwnd = expected[0] if expected else None
    def _hw():
        _point_target(x1, y1, hwnd)
        _point_target(x2, y2, hwnd)
        _place_cursor(x1, y1)
        _require_cursor(x1, y1, hwnd)
        _send([_ms(0x2)])
        try:
            for n in range(1, 13):
                _require_cursor(*_CTX.placed, hwnd)
                x = round(x1 + (x2 - x1) * n / 12)
                y = round(y1 + (y2 - y1) * n / 12)
                _point_target(x, y, hwnd)
                _place_cursor(x, y)
                _wait_interruptible(.008)
            _require_cursor(x2, y2, hwnd)
        finally:
            _send([_ms(0x4)])
    _with_real_mouse_restore(_hw)
    _move_cursor(x2, y2, label="Отпустить", straight=True)


def _scroll(x, y, direction: str, amount: int, strategy: str = "auto") -> str:
    expected = getattr(_CTX, "target", None)
    hwnd = expected[0] if expected else None
    is_guide = _ctx_mode() == "guide"
    arrow_sym = {"up": "↑", "down": "↓", "left": "←", "right": "→"}.get(direction, "↓")
    if _OVERLAY is not None:
        _OVERLAY.update_hud(f"Скролл {arrow_sym} ({amount})", f"Скролл {arrow_sym}")
    if x is not None and y is not None:
        _check_point(x, y)
        _move_cursor(x, y, label=f"Скролл {arrow_sym}", move_real_cursor=False)
        if _OVERLAY is not None:
            _OVERLAY.add_badge(x, y - 24, f"Скролл {arrow_sym} ×{amount}", color="emerald" if is_guide else "indigo", duration=1.5)
    if is_guide:
        return "guide"
    strat = (strategy or "auto").lower()
    if x is not None and y is not None and strat in ("auto", "background"):
        if _bg_post_scroll(x, y, direction, amount, hwnd):
            return "bg"
    flag = 0x1000 if direction in ("left", "right") else 0x0800
    delta = 120 if direction in ("up", "right") else -120

    if strat not in ("hardware", "auto"):
        raise UIError("requested background scroll is unavailable; no hardware fallback")
    def _hw():
        if x is not None and y is not None:
            _point_target(x, y, hwnd)
            _place_cursor(x, y)
        for _ in range(max(1, min(amount, 50))):
            if x is not None and y is not None:
                _require_cursor(x, y, hwnd)
            else:
                _ensure_running()
                xy = _get_real_cursor()
                if xy is None:
                    raise UIError("physical pointer location unavailable")
                _point_target(*xy, hwnd)
            _send([_ms(flag, delta)])
            _wait_interruptible(.016)

    _with_real_mouse_restore(_hw)
    return "hw+restore"


# ---------------------------------------------------------------- UI Automation (текстом)

_UIA_PS = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
if(-not ('W.D' -as [type])){Add-Type -Namespace W -Name D -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();'}
$null=[W.D]::SetProcessDPIAware()
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$AE=[System.Windows.Automation.AutomationElement]
$root=$AE::FromHandle([IntPtr]__HWND__)
$types='Button','CheckBox','ComboBox','Edit','Hyperlink','ListItem','MenuItem','RadioButton','TabItem','TreeItem','SplitButton'
$conds=@(foreach($t in $types){New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty,[System.Windows.Automation.ControlType]::$t)})
$cond=New-Object System.Windows.Automation.OrCondition([System.Windows.Automation.Condition[]]$conds)
$cr=New-Object System.Windows.Automation.CacheRequest
foreach($p in @($AE::NameProperty,$AE::ControlTypeProperty,$AE::BoundingRectangleProperty,$AE::IsOffscreenProperty)){$cr.Add($p)}
$cr.TreeScope=[System.Windows.Automation.TreeScope]::Element
$null=$cr.Activate()
try{$all=$root.FindAll([System.Windows.Automation.TreeScope]::Descendants,$cond)}finally{$cr.Pop()}
$n=0
foreach($e in $all){
  $c=$e.Cached
  if($c.IsOffscreen){continue}
  $r=$c.BoundingRectangle
  if($r.IsEmpty -or $r.Width -lt 2 -or $r.Height -lt 2){continue}
  $nm=([string]$c.Name -replace '[\r\n|]+',' ').Trim()
  if($nm.Length -gt 60){$nm=$nm.Substring(0,60)}
  $t=$c.ControlType.ProgrammaticName -replace '^ControlType\.',''
  '{0}|{1}|{2}|{3}' -f $t,[int]($r.X+$r.Width/2),[int]($r.Y+$r.Height/2),$nm
  $n++
  if($n -ge 300){break}
}
"""

_ABBR = {"Button": "btn", "CheckBox": "chk", "ComboBox": "combo", "Edit": "edit", "Hyperlink": "link",
         "ListItem": "item", "MenuItem": "menu", "RadioButton": "radio", "TabItem": "tab",
         "TreeItem": "tree", "SplitButton": "sbtn"}


_PS_WORKER_BOOT = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -Namespace W -Name D -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();'
Add-Type -Namespace NC -Name U -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
[DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint f);
[DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
[DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr h, uint cmd);
[DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
[StructLayout(LayoutKind.Sequential)] public struct RECT { public int L,T,R,B; }
[DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
[DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr h, uint a, out RECT r, uint size);
public static bool Exposed(IntPtr h, int x, int y, int w, int height) {
  RECT r;
  if (GetForegroundWindow()!=h || (DwmGetWindowAttribute(h,9,out r,16)!=0 && !GetWindowRect(h,out r)) || r.L!=x || r.T!=y || r.R!=x+w || r.B!=y+height) return false;
  IntPtr p=h;
  for(int i=0;i<512;i++) {
    p=GetWindow(p,3); if(p==IntPtr.Zero) return true;
    if(IsWindowVisible(p) && (!GetWindowRect(p,out r) || (r.L<x+w && r.R>x && r.T<y+height && r.B>y))) return false;
  }
  return false;
}
'@
$null = [W.D]::SetProcessDPIAware()
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing
$script:OcrReady = $false
$script:OcrEngines = @{}
$script:OcrAsTask = $null
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $script:OcrAsTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    })[0]
    $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType=WindowsRuntime]
    $null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
    $null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
    $script:OcrReady = $true
} catch {}
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $line = $line.Trim()
    if (-not $line) { continue }
    $sep = $line.IndexOf('|')
    if ($sep -lt 1) { continue }
    $reqId = $line.Substring(0, $sep)
    $b64 = $line.Substring($sep + 1)
    try {
        $code = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b64))
        $sb = [scriptblock]::Create($code)
        $items = & $sb
        $outLines = New-Object System.Collections.Generic.List[string]
        foreach ($it in @($items)) {
            if ($null -ne $it) { $outLines.Add($it.ToString()) }
        }
        $outStr = ($outLines -join "`n")
        $payload = @{ id = $reqId; ok = $true; out = $outStr; err = "" } | ConvertTo-Json -Compress
    } catch {
        $msg = $_.Exception.Message
        if (-not $msg) { $msg = ($_ | Out-String).Trim() }
        $payload = @{ id = $reqId; ok = $false; out = ""; err = $msg } | ConvertTo-Json -Compress
    }
    [Console]::Out.WriteLine("__NCODEX_PS_RES__" + $payload)
    [Console]::Out.Flush()
}
"""


class _PSWorker:
    """Постоянный фоновый PowerShell-STA воркер: компилирует Add-Type и UIAutomation 1 раз,
    ускоряя win_look/win_act/paste с ~1.5-2.5с до ~50-150мс. Авто-выгрузка через 5 мин простоя."""

    IDLE_SEC = 300.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._seq = 0
        self._idle_timer: threading.Timer | None = None
        self._stderr: deque[str] = deque(maxlen=40)
        atexit.register(self.close)

    def _cancel_idle(self) -> None:
        t = self._idle_timer
        self._idle_timer = None
        if t is not None:
            t.cancel()

    def _arm_idle(self) -> None:
        self._cancel_idle()
        if self._proc is None or self._proc.poll() is not None:
            return
        t = threading.Timer(self.IDLE_SEC, self._on_idle)
        t.daemon = True
        self._idle_timer = t
        t.start()

    def _on_idle(self) -> None:
        if self._lock.acquire(blocking=False):
            try:
                if self._idle_timer is threading.current_thread():
                    self._idle_timer = None
                    self._close_unlocked()
            finally:
                self._lock.release()

    def _close_unlocked(self) -> None:
        self._cancel_idle()
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        for s in (proc.stdout, proc.stderr):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass

    def close(self) -> None:
        with self._lock:
            self._close_unlocked()

    def _ensure_started_unlocked(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._close_unlocked()
        self._stderr.clear()
        enc = base64.b64encode(_PS_WORKER_BOOT.encode("utf-16-le")).decode("ascii")
        proc = subprocess.Popen(
            ["powershell", "-NoLogo", "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass",
             "-EncodedCommand", enc],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=CREATE_NO_WINDOW,
        )
        self._proc = proc

        def _drain_err() -> None:
            try:
                assert proc.stderr is not None
                for raw in proc.stderr:
                    s = raw.rstrip("\r\n")
                    if s:
                        self._stderr.append(s[:300])
            except Exception:
                pass

        threading.Thread(target=_drain_err, daemon=True, name="ncodex-win-ps-err").start()

    def run(self, script: str, timeout: float = 25, *, retry_safe=True) -> str:
        deadline = time.monotonic() + timeout
        with self._lock:
            self._cancel_idle()
            for attempt in range(2):
                try:
                    self._ensure_started_unlocked()
                    assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
                    self._seq += 1
                    req_id = str(self._seq)
                    b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
                    if getattr(_CTX, "lease", None):
                        _ensure_running()
                        _check_target()
                    if deadline <= time.monotonic():
                        self._arm_idle()
                        raise UIError("UI Automation: timeout before request")
                    self._proc.stdin.write(f"{req_id}|{b64}\n")
                    self._proc.stdin.flush()

                    box: list[dict] = []
                    err: list[Exception] = []
                    proc_ref = self._proc

                    def _reader() -> None:
                        try:
                            assert proc_ref.stdout is not None
                            while True:
                                ln = proc_ref.stdout.readline()
                                if not ln:
                                    tail = " ".join(list(self._stderr)[-4:])
                                    raise RuntimeError(f"PowerShell worker exited ({tail})" if tail else "PowerShell worker exited")
                                ln = ln.rstrip("\r\n")
                                idx = ln.find("__NCODEX_PS_RES__")
                                if idx == -1:
                                    continue
                                raw_json = ln[idx + len("__NCODEX_PS_RES__"):]
                                try:
                                    msg = json.loads(raw_json)
                                except ValueError:
                                    continue
                                if str(msg.get("id")) == req_id:
                                    box.append(msg)
                                    return
                        except Exception as exc:
                            err.append(exc)

                    rt = threading.Thread(target=_reader, daemon=True, name="ncodex-win-ps-rd")
                    rt.start()
                    while rt.is_alive():
                        if getattr(_CTX, "lease", None) and _stopped():
                            self._close_unlocked()
                            raise _TakeoverAborted("desktop action canceled")
                        left = deadline - time.monotonic()
                        if left <= 0:
                            self._close_unlocked()
                            raise UIError("UI Automation: таймаут (слишком большое дерево окна)")
                        rt.join(min(.1, left))
                    if err:
                        raise err[0]
                    if not box:
                        raise RuntimeError("PowerShell worker returned empty response")
                    res = box[0]
                    self._arm_idle()
                    if not res.get("ok"):
                        raise UIError("UI Automation: " + str(res.get("err") or "ошибка")[:240])
                    return str(res.get("out") or "").lstrip("\ufeff")
                except (UIError, _TakeoverAborted):
                    raise
                except Exception as exc:
                    self._close_unlocked()
                    if attempt == 0 and retry_safe and time.monotonic() < deadline:
                        continue
                    raise UIError(f"PowerShell worker ошибка: {exc}")
            raise UIError("PowerShell не ответил")


# LIFO keeps solo workloads on the same warm STA; extra processes start lazily.
_PS_WORKER = _PSWorker()
_PS_POOL = queue.LifoQueue(6)
for _worker in [*(_PSWorker() for _ in range(5)), _PS_WORKER]:
    _PS_POOL.put_nowait(_worker)


def _ps(script: str, timeout: int = 25, *, retry_safe=True) -> str:
    deadline = min(time.monotonic() + timeout, getattr(_CTX, "deadline", float("inf")), getattr(_CTX, "macro_deadline", float("inf")))
    while True:
        if getattr(_CTX, "lease", None):
            _ensure_running()
        left = deadline - time.monotonic()
        if left <= 0:
            raise UIError("timed out waiting for a UI Automation worker")
        try:
            worker = _PS_POOL.get(timeout=min(.1, left))
            break
        except queue.Empty:
            continue
    try:
        return worker.run(script, timeout=max(.01, deadline-time.monotonic()), retry_safe=retry_safe)
    finally:
        _PS_POOL.put_nowait(worker)


def _uia(hwnd) -> list[tuple[str, int, int, str]]:
    out = _ps(_UIA_PS.replace("__HWND__", str(int(hwnd))))
    items, seen = [], set()
    for ln in out.splitlines():
        p = ln.rstrip("\r").split("|", 3)
        if len(p) != 4:
            continue
        try:
            it = (p[0], int(p[1]), int(p[2]), p[3])
        except ValueError:
            continue
        if it not in seen:
            seen.add(it)
            items.append(it)
    return items


def _shot(w: dict) -> tuple[bytes, float]:
    if w["min"] or w["w"] < 2 or w["h"] < 2:
        raise UIError("окно свёрнуто: сначала focus")
    scale = min(1.0, 900 / w["w"])
    nw, nh = max(1, int(w["w"] * scale)), max(1, int(w["h"] * scale))
    fd, path = tempfile.mkstemp(suffix=".jpg", prefix="ncodex_win_")
    os.close(fd)
    script = r"""
$ErrorActionPreference='Stop'
if(-not ('W.D' -as [type])){Add-Type -Namespace W -Name D -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();'}
$null=[W.D]::SetProcessDPIAware()
Add-Type -AssemblyName System.Drawing
$bmp=New-Object System.Drawing.Bitmap(__W__,__H__)
$g=[System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen(__X__,__Y__,0,0,$bmp.Size)
$b2=New-Object System.Drawing.Bitmap($bmp,__NW__,__NH__)
$jpg=[System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders()|Where-Object{$_.MimeType -eq 'image/jpeg'}
$ep=New-Object System.Drawing.Imaging.EncoderParameters(1)
$ep.Param[0]=New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality,[long]60)
$b2.Save('__OUT__',$jpg,$ep)
$b2.Dispose();$g.Dispose();$bmp.Dispose()
"""
    for k, v in (("__W__", w["w"]), ("__H__", w["h"]), ("__X__", w["l"]), ("__Y__", w["t"]),
                 ("__NW__", nw), ("__NH__", nh), ("__OUT__", path)):
        script = script.replace(k, str(v))
    try:
        _ps(script, 20)
        return Path(path).read_bytes(), scale
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _filter(items, find: str | None):
    if not find:
        return items
    f = find.lower()
    return [it for it in items if f in it[3].lower()]


def win_look(args: dict):
    w = _resolve(args.get("window"))
    _check(w)
    try:
        limit = max(1, min(int(args.get("limit") or 60), 200))
    except (TypeError, ValueError):
        raise UIError("limit: нужно число")
    want_image = bool(args.get("image"))
    if want_image and not w["active"]:
        _focus(w["hwnd"])
        w = _resolve(f'{w["hwnd"]:#x}')
    items = _filter(_uia(w["hwnd"]), args.get("find"))
    head = _fmt_win(w)
    lines = [f"{_ABBR.get(t, t.lower())} {x},{y} {name}".rstrip() for t, x, y, name in items[:limit]]
    if len(items) > limit:
        lines.append(f"(+{len(items) - limit} ещё: уточни find= или поднимай limit)")
    if not items:
        lines.append("элементов нет: приложение без UI Automation, смотри image=true")
    text = head + "\n" + "\n".join(lines)
    if not want_image:
        return text
    data, scale = _shot(w)
    text += (f"\nimg: scale={scale:.3f}, экранные x,y = {w['l']},{w['t']} + пиксель/scale")
    return text, [("image/jpeg", data)]


# ---------------------------------------------------------------- действия

def _int(a: dict, key: str, default=None) -> int:
    v = a.get(key, default)
    if v is None:
        raise UIError(f"нужен параметр {key}")
    try:
        return int(v)
    except (TypeError, ValueError):
        raise UIError(f"{key}: нужно число")


def _check_fg() -> None:
    _check(user32.GetForegroundWindow())


def _do(a) -> str:
    if not isinstance(a, dict):
        raise UIError("действие должно быть объектом")
    k = str(a.get("action", "")).lower()
    if k in ("click", "double_click", "triple_click", "right_click", "middle_click"):
        x, y = _int(a, "x"), _int(a, "y")
        button = {"right_click": "right", "middle_click": "middle"}.get(k, str(a.get("button", "left")))
        count = {"double_click": 2, "triple_click": 3}.get(k, _int(a, "count", 1))
        hwnd = _resolve(a.get("window"))["hwnd"] if a.get("window") else None
        if hwnd is None and _ctx_mode() != "guide":
            hwnd = _point_target(x, y, None)
            _CTX.target = (hwnd, _window_pid(hwnd))
            _check_target()
        via = _click(x, y, button, max(1, min(count, 3)), str(a.get("modifiers", "")),
                     label=str(a.get("label") or ""), strategy=str(a.get("strategy") or "auto"), hwnd=hwnd)
        return f"{k} [{via}] {x},{y}"
    if k == "click_el":
        text = str(a.get("text", "")).strip()
        if not text:
            raise UIError("click_el: нужен text (имя элемента из win_look)")
        w = _resolve(a.get("window"))
        _check(w)
        if not w["active"]:
            _focus(w["hwnd"])
        hits = _filter(_uia(w["hwnd"]), text)
        idx = _int(a, "index", 1)
        if not hits:
            raise UIError(f"элемент «{text}» не найден: сделай win_look или кликни по координатам")
        if not 1 <= idx <= len(hits):
            raise UIError(f"index {idx}: найдено только {len(hits)}")
        t, x, y, name = hits[idx - 1]
        _click(x, y, "left", 1, str(a.get("modifiers", "")))
        extra = f" (из {len(hits)})" if len(hits) > 1 else ""
        return f'click_el «{name[:30]}» {x},{y}{extra}'
    if k in ("move", "hover"):
        x, y = _int(a, "x"), _int(a, "y")
        _check_point(x, y)
        _move_cursor(x, y, label=str(a.get("label") or "Наведение"), move_real_cursor=False)
        if k == "hover":
            sec = float(a.get("seconds") or 0.3)
            _wait_interruptible(max(0.0, min(sec, 10.0)))
        return f"{k} {x},{y}"
    if k == "drag":
        x, y, tx, ty = _int(a, "x"), _int(a, "y"), _int(a, "to_x"), _int(a, "to_y")
        if not getattr(_CTX, "target", None) and _ctx_mode() != "guide":
            hwnd = _point_target(x, y, None)
            _CTX.target = (hwnd, _window_pid(hwnd))
            _check_target()
        _drag(x, y, tx, ty)
        return f"drag {x},{y}->{tx},{ty}"
    if k == "scroll":
        d = str(a.get("direction", "down")).lower()
        if d not in ("up", "down", "left", "right"):
            raise UIError("direction: up/down/left/right")
        amount = _int(a, "amount", 3)
        x = _int(a, "x") if a.get("x") is not None else None
        y = _int(a, "y") if a.get("y") is not None else None
        if (x is None) != (y is None):
            raise UIError("scroll: specify both x and y, or neither")
        if not getattr(_CTX, "target", None) and _ctx_mode() != "guide":
            xy = (x,y) if x is not None else _get_real_cursor()
            if xy is None:
                raise UIError("physical pointer location unavailable")
            hwnd = _point_target(*xy, None)
            _CTX.target = (hwnd, _window_pid(hwnd))
            _check_target()
        via = _scroll(x, y, d, amount, strategy=str(a.get("strategy") or "auto"))
        return f"scroll {d} {amount} [{via}]"
    if k == "type":
        text = str(a.get("text", ""))
        if _OVERLAY is not None:
            _OVERLAY.update_hud(f"Ввод текста ({len(text)} симв.)", "Печать…")
        if _ctx_mode() == "guide":
            return f"guide: предложил ввести {len(text)} симв."
        _check_fg()
        if str(a.get("strategy") or "auto").lower()=="hardware":
            _type_hardware(text)
            return f"type {len(text)} симв. [physical keys]"
        _type(text)
        return f"type {len(text)} симв."
    if k == "key":
        spec = str(a.get("keys", "")).strip()
        if not spec:
            raise UIError("key: нужен keys, например 'ctrl+l' или 'Down Return'")
        if _OVERLAY is not None:
            _OVERLAY.update_hud(f"Клавиши: {spec}", spec)
        if _ctx_mode() == "guide":
            return f"guide: предложил нажать {spec}"
        _check_fg()
        _keys(spec, _int(a, "repeat", 1))
        return f"key {spec}"
    if k in ("focus", "maximize", "minimize", "restore", "close"):
        w = _resolve(a.get("window"))
        _check(w)
        h = w["hwnd"]
        if k == "focus":
            ok = _focus(h)
            return f'focus {w["proc"]}' + ("" if ok else " (Windows не отдал фокус)")
        if k == "close":
            user32.PostMessageW(h, 0x0010, 0, 0)           # WM_CLOSE
        else:
            user32.ShowWindow(h, {"maximize": 3, "minimize": 6, "restore": 9}[k])
        return f'{k} {w["proc"]}'
    if k == "wait":
        try:
            sec = float(a.get("seconds", 1))
        except (TypeError, ValueError):
            raise UIError("seconds: нужно число")
        _wait_interruptible(max(0.0, min(sec, 30.0)))
        return f"wait {sec:g}"
    raise UIError(f"неизвестное действие «{k}»")


def _stopped() -> bool:
    lease = getattr(_CTX, "lease", None)
    event = getattr(_CTX, "cancel", None)
    if (lease is not None and lease.cancel.is_set()) or (event is not None and event.is_set()):
        return True
    if STOP_FILE.exists():
        return True
    reason = take_emergency()
    pause = physical_key_down(0x13)
    if reason or pause or bool(user32.GetAsyncKeyState(0x13)&0x8000):
        _owner_takeover(reason or "Pause/Break")
        return True
    if _observed_owner():
        _owner_takeover("external keyboard or mouse activity")
        return True
    ov = _OVERLAY  # The owner's emergency latch does not depend on visual effects.
    if ov is not None and ov.is_aborted():
        return True
    return False


def _preflight_keys(action: dict) -> int:
    spec = action.get("keys")
    if not isinstance(spec, str) or not spec.strip() or len(spec) > 4096:
        raise UIError("key: keys must be a non-empty string of at most 4096 characters")
    repeat = max(1, min(_int(action, "repeat", 1), 50))
    combos = spec.split()
    for combo in combos:
        parts = [part for part in combo.split("+") if part != ""] or ["+"]
        if len(parts) > 8:
            raise UIError("key: at most 8 keys in one chord")
        for part in parts:
            _validate_key_token(part)
    return len(combos) * repeat


def _preflight_batch(acts: list, atomic: bool) -> None:
    # Never begin applying a macro whose later key cannot be parsed or whose
    # action/strategy is unknown. Keep the count of expanded physical taps
    # bounded, even when a caller uses the legacy multi-key/repeat syntax.
    taps = 0
    idle = 0.0
    for i, a in enumerate(acts, 1):
        if not isinstance(a, dict):
            raise UIError(f"action {i}: action must be an object")
        kind = str(a.get("action") or "").lower()
        if kind not in _ACTIONS:
            raise UIError(f"action {i}: unknown desktop action {kind!r}; no input sent")
        if a.get("strategy") is not None and str(a["strategy"]).lower() not in ("auto","uia","background","hardware"):
            raise UIError(f"action {i}: unknown input strategy; no input sent")
        if kind == "key":
            try:
                taps += _preflight_keys(a)
            except UIError as e:
                raise UIError(f"action {i}: {e}; no input sent") from e
            if taps > MAX_KEY_TAPS:
                raise UIError(f"expanded keyboard sequence exceeds {MAX_KEY_TAPS} taps; no input sent")
        if not atomic:
            continue
        if kind not in _ATOMIC_ACTIONS:
            raise UIError(f"atomic_input: action {i} ({kind}) is not a foreground macro action")
        if kind != "wait" and not a.get("window"):
            raise UIError("atomic_input: every input action needs the same explicit window")
        if kind in ("wait","hover"):
            try:
                seconds = float(a.get("seconds", 1 if kind == "wait" else .3))
            except (ValueError, TypeError):
                raise UIError("atomic_input: wait/hover seconds must be a finite number")
            if not math.isfinite(seconds) or seconds < 0:
                raise UIError("atomic_input: wait/hover seconds must be finite and nonnegative")
            idle += seconds
            if idle > MAX_ATOMIC_WAIT:
                raise UIError(f"atomic_input: total wait/hover budget is {MAX_ATOMIC_WAIT:g}s")


def win_act(args: dict) -> str:
    """Admit the WHOLE transaction; multi-window batches never deadlock each other."""
    agent = _agent(args)
    # Fence this request before slow preflight. An owner stop invalidates
    # the scope even if the owner subsequently resumes control.
    scope = _OVERLAY.cursor_scope(agent) if _OVERLAY is not None else nullcontext()
    with scope:
        return _win_act_scoped(args, agent)


def _win_act_scoped(args: dict, agent: str) -> str:
    look_val = args.get("look")
    look_mode = str(args.get("look_mode") or (look_val if isinstance(look_val, str) else "")).strip().lower()
    if look_mode not in ("", "fast", "diff", "full", *_MODES):
        raise UIError("look_mode: fast/diff/full/controls/all/text/ocr")
    acts = args.get("actions")
    if not isinstance(acts, list) or not acts:
        raise UIError("actions: нужен непустой список")
    if len(acts) > MAX_ACTIONS:
        raise UIError(f"не больше {MAX_ACTIONS} действий за вызов")
    atomic = args.get("atomic_input", False)
    if not isinstance(atomic, bool):
        raise UIError("atomic_input must be a boolean")
    if atomic and str(args.get("mode") or "").lower() == "guide":
        raise UIError("atomic_input is for control mode, not guide")
    _preflight_batch(acts, atomic)
    targets, bound, handles = {}, [], set()
    observable = set()
    exclusive = False
    for a in acts:
        signal = args.get("_cursor_cancel")
        if isinstance(signal, threading.Event) and signal.is_set():
            raise UIError("desktop request disconnected")
        if not isinstance(a, dict):
            raise UIError("action must be an object")
        a = dict(a)
        _exact_match(a)  # reject typos before running any part of the transaction
        kind, spec = str(a.get("action", "")).lower(), a.get("window")
        if kind == "wait_for" and str(a.get("state") or "present").lower() not in (
            "present", "absent", "ready", "disabled", "focused"
        ):
            raise UIError("wait_for state: present/absent/ready/disabled/focused")
        a.pop("_wait_target", None)  # caller cannot supply an internal target binding
        if spec and kind == "wait_for" and str(a.get("state") or "present").lower() != "absent":
            observable.add(str(spec))
        if spec and kind not in {"wait", "wait_for"}:
            key = str(spec)
            if key in observable:
                # The earlier wait may be for a window which does not exist yet.
                # Reserve the whole desktop lane and bind only to its observed HWND.
                a.pop("_target_hint", None)
                a["_wait_target"] = key
                exclusive = True
                bound.append(a)
                continue
            if key not in targets:
                w = _resolve(spec)
                _check(w)
                h = int(w["hwnd"])
                pid = _window_pid(h)
                if not pid:
                    raise UIError("target window closed")
                targets[key] = (h, pid)
                handles.add(h)
            a["window"] = hex(targets[key][0])
            a["_target_hint"] = targets[key]
        else:
            a.pop("_target_hint", None)
            if not spec and kind not in {"wait", "wait_for", "clear_overlay", "highlight", "annotate", "arrow", "move", "hover"}:
                # Legacy active-window flow (e.g. open a modal, then type in it).
                # Never allow another batch to redirect this implicit target.
                exclusive = True
        bound.append(a)
    if atomic and len(handles) != 1:
        raise UIError("atomic_input: all input actions must resolve to exactly one explicit HWND")
    old = vars(_CTX).copy()
    signal = args.get("_cursor_cancel")
    _CTX.cancel = signal if isinstance(signal, threading.Event) else None
    try:
        with _SCHED.batch(agent, handles, exclusive=exclusive, stopped=_stopped) as lease:
            _CTX.lease = lease
            _CTX.agent_id = agent
            if atomic:
                # Same-window lease above protects application state;
                # this separate reentrant gate protects foreground
                # focus and physical input across different windows.
                # Never wait for a batch lease while already holding it.
                with _input_gate():
                    _CTX.macro_deadline = time.monotonic() + MAX_ATOMIC_SECONDS
                    return _win_act_batch({**args, "actions": bound})
            return _win_act_batch({**args, "actions": bound})
    except (SchedulingError, ValueError) as e:
        raise UIError(str(e)) from e
    finally:
        vars(_CTX).clear()
        vars(_CTX).update(old)


def _win_act_batch(args: dict) -> str:
    acts = args.get("actions")
    if not isinstance(acts, list) or not acts:
        raise UIError("actions: нужен непустой список")
    if len(acts) > MAX_ACTIONS:
        raise UIError(f"не больше {MAX_ACTIONS} действий за вызов")
    if STOP_FILE.exists():
        raise UIError(f"остановлено: удали файл {STOP_FILE}, чтобы продолжить")
    ov = _ov()
    req_mode = str(args.get("mode") or "").strip().lower() or None
    req_speed = str(args.get("speed") or "").strip().lower() or None
    if ov is not None:
        eff_mode = ov.begin_session(mode=req_mode)
    else:
        if req_mode == "guide":
            raise UIError("guide requires an enabled overlay; no input sent")
        eff_mode = "control"
        req_speed = None
    _CTX.mode = eff_mode
    _CTX.speed = req_speed
    _CTX.observed = {}
    out: list[str] = []
    interrupted = False
    completed = 0
    failed_step = None
    failure = None
    last_pinned = None
    try:
        for i, a in enumerate(acts, 1):
            if _stopped():
                reason = (ov._abort_reason if (ov is not None and ov._abort_reason) else "Pause/Break или STOP_WIN")
                out.append(f"{i}. ПРЕРВАНО ({reason}), остальное не выполнено")
                interrupted = True
                failed_step, failure = i, "cancelled"
                break
            try:
                if args.get("atomic_input"):
                    _ensure_running()
                _CTX.target = a.get("_target_hint")
                if a.get("_wait_target"):
                    pin = _CTX.observed.get(a["_wait_target"])
                    if not pin:
                        raise UIError("window has not been observed since wait_for; input not sent")
                    _CTX.target = pin
                    a = {**a,"window":hex(pin[0])}
                if _CTX.target:
                    _check_target()
                    last_pinned = _CTX.target
                out.append(f"{i}. {_do(a)}")
                completed += 1
                last_pinned = (getattr(_CTX,"target",None) or
                               _CTX.observed.get(str(a.get("window") or "")) or last_pinned)
            except _TakeoverAborted as e:
                out.append(f"{i}. ПРЕРВАНО пользователем ({e}); управление возвращено человеку")
                interrupted = True
                failed_step, failure = i, "cancelled"
                break
            except UIError as e:
                out.append(f"{i}. ОШИБКА: {e}; остальное не выполнено")
                interrupted = True
                failed_step, failure = i, "action_failed"
                break
            # Settle after a mutation only when another observation/action follows.
            # A single read-only/last action should not pay an inter-step delay.
            more = i < len(acts) or bool(args.get("look") or args.get("look_mode"))
            kind = str(a.get("action", "")).lower()
            sync_value = kind == "set_value" and "[uia:set]" in out[-1]
            follows_wait = i < len(acts) and str(acts[i].get("action","")).lower() in ("wait","wait_for")
            # _keys already settles each physical tap. Atomic contiguous key
            # actions share one pinned foreground target and can omit the
            # redundant outer delay without collapsing completion accounting.
            next_key = (args.get("atomic_input") and kind == "key" and i < len(acts)
                        and str(acts[i].get("action", "")).lower() == "key"
                        and a.get("_target_hint") == acts[i].get("_target_hint"))
            if more and not sync_value and not follows_wait and not next_key and kind not in ("wait", "wait_for", "get",
                    "move", "hover", "highlight", "annotate", "arrow", "clear_overlay"):
                eff_spd = req_speed or (ov.mouse_speed if ov is not None else "fast")
                step_pause = 0.015 if eff_spd in ("turbo", "fast", "instant") else 0.045
                time.sleep(step_pause)
    finally:
        _CTX.mode = "control"
        _CTX.speed = None
        if ov is not None:
            ov.end_session(keep_thinking=True)
    _CTX.target = None
    if eff_mode == "guide":
        out.append("mode: guide (только визуальные подсказки, реальные клики и ввод не выполнялись)")
    out.append(_active_line())
    look_val = args.get("look")
    look_mode = str(args.get("look_mode") or (look_val if isinstance(look_val, str) else "")).strip().lower()
    if (look_val or look_mode) and not interrupted and not _stopped():
        try:
            lk_args: dict = {"limit": 40, "agent_id": getattr(_CTX, "agent_id", "default")}
            if all(a.get("window") for a in acts if a.get("action") not in {"wait", "wait_for"}) and last_pinned:
                _CTX.target = last_pinned
                _check_target()
                lk_args["window"] = hex(last_pinned[0])
            if look_mode == "diff":
                lk_args.update({"fast": True, "diff": True})
            elif look_mode in ("fast", ""):
                lk_args["fast"] = True
            elif look_mode == "full":
                lk_args["mode"] = "controls"  # legacy public non-fast controls view
            elif look_mode in _MODES:
                lk_args["mode"] = look_mode
            else:
                raise UIError("look_mode: fast/diff/full/controls/all/text/ocr")
            out.append(win_look(lk_args))
        except UIError as e:
            out.append(f"look: {e}")
            failure = "post_observation_failed"
        except _TakeoverAborted:
            out.append("look: interrupted")
            failure = "post_observation_cancelled"
        finally:
            _CTX.target = None
    elif (look_val or look_mode) and not interrupted:
        failure = "post_observation_cancelled"
        out.append("look: interrupted")
    ok = failure is None
    if not ok:
        # A provider can fail after an external action has already occurred.
        # Never tell a client to replay the packet, even if completed=0.
        out.append(f"completed: {completed}/{len(acts)}; inspect current state before retrying; do not replay this batch")
    return DesktopActionOutput("\n".join(out), {
        "ok": ok, "actions_completed": completed, "actions_total": len(acts),
        **({"failed_step": failed_step, "failure": failure, "retry_safe": False} if not ok else {}),
    })

import re

# ================================================================ v2: содержимое окон, OCR, действия через UIA
# Переопределяет _focus / _uia / win_look / _do. Старые функции остаются как запасной путь.

user32.EnumChildWindows.argtypes = [HWND, WNDENUMPROC, wintypes.LPARAM]
user32.GetClassNameW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
user32.SendMessageTimeoutW.argtypes = [HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT,
                                       wintypes.UINT, ctypes.POINTER(ULONG_PTR)]
user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

_A11Y_CLASSES = ("Chrome_RenderWidgetHostHWND", "Chrome_WidgetWin_0", "Chrome_WidgetWin_1", "MozillaWindowClass")
_WOKEN: dict[tuple, float] = {}
_ABBR2 = dict(_ABBR, Slider="slider", Spinner="spin", Document="doc", Text="text", Image="img",
              DataItem="cell", HeaderItem="hdr", Header="hdr")


def _cls(h) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(h, buf, 256)
    return buf.value


def _wake(hwnd) -> bool:
    """Chromium/Electron/Firefox отдают дерево веб-страницы только после запроса доступности.
    Шлём WM_GETOBJECT (OBJID_CLIENT и UiaRootObjectId). True — окно будили впервые (надо подождать)."""
    key, now = (int(hwnd), _window_pid(hwnd)), time.monotonic()
    with _CACHE_LOCK:
        if now - _WOKEN.get(key, float("-inf")) < 60:
            return False
    hs = [hwnd]

    def cb(h, _lp):
        try:
            if _cls(h) in _A11Y_CLASSES:
                hs.append(h)
        except Exception:  # noqa: BLE001
            pass
        return True
    user32.EnumChildWindows(hwnd, WNDENUMPROC(cb), 0)
    with _CACHE_LOCK:
        if len(_WOKEN) >= 256:
            _WOKEN.pop(next(iter(_WOKEN)))
        _WOKEN[key] = now
    if len(hs) == 1 and _cls(hwnd) not in _A11Y_CLASSES:
        return False
    deadline = min(now + .5, getattr(_CTX, "deadline", float("inf")))
    for h in hs:
        res = ULONG_PTR(0)
        for lp in (-4, -25):
            if getattr(_CTX, "lease", None):
                _ensure_running()
            left = deadline - time.monotonic()
            if left <= 0:
                return True
            user32.SendMessageTimeoutW(h, 0x003D, 0, lp, 0x0002, min(90,max(1,int(left*1000))), ctypes.byref(res))
    return True


def _focus(hwnd) -> bool:
    # One legitimate focus request; never manufacture input to defeat a denied
    # foreground change or fight a user who selected another window.
    _ensure_running()
    _check_target()
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
    if user32.GetForegroundWindow() == hwnd:
        return True
    user32.SetForegroundWindow(hwnd)
    deadline = time.monotonic() + .12
    while user32.GetForegroundWindow() != hwnd and time.monotonic() < deadline:
        _wait_interruptible(.01)
    return user32.GetForegroundWindow() == hwnd


_PS_HEAD = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
if(-not ('W.D' -as [type])){Add-Type -Namespace W -Name D -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();'}
$null=[W.D]::SetProcessDPIAware()
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$AE=[System.Windows.Automation.AutomationElement]
$CT=[System.Windows.Automation.ControlType]
$TSD=[System.Windows.Automation.TreeScope]::Descendants
$root=$AE::FromHandle([IntPtr]__HWND__)
function OrTypes($names){
 $c=@(foreach($t in $names){New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty,$CT::$t)})
 if($c.Count -eq 1){return $c[0]}
 New-Object System.Windows.Automation.OrCondition([System.Windows.Automation.Condition[]]$c)
}
function RestrictCondition($cond,$property,$val){
 if(-not $val){return $cond}
 $p=New-Object System.Windows.Automation.PropertyCondition($property,$val,[System.Windows.Automation.PropertyConditionFlags]::IgnoreCase)
 New-Object System.Windows.Automation.AndCondition([System.Windows.Automation.Condition[]]@($cond,$p))
}
"""

_CTRL_TYPES = ("'Button','CheckBox','ComboBox','Edit','Hyperlink','ListItem','MenuItem','RadioButton','TabItem',"
               "'TreeItem','SplitButton','Slider','Spinner','Document'")
_TEXT_TYPES = "'Text','Image','DataItem','HeaderItem'"

_UIA2_PS = _PS_HEAD + r"""
$types=@(__TYPES__)
$q=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__Q__'))
$aidQ=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__AID__'))
$exact='__EXACT__' -eq '1'
$cond=OrTypes $types
if($exact){
 $cond=RestrictCondition $cond $AE::NameProperty $q
 $cond=RestrictCondition $cond $AE::AutomationIdProperty $aidQ
}
$VP=[System.Windows.Automation.ValuePattern]::ValueProperty
$TS=[System.Windows.Automation.TogglePattern]::ToggleStateProperty
$cr=New-Object System.Windows.Automation.CacheRequest
foreach($p in @($AE::NameProperty,$AE::ControlTypeProperty,$AE::BoundingRectangleProperty,$AE::IsOffscreenProperty,$AE::IsEnabledProperty,$AE::HasKeyboardFocusProperty,$AE::IsTogglePatternAvailableProperty,$AE::AutomationIdProperty,$VP,$TS)){$cr.Add($p)}
$cr.TreeScope=[System.Windows.Automation.TreeScope]::Element
$cr.AutomationElementMode=[System.Windows.Automation.AutomationElementMode]::None
$null=$cr.Activate()
try{$all=$root.FindAll($TSD,$cond)}finally{$cr.Pop()}
$n=0
foreach($e in $all){
 $c=$e.Cached
 if($c.IsOffscreen){continue}
 $r=$c.BoundingRectangle
 if($r.IsEmpty -or $r.Width -lt 2 -or $r.Height -lt 2){continue}
 $t=$c.ControlType.ProgrammaticName -replace '^ControlType\.',''
 $nm=([string]$c.Name -replace '[\r\n|\t]+',' ').Trim()
 $aid=([string]$c.AutomationId -replace '[\r\n|\t]+',' ').Trim()
 if($aidQ -and -not $exact -and -not ($aid -replace '\s+',' ').ToLowerInvariant().Contains($aidQ.ToLowerInvariant())){continue}
 if(($t -eq 'Text' -or $t -eq 'Image') -and $nm -eq '' -and $aid -eq ''){continue}
 $v='';try{$o=$e.GetCachedPropertyValue($VP);if($o -is [string]){$v=($o -replace '[\r\n|\t]+',' ').Trim()}}catch{}
 if($q -and -not $exact -and -not (($nm -replace '\s+',' ').ToLowerInvariant().Contains($q.ToLowerInvariant()) -or ($v -replace '\s+',' ').ToLowerInvariant().Contains($q.ToLowerInvariant()))){continue}
 $s='';try{if($e.GetCachedPropertyValue($AE::IsTogglePatternAvailableProperty) -eq $true){$o=$e.GetCachedPropertyValue($TS);if($o -is [System.Windows.Automation.ToggleState]){$s=[string]$o}}}catch{}
 $f='';if(-not $c.IsEnabled){$f+='d'};if($c.HasKeyboardFocus){$f+='f'}
 '{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}|{8}|{9}' -f $t,[int]$r.X,[int]$r.Y,[int]$r.Width,[int]$r.Height,$f,$s,$v,$aid,$nm
 $n++;if($n -ge __MAX__){break}
}
"""

_TEXT_PS = _PS_HEAD + r"""
$TXP=[System.Windows.Automation.TextPattern]::Pattern
$done=$false
foreach($tn in @('Document','Edit')){
 if($done){break}
 $docs=$root.FindAll($TSD,(New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty,$CT::$tn)))
 foreach($d in $docs){
  $o=$null;if(-not $d.TryGetCurrentPattern($TXP,[ref]$o)){continue}
  'DOC|'+(([string]$d.Current.Name) -replace '[\r\n]+',' ')
  if('__VIS__' -eq '1'){$parts=foreach($rg in $o.GetVisibleRanges()){$rg.GetText(-1)};($parts -join "`n")}else{$o.DocumentRange.GetText(300000)}
  $done=$true;break
 }
}
if(-not $done){
 'DOC|(документа нет: тексты элементов по порядку)'
 $all=$root.FindAll($TSD,(OrTypes @('Text','Edit','Hyperlink','Button','ListItem','DataItem')))
 $n=0;foreach($e in $all){$nm=$e.Current.Name;if($nm){$nm;$n+=$nm.Length;if($n -gt 300000){break}}}
}
"""

_EL_PS = _PS_HEAD + r"""
$q=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__Q__')).ToLower()
$aidQ=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__AID__')).ToLower()
$ctQ=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__CTYPE__')).ToLower()
$val=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__V__'))
$act='__ACT__';$idx=__IDX__
$types=@('Button','CheckBox','ComboBox','Edit','Hyperlink','ListItem','MenuItem','RadioButton','TabItem','TreeItem','SplitButton','Slider','Spinner','Document','Text','Image','DataItem','HeaderItem','List','Tree','Tab','Menu','Group','Custom','Table')
if($ctQ){$types=@($types|Where-Object{$_.ToLowerInvariant() -eq $ctQ})}
if($types.Count -eq 0){'MISS|неизвестный control_type';return}
$cond=OrTypes $types
$exact='__EXACT__' -eq '1'
if($exact){
 $cond=RestrictCondition $cond $AE::NameProperty $q
 $cond=RestrictCondition $cond $AE::AutomationIdProperty $aidQ
}
$cr=New-Object System.Windows.Automation.CacheRequest
foreach($p in @($AE::NameProperty,$AE::ControlTypeProperty,$AE::BoundingRectangleProperty,$AE::IsOffscreenProperty,$AE::AutomationIdProperty)){$cr.Add($p)}
$null=$cr.Activate()
try{$all=$root.FindAll($TSD,$cond)}finally{$cr.Pop()}
$ex=New-Object System.Collections.ArrayList;$part=New-Object System.Collections.ArrayList
foreach($e in $all){
 $ct=($e.Cached.ControlType.ProgrammaticName -replace '^ControlType\.','').ToLower()
 if($ctQ -and $ct -ne $ctQ){continue}
 $aid=([string]$e.Cached.AutomationId -replace '\s+',' ').Trim().ToLower()
 if(-not $exact -and $aidQ -and $aid -ne $aidQ -and -not $aid.Contains($aidQ)){continue}
 $nm=([string]$e.Cached.Name -replace '\s+',' ').Trim().ToLower()
 if($exact){$null=$ex.Add($e);continue}
 if($q){
  if(-not $nm){continue}
  if($nm -eq $q){$null=$ex.Add($e)}elseif($nm.Contains($q)){$null=$part.Add($e)}
 } else {
  if($aidQ -and $aid -eq $aidQ){$null=$ex.Add($e)}else{$null=$part.Add($e)}
 }
}
$hits=@($ex)+@($part)
$hits=@($hits|Where-Object{-not $_.Cached.IsOffscreen})+@($hits|Where-Object{$_.Cached.IsOffscreen})
if($hits.Count -eq 0){'MISS|элемент не найден: посмотри win_look mode=all';return}
if($idx -lt 1 -or $idx -gt $hits.Count){'ERR|index '+$idx+': найдено только '+$hits.Count;return}
$e=$hits[$idx-1];$c=$e.Cached;$r=$c.BoundingRectangle
$t=$c.ControlType.ProgrammaticName -replace '^ControlType\.',''
$nm=([string]$c.Name -replace '[\r\n|]+',' ').Trim()
function P($pat){$o=$null;if($e.TryGetCurrentPattern($pat,[ref]$o)){return $o};return $null}
$IP=[System.Windows.Automation.InvokePattern]::Pattern
$TP=[System.Windows.Automation.TogglePattern]::Pattern
$SP=[System.Windows.Automation.SelectionItemPattern]::Pattern
$XP=[System.Windows.Automation.ExpandCollapsePattern]::Pattern
$VAP=[System.Windows.Automation.ValuePattern]::Pattern
$SIP=[System.Windows.Automation.ScrollItemPattern]::Pattern
$TXP=[System.Windows.Automation.TextPattern]::Pattern
$res='none';$body=$null
try{
 switch($act){
  'invoke'{if($p=P $IP){$p.Invoke();$res='invoke'}elseif($p=P $TP){$p.Toggle();$res='toggle'}elseif($p=P $SP){$p.Select();$res='select'}elseif($p=P $XP){if($p.Current.ExpandCollapseState -eq [System.Windows.Automation.ExpandCollapseState]::Collapsed){$p.Expand()}else{$p.Collapse()};$res='expand/collapse'}}
  'set_value'{$p=P $VAP;if($p -and -not $p.Current.IsReadOnly){$p.SetValue($val);$res='set'}else{$res='focus'}}
  'toggle'{if($p=P $TP){$p.Toggle();$res=[string]$p.Current.ToggleState}}
  'select'{if($p=P $SP){$p.Select();$res='select'}}
  'expand'{if($p=P $XP){$p.Expand();$res='expand'}}
  'collapse'{if($p=P $XP){$p.Collapse();$res='collapse'}}
  'focus_el'{$e.SetFocus();$res='focus'}
  'scroll_to'{if($p=P $SIP){$p.ScrollIntoView();$res='scroll'}}
  'get'{$res='get';if($p=P $TXP){$body=$p.DocumentRange.GetText(20000)}elseif($p=P $VAP){$body=$p.Current.Value}else{$body=$e.Current.Name}}
 }
}catch{'ERR|'+($_.Exception.Message -replace '[\r\n]+',' ');return}
try{$r2=$e.Current.BoundingRectangle;if(-not $r2.IsEmpty){$r=$r2}}catch{}
$cx=0;$cy=0;$cw=0;$ch=0;if(-not $r.IsEmpty){$cx=[int]($r.X+$r.Width/2);$cy=[int]($r.Y+$r.Height/2);$cw=[int]$r.Width;$ch=[int]$r.Height}
'OK|{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}' -f $res,$t,$cx,$cy,$cw,$ch,$hits.Count,$nm
if($body -ne $null){[string]$body}
"""

_CAP_PS = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
if(-not ('NC.U' -as [type])){
Add-Type -Namespace NC -Name U -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
[DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint f);
[DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
[DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr h, uint cmd);
[DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
[StructLayout(LayoutKind.Sequential)] public struct RECT { public int L,T,R,B; }
[DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
[DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr h, uint a, out RECT r, uint size);
public static bool Exposed(IntPtr h, int x, int y, int w, int height) {
  RECT r;
  if (GetForegroundWindow()!=h || (DwmGetWindowAttribute(h,9,out r,16)!=0 && !GetWindowRect(h,out r)) || r.L!=x || r.T!=y || r.R!=x+w || r.B!=y+height) return false;
  IntPtr p=h;
  for(int i=0;i<512;i++) {
    p=GetWindow(p,3); if(p==IntPtr.Zero) return true;
    if(IsWindowVisible(p) && (!GetWindowRect(p,out r) || (r.L<x+w && r.R>x && r.T<y+height && r.B>y))) return false;
  }
  return false;
}
'@
}
$null=[NC.U]::SetProcessDPIAware()
Add-Type -AssemblyName System.Drawing
$W=__W__;$H=__H__
$bmp=New-Object System.Drawing.Bitmap($W,$H)
$g=[System.Drawing.Graphics]::FromImage($bmp)
$hdc=$g.GetHdc();$ok=[NC.U]::PrintWindow([IntPtr]__HWND__,$hdc,2);$g.ReleaseHdc($hdc)
$dark=0
for($i=1;$i -le 24;$i++){$p=$bmp.GetPixel([int]($W*((($i*5)%24)+0.5)/24),[int]($H*($i-0.5)/24));if(($p.R+$p.G+$p.B) -lt 12){$dark++}}
$how='print'
if(-not $ok -or $dark -ge 23){
 try {
  if(-not [NC.U]::Exposed([IntPtr]__HWND__,__X__,__Y__,$W,$H)){throw 'Window covered or not foreground; screen fallback refused'}
  $g.CopyFromScreen(__X__,__Y__,0,0,$bmp.Size)
  if(-not [NC.U]::Exposed([IntPtr]__HWND__,__X__,__Y__,$W,$H)){throw 'Window changed during capture'}
  $how='screen'
 }catch{$g.Dispose();$bmp.Dispose();throw}
}
$g.Dispose()
if(__RW__ -gt 0){$src=$bmp.Clone((New-Object System.Drawing.Rectangle(__RX__,__RY__,__RW__,__RH__)),$bmp.PixelFormat)}else{$src=$bmp}
$sc=[double]__SCALE__
if($sc -ne 1){$nw=[Math]::Max(1,[int]($src.Width*$sc));$nh=[Math]::Max(1,[int]($src.Height*$sc));$dst=New-Object System.Drawing.Bitmap($nw,$nh);$g2=[System.Drawing.Graphics]::FromImage($dst);$g2.InterpolationMode=[System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic;$g2.DrawImage($src,0,0,$nw,$nh);$g2.Dispose()}else{$dst=$src}
'CAP|'+$how
if('__OCR__' -eq '1'){
 if(-not $script:OcrReady){
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  $script:OcrAsTask=([System.WindowsRuntimeSystemExtensions].GetMethods()|Where-Object{$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'})[0]
  $null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
  $null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics,ContentType=WindowsRuntime]
  $null=[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]
  $null=[Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
  $script:OcrEngines=@{}
  $script:OcrReady=$true
 }
 function Aw($op,[Type]$t){$task=$script:OcrAsTask.MakeGenericMethod($t).Invoke($null,@($op));$null=$task.Wait(-1);$task.Result}
 $ms=New-Object System.IO.MemoryStream
 $dst.Save($ms,[System.Drawing.Imaging.ImageFormat]::Png)
 $bytes=$ms.ToArray()
 $sha=[System.Security.Cryptography.SHA256]::Create()
 $hHex=([BitConverter]::ToString($sha.ComputeHash($bytes)) -replace '-','')
 'HASH|'+$hHex
 $sha.Dispose()
 # Reuse results only for identical freshly captured pixels and same OCR config.
 # The cache holds relative coordinates and text, never stale absolute GUI targets.
 $cacheKey='__LANG__'+'|'+$hHex
 if($script:NcOcrKey -eq $cacheKey -and $null -ne $script:NcOcrRows){
  'OCR_CACHE|hit'
  $script:NcOcrRows
 }else{
  $ms.Position=0
  $ras=[System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($ms)
  $sb=$null
  try{
   $dec=Aw ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($ras)) ([Windows.Graphics.Imaging.BitmapDecoder])
   $sb=Aw ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
   $rows=New-Object System.Collections.Generic.List[string]
   foreach($tag in '__LANG__'.Split(',')){
    $eng=$script:OcrEngines[$tag]
    if(-not $eng){try{$eng=[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage((New-Object Windows.Globalization.Language($tag)));if($eng){$script:OcrEngines[$tag]=$eng}}catch{}}
    if(-not $eng){continue}
    $res=Aw ($eng.RecognizeAsync($sb)) ([Windows.Media.Ocr.OcrResult])
    $rows.Add('E|'+$tag)
    foreach($ln in $res.Lines){$rows.Add('L');foreach($wd in $ln.Words){$b=$wd.BoundingRect;$rows.Add(('W|{0}|{1}|{2}|{3}|{4}' -f [int]$b.X,[int]$b.Y,[int]$b.Width,[int]$b.Height,$wd.Text))}}
   }
   if($rows.Count -gt 0 -and $rows.Count -le 12000){
    $script:NcOcrKey=$cacheKey
    $script:NcOcrRows=$rows.ToArray()
   }
   $rows.ToArray()
  }finally{
   if($null -ne $sb){try{$sb.Dispose()}catch{}}
   try{$ras.Dispose()}catch{}
  }
 }
 $ms.Dispose()
}
if('__FMT__' -eq 'jpg'){
 # Preserve compact JPEG dimensions when OCR used an upscaled bitmap.
 $isc=[double]__IMG_SCALE__
 if($isc -ne $sc){
  if($dst -ne $src){$dst.Dispose()}
  $sc=$isc
  if($sc -eq 1){$dst=$src}else{
   $nw=[Math]::Max(1,[int]($src.Width*$sc));$nh=[Math]::Max(1,[int]($src.Height*$sc))
   $dst=New-Object System.Drawing.Bitmap($nw,$nh);$g3=[System.Drawing.Graphics]::FromImage($dst)
   try{$g3.InterpolationMode=[System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic;$g3.DrawImage($src,0,0,$nw,$nh)}finally{$g3.Dispose()}
  }
 }
 if('__GRID__' -eq '1'){
  $gg=[System.Drawing.Graphics]::FromImage($dst)
  $gg.TextRenderingHint=[System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
  $gStep=[Math]::Max(50,[int]__GRID_STEP__)
  $ox=__OX__;$oy=__OY__
  $pen=New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(120,56,189,248),1)
  $pen.DashStyle=[System.Drawing.Drawing2D.DashStyle]::Dot
  $fnt=New-Object System.Drawing.Font('Segoe UI',8,[System.Drawing.FontStyle]::Bold)
  $bgBr=New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(195,10,15,28))
  $fgBr=New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(245,125,211,252))
  $sx0=[int]([Math]::Ceiling($ox/$gStep)*$gStep)
  for($sx=$sx0;$sx -lt ($ox+$dst.Width/$sc);$sx+=$gStep){
   $lx=[float](($sx-$ox)*$sc)
   $gg.DrawLine($pen,$lx,0,$lx,$dst.Height)
   if(($lx+38) -le $dst.Width){$gg.FillRectangle($bgBr,$lx+2,2,34,13);$gg.DrawString([string]$sx,$fnt,$fgBr,$lx+3,1)}
  }
  $sy0=[int]([Math]::Ceiling($oy/$gStep)*$gStep)
  for($sy=$sy0;$sy -lt ($oy+$dst.Height/$sc);$sy+=$gStep){
   $ly=[float](($sy-$oy)*$sc)
   $gg.DrawLine($pen,0,$ly,$dst.Width,$ly)
   if(($ly+16) -le $dst.Height){$gg.FillRectangle($bgBr,2,$ly+2,34,13);$gg.DrawString([string]$sy,$fnt,$fgBr,3,$ly+1)}
  }
  $fgBr.Dispose();$bgBr.Dispose();$fnt.Dispose();$pen.Dispose();$gg.Dispose()
 }
 $jpg=[System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders()|Where-Object{$_.MimeType -eq 'image/jpeg'}
 $ep=New-Object System.Drawing.Imaging.EncoderParameters(1)
 $ep.Param[0]=New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality,[long]70)
 $dst.Save('__OUT__',$jpg,$ep)
}
if($dst -ne $src){$dst.Dispose()}
if($src -ne $bmp){$src.Dispose()}
$bmp.Dispose()
"""


def _b64(s: str) -> str:
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


def _uia2(hwnd, mode: str = "controls", maxn: int = 1500, *,
          text="", automation_id="", control_type="", exact=False) -> list[dict]:
    types = _CTRL_TYPES + ("," + _TEXT_TYPES if mode == "all" else "")
    if not exact:
        text,automation_id = (" ".join(s.split()) for s in (text,automation_id))
    ct = _norm_ctype(control_type)
    if ct:
        known = [t for t in types.split(",") if t.strip("'").lower() == ct]
        if not known:
            return []
        types = known[0]
    fresh = _wake(hwnd)
    if fresh:
        _wait_interruptible(.12)
    script = (_UIA2_PS.replace("__HWND__", str(int(hwnd))).replace("__TYPES__", types)
              .replace("__Q__", _b64(text)).replace("__AID__", _b64(automation_id))
              .replace("__EXACT__", "1" if exact else "0")
              .replace("__MAX__", str(int(maxn))))
    out = _ps(script, 40)
    if fresh and not out.strip():
        # Accessibility initialization can lag on a cold browser. Only retry
        # this read-only lookup when the first result really had no rows.
        _wait_interruptible(.4)
        out = _ps(script, 40)
    items, seen = [], set()
    for ln in out.splitlines():
        p = ln.rstrip("\r").split("|", 9)
        if len(p) != 10:
            continue
        try:
            x, y, w, h = (int(v) for v in p[1:5])
        except ValueError:
            continue
        it = {"t": p[0], "x": x + w // 2, "y": y + h // 2, "w": w, "h": h, "flags": p[5], "state": p[6],
              "value": p[7], "aid": p[8], "name": p[9]}
        key = (it["t"], it["x"], it["y"], it["aid"], it["name"])
        if key in seen:
            continue
        seen.add(key)
        items.append(it)
    if mode == "all":                     # текст-подпись внутри кнопки/ссылки с тем же именем — лишний
        res, ctrl = [], []
        for it in items:
            if it["t"] == "Text":
                if any(c["name"] and it["name"] in c["name"] and abs(c["x"] - it["x"]) <= c["w"] // 2 + 2
                       and abs(c["y"] - it["y"]) <= c["h"] // 2 + 2 for c in ctrl[-8:]):
                    continue
            else:
                ctrl.append(it)
            res.append(it)
        items = res
    return items


def _uia(hwnd) -> list[tuple[str, int, int, str]]:
    return [(i["t"], i["x"], i["y"], i["name"]) for i in _uia2(hwnd)]


def _fmt_item(i: dict, maxname: int = 80) -> str:
    s = f'{_ABBR2.get(i["t"], i["t"].lower())} {i["x"]},{i["y"]}'
    if i["state"]:
        s += {"On": " [x]", "Off": " [ ]"}.get(i["state"], " [-]")
    aid = i.get("aid") or ""
    if aid and len(aid) <= 28:
        s += f" #{aid}"
    if i["name"]:
        s += " " + i["name"][:maxname]
    if i["value"] and i["value"] != i["name"]:
        s += f' ="{i["value"][:80]}"'
    if "d" in i["flags"]:
        s += " (off)"
    if "f" in i["flags"]:
        s += " (focus)"
    return s


def _norm_ctype(ct: str) -> str:
    c = (ct or "").strip().lower()
    if not c:
        return ""
    rev = {v.lower(): k.lower() for k, v in _ABBR2.items()}
    return rev.get(c, c)


def _match(items: list[dict], text: str = "", automation_id: str = "", control_type: str = "",
           *, exact=False) -> list[dict]:
    ct_q = _norm_ctype(control_type)
    aid_q = " ".join((automation_id or "").lower().split())
    q = " ".join((text or "").lower().split())
    pool = items
    if ct_q:
        pool = [i for i in pool if i["t"].lower() == ct_q]
    if exact:
        return [i for i in pool if (not q or " ".join(i["name"].lower().split()) == q)
                and (not aid_q or " ".join((i.get("aid") or "").lower().split()) == aid_q)]
    if aid_q:
        ex_a = [i for i in pool if (i.get("aid") or "").lower() == aid_q]
        part_a = [i for i in pool if i not in ex_a and aid_q in (i.get("aid") or "").lower()]
        pool = ex_a + part_a
    if not q:
        return pool
    ex = [i for i in pool if i["name"].lower() == q]
    part = [i for i in pool if i not in ex and q in i["name"].lower()]
    val = [i for i in pool if i not in ex and i not in part and q in i["value"].lower()]
    return ex + part + val


# ---------------------------------------------------------------- снимок окна и OCR (Windows.Media.Ocr)

_OCR_CACHE: dict[tuple, tuple[float, list[dict]]] = {}


def _cap(w: dict, region=None, fmt: str = "png", ocr: bool = False, scale: float | None = None,
         lang: str = "ru,en-US", grid: bool = False, grid_step: int = 100) -> dict:
    if w["min"] or w["w"] < 2 or w["h"] < 2:
        raise UIError("окно свёрнуто: сначала focus/restore")
    W, H = w["w"], w["h"]
    # PrintWindow allocates a full unscaled BGRA bitmap, even for a crop.
    # Avoid unbounded allocation for pathological/very large windows.
    if W * H > 16_777_216:
        raise UIError("window too large to capture safely; reduce window size")
    rx = ry = rw = rh = 0
    if region:
        try:
            x, y, ww, hh = (int(v) for v in region)
        except (TypeError, ValueError):
            raise UIError("region: [x, y, ширина, высота] в экранных координатах")
        # Intersect both ends in screen coordinates, including negative monitor
        # origins. Clamping only the origin would expose unrequested pixels.
        rx, ry = max(0, x - w["l"]), max(0, y - w["t"])
        rw = min(W, x + ww - w["l"]) - rx
        rh = min(H, y + hh - w["t"]) - ry
        if rw < 4 or rh < 4:
            raise UIError("region вне окна")
    cw, ch = (rw or W), (rh or H)
    if scale is None:
        scale = (2.0 if cw * ch <= 600_000 else 1.0) if ocr else min(1.0, 1000 / cw)
    scale = min(scale, 9500 / max(cw, ch), (16_777_216 / (cw * ch)) ** 0.5)
    if not scale > 0:
        raise UIError("scale must be positive")
    img_scale = min(1.0, 1000 / cw, 9500 / max(cw,ch)) if fmt=="jpg" and ocr else scale
    ox, oy = w["l"] + rx, w["t"] + ry
    gstep = max(50, min(int(grid_step or 100), 400))
    need_file = fmt == "jpg"
    path = ""
    if need_file:
        fd, path = tempfile.mkstemp(suffix=".jpg", prefix="ncodex_win_")
        os.close(fd)
    script = _CAP_PS
    for k, v in (("__W__", W), ("__H__", H), ("__X__", w["l"]), ("__Y__", w["t"]), ("__HWND__", int(w["hwnd"])),
                 ("__RX__", rx), ("__RY__", ry), ("__RW__", rw), ("__RH__", rh), ("__SCALE__", f"{scale:.4f}"),
                 ("__IMG_SCALE__", f"{img_scale:.4f}"),
                 ("__FMT__", fmt), ("__OUT__", path), ("__OCR__", "1" if ocr else "0"), ("__LANG__", lang),
                 ("__GRID__", "1" if grid else "0"), ("__GRID_STEP__", gstep), ("__OX__", ox), ("__OY__", oy)):
        script = script.replace(k, str(v))
    try:
        out = _ps(script, 60)
        data = Path(path).read_bytes() if need_file else None
    finally:
        if need_file and path:
            try:
                os.unlink(path)
            except OSError:
                pass
    how, img_hash, engines, cur, cur_lines = "", "", {}, None, []
    for ln in out.splitlines():
        ln = ln.rstrip("\r")
        if ln.startswith("CAP|"):
            how = ln[4:]
        elif ln.startswith("HASH|"):
            img_hash = ln[5:]
        elif ln.startswith("E|"):
            cur_lines = engines.setdefault(ln[2:], [])
        elif ln == "L":
            cur = []
            cur_lines.append(cur)
        elif ln.startswith("W|") and cur is not None:
            p = ln.split("|", 5)
            try:
                bx, by, bw, bh = (int(v) for v in p[1:5])
            except ValueError:
                continue
            cur.append((p[5], int(ox + bx / scale), int(oy + by / scale), max(1, int(bw / scale)),
                        max(1, int(bh / scale))))
    cache_key = (int(w["hwnd"]), ox, oy, cw, ch, lang, scale, img_hash) if img_hash else None
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _OCR_CACHE.get(cache_key)
    if entry and now - entry[0] <= .8 and not engines:
        lines = entry[1]
    else:
        lines = _merge_ocr(engines)
        if cache_key and lines:
            with _CACHE_LOCK:
                if len(_OCR_CACHE) >= 24:
                    _OCR_CACHE.pop(next(iter(_OCR_CACHE)))
                _OCR_CACHE[cache_key] = (now, lines)
    return {"how": how, "items": lines, "data": data, "scale": img_scale, "ox": ox, "oy": oy, "grid": bool(grid)}


def _line_item(words) -> dict:
    l0 = min(t[1] for t in words)
    t0 = min(t[2] for t in words)
    r0 = max(t[1] + t[3] for t in words)
    b0 = max(t[2] + t[4] for t in words)
    return {"text": " ".join(t[0] for t in words), "x": (l0 + r0) // 2, "y": (t0 + b0) // 2,
            "box": [l0, t0, r0 - l0, b0 - t0], "words": list(words)}


_CYR_DISTINCT = set("бдёжзйлфцчшщъыэюяБДЁЖЗЙЛФЦЧШЩЪЫЭЮЯ")


def _is_cyr(s: str) -> bool:
    return any("\u0400" <= c <= "\u04ff" for c in s)


def _ru_real(text: str) -> bool:
    """Строка из ru-движка — настоящий русский? Английский текст, распознанный ru-движком, даёт
    только «похожие на латиницу» буквы (сап, уои, ог), а в русском тексте есть д, з, л, я, ч..."""
    ws = [w for w in text.split() if _is_cyr(w)]
    if not ws:
        return False
    return sum(1 for w in ws if any(c in _CYR_DISTINCT for c in w)) / len(ws) >= 0.25


def _same_line(a: dict, b: dict) -> bool:
    (ax, ay, aw, ah), (bx, by, bw, bh) = a["box"], b["box"]
    vy = min(ay + ah, by + bh) - max(ay, by)
    vx = min(ax + aw, bx + bw) - max(ax, bx)
    return vy > 0.5 * min(ah, bh) and vx > 0.5 * min(aw, bw)


def _merge_ocr(engines: dict) -> list[dict]:
    """Два движка (ru и en): для каждой строки берём ru, если она похожа на русский, иначе en."""
    sets = {k: [_line_item(ws) for ws in v if ws] for k, v in engines.items()}
    ru = next((v for k, v in sets.items() if k.lower().startswith("ru")), None)
    en = next((v for k, v in sets.items() if not k.lower().startswith("ru")), None)
    if ru is None or en is None:
        out = list(ru or en or [])
    else:
        out, used = [], set()
        for r in ru:
            m = next((i for i, e in enumerate(en) if i not in used and _same_line(r, e)), None)
            if m is None:
                out.append(r)
                continue
            used.add(m)
            out.append(r if _ru_real(r["text"]) else en[m])
        out += [e for i, e in enumerate(en) if i not in used and not any(_same_line(e, o) for o in out)]
    out.sort(key=lambda i: (i["y"], i["x"]))
    return out


def _ocr_text(items: list[dict], limit: int) -> str:
    rows: list[list] = []
    for it in items:
        if rows and abs(rows[-1][0] - it["y"]) <= 7:
            rows[-1][1].append(it)
        else:
            rows.append([it["y"], [it]])
    out, size = [], 0
    for _y, its in rows:
        its.sort(key=lambda i: i["x"])
        ln = "   |   ".join(f"({i['x']},{i['y']}) {i['text']}" for i in its)
        if size + len(ln) > limit:
            out.append(f"[... ещё {len(rows) - len(out)} строк: сузь region=[x,y,w,h] или find=]")
            break
        out.append(ln)
        size += len(ln) + 1
    return "\n".join(out)


def _ocr_find(items: list[dict], query: str, *, exact_match=False) -> list[dict]:
    q = " ".join(query.lower().split())
    if not q:
        return []
    found = []
    for it in items:
        ws = it["words"]
        norm = [t[0].lower() for t in ws]
        spans = []
        for i in range(len(ws)):
            acc = ""
            for j in range(i, len(ws)):
                acc = (acc + " " + norm[j]).strip()
                if q in acc:
                    spans.append((i, j))
                    break
                if len(acc) > len(q) + 40:
                    break
        spans = [s for s in spans if not any(o != s and s[0] <= o[0] and o[1] <= s[1] for o in spans)]
        for i, j in spans:
            found.append(_line_item(ws[i:j + 1]))
    exact = [f for f in found if f["text"].lower() == q]
    return exact if exact_match else exact + [f for f in found if f not in exact]


# ---------------------------------------------------------------- просмотр

_MODES = ("controls", "all", "text", "ocr")


def _doc_text(w: dict, offset: int, max_chars: int, visible: bool) -> str:
    if _wake(w["hwnd"]):
        time.sleep(0.8)
    out = _ps(_TEXT_PS.replace("__HWND__", str(int(w["hwnd"]))).replace("__VIS__", "1" if visible else "0"), 45)
    title, body = "", out
    if out.startswith("DOC|"):
        first, _, body = out.partition("\n")
        title = first[4:].strip()
    body = body.replace("\r\n", "\n").replace("\r", "\n").replace("\ufffc", "")
    body = re.sub(r"\n[ \t]*(?=\n)", "", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    total = len(body)
    chunk = body[offset:offset + max_chars]
    head = f"документ: {title}  ({total} симв., показано {offset}..{offset + len(chunk)})"
    tail = (f"\n[... ещё {total - offset - len(chunk)} симв.: offset={offset + len(chunk)}]"
            if offset + len(chunk) < total else "")
    if not body:
        return head + "\nтекста нет: попробуй mode=ocr"
    return head + "\n" + chunk + tail


_LAST_LOOK = OrderedDict()  # bounded per-agent, per-view baselines


def win_look(args: dict):
    _exact_match(args)
    ov = _ov()
    if ov is not None:
        with ov.cursor_scope(_agent(args)):
            ov.touch_session()
    w = _resolve(args.get("window"))
    _check(w)
    fast = bool(args.get("fast"))
    diff = bool(args.get("diff"))
    aid_filter = str(args.get("automation_id") or "").strip()
    ctype_filter = str(args.get("control_type") or "").strip()
    want_grid = bool(args.get("grid"))
    grid_step = int(args.get("grid_step") or 100)
    mode = str(args.get("mode") or "controls").lower()
    if mode not in _MODES:
        raise UIError("mode: controls / all / text / ocr")
    try:
        default_lim = 40 if fast else (150 if mode == "all" else 60)
        limit = max(1, min(int(args.get("limit") or default_lim), 400))
        offset = max(0, int(args.get("offset") or 0))
        max_chars = max(200, min(int(args.get("max_chars") or 6000), 30000))
    except (TypeError, ValueError):
        raise UIError("limit/offset/max_chars: нужны числа")
    find = str(args.get("find") or "").strip()
    parts = [_fmt_win(w)]
    combined_capture = None
    if mode == "text":
        parts.append(_doc_text(w, offset, max_chars, bool(args.get("visible"))))
    elif mode == "ocr":
        if args.get("image"):
            combined_capture = _cap(w, args.get("region"), fmt="jpg", ocr=True,
                                    grid=want_grid, grid_step=grid_step)
        c = combined_capture or _cap(w, args.get("region"), ocr=True)
        items = c["items"]
        if find:
            hits = _ocr_find(items, find, exact_match=_exact_match(args))
            parts.append("\n".join(f'({h["x"]},{h["y"]}) {h["text"]}' for h in hits[:limit])
                         or f"«{find}» не найдено на снимке")
        else:
            parts.append(_ocr_text(items, max_chars) or "OCR: текста не найдено")
        if c["how"] == "screen":
            parts.append("(снимок с экрана: окно должно быть сверху)")
    else:
        exact = _exact_match(args)
        if find or aid_filter or ctype_filter:
            items = _uia2(w["hwnd"], mode, text=find, automation_id=aid_filter,
                          control_type=ctype_filter, exact=exact)
        else:
            items = _uia2(w["hwnd"], mode)
        if fast and not find and not aid_filter and not ctype_filter:
            items = [i for i in items if "d" not in i["flags"] and (i["name"] or i["value"] or i.get("aid"))]
        if find or aid_filter or ctype_filter:
            items = _match(items, find, automation_id=aid_filter, control_type=ctype_filter, exact=exact)
        max_name = 45 if fast else 80
        lines = [_fmt_item(i, 200 if (i["t"] == "Text" and not fast) else max_name) for i in items[:limit]]
        if len(items) > limit:
            lines.append(f"(+{len(items) - limit} ещё: уточни find= / automation_id= / control_type= или подними limit)")
        hwnd_key = (_agent(args), int(w["hwnd"]), _window_pid(w["hwnd"]), mode, fast, limit)
        with _CACHE_LOCK:
            prev = _LAST_LOOK.get(hwnd_key)
        is_filtered = bool(find or aid_filter or ctype_filter)
        if diff and not is_filtered and prev is not None:
            prev_set = set(prev)
            cur_set = set(lines)
            added = [ln for ln in lines if ln not in prev_set]
            removed = [ln for ln in prev if ln not in cur_set]
            if not added and not removed:
                parts.append(f"diff: без изменений ({len(lines)} элементов)")
            elif len(added) + len(removed) <= max(12, int(len(lines) * 0.7)):
                parts.append(f"diff: +{len(added)} / -{len(removed)} (всего {len(lines)})")
                parts += [f"+ {ln}" for ln in added]
                parts += [f"- {ln}" for ln in removed[:15]]
            else:
                parts.append(f"diff: окно сильно обновилось ({len(lines)} элементов)")
                parts += lines
        else:
            parts += lines
        if not is_filtered:
            with _CACHE_LOCK:
                _LAST_LOOK[hwnd_key] = tuple(lines)
                _LAST_LOOK.move_to_end(hwnd_key)
                if len(_LAST_LOOK) > 128:
                    _LAST_LOOK.popitem(last=False)
        if not items and not is_filtered:
            try:
                if args.get("image"):
                    combined_capture = _cap(w, args.get("region"), fmt="jpg", ocr=True,
                                            grid=want_grid, grid_step=grid_step)
                    c = combined_capture
                else:
                    c = _cap(w, args.get("region"), ocr=True)
                parts.append("UI Automation пусто — текст через OCR:\n" + (_ocr_text(c["items"], max_chars) or "(пусто)"))
            except UIError as e:
                parts.append(f"элементов нет, OCR тоже не вышел: {e}")
        elif not is_filtered and mode == "controls" and _cls(w["hwnd"]).startswith("Chrome_WidgetWin") \
                and not any(i["t"] == "Document" for i in items):
            parts.append("(содержимое страницы не открылось через UIA — повтори через секунду или mode=ocr)")
    text = "\n".join(parts)
    if not args.get("image"):
        return text
    c = combined_capture or _cap(w, args.get("region"), fmt="jpg", grid=want_grid, grid_step=grid_step)
    grid_note = f", grid={grid_step}px (метки в экранных координатах)" if want_grid else ""
    text += (f"\nimg: scale={c['scale']:.3f}, экранные x,y = {c['ox']},{c['oy']} + пиксель/scale{grid_note}")
    return text, [("image/jpeg", c["data"])]


# ---------------------------------------------------------------- действия v2

_EL_ACTIONS = ("invoke", "set_value", "toggle", "select", "expand", "collapse", "focus_el", "scroll_to", "get")
_do_v1 = _do


def _win_for(a: dict, focus: bool) -> dict:
    w = _resolve(a.get("window"))
    _check(w)
    if getattr(_CTX, "lease", None) and not getattr(_CTX, "target", None):
        _CTX.target = (w["hwnd"], _window_pid(w["hwnd"]))
        _check_target()
    if focus and not w["active"]:
        _focus(w["hwnd"])
        w = _resolve(f'{w["hwnd"]:#x}')
    return w


def _el_action(k: str, a: dict) -> str:
    text = " ".join(str(a.get("text", "")).split())
    aid = " ".join(str(a.get("automation_id", "")).split())
    ctype = _norm_ctype(str(a.get("control_type", "")))
    if not text and not aid:
        raise UIError(f"{k}: нужен text или automation_id (из win_look)")
    w = _win_for(a, False)
    if w["min"]:
        raise UIError("target is minimized: restore it explicitly first")
    fresh = _wake(w["hwnd"])
    if fresh:
        _wait_interruptible(.12)
    val = str(a.get("value", ""))
    strat = str(a.get("strategy") or "auto").lower()
    exact = _exact_match(a)
    script = (_EL_PS.replace("__HWND__", str(int(w["hwnd"]))).replace("__Q__", _b64(text if not exact else str(a.get("text") or "")))
              .replace("__AID__", _b64(aid if not exact else str(a.get("automation_id") or ""))).replace("__CTYPE__", _b64(ctype))
              .replace("__EXACT__", "1" if exact else "0")
              .replace("__V__", _b64(val)).replace("__ACT__", k).replace("__IDX__", str(_int(a, "index", 1))))
    lines = []
    pos = None
    for attempt in range(2):
        with _input_gate(shared=k != "focus_el"):
            _ensure_running()
            lines = _ps(script, 45, retry_safe=k == "get").replace("\r", "").split("\n")
        pos = next((n for n, ln in enumerate(lines) if ln.startswith(("OK|", "ERR|", "MISS|"))), None)
        if pos is not None and lines[pos].startswith("OK|"):
            break
        if attempt == 0 and pos is not None and lines[pos].startswith("MISS|"):
            _wait_interruptible(.4 if fresh else .08)
            continue
        break
    if pos is None:
        raise UIError("UI Automation: пустой ответ")
    if lines[pos].startswith("MISS|"):
        raise _ElementNotFound(f"{k} «{text or aid}»: {lines[pos][5:]}")
    if lines[pos].startswith("ERR|"):
        raise UIError(f"{k} «{text or aid}»: {lines[pos][4:]}")
    _ok, res, t, cx, cy, cw, ch, cnt, nm = lines[pos].split("|", 8)
    cx, cy, cw, ch, cnt = int(cx), int(cy), max(0, int(cw)), max(0, int(ch)), int(cnt)
    label = f'«{nm[:30] or aid[:20]}» {_ABBR2.get(t, t.lower())}'
    extra = f" (из {cnt})" if cnt > 1 else ""
    if _OVERLAY is not None and cx and cy:
        _OVERLAY.update_hud(f"UIA {k}: {nm[:28] or aid[:20]}", k)
        if cw > 4 and ch > 4:
            _OVERLAY.add_highlight(cx - cw // 2, cy - ch // 2, cw, ch, label=nm[:28], color="cyan", duration=1.4)
        _move_cursor(cx, cy, label=k, move_real_cursor=False)
        if k in ("invoke", "toggle", "select"):
            _OVERLAY.add_ripple(cx, cy, button="left", count=1)
    if k == "get":
        body = "\n".join(lines[pos + 1:]).strip()
        return f"get {label}{extra}:\n{body[:4000]}"
    if res == "none":
        if k in ("invoke", "toggle", "select") and cx and cy:
            box = (cx - cw // 2, cy - ch // 2, cw, ch) if (cw > 4 and ch > 4) else None
            via = _click(cx, cy, "left", 1, str(a.get("modifiers", "")), label=nm[:30], box=box,
                         strategy=strat, hwnd=w["hwnd"])
            return f"{k} {label} [{via}] {cx},{cy}{extra}"
        raise UIError(f"{k}: элемент {label} этого не поддерживает")
    if res == "focus" and k == "set_value":
        if _ctx_mode() == "guide":
            return f"guide: предложил ввести {len(val)} симв. в {label}"
        if strat not in ("auto", "hardware") or not cx or not cy:
            raise UIError("element does not support safe set_value with this strategy")
        if len(val) > MAX_TYPE:
            raise UIError(f"set_value fallback: limit {MAX_TYPE} characters")
        with _input_gate():
            if not _focus(w["hwnd"]):
                raise UIError("target did not receive focus")
            _click(cx, cy, strategy="hardware", hwnd=w["hwnd"])
            _ensure_running()
            _check_target(foreground=True)
            _combo("ctrl+a")
            _type(val)
        return f"set_value {label} [hw+type] {len(val)} симв.{extra}"
    return f"{k} {label} [uia:{res}] ({cx},{cy}){extra}"


def _click_el2(a: dict) -> str:
    text = str(a.get("text", "")).strip()
    aid = str(a.get("automation_id", "")).strip()
    ctype = str(a.get("control_type", "")).strip()
    if not text and not aid:
        raise UIError("click_el: нужен text или automation_id (из win_look)")
    button = str(a.get("button", "left")).lower()
    count = max(1, min(_int(a, "count", 1), 3))
    mods = str(a.get("modifiers", ""))
    strat = str(a.get("strategy") or "auto").lower()

    # Dual-cursor UIA-first fast path: left single click without modifiers uses UIA Invoke/Toggle/Select (0 mouse steal!)
    if _ctx_mode() != "guide" and button == "left" and count == 1 and not mods and strat in ("auto", "uia"):
        try:
            r = _el_action("invoke", {**a, "strategy": strat})
            return r.replace("invoke ", "click_el ", 1)
        except _ElementNotFound:
            # Only an explicit pre-mutation lookup miss is retryable.
            if strat == "uia":
                raise

    w = _win_for(a, False)
    hits = []
    for attempt in range(2):
        exact = _exact_match(a)
        hits = _match(_uia2(w["hwnd"], "all", text=text, automation_id=aid, control_type=ctype, exact=exact),
                      text, automation_id=aid, control_type=ctype, exact=exact)
        if hits or attempt == 1:
            break
        time.sleep(0.12)
    idx = _int(a, "index", 1)
    if not hits:
        raise UIError(f"элемент «{text or aid}» не найден: win_look mode=all, или click_text (OCR)")
    if not 1 <= idx <= len(hits):
        raise UIError(f"index {idx}: найдено только {len(hits)}")
    h = hits[idx - 1]
    bw, bh = int(h.get("w") or 64), int(h.get("h") or 28)
    box = (int(h["x"] - bw // 2), int(h["y"] - bh // 2), bw, bh)
    via = _click(h["x"], h["y"], button, count, mods, label=(h["name"] or h.get("aid") or "")[:30],
                 box=box, strategy=strat, hwnd=w["hwnd"])
    extra = f" (из {len(hits)})" if len(hits) > 1 else ""
    return f'click_el «{(h["name"] or h.get("aid") or "")[:30]}» [{via}] {h["x"]},{h["y"]}{extra}'


def _click_text(a: dict) -> str:
    text = str(a.get("text", "")).strip()
    if not text:
        raise UIError("click_text: нужен text — надпись на экране")
    w = _win_for(a, False)
    hits = _ocr_find(_cap(w, a.get("region"), ocr=True)["items"], text, exact_match=_exact_match(a))
    after = _resolve(hex(w["hwnd"]))
    if any(w[k] != after[k] for k in ("l", "t", "w", "h")):
        raise UIError("target moved during OCR; inspect again")
    idx = _int(a, "index", 1)
    if not hits:
        raise UIError(f"надпись «{text}» не найдена (OCR); посмотри win_look mode=ocr")
    if not 1 <= idx <= len(hits):
        raise UIError(f"index {idx}: найдено только {len(hits)}")
    h = hits[idx - 1]
    k = str(a.get("button", "left"))
    bw, bh = int(h.get("w") or 72), int(h.get("h") or 24)
    box = (int(h["x"] - bw // 2), int(h["y"] - bh // 2), bw, bh)
    via = _click(h["x"], h["y"], k, max(1, min(_int(a, "count", 1), 3)), str(a.get("modifiers", "")),
                 label=h["text"][:30], box=box, strategy=str(a.get("strategy") or "auto"), hwnd=w["hwnd"])
    extra = f" (из {len(hits)})" if len(hits) > 1 else ""
    return f'click_text «{h["text"][:30]}» [{via}] {h["x"]},{h["y"]}{extra}'


def _overlay_action(k: str, a: dict) -> str:
    if _OVERLAY is None:
        raise UIError("визуальный оверлей недоступен")
    if k == "clear_overlay":
        _OVERLAY.clear_cursor()
        return "clear_overlay ok"
    dur = float(a.get("seconds") or (4.5 if k in ("arrow", "annotate") else 3.5))
    label = str(a.get("label") or a.get("text") or "").strip()
    color = str(a.get("color") or ("emerald" if k in ("arrow", "annotate") else "cyan")).strip().lower()
    if a.get("x") is None or a.get("y") is None:
        q = str(a.get("text") or "").strip()
        if not q:
            raise UIError(f"{k}: укажи x,y или text (имя элемента из win_look)")
        w = _win_for(a, False)
        hits = _match(_uia2(w["hwnd"], "all", text=q, exact=_exact_match(a)), q, exact=_exact_match(a))
        if not hits:
            raise UIError(f"{k}: элемент «{q}» не найден")
        h = hits[max(0, min(_int(a, "index", 1) - 1, len(hits) - 1))]
        tx, ty = int(h["x"]), int(h["y"])
        bw, bh = int(h.get("w") or 80), int(h.get("h") or 32)
        bx, by = tx - bw // 2, ty - bh // 2
        label = str(a.get("label") or h["name"][:36])
    else:
        tx, ty = _int(a, "x"), _int(a, "y")
        bw, bh = int(a.get("w") or 90), int(a.get("h") or 36)
        bx, by = tx - bw // 2, ty - bh // 2
    if k == "highlight":
        _OVERLAY.add_highlight(bx, by, bw, bh, label=label, color=color, duration=dur)
        _move_cursor(tx, ty, label=label or "Подсветка")
        return f"highlight {tx},{ty} {bw}x{bh}"
    fx = int(a["from_x"]) if a.get("from_x") is not None else None
    fy = int(a["from_y"]) if a.get("from_y") is not None else None
    _OVERLAY.add_highlight(bx, by, bw, bh, label="", color=color, duration=dur)
    _OVERLAY.add_arrow(tx, ty, from_x=fx, from_y=fy, label=label, color=color, duration=dur)
    _move_cursor(tx, ty, label=label or "Подсказка")
    return f"{k} -> {tx},{ty} ({label or 'arrow'})"


def _paste(a: dict) -> str:
    text = str(a.get("text", ""))
    if not text:
        raise UIError("paste: нужен text")
    if len(text) > 100_000:
        raise UIError("paste: не больше 100000 символов")
    if _OVERLAY is not None:
        _OVERLAY.update_hud(f"Вставка текста ({len(text)} симв.)", "Вставка…")
    if _ctx_mode() == "guide":
        return f"guide: предложил вставить {len(text)} симв."
    from ncodex_win_clipboard import ClipboardError, paste
    def validate():
        _ensure_running()
        _check_target(foreground=True)
    try:
        restored = paste(text, validate, lambda: _combo("ctrl+v"))
    except ClipboardError as e:
        raise UIError(str(e)) from e
    info = "буфер восстановлен" if restored else "новый буфер пользователя сохранён"
    return f"paste {len(text)} симв. ({info})"


_WAIT_PS = _PS_HEAD + r"""
$q=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__Q__'))
$aid=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__AID__'))
$exact='__EXACT__' -eq '1'
$state='__STATE__'
$cond=OrTypes @(__TYPES__)
if($exact){
 $cond=RestrictCondition $cond $AE::NameProperty $q
 $cond=RestrictCondition $cond $AE::AutomationIdProperty $aid
}
$condition=New-Object System.Windows.Automation.PropertyCondition($AE::IsOffscreenProperty,$false)
$cond=New-Object System.Windows.Automation.AndCondition([System.Windows.Automation.Condition[]]@($cond,$condition))
$cr=New-Object System.Windows.Automation.CacheRequest
$vp=[System.Windows.Automation.ValuePattern]::ValueProperty
foreach($p in @($AE::NameProperty,$AE::AutomationIdProperty,$AE::IsEnabledProperty,$AE::HasKeyboardFocusProperty,$AE::BoundingRectangleProperty,$vp)){$cr.Add($p)}
$cr.AutomationElementMode=[System.Windows.Automation.AutomationElementMode]::None
$null=$cr.Activate()
try{$all=$root.FindAll($TSD,$cond)}finally{$cr.Pop()}
foreach($e in $all){
 $c=$e.Cached
 if($state -eq 'ready' -and -not $c.IsEnabled){continue}
 if($state -eq 'disabled' -and $c.IsEnabled){continue}
 if($state -eq 'focused' -and -not $c.HasKeyboardFocus){continue}
 $r=$c.BoundingRectangle
 if($r.IsEmpty -or $r.Width -lt 2 -or $r.Height -lt 2){continue}
 $name=([string]$c.Name -replace '[\r\n|\t]+',' ').Trim()
 if(-not $exact){
  $id=([string]$c.AutomationId -replace '\s+',' ').Trim().ToLowerInvariant()
  if($aid -and -not $id.Contains($aid)){continue}
  if($q -and -not ( ($name -replace '\s+',' ').ToLowerInvariant().Contains($q) )){
   $v=$e.GetCachedPropertyValue($vp)
   if(-not ($v -is [string]) -or -not ($v -replace '\s+',' ').ToLowerInvariant().Contains($q)){continue}
  }
 }
 'MATCH|{0}|{1}|{2}' -f [int]($r.X+$r.Width/2),[int]($r.Y+$r.Height/2),$name
 return
}
'MISS|'
"""


def _wait_probe(hwnd, text, aid, ctype, state, exact):
    types = _CTRL_TYPES + "," + _TEXT_TYPES
    if ctype:
        chosen = [t for t in types.split(",") if t.strip("'").lower() == ctype]
        if not chosen:
            raise UIError(f"wait_for: unknown control_type {ctype}")
        types = chosen[0]
    script = (_WAIT_PS.replace("__HWND__",str(int(hwnd))).replace("__TYPES__",types)
              .replace("__EXACT__","1" if exact else "0").replace("__STATE__",state)
              .replace("__Q__",_b64(text)).replace("__AID__",_b64(aid)))
    result = _ps(script, 20).strip()
    for ln in result.splitlines():
        if ln.startswith("MATCH|"):
            _,x,y,name = ln.split("|", 3)
            return (int(x),int(y),name)
        if ln == "MISS|":
            return None
    raise UIError("wait_for: provider did not return a valid observation")


def _wait_for(a: dict) -> str:
    """Wait for a real, freshly observed condition; never resubmit mutations."""
    win_spec = a.get("window")
    exact = _exact_match(a)
    text, aid = str(a.get("text") or ""), str(a.get("automation_id") or "")
    if not exact:
        text, aid = (" ".join(s.lower().split()) for s in (text, aid))
    ctype = _norm_ctype(str(a.get("control_type") or ""))
    state = str(a.get("state") or "present").lower()
    if state not in ("present", "absent", "ready", "disabled", "focused"):
        raise UIError("wait_for state: present/absent/ready/disabled/focused")
    is_element = bool(text or aid or ctype)
    if not win_spec and not is_element:
        raise UIError("wait_for: укажи window и/или text/automation_id")
    if not is_element and state not in ("present", "absent", "focused"):
        raise UIError("wait_for: ready/disabled needs an element selector")
    try:
        timeout = float(a.get("seconds", a.get("timeout", 5.0)))
        if not float("-inf") < timeout < float("inf"):
            raise ValueError()
        timeout = max(.2,min(timeout,20.0))
    except (TypeError, ValueError):
        raise UIError("wait_for: seconds должен быть числом 0.2..20")
    if _OVERLAY is not None:
        lbl = f"{win_spec or ''} {text or aid or ctype}".strip()
        _OVERLAY.update_hud(f"Ожидание: {lbl[:40]}", "Жду…")
    t0 = time.monotonic()
    deadline = min(t0 + timeout, getattr(_CTX,"deadline",float("inf")))
    old_deadline, old_target = getattr(_CTX,"deadline",float("inf")),getattr(_CTX,"target",None)
    _CTX.deadline = deadline
    if win_spec and getattr(_CTX,"observed",None) is not None:
        _CTX.observed.pop(str(win_spec),None)
    delay = .035
    last_error = ""
    try:
        while time.monotonic() < deadline:
            _ensure_running()
            try:
                w = _resolve(win_spec)
            except _WindowNotFound:
                if state == "absent":
                    return f"wait_for ok ({time.monotonic()-t0:.2f}s): окно отсутствует"
            else:
                _check(w)  # Blocklist denial must never count as an absent element.
                _CTX.target = (w["hwnd"],_window_pid(w["hwnd"]))
                _check_target()
                if not is_element:
                    if state == "present" or (state == "focused" and w["active"]):
                        if win_spec and getattr(_CTX,"observed",None) is not None:
                            _CTX.observed[str(win_spec)] = _CTX.target
                        return f'wait_for ok ({time.monotonic()-t0:.2f}s): окно {w["proc"]} "{w["title"][:40]}"'
                elif not w["min"]:
                    _wake(w["hwnd"])
                    try:
                        hit = _wait_probe(w["hwnd"],text,aid,ctype,"present" if state=="absent" else state,exact)
                        last_error = ""
                    except UIError as e:
                        # A failed provider observation is not proof of absence.
                        last_error = str(e)
                    else:
                        if time.monotonic() <= deadline:
                            if state=="absent" and hit is None:
                                return f"wait_for ok ({time.monotonic()-t0:.2f}s): элемент отсутствует"
                            if hit is not None and state!="absent":
                                if win_spec and getattr(_CTX,"observed",None) is not None:
                                    _CTX.observed[str(win_spec)] = _CTX.target
                                x,y,name = hit
                                return f"wait_for ok ({time.monotonic()-t0:.2f}s): «{name[:30]}» {x},{y} [{state}]"
            _CTX.target = old_target
            remaining = deadline-time.monotonic()
            if remaining > 0:
                _wait_interruptible(min(delay, remaining))
            delay = min(.25, delay*1.5)
    finally:
        _CTX.deadline, _CTX.target = old_deadline,old_target
    detail = f"; последняя ошибка: {last_error[:100]}" if last_error else ""
    raise UIError(f"wait_for timeout ({timeout:g}s): {win_spec or ''} {text or aid or ctype} [{state}]{detail}".strip())


def _do(a) -> str:
    if not isinstance(a, dict):
        raise UIError("действие должно быть объектом")
    k = str(a.get("action", "")).lower()
    if k == "wait_for":
        return _wait_for(a)
    if k in ("highlight", "arrow", "annotate", "clear_overlay"):
        if _ov() is None:
            raise UIError(f"неизвестное действие «{k}»")
        return _overlay_action(k, a)
    window_ops = {"focus", "maximize", "minimize", "restore", "close"}
    guide = _ctx_mode() == "guide"
    if guide and (k in window_ops or (k in _EL_ACTIONS and k != "get")):
        label = f"{k}: {str(a.get('text') or a.get('window') or '')[:48]}"
        if _ov() is not None:
            _OVERLAY.update_hud(label, "Подсказка")
        return f"guide: {label} (без ввода)"
    if k in _EL_ACTIONS:
        return _el_action(k, a)
    if k == "click_el":
        return _click_el2(a)
    if k == "click_text":
        return _click_text(a)
    if k in window_ops or k in ("type", "key", "paste"):
        if guide:
            return _paste(a) if k == "paste" else _do_v1(a)
        with _input_gate():
            prev = getattr(_CTX, "target", None)
            try:
                w = _win_for(a, False)
                if prev is None:
                    _CTX.target = (w["hwnd"], _window_pid(w["hwnd"]))
                _check_target()
                _ensure_running()
                if k in window_ops:
                    return _do_v1({**a, "window": hex(w["hwnd"])})
                if a.get("window") and not w["active"] and not _focus(w["hwnd"]):
                    raise UIError("Windows did not grant target keyboard focus")
                _check_target(foreground=True)
                return _paste(a) if k == "paste" else _do_v1(a)
            finally:
                _CTX.target = prev
    return _do_v1(a)
