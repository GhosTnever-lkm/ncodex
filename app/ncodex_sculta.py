"""Sculta 3D modeling engine integration for ncodex (persistent stdio MCP bridge + CLI Pro tools).

Provides a single stateful `sculta` tool backed by `sculta-mcp.exe` and `sculta.exe` CLI so AI
agents connected to ncodex can generate, edit, inspect, lint (engineering profiles), checkpoint,
preview (1-call inline PNG & custom 3D camera), build from parametric presets, inspect external
3D files (.glb/.obj/.stl), and export production bundles (.glb, .step, .3mf, .stl, .obj, .svg,
.png, .blend) without external setup.
"""
from __future__ import annotations

from collections import deque
import base64
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DEFAULT_CARGO_BIN = Path.home() / ".cargo" / "bin"
_APP_ROOT = Path(__file__).resolve().parent.parent
_PREVIEW_DIR = _APP_ROOT / "data" / "sculta_previews"

_ALL_ACTIONS = [
    "status",
    "eval",
    "preview",
    "presets",
    "preset",
    "inspect",
    "inspect_file",
    "lint_cli",
    "render_camera",
    "tx",
    "export",
    "bundle",
    "spec",
    "restart",
]


def _find_exe(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    candidate = _DEFAULT_CARGO_BIN / (name if name.lower().endswith(".exe") else f"{name}.exe")
    if candidate.is_file():
        return str(candidate)
    return None


def _default_cwd(roots: list[str] | None) -> str:
    for r in roots or []:
        try:
            p = Path(os.path.expandvars(os.path.expanduser(str(r)))).resolve()
            if p.is_dir():
                return str(p)
        except OSError:
            pass
    return str(Path.home())


def _ensure_preview_dir() -> Path:
    try:
        _PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        return _PREVIEW_DIR
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "ncodex_sculta_previews"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _safe_slug(name: str, default: str = "model") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "").strip()).strip("._-")
    return cleaned[:64] or default


def _num(params: dict, key: str, default: float, lo: float | None = None, hi: float | None = None) -> float:
    raw = params.get(key, default)
    try:
        val = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"Параметр '{key}' должен быть числом (получено: {raw!r})")
    if not math.isfinite(val):
        raise ValueError(f"Параметр '{key}' должен быть конечным числом")
    if lo is not None and val < lo:
        raise ValueError(f"Параметр '{key}' должен быть >= {lo}")
    if hi is not None and val > hi:
        raise ValueError(f"Параметр '{key}' должен быть <= {hi}")
    return val


def _inum(params: dict, key: str, default: int, lo: int | None = None, hi: int | None = None) -> int:
    val = int(round(_num(params, key, float(default))))
    if lo is not None and val < lo:
        raise ValueError(f"Параметр '{key}' должен быть >= {lo}")
    if hi is not None and val > hi:
        raise ValueError(f"Параметр '{key}' должен быть <= {hi}")
    return val


# ───────────────────────── Parametric Presets (Watertight) ─────────────────────────


def _preset_gear(p: dict) -> str:
    teeth = _inum(p, "teeth", 24, 6, 120)
    mod = _num(p, "module", 2.0, 0.3, 20.0)
    height = _num(p, "height", 10.0, 1.0, 100.0)
    bore = _num(p, "bore", 8.0, 0.0, 200.0)
    hub_d = _num(p, "hub_d", max(bore + 6.0, 16.0) if bore > 0 else 16.0, 0.0, 240.0)
    hub_h = _num(p, "hub_h", 4.0, 0.0, 60.0)
    pitch_d = teeth * mod
    if bore >= pitch_d * 0.75:
        raise ValueError(f"bore ({bore}) слишком большой для делительного диаметра ({pitch_d:.1f})")
    lines = [
        'units("mm")',
        f"body = gear({teeth}, m={mod:.4g}, h={height:.4g}, bore={bore:.4g})",
    ]
    if hub_h > 0 and hub_d > bore + 1.5 and hub_d < pitch_d * 0.85:
        hub_r = hub_d / 2.0
        if bore > 0:
            bore_r = bore / 2.0
            lines.append(
                f"hub = pipe({hub_r:.4g}, {bore_r:.4g}, {hub_h + 0.5:.4g}) | move(0, 0, {height - 0.5:.4g})"
            )
        else:
            lines.append(
                f"hub = cyl({hub_r:.4g}, {hub_h + 0.5:.4g}, segs=48) | move(0, 0, {height - 0.5:.4g})"
            )
        lines.append("gear_part = body | add(hub) | mat(color=(0.76, 0.78, 0.82), metallic=0.85, roughness=0.28) | smooth(35)")
    else:
        lines.append("gear_part = body | mat(color=(0.76, 0.78, 0.82), metallic=0.85, roughness=0.28) | smooth(35)")
    return "\n".join(lines)


