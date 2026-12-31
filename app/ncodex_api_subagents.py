"""Universal Read-Only API Sub-Agents Pool for Ncodex Swarm.

Supports any LLM provider via 3 pure-stdlib REST adapters (zero external deps):
- openai_compat: Any OpenAI-compatible endpoint (enter any base_url in Settings)
- gemini: Google Gemini API (generateContent + native function calling)
- anthropic: Anthropic Claude API (messages + native tool use)

Key guarantees:
- Multi-key pool stored isolated in D:\\Ncodex\\data\\subagent_api_keys.json (masked in UI/logs).
- Neutral conversation history: instant failover across keys AND providers mid-task without losing progress.
- Smart error handling: 429 cooldown (Retry-After or 60s/900s), 401/402/403 invalid skip, 5xx/timeout 1 retry + 30s cooldown.
- Strict Read-Only tool whitelist enforced both in tool schemas and at execution time.
- Virtual sub-agents stay docked in the Swarm right rail (0 CPU / 0 API calls while idle).
"""
from __future__ import annotations

import json
import copy
import hashlib
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

# ───────────────────────── Constants & Providers ─────────────────────────

READ_ONLY_TOOLS = frozenset({
    "workspace_info",
    "list_dir",
    "read_file",
    "find_files",
    "search_text",
    "file_outline",
    "smart_context",
    "command_history",
    "system_manager",
    "network_manager",
    "swarm_read",
})

PROVIDER_PRESETS: list[dict[str, str]] = [
    {"id": "openai_compat", "label": "OpenAI-совместимый (любой сайт)", "provider": "openai_compat", "base_url": "", "default_model": ""},
    {"id": "gemini", "label": "Google Gemini API", "provider": "gemini", "base_url": "", "default_model": "gemini-2.5-flash"},
    {"id": "anthropic", "label": "Anthropic Claude API", "provider": "anthropic", "base_url": "", "default_model": "claude-3-5-haiku-latest"},
]

VALID_PROVIDERS = frozenset({"openai_compat", "gemini", "anthropic"})
_DEFAULT_MAX_TOOL_CHARS = 12000
_DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "pool_size": 2,
    "max_steps": 15,
    "request_timeout_sec": 60,
    "keys": [],
}

_DAILY_LIMIT_RE = re.compile(r"per\s*day|daily|rpd|day\s+quota|insufficient\s+quota|exceeded\s+your\s+current\s+quota", re.I)
_BILLING_RE = re.compile(r"insufficient\s+balance|no\s+credit|billing|payment\s+required|account\s+suspended", re.I)
_RATE_RE = re.compile(r"rate\s*limit|too\s+many\s+requests|resource_exhausted|quota", re.I)


