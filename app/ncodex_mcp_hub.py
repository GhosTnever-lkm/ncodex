"""Unified stdio MCP plugin hub for ncodex (`mcp_servers.json`).

Manages external stdio MCP servers lazily with persistent JSON-RPC 2.0 sessions,
exposes a compact `mcp_hub` meta-tool to AI clients (avoiding tool-schema bloat),
and provides UI management endpoints (list, toggle, restart, env/token update).
"""
from __future__ import annotations

import base64
from collections import deque
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_LOCK = threading.Lock()
_CLIENTS: dict[str, "_StdioMcpClient"] = {}

SECRET_ENV_SUBSTRINGS = ("TOKEN", "SECRET", "KEY", "PASSWORD", "PASS", "AUTH")


def _is_secret_env(key: str) -> bool:
    up = str(key or "").upper()
    return any(tok in up for tok in SECRET_ENV_SUBSTRINGS)


def _resolve_command(cmd: str) -> str | None:
    cmd = str(cmd or "").strip()
    if not cmd:
        return None
    p = Path(os.path.expandvars(os.path.expanduser(cmd)))
    if p.is_file():
        return str(p)
    if os.name == "nt":
        for cand in (cmd, f"{cmd}.cmd", f"{cmd}.exe", f"{cmd}.bat"):
            hit = shutil.which(cand)
            if hit and not hit.lower().endswith(".ps1"):
                return hit
    return shutil.which(cmd)


def default_servers(config_dir: Path) -> dict:
    base_dir = config_dir.parent
    plugins_dir = base_dir / "plugins"
    node_mcp = plugins_dir / "node-mcp" / "node_modules"
    pw_cli = node_mcp / "@playwright" / "mcp" / "cli.js"
    cdt_cli = node_mcp / "chrome-devtools-mcp" / "out" / "Default" / "gen" / "src" / "bin" / "chrome-devtools-mcp.js"
    node_cmd = "node.exe" if os.name == "nt" else "node"
    npx_cmd = "npx.cmd" if os.name == "nt" else "npx"
    mem_db = config_dir / "memory_db" / "sqlite_vec.db"
    return {
        "servers": {
            "playwright": {
                "name": "Playwright MCP (Microsoft)",
                "description": "Автоматизация браузера через accessibility tree: навигация, формы, клики, скриншоты",
                "enabled": True,
                "command": node_cmd if pw_cli.is_file() else npx_cmd,
                "args": [str(pw_cli)] if pw_cli.is_file() else ["-y", "@playwright/mcp@latest"],
                "env": {},
            },
            "memory": {
                "name": "MCP Memory Service (doobidoo)",
                "description": "Локальная долговременная память и граф знаний между всеми ИИ (SQLite + ONNX)",
                "enabled": True,
                "command": str(plugins_dir / "memory-venv" / "Scripts" / "memory.exe") if os.name == "nt" else "memory",
                "args": ["server"],
                "env": {
                    "MCP_MEMORY_STORAGE_BACKEND": "sqlite_vec",
                    "MCP_MEMORY_SQLITE_PATH": str(mem_db),
                },
            },
            "github": {
                "name": "GitHub MCP Server (Official)",
                "description": "Репозитории, Issues, Pull Requests, поиск кода и логи Actions на GitHub",
                "enabled": False,
                "command": str(plugins_dir / "github-mcp" / "github-mcp-server.exe") if os.name == "nt" else "github-mcp-server",
                "args": ["stdio"],
                "env": {
                    "GITHUB_PERSONAL_ACCESS_TOKEN": "",
                },
            },
            "chrome_devtools": {
                "name": "Chrome DevTools MCP (Google)",
                "description": "Инспекция реального Chrome: консоль, сеть, DOM-снимки, трейсы производительности",
                "enabled": True,
                "command": node_cmd if cdt_cli.is_file() else npx_cmd,
                "args": [str(cdt_cli), "--no-usage-statistics"] if cdt_cli.is_file() else ["-y", "chrome-devtools-mcp@latest", "--no-usage-statistics"],
                "env": {
                    "CHROME_DEVTOOLS_MCP_NO_USAGE_STATISTICS": "1",
                },
            },
        }
    }


def config_file(config_dir: Path) -> Path:
    return Path(config_dir) / "mcp_servers.json"


def load_hub_config(config_dir: Path) -> dict:
    p = config_file(config_dir)
    if not p.is_file():
        data = default_servers(Path(config_dir))
        save_hub_config(config_dir, data)
        return data
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("servers"), dict):
            return raw
    except Exception:
        pass
    data = default_servers(Path(config_dir))
    save_hub_config(config_dir, data)
    return data


