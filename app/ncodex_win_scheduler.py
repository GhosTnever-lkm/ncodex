"""Conflict-aware Windows input admission. No Win32 dependencies.

One condition grants whole batches atomically. Earlier conflicting waiters cannot
be overtaken; disjoint window sets can make progress while another window waits.
The physical input gate is separate and is never held while taking a batch lease.

Stop probes may touch Win32, files or the overlay's IPC/lock; never invoke them
under the scheduler condition. A cancelled/timed-out lease is checked again
after each probe and after provisional grant before any caller can send input.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
import re
import threading
import time


class SchedulingError(RuntimeError):
    """Machine-readable admission failure; str(exc) keeps the old wire text."""

    def __init__(self, message, *, code="invalid_input", phase="validation"):
        super().__init__(message)
        self.code = code
        self.phase = phase


def lane_id(value=None):
    if value is None:
        return "default"
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", value):
        raise SchedulingError("agent_id: expected 1..64 ASCII letters, digits, dot, colon, dash, underscore")
    return value


@dataclass(eq=False)
class Lease:
    agent: str
    windows: frozenset
    exclusive: bool
    cancel: threading.Event = field(default_factory=threading.Event)
    enqueued_at: float = field(default=0.0, repr=False)

    def conflicts(self, other):
        return (self.agent == other.agent or self.exclusive or other.exclusive
                or not self.windows.isdisjoint(other.windows))


@dataclass(eq=False)
class _HardwareWaiter:
    shared: bool
    enqueued_at: float = 0.0


class Scheduler:
    _COUNTER_KEYS = ("requested", "granted", "cancelled", "timeout",
                     "capacity", "queue_full", "probe_failed",
                     "wait_ms_total", "wait_ms_max")

    def __init__(self, capacity=6, max_pending=32, timeout=30.0):
        self.capacity = capacity
        self.max_pending = max_pending
        self.timeout = timeout
        self._cv = threading.Condition()
        self._active = set()
        self._waiting = deque()
        self._hardware = set()
        self._hardware_queue = deque()
        self._stats = {phase: dict.fromkeys(self._COUNTER_KEYS, 0)
                       for phase in ("batch", "hardware")}

    @staticmethod
    def _check_local(job, deadline, phase):
        # Only the Event and monotonic clock may be touched with _cv held.
        if job.cancel.is_set():
            raise SchedulingError("desktop action canceled while waiting",
                                  code="cancelled", phase=phase)
        if time.monotonic() >= deadline:
            raise SchedulingError("desktop action timed out waiting for a free input lane",
                                  code="timeout", phase=phase)

    def _probe(self, job, deadline, stopped, phase):
        # External callback: can acquire locks, reach the overlay, or synchronously
        # call interrupt_all. In particular, it must never own self._cv.
        self._check_local(job, deadline, phase)
        if stopped():
            raise SchedulingError("desktop action canceled while waiting",
                                  code="cancelled", phase=phase)
        self._check_local(job, deadline, phase)

    def _record_failure(self, phase, exc):
        code = exc.code if isinstance(exc, SchedulingError) else "probe_failed"
        with self._cv:
            stats = self._stats[phase]
            stats[code if code in stats else "probe_failed"] += 1

    @contextmanager
    def _admit(self, phase, job, token, queue, active, eligible, stopped, guard=None):
        started = time.monotonic()
        deadline = started + self.timeout
        token.enqueued_at = started
        # Enqueue admission and capacity/queue checks stay atomic.
        with self._cv:
            self._stats[phase]["requested"] += 1
            if guard is not None:
                try:
                    guard()
                except SchedulingError as exc:
                    self._record_failure(phase, exc)
                    raise
            queue.append(token)
            self._cv.notify_all()

        try:
            try:
                while True:
                    self._probe(job, deadline, stopped, phase)
                    with self._cv:
                        # An interrupt between the outside-lock probe and grant
                        # cannot slip through this check.
                        self._check_local(job, deadline, phase)
                        earlier = []
                        for item in queue:
                            if item is token:
                                break
                            earlier.append(item)
                        if eligible(token, earlier, active):
                            active.add(token)
                            queue.remove(token)
                            self._cv.notify_all()
                            break
                        self._cv.wait(min(.1, max(0, deadline-time.monotonic())))
                # A stop may have arrived during provisional grant, including an
                # external sticky latch not yet reflected in job.cancel.
                self._probe(job, deadline, stopped, phase)
                with self._cv:
                    self._check_local(job, deadline, phase)
                    stats = self._stats[phase]
                    wait_ms = max(0, round((time.monotonic() - started) * 1000))
                    stats["granted"] += 1
                    stats["wait_ms_total"] += wait_ms
                    stats["wait_ms_max"] = max(stats["wait_ms_max"], wait_ms)
            except Exception as exc:
                self._record_failure(phase, exc)
                raise
            yield
        finally:
            with self._cv:
                # Also clean up on BaseException, callback failure or failed
                # provisional grant. Release/interrupt never waits on a probe.
                if token in queue:
                    queue.remove(token)
                active.discard(token)
                self._cv.notify_all()

    @contextmanager
    def batch(self, agent, windows=(), *, exclusive=False, stopped=lambda: False):
        job = Lease(lane_id(agent), frozenset(windows), exclusive)

        def guard():
            current = {j.agent for j in (*self._waiting, *self._active)}
            if job.agent not in current and len(current) >= self.capacity:
                message = ("all six desktop agent lanes are in use" if self.capacity == 6
                           else f"all {self.capacity} desktop agent lanes are in use")
                raise SchedulingError(message, code="capacity", phase="batch")
            if len(self._waiting) >= self.max_pending:
                raise SchedulingError("desktop action queue is full",
                                      code="queue_full", phase="batch")

        def eligible(token, earlier, active):
            return not any(token.conflicts(j) for j in (*earlier, *active))

        with self._admit("batch", job, job, self._waiting, self._active,
                         eligible, stopped, guard):
            yield job

    @contextmanager
    def hardware(self, job, stopped=lambda: False, *, shared=False):
        # Background operations may run together; physical mouse/key/focus is exclusive.
        token = _HardwareWaiter(shared)

        def eligible(token, earlier, active):
            return ((not earlier and not active) or
                    (token.shared and all(other.shared for other in (*earlier, *active))))

        with self._admit("hardware", job, token, self._hardware_queue, self._hardware,
                         eligible, stopped):
            yield

    def snapshot(self):
        """Aggregate process-local diagnostics, safe during an external stop probe.

        Neither transport IDs, window handles nor cursor/agent labels are exposed.
        active includes provisional grants; wait timings count successful admission
        (including the final stop check), not desktop action execution time.
        """
        with self._cv:
            now = time.monotonic()

            def phase_stats(phase, queue, active):
                oldest = max((now - token.enqueued_at for token in queue), default=0)
                return {**self._stats[phase],
                        "active": len(active), "waiting": len(queue),
                        "oldest_wait_ms": max(0, round(oldest * 1000))}

            return {"capacity": self.capacity, "max_pending": self.max_pending,
                    "timeout_s": self.timeout,
                    "lanes": len({j.agent for j in (*self._waiting, *self._active)}),
                    "batch": phase_stats("batch", self._waiting, self._active),
                    "hardware": phase_stats("hardware", self._hardware_queue, self._hardware)}

    def release(self, agent):
        key = lane_id(agent)
        with self._cv:
            for job in (*self._waiting, *self._active):
                if job.agent == key:
                    job.cancel.set()
            self._cv.notify_all()

    def interrupt_all(self):
        """Cancel all current transactions when the owner takes over."""
        with self._cv:
            for job in (*self._waiting, *self._active):
                job.cancel.set()
            self._cv.notify_all()
