"""ncodex module: Runtime lifecycle, Windows/systemd service, CLI commands & AppImage."""
from __future__ import annotations

# ───────────────────────────── запуск сервера ─────────────────────────────
def init_runtime(cfg: dict) -> None:
    global CFG, WS
    CFG = cfg
    WS = Workspace(cfg)
    def _on_swarm_report(sid: str, who: str, text: str, level: str) -> None:
        kind = {"milestone": "success", "need_human": "question", "warning": "warning"}.get(level, "info")
        post_message("agent", f"[Рой · {who}] {text}", sid, kind)
        notify(f"Рой: {who}", text[:260])

    def _format_tray_tooltip(snap: dict | None = None) -> str:
        if RUNTIME.get("paused"):
            return "ncodex — ПАУЗА (ИИ остановлен)"
        sw = snap if isinstance(snap, dict) else SWARM.snapshot()
        if sw.get("enabled"):
            agents = sw.get("agents") or []
            live = sum(1 for a in agents if a.get("state") not in ("offline", "dismissed"))
            tasks = sw.get("tasks") or []
            done = sum(1 for t in tasks if t.get("status") == "done")
            return f"ncodex — Рой: {live} акт. · {done}/{len(tasks)} задач"
        st = STATE.get("status") or ""
        if st == "tunnel down":
            return "ncodex — туннель переподключается…"
        return "ncodex — на связи"

    def _on_swarm_change(snap: dict) -> None:
        BUS.emit("swarm", snap)
        tr = RUNTIME.get("tray")
        if tr is not None:
            try:
                tr.update_tooltip(_format_tray_tooltip(snap))
            except Exception:
                pass

    SWARM.configure(
        CONFIG_DIR,
        on_change=_on_swarm_change,
        on_report=_on_swarm_report,
        is_paused=lambda: bool(RUNTIME.get("paused")),
    )
    try:
        API_SUBAGENTS.configure(
            CONFIG_DIR,
            SWARM,
            get_runtime=lambda: RUNTIME,
            get_tool_defs=tool_defs,
            log_fn=log,
        )
    except Exception as _api_sub_err:  # noqa: BLE001
        log(f"не удалось инициализировать API-субагентов: {_api_sub_err}")
    if command_mode() == "sandbox":
        ok, why = check_sandbox()
        SANDBOX.update(ok=ok, why=why)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(STATE_DIR, 0o700)
    except OSError:
        pass
    try:
        prune_changes(int(cfg.get("keep_changes_days") or 0))
    except Exception as e:  # noqa: BLE001
        log(f"не удалось почистить старые бэкапы: {e}")
    jobs = STATE_DIR / "jobs"
    if jobs.is_dir():
        cutoff = time.time() - 3 * 86400
        for f in jobs.iterdir():
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass


def local_health(port: int, timeout: float = 2.5) -> dict:
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        conn.request("GET", "/health")
        r = conn.getresponse()
        data = r.read(100_000)
        conn.close()
        return json.loads(data.decode("utf-8")) if r.status == 200 else {}
    except (OSError, ValueError, http.client.HTTPException):
        return {}


def local_rpc(port: int, token: str, payload, timeout: float = 30) -> tuple[int, object]:
    body = json.dumps(payload).encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("POST", "/mcp", body=body, headers={
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {token}", "X-Ncodex-Internal": "1"})
        r = conn.getresponse()
        data = r.read()
        return r.status, (json.loads(data.decode("utf-8")) if data.strip() else None)
    finally:
        conn.close()


def run_server(foreground: bool, use_tunnel: bool = True, on_ready=None) -> int:
    cfg = load_config()
    if not cfg.get("token"):
        cfg["token"] = secrets.token_urlsafe(32)
        save_config(cfg)
    init_runtime(cfg)
    if not WS.roots:
        print(f"в настройках нет ни одной существующей папки (roots в {CONFIG_PATH}) — запусти ncodex setup")
        return 2
    host = str(cfg.get("host") or "127.0.0.1")
    port = int(cfg.get("port") or 8765)
    try:
        httpd = Server((host, port), Handler)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            if local_health(port).get("app") == APP:
                print("ncodex уже запущен" + (" как фоновая служба" if service_active() else "") + ".\n")
                if foreground:
                    cmd_info(None)
                return 0
            print(f"порт {port} занят другой программой — поменяй \"port\" в {CONFIG_PATH}")
            return 1
        raise
    mcp = McpServer()
    httpd.mcp = mcp
    try:
        prev_url = (STATE_DIR / "public_url").read_text(encoding="utf-8").strip()
    except OSError:
        prev_url = ""
    try:
        (STATE_DIR / "public_url").unlink()
    except OSError:
        pass
    stop = threading.Event()
    RUNTIME.update(mcp=mcp, httpd=httpd, foreground=foreground, use_tunnel=use_tunnel, port=port,
                   prev_url=prev_url, stop=stop, exit=None, restart_pending=False)
    STATE.update(started=now_iso(), status="starting", public_url=None,
                 tunnel=str(cfg.get("tunnel") or "none").lower() if use_tunnel else "none")
    load_history()
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True,
                     name="http").start()
    ui = start_ui_server(cfg, port)
    if foreground:
        cmds = {"sandbox": "в песочнице bwrap" + ("" if SANDBOX["ok"] else f" — НЕ работает: {SANDBOX['why']}"),
                "full": "без ограничений", "off": "выключены"}[command_mode()]
        print(f"ncodex {VERSION} — MCP для ИИ ↔ {socket.gethostname()}")
        print("  папки:        " + access_summary(cfg))
        print("  файлы:        " + ("только чтение" if cfg.get("read_only") else "чтение и запись (бэкапы + откат)"))
        print("  команды:      " + cmds)
        print(f"  инструментов: {len(mcp.tools)}, локально: http://{host}:{port}/mcp")
        if ui:
            print("  панель:       ncodex gui  (в браузере: ncodex gui --browser)")
        print("  остановить:   Ctrl+C\n", flush=True)
    log(f"сервер слушает http://{host}:{port}/mcp")

    def on_signal(signum, frame):
        stop.set()

    for sig in [getattr(signal, n) for n in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, n)]:
        try:
            signal.signal(sig, on_signal)
        except (ValueError, OSError):
            pass
    if os.environ.get("NCODEX_GUI_CHILD") == "1":
        # сервер запущен окном ncodex: окно закрылось или упало — останавливаемся вместе с ним
        parent = os.getppid()
        # Windows не переназначает родителя: следим за самим процессом окна
        parent_h = _K32.OpenProcess(0x00100000, False, parent) if IS_WIN else None   # SYNCHRONIZE

        def watch_parent():
            while not stop.wait(2):
                if (not win_process_alive(parent_h)) if IS_WIN else os.getppid() != parent:
                    log("окно ncodex закрылось — останавливаюсь")
                    stop.set()
        threading.Thread(target=watch_parent, daemon=True, name="gui-parent").start()
    start_tunnel()
    tray = None
    if IS_WIN and TRAY is not None and os.environ.get("NCODEX_NO_TRAY") != "1":
        try:
            def _tray_open():
                u = ui_url(RUNTIME.get("ui_port"))
                if u:
                    open_in_browser(u, app_mode=True)

            def _tray_open_browser():
                u = ui_url(RUNTIME.get("ui_port"))
                if u:
                    open_in_browser(u, app_mode=False)

            def _tray_copy():
                base = STATE.get("public_url") or f"http://{host}:{port}"
                copy_to_clipboard(secret_url(base))

            def _tray_tooltip():
                if RUNTIME.get("paused"):
                    return "ncodex — ПАУЗА (ИИ остановлен)"
                sw = SWARM.snapshot()
                lang = CFG.get("ui_lang")
                if sw.get("enabled"):
                    agents = sw.get("agents") or []
                    live = sum(1 for a in agents if a.get("state") not in ("offline", "dismissed"))
                    tasks = sw.get("tasks") or []
                    done = sum(1 for t in tasks if t.get("status") == "done")
                    return _i18n_t(
                        "tray.tooltip_swarm",
                        lang,
                        "ncodex — Swarm: {live} active · {done}/{total} tasks",
                        live=live,
                        done=done,
                        total=len(tasks),
                    )
                return _i18n_t("tray.tooltip_online", lang, "ncodex — online")

            tray = TRAY.NcodexTray(
                icon_path=SCRIPT_PATH.parent / "ncodex.ico",
                on_open=_tray_open,
                on_open_browser=_tray_open_browser,
                on_close_window=close_native_desktop_app,
                on_copy_link=_tray_copy,
                on_toggle_pause=lambda: _ui_pause({}),
                is_paused=lambda: bool(RUNTIME.get("paused")),
                on_restart=lambda: _ui_restart({}),
                on_exit=ui_shutdown,
                get_tooltip=_tray_tooltip,
                on_stop_swarm=lambda: SWARM.ui_shutdown("Stopped from system tray"),
                is_swarm_active=lambda: bool(SWARM.snapshot().get("enabled")),
                get_lang=lambda: CFG.get("ui_lang"),
            )
            if tray.start():
                RUNTIME["tray"] = tray
                log("иконка в системном трее запущена")
        except Exception as e:  # noqa: BLE001
            log(f"не удалось запустить иконку в трее: {e}")
            tray = None
    if on_ready:
        try:
            on_ready()
        except Exception as e:  # noqa: BLE001
            log(f"не удалось открыть панель: {e}")
    try:
        while not stop.wait(1):
            pass
    finally:
        log("останавливаюсь…")
        if tray is not None:
            try:
                tray.stop()
            except Exception:  # noqa: BLE001
                pass
            RUNTIME.pop("tray", None)
        UI_STOP.set()
        BUS.emit("bye", {"action": RUNTIME.get("exit") or "exit"})
        if RUNTIME.get("exit") != "restart":
            close_native_desktop_app()
        stop_tunnel()
        stop_all_jobs()
        try:
            screen_stop("ncodex останавливается")
        except Exception:  # noqa: BLE001
            pass
        for srv in (ui, httpd):
            if srv:
                srv.shutdown()
                srv.server_close()
        for name in ("public_url", "ui.json"):
            try:
                if name != "ui.json" or ui_info().get("pid") == os.getpid():
                    (STATE_DIR / name).unlink()
            except OSError:
                pass
    action = RUNTIME.get("exit")
    if action == "restart":
        argv = [sys.executable, str(SCRIPT_PATH)] + (
            (["start"] + ([] if use_tunnel else ["--no-tunnel"])) if foreground else ["run"])
        try:
            sys.stdout.flush()
        except (AttributeError, OSError, ValueError):
            pass
        if IS_WIN:      # execv на Windows не заменяет процесс: запускаем новый и выходим
            if not foreground:
                argv.append("--service") if running_as_service() else None
                subprocess.Popen(argv, env=dict(os.environ), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **NEW_GROUP)
                return 0
            return subprocess.call(argv)
        try:
            os.execv(sys.executable, argv)
        except OSError as e:
            print(f"не удалось перезапуститься: {e}", flush=True)
            return 1
    if action == "handover" and IS_WIN:
        ok = win_start_background()
        print("ncodex теперь работает в фоне (ncodex status)" if ok else
              "не удалось запустить фоновый ncodex — запусти: ncodex enable", flush=True)
        return 0
    if action == "handover":
        rc = systemctl("start", UNIT, quiet=True)
        print("ncodex теперь работает в фоне как служба systemd (ncodex status)" if rc == 0 else
              f"не удалось запустить службу (код {rc}) — запусти: systemctl --user start {UNIT}", flush=True)
    return 0