def mask_key(key: str) -> str:
    s = str(key or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "•" * len(s)
    return f"{s[:4]}…{s[-4:]}"


def _norm_base_url(provider: str, url: str) -> str:
    return str(url or "").strip().rstrip("/")


def _detect_provider(raw_key: str, fallback: str = "openai_compat") -> str:
    k = str(raw_key or "").strip()
    if k.startswith("AIza"):
        return "gemini"
    if k.startswith("sk-ant-"):
        return "anthropic"
    return fallback if fallback in VALID_PROVIDERS else "openai_compat"


def _parse_retry_after(headers: Any) -> float | None:
    if not headers:
        return None
    try:
        raw = headers.get("Retry-After") or headers.get("retry-after")
        if raw is None:
            return None
        val = float(str(raw).strip())
        if val > 0:
            return max(5.0, min(val, 3600.0))
    except (TypeError, ValueError):
        pass
    return None


def _classify_error(code: int | None, body: str, headers: Any = None) -> tuple[str, float, str]:
    """Return (kind, cooldown_sec, short_reason) where kind in ('rate_limit','invalid','transient','bad_request')."""
    txt = str(body or "")[:500]
    short = re.sub(r"\s+", " ", txt).strip()[:200]
    if code in (401, 403) or (code == 402) or _BILLING_RE.search(txt):
        return "invalid", 0.0, f"HTTP {code}: {short}" if code else short
    if code == 429 or _RATE_RE.search(txt):
        ra = _parse_retry_after(headers)
        if ra is not None:
            return "rate_limit", ra, f"HTTP {code or 429} (cooldown {int(ra)}s): {short}"
        if _DAILY_LIMIT_RE.search(txt):
            return "rate_limit", 900.0, f"Дневной/общий лимит (cooldown 15м): {short}"
        return "rate_limit", 60.0, f"Лимит запросов (cooldown 60s): {short}"
    if code is None or code in (408, 409, 425, 500, 502, 503, 504, 520, 522, 524, 529):
        return "transient", 30.0, f"Сбой сети/сервера ({code or 'net'}): {short}"
    return "bad_request", 20.0, f"HTTP {code}: {short}"


def _http_json(
    url: str,
    method: str = "POST",
    body: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 60.0,
) -> tuple[int, dict, Any]:
    hdrs = {
        "User-Agent": "ncodex-subagent/1.0",
        "Accept": "application/json",
    }
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
        return resp.status, (json.loads(raw) if raw.strip() else {}), resp.headers


# ───────────────────────── Neutral History -> Provider Adapters ─────────────────────────


def _clean_schema_for_gemini(schema: Any) -> Any:
    """Gemini API rejects certain JSON Schema keys like additionalProperties or $schema."""
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k in ("$schema", "additionalProperties", "default"):
            continue
        if k == "properties" and isinstance(v, dict):
            out[k] = {pk: _clean_schema_for_gemini(pv) for pk, pv in v.items()}
        elif k == "items" and isinstance(v, dict):
            out[k] = _clean_schema_for_gemini(v)
        elif k == "type" and isinstance(v, str):
            out[k] = v.upper()
        else:
            out[k] = v
    if "type" not in out and "properties" in out:
        out["type"] = "OBJECT"
    return out


def _call_openai_compat(
    key_cfg: dict,
    system_prompt: str,
    history: list[dict],
    tool_defs: list[dict],
    timeout: float,
) -> dict:
    base = _norm_base_url("openai_compat", key_cfg.get("base_url") or "")
    if not base:
        raise ValueError("Не указан base_url для OpenAI-совместимого провайдера")
    url = f"{base}/chat/completions"
    model = str(key_cfg.get("model") or "").strip()
    if not model:
        raise ValueError("Не указана model для ключа")
    api_key = str(key_cfg.get("api_key") or "").strip()

    msgs: list[dict[str, Any]] = []
    if system_prompt:
        msgs.append({"role": "system", "content": system_prompt})
    for ev in history:
        r = ev.get("role")
        if r == "user":
            msgs.append({"role": "user", "content": str(ev.get("text") or "")})
        elif r == "assistant":
            m: dict[str, Any] = {"role": "assistant"}
            txt = str(ev.get("text") or "")
            tcs = ev.get("tool_calls") or []
            if txt or not tcs:
                m["content"] = txt or ""
            if tcs:
                m["tool_calls"] = [
                    {
                        "id": str(tc["id"]),
                        "type": "function",
                        "function": {
                            "name": str(tc["name"]),
                            "arguments": json.dumps(tc.get("args") or {}, ensure_ascii=False),
                        },
                    }
                    for tc in tcs
                ]
            msgs.append(m)
        elif r == "tool":
            msgs.append({
                "role": "tool",
                "tool_call_id": str(ev.get("call_id") or "call_0"),
                "content": str(ev.get("result") or ""),
            })

    payload: dict[str, Any] = {
        "model": model,
        "messages": msgs,
        "temperature": 0.1,
    }
    if tool_defs:
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": td["name"],
                    "description": str(td.get("description") or "")[:600],
                    "parameters": td.get("inputSchema") or {"type": "object", "properties": {}},
                },
            }
            for td in tool_defs
        ]
        payload["tool_choice"] = "auto"

    headers = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    _code, data, _hdrs = _http_json(url, "POST", payload, headers, timeout=timeout)
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError(f"Пустой ответ choices от {model}: {str(data)[:240]}")
    msg = (choices[0].get("message") or {}) if isinstance(choices[0], dict) else {}
    raw_content = msg.get("content")
    if isinstance(raw_content, list):
        text = "\n".join(str(p.get("text") or "") for p in raw_content if isinstance(p, dict)).strip()
    else:
        text = str(raw_content or "").strip()

    calls: list[dict] = []
    for i, tc in enumerate(msg.get("tool_calls") or []):
        fn = tc.get("function") or {}
        cname = str(fn.get("name") or "").strip()
        raw_args = fn.get("arguments")
        if isinstance(raw_args, str):
            try:
                parsed = json.loads(raw_args) if raw_args.strip() else {}
            except ValueError:
                parsed = {}
        elif isinstance(raw_args, dict):
            parsed = raw_args
        else:
            parsed = {}
        if cname:
            calls.append({
                "id": str(tc.get("id") or f"call_{int(time.time() * 1000)}_{i}"),
                "name": cname,
                "args": parsed if isinstance(parsed, dict) else {},
            })
    return {"text": text, "tool_calls": calls}


def _call_gemini(
    key_cfg: dict,
    system_prompt: str,
    history: list[dict],
    tool_defs: list[dict],
    timeout: float,
) -> dict:
    base = _norm_base_url("gemini", key_cfg.get("base_url") or "")
    if not base:
        raise ValueError("Не указан base_url для Gemini API")
    model = str(key_cfg.get("model") or "gemini-2.5-flash").strip().removeprefix("models/")
    api_key = str(key_cfg.get("api_key") or "").strip()
    url = f"{base}/models/{urllib.parse.quote(model, safe='')}:generateContent?key={urllib.parse.quote(api_key, safe='')}"

    contents: list[dict[str, Any]] = []
    for ev in history:
        r = ev.get("role")
        if r == "user":
            contents.append({"role": "user", "parts": [{"text": str(ev.get("text") or "")}]})
        elif r == "assistant":
            parts: list[dict[str, Any]] = []
            txt = str(ev.get("text") or "")
            if txt:
                parts.append({"text": txt})
            for tc in (ev.get("tool_calls") or []):
                parts.append({"functionCall": {"name": str(tc["name"]), "args": tc.get("args") or {}}})
            if not parts:
                parts.append({"text": ""})
            contents.append({"role": "model", "parts": parts})
        elif r == "tool":
            part = {
                "functionResponse": {
                    "name": str(ev.get("name") or "tool"),
                    "response": {"result": str(ev.get("result") or "")},
                }
            }
            if contents and contents[-1].get("role") == "user" and any("functionResponse" in p for p in contents[-1].get("parts") or []):
                contents[-1]["parts"].append(part)
            else:
                contents.append({"role": "user", "parts": [part]})

    payload: dict[str, Any] = {
        "contents": contents,
        "generationConfig": {"temperature": 0.1},
    }
    if system_prompt:
        payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
    if tool_defs:
        payload["tools"] = [{
            "functionDeclarations": [
                {
                    "name": td["name"],
                    "description": str(td.get("description") or "")[:600],
                    "parameters": _clean_schema_for_gemini(td.get("inputSchema") or {"type": "object", "properties": {}}),
                }
                for td in tool_defs
            ]
        }]

    _code, data, _hdrs = _http_json(url, "POST", payload, {"x-goog-api-key": api_key}, timeout=timeout)
    cands = data.get("candidates") or []
    if not cands:
        raise RuntimeError(f"Пустой ответ candidates от Gemini {model}: {str(data)[:240]}")
    parts = ((cands[0].get("content") or {}).get("parts") or []) if isinstance(cands[0], dict) else []
    texts: list[str] = []
    calls: list[dict] = []
    for i, p in enumerate(parts):
        if not isinstance(p, dict):
            continue
        if p.get("text"):
            texts.append(str(p["text"]))
        fc = p.get("functionCall")
        if isinstance(fc, dict) and fc.get("name"):
            calls.append({
                "id": f"gcall_{int(time.time() * 1000)}_{i}",
                "name": str(fc["name"]).strip(),
                "args": fc.get("args") if isinstance(fc.get("args"), dict) else {},
            })
    return {"text": "\n".join(texts).strip(), "tool_calls": calls}


