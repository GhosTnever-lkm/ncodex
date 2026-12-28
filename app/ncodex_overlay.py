"""ncodex_overlay: thin IPC bridge to native Rust Skydive Overlay (ncodex-overlay.exe).

Provides:
- Zero-GIL native 60-144 fps rendering via app/bin/ncodex-overlay.exe
  (3 click-through layered windows, GPU-composited border glow, dirty-rect canvas)
- Sticky reference-counted sessions ("thinking" idle state instead of flickering hide/show)
- Six isolated virtual pointers; physical mouse input is arbitrated by the caller
- Global 2xEsc / Pause takeover + drag-only physical mouse jerk detection
- Clean stdin-EOF lifecycle (zero orphan processes) + lightweight Python fallback
"""
from __future__ import annotations

import atexit
import contextlib
import contextvars
import re
from dataclasses import dataclass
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

if os.name != "nt":
    raise ImportError("ncodex_overlay работает только в Windows")

__all__ = [
    "OVERLAY",
    "OverlayManager",
    "TakeoverAborted",
    "OverlayCapacityError",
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


def _native_child_env():
    """Process-private provenance marker; do not mutate parent env or log it."""
    env = os.environ.copy()
    env.pop("NCODEX_NATIVE_INPUT_TAG", None)
    try:
        from ncodex_win_input import INPUT_TAG
        if isinstance(INPUT_TAG, int) and 0 < INPUT_TAG < 1 << (ctypes.sizeof(ctypes.c_size_t)*8):
            env["NCODEX_NATIVE_INPUT_TAG"] = str(INPUT_TAG)
    except ImportError:
        # Older deployments keep the conservative all-input/native fallback.
        pass
    return env

VK_ESCAPE = 0x1B
VK_PAUSE = 0x13
SM_CXSCREEN = 0
SM_CYSCREEN = 1

_EXE_PATH = Path(__file__).resolve().parent / "bin" / "ncodex-overlay.exe"



_DEFAULT = "default"
_MAX_CURSORS = 6
_AGENT_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z")
_TRANSIENT = frozenset(("session_touch", "stats", "ping", "ripple", "highlight", "arrow", "badge"))
_REPLACEABLE = frozenset(("move", "hud", "session_touch", "stats"))
_EFFECTS = frozenset(("ripple", "highlight", "arrow", "badge", "demo"))
_QUEUE_LIMIT = 128


class OverlayCapacityError(RuntimeError):
    """All six cursor lanes belong to active desktop calls."""


def _identity(value):
    if value is None:
        return _DEFAULT
    if not isinstance(value, str) or not _AGENT_ID.fullmatch(value):
        raise ValueError("agent_id must be 1..64 ASCII letters/digits or . _ : -")
    return value


@dataclass(eq=False)
class _Scope:
    agent_id: str
    epoch: int
    revoked: bool = False


@dataclass
class _Lane:
    agent_id: str
    slot: int
    touched: float
    depth: int = 0
    mode: str = "control"
    state: str = "hidden"
    position: tuple[int, int] | None = None
    hud: str = ""
    sub: str = ""
    label: str = ""
    highlights: int = 0
    arrows: int = 0
    last_touch_sent: float = -float("inf")
    hud_dirty: bool = True


class _Mailbox:
    """Bounded visual FIFO with O(1) same-lane coalescing and barriers.

    Stored dictionaries are private to the queue. Pending tails can be updated
    in place until popped. Other lanes are independent; a click/lifecycle
    transition or a global command fences earlier updates. Stats is a barrier
    too (a later request may need to observe intervening visual commands).
    """
    def __init__(self, limit=_QUEUE_LIMIT):
        self.items = deque()
        self.limit = limit
        self.dropped = 0
        self.coalesced = 0
        self.resyncs = 0
        self.resync = False
        self.owner_resume = False
        self.fence = 0
        self.peak_depth = 0
        self._tails = {}

    def _remember(self, item):
        owner = item.get("agent_id")
        if owner is None:
            self._tails.clear()
        else:
            self._tails.pop(None, None)
        self._tails[owner] = item

    def _remove_tail(self, item):
        owner = item.get("agent_id")
        if self._tails.get(owner) is item:
            self._tails.pop(owner)

    def _discard(self):
        self.items.clear()
        self._tails.clear()
        self.fence += 1

    def reset(self):
        self._discard()
        self.resync = self.owner_resume = False

    def put(self, item):
        cmd = item["cmd"]
        owner = item.get("agent_id")
        if cmd == "resume":
            self.owner_resume = True
        if cmd == "abort" or (cmd == "clear" and owner is None):
            self.reset()
        elif cmd in _REPLACEABLE:
            prev = self._tails.get(owner)
            if prev is not None and prev["cmd"] == cmd:
                if cmd == "move" and not item.get("label") and prev.get("label"):
                    item["label"] = prev["label"]
                prev.clear()
                prev.update(item)
                self.coalesced += 1
                return
        if len(self.items) >= self.limit:
            for i, prev in enumerate(self.items):
                if prev["cmd"] in _TRANSIENT:
                    self._remove_tail(prev)
                    del self.items[i]
                    self.dropped += 1
                    break
            else:
                if cmd in _TRANSIENT:
                    self.dropped += 1
                    return
                self.dropped += len(self.items)
                self._discard()
                self.resync = True
        self.items.append(item)
        self._remember(item)
        self.peak_depth = max(self.peak_depth, len(self.items))

    def take(self, n=32):
        batch = []
        for _ in range(min(n, len(self.items))):
            item = self.items.popleft()
            self._remove_tail(item)
            batch.append(item)
        return batch

    def install(self, state):
        slots = {p.get("agent_id"):p.get("slot") for p in state if p["cmd"] == "session_begin"}
        # Keep only effects in the current incarnation of a lane (release and
        # recreate of the same identity can occur during renderer startup).
        effects = []
        for item in self.items:
            owner = item.get("agent_id")
            cmd = item["cmd"]
            if cmd in ("session_end", "clear", "disconnect"):
                effects = [p for p in effects if p.get("agent_id") != owner]
            elif cmd in _EFFECTS and (cmd == "demo" or
                   owner in slots and item.get("slot") == slots[owner]):
                effects.append(item)
        if self.owner_resume and not any(p["cmd"] == "abort" for p in state):
            # A full queue must not lose an explicit owner acknowledgement.
            state = [{"cmd": "resume"}] + state
        self._discard()
        for item in (state + effects)[:self.limit]:
            self.items.append(item)
            self._remember(item)
        self.peak_depth = max(self.peak_depth, len(self.items))
        self.resync = False
        self.resyncs += 1


class _RustOverlayClient:
    """One persistent render subprocess; a bounded asynchronous writer per generation.

    Only its writer touches stdin. Stalled JSONL or startup never holds a desktop
    worker. A new rendering process starts from a snapshot, not obsolete clicks.
    """
    def __init__(self, on_event, command=None, *, heartbeat_interval=2.0, stall_timeout=2.5):
        self._command = tuple(command) if command else (str(_EXE_PATH),)
        self._on_event = on_event
        self._cv = threading.Condition()
        self._box = _Mailbox()
        self._proc = None
        self._worker = None
        self._maintenance = None
        self._stop = None
        self._generation = 0
        self._ready = threading.Event()
        self._next_start = 0.0
        self.ready_info = {}
        self.restarts = 0
        self.last_error = ""
        self._heartbeat_interval = max(.02, float(heartbeat_interval))
        self._stall_timeout = max(.1, float(stall_timeout))
        self._write_started = 0.0
        self._watchdog_restarts = 0
        self._last_watchdog_reason = ""
        self._messages_written = self._batches_written = 0
        self._max_write_ms = self._last_write_ms = 0.0
        self._heartbeats = 0
        self._spawn_at = 0.0
        self._ready_ms = 0.0
        self._ping_at = 0.0

    @property
    def exe_exists(self):
        return Path(self._command[0]).is_file()

    @property
    def generation(self):
        with self._cv:
            return self._generation

    def is_alive(self):
        with self._cv:
            return self._worker is not None and self._worker.is_alive()

    def ensure_started(self, timeout=2.0):
        # timeout bounds the handshake on the writer, not the request thread.
        with self._cv:
            if self._worker is not None and self._worker.is_alive():
                return True
            if time.monotonic() < self._next_start:
                return False
            if not self.exe_exists:
                self._next_start = time.monotonic() + 2.0
                return False
            self._generation += 1
            gen = self._generation
            self._ready.clear()
            self.ready_info = {}
            stop = self._stop = threading.Event()
            self._worker = threading.Thread(target=self._run, args=(gen, max(.2, timeout), stop),
                                            name="ncodex-overlay-writer", daemon=True)
            try:
                self._worker.start()
            except RuntimeError as exc:
                self.last_error = str(exc)[:200]
                if self._worker is not None and not self._worker.is_alive():
                    self._worker = None
                    stop.set()
                return self._worker is not None
            return True

    def wait_ready(self, timeout=2.0):
        """For diagnostics/tests only: wait off the input path for native startup."""
        return self._ready.wait(timeout) and bool(self.ready_info)

    def send(self, payload):
        with self._cv:
            if self._worker is None:
                return False
            was_idle = not self._box.items and not self._box.resync
            self._box.put(dict(payload))
            if was_idle or payload["cmd"] == "abort":
                self._cv.notify()
            return True

    def restore(self, state):
        with self._cv:
            self._box.install(state)
            self._cv.notify()

    def metrics(self):
        with self._cv:
            return {"queue_depth": len(self._box.items), "queue_limit": self._box.limit,
                    "dropped_visuals": self._box.dropped, "coalesced": self._box.coalesced,
                    "restarts": self.restarts, "last_error": self.last_error,
                    "peak_depth": self._box.peak_depth, "resyncs": self._box.resyncs,
                    "wire_messages": self._messages_written, "wire_batches": self._batches_written,
                    "last_write_ms": round(self._last_write_ms, 3),
                    "max_write_ms": round(self._max_write_ms, 3),
                    "watchdog_restarts": self._watchdog_restarts,
                    "watchdog_reason": self._last_watchdog_reason,
                    "heartbeats": self._heartbeats, "ready_ms": round(self._ready_ms,3)}

    def _event(self, gen, ev):
        self._on_event(dict(ev, _generation=gen))

    def _read(self, proc, gen, ready, done):
        try:
            for line in proc.stdout:
                try:
                    ev = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if not isinstance(ev, dict):
                    continue
                with self._cv:
                    if self._generation != gen or self._proc is not proc:
                        break
                    if ev.get("event") == "ready":
                        self.ready_info = dict(ev)
                        self._ready_ms = (time.perf_counter() - self._spawn_at) * 1000
                    elif ev.get("event") == "pong":
                        self._ping_at = 0.0
                self._event(gen, dict(ev, _process_token=id(proc)))
                if ev.get("event") == "ready":
                    ready.set()
                    with self._cv:
                        if self._generation == gen and self._proc is proc:
                            self._ready.set()
        except (ValueError, OSError):
            pass
        finally:
            done.set()
            ready.set()
            with self._cv:
                self._cv.notify_all()

    @staticmethod
    def _terminate(proc):
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=.5)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=.5)
            except (OSError, subprocess.TimeoutExpired):
                pass

    @property
    def process_token(self):
        with self._cv:
            return id(self._proc) if self._proc is not None else None

    def _maintain(self, gen, stop):
        """Independent health thread: a stalled OS write must not strand lanes."""
        tick = min(1.0, self._heartbeat_interval, self._stall_timeout / 3)
        heartbeat_at = time.perf_counter() + self._heartbeat_interval
        while not stop.wait(tick):
            now = time.perf_counter()
            victim = None
            with self._cv:
                if gen != self._generation or self._worker is None:
                    return
                proc = self._proc
                is_ready = bool(self.ready_info)
                stalled = (self._write_started and now - self._write_started >= self._stall_timeout)
                silent = (self._ping_at and now - self._ping_at >= self._stall_timeout)
                if proc is not None and (stalled or silent):
                    victim = proc
                    self._watchdog_restarts += 1
                    self._write_started = self._ping_at = 0.0
                    self._last_watchdog_reason = "stalled pipe" if stalled else "ping timeout"
            if victim is not None:
                # Do not hold the producer mutex while terminating a child.
                self._terminate(victim)
                continue
            if is_ready and now >= heartbeat_at:
                heartbeat_at = now + self._heartbeat_interval
                try:
                    self._event(gen, {"event":"heartbeat"})
                    with self._cv:
                        if gen != self._generation:
                            return
                        self._heartbeats += 1
                        if self.ready_info.get("health_ping") and not self._ping_at and not any(
                                p["cmd"] == "ping" for p in self._box.items):
                            self._box.put({"cmd":"ping"})
                            self._cv.notify()
                except (ValueError, TypeError, RuntimeError) as exc:
                    with self._cv:
                        self.last_error = str(exc)[:200]

    def _run(self, gen, timeout, stop):
        # One immediate recovery after an unexpected crash. Further retries use
        # backoff on subsequent activity instead of continuously spawning windows.
        encoder = json.JSONEncoder(ensure_ascii=False, separators=(",",":"))
        try:
            for attempt in range(2):
                proc = None
                ready, done = threading.Event(), threading.Event()
                try:
                    with self._cv:
                        if gen != self._generation:
                            return
                    self._spawn_at = time.perf_counter()
                    proc = subprocess.Popen(self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                            errors="replace", bufsize=65536, creationflags=CREATE_NO_WINDOW,
                                            env=_native_child_env())
                    with self._cv:
                        if gen != self._generation:
                            return
                        self._proc = proc
                        self._ready.clear()
                        self.ready_info = {}
                        self._write_started = self._ping_at = 0.0
                        if attempt:
                            self.restarts += 1
                    threading.Thread(target=self._read, args=(proc, gen, ready, done),
                                     name="ncodex-overlay-events", daemon=True).start()
                    if not ready.wait(timeout) or done.is_set():
                        raise OSError("overlay handshake timed out or exited")
                    v2 = int(self.ready_info.get("protocol_version") or self.ready_info.get("protocol") or 1) >= 2
                    # Start diagnostics after readiness, off the first control call.
                    with self._cv:
                        if gen != self._generation:
                            return
                        if self._maintenance is None or not self._maintenance.is_alive():
                            self._maintenance = threading.Thread(target=self._maintain,args=(gen,stop),
                                name="ncodex-overlay-health", daemon=True)
                            self._maintenance.start()
                    while True:
                        with self._cv:
                            while (gen == self._generation and not done.is_set()
                                   and not self._box.items and not self._box.resync):
                                self._cv.wait()
                            if gen != self._generation:
                                return
                            if done.is_set():
                                raise OSError("overlay event stream closed")
                            reset = self._box.resync
                            items = [] if reset else self._box.take()
                            fence = self._box.fence
                        if reset:
                            self._event(gen, {"event": "resync"})
                            continue
                        # A v1 native renderer supports exactly the unnamed legacy
                        # cursor; never alias multiple named identities into it.
                        wire = []
                        for msg in items:
                            if not v2 and "agent_id" in msg:
                                if msg["agent_id"] != _DEFAULT:
                                    continue
                                msg = {k: v for k, v in msg.items() if k not in ("agent_id", "slot")}
                            if not v2 and msg["cmd"] == "resume":
                                continue
                            wire.append(encoder.encode(msg) + "\n")
                        if wire:
                            data = "".join(wire)
                            with self._cv:
                                # A global clear/abort after this batch was dequeued
                                # invalidates unsent stale commands, including resume.
                                if gen != self._generation:
                                    return
                                if fence != self._box.fence:
                                    continue
                                self._write_started = started = time.perf_counter()
                                if any(p["cmd"] == "ping" for p in items):
                                    self._ping_at = started
                            proc.stdin.write(data)
                            proc.stdin.flush()
                            write_ms = (time.perf_counter()-started)*1000
                            with self._cv:
                                if gen != self._generation:
                                    return
                                self._write_started = 0.0
                                if fence == self._box.fence and any(p["cmd"] == "resume" for p in items):
                                    self._box.owner_resume = False
                                self._messages_written += len(wire)
                                self._batches_written += 1
                                self._last_write_ms = write_ms
                                self._max_write_ms = max(self._max_write_ms, write_ms)
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    with self._cv:
                        if gen != self._generation:
                            return
                        self.last_error = str(exc)[:200]
                finally:
                    with self._cv:
                        current = gen == self._generation
                        if self._proc is proc:
                            self._proc = None
                            self.ready_info = {}
                            self._ready.clear()
                            self._write_started = self._ping_at = 0.0
                    self._terminate(proc)
                    if proc:
                        for stream in (proc.stdin, proc.stdout):
                            if stream:
                                try:
                                    stream.close()
                                except (OSError, ValueError):
                                    pass
                    if current:
                        self._event(gen, {"event": "offline"})
        finally:
            stop.set()
            with self._cv:
                if gen == self._generation:
                    self._worker = self._maintenance = self._stop = None
                    self._next_start = time.monotonic() + 2.0
                    self._box.reset()
                    self._cv.notify_all()

    def close(self):
        with self._cv:
            proc, worker = self._proc, self._worker
            maintenance, stop = self._maintenance, self._stop
            if stop is not None:
                stop.set()
            self._maintenance = self._stop = None
            self._write_started = self._ping_at = 0.0
            self._generation += 1
            self._proc = self._worker = None
            self.ready_info = {}
            self._ready.clear()
            self._box.reset()
            self._cv.notify_all()
        # Kill before closing a pipe: stdin.close() can otherwise deadlock with
        # a writer blocked in Windows WriteFile on a non-reading child.
        self._terminate(proc)
        if worker and worker is not threading.current_thread():
            worker.join(timeout=1.5)
        if maintenance and maintenance is not threading.current_thread():
            maintenance.join(timeout=.25)



