"""ncodex_overlay: thin IPC bridge to native Rust Skydive Overlay (ncodex-overlay.exe).

Provides:
- Zero-GIL native 60-144 fps rendering via app/bin/ncodex-overlay.exe
  (3 click-through layered windows, GPU-composited border glow, dirty-rect canvas)
- Sticky reference-counted sessions ("thinking" idle state instead of flickering hide/show)
- Dual-cursor support (virtual AI cursor moves freely without touching real mouse)
- Global 2xEsc / Pause takeover + drag-only physical mouse jerk detection
- Clean stdin-EOF lifecycle (zero orphan processes) + lightweight Python fallback
"""
from __future__ import annotations

import atexit
import ctypes
import json
import math
import os
import subprocess
import threading
import time
from collections import deque
from ctypes import wintypes
from pathlib import Path
from typing import Any

if os.name != "nt":
    raise ImportError("ncodex_overlay работает только в Windows")

__all__ = [
    "OVERLAY",
    "OverlayManager",
    "TakeoverAborted",
]


class TakeoverAborted(Exception):
    """Raised when the user reclaims control (2×Esc, Pause/Break, or drag jerk)."""


user32 = ctypes.WinDLL("user32", use_last_error=True)
winmm = ctypes.WinDLL("winmm")

try:
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
    if not user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wintypes.BOOL
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int

CREATE_NO_WINDOW = 0x08000000
VK_ESCAPE = 0x1B
VK_PAUSE = 0x13
SM_CXSCREEN = 0
SM_CYSCREEN = 1

_EXE_PATH = Path(__file__).resolve().parent / "bin" / "ncodex-overlay.exe"