# ───────────────────────────── Windows: автозапуск и фон ─────────────────────────────
WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def win_pythonw() -> str:
    exe = Path(sys.executable)
    cand = exe.with_name("pythonw.exe")
    return str(cand if cand.is_file() else exe)


def win_service_cmdline() -> str:
    return subprocess.list2cmdline([win_pythonw(), str(stable_script()), "run", "--service"])


def win_autostart_enabled() -> bool:
    if not IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY) as k:
            winreg.QueryValueEx(k, APP)
            return True
    except OSError:
        return False


def win_set_autostart(enable: bool) -> None:
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY) as k:
        if enable:
            winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, win_service_cmdline())
        else:
            try:
                winreg.DeleteValue(k, APP)
            except FileNotFoundError:
                pass


def win_start_background() -> bool:
    """Запустить ncodex в фоне (pythonw, без окна) так же, как это сделает автозапуск."""
    argv = [win_pythonw(), str(stable_script()), "run", "--service"]
    env = {k: v for k, v in os.environ.items() if k not in ("NCODEX_GUI_CHILD",)}
    for flags in (_WIN_NEW_GROUP | _WIN_DETACHED | _WIN_BREAKAWAY, _WIN_NEW_GROUP | _WIN_DETACHED):
        try:
            subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)
            return True
        except OSError:
            continue
    return False


def win_service_log() -> Path:
    return STATE_DIR / "service.log"


def win_redirect_output() -> None:
    """Фоновый ncodex (pythonw) пишет журнал в файл — его показывает «ncodex logs»."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = win_service_log()
    try:
        if path.exists() and path.stat().st_size > 5_000_000:
            path.replace(path.with_suffix(".log.1"))
    except OSError:
        pass
    f = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    sys.stdout = sys.stderr = f


def win_stop_background(port: int, wait: float = 15) -> bool:
    """Остановить запущенный ncodex через его панель (/api/shutdown). → True, если он остановился."""
    h = local_health(port)
    if h.get("app") != APP:
        return True
    ui_port = h.get("ui_port")
    try:
        key = ui_key()
        conn = http.client.HTTPConnection("127.0.0.1", int(ui_port), timeout=5)
        conn.request("POST", "/api/shutdown", body=b"{}", headers={
            "Content-Type": "application/json", "X-Ncodex-UI": "1", "X-Ncodex-Key": key})
        conn.getresponse().read()
        conn.close()
    except Exception:  # noqa: BLE001
        pid = int(h.get("pid") or 0)
        if pid > 0:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, **QUIET_WIN)
    deadline = time.time() + wait
    while time.time() < deadline:
        if local_health(port).get("app") != APP:
            return True
        time.sleep(0.5)
    pid = int(h.get("pid") or 0)
    if pid > 0:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, **QUIET_WIN)
        time.sleep(1)
    return local_health(port).get("app") != APP


# ───────────────────────────── launchd (macOS) ─────────────────────────────
LAUNCHD_LABEL = "io.ncodex.agent"


def launchd_plist_path() -> Path:
    return HOME / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def launchd_log_path() -> Path:
    return HOME / "Library" / "Logs" / "ncodex" / "service.log"


def launchctl(*args: str, quiet: bool = False) -> int:
    if not IS_MAC or not shutil.which("launchctl"):
        return 127
    kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL} if quiet else {}
    return subprocess.call(["launchctl", *args], **kw)


def launchd_active() -> bool:
    return launchctl("print", f"gui/{os.getuid()}/{LAUNCHD_LABEL}", quiet=True) == 0


def launchd_plist_text() -> str:
    import xml.sax.saxutils as _sx
    log_p = launchd_log_path()
    path_env = ":".join([str(HOME / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"])
    env_items = [
        ("PATH", path_env),
        ("PYTHONUNBUFFERED", "1"),
        ("NCODEX_SERVICE", "1"),
    ]
    for k in ("NCODEX_CONFIG", "NCODEX_STATE"):
        if os.environ.get(k):
            env_items.append((k, os.environ[k]))
    env_xml = "\n".join(
        f"    <key>{_sx.escape(k)}</key><string>{_sx.escape(v)}</string>" for k, v in env_items
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{_sx.escape(LAUNCHD_LABEL)}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{_sx.escape(sys.executable)}</string>
    <string>{_sx.escape(str(stable_script()))}</string>
    <string>run</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
{env_xml}
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{_sx.escape(str(log_p))}</string>
  <key>StandardErrorPath</key><string>{_sx.escape(str(log_p))}</string>
</dict>
</plist>
"""


# ───────────────────────────── systemd --user ─────────────────────────────
UNIT = "ncodex.service"


def unit_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "systemd" / "user" / UNIT


def systemctl(*args: str, quiet: bool = False) -> int:
    if not shutil.which("systemctl"):
        return 127
    kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL} if quiet else {}
    return subprocess.call(["systemctl", "--user", *args], **kw)


def service_active() -> bool:
    return systemctl("is-active", "--quiet", UNIT, quiet=True) == 0


def unit_text() -> str:
    def q(x: str) -> str:
        return '"' + x.replace("\\", "\\\\").replace('"', '\\"') + '"' if re.search(r"[\s\"']", x) else x

    path_env = ":".join([str(HOME / ".local" / "bin"), "/usr/local/bin", "/usr/bin", "/bin"])
    env = [f'Environment="PATH={path_env}"', 'Environment="PYTHONUNBUFFERED=1"', 'Environment="NCODEX_SERVICE=1"']
    for k in ("NCODEX_CONFIG", "NCODEX_STATE"):
        if os.environ.get(k):
            env.append(f'Environment="{k}={os.environ[k]}"')
    nl = "\n"
    return f"""[Unit]
Description=ncodex: universal AI MCP bridge <-> this computer (MCP server + tunnel)
StartLimitIntervalSec=0

[Service]
Type=simple
ExecStart={q(sys.executable)} {q(str(stable_script()))} run
{nl.join(env)}
Restart=always
RestartSec=5
KillMode=mixed
TimeoutStopSec=20

[Install]
WantedBy=default.target
"""


def wait_for_url(port: int, seconds: int = 45) -> str | None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        h = local_health(port)
        if h.get("public_url"):
            return h["public_url"]
        time.sleep(1.5)
    return None


# ───────────────────────────── команды CLI ─────────────────────────────
YES = {"д", "да", "y", "yes", "l", "lf", "+"}
NO = {"н", "нет", "n", "no", "т", "ytn", "-"}


def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        ans = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        print()
        return default
    return ans or default


def ask_yes(prompt: str, default: bool = True) -> bool:
    hint = "Д/н" if default else "д/Н"
    while True:
        try:
            ans = input(f"{prompt} [{hint}]: ").strip().lower()
        except EOFError:
            print()
            return default
        if not ans:
            return default
        if ans in YES:
            return True
        if ans in NO:
            return False
        print("  ответь «д» или «н»")


def choose(prompt: str, options: list[tuple[str, str]], default: str) -> str:
    print(prompt)
    keys = [k for k, _ in options]
    for i, (k, text) in enumerate(options, 1):
        print(f"   {i}) {text}" + ("   ← сейчас" if k == default else ""))
    d = str(keys.index(default) + 1) if default in keys else "1"
    while True:
        ans = ask("   номер", d)
        if ans.isdigit() and 1 <= int(ans) <= len(options):
            return keys[int(ans) - 1]
        if ans in keys:
            return ans
        print("   введи номер из списка")


