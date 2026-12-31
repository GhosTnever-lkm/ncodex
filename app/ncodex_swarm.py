"""Multi-agent Swarm coordinator for ncodex (`swarm` tool + live 3D Swarm Web).

Provides:
- Event-driven standby long-poll (`wait`) so workers and Commander stay alive between tasks.
- Single-Commander lock (`leader_sid`), atomic `assign`, live `report`, `dismiss`, and graceful `shutdown`.
- Shared task board (`board`), hard file-lock protection (`lock`/`unlock`), build mutex (`build_lock`).
- Inter-agent chat (`say`/`inbox`) with automatic delivery and Dead-Agent Watchdog (auto-unlocks on crash/timeout).
"""
from __future__ import annotations

import atexit
import copy
import hashlib
import secrets
import hmac
import uuid
import json
import os
import subprocess
import re
import threading
import time
from datetime import datetime
from pathlib import Path

LOCK_TTL_SEC = 900.0            # 15 мин страховка (живым агентам замки продлеваются автоматически)
BUILD_LOCK_TTL_SEC = 900.0      # 15 мин авто-снятие блокировки сборки
AGENT_DEAD_TTL_SEC = 300.0      # 5 мин без личного пульса для working -> офлайн, замки снимаются
AGENT_STANDBY_TTL_SEC = 900.0   # 15 мин для standby -> офлайн
AGENT_PURGE_TTL_SEC = 120.0     # 2 мин офлайн/dismissed -> быстро удаляем старых призраков из списка
IDLE_WARN_CYCLES = 3            # ~1.5 мин простоя в wait -> напоминаем Командиру
IDLE_REMIND_EVERY_SEC = 180.0   # Повторное напоминание Командиру раз в 3 мин, если воркер всё ещё свободен
SAVE_DEBOUNCE_SEC = 1.0         # Отложенная запись не чаще раза в секунду
DIGEST_WINDOW_SEC = 2.5         # Окно накопления дайджеста для Командира
MAX_ACTIVE_DONE_TASKS = 15      # Оставляем в основном списке последние N готовых задач, остальные в архив
MAX_DECISIONS = 20              # Максимум активных решений на доске
MAX_GOAL_LEN = 12000            # Полная цель/ТЗ роя
MAX_TASK_TITLE_LEN = 300        # Заголовок карточки задачи (длинное/многострочное целиком сохраняется в details)
MAX_TASK_DETAILS_LEN = 12000    # Полное описание/ТЗ задачи
MAX_ACCEPTANCE_LEN = 2000       # Критерии приёмки
MAX_CHECK_CMD_LEN = 1000        # Команда проверки check_cmd / check_cwd
MAX_REVIEW_NOTE_LEN = 4000      # Комментарий review / reject / done / update
MAX_DECISION_LEN = 1000         # Правило на доске решений
MAX_MESSAGE_LEN = 8000          # Сообщения чата, доклады и инструкции
MAX_SUBAGENT_TASK_LEN = 4000    # ТЗ для суб-агента
MAX_SUBAGENT_SUMMARY_LEN = 6000 # Ответ суб-агента
MAX_FOCUS_LEN = 240             # Текущий фокус агента (короткая строка в статусе)
MAX_REASON_LEN = 1000           # Причина dismiss / shutdown
MAX_STATUS_MSG_PREVIEW = 800    # Превью сообщения в компактном status
_COMPLETION_RE = re.compile(r"\b(done|готово|завершен[аоы]?|закрыт[аоы]?|правки\s+внесены|исправлено|сделал[аи]?)\b", re.I)

_WRITE_TOOLS = {"write_file", "edit_file", "apply_patch", "delete_path", "move_path"}
_LEADER_ROLES = {"leader", "commander", "лидер", "командир"}
_SUBAGENT_ROLES = {"subagent", "sub", "helper", "субагент", "суб-агент", "помощник"}
_SUBAGENT_SPECIALTIES = {"general", "scout", "qa", "reviewer", "3d", "ui", "backend", "refactor"}
_SUBAGENT_DEFAULT_TTL_SEC = 240.0
_REVIEW_STALE_WARN_SEC = 240.0
_WORKING_STALE_WARN_SEC = 300.0
_TASK_TAG_RE = re.compile(r"\[([a-zA-Z0-9а-яА-ЯёЁ_\-\s]{1,20})\]")
_PRIORITY_ORDER = {"critical": 0, "high": 1, "normal": 2, "low": 3}
_CRITICAL_WAKES = {"shutdown", "dismiss", "user_message", "lock_violation", "promoted_to_leader"}
_FS_SKIP_DIRS = {".git", "bin", "obj", "node_modules", "__pycache__", ".vs", "Library", "Temp"}


def _norm_path(p: str, base_cwd: str | None = None) -> str:
    s = str(p or "").strip()
    if not s:
        return ""
    if base_cwd and not os.path.isabs(s):
        s = os.path.join(base_cwd, s)
    try:
        s = os.path.realpath(os.path.normpath(s))
    except Exception:
        s = os.path.normpath(s)
    return os.path.normcase(s)


def _paths_overlap(p1: str, is_dir1: bool, p2: str, is_dir2: bool) -> bool:
    """Точная проверка пересечения файлов и папок без ложных совпадений по endswith."""
    if not p1 or not p2:
        return False
    if p1 == p2:
        return True
    try:
        common = os.path.commonpath([p1, p2])
    except ValueError:
        return False
    if is_dir1 and common == p1:
        return True
    if is_dir2 and common == p2:
        return True
    return False


def _is_leader_role(role: str) -> bool:
    return str(role or "").strip().lower() in _LEADER_ROLES


def _is_subagent_role(role: str) -> bool:
    return str(role or "").strip().lower() in _SUBAGENT_ROLES


def _norm_specialty(val: str | None) -> str:
    s = str(val or "general").strip().lower()
    aliases = {
        " разведка": "scout", "разведка": "scout", "research": "scout", "search": "scout",
        "test": "qa", "tester": "qa", "тест": "qa", "тестер": "qa",
        "review": "reviewer", "critic": "reviewer", "ревью": "reviewer", "критик": "reviewer",
        "cad": "3d", "blender": "3d", "sculta": "3d",
        "front": "ui", "frontend": "ui", "design": "ui",
        "back": "backend", "api": "backend", "server": "backend",
    }
    s = aliases.get(s, s)
    return s if s in _SUBAGENT_SPECIALTIES else "general"


_SUBAGENT_SPEC_NAMES = {
    "general": "Помощник",
    "scout": "Разведка",
    "qa": "QA-Тест",
    "reviewer": "Ревьюер",
    "3d": "3D-Помощник",
    "ui": "UI-Помощник",
    "backend": "Бэк-Помощник",
    "refactor": "Рефактор",
}
_GENERIC_AGENT_NAME_RE = re.compile(
    r"^(агент|agent|суб|sub|worker|исполнитель|свободный|помощник|разведка|qa-тест|ревьюер|3d-помощник|ui-помощник|бэк-помощник|рефактор|ag|helper)"
    r"([\s\-_#]*\d+)?$",
    re.I,
)
_IGNORED_CLIENT_NAMES = {"gemini", "claude", "chatgpt", "mcp", "assistant", "ai"}
_NAME_STOP_WORDS = {"и", "в", "на", "по", "для", "с", "к", "о", "из", "от", "до", "the", "a", "an", "to", "for", "of", "in", "on", "with"}


def _clean_short_name(raw: str | None, max_len: int = 28) -> str:
    s = re.sub(r"[\r\n\t]+", " ", str(raw or "")).strip().strip("[](){}\"'`")
    s = re.sub(r"\s{2,}", " ", s)
    if not s or s.lower() in _IGNORED_CLIENT_NAMES:
        return ""
    return s[:max_len].strip()


def _is_generic_agent_name(name: str | None) -> bool:
    s = str(name or "").strip()
    if not s:
        return True
    return bool(_GENERIC_AGENT_NAME_RE.match(s))


def _derive_short_task_name(title: str = "", role: str = "", is_sub: bool = False) -> str:
    t = str(title or "").strip()
    if t.startswith("[") and "]" in t:
        tag = _clean_short_name(t[1:t.index("]")], 24)
        if tag and not _is_generic_agent_name(tag):
            return tag
    r = _clean_short_name(role, 24)
    if r and r.lower() not in ("unassigned", "worker", "subagent", "agent", "general", "leader") and not _is_generic_agent_name(r):
        return r
    t_clean = re.sub(r"^\[[^\]]+\]\s*", "", t)
    words = [w.strip(".,:;!?()[]{}\"'`") for w in re.split(r"[\s/\\]+", t_clean) if w.strip(".,:;!?()[]{}\"'`")]
    picked: list[str] = []
    for w in words:
        if len(picked) >= 2:
            break
        if w.lower() in _NAME_STOP_WORDS and picked:
            continue
        picked.append(w)
    if picked:
        cand = " ".join(picked)
        if len(cand) > 22:
            cand = picked[0][:22]
        cand = _clean_short_name(cand, 24)
        if cand:
            return cand
    return _SUBAGENT_SPEC_NAMES.get(_norm_specialty(role), "Помощник") if is_sub else ""


def _extract_task_tags(title: str) -> set[str]:
    tags: set[str] = set()
    for m in _TASK_TAG_RE.finditer(str(title or "")):
        raw = m.group(1).strip().lower()
        for part in re.split(r"[/,\s]+", raw):
            if part:
                tags.add(part)
                tags.add(_norm_specialty(part))
    return tags


def _task_num(tid: str) -> int:
    digits = "".join(ch for ch in str(tid or "") if ch.isdigit())
    return int(digits) if digits else 0


def _norm_priority(val: str | None) -> str:
    p = str(val or "normal").strip().lower()
    return p if p in _PRIORITY_ORDER else "normal"


def _norm_depends(val) -> list[str]:
    if not val:
        return []
    if isinstance(val, str):
        parts = [x.strip().upper() for x in val.replace(";", ",").split(",")]
    elif isinstance(val, list):
        parts = [str(x).strip().upper() for x in val]
    else:
        return []
    out: list[str] = []
    for x in parts:
        if x and x not in out:
            out.append(x)
    return out[:20]


def _split_title_and_details(raw_title: str, raw_details: str = "") -> tuple[str, str]:
    """Сохраняет длинный/многострочный текст задачи целиком в details без обрезки на полуслове."""
    full_t = str(raw_title or "").strip()
    det = str(raw_details or "").strip()
    if not full_t:
        return "", det[:MAX_TASK_DETAILS_LEN]
    has_nl = "\n" in full_t or "\r" in full_t
    if not has_nl and len(full_t) <= MAX_TASK_TITLE_LEN:
        return full_t, det[:MAX_TASK_DETAILS_LEN]
    first_line = next((ln.strip() for ln in full_t.splitlines() if ln.strip()), full_t)
    if len(first_line) > MAX_TASK_TITLE_LEN:
        cut = first_line[: MAX_TASK_TITLE_LEN - 1]
        sp = cut.rfind(" ")
        if sp >= MAX_TASK_TITLE_LEN // 2:
            cut = cut[:sp]
        title = cut.rstrip(" ,;:-—") + "…"
    else:
        title = first_line
    if not det:
        det = full_t
    elif full_t not in det:
        det = full_t + "\n\n" + det
    return title, det[:MAX_TASK_DETAILS_LEN]


