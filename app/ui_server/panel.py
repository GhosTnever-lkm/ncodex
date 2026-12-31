"""ncodex module: Local Web UI server, config validation, chat uploads & SSE stream."""
from __future__ import annotations

# ───────────────────────────── панель ncodex (локальный веб-интерфейс) ─────────────────────────────
# Отдельный порт только на 127.0.0.1: через туннель панель недоступна. Вход по ключу из
# STATE_DIR/ui_key (его знают только ncodex gui / ncodex info), дальше — cookie.
UI_HTML = SCRIPT_PATH.with_name("ncodex_ui.html")
RUNTIME: dict = {"mcp": None, "httpd": None, "ui": None, "tunnel": None, "foreground": False,
                 "use_tunnel": True, "prev_url": "", "port": 0, "ui_port": 0, "exit": None,
                 "stop": threading.Event(), "restart_pending": False}
RUNTIME_LOCK = threading.RLock()
TUNNEL_RESTART_LOCK = threading.Lock()
UI_STOP = threading.Event()
SECRET_KEYS = ("cloudflared_token", "ngrok_authtoken", "relay_secret", "ai_email_password")
TUNNEL_KEYS = {"tunnel", "tunnel_fallbacks", "cloudflared_protocol", "cloudflared_token", "ngrok_authtoken", "ngrok_domain",
               "public_url", "proxy", "relay_url", "relay_secret"}
RESTART_KEYS = {"port", "ui_port"}
MSG_TTL = 20 * 60          # недоставленное сообщение агенту «протухает» через 20 минут
_SVC = {"t": 0.0, "v": None}
_UI_CACHE = {"mtime": None, "data": b""}
_ASSET_CACHE: dict[str, tuple[tuple[int, int], bytes, bytes, str]] = {}
_ASSET_CACHE_LOCK = threading.Lock()


def _load_cached_asset(path: Path) -> tuple[bytes, bytes, str] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    sig = (st.st_mtime_ns, st.st_size)
    key = str(path)
    with _ASSET_CACHE_LOCK:
        hit = _ASSET_CACHE.get(key)
        if hit and hit[0] == sig:
            return hit[1], hit[2], hit[3]
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    gz = gzip.compress(raw, compresslevel=5) if len(raw) > 512 else b""
    etag = f'W/"{st.st_mtime_ns:x}-{st.st_size:x}"'
    with _ASSET_CACHE_LOCK:
        if len(_ASSET_CACHE) > 96:
            _ASSET_CACHE.clear()
        _ASSET_CACHE[key] = (sig, raw, gz, etag)
    return raw, gz, etag


def _etag_matches(header_val: str | None, etag: str) -> bool:
    if not header_val or not etag:
        return False
    norm = etag[2:] if etag.startswith("W/") else etag
    for part in header_val.split(","):
        tok = part.strip()
        if not tok:
            continue
        if tok == "*":
            return True
        if tok == etag or (tok[2:] if tok.startswith("W/") else tok) == norm:
            return True
    return False