def _call_anthropic(
    key_cfg: dict,
    system_prompt: str,
    history: list[dict],
    tool_defs: list[dict],
    timeout: float,
) -> dict:
    base = _norm_base_url("anthropic", key_cfg.get("base_url") or "")
    if not base:
        raise ValueError("Не указан base_url для Anthropic API")
    url = f"{base}/messages"
    model = str(key_cfg.get("model") or "claude-3-5-haiku-latest").strip()
    api_key = str(key_cfg.get("api_key") or "").strip()

    msgs: list[dict[str, Any]] = []
    for ev in history:
        r = ev.get("role")
        if r == "user":
            msgs.append({"role": "user", "content": [{"type": "text", "text": str(ev.get("text") or "")}]})
        elif r == "assistant":
            blocks: list[dict[str, Any]] = []
            txt = str(ev.get("text") or "")
            if txt:
                blocks.append({"type": "text", "text": txt})
            for tc in (ev.get("tool_calls") or []):
                blocks.append({
                    "type": "tool_use",
                    "id": str(tc["id"]),
                    "name": str(tc["name"]),
                    "input": tc.get("args") or {},
                })
            if not blocks:
                blocks.append({"type": "text", "text": ""})
            msgs.append({"role": "assistant", "content": blocks})
        elif r == "tool":
            blk = {
                "type": "tool_result",
                "tool_use_id": str(ev.get("call_id") or "tool_0"),
                "content": str(ev.get("result") or ""),
            }
            if msgs and msgs[-1].get("role") == "user" and any(b.get("type") == "tool_result" for b in msgs[-1].get("content") or []):
                msgs[-1]["content"].append(blk)
            else:
                msgs.append({"role": "user", "content": [blk]})

    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": 4096,
        "temperature": 0.1,
        "messages": msgs,
    }
    if system_prompt:
        payload["system"] = system_prompt
    if tool_defs:
        payload["tools"] = [
            {
                "name": td["name"],
                "description": str(td.get("description") or "")[:600],
                "input_schema": td.get("inputSchema") or {"type": "object", "properties": {}},
            }
            for td in tool_defs
        ]

    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    _code, data, _hdrs = _http_json(url, "POST", payload, headers, timeout=timeout)
    texts: list[str] = []
    calls: list[dict] = []
    for blk in (data.get("content") or []):
        if not isinstance(blk, dict):
            continue
        if blk.get("type") == "text" and blk.get("text"):
            texts.append(str(blk["text"]))
        elif blk.get("type") == "tool_use" and blk.get("name"):
            calls.append({
                "id": str(blk.get("id") or f"acall_{int(time.time() * 1000)}"),
                "name": str(blk["name"]).strip(),
                "args": blk.get("input") if isinstance(blk.get("input"), dict) else {},
            })
    return {"text": "\n".join(texts).strip(), "tool_calls": calls}


def _invoke_provider(
    key_cfg: dict,
    system_prompt: str,
    history: list[dict],
    tool_defs: list[dict],
    timeout: float,
) -> dict:
    prov = str(key_cfg.get("provider") or "openai_compat").strip().lower()
    if prov == "gemini":
        return _call_gemini(key_cfg, system_prompt, history, tool_defs, timeout)
    if prov == "anthropic":
        return _call_anthropic(key_cfg, system_prompt, history, tool_defs, timeout)
    return _call_openai_compat(key_cfg, system_prompt, history, tool_defs, timeout)


# ───────────────────────── Pool Manager ─────────────────────────