def _preset_enclosure(p: dict) -> str:
    w = _num(p, "width", 80.0, 16.0, 500.0)
    d = _num(p, "depth", 50.0, 16.0, 500.0)
    h = _num(p, "height", 30.0, 8.0, 300.0)
    wall = _num(p, "wall", 2.5, 0.8, min(w, d, h) * 0.25)
    boss_d = _num(p, "boss_d", 6.5, 0.0, 24.0)
    hole_d = _num(p, "hole_d", 3.0, 0.0, 16.0)
    iw = w - 2.0 * wall
    id_ = d - 2.0 * wall
    ih = h - wall
    lines = [
        'units("mm")',
        f"outer = box({w:.4g}, {d:.4g}, {h:.4g}) | align_z0(0)",
        f"cavity = box({iw:.4g}, {id_:.4g}, {ih + 2.0:.4g}) | align_z0({wall:.4g})",
        "case_body = outer | cut(cavity)",
    ]
    if boss_d >= 3.0:
        br = boss_d / 2.0
        bx = iw / 2.0 - br - 0.5
        by = id_ / 2.0 - br - 0.5
        bh = ih - 1.0
        if bx > 1.0 and by > 1.0 and bh > 2.0:
            lines.append(f"_b = cyl({br:.4g}, {bh:.4g}, segs=24) | align_z0({wall - 0.5:.4g})")
            for idx, (sx, sy) in enumerate([(-bx, -by), (bx, -by), (bx, by), (-bx, by)], 1):
                lines.append(f"case_body = case_body | add(_b, at=({sx:.4g}, {sy:.4g}, 0))")
            if 0.8 <= hole_d < boss_d - 1.2:
                hr = hole_d / 2.0
                lines.append(f"_h = cyl({hr:.4g}, {bh + 2.0:.4g}, segs=20) | align_z0({wall + 1.0:.4g})")
                for sx, sy in [(-bx, -by), (bx, -by), (bx, by), (-bx, by)]:
                    lines.append(f"case_body = case_body | cut(_h, at=({sx:.4g}, {sy:.4g}, 0))")
    lines.append("enclosure = case_body | mat(color=(0.18, 0.21, 0.26), metallic=0.1, roughness=0.45)")
    return "\n".join(lines)


def _preset_bracket(p: dict) -> str:
    w = _num(p, "width", 40.0, 12.0, 300.0)
    d = _num(p, "depth", 40.0, 12.0, 300.0)
    h = _num(p, "height", 40.0, 12.0, 300.0)
    t = _num(p, "thickness", 5.0, 1.5, min(w, d, h) * 0.4)
    hole_d = _num(p, "hole_d", 6.0, 0.0, min(w, d, h) * 0.5)
    rib = bool(p.get("rib", True))
    lines = [
        'units("mm")',
        f"_base = box({w:.4g}, {d:.4g}, {t:.4g}) | move(0, 0, {t / 2.0:.4g})",
        f"_wall = box({w:.4g}, {t:.4g}, {h:.4g}) | move(0, {-d / 2.0 + t / 2.0:.4g}, {h / 2.0:.4g})",
        "part = _base | add(_wall)",
    ]
    if rib and w >= t * 3.0 and d >= t * 2.5 and h >= t * 2.5:
        ry0 = -d / 2.0 + t - 0.2
        ry1 = d / 2.0 - t * 0.6
        rz0 = t - 0.2
        rz1 = h - t * 0.6
        lines.append(
            f"_gusset = extrude2d([({ry0:.4g}, {rz0:.4g}), ({ry1:.4g}, {rz0:.4g}), ({ry0:.4g}, {rz1:.4g})], "
            f"{-t / 2.0:.4g}, {t / 2.0:.4g}) | rot(90, 0, 90)"
        )
        lines.append("part = part | add(_gusset)")
    if hole_d >= 1.5:
        hr = hole_d / 2.0
        hx = w * 0.28
        hy_base = d * 0.16
        hz_wall = h * 0.6
        lines.append(f"_hb = cyl({hr:.4g}, {t + 4.0:.4g}, segs=28) | move(0, 0, {t / 2.0:.4g})")
        lines.append(f"part = part | cut(_hb, at=({-hx:.4g}, {hy_base:.4g}, 0)) | cut(_hb, at=({hx:.4g}, {hy_base:.4g}, 0))")
        lines.append(
            f"_hw = cyl({hr:.4g}, {t + 4.0:.4g}, segs=28, axis=y) | move(0, {-d / 2.0 + t / 2.0:.4g}, {hz_wall:.4g})"
        )
        lines.append(f"part = part | cut(_hw, at=({-hx:.4g}, 0, 0)) | cut(_hw, at=({hx:.4g}, 0, 0))")
    lines.append("bracket = part | mat(color=(0.35, 0.55, 0.78), metallic=0.75, roughness=0.32)")
    return "\n".join(lines)


def _preset_flange(p: dict) -> str:
    outer_d = _num(p, "outer_d", 80.0, 20.0, 500.0)
    bore_d = _num(p, "bore_d", 30.0, 4.0, outer_d - 10.0)
    thick = _num(p, "thickness", 8.0, 2.0, 80.0)
    neck_d = _num(p, "neck_d", bore_d + 14.0, bore_d + 3.0, outer_d - 4.0)
    neck_h = _num(p, "neck_h", 12.0, 0.0, 120.0)
    bolt_n = _inum(p, "bolt_count", 6, 0, 24)
    bolt_d = _num(p, "bolt_d", 6.0, 1.5, 24.0)
    bolt_cd = _num(p, "bolt_circle_d", (outer_d + neck_d) / 2.0, neck_d + bolt_d + 2.0, outer_d - bolt_d - 2.0)
    or_ = outer_d / 2.0
    ir_ = bore_d / 2.0
    nr_ = neck_d / 2.0
    lines = [
        'units("mm")',
        f"disc = pipe({or_:.4g}, {ir_:.4g}, {thick:.4g}) | align_z0(0)",
    ]
    if neck_h > 0:
        lines.append(f"neck = pipe({nr_:.4g}, {ir_:.4g}, {neck_h + 0.5:.4g}) | align_z0({thick - 0.5:.4g})")
        lines.append("part = disc | add(neck)")
    else:
        lines.append("part = disc")
    if bolt_n > 0:
        br = bolt_d / 2.0
        bcr = bolt_cd / 2.0
        lines.append(
            f"_bolts = cyl({br:.4g}, {thick + 4.0:.4g}, segs=24) | align_z0(-2) | radial({bolt_n}, r={bcr:.4g}, axis=z)"
        )
        lines.append("part = part | cut(_bolts)")
    lines.append("flange = part | mat(color=(0.72, 0.74, 0.77), metallic=0.88, roughness=0.25) | smooth(35)")
    return "\n".join(lines)