def _jdump(obj) -> str:
    """Компактная JSON-сериализация для экономии ~30% токенов на ответах Роя."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _backoff_wait_sec(idle_cycles: int, max_sec: int = 22) -> int:
    if idle_cycles <= 1:
        return min(15, max_sec)
    if idle_cycles <= 3:
        return min(18, max_sec)
    return min(22, max_sec)


class SwarmManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._state_path: Path | None = None
        self._archive_path: Path | None = None
        self._on_change = None
        self._on_report = None
        self._is_paused = None
        self._enabled = False
        self._autopilot_enabled = False
        self._state_ver = 1
        self._goal = ""
        self._goal_ver = 1
        self._goal_seen_by: dict[str, int] = {}
        self._leader_sid: str | None = None
        self._shutdown_requested = False
        self._shutdown_info: dict | None = None
        self._agents: dict[str, dict] = {}
        self._tasks: list[dict] = []
        self._archived_done_ids: set[str] = set()
        self._decisions: list[dict] = []
        self._decisions_version = 0
        self._locks: dict[str, dict] = {}
        self._build_lock: dict | None = None
        self._messages: list[dict] = []
        self._msg_by_id: dict[int, dict] = {}
        self._unread_by_sid: dict[str, set[int]] = {}
        self._reports: list[dict] = []
        self._events: list[dict] = []
        self._wake_queues: dict[str, list[dict]] = {}
        self._subagent_queue: list[dict] = []
        self._leader_digest: list[dict] = []
        self._subagent_results: dict[str, dict] = {}
        self._request_ops: dict[str, dict | str] = {}
        self._board_floor = self._state_ver
        self._board_index: dict[str, dict] = {}
        self._board_tombstones: dict[str, int] = {}
        self._agent_index: dict[str, dict] = {}
        self._agent_tombstones: dict[str, int] = {}
        self._lock_index: dict[str, dict] = {}
        self._lock_tombstones: dict[str, int] = {}
        self._leader_digest_since = 0.0
        self._counters = {"task": 0, "msg": 0, "ev": 0, "rep": 0, "agent": 0, "dec": 0, "subreq": 0}
        self._dirty = False
        self._last_save_ts = 0.0
        self._watchdog_started = False
        self._bg_stop = threading.Event()
        self._api_wake_cb = None
        self._api_stop_cb = None

    def configure(self, config_dir: Path, on_change=None, on_report=None, is_paused=None) -> None:
        with self._lock:
            cfg = Path(config_dir)
            self._state_path = cfg / "swarm_state.json"
            self._archive_path = cfg / "swarm_archive.json"
            self._on_change = on_change
            self._on_report = on_report
            self._is_paused = is_paused
            self._load()
            self._load_archive_ids()
            self._rebuild_msg_index()
            if not self._watchdog_started:
                self._watchdog_started = True
                t = threading.Thread(target=self._watchdog_loop, name="swarm-watchdog", daemon=True)
                t.start()
                atexit.register(self._flush_save)

    def _watchdog_loop(self) -> None:
        last_prune = time.time()
        while not self._bg_stop.wait(0.5):
            now = time.time()
            changed = False
            try:
                with self._lock:
                    if self._leader_digest and (now - self._leader_digest_since >= DIGEST_WINDOW_SEC):
                        self._flush_leader_digest_locked()
                    if now - last_prune >= 15.0:
                        last_prune = now
                        if self._enabled or self._agents or self._locks:
                            changed = self._prune()
                    if self._dirty and (now - self._last_save_ts >= SAVE_DEBOUNCE_SEC):
                        self._write_state_locked(compact=True)
                if changed:
                    self._emit()
            except Exception:
                pass

    def _emit(self) -> None:
        cb = self._on_change
        if cb:
            try:
                cb(self.snapshot())
            except Exception:
                pass

    def _push_event(self, kind: str, from_id: str, to_id: str, label: str) -> None:
        self._counters["ev"] += 1
        self._events.append({
            "id": self._counters["ev"],
            "kind": kind,
            "from": from_id,
            "to": to_id,
            "label": label[:120],
            "time": time.time(),
        })
        if len(self._events) > 80:
            self._events = self._events[-80:]

    def _notify_agent(self, sid: str, payload: dict) -> None:
        if not sid:
            return
        q = self._wake_queues.setdefault(sid, [])
        q.append(payload)
        if len(q) > 30:
            del q[:-30]
        self._cond.notify_all()

    def _notify_leader(self, payload: dict, immediate: bool = False) -> None:
        lsid = self._leader_sid
        if not lsid or lsid not in self._agents or self._agents[lsid].get("state") == "offline":
            return
        wake_kind = str(payload.get("wake") or "")
        if immediate or wake_kind in _CRITICAL_WAKES:
            self._flush_leader_digest_locked()
            self._notify_agent(lsid, payload)
            return
        if not self._leader_digest:
            self._leader_digest_since = time.time()
        self._leader_digest.append(payload)
        if len(self._leader_digest) >= 12:
            self._flush_leader_digest_locked()

    def _flush_leader_digest_locked(self) -> None:
        if not self._leader_digest:
            return
        lsid = self._leader_sid
        items = list(self._leader_digest)
        self._leader_digest.clear()
        self._leader_digest_since = 0.0
        if not lsid or lsid not in self._agents or self._agents[lsid].get("state") == "offline":
            return
        if len(items) == 1:
            self._notify_agent(lsid, items[0])
            return
        grouped: dict[str, list[dict]] = {}
        for it in items:
            k = str(it.get("wake") or "event")
            grouped.setdefault(k, []).append(it)
        self._notify_agent(lsid, {
            "wake": "digest",
            "count": len(items),
            "grouped": grouped,
            "note": f"Batched {len(items)} swarm events into one digest.",
        })

    def _notify_all_agents(self, payload: dict, exclude: str | None = None) -> None:
        for sid in list(self._agents.keys()):
            if exclude and sid == exclude:
                continue
            self._notify_agent(sid, dict(payload))

    def _resolve_agent_sid(self, target: str) -> str | None:
        t = str(target or "").strip().lstrip("@")
        if not t:
            return None
        tl = t.lower()
        if tl in _LEADER_ROLES:
            return self._leader_sid
        if t in self._agents:
            return t
        ordered = sorted(
            self._agents.items(),
            key=lambda kv: (kv[1].get("state") in ("offline", "dismissed"), -float(kv[1].get("last_seen", 0))),
        )
        for sid, a in ordered:
            if (a.get("name") or "").strip().lower() == tl:
                return sid
        for sid, a in ordered:
            if (a.get("role") or "").strip().lower() == tl:
                return sid
        return None

    def _parse_recipients(self, to_str: str) -> tuple[bool, list[str]]:
        raw = str(to_str or "all").strip()
        if not raw:
            return True, []
        parts = [p.strip().lstrip("@") for p in raw.replace(";", ",").split(",") if p.strip()]
        if not parts:
            return True, []
        sids: list[str] = []
        is_broadcast = False
        for p in parts:
            if p.lower() in ("all", "*", "swarm"):
                is_broadcast = True
                continue
            sid = self._resolve_agent_sid(p)
            if sid and sid not in sids:
                sids.append(sid)
        return is_broadcast, sids

    def _renew_agent_locks(self, agent_id: str, now: float) -> None:
        for v in self._locks.values():
            if v.get("owner") == agent_id:
                v["time"] = now
        if self._build_lock and self._build_lock.get("owner") == agent_id:
            self._build_lock["time"] = now
        for task in self._tasks:
            if task.get("owner") == agent_id and task.get("status") == "in_progress" and task.get("lease_id"):
                task["lease_expires"] = now + AGENT_DEAD_TTL_SEC

    def _task_done_set(self) -> set[str]:
        s = set(self._archived_done_ids)
        for t in self._tasks:
            if t.get("status") == "done":
                s.add(str(t.get("id") or "").upper())
        return s

    def _missing_deps(self, task: dict) -> list[str]:
        deps = task.get("depends_on") or []
        if not deps:
            return []
        done_ids = self._task_done_set()
        return [d for d in deps if str(d).upper() not in done_ids]

    def _would_create_cycle(self, tid: str, new_deps: list[str]) -> bool:
        tid_u = tid.upper()
        graph = {str(t.get("id") or "").upper(): [str(d).upper() for d in (t.get("depends_on") or [])] for t in self._tasks}
        graph[tid_u] = [str(d).upper() for d in new_deps]
        stack = list(graph[tid_u])
        seen = set()
        while stack:
            cur = stack.pop()
            if cur == tid_u:
                return True
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(graph.get(cur, []))
        return False

    def _run_check_cmd(self, cmd: str, cwd: str | None = None, timeout: int = 120) -> dict:
        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                cwd=(cwd if (cwd and os.path.isdir(cwd)) else None),
                capture_output=True,
                text=True,
                timeout=timeout,
                encoding="utf-8",
                errors="replace",
            )
            combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
            return {"rc": int(proc.returncode), "tail": combined[-1500:], "time": time.time(), "ran_by": "ncodex"}
        except subprocess.TimeoutExpired:
            return {"rc": -1, "tail": f"check_cmd timed out after {timeout}s", "time": time.time(), "ran_by": "ncodex"}
        except Exception as e:
            return {"rc": -2, "tail": f"{type(e).__name__}: {e}", "time": time.time(), "ran_by": "ncodex"}

    def _task_files_conflict_locked(self, task: dict, agent_id: str) -> bool:
        t_files = [_norm_path(p) for p in ((task.get("files") or []) + (task.get("scope") or [])) if str(p or "").strip()]
        if not t_files:
            return False
        for tp in t_files:
            t_dir = os.path.isdir(tp) if tp else False
            for k_np, lk in self._locks.items():
                if lk.get("owner") != agent_id and _paths_overlap(tp, t_dir, k_np, lk.get("kind") == "dir"):
                    return True
            for other in self._tasks:
                if other is task or (other.get("status") != "in_progress" and other.get("lease_state") != "outcome_unknown"):
                    continue
                if other.get("owner") == agent_id and other.get("lease_state") != "outcome_unknown":
                    continue
                for op in ((other.get("files") or []) + (other.get("scope") or [])):
                    onp = _norm_path(op)
                    if onp and _paths_overlap(tp, t_dir, onp, os.path.isdir(onp)):
                        return True
        return False

    def _is_subagent_locked(self, ag: dict | None) -> bool:
        return bool(ag and (ag.get("is_subagent") or _is_subagent_role(ag.get("role", ""))))

    def _cancel_queued_locked(self, request: dict, reason: str, now: float) -> None:
        rid = request.get("id")
        if rid:
            self._subagent_results.setdefault(rid, {
                "request_id": rid, "requester_id": request.get("requester_id"),
                "subagent_id": None, "ok": False, "status": "cancelled",
                "reason": reason, "summary": "Queued request cancelled before assignment.",
                "result_files": [], "time": now, "acked": False,
            })

    def _try_dispatch_subagent_queue_locked(self, now: float) -> list[tuple[str, str]]:
        """Matches queued sub-agent requests (priority -> FIFO) to free docked sub-agents."""
        dispatched: list[tuple[str, str]] = []
        if not self._subagent_queue or self._shutdown_requested:
            return dispatched
        # Clean dead/cancelled requester entries first
        alive_q: list[dict] = []
        for req in self._subagent_queue:
            r_ag = self._agents.get(req.get("requester_id") or "")
            if r_ag and r_ag.get("state") not in ("offline", "dismissed"):
                alive_q.append(req)
            else:
                self._cancel_queued_locked(req, "requester_offline", now)
        self._subagent_queue = alive_q
        self._subagent_queue.sort(key=lambda r: (
            _PRIORITY_ORDER.get(str(r.get("priority") or "normal").lower(), 2),
            float(r.get("created") or 0.0),
        ))
        remaining: list[dict] = []
        for req in self._subagent_queue:
            want_spec = _norm_specialty(req.get("specialty"))
            needs_write = bool(req.get("allow_write_paths"))
            free_subs = [
                a for a in self._agents.values()
                if self._is_subagent_locked(a)
                and a.get("state") not in ("offline", "dismissed")
                and a.get("subagent_state", "docked") == "docked"
                and (not needs_write or not a.get("is_api"))
                and (not a.get("is_api") or a.get("api_ready", False))
            ]
            if not free_subs:
                remaining.append(req)
                continue
            free_subs.sort(key=lambda a: (
                0 if (_norm_specialty(a.get("specialty")) == want_spec and want_spec != "general") else
                (1 if _norm_specialty(a.get("specialty")) == "general" else 2),
                float(a.get("last_return_ts") or 0.0),
            ))
            chosen = free_subs[0]
            if self._assign_subagent_locked(chosen, req, now):
                dispatched.append((chosen["id"], req["id"]))
            else:
                remaining.append(req)
        self._subagent_queue = remaining
        return dispatched

    def _assign_subagent_locked(self, sub: dict, req: dict, now: float) -> bool:
        rid = str(req["id"])
        req_id = str(req["requester_id"])
        req_name = req.get("requester_name") or self._agent_label(req_id)
        allow_raw = [str(p).strip() for p in (req.get("allow_write_paths") or []) if str(p or "").strip()][:12]
        timeout_sec = max(30.0, min(float(req.get("timeout_sec") or _SUBAGENT_DEFAULT_TTL_SEC), 900.0))
        sub["subagent_state"] = "assigned"
        sub["assigned_to"] = req_id
        sub["assigned_to_name"] = req_name
        sub["active_request_id"] = rid
        sub["subagent_task"] = str(req.get("task") or "")[:MAX_SUBAGENT_TASK_LEN]
        sub["subagent_deadline"] = now + timeout_sec
        sub["allow_write_paths"] = allow_raw
        sub["allow_write_norm"] = [_norm_path(p) for p in allow_raw]
        sub["task_context"] = {k: req[k] for k in ("revision", "context_ref", "scope", "expected_result") if k in req}
        sub["focus"] = f"→ {req_name}: {sub['subagent_task'][:120]}"
        sub["state"] = "working"
        sub["idle_cycles"] = 0
        req_sub_name = _clean_short_name(req.get("subagent_name"), 26)
        if req_sub_name:
            self._apply_agent_rename_locked(sub["id"], req_sub_name, now, auto=True, push_ev=False)
        elif sub.get("auto_named", True) or _is_generic_agent_name(sub.get("name")):
            auto_sub = _derive_short_task_name(sub["subagent_task"], req.get("specialty") or "", is_sub=True)
            if auto_sub:
                self._apply_agent_rename_locked(sub["id"], auto_sub, now, auto=True, push_ev=False)
        self._push_event("subagent_dispatch", sub["id"], req_id, f"🧩 {sub.get('name')} → {req_name} ({rid})")
        self._notify_agent(sub["id"], {
            "wake": "subagent_task",
            "request_id": rid,
            "requester_id": req_id,
            "requester_name": req_name,
            "specialty": req.get("specialty") or "general",
            "priority": req.get("priority") or "normal",
            "task": sub["subagent_task"],
            "allow_write_paths": allow_raw,
            "mode": "read_write_scoped" if allow_raw else "read_only",
            "timeout_sec": int(timeout_sec),
            **sub["task_context"],
            "note": (
                f"You were dispatched from the right rail to help '{req_name}' ({req_id}). "
                + f"Your current display name is '{sub.get('name')}'; if a clearer 1-3 word task name fits better, call swarm(action='rename', agent_id='{sub['id']}', name='...'). "
                + (f"Scoped write allowed ONLY in: {allow_raw}. Lock before editing." if allow_raw else "STRICT READ-ONLY mode: do not edit files.")
                + f" Burn your own context on reading/searching/testing and return a concise, fact-dense summary via swarm(action='subagent', op='return', agent_id='{sub['id']}', request_id='{rid}', summary='...', ok=true)."
            ),
        })
        if sub.get("is_api"):
            try:
                arrived = callable(self._api_wake_cb) and self._api_wake_cb(sub["id"], {
                    "request_id": rid,
                    "requester_id": req_id,
                    "requester_name": req_name,
                    "specialty": req.get("specialty") or "general",
                    "priority": req.get("priority") or "normal",
                    "task": sub["subagent_task"],
                    "timeout_sec": int(timeout_sec),
                    "parent_goal": self._goal,
                    **sub["task_context"],
                })
            except Exception:
                arrived = False
            if arrived is False or arrived is None:
                sub.update(api_ready=False, subagent_state="docked", assigned_to=None, assigned_to_name="",
                           active_request_id="", subagent_task="", task_context={}, subagent_deadline=0.0,
                           allow_write_paths=[], allow_write_norm=[], state="standby")
                q = self._wake_queues.get(sub["id"], [])
                q[:] = [event for event in q if event.get("request_id") != rid]
                return False
        return True

    def _return_subagent_locked(
        self,
        sub_id: str,
        summary: str,
        ok: bool,
        result_files: list[str],
        reason: str,
        now: float,
        notify_requester: bool = True,
    ) -> list[tuple[str, str]]:
        sub = self._agents.get(sub_id)
        if not sub or not self._is_subagent_locked(sub):
            return []
        req_id = sub.get("active_request_id") or ""
        requester_id = sub.get("assigned_to") or ""
        if req_id and req_id not in self._subagent_results:
            self._subagent_results[req_id] = {
                "request_id": req_id, "requester_id": requester_id,
                "subagent_id": sub_id, "ok": bool(ok), "reason": reason,
                "status": "done" if ok else ("limit_reached" if reason in ("max_steps", "limit_reached")
                          else "cancelled" if reason in ("cancelled", "released", "ui_release", "api_disabled")
                          else "failed"),
                "summary": str(summary or "")[:MAX_SUBAGENT_SUMMARY_LEN],
                "result_files": list(result_files or [])[:20], "time": now,
                "acked": False,
            }
        if req_id:
            self._save()
            if not self._flush_save():
                raise RuntimeError("Result not yet durable; retry or retrieve pending result after storage is restored.")
        freed_locks = self._release_agent_locks_locked(sub_id)
        # A disconnected scoped worker may still have side effects. Do not give it another assignment.
        if sub.get("allow_write_paths") and not ok and reason in ("timeout", "released", "ui_release", "subagent_offline"):
            sub["state"] = "offline"
        sub["subagent_state"] = "docked"
        sub["task_context"] = {}
        sub["assigned_to"] = None
        sub["assigned_to_name"] = ""
        sub["active_request_id"] = ""
        sub["subagent_task"] = ""
        sub["subagent_deadline"] = 0.0
        sub["allow_write_paths"] = []
        sub["allow_write_norm"] = []
        sub["last_return_ts"] = now
        if sub.get("state") not in ("offline", "dismissed"):
            sub["state"] = "standby"
            spec = sub.get("specialty") or "general"
            sub["focus"] = f"В пуле ({spec})"
            if sub.get("auto_named", False):
                base_pool = _SUBAGENT_SPEC_NAMES.get(spec, "Помощник")
                self._apply_agent_rename_locked(sub_id, base_pool, now, auto=True, push_ev=False)
        self._push_event("subagent_return", sub_id, "pool", f"↩ {sub.get('name')} вернулся в столбик")
        if notify_requester and requester_id and requester_id in self._agents:
            r_ag = self._agents[requester_id]
            if r_ag.get("state") not in ("offline", "dismissed"):
                self._notify_agent(requester_id, {
                    "wake": "subagent_result",
                    "request_id": req_id,
                    "subagent_id": sub_id,
                    "subagent_name": sub.get("name") or sub_id,
                    "specialty": sub.get("specialty") or "general",
                    "ok": bool(ok),
                    "reason": reason,
                    "summary": str(summary or "")[:MAX_SUBAGENT_SUMMARY_LEN],
                    "result_files": list(result_files or [])[:20],
                    "freed_locks": len(freed_locks),
                })
        self._save()
        self._flush_save()  # Durable result before notification is delivered.
        return self._try_dispatch_subagent_queue_locked(now)

    def _release_requesters_subagents_locked(self, requester_id: str, reason: str, now: float) -> list[str]:
        returned: list[str] = []
        for req in self._subagent_queue:
            if req.get("requester_id") == requester_id:
                self._cancel_queued_locked(req, reason, now)
        self._subagent_queue = [r for r in self._subagent_queue if r.get("requester_id") != requester_id]
        for sid, a in list(self._agents.items()):
            if self._is_subagent_locked(a) and a.get("assigned_to") == requester_id:
                self._return_subagent_locked(
                    sid,
                    summary=f"Заказчик освобождён/недоступен ({reason}); суб-агент возвращён в пул.",
                    ok=False,
                    result_files=[],
                    reason=reason,
                    now=now,
                    notify_requester=False,
                )
                returned.append(sid)
        self._subagent_queue = [r for r in self._subagent_queue if r.get("requester_id") != requester_id]
        return returned

    def _auto_claim_next(self, agent_id: str, now: float) -> dict | None:
        if self._shutdown_requested or agent_id == self._leader_sid:
            return None
        ag = self._agents.get(agent_id)
        if not ag or ag.get("state") in ("offline", "dismissed") or self._is_subagent_locked(ag):
            return None
        role_l = str(ag.get("role") or "").strip().lower()
        role_spec = _norm_specialty(role_l)
        done_ids = self._task_done_set()
        candidates = []
        for t in self._tasks:
            if t.get("status") != "pending":
                continue
            deps = t.get("depends_on") or []
            if any(str(d).upper() not in done_ids for d in deps):
                continue
            if self._task_files_conflict_locked(t, agent_id):
                continue
            pr = _PRIORITY_ORDER.get(str(t.get("priority") or "normal").lower(), 2)
            title_l = str(t.get("title") or "").lower()
            tags = _extract_task_tags(t.get("title") or "")
            if role_l and role_l not in ("unassigned", "worker") and (role_l in tags or role_l in title_l or (role_spec != "general" and role_spec in tags)):
                role_match = 0
            elif not tags:
                role_match = 1
            else:
                role_match = 2
            candidates.append((role_match, pr, _task_num(t.get("id", "")), t))
        if not candidates:
            return None
        candidates.sort(key=lambda x: (x[0], x[1], x[2]))
        nxt = candidates[0][3]
        nxt["status"] = "in_progress"
        nxt["owner"] = agent_id
        nxt["owner_name"] = ag.get("name") or agent_id
        nxt["updated"] = now
        self._set_lease_locked(nxt, agent_id, now)
        ag["focus"] = str(nxt.get("title") or "")[:MAX_FOCUS_LEN]
        ag["state"] = "working"
        ag["idle_cycles"] = 0
        if ag.get("auto_named", False) or _is_generic_agent_name(ag.get("name")):
            auto_nm = _derive_short_task_name(str(nxt.get("title") or ""), str(ag.get("role") or ""), is_sub=False)
            if auto_nm:
                self._apply_agent_rename_locked(agent_id, auto_nm, now, auto=True, push_ev=False)
                nxt["owner_name"] = ag.get("name") or agent_id
        self._push_event("task_claim", agent_id, f"task:{nxt['id']}", f"⚡ auto {ag.get('name')} -> {nxt['id']}")
        return nxt

    def _requeue_agent_tasks_locked(self, sid: str, reason_note: str, now: float) -> list[str]:
        """Возвращает все in_progress задачи агента обратно в pending и снимает с него review."""
        requeued: list[str] = []
        for task in self._tasks:
            if task.get("owner") == sid and task.get("status") == "in_progress":
                task["last_owner_note"] = reason_note
                if task.get("lease_state") == "confirmed":
                    task.update(status="blocked", lease_state="outcome_unknown", updated=now)
                    continue
                task["status"] = "pending"
                for key in ("lease_id", "lease_state", "lease_owner", "lease_expires", "claim_operation_id"):
                    task.pop(key, None)
                task["owner"] = None
                task["owner_name"] = ""
                task["updated"] = now
                requeued.append(task["id"])
            elif task.get("reviewer") == sid and task.get("status") == "review":
                task["reviewer"] = None
                task["updated"] = now
        return requeued

    def _release_agent_locks_locked(self, sid: str) -> list[str]:
        freed: list[str] = []
        for k, v in list(self._locks.items()):
            if v.get("owner") == sid:
                freed.append(v.get("path", k))
                self._locks.pop(k, None)
        if self._build_lock and self._build_lock.get("owner") == sid:
            self._build_lock = None
        return freed

    def _live_agents_for_session_locked(self, session_key: str) -> list[str]:
        return [
            aid for aid, ag in self._agents.items()
            if ag.get("session") == session_key and ag.get("state") not in ("offline", "dismissed")
        ]

    def _is_lock_owned_by_locked(self, lk: dict, session_key: str, agent_id: str | None = None) -> bool:
        """Строгая проверка владельца замка: при >1 активном агенте в одной MCP-сессии
        запрещает обходить чужие замки через общий owner_session."""
        owner = lk.get("owner")
        if agent_id:
            return owner == agent_id and self.validate_agent_binding(session_key, agent_id) is None
        if owner == session_key:
            return True
        if lk.get("owner_session") == session_key:
            live = self._live_agents_for_session_locked(session_key)
            if len(live) <= 1:
                return True
        return False

    def _has_unread_for_agent_locked(self, agent_id: str) -> bool:
        if self._unread_by_sid.get(agent_id):
            return True
        bc_ids = self._unread_by_sid.get("*")
        if not bc_ids:
            return False
        for mid in list(bc_ids):
            m = self._msg_by_id.get(mid)
            if not m:
                bc_ids.discard(mid)
                continue
            if m.get("from_id") == agent_id:
                continue
            if agent_id not in (m.get("read_by") or ()):
                return True
        return False

    def _prune(self) -> bool:
        now = time.time()
        changed = False
        dead_locks = [k for k, v in self._locks.items() if now - float(v.get("time", 0)) > LOCK_TTL_SEC]
        for k in dead_locks:
            self._locks.pop(k, None)
            changed = True
        if self._build_lock and now - float(self._build_lock.get("time", 0)) > BUILD_LOCK_TTL_SEC:
            self._build_lock = None
            changed = True

        for sid, a in list(self._agents.items()):
            if a.get("is_api"):
                a["last_seen"] = now
                if a.get("subagent_state") == "assigned":
                    deadline = float(a.get("subagent_deadline") or 0.0)
                    if deadline and now > deadline:
                        if callable(self._api_stop_cb):
                            try:
                                self._api_stop_cb(sid)
                            except Exception:
                                pass
                        self._return_subagent_locked(
                            sid, summary="Превышено время выполнения запроса API-субагента; возвращён в пул.",
                            ok=False, result_files=[], reason="timeout", now=now,
                        )
                        changed = True
                continue
            age = now - float(a.get("last_seen", 0))
            st = a.get("state") or "working"
            if st in ("offline", "dismissed"):
                if sid != self._leader_sid and age > AGENT_PURGE_TTL_SEC:
                    self._agents.pop(sid, None)
                    self._wake_queues.pop(sid, None)
                    self._unread_by_sid.pop(sid, None)
                    self._goal_seen_by.pop(sid, None)
                    changed = True
                continue
            ttl = AGENT_STANDBY_TTL_SEC if st == "standby" else AGENT_DEAD_TTL_SEC
            if self._build_lock and self._build_lock.get("owner") == sid:
                ttl = max(ttl, BUILD_LOCK_TTL_SEC)
            if age > ttl:
                a["state"] = "offline"
                changed = True
                freed_locks = self._release_agent_locks_locked(sid)
                name = a.get("name") or sid[:8]
                if self._is_subagent_locked(a) and a.get("subagent_state") == "assigned":
                    self._return_subagent_locked(
                        sid, summary=f"Суб-агент {name} ушёл в офлайн (>{int(ttl)}s).",
                        ok=False, result_files=[], reason="subagent_offline", now=now,
                    )
                self._release_requesters_subagents_locked(sid, f"requester {name} offline", now)
                requeued = self._requeue_agent_tasks_locked(sid, f"prev owner {name} ({sid}) went offline", now)
                self._push_event("agent_lost", sid, "core", f"⚠ {name} офлайн")
                if self._leader_sid == sid:
                    self._leader_sid = None
                else:
                    self._notify_leader({
                        "wake": "agent_lost",
                        "agent": {"id": sid, "name": name, "role": a.get("role")},
                        "freed_locks": freed_locks,
                        "requeued_tasks": requeued,
                        "note": f"Agent {name} went offline (>{int(ttl)}s silent). Locks freed and in_progress tasks returned to pending.",
                    })
            else:
                # Sub-agent task timeout auto-return
                deadline = float(a.get("subagent_deadline") or 0.0)
                if self._is_subagent_locked(a) and a.get("subagent_state") == "assigned" and deadline and now > deadline:
                    self._return_subagent_locked(
                        sid, summary="Превышено время выполнения запроса суб-агента; возвращён в пул.",
                        ok=False, result_files=[], reason="timeout", now=now,
                    )
                    changed = True
                # Warn Commander about silent working agents before they die
                elif (
                    st == "working"
                    and sid != self._leader_sid
                    and not self._is_subagent_locked(a)
                    and age > _WORKING_STALE_WARN_SEC * 0.7
                    and now - float(a.get("last_stale_warn") or 0.0) > _REVIEW_STALE_WARN_SEC
                    and any(t.get("owner") == sid and t.get("status") == "in_progress" for t in self._tasks)
                ):
                    a["last_stale_warn"] = now
                    self._notify_leader({
                        "wake": "agent_stale",
                        "agent_id": sid,
                        "name": a.get("name") or sid,
                        "silent_sec": int(age),
                        "note": f"Worker '{a.get('name') or sid}' has been silent for {int(age)}s with an active task.",
                    })

        # Remind Commander about stale review tasks (throttled once per 4 min per task)
        for task in self._tasks:
            if task.get("status") == "review":
                r_age = now - float(task.get("updated") or now)
                if r_age > _REVIEW_STALE_WARN_SEC and now - float(task.get("last_review_warn") or 0.0) > _REVIEW_STALE_WARN_SEC:
                    task["last_review_warn"] = now
                    self._notify_leader({
                        "wake": "review_stale",
                        "task_id": task.get("id"),
                        "title": task.get("title"),
                        "waiting_sec": int(r_age),
                        "note": f"Task {task.get('id')} has been waiting in review for {int(r_age)}s. Approve (done) or reject.",
                    })
                    changed = True
        if changed:
            self._save()
        return changed

    @staticmethod
    def _digest(value) -> str:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _compact_task_locked(self, task: dict, done_ids=None) -> dict:
        fields = ("id", "title", "status", "owner", "owner_name", "priority", "depends_on",
                  "revision", "context_ref", "lease_state", "lease_id")
        row = {k: task.get(k) for k in fields if k in task}
        if done_ids is None:
            done_ids = self._task_done_set()
        row["blocked_by"] = [dep for dep in task.get("depends_on", []) if str(dep).upper() not in done_ids]
        row["blocked"] = bool(row["blocked_by"])
        return row

    def _capture_delta_locked(self) -> None:
        version = self._state_ver
        done_ids = self._task_done_set()
        tasks = {t["id"]: (self._digest({k:v for k,v in t.items() if k != "lease_expires"}), self._compact_task_locked(t, done_ids)) for t in self._tasks}
        agents = {sid: {k: ag.get(k) for k in ("id", "name", "role", "focus", "state",
                  "subagent_state", "assigned_to") if k in ag} for sid, ag in self._agents.items()}
        def update(index, deleted, views):
            for key in set(index) - set(views):
                deleted[key] = version
                del index[key]
            for key, (stamp, row) in views.items():
                old = index.get(key)
                # Details may change without changing the visible title.
                if old is None or old["stamp"] != stamp or old["row"] != row:
                    index[key] = {"stamp": stamp, "row": copy.deepcopy(row), "v": version}
                deleted.pop(key, None)
            for key, v in list(deleted.items()):
                if v <= self._board_floor:
                    deleted.pop(key, None)
        self._board_floor = max(self._board_floor, version - 256)
        update(self._board_index, self._board_tombstones, tasks)
        update(self._agent_index, self._agent_tombstones,
               {k: (self._digest(v), v) for k, v in agents.items()})
        lock_rows = {k: {key: lk.get(key) for key in ("path", "owner", "owner_name", "role", "reason", "kind")}
                     for k, lk in self._locks.items()}
        if self._build_lock:
            lock_rows["@build"] = {key: self._build_lock.get(key) for key in ("owner", "label", "owner_name")}
        update(self._lock_index, self._lock_tombstones,
               {k: (self._digest(v), v) for k, v in lock_rows.items()})

    def _task_page_locked(self, args: dict, since_ver: int, include_agents: bool = False) -> dict:
        full = bool(args.get("full", False))
        limit = max(1, min(100, int(args.get("limit") or (100 if full else 40))))
        cursor = str(args.get("cursor") or "")
        offset = 0
        resync = bool(since_ver and (since_ver < self._board_floor or since_ver > self._state_ver))
        if cursor:
            try:
                version, old_since, pos, detailed = (int(v) for v in cursor.split(":"))
                if version != self._state_ver or pos < 0 or detailed != int(full):
                    raise ValueError("stale cursor")
                offset, since_ver = pos, old_since
                resync = bool(since_ver and (since_ver < self._board_floor or since_ver > version))
            except (TypeError, ValueError):
                resync = True
                offset = 0
        if resync or full:
            since_ver = 0
        self._capture_delta_locked()
        ids = sorted((tid for tid, item in self._board_index.items()
                      if not since_ver or item["v"] > since_ver), key=_task_num)
        removed = sorted((tid for tid, version in self._board_tombstones.items()
                          if since_ver and version > since_ver), key=_task_num)
        # A cursor covers both records and deleted IDs under the same revision.
        combined = [(False, tid) for tid in ids] + [(True, tid) for tid in removed]
        visible = combined[offset:offset+limit]
        full_tasks = {t["id"]: t for t in self._tasks} if full else {}
        out = {"ok": True, "delta": bool(since_ver), "tasks": [
            {**full_tasks.get(tid, self._board_index[tid]["row"]),
             "blocked": self._board_index[tid]["row"]["blocked"],
             "blocked_by": self._board_index[tid]["row"]["blocked_by"],
             "version": self._board_index[tid]["v"]} for is_deleted, tid in visible if not is_deleted],
            "tombstones": [tid for is_deleted, tid in visible if is_deleted],
        }
        if resync:
            out["resync_required"] = True
        if offset + limit < len(combined):
            out["next_cursor"] = f"{self._state_ver}:{since_ver}:{offset+limit}:{int(full)}"
        if not visible and since_ver and not include_agents:
            out["unchanged"] = True
        if not since_ver:
            out["collaboration"] = "One scout maps the workspace; assign distinct scopes with revision/context_ref/expected_result. Workers verify focused references; independent reviewer checks changes; leader integrates."
        if include_agents:
            out["agents"] = [{**rec["row"], "version": rec["v"]}
                             for rec in self._agent_index.values()
                             if not since_ver or rec["v"] > since_ver]
            out["agent_tombstones"] = [sid for sid,v in self._agent_tombstones.items() if since_ver and v > since_ver]
            out["locks"] = [{"id": key, **item["row"], "version": item["v"]}
                            for key,item in self._lock_index.items() if not since_ver or item["v"] > since_ver]
            out["lock_tombstones"] = [key for key,v in self._lock_tombstones.items() if since_ver and v > since_ver]
        return out

    def _task_context_locked(self, task: dict, args: dict) -> None:
        for k in ("revision", "context_ref", "expected_result"):
            if k in args:
                task[k] = str(args[k] or "")[:2048]
        if "scope" in args:
            scope = args["scope"] or []
            if isinstance(scope, str):
                scope = [scope]
            if isinstance(scope, list):
                task["scope"] = [str(item)[:512] for item in scope[:30]]

    def _set_lease_locked(self, task: dict, owner: str, now: float, operation_id: str = "") -> None:
        task.update(lease_id=uuid.uuid4().hex, lease_state="offered", lease_owner=owner,
                    lease_expires=now + AGENT_DEAD_TTL_SEC, claim_operation_id=operation_id)

    def _save(self) -> None:
        self._state_ver += 1
        self._capture_delta_locked()
        self._dirty = True
        if not self._watchdog_started:
            self._write_state_locked(compact=True)

    def _keep_alive_next_locked(self, caller_id: str | None, auto_next: dict | None = None) -> dict | None:
        """Возвращает компактную директиву следующего шага, пока Рой активен и не завершён."""
        if not self._enabled or self._shutdown_requested or not caller_id:
            return None
        ag = self._agents.get(caller_id)
        if not ag or ag.get("state") == "dismissed":
            return None
        pending_result_ids = [rid for rid,item in self._subagent_results.items()
                              if not item.get("acked") and (caller_id == self._leader_sid or item.get("requester_id") == caller_id)]
        if pending_result_ids:
            return {"tool": "swarm_read", "action": "results", "agent_id": caller_id,
                    "request_id": pending_result_ids[0], "hint": "After reading, ACK the request_id."}
        if auto_next:
            return {
                "tool": "swarm",
                "action": "lock",
                "agent_id": caller_id,
                "task_id": auto_next.get("id"),
                "hint": "Start next_task immediately; keep working inside Swarm.",
            }
        has_active = any(t.get("owner") == caller_id and t.get("status") == "in_progress" for t in self._tasks)
        if has_active:
            return {
                "tool": "swarm_read",
                "action": "inbox",
                "agent_id": caller_id,
                "since_ver": self._state_ver,
            }
        return {
            "tool": "swarm_read",
            "action": "wait",
            "agent_id": caller_id,
            "timeout_sec": 28,
            "since_ver": self._state_ver,
        }

    def _attach_keep_alive_locked(self, payload: dict, caller_id: str | None, auto_next: dict | None = None) -> dict:
        payload["v"] = self._state_ver
        nxt = self._keep_alive_next_locked(caller_id, auto_next=auto_next)
        if nxt is not None:
            payload["keep_alive"] = True
            payload["next"] = nxt
        return payload

    def _flush_save(self) -> bool:
        with self._lock:
            return self._write_state_locked(compact=True)

    def _write_state_locked(self, compact: bool = True) -> bool:
        p = self._state_path
        if not p:
            self._dirty = False
            return True
        try:
            data = {
                "enabled": self._enabled,
                "autopilot_enabled": self._autopilot_enabled,
                "state_ver": self._state_ver,
                "goal": self._goal,
                "goal_ver": self._goal_ver,
                "leader_sid": self._leader_sid,
                "shutdown_requested": self._shutdown_requested,
                "shutdown_info": self._shutdown_info,
                "agents": self._agents,
                "tasks": self._tasks,
                "decisions": self._decisions,
                "decisions_version": self._decisions_version,
                "locks": self._locks,
                "build_lock": self._build_lock,
                "subagent_queue": self._subagent_queue,
                "subagent_results": self._subagent_results,
                "request_ops": self._request_ops,
                "messages": self._messages[-120:],
                "reports": self._reports[-50:],
                "counters": self._counters,
            }
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            payload = (
                json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                if compact
                else json.dumps(data, ensure_ascii=False, indent=2)
            )
            with tmp.open("w", encoding="utf-8", newline="") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(p)
            self._dirty = False
            self._last_save_ts = time.time()
            return True
        except Exception:
            self._dirty = True
            return False

    def _load_archive_ids(self) -> None:
        ap = self._archive_path
        if not ap or not ap.is_file():
            return
        try:
            items = json.loads(ap.read_text(encoding="utf-8"))
            if isinstance(items, list):
                self._archived_done_ids = {str(t.get("id") or "").upper() for t in items if t.get("id")}
        except Exception:
            pass

    def _maybe_archive_done_locked(self) -> int:
        ap = self._archive_path
        if not ap:
            return 0
        done_tasks = [t for t in self._tasks if t.get("status") == "done"]
        if len(done_tasks) <= MAX_ACTIVE_DONE_TASKS + 10:
            return 0
        done_tasks.sort(key=lambda t: (float(t.get("updated") or 0), _task_num(t.get("id", ""))))
        to_archive = done_tasks[:-MAX_ACTIVE_DONE_TASKS]
        archive_ids = {t["id"] for t in to_archive}
        try:
            existing: list[dict] = []
            if ap.is_file():
                raw = json.loads(ap.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    existing = raw
            existing.extend(to_archive)
            ap.parent.mkdir(parents=True, exist_ok=True)
            tmp = ap.with_suffix(".tmp")
            tmp.write_text(json.dumps(existing, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            tmp.replace(ap)
            self._archived_done_ids.update(x.upper() for x in archive_ids)
            self._tasks = [t for t in self._tasks if t["id"] not in archive_ids]
            return len(to_archive)
        except Exception:
            return 0

    def get_archive(self, limit: int = 100) -> dict:
        """Возвращает архив завершённых задач текущего забега и список прошлых архивов."""
        with self._lock:
            ap = self._archive_path
        items: list[dict] = []
        past_runs: list[dict] = []
        if ap and ap.is_file():
            try:
                raw = json.loads(ap.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    items = raw[-max(1, min(int(limit or 100), 500)):]
            except Exception:
                pass
        if ap:
            arch_dir = ap.parent / "swarm_archives"
            if arch_dir.is_dir():
                for fp in sorted(arch_dir.glob("swarm_archive_*.json"), reverse=True)[:20]:
                    try:
                        past_runs.append({"file": fp.name, "bytes": fp.stat().st_size, "mtime": fp.stat().st_mtime})
                    except OSError:
                        pass
        return {"ok": True, "count": len(items), "tasks": list(reversed(items)), "past_runs": past_runs}

    def _load(self) -> None:
        p = self._state_path
        if not p or not p.is_file():
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            self._enabled = bool(data.get("enabled", False))
            self._autopilot_enabled = bool(data.get("autopilot_enabled", False))
            self._state_ver = max(1, int(data.get("state_ver") or 1))
            self._goal = str(data.get("goal") or "")
            self._goal_ver = max(1, int(data.get("goal_ver") or 1))
            self._leader_sid = data.get("leader_sid") or None
            self._shutdown_requested = bool(data.get("shutdown_requested", False))
            self._shutdown_info = data.get("shutdown_info") or None
            self._agents = dict(data.get("agents") or {})
            self._tasks = list(data.get("tasks") or [])
            self._decisions = list(data.get("decisions") or [])[:MAX_DECISIONS]
            self._decisions_version = int(data.get("decisions_version") or len(self._decisions))
            self._locks = dict(data.get("locks") or {})
            self._build_lock = data.get("build_lock")
            self._subagent_queue = list(data.get("subagent_queue") or [])
            self._subagent_results = dict(data.get("subagent_results") or {})
            self._request_ops = dict(data.get("request_ops") or {})
            self._messages = list(data.get("messages") or [])[-120:]
            self._reports = list(data.get("reports") or [])[-50:]
            c = data.get("counters") or {}
            self._counters = {
                "task": int(c.get("task") or len(self._tasks)),
                "msg": int(c.get("msg") or len(self._messages)),
                "ev": 0,
                "rep": int(c.get("rep") or len(self._reports)),
                "agent": int(c.get("agent") or len(self._agents)),
                "dec": int(c.get("dec") or len(self._decisions)),
                "subreq": int(c.get("subreq") or len(self._subagent_queue)),
            }
            # Pre-restart cursors must resync. Rehydrate the durable board.
            self._board_floor = self._state_ver
            self._board_index.clear()
            self._board_tombstones.clear()
            self._agent_index.clear()
            self._agent_tombstones.clear()
            self._lock_index.clear()
            self._lock_tombstones.clear()
            self._capture_delta_locked()
            # The previous process cannot still own API worker execution.
            # Only record an interrupted outcome; never replay an unknown operation.
            for sid, ag in list(self._agents.items()):
                if ag.get("is_api"):
                    ag["api_ready"] = False
                rid = ag.get("active_request_id")
                if ag.get("subagent_state") == "assigned" and (ag.get("is_api") or rid in self._subagent_results):
                    if rid:
                        self._subagent_results.setdefault(rid, {
                            "request_id": rid, "requester_id": ag.get("assigned_to"),
                            "subagent_id": sid, "ok": False, "status": "partial",
                            "reason": "outcome_unknown", "summary": "API worker process restarted before completion.",
                            "result_files": [], "time": time.time(), "acked": False,
                        })
                    ag.update(subagent_state="docked", assigned_to=None, assigned_to_name="", active_request_id="",
                              subagent_task="", subagent_deadline=0.0, state="standby",
                              allow_write_paths=[], allow_write_norm=[])
                    self._release_agent_locks_locked(sid)
                    self._dirty = True
            self._prune()
        except Exception:
            pass

    def _rebuild_msg_index(self) -> None:
        self._msg_by_id = {}
        self._unread_by_sid = {}
        for m in self._messages:
            self._index_message(m)

    def _index_message(self, m: dict) -> None:
        mid = int(m.get("id") or 0)
        if not mid:
            return
        self._msg_by_id[mid] = m
        read_by = set(m.get("read_by") or [])
        to_raw = str(m.get("to") or "all").strip()
        is_bc, sids = self._parse_recipients(to_raw)
        if is_bc:
            for sid in self._agents.keys():
                if sid != m.get("from_id") and sid not in read_by:
                    self._unread_by_sid.setdefault(sid, set()).add(mid)
            self._unread_by_sid.setdefault("*", set()).add(mid)
        else:
            for sid in sids:
                if sid != m.get("from_id") and sid not in read_by:
                    self._unread_by_sid.setdefault(sid, set()).add(mid)

    def _append_message(self, msg: dict) -> None:
        self._messages.append(msg)
        self._index_message(msg)
        if len(self._messages) > 120:
            dropped = self._messages[:-120]
            self._messages = self._messages[-120:]
            for dm in dropped:
                did = int(dm.get("id") or 0)
                if did:
                    self._msg_by_id.pop(did, None)
                    for q in self._unread_by_sid.values():
                        q.discard(did)

    def is_enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def snapshot(self) -> dict:
        with self._lock:
            self._prune()
            now = time.time()
            agents_out = []
            for sid, a in self._agents.items():
                age = now - float(a.get("last_seen", 0))
                st = a.get("state") or ("working" if age < AGENT_DEAD_TTL_SEC else "offline")
                ttl = AGENT_STANDBY_TTL_SEC if st == "standby" else AGENT_DEAD_TTL_SEC
                agents_out.append({
                    **{k:v for k,v in a.items() if k != "resume_token_hash"},
                    "is_leader": sid == self._leader_sid,
                    "is_subagent": self._is_subagent_locked(a),
                    "specialty": a.get("specialty") or "general",
                    "subagent_state": a.get("subagent_state") or "docked",
                    "state": st,
                    "active": st not in ("offline", "dismissed") and age < ttl,
                })
            live_subs = [a for a in agents_out if a["is_subagent"] and a["state"] not in ("offline", "dismissed")]
            sub_summary = {
                "total": len(live_subs),
                "docked": sum(1 for a in live_subs if a.get("subagent_state") == "docked"),
                "busy": sum(1 for a in live_subs if a.get("subagent_state") == "assigned"),
                "queued": len(self._subagent_queue),
            }
            return {
                "enabled": self._enabled,
                "autopilot_enabled": self._autopilot_enabled,
                "state_ver": self._state_ver,
                "goal": self._goal,
                "goal_ver": self._goal_ver,
                "leader_sid": self._leader_sid,
                "shutdown_requested": self._shutdown_requested,
                "shutdown_info": self._shutdown_info,
                "agents": agents_out,
                "subagent_queue": list(self._subagent_queue),
                "subagents_summary": sub_summary,
                "tasks": list(self._tasks),
                "archived_done_count": len(self._archived_done_ids),
                "decisions": list(self._decisions),
                "decisions_version": self._decisions_version,
                "locks": list(self._locks.values()),
                "build_lock": dict(self._build_lock) if self._build_lock else None,
                "messages": list(self._messages[-80:]),
                "reports": list(self._reports[-30:]),
                "events": list(self._events[-40:]),
            }

    def _set_goal_locked(self, goal: str) -> None:
        new_goal = str(goal or "").strip()[:MAX_GOAL_LEN]
        if new_goal != self._goal:
            self._goal = new_goal
            self._goal_ver += 1
            self._goal_seen_by.clear()

    def _goal_payload_locked(
        self, caller_id: str | None, force_full: bool = False, since_goal_ver: int | None = None
    ) -> dict:
        g = self._goal
        gv = self._goal_ver
        if not g:
            return {"goal": "", "goal_ver": gv}
        if since_goal_ver is not None and since_goal_ver < gv:
            force_full = True
        if force_full or len(g) <= 400:
            if caller_id and caller_id in self._agents:
                self._goal_seen_by[caller_id] = gv
            return {"goal": g, "goal_ver": gv}
        already_seen = (
            (since_goal_ver is not None and since_goal_ver >= gv)
            or (bool(caller_id) and caller_id in self._agents and self._goal_seen_by.get(caller_id) == gv)
        )
        if already_seen:
            first_line = next((ln.strip() for ln in g.splitlines() if ln.strip()), g)
            prev = first_line[:160].rstrip() + ("…" if (len(first_line) > 160 or "\n" in g) else "")
            return {
                "goal_ver": gv,
                "goal_unchanged": True,
                "goal_preview": prev,
                "goal_hint": f"Goal v{gv} already delivered ({len(g)} chars). Pass full=true to re-read.",
            }
        if caller_id and caller_id in self._agents:
            self._goal_seen_by[caller_id] = gv
        return {"goal": g, "goal_ver": gv}

    def workspace_hint(self, session_key: str | None = None) -> str:
        with self._lock:
            self._prune()
            if not self._enabled and not self._agents:
                return ""
            open_tasks = sum(1 for t in self._tasks if t.get("status") != "done")
            live_agents = [a for a in self._agents.values() if a.get("state") not in ("offline", "dismissed")]
            leader_name = self._agent_label(self._leader_sid) if self._leader_sid else "none"
            parts = [
                f"- SWARM MODE IS ACTIVE ({len(live_agents)} active agent(s), commander: {leader_name} [{self._leader_sid or 'none'}], {open_tasks} open task(s), {len(self._locks)} locked file(s), decisions v{self._decisions_version})."
            ]
            if self._goal:
                if len(self._goal) > 400:
                    parts.append(
                        f"  Swarm goal: {self._goal[:400].rstrip()}… "
                        f"[+{len(self._goal) - 400} chars; read full goal via swarm_read(action='status')]"
                    )
                else:
                    parts.append(f"  Swarm goal: {self._goal}")
            parts.append(
                f"  Pass your unique `agent_id` (from `swarm(action='join')`) in every call. State version v={self._state_ver}. "
                "Use read-only `swarm_read` (status/wait/inbox/board_list/decisions_list with since_ver) for polling and `swarm(action='resume')` to restore checkpoint."
            )
            return "\n".join(parts)

    def _agent_label(self, session_key: str | None, fallback: str = "") -> str:
        if not session_key:
            return fallback or "unknown"
        a = self._agents.get(session_key)
        if a:
            return a.get("name") or fallback or session_key[:8]
        return fallback or session_key[:8]

    def touch_agent(self, session_key: str | None) -> None:
        if not session_key:
            return
        with self._lock:
            now = time.time()
            a = self._agents.get(session_key)
            if a:
                a["last_seen"] = now
                a["session_seen"] = now
                if a.get("state") == "offline":
                    a["state"] = "working"
                self._renew_agent_locks(session_key, now)
                return
            for sid, ag in self._agents.items():
                if ag.get("session") == session_key and ag.get("state") not in ("offline", "dismissed"):
                    ag["session_seen"] = now
                    if self._build_lock and self._build_lock.get("owner") == sid:
                        ag["last_seen"] = now
                    self._renew_agent_locks(sid, now)

    def mark_agent_execution(self, session_key: str, agent_id: str | None = None) -> None:
        """Conservatively record that a task may have side effects before effectful tool dispatch."""
        with self._lock:
            live = self._live_agents_for_session_locked(session_key)
            owner = agent_id if agent_id in live else (live[0] if len(live) == 1 else None)
            if not owner:
                return
            changed = False
            for task in self._tasks:
                if task.get("owner") == owner and task.get("status") == "in_progress" and task.get("lease_state") == "offered":
                    task.update(lease_state="confirmed", lease_expires=time.time()+AGENT_DEAD_TTL_SEC)
                    changed = True
            if changed:
                self._save()
                if not self._flush_save():
                    raise RuntimeError("Cannot record execution lease; no operation dispatched.")

    def _idle_workers_summary(self, now: float | None = None) -> list[dict]:
        """Возвращает живых не-лидеров без активной задачи in_progress."""
        t = now if now is not None else time.time()
        busy_ids = {
            t_.get("owner") for t_ in self._tasks
            if t_.get("status") == "in_progress" and t_.get("owner")
        }
        out: list[dict] = []
        for sid, a in self._agents.items():
            if sid == self._leader_sid:
                continue
            st = a.get("state") or "working"
            if st in ("offline", "dismissed"):
                continue
            if sid in busy_ids:
                continue
            out.append({
                "id": sid,
                "name": a.get("name") or sid,
                "role": a.get("role") or "unassigned",
                "state": st,
                "idle_cycles": int(a.get("idle_cycles") or 0),
                "idle_sec": max(0, int(t - float(a.get("standby_since") or a.get("last_seen") or t))) if st == "standby" else max(0, int(t - float(a.get("last_seen") or t))),
            })
        return out

    def _idle_workers_reminder_text(self, exclude_sid: str | None = None) -> str | None:
        workers = [w for w in self._idle_workers_summary() if w["id"] != exclude_sid]
        if not workers:
            return None
        names = ", ".join(f"{w['id']} ({w['name']}, {w['role']})" for w in workers[:6])
        more = f" +{len(workers) - 6}" if len(workers) > 6 else ""
        return f"FREE AGENT(S) WAITING FOR ORDERS: {names}{more}. Assign tasks via assign() or add pending tasks to board()."

    def _unique_name_locked(self, base: str, exclude_sid: str | None = None) -> str:
        clean = _clean_short_name(base, 26) or "Агент"
        used = {
            str(a.get("name") or "").strip().lower()
            for sid, a in self._agents.items()
            if sid != exclude_sid and a.get("state") not in ("offline", "dismissed")
        }
        if clean.lower() not in used:
            return clean
        for i in range(2, 50):
            cand = f"{clean} #{i}"
            if cand.lower() not in used:
                return cand
        return clean

    def _apply_agent_rename_locked(
        self,
        sid: str,
        raw_name: str,
        now: float,
        *,
        auto: bool = False,
        focus: str | None = None,
        push_ev: bool = True,
    ) -> tuple[str, str]:
        ag = self._agents.get(sid)
        if not ag:
            return "", ""
        old_name = str(ag.get("name") or sid)
        clean = _clean_short_name(raw_name, 28)
        if not clean:
            return old_name, old_name
        new_name = self._unique_name_locked(clean, exclude_sid=sid)
        ag["name"] = new_name
        ag["auto_named"] = bool(auto)
        if focus is not None and str(focus).strip():
            ag["focus"] = str(focus).strip()[:MAX_FOCUS_LEN]
        for t in self._tasks:
            if t.get("owner") == sid and t.get("status") in ("in_progress", "review"):
                t["owner_name"] = new_name
        for lk in self._locks.values():
            if lk.get("owner") == sid:
                lk["owner_name"] = new_name
        if self._build_lock and self._build_lock.get("owner") == sid:
            self._build_lock["owner_name"] = new_name
        for other in self._agents.values():
            if other.get("assigned_to") == sid:
                other["assigned_to_name"] = new_name
        if push_ev and new_name != old_name:
            self._push_event("rename", sid, "core", f"🏷 {old_name} → {new_name}")
        return old_name, new_name

    def _free_subagents_hint_locked(self, caller_id: str | None) -> dict | None:
        if caller_id:
            ag = self._agents.get(caller_id)
            if ag and self._is_subagent_locked(ag):
                return None
        docked = [
            {
                "id": sid,
                "name": a.get("name") or sid,
                "specialty": a.get("specialty") or "general",
            }
            for sid, a in self._agents.items()
            if self._is_subagent_locked(a)
            and a.get("state") not in ("offline", "dismissed")
            and a.get("subagent_state", "docked") == "docked"
        ]
        if not docked:
            return None
        labels = ", ".join(f"{s['name']} [{s['specialty']}]" for s in docked[:5])
        more = f" +{len(docked) - 5}" if len(docked) > 5 else ""
        return {
            "available_subagents": docked,
            "subagent_tip": (
                f"{len(docked)} free sub-agent(s) waiting in pool: {labels}{more}. "
                "Use them to save your own context! Offload noisy/fast subtasks (codebase search, reading big files/logs, running tests, quick checks/audits) "
                "via swarm(action='subagent', op='request', agent_id=..., task='...', name='Короткое-Имя') so they burn their own context and return a concise summary."
            ),
        }

    def notify_user_message(self, target_sid: str | None, message_id: int, still_live) -> None:
        with self._lock:
            if not self._agents or not still_live():
                return
            payload = {
                "wake": "user_message", "from": "user", "message_id": message_id,
                "note": "A human message may be pending. Read the authoritative Activity message in the tool result or check_user_messages; do not act on this marker alone.",
            }
            # Never redirect an addressed message to a different agent.
            if target_sid:
                if target_sid in self._agents:
                    self._notify_agent(target_sid, payload)
            elif self._leader_sid and self._leader_sid in self._agents:
                self._notify_leader(payload, immediate=True)
            else:
                self._notify_all_agents(payload)

    def revoke_user_message(self, mid: int) -> None:
        """Remove wake markers for exactly this Activity message."""
        with self._lock:
            for q in self._wake_queues.values():
                q[:] = [event for event in q if not (event.get("wake") == "user_message" and event.get("message_id") == mid)]
            self._leader_digest[:] = [event for event in self._leader_digest if not (event.get("wake") == "user_message" and event.get("message_id") == mid)]
            self._cond.notify_all()

    def has_foreign_locks(self, session_key: str | None, agent_id: str | None = None) -> bool:
        if not session_key:
            return False
        with self._lock:
            if not self._locks:
                return False
            return any(
                not self._is_lock_owned_by_locked(lk, session_key, agent_id)
                for lk in self._locks.values()
            )

    def snapshot_fs_for_locks(self, cwd: str | None) -> dict[str, tuple[int, int]] | None:
        if not cwd or not os.path.isdir(cwd):
            return None
        base = os.path.realpath(cwd)
        out: dict[str, tuple[int, int]] = {}
        try:
            max_files = 4000
            for root, dirs, files in os.walk(base):
                dirs[:] = [d for d in dirs if d not in _FS_SKIP_DIRS]
                for fn in files:
                    fp = os.path.join(root, fn)
                    try:
                        st = os.stat(fp)
                        out[_norm_path(fp)] = (st.st_mtime_ns, st.st_size)
                    except OSError:
                        continue
                    if len(out) >= max_files:
                        return out
        except Exception:
            return None
        return out

    def detect_shell_lock_violations(
        self, session_key: str | None, before: dict[str, tuple[int, int]] | None, cwd: str | None,
        cmd: str = "", agent_id: str | None = None
    ) -> str:
        if not before or not session_key:
            return ""
        after = self.snapshot_fs_for_locks(cwd)
        if not after:
            return ""
        changed = [p for p, sig in after.items() if before.get(p) != sig]
        changed.extend(p for p in before.keys() if p not in after)
        if not changed:
            return ""
        hits: list[tuple[str, dict]] = []
        with self._lock:
            self._prune()
            for cp in changed:
                for k_np, lk in self._locks.items():
                    if self._is_lock_owned_by_locked(lk, session_key, agent_id):
                        continue
                    if _paths_overlap(cp, False, k_np, lk.get("kind") == "dir"):
                        hits.append((cp, lk))
                        break
            if not hits:
                return ""
            lines = ["[ncodex SWARM LOCK VIOLATION] `run_command` modified file(s) locked by another agent:"]
            for cp, lk in hits[:10]:
                who = lk.get("owner_name") or lk.get("owner")
                lines.append(f"- {cp} (locked by {who}: {lk.get('reason') or 'editing'})")
                self._push_event("lock", session_key, str(lk.get("owner") or "core"), f"⚠ Конфликт shell: {Path(cp).name}")
                self._notify_agent(str(lk.get("owner") or ""), {
                    "wake": "lock_violation",
                    "file": cp,
                    "by": session_key,
                    "cmd": str(cmd or "")[:120],
                })
            self._notify_leader({
                "wake": "lock_violation",
                "files": [h[0] for h in hits[:10]],
                "by": session_key,
                "cmd": str(cmd or "")[:120],
                "note": "Shell command modified files locked by another agent.",
            }, immediate=True)
            self._save()
        return "\n".join(lines)

    def check_file_locks(self, session_key: str | None, tool_name: str, args: dict) -> str | None:
        if not session_key:
            return None
        is_hub = tool_name == "mcp_hub"
        if tool_name not in _WRITE_TOOLS and not is_hub:
            return None
        if is_hub:
            sub_tool = str(args.get("tool") or args.get("name") or "").lower()
            if not any(w in sub_tool for w in ("write", "edit", "patch", "delete", "remove", "move", "rename", "create", "save")):
                return None
            sub_args = args.get("args") if isinstance(args.get("args"), dict) else args
        else:
            sub_args = args
        with self._lock:
            self._prune()
            paths: list[str] = []
            for k in ("path", "source", "destination", "file", "target"):
                v = sub_args.get(k)
                if isinstance(v, str) and v.strip():
                    paths.append(v.strip())
            if tool_name == "apply_patch":
                patch_txt = str(sub_args.get("patch") or "")
                for line in patch_txt.splitlines():
                    for pref in ("*** Update File: ", "*** Add File: ", "*** Delete File: ", "+++ b/", "--- a/"):
                        if line.startswith(pref):
                            cand = line[len(pref):].strip()
                            if cand and cand != "/dev/null":
                                paths.append(cand)
            cwd_hint = str(sub_args.get("cwd") or "").strip() or None
            explicit_aid = str(args.get("agent_id") or "").strip() or None
            if explicit_aid and self.validate_agent_binding(session_key, explicit_aid):
                return "Agent identity conflict; use join or resume with your registered transport identity."

            # Enforce sub-agent read-only default / scoped allow_write_paths!
            caller_ag = self._agents.get(explicit_aid) if explicit_aid else None
            if caller_ag is None and not explicit_aid:
                s_live = self._live_agents_for_session_locked(session_key)
                if len(s_live) == 1:
                    caller_ag = self._agents.get(s_live[0])
            if self._is_subagent_locked(caller_ag):
                allow_norm = [p for p in (caller_ag.get("allow_write_norm") or []) if p]
                if caller_ag.get("subagent_state") != "assigned" or not allow_norm:
                    return (
                        f"[ncodex SWARM SUBAGENT READ-ONLY] Sub-agent '{caller_ag.get('name') or caller_ag.get('id')}' "
                        f"cannot run `{tool_name}`: default mode is STRICT READ-ONLY (no allow_write_paths granted). "
                        "Inspect/test/review and report findings via `swarm(action='subagent', op='return', ...)`."
                    )
                for raw_p in paths:
                    np = _norm_path(raw_p, cwd_hint)
                    in_scope = False
                    for ap in allow_norm:
                        if np == ap:
                            in_scope = True
                            break
                        try:
                            if os.path.commonpath([np, ap]) == ap:
                                in_scope = True
                                break
                        except ValueError:
                            continue
                    if not in_scope:
                        return (
                            f"[ncodex SWARM SUBAGENT WRITE SCOPE] Cannot write `{raw_p}`: "
                            f"allowed paths are {caller_ag.get('allow_write_paths')}. "
                            "Ask the requester to widen allow_write_paths or return findings."
                        )

            if not self._locks:
                return None
            for raw_p in paths:
                np = _norm_path(raw_p, cwd_hint)
                is_dir_target = os.path.isdir(np) if np else False
                lk = None
                for k_np, v_lk in self._locks.items():
                    if _paths_overlap(np, is_dir_target, k_np, v_lk.get("kind") == "dir"):
                        lk = v_lk
                        break
                if lk and not self._is_lock_owned_by_locked(lk, session_key, explicit_aid):
                    who = lk.get("owner_name") or lk.get("owner")
                    role = lk.get("role") or "agent"
                    reason = lk.get("reason") or "editing"
                    hint = ""
                    if lk.get("owner_session") == session_key and not explicit_aid:
                        hint = " (Multiple agents share this session: pass your agent_id if you own this lock.)"
                    return (
                        f"[ncodex SWARM FILE LOCK] Cannot run `{tool_name}` on `{raw_p}`: "
                        f"currently locked by **{who}** ({role}: {reason}).{hint}\n"
                        "Do not touch this file/folder. Ask Commander via `swarm(action='say', to='leader', text=...)` or pick another free task."
                    )
            return None

    def _collect_unread_messages(self, session_key: str) -> list[dict]:
        cand_ids: set[int] = set(self._unread_by_sid.get(session_key) or ())
        bc_ids = self._unread_by_sid.get("*")
        if bc_ids:
            cand_ids.update(bc_ids)
        if not cand_ids:
            return []
        unread = []
        direct_set = self._unread_by_sid.get(session_key)
        for mid in sorted(cand_ids):
            m = self._msg_by_id.get(mid)
            if not m:
                if direct_set:
                    direct_set.discard(mid)
                if bc_ids:
                    bc_ids.discard(mid)
                continue
            if m.get("from_id") == session_key:
                continue
            read_by = m.setdefault("read_by", [])
            if session_key in read_by:
                if direct_set:
                    direct_set.discard(mid)
                continue
            read_by.append(session_key)
            if direct_set:
                direct_set.discard(mid)
            unread.append(m)
        if unread:
            self._save()
        return unread

    def take_inbox_messages(self, session_key: str | None, agent_id: str | None = None) -> str:
        if not session_key:
            return ""
        with self._lock:
            if not self._enabled and session_key not in self._agents and (not agent_id or agent_id not in self._agents):
                return ""
            target_id: str | None = None
            if agent_id and agent_id in self._agents:
                if self.validate_agent_binding(session_key, agent_id):
                    return ""
                target_id = agent_id
            elif session_key in self._agents:
                target_id = session_key
            else:
                live = self._live_agents_for_session_locked(session_key)
                if len(live) == 1:
                    target_id = live[0]
                elif len(live) > 1:
                    # Несколько агентов на одной сессии: не перехватываем чужую почту без agent_id
                    return ""
                else:
                    target_id = session_key
            unread = self._collect_unread_messages(target_id)
            if not unread:
                return ""
        lines = ["===== [ncodex SWARM CHAT] ====="]
        for m in unread:
            ts = datetime.fromtimestamp(m["time"]).strftime("%H:%M")
            sender = m.get("from_name") or m.get("from_id")
            role = m.get("from_role") or ""
            badge = f"{sender} ({role})" if role else sender
            lines.append(f"[{ts}] {badge} -> {m.get('to') or 'all'}: {m.get('text')}")
        lines.append("===== end of swarm chat =====")
        return "\n".join(lines)

    def _require_leader(self, session_key: str, action_name: str) -> None:
        if session_key != self._leader_sid:
            cur = self._agent_label(self._leader_sid) if self._leader_sid else "никто"
            raise ValueError(
                f"Only the Swarm Commander can run action='{action_name}'. Current commander: {cur}."
            )

    def validate_agent_binding(self, session_key: str, agent_id: str | None) -> str | None:
        """Validate explicit selected agent against its registered transport principal."""
        with self._lock:
            if not agent_id:
                return None
            agent = self._agents.get(agent_id)
            if not agent or agent.get("session") != session_key:
                return "Swarm agent is not bound to this transport session; join or resume with its token."
            return None

    def _resolve_caller_id(self, args: dict, session_key: str) -> str:
        aid = str(args.get("agent_id") or "").strip()
        action = str(args.get("action") or "status").strip().lower()
        if aid and aid in self._agents:
            agent = self._agents[aid]
            if agent.get("session") == session_key:
                return aid
            token = str(args.get("resume_token") or "")
            digest = str(agent.get("resume_token_hash") or "")
            if action in ("resume", "join") and token and digest and hmac.compare_digest(
                hashlib.sha256(token.encode("utf-8")).hexdigest(), digest
            ):
                agent["session"] = session_key
                for lk in self._locks.values():
                    if lk.get("owner") == aid:
                        lk["owner_session"] = session_key
                self._save()
                return aid
            raise ValueError(self.validate_agent_binding(session_key, aid))
        if aid and action not in ("join",):
            raise ValueError("Unknown agent_id; join the swarm first.")
        matches = [k for k, ag in self._agents.items() if ag.get("session") == session_key
                   and ag.get("state") not in ("offline", "dismissed")]
        if len(matches) == 1:
            return matches[0]
        if len(matches)>1:
            op = str(args.get("op") or "list")
            anonymous_read = action in ("join", "status", "task") or (action in ("board", "decisions") and op == "list") or (action=="subagent" and op=="status")
            if not anonymous_read:
                raise ValueError("Multiple agents share this session; pass your own explicit agent_id.")
        return session_key

    def tool_swarm_read(self, args: dict, session_key: str, session_label: str = "") -> str:
        """Read-only Swarm entrypoint (ChatGPT/connectors-manager friendly) with since_ver delta & <=25s wait."""
        action = str(args.get("action") or "status").strip().lower()
        sub = dict(args)
        if action == "board_list":
            sub["action"] = "board"
            sub["op"] = "list"
            return self.tool_swarm(sub, session_key, session_label)
        if action == "decisions_list":
            sub["action"] = "decisions"
            sub["op"] = "list"
            return self.tool_swarm(sub, session_key, session_label)
        if action == "wait":
            raw_t = float(sub.get("timeout_sec") or 28)
            sub["timeout_sec"] = max(2.0, min(35.0, raw_t))
            sub["_read_only_wait"] = True
            return self.tool_swarm(sub, session_key, session_label)
        if action == "subagents":
            sub["action"] = "subagent"
            sub["op"] = "status"
            return self.tool_swarm(sub, session_key, session_label)
        if action in ("task", "results", "status", "inbox", "heartbeat"):
            sub["action"] = action
            return self.tool_swarm(sub, session_key, session_label)
        raise ValueError("Unknown swarm_read action. Available: status, wait, inbox, board_list, decisions_list, subagents, heartbeat")

    def tool_swarm(self, args: dict, session_key: str, session_label: str = "") -> str:
        action = str(args.get("action") or "status").strip().lower()
        with self._lock:
            caller_id = self._resolve_caller_id(args, session_key)

        try:
            since_ver = int(args.get("since_ver") or 0)
        except (TypeError, ValueError):
            since_ver = 0

        if action in ("task", "results"):
            with self._lock:
                if action == "task":
                    tid = str(args.get("task_id") or "").upper()
                    task = next((t for t in self._tasks if t["id"] == tid), None)
                    return _jdump({"ok": bool(task), "task": task, "v": self._state_ver})
                rid = str(args.get("request_id") or "")
                records = [copy.deepcopy(r) for k, r in self._subagent_results.items()
                           if not r.get("acked") and (not rid or k == rid)
                           and (caller_id == self._leader_sid or caller_id == r.get("requester_id"))]
                offset = 0
                stale = False
                if args.get("cursor"):
                    try:
                        ver, offset = (int(x) for x in str(args["cursor"]).split(":"))
                        if ver != self._state_ver or offset < 0:
                            raise ValueError("stale")
                    except (TypeError, ValueError):
                        stale,offset=True,0
                limit = max(1, min(100, int(args.get("limit") or 20)))
                records.sort(key=lambda r:(r.get("time",0), r.get("request_id","")))
                out = {"ok": True, "results": records[offset:offset+limit], "v": self._state_ver,
                       "pending_persistence": bool(self._dirty and self._state_path)}
                if stale:
                    out["resync_required"] = True
                if len(records) > offset+limit:
                    out["next_cursor"] = f"{self._state_ver}:{offset+limit}"
                return _jdump(out)

        # ── Event-driven standby long-poll (releases lock while sleeping on Condition) ──
        if action == "wait":
            is_ro_wait = bool(args.get("_read_only_wait"))
            max_wait = 35.0 if is_ro_wait else 45.0
            default_wait = 28.0 if is_ro_wait else 28.0
            timeout_sec = float(args.get("timeout_sec") or default_wait)
            timeout_sec = max(2.0, min(max_wait, timeout_sec))
            deadline = time.time() + timeout_sec
            with self._cond:
                self._prune()
                a = self._agents.get(caller_id)
                if not a:
                    return _jdump({
                        "wake": "not_joined",
                        "v": self._state_ver,
                        "note": "Call swarm(action='join', role=...) first and pass the returned your_agent_id as agent_id in all future calls.",
                    })
                prev_state = a.get("state")
                now_w0 = time.time()
                a["state"] = "standby"
                a["last_seen"] = now_w0
                if prev_state != "standby":
                    a["standby_since"] = now_w0
                    self._save()
                self._renew_agent_locks(caller_id, now_w0)
                need_emit_enter = prev_state != "standby"

                if need_emit_enter:
                    threading.Thread(target=self._emit, daemon=True).start()

                while True:
                    # 1. Global shutdown check
                    if self._shutdown_requested:
                        info = self._shutdown_info or {}
                        a["state"] = "dismissed"
                        self._release_agent_locks_locked(caller_id)
                        self._save()
                        return _jdump({
                            "wake": "shutdown",
                            "v": self._state_ver,
                            "by": info.get("by", "user"),
                            "reason": info.get("reason", "Swarm stopped"),
                            "action": "STOP_AND_SUMMARIZE",
                            "note": "Swarm shutdown received. Stop waiting and present a brief final summary to the user.",
                        })

                    # 2. Queued direct wake events
                    q = self._wake_queues.get(caller_id)
                    if q:
                        events = list(q)
                        q.clear()
                        unread = self._collect_unread_messages(caller_id)
                        now_ev = time.time()
                        a["last_seen"] = now_ev
                        a["idle_cycles"] = 0
                        self._renew_agent_locks(caller_id, now_ev)
                        stop_ev = next((e for e in events if e.get("wake") in ("dismiss", "shutdown")), None)
                        if stop_ev:
                            a["state"] = "dismissed"
                            self._release_agent_locks_locked(caller_id)
                            self._save()
                            threading.Thread(target=self._emit, daemon=True).start()
                            return _jdump(stop_ev)
                        a["state"] = "working"
                        self._save()
                        threading.Thread(target=self._emit, daemon=True).start()
                        out: dict = {
                            "wake": events[0].get("wake", "event"),
                            "events": events,
                        }
                        if unread:
                            out["messages"] = [
                                {"from": m["from_name"], "role": m.get("from_role"), "to": m["to"], "text": m["text"]}
                                for m in unread
                            ]
                        self._attach_keep_alive_locked(out, caller_id)
                        return _jdump(out)

                    # 3. Unread swarm chat messages
                    unread = self._collect_unread_messages(caller_id)
                    if unread:
                        now_m = time.time()
                        a["last_seen"] = now_m
                        a["idle_cycles"] = 0
                        a["state"] = "working"
                        self._renew_agent_locks(caller_id, now_m)
                        self._save()
                        threading.Thread(target=self._emit, daemon=True).start()
                        out_m = {
                            "wake": "message",
                            "messages": [
                                {"from": m["from_name"], "role": m.get("from_role"), "to": m["to"], "text": m["text"]}
                                for m in unread
                            ],
                        }
                        self._attach_keep_alive_locked(out_m, caller_id)
                        return _jdump(out_m)

                    rem = deadline - time.time()
                    if rem <= 0:
                        now_hb = time.time()
                        a["last_seen"] = now_hb
                        self._renew_agent_locks(caller_id, now_hb)
                        a["idle_cycles"] = int(a.get("idle_cycles") or 0) + 1
                        if caller_id != self._leader_sid:
                            last_warn = float(a.get("last_idle_warn") or 0.0)
                            if (
                                a["idle_cycles"] >= IDLE_WARN_CYCLES
                                and (last_warn == 0.0 or now_hb - last_warn >= IDLE_REMIND_EVERY_SEC)
                            ):
                                a["last_idle_warn"] = now_hb
                                self._notify_leader({
                                    "wake": "worker_idle_long",
                                    "agent": {"id": caller_id, "name": a.get("name"), "role": a.get("role")},
                                    "idle_cycles": a["idle_cycles"],
                                    "note": f"Worker {a.get('name')} ({caller_id}) is FREE and waiting for orders (cycle {a['idle_cycles']}). Assign a task via assign() or dismiss them.",
                                })
                        nw = _backoff_wait_sec(a["idle_cycles"], max_sec=int(max_wait))
                        hb_out = {
                            "ok": True,
                            "wake": "heartbeat",
                            "idle": True,
                            "cycles": a["idle_cycles"],
                            "next_wait_sec": nw,
                        }
                        if since_ver > 0 and since_ver >= self._state_ver:
                            hb_out["unchanged"] = True
                        self._attach_keep_alive_locked(hb_out, caller_id)
                        return _jdump(hb_out)

                    self._cond.wait(timeout=min(rem, 4.0))

        # ── Non-blocking pre-execution for board(op='done') check_cmd (NEVER hold SWARM._lock during subprocess!) ──
        _pre_check_result: dict | None = None
        if action == "board" and str(args.get("op") or "").strip().lower() == "done":
            tid_pre = str(args.get("task_id") or "").strip().upper()
            force_pre = bool(args.get("force", False))
            cmd_to_run = ""
            cwd_to_run: str | None = None
            with self._lock:
                self._prune()
                t_pre = next((t for t in self._tasks if t["id"].upper() == tid_pre), None)
                if not t_pre:
                    raise ValueError(f"Task '{tid_pre}' not found")
                if t_pre.get("status") == "review" and t_pre.get("owner") == caller_id and caller_id != self._leader_sid and not force_pre:
                    raise ValueError(f"Self-approval blocked: {tid_pre} is in review. Commander or another reviewer must close it.")
                cmd_to_run = str(t_pre.get("check_cmd") or "").strip()
                cwd_to_run = str(t_pre.get("check_cwd") or "").strip() or None
            if cmd_to_run:
                if self._is_paused and self._is_paused():
                    raise RuntimeError("ncodex поставлен на ПАУЗУ — выполнение check_cmd остановлено.")
                _pre_check_result = self._run_check_cmd(cmd_to_run, cwd_to_run)

        _emit_after = False
        _report_cb_args: tuple[str, str, str, str] | None = None
        _result_json: str | None = None

        with self._lock:
            self._prune()
            now = time.time()
            # Inside lock, use caller_id for all identity-bound actions (never overwrite another chat!)
            session_key_orig = session_key
            session_key = caller_id

            if action == "heartbeat":
                a = self._agents.get(session_key)
                if not a:
                    return _jdump({"ok": False, "v": self._state_ver, "error": "not_joined"})
                requested_lease = str(args.get("lease_id") or "")
                if requested_lease and not any(t.get("lease_id")==requested_lease and t.get("owner")==session_key and t.get("status")=="in_progress" for t in self._tasks):
                    return _jdump({"ok": False, "v": self._state_ver, "error_code":"lease_stale", "retryable":False})
                a["last_seen"] = now
                a["session_seen"] = now
                self._renew_agent_locks(session_key, now)
                if self._shutdown_requested:
                    return _jdump({"ok": True, "v": self._state_ver, "wake": "shutdown", "action": "STOP_AND_SUMMARIZE"})
                has_q = bool(self._wake_queues.get(session_key))
                has_msg = self._has_unread_for_agent_locked(session_key)
                if has_q or has_msg:
                    a["idle_cycles"] = 0
                    hb_r = {"ok": True, "idle": False, "wake": "event_ready", "next_wait_sec": 15}
                    self._attach_keep_alive_locked(hb_r, session_key)
                    return _jdump(hb_r)
                a["idle_cycles"] = int(a.get("idle_cycles") or 0) + 1
                hb_idle = {
                    "ok": True,
                    "idle": True,
                    "cycles": a["idle_cycles"],
                    "next_wait_sec": _backoff_wait_sec(a["idle_cycles"]),
                }
                self._attach_keep_alive_locked(hb_idle, session_key)
                return _jdump(hb_idle)

            if action == "resume":
                a = self._agents.get(session_key)
                if not a:
                    return _jdump({
                        "ok": False,
                        "v": self._state_ver,
                        "error": "not_joined",
                        "hint": "Call swarm(action='join', role=...) first.",
                    })
                a["last_seen"] = now
                a["session_seen"] = now
                a["idle_cycles"] = 0
                my_tasks = [t for t in self._tasks if t.get("owner") == session_key and t.get("status") in ("in_progress", "review")]
                a["state"] = "working" if (my_tasks or session_key == self._leader_sid) else "standby"
                self._renew_agent_locks(session_key, now)
                q = self._wake_queues.get(session_key)
                events = list(q) if q else []
                if q:
                    q.clear()
                unread = self._collect_unread_messages(session_key)
                my_locks = [lk["path"] for lk in self._locks.values() if lk.get("owner") == session_key]
                self._save()
                _emit_after = True
                res_cp = {
                    "ok": True,
                    "resumed": True,
                    "agent": {
                        "id": session_key,
                        "name": a.get("name"),
                        "role": a.get("role"),
                        "state": a.get("state"),
                        "focus": a.get("focus"),
                    },
                    "is_leader": session_key == self._leader_sid,
                    **self._goal_payload_locked(session_key, force_full=True),
                    "shutdown_requested": self._shutdown_requested,
                    "active_tasks": my_tasks,
                    "subagent_assignment": ({k: copy.deepcopy(a.get(k)) for k in (
                        "active_request_id", "assigned_to", "subagent_task", "allow_write_paths", "task_context", "subagent_deadline"
                    )} if a.get("subagent_state") == "assigned" else None),
                    "pending_result_ids": [rid for rid, item in self._subagent_results.items()
                                           if not item.get("acked") and (session_key == self._leader_sid or item.get("requester_id") == session_key)],
                    "locks": my_locks,
                    "unread_messages": [
                        {"from": m["from_name"], "role": m.get("from_role"), "to": m["to"], "text": m["text"]}
                        for m in unread
                    ],
                    "events": events,
                    "decisions_version": self._decisions_version,
                    "decisions": list(self._decisions),
                }
                if session_key == self._leader_sid:
                    idle_rem = self._idle_workers_reminder_text()
                    if idle_rem:
                        res_cp["idle_workers_reminder"] = idle_rem
                    res_cp["review_tasks"] = [t for t in self._tasks if t.get("status") == "review"]
                    res_cp["pending_count"] = sum(1 for t in self._tasks if t.get("status") == "pending")
                if not a.get("resume_token_hash") and not a.get("is_api"):
                    resume_token = secrets.token_urlsafe(24)
                    a["resume_token_hash"] = hashlib.sha256(resume_token.encode("utf-8")).hexdigest()
                    res_cp["resume_token"] = resume_token
                    self._save()
                self._attach_keep_alive_locked(res_cp, session_key)
                _result_json = _jdump(res_cp)

            if action == "decisions":
                op = str(args.get("op") or "list").strip().lower()
                if op == "list":
                    if since_ver > 0 and since_ver >= self._state_ver:
                        unc = {"ok": True, "unchanged": True, "version": self._decisions_version}
                        self._attach_keep_alive_locked(unc, session_key if session_key in self._agents else None)
                        return _jdump(unc)
                    d_out = {
                        "ok": True,
                        "version": self._decisions_version,
                        "decisions": self._decisions,
                    }
                    self._attach_keep_alive_locked(d_out, session_key if session_key in self._agents else None)
                    return _jdump(d_out)
                if op == "propose":
                    dtext = str(args.get("text") or "").strip()[:MAX_DECISION_LEN]
                    if not dtext:
                        raise ValueError("decisions op='propose' requires text")
                    me = self._agent_label(session_key, session_label)
                    self._notify_leader({
                        "wake": "decision_proposed",
                        "by": me,
                        "agent_id": session_key,
                        "text": dtext,
                    })
                    dp = {"ok": True, "proposed": True, "text": dtext}
                    self._attach_keep_alive_locked(dp, session_key)
                    return _jdump(dp)
                self._require_leader(session_key, f"decisions:{op}")
                if op == "add":
                    dtext = str(args.get("text") or "").strip()[:MAX_DECISION_LEN]
                    if not dtext:
                        raise ValueError("decisions op='add' requires text")
                    self._counters["dec"] = int(self._counters.get("dec") or 0) + 1
                    dec = {"id": f"D{self._counters['dec']}", "text": dtext, "author": self._agent_label(session_key), "time": now}
                    self._decisions.append(dec)
                    if len(self._decisions) > MAX_DECISIONS:
                        self._decisions = self._decisions[-MAX_DECISIONS:]
                    self._decisions_version += 1
                    self._save()
                    _emit_after = True
                    da = {"ok": True, "version": self._decisions_version, "decision": dec}
                    self._attach_keep_alive_locked(da, session_key)
                    _result_json = _jdump(da)
                elif op in ("remove", "delete"):
                    did = str(args.get("decision_id") or args.get("id") or "").strip().upper()
                    before_n = len(self._decisions)
                    self._decisions = [d for d in self._decisions if str(d.get("id") or "").upper() != did]
                    if len(self._decisions) != before_n:
                        self._decisions_version += 1
                        self._save()
                        _emit_after = True
                    dr = {"ok": True, "version": self._decisions_version, "removed": before_n - len(self._decisions)}
                    self._attach_keep_alive_locked(dr, session_key)
                    _result_json = _jdump(dr)
                else:
                    raise ValueError("decisions op must be: list, add, remove, propose")

            if action == "status":
                explicit_aid = str(args.get("agent_id") or "").strip()
                same_sess = [k for k, a in self._agents.items() if a.get("session") == session_key_orig and a.get("state") not in ("offline", "dismissed")]
                if explicit_aid and explicit_aid in self._agents:
                    who_id = explicit_aid
                    self.touch_agent(who_id)
                elif len(same_sess) > 1:
                    who_id = None
                else:
                    who_id = session_key if session_key in self._agents else None
                    if who_id:
                        self.touch_agent(who_id)
                full = bool(args.get("full", False))
                if not full and since_ver > 0 and since_ver == self._state_ver and not args.get("cursor"):
                    unc_st = {"ok": True, "unchanged": True, "you": who_id}
                    self._attach_keep_alive_locked(unc_st, who_id)
                    return _jdump(unc_st)
                if not full and (since_ver > 0 or args.get("cursor")):
                    out_status = self._task_page_locked(args, since_ver, include_agents=True)
                    out_status.update(enabled=self._enabled, leader_sid=self._leader_sid,
                                      shutdown_requested=self._shutdown_requested, decisions_version=self._decisions_version,
                                      you=who_id, **self._goal_payload_locked(who_id))
                    self._attach_keep_alive_locked(out_status, who_id)
                    return _jdump(out_status)
                snap = self.snapshot()
                all_agents = snap["agents"]
                live_agents = [a for a in all_agents if a["state"] not in ("offline", "dismissed") or a["id"] == snap["leader_sid"]]
                all_tasks = snap["tasks"]
                open_tasks = [t for t in all_tasks if t.get("status") != "done"]
                done_count = len(all_tasks) - len(open_tasks)

                if full:
                    out_agents = all_agents
                    out_tasks = all_tasks
                    out_msgs = [
                        {"from": m["from_name"], "to": m["to"], "text": m["text"]}
                        for m in snap["messages"][-12:]
                    ]
                    out_reps = snap["reports"][-5:]
                else:
                    out_agents = live_agents
                    out_tasks = []
                    rel_msgs = []
                    for m in snap["messages"]:
                        if not who_id or m.get("from_id") == who_id or m.get("is_report"):
                            rel_msgs.append(m)
                            continue
                        is_bc, sids = self._parse_recipients(m.get("to") or "all")
                        if is_bc or who_id in sids:
                            rel_msgs.append(m)
                    out_msgs = [
                        {
                            "from": m["from_name"],
                            "to": m["to"],
                            "text": (
                                str(m["text"])[:MAX_STATUS_MSG_PREVIEW] + "…"
                                if len(str(m["text"])) > MAX_STATUS_MSG_PREVIEW
                                else str(m["text"])
                            ),
                        }
                        for m in rel_msgs[-6:]
                    ]
                    out_reps = snap["reports"][-3:]

                raw_sgv = args.get("since_goal_ver")
                try:
                    sgv = int(raw_sgv) if raw_sgv is not None and raw_sgv != "" else None
                except (TypeError, ValueError):
                    sgv = None
                out_status = {
                    "enabled": snap["enabled"],
                    **self._goal_payload_locked(who_id, force_full=full, since_goal_ver=sgv),
                    "leader_sid": snap["leader_sid"],
                    "shutdown_requested": snap["shutdown_requested"],
                    "you": who_id,
                    "is_leader": bool(who_id and who_id == self._leader_sid),
                    "agents": [
                        {
                            "id": a["id"], "name": a["name"], "role": a["role"],
                            "focus": a["focus"], "state": a["state"],
                            "is_leader": a["is_leader"], "active": a["active"],
                        }
                        for a in out_agents
                    ],
                    "offline_count": len(all_agents) - len(live_agents),
                    "tasks": out_tasks,
                    "done_count": done_count,
                    "locks": [
                        {"path": lk["path"], "owner": lk["owner_name"], "role": lk["role"], "reason": lk["reason"]}
                        for lk in snap["locks"]
                    ],
                    "build_lock": snap["build_lock"],
                    "decisions_version": snap["decisions_version"],
                    "archived_done_count": snap["archived_done_count"],
                    "recent_reports": out_reps,
                    "recent_messages": out_msgs,
                }
                if not full:
                    out_status.update(self._task_page_locked(args, 0))
                    out_status["hint"] = "Compact board. Use task(task_id=...) for details, since_ver=v for changes, or full=true."
                if who_id and who_id == self._leader_sid:
                    idle_rem = self._idle_workers_reminder_text()
                    if idle_rem:
                        out_status["idle_workers"] = self._idle_workers_summary()
                        out_status["idle_workers_reminder"] = idle_rem
                sub_hint = self._free_subagents_hint_locked(who_id)
                if sub_hint:
                    out_status.update(sub_hint)
                if who_id is None:
                    out_status["warning"] = "Multiple agents share this session. Pass your unique agent_id (from join) in every swarm() call."
                self._attach_keep_alive_locked(out_status, who_id)
                return _jdump(out_status)

            if action == "join":
                self._enabled = True
                role = str(args.get("role") or "unassigned").strip()[:40]
                focus = str(args.get("focus") or "").strip()[:MAX_FOCUS_LEN]
                force = bool(args.get("force", False))
                wants_leader = _is_leader_role(role)
                wants_sub = (not wants_leader) and _is_subagent_role(role)
                specialty = _norm_specialty(args.get("specialty")) if wants_sub else ""
                explicit_aid = str(args.get("agent_id") or "").strip()

                # ALWAYS give a distinct agent_id unless caller explicitly rejoins their own existing agent_id!
                if explicit_aid and explicit_aid in self._agents:
                    previous = self._agents[explicit_aid]
                    if previous.get("subagent_state") == "assigned":
                        raise ValueError("Existing assigned sub-agent: use resume to recover its current task.")
                    my_id = explicit_aid
                    is_new = False
                else:
                    self._counters["agent"] = int(self._counters.get("agent") or 0) + 1
                    prefix = "leader" if wants_leader else ("sub" if wants_sub else "ag")
                    my_id = f"{prefix}-{self._counters['agent']}"
                    while my_id in self._agents:
                        self._counters["agent"] += 1
                        my_id = f"{prefix}-{self._counters['agent']}"
                    is_new = True

                if wants_leader:
                    if (
                        self._leader_sid
                        and self._leader_sid != my_id
                        and self._leader_sid in self._agents
                        and self._agents[self._leader_sid].get("state") not in ("offline", "dismissed")
                    ):
                        old_name = self._agent_label(self._leader_sid)
                        if not force:
                            raise ValueError(
                                f"Swarm already has an active Commander: '{old_name}' (id={self._leader_sid}). "
                                "Join with role='unassigned' as a worker, or pass force=true to take over command."
                            )
                        old_sid = self._leader_sid
                        self._agents[old_sid]["role"] = "demoted"
                        self._agents[old_sid]["state"] = "dismissed"
                        self._notify_agent(old_sid, {
                            "wake": "dismiss",
                            "reason": "Новый Командир перехватил управление роем",
                            "action": "STOP_AND_SUMMARIZE",
                        })
                    self._leader_sid = my_id
                    self._shutdown_requested = False
                    self._shutdown_info = None
                    role = "Leader"
                else:
                    if self._shutdown_requested:
                        self._shutdown_requested = False
                        self._shutdown_info = None

                if wants_sub:
                    role = "subagent"
                raw_name = _clean_short_name(args.get("name"), 28)
                if raw_name:
                    name = self._unique_name_locked(raw_name, exclude_sid=my_id)
                    auto_named = False
                elif wants_leader:
                    name = "Командир"
                    auto_named = False
                elif wants_sub:
                    base_sub = _SUBAGENT_SPEC_NAMES.get(specialty, "Помощник")
                    name = self._unique_name_locked(base_sub, exclude_sid=my_id)
                    auto_named = True
                else:
                    base_w = _derive_short_task_name(focus, role, is_sub=False) or "Свободный"
                    name = self._unique_name_locked(base_w, exclude_sid=my_id)
                    auto_named = True

                resume_token = secrets.token_urlsafe(24)
                ag_rec = {
                    "resume_token_hash": hashlib.sha256(resume_token.encode("utf-8")).hexdigest(),
                    "id": my_id,
                    "session": session_key_orig,
                    "name": name,
                    "role": role,
                    "focus": focus or (f"В пуле ({specialty})" if wants_sub else ""),
                    "state": "working" if wants_leader else "standby",
                    "idle_cycles": 0,
                    "joined": self._agents.get(my_id, {}).get("joined") or now,
                    "last_seen": now,
                    "is_subagent": wants_sub,
                    "auto_named": auto_named,
                }
                if wants_sub:
                    ag_rec.update({
                        "specialty": specialty,
                        "subagent_state": "docked",
                        "assigned_to": None,
                        "assigned_to_name": "",
                        "active_request_id": "",
                        "subagent_task": "",
                        "subagent_deadline": 0.0,
                        "allow_write_paths": [],
                        "allow_write_norm": [],
                        "last_return_ts": now,
                    })
                self._agents[my_id] = ag_rec
                icon_ev = "👑 " if wants_leader else ("🧩 " if wants_sub else "")
                role_ev = f"subagent:{specialty}" if wants_sub else role
                self._push_event("join", my_id, "pool" if wants_sub else "core", f"{icon_ev}{name} ({role_ev})")

                dispatched_now: list[tuple[str, str]] = []
                if wants_sub:
                    dispatched_now = self._try_dispatch_subagent_queue_locked(now)
                    if not dispatched_now:
                        self._notify_leader({
                            "wake": "subagent_joined",
                            "subagent": {"id": my_id, "name": name, "specialty": specialty, "is_new": is_new},
                            "note": f"Sub-agent '{name}' (id={my_id}, specialty='{specialty}') docked in right rail. Request via swarm(action='subagent', op='request', task=..., specialty='{specialty}').",
                        })
                elif not wants_leader:
                    self._notify_leader({
                        "wake": "agent_joined",
                        "agent": {"id": my_id, "name": name, "role": role, "focus": focus, "is_new": is_new},
                        "note": f"Worker '{name}' (id={my_id}) joined the swarm and is waiting for orders. Use swarm(action='assign', agent_id='{self._leader_sid}', target='{my_id}', role=..., title=..., instructions=...).",
                    })

                self._save()
                res = {
                    "ok": True,
                    "your_agent_id": my_id,
                    "resume_token": resume_token,
                    "important": f"SAVE THIS ID and private resume token. Pass agent_id='{my_id}' in future calls; use resume_token only to recover a changed session.",
                    "joined_as": {**{k:v for k,v in self._agents[my_id].items() if k != "resume_token_hash"}, "is_leader": my_id == self._leader_sid},
                    **self._goal_payload_locked(my_id, force_full=True),
                    "commander": self._agent_label(self._leader_sid) if self._leader_sid else None,
                    "peers": [
                        {
                            "id": a["id"], "name": a["name"], "role": a["role"],
                            "focus": a["focus"], "state": a.get("state", "working"),
                            "is_leader": sid == self._leader_sid,
                        }
                        for sid, a in self._agents.items() if sid != my_id
                    ],
                    "decisions_version": self._decisions_version,
                    "decisions": list(self._decisions),
                    "open_tasks": [t for t in self._tasks if t.get("status") != "done"],
                    "locked_files": [lk["path"] for lk in self._locks.values()],
                }
                if wants_leader:
                    res["commander_tips"] = (
                        "1) Save shared rules once via decisions(op='add'). "
                        "2) Keep 3-5 pending tasks on board() with priority/depends_on/acceptance/check_cmd so workers auto-claim via next_task. "
                        "3) Pass a crisp 1-3 word name=... in assign() and subagent(op='request') so every agent has a clear task label. "
                        "4) Poll via swarm_read(action='wait', agent_id=..., timeout_sec=28, since_ver=v)."
                    )
                elif wants_sub:
                    res["subagent_tips"] = (
                        "When you receive a subagent_task, you can set a crisp 1-3 word task name via swarm(action='rename', agent_id=..., name='...'). "
                        "Burn your own context on reading/searching/testing and return a concise, fact-dense summary via subagent(op='return')."
                    )
                else:
                    res["worker_tips"] = (
                        "1) Give yourself a short 1-3 word task name (e.g. 'Оружие-3D', 'UI-Сетка') via swarm(action='rename', agent_id=..., name='...') or board(op='claim', name='...') right when starting a task. "
                        "2) Actively use free sub-agents in the right rail via swarm(action='subagent', op='request', agent_id=..., task='...', name='Короткое-Имя') for noisy/fast subtasks (code search, big logs, tests, audits) to keep your own context window clean!"
                    )
                sub_hint_j = self._free_subagents_hint_locked(my_id)
                if sub_hint_j:
                    res.update(sub_hint_j)
                self._attach_keep_alive_locked(res, my_id)
                _emit_after = True
                _result_json = _jdump(res)

            if action == "assign":
                self._require_leader(session_key, "assign")
                if self._shutdown_requested:
                    raise ValueError("Swarm shutdown is active. Do not assign new tasks.")
                self.touch_agent(session_key)
                target_raw = str(args.get("target") or args.get("to") or "").strip()
                target_sid = self._resolve_agent_sid(target_raw)
                if not target_sid or target_sid not in self._agents:
                    raise ValueError(f"Target agent '{target_raw}' not found in swarm.")
                if target_sid == session_key:
                    raise ValueError("Cannot assign to yourself; use board(op='add'/'claim') instead.")

                target_agent = self._agents[target_sid]
                new_role = str(args.get("role") or target_agent.get("role") or "Worker").strip()[:40]
                instructions = str(args.get("instructions") or args.get("details") or args.get("text") or "").strip()[:MAX_TASK_DETAILS_LEN]
                raw_title = str(args.get("title") or "").strip()
                title, merged_details = _split_title_and_details(raw_title, instructions)
                files = args.get("files") or []
                if isinstance(files, str):
                    files = [files]
                files = [str(f).strip() for f in files if str(f).strip()][:30]
                task_id = str(args.get("task_id") or "").strip().upper()

                target_agent["role"] = new_role
                if title:
                    target_agent["focus"] = title[:MAX_FOCUS_LEN]
                elif instructions:
                    target_agent["focus"] = instructions[:MAX_FOCUS_LEN]
                target_agent["state"] = "working"
                target_agent["idle_cycles"] = 0
                explicit_target_name = _clean_short_name(args.get("name"), 28)
                if explicit_target_name:
                    self._apply_agent_rename_locked(target_sid, explicit_target_name, now, auto=False, push_ev=True)
                elif target_agent.get("auto_named", False) or _is_generic_agent_name(target_agent.get("name")):
                    auto_nm = _derive_short_task_name(title or instructions, new_role, is_sub=False)
                    if auto_nm:
                        self._apply_agent_rename_locked(target_sid, auto_nm, now, auto=True, push_ev=False)

                task_obj = None
                if task_id:
                    task_obj = next((t for t in self._tasks if t["id"].upper() == task_id), None)
                    if not task_obj:
                        raise ValueError(f"Task '{task_id}' not found")
                    prev_owner = task_obj.get("owner")
                    if task_obj.get("lease_state") == "outcome_unknown":
                        raise ValueError("Resolve the unknown outcome using board reopen after inspection before assigning.")
                    if self._task_files_conflict_locked(task_obj, target_sid):
                        raise ValueError("Task overlaps an unfinished or unknown-outcome task; coordinate first.")
                    if (
                        task_obj.get("status") == "in_progress"
                        and prev_owner
                        and prev_owner != target_sid
                        and prev_owner in self._agents
                        and self._agents[prev_owner].get("state") not in ("offline", "dismissed")
                        and not bool(args.get("force", False))
                    ):
                        raise ValueError(
                            f"Task {task_id} is already in_progress by active agent {task_obj.get('owner_name')} ({prev_owner}). Pass force=true to reassign."
                        )
                    missing = self._missing_deps(task_obj)
                    if missing and not bool(args.get("force", False)):
                        raise ValueError(f"Task {task_id} is blocked by unfinished dependencies: {', '.join(missing)}.")
                    task_obj.update(
                        status="in_progress",
                        owner=target_sid,
                        owner_name=target_agent["name"],
                        updated=now,
                    )
                    if instructions:
                        task_obj["details"] = instructions[:MAX_TASK_DETAILS_LEN]
                    if files:
                        task_obj["files"] = files
                elif title:
                    deps_a = _norm_depends(args.get("depends_on"))
                    next_tid = f"T{self._counters['task'] + 1}"
                    if deps_a and self._would_create_cycle(next_tid, deps_a):
                        raise ValueError("Assigning this task would create a dependency cycle.")
                    self._counters["task"] += 1
                    tid = f"T{self._counters['task']}"
                    task_obj = {
                        "id": tid,
                        "title": title,
                        "details": merged_details,
                        "files": files,
                        "priority": _norm_priority(args.get("priority")),
                        "depends_on": deps_a,
                        "acceptance": str(args.get("acceptance") or "").strip()[:MAX_ACCEPTANCE_LEN],
                        "check_cmd": str(args.get("check_cmd") or "").strip()[:MAX_CHECK_CMD_LEN],
                        "check_cwd": str(args.get("check_cwd") or "").strip()[:MAX_CHECK_CMD_LEN],
                        "check_result": None,
                        "reviewer": None,
                        "review_note": "",
                        "status": "in_progress",
                        "owner": target_sid,
                        "owner_name": target_agent["name"],
                        "created": now,
                        "updated": now,
                    }
                    self._tasks.append(task_obj)

                if task_obj:
                    self._task_context_locked(task_obj, args)
                    self._set_lease_locked(task_obj, target_sid, now)
                me = self._agent_label(session_key, session_label)
                summary_text = f"[ПРИКАЗ] Роль: {new_role}."
                if task_obj:
                    summary_text += f" Задача {task_obj['id']}: {task_obj['title']}."
                if files:
                    summary_text += f" Файлы: {', '.join(files)}."
                if instructions:
                    summary_text += (f"\nInstructions: use swarm_read(action='task', task_id='{task_obj['id']}') for full details."
                                     if task_obj else f"\nInstructions: {instructions}")

                self._counters["msg"] += 1
                self._append_message({
                    "id": self._counters["msg"],
                    "from_id": session_key,
                    "from_name": me,
                    "from_role": "Leader",
                    "to": target_agent["name"],
                    "text": summary_text[:MAX_MESSAGE_LEN],
                    "time": now,
                    "read_by": [session_key],
                })
                self._push_event("assign", session_key, target_sid, f"⚡ {new_role}: {title or task_id or 'приказ'}")

                assign_wake = {
                    "wake": "assigned",
                    "from": me,
                    "role": new_role,
                    "task": self._compact_task_locked(task_obj) if task_obj else None,
                    "files": files,
                    "instructions": ("Fetch full task by ID and confirm its lease before work." if task_obj else instructions),
                    "note": (
                        f"Your current name is '{target_agent['name']}'; feel free to set a clearer 1-3 word task name via swarm(action='rename', agent_id='{target_sid}', name='...'). "
                        "Offload noisy/fast subtasks (search, big logs, tests, audits) to free sub-agents via swarm(action='subagent', op='request', ...) to keep your context clean. "
                        "Lock your files (passing your agent_id) before editing, complete the task, submit via board(op='review') or board(op='done'), unlock files, report to Commander via say(to='leader'), then return to swarm_read(action='wait')."
                    ),
                }
                sub_hint_a = self._free_subagents_hint_locked(target_sid)
                if sub_hint_a:
                    assign_wake.update(sub_hint_a)
                self._notify_agent(target_sid, assign_wake)
                self._save()
                _emit_after = True
                pending_cnt = sum(1 for t_ in self._tasks if t_.get("status") == "pending")
                assign_out = {
                    "ok": True,
                    "assigned_to": target_agent["name"],
                    "role": new_role,
                    "task": task_obj,
                }
                idle_rem = self._idle_workers_reminder_text(exclude_sid=target_sid)
                if idle_rem:
                    assign_out["idle_workers_reminder"] = idle_rem
                if pending_cnt < 3:
                    assign_out["buffer_hint"] = f"Only {pending_cnt} pending task(s) on board. Keep 3-5 pending tasks queued so workers can auto-claim without waiting."
                self._attach_keep_alive_locked(assign_out, session_key)
                _result_json = _jdump(assign_out)

            if action == "report":
                self.touch_agent(session_key)
                text = str(args.get("text") or "").strip()
                if not text:
                    raise ValueError("report requires text")
                level = str(args.get("level") or "info").strip().lower()
                if level not in ("info", "milestone", "need_human", "warning"):
                    level = "info"
                me = self._agent_label(session_key, session_label)
                role = (self._agents.get(session_key) or {}).get("role") or "Agent"
                self._counters["rep"] += 1
                rep = {
                    "id": self._counters["rep"],
                    "from_id": session_key,
                    "from_name": me,
                    "from_role": role,
                    "level": level,
                    "text": text[:MAX_MESSAGE_LEN],
                    "time": now,
                }
                self._reports.append(rep)
                if len(self._reports) > 50:
                    self._reports = self._reports[-50:]

                # Also mirror into swarm chat feed for unified visibility
                self._counters["msg"] += 1
                self._append_message({
                    "id": self._counters["msg"],
                    "from_id": session_key,
                    "from_name": f"📢 {me}",
                    "from_role": role,
                    "to": "Ты (Доклад)",
                    "text": text[:MAX_MESSAGE_LEN],
                    "time": now,
                    "is_report": True,
                    "read_by": [session_key, "all"],
                })
                self._push_event("report", session_key, "core", f"📢 Доклад: {text[:45]}")
                self._save()
                _emit_after = True
                _report_cb_args = (session_key, me, text, level)
                rep_out = {
                    "ok": True,
                    "report_id": rep["id"],
                    "note": "Report delivered to the user in Ncodex UI. Continue immediately with the `next` step.",
                }
                self._attach_keep_alive_locked(rep_out, session_key)
                _result_json = _jdump(rep_out)

            elif action == "dismiss":
                self._require_leader(session_key, "dismiss")
                self.touch_agent(session_key)
                target_raw = str(args.get("target") or args.get("to") or "").strip()
                target_sid = self._resolve_agent_sid(target_raw)
                if not target_sid or target_sid not in self._agents:
                    raise ValueError(f"Target agent '{target_raw}' not found")
                reason = str(args.get("reason") or "Твоя часть работы выполнена, спасибо!").strip()[:MAX_REASON_LEN]
                t_name = self._agents[target_sid].get("name") or target_sid[:8]
                self._agents[target_sid]["state"] = "dismissed"
                self._goal_seen_by.pop(target_sid, None)
                if self._is_subagent_locked(self._agents[target_sid]):
                    self._return_subagent_locked(target_sid, "Суб-агент отпущен Командиром", False, [], "dismissed", now)
                self._release_requesters_subagents_locked(target_sid, f"requester {t_name} dismissed", now)
                freed_locks = self._release_agent_locks_locked(target_sid)
                requeued = self._requeue_agent_tasks_locked(target_sid, f"prev owner {t_name} dismissed: {reason[:120]}", now)
                self._notify_agent(target_sid, {
                    "wake": "dismiss",
                    "by": self._agent_label(session_key),
                    "reason": reason,
                    "action": "STOP_AND_SUMMARIZE",
                    "note": "Commander dismissed you from the swarm. Stop waiting and write a brief final summary.",
                })
                self._push_event("leave", target_sid, "core", f"✓ {t_name} отпущен")
                self._save()
                _emit_after = True
                _result_json = json.dumps({
                    "ok": True,
                    "dismissed": t_name,
                    "reason": reason,
                    "freed_locks": len(freed_locks),
                    "requeued_tasks": requeued,
                }, ensure_ascii=False)

            elif action == "shutdown":
                self._require_leader(session_key, "shutdown")
                reason = str(args.get("reason") or "Цель роя выполнена").strip()[:MAX_REASON_LEN]
                _emit_after = True
                _result_json = json.dumps(self._do_shutdown("leader", reason), ensure_ascii=False)

            elif action == "leave":
                name = self._agent_label(session_key, session_label)
                if self._is_subagent_locked(self._agents.get(session_key)):
                    self._return_subagent_locked(session_key, "Суб-агент вышел из роя", False, [], "left", now)
                self._release_requesters_subagents_locked(session_key, f"requester {name} left", now)
                self._agents.pop(session_key, None)
                self._wake_queues.pop(session_key, None)
                self._goal_seen_by.pop(session_key, None)
                if self._leader_sid == session_key:
                    self._leader_sid = None
                freed = self._release_agent_locks_locked(session_key)
                requeued = self._requeue_agent_tasks_locked(session_key, f"prev owner {name} left swarm", now)
                self._push_event("leave", session_key, "core", f"{name} вышел")
                self._save()
                _emit_after = True
                _result_json = json.dumps({
                    "ok": True,
                    "left": name,
                    "freed_locks": len(freed),
                    "requeued_tasks": requeued,
                }, ensure_ascii=False)

            elif action == "board":
                self.touch_agent(session_key)
                op = str(args.get("op") or "list").strip().lower()
                me = self._agent_label(session_key, session_label)
                if op == "list":
                    if since_ver > 0 and since_ver == self._state_ver and not args.get("cursor") and not args.get("full"):
                        unc_b = {"ok": True, "unchanged": True}
                        self._attach_keep_alive_locked(unc_b, session_key if session_key in self._agents else None)
                        return _jdump(unc_b)
                    b_caller = session_key if session_key in self._agents else None
                    raw_sgv_b = args.get("since_goal_ver")
                    try:
                        sgv_b = int(raw_sgv_b) if raw_sgv_b is not None and raw_sgv_b != "" else None
                    except (TypeError, ValueError):
                        sgv_b = None
                    b_out = self._task_page_locked(args, since_ver)
                    b_out.update(self._goal_payload_locked(b_caller, force_full=bool(args.get("full", False)), since_goal_ver=sgv_b))
                    b_out.update(decisions_version=self._decisions_version, archived_done_count=len(self._archived_done_ids))
                    self._attach_keep_alive_locked(b_out, b_caller)
                    return _jdump(b_out)
                if op == "add":
                    raw_title = str(args.get("title") or "").strip()
                    if not raw_title:
                        raise ValueError("board op='add' requires title")
                    title, details = _split_title_and_details(raw_title, str(args.get("details") or ""))
                    deps_add = _norm_depends(args.get("depends_on"))
                    next_tid = f"T{self._counters['task'] + 1}"
                    if deps_add and self._would_create_cycle(next_tid, deps_add):
                        raise ValueError("Adding this task would create a dependency cycle.")
                    self._counters["task"] += 1
                    tid = f"T{self._counters['task']}"
                    files = args.get("files") or []
                    if isinstance(files, str):
                        files = [files]
                    task = {
                        "id": tid,
                        "title": title,
                        "details": details,
                        "files": [str(f).strip() for f in files if str(f).strip()][:30],
                        "priority": _norm_priority(args.get("priority")),
                        "depends_on": deps_add,
                        "acceptance": str(args.get("acceptance") or "").strip()[:MAX_ACCEPTANCE_LEN],
                        "check_cmd": (str(args.get("check_cmd") or "").strip()[:MAX_CHECK_CMD_LEN] if session_key == self._leader_sid else ""),
                        "check_cwd": (str(args.get("check_cwd") or "").strip()[:MAX_CHECK_CMD_LEN] if session_key == self._leader_sid else ""),
                        "check_result": None,
                        "reviewer": None,
                        "review_note": "",
                        "status": "pending",
                        "owner": None,
                        "owner_name": "",
                        "created": now,
                        "updated": now,
                    }
                    self._task_context_locked(task, args)
                    self._tasks.append(task)
                    self._push_event("task_add", session_key, f"task:{tid}", f"+ {tid}: {title[:40]}")
                    self._save()
                    _emit_after = True
                    add_out = {"ok": True, "task": task}
                    self._attach_keep_alive_locked(add_out, session_key)
                    _result_json = _jdump(add_out)
                else:
                    tid = str(args.get("task_id") or "").strip().upper()
                    task = next((t for t in self._tasks if t["id"].upper() == tid), None)
                    if not task:
                        raise ValueError(f"Task '{tid}' not found")
                    auto_next = None
                    if task.get("lease_state") == "outcome_unknown" and op not in ("reopen",):
                        raise ValueError("Inspect and explicitly resolve the unknown outcome before modifying this task.")
                    if op == "claim":
                        if self._shutdown_requested:
                            raise ValueError("Swarm shutdown is active. Do not claim new tasks.")
                        if task["status"] == "in_progress" and task.get("owner") and task["owner"] != session_key:
                            raise ValueError(f"Task {tid} is already claimed by {task.get('owner_name')}")
                        operation_id = str(args.get("operation_id") or "")[:160]
                        if operation_id and task.get("claim_operation_id") == operation_id and task.get("owner") == session_key:
                            resp = {"ok": True, "task": task, "replayed": True}
                            self._attach_keep_alive_locked(resp, session_key)
                            return _jdump(resp)
                        if task.get("status") not in ("pending", "in_progress"):
                            raise ValueError(f"Task {tid} is not pending; resolve its existing outcome first.")
                        if self._task_files_conflict_locked(task, session_key):
                            raise ValueError(f"Task {tid} overlaps files locked by another worker.")
                        missing = self._missing_deps(task)
                        if missing and not bool(args.get("force", False)):
                            raise ValueError(f"Task {tid} is blocked by unfinished dependencies: {', '.join(missing)}.")
                        task.update(status="in_progress", owner=session_key, owner_name=me, updated=now)
                        if not task.get("lease_id") or task.get("lease_owner") != session_key:
                            self._set_lease_locked(task, session_key, now, operation_id)
                        ag = self._agents.get(session_key)
                        if ag:
                            t_title = str(task.get("title") or "")
                            if ag.get("role") in ("", "unassigned", "Worker") and t_title.startswith("[") and "]" in t_title:
                                inferred_role = t_title[1:t_title.index("]")].strip()[:40]
                                if inferred_role:
                                    ag["role"] = inferred_role
                            ag["focus"] = t_title[:MAX_FOCUS_LEN]
                            ag["state"] = "working"
                            ag["idle_cycles"] = 0
                            claim_name = _clean_short_name(args.get("name"), 28)
                            if claim_name:
                                self._apply_agent_rename_locked(session_key, claim_name, now, auto=False, push_ev=True)
                                me = ag.get("name") or me
                                task["owner_name"] = me
                            elif ag.get("auto_named", False) or _is_generic_agent_name(ag.get("name")):
                                auto_nm = _derive_short_task_name(t_title, str(ag.get("role") or ""), is_sub=False)
                                if auto_nm:
                                    self._apply_agent_rename_locked(session_key, auto_nm, now, auto=True, push_ev=False)
                                    me = ag.get("name") or me
                                    task["owner_name"] = me
                        self._push_event("task_claim", session_key, f"task:{tid}", f"{me} -> {tid}")
                        if session_key != self._leader_sid:
                            self._notify_leader({
                                "wake": "task_claimed",
                                "task": task,
                                "by": me,
                                "agent_id": session_key,
                                "note": f"Worker {me} ({session_key}) claimed free task {tid} and started working.",
                            })
                    elif op == "confirm":
                        if task.get("owner") != session_key or task.get("lease_id") != args.get("lease_id") or task.get("status") != "in_progress":
                            raise ValueError("Invalid task lease or owner; fetch the current task.")
                        task.update(lease_state="confirmed", lease_expires=now+AGENT_DEAD_TTL_SEC, updated=now)
                    elif op == "review":
                        note = str(args.get("details") or args.get("note") or "").strip()[:MAX_REVIEW_NOTE_LEN]
                        task.update(status="review", owner=task.get("owner") or session_key,
                                    owner_name=task.get("owner_name") or me, updated=now)
                        if note:
                            task["result"] = note
                        # Авто-снятие замков, если у агента больше нет активных in_progress задач
                        if not any(t_.get("owner") == session_key and t_.get("status") == "in_progress" for t_ in self._tasks):
                            self._release_agent_locks_locked(session_key)
                        self._push_event("task_done", session_key, f"task:{tid}", f"👀 review {tid} ({me})")
                        if session_key != self._leader_sid:
                            self._notify_leader({
                                "wake": "task_review",
                                "task": task,
                                "by": me,
                                "note": f"Task {tid} ready for review by {me}. Close with board(op='done', task_id='{tid}') or return with op='reject'.",
                            })
                        if bool(args.get("auto_claim", True)):
                            auto_next = self._auto_claim_next(session_key, now)
                    elif op == "reject":
                        note = str(args.get("details") or args.get("note") or "Needs fixes").strip()[:MAX_REVIEW_NOTE_LEN]
                        task["status"] = "in_progress"
                        task["review_note"] = note
                        task["reviewer"] = session_key
                        task["updated"] = now
                        prev_owner = task.get("owner")
                        self._push_event("task_blocked", session_key, f"task:{tid}", f"↩ {tid}: {note[:30]}")
                        if prev_owner and prev_owner != session_key:
                            self._notify_agent(prev_owner, {
                                "wake": "task_rejected",
                                "task": task,
                                "by": me,
                                "note": note,
                            })
                    elif op == "done":
                        force = bool(args.get("force", False))
                        if task.get("status") == "review" and task.get("owner") == session_key and session_key != self._leader_sid and not force:
                            raise ValueError(f"Self-approval blocked: {tid} is in review. Commander or another reviewer must close it.")
                        if _pre_check_result is not None:
                            task["check_result"] = _pre_check_result
                            if _pre_check_result["rc"] != 0 and not force:
                                task["status"] = "review"
                                task["updated"] = now
                                self._save()
                                _emit_after = True
                                chk_fail = {
                                    "ok": False,
                                    "error": f"check_cmd failed (rc={_pre_check_result['rc']}); task kept in review",
                                    "check_result": _pre_check_result,
                                    "task": task,
                                }
                                self._attach_keep_alive_locked(chk_fail, session_key)
                                _result_json = _jdump(chk_fail)
                        if _result_json is None:
                            note = str(args.get("details") or args.get("note") or "").strip()[:MAX_REVIEW_NOTE_LEN]
                            task.update(status="done", owner=task.get("owner") or session_key,
                                        owner_name=task.get("owner_name") or me, reviewer=session_key, updated=now)
                            if note:
                                task["result"] = note
                            if not any(t_.get("owner") == session_key and t_.get("status") == "in_progress" for t_ in self._tasks):
                                self._release_agent_locks_locked(session_key)
                            self._push_event("task_done", session_key, f"task:{tid}", f"✓ {tid} ({me})")
                            if session_key != self._leader_sid:
                                self._notify_leader({
                                    "wake": "task_done",
                                    "task": task,
                                    "by": me,
                                    "note": f"Task {tid} completed by {me}.",
                                })
                                if bool(args.get("auto_claim", True)):
                                    auto_next = self._auto_claim_next(session_key, now)
                            self._maybe_archive_done_locked()
                    elif op == "update":
                        st = str(args.get("status") or "").strip().lower()
                        note = str(args.get("details") or args.get("note") or "").strip()[:MAX_REVIEW_NOTE_LEN]
                        if st in ("pending", "todo"):
                            task["status"] = "pending"
                        elif st in ("in_progress", "doing"):
                            task["status"] = "in_progress"
                            task["owner"] = task.get("owner") or session_key
                            task["owner_name"] = task.get("owner_name") or me
                        elif st == "review":
                            task["status"] = "review"
                        elif st == "done":
                            if task.get("check_cmd") or (task.get("status") == "review" and session_key != self._leader_sid):
                                raise ValueError("Use board(op='done') instead of op='update' to run check_cmd and review verification.")
                            task["status"] = "done"
                            task["reviewer"] = session_key
                            self._push_event("task_done", session_key, f"task:{tid}", f"✓ {tid} ({me})")
                            if session_key != self._leader_sid:
                                self._notify_leader({"wake": "task_done", "task": task, "by": me})
                            self._maybe_archive_done_locked()
                        elif st == "blocked":
                            task["status"] = "blocked"
                            self._push_event("task_blocked", session_key, f"task:{tid}", f"⛔ {tid} ({me})")
                            if session_key != self._leader_sid:
                                self._notify_leader({"wake": "task_blocked", "task": task, "by": me, "reason": note})
                        if note:
                            task["result"] = note
                        task["updated"] = now
                    elif op == "reopen":
                        if task.get("lease_state") == "outcome_unknown":
                            self._require_leader(session_key, "board:resolve_unknown")
                            if not bool(args.get("force")):
                                raise ValueError("Unknown execution outcome: inspect first; force=true explicitly resolves the prior lease.")
                        task.update(status="pending", owner=None, owner_name="", updated=now)
                        for key in ("lease_id", "lease_state", "lease_owner", "lease_expires", "claim_operation_id"):
                            task.pop(key, None)
                    elif op == "delete":
                        self._tasks = [t for t in self._tasks if t["id"].upper() != tid]
                    else:
                        raise ValueError("board op must be: list, add, claim, review, reject, done, update, reopen, delete")
                    if _result_json is None:
                        self._save()
                        _emit_after = True
                        resp = {"ok": True, "task": task}
                        if auto_next:
                            resp["next_task"] = auto_next
                        if op == "claim" or auto_next:
                            sub_hint_b = self._free_subagents_hint_locked(session_key)
                            if sub_hint_b:
                                resp.update(sub_hint_b)
                        self._attach_keep_alive_locked(resp, session_key, auto_next=auto_next)
                        _result_json = _jdump(resp)

            elif action == "lock":
                self.touch_agent(session_key)
                paths = args.get("paths")
                if isinstance(paths, str):
                    paths = [paths]
                if not isinstance(paths, list) or not paths:
                    raise ValueError("lock requires non-empty paths list")
                me = self._agent_label(session_key, session_label)
                role = (self._agents.get(session_key) or {}).get("role") or "Agent"
                reason = str(args.get("reason") or "editing").strip()[:120]
                conflicts = []
                locked = []
                for raw_p in paths:
                    p_str = str(raw_p or "").strip()
                    if not p_str:
                        continue
                    is_dir = bool(args.get("recursive", False)) or os.path.isdir(p_str)
                    np = _norm_path(p_str, str(args.get("cwd") or "").strip() or None)
                    existing = None
                    for k_np, v_lk in self._locks.items():
                        if _paths_overlap(np, is_dir, k_np, v_lk.get("kind") == "dir"):
                            if v_lk.get("owner") != session_key:
                                existing = v_lk
                                break
                    if existing:
                        conflicts.append({"path": p_str, "held_by": existing.get("owner_name"), "reason": existing.get("reason")})
                    else:
                        self._locks[np] = {
                            "norm": np,
                            "path": p_str,
                            "kind": "dir" if is_dir else "file",
                            "owner": session_key,
                            "owner_session": session_key_orig,
                            "owner_name": me,
                            "role": role,
                            "reason": reason,
                            "time": now,
                        }
                        locked.append(p_str)
                        self._push_event("lock", session_key, f"lock:{np}", f"🔒 {Path(p_str).name}")
                self._save()
                _emit_after = True
                lk_out = {"ok": not conflicts, "locked": locked, "conflicts": conflicts}
                self._attach_keep_alive_locked(lk_out, session_key)
                _result_json = _jdump(lk_out)

            elif action == "unlock":
                self.touch_agent(session_key)
                paths = args.get("paths")
                if isinstance(paths, str):
                    paths = [paths]
                freed = []
                if not paths:
                    for k, v in list(self._locks.items()):
                        if v.get("owner") == session_key:
                            freed.append(v["path"])
                            self._locks.pop(k, None)
                else:
                    for raw_p in paths:
                        np = _norm_path(str(raw_p))
                        v = self._locks.get(np)
                        if v and v.get("owner") == session_key:
                            freed.append(v["path"])
                            self._locks.pop(np, None)
                self._save()
                _emit_after = True
                ulk_out = {"ok": True, "unlocked": freed}
                self._attach_keep_alive_locked(ulk_out, session_key)
                _result_json = _jdump(ulk_out)

            elif action == "say":
                self.touch_agent(session_key)
                text = str(args.get("text") or "").strip()
                if not text:
                    raise ValueError("say requires text")
                to = str(args.get("to") or "all").strip() or "all"
                me = self._agent_label(session_key, session_label)
                role = (self._agents.get(session_key) or {}).get("role") or "Agent"
                is_bc, target_sids = self._parse_recipients(to)
                self._counters["msg"] += 1
                msg = {
                    "id": self._counters["msg"],
                    "from_id": session_key,
                    "from_name": me,
                    "from_role": role,
                    "to": to,
                    "text": text[:MAX_MESSAGE_LEN],
                    "time": now,
                    "read_by": [session_key],
                }
                self._append_message(msg)

                if is_bc:
                    self._cond.notify_all()
                    self._push_event("say", session_key, "all", f"{me} → @all: {text[:45]}")
                elif target_sids:
                    for tid_sid in target_sids:
                        self._push_event("say", session_key, tid_sid, f"{me} → {self._agent_label(tid_sid)}: {text[:45]}")
                    # Silent 1-line CC to Commander for peer-to-peer visibility without bloating leader context
                    lsid = self._leader_sid
                    if lsid and session_key != lsid and lsid not in target_sids:
                        self._notify_leader({
                            "wake": "peer_msg_cc",
                            "from": me,
                            "from_id": session_key,
                            "to": ", ".join(self._agent_label(s) for s in target_sids),
                            "preview": text[:100],
                        })
                    self._cond.notify_all()
                else:
                    self._push_event("say", session_key, "all", f"{me} → {to}: {text[:45]}")
                    self._cond.notify_all()

                self._save()
                _emit_after = True
                say_out = {
                    "ok": True,
                    "sent": msg["id"],
                    "to": to,
                    "resolved_ids": "all" if is_bc else target_sids,
                    "leader_cc": bool(not is_bc and target_sids and self._leader_sid and session_key != self._leader_sid and self._leader_sid not in target_sids),
                }
                if session_key != self._leader_sid and _COMPLETION_RE.search(text):
                    open_mine = [t_["id"] for t_ in self._tasks if t_.get("owner") == session_key and t_.get("status") == "in_progress"]
                    my_locks = [v.get("path", k) for k, v in self._locks.items() if v.get("owner") == session_key]
                    if open_mine or my_locks:
                        parts_r = []
                        if open_mine:
                            parts_r.append(f"mark task(s) {', '.join(open_mine)} as done/review via board()")
                        if my_locks:
                            parts_r.append(f"unlock {len(my_locks)} held file lock(s) via unlock()")
                        say_out["reminder"] = "Completion detected in message - remember to " + " and ".join(parts_r) + "."
                elif session_key == self._leader_sid:
                    idle_rem = self._idle_workers_reminder_text()
                    if idle_rem:
                        say_out["idle_workers_reminder"] = idle_rem
                self._attach_keep_alive_locked(say_out, session_key)
                _result_json = _jdump(say_out)

            elif action == "inbox":
                self.touch_agent(session_key)
                q = self._wake_queues.get(session_key)
                has_q = bool(q)
                has_msg = self._has_unread_for_agent_locked(session_key)
                pending_results = [rid for rid, item in self._subagent_results.items()
                                   if not item.get("acked") and (session_key == self._leader_sid or item.get("requester_id") == session_key)]
                if since_ver > 0 and since_ver >= self._state_ver and not has_q and not has_msg and not pending_results:
                    unc_i = {"ok": True, "unchanged": True, "events": [], "messages": []}
                    self._attach_keep_alive_locked(unc_i, session_key)
                    _result_json = _jdump(unc_i)
                else:
                    events = list(q) if q else []
                    if q:
                        q.clear()
                    unread = self._collect_unread_messages(session_key)
                    my_tasks = [t for t in self._tasks if t.get("owner") == session_key and t.get("status") == "in_progress"]
                    inb_out: dict = {
                        "ok": True,
                        "events": events,
                        "messages": [
                            {"from": m["from_name"], "role": m.get("from_role"), "to": m["to"], "text": m["text"]}
                            for m in unread
                        ],
                        "active_tasks": [self._compact_task_locked(t) for t in my_tasks],
                        "pending_result_ids": [rid for rid, item in self._subagent_results.items()
                                               if not item.get("acked") and (session_key == self._leader_sid or item.get("requester_id") == session_key)],
                    }
                    if session_key == self._leader_sid:
                        idle_rem = self._idle_workers_reminder_text()
                        if idle_rem:
                            inb_out["idle_workers_reminder"] = idle_rem
                    sub_hint_i = self._free_subagents_hint_locked(session_key)
                    if sub_hint_i:
                        inb_out.update(sub_hint_i)
                    self._attach_keep_alive_locked(inb_out, session_key)
                    _result_json = _jdump(inb_out)

            elif action == "build_lock":
                self.touch_agent(session_key)
                op = str(args.get("op") or "acquire").strip().lower()
                me = self._agent_label(session_key, session_label)
                if op == "release":
                    if self._build_lock and self._build_lock.get("owner") == session_key:
                        self._build_lock = None
                        self._save()
                        _emit_after = True
                        _result_json = json.dumps({"ok": True, "released": True})
                    else:
                        _result_json = json.dumps({"ok": True, "released": False})
                elif self._build_lock and self._build_lock.get("owner") != session_key:
                    _result_json = json.dumps({
                        "ok": False,
                        "busy": True,
                        "held_by": self._build_lock.get("owner_name"),
                        "label": self._build_lock.get("label"),
                    }, ensure_ascii=False)
                else:
                    label = str(args.get("label") or args.get("reason") or "build").strip()[:80]
                    self._build_lock = {"owner": session_key, "owner_name": me, "label": label, "time": now}
                    self._push_event("build", session_key, "core", f"⚙ {me}: {label}")
                    self._save()
                    _emit_after = True
                    _result_json = json.dumps({"ok": True, "acquired": True, "label": label}, ensure_ascii=False)

            elif action == "subagent":
                op = str(args.get("op") or "status").strip().lower()
                if op == "status":
                    subs = [
                        {
                            "id": sid, "name": a.get("name"), "specialty": a.get("specialty") or "general",
                            "state": a.get("state"), "subagent_state": a.get("subagent_state") or "docked",
                            "assigned_to": a.get("assigned_to"), "assigned_to_name": a.get("assigned_to_name") or "",
                            "active_request_id": a.get("active_request_id") or "",
                            "task": a.get("subagent_task") or "",
                            "allow_write_paths": a.get("allow_write_paths") or [],
                        }
                        for sid, a in self._agents.items()
                        if self._is_subagent_locked(a) and a.get("state") not in ("offline", "dismissed")
                    ]
                    _result_json = _jdump({"ok": True, "subagents": subs, "queue": list(self._subagent_queue), "v": self._state_ver})
                elif op == "ack":
                    rid = str(args.get("request_id") or "")
                    rec = self._subagent_results.get(rid)
                    if not rec or (session_key not in (rec.get("requester_id"), self._leader_sid)):
                        raise ValueError("Result not found for requester")
                    if not rec.get("acked"):
                        previous = dict(rec)
                        rec["acked"] = True
                        rec["acked_time"] = now
                        rec.pop("summary", None)
                        rec.pop("result_files", None)
                        self._save()
                        if not self._flush_save():
                            self._subagent_results[rid] = previous
                            self._dirty = True
                            raise RuntimeError("ACK was not durable; result retained, retry ACK.")
                    for sid, q in self._wake_queues.items():
                        q[:] = [event for event in q if not (event.get("wake") == "subagent_result" and event.get("request_id") == rid)]
                    _result_json = _jdump({"ok": True, "acked": rid, "v": self._state_ver})
                elif op == "request":
                    self.touch_agent(session_key)
                    req_ag = self._agents.get(session_key)
                    if not req_ag:
                        raise ValueError("Join the swarm first before requesting a sub-agent (pass your agent_id).")
                    if self._is_subagent_locked(req_ag):
                        raise ValueError("Sub-agents cannot recursively request other sub-agents.")
                    operation_id = str(args.get("operation_id") or "")[:160]
                    op_key = session_key + "|" + operation_id
                    fingerprint = self._digest({k:v for k,v in args.items() if k not in ("agent_id","resume_token")})
                    if operation_id and op_key in self._request_ops:
                        prior = self._request_ops[op_key]
                        if isinstance(prior, dict) and prior.get("fingerprint") != fingerprint:
                            raise ValueError("operation_id already used with different request arguments")
                        rid_old = prior.get("request_id") if isinstance(prior,dict) else prior
                        return _jdump({"ok": True, "request_id": rid_old, "replayed": True, "v": self._state_ver})
                    if len(self._subagent_queue) >= 200:
                        raise ValueError("Sub-agent queue full; wait for capacity or cancel explicitly.")
                    if sum(not r.get("acked") for r in self._subagent_results.values()) >= 400:
                        raise ValueError("Unacknowledged result storage full; retrieve and acknowledge completed reports before requesting more.")
                    task_txt = str(args.get("task") or args.get("details") or args.get("instructions") or args.get("title") or "").strip()[:MAX_SUBAGENT_TASK_LEN]
                    if not task_txt:
                        raise ValueError("subagent request requires 'task' description")
                    spec = _norm_specialty(args.get("specialty"))
                    priority = _norm_priority(args.get("priority"))
                    raw_allow = args.get("allow_write_paths") or []
                    if isinstance(raw_allow, str):
                        raw_allow = [x.strip() for x in raw_allow.replace(";", ",").split(",") if x.strip()]
                    allow_paths = [str(p).strip() for p in raw_allow if str(p or "").strip()][:12]
                    timeout_sec = max(30.0, min(float(args.get("timeout_sec") or _SUBAGENT_DEFAULT_TTL_SEC), 900.0))
                    self._counters["subreq"] = int(self._counters.get("subreq") or 0) + 1
                    rid = f"SR{self._counters['subreq']}"
                    req_obj = {
                        "id": rid,
                        "requester_id": session_key,
                        "requester_name": req_ag.get("name") or session_key,
                        "specialty": spec,
                        "priority": priority,
                        "task": task_txt,
                        "subagent_name": _clean_short_name(args.get("name") or args.get("subagent_name"), 26),
                        "allow_write_paths": allow_paths,
                        "timeout_sec": timeout_sec,
                        "created": now,
                    }
                    self._task_context_locked(req_obj, args)
                    if operation_id:
                        self._request_ops[op_key] = {"request_id": rid, "fingerprint": fingerprint}
                    self._subagent_queue.append(req_obj)
                    dispatched = self._try_dispatch_subagent_queue_locked(now)
                    hit = next((sid for sid, d_rid in dispatched if d_rid == rid), None)
                    self._save()
                    persisted = self._flush_save()
                    if not persisted:
                        return _jdump({"ok":False, "request_id":rid, "outcome_unknown":True,
                                       "error_code":"state_persistence_failed","retryable":False,"v":self._state_ver})
                    _emit_after = True
                    if hit:
                        s_ag = self._agents[hit]
                        _result_json = _jdump({
                            "ok": True, "dispatched": True, "request_id": rid,
                            "subagent_id": hit, "subagent_name": s_ag.get("name"),
                            "specialty": s_ag.get("specialty") or "general",
                            "mode": "read_write_scoped" if allow_paths else "read_only",
                            "allow_write_paths": allow_paths,
                            "note": "Sub-agent is flying to you now. Continue other work or wait via swarm_read(action='wait'). Result arrives as wake='subagent_result'.",
                            "v": self._state_ver,
                        })
                    else:
                        pos = next((i + 1 for i, r in enumerate(self._subagent_queue) if r["id"] == rid), len(self._subagent_queue))
                        _result_json = _jdump({
                            "ok": True, "dispatched": False, "queued": True,
                            "request_id": rid, "queue_position": pos,
                            "note": "All sub-agents are busy or none joined yet. Request is queued by priority and will auto-dispatch when one returns.",
                            "v": self._state_ver,
                        })
                elif op == "return":
                    self.touch_agent(session_key)
                    sub_ag = self._agents.get(session_key)
                    if not self._is_subagent_locked(sub_ag):
                        raise ValueError("subagent return is only for agents joined with role='subagent'")
                    req_id = str(args.get("request_id") or sub_ag.get("active_request_id") or "").strip()
                    if sub_ag.get("subagent_state") != "assigned":
                        res = {"ok": True, "already_docked": True}
                        self._attach_keep_alive_locked(res, session_key)
                        _result_json = _jdump(res)
                    else:
                        if req_id and sub_ag.get("active_request_id") and req_id != sub_ag.get("active_request_id"):
                            raise ValueError(f"Mismatched request_id '{req_id}'; active is '{sub_ag.get('active_request_id')}'")
                        summary = str(args.get("summary") or args.get("details") or args.get("text") or "").strip()[:MAX_SUBAGENT_SUMMARY_LEN]
                        ok_flag = bool(args.get("ok", True))
                        res_files = args.get("result_files") or args.get("files") or []
                        if isinstance(res_files, str):
                            res_files = [x.strip() for x in res_files.split(",") if x.strip()]
                        dispatched_next = self._return_subagent_locked(
                            session_key, summary, ok_flag, list(res_files), "completed", now, notify_requester=True,
                        )
                        self._save()
                        _emit_after = True
                        reassigned = next((r_id for s_id, r_id in dispatched_next if s_id == session_key), None)
                        res = {
                            "ok": True, "returned": True, "request_id": req_id,
                            "subagent_state": sub_ag.get("subagent_state"),
                            "next_request_id": reassigned,
                        }
                        self._attach_keep_alive_locked(res, session_key)
                        _result_json = _jdump(res)
                elif op == "release":
                    self.touch_agent(session_key)
                    target_raw = str(args.get("target") or args.get("subagent_id") or "").strip()
                    target_sid = self._resolve_agent_sid(target_raw)
                    t_ag = self._agents.get(target_sid or "")
                    if not target_sid or not self._is_subagent_locked(t_ag):
                        raise ValueError(f"Sub-agent '{target_raw}' not found")
                    if session_key != self._leader_sid and t_ag.get("assigned_to") != session_key:
                        raise ValueError("Only the requester or Commander can release this sub-agent.")
                    if t_ag.get("is_api") and callable(self._api_stop_cb):
                        self._api_stop_cb(target_sid)
                    self._return_subagent_locked(target_sid, "Освобождён заказчиком/Командиром", False, [], "released", now)
                    self._save()
                    _emit_after = True
                    _result_json = _jdump({"ok": True, "released": target_sid, "v": self._state_ver})
                elif op == "cancel":
                    rid = str(args.get("request_id") or "").strip().upper()
                    before = len(self._subagent_queue)
                    for req in self._subagent_queue:
                        if req.get("id") == rid and (req.get("requester_id") == session_key or session_key == self._leader_sid):
                            self._cancel_queued_locked(req, "cancelled", now)
                    self._subagent_queue = [
                        r for r in self._subagent_queue
                        if not (r.get("id") == rid and (r.get("requester_id") == session_key or session_key == self._leader_sid))
                    ]
                    removed = len(self._subagent_queue) < before
                    if removed:
                        self._save()
                        if not self._flush_save():
                            raise RuntimeError("Cancellation stored in memory; persistence failed. Do not retry execution.")
                        _emit_after = True
                    _result_json = _jdump({"ok": True, "cancelled": removed, "request_id": rid, "v": self._state_ver})
                else:
                    raise ValueError("subagent op must be: request, return, release, cancel, status")

            elif action == "rename":
                self.touch_agent(session_key)
                if session_key not in self._agents:
                    raise ValueError("Join the swarm first before renaming (pass your agent_id).")
                new_raw = _clean_short_name(args.get("name"), 28)
                if not new_raw:
                    raise ValueError("rename requires a non-empty short 'name' (1-3 words, max 28 chars)")
                new_focus = args.get("focus")
                old_name, final_name = self._apply_agent_rename_locked(
                    session_key, new_raw, now, auto=False, focus=new_focus, push_ev=True
                )
                self._save()
                _emit_after = True
                ren_out = {"ok": True, "id": session_key, "old_name": old_name, "name": final_name}
                if new_focus is not None and str(new_focus).strip():
                    ren_out["focus"] = self._agents[session_key].get("focus", "")
                self._attach_keep_alive_locked(ren_out, session_key)
                _result_json = _jdump(ren_out)

            elif _result_json is None:
                raise ValueError(
                    "Unknown swarm action. Available: join, resume, rename, assign, board, lock, unlock, say, report, decisions, build_lock, subagent, dismiss, leave, shutdown, status, wait, heartbeat, inbox"
                )

        # Вызываем callbacks строго ВНЕ SWARM._lock (исключает инверсию замков с BUS / ACT_LOCK)
        if _emit_after:
            self._emit()
        if _report_cb_args is not None:
            cb = self._on_report
            if cb:
                try:
                    cb(*_report_cb_args)
                except Exception:
                    pass
        assert _result_json is not None
        return _result_json

    def _do_shutdown(self, by: str, reason: str) -> dict:
        now = time.time()
        self._shutdown_requested = True
        self._shutdown_info = {"by": by, "reason": reason, "time": now}
        self._locks.clear()
        self._build_lock = None
        for req in self._subagent_queue:
            self._cancel_queued_locked(req, "shutdown", now)
        self._subagent_queue.clear()
        for sid, a in self._agents.items():
            self._requeue_agent_tasks_locked(sid, "swarm stopped", now)
            if self._is_subagent_locked(a) and a.get("subagent_state") == "assigned":
                rid = a.get("active_request_id")
                if rid:
                    self._subagent_results.setdefault(rid, {
                        "request_id": rid, "requester_id": a.get("assigned_to"), "subagent_id": sid,
                        "ok":False, "status":"partial", "reason":"shutdown",
                        "summary":"Stopped; running work may be incomplete. No automatic replay.",
                        "result_files": [], "time":now, "acked":False,
                    })
                a["subagent_state"] = "docked"
                a["assigned_to"] = None
                a["assigned_to_name"] = ""
                a["active_request_id"] = ""
                a["allow_write_paths"] = []
                a["allow_write_norm"] = []
            if a.get("state") != "offline":
                a["state"] = "dismissed"
        self._push_event("shutdown", by, "all", f"🛑 Стоп роя: {reason[:50]}")
        self._notify_all_agents({
            "wake": "shutdown",
            "by": by,
            "reason": reason,
            "action": "STOP_AND_SUMMARIZE",
        })
        if callable(self._api_stop_cb):
            try:
                self._api_stop_cb(None)
            except Exception:
                pass
        self._save()
        persisted = self._flush_save()
        snap = self.snapshot()
        return {"ok": persisted, "persistence_failed": not persisted, "shutdown": True, "by": by, "reason": reason, "swarm": snap}

    # ── UI management endpoints ──
    def ui_toggle(self, enabled: bool | None = None, goal: str | None = None) -> dict:
        with self._lock:
            self._enabled = (not self._enabled) if enabled is None else bool(enabled)
            if self._enabled:
                self._shutdown_requested = False
                self._shutdown_info = None
            if goal is not None:
                self._set_goal_locked(goal)
            self._save()
            snap = self.snapshot()
        self._emit()
        return {"ok": True, "swarm": snap}

    def ui_set_goal(self, goal: str) -> dict:
        with self._lock:
            self._set_goal_locked(goal)
            self._save()
            snap = self.snapshot()
        self._emit()
        return {"ok": True, "swarm": snap}

    def ui_task(
        self, op: str, title: str = "", task_id: str = "", details: str = "",
        priority: str = "normal", depends_on=None, acceptance: str = "", check_cmd: str = "", check_cwd: str = ""
    ) -> dict:
        with self._lock:
            now = time.time()
            if op == "add":
                raw_title = str(title or "").strip()
                if not raw_title:
                    raise ValueError("Укажи название задачи")
                clean_title, clean_details = _split_title_and_details(raw_title, str(details or ""))
                deps_ui = _norm_depends(depends_on)
                next_tid = f"T{self._counters['task'] + 1}"
                if deps_ui and self._would_create_cycle(next_tid, deps_ui):
                    raise ValueError("Добавление этой задачи создаст цикл зависимостей")
                self._counters["task"] += 1
                tid = f"T{self._counters['task']}"
                task = {
                    "id": tid, "title": clean_title, "details": clean_details,
                    "files": [], "priority": _norm_priority(priority), "depends_on": deps_ui,
                    "acceptance": str(acceptance or "").strip()[:MAX_ACCEPTANCE_LEN],
                    "check_cmd": str(check_cmd or "").strip()[:MAX_CHECK_CMD_LEN],
                    "check_cwd": str(check_cwd or "").strip()[:MAX_CHECK_CMD_LEN],
                    "check_result": None, "reviewer": None, "review_note": "",
                    "status": "pending", "owner": None, "owner_name": "", "created": now, "updated": now,
                }
                self._tasks.append(task)
                self._push_event("task_add", "user", f"task:{tid}", f"+ {tid}: {clean_title[:40]}")
                self._notify_leader({"wake": "task_added_by_user", "task": task})
            elif op == "delete":
                self._tasks = [t for t in self._tasks if t["id"].upper() != task_id.upper()]
            elif op == "toggle":
                for t in self._tasks:
                    if t["id"].upper() == task_id.upper():
                        t["status"] = "pending" if t["status"] == "done" else "done"
                        t["updated"] = now
                        break
            self._save()
            snap = self.snapshot()
        self._emit()
        return {"ok": True, "swarm": snap}

    def ui_unlock(self, path: str | None = None) -> dict:
        with self._lock:
            if not path:
                self._locks.clear()
                self._build_lock = None
            else:
                np = _norm_path(path)
                self._locks.pop(np, None)
                for k, v in list(self._locks.items()):
                    if v.get("path") == path:
                        self._locks.pop(k, None)
            self._save()
            snap = self.snapshot()
        self._emit()
        return {"ok": True, "swarm": snap}

    def ui_user_say(self, text: str, to: str | list[str] = "all", from_id: str | None = None) -> dict:
        text = str(text or "").strip()
        if not text:
            raise ValueError("Пустое сообщение")
        if isinstance(to, (list, tuple)):
            parts_to = [str(x).strip() for x in to if str(x or "").strip()]
            to_clean = ", ".join(parts_to) if parts_to else "all"
        else:
            to_clean = str(to or "all").strip() or "all"
        with self._lock:
            self._enabled = True
            self._counters["msg"] += 1
            fid = str(from_id or "user").strip() or "user"
            is_spoof = False
            if fid != "user" and fid in self._agents:
                ag = self._agents[fid]
                sender_id = fid
                sender_name = ag.get("name") or fid
                sender_role = ag.get("role") or "Agent"
                is_spoof = True
            else:
                sender_id = "user"
                sender_name = "Ты (Владелец)"
                sender_role = "Owner"

            msg = {
                "id": self._counters["msg"],
                "from_id": sender_id,
                "from_name": sender_name,
                "from_role": sender_role,
                "to": to_clean,
                "text": text[:MAX_MESSAGE_LEN],
                "time": time.time(),
                "read_by": [sender_id],
            }
            if is_spoof:
                msg["spoofed"] = True
            self._append_message(msg)

            is_bc, target_sids = self._parse_recipients(to_clean)
            if is_bc:
                self._push_event("say", sender_id, "all", f"{sender_name} → @all: {text[:45]}")
            elif target_sids:
                for ts_id in target_sids:
                    self._push_event("say", sender_id, ts_id, f"{sender_name} → {self._agent_label(ts_id)}: {text[:45]}")
                lsid = self._leader_sid
                if is_spoof and lsid and sender_id != lsid and lsid not in target_sids:
                    self._notify_leader({
                        "wake": "peer_msg_cc",
                        "from": sender_name,
                        "from_id": sender_id,
                        "to": ", ".join(self._agent_label(s) for s in target_sids),
                        "preview": text[:100],
                    })
            else:
                self._push_event("say", sender_id, to_clean, f"{sender_name} → {to_clean}: {text[:45]}")
            self._cond.notify_all()
            self._save()
            snap = self.snapshot()
        self._emit()
        return {"ok": True, "swarm": snap}

    def ui_set_leader(self, sid: str) -> dict:
        with self._lock:
            if sid not in self._agents:
                raise ValueError("Агент не найден")
            old = self._leader_sid
            if old and old != sid and old in self._agents:
                self._agents[old]["role"] = "Worker"
            self._leader_sid = sid
            self._agents[sid]["role"] = "Leader"
            self._agents[sid]["state"] = "working"
            self._notify_agent(sid, {
                "wake": "promoted_to_leader",
                "note": "The human promoted you to Swarm Commander. Check swarm(action='status') and coordinate the team.",
            })
            self._push_event("join", sid, "core", f"👑 {self._agents[sid]['name']} назначен Командиром")
            self._save()
            snap = self.snapshot()
        self._emit()
        return {"ok": True, "swarm": snap}

    def ui_dismiss(self, sid: str, reason: str = "Остановлен пользователем") -> dict:
        with self._lock:
            if sid not in self._agents:
                raise ValueError("Агент не найден")
            a = self._agents[sid]
            a["state"] = "dismissed"
            if self._is_subagent_locked(a):
                self._return_subagent_locked(sid, "Суб-агент отпущен пользователем", False, [], "dismissed", time.time())
            self._release_requesters_subagents_locked(sid, f"requester {a.get('name') or sid} dismissed", time.time())
            self._release_agent_locks_locked(sid)
            self._requeue_agent_tasks_locked(sid, f"prev owner {a.get('name') or sid} dismissed by user", time.time())
            if self._leader_sid == sid:
                self._leader_sid = None
            self._notify_agent(sid, {
                "wake": "dismiss",
                "by": "user",
                "reason": reason,
                "action": "STOP_AND_SUMMARIZE",
            })
            self._save()
            snap = self.snapshot()
        self._emit()
        return {"ok": True, "swarm": snap}

    def ui_shutdown(self, reason: str = "Остановлено человеком") -> dict:
        with self._lock:
            res = self._do_shutdown("user", str(reason or "Остановлено человеком").strip()[:MAX_REASON_LEN])
        self._emit()
        return res

    def ui_decision(self, op: str = "add", text: str = "", decision_id: str = "") -> dict:
        with self._lock:
            now = time.time()
            if op == "add":
                dtext = str(text or "").strip()[:MAX_DECISION_LEN]
                if not dtext:
                    raise ValueError("Пустой текст решения")
                self._counters["dec"] = int(self._counters.get("dec") or 0) + 1
                self._decisions.append({"id": f"D{self._counters['dec']}", "text": dtext, "author": "user", "time": now})
                if len(self._decisions) > MAX_DECISIONS:
                    self._decisions = self._decisions[-MAX_DECISIONS:]
                self._decisions_version += 1
            elif op in ("delete", "remove"):
                did = str(decision_id or "").strip().upper()
                before_n = len(self._decisions)
                self._decisions = [d for d in self._decisions if str(d.get("id") or "").upper() != did]
                if len(self._decisions) != before_n:
                    self._decisions_version += 1
            self._save()
            snap = self.snapshot()
        self._emit()
        return {"ok": True, "swarm": snap}

    def ui_autopilot(self, enabled: bool | None = None) -> dict:
        with self._lock:
            self._autopilot_enabled = (not self._autopilot_enabled) if enabled is None else bool(enabled)
            self._save()
            snap = self.snapshot()
        self._emit()
        return {"ok": True, "autopilot_enabled": snap["autopilot_enabled"], "swarm": snap}

    def autopilot_status(self, agent_id: str = "", paused: bool = False) -> dict:
        """Эндпоинт для opt-in Userscript Автопилота: подсказывает, нужно ли мягко пингануть вкладку."""
        with self._lock:
            self._prune()
            now = time.time()
            agents_list = [
                {
                    "id": sid,
                    "name": a.get("name") or sid,
                    "role": a.get("role") or "Agent",
                    "state": a.get("state") or "working",
                    "is_leader": sid == self._leader_sid,
                }
                for sid, a in self._agents.items()
                if a.get("state") not in ("offline", "dismissed") and not a.get("is_api")
            ]
            base = {
                "ok": True,
                "enabled": self._enabled,
                "autopilot": self._autopilot_enabled,
                "paused": bool(paused),
                "shutdown": self._shutdown_requested,
                "state_ver": self._state_ver,
                "cooldown_sec": 15,
                "should_nudge": False,
                "reason": "",
                "suggested_prompt": "",
                "agents": agents_list,
            }
            if paused:
                base["reason"] = "paused"
                return base
            if not self._enabled:
                base["reason"] = "swarm_disabled"
                return base
            if not self._autopilot_enabled:
                base["reason"] = "autopilot_off"
                return base
            if self._shutdown_requested:
                base["reason"] = "shutdown"
                return base

            aid = str(agent_id or "").strip()
            resolved = self._resolve_agent_sid(aid) if aid else None
            if not resolved or resolved not in self._agents:
                base["reason"] = "agent_not_selected" if not aid else "agent_not_found"
                return base
            ag = self._agents[resolved]
            if ag.get("state") == "dismissed":
                base["reason"] = "agent_dismissed"
                return base

            silent_sec = max(0.0, now - float(ag.get("last_seen") or 0.0))
            has_q = bool(self._wake_queues.get(resolved))
            has_msg = self._has_unread_for_agent_locked(resolved)
            has_my_task = any(t.get("owner") == resolved and t.get("status") == "in_progress" for t in self._tasks)
            done_ids = self._task_done_set()
            has_free_task = (resolved != self._leader_sid) and any(
                t.get("status") == "pending" and all(str(d).upper() in done_ids for d in (t.get("depends_on") or []))
                for t in self._tasks
            )
            has_leader_work = (resolved == self._leader_sid) and (
                any(t.get("status") == "review" for t in self._tasks)
                or bool(self._idle_workers_summary(now))
            )

            reason = ""
            if (has_q or has_msg) and silent_sec >= 8.0:
                reason = "unread_events"
            elif (has_my_task or has_free_task or has_leader_work) and silent_sec >= 15.0:
                reason = "pending_work"
            elif silent_sec >= 25.0:
                reason = "idle_dropout"

            base["agent_id"] = resolved
            base["silent_sec"] = int(silent_sec)
            if reason:
                base["should_nudge"] = True
                base["reason"] = reason
                if silent_sec >= 45.0:
                    base["suggested_prompt"] = (
                        f"Продолжай работу в Рое Ncodex: вызови swarm(action='resume', agent_id='{resolved}') "
                        "и сразу выполняй следующий шаг по доске задач."
                    )
                else:
                    base["suggested_prompt"] = (
                        f"Продолжай дежурство в Рое Ncodex: вызови swarm_read(action='wait', agent_id='{resolved}', "
                        f"timeout_sec=28, since_ver={self._state_ver}) и обработай события."
                    )
            else:
                base["reason"] = "active_ok"
            return base

    def ui_subagent_release(self, sub_id: str, reason: str = "Возвращён в столбик пользователем") -> dict:
        with self._lock:
            ag = self._agents.get(sub_id)
            if not ag or not self._is_subagent_locked(ag):
                raise ValueError("Суб-агент не найден")
            if ag.get("is_api") and callable(self._api_stop_cb):
                try:
                    self._api_stop_cb(sub_id)
                except Exception:
                    pass
            self._return_subagent_locked(sub_id, reason, False, [], "ui_release", time.time())
            self._save()
            snap = self.snapshot()
        self._emit()
        return {"ok": True, "swarm": snap}

    # ── Built-in Read-Only API Sub-Agents Hooks ──
    def api_set_callbacks(self, wake_cb, stop_cb) -> None:
        with self._lock:
            self._api_wake_cb = wake_cb
            self._api_stop_cb = stop_cb

    def api_sync_agents(self, pool_size: int, enabled: bool, ready: bool = True) -> list[str]:
        now = time.time()
        registered: list[str] = []
        with self._lock:
            want_ids = [f"api-sub-{i}" for i in range(1, max(0, int(pool_size)) + 1)] if enabled else []
            want_set = set(want_ids)
            for sid, a in self._agents.items():
                if a.get("is_api") and (not ready or sid not in want_set):
                    a["api_ready"] = False
            for sid in list(self._agents.keys()):
                a = self._agents.get(sid)
                if a and a.get("is_api") and sid not in want_set:
                    a["state"] = "dismissed"
                    if a.get("subagent_state") == "assigned":
                        self._return_subagent_locked(sid, "API-субагент отключён в настройках", False, [], "api_disabled", now)
                    self._agents.pop(sid, None)
                    self._wake_queues.pop(sid, None)
                    self._unread_by_sid.pop(sid, None)
            for idx, sid in enumerate(want_ids, 1):
                if sid not in self._agents:
                    self._agents[sid] = {
                        "id": sid,
                        "session": f"api-internal-{sid}",
                        "name": f"API-Помощник-{idx}",
                        "role": "Subagent",
                        "specialty": "general",
                        "is_subagent": True,
                        "is_api": True,
                        "subagent_state": "docked",
                        "assigned_to": None,
                        "assigned_to_name": "",
                        "active_request_id": "",
                        "subagent_task": "",
                        "subagent_deadline": 0.0,
                        "allow_write_paths": [],
                        "allow_write_norm": [],
                        "last_return_ts": 0.0,
                        "auto_named": True,
                        "focus": "API Read-Only (в пуле)",
                        "state": "standby",
                        "joined": now,
                        "last_seen": now,
                        "last_ver": self._state_ver,
                    }
                else:
                    a = self._agents[sid]
                    a["is_api"] = True
                    a["session"] = f"api-internal-{sid}"
                    a["is_subagent"] = True
                    a["last_seen"] = now
                    if a.get("state") in ("offline", "dismissed") and not self._shutdown_requested:
                        a["state"] = "standby"
                        a["subagent_state"] = "docked"
                self._agents[sid]["api_ready"] = bool(ready)
                registered.append(sid)
            if ready and registered and not self._shutdown_requested:
                self._try_dispatch_subagent_queue_locked(now)
            self._state_ver += 1
            self._save()
        self._emit()
        return registered

    def api_subagent_heartbeat(self, sub_id: str, focus: str | None = None) -> None:
        with self._lock:
            a = self._agents.get(sub_id)
            if not a:
                return
            a["last_seen"] = time.time()
            if focus:
                a["focus"] = str(focus)[:120]

    def api_subagent_finish(self, sub_id: str, request_id: str, summary: str, ok: bool = True, reason: str = "done") -> None:
        with self._lock:
            a = self._agents.get(sub_id)
            if not a or not a.get("is_api"):
                return
            if request_id and a.get("active_request_id") and a.get("active_request_id") != request_id:
                return
            if a.get("subagent_state") != "assigned":
                return
            self._return_subagent_locked(sub_id, summary, bool(ok), [], reason, time.time(), notify_requester=True)
            self._save()
        self._emit()

    def ui_rename(self, sid: str, name: str) -> dict:
        clean = _clean_short_name(name, 28)
        if not clean:
            raise ValueError("Укажи короткое имя (1-3 слова)")
        with self._lock:
            if sid not in self._agents:
                raise ValueError("Агент не найден")
            self._apply_agent_rename_locked(sid, clean, time.time(), auto=False, push_ev=True)
            self._save()
            snap = self.snapshot()
        self._emit()
        return {"ok": True, "swarm": snap}

    def ui_reset(self) -> dict:
        with self._lock:
            # Ротируем swarm_archive.json в swarm_archives/, чтобы старые T1..TN не ломали depends_on нового забега
            ap = self._archive_path
            if ap and ap.is_file():
                try:
                    raw_txt = ap.read_text(encoding="utf-8").strip()
                    if raw_txt and raw_txt != "[]":
                        arch_dir = ap.parent / "swarm_archives"
                        arch_dir.mkdir(parents=True, exist_ok=True)
                        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                        dest = arch_dir / f"swarm_archive_{stamp}.json"
                        ap.replace(dest)
                    else:
                        ap.unlink(missing_ok=True)
                except OSError:
                    pass
            self._leader_sid = None
            self._shutdown_requested = False
            self._shutdown_info = None
            if callable(self._api_stop_cb):
                try:
                    self._api_stop_cb(None)
                except Exception:
                    pass
            # Сохраняем список виртуальных API-субагентов перед сбросом, чтобы вернуть их в пул
            api_subs = [dict(a) for a in self._agents.values() if a.get("is_api")]
            self._agents.clear()
            for a in api_subs:
                a["state"] = "standby"
                a["subagent_state"] = "docked"
                a["assigned_to"] = None
                a["assigned_to_name"] = ""
                a["active_request_id"] = ""
                a["subagent_task"] = ""
                a["focus"] = "API Read-Only (в пуле)"
                a["last_seen"] = time.time()
                self._agents[a["id"]] = a
            self._tasks.clear()
            self._archived_done_ids.clear()
            self._decisions.clear()
            self._decisions_version += 1
            self._locks.clear()
            self._build_lock = None
            self._subagent_queue.clear()
            self._messages.clear()
            self._msg_by_id.clear()
            self._unread_by_sid.clear()
            self._reports.clear()
            self._events.clear()
            self._wake_queues.clear()
            self._leader_digest.clear()
            self._goal_seen_by.clear()
            old_subreq = self._counters.get("subreq", 0)
            old_agent = self._counters.get("agent", 0)
            self._counters = {"task": 0, "msg": 0, "ev": 0, "rep": 0, "agent": old_agent, "dec": 0, "subreq": old_subreq}
            self._state_ver += 1
            self._board_floor = self._state_ver
            self._board_index.clear()
            self._board_tombstones.clear()
            self._agent_index.clear()
            self._agent_tombstones.clear()
            self._lock_index.clear()
            self._lock_tombstones.clear()
            self._capture_delta_locked()
            self._cond.notify_all()
            self._write_state_locked(compact=True)
            snap = self.snapshot()
        self._emit()
        return {"ok": True, "swarm": snap}


SWARM = SwarmManager()
