"""Bounded, process-local lane routing for the real Windows desktop.

A cursor is presentation state, not a principal or a Swarm permission. The wire
session (not the UI's deliberately merged chat key) owns each named cursor.
No network session ID, IP or access credential is sent to the native process.
"""
from __future__ import annotations

import math
import logging
import re
import secrets
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field


class CursorError(ValueError):
    pass


_LABEL = re.compile(r"[A-Za-z0-9_.:-]{1,64}", re.ASCII)


def cursor_label(args):
    """Normalize only the public label; never accept internal coordination state."""
    values = [args[k] for k in ("agent_id", "cursor_id") if k in args]
    if any(not isinstance(v, str) or _LABEL.fullmatch(v) is None for v in values):
        raise CursorError("agent_id/cursor_id must be 1-64 ASCII letters, digits or _.:-")
    if len(values) == 2 and values[0] != values[1]:
        raise CursorError("agent_id and cursor_id refer to different cursors")
    return values[0] if values and values[0] != "default" else ""


@dataclass
class _Lane:
    cursor: str
    used: float
    active: int = 0
    closing: bool = False
    cleaning: bool = False
    cancelled: threading.Event = field(default_factory=threading.Event)


class DesktopCursors:
    """Max six leases, with bounded wire-session bookkeeping and no I/O under lock."""

    def __init__(self, release, *, capacity=6, idle=60., clock=time.monotonic,
                 auto_reap=True, max_sessions=2048, session_ttl=24*3600.):
        if not (1 <= capacity <= 6 and max_sessions >= capacity and
                math.isfinite(idle) and idle > 0 and math.isfinite(session_ttl) and session_ttl > 0):
            raise ValueError("invalid desktop cursor limits")
        self._release = release
        self._capacity, self._idle = capacity, idle
        self._clock, self._auto_reap = clock, auto_reap
        self._max_sessions, self._session_ttl = max_sessions, session_ttl
        self._sessions = OrderedDict()
        self._lanes = {}
        self._cv = threading.Condition()
        self._worker = None
        # Fresh process-local cursor IDs are monotonically unique; they never
        # derive from a caller's raw SID or serve as access credentials.
        self._nonce = secrets.token_hex(5)
        self._generation = 0

    def open_session(self, sid):
        # Called at successful initialize with the transport's server-issued SID.
        if not sid:
            return
        with self._cv:
            now = self._clock()
            self._sessions[sid] = now
            self._sessions.move_to_end(sid)
            if len(self._sessions) > self._max_sessions:
                used = {key[1] for key in self._lanes if key[0] == 'sid'}
                victim = next((s for s in self._sessions if s not in used), None)
                if victim is not None:
                    del self._sessions[victim]

    def _key(self, sid, peer, label, now):
        if sid:
            if sid not in self._sessions:
                raise CursorError("Unknown or closed desktop session; initialize a new MCP session.")
            if now - self._sessions[sid] > self._session_ttl and not any(
                    k[:2] == ('sid', sid) for k in self._lanes):
                del self._sessions[sid]
                raise CursorError("Desktop session expired; initialize a new MCP session.")
            self._sessions[sid] = now
            self._sessions.move_to_end(sid)
            return ('sid', sid, label)
        if not label or label == 'default':
            return ('legacy', '', '')
        # IPs are often shared by a proxy; they are not agent identities. Old
        # stateless clients retain their single default lane without a handshake.
        raise CursorError("Named cursors require an initialized MCP session and its Mcp-Session-Id header.")

    def _drain(self, selected):
        # Do not hold a registry lock across the control-engine release callback.
        for key, lane in selected:
            try:
                self._release(lane.cursor)
            except Exception:
                # A renderer/engine failure must not strand the other lanes in
                # "cleaning" or terminate the idle-reaper thread.
                logging.getLogger(__name__).exception("Desktop cursor cleanup callback failed")
            finally:
                with self._cv:
                    lane.cleaning = False
                    if not lane.active and self._lanes.get(key) is lane:
                        del self._lanes[key]
                    self._cv.notify_all()

    def _retire(self, key, lane):
        lane.closing = True
        lane.cancelled.set()
        if lane.cleaning:
            return []
        lane.cleaning = True
        return [(key, lane)]

    def close_session(self, sid):
        if not sid:
            return
        with self._cv:
            self._sessions.pop(sid, None)
            selected = []
            for key, lane in self._lanes.items():
                if key[:2] == ('sid', sid):
                    selected.extend(self._retire(key, lane))
        self._drain(selected)

    def _expired(self, now):
        selected = []
        for key, lane in self._lanes.items():
            if not lane.closing and not lane.active and now - lane.used >= self._idle:
                selected.extend(self._retire(key, lane))
        return selected

    def _reclaim_idle(self, requesting_key):
        """Idle cursors are a soft presentation cache, never a hard reservation.

        A transient client can specify a label on every fresh MCP connection
        without ever sending DELETE. Under pressure reclaim the least-recently
        used idle lane, preferring implicit labels and other connections.
        Explicit labels are NOT authority to select/steal another owner's lane.
        Active/admitted (including scheduler-queued) requests are protected.
        Called with the condition lock held.
        """
        eligible = [(key, lane) for key, lane in self._lanes.items()
                    if not lane.active and not lane.closing]
        if not eligible:
            return []
        key, lane = min(eligible, key=lambda item: (
            bool(item[0][2]), item[0][:2] == requesting_key[:2], item[1].used))
        return self._retire(key, lane)

    def _new_cursor(self, key):
        if key[0] == 'legacy':
            return 'default'
        self._generation += 1
        return f"{key[2][:32] or 'agent'}-{self._nonce}-{self._generation:x}"

    def reap(self):
        with self._cv:
            selected = self._expired(self._clock())
        self._drain(selected)

    def _reaper(self):
        while True:
            with self._cv:
                if not self._lanes:
                    self._worker = None
                    return
                now = self._clock()
                selected = self._expired(now)
                if not selected:
                    remaining = [lane.used + self._idle - now for lane in self._lanes.values()
                                 if not lane.closing and not lane.active]
                    self._cv.wait(max(0.01, min(remaining)) if remaining else None)
                    continue
            self._drain(selected)

    @contextmanager
    def lease(self, sid, peer, label):
        self.reap()
        # Another caller/reaper may be retiring an idle lane. A short, bounded
        # wait avoids a transient capacity error while release is in progress.
        # Never wait for or evict a running/admitted owner.
        cleanup_deadline = time.monotonic() + .75
        while True:
            retire = []
            with self._cv:
                now = self._clock()
                key = self._key(sid, peer, label, now)
                lane = self._lanes.get(key)
                if lane is not None and lane.closing:
                    remaining = cleanup_deadline - time.monotonic()
                    if lane.cleaning and not lane.active and remaining > 0:
                        self._cv.wait(remaining)
                        continue
                    raise CursorError("Desktop cursor is disconnecting; retry on a fresh session.")
                if lane is None and len(self._lanes) >= self._capacity:
                    retire = self._reclaim_idle(key)
                    if not retire:
                        remaining = cleanup_deadline - time.monotonic()
                        if remaining > 0 and any(l.cleaning and not l.active for l in self._lanes.values()):
                            self._cv.wait(remaining)
                            continue
                        raise CursorError(f"Desktop cursor capacity is {self._capacity}; all lanes are active or disconnecting. Retry when a current request finishes.")
                if not retire:
                    if lane is None:
                        # Newly admitted lanes never inherit another connection's
                        # cursor ID, cancel Event or diff/engine state.
                        lane = self._lanes[key] = _Lane(self._new_cursor(key), now)
                    lane.active += 1
                    lane.used = now
                    if self._auto_reap and self._worker is None:
                        self._worker = threading.Thread(target=self._reaper, name='ncodex-cursor-idle', daemon=True)
                        self._worker.start()
                    self._cv.notify_all()
                    break
            # A release may call the scheduler/renderer. Finish it before a
            # replacement is admitted, and without a registry lock held.
            self._drain(retire)
        try:
            yield lane
        finally:
            with self._cv:
                lane.active -= 1
                lane.used = self._clock()
                # Re-run release after a disconnect overlapping engine admission.
                selected = self._retire(key, lane) if lane.closing and not lane.active else []
                self._cv.notify_all()
            self._drain(selected)