def cmd_setup(a) -> int:
    cfg = load_config()
    interactive = stdin_tty() and not getattr(a, "defaults", False)
    print(f"ncodex {VERSION} — настройка. конфиг: {CONFIG_PATH}\n")
    if interactive:
        print("1) какие папки открыть для ИИ-агента (чтение и запись). секреты (~/.ssh, профили")
        print("   браузеров, ключи, конфиги Happ, токены) скрыты всегда, даже внутри открытой папки.")
        print("   «только чтение» и скрытые папки настраиваются в окне ncodex → Настройки → Папки и доступ.")
        roots = []
        for r in [x.strip() for x in ask("   папки через запятую", ", ".join(cfg.get("roots") or ["~"])).split(",")]:
            if not r:
                continue
            if not os.path.isdir(expand(r)):
                if not ask_yes(f"   папки {r} нет. создать?", True):
                    continue
                os.makedirs(expand(r), exist_ok=True)
            roots.append(r)
        if not roots and not cfg.get("readonly_paths"):
            print("   ни одной папки не выбрано — открываю домашнюю папку ~ (секреты всё равно скрыты)")
        cfg["roots"] = roots or ([] if cfg.get("readonly_paths") else ["~"])
        print()
        cfg["read_only"] = not ask_yes("2) разрешить ИИ-агенту изменять файлы? (с бэкапами и откатом)",
                                       not cfg.get("read_only"))
        print()
        if IS_WIN:
            print("   на Windows нет песочницы: команды либо без ограничений (как в PowerShell от твоего имени),")
            print("   либо выключены. ИИ-агент в режиме full может сделать всё то же, что и ты в терминале.")
            cfg["commands"] = choose("3) команды терминала (сборка, тесты, git, скрипты):", [
                ("full", "включить без ограничений (PowerShell)"),
                ("off", "выключить (рекомендую, если не уверен)")],
                str(cfg.get("commands") if cfg.get("commands") in ("full", "off") else "off"))
        else:
            sb_ok, sb_why = check_sandbox()
            label = "в песочнице bwrap: видят и пишут только открытые папки, секреты скрыты (рекомендую)"
            if not sb_ok:
                label += f" — сейчас не работает: {sb_why}"
            cfg["commands"] = choose("3) команды терминала (сборка, тесты, git, скрипты):", [
                ("sandbox", label),
                ("full", "без ограничений, как в обычном терминале"),
                ("off", "выключить")], str(cfg.get("commands") or "sandbox"))
        print()
        has_cf, has_ng = bool(find_exe("cloudflared")), bool(find_exe("ngrok"))
        tun = detect_tun()
        found = detect_proxies()
        proxy_found = found["socks"] or found["http"]
        print("4) как облачный ИИ достучится до компьютера (туннель в интернет).")
        print(f"   сейчас: cloudflared {'есть' if has_cf else 'нет'}, ngrok {'есть' if has_ng else 'нет'}, "
              f"TUN {'есть (' + ', '.join(tun) + ')' if tun else 'нет'}, "
              f"прокси Happ {proxy_found or 'не найден'}")
        kind = choose("   вариант:", [
            ("cloudflared", "Cloudflare quick tunnel — без регистрации, адрес новый при каждом запуске "
                            "(с Happ нужен режим TUN или прямой доступ к Cloudflare)"),
            ("ngrok", "ngrok — бесплатный аккаунт, постоянный адрес, умеет ходить через прокси Happ"),
            ("relay", "свой сервер на бесплатном хостинге (Render) — постоянный адрес, компьютер сам к нему "
                      "подключается (в том числе через прокси Happ)"),
            ("cloudflared-token", "свой Cloudflare Tunnel по токену (нужен домен в Cloudflare), постоянный адрес"),
            ("none", "без туннеля — только для программ на этом компьютере")],
            str(cfg.get("tunnel") or "cloudflared"))
        cfg["tunnel"] = kind
        if kind == "ngrok":
            current = str(cfg.get("ngrok_authtoken") or "") or detect_ngrok_authtoken()
            shown = (current[:6] + "…" + current[-4:]) if current else ""
            print("   authtoken: dashboard.ngrok.com → Your Authtoken")
            tok = ask("   ngrok authtoken" + (" (Enter — оставить найденный)" if current else ""), shown)
            cfg["ngrok_authtoken"] = current if (current and tok == shown) else tok.strip()
            print("   постоянный бесплатный адрес: dashboard.ngrok.com → Domains (вида name.ngrok-free.app или .dev)")
            cfg["ngrok_domain"] = ask("   домен ngrok (пусто — случайный)", str(cfg.get("ngrok_domain") or "")).strip()
            if proxy_found:
                cfg["proxy"] = "auto" if ask_yes(
                    f"   вести ngrok через прокси Happ ({proxy_found})? нужно, если без VPN ngrok недоступен",
                    True) else "off"
            else:
                cfg["proxy"] = ask("   прокси для ngrok: auto, off или адрес вида socks5://127.0.0.1:10808",
                                   str(cfg.get("proxy") or "auto")).strip() or "auto"
            if not has_ng:
                print("   ! ngrok не установлен: paru -S ngrok   (или скачай с ngrok.com/download)")
        elif kind == "relay":
            sec = str(cfg.get("relay_secret") or "")
            if len(sec) < 24:
                sec = cfg["relay_secret"] = new_relay_secret()
            print("   свой сервер: ncodex сам держит к нему соединение, адрес MCP не меняется.")
            print(f"   файлы сервера и подробная инструкция: {relay_files_dir()}  (README.md)")
            print("   коротко: GitHub → новый репозиторий → загрузи туда файлы из этой папки → Render →")
            print("   New → Blueprint → выбери репозиторий → в RELAY_SECRET вставь секрет:")
            print(f"     {sec}")
            cfg["relay_url"] = normalize_relay_url(ask(
                "   адрес сервиса из Render (пусто — впишешь потом в окне ncodex)", str(cfg.get("relay_url") or "")))
            if proxy_found:
                cfg["proxy"] = "auto" if ask_yes(
                    f"   подключаться к серверу через прокси Happ ({proxy_found}), когда он запущен?", True) else "off"
        elif kind == "cloudflared-token":
            print("   Cloudflare Zero Trust → Networks → Tunnels → Create tunnel → Cloudflared: скопируй токен;")
            print(f"   в Public Hostname укажи сервис http://127.0.0.1:{cfg.get('port', 8765)}")
            tok = getpass.getpass("   токен туннеля (ввод скрыт, Enter — оставить прежний): ").strip()
            if tok:
                cfg["cloudflared_token"] = tok
            cfg["public_url"] = ask("   публичный адрес (например https://pc.example.com)",
                                    str(cfg.get("public_url") or "")).strip().rstrip("/")
            if not has_cf:
                print("   ! cloudflared не установлен: sudo pacman -S cloudflared")
        elif kind == "cloudflared":
            if not tun and proxy_found:
                print("   ! Happ сейчас в режиме прокси, а cloudflared через прокси не ходит. если без VPN")
                print("     Cloudflare у тебя не открывается — включи в Happ режим TUN или выбери ngrok.")
            if not has_cf:
                print("   ! cloudflared не установлен: sudo pacman -S cloudflared")
        print()
        cfg["notify"] = ask_yes("5) показывать уведомление, когда появляется/меняется адрес?",
                                bool(cfg.get("notify", True)))
    if not cfg.get("token"):
        cfg["token"] = secrets.token_urlsafe(32)
    save_config(cfg)
    print(f"\nготово, настройки сохранены: {CONFIG_PATH}")
    print("дальше:  ncodex gui      — окно: панель ncodex (лента действий, сообщения, экран, настройки)")
    print("         ncodex start    — запустить в терминале")
    print("         ncodex enable   — запускать в фоне автоматически")
    return 0


def cmd_start(a) -> int:
    if not CONFIG_PATH.exists():
        cmd_setup(argparse.Namespace(defaults=not stdin_tty()))
        print()
    return run_server(foreground=True, use_tunnel=not getattr(a, "no_tunnel", False))


def cmd_run(a) -> int:
    if getattr(a, "service", False):
        os.environ["NCODEX_SERVICE"] = "1"
        if IS_WIN:
            win_redirect_output()
            try:
                port = int(load_config().get("port") or 8765)
            except SystemExit:
                port = 8765
            if local_health(port).get("app") == APP:
                print(f"[{datetime.now():%H:%M:%S}] ncodex уже запущен на порту {port} — второй не нужен", flush=True)
                return 0
    elif IS_WIN and not stdout_tty() and sys.stdout is None:
        win_redirect_output()
    return run_server(foreground=False, use_tunnel=True)


def cmd_info(a) -> int:
    cfg = load_config()
    port = int(cfg.get("port") or 8765)
    h = local_health(port)
    token = str(cfg.get("token") or "")
    modes = {"sandbox": "в песочнице bwrap" if not IS_WIN else "выключены (песочницы на Windows нет)",
             "full": "без ограничений" + (" (PowerShell)" if IS_WIN else ""), "off": "выключены"}
    print(f"ncodex {VERSION} · конфиг {CONFIG_PATH}")
    print("  папки:    " + access_summary(cfg))
    print("  файлы:    " + ("только чтение" if cfg.get("read_only") else "чтение и запись (бэкапы + откат)"))
    print("  команды:  " + modes.get(str(cfg.get("commands")), str(cfg.get("commands"))))
    print("  туннель:  " + str(cfg.get("tunnel")) + (f" → {relay_base(cfg)}" if cfg.get("tunnel") == "relay"
                                                     and relay_base(cfg) else ""))
    if h.get("app") != APP:
        print("\nсейчас не запущен. запусти: ncodex start  (или ncodex enable — автозапуск в фоне)")
        return 1
    print(f"\nработает: pid {h.get('pid')}, с {h.get('started')}, статус {h.get('status')}")
    url = h.get("public_url")
    if url:
        print(connect_block(url, token))
    else:
        print("туннель ещё подключается — подожди немного (подробности: ncodex logs или окно ncodex start)")
    print(f"локальные MCP-клиенты: http://127.0.0.1:{port}/mcp + заголовок Authorization: Bearer <токен>")
    if h.get("ui_port"):
        print(f"панель ncodex: ncodex gui  или в браузере {ui_url(h['ui_port'])}")
    return 0