class _RustOverlayClient:
    """Manages the native ncodex-overlay.exe process over stdin/stdout JSONL pipes."""

    def __init__(self, on_event) -> None:
        self._on_event = on_event
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._ready = threading.Event()
        self._last_spawn_fail = 0.0
        self.ready_info: dict[str, Any] = {}

    @property
    def exe_exists(self) -> bool:
        return _EXE_PATH.is_file()

    def is_alive(self) -> bool:
        p = self._proc
        return p is not None and p.poll() is None

    def ensure_started(self, timeout: float = 2.0) -> bool:
        if not self.exe_exists:
            return False
        with self._lock:
            if self.is_alive():
                return True
            if time.monotonic() - self._last_spawn_fail < 2.0:
                return False
            self._close_locked()
            self._ready.clear()
            try:
                proc = subprocess.Popen(
                    [str(_EXE_PATH)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=CREATE_NO_WINDOW,
                )
            except OSError:
                self._last_spawn_fail = time.monotonic()
                return False
            self._proc = proc
            t = threading.Thread(
                target=self._read_loop,
                args=(proc,),
                name="ncodex-overlay-ipc",
                daemon=True,
            )
            self._reader = t
            t.start()
        if not self._ready.wait(timeout=timeout):
            return self.is_alive()
        return self.is_alive()

    def _read_loop(self, proc: subprocess.Popen[str]) -> None:
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("event") == "ready":
                    self.ready_info = ev
                    self._ready.set()
                try:
                    self._on_event(ev)
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            self._ready.set()

    def send(self, payload: dict[str, Any]) -> bool:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or proc.stdin is None:
                return False
            try:
                proc.stdin.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
                proc.stdin.flush()
                return True
            except (OSError, ValueError):
                return False

    def _close_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                try:
                    proc.stdin.write('{"cmd":"quit"}\n')
                    proc.stdin.flush()
                except Exception:
                    pass
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            self._close_locked()


class _PyFallbackState:
    """Minimal headless state fallback if ncodex-overlay.exe is absent."""

    def __init__(self) -> None:
        self.cursor_pos: tuple[float, float] = (0.0, 0.0)
        self.highlights = 0
        self.arrows = 0
        self.trail: deque[tuple[float, float, float]] = deque(maxlen=16)


class OverlayManager:
    """Thread-safe controller for Skydive Overlay 2.0 (Rust Native + sticky sessions)."""

    SPEED_PROFILES = {
        "instant": (0.0, 0.0, 0),
        "turbo": (0.045, 0.115, 14),
        "fast": (0.085, 0.20, 20),
        "normal": (0.16, 0.34, 30),
        "smooth": (0.26, 0.50, 42),
    }

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._client = _RustOverlayClient(self._handle_rust_event)
        self._fb = _PyFallbackState()

        # Config
        self.enabled: bool = True
        self.default_mode: str = "control"
        self.mouse_speed: str = "fast"
        self.takeover_guard: bool = True
        self.idle_timeout_sec: float = 15.0

        # Session state (ref-counted & sticky!)
        self._session_depth: int = 0
        self._active: bool = False
        self._state: str = "hidden"  # hidden | active | thinking | aborted
        self._mode: str = "control"
        self._hud_text: str = ""
        self._hud_sub: str = ""
        self._cursor_label: str = ""
        self._cursor_pos: tuple[float, float] | None = None
        self._last_activity: float = 0.0

        # Takeover / Abort state
        self._aborted: bool = False
        self._abort_reason: str = ""
        self._last_esc_down: bool = False
        self._last_esc_ts: float = 0.0
        self._drag_guard_active: bool = False
        self._drag_expected: tuple[int, int] | None = None

        # Telemetry from Rust
        self._backend: str = "rust" if self._client.exe_exists else "python"
        self._window_ready: bool = False
        self._wda_ok: bool = False
        self._refresh_hz: int = 60
        self._monitor: list[int] = [0, 0, 1920, 1080]
        self._fps: float = 0.0
        self._last_render_ms: float = 0.0
        self._demo_running: bool = False
        self._highlights_cnt: int = 0
        self._arrows_cnt: int = 0

        atexit.register(self.shutdown)

    # ── Rust IPC ──

    def _handle_rust_event(self, ev: dict[str, Any]) -> None:
        kind = ev.get("event")
        with self._lock:
            if kind == "ready":
                self._backend = "rust"
                self._window_ready = True
                self._wda_ok = bool(ev.get("wda_ok", False))
                self._refresh_hz = int(ev.get("refresh_hz") or 60)
                if isinstance(ev.get("monitor"), list):
                    self._monitor = ev["monitor"]
            elif kind == "abort":
                reason = str(ev.get("reason") or "перехват пользователем")
                self._aborted = True
                self._abort_reason = reason
                self._state = "aborted"
                self._active = False
                self._drag_guard_active = False
                self._drag_expected = None
                self._hud_text = f"Управление перехвачено ({reason})"
                self._hud_sub = "Действия ИИ мгновенно остановлены"
            elif kind == "stats":
                self._state = str(ev.get("state") or self._state)
                self._fps = float(ev.get("fps") or 0.0)
                self._last_render_ms = float(ev.get("frame_ms") or 0.0)
                self._refresh_hz = int(ev.get("refresh_hz") or self._refresh_hz)
                if isinstance(ev.get("monitor"), list):
                    self._monitor = ev["monitor"]
                self._demo_running = bool(ev.get("demo_running", False))
                if self._state == "hidden":
                    self._active = False
                    self._highlights_cnt = 0
                    self._arrows_cnt = 0

    def _ensure_backend(self, force_start: bool = False) -> bool:
        if not self.enabled and not force_start:
            return False
        if not self._client.exe_exists:
            self._backend = "python"
            return False
        if self._client.is_alive():
            self._backend = "rust"
            return True
        ok = self._client.ensure_started(timeout=2.0)
        if ok:
            self._backend = "rust"
            self._sync_config_to_rust()
            return True
        self._backend = "python"
        return False

    def _sync_config_to_rust(self) -> None:
        self._client.send({
            "cmd": "config",
            "enabled": self.enabled,
            "mode": self.default_mode,
            "speed": self.mouse_speed,
            "takeover_guard": self.takeover_guard,
            "idle_timeout_sec": self.idle_timeout_sec,
        })

    def _send(self, payload: dict[str, Any], force_start: bool = False) -> bool:
        if not self._ensure_backend(force_start=force_start):
            return False
        return self._client.send(payload)

    def shutdown(self) -> None:
        self._client.close()
        with self._lock:
            self._window_ready = False
            self._state = "hidden"
            self._active = False
            self._session_depth = 0

    # ── Configuration & Status ──

    def configure(
        self,
        *,
        enabled: bool | None = None,
        mode: str | None = None,
        speed: str | None = None,
        takeover_guard: bool | None = None,
        idle_timeout_sec: float | None = None,
    ) -> None:
        with self._lock:
            if enabled is not None:
                self.enabled = bool(enabled)
            if mode in ("control", "guide"):
                self.default_mode = mode
            if speed in self.SPEED_PROFILES:
                self.mouse_speed = speed
            if takeover_guard is not None:
                self.takeover_guard = bool(takeover_guard)
            if idle_timeout_sec is not None:
                try:
                    self.idle_timeout_sec = max(3.0, min(120.0, float(idle_timeout_sec)))
                except (TypeError, ValueError):
                    pass
            if not self.enabled:
                self._state = "hidden"
                self._active = False
                self._session_depth = 0
                self._highlights_cnt = 0
                self._arrows_cnt = 0
                self._demo_running = False
                self._window_ready = False
                self._fps = 0.0
                self._last_render_ms = 0.0
        if not self.enabled:
            self._client.close()
        elif self._client.is_alive():
            self._sync_config_to_rust()

    def status(self, request_stats: bool = False) -> dict[str, Any]:
        if request_stats and self._client.is_alive():
            self._client.send({"cmd": "stats"})
        with self._lock:
            # Update local sticky timeout estimate if Rust hasn't sent stats yet
            if self._state == "thinking" and (time.monotonic() - self._last_activity) >= self.idle_timeout_sec:
                self._state = "hidden"
                self._active = False
            return {
                "enabled": self.enabled,
                "mode": self.default_mode,
                "mouse_speed": self.mouse_speed,
                "takeover_guard": self.takeover_guard,
                "idle_timeout_sec": self.idle_timeout_sec,
                "backend": self._backend,
                "state": self._state,
                "active": self._active,
                "window_ready": self._window_ready or (self._backend == "python" and self.enabled),
                "wda_ok": self._wda_ok,
                "refresh_hz": self._refresh_hz,
                "monitor": list(self._monitor),
                "fps": round(self._fps, 1),
                "aborted": self._aborted,
                "abort_reason": self._abort_reason,
                "last_render_ms": round(self._last_render_ms, 2),
                "highlights": self._highlights_cnt,
                "arrows": self._arrows_cnt,
                "demo_running": self._demo_running,
            }

    # ── Sticky Session Lifecycle ──

    def begin_session(self, mode: str | None = None, label: str = "", sub: str | None = None) -> str:
        if not self.enabled:
            return "control"
        eff_mode = mode if mode in ("control", "guide") else self.default_mode
        with self._lock:
            was_alive = self._state in ("active", "thinking")
            self._session_depth += 1
            self._active = True
            self._mode = eff_mode
            self._state = "active"
            self._aborted = False
            self._abort_reason = ""
            self._last_esc_ts = 0.0
            self._last_esc_down = bool(user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
            self._last_activity = time.monotonic()
            if label:
                self._hud_text = label[:72]
            elif not was_alive:
                self._hud_text = "Ncodex управляет ПК" if eff_mode == "control" else "Ncodex показывает подсказки"
            if sub is not None:
                self._hud_sub = sub[:72]
            elif not was_alive:
                self._hud_sub = "2×Esc или Pause — стоп" if eff_mode == "control" else "Режим подсказок · без кликов"
            if not was_alive:
                pt = _POINT()
                if user32.GetCursorPos(ctypes.byref(pt)):
                    self._cursor_pos = (float(pt.x), float(pt.y))
        if self.enabled:
            payload: dict[str, Any] = {"cmd": "session_begin", "mode": eff_mode}
            if label:
                payload["label"] = label[:72]
            if sub is not None:
                payload["sub"] = sub[:72]
            self._send(payload)
        return eff_mode

    def touch_session(self) -> None:
        with self._lock:
            if self._state in ("active", "thinking"):
                self._last_activity = time.monotonic()
                alive = True
            else:
                alive = False
        if alive and self._client.is_alive():
            self._client.send({"cmd": "session_touch"})

    def update_hud(self, text: str, cursor_label: str = "", sub: str = "") -> None:
        with self._lock:
            if text:
                self._hud_text = text[:72]
            if cursor_label:
                self._cursor_label = cursor_label[:34]
            if sub:
                self._hud_sub = sub[:72]
            self._last_activity = time.monotonic()
            if self._state == "thinking":
                self._state = "active"
        if self.enabled:
            payload: dict[str, Any] = {"cmd": "hud"}
            if text:
                payload["text"] = text[:72]
            if cursor_label:
                payload["cursor_label"] = cursor_label[:34]
            if sub:
                payload["sub"] = sub[:72]
            self._send(payload)

    def end_session(self, keep_cursor_sec: float = 0.65, keep_thinking: bool = True) -> None:
        _ = keep_cursor_sec  # kept for backwards compatibility
        action = None
        with self._lock:
            if self._session_depth > 0:
                self._session_depth -= 1
            if self._session_depth > 0:
                return
            self._active = False
            self._drag_guard_active = False
            self._drag_expected = None
            if self._aborted:
                self._state = "aborted"
                return
            self._last_activity = time.monotonic()
            if keep_thinking and self.enabled:
                self._state = "thinking"
                self._hud_text = "ИИ думает…"
                self._hud_sub = "Ожидание следующего шага · 2×Esc — стоп"
                action = "thinking"
            else:
                self._state = "hidden"
                action = "end"
        if action == "thinking":
            self._send({"cmd": "session_thinking", "label": "ИИ думает…"})
        elif action == "end" and self._client.is_alive():
            self._client.send({"cmd": "session_end"})

    def clear_all(self) -> None:
        with self._lock:
            self._session_depth = 0
            self._active = False
            self._state = "hidden"
            self._aborted = False
            self._abort_reason = ""
            self._drag_guard_active = False
            self._drag_expected = None
            self._highlights_cnt = 0
            self._arrows_cnt = 0
            self._demo_running = False
            self._fb.trail.clear()
        if self._client.is_alive():
            self._client.send({"cmd": "clear"})

    # ── Safety Takeover Checks ──

    def set_drag_guard(self, active: bool, expected: tuple[int, int] | None = None) -> None:
        with self._lock:
            self._drag_guard_active = bool(active)
            self._drag_expected = (int(expected[0]), int(expected[1])) if (active and expected) else None
        if self._client.is_alive():
            payload: dict[str, Any] = {"cmd": "drag_guard", "active": bool(active)}
            if active and expected is not None:
                payload["expected_x"] = int(expected[0])
                payload["expected_y"] = int(expected[1])
            self._client.send(payload)

    def poll_escape_key(self) -> bool:
        if not self.takeover_guard:
            return self._aborted
        if bool(user32.GetAsyncKeyState(VK_PAUSE) & 0x8000):
            self.trigger_abort("Pause/Break")
            return True
        esc_now = bool(user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
        with self._lock:
            if esc_now and not self._last_esc_down:
                now = time.monotonic()
                if self._last_esc_ts and (now - self._last_esc_ts) <= 0.50:
                    self._last_esc_ts = 0.0
                    self._last_esc_down = True
                    self._trigger_abort_locked("2×Esc")
                    return True
                self._last_esc_ts = now
            self._last_esc_down = esc_now
            return self._aborted

    def check_mouse_jerk(self, threshold_px: float = 72.0) -> bool:
        """Detects physical mouse grab strictly during active hardware drag."""
        if not self.takeover_guard:
            return False
        with self._lock:
            if not self._drag_guard_active or self._drag_expected is None:
                return self._aborted
            ex, ey = self._drag_expected
        pt = _POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return False
        if math.hypot(pt.x - ex, pt.y - ey) > threshold_px:
            self.trigger_abort("перехват мышью")
            return True
        return False

    def check_abort(self) -> None:
        if self.poll_escape_key() or self.check_mouse_jerk():
            raise TakeoverAborted(self._abort_reason or "перехват пользователем")
        with self._lock:
            if self._aborted:
                raise TakeoverAborted(self._abort_reason or "перехват пользователем")

    def is_aborted(self) -> bool:
        self.poll_escape_key()
        with self._lock:
            return self._aborted

    def trigger_abort(self, reason: str = "перехват пользователем") -> None:
        with self._lock:
            self._trigger_abort_locked(reason)
        if self._client.is_alive():
            self._client.send({"cmd": "abort", "reason": reason})

    def _trigger_abort_locked(self, reason: str) -> None:
        self._aborted = True
        self._abort_reason = reason
        self._state = "aborted"
        self._active = False
        self._drag_guard_active = False
        self._drag_expected = None
        self._hud_text = f"Управление перехвачено ({reason})"
        self._hud_sub = "Действия ИИ мгновенно остановлены"

    # ── Dual-Cursor Smooth Move & Visual Primitives ──

    def smooth_move_to(
        self,
        tx: int,
        ty: int,
        *,
        label: str = "",
        speed: str | None = None,
        move_real_cursor: bool = False,
        drag_step_cb=None,
        straight: bool = False,
        instant: bool = False,
    ) -> None:
        """Glides the virtual AI cursor inside Rust (non-blocking) or moves physical mouse for drags."""
        eff_speed = speed if speed in self.SPEED_PROFILES else self.mouse_speed
        with self._lock:
            sx, sy = self._cursor_pos if self._cursor_pos is not None else (float(tx), float(ty))
            if label:
                self._cursor_label = label[:34]
            self._cursor_pos = (float(tx), float(ty))
            self._last_activity = time.monotonic()

        # Fast path: virtual AI cursor only (real user mouse untouched!)
        if not move_real_cursor:
            if self.enabled:
                self._send({
                    "cmd": "move",
                    "x": int(tx),
                    "y": int(ty),
                    "label": label[:34] if label else None,
                    "speed": eff_speed,
                    "straight": bool(straight),
                    "instant": bool(instant),
                })
            return

        # Hardware drag path: move real cursor with timeBeginPeriod(1) & drag jerk guard
        min_dur, max_dur, max_steps = self.SPEED_PROFILES[eff_speed]
        pt = _POINT()
        if user32.GetCursorPos(ctypes.byref(pt)):
            sx, sy = float(pt.x), float(pt.y)
        dist = math.hypot(tx - sx, ty - sy)
        if instant or max_steps <= 0 or dist < 4.0:
            user32.SetCursorPos(int(tx), int(ty))
            if self.enabled:
                self._send({"cmd": "move", "x": int(tx), "y": int(ty), "instant": True, "label": label[:34] if label else None})
            return

        ratio = min(1.0, dist / 1400.0)
        duration = min_dur + (max_dur - min_dur) * (ratio ** 0.65)
        steps = max(8, min(max_steps, int(duration * 75)))
        dx, dy = tx - sx, ty - sy
        if straight:
            c1x, c1y = sx + dx * 0.33, sy + dy * 0.33
            c2x, c2y = sx + dx * 0.67, sy + dy * 0.67
        else:
            nx, ny = -dy / dist, dx / dist
            arc = min(50.0, dist * 0.11) * (1.0 if ((int(tx + sy) % 2) == 0) else -1.0)
            c1x = sx + dx * 0.30 + nx * arc * 0.75
            c1y = sy + dy * 0.30 + ny * arc * 0.75
            c2x = sx + dx * 0.72 + nx * arc * 0.35
            c2y = sy + dy * 0.72 + ny * arc * 0.35

        self.set_drag_guard(True, (int(sx), int(sy)))
        winmm.timeBeginPeriod(1)
        prev_expected = (int(sx), int(sy))
        prev_prev = prev_expected
        jerk_hits = 0
        t0 = time.perf_counter()
        try:
            for i in range(1, steps + 1):
                if self.poll_escape_key():
                    raise TakeoverAborted(self._abort_reason or "перехват пользователем")
                if self.takeover_guard and i >= 2:
                    cur = _POINT()
                    if user32.GetCursorPos(ctypes.byref(cur)):
                        d1 = math.hypot(cur.x - prev_expected[0], cur.y - prev_expected[1])
                        d2 = math.hypot(cur.x - prev_prev[0], cur.y - prev_prev[1])
                        if min(d1, d2) > 72.0:
                            jerk_hits += 1
                            if jerk_hits >= 2:
                                self.trigger_abort("перехват мышью")
                                raise TakeoverAborted("перехват мышью")
                        else:
                            jerk_hits = 0
                u = i / steps
                t = 1.0 - ((1.0 - u) ** 3.2)
                mt = 1.0 - t
                cx = (mt ** 3) * sx + 3 * (mt ** 2) * t * c1x + 3 * mt * (t ** 2) * c2x + (t ** 3) * tx
                cy = (mt ** 3) * sy + 3 * (mt ** 2) * t * c1y + 3 * mt * (t ** 2) * c2y + (t ** 3) * ty
                ix, iy = int(round(cx)), int(round(cy))
                prev_prev = prev_expected
                user32.SetCursorPos(ix, iy)
                prev_expected = (ix, iy)
                self.set_drag_guard(True, (ix, iy))
                if drag_step_cb is not None:
                    drag_step_cb(ix, iy)
                if self.enabled and (i == steps or i % 2 == 0):
                    self._send({"cmd": "move", "x": ix, "y": iy, "instant": True, "label": label[:34] if label else None})
                rem = (t0 + duration * u) - time.perf_counter()
                if rem > 0.001:
                    time.sleep(rem)
            user32.SetCursorPos(int(tx), int(ty))
            if self.enabled:
                self._send({"cmd": "move", "x": int(tx), "y": int(ty), "instant": True})
        finally:
            self.set_drag_guard(False)
            winmm.timeEndPeriod(1)

    def add_ripple(self, x: int, y: int, button: str = "left", count: int = 1) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._cursor_pos = (float(x), float(y))
            self._last_activity = time.monotonic()
        self._send({
            "cmd": "ripple",
            "x": int(x),
            "y": int(y),
            "button": button,
            "count": max(1, min(int(count), 3)),
        })

    def add_highlight(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        *,
        label: str = "",
        color: str = "cyan",
        duration: float = 1.8,
    ) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._highlights_cnt = min(14, self._highlights_cnt + 1)
            self._last_activity = time.monotonic()
        self._send({
            "cmd": "highlight",
            "x": int(x),
            "y": int(y),
            "w": max(16, int(w)),
            "h": max(16, int(h)),
            "label": label[:48],
            "color": color,
            "duration": max(0.3, min(float(duration), 30.0)),
        })

    def add_arrow(
        self,
        to_x: int,
        to_y: int,
        *,
        from_x: int | None = None,
        from_y: int | None = None,
        label: str = "",
        color: str = "emerald",
        duration: float = 4.5,
    ) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._arrows_cnt = min(10, self._arrows_cnt + 1)
            self._last_activity = time.monotonic()
        payload: dict[str, Any] = {
            "cmd": "arrow",
            "to_x": int(to_x),
            "to_y": int(to_y),
            "label": label[:56],
            "color": color,
            "duration": max(0.5, min(float(duration), 30.0)),
        }
        if from_x is not None and from_y is not None:
            payload["from_x"] = int(from_x)
            payload["from_y"] = int(from_y)
        self._send(payload)

    def add_badge(self, x: int, y: int, text: str, color: str = "indigo", duration: float = 1.5) -> None:
        if not self.enabled or not text:
            return
        with self._lock:
            self._last_activity = time.monotonic()
        self._send({
            "cmd": "badge",
            "x": int(x),
            "y": int(y),
            "text": text[:52],
            "color": color,
            "duration": max(0.4, min(float(duration), 15.0)),
        })

    def run_demo_async(self) -> bool:
        if not self.enabled:
            return False
        with self._lock:
            if self._demo_running:
                return False
            self._demo_running = True
        ok = self._send({"cmd": "demo"}, force_start=False)
        if ok:
            # Request a quick telemetry pulse so UI shows live FPS immediately
            threading.Timer(0.45, lambda: self._client.send({"cmd": "stats"}) if self._client.is_alive() else None).start()
            return True
        with self._lock:
            self._demo_running = False
        return False


OVERLAY = OverlayManager()