def save_hub_config(config_dir: Path, data: dict) -> None:
    p = config_file(config_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


IDLE_TIMEOUT_SEC = 300.0  # Авто-выгрузка плагина из RAM после 5 мин простоя


class _StdioMcpClient:
    """Thread-safe persistent stdio JSON-RPC 2.0 client for one MCP server."""

    def __init__(self, server_id: str, spec: dict, cwd: str) -> None:
        self.server_id = server_id
        self.spec = dict(spec)
        self.cwd = cwd
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._next_id = 1
        self._tools_cache: list[dict] | None = None
        self._started_at: float | None = None
        self._idle_timer: threading.Timer | None = None
        self._stderr_buf: deque[str] = deque(maxlen=80)
        self._stderr_lock = threading.Lock()

    def _start_stderr_drain(self, proc: subprocess.Popen[str]) -> None:
        """Вычитывает stderr в фоне, чтобы дочерний процесс не завис на 4 КБ буфере Windows-пайпа."""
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

        threading.Thread(target=_drain, daemon=True, name=f"mcp-stderr-{self.server_id}").start()

    def stderr_tail(self, limit: int = 8) -> str:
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
        proc = self._proc
        self._proc = None
        self._tools_cache = None
        self._started_at = None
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

    def _recv_for_id_unlocked(self, target_id: int, timeout: float = 60.0) -> dict:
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
                        stderr_tail = self.stderr_tail()
                        raise RuntimeError(
                            f"MCP server '{self.server_id}' exited (rc={rc})"
                            + (f": {stderr_tail.strip()}" if stderr_tail.strip() else "")
                        )
                    line = line.strip()
                    if not line or not line.startswith("{"):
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

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        t.join(timeout)
        if t.is_alive():
            tail = self.stderr_tail()
            self._close_unlocked()
            raise TimeoutError(
                f"MCP server '{self.server_id}' timed out after {int(timeout)}s"
                + (f" (stderr: {tail.strip()})" if tail.strip() else "")
            )
        if err:
            raise err[0]
        if not result:
            raise RuntimeError(f"MCP server '{self.server_id}' returned no response")
        return result[0]

    def _ensure_started_unlocked(self) -> None:
        if self.is_alive():
            return
        cmd = _resolve_command(str(self.spec.get("command") or ""))
        if not cmd:
            raise RuntimeError(f"Executable not found for '{self.server_id}': {self.spec.get('command')}")
        args = [str(a) for a in (self.spec.get("args") or [])]
        argv = [cmd] + args
        if os.name == "nt" and cmd.lower().endswith(("npx.cmd", "npm.cmd")):
            cmd_path = Path(cmd)
            node_exe = cmd_path.with_name("node.exe")
            cli_name = "npx-cli.js" if cmd_path.name.lower() == "npx.cmd" else "npm-cli.js"
            cli_js = cmd_path.parent / "node_modules" / "npm" / "bin" / cli_name
            if node_exe.is_file() and cli_js.is_file():
                argv = [str(node_exe), str(cli_js)] + args
        env = dict(os.environ)
        for k, v in (self.spec.get("env") or {}).items():
            if v is not None and str(v) != "":
                env[str(k)] = str(v)
        # Ensure parent dirs exist for SQLite DB paths if configured
        for k, v in (self.spec.get("env") or {}).items():
            if "PATH" in str(k).upper() and str(v).endswith(".db"):
                try:
                    Path(str(v)).parent.mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
        with self._stderr_lock:
            self._stderr_buf.clear()
        self._proc = subprocess.Popen(
            argv,
            cwd=self.cwd,
            env=env,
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
        self._next_id = 1
        self._started_at = time.time()
        init_id = self._next_id
        self._next_id += 1
        self._send_unlocked({
            "jsonrpc": "2.0",
            "id": init_id,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "ncodex-hub", "version": "1.5.0"},
            },
        })
        resp = self._recv_for_id_unlocked(init_id, timeout=90.0)
        if "error" in resp:
            self._close_unlocked()
            raise RuntimeError(f"Initialize error for '{self.server_id}': {resp['error']}")
        self._send_unlocked({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def list_tools(self) -> list[dict]:
        with self._lock:
            if self._tools_cache is not None and self.is_alive():
                return self._tools_cache
            for attempt in range(2):
                try:
                    self._ensure_started_unlocked()
                    req_id = self._next_id
                    self._next_id += 1
                    self._send_unlocked({
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/list",
                        "params": {},
                    })
                    resp = self._recv_for_id_unlocked(req_id, timeout=60.0)
                    if "error" in resp:
                        raise RuntimeError(str(resp["error"]))
                    tools = (resp.get("result") or {}).get("tools") or []
                    self._tools_cache = tools
                    self._arm_idle_unlocked()
                    return tools
                except Exception:
                    self._close_unlocked()
                    if attempt == 1:
                        raise
            return []

    def call_tool(self, tool_name: str, arguments: dict) -> tuple[str, list[tuple[str, bytes]], bool]:
        with self._lock:
            self._cancel_idle_unlocked()
            for attempt in range(2):
                sent = False
                was_alive = self.is_alive()
                try:
                    self._ensure_started_unlocked()
                    req_id = self._next_id
                    self._next_id += 1
                    self._send_unlocked({
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": arguments or {}},
                    })
                    sent = True
                    resp = self._recv_for_id_unlocked(req_id, timeout=90.0)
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
                        if btype == "text" and block.get("text") is not None:
                            texts.append(str(block["text"]))
                        elif btype == "image" and block.get("data"):
                            mime = str(block.get("mimeType") or "image/png")
                            try:
                                images.append((mime, base64.b64decode(block["data"])))
                            except Exception:
                                pass
                        elif btype == "resource" and isinstance(block.get("resource"), dict):
                            r = block["resource"]
                            if r.get("text"):
                                texts.append(str(r["text"]))
                    self._arm_idle_unlocked()
                    return "\n".join(texts).strip() or "(empty response)", images, is_error
                except TimeoutError:
                    # Не повторяем зависший вызов: он мог уже изменить внешнее состояние (GitHub/Blender/Unity)
                    raise
                except Exception:
                    self._close_unlocked()
                    # Повторяем только если соединение оборвалось ДО отправки (умерший кэшированный процесс)
                    if attempt == 0 and (not sent) and was_alive:
                        continue
                    raise
            raise RuntimeError(f"Failed calling '{tool_name}' on '{self.server_id}'")


def _default_cwd(roots: list[str] | None) -> str:
    for r in roots or []:
        try:
            p = Path(os.path.expandvars(os.path.expanduser(str(r)))).resolve()
            if p.is_dir():
                return str(p)
        except OSError:
            pass
    return str(Path.home())


def _get_client(config_dir: Path, server_id: str, roots: list[str] | None) -> _StdioMcpClient:
    cfg = load_hub_config(config_dir)
    servers = cfg.get("servers") or {}
    spec = servers.get(server_id)
    if not spec:
        raise ValueError(f"MCP-сервер '{server_id}' не найден. Доступны: {', '.join(sorted(servers))}")
    if not spec.get("enabled", False):
        raise ValueError(
            f"MCP-сервер '{server_id}' выключен. Включи его в настройках ncodex (карточка «Плагины MCP»)."
        )
    with _LOCK:
        client = _CLIENTS.get(server_id)
        if client is None or client.spec != spec:
            if client is not None:
                client.close()
            client = _StdioMcpClient(server_id, spec, _default_cwd(roots))
            _CLIENTS[server_id] = client
        return client


def _close_client(server_id: str | None = None) -> list[str]:
    closed = []
    with _LOCK:
        ids = [server_id] if server_id else list(_CLIENTS.keys())
        for sid in ids:
            c = _CLIENTS.pop(sid, None)
            if c is not None:
                c.close()
                closed.append(sid)
    return closed


def ui_list(config_dir: Path) -> dict:
    cfg = load_hub_config(config_dir)
    out = []
    with _LOCK:
        alive_map = {sid: c.is_alive() for sid, c in _CLIENTS.items()}
    for sid, spec in (cfg.get("servers") or {}).items():
        env_raw = spec.get("env") or {}
        env_meta = {}
        for k, v in env_raw.items():
            if _is_secret_env(k):
                env_meta[k] = {"secret": True, "has_value": bool(str(v or "").strip())}
            else:
                env_meta[k] = {"secret": False, "value": str(v or "")}
        warnings = []
        if sid == "github":
            gh_tok = str(env_raw.get("GITHUB_PERSONAL_ACCESS_TOKEN") or "").strip()
            if gh_tok and (" " in gh_tok or not gh_tok.startswith(("ghp_", "github_pat_", "gho_", "ghu_", "ghs_"))):
                warnings.append("GITHUB_PERSONAL_ACCESS_TOKEN не похож на GitHub PAT (содержит пробелы или неверный префикс — возможно, вставлены recovery-коды 2FA)")
        out.append({
            "id": sid,
            "name": spec.get("name") or sid,
            "description": spec.get("description") or "",
            "enabled": bool(spec.get("enabled", False)),
            "alive": bool(alive_map.get(sid, False)),
            "installed": bool(_resolve_command(str(spec.get("command") or ""))),
            "command": spec.get("command") or "",
            "env": env_meta,
            "warnings": warnings,
        })
    return {"config_path": str(config_file(config_dir)), "servers": out}


def ui_toggle(config_dir: Path, server_id: str, enabled: bool) -> dict:
    cfg = load_hub_config(config_dir)
    servers = cfg.get("servers") or {}
    if server_id not in servers:
        raise ValueError(f"Сервер '{server_id}' не найден")
    servers[server_id]["enabled"] = bool(enabled)
    save_hub_config(config_dir, cfg)
    if not enabled:
        _close_client(server_id)
    return {"ok": True, "id": server_id, "enabled": bool(enabled)}


def ui_restart(config_dir: Path, server_id: str | None = None) -> dict:
    closed = _close_client(server_id or None)
    return {"ok": True, "restarted": closed or ([server_id] if server_id else [])}


def ui_set_env(config_dir: Path, server_id: str, key: str, value: str) -> dict:
    cfg = load_hub_config(config_dir)
    servers = cfg.get("servers") or {}
    if server_id not in servers:
        raise ValueError(f"Сервер '{server_id}' не найден")
    key = str(key or "").strip()
    if not key:
        raise ValueError("Не указан ключ переменной окружения")
    env = dict(servers[server_id].get("env") or {})
    env[key] = str(value or "").strip()
    servers[server_id]["env"] = env
    save_hub_config(config_dir, cfg)
    _close_client(server_id)
    return {"ok": True, "id": server_id, "key": key, "has_value": bool(env[key])}


def _tools_cache_file(config_dir: Path) -> Path:
    return config_dir / "mcp_tools_cache.json"


def _load_tools_cache(config_dir: Path) -> dict:
    p = _tools_cache_file(config_dir)
    try:
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_tools_cache(config_dir: Path, cache: dict) -> None:
    p = _tools_cache_file(config_dir)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        pass


def _update_server_tools_cache(config_dir: Path, server_id: str, compact_tools: list[dict]) -> None:
    with _LOCK:
        cache = _load_tools_cache(config_dir)
        cache[server_id] = {
            "updated": int(time.time()),
            "tools": [
                {
                    "name": t.get("name") or "",
                    "description": (t.get("description") or "")[:240],
                    "params": sorted(list(((t.get("inputSchema") or {}).get("properties") or {}).keys()))[:12],
                }
                for t in compact_tools
            ],
        }
        _save_tools_cache(config_dir, cache)


def search_cached_tools(
    config_dir: Path,
    query: str,
    roots: list[str] | None = None,
    refresh: bool = False,
    limit: int = 25,
) -> dict:
    """Fast keyword search across cached tools of all enabled MCP servers without waking sleeping processes."""
    cfg = load_hub_config(config_dir)
    servers = cfg.get("servers") or {}
    enabled_ids = [sid for sid, spec in servers.items() if spec.get("enabled")]
    cache = _load_tools_cache(config_dir)

    if refresh:
        for sid in enabled_ids:
            if sid not in cache or not (cache.get(sid) or {}).get("tools"):
                try:
                    client = _get_client(config_dir, sid, roots)
                    tools = client.list_tools()
                    compact = [
                        {
                            "name": t.get("name"),
                            "description": (t.get("description") or "")[:240],
                            "inputSchema": t.get("inputSchema") or {},
                        }
                        for t in tools
                    ]
                    _update_server_tools_cache(config_dir, sid, compact)
                except Exception:
                    pass
        cache = _load_tools_cache(config_dir)

    q = str(query or "").strip().lower()
    tokens = [tok for tok in q.replace("_", " ").replace("-", " ").split() if tok]
    matches = []
    uncached = []
    total_cached = 0

    for sid in enabled_ids:
        entry = cache.get(sid)
        if not isinstance(entry, dict) or not entry.get("tools"):
            uncached.append(sid)
            continue
        srv_desc = str((servers.get(sid) or {}).get("description") or "").lower()
        srv_name = str((servers.get(sid) or {}).get("name") or sid).lower()
        for t in entry.get("tools") or []:
            total_cached += 1
            tname = str(t.get("name") or "")
            tdesc = str(t.get("description") or "")
            tparams = t.get("params") or []
            hay_name = tname.lower().replace("_", " ").replace("-", " ")
            hay_all = f"{sid} {srv_name} {srv_desc} {hay_name} {tdesc.lower()} {' '.join(tparams).lower()}"
            if not tokens:
                score = 1
            else:
                score = 0
                for tok in tokens:
                    if tok in hay_name:
                        score += 5
                    elif tok in sid.lower() or tok in srv_name:
                        score += 3
                    elif tok in hay_all:
                        score += 1
                if score == 0:
                    continue
            matches.append({
                "score": score,
                "server": sid,
                "tool": tname,
                "description": tdesc[:200],
                "params": tparams,
            })

    matches.sort(key=lambda x: (-x["score"], x["server"], x["tool"]))
    lim = max(1, min(int(limit or 25), 100))
    top = [{k: v for k, v in m.items() if k != "score"} for m in matches[:lim]]
    return {
        "query": query,
        "matched": len(matches),
        "shown": len(top),
        "total_cached_tools": total_cached,
        "uncached_enabled_servers": uncached,
        "results": top,
    }


def _jdump_hub(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def hub_tool(args: dict, config_dir: Path, roots: list[str] | None = None):
    action = str(args.get("action") or "list_servers").strip().lower()

    if action == "list_servers":
        return _jdump_hub(ui_list(config_dir))

    if action == "search_tools":
        query = str(args.get("query") or "").strip()
        refresh = bool(args.get("refresh", False))
        limit = int(args.get("limit") or 25)
        return _jdump_hub(
            search_cached_tools(config_dir, query, roots=roots, refresh=refresh, limit=limit)
        )

    if action == "restart":
        sid = str(args.get("server") or "").strip() or None
        return _jdump_hub(ui_restart(config_dir, sid))

    sid = str(args.get("server") or "").strip()
    if not sid:
        raise ValueError("Укажи параметр server (например: playwright, memory, github, context7, codebase_memory, markitdown, windows_mcp, blender, unity)")

    if action == "list_tools":
        client = _get_client(config_dir, sid, roots)
        tools = client.list_tools()
        full_for_cache = [
            {
                "name": t.get("name"),
                "description": (t.get("description") or "")[:240],
                "inputSchema": t.get("inputSchema") or {},
            }
            for t in tools
        ]
        _update_server_tools_cache(config_dir, sid, full_for_cache)
        compact_mode = bool(args.get("compact", True))
        if compact_mode:
            slim = [
                {
                    "name": t.get("name") or "",
                    "description": (t.get("description") or "")[:120],
                    "params": sorted(list(((t.get("inputSchema") or {}).get("properties") or {}).keys()))[:12],
                    "required": list((t.get("inputSchema") or {}).get("required") or []),
                }
                for t in tools
            ]
            return _jdump_hub({
                "server": sid,
                "count": len(slim),
                "compact": True,
                "hint": "Call mcp_hub(action='get_tool_schema', server=..., tool=...) for full parameter schema, or pass compact=false.",
                "tools": slim,
            })
        return _jdump_hub({"server": sid, "count": len(full_for_cache), "compact": False, "tools": full_for_cache})

    if action == "get_tool_schema":
        tool_name = str(args.get("tool") or "").strip()
        if not tool_name:
            raise ValueError("Для action='get_tool_schema' укажи параметр tool (имя инструмента из list_tools/search_tools)")
        client = _get_client(config_dir, sid, roots)
        tools = client.list_tools()
        full_for_cache = [
            {
                "name": t.get("name"),
                "description": (t.get("description") or "")[:240],
                "inputSchema": t.get("inputSchema") or {},
            }
            for t in tools
        ]
        _update_server_tools_cache(config_dir, sid, full_for_cache)
        match = next((t for t in tools if (t.get("name") or "") == tool_name), None)
        if match is None:
            tl = tool_name.lower()
            match = next((t for t in tools if (t.get("name") or "").lower() == tl), None)
        if match is None:
            avail = [str(t.get("name") or "") for t in tools][:30]
            raise ValueError(f"Инструмент '{tool_name}' не найден на сервере '{sid}'. Доступны: {', '.join(avail)}")
        return _jdump_hub({
            "server": sid,
            "tool": match.get("name"),
            "description": match.get("description") or "",
            "inputSchema": match.get("inputSchema") or {},
        })

    if action == "call":
        tool_name = str(args.get("tool") or "").strip()
        if not tool_name:
            raise ValueError("Для action='call' укажи параметр tool (имя инструмента из list_tools)")
        tool_args = args.get("arguments")
        if tool_args is None:
            tool_args = {}
        if not isinstance(tool_args, dict):
            raise ValueError("Параметр arguments должен быть JSON-объектом")
        client = _get_client(config_dir, sid, roots)
        text, images, is_err = client.call_tool(tool_name, tool_args)
        if is_err:
            return (text, images, True)
        return (text, images) if images else text

    raise ValueError("Неизвестное действие. Доступны: list_servers, search_tools, list_tools, get_tool_schema, call, restart")