def copy_to_clipboard(text: str) -> bool:
    if IS_WIN:
        try:
            r = win_ps("Set-Clipboard -Value $env:NCODEX_CLIP", {"NCODEX_CLIP": text}, timeout=10)
            return r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    variants = []
    if os.environ.get("WAYLAND_DISPLAY"):
        variants.append(["wl-copy"])
    if os.environ.get("DISPLAY"):
        variants += [["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    for argv in variants:
        if not shutil.which(argv[0]):
            continue
        try:
            subprocess.run(argv, input=text.encode("utf-8"), timeout=5, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def cmd_url(a) -> int:
    cfg = load_config()
    h = local_health(int(cfg.get("port") or 8765))
    url = h.get("public_url") if h.get("app") == APP else None
    if not url and str(cfg.get("tunnel")) == "relay" and relay_base(cfg):
        url = relay_base(cfg)                   # адрес своего сервера постоянный — известен и без запуска
        if h.get("app") != APP:
            print("(ncodex сейчас не запущен — ссылка заработает, когда он подключится к серверу)", file=sys.stderr)
    if not url:
        print("ncodex не запущен или туннель ещё не готов (ncodex info)", file=sys.stderr)
        return 1
    full = secret_url(url, str(cfg.get("token") or ""))
    print(full)
    if copy_to_clipboard(full):
        print("(скопировано в буфер обмена)", file=sys.stderr)
    return 0


def cmd_token(a) -> int:
    cfg = load_config()
    if getattr(a, "rotate", False) or not cfg.get("token"):
        cfg["token"] = secrets.token_urlsafe(32)
        save_config(cfg)
        print("новый токен сохранён, старый больше не действует (запущенный ncodex подхватит сам).",
              file=sys.stderr)
        print("обнови подключение в ИИ-клиенте: ncodex info", file=sys.stderr)
    print(cfg["token"])
    return 0


def cmd_relay(a) -> int:
    """Свой сервер (relay): адрес, секрет, файлы, проверка."""
    cfg = load_config()
    changed = []
    if getattr(a, "url", None) is not None:
        try:
            url = _v_relay_url("relay_url", a.url)
        except UIError as e:
            print(e, file=sys.stderr)
            return 2
        cfg["relay_url"] = url
        changed.append("адрес")
        if url and cfg.get("tunnel") != "relay":
            cfg["tunnel"] = "relay"
            changed.append("туннель → свой сервер")
    if getattr(a, "new_secret", False):
        cfg["relay_secret"] = new_relay_secret()
        changed.append("новый секрет — вставь его в Render (RELAY_SECRET)")
    if changed:
        save_config(cfg)
    sec = ensure_relay_secret(cfg)
    base = relay_base(cfg)
    print(f"свой сервер (relay): {base or 'адрес не задан — ncodex relay --url https://имя.onrender.com'}")
    print(f"  туннель сейчас: {cfg.get('tunnel')}")
    print(f"  секрет (RELAY_SECRET в Render): {sec}")
    print(f"  файлы сервера и инструкция: {relay_files_dir()}")
    if base:
        print(f"  ссылка MCP: {secret_url(base, str(cfg.get('token') or ''))}")
    if changed:
        print("изменено: " + "; ".join(changed))
        if local_health(int(cfg.get("port") or 8765)).get("app") == APP:
            print("ncodex запущен — перезапусти его (в окне «Перезапустить ncodex» или ncodex restart), "
                  "чтобы он подхватил изменения")
    if getattr(a, "check", False):
        if not base:
            return 1
        print("\nпроверяю сервер (если бесплатный Render спит — до минуты)…")
        bad = 0
        for lvl, text in relay_check_text(relay_check(cfg, detect_proxy(cfg))):
            print({"ok": "  ✓ ", "warn": "  ! ", "bad": "  ✗ "}[lvl] + text)
            bad += lvl == "bad"
        return 1 if bad else 0
    return 0


def _exe_version(argv: list[str]) -> str:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=10)
        return (r.stdout or r.stderr).strip().splitlines()[0][:120]
    except (OSError, subprocess.SubprocessError, IndexError):
        return "?"


def _qt_status() -> str:
    code = ("import importlib,sys\n"
            "for api in ('PySide6','PyQt6'):\n"
            "    try:\n"
            "        importlib.import_module(api+'.QtWebEngineWidgets'); m=importlib.import_module(api+'.QtCore')\n"
            "        print(api, getattr(m,'qVersion')()); sys.exit(0)\n"
            "    except Exception: pass\n"
            "sys.exit(1)")
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30,
                           env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def cmd_doctor(a) -> int:
    cfg = load_config()
    init_runtime(cfg)
    problems = [0]

    def ok(m):
        print(f"  ✓ {m}", flush=True)

    def warn(m):
        print(f"  ! {m}", flush=True)

    def bad(m):
        problems[0] += 1
        print(f"  ✗ {m}", flush=True)

    print(f"ncodex {VERSION} — диагностика\n\nсистема")
    ok(read_os_release() + ("" if IS_WIN else f", ядро {platform.release()}") + f", Python {platform.python_version()}")
    if not IS_WIN and not shutil.which("pacman"):
        warn("pacman не найден — ncodex сделан для CachyOS/Arch, но и тут должен работать")
    if CONFIG_PATH.exists():
        ok(f"конфиг: {CONFIG_PATH}")
    else:
        warn("конфига ещё нет — запусти ncodex setup")
    token = str(cfg.get("token") or "")
    if not token:
        bad("токен не задан — ncodex setup")
    if WS.roots:
        ok("папки и доступ: " + access_summary(cfg))
    else:
        bad("ни одна папка не открыта (roots / readonly_paths) — доступа к файлам нет")
    missing = [r for r in list(cfg.get("roots") or []) + list(cfg.get("readonly_paths") or [])
               if not os.path.exists(expand(r))]
    if missing:
        warn("таких папок нет: " + ", ".join(missing))
    if command_mode() == "sandbox":
        if SANDBOX["ok"]:
            ok("песочница bwrap для команд работает")
        else:
            bad(f"песочница не работает: {SANDBOX['why']}")
            if any(w in SANDBOX["why"].lower() for w in ("namespace", "uid map", "permission")):
                print("    попробуй: sudo sysctl kernel.unprivileged_userns_clone=1")
    else:
        ok(f"команды: {command_mode_description()}")
    tools = ((("rg", "winget install --id BurntSushi.ripgrep.MSVC"), ("git", "winget install --id Git.Git"))
             if IS_WIN else (("rg", "sudo pacman -S ripgrep"), ("git", "sudo pacman -S git"),
                             ("notify-send", "sudo pacman -S libnotify")))
    for exe, hint in tools:
        if shutil.which(exe):
            ok(f"{exe} есть")
        else:
            warn(f"нет {exe}: {hint}")
    if IS_WIN and command_mode() != "off":
        ok("оболочка для команд: " + win_shell_name())
    qt = _qt_status()
    if qt:
        ok(f"окно ncodex gui: {qt}")
    else:
        warn("нет PySide6/PyQt6 с QtWebEngine — ncodex gui откроет панель в браузере "
             + ("(для окна: py -m pip install --user PySide6)" if IS_WIN else
                "(для окна: sudo pacman -S pyside6 qt6-webengine)"))

    print("\nэкран агента (программы с окнами в фоне, как в Codex)")
    deps = {} if IS_WIN else screen_deps()
    if IS_WIN and screen_enabled() and command_mode() != "off":
        if SCREEN.get("error") and not screen_running():
            bad("экран агента не работает: " + str(SCREEN["error"]))
        else:
            ok("отдельный невидимый рабочий стол Windows (экспериментально)")
            wd = screen_deps()
            if wd.get("ocr"):
                ok("распознавание текста: tesseract (" + ", ".join(wd.get("ocr_langs") or []) + ")")
            else:
                warn("нет Tesseract — агент не сможет искать текст на экране: "
                     "winget install UB-Mannheim.TesseractOCR (при установке отметь Russian)")
            if wd.get("browser"):
                ok("браузер для экрана: " + wd["browser"])
            else:
                warn("не найден Chrome/Edge/Brave — открывать сайты на экране агента не получится")
    elif IS_WIN and command_mode() == "off" and screen_enabled():
        warn("не работает: выключены команды терминала")
    elif not screen_enabled():
        warn("выключен в настройках — программы с окнами из команд откроются у тебя на экране")
    elif command_mode() == "off":
        warn("не работает: выключены команды терминала")
    else:
        if deps["xvfb"]:
            ok("Xvfb есть")
        else:
            bad(f"нет Xvfb — экрана агента не будет: sudo pacman -S --needed {SCREEN_PKGS}")
        if deps["wm"]:
            ok(f"оконный менеджер: {deps['wm']}")
        else:
            warn("нет оконного менеджера — окна будут без рамок, диалоги могут прятаться: sudo pacman -S openbox")
        if deps["ocr"]:
            ok("распознавание текста (tesseract): " + ", ".join(deps["ocr_langs"]))
            if "rus" not in deps["ocr_langs"]:
                warn("tesseract без русского: sudo pacman -S tesseract-data-rus")
        else:
            warn("нет tesseract — ИИ-агент увидит экран только картинкой: "
                 "sudo pacman -S tesseract tesseract-data-eng tesseract-data-rus")
        if deps["browser"]:
            ok(f"браузер для страниц: {os.path.basename(deps['browser'])} (свой профиль, твои вкладки не трогает)")
        else:
            warn("браузер не найден — screen_open(url) не сработает: sudo pacman -S firefox")
        if not deps["dbus"]:
            warn("нет dbus-daemon — некоторые программы на экране агента будут ругаться")
        if deps["xvfb"] and (command_mode() != "sandbox" or SANDBOX["ok"]):
            _QUIET["on"] = True
            t0 = time.time()
            try:
                screen_ensure()
                fr = screen_grab()
                took = time.time() - t0
                with _XUse("view") as x:
                    wm_ok = _has_wm(x)
                ok(f"тестовый экран запустился за {took:.1f} с: {fr['W']}×{fr['H']}"
                   + (f", {SCREEN['wm_name']} работает" if wm_ok else "")
                   + (", в песочнице" if SCREEN.get("sandboxed") else ""))
                if deps["wm"] and not wm_ok:
                    warn(f"{deps['wm']} не запустился на экране агента — смотри журнал ncodex")
                if SCREEN.get("sandboxed") and not sandbox_nested_ok():
                    warn("внутри песочницы браузеры не могут включить свою защиту вкладок — ncodex запускает "
                         "их без неё (снаружи всё равно bwrap); обычно это из-за запрета user namespaces")
            except ToolError as e:
                bad(f"экран агента не запускается: {e}")
            finally:
                screen_stop()
                _QUIET["on"] = False

    print("\nсервер")
    port = int(cfg.get("port") or 8765)
    h = local_health(port)
    temp = None
    test_port = None
    if h.get("app") == APP:
        ok(f"ncodex запущен на 127.0.0.1:{port} (pid {h.get('pid')}, статус {h.get('status')})")
        test_port = port
    else:
        warn("ncodex сейчас не запущен — проверяю на временном порту")
        try:
            temp = Server(("127.0.0.1", 0), Handler)
            temp.mcp = McpServer()
            threading.Thread(target=temp.serve_forever, daemon=True).start()
            test_port = temp.server_address[1]
        except OSError as e:
            bad(f"не удалось запустить сервер: {e}")
    if test_port and token:
        _QUIET["on"] = True
        try:
            st, res = local_rpc(test_port, token, {
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": PROTOCOL_VERSIONS[0], "capabilities": {},
                           "clientInfo": {"name": "ncodex-doctor", "version": VERSION}}})
            _, res2 = local_rpc(test_port, token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            st3, _ = local_rpc(test_port, "not-the-right-token-123", {"jsonrpc": "2.0", "id": 3, "method": "ping"})
            ok(f"MCP отвечает: протокол {res['result']['protocolVersion']}, "  # type: ignore[index]
               f"инструментов {len(res2['result']['tools'])}")  # type: ignore[index]
            if st3 == 401:
                ok("запросы с чужим токеном отклоняются")
            else:
                bad(f"неверный токен не отклонён (HTTP {st3})")
        except Exception as e:  # noqa: BLE001
            bad(f"MCP отвечает неправильно: {e}")
        finally:
            _QUIET["on"] = False
    if temp:
        temp.shutdown()
        temp.server_close()

    print("\nсеть и Happ")
    tun = detect_tun()
    dev = route_dev()
    if tun:
        extra = f" — трафик в интернет идёт через {dev}" if dev in tun else (f", но маршрут в интернет через {dev}" if dev else "")
        ok(f"TUN-интерфейс: {', '.join(tun)}{extra}")
    else:
        warn("TUN-интерфейсов нет (Happ выключен или работает в режиме прокси)")
    found = detect_proxies()
    if found["socks"] or found["http"]:
        ok("локальный прокси: " + ", ".join(x for x in (found["socks"], found["http"]) if x))
    else:
        warn("локальный прокси Happ на стандартных портах (10808/10809) не найден")
    auth_ports = [p for p in COMMON_SOCKS if probe_socks5("127.0.0.1", p) == "auth"]
    if auth_ports:
        warn(f"SOCKS5 с паролем на портах {auth_ports}: для ngrok впиши в \"proxy\" "
             "socks5://логин:пароль@127.0.0.1:порт")
    proxy = detect_proxy(cfg)

    def trace(px):
        try:
            t = cloudflare_trace(px)
            return f"страна {t.get('loc', '?')}, IP {t.get('ip', '?')}", None
        except Exception as e:  # noqa: BLE001
            return None, str(e) or type(e).__name__

    direct, derr = trace(None)
    if direct:
        ok(f"выход в интернет {'(через TUN) ' if dev in tun else 'напрямую '}: {direct}")
    else:
        warn(f"Cloudflare напрямую недоступен ({derr})")
    if proxy:
        via, verr = trace(proxy)
        if via:
            ok(f"через прокси {proxy}: {via}")
        else:
            bad(f"прокси {proxy} не работает ({verr})")

    kind = str(cfg.get("tunnel") or "")
    print(f"\nтуннель: {kind}")
    if kind.startswith("cloudflared"):
        exe = find_exe("cloudflared")
        if exe:
            ok(_exe_version([exe, "--version"]))
        else:
            bad("cloudflared не установлен: " + ("winget install --id Cloudflare.cloudflared" if IS_WIN
                                                 else "sudo pacman -S cloudflared"))
        cf_fix = ("→ если без VPN Cloudflare открывается, добавь в Happ правило «напрямую» (direct) для "
                  "trycloudflare.com, argotunnel.com, cftunnel.com и IP 198.41.192.0/24, 198.41.200.0/24; "
                  "иначе выбери ngrok" if tun else "→ включи в Happ режим TUN или выбери ngrok")
        err = tls_probe("region1.v2.argotunnel.com", 7844, "h2.cftunnel.com")
        if err is None:
            ok("Cloudflare edge (TCP 7844, протокол http2) доступен")
        else:
            bad(f"Cloudflare edge :7844 недоступен ({err}) {cf_fix}")
        if kind == "cloudflared":
            try:
                st, _, _ = https_request("https://api.trycloudflare.com/", None, 8)
                ok(f"api.trycloudflare.com отвечает (HTTP {st})")
            except Exception as e:  # noqa: BLE001
                bad(f"api.trycloudflare.com недоступен ({e}) {cf_fix}")
            if any((HOME / ".cloudflared" / n).exists() for n in ("config.yml", "config.yaml")):
                warn("есть ~/.cloudflared/config.yml — quick tunnel может работать с ним криво; "
                     "если что, переименуй файл")
        elif not cfg.get("cloudflared_token"):
            bad("нет cloudflared_token — ncodex setup")
    elif kind == "ngrok":
        exe = find_exe("ngrok")
        if exe:
            ok(_exe_version([exe, "version"]))
        else:
            bad("ngrok не установлен: paru -S ngrok  (или ngrok.com/download)")
        if cfg.get("ngrok_authtoken") or detect_ngrok_authtoken():
            ok("ngrok authtoken задан")
        else:
            bad("нет ngrok authtoken — ncodex setup")
        err = tls_probe("connect.ngrok-agent.com", 443, proxy=proxy)
        if err is None:
            ok("серверы ngrok доступны " + (f"через {proxy}" if proxy else "напрямую"))
        else:
            bad(f"connect.ngrok-agent.com недоступен {'через ' + proxy if proxy else 'напрямую'} ({err})")
    elif kind == "relay":
        base = relay_base(cfg)
        if not base:
            bad("не задан адрес своего сервера — окно ncodex → Настройки → Туннель (или ncodex relay --url https://…)")
        elif len(str(cfg.get("relay_secret") or "")) < 24:
            bad("нет секрета для своего сервера — ncodex relay создаст и покажет его")
        else:
            print(f"  сервер: {base}  (если бесплатный Render спит, проверка займёт до минуты)")
            for lvl, text in relay_check_text(relay_check(cfg, proxy)):
                {"ok": ok, "warn": warn, "bad": bad}[lvl](text)
    elif kind == "none":
        warn("туннель выключен — облачные ИИ-клиенты не достучатся, работают только локальные")
    pub = h.get("public_url") if h.get("app") == APP else None
    if pub and kind != "none":
        res = None
        for px in (None, proxy):
            try:
                st, _, _ = https_request(pub.rstrip("/") + "/health", px, 12)
                res = st
                break
            except Exception as e:  # noqa: BLE001
                res = str(e)
            if not proxy:
                break
        if res == 200:
            ok(f"публичный адрес открывается: {mcp_url(pub)}")
        else:
            warn(f"публичный адрес с этого компьютера не открылся ({res}). бывает из-за DNS/VPN — "
                 "облачный ИИ при этом может достучаться; свежему quick tunnel нужно до минуты")
    print()
    if problems[0]:
        print(f"проблем: {problems[0]} — смотри ✗ выше")
    else:
        print("проблем не найдено ✨")
    return 1 if problems[0] else 0


def cmd_enable_win(a) -> int:
    if not CONFIG_PATH.exists():
        cmd_setup(argparse.Namespace(defaults=not stdin_tty()))
    cfg = load_config()
    port = int(cfg.get("port") or 8765)
    win_set_autostart(True)
    h = local_health(port)
    if h.get("app") == APP and not h.get("service"):
        print("ncodex уже запущен в окне (ncodex start / gui) — автозапуск включён, он сработает при следующем входе.")
        print("чтобы перейти в фон сейчас: закрой то окно и выполни ncodex restart")
        return 0
    if h.get("app") != APP:
        win_start_background()
    print("автозапуск включён: ncodex работает в фоне и стартует при входе в Windows.")
    print("жду адрес туннеля…", flush=True)
    wait_for_url(port, 45)
    return cmd_info(a)


def cmd_enable(a) -> int:
    if IS_WIN:
        return cmd_enable_win(a)
    if IS_MAC:
        if not CONFIG_PATH.exists():
            cmd_setup(argparse.Namespace(defaults=not stdin_tty()))
        cfg = load_config()
        port = int(cfg.get("port") or 8765)
        pl = launchd_plist_path()
        pl.parent.mkdir(parents=True, exist_ok=True)
        launchd_log_path().parent.mkdir(parents=True, exist_ok=True)
        pl.write_text(launchd_plist_text(), encoding="utf-8")
        domain = f"gui/{os.getuid()}"
        launchctl("bootout", f"{domain}/{LAUNCHD_LABEL}", quiet=True)
        rc = launchctl("bootstrap", domain, str(pl))
        if rc != 0:
            rc = launchctl("load", "-w", str(pl))
        if rc != 0:
            return rc
        print("autostart enabled via launchd: ncodex runs in background and starts at login.")
        wait_for_url(port, 45)
        return cmd_info(a)
    if not shutil.which("systemctl"):
        print("systemctl не найден — автозапуск через systemd недоступен")
        return 1
    if not CONFIG_PATH.exists():
        cmd_setup(argparse.Namespace(defaults=not stdin_tty()))
    cfg = load_config()
    port = int(cfg.get("port") or 8765)
    if local_health(port).get("app") == APP and not service_active():
        print("ncodex уже запущен в окне терминала (ncodex start) — закрой его и повтори ncodex enable")
        return 1
    up = unit_path()
    up.parent.mkdir(parents=True, exist_ok=True)
    up.write_text(unit_text(), encoding="utf-8")
    systemctl("daemon-reload")
    rc = systemctl("enable", "--now", UNIT)
    if rc != 0:
        return rc
    print("автозапуск включён: ncodex работает в фоне и стартует при входе в систему.")
    print("жду адрес туннеля…", flush=True)
    wait_for_url(port, 45)
    return cmd_info(a)


def cmd_disable(a) -> int:
    if IS_WIN:
        win_set_autostart(False)
        port = int(load_config().get("port") or 8765)
        if local_health(port).get("service"):
            win_stop_background(port)
        print("автозапуск выключен, фоновый ncodex остановлен.")
        return 0
    if IS_MAC:
        domain = f"gui/{os.getuid()}"
        launchctl("bootout", f"{domain}/{LAUNCHD_LABEL}", quiet=True)
        pl = launchd_plist_path()
        if pl.exists():
            pl.unlink()
        print("launchd autostart disabled, background ncodex stopped.")
        return 0
    rc = systemctl("disable", "--now", UNIT)
    if rc == 0:
        print("автозапуск выключен, фоновый ncodex остановлен.")
    return rc


def cmd_restart(a) -> int:
    if IS_WIN:
        port = int(load_config().get("port") or 8765)
        h = local_health(port)
        if h.get("app") == APP and not h.get("service"):
            print("ncodex запущен в окне (ncodex start / gui) — перезапусти его там.")
            return 1
        if not win_stop_background(port):
            print("не удалось остановить фоновый ncodex")
            return 1
        win_start_background()
        print("перезапускаю… (у quick tunnel будет новый адрес)", flush=True)
        wait_for_url(port, 45)
        return cmd_info(a)
    if IS_MAC:
        domain = f"gui/{os.getuid()}"
        rc = launchctl("kickstart", "-k", f"{domain}/{LAUNCHD_LABEL}")
        if rc != 0:
            return rc
        print("restarting… (quick tunnel URL will change)", flush=True)
        wait_for_url(int(load_config().get("port") or 8765), 45)
        return cmd_info(a)
    rc = systemctl("restart", UNIT)
    if rc != 0:
        return rc
    print("перезапускаю… (у quick tunnel будет новый адрес)", flush=True)
    wait_for_url(int(load_config().get("port") or 8765), 45)
    return cmd_info(a)


def cmd_status(a) -> int:
    if IS_WIN:
        h = local_health(int(load_config().get("port") or 8765))
        print("автозапуск: " + ("включён" if win_autostart_enabled() else "выключен"))
        print("фоновый ncodex: " + (("работает, pid " + str(h.get("pid"))) if h.get("service") else
                                    ("не запущен" + (" (ncodex работает в окне)" if h.get("app") == APP else ""))))
        print()
        return cmd_info(a)
    if IS_MAC:
        print("launchd autostart: " + ("enabled" if launchd_plist_path().exists() else "disabled"))
        print("service active: " + ("yes" if launchd_active() else "no"))
        print()
        return cmd_info(a)
    systemctl("--no-pager", "status", UNIT)
    print()
    return cmd_info(a)


def cmd_logs(a) -> int:
    if IS_WIN:
        path = win_service_log()
        if not path.exists():
            print(f"журнала ещё нет: {path}")
            return 1
        n = int(getattr(a, "n", 100) or 100)
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = collections.deque(f, maxlen=n)
            print("".join(lines), end="", flush=True)
            if not getattr(a, "follow", False):
                return 0
            try:
                while True:
                    line = f.readline()
                    if line:
                        print(line, end="", flush=True)
                    else:
                        time.sleep(0.5)
            except KeyboardInterrupt:
                return 0
    if IS_MAC:
        path = launchd_log_path()
        if not path.exists():
            print(f"log not created yet: {path}")
            return 1
        n = int(getattr(a, "n", 100) or 100)
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = collections.deque(f, maxlen=n)
            print("".join(lines), end="", flush=True)
            if not getattr(a, "follow", False):
                return 0
            try:
                while True:
                    line = f.readline()
                    if line:
                        print(line, end="", flush=True)
                    else:
                        time.sleep(0.5)
            except KeyboardInterrupt:
                return 0
    if not shutil.which("journalctl"):
        print("journalctl не найден")
        return 1
    argv = ["journalctl", "--user", "-u", UNIT, "-n", str(getattr(a, "n", 100) or 100), "--no-pager", "-o", "cat"]
    if getattr(a, "follow", False):
        argv.append("-f")
    try:
        return subprocess.call(argv)
    except KeyboardInterrupt:
        return 0


def cmd_uninstall(a) -> int:
    if not getattr(a, "yes", False) and stdin_tty():
        what = " вместе с настройками и историей изменений" if a.purge else ""
        if not ask_yes(f"удалить ncodex{what}?", False):
            return 1
    if IS_WIN:
        return cmd_uninstall_win(a)
    if IS_MAC:
        launchctl("bootout", f"gui/{os.getuid()}/{LAUNCHD_LABEL}", quiet=True)
        pl = launchd_plist_path()
        if pl.exists():
            pl.unlink()
        inst = HOME / "Library" / "Application Support" / "ncodex" / "app"
        shim = HOME / ".local" / "bin" / "ncodex"
        if shim.is_symlink() or shim.is_file():
            try:
                shim.unlink()
            except OSError:
                pass
        if inst.is_dir():
            shutil.rmtree(inst, ignore_errors=True)
        if a.purge:
            shutil.rmtree(HOME / "Library" / "Application Support" / "ncodex", ignore_errors=True)
        print("ncodex uninstalled.")
        return 0
    if shutil.which("systemctl"):
        systemctl("disable", "--now", UNIT, quiet=True)
        if unit_path().exists():
            unit_path().unlink()
            systemctl("daemon-reload", quiet=True)
    inst = HOME / ".local" / "share" / "ncodex"
    for p in (HOME / ".local" / "bin" / "ncodex", HOME / ".local" / "share" / "applications" / "ncodex.desktop",
              HOME / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "ncodex.svg",
              HOME / "Applications" / "ncodex.AppImage"):
        try:
            if p.is_symlink() or p.is_file():
                p.unlink()
        except OSError:
            pass
    if inst.is_dir() and (within(str(SCRIPT_PATH), os.path.realpath(inst)) or appimage_path()):
        shutil.rmtree(inst, ignore_errors=True)
    if a.purge:
        try:
            CONFIG_PATH.unlink()
        except OSError:
            pass
        for d in (CONFIG_DIR, STATE_DIR):  # только «свои» папки, чтобы не снести лишнего
            if d.name == APP and d.is_dir() and d.resolve() != HOME.resolve():
                shutil.rmtree(d, ignore_errors=True)
    print("ncodex удалён." + ("" if a.purge else f" настройки остались в {CONFIG_DIR}, история — в {STATE_DIR}"))
    print("подключение в своих ИИ-клиентах удали вручную в настройках Custom MCP.")
    return 0


BROWSERS_APP_MODE = ("chromium", "google-chrome-stable", "google-chrome", "brave", "brave-browser",
                     "vivaldi-stable", "vivaldi", "microsoft-edge-stable", "thorium-browser",
                     "yandex-browser-stable", "cromite")


def win_browsers() -> list[str]:
    out = []
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if not base:
            continue
        for rel in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe",
                    "BraveSoftware/Brave-Browser/Application/brave.exe", "Vivaldi/Application/vivaldi.exe",
                    "Yandex/YandexBrowser/Application/browser.exe", "Chromium/Application/chrome.exe"):
            c = Path(base) / rel
            if c.is_file() and str(c) not in out:
                out.append(str(c))
    return out


def native_desktop_app() -> Path | None:
    """Путь к лёгкому нативному WebView2-приложению ncodex-app.exe (если собрано)."""
    if not IS_WIN:
        return None
    cand = SCRIPT_PATH.parent / "bin" / "ncodex-app.exe"
    return cand if cand.is_file() else None


def close_native_desktop_app() -> None:
    """Аккуратно завершает нативное окно ncodex-app.exe при полном выходе из ncodex."""
    if not IS_WIN:
        return
    native = native_desktop_app()
    if native is None:
        return
    try:
        subprocess.Popen([str(native), "--quit"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **QUIET_WIN)
    except OSError:
        pass


def open_in_browser(url: str, app_mode: bool = True) -> bool:
    """Панель — в нативном WebView2-приложении ncodex-app.exe (если есть), иначе --app окном браузера."""
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
             **NEW_GROUP}
    if IS_WIN:
        if app_mode:
            native = native_desktop_app()
            if native is not None:
                try:
                    subprocess.Popen([str(native), "--url", url], **quiet)
                    return True
                except OSError:
                    pass
            for path in win_browsers():
                try:
                    subprocess.Popen([path, f"--app={url}"], **quiet)
                    return True
                except OSError:
                    continue
        if win_open(url):
            return True
        import webbrowser
        return webbrowser.open(url)
    if app_mode:
        for exe in BROWSERS_APP_MODE:
            path = shutil.which(exe)
            if path:
                try:
                    subprocess.Popen([path, f"--app={url}"], **quiet)
                    return True
                except OSError:
                    continue
    if shutil.which("xdg-open"):
        try:
            subprocess.Popen(["xdg-open", url], **quiet)
            return True
        except OSError:
            pass
    import webbrowser
    return webbrowser.open(url)


def ensure_config_quiet() -> dict:
    """Конфиг по умолчанию без вопросов (для запуска из меню приложений)."""
    cfg = load_config()
    if not CONFIG_PATH.exists() or not cfg.get("token"):
        cfg["token"] = cfg.get("token") or secrets.token_urlsafe(32)
        save_config(cfg)
    return cfg


def gui_in_browser(reason: str = "") -> int:
    if reason:
        print(f"окно ncodex недоступно: {reason}")
        print("  для десктопного окна ncodex: " + ("py -m pip install --user PySide6" if IS_WIN
                                                      else "sudo pacman -S pyside6 qt6-webengine"))
        print("  а пока открываю панель в браузере.\n", flush=True)
        if IS_WIN and not stdout_tty():
            notify("ncodex: окно недоступно", "Нет PySide6 — панель открыта в браузере. "
                   "Для окна: py -m pip install --user PySide6")
        elif not stdout_tty() and shutil.which("notify-send"):
            try:
                subprocess.Popen(["notify-send", "-a", "ncodex", "-i", "ncodex", "ncodex: окно недоступно",
                                  "Нет PySide6 / Qt WebEngine — панель открыта в браузере. "
                                  "Для окна: sudo pacman -S pyside6 qt6-webengine"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 **NEW_GROUP)
            except OSError:
                pass
    cfg = ensure_config_quiet()
    port = int(cfg.get("port") or 8765)
    h = local_health(port)
    if h.get("app") == APP:
        url = ui_url(h.get("ui_port"))
        if not url:
            print("запущен ncodex старой версии без панели — перезапусти его (ncodex restart)")
            return 1
        print(f"панель ncodex: {url}")
        open_in_browser(url)
        return 0

    def ready():
        url = ui_url(RUNTIME.get("ui_port"))
        if url:
            log(f"открываю панель: {url}")
            open_in_browser(url)

    return run_server(foreground=True, use_tunnel=True, on_ready=ready)


# ───────────────────────────── AppImage ─────────────────────────────
def appimage_path() -> str | None:
    """Путь к файлу AppImage, если ncodex запущен из него (иначе None)."""
    ai, ad = os.environ.get("APPIMAGE"), os.environ.get("APPDIR")
    if ai and ad and os.path.isfile(ai) and within(str(SCRIPT_PATH), os.path.realpath(ad)):
        return ai
    return None


def sync_data_dir() -> bool:
    """Из AppImage: положить копию программы в ~/.local/share/ncodex (её запускает служба и команда
    ncodex — так фоновой работе не нужен смонтированный AppImage). → True, если что-то обновилось."""
    changed = False
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for name in APP_FILES:
        src = SCRIPT_PATH.parent / name
        if not src.is_file():
            continue
        dst = DATA_DIR / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        data = src.read_bytes()
        try:
            if dst.read_bytes() == data:
                continue
        except OSError:
            pass
        tmp = dst.with_name(dst.name + ".tmp")
        tmp.write_bytes(data)
        try:
            os.chmod(tmp, 0o755 if name == "ncodex.py" else 0o644)
        except OSError:
            pass
        os.replace(tmp, dst)
        changed = True
    if changed:
        shutil.rmtree(DATA_DIR / "__pycache__", ignore_errors=True)
    return changed


def stable_script() -> Path:
    """Что прописывать в службу: сам скрипт, а при запуске из AppImage — его копию в ~/.local/share."""
    if not appimage_path():
        return SCRIPT_PATH
    sync_data_dir()
    return DATA_DIR / "ncodex.py"


def _desktop_quote(p: str) -> str:
    return f'"{p}"' if re.search(r'[\s"\\`$]', p) else p


def win_shortcut(lnk: Path, target: str, args: str, icon: str | None, workdir: str) -> bool:
    script = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:NC_LNK); "
              "$s.TargetPath = $env:NC_TARGET; $s.Arguments = $env:NC_ARGS; $s.WorkingDirectory = $env:NC_WD; "
              "$s.Description = 'MCP-мост для ИИ <-> компьютер'; "
              "if ($env:NC_ICON) { $s.IconLocation = $env:NC_ICON }; $s.Save()")
    try:
        lnk.parent.mkdir(parents=True, exist_ok=True)
        r = win_ps(script, {"NC_LNK": str(lnk), "NC_TARGET": target, "NC_ARGS": args, "NC_WD": workdir,
                            "NC_ICON": icon or ""})
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def win_start_menu() -> Path:
    return WIN_ROAMING / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def win_cmd_path(p: str) -> str:
    """Путь для .cmd-файла: начало — через %LOCALAPPDATA% и т.п., чтобы в файле не было русских букв
    из имени пользователя (cmd.exe читает .cmd в кодировке консоли, а не в UTF-8)."""
    for var in ("LOCALAPPDATA", "APPDATA", "USERPROFILE"):
        base = (os.environ.get(var) or "").rstrip("\\/")
        if base and os.path.normcase(p).startswith(os.path.normcase(base) + "\\"):
            return "%" + var + "%" + p[len(base):]
    return p