class OverlayManager:
    """Six independent logical pointers, one shared renderer and global takeover."""

    SPEED_PROFILES = {
        "instant": (0.0, 0.0, 0),
        "turbo": (0.045, 0.115, 14),
        "fast": (0.085, 0.20, 20),
        "normal": (0.16, 0.34, 30),
        "smooth": (0.26, 0.50, 42),
    }

    def __init__(self, *, client_factory=None, clock=None):
        self._lock = threading.RLock()
        self._clock = clock or time.monotonic
        self._scope = contextvars.ContextVar("ncodex_overlay_cursor", default=None)
        self._scopes = set()
        self._lanes = {}
        self._epoch = 0
        self._client = (client_factory or _RustOverlayClient)(self._handle_rust_event)
        self.enabled = True
        self.default_mode = "control"
        self.mouse_speed = "fast"
        self.takeover_guard = True
        self.idle_timeout_sec = 15.0
        self._aborted = False
        self._abort_reason = ""
        self._last_esc_down = False
        self._last_esc_ts = 0.
        self._drag_owner = None
        self._drag_expected = None
        self._window_ready = False
        self._wda_ok = False
        self._refresh_hz = 60
        self._monitor = [0, 0, 1920, 1080]
        self._fps = 0.
        self._last_render_ms = 0.
        self._demo_running = False
        self._protocol = 0
        self._rejects = 0
        self._native_rejects = 0
        self._native_capacity = 0
        self._native_cursors = []
        self._warn = ""
        # Only the process-wide singleton needs an exit hook; retaining every
        # short-lived manager here keeps its transport and cursor histories alive.

    @contextlib.contextmanager
    def cursor_scope(self, agent_id=None):
        """Bind an identity to this call, never to an entire OS/STA worker.
        A release invalidates outstanding scopes so their finally/move cannot
        mutate a newly reconnected cursor with the same ID.
        """
        key = _identity(agent_id)
        with self._lock:
            scope = _Scope(key, self._epoch)
            self._scopes.add(scope)
            token = self._scope.set(scope)
        try:
            yield self
        finally:
            self._scope.reset(token)
            with self._lock:
                self._scopes.discard(scope)

    def _owner(self):
        ctx = self._scope.get()
        return ctx.agent_id if ctx is not None else _DEFAULT

    def _revoked(self):
        ctx = self._scope.get()
        return ctx is not None and (ctx.revoked or ctx.epoch != self._epoch)

    def _permit(self):
        if self._aborted or self._revoked():
            raise TakeoverAborted(self._abort_reason or "desktop cursor released")

    def _raw(self, msg, start=True):
        # Always called under manager lock. send/ensure_started never write pipes.
        if not self.enabled:
            return False
        # Single transport lock in the hot path; start only on a failed send.
        if isinstance(self._client, _RustOverlayClient):
            sent = self._client.send(msg)
        else:
            sent = self._client.is_alive() and self._client.send(msg)
        if sent:
            return True
        if not start:
            return False
        if not self._client.ensure_started(timeout=2.0):
            self._warn = "native overlay unavailable; logical cursors are not drawn"
            return False
        return self._client.send(msg)

    def _emit(self, lane, cmd, **kw):
        sent = self._raw(dict(kw, cmd=cmd, agent_id=lane.agent_id, slot=lane.slot))
        if sent:
            lane.last_touch_sent = lane.touched
        return sent

    def _sweep(self):
        now = self._clock()
        for key, lane in tuple(self._lanes.items()):
            if lane.depth == 0 and now - lane.touched >= self.idle_timeout_sec:
                self._forget(key)

    def _forget(self, key):
        lane = self._lanes.pop(key, None)
        if lane is not None:
            self._raw({"cmd":"session_end", "agent_id":key, "slot":lane.slot}, start=False)
        if self._drag_owner == key:
            self._drag_owner = self._drag_expected = None

    def release_cursor(self, agent_id=None):
        key = _identity(agent_id)
        with self._lock:
            for ctx in self._scopes:
                if ctx.agent_id == key:
                    ctx.revoked = True
            self._forget(key)

    def _lane(self):
        self._permit()
        key = self._owner()
        now = self._clock()
        lane = self._lanes.get(key)
        if lane is not None and (lane.depth > 0 or now - lane.touched < self.idle_timeout_sec):
            lane.touched = now
            return lane
        self._sweep()
        if len(self._lanes) >= _MAX_CURSORS:
            idle = [s for s in self._lanes.values() if s.depth == 0]
            if not idle:
                self._rejects += 1
                raise OverlayCapacityError("all 6 desktop cursors are active; retry when a lane is free")
            self._forget(min(idle, key=lambda s: (s.touched, s.slot)).agent_id)
        taken = {s.slot for s in self._lanes.values()}
        lane = _Lane(key, next(s for s in range(_MAX_CURSORS) if s not in taken), now)
        self._lanes[key] = lane
        return lane

    @staticmethod
    def _begin_payload(lane):
        p = {"cmd": "session_begin", "agent_id": lane.agent_id, "slot": lane.slot,
             "mode":lane.mode, "label":lane.hud, "sub":lane.sub}
        if lane.position is not None:
            p["x"], p["y"] = lane.position
        return p

    def _config(self):
        return {"cmd":"config", "enabled":self.enabled, "mode":self.default_mode,
                "speed":self.mouse_speed, "takeover_guard":self.takeover_guard,
                "idle_timeout_sec":self.idle_timeout_sec}

    def _snapshot(self, reset=False):
        # Captured under exactly the same lock as changes and their enqueue.
        msgs = ([{"cmd":"clear"}] if reset else []) + [self._config()]
        if self._aborted:
            return msgs + [{"cmd":"abort", "reason":self._abort_reason}]
        now = self._clock()
        for lane in sorted(self._lanes.values(), key=lambda x: x.slot):
            if lane.state == "hidden" or (not lane.depth and now - lane.touched >= self.idle_timeout_sec):
                continue
            msgs.append(self._begin_payload(lane))
            if lane.label:
                msgs.append({"cmd":"hud", "agent_id":lane.agent_id, "slot":lane.slot,
                             "text":lane.hud,"cursor_label":lane.label,"sub":lane.sub})
            if lane.position is not None:
                x, y = lane.position
                msgs.append({"cmd":"move", "agent_id":lane.agent_id, "slot":lane.slot,
                             "x":x, "y":y, "instant":True, "label":lane.label or None})
            if lane.state == "thinking":
                msgs.append({"cmd":"session_thinking", "agent_id":lane.agent_id, "slot":lane.slot})
        if self._drag_owner is not None and self._drag_expected is not None:
            msgs.append({"cmd":"drag_guard","agent_id":self._drag_owner,"active":True,
                         "expected_x":self._drag_expected[0], "expected_y":self._drag_expected[1]})
        return msgs

    def _handle_rust_event(self, ev):
        with self._lock:
            if "_generation" in ev and ev["_generation"] != self._client.generation:
                return
            if "_process_token" in ev and ev["_process_token"] != self._client.process_token:
                return
            kind = ev.get("event")
            if kind in ("ready", "resync"):
                if kind == "ready":
                    self._protocol = int(ev.get("protocol_version") or ev.get("protocol") or 1)
                    self._native_capacity = int(ev.get("max_cursors") or 1)
                    self._native_cursors = []
                    self._window_ready = True
                    self._wda_ok = bool(ev.get("wda_ok"))
                    self._refresh_hz = int(ev.get("refresh_hz") or 60)
                    if isinstance(ev.get("monitor"), list):
                        self._monitor = ev["monitor"]
                    self._warn = "" if self._protocol >= 2 and self._native_capacity >= 6 else "legacy overlay: named cursors require protocol 2"
                restore = getattr(self._client, "restore", None)
                if restore:
                    restore(self._snapshot(reset=kind == "resync"))
            elif kind == "heartbeat":
                # Keep only running calls alive. Thinking/disconnected cursors
                # retain their original expiry and cannot be revived by this.
                if self.enabled and not self._aborted:
                    self._sweep()
                    now = self._clock()
                    for lane in self._lanes.values():
                        if lane.depth and lane.state == "active":
                            if now - lane.last_touch_sent >= self._touch_interval():
                                lane.touched = now
                                self._emit(lane, "session_touch")
            elif kind == "offline":
                self._window_ready = False
                self._native_cursors = []
                self._protocol = self._native_capacity = 0
                self._demo_running = self._wda_ok = False
                self._fps = self._last_render_ms = 0.
            elif kind == "abort":
                if not self._aborted:
                    # A fresh native takeover fences any pending owner resume.
                    self.trigger_abort(str(ev.get("reason") or "перехват пользователем"))
            elif kind == "rejected":
                self._native_rejects += 1
                self._warn = "native cursor rejected: " + str(ev.get("reason") or "unknown")[:128]
            elif kind == "stats":
                if isinstance(ev.get("cursors"), list):
                    self._native_cursors = [dict(c) for c in ev["cursors"][:_MAX_CURSORS] if isinstance(c, dict)]
                self._fps = float(ev.get("fps") or 0.0)
                self._last_render_ms = float(ev.get("frame_ms") or 0.0)
                self._refresh_hz = int(ev.get("refresh_hz") or self._refresh_hz)
                if isinstance(ev.get("monitor"), list):
                    self._monitor = ev["monitor"]
                self._demo_running = bool(ev.get("demo_running", False))

    def configure(self, *, enabled=None, mode=None, speed=None, takeover_guard=None, idle_timeout_sec=None):
        with self._lock:
            before = self._config()
            if enabled is not None:
                self.enabled = bool(enabled)
            if mode in ("control","guide"):
                self.default_mode = mode
            if speed in self.SPEED_PROFILES:
                self.mouse_speed = speed
            if takeover_guard is not None:
                self.takeover_guard = bool(takeover_guard)
            if idle_timeout_sec is not None:
                try:
                    self.idle_timeout_sec = max(3., min(120., float(idle_timeout_sec)))
                except (ValueError, TypeError):
                    pass
            if before == self._config():
                return
            if self.enabled:
                self._raw(self._config(), start=False)
                return
            self._clear_state(reset_abort=False)
        self._client.close()

    def _clear_state(self, reset_abort):
        self._epoch += 1
        self._lanes.clear()
        self._native_cursors = []
        self._drag_owner = self._drag_expected = None
        self._demo_running = False
        if reset_abort:
            self._aborted = False
            self._abort_reason = ""
            self._last_esc_ts = 0.
            self._last_esc_down = bool(user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
        if not self.enabled:
            self._window_ready = self._wda_ok = False
            self._native_capacity = self._protocol = 0
            self._fps = self._last_render_ms = 0.

    def clear_all(self):
        """Owner/panel reset. Agent API uses clear_cursor(), not this method."""
        with self._lock:
            self._clear_state(reset_abort=True)
            self._raw({"cmd":"clear"}, start=False)
            self._raw({"cmd":"resume"}, start=False)

    def clear_cursor(self):
        with self._lock:
            self._permit()
            lane = self._lanes.get(self._owner())
            if lane is not None:
                self._emit(lane, "clear")
                if lane.depth:
                    lane.state = "hidden"
                    lane.highlights = lane.arrows = 0
                else:
                    del self._lanes[lane.agent_id]

    def shutdown(self):
        with self._lock:
            self._clear_state(reset_abort=False)
            self._window_ready = self._wda_ok = False
            self._native_capacity = self._protocol = 0
            self._fps = self._last_render_ms = 0.
        self._client.close()

    def wait_ready(self, timeout=2.0):
        """Wait for a requested renderer to initialize; never required by win_act."""
        wait = getattr(self._client, "wait_ready", None)
        return bool(wait(timeout) if wait else self._window_ready)

    def status(self, request_stats=False):
        with self._lock:
            self._sweep()
            if request_stats:
                self._raw({"cmd":"stats"}, start=False)
            lanes = sorted(self._lanes.values(), key=lambda l:l.slot)
            active = any(l.depth > 0 and l.state == "active" for l in lanes)
            state = ("aborted" if self._aborted else "active" if active else
                     "thinking" if any(l.state != "hidden" for l in lanes) else "hidden")
            backend = "rust" if self._window_ready else "starting" if self._client.is_alive() else "python"
            return {"enabled":self.enabled, "mode":self.default_mode, "mouse_speed":self.mouse_speed,
                    "takeover_guard":self.takeover_guard, "idle_timeout_sec":self.idle_timeout_sec,
                    "backend": backend, "state":state, "active":active and not self._aborted,
                    "window_ready":self._window_ready, "wda_ok":self._wda_ok, "refresh_hz":self._refresh_hz,
                    "monitor":list(self._monitor), "fps":round(self._fps, 1), "aborted":self._aborted,
                    "abort_reason":self._abort_reason, "last_render_ms":round(self._last_render_ms,2),
                    "highlights":sum(l.highlights for l in lanes), "arrows":sum(l.arrows for l in lanes),
                    "demo_running":self._demo_running, "cursor_capacity":_MAX_CURSORS,
                    "cursor_count":len(lanes), "native_protocol":self._protocol,
                    "native_capacity":self._native_capacity, "native_warning":self._warn,
                    "native_cursors":[dict(c) for c in self._native_cursors],
                    "native_rejections":self._native_rejects,
                    "capacity_rejections":self._rejects, "ipc":getattr(self._client,"metrics",lambda:{})(),
                    "cursors":[{"agent_id":l.agent_id,"slot":l.slot,"state":l.state,"depth":l.depth,
                                "x":l.position[0] if l.position else None,"y":l.position[1] if l.position else None,
                                "label":l.label,"mode":l.mode} for l in lanes]}

    def begin_session(self, mode=None, label="", sub=None):
        with self._lock:
            self._permit()
            eff = mode if mode in ("control","guide") else self.default_mode
            if not self.enabled:
                return eff
            lane = self._lane()
            if lane.position is None:
                pt = _POINT()
                if user32.GetCursorPos(ctypes.byref(pt)):
                    lane.position = (pt.x, pt.y)
            lane.depth += 1
            lane.hud_dirty = True  # Native begin may replace the caption.
            lane.state, lane.mode = "active", eff
            lane.hud = label[:72] if label else ("Ncodex управляет ПК" if eff == "control" else "Ncodex показывает подсказки")
            lane.sub = sub[:72] if sub is not None else ("2×Esc или Pause — стоп" if eff == "control" else "Режим подсказок · без кликов")
            if self._raw(self._begin_payload(lane)):
                lane.last_touch_sent = self._clock()
            return eff

    def _touch_interval(self):
        # Thinking TTL may be as short as 3s; active TTL on the renderer is 90s.
        return min(10.0, self.idle_timeout_sec / 2.0)

    def touch_session(self):
        with self._lock:
            self._permit()
            lane = self._lanes.get(self._owner())
            if lane is not None and lane.state != "hidden":
                lane.touched = self._clock()
                if lane.touched - lane.last_touch_sent >= self._touch_interval():
                    self._emit(lane,"session_touch")

    def end_session(self, keep_cursor_sec=.65, keep_thinking=True):
        with self._lock:
            if self._revoked():
                return
            lane = self._lanes.get(self._owner())
            if lane is None:
                return
            lane.depth = max(0, lane.depth - 1)
            if lane.depth:
                return
            if self._drag_owner == lane.agent_id:
                self.set_drag_guard(False)
            if keep_thinking and self.enabled and not self._aborted and lane.state != "hidden":
                lane.state = "thinking"
                lane.touched = self._clock()
                self._emit(lane,"session_thinking",label="ИИ думает…")
            else:
                self._forget(lane.agent_id)

    def _visual_lane(self):
        lane = self._lane()
        if lane.state == "hidden":
            lane.hud_dirty = True
            self._raw(self._begin_payload(lane))
        lane.state = "active"
        return lane

    def update_hud(self, text, cursor_label="", sub=""):
        with self._lock:
            if not self.enabled:
                return
            lane = self._visual_lane()
            hud = text[:72] or lane.hud
            label = cursor_label[:34] or lane.label
            subtitle = sub[:72] or lane.sub
            if lane.hud_dirty or (hud, label, subtitle) != (lane.hud, lane.label, lane.sub):
                lane.hud, lane.label, lane.sub = hud, label, subtitle
                if self._emit(lane,"hud",text=hud, cursor_label=label, sub=subtitle):
                    lane.hud_dirty = False
            elif lane.touched - lane.last_touch_sent >= self._touch_interval():
                self._emit(lane,"session_touch")

    def set_drag_guard(self, active, expected=None):
        with self._lock:
            key = self._owner()
            if self._revoked() or (self._drag_owner not in (key,None)):
                return
            if active:
                self._permit()
            self._drag_owner = key if active else None
            self._drag_expected = tuple(map(int,expected)) if active and expected else None
            p = {"cmd":"drag_guard","agent_id":key,"active":bool(active)}
            if self._drag_expected:
                p["expected_x"], p["expected_y"] = self._drag_expected
            self._raw(p, start=False)

    def _latch(self, reason):
        self._aborted = True
        self._abort_reason = str(reason)[:128]
        self._drag_owner = self._drag_expected = None
        self._epoch += 1
        self._lanes.clear()
        self._native_cursors = []
        self._demo_running = False

    def trigger_abort(self, reason="перехват пользователем"):
        with self._lock:
            if not self._aborted:
                self._latch(reason)
                self._raw({"cmd":"abort","reason":self._abort_reason}, start=False)

    def poll_escape_key(self):
        with self._lock:
            if self._aborted or self._revoked():
                return True
            if not self.takeover_guard:
                return False
            # Our own tagged Escape/keyboard events must never trigger owner takeover.
            try:
                from ncodex_win_input import physical_key_down, take_emergency
                reason=take_emergency()
                pause,down=physical_key_down(VK_PAUSE),physical_key_down(VK_ESCAPE)
            except ImportError:
                reason,pause,down=None,None,None
            if reason or (pause if pause is not None else bool(user32.GetAsyncKeyState(VK_PAUSE)&0x8000)):
                self.trigger_abort(reason or "Pause/Break")
                return True
            if down is None:
                down=bool(user32.GetAsyncKeyState(VK_ESCAPE)&0x8000)
            if down and not self._last_esc_down:
                now = self._clock()
                if self._last_esc_ts and now - self._last_esc_ts <= .5:
                    self.trigger_abort("2×Esc")
                self._last_esc_ts = now
            self._last_esc_down = down
            return self._aborted

    def check_mouse_jerk(self, threshold_px=72.0):
        with self._lock:
            if self._aborted or self._revoked():
                return True
            if not self.takeover_guard or self._drag_owner != self._owner() or self._drag_expected is None:
                return False
            ex, ey = self._drag_expected
            pt = _POINT()
            if user32.GetCursorPos(ctypes.byref(pt)) and math.hypot(pt.x - ex, pt.y - ey) > threshold_px:
                self.trigger_abort("перехват мышью")
            return self._aborted

    def check_abort(self):
        if self.poll_escape_key() or self.check_mouse_jerk():
            raise TakeoverAborted(self._abort_reason or "desktop cursor released")

    def is_aborted(self):
        return self.poll_escape_key()

    def _move(self, x, y, **kwargs):
        with self._lock:
            self._permit()
            if self.enabled:
                lane = self._visual_lane()
                lane.position = (int(x),int(y))
                if kwargs.get("label"):
                    lane.label = kwargs["label"][:34]
                self._emit(lane,"move",x=int(x),y=int(y),**kwargs)

    def _set_physical(self, x, y):
        # Serialize this single OS write against disconnect/owner takeover.
        with self._lock:
            if self.poll_escape_key():
                raise TakeoverAborted(self._abort_reason or "desktop cursor released")
            user32.SetCursorPos(int(x), int(y))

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
        if not move_real_cursor:
            self._move(tx, ty, label=label[:34] or None, speed=eff_speed,
                       straight=bool(straight), instant=bool(instant))
            return
        with self._lock:
            self._permit()
            lane = self._lanes.get(self._owner())
            sx, sy = lane.position if lane and lane.position else (float(tx), float(ty))
        self.check_abort()

        # Hardware drag path: move real cursor with timeBeginPeriod(1) & drag jerk guard
        min_dur, max_dur, max_steps = self.SPEED_PROFILES[eff_speed]
        pt = _POINT()
        if user32.GetCursorPos(ctypes.byref(pt)):
            sx, sy = float(pt.x), float(pt.y)
        dist = math.hypot(tx - sx, ty - sy)
        if instant or max_steps <= 0 or dist < 4.0:
            self.check_abort()
            self._set_physical(tx, ty)
            if self.enabled:
                self._move(tx, ty, instant=True, label=label[:34] or None)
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
                self._set_physical(ix, iy)
                prev_expected = (ix, iy)
                self.set_drag_guard(True, (ix, iy))
                if drag_step_cb is not None:
                    drag_step_cb(ix, iy)
                if self.enabled and (i == steps or i % 2 == 0):
                    self._move(ix, iy, instant=True, label=label[:34] or None)
                rem = (t0 + duration * u) - time.perf_counter()
                if rem > 0.001:
                    time.sleep(rem)
            # The final iteration already placed the pointer at (tx, ty).
            # Do not snap it back if the user moved it during the final wait.
        finally:
            self.set_drag_guard(False)
            winmm.timeEndPeriod(1)


    def add_ripple(self, x, y, button="left", count=1):
        with self._lock:
            if self.enabled:
                lane = self._visual_lane()
                lane.position = (int(x),int(y))
                self._emit(lane,"ripple",x=int(x),y=int(y),button=button,count=max(1,min(int(count),3)))

    def add_highlight(self, x, y, w, h, *, label="", color="cyan", duration=1.8):
        with self._lock:
            if self.enabled:
                lane = self._visual_lane()
                lane.highlights = min(14,lane.highlights+1)
                self._emit(lane,"highlight",x=int(x),y=int(y),w=max(16,int(w)),h=max(16,int(h)),
                           label=label[:48],color=color,duration=max(.3,min(float(duration),30.)))

    def add_arrow(self, to_x, to_y, *, from_x=None, from_y=None, label="", color="emerald", duration=4.5):
        with self._lock:
            if self.enabled:
                lane = self._visual_lane()
                lane.arrows = min(10,lane.arrows+1)
                p = {"to_x":int(to_x),"to_y":int(to_y),"label":label[:56],"color":color,
                     "duration":max(.5,min(float(duration),30.))}
                if from_x is not None and from_y is not None:
                    p["from_x"], p["from_y"] = int(from_x), int(from_y)
                self._emit(lane,"arrow",**p)

    def add_badge(self, x, y, text, color="indigo", duration=1.5):
        with self._lock:
            if self.enabled and text:
                lane = self._visual_lane()
                self._emit(lane,"badge",x=int(x),y=int(y),text=text[:52],color=color,
                           duration=max(.4,min(float(duration),15.)))

    def run_demo_async(self):
        with self._lock:
            self._sweep()
            if not self.enabled or self._demo_running or self._aborted or self._lanes:
                return False
            self._demo_running = self._raw({"cmd":"demo"})
            return self._demo_running


OVERLAY = OverlayManager()
atexit.register(OVERLAY.shutdown)