class ApiSubagentManager:
    """Manages API key pool, automatic failover, and docked virtual sub-agent workers."""

    def __init__(self, config_path: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._path: Path | None = config_path
        self._cfg: dict[str, Any] = dict(_DEFAULT_CONFIG, keys=[])
        self._health: dict[str, dict[str, Any]] = {}
        self._rr_idx = 0
        self._workers: dict[str, dict[str, Any]] = {}
        self._swarm = None
        self._get_runtime: Callable[[], dict] | None = None
        self._get_tool_defs: Callable[[], list[dict]] | None = None
        self._log: Callable[[str], None] = lambda _m: None
        self._call_fn: Callable[..., dict] = _invoke_provider
        self._seq = 0

    def configure(
        self,
        data_dir: Path,
        swarm: Any,
        get_runtime: Callable[[], dict],
        get_tool_defs: Callable[[], list[dict]],
        log_fn: Callable[[str], None] | None = None,
    ) -> None:
        with self._lock:
            self._path = Path(data_dir) / "subagent_api_keys.json"
            self._swarm = swarm
            self._get_runtime = get_runtime
            self._get_tool_defs = get_tool_defs
            if log_fn:
                self._log = log_fn
            self._load_unlocked()
            if self._swarm is not None and hasattr(self._swarm, "api_set_callbacks"):
                self._swarm.api_set_callbacks(self.on_wake, self.on_stop)
            self.sync_swarm_pool()

    def _load_unlocked(self) -> None:
        if not self._path or not self._path.is_file():
            self._cfg = dict(_DEFAULT_CONFIG, keys=[])
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            keys = []
            for k in (raw.get("keys") or []):
                if not isinstance(k, dict) or not str(k.get("api_key") or "").strip():
                    continue
                prov = str(k.get("provider") or "openai_compat").strip().lower()
                if prov not in VALID_PROVIDERS:
                    prov = "openai_compat"
                kid = str(k.get("id") or f"k{len(keys) + 1}")
                keys.append({
                    "id": kid,
                    "label": str(k.get("label") or prov)[:48],
                    "provider": prov,
                    "base_url": _norm_base_url(prov, str(k.get("base_url") or "")),
                    "model": str(k.get("model") or "").strip(),
                    "api_key": str(k.get("api_key") or "").strip(),
                    "enabled": bool(k.get("enabled", True)),
                    "priority": int(k.get("priority", 100)),
                })
                num_m = re.search(r"(\d+)$", kid)
                if num_m:
                    self._seq = max(self._seq, int(num_m.group(1)))
            self._cfg = {
                "enabled": bool(raw.get("enabled", False)),
                "pool_size": max(1, min(6, int(raw.get("pool_size", 2)))),
                "max_steps": max(3, min(40, int(raw.get("max_steps", 15)))),
                "request_timeout_sec": max(15, min(180, int(raw.get("request_timeout_sec", 60)))),
                "keys": keys,
            }
        except Exception as e:
            self._log(f"api_subagents: ошибка загрузки ключей: {e}")

    def _save_unlocked(self) -> None:
        if not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._path)
        except OSError as e:
            self._log(f"api_subagents: ошибка сохранения ключей: {e}")

    def _health_for_unlocked(self, kid: str) -> dict[str, Any]:
        h = self._health.get(kid)
        if h is None:
            h = {
                "status": "ok",
                "cooldown_until": 0.0,
                "last_error": "",
                "requests": 0,
                "ok_count": 0,
                "err_count": 0,
                "switches": 0,
                "last_ok_ts": 0.0,
                "last_used_ts": 0.0,
                "last_latency_ms": 0,
            }
            self._health[kid] = h
        return h

    def _usable_keys_count_unlocked(self) -> int:
        return sum(1 for k in self._cfg["keys"] if k.get("enabled") and k.get("api_key"))

    def public_state(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            keys_out = []
            for k in self._cfg["keys"]:
                kid = k["id"]
                h = self._health_for_unlocked(kid)
                cd_left = max(0, int(round(float(h.get("cooldown_until") or 0.0) - now)))
                st = h.get("status") or "ok"
                if st == "cooldown" and cd_left <= 0:
                    st = "ok"
                if not k.get("enabled"):
                    st = "disabled"
                keys_out.append({
                    "id": kid,
                    "label": k["label"],
                    "provider": k["provider"],
                    "base_url": k["base_url"],
                    "model": k["model"],
                    "key_masked": mask_key(k["api_key"]),
                    "enabled": bool(k["enabled"]),
                    "priority": int(k["priority"]),
                    "status": st,
                    "cooldown_sec": cd_left,
                    "last_error": str(h.get("last_error") or "")[:200],
                    "requests": int(h.get("requests") or 0),
                    "ok_count": int(h.get("ok_count") or 0),
                    "err_count": int(h.get("err_count") or 0),
                    "switches": int(h.get("switches") or 0),
                    "last_latency_ms": int(h.get("last_latency_ms") or 0),
                })
            workers_out = [
                {
                    "id": sid,
                    "busy": bool(w.get("busy")),
                    "request_id": w.get("request_id") or "",
                }
                for sid, w in sorted(self._workers.items())
            ]
            return {
                "ok": True,
                "enabled": bool(self._cfg["enabled"]),
                "pool_size": int(self._cfg["pool_size"]),
                "max_steps": int(self._cfg["max_steps"]),
                "request_timeout_sec": int(self._cfg["request_timeout_sec"]),
                "keys": keys_out,
                "usable_keys": self._usable_keys_count_unlocked(),
                "workers": workers_out,
                "presets": PROVIDER_PRESETS,
                "read_only_tools": sorted(READ_ONLY_TOOLS),
                "config_path": str(self._path) if self._path else "",
            }

    def update_config(self, changes: dict) -> dict[str, Any]:
        with self._lock:
            if "enabled" in changes:
                self._cfg["enabled"] = bool(changes["enabled"])
            if "pool_size" in changes:
                self._cfg["pool_size"] = max(1, min(6, int(changes["pool_size"])))
            if "max_steps" in changes:
                self._cfg["max_steps"] = max(3, min(40, int(changes["max_steps"])))
            if "request_timeout_sec" in changes:
                self._cfg["request_timeout_sec"] = max(15, min(180, int(changes["request_timeout_sec"])))
            self._save_unlocked()
        self.sync_swarm_pool()
        return self.public_state()

    def add_keys(self, data: dict) -> dict[str, Any]:
        raw_text = str(data.get("keys") or data.get("api_key") or "").strip()
        if not raw_text:
            raise ValueError("Вставь хотя бы один API ключ")
        provider = str(data.get("provider") or "openai_compat").strip().lower()
        if provider not in VALID_PROVIDERS:
            provider = "openai_compat"
        base_url = str(data.get("base_url") or "").strip()
        model = str(data.get("model") or "").strip()
        label_base = str(data.get("label") or "").strip()[:40]
        priority = int(data.get("priority", 100))

        tokens = [
            tok.strip()
            for tok in re.split(r"[\r\n,;]+", raw_text)
            if tok.strip() and not tok.strip().startswith("#")
        ]
        if not tokens:
            raise ValueError("Не найдено ни одного ключа")

        added = 0
        skipped = 0
        with self._lock:
            existing = {k["api_key"] for k in self._cfg["keys"]}
            for idx, tok in enumerate(tokens, 1):
                if tok in existing:
                    skipped += 1
                    continue
                det_prov = provider if base_url else _detect_provider(tok, provider)
                det_url = _norm_base_url(det_prov, base_url)
                self._seq += 1
                kid = f"k{self._seq}"
                lbl = label_base or det_prov
                if len(tokens) > 1:
                    lbl = f"{lbl} #{idx}"
                self._cfg["keys"].append({
                    "id": kid,
                    "label": lbl[:48],
                    "provider": det_prov,
                    "base_url": det_url,
                    "model": model,
                    "api_key": tok,
                    "enabled": True,
                    "priority": priority,
                })
                existing.add(tok)
                added += 1
            self._save_unlocked()
        self.sync_swarm_pool()
        st = self.public_state()
        st["added"] = added
        st["skipped"] = skipped
        return st

    def update_key(self, data: dict) -> dict[str, Any]:
        kid = str(data.get("id") or "").strip()
        with self._lock:
            target = next((k for k in self._cfg["keys"] if k["id"] == kid), None)
            if not target:
                raise ValueError(f"Ключ '{kid}' не найден")
            if "enabled" in data:
                target["enabled"] = bool(data["enabled"])
            if "label" in data and str(data["label"]).strip():
                target["label"] = str(data["label"]).strip()[:48]
            if "provider" in data and str(data["provider"]).strip().lower() in VALID_PROVIDERS:
                target["provider"] = str(data["provider"]).strip().lower()
            if "base_url" in data:
                target["base_url"] = _norm_base_url(target["provider"], str(data["base_url"] or ""))
            if "model" in data:
                target["model"] = str(data["model"] or "").strip()
            if "priority" in data:
                target["priority"] = int(data["priority"])
            if "api_key" in data and str(data["api_key"]).strip():
                target["api_key"] = str(data["api_key"]).strip()
                h = self._health_for_unlocked(kid)
                h["status"] = "ok"
                h["cooldown_until"] = 0.0
                h["last_error"] = ""
            self._save_unlocked()
        self.sync_swarm_pool()
        return self.public_state()

    def delete_key(self, kid: str) -> dict[str, Any]:
        kid = str(kid or "").strip()
        with self._lock:
            before = len(self._cfg["keys"])
            self._cfg["keys"] = [k for k in self._cfg["keys"] if k["id"] != kid]
            if len(self._cfg["keys"]) == before:
                raise ValueError(f"Ключ '{kid}' не найден")
            self._health.pop(kid, None)
            self._save_unlocked()
        self.sync_swarm_pool()
        return self.public_state()

    def reset_cooldown(self, kid: str | None = None) -> dict[str, Any]:
        with self._lock:
            targets = [kid] if kid else list(self._health.keys())
            for k in targets:
                if k in self._health:
                    self._health[k]["status"] = "ok"
                    self._health[k]["cooldown_until"] = 0.0
                    self._health[k]["last_error"] = ""
        return self.public_state()

    def test_key(self, kid: str) -> dict[str, Any]:
        with self._lock:
            kcfg = next((dict(k) for k in self._cfg["keys"] if k["id"] == kid), None)
            timeout = min(25.0, float(self._cfg.get("request_timeout_sec") or 60))
        if not kcfg:
            raise ValueError(f"Ключ '{kid}' не найден")
        t0 = time.time()
        try:
            resp = self._call_fn(
                kcfg,
                "Reply strictly with: OK",
                [{"role": "user", "text": "Ping. Reply OK."}],
                [],
                timeout,
            )
            ms = int((time.time() - t0) * 1000)
            with self._lock:
                h = self._health_for_unlocked(kid)
                h["status"] = "ok"
                h["cooldown_until"] = 0.0
                h["last_error"] = ""
                h["last_latency_ms"] = ms
                h["last_ok_ts"] = time.time()
                h["requests"] += 1
                h["ok_count"] += 1
            return {
                "ok": True,
                "id": kid,
                "latency_ms": ms,
                "reply": str(resp.get("text") or "")[:120],
                "state": self.public_state(),
            }
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            kind, cd, reason = _classify_error(e.code, body, e.headers)
            self._record_failure(kid, kind, cd, reason)
            return {"ok": False, "id": kid, "kind": kind, "error": reason, "state": self.public_state()}
        except Exception as e:
            kind, cd, reason = _classify_error(None, f"{type(e).__name__}: {e}")
            self._record_failure(kid, kind, cd, reason)
            return {"ok": False, "id": kid, "kind": kind, "error": reason, "state": self.public_state()}

    def list_models(self, data: dict) -> dict[str, Any]:
        kid = str(data.get("id") or "").strip()
        if kid:
            with self._lock:
                kcfg = next((dict(k) for k in self._cfg["keys"] if k["id"] == kid), None)
            if not kcfg:
                raise ValueError(f"Ключ '{kid}' не найден")
            provider = kcfg["provider"]
            base_url = kcfg["base_url"]
            api_key = kcfg["api_key"]
        else:
            provider = str(data.get("provider") or "openai_compat").strip().lower()
            base_url = _norm_base_url(provider, str(data.get("base_url") or ""))
            api_key = str(data.get("api_key") or "").strip()

        if not base_url:
            raise ValueError("Укажи Base URL для получения списка моделей")

        if provider == "gemini":
            url = f"{base_url}/models?key={urllib.parse.quote(api_key, safe='')}"
            _code, raw, _hdrs = _http_json(url, "GET", None, {"x-goog-api-key": api_key}, timeout=15.0)
            models = [
                str(m.get("name") or "").removeprefix("models/")
                for m in (raw.get("models") or [])
                if isinstance(m, dict) and m.get("name")
            ]
        elif provider == "anthropic":
            url = f"{base_url}/models"
            _code, raw, _hdrs = _http_json(
                url, "GET", None,
                {"x-api-key": api_key, "anthropic-version": "2023-06-01"},
                timeout=15.0,
            )
            models = [str(m.get("id")) for m in (raw.get("data") or []) if isinstance(m, dict) and m.get("id")]
        else:
            url = f"{base_url}/models"
            hdrs = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            _code, raw, _hdrs = _http_json(url, "GET", None, hdrs, timeout=15.0)
            models = [str(m.get("id")) for m in (raw.get("data") or []) if isinstance(m, dict) and m.get("id")]
        return {"ok": True, "models": sorted(set(models))[:200]}

    # ───────────────────────── Key Selection & Failover ─────────────────────────

    def _pick_key_unlocked(self, now: float, exclude: set[str]) -> dict | None:
        cands = []
        for k in self._cfg["keys"]:
            if not k.get("enabled") or not k.get("api_key"):
                continue
            kid = k["id"]
            if kid in exclude:
                continue
            h = self._health_for_unlocked(kid)
            st = h.get("status") or "ok"
            if st == "invalid":
                continue
            if st == "cooldown" and now < float(h.get("cooldown_until") or 0.0):
                continue
            if st == "cooldown":
                h["status"] = "ok"
                h["cooldown_until"] = 0.0
            cands.append(k)
        if not cands:
            return None
        cands.sort(key=lambda x: (-int(x.get("priority", 100)), x["id"]))
        top_prio = int(cands[0].get("priority", 100))
        top_group = [x for x in cands if int(x.get("priority", 100)) == top_prio]
        if exclude:
            return dict(top_group[0])
        chosen = top_group[self._rr_idx % len(top_group)]
        self._rr_idx = (self._rr_idx + 1) % 1_000_000
        return dict(chosen)

    def _earliest_cooldown_wait_unlocked(self, now: float) -> float | None:
        waits = []
        for k in self._cfg["keys"]:
            if not k.get("enabled") or not k.get("api_key"):
                continue
            h = self._health_for_unlocked(k["id"])
            if h.get("status") == "cooldown":
                left = float(h.get("cooldown_until") or 0.0) - now
                if left > 0:
                    waits.append(left)
        return min(waits) if waits else None

    def _record_failure(self, kid: str, kind: str, cooldown_sec: float, reason: str, switched: bool = False) -> None:
        with self._lock:
            h = self._health_for_unlocked(kid)
            h["requests"] += 1
            h["err_count"] += 1
            h["last_error"] = reason[:200]
            if switched:
                h["switches"] += 1
            if kind == "invalid":
                h["status"] = "invalid"
                h["cooldown_until"] = 0.0
            else:
                h["status"] = "cooldown"
                h["cooldown_until"] = time.time() + max(5.0, cooldown_sec)

    def _call_with_failover(
        self,
        system_prompt: str,
        history: list[dict],
        tool_defs: list[dict],
        deadline: float,
        stop_event: threading.Event,
    ) -> tuple[dict, str]:
        """Call LLM using key pool with instant failover across keys/providers."""
        errors: list[str] = []
        waited_once = False
        while True:
            if stop_event.is_set():
                raise InterruptedError("Остановлено пользователем или shutdown Роя")
            remaining = deadline - time.time()
            if remaining <= 2.0:
                raise TimeoutError("Истекло время ожидания ответа API")

            tried: set[str] = set()
            while True:
                if stop_event.is_set():
                    raise InterruptedError("Остановлено пользователем или shutdown Роя")
                now = time.time()
                with self._lock:
                    kcfg = self._pick_key_unlocked(now, tried)
                    req_timeout = min(float(self._cfg.get("request_timeout_sec") or 60), max(5.0, deadline - now))
                if kcfg is None:
                    break
                kid = kcfg["id"]
                tried.add(kid)
                for attempt in range(2):
                    t0 = time.time()
                    try:
                        out = self._call_fn(kcfg, system_prompt, history, tool_defs, req_timeout)
                        ms = int((time.time() - t0) * 1000)
                        with self._lock:
                            h = self._health_for_unlocked(kid)
                            h["status"] = "ok"
                            h["cooldown_until"] = 0.0
                            h["last_error"] = ""
                            h["last_ok_ts"] = time.time()
                            h["last_used_ts"] = time.time()
                            h["last_latency_ms"] = ms
                            h["requests"] += 1
                            h["ok_count"] += 1
                        return out, kcfg["label"]
                    except urllib.error.HTTPError as e:
                        body = e.read().decode("utf-8", "replace")
                        kind, cd, reason = _classify_error(e.code, body, e.headers)
                        errors.append(f"{kcfg['label']}: {reason}")
                        if kind == "transient" and attempt == 0 and (deadline - time.time()) > 8.0:
                            stop_event.wait(1.5)
                            continue
                        self._record_failure(kid, kind, cd, reason, switched=True)
                        break
                    except Exception as e:
                        kind, cd, reason = _classify_error(None, f"{type(e).__name__}: {e}")
                        errors.append(f"{kcfg['label']}: {reason}")
                        if kind == "transient" and attempt == 0 and (deadline - time.time()) > 8.0:
                            stop_event.wait(1.5)
                            continue
                        self._record_failure(kid, kind, cd, reason, switched=True)
                        break

            # All keys failed or are on cooldown
            with self._lock:
                wait_sec = self._earliest_cooldown_wait_unlocked(time.time())
            if not waited_once and wait_sec is not None and wait_sec <= 25.0 and (deadline - time.time()) > wait_sec + 5.0:
                waited_once = True
                stop_event.wait(wait_sec + 0.5)
                continue
            tail = " | ".join(errors[-4:]) or "Нет активных/доступных API ключей"
            raise RuntimeError(f"Все API ключи недоступны: {tail}")

    # ───────────────────────── Virtual Swarm Workers ─────────────────────────

    def sync_swarm_pool(self) -> None:
        if self._swarm is None or not hasattr(self._swarm, "api_sync_agents"):
            return
        with self._lock:
            active = bool(self._cfg["enabled"]) and self._usable_keys_count_unlocked() > 0
            size = int(self._cfg["pool_size"]) if active else 0
        registered = self._swarm.api_sync_agents(size, active, ready=False)
        with self._lock:
            for sid in list(self._workers.keys()):
                if sid not in registered:
                    w = self._workers.pop(sid)
                    w["alive"] = False
                    w["stop"].set()
                    w["wake"].set()
            for sid in registered:
                if sid not in self._workers:
                    w = {
                        "sid": sid,
                        "alive": True,
                        "busy": False,
                        "request_id": "",
                        "task": None,
                        "wake": threading.Event(),
                        "stop": threading.Event(),
                    }
                    t = threading.Thread(target=self._worker_loop, args=(w,), daemon=True, name=f"ncodex-{sid}")
                    w["thread"] = t
                    self._workers[sid] = w
                    t.start()
        # Mark the virtual agents dispatchable only after all workers exist.
        self._swarm.api_sync_agents(size, active, ready=True)

    def on_wake(self, sub_id: str, payload: dict) -> bool:
        with self._lock:
            w = self._workers.get(sub_id)
            if not w or not w.get("alive"):
                return False
            w["stop"].set()
            w["stop"] = threading.Event()
            w["task"] = {**payload, "_stop_event": w["stop"]}
            w["request_id"] = str(payload.get("request_id") or "")
            w["busy"] = True
            w["wake"].set()
            return True

    def on_stop(self, target_sid: str | None = None) -> None:
        with self._lock:
            for sid, w in self._workers.items():
                if target_sid is None or target_sid == sid:
                    w["stop"].set()
                    w["task"] = None
                    w["wake"].set()

    def _ro_tool_defs(self) -> list[dict]:
        if not self._get_tool_defs:
            return []
        out = []
        for td in self._get_tool_defs():
            name = str(td.get("name") or "")
            if name in READ_ONLY_TOOLS:
                out.append(td)
        return out

    def _exec_ro_tool(self, name: str, arguments: dict, sid: str = "") -> str:
        if name not in READ_ONLY_TOOLS:
            return f"REFUSED: инструмент '{name}' запрещен для API-субагента (режим STRICT READ-ONLY)."
        rt = self._get_runtime() if self._get_runtime else {}
        mcp = rt.get("mcp")
        if mcp is None:
            return "ERROR: MCP runtime не активен."
        try:
            ctx = {"ip": "api-subagent", "internal": True, "key": f"api-internal-{sid}"}
            if name == "swarm_read" and sid:
                arguments = {**arguments, "agent_id": sid}
            res = mcp.call_tool({"name": name, "arguments": arguments}, ctx)
            texts = [str(c.get("text") or "") for c in (res.get("content") or []) if c.get("type") == "text"]
            joined = "\n".join(texts).strip()
            if len(joined) > _DEFAULT_MAX_TOOL_CHARS:
                joined = joined[:_DEFAULT_MAX_TOOL_CHARS] + f"\n[... обрезано {len(joined)} символов ...]"
            return joined or "(пустой ответ)"
        except Exception as e:
            return f"ERROR ({name}): {type(e).__name__}: {e}"

    def _worker_loop(self, w: dict) -> None:
        sid = w["sid"]
        while w.get("alive"):
            w["wake"].wait(timeout=15.0)
            w["wake"].clear()
            if not w.get("alive"):
                break
            with self._lock:
                task = w.get("task")
                w["task"] = None
                if not task:
                    # A queued task may have been cancelled before it started.
                    w["busy"] = False
                    w["request_id"] = ""
            if not task:
                continue
            try:
                self._run_task({**w, "stop": task.get("_stop_event", w["stop"])}, task)
            except Exception as exc:
                # Result commit may fail temporarily; coordinator keeps the assigned request pending.
                self._log(f"API result commit failed for {task.get('request_id')}: {type(exc).__name__}")
            with self._lock:
                # Completion can synchronously dispatch the next request.
                # Its pending task owns busy/request_id, even if ID is reused.
                if w.get("task") is None:
                    w["busy"] = False
                    w["request_id"] = ""

    @staticmethod
    def _compact_history(history: list[dict], budget: int = 56000) -> list[dict]:
        """Preserve immutable instructions, recent tool-call pairs, and verbatim evidence excerpts."""
        if len(json.dumps(history, ensure_ascii=False).encode("utf-8")) <= budget:
            return history
        first = copy.deepcopy(history[0])
        groups: list[list[dict]] = []
        for item in history[1:]:
            if item.get("role") == "assistant" or not groups:
                groups.append([])
            groups[-1].append(item)
        recent = copy.deepcopy(groups[-2:])
        # Evidence is extracted, not invented. Pin short exact citation excerpts from older outputs.
        omitted = groups[:-2]
        excerpts = []
        seen = set()
        for group in omitted:
            for item in group:
                if item.get("role") != "tool":
                    continue
                raw = str(item.get("result", ""))
                digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
                if digest in seen:
                    continue
                seen.add(digest)
                lines = raw.splitlines()
                anchors = [line for line in lines if re.search(r'(?i)(?:\.[a-z0-9_]{1,10}[:(]\d+|\bline[s]?\s+\d+|\brevision\b|"path"|"lines")', line)]
                snippet = " ".join(anchors[:4])[:480] if anchors else raw[:240]
                excerpts.append(f"{item.get('name')} SHA256:{digest}: {snippet}")
        marker = "\n\n[Context compacted locally: earlier tool output pairs omitted. Below are verbatim excerpts, not conclusions; verify with a narrow read if needed.]"
        if excerpts:
            marker += "\n" + "\n".join(excerpts)[:6000]
        first["text"] = str(first.get("text","")) + marker
        # Keep complete calls and replies. Bound oversized results while retaining their beginning/evidence.
        for group in recent:
            for item in group:
                if item.get("role") == "tool":
                    raw = str(item.get("result",""))
                    if len(raw.encode("utf-8")) > 10000:
                        item["result"] = raw.encode("utf-8")[:9500].decode("utf-8","ignore") + "\n[Result clipped for context budget; retrieve exact range if needed.]"
        compact = [first] + [event for group in recent for event in group]
        while len(json.dumps(compact, ensure_ascii=False).encode("utf-8")) > budget and len(recent)>1:
            recent.pop(0)
            compact = [first] + [event for group in recent for event in group]
        if len(json.dumps(compact, ensure_ascii=False).encode("utf-8")) > budget:
            # Many tool calls in the latest group: keep the pair structure, shrink each response evenly.
            last = recent[-1] if recent else []
            tools = [event for event in last if event.get("role")=="tool"]
            for event in tools:
                raw = str(event.get("result",""))
                max_bytes = max(256, min(2000, (budget//2)//max(1,len(tools))))
                if len(raw.encode("utf-8"))>max_bytes:
                    event["result"] = raw.encode("utf-8")[:max_bytes].decode("utf-8","ignore") + "\n[clipped]"
            compact = [first] + last
        return compact

    def _run_task(self, w: dict, task: dict) -> None:
        sid = w["sid"]
        rid = str(task.get("request_id") or "")
        stop_ev: threading.Event = w["stop"]
        task_text = str(task.get("task") or "").strip()
        timeout_sec = max(30.0, min(float(task.get("timeout_sec") or 240.0), 600.0))
        deadline = time.time() + timeout_sec
        with self._lock:
            max_steps = int(self._cfg.get("max_steps") or 15)

        ro_defs = self._ro_tool_defs()
        system_prompt = (
            "You are a fast Read-Only API sub-agent inside Ncodex Swarm.\n"
            f"Your agent_id is '{sid}'. Your job is to research, read files, search code, "
            "and return a concise, fact-dense summary for the requester.\n"
            "Rules:\n"
            "- STRICT READ-ONLY: only call the provided read-only tools. Never try to modify files or run shell commands.\n"
            "- For cross-file tasks use smart_context(root, query) if available; translate prose to code-language keywords and verify cited lines.\n"
            "- Cite exact file paths and line numbers when reporting code findings.\n"
            "- When you have enough facts, answer directly with a crisp final summary (no fluff)."
        )
        inherited = {k: task.get(k) for k in ("parent_goal", "revision", "context_ref", "scope", "expected_result") if task.get(k)}
        context_suffix = "\nShared project context: " + json.dumps(inherited, ensure_ascii=False) if inherited else ""
        history: list[dict] = [{"role": "user", "text": f"Task ({rid}):\n{task_text}" + context_suffix}]
        last_label = ""
        final_summary = ""
        ok = False
        reason = "done"

        try:
            for step in range(1, max_steps + 1):
                if stop_ev.is_set():
                    raise InterruptedError("Задача отменена")
                if self._swarm and hasattr(self._swarm, "api_subagent_heartbeat"):
                    self._swarm.api_subagent_heartbeat(sid, f"API шаг {step}/{max_steps}")
                if time.time() >= deadline:
                    final_summary = "Deadline reached before a verified final answer."
                    reason = "timeout"
                    break
                compact = self._compact_history(history)
                if len(json.dumps(compact, ensure_ascii=False).encode("utf-8")) > 56000:
                    final_summary = "Context budget reached; original task and evidence retained, no verified final answer."
                    reason = "limit_reached"
                    break
                resp, used_lbl = self._call_with_failover(system_prompt, compact, ro_defs, deadline, stop_ev)
                if stop_ev.is_set():
                    raise InterruptedError("Task cancelled")
                if time.time() >= deadline:
                    final_summary = "Deadline reached before a verified final answer."
                    reason = "timeout"
                    break
                last_label = used_lbl
                txt = str(resp.get("text") or "").strip()
                tcs = resp.get("tool_calls") or []
                if not tcs:
                    final_summary = txt or "(API-субагент завершил работу без текста)"
                    ok = bool(txt)
                    reason = "done" if txt else "empty_result"
                    break
                if len(tcs) > 8:
                    final_summary = "Model requested more than 8 tool calls in a step; no verified final answer."
                    reason = "limit_reached"
                    break
                history.append({"role": "assistant", "text": txt, "tool_calls": tcs})
                for tc in tcs:
                    if stop_ev.is_set():
                        raise InterruptedError("Задача отменена")
                    tname = str(tc.get("name") or "")
                    targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                    if self._swarm and hasattr(self._swarm, "api_subagent_heartbeat"):
                        self._swarm.api_subagent_heartbeat(sid, f"{tname} ({step}/{max_steps})")
                    res_text = self._exec_ro_tool(tname, targs, sid)
                    history.append({
                        "role": "tool",
                        "call_id": str(tc.get("id") or "call"),
                        "name": tname,
                        "result": res_text,
                    })
            else:
                final_summary = f"Step limit ({max_steps}) reached before a verified final answer. Retrieve relevant evidence with a targeted read if needed."
                ok = False
                reason = "max_steps"
        except InterruptedError as e:
            final_summary = f"Прервано: {e}"
            ok = False
            reason = "cancelled"
        except Exception as e:
            final_summary = f"Ошибка API-субагента: {e}"
            ok = False
            lowered = str(e).lower()
            reason = "timeout" if ("timeout" in lowered or "timed out" in lowered) else (
                "rate_limit" if "429" in lowered or "rate limit" in lowered else "api_error")
            self._log(f"api_subagents[{sid}] {rid}: {e}")

        if last_label and ok:
            final_summary = f"[{last_label}] {final_summary}"
        if self._swarm and hasattr(self._swarm, "api_subagent_finish"):
            self._swarm.api_subagent_finish(sid, rid, final_summary, ok=ok, reason=reason)


API_SUBAGENTS = ApiSubagentManager()