def win_broadcast_env() -> None:
    """Сообщить Windows, что переменные среды изменились: новые окна терминала увидят новый PATH."""
    try:
        import ctypes
        res = ctypes.c_size_t()
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 3000,
                                                 ctypes.byref(res))
    except Exception:  # noqa: BLE001
        pass


def win_add_to_path(d: Path) -> bool:
    """Добавить папку в PATH пользователя (реестр: HKCU, раздел Environment). → True, если добавлена."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as k:
            try:
                cur, kind = winreg.QueryValueEx(k, "Path")
            except FileNotFoundError:
                cur, kind = "", winreg.REG_EXPAND_SZ
            parts = [x for x in str(cur or "").split(";") if x]
            want = os.path.normcase(str(d).rstrip("\\/"))
            if any(os.path.normcase(os.path.expandvars(x).rstrip("\\/")) == want for x in parts):
                return False
            if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                kind = winreg.REG_EXPAND_SZ
            winreg.SetValueEx(k, "Path", 0, kind, ";".join(parts + [str(d)]))
    except OSError:
        return False
    win_broadcast_env()
    return True


def integrate_win(force: bool = False) -> list[str]:
    """Windows: команда ncodex (ncodex.cmd в BIN_DIR), ярлык в меню Пуск, обновление автозапуска."""
    done: list[str] = []
    script = SCRIPT_PATH
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    cmd = BIN_DIR / "ncodex.cmd"
    target = "%~dp0..\\ncodex.py" if script.parent == BIN_DIR.parent else win_cmd_path(str(script))
    text = f'@echo off\r\nchcp 65001 >nul\r\n"{win_cmd_path(sys.executable)}" "{target}" %*\r\n'
    try:
        old = cmd.read_text(encoding="utf-8")
    except OSError:
        old = ""
    if old != text:
        cmd.write_text(text, encoding="utf-8")
        done.append(f"команда: {cmd}")
    lnk = win_start_menu() / "ncodex.lnk"
    if force or not lnk.exists():
        ico = script.with_name("ncodex.ico")
        if win_shortcut(lnk, win_pythonw(), subprocess.list2cmdline([str(script), "background"]),
                        str(ico) if ico.is_file() else None, str(script.parent)):
            done.append(f"ярлык в меню Пуск (фон/трей): {lnk}")
    if win_autostart_enabled():
        win_set_autostart(True)             # путь к программе мог измениться
        done.append("автозапуск: путь обновлён")
    if win_add_to_path(BIN_DIR):
        done.append(f"PATH: добавлена папка {BIN_DIR} (команда ncodex заработает в новых окнах терминала)")
    return done


def cmd_uninstall_win(a) -> int:
    try:
        port = int(load_config().get("port") or 8765)
    except SystemExit:
        port = 8765
    try:
        win_set_autostart(False)
    except OSError:
        pass
    if local_health(port).get("app") == APP:
        win_stop_background(port)
    for p in (win_start_menu() / "ncodex.lnk", HOME / "Desktop" / "ncodex.lnk", BIN_DIR / "ncodex.cmd"):
        try:
            p.unlink()
        except OSError:
            pass
    # убрать BIN_DIR из PATH пользователя
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_ALL_ACCESS) as k:
            cur, typ = winreg.QueryValueEx(k, "Path")
            parts = [x for x in str(cur).split(";") if x and os.path.normcase(x.rstrip("\\")) !=
                     os.path.normcase(str(BIN_DIR))]
            winreg.SetValueEx(k, "Path", 0, typ, ";".join(parts))
    except OSError:
        pass
    if DATA_DIR.is_dir() and within(str(SCRIPT_PATH), os.path.realpath(DATA_DIR)):
        # сам себя удалить нельзя, пока запущен: удаляем после выхода
        subprocess.Popen(f'cmd /c ping -n 3 127.0.0.1 >nul & rmdir /s /q "{DATA_DIR}"', **NEW_GROUP)
    elif DATA_DIR.is_dir():
        shutil.rmtree(DATA_DIR, ignore_errors=True)
    if a.purge:
        try:
            CONFIG_PATH.unlink()
        except OSError:
            pass
        for d in (CONFIG_DIR, STATE_DIR):
            if d.name == APP and d.is_dir() and d.resolve() != HOME.resolve():
                shutil.rmtree(d, ignore_errors=True)
    print("ncodex удалён." + ("" if a.purge else f" настройки остались в {CONFIG_DIR}, история — в {STATE_DIR}"))
    print("подключение в своих ИИ-клиентах удали вручную в настройках Custom MCP.")
    return 0


def integrate(force: bool = False) -> list[str]:
    if IS_WIN:
        return integrate_win(force)
    """Ярлык в меню приложений, значок, команда ncodex и служба — под текущий способ запуска.
    force=False (автоматически при запуске окна из AppImage): только то, чего нет или что сломано."""
    done: list[str] = []
    ai = appimage_path()
    updated = sync_data_dir() if ai else False
    if updated:
        done.append(f"копия программы обновлена: {DATA_DIR}")
    script = DATA_DIR / "ncodex.py" if ai else SCRIPT_PATH
    # команда ncodex в ~/.local/bin
    link = BIN_DIR / "ncodex"
    cur_target = os.readlink(link) if link.is_symlink() else None
    if (cur_target is None and not link.exists()) or (cur_target is not None and (force or not link.exists())):
        if cur_target != str(script):           # чужой обычный файл с таким именем не трогаем
            BIN_DIR.mkdir(parents=True, exist_ok=True)
            if cur_target is not None:
                link.unlink()
            link.symlink_to(script)
            done.append(f"команда: {link} → {script}")
    # значок
    icon_src = SCRIPT_PATH.with_name("ncodex.svg")
    icon = HOME / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "ncodex.svg"
    if icon_src.is_file():
        try:
            same = icon.read_bytes() == icon_src.read_bytes()
        except OSError:
            same = False
        if not same:
            icon.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(icon_src, icon)
            done.append(f"значок: {icon}")
    # ярлык в меню
    desk = HOME / ".local" / "share" / "applications" / "ncodex.desktop"
    exe = ai or (str(link) if link.exists() else str(script))
    old = ""
    try:
        old = desk.read_text(encoding="utf-8")
    except OSError:
        pass
    m = re.search(r"^Exec=(\"[^\"]+\"|\S+)", old, re.M)
    old_exe = m.group(1).strip('"') if m else ""
    if force or not old or not old_exe or not os.path.exists(old_exe):
        text = (
            "[Desktop Entry]\nType=Application\nName=ncodex\nGenericName=MCP-мост для ИИ ↔ компьютер\n"
            "Comment=Универсальный MCP-мост для ИИ-агентов: лента действий, сообщения, экран, настройки\n"
            f"Exec={_desktop_quote(exe)} gui\nIcon=ncodex\nTerminal={'false' if _qt_status() else 'true'}\n"
            "StartupNotify=true\nStartupWMClass=ncodex\nCategories=Development;Utility;\n"
            "Keywords=mcp;codex;ai;agent;sculta;\n")
        if text != old:
            desk.parent.mkdir(parents=True, exist_ok=True)
            desk.write_text(text, encoding="utf-8")
            done.append(f"ярлык в меню: {desk} → {exe}")
            for cmd in (["update-desktop-database", str(desk.parent)],
                        ["gtk-update-icon-cache", "-q", "-t", str(icon.parent.parent.parent)]):
                if shutil.which(cmd[0]):
                    try:
                        subprocess.run(cmd, capture_output=True, timeout=20)
                    except (OSError, subprocess.SubprocessError):
                        pass
    # служба systemd: должна запускать существующий скрипт
    up = unit_path()
    if up.exists():
        try:
            cur = up.read_text(encoding="utf-8")
        except OSError:
            cur = ""
        new = unit_text()
        target_ok = str(script) in cur and os.path.exists(script)
        if new != cur and (force or updated or not target_ok):
            up.write_text(new, encoding="utf-8")
            systemctl("daemon-reload", quiet=True)
            done.append("служба: unit-файл обновлён")
        if updated and service_active():
            try:
                port = int(load_config().get("port") or 8765)
            except SystemExit:
                port = 8765
            if local_health(port).get("version") not in (None, VERSION):
                systemctl("restart", UNIT, quiet=True)
                done.append(f"фоновая служба перезапущена с версией {VERSION}")
    return done


def cmd_integrate(a) -> int:
    """Служебная (её вызывает install.sh): ярлык, значок, команда, служба."""
    for line in integrate(force=True):
        print("  " + line)
    return 0


def cmd_background(a) -> int:
    """Запустить ncodex строго в фоне (только служба + иконка в трее, без открытия окна)."""
    cfg = ensure_config_quiet()
    init_runtime(cfg)
    port = int(cfg.get("port") or 8765)
    h = local_health(port)
    if h.get("app") == APP:
        if stdout_tty():
            print("ncodex уже работает в фоне (открой окно через иконку в трее или ncodex gui).")
        elif IS_WIN:
            notify("ncodex уже работает в фоне", "Нажми на иконку в системном трее, чтобы открыть панель.")
        return 0
    if IS_WIN:
        ok = win_start_background()
        if not ok:
            if stdout_tty():
                print("не удалось запустить фоновый ncodex")
            return 1
        deadline = time.time() + 8.0
        while time.time() < deadline:
            if local_health(port, timeout=1.0).get("app") == APP:
                break
            time.sleep(0.25)
        if stdout_tty():
            print("ncodex запущен в фоне (иконка в системном трее; окно: клик по иконке или ncodex gui).")
        else:
            notify("ncodex запущен в фоне", "Иконка в системном трее — кликни по ней, когда понадобится окно.")
        return 0
    if shutil.which("systemctl") and unit_path().exists():
        return systemctl("start", UNIT, quiet=True)
    subprocess.Popen([sys.executable, str(stable_script()), "run"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **NEW_GROUP)
    return 0


def cmd_gui(a) -> int:
    if appimage_path():
        try:
            for line in integrate(force=False):
                log(line)
        except Exception as e:  # noqa: BLE001 — окно важнее ярлыков
            log(f"не удалось обновить ярлык/службу: {e}")
    if getattr(a, "browser", False):
        return gui_in_browser()
    native = native_desktop_app()
    if native is not None:
        cfg = ensure_config_quiet()
        port = int(cfg.get("port") or 8765)
        h = local_health(port)
        if h.get("app") != APP and IS_WIN:
            win_start_background()
            deadline = time.time() + 8.0
            while time.time() < deadline:
                h = local_health(port, timeout=1.0)
                if h.get("app") == APP and h.get("ui_port"):
                    break
                time.sleep(0.25)
        if h.get("app") == APP and h.get("ui_port"):
            url = ui_url(h.get("ui_port"))
            if url:
                open_in_browser(url, app_mode=True)
                return 0
        try:
            subprocess.Popen([str(native)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **NEW_GROUP)
            return 0
        except OSError:
            pass
    sys.path.insert(0, str(SCRIPT_PATH.parent))
    try:
        import ncodex_gui
    except ImportError as e:
        return gui_in_browser(f"нет файла ncodex_gui.py рядом с ncodex.py ({e})")
    try:
        return ncodex_gui.run(sys.modules[__name__], a)
    except ncodex_gui.NoQt as e:
        return gui_in_browser(str(e))


def cmd_write_unit(a) -> int:
    """Служебная: обновить unit-файл после обновления ncodex (его вызывает install.sh)."""
    if IS_WIN:
        if win_autostart_enabled():
            win_set_autostart(True)
        return 0
    up = unit_path()
    if not up.exists():
        return 0
    up.write_text(unit_text(), encoding="utf-8")
    systemctl("daemon-reload", quiet=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="ncodex",
        description="ncodex — подключает любого ИИ-агента с Custom MCP к этому компьютеру (MCP-сервер в духе Codex): "
                    "файлы, поиск, патчи, команды в песочнице, откат изменений.")
    p.add_argument("--version", action="version", version=f"ncodex {VERSION}")
    sub = p.add_subparsers(dest="cmd", metavar="команда")
    s = sub.add_parser("setup", help="мастер настройки (папки, команды, туннель, Happ)")
    s.add_argument("--defaults", action="store_true", help="без вопросов, настройки по умолчанию")
    s = sub.add_parser("start", help="запустить сервер и туннель в этом окне")
    s.add_argument("--no-tunnel", action="store_true", help="без туннеля, только локально")
    s = sub.add_parser("run", help="то же для systemd / автозапуска (без баннера)")
    s.add_argument("--service", action="store_true", help=argparse.SUPPRESS)
    for name in ("gui", "ui"):
        s = sub.add_parser(name, help="окно: панель ncodex (лента действий, сообщения, экран, настройки)"
                           if name == "gui" else "то же, что gui")
        s.add_argument("--browser", action="store_true", help="открыть панель в браузере вместо окна")
    for name in ("background", "bg"):
        sub.add_parser(name, help="запустить ncodex только в фоне (трей, без открытия окна)"
                       if name == "background" else "то же, что background")
    sub.add_parser("info", help="статус и ссылка MCP для подключения ИИ")
    sub.add_parser("url", help="напечатать секретную ссылку и скопировать её в буфер")
    s = sub.add_parser("relay", help="свой сервер с постоянным адресом (Render): адрес, секрет, проверка")
    s.add_argument("--url", help="адрес сервиса, например https://ncodex-relay.onrender.com (и включить этот туннель)")
    s.add_argument("--new-secret", action="store_true", help="создать новый секрет")
    s.add_argument("--check", action="store_true", help="проверить сервер")
    s = sub.add_parser("token", help="показать токен")
    s.add_argument("--rotate", action="store_true", help="сменить токен")
    sub.add_parser("doctor", help="диагностика: песочница, Happ, туннель, доступность")
    sub.add_parser("enable", help="автозапуск в фоне (" + ("при входе в Windows" if IS_WIN else "systemd --user") + ")")
    sub.add_parser("disable", help="выключить автозапуск")
    sub.add_parser("restart", help="перезапустить фоновую службу")
    sub.add_parser("status", help="состояние фоновой службы")
    s = sub.add_parser("logs", help="журнал фоновой службы")
    s.add_argument("-f", "--follow", action="store_true", help="следить за журналом")
    s.add_argument("-n", type=int, default=100, help="сколько строк показать")
    s = sub.add_parser("uninstall", help="удалить ncodex")
    s.add_argument("--purge", action="store_true", help="удалить и настройки, и историю изменений")
    s.add_argument("-y", "--yes", action="store_true", help="не спрашивать подтверждение")
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["_write-unit"]:
        return cmd_write_unit(None)
    if args[:1] == ["_integrate"]:
        return cmd_integrate(None)
    a = p.parse_args(args)
    handlers = {"setup": cmd_setup, "start": cmd_start, "run": cmd_run, "info": cmd_info, "url": cmd_url,
                "relay": cmd_relay,
                "token": cmd_token, "doctor": cmd_doctor, "enable": cmd_enable, "disable": cmd_disable,
                "restart": cmd_restart, "status": cmd_status, "logs": cmd_logs, "uninstall": cmd_uninstall,
                "gui": cmd_gui, "ui": cmd_gui, "background": cmd_background, "bg": cmd_background}
    if not a.cmd:
        # без аргументов: на Windows из ярлыка (без терминала) — запуск только в фоне/трее; в терминале — сервер
        display = IS_WIN or os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")
        if IS_WIN and not stdin_tty():
            a.cmd = "background"
        elif display and (appimage_path() or not stdin_tty()):
            a.cmd, a.browser = "gui", False
        else:
            a.cmd, a.no_tunnel = "start", False
    if a.cmd not in ("run", "setup") and sys.version_info < (3, 10):
        print("нужен Python 3.10 или новее")
        return 1
    try:
        return handlers[a.cmd](a) or 0
    except KeyboardInterrupt:
        print()
        return 130