UI_LOCKED_HTML = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>ncodex</title>
<style>body{font:15px/1.55 system-ui,sans-serif;max-width:560px;margin:64px auto;padding:0 18px;color:#37352f}
code{background:#f1f1ef;padding:2px 6px;border-radius:5px}
@media (prefers-color-scheme:dark){body{background:#191919;color:#e3e2e0}code{background:#2f2f2f}}</style>
</head><body><h2>панель ncodex</h2><p>сюда пускают только по ключу. открой панель командой
<code>ncodex gui</code> (окно ncodex) или <code>ncodex gui --browser</code>.</p></body></html>"""
UI_MISSING_HTML = """<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>ncodex</title></head>
<body style="font:15px system-ui;margin:48px"><h2>нет файла ncodex_ui.html</h2>
<p>он должен лежать рядом с ncodex.py. переустанови ncodex: <code>./install.sh</code></p></body></html>"""
FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14"
fill="#2f2f2f"/><path d="M17 22l11 10-11 10" fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round"
stroke-linejoin="round"/><path d="M33 44h15" stroke="#5eb0ef" stroke-width="5" stroke-linecap="round"/></svg>"""
UI_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
          "img-src 'self' data: blob:; media-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


class UIError(Exception):
    def __init__(self, message: str, code: int = 400, **extra):
        super().__init__(message)
        self.code, self.extra = code, extra


def ui_key() -> str:
    path = STATE_DIR / "ui_key"
    try:
        k = path.read_text(encoding="utf-8").strip()
        if len(k) >= 20:
            return k
    except OSError:
        pass
    k = secrets.token_urlsafe(24)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(k + "\n")
    return k


def ui_info() -> dict:
    """Где панель запущенного ncodex: {"port", "pid", ...} или {}."""
    try:
        d = json.loads((STATE_DIR / "ui.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def ui_url(port=None) -> str | None:
    port = port or ui_info().get("port")
    return f"http://127.0.0.1:{int(port)}/?key={ui_key()}" if port else None


def running_as_service() -> bool:
    if os.environ.get("NCODEX_SERVICE") == "1":
        return True
    if IS_WIN:
        return False
    try:
        return ("/" + UNIT) in Path("/proc/self/cgroup").read_text(encoding="utf-8")
    except OSError:
        return False


def service_info(fresh: bool = False) -> dict:
    if not fresh and _SVC["v"] and time.time() - _SVC["t"] < 5:
        return _SVC["v"]
    has = bool(shutil.which("systemctl"))
    enabled = active = False
    if IS_WIN:
        has, enabled = True, win_autostart_enabled()        # «systemd» здесь = автозапуск поддерживается
        try:
            active = bool(local_health(int(CFG.get("port") or 8765), 1).get("service"))
        except Exception:  # noqa: BLE001
            active = False
    elif has:
        enabled = systemctl("is-enabled", "--quiet", UNIT, quiet=True) == 0
        active = service_active()
    v = {"systemd": has, "enabled": enabled, "active": active, "this_is_service": running_as_service(),
         "gui_child": os.environ.get("NCODEX_GUI_CHILD") == "1"}
    _SVC.update(t=time.time(), v=v)
    return v


def _load_cfg_or_error() -> dict:
    try:
        return load_config()
    except SystemExit as e:
        raise UIError(str(e), 500)


# ── настройки из панели ──
def _v_bool(k, v):
    if isinstance(v, bool):
        return v
    raise UIError(f"{k}: нужно да или нет")


def _v_int(lo: int, hi: int):
    def f(k, v):
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise UIError(f"{k}: нужно целое число")
        if not lo <= n <= hi:
            raise UIError(f"{k}: можно от {lo} до {hi}")
        return n
    return f


def _v_enum(*opts):
    def f(k, v):
        if v not in opts:
            raise UIError(f"{k}: можно {', '.join(opts)}")
        return v
    return f


def _v_strlist(k, v):
    if isinstance(v, str):
        v = v.splitlines()
    if not isinstance(v, list):
        raise UIError(f"{k}: нужен список")
    out = []
    for x in v:
        x = str(x).strip()
        if x and x not in out:
            out.append(x[:1000])
    return out


def _v_roots(k, v):
    lst = _v_strlist(k, v)
    missing = [x for x in lst if not os.path.isdir(expand(x))]
    if missing:
        raise UIError("таких папок нет: " + ", ".join(missing))
    return lst


def _v_paths(k, v):
    lst = _v_strlist(k, v)
    missing = [x for x in lst if not os.path.exists(expand(x))]
    if missing:
        raise UIError("таких путей нет: " + ", ".join(missing))
    return lst


def _v_url(k, v):
    v = str(v or "").strip()
    if v and not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d+)?(/\S*)?", v):
        raise UIError(f"{k}: нужен адрес вида https://…")
    return v.rstrip("/") if k == "public_url" else v


def _v_relay_url(k, v):
    v = normalize_relay_url(str(v or ""))
    if not v:
        return ""
    m = re.fullmatch(r"(https?)://([a-z0-9.\-]+)(:\d+)?(/\S*)?", v)
    if not m:
        raise UIError("адрес своего сервера: нужен вида https://имя.onrender.com")
    if m.group(1) == "http" and m.group(2) not in ("127.0.0.1", "localhost"):
        raise UIError("адрес своего сервера должен начинаться с https://")
    return v


def _v_relay_secret(k, v):
    v = str(v or "").strip()
    if not re.fullmatch(r"[\x21-\x7e]{24,256}", v):
        raise UIError("секрет: от 24 символов, без пробелов и русских букв")
    return v


def _v_proxy(k, v):
    v = str(v or "").strip()
    if v.lower() in ("auto", "off", ""):
        return v.lower() or "auto"
    if not re.fullmatch(r"(socks5h?|http)://(\S+@)?[A-Za-z0-9.\-\[\]:]+:\d{1,5}/?", v):
        raise UIError("прокси: auto, off или адрес вида socks5://127.0.0.1:10808")
    return v


def _v_str(k, v):
    return str(v or "").strip()[:2000]


def _v_tunnel_fallbacks(k, v):
    allowed = {"relay", "ngrok", "cloudflared-token"}
    if not isinstance(v, list) or len(v) > 3 or any(not isinstance(x, str) or x not in allowed for x in v):
        raise UIError("tunnel_fallbacks must be an explicit list of configured stable providers: relay, ngrok, cloudflared-token")
    return list(dict.fromkeys(v))


CONFIG_FIELDS = {
    "roots": _v_roots, "readonly_paths": _v_paths, "sandbox_readable": _v_strlist, "read_only": _v_bool, "confirm_delete": _v_bool, "track_commands": _v_bool, "track_dirs": _v_strlist, "commands": _v_enum("sandbox", "full", "off"),
    "command_timeout": _v_int(1, 3600), "command_max_timeout": _v_int(5, 3600),
    "max_output_chars": _v_int(2000, 2_000_000), "compact_cmd_output": _v_bool, "blocked_paths": _v_strlist,
    "sandbox_writable": _v_strlist, "commands_use_proxy": _v_bool,
    "tunnel": _v_enum("cloudflared", "ngrok", "relay", "cloudflared-token", "none"),
    "tunnel_fallbacks": _v_tunnel_fallbacks,
    "relay_url": lambda k, v: _v_relay_url(k, v), "relay_secret": lambda k, v: _v_relay_secret(k, v),
    "cloudflared_protocol": _v_enum("http2", "quic", "auto"), "cloudflared_token": _v_str,
    "ngrok_authtoken": _v_str, "ngrok_domain": _v_str, "public_url": _v_url, "proxy": _v_proxy,
    "notify": _v_bool, "keep_changes_days": _v_int(0, 3650), "port": _v_int(1024, 65535),
    "ui_port": _v_int(0, 65535), "notion_url": _v_url, "gui_proxy": _v_proxy,
    "gui_close": _v_enum("ask", "stop", "background"),
    "screen": _v_enum("on", "off"), "screen_size": _v_enum(*SCREEN_SIZES), "screen_sound": _v_bool,
    "screen_images": _v_bool, "screen_browser": lambda k, v: _v_str(k, v) or "auto",
    "ai_email": _v_str, "ai_email_password": _v_str, "ai_email_enabled": _v_bool,
    "shell": _v_enum("auto", "powershell", "pwsh", "cmd", "bash"),
    "tool_profile": _v_enum("all", "code", "swarm", "desktop", "cad", "compact_code", "compact_swarm"),
    "win_overlay": _v_bool,
    "win_control_mode": _v_enum("control", "guide"),
    "win_mouse_speed": _v_enum("turbo", "fast", "normal", "smooth", "instant"),
    "win_takeover_guard": _v_bool,
    "win_overlay_idle_sec": _v_int(3, 120),
    "ui_lang": _v_enum("auto", "en", "ru", "uk", "de", "fr", "es", "pt-BR", "pl", "tr", "zh-CN", "ja", "ko"),
}


def ui_config(cfg: dict) -> dict:
    out = {k: v for k, v in cfg.items() if k not in SECRET_KEYS and k != "token"}
    for k in SECRET_KEYS:
        out["has_" + k] = bool(str(cfg.get(k) or "").strip())
    out["ngrok_authtoken_found"] = bool(detect_ngrok_authtoken())
    return out


def reload_runtime(cfg: dict, old: dict) -> None:
    global CFG, WS
    with CHANGE_LOCK:
        # Coordinate permission updates with the filesystem's commit checks.
        CFG = cfg
        WS = Workspace(cfg)
    _sync_win_overlay(cfg)
    access = ("commands", "roots", "readonly_paths", "blocked_paths", "sandbox_writable", "sandbox_readable",
              "read_only")
    if command_mode() == "sandbox" and (any(old.get(k) != cfg.get(k) for k in access) or not SANDBOX["ok"]):
        ok, why = check_sandbox()
        SANDBOX.update(ok=ok, why=why)
    mcp = RUNTIME.get("mcp")
    if mcp:
        mcp.refresh()


_CONFIG_UPDATE_LOCK = threading.RLock()


def apply_config(changes: dict) -> dict:
    with _CONFIG_UPDATE_LOCK:
        return _apply_config(changes)


def _apply_config(changes: dict) -> dict:
    if not isinstance(changes, dict):
        raise UIError("ожидался объект с настройками")
    clean, errors = {}, {}
    for k, v in changes.items():
        f = CONFIG_FIELDS.get(k)
        if not f:
            continue
        if k in SECRET_KEYS and (v is None or str(v).strip() == ""):
            continue  # пустое поле секрета = оставить как есть
        try:
            clean[k] = f(k, v)
        except UIError as e:
            errors[k] = str(e)
    for k in changes.get("clear_secrets") or []:
        if k in SECRET_KEYS:
            clean[k] = ""
    cfg = _load_cfg_or_error()
    merged = dict(cfg, **clean)
    if not any(os.path.isdir(expand(x)) for x in list(merged.get("roots") or [])
               + list(merged.get("readonly_paths") or [])):
        errors["roots"] = "открой ИИ-агенту хотя бы одну папку (на чтение и запись или только чтение)"
    if str(merged.get("tunnel")) == "relay":
        if not relay_base(merged) and "relay_url" not in errors:
            errors["relay_url"] = "впиши адрес своего сервера (из Render, вида https://имя.onrender.com)"
        if len(str(merged.get("relay_secret") or "")) < 24:
            clean["relay_secret"] = merged["relay_secret"] = new_relay_secret()
    try:
        if int(merged.get("command_timeout") or 45) > int(merged.get("command_max_timeout") or 90):
            errors["command_timeout"] = "таймаут по умолчанию больше максимального"
        if int(merged.get("ui_port") or 0) == int(merged.get("port") or 8765):
            errors["ui_port"] = "порт панели совпадает с портом сервера"
    except (TypeError, ValueError):
        pass
    if errors:
        raise UIError("проверь настройки: " + "; ".join(errors.values()), 400, errors=errors)
    changed = sorted(k for k, v in clean.items() if cfg.get(k) != v)
    if not changed:
        return {"ok": True, "changed": [], "restart_needed": False, "tunnel_restarted": False}
    guarded = bool(set(changed) & TUNNEL_KEYS)
    if guarded and not transport_switch_begin():
        raise UIError("Wait for active requests to finish before changing the tunnel", 409)
    handed_off = False
    restarted = False
    try:
        save_config(merged)
        reload_runtime(merged, CFG)
        tunnel_on = RUNTIME.get("use_tunnel") and "none" not in (
            str(cfg.get("tunnel") or "none"), str(merged.get("tunnel") or "none"))
        if (guarded and RUNTIME.get("httpd")
                and (tunnel_on or "public_url" in changed or "tunnel" in changed)):
            threading.Thread(target=restart_tunnel, kwargs={"guard_held": True},
                             daemon=True, name="tunnel-restart").start()
            handed_off = True
            restarted = True
    finally:
        if guarded and not handed_off:
            transport_switch_end()
    if set(changed) & RESTART_KEYS:
        RUNTIME["restart_pending"] = True
    log("настройки сохранены: " + ", ".join(changed))
    BUS.emit("config", {"changed": changed})
    screen_note = ""
    if screen_running():
        if not screen_enabled() or command_mode() == "off":
            threading.Thread(target=screen_stop, args=("выключен в настройках",), daemon=True).start()
        elif command_mode() == "sandbox" and not SCREEN.get("sandboxed"):
            # оконный менеджер и шина работали без песочницы — перезапустятся в ней при следующем запуске
            threading.Thread(target=screen_stop, args=("команды теперь в песочнице",), daemon=True).start()
            screen_note = "экран агента остановлен: он запустится заново уже в песочнице"
        elif "screen_size" in changed:
            screen_note = "новый размер экрана агента — после его перезапуска (вкладка «Экран»)"
    return {"ok": True, "changed": changed, "restart_needed": bool(set(changed) & RESTART_KEYS),
            "tunnel_restarted": restarted, "screen_note": screen_note,
            "tools_changed": bool(set(changed) & {"read_only", "commands", "screen"})}


def rotate_token() -> dict:
    cfg = _load_cfg_or_error()
    cfg["token"] = secrets.token_urlsafe(32)
    save_config(cfg)
    CFG["token"] = cfg["token"]
    log("токен сменён: старая ссылка больше не работает — обнови подключение в ИИ-клиенте")
    BUS.emit("config", {"changed": ["token"]})
    pub = STATE.get("public_url")
    return {"ok": True, "secret_url": secret_url(pub, cfg["token"]) if pub else None}


def ui_relay_info() -> dict:
    """Секрет, адрес и папка с файлами своего сервера — для карточки «Туннель» (только локальная панель)."""
    cfg = _load_cfg_or_error()
    sec = ensure_relay_secret(cfg)
    CFG["relay_secret"] = sec
    d = relay_files_dir()
    return {"ok": True, "secret": sec, "url": relay_base(cfg), "files": str(d), "files_ok": (d / "relay.py").is_file()}


def ui_relay_rotate() -> dict:
    with _CONFIG_UPDATE_LOCK:
        if not transport_switch_begin():
            raise UIError("Wait for active requests to finish before rotating relay credentials", 409)
        handed_off = False
        try:
            cfg = _load_cfg_or_error()
            cfg["relay_secret"] = new_relay_secret()
            save_config(cfg)
            CFG["relay_secret"] = cfg["relay_secret"]
            log("секрет своего сервера сменён — вставь новый в Render (Environment → RELAY_SECRET)")
            BUS.emit("config", {"changed": ["relay_secret"]})
            if STATE.get("tunnel") == "relay" and RUNTIME.get("httpd"):
                threading.Thread(target=restart_tunnel, kwargs={"guard_held": True},
                                 daemon=True, name="tunnel-restart").start()
                handed_off = True
            return {"ok": True, "secret": cfg["relay_secret"]}
        finally:
            if not handed_off:
                transport_switch_end()


def ui_relay_check(d: dict) -> dict:
    cfg = dict(_load_cfg_or_error())
    if str(d.get("url") or "").strip():
        cfg["relay_url"] = normalize_relay_url(str(d["url"]))
    if str(d.get("secret") or "").strip():
        cfg["relay_secret"] = str(d["secret"]).strip()
    r = relay_check(cfg, detect_proxy(cfg))
    return {"ok": True, "result": r, "lines": relay_check_text(r)}


def ui_relay_open() -> dict:
    d = relay_files_dir()
    if IS_WIN:
        return {"ok": d.is_dir() and win_open(str(d)), "path": str(d)}
    exe = shutil.which("xdg-open")
    if not exe or not d.is_dir():
        return {"ok": False, "path": str(d)}
    try:
        subprocess.Popen([exe, str(d)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **NEW_GROUP)
    except OSError:
        return {"ok": False, "path": str(d)}
    return {"ok": True, "path": str(d)}


# ── туннель, автозапуск, перезапуск ──
def start_tunnel() -> None:
    kind = str(CFG.get("tunnel") or "none").lower() if RUNTIME.get("use_tunnel") else "none"
    port = RUNTIME["port"]
    STATE.update(tunnel=kind, public_url=None, status="starting")
    BUS.emit("status", status_info())
    if kind != "none":
        callback=lambda url: announce(url,RUNTIME["foreground"],RUNTIME["prev_url"])
        policy=FailoverPolicy(kind,CFG)
        if len(policy.providers)>1:
            t=TunnelFailover(port,callback,kind,CFG)
        else:
            cls=RelayTunnel if kind=="relay" else Tunnel
            t=cls(port,callback)
        with RUNTIME_LOCK:
            RUNTIME["tunnel"] = t
        t.start()
    else:
        pub = str(CFG.get("public_url") or "").strip().rstrip("/")
        announce(pub or f"http://127.0.0.1:{port}", RUNTIME["foreground"], RUNTIME["prev_url"],
                 local_only=not pub)


def stop_tunnel() -> bool:
    with RUNTIME_LOCK:
        t=RUNTIME.get("tunnel")
    if t:
        stopped=t.stop()
        if t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=12)
        if t.is_alive() or stopped is False:
            log("Tunnel did not stop; no second provider will be started.")
            return False
    with RUNTIME_LOCK:
        if RUNTIME.get("tunnel") is t:
            RUNTIME["tunnel"]=None
    return True


def restart_tunnel(*, guard_held: bool = False) -> None:
    if not guard_held and not transport_switch_begin():
        log("Tunnel restart skipped: active MCP requests")
        return
    try:
        with TUNNEL_RESTART_LOCK:
            if STATE.get("public_url"):
                RUNTIME["prev_url"] = STATE["public_url"]
            log("переподключаю туннель…")
            stopped=stop_tunnel()
            if stopped and not RUNTIME["stop"].is_set():
                start_tunnel()
    finally:
        transport_switch_end()


def schedule_exit(action: str, delay: float = 0.7) -> None:
    def go():
        time.sleep(delay)
        RUNTIME["exit"] = action
        RUNTIME["stop"].set()
    threading.Thread(target=go, daemon=True).start()


def set_autostart(enable: bool) -> dict:
    if IS_WIN:
        _SVC["v"] = None
        try:
            win_set_autostart(enable)
        except OSError as e:
            raise UIError(f"не удалось изменить автозапуск в реестре: {e}", 500)
        handover = enable and not running_as_service() and bool(RUNTIME.get("httpd"))
        log("автозапуск включён" + (" — переезжаю в фоновый процесс" if handover else "") if enable
            else "автозапуск выключен (сейчас ncodex работает дальше)")
        if handover:
            schedule_exit("handover")
        return {"ok": True, "handover": handover}
    if not shutil.which("systemctl"):
        raise UIError("systemd не найден — автозапуск не настроить")
    _SVC["v"] = None
    if enable:
        up = unit_path()
        up.parent.mkdir(parents=True, exist_ok=True)
        up.write_text(unit_text(), encoding="utf-8")
        systemctl("daemon-reload", quiet=True)
        rc = systemctl("enable", UNIT, quiet=True)
        if rc != 0:
            raise UIError(f"systemctl --user enable {UNIT} не сработал (код {rc})", 500)
        handover = not running_as_service() and bool(RUNTIME.get("httpd"))
        log("автозапуск включён" + (" — переезжаю в фоновую службу systemd" if handover else ""))
        if handover:
            schedule_exit("handover")
        return {"ok": True, "handover": handover}
    rc = systemctl("disable", UNIT, quiet=True)
    if rc != 0:
        raise UIError(f"systemctl --user disable {UNIT} не сработал (код {rc})", 500)
    log("автозапуск выключен" + (" (сейчас ncodex работает дальше, до выхода из системы)"
                                 if running_as_service() else ""))
    return {"ok": True, "handover": False}


def ui_shutdown() -> dict:
    log("остановка по кнопке в панели")
    if running_as_service() and not IS_WIN:
        def go():
            time.sleep(0.7)
            subprocess.Popen(["systemctl", "--user", "stop", UNIT], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **NEW_GROUP)
        threading.Thread(target=go, daemon=True).start()
    else:
        schedule_exit("exit")
    return {"ok": True}


# ── прочее для панели ──
def ui_changes(limit: int = 150) -> list[dict]:
    out = []
    for e in reversed(load_journal()[-limit:]):
        items = [{"op": it.get("op"), "path": it.get("path") or it.get("dst"), "src": it.get("src"),
                  "new": it.get("op") == "write" and not it.get("backup")}
                 for it in (e.get("items") or [])[:40]]
        out.append({"id": e.get("id"), "time": e.get("time"), "tool": e.get("tool"),
                    "summary": e.get("summary"), "undone": bool(e.get("undone")), "items": items})
    return out


def _read_small(path: str | None, limit: int = 2_000_000):
    if not path:
        return ""
    try:
        if os.path.getsize(path) > limit:
            return None
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return ""
    if b"\0" in raw[:8192]:
        return None
    return raw.decode("utf-8", "replace")


def ui_change_detail(cid: str) -> dict:
    e = next((x for x in load_journal() if x.get("id") == cid), None)
    if not e:
        raise UIError("нет такого изменения", 404)
    items = []
    for it in (e.get("items") or [])[:30]:
        op = it.get("op")
        d = {"op": op, "path": it.get("path") or it.get("dst"), "src": it.get("src")}
        if op == "write":
            p = it.get("path") or ""
            old, new = _read_small(it.get("backup")), _read_small(p if os.path.isfile(p) else None)
            d["new_file"] = not it.get("backup")
            d["exists"] = os.path.exists(p)
            d["diff"] = ("(бинарный или очень большой файл — разницу не показываю)" if old is None or new is None
                         else make_diff(old, new, os.path.basename(p), max_lines=800))
        items.append(d)
    return {"id": cid, "time": e.get("time"), "tool": e.get("tool"), "summary": e.get("summary"),
            "undone": bool(e.get("undone")), "items": items}


def ui_detect() -> dict:
    found = detect_proxies()
    tun = detect_tun()
    dev = route_dev()
    res = {"tun": tun, "route": dev, "via_tun": bool(dev and dev in tun), "socks": found["socks"],
           "http": found["http"], "cloudflared": find_exe("cloudflared"), "ngrok": find_exe("ngrok"),
           "ngrok_token": bool(CFG.get("ngrok_authtoken") or detect_ngrok_authtoken()),
           "bwrap": bool(shutil.which("bwrap")), "sandbox": dict(SANDBOX)}

    def edge():
        res["cf_edge"] = tls_probe("region1.v2.argotunnel.com", 7844, "h2.cftunnel.com", timeout=6)

    def api():
        try:
            https_request("https://api.trycloudflare.com/", None, 7)
            res["cf_api"] = None
        except Exception as e:  # noqa: BLE001
            res["cf_api"] = str(e) or type(e).__name__

    ts = [threading.Thread(target=f, daemon=True) for f in (edge, api)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(12)
    res.setdefault("cf_edge", "timeout")
    res.setdefault("cf_api", "timeout")
    return res


def run_doctor_text() -> str:
    try:
        r = subprocess.run([sys.executable, str(SCRIPT_PATH), "doctor"], capture_output=True, text=True,
                           timeout=180, env=dict(os.environ, PYTHONUNBUFFERED="1"), stdin=subprocess.DEVNULL)
        return ((r.stdout or "") + (r.stderr or "")).strip() or "(пусто)"
    except subprocess.TimeoutExpired:
        return "диагностика не уложилась в 3 минуты"
    except OSError as e:
        return f"не удалось запустить диагностику: {e}"


_WIN_PICK = r"""
Add-Type -AssemblyName System.Windows.Forms
$d = New-Object System.Windows.Forms.FolderBrowserDialog
$d.Description = $env:NCODEX_TITLE
$d.SelectedPath = $env:NCODEX_START
$d.ShowNewFolderButton = $true
$f = New-Object System.Windows.Forms.Form
$f.TopMost = $true
if ($d.ShowDialog($f) -eq [System.Windows.Forms.DialogResult]::OK) {
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  [Console]::Out.Write($d.SelectedPath)
}
"""


def pick_folder(start: str) -> str | None:
    start = expand(start or "~")
    if not os.path.isdir(start):
        start = str(HOME)
    if IS_WIN:
        try:
            r = win_ps(_WIN_PICK, {"NCODEX_TITLE": "Папка для ИИ-агента", "NCODEX_START": start},
                       timeout=900, sta=True)
        except (OSError, subprocess.SubprocessError) as e:
            raise UIError(f"окно выбора папки не открылось: {e} — впиши путь вручную")
        out = r.stdout.decode("utf-8", "replace").strip()
        return out or None
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise UIError("у ncodex нет доступа к экрану — впиши путь вручную")
    title = "Папка для ИИ-агента"
    slash = start.rstrip("/") + "/"
    for argv in (["kdialog", "--title", title, "--getexistingdirectory", start],
                 ["zenity", "--file-selection", "--directory", f"--title={title}", f"--filename={slash}"],
                 ["qarma", "--file-selection", "--directory", f"--title={title}", f"--filename={slash}"],
                 ["yad", "--file", "--directory", f"--title={title}", f"--filename={slash}"]):
        if not shutil.which(argv[0]):
            continue
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=900, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as e:
            raise UIError(f"{argv[0]}: {e}")
        out = r.stdout.strip().splitlines()
        return out[-1].strip() if r.returncode == 0 and out else None
    raise UIError("нет kdialog/zenity — впиши путь вручную (или sudo pacman -S kdialog)")


def ui_state() -> dict:
    cfg = _load_cfg_or_error()
    token = current_token()
    pub = STATE.get("public_url")
    if not pub and STATE.get("tunnel") == "relay" and relay_base(cfg):
        pub = relay_base(cfg)                   # адрес своего сервера постоянный, известен заранее
    port = RUNTIME.get("port") or int(cfg.get("port") or 8765)
    local_only = STATE.get("tunnel") == "none" and not str(cfg.get("public_url") or "").strip()
    with ACT_LOCK:
        _expire_messages()
        sessions = [dict(s) for s in SESSIONS.values()]
        calls = [dict(c) for c in CALLS]
        msgs = [dict(m) for m in MESSAGES]
        stats = activity_stats()
    with JOBS_LOCK:
        jobs = [j.info() for j in JOBS.values()]
    mcp = RUNTIME.get("mcp")
    return {
        "app": APP, "version": VERSION, "boot": BUS.boot, "seq": BUS.seq, "pid": os.getpid(),
        "host": socket.gethostname(), "user": getpass.getuser(), "os": read_os_release(),
        **status_info(), "local_only": local_only,
        "mcp_url": mcp_url(pub) if pub and not local_only else None,
        "secret_url": secret_url(pub, token) if pub and token and not local_only else None,
        "token": token, "local_mcp": f"http://127.0.0.1:{port}/mcp",
        "service": service_info(), "sandbox": dict(SANDBOX), "command_mode": command_mode(),
        "is_windows": IS_WIN, "shell": win_shell_name() if IS_WIN else "",
        "roots": list(WS.roots) if WS else [], "config": ui_config(cfg), "config_path": str(CONFIG_PATH),
        "default_blocked": list(DEFAULT_BLOCKED),
        "state_dir": str(STATE_DIR), "home": str(HOME), "restart_pending": bool(RUNTIME.get("restart_pending")),
        "paused": bool(RUNTIME.get("paused")),
        "tools": [t["name"] for t in (mcp.tools if mcp else [])],
        "tool_profiles": tool_profiles_meta(),
        "tool_titles": {t["name"]: (t.get("title") or (t.get("annotations") or {}).get("title") or t["name"]) for t in tool_defs(include_all=True)},
        "sessions": sessions, "calls": calls, "messages": msgs, "logs": list(LOG_RING)[-500:],
        "activity_stats": stats,
        "changes": ui_changes(), "jobs": jobs, "msg_ttl": MSG_TTL, "chat_gap": CHAT_GAP,
        "screen": screen_status(), "screen_pkgs": SCREEN_PKGS, "screen_sizes": list(SCREEN_SIZES),
        "overlay_status": (_WIN.get_overlay().status() if (_WIN and hasattr(_WIN, "get_overlay") and _WIN.get_overlay()) else None),
        "mcp_hub": MCP_HUB.ui_list(CONFIG_DIR),
        "swarm": SWARM.snapshot(),
    }


def _expire_messages() -> None:
    now = time.time()
    snaps = []
    with ACT_LOCK:
        for m in MESSAGES:
            if m["from"] == "user" and m["status"] == "queued" and now - m["time"] > MSG_TTL:
                m["status"] = "expired"
                m["rev"] = int(m.get("rev",0)) + 1
                snaps.append(dict(m))
    for s in snaps:
        BUS.emit("message", s)


CHAT_UPLOAD_MAX_BYTES = 100 * 1024 * 1024  # 100 МБ на один файл


def _chat_upload_dir() -> Path:
    d = STATE_DIR / "chat_uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _classify_mime(mime: str, suffix: str) -> str:
    m = (mime or "").lower()
    s = (suffix or "").lower()
    if m.startswith("image/") or s in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico"):
        return "image"
    if m.startswith("video/") or s in (".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"):
        return "video"
    if m.startswith("audio/") or s in (".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac"):
        return "audio"
    return "file"


def _guess_chat_mime(path: Path, hint: str = "") -> str:
    import mimetypes
    h = str(hint or "").split(";")[0].strip().lower()
    if h and "/" in h and h != "application/octet-stream":
        return h
    g, _ = mimetypes.guess_type(str(path))
    if g:
        return g
    ext_map = {".webp": "image/webp", ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
               ".mkv": "video/x-matroska", ".m4a": "audio/mp4", ".ogg": "audio/ogg"}
    return ext_map.get(path.suffix.lower(), "application/octet-stream")


def _safe_chat_filename(raw_name: str) -> str:
    base = Path(str(raw_name or "file").replace("\\", "/")).name.strip() or "file"
    stem = re.sub(r"[^0-9A-Za-zА-Яа-яЁё._\- ]+", "_", Path(base).stem).strip(" .") or "file"
    ext = re.sub(r"[^0-9A-Za-z.]+", "", Path(base).suffix)[:16]
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    rnd = secrets.token_hex(3)
    return f"{ts}_{rnd}_{stem[:60]}{ext}"


def _ui_revoke_message(d: dict) -> dict:
    mid = d.get("id")
    if type(mid) is not int or mid <= 0 or d.get("boot") != BUS.boot:
        raise UIError("Invalid or stale message reference", 409)
    m = revoke_message(mid, d["boot"])
    if m is None:
        raise UIError("User message not found", 404)
    return {"ok": True, "message": m}


def _ui_message(d: dict) -> dict:
    text = str(d.get("text") or "").strip()
    raw_atts = d.get("attachments") or []
    if not isinstance(raw_atts, list):
        raise UIError("неверный формат вложений")
    atts: list[dict] = []
    if raw_atts:
        base_dir = _chat_upload_dir().resolve()
        for item in raw_atts[:12]:
            if not isinstance(item, dict):
                continue
            fid = Path(str(item.get("id") or "")).name
            if not fid:
                continue
            fp = (base_dir / fid).resolve()
            if fp.parent != base_dir or not fp.is_file():
                continue
            mime = _guess_chat_mime(fp, str(item.get("mime") or ""))
            orig = str(item.get("name") or fid).strip()[:180] or fid
            atts.append({
                "id": fid,
                "name": orig,
                "mime": mime,
                "kind": _classify_mime(mime, fp.suffix),
                "size": fp.stat().st_size,
                "path": str(fp),
                "url": "/api/chat/file?id=" + urllib.parse.quote(fid, safe=""),
            })
    if not text and not atts:
        raise UIError("пустое сообщение")
    if len(text) > 8000:
        raise UIError("слишком длинно (до 8000 символов)")
    target = d.get("target") or None
    if target is not None and (not isinstance(target, str) or len(target) > 200):
        raise UIError("неверный адресат")
    m = post_message("user", text, target, attachments=atts)
    # Only a wake marker is duplicated: authoritative text stays in MESSAGES.
    # Checking under the Swarm lock handles revoke-before-notify without inversion.
    def still_live():
        with ACT_LOCK:
            return any(x["id"] == m["id"] and x["status"] not in ("revoked","cancelled","expired") for x in MESSAGES)
    SWARM.notify_user_message(target, m["id"], still_live)
    log(f"сообщение для ИИ-агента ждёт (вложений: {len(atts)})")
    return {"ok": True, "message": dict(m)}


def _ui_undo(d: dict) -> dict:
    cid = str(d.get("id") or "").strip() or None
    try:
        result = undo_change(cid, bool(d.get("force")))
        status = getattr(result, "status", {})
        return {"ok": status.get("ok", True), "text": str(result), "status": status}
    except ToolError as e:
        conflict = "force=true" in str(e)
        raise UIError(str(e), 409 if conflict else 400, conflict=conflict)


def _ui_job_kill(d: dict) -> dict:
    with JOBS_LOCK:
        job = JOBS.get(str(d.get("id") or ""))
    if not job:
        raise UIError("нет такой задачи", 404)
    job.stop()
    return {"ok": True, "job": job.info()}


# ── экран агента в панели: живая картинка, управление, окна ──
def ui_screen_info() -> dict:
    st = screen_status()
    wins: list[dict] = []
    if st["running"]:
        try:
            with _XUse("view", timeout=10) as x:
                found, active = screen_windows(x)
            wins = [dict(w, id=f"0x{w['id']:x}", active=w["id"] == active) for w in found
                    if w["type"] not in ("desktop", "dock")]
        except ToolError:
            pass
    return {"ok": True, "screen": st, "windows": wins}


def ui_screen_frame(since: str) -> tuple[int, bytes, dict]:
    """Кадр для панели: PNG (быстрое сжатие) или 204, если с прошлого кадра ничего не изменилось."""
    if not screen_running():
        return 204, b"", {"X-Screen": "off"}
    try:
        fr = screen_grab()
    except ToolError:
        return 204, b"", {"X-Screen": "off"}
    fid = f"{fr['crc']:x}-{fr['mouse'][0]}-{fr['mouse'][1]}"
    if fid == since:
        return 204, b"", {"X-Frame-Id": fid}
    return 200, screen_png(fr, level=1, limit=1 << 30), {"X-Frame-Id": fid, "X-Screen-Size": f"{fr['W']}x{fr['H']}"}


def _ui_screen_start(d: dict) -> dict:
    if command_mode() == "off":
        raise UIError("экрану агента нужны команды терминала — включи их в настройках")
    if not screen_enabled():
        raise UIError("экран агента выключен в настройках")
    try:
        if d.get("restart"):
            screen_restart()
        screen_ensure()
    except ToolError as e:
        raise UIError(str(e))
    return ui_screen_info()


def _ui_screen_stop(d: dict) -> dict:
    screen_stop("остановлен в панели")
    return {"ok": True, "screen": screen_status(), "windows": []}


def _ui_screen_control(d: dict) -> dict:
    on = bool(d.get("on"))
    if on and not screen_running():
        raise UIError("экран агента не запущен")
    was = bool(SCREEN.get("user"))
    SCREEN["user"] = time.time() if on else 0.0
    if on != was:
        log("управление экраном агента у тебя — ИИ-агент ждёт" if on else "управление экраном агента вернулось к ИИ-агенту")
    BUS.emit("screen", screen_status())
    return {"ok": True, "screen": screen_status()}


def _ui_screen_input(d: dict) -> dict:
    if not screen_running():
        raise UIError("экран агента не запущен")
    if not SCREEN.get("user"):
        raise UIError("сначала нажми «Взять управление»", 409)
    SCREEN["user"] = time.time()
    kind = str(d.get("type") or "")
    try:
        with _XUse("user", timeout=5) as x:
            px = max(0, min(x.width - 1, int(float(d.get("x") or 0))))
            py = max(0, min(x.height - 1, int(float(d.get("y") or 0))))
            if kind == "move":
                x.run([x.fake(6, 0, px, py)])
            elif kind in ("down", "up"):
                b = int(d.get("button") or 1)
                if b not in (1, 2, 3, 8, 9):
                    raise UIError("неизвестная кнопка мыши")
                x.run([x.fake(6, 0, px, py), x.fake(4 if kind == "down" else 5, b)])
            elif kind == "wheel":
                dy, dx = float(d.get("dy") or 0), float(d.get("dx") or 0)
                if abs(dy) >= abs(dx) and dy:
                    x_scroll(x, px, py, "down" if dy > 0 else "up", max(1, min(10, int(abs(dy)))))
                elif dx:
                    x_scroll(x, px, py, "right" if dx > 0 else "left", max(1, min(10, int(abs(dx)))))
            elif kind == "key":
                x_combo(x, str(d.get("combo") or ""))
            elif kind == "text":
                text = str(d.get("text") or "")[:2000]
                if text:
                    x_type(x, text, 2)
            else:
                raise UIError("неизвестное действие")
    except ToolError as e:
        raise UIError(str(e))
    return {"ok": True}


def _ui_screen_open(d: dict) -> dict:
    url = str(d.get("url") or "").strip()
    if not url:
        raise UIError("впиши адрес страницы")
    if not re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I):
        url = "https://" + url
    try:
        screen_ensure()
        bw = _agent_browser_window()
        if bw:
            browser_navigate(bw, url, bool(d.get("new_tab")))
            log(f"панель: открываю {url} в браузере агента")
            return {"ok": True}
        with _XUse("view") as x:
            before = {w["id"] for w in screen_windows(x)[0]}
        job = _screen_new_job(screen_browser_command(url), WS.resolve(None))
    except ToolError as e:
        raise UIError(str(e))
    threading.Thread(target=_watch_browser, args=(job, before), daemon=True).start()
    log(f"панель: открываю {url} на экране агента")
    return {"ok": True, "job": job.info()}


def _ui_screen_window(d: dict) -> dict:
    fn = {"focus": win_focus, "close": win_close, "maximize": win_maximize}.get(str(d.get("op") or ""))
    if not fn:
        raise UIError("неизвестное действие с окном")
    try:
        wid = int(str(d.get("id") or ""), 0)
    except ValueError:
        raise UIError("неверный id окна")
    try:
        with _XUse("user", timeout=5) as x:
            fn(x, wid)
    except ToolError as e:
        raise UIError(str(e))
    time.sleep(0.3)
    return ui_screen_info()


def _ui_feed_clear(d: dict) -> dict:
    with ACT_LOCK:
        CALLS.clear()
        fresh = time.time() - MSG_TTL
        keep = [m for m in MESSAGES if m["from"] == "user" and m.get("time", 0) >= fresh
                and m["status"] not in ("cancelled", "expired", "revoked")
                and (not m.get("target") or m["target"] not in (m.get("acked_by") or []))]
        MESSAGES.clear()
        MESSAGES.extend(keep)
    BUS.emit("feed", {"cleared": True})
    return {"ok": True}


def _ui_tunnel_restart(d: dict) -> dict:
    if not RUNTIME.get("httpd"):
        raise UIError("сервер не запущен")
    if not transport_switch_begin():
        raise UIError("Wait for active requests to finish before restarting the tunnel", 409)
    try:
        threading.Thread(target=restart_tunnel, kwargs={"guard_held": True},
                         daemon=True, name="tunnel-restart").start()
    except BaseException:
        transport_switch_end()
        raise
    return {"ok": True}


def _ui_restart(d: dict) -> dict:
    log("перезапуск по кнопке в панели")
    schedule_exit("restart")
    return {"ok": True}


def _ui_undo_all(d: dict) -> dict:
    try:
        if d.get("preview"):
            return {"ok": True, **undo_all_preview(d.get("since"))}
        result = undo_all(d.get("since"), bool(d.get("force")))
        text = str(result)
        status = getattr(result, "status", {})
        return {"ok": status.get("ok", True), "text": text, "status": status,
                "skipped": text.count("\nSKIPPED ")}
    except ToolError as e:
        raise UIError(str(e), 400)


def _ui_hub_toggle(d: dict) -> dict:
    try:
        return MCP_HUB.ui_toggle(CONFIG_DIR, str(d.get("id") or ""), bool(d.get("enabled")))
    except Exception as e:
        raise UIError(str(e), 400)


def _ui_hub_restart(d: dict) -> dict:
    try:
        return MCP_HUB.ui_restart(CONFIG_DIR, str(d.get("id") or "").strip() or None)
    except Exception as e:
        raise UIError(str(e), 400)


def _ui_hub_env(d: dict) -> dict:
    try:
        return MCP_HUB.ui_set_env(CONFIG_DIR, str(d.get("id") or ""), str(d.get("key") or ""), str(d.get("value") or ""))
    except Exception as e:
        raise UIError(str(e), 400)


def _ui_pause(d: dict) -> dict:
    paused = bool(d.get("paused")) if "paused" in d else (not bool(RUNTIME.get("paused")))
    RUNTIME["paused"] = paused
    killed = []
    if paused and d.get("kill_jobs", True):
        with JOBS_LOCK:
            running = [j for j in JOBS.values() if j.poll() is None]
        for j in running:
            try:
                j.stop()
                killed.append(j.id)
            except Exception:
                pass
    log("ncodex поставлен на ПАУЗУ" + (f" (остановлено задач: {len(killed)})" if killed else "") if paused else "ncodex снят с паузы")
    tray = RUNTIME.get("tray")
    if tray is not None:
        try:
            tray.update_tooltip("ncodex — ПАУЗА (ИИ остановлен)" if paused else "ncodex — на связи")
        except Exception:
            pass
    BUS.emit("pause", {"paused": paused, "killed": killed})
    return {"ok": True, "paused": paused, "killed": killed}


def _sculta_preview_dir() -> Path:
    p = getattr(SCULTA, "_PREVIEW_DIR", STATE_DIR / "sculta_previews")
    p.mkdir(parents=True, exist_ok=True)
    return p


def _ui_sculta_previews() -> dict:
    base = _sculta_preview_dir()
    exts = {".png", ".glb", ".step", ".stp", ".stl", ".3mf", ".obj", ".svg"}
    items = []
    try:
        for fp in base.rglob("*"):
            if not fp.is_file():
                continue
            ext = fp.suffix.lower()
            if ext not in exts:
                continue
            try:
                rel = fp.relative_to(base).as_posix()
                st = fp.stat()
            except OSError:
                continue
            items.append({
                "rel": rel,
                "name": fp.name,
                "ext": ext.lstrip("."),
                "bytes": st.st_size,
                "mtime": st.st_mtime,
                "is_image": ext in (".png", ".svg"),
            })
    except OSError:
        pass
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {"ok": True, "dir": str(base), "items": items[:60]}


def _ui_sculta_open_dir(_d: dict) -> dict:
    base = _sculta_preview_dir()
    try:
        if IS_WIN:
            os.startfile(str(base))
        elif shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", str(base)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "dir": str(base)}
    except Exception as e:
        raise UIError(f"Не удалось открыть папку: {e}", 500)


def _ui_win_overlay_demo(_d: dict) -> dict:
    if not _WIN or not hasattr(_WIN, "get_overlay") or _WIN.get_overlay() is None:
        raise UIError("Визуальный оверлей доступен только на Windows", 400)
    if not CFG.get("win_overlay", True):
        raise UIError("Сначала включи «Визуальный оверлей» и нажми «Сохранить».", 400)
    _sync_win_overlay()
    started = _WIN.get_overlay().run_demo_async()
    return {"ok": True, "started": started, "status": _WIN.get_overlay().status()}


def _ui_win_overlay_clear(_d: dict) -> dict:
    if not _WIN or not hasattr(_WIN, "get_overlay") or _WIN.get_overlay() is None:
        return {"ok": True}
    _WIN.get_overlay().clear_all()
    return {"ok": True, "status": _WIN.get_overlay().status()}


def _ui_win_overlay_status(_d: dict) -> dict:
    if not _WIN or not hasattr(_WIN, "get_overlay") or _WIN.get_overlay() is None:
        return {"ok": False, "status": None}
    return {"ok": True, "status": _WIN.get_overlay().status(request_stats=True)}


def _ui_win_overlay_abort(_d: dict) -> dict:
    if not _WIN or not hasattr(_WIN, "get_overlay") or _WIN.get_overlay() is None:
        return {"ok": False}
    _WIN.get_overlay().trigger_abort("кнопка Стоп в панели")
    return {"ok": True, "status": _WIN.get_overlay().status()}


UI_POST = {
    "/api/message": _ui_message,
    "/api/message/cancel": lambda d: {"ok": cancel_message(int(d.get("id") or 0))},
    "/api/message/revoke": _ui_revoke_message,
    "/api/config": lambda d: apply_config(d.get("changes") if isinstance(d.get("changes"), dict) else d),
    "/api/pause": _ui_pause,
    "/api/sculta/open_dir": _ui_sculta_open_dir,
    "/api/hub/list": lambda d: {"ok": True, **MCP_HUB.ui_list(CONFIG_DIR)},
    "/api/hub/toggle": _ui_hub_toggle,
    "/api/hub/restart": _ui_hub_restart,
    "/api/hub/env": _ui_hub_env,
    "/api/swarm/toggle": lambda d: SWARM.ui_toggle(d.get("enabled") if "enabled" in d else None, d.get("goal")),
    "/api/swarm/goal": lambda d: SWARM.ui_set_goal(str(d.get("goal") or "")),
    "/api/swarm/task": lambda d: SWARM.ui_task(
        str(d.get("op") or "add"), str(d.get("title") or ""), str(d.get("task_id") or ""), str(d.get("details") or ""),
        str(d.get("priority") or "normal"), d.get("depends_on"), str(d.get("acceptance") or ""),
        str(d.get("check_cmd") or ""), str(d.get("check_cwd") or ""),
    ),
    "/api/swarm/decision": lambda d: SWARM.ui_decision(str(d.get("op") or "add"), str(d.get("text") or ""), str(d.get("decision_id") or "")),
    "/api/swarm/unlock": lambda d: SWARM.ui_unlock(d.get("path") or None),
    "/api/swarm/say": lambda d: SWARM.ui_user_say(str(d.get("text") or ""), d.get("to") if isinstance(d.get("to"), list) else str(d.get("to") or "all"), str(d.get("from_id") or "user")),
    "/api/swarm/leader": lambda d: SWARM.ui_set_leader(str(d.get("sid") or "")),
    "/api/swarm/dismiss": lambda d: SWARM.ui_dismiss(str(d.get("sid") or ""), str(d.get("reason") or "Остановлен пользователем")),
    "/api/swarm/subagent_release": lambda d: SWARM.ui_subagent_release(str(d.get("sid") or ""), str(d.get("reason") or "Возвращён в столбик пользователем")),
    "/api/swarm/rename": lambda d: SWARM.ui_rename(str(d.get("sid") or ""), str(d.get("name") or "")),
    "/api/swarm/shutdown": lambda d: SWARM.ui_shutdown(str(d.get("reason") or "Остановлено человеком")),
    "/api/swarm/reset": lambda d: SWARM.ui_reset(),
    "/api/swarm/autopilot": lambda d: SWARM.ui_autopilot(d.get("enabled") if "enabled" in d else None),
    "/api/swarm/copy_autopilot_key": lambda d: {"ok": True, "copied": copy_to_clipboard(ui_key()), "key": ui_key()},
    "/api/subagents/config": lambda d: API_SUBAGENTS.update_config(d.get("changes") if isinstance(d.get("changes"), dict) else d),
    "/api/subagents/keys/add": lambda d: API_SUBAGENTS.add_keys(d),
    "/api/subagents/keys/update": lambda d: API_SUBAGENTS.update_key(d),
    "/api/subagents/keys/delete": lambda d: API_SUBAGENTS.delete_key(str(d.get("id") or "")),
    "/api/subagents/keys/reset_cooldown": lambda d: API_SUBAGENTS.reset_cooldown(d.get("id") or None),
    "/api/subagents/keys/test": lambda d: API_SUBAGENTS.test_key(str(d.get("id") or "")),
    "/api/subagents/models": lambda d: API_SUBAGENTS.list_models(d),
    "/api/token/rotate": lambda d: rotate_token(),
    "/api/relay": lambda d: ui_relay_info(),
    "/api/relay/rotate": lambda d: ui_relay_rotate(),
    "/api/relay/check": ui_relay_check,
    "/api/relay/open": lambda d: ui_relay_open(),
    "/api/undo": _ui_undo,
    "/api/undo_all": _ui_undo_all,
    "/api/job/kill": _ui_job_kill,
    "/api/tunnel/restart": _ui_tunnel_restart,
    "/api/autostart": lambda d: set_autostart(bool(d.get("enable"))),
    "/api/doctor": lambda d: {"ok": True, "text": run_doctor_text()},
    "/api/restart": _ui_restart,
    "/api/shutdown": lambda d: ui_shutdown(),
    "/api/pick-folder": lambda d: {"ok": True, "path": pick_folder(str(d.get("start") or "~"))},
    "/api/copy": lambda d: {"ok": copy_to_clipboard(str(d.get("text") or ""))},
    "/api/feed/clear": _ui_feed_clear,
    "/api/screen/start": _ui_screen_start,
    "/api/screen/stop": _ui_screen_stop,
    "/api/screen/control": _ui_screen_control,
    "/api/screen/input": _ui_screen_input,
    "/api/screen/open": _ui_screen_open,
    "/api/screen/window": _ui_screen_window,
    "/api/win_overlay/demo": _ui_win_overlay_demo,
    "/api/win_overlay/clear": _ui_win_overlay_clear,
    "/api/win_overlay/status": _ui_win_overlay_status,
    "/api/win_overlay/abort": _ui_win_overlay_abort,
}


class UIServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return
        log(f"ошибка панели: {exc!r}")


class UIHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"ncodex-ui/{VERSION}"
    sys_version = ""
    timeout = 300

    def log_message(self, fmt, *args):
        return

    def _port(self) -> int:
        return self.server.server_address[1]

    def _host_ok(self) -> bool:  # защита от DNS rebinding
        host = (self.headers.get("Host") or "").strip().lower()
        p = self._port()
        return host in (f"127.0.0.1:{p}", f"localhost:{p}", f"[::1]:{p}")

    def _cookie(self) -> str:
        return f"ncodex_ui_{self._port()}"

    def _authed(self) -> bool:
        good = ui_key().encode()
        cands = []
        if self.headers.get("X-Ncodex-Key"):
            cands.append(self.headers["X-Ncodex-Key"].strip())
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == self._cookie():
                cands.append(v.strip())
        return any(hmac.compare_digest(c.encode("utf-8", "replace"), good) for c in cands)

    def _send(self, code: int, body=b"", ctype: str = "application/json; charset=utf-8",
              headers: dict | None = None, gz_body: bytes | None = None) -> None:
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        hdrs = dict(headers or {})
        compressible = (
            code == 200
            and len(body) > 512
            and "Content-Encoding" not in hdrs
            and ctype.startswith(("text/", "application/javascript", "application/json", "image/svg"))
        )
        if compressible:
            hdrs.setdefault("Vary", "Accept-Encoding")
            if "gzip" in (self.headers.get("Accept-Encoding") or "").lower():
                compressed = gz_body if gz_body else gzip.compress(body, compresslevel=5)
                if compressed and len(compressed) < len(body):
                    body = compressed
                    hdrs["Content-Encoding"] = "gzip"
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if "Cache-Control" not in hdrs:
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in hdrs.items():
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _discard(self) -> None:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if 0 < n <= 4_000_000:
            self.rfile.read(n)
        elif n:
            self.close_connection = True

    def _json_body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise UIError("bad Content-Length")
        if n > 4_000_000:
            self.close_connection = True
            raise UIError("слишком большой запрос", 413)
        raw = self.rfile.read(n) if n > 0 else b""
        try:
            data = json.loads(raw.decode("utf-8")) if raw.strip() else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise UIError("неверный JSON")
        if not isinstance(data, dict):
            raise UIError("ожидался JSON-объект")
        return data

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "wrong Host"})
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path
        if path in ("/", "/index.html"):
            key = (q.get("key") or [""])[0]
            if key:
                if hmac.compare_digest(key.encode("utf-8", "replace"), ui_key().encode()):
                    return self._send(303, b"", headers={
                        "Location": "/",
                        "Set-Cookie": f"{self._cookie()}={key}; Path=/; HttpOnly; SameSite=Strict; "
                                      "Max-Age=31536000"})
                return self._send(403, UI_LOCKED_HTML, "text/html; charset=utf-8")
            if not self._authed():
                return self._send(403, UI_LOCKED_HTML, "text/html; charset=utf-8")
            cached = _load_cached_asset(UI_HTML)
            if cached is not None:
                raw, gz, etag = cached
                if _etag_matches(self.headers.get("If-None-Match"), etag):
                    return self._send(304, b"", "text/html; charset=utf-8",
                                      headers={"ETag": etag, "Cache-Control": "no-cache"})
                return self._send(200, raw, "text/html; charset=utf-8",
                                  headers={"Content-Security-Policy": UI_CSP, "ETag": etag, "Cache-Control": "no-cache"},
                                  gz_body=gz)
            return self._send(200, self._html(), "text/html; charset=utf-8",
                              headers={"Content-Security-Policy": UI_CSP})
        if path in ("/favicon.svg", "/favicon.ico"):
            return self._send(200, FAVICON_SVG, "image/svg+xml")
        if path.startswith("/ui/"):
            rel = path[4:].strip("/")
            base = (SCRIPT_PATH.parent / "ui").resolve()
            target = (base / rel).resolve()
            if not rel or not target.is_relative_to(base) or not target.is_file():
                return self._send(404, {"error": "asset not found"})
            ext = target.suffix.lower()
            ctype = {
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                ".json": "application/json; charset=utf-8",
                ".svg": "image/svg+xml",
            }.get(ext, "application/octet-stream")
            cached = _load_cached_asset(target)
            if cached is None:
                return self._send(404, {"error": "asset not found"})
            raw, gz, etag = cached
            if _etag_matches(self.headers.get("If-None-Match"), etag):
                return self._send(304, b"", ctype, headers={"ETag": etag, "Cache-Control": "no-cache"})
            return self._send(200, raw, ctype, headers={"ETag": etag, "Cache-Control": "no-cache"}, gz_body=gz)
        if path == "/api/swarm/autopilot":
            q_key = (q.get("key") or [""])[0].strip()
            key_ok = bool(q_key) and hmac.compare_digest(q_key.encode("utf-8", "replace"), ui_key().encode())
            if not (self._authed() or key_ok):
                return self._send(401, {"error": "нет доступа: укажи X-Ncodex-Key или ?key="})
            aid = (q.get("agent_id") or [""])[0].strip()
            return self._send(200, SWARM.autopilot_status(aid, paused=bool(RUNTIME.get("paused"))))
        if not self._authed():
            return self._send(401, {"error": "нет доступа: открой панель через ncodex gui"})
        try:
            if path == "/api/state":
                return self._send(200, ui_state())
            if path == "/api/events":
                return self._sse(q)
            if path == "/api/job":
                with JOBS_LOCK:
                    job = JOBS.get((q.get("id") or [""])[0])
                if not job:
                    raise UIError("нет такой задачи", 404)
                try:
                    off = max(0, int((q.get("offset") or ["0"])[0]))
                except ValueError:
                    off = 0
                return self._send(200, {"job": job.info(), **job.read(off, 200_000)})
            if path == "/api/change":
                return self._send(200, ui_change_detail((q.get("id") or [""])[0]))
            if path == "/api/screen":
                return self._send(200, ui_screen_info())
            if path == "/api/screen/frame":
                code, body, hdrs = ui_screen_frame((q.get("since") or [""])[0])
                return self._send(code, body, "image/png", headers=hdrs)
            if path == "/api/screen/shot":
                try:
                    png = SCREEN_SHOTS.get(int((q.get("id") or ["0"])[0]))
                except ValueError:
                    png = None
                if not png:
                    raise UIError("снимок уже не хранится", 404)
                return self._send(200, png, "image/png", headers={"Cache-Control": "private, max-age=86400"})
            if path == "/api/detect":
                return self._send(200, ui_detect())
            if path == "/api/sculta/previews":
                return self._send(200, _ui_sculta_previews())
            if path == "/api/swarm":
                return self._send(200, {"ok": True, "swarm": SWARM.snapshot()})
            if path == "/api/subagents/config":
                return self._send(200, API_SUBAGENTS.public_state())
            if path == "/api/swarm/archive":
                lim = int((q.get("limit") or ["100"])[0] or 100)
                return self._send(200, SWARM.get_archive(limit=lim))
            if path == "/api/sculta/file":
                rel = (q.get("rel") or [""])[0]
                base = _sculta_preview_dir().resolve()
                target = (base / rel).resolve()
                if not target.is_relative_to(base) or not target.is_file():
                    raise UIError("файл не найден", 404)
                ext = target.suffix.lower()
                ctype = {
                    ".png": "image/png",
                    ".svg": "image/svg+xml",
                    ".stl": "model/stl",
                    ".obj": "text/plain; charset=utf-8",
                    ".glb": "model/gltf-binary",
                    ".3mf": "model/3mf",
                    ".step": "application/step",
                    ".stp": "application/step",
                }.get(ext, "application/octet-stream")
                try:
                    st = target.stat()
                    etag = f'W/"{st.st_mtime_ns:x}-{st.st_size:x}"'
                except OSError:
                    raise UIError("файл не найден", 404)
                if _etag_matches(self.headers.get("If-None-Match"), etag):
                    return self._send(304, b"", ctype, headers={"ETag": etag, "Cache-Control": "private, max-age=300"})
                return self._send(200, target.read_bytes(), ctype, headers={"ETag": etag, "Cache-Control": "private, max-age=300"})
            if path == "/api/chat/file":
                return self._serve_chat_file(q)
        except UIError as e:
            return self._send(e.code, {"error": str(e), **e.extra})
        return self._send(404, {"error": "not found"})

    do_HEAD = do_GET

    def do_POST(self):
        p = self._port()
        origin = self.headers.get("Origin")
        if (not self._host_ok() or (origin and origin not in (f"http://127.0.0.1:{p}", f"http://localhost:{p}"))
                or self.headers.get("X-Ncodex-UI") != "1"):
            self._discard()
            return self._send(403, {"error": "forbidden"})
        if not self._authed():
            self._discard()
            return self._send(401, {"error": "нет доступа: открой панель через ncodex gui"})
        req_path = urllib.parse.urlsplit(self.path).path
        if req_path == "/api/chat/upload":
            try:
                return self._send(200, self._handle_chat_upload())
            except UIError as e:
                return self._send(e.code, {"error": str(e), **e.extra})
            except Exception as e:  # noqa: BLE001
                log(f"ошибка загрузки файла: {e}\n{traceback.format_exc()}")
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        fn = UI_POST.get(req_path)
        try:
            data = self._json_body()
            if not fn:
                return self._send(404, {"error": "not found"})
            return self._send(200, fn(data))
        except UIError as e:
            return self._send(e.code, {"error": str(e), **e.extra})
        except (ValueError, TypeError) as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            log(f"ошибка панели: {e}\n{traceback.format_exc()}")
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def _handle_chat_upload(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise UIError("неверный Content-Length")
        if n <= 0:
            raise UIError("пустой файл")
        if n > CHAT_UPLOAD_MAX_BYTES:
            self.close_connection = True
            raise UIError(f"файл больше {CHAT_UPLOAD_MAX_BYTES // (1024 * 1024)} МБ", 413)
        raw_name = urllib.parse.unquote(self.headers.get("X-Filename") or "file")
        hint_mime = str(self.headers.get("X-Mime-Type") or self.headers.get("Content-Type") or "")
        stored = _safe_chat_filename(raw_name)
        dest = _chat_upload_dir() / stored
        remaining = n
        try:
            with dest.open("wb") as f:
                while remaining > 0:
                    chunk = self.rfile.read(min(262144, remaining))
                    if not chunk:
                        break
                    f.write(chunk)
                    remaining -= len(chunk)
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        if remaining > 0:
            dest.unlink(missing_ok=True)
            raise UIError("загрузка прервана")
        mime = _guess_chat_mime(dest, hint_mime)
        orig_name = Path(raw_name.replace("\\", "/")).name.strip()[:180] or stored
        att = {
            "id": stored,
            "name": orig_name,
            "mime": mime,
            "kind": _classify_mime(mime, dest.suffix),
            "size": dest.stat().st_size,
            "path": str(dest),
            "url": "/api/chat/file?id=" + urllib.parse.quote(stored, safe=""),
        }
        log(f"загружен файл в чат: {orig_name} ({att['size']} байт)")
        return {"ok": True, "attachment": att}

    def _serve_chat_file(self, q: dict) -> None:
        fid = Path((q.get("id") or [""])[0]).name
        if not fid:
            raise UIError("файл не найден", 404)
        base = _chat_upload_dir().resolve()
        target = (base / fid).resolve()
        if target.parent != base or not target.is_file():
            raise UIError("файл не найден", 404)
        size = target.stat().st_size
        ctype = _guess_chat_mime(target)
        dl = (q.get("dl") or [""])[0] == "1"
        disp_kind = "attachment" if dl else "inline"
        safe_hdr = urllib.parse.quote(target.name, safe="")
        hdrs = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, max-age=86400",
            "Content-Disposition": f"{disp_kind}; filename*=UTF-8''{safe_hdr}",
        }
        rng = self.headers.get("Range") or ""
        if rng.startswith("bytes=") and size > 0:
            spec = rng[6:].split(",")[0].strip()
            s_a, _, s_b = spec.partition("-")
            try:
                start = int(s_a) if s_a else max(0, size - int(s_b))
                end = int(s_b) if (s_a and s_b) else size - 1
            except ValueError:
                start, end = 0, size - 1
            start = max(0, min(start, size - 1))
            end = max(start, min(end, size - 1))
            length = end - start + 1
            self.send_response(206)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            for k, v in hdrs.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                with target.open("rb") as f:
                    f.seek(start)
                    rem = length
                    while rem > 0:
                        buf = f.read(min(262144, rem))
                        if not buf:
                            break
                        self.wfile.write(buf)
                        rem -= len(buf)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in hdrs.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            with target.open("rb") as f:
                while True:
                    buf = f.read(262144)
                    if not buf:
                        break
                    self.wfile.write(buf)

    def _html(self) -> bytes:
        try:
            mt = UI_HTML.stat().st_mtime
            if _UI_CACHE["mtime"] != mt:
                _UI_CACHE.update(mtime=mt, data=UI_HTML.read_bytes())
            return _UI_CACHE["data"]
        except OSError:
            return UI_MISSING_HTML.encode("utf-8")

    def _sse(self, q: dict) -> None:
        last = (self.headers.get("Last-Event-ID") or (q.get("since") or [""])[0]).strip()
        boot, _, n = last.partition("-")
        same = boot == BUS.boot and n.isdigit()
        seq = int(n) if same else BUS.seq
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()

        def send(txt: str) -> None:
            self.wfile.write(txt.encode("utf-8"))
            self.wfile.flush()

        try:
            hello = {"boot": BUS.boot, "seq": BUS.seq, "resync": bool(last) and not same}
            send(f"retry: 2000\nevent: hello\ndata: {json.dumps(hello)}\n\n")
            while True:
                evs, lost = BUS.wait_since(seq, 15)
                if lost:
                    send("event: resync\ndata: {}\n\n")
                if evs:
                    parts = []
                    for s, kind, data in evs:
                        parts.append(f"id: {BUS.boot}-{s}\nevent: {kind}\n"
                                     f"data: {json.dumps(data, ensure_ascii=False, default=str)}\n\n")
                        seq = s
                    send("".join(parts))
                elif not UI_STOP.is_set():
                    send(": ping\n\n")
                if UI_STOP.is_set():
                    break
        except (OSError, ValueError):
            pass


def start_ui_server(cfg: dict, port: int):
    want = int(cfg.get("ui_port") or 0) or port + 1
    ui = None
    for p in dict.fromkeys((want, 0)):
        try:
            ui = UIServer(("127.0.0.1", p), UIHandler)
            break
        except OSError as e:
            if p:
                log(f"порт панели {p} занят ({e.strerror or e}) — беру свободный")
    if ui is None:
        log("панель ncodex не запустилась")
        return None
    ui_port = ui.server_address[1]
    RUNTIME.update(ui=ui, ui_port=ui_port)
    UI_STOP.clear()
    threading.Thread(target=ui.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True, name="ui").start()
    ui_key()
    info = {"port": ui_port, "pid": os.getpid(), "boot": BUS.boot, "mcp_port": port,
            "service": running_as_service(), "gui_child": os.environ.get("NCODEX_GUI_CHILD") == "1"}
    path = STATE_DIR / "ui.json"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(info, f)
    except OSError as e:
        log(f"не удалось записать {path}: {e}")
    log(f"панель ncodex: http://127.0.0.1:{ui_port}/ (открывается через ncodex gui)")
    return ui