def _preset_standoff(p: dict) -> str:
    outer_d = _num(p, "outer_d", 8.0, 3.0, 60.0)
    height = _num(p, "height", 20.0, 3.0, 200.0)
    bore_d = _num(p, "bore_d", 3.2, 0.0, outer_d - 1.4)
    sides = _inum(p, "sides", 6, 3, 64)
    or_ = outer_d / 2.0
    lines = [
        'units("mm")',
        f"_body = cyl({or_:.4g}, {height:.4g}, segs={sides}) | align_z0(0)",
    ]
    if bore_d > 0:
        ir_ = bore_d / 2.0
        lines.append(f"_hole = cyl({ir_:.4g}, {height + 4.0:.4g}, segs=28) | align_z0(-2)")
        lines.append("part = _body | cut(_hole)")
    else:
        lines.append("part = _body")
    lines.append("standoff = part | mat(color=(0.82, 0.68, 0.34), metallic=0.9, roughness=0.22)")
    return "\n".join(lines)


def _preset_vase(p: dict) -> str:
    h = _num(p, "height", 120.0, 30.0, 500.0)
    base_r = _num(p, "base_r", 26.0, 8.0, 200.0)
    belly_r = _num(p, "belly_r", 42.0, 10.0, 250.0)
    neck_r = _num(p, "neck_r", 22.0, 6.0, 200.0)
    rim_r = _num(p, "rim_r", 28.0, 6.0, 200.0)
    wall = _num(p, "wall", 3.5, 1.2, min(base_r, neck_r, rim_r) * 0.4)
    segs = _inum(p, "segs", 48, 12, 96)
    pts = [
        (0.0, 0.0),
        (base_r, 0.0),
        (base_r + (belly_r - base_r) * 0.65, h * 0.22),
        (belly_r, h * 0.45),
        (belly_r - (belly_r - neck_r) * 0.65, h * 0.68),
        (neck_r, h * 0.84),
        (rim_r, h),
        (max(2.0, rim_r - wall), h),
        (max(2.0, neck_r - wall), h * 0.84),
        (max(2.0, belly_r - wall), h * 0.45),
        (max(2.0, base_r - wall), wall + 2.0),
        (0.0, wall + 2.0),
    ]
    pts_str = ", ".join(f"({r:.4g}, {z:.4g})" for r, z in pts)
    return "\n".join([
        'units("mm")',
        f"vase = revolve([{pts_str}], segs={segs}) | mat(color=(0.85, 0.42, 0.32), metallic=0.05, roughness=0.35) | smooth(45)",
    ])


_PRESETS: dict[str, dict] = {
    "gear": {
        "description": "Эвольвентная шестерня с центральным отверстием и ступицей (mm)",
        "defaults": {"teeth": 24, "module": 2.0, "height": 10.0, "bore": 8.0, "hub_d": 18.0, "hub_h": 4.0},
        "builder": _preset_gear,
    },
    "enclosure": {
        "description": "Корпус для электроники с полостью и 4 угловыми стойками под винты (mm)",
        "defaults": {"width": 80.0, "depth": 50.0, "height": 30.0, "wall": 2.5, "boss_d": 6.5, "hole_d": 3.0},
        "builder": _preset_enclosure,
    },
    "bracket": {
        "description": "L-образный крепёжный кронштейн с ребром жёсткости и 4 отверстиями (mm)",
        "defaults": {"width": 40.0, "depth": 40.0, "height": 40.0, "thickness": 5.0, "hole_d": 6.0, "rib": True},
        "builder": _preset_bracket,
    },
    "flange": {
        "description": "Трубный фланец с воротником и круговой перфорацией под болты (mm)",
        "defaults": {
            "outer_d": 80.0,
            "bore_d": 30.0,
            "thickness": 8.0,
            "neck_d": 44.0,
            "neck_h": 12.0,
            "bolt_count": 6,
            "bolt_d": 6.0,
            "bolt_circle_d": 62.0,
        },
        "builder": _preset_flange,
    },
    "standoff": {
        "description": "Шестигранная или цилиндрическая стойка-проставка со сквозным отверстием (mm)",
        "defaults": {"outer_d": 8.0, "height": 20.0, "bore_d": 3.2, "sides": 6},
        "builder": _preset_standoff,
    },
    "vase": {
        "description": "Толстостенная ваза вращения (revolve), готовая к 3D-печати (mm)",
        "defaults": {
            "height": 120.0,
            "base_r": 26.0,
            "belly_r": 42.0,
            "neck_r": 22.0,
            "rim_r": 28.0,
            "wall": 3.5,
            "segs": 48,
        },
        "builder": _preset_vase,
    },
}


# ───────────────────────── Persistent sculta-mcp Session ─────────────────────────


IDLE_TIMEOUT_SEC = 600.0  # Авто-выгрузка sculta-mcp из RAM после 10 мин простоя


class _ScultaSession:
    """Thread-safe persistent stdio JSON-RPC client for `sculta-mcp`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._next_id = 1
        self._exe: str | None = None
        self._cwd: str | None = None
        self._idle_timer: threading.Timer | None = None
        self._stderr_buf: deque[str] = deque(maxlen=80)
        self._stderr_lock = threading.Lock()
        self._script_history: list[str] = []
        self._checkpoints: dict[str, int] = {}

    def record_eval(self, code: str) -> None:
        cleaned = (code or "").strip()
        if not cleaned:
            return
        with self._lock:
            self._script_history.append(cleaned)

    def record_tx(self, tx_action: str, tag: str | None = None) -> None:
        with self._lock:
            if tx_action == "reset":
                self._script_history.clear()
                self._checkpoints.clear()
            elif tx_action == "undo":
                if self._script_history:
                    self._script_history.pop()
                n = len(self._script_history)
                self._checkpoints = {k: v for k, v in self._checkpoints.items() if v <= n}
            elif tx_action == "checkpoint" and tag:
                self._checkpoints[str(tag)] = len(self._script_history)
            elif tx_action == "rollback" and tag and str(tag) in self._checkpoints:
                n = self._checkpoints[str(tag)]
                self._script_history = self._script_history[:n]
                self._checkpoints = {k: v for k, v in self._checkpoints.items() if v <= n}

    def get_active_script(self) -> str:
        with self._lock:
            return "\n\n".join(self._script_history)

    def _start_stderr_drain(self, proc: subprocess.Popen[str]) -> None:
        """Вычитывает stderr sculta-mcp в фоне (предотвращает дедлок 4 КБ Windows-пайпа)."""
        stream = proc.stderr
        if stream is None:
            return

        def _drain() -> None:
            try:
                for raw in stream:
                    line = raw.rstrip("\r\n")
                    if line:
                        with self._stderr_lock:
                            self._stderr_buf.append(line[:500])
            except Exception:
                pass

        threading.Thread(target=_drain, daemon=True, name="sculta-stderr").start()

    def _stderr_tail(self, limit: int = 8) -> str:
        with self._stderr_lock:
            tail = list(self._stderr_buf)[-limit:]
        return "\n".join(tail)[-800:]

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _cancel_idle_unlocked(self) -> None:
        t = self._idle_timer
        self._idle_timer = None
        if t is not None:
            t.cancel()

    def _arm_idle_unlocked(self) -> None:
        self._cancel_idle_unlocked()
        if not self.is_alive():
            return
        t = threading.Timer(IDLE_TIMEOUT_SEC, self._on_idle_timeout)
        t.daemon = True
        t.start()
        self._idle_timer = t

    def _on_idle_timeout(self) -> None:
        if self._lock.acquire(blocking=False):
            try:
                self._idle_timer = None
                self._close_unlocked()
            finally:
                self._lock.release()

    def _close_unlocked(self) -> None:
        self._cancel_idle_unlocked()
        self._script_history.clear()
        self._checkpoints.clear()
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
            proc.wait(timeout=3)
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

    def _send_unlocked(self, payload: dict) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        self._proc.stdin.write(line)
        self._proc.stdin.flush()

    def _recv_for_id_unlocked(self, target_id: int, timeout: float = 120.0) -> dict:
        assert self._proc is not None and self._proc.stdout is not None
        result: list[dict] = []
        err: list[Exception] = []

        def _reader() -> None:
            try:
                assert self._proc is not None and self._proc.stdout is not None
                while True:
                    line = self._proc.stdout.readline()
                    if not line:
                        rc = self._proc.poll()
                        tail = self._stderr_tail()
                        raise RuntimeError(
                            f"sculta-mcp завершился неожиданно (exit={rc})"
                            + (f": {tail.strip()}" if tail.strip() else "")
                        )
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("id") == target_id:
                        result.append(msg)
                        return
            except Exception as exc:
                err.append(exc)

        t = threading.Thread(target=_reader, daemon=True, name="sculta-reader")
        t.start()
        t.join(timeout)
        if t.is_alive():
            tail = self._stderr_tail()
            self._close_unlocked()
            raise TimeoutError(
                f"sculta-mcp не ответил за {int(timeout)}с и был перезапущен"
                + (f" (stderr: {tail.strip()})" if tail.strip() else "")
            )
        if err:
            raise err[0]
        if not result:
            raise RuntimeError("sculta-mcp не вернул ответ")
        return result[0]

    def _ensure_started_unlocked(self, cwd: str) -> str:
        exe = _find_exe("sculta-mcp")
        if not exe:
            raise RuntimeError(
                "sculta-mcp не найден в PATH или ~/.cargo/bin. "
                "Установите Sculta v0.4.7: cargo install --path crates/sculta-mcp"
            )
        if self.is_alive() and self._exe == exe:
            return exe
        self._close_unlocked()
        with self._stderr_lock:
            self._stderr_buf.clear()
        self._proc = subprocess.Popen(
            [exe],
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=CREATE_NO_WINDOW,
        )
        self._start_stderr_drain(self._proc)
        self._exe = exe
        self._cwd = cwd
        self._next_id = 1
        init_id = self._next_id
        self._next_id += 1
        self._send_unlocked({
            "jsonrpc": "2.0",
            "id": init_id,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "ncodex", "version": "1.5.0"},
            },
        })
        resp = self._recv_for_id_unlocked(init_id, timeout=30.0)
        if "error" in resp:
            err = resp["error"]
            self._close_unlocked()
            raise RuntimeError(f"sculta-mcp initialize error: {err}")
        self._send_unlocked({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return exe

    def call_tool(self, name: str, arguments: dict, cwd: str) -> tuple[str, list[tuple[str, bytes]], bool]:
        with self._lock:
            self._cancel_idle_unlocked()
            last_err: Exception | None = None
            for attempt in range(2):
                sent = False
                was_alive = self.is_alive()
                try:
                    self._ensure_started_unlocked(cwd)
                    req_id = self._next_id
                    self._next_id += 1
                    self._send_unlocked({
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    })
                    sent = True
                    resp = self._recv_for_id_unlocked(req_id, timeout=120.0)
                    if "error" in resp:
                        err = resp["error"]
                        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                        self._arm_idle_unlocked()
                        return f"ERR: {msg}", [], True
                    result = resp.get("result") or {}
                    is_error = bool(result.get("isError", False))
                    texts: list[str] = []
                    images: list[tuple[str, bytes]] = []
                    for block in result.get("content") or []:
                        if not isinstance(block, dict):
                            continue
                        btype = block.get("type")
                        if btype == "text":
                            t = block.get("text")
                            if t is not None:
                                texts.append(str(t))
                        elif btype == "image" and block.get("data"):
                            mime = str(block.get("mimeType") or "image/png")
                            try:
                                raw = base64.b64decode(block["data"])
                                images.append((mime, raw))
                            except Exception:
                                pass
                    self._arm_idle_unlocked()
                    return "\n".join(texts).strip() or "(пустой ответ sculta-mcp)", images, is_error
                except TimeoutError:
                    raise
                except (RuntimeError, BrokenPipeError, OSError) as exc:
                    last_err = exc
                    self._close_unlocked()
                    if attempt == 0 and (not sent) and was_alive:
                        continue
                    raise
            raise RuntimeError(str(last_err or "Не удалось вызвать sculta-mcp"))


_SESSION = _ScultaSession()


# ───────────────────────── CLI Helpers ─────────────────────────


def _run_cli(argv: list[str], cwd: str | None = None, timeout: int = 30) -> tuple[int, str, str]:
    exe = _find_exe("sculta")
    if not exe:
        raise RuntimeError("sculta не найден в PATH или ~/.cargo/bin.")
    p = subprocess.run(
        [exe, *argv],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW,
    )
    return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()


def _get_version() -> str | None:
    try:
        _rc, out, err = _run_cli(["--version"], timeout=5)
        return (out or err) or None
    except Exception:
        return None


def _get_spec(topic: str | None = None, dialect: str | None = None) -> str:
    argv = ["spec"]
    if dialect:
        argv += ["--dialect", dialect]
    if topic:
        argv += ["--topic", topic]
    rc, out, err = _run_cli(argv, timeout=10)
    if rc != 0:
        raise RuntimeError(err or out or f"sculta spec exit={rc}")
    return out


def _ensure_parent_dirs(paths: list[str], cwd: str) -> list[str]:
    """Resolve output paths relative to cwd and ensure parent directories exist."""
    resolved: list[str] = []
    for raw in paths:
        p = Path(os.path.expandvars(os.path.expanduser(str(raw))))
        if not p.is_absolute():
            p = Path(cwd) / p
        p = p.resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        resolved.append(str(p))
    return resolved


def _resolve_script_file(args: dict, cwd: str, allow_session: bool = False) -> tuple[Path, bool]:
    """Return (script_path, should_unlink) from `path`, inline `code`, or active session history."""
    if args.get("path"):
        p = Path(os.path.expandvars(os.path.expanduser(str(args["path"]))))
        if not p.is_absolute():
            p = Path(cwd) / p
        p = p.resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Файл не найден: {p}")
        return p, False
    code = args.get("code")
    if not isinstance(code, str) or not code.strip():
        if allow_session:
            code = _SESSION.get_active_script()
        if not isinstance(code, str) or not code.strip():
            raise ValueError(
                "Нет активной сцены в сессии: передайте code (Sculta-Pipe скрипт), path (путь к .sculta) "
                "или сначала выполните action='eval'."
            )
    fd, tmp_name = tempfile.mkstemp(prefix="ncodex_sculta_", suffix=".sculta")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(code)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return Path(tmp_name), True


def _render_camera_single(
    cam: dict,
    script_path: Path,
    cwd: str,
    args: dict,
    out_override: str | None = None,
    idx: int = 0,
) -> tuple[dict, tuple[str, bytes]]:
    """Render one custom 3D camera PNG from script_path and return (meta, (mime, bytes))."""
    if not isinstance(cam, dict):
        raise ValueError(
            "Объект camera должен быть словарем, например: "
            '{"eye": [120, -120, 90], "target": [0, 0, 20], "fov_y_degrees": 40}'
        )
    if "eye" not in cam or "target" not in cam:
        raise ValueError("Объект camera должен содержать поля 'eye' [x,y,z] и 'target' [x,y,z]")
    cam_full = {
        "eye": cam["eye"],
        "target": cam["target"],
        "up": cam.get("up") or [0.0, 0.0, 1.0],
        "width": int(cam.get("width") or args.get("size") or 768),
        "height": int(cam.get("height") or args.get("size") or 768),
    }
    if "ortho_height" in cam:
        cam_full["ortho_height"] = float(cam["ortho_height"])
    else:
        cam_full["fov_y_degrees"] = float(cam.get("fov_y_degrees", 40.0))

    pdir = _ensure_preview_dir()
    raw_out = cam.get("out") or cam.get("path") or out_override
    if raw_out:
        out_png = Path(os.path.expandvars(os.path.expanduser(str(raw_out))))
    else:
        suffix = f"_{idx}" if idx > 0 else ""
        out_png = pdir / f"camera_{int(time.time() * 1000)}{suffix}.png"
    if not out_png.is_absolute():
        out_png = Path(cwd) / out_png
    out_png = out_png.resolve()
    out_png.parent.mkdir(parents=True, exist_ok=True)

    fd_cam, cam_tmp = tempfile.mkstemp(prefix="ncodex_cam_", suffix=".json")
    try:
        with os.fdopen(fd_cam, "w", encoding="utf-8") as fh:
            json.dump(cam_full, fh)
        argv = ["render", "--camera", cam_tmp, "--out", str(out_png)]
        if args.get("unit"):
            argv += ["--unit", str(args["unit"])]
        use_scene = bool(args["scene"]) if "scene" in args else True
        if use_scene:
            argv.append("--scene")
        argv.append(str(script_path))
        rc, out, err = _run_cli(argv, cwd=cwd, timeout=30)
        if rc != 0 or not out_png.is_file():
            raise RuntimeError(err or out or f"sculta render exit={rc}")
        raw = out_png.read_bytes()
        meta = {"rendered": str(out_png), "bytes": len(raw), "camera": cam_full}
        return meta, ("image/png", raw)
    finally:
        try:
            os.unlink(cam_tmp)
        except OSError:
            pass


# ───────────────────────── Main Tool Entrypoint ─────────────────────────


def sculta_tool(args: dict, roots: list[str] | None = None):
    action = str(args.get("action") or "status").strip().lower()
    cwd = _default_cwd(roots)

    if action == "status":
        info = {
            "version": _get_version(),
            "sculta_exe": _find_exe("sculta"),
            "sculta_mcp_exe": _find_exe("sculta-mcp"),
            "session_alive": _SESSION.is_alive(),
            "cwd": cwd,
            "preview_dir": str(_PREVIEW_DIR),
            "presets": list(_PRESETS.keys()),
            "actions": _ALL_ACTIONS,
        }
        return json.dumps(info, ensure_ascii=False, indent=2)

    if action == "restart":
        _SESSION.close()
        return json.dumps({"restarted": True, "session_alive": False}, ensure_ascii=False, indent=2)

    if action == "spec":
        topic = args.get("topic")
        dialect = args.get("dialect")
        return _get_spec(
            str(topic).strip() if topic else None,
            str(dialect).strip() if dialect else None,
        )

    if action == "presets":
        catalog = {
            name: {"description": meta["description"], "defaults": meta["defaults"]}
            for name, meta in _PRESETS.items()
        }
        return json.dumps(
            {
                "presets": catalog,
                "usage": "Вызовите action='preset', name='gear', params={...} (по умолчанию сразу возвращает inline PNG превью)",
            },
            ensure_ascii=False,
            indent=2,
        )

    if action == "preset":
        name = str(args.get("name") or "").strip().lower()
        if name not in _PRESETS:
            raise ValueError(f"Неизвестный пресет '{name}'. Доступны: {', '.join(_PRESETS.keys())}")
        params = args.get("params") or {}
        if not isinstance(params, dict):
            raise ValueError("Параметр params должен быть объектом (словарем)")
        merged = {**_PRESETS[name]["defaults"], **params}
        code = _PRESETS[name]["builder"](merged)

        payload: dict = {"code": code, "strict": bool(args.get("strict", True))}
        out_list: list[str] = []
        if args.get("out") is not None:
            out_val = args["out"]
            out_list = [str(out_val)] if isinstance(out_val, str) else [str(x) for x in out_val]
        want_render = bool(args.get("render", True))
        if want_render and not any(x.lower().endswith(".png") for x in out_list):
            pdir = _ensure_preview_dir()
            view = str(args.get("view") or "quad").strip().lower()
            out_list.append(str(pdir / f"preset_{name}_{view}.png"))
        if out_list:
            payload["out"] = _ensure_parent_dirs(out_list, cwd)
        payload["view"] = str(args.get("view") or "quad")
        payload["size"] = int(args.get("size") or 768)
        payload["scene"] = bool(args.get("scene", True))

        text, images, is_err = _SESSION.call_tool("eval", payload, cwd)
        if not is_err:
            _SESSION.record_eval(code)
        header = f"Preset '{name}' ({json.dumps(merged, ensure_ascii=False)}):\n"
        if is_err:
            header += f"--- Generated code ---\n{code}\n--- Error ---\n"
        full = header + text
        if is_err:
            return (full, images, True)
        return (full, images) if images else full

    if action == "eval":
        code = args.get("code")
        if (not isinstance(code, str) or not code.strip()) and args.get("path"):
            p = Path(os.path.expandvars(os.path.expanduser(str(args["path"]))))
            if not p.is_absolute():
                p = Path(cwd) / p
            p = p.resolve()
            if not p.is_file():
                raise FileNotFoundError(f"Файл скрипта не найден: {p}")
            code = p.read_text(encoding="utf-8")
        if not isinstance(code, str) or not code.strip():
            raise ValueError("Для action='eval' требуется непустой параметр code (Sculta-Pipe скрипт) или path (.sculta)")

        if args.get("reset"):
            _rtxt, _rimg, r_err = _SESSION.call_tool("tx", {"action": "reset"}, cwd)
            if not r_err:
                _SESSION.record_tx("reset")

        payload: dict = {"code": code}
        if "strict" in args:
            payload["strict"] = bool(args["strict"])
        out_list: list[str] = []
        if args.get("out") is not None:
            out_val = args["out"]
            out_list = [str(out_val)] if isinstance(out_val, str) else [str(x) for x in out_val]
        if args.get("formats") or args.get("dir"):
            base = _safe_slug(str(args.get("name") or "model"))
            raw_dir = args.get("dir")
            if raw_dir:
                out_dir = Path(os.path.expandvars(os.path.expanduser(str(raw_dir))))
                if not out_dir.is_absolute():
                    out_dir = Path(cwd) / out_dir
            else:
                out_dir = _ensure_preview_dir() / f"bundle_{base}"
            out_dir = out_dir.resolve()
            out_dir.mkdir(parents=True, exist_ok=True)
            fmts = args.get("formats") or ["glb", "step", "stl", "svg", "png"]
            if isinstance(fmts, str):
                fmts = [x.strip() for x in fmts.split(",") if x.strip()]
            v_slug = str(args.get("view") or "quad").strip().lower()
            for fmt in fmts:
                ext = str(fmt).strip().lower().lstrip(".")
                if not ext:
                    continue
                fname = f"{base}_{v_slug}.png" if ext == "png" else f"{base}.{ext}"
                cand = str(out_dir / fname)
                if cand not in out_list:
                    out_list.append(cand)
        if args.get("render") and not any(x.lower().endswith(".png") for x in out_list):
            pdir = _ensure_preview_dir()
            view = str(args.get("view") or "quad").strip().lower()
            out_list.append(str(pdir / f"eval_{view}.png"))
        if out_list:
            payload["out"] = _ensure_parent_dirs(out_list, cwd)
        for key in ("part", "view"):
            if args.get(key):
                payload[key] = str(args[key])
        if "scene" in args:
            payload["scene"] = bool(args["scene"])
        elif (args.get("render") or out_list) and not args.get("part"):
            payload["scene"] = True
        if args.get("size") is not None:
            payload["size"] = int(args["size"])
        text, images, is_err = _SESSION.call_tool("eval", payload, cwd)
        if is_err:
            return (text, images, True)
        _SESSION.record_eval(code)

        # Optional 1-shot custom camera renders right after eval
        cam_list: list[dict] = []
        if isinstance(args.get("cameras"), list):
            cam_list.extend(args["cameras"])
        if isinstance(args.get("camera"), dict):
            cam_list.append(args["camera"])
        if cam_list:
            script_path, cleanup_script = _resolve_script_file({}, cwd, allow_session=True)
            cam_metas: list[dict] = []
            try:
                for idx, cam_obj in enumerate(cam_list):
                    meta, img_tuple = _render_camera_single(cam_obj, script_path, cwd, args, idx=idx)
                    cam_metas.append(meta)
                    images.append(img_tuple)
            finally:
                if cleanup_script:
                    try:
                        script_path.unlink(missing_ok=True)
                    except OSError:
                        pass
            text = text + "\n--- Custom Cameras ---\n" + json.dumps(cam_metas, ensure_ascii=False, indent=2)
        return (text, images) if images else text

    if action == "preview":
        pdir = _ensure_preview_dir()
        view = str(args.get("view") or "quad").strip().lower()
        size = int(args.get("size") or 768)
        target = args.get("path") or str(pdir / f"preview_{view}.png")
        payload: dict = {
            "path": str(target),
            "view": view,
            "size": size,
            "scene": bool(args["scene"]) if "scene" in args else (not bool(args.get("part"))),
        }
        if args.get("part"):
            payload["part"] = str(args["part"])
        text, images, is_err = _SESSION.call_tool("export", payload, cwd)
        if is_err:
            return (text, images, True)
        return (text, images) if images else text

    if action == "inspect":
        payload = {}
        if args.get("topic"):
            payload["topic"] = str(args["topic"])
        if args.get("part"):
            payload["part"] = str(args["part"])
        if "lint" in args:
            payload["lint"] = bool(args["lint"])
        text, images, is_err = _SESSION.call_tool("inspect", payload, cwd)
        if is_err:
            return (text, images, True)
        return (text, images) if images else text

    if action == "inspect_file":
        raw_path = args.get("path")
        if not raw_path:
            raise ValueError("Для action='inspect_file' укажите path к файлу .glb, .obj или .stl")
        p = Path(os.path.expandvars(os.path.expanduser(str(raw_path))))
        if not p.is_absolute():
            p = Path(cwd) / p
        p = p.resolve()
        if not p.is_file():
            raise FileNotFoundError(f"3D-файл не найден: {p}")
        argv = ["inspect", "--json"]
        if args.get("unit"):
            argv += ["--unit", str(args["unit"])]
        if "yup" in args:
            argv.append("--yup" if args["yup"] else "--no-yup")
        argv.append(str(p))
        rc, out, err = _run_cli(argv, cwd=cwd, timeout=30)
        if rc != 0:
            raise RuntimeError(err or out or f"sculta inspect exit={rc}")
        return out or err

    if action == "lint_cli":
        script_path, cleanup = _resolve_script_file(args, cwd, allow_session=True)
        try:
            profile = str(args.get("profile") or "mechanical").strip().lower()
            argv = ["lint", "--critique", "--json", "--profile", profile]
            if args.get("unit"):
                argv += ["--unit", str(args["unit"])]
            if args.get("contact_tolerance"):
                argv += ["--contact-tolerance", str(args["contact_tolerance"])]
            if args.get("report_disjoint"):
                argv.append("--report-disjoint")
            if args.get("scene"):
                argv.append("--scene")
            argv.append(str(script_path))
            rc, out, err = _run_cli(argv, cwd=cwd, timeout=30)
            if out:
                return out
            if rc != 0:
                raise RuntimeError(err or f"sculta lint exit={rc}")
            return err or "{}"
        finally:
            if cleanup:
                try:
                    script_path.unlink(missing_ok=True)
                except OSError:
                    pass

    if action == "render_camera":
        cam_list: list[dict] = []
        if isinstance(args.get("cameras"), list) and args["cameras"]:
            cam_list.extend(args["cameras"])
        elif isinstance(args.get("camera"), dict):
            cam_list.append(args["camera"])
        else:
            raise ValueError(
                "Для action='render_camera' передайте camera={...} или cameras=[{...}, ...], например: "
                '{"eye": [120, -120, 90], "target": [0, 0, 20], "fov_y_degrees": 40}'
            )

        script_path, cleanup_script = _resolve_script_file(args, cwd, allow_session=True)
        out_arg = args.get("out")
        out_overrides: list[str | None] = []
        if isinstance(out_arg, list):
            out_overrides = [str(x) for x in out_arg]
        elif isinstance(out_arg, str) and out_arg.strip():
            out_overrides = [out_arg]

        metas: list[dict] = []
        imgs: list[tuple[str, bytes]] = []
        try:
            for idx, cam_obj in enumerate(cam_list):
                ov = out_overrides[idx] if idx < len(out_overrides) else None
                meta, img_tuple = _render_camera_single(cam_obj, script_path, cwd, args, out_override=ov, idx=idx)
                metas.append(meta)
                imgs.append(img_tuple)
            summary = json.dumps(
                metas[0] if len(metas) == 1 else {"rendered_count": len(metas), "renders": metas},
                ensure_ascii=False,
                indent=2,
            )
            return summary, imgs
        finally:
            if cleanup_script:
                try:
                    script_path.unlink(missing_ok=True)
                except OSError:
                    pass

    if action == "tx":
        tx_action = str(args.get("tx_action") or "").strip().lower()
        if tx_action not in {"checkpoint", "rollback", "undo", "reset"}:
            raise ValueError("Для action='tx' укажите tx_action: checkpoint, rollback, undo или reset")
        payload = {"action": tx_action}
        if args.get("tag"):
            payload["tag"] = str(args["tag"])
        text, images, is_err = _SESSION.call_tool("tx", payload, cwd)
        if not is_err:
            _SESSION.record_tx(tx_action, args.get("tag"))
        if is_err:
            return (text, images, True)
        return (text, images) if images else text

    if action == "export":
        payload = {}
        if args.get("path"):
            payload["path"] = _ensure_parent_dirs([str(args["path"])], cwd)[0]
        if args.get("paths") is not None:
            p_val = args["paths"]
            raw_list = [str(p_val)] if isinstance(p_val, str) else [str(x) for x in p_val]
            payload["paths"] = _ensure_parent_dirs(raw_list, cwd)
        if not payload.get("path") and not payload.get("paths"):
            raise ValueError("Для action='export' укажите path или paths (например preview.png, model.glb, part.step)")
        for key in ("part", "view"):
            if args.get(key):
                payload[key] = str(args[key])
        if "scene" in args:
            payload["scene"] = bool(args["scene"])
        elif not args.get("part"):
            payload["scene"] = True
        if args.get("size") is not None:
            payload["size"] = int(args["size"])
        text, images, is_err = _SESSION.call_tool("export", payload, cwd)
        if is_err:
            return (text, images, True)
        return (text, images) if images else text

    if action == "bundle":
        base = _safe_slug(str(args.get("name") or "model"))
        raw_dir = args.get("dir")
        if raw_dir:
            out_dir = Path(os.path.expandvars(os.path.expanduser(str(raw_dir))))
            if not out_dir.is_absolute():
                out_dir = Path(cwd) / out_dir
        else:
            out_dir = _ensure_preview_dir() / f"bundle_{base}"
        out_dir = out_dir.resolve()
        out_dir.mkdir(parents=True, exist_ok=True)

        fmts = args.get("formats") or ["glb", "step", "stl", "svg", "png"]
        if isinstance(fmts, str):
            fmts = [x.strip() for x in fmts.split(",") if x.strip()]
        view = str(args.get("view") or "quad").strip().lower()
        size = int(args.get("size") or 1024)

        paths: list[str] = []
        for fmt in fmts:
            ext = str(fmt).strip().lower().lstrip(".")
            if not ext:
                continue
            fname = f"{base}_{view}.png" if ext == "png" else f"{base}.{ext}"
            paths.append(str(out_dir / fname))
        if not paths:
            raise ValueError("Укажите хотя бы один формат в formats (например glb, step, stl, svg, png)")

        payload: dict = {
            "paths": paths,
            "view": view,
            "size": size,
            "scene": bool(args["scene"]) if "scene" in args else (not bool(args.get("part"))),
        }
        if args.get("part"):
            payload["part"] = str(args["part"])
        text, images, is_err = _SESSION.call_tool("export", payload, cwd)
        files_info = []
        for p_str in paths:
            fp = Path(p_str)
            files_info.append({
                "path": str(fp),
                "exists": fp.is_file(),
                "bytes": fp.stat().st_size if fp.is_file() else 0,
            })
        summary = json.dumps(
            {
                "bundle_dir": str(out_dir),
                "ok": not is_err,
                "files": files_info,
                "sculta_output": text,
            },
            ensure_ascii=False,
            indent=2,
        )
        if is_err:
            return (summary, images, True)
        return (summary, images) if images else summary

    raise ValueError(f"Неизвестное действие '{action}'. Доступны: {', '.join(_ALL_ACTIONS)}")
