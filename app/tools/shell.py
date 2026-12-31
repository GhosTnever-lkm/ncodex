"""ncodex module: Proxy-cached command environment, Job runner, history & shell tools."""
from __future__ import annotations

# ───────────────────────────── команды и песочница ─────────────────────────────
def command_mode() -> str:
    mode = str(CFG.get("commands", "off" if IS_WIN else "sandbox")).lower()
    if IS_WIN and mode not in ("full", "off"):
        return "off"            # песочницы bwrap на Windows нет: без явного «full» команды выключены
    return mode if mode in ("sandbox", "full", "off") else "sandbox"


def _git_bash() -> str | None:
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"),
                 os.environ.get("ProgramFiles(x86)"), str(Path(os.environ.get("LOCALAPPDATA") or HOME) / "Programs")):
        if base:
            c = Path(base) / "Git" / "bin" / "bash.exe"
            if c.is_file():
                return str(c)
    return None


def win_shell() -> tuple[str, str | None]:
    """(вид, путь) оболочки для run_command на Windows."""
    want = str(CFG.get("shell") or "auto").strip().lower()
    if want == "cmd":
        return "cmd", os.environ.get("ComSpec") or shutil.which("cmd") or "cmd.exe"
    if want == "bash":
        b = _git_bash()
        if b:
            return "bash", b
    if want in ("auto", "pwsh", "bash") and shutil.which("pwsh"):
        return "pwsh", shutil.which("pwsh")
    return "powershell", shutil.which("powershell") or "powershell.exe"


def win_shell_desc() -> str:
    kind, path = win_shell()
    names = {"pwsh": "PowerShell 7 (pwsh)", "powershell": "Windows PowerShell 5.1", "cmd": "cmd.exe",
             "bash": "Git Bash (bash -lc)"}
    return f"{names.get(kind, kind)} - {path}; write commands for this shell (Windows paths like C:\\Users\\...)"


def win_shell_name() -> str:
    return {"pwsh": "PowerShell 7", "powershell": "Windows PowerShell", "cmd": "cmd.exe",
            "bash": "Git Bash"}.get(win_shell()[0], "PowerShell")


_PS_TMP_DIR = STATE_DIR / "tmp_ps"
_CMD_LOGS_DIR = STATE_DIR / "cmd_logs"
_PS_INLINE_MAX_CHARS = 3500
_BUILD_CMD_RE = re.compile(
    r"\b(dotnet|msbuild|npm|pnpm|yarn|bun|vite|tsc|webpack|esbuild|pytest|unittest|cargo|rustc|go\s+test|go\s+build|pip|uv|cmake|ninja|make|gradle|mvn)\b",
    re.I,
)
_DIAG_LINE_RE = re.compile(
    r"(?:\berror\b|\bwarning\b|\bfail(?:ed|ure)?\b|\bexception\b|\btraceback\b|\bassertionerror\b|\bfatal\b|\bcs\d{4}\b|\bts\d{4}\b|\berr!|\bpanic\b|FAILED|ERROR:)",
    re.I,
)


def _prune_old_files(folder: Path, pattern: str, max_age_sec: float, max_keep: int = 120) -> None:
    try:
        if not folder.is_dir():
            return
        cutoff = time.time() - max_age_sec
        files = sorted(folder.glob(pattern), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        for idx, fp in enumerate(files):
            try:
                if idx >= max_keep or fp.stat().st_mtime < cutoff:
                    fp.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass


def _write_temp_ps1(script: str) -> Path:
    """Сохраняет длинный PowerShell-скрипт во временный UTF-8-BOM файл (фикс [WinError 206])."""
    _PS_TMP_DIR.mkdir(parents=True, exist_ok=True)
    _prune_old_files(_PS_TMP_DIR, "*.ps1", max_age_sec=3600.0, max_keep=60)
    fp = _PS_TMP_DIR / f"cmd-{int(time.time() * 1000)}-{secrets.token_hex(4)}.ps1"
    # UTF-8 с BOM обязателен для Windows PowerShell 5.1, чтобы кириллица в -File читалась без искажений
    fp.write_text(script, encoding="utf-8-sig")
    return fp


def _extract_tmp_ps1(argv) -> Path | None:
    if not isinstance(argv, (list, tuple)):
        return None
    try:
        idx = argv.index("-File")
        cand = Path(str(argv[idx + 1]))
        if cand.parent.resolve() == _PS_TMP_DIR.resolve():
            return cand
    except (ValueError, IndexError, OSError):
        return None
    return None


def _is_build_or_test_log(command: str, raw_out: str) -> bool:
    if _BUILD_CMD_RE.search(command or ""):
        return True
    sample = raw_out[:4000] + "\n" + raw_out[-4000:]
    return bool(_DIAG_LINE_RE.search(sample)) and raw_out.count("\n") >= 40


def _condense_command_output(command: str, raw_out: str, rc: int | None, limit: int) -> str:
    """Сжимает длинный вывод сборки/тестов в компактную выжимку и сохраняет полный лог в STATE_DIR/cmd_logs/."""
    log_note = ""
    try:
        _CMD_LOGS_DIR.mkdir(parents=True, exist_ok=True)
        _prune_old_files(_CMD_LOGS_DIR, "*.log", max_age_sec=86400.0, max_keep=100)
        fp = _CMD_LOGS_DIR / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}.log"
        fp.write_text(raw_out, encoding="utf-8")
        log_note = str(fp)
    except OSError:
        log_note = "(failed to save log file)"

    lines = raw_out.splitlines()
    n_lines = len(lines)
    head_lines: list[str] = []
    for ln in lines[:20]:
        if ln.strip():
            head_lines.append(ln)
            if len(head_lines) >= 8:
                break

    tail_start = max(0, n_lines - 40)
    tail_lines = lines[tail_start:]

    diag_lines: list[str] = []
    seen_diag: set[str] = set()
    for idx, ln in enumerate(lines[:tail_start]):
        if _DIAG_LINE_RE.search(ln):
            key = ln.strip()[:200]
            if key and key not in seen_diag:
                seen_diag.add(key)
                diag_lines.append(f"L{idx + 1}: {ln[:300]}")
                if len(diag_lines) >= 80:
                    break

    parts: list[str] = []
    if head_lines:
        parts.append("--- head ---\n" + "\n".join(head_lines))
    if diag_lines:
        parts.append(f"--- diagnostics ({len(diag_lines)} unique error/warning/fail lines) ---\n" + "\n".join(diag_lines))
    if tail_lines:
        parts.append(f"--- tail (last {len(tail_lines)} of {n_lines} lines) ---\n" + "\n".join(tail_lines))

    condensed = "\n\n".join(parts)
    footer = (
        f"\n\n[ncodex compact log: {len(raw_out)} chars ({n_lines} lines) -> condensed; "
        f"full raw log saved to {log_note} — inspect with read_file or re-run with raw_output=true]"
    )
    budget = max(1500, limit - len(footer) - 80)
    if len(condensed) > budget:
        condensed = clip(condensed, budget, "condensed output")
    return condensed + footer


def win_shell_argv(command: str):
    kind, exe = win_shell()
    if kind == "cmd":
        return f'"{exe}" /d /s /c "chcp 65001>nul & {command}"'      # строкой: cmd.exe сам разбирает кавычки
    if kind == "bash":
        return [exe, "-lc", command]
    script = ("$ProgressPreference='SilentlyContinue'; "
              "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
              "$OutputEncoding=[System.Text.Encoding]::UTF8\n"
              + command +
              "\n$__ncodex_ok = $?; if ($LASTEXITCODE) { exit $LASTEXITCODE }; if (-not $__ncodex_ok) { exit 1 }")
    if len(script) > _PS_INLINE_MAX_CHARS:
        tmp_ps1 = _write_temp_ps1(script)
        return [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(tmp_ps1)]
    return win_ps_argv(script, exe=exe)


def command_mode_description() -> str:
    m = command_mode()
    if m == "off":
        if IS_WIN and str(CFG.get("commands") or "").lower() == "sandbox":
            return "disabled (the bwrap sandbox does not exist on Windows; the user can choose full mode)"
        return "disabled in settings"
    if m == "full":
        return ("enabled, unrestricted (runs as the user, like a normal terminal)"
                + (f"; shell: {win_shell_desc()}" if IS_WIN else ""))
    if SANDBOX["ok"]:
        return ("enabled inside a bwrap sandbox: commands see the same open folders as the file tools "
                "(read & write / read-only), /tmp and dev caches are writable, the rest of the home folder, "
                "/mnt, /media and secrets are hidden, system folders (/usr, /etc ...) are read-only; no sudo")
    return f"sandbox mode, but bwrap does not work ({SANDBOX['why']}) - commands will fail until fixed"


def check_sandbox() -> tuple[bool, str]:
    if IS_WIN:
        return False, "песочница bwrap есть только в Linux; на Windows команды работают в режиме full или выключены"
    bw = shutil.which("bwrap")
    if not bw:
        return False, "bubblewrap is not installed (sudo pacman -S bubblewrap)"
    try:
        r = subprocess.run([bw, "--ro-bind", "/", "/", "--dev", "/dev", "--unshare-pid", "--proc", "/proc",
                            "--die-with-parent", "--", "true"], capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    if r.returncode != 0:
        return False, (r.stderr.decode("utf-8", "replace").strip() or f"exit code {r.returncode}")[:300]
    if WS is None or not WS.roots:
        return True, "ok"
    # полный набор монтирований с текущими правилами доступа
    try:
        argv = sandbox_prefix(WS.roots[0]) + ["true"]
        r = subprocess.run(argv, capture_output=True, timeout=15,
                           env={"PATH": os.environ.get("PATH") or "/usr/bin:/bin", "HOME": str(HOME)})
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    if r.returncode != 0:
        err = r.stderr.decode("utf-8", "replace").strip() or f"exit code {r.returncode}"
        return False, ("bwrap could not apply the folder rules: " + err)[:300]
    return True, "ok"


def sandbox_nested_ok() -> bool:
    """Может ли программа внутри песочницы включить свою собственную (вложенное user namespace — так
    защищаются браузеры). Если нет, Firefox запускается без этой части защиты, Chromium — с --no-sandbox:
    иначе их вкладки падают. Снаружи всё равно остаётся bwrap."""
    if "nested" not in SANDBOX:
        un = shutil.which("unshare")
        if not un or not SANDBOX.get("ok"):
            return True                     # песочница ещё не проверена или не работает — решим потом
        ok = True
        try:
            r = subprocess.run(sandbox_prefix("/") + [un, "--user", "--map-root-user", "true"],
                               capture_output=True, timeout=15,
                               env={"PATH": os.environ.get("PATH") or "/usr/bin:/bin", "HOME": str(HOME)})
            ok = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
        SANDBOX["nested"] = ok
    return SANDBOX["nested"]


SANDBOX_HIDE = ("/media", "/mnt", "/run/media")
SANDBOX_SKIP = ("/proc", "/dev", "/sys")


def _depth(p: str) -> tuple[int, int]:
    p = p.rstrip("/") or "/"
    return (0 if p == "/" else p.count("/"), len(p))


def sandbox_prefix(cwd: str) -> list[str]:
    """Аргументы bwrap: система только для чтения; из домашней папки, /mnt и /media видно лишь
    то, что открыто правилами (как файловым инструментам); /tmp и кэши сборки — на запись."""
    rules = []          # (dest, src, kind) kind: rw | ro | hidden
    for p in dict.fromkeys([r for r, _ in WS.rules] + WS.hard):
        if any(within(p, x) for x in SANDBOX_SKIP):
            continue
        rules.append((p, p, WS.mode(p)))
    root_mode = next((k for d, _, k in rules if d == "/"), None)
    argv = [shutil.which("bwrap") or "bwrap",
            "--bind" if root_mode == "rw" else "--ro-bind", "/", "/",
            "--dev", "/dev", "--unshare-pid", "--proc", "/proc"]
    for t in ("/tmp", "/var/tmp"):
        if os.path.isdir(t):
            argv += ["--bind", t, t]
    for t in ("/tmp/.X11-unix", "/tmp/.ICE-unix"):       # чужие окна / ввод с клавиатуры
        if os.path.isdir(t):
            argv += ["--tmpfs", t]
    tops: list[str] = []
    if root_mode not in ("rw", "ro"):
        home_real = os.path.realpath(str(HOME))
        for t in ("/home", home_real) + SANDBOX_HIDE:
            rt = os.path.realpath(t)
            if rt != "/" and os.path.isdir(rt) and not any(within(rt, x) for x in tops):
                tops = [x for x in tops if not within(x, rt)] + [rt]
        for t in tops:
            argv += ["--tmpfs", t]
        if any(within(home_real, t) for t in tops):
            argv += ["--dir", home_real]
    open_paths = [d for d, _, k in rules if k in ("rw", "ro")]

    def visible(p: str) -> bool:
        return not any(within(p, t) for t in tops) or any(within(p, q) for q in open_paths)

    mounts = [r for r in rules if r[0] != "/"]
    extra_open: list[str] = []
    for r in CFG.get("sandbox_readable") or []:          # явно добавленное пользователем
        dest = os.path.normpath(expand(r))
        src = os.path.realpath(dest)
        if not os.path.exists(src) or "hidden" in (WS.mode(src), WS.mode(dest)):
            continue
        if visible(dest) or any(within(dest, q) for q in extra_open):
            continue
        mounts.append((dest, src, "ro"))
        extra_open.append(dest)
    open_paths += extra_open
    for w in CFG.get("sandbox_writable") or []:          # кэши сборки: только если и так видны
        dest = os.path.normpath(expand(w))
        src = os.path.realpath(dest)
        if not os.path.isdir(src) or "hidden" in (WS.mode(src), WS.mode(dest)) or not visible(dest):
            continue
        if WS.mode(dest) == "rw":
            continue
        mounts.append((dest, src, "rw"))
    seen: set[str] = set()
    gone: list[str] = []            # уже скрытые папки: внутри них монтировать нечего
    for dest, src, kind in sorted(mounts, key=lambda m: _depth(m[0])):
        if dest in seen or kind is None:
            continue
        seen.add(dest)
        if kind == "hidden":
            if not visible(dest) or any(within(dest, g) and not any(
                    within(dest, q) and within(q, g) and q != g for q in open_paths) for g in gone):
                continue
            if os.path.isdir(src) and not os.path.islink(src):
                argv += ["--tmpfs", dest]
                gone.append(dest)
            elif os.path.lexists(src):
                argv += ["--ro-bind", "/dev/null", dest]
        elif os.path.exists(src):
            argv += ["--bind" if kind == "rw" else "--ro-bind", src, dest]
    # сессионная шина D-Bus / systemd --user позволили бы выйти из песочницы (systemd-run --user)
    run_user = f"/run/user/{os.getuid()}"
    if os.path.isdir(run_user):
        argv += ["--tmpfs", run_user]
    n = SCREEN.get("display")
    if n is not None:                       # экран агента: его сокет X11 и профиль программ на нём
        sock = f"/tmp/.X11-unix/X{n}"
        if os.path.exists(sock):
            argv += ["--bind", sock, sock]
        prof = os.path.realpath(SCREEN_PROFILE)
        if os.path.isdir(prof):
            argv += ["--bind", prof, prof]
    return argv + ["--die-with-parent", "--chdir", cwd, "--"]


def build_argv(command: str, cwd: str) -> tuple[list[str], str | None]:
    if IS_WIN:
        mode = command_mode()
        if mode == "off":
            raise ToolError("Shell commands are disabled in ncodex settings (on Windows there is no sandbox; "
                            "the user can enable unrestricted mode: ncodex window -> Settings -> Commands -> full).")
        return win_shell_argv(command), cwd
    bash = shutil.which("bash")
    sh = [bash, "-lc", command] if bash else ["/bin/sh", "-c", command]
    mode = command_mode()
    if mode == "off":
        raise ToolError("Shell commands are disabled in ncodex settings.")
    if mode == "full":
        return sh, cwd
    if not SANDBOX["ok"]:
        raise ToolError(f"The command sandbox is unavailable: {SANDBOX['why']}. Install bubblewrap "
                        f"(sudo pacman -S bubblewrap) or set \"commands\": \"full\" in {CONFIG_PATH}.")
    return sandbox_prefix(cwd) + sh, None


_PROXY_CACHE_LOCK = threading.Lock()
_PROXY_CACHE: dict = {"at": 0.0, "val": {"socks": None, "http": None}}
PROXY_CACHE_TTL = 45.0


def invalidate_proxy_cache() -> None:
    """Сбрасывает кэш автоопределения локальных прокси."""
    with _PROXY_CACHE_LOCK:
        _PROXY_CACHE["at"] = 0.0


def detect_proxies(force: bool = False) -> dict:
    """Ищет локальные прокси (Happ по умолчанию: SOCKS5 10808, HTTP 10809).
    Использует параллельный быстрый опрос (150 мс) + TTL-кэш, чтобы не тормозить run_command на +10 с."""
    now = time.monotonic()
    if not force:
        with _PROXY_CACHE_LOCK:
            if _PROXY_CACHE["at"] > 0.0 and (now - _PROXY_CACHE["at"]) < PROXY_CACHE_TTL:
                return dict(_PROXY_CACHE["val"])

    found: dict[str, str | None] = {"socks": None, "http": None}
    socks_results: dict[int, str | None] = {}
    http_results: dict[int, bool] = {}

    def _check_socks(port: int) -> tuple[str, int, object]:
        return ("socks", port, probe_socks5("127.0.0.1", port, timeout=0.15))

    def _check_http(port: int) -> tuple[str, int, object]:
        return ("http", port, probe_http_proxy("127.0.0.1", port, timeout=0.15))

    total_workers = max(1, len(COMMON_SOCKS) + len(COMMON_HTTP))
    with concurrent.futures.ThreadPoolExecutor(max_workers=total_workers) as pool:
        futs = [pool.submit(_check_socks, p) for p in COMMON_SOCKS] + [pool.submit(_check_http, p) for p in COMMON_HTTP]
        for fut in futs:
            try:
                kind, port, res = fut.result(timeout=1.0)
                if kind == "socks":
                    socks_results[port] = res  # type: ignore[assignment]
                else:
                    http_results[port] = bool(res)
            except Exception:  # noqa: BLE001
                pass

    for port in COMMON_SOCKS:
        if socks_results.get(port) == "open":
            found["socks"] = f"socks5://127.0.0.1:{port}"
            break
    for port in COMMON_HTTP:
        if found["socks"] and found["socks"].endswith(f":{port}"):
            continue
        if http_results.get(port):
            found["http"] = f"http://127.0.0.1:{port}"
            break

    with _PROXY_CACHE_LOCK:
        _PROXY_CACHE["val"] = dict(found)
        _PROXY_CACHE["at"] = time.monotonic()
    return found


def command_env(sandbox: bool | None = None, screen: bool = False, user_desktop: bool = False) -> dict:
    """Окружение команд. screen=True: программы с окнами попадают на экран агента (невидимый рабочий стол),
    а не к пользователю; user_desktop=True (только режим full) — оставить экран и сеанс пользователя."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("NCODEX_") and k not in ("APPIMAGE", "APPDIR", "ARGV0", "OWD")}
    env.update({"TERM": "dumb", "NO_COLOR": "1", "CLICOLOR": "0", "PAGER": "cat", "GIT_PAGER": "cat",
                "SYSTEMD_PAGER": "", "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true", "EDITOR": "true",
                "VISUAL": "true", "PYTHONUNBUFFERED": "1", "NCODEX": "1"})
    if IS_WIN:
        env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
        env.pop("TERM", None)
    if command_mode() == "sandbox" if sandbox is None else sandbox:
        for k in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "SSH_AUTH_SOCK", "GPG_AGENT_INFO",
                  "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "SESSION_MANAGER"):
            env.pop(k, None)
        if not sandbox_nested_ok():
            env["MOZ_ASSUME_USER_NS"] = "0"     # иначе процессы вкладок Firefox падают на /proc/self/uid_map
    if CFG.get("commands_use_proxy"):
        manual = str(CFG.get("proxy") or "auto").strip()
        if manual.lower() not in ("auto", "off", "none", ""):
            http_p = socks_p = manual
        else:
            found = detect_proxies() if manual.lower() == "auto" else {"socks": None, "http": None}
            http_p = found["http"] or found["socks"]
            socks_p = found["socks"] or found["http"]
        if http_p:
            for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
                env[k] = http_p
            env["all_proxy"] = env["ALL_PROXY"] = re.sub(r"^socks5://", "socks5h://", socks_p or http_p)
            env["no_proxy"] = env["NO_PROXY"] = "localhost,127.0.0.1,::1"
    if screen and not user_desktop and screen_enabled() and shutil.which("Xvfb"):
        try:
            screen_ensure(wait_wm=False, quick=True)
            env = screen_env(env)
        except ToolError as e:
            log(f"экран агента недоступен: {e}")
            for k in ("DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "XAUTHORITY"):
                env.pop(k, None)        # окна команд не должны всплывать у пользователя
    return env


class Capped:
    """Буфер вывода: хранит начало и конец, середину выкидывает."""

    def __init__(self, cap: int):
        self.cap = max(2000, cap)
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0

    def add(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self.cap // 3 - len(self.head)
        if room > 0:
            self.head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self.tail += chunk
            keep = self.cap - self.cap // 3
            if len(self.tail) > keep:
                del self.tail[: len(self.tail) - keep]

    def text(self) -> str:
        skipped = self.total - len(self.head) - len(self.tail)
        mid = f"\n[... {skipped} bytes of output skipped ...]\n" if skipped > 0 else ""
        return self.head.decode("utf-8", "replace") + mid + self.tail.decode("utf-8", "replace")


_SPAWN_Q: queue.Queue = queue.Queue()
_SPAWN_T: dict = {"t": None}
_SPAWN_LOCK = threading.Lock()


def _spawner() -> None:
    while True:
        a, kw, box, ev = _SPAWN_Q.get()
        try:
            box["proc"] = subprocess.Popen(*a, **kw)
        except BaseException as e:  # noqa: BLE001
            box["err"] = e
        finally:
            ev.set()


def spawn(*a, **kw) -> subprocess.Popen:
    """Popen для процессов, которые должны пережить запрос: из одного долгоживущего потока.
    bwrap --die-with-parent (PR_SET_PDEATHSIG) срабатывает, когда завершается *поток*-родитель, —
    фоновые задачи, запущенные прямо из потока HTTP-запроса, погибали вместе с ним (код -9)."""
    if threading.current_thread() is threading.main_thread():
        return subprocess.Popen(*a, **kw)
    with _SPAWN_LOCK:
        if not _SPAWN_T["t"] or not _SPAWN_T["t"].is_alive():
            _SPAWN_T["t"] = threading.Thread(target=_spawner, daemon=True, name="spawner")
            _SPAWN_T["t"].start()
    box: dict = {}
    ev = threading.Event()
    _SPAWN_Q.put((a, kw, box, ev))
    ev.wait()
    if "err" in box:
        raise box["err"]
    return box["proc"]


def kill_tree(proc: subprocess.Popen, sig=signal.SIGTERM) -> None:
    if IS_WIN:
        job = getattr(proc, "_ncodex_job", None)
        if job:
            try:
                _K32.TerminateJobObject(job, 1)
                if sig == signal.SIGKILL:
                    _K32.CloseHandle(job)
                    proc._ncodex_job = None
            except Exception:  # noqa: BLE001
                pass
        elif proc.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, **QUIET_WIN)
        return
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def run_sync(command: str, cwd: str, timeout: int, user_desktop: bool = False, raw_output: bool = False) -> str:
    env = command_env(screen=True, user_desktop=user_desktop)       # раньше build_argv: экран нужен песочнице
    argv, popen_cwd = build_argv(command, cwd)
    tmp_ps1 = _extract_tmp_ps1(argv)
    t0 = time.time()
    limit = _out_limit()
    use_condense = (not raw_output) and bool(CFG.get("compact_cmd_output", True))
    buf = Capped(max(limit * 4, 262_144) if use_condense else limit)
    timed_out = False
    proc = None
    th = None
    stop_confirmed = False
    try:
        proc = win_job(subprocess.Popen(argv, cwd=popen_cwd, env=env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **NEW_GROUP))

        def reader():
            while True:
                chunk = proc.stdout.read1(65536)
                if not chunk:
                    break
                buf.add(chunk)

        th = threading.Thread(target=reader, daemon=True)
        th.start()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc, signal.SIGTERM)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                kill_tree(proc, signal.SIGKILL)
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    # Cancellation requested; never block indefinitely on an
                    # uninterruptible process or imply that it stopped.
                    pass
        stop_confirmed = proc.poll() is not None
        th.join(timeout=5)
        kill_tree(proc, signal.SIGKILL)  # добиваем возможных «сирот» в группе
    except OSError as exc:
        if proc is None:
            return ToolOutcome(f"Command could not start: {type(exc).__name__}: {exc}",
                               ok=False, error_code="command_not_started", message="Command did not start.",
                               retryable=True, execution_state="not_started", exit_code=None)
        raise
    finally:
        if proc is not None and proc.stdout is not None and (th is None or not th.is_alive()):
            try:
                proc.stdout.close()
            except OSError:
                pass
        if tmp_ps1 is not None:
            try:
                tmp_ps1.unlink(missing_ok=True)
            except OSError:
                pass
    dur = time.time() - t0
    if timed_out:
        status = (f"TIMED OUT after {timeout}s - cancellation requested; "
                  + ("process exited" if stop_confirmed else "process exit not confirmed")
                  + ". Outcome of effects unknown; do not automatically rerun. "
                    "For future long-running work use background=true")
    else:
        status = f"exit code {proc.returncode}"
    mode = " - sandbox" if command_mode() == "sandbox" else (" - " + win_shell()[0] if IS_WIN else "")
    raw_text = buf.text().rstrip()
    if use_condense and len(raw_text) > 6000 and (_is_build_or_test_log(command, raw_text) or len(raw_text) > limit):
        out = _condense_command_output(command, raw_text, proc.returncode, limit)
    elif len(raw_text) > limit:
        out = clip(raw_text, limit, "command output")
    else:
        out = raw_text
    text = f"$ {command}\n[cwd {cwd} - {status} - {dur:.1f}s{mode}]\n" + (out if out else "(no output)")
    rc = proc.returncode
    if timed_out:
        return ToolOutcome(text, ok=False, error_code="command_timeout",
                           message="Command timed out; effects may already have occurred.",
                           outcome_unknown=True, retryable=False, timed_out=True,
                           execution_state="finished" if stop_confirmed else "running_or_unknown",
                           exit_code=rc, process_exit_confirmed=stop_confirmed)
    return ToolOutcome(text, ok=rc == 0, error_code=None if rc == 0 else "command_nonzero_exit",
                       message=f"Command finished with exit code {rc}.", retryable=False,
                       timed_out=False, execution_state="finished", exit_code=rc)


JOBS: dict = {}
JOBS_LOCK = threading.Lock()
_JOB_COND = threading.Condition(JOBS_LOCK)
_JOB_PENDING = 0
_JOB_STOPPING = False
_JOB_BOOT = secrets.token_hex(8)
_MAX_BACKGROUND_JOBS = 8
_MAX_COMPLETED_JOBS = 256
_JOB_ARCHIVE_MAX = 4096
_JOB_ARCHIVE_TTL = 3*86400
_JOB_ARCHIVE_ORDER = collections.deque()
_JOB_ARCHIVE_PREPARED = False


def _reserve_background_job():
    global _JOB_PENDING
    with _JOB_COND:
        if _JOB_STOPPING:
            raise ToolError("Ncodex is stopping; no new background job can be started.",
                            error_code="server_stopping")
        running=sum(1 for j in JOBS.values() if j.proc.poll() is None and j.kind!="screen")
        if running+_JOB_PENDING>=_MAX_BACKGROUND_JOBS:
            raise ToolError("8 background jobs are running or starting. Stop some with job_kill first.",
                            error_code="job_capacity",retryable=True)
        _JOB_PENDING+=1


def _release_background_job():
    global _JOB_PENDING
    with _JOB_COND:
        _JOB_PENDING-=1
        _JOB_COND.notify_all()


class Job:
    counter = 0

    def __init__(self, command: str, cwd: str, env: dict | None = None, kind: str = "cmd",
                 user_desktop: bool = False, argv_override: tuple[list[str], str | None] | None = None):
        env = env if env is not None else command_env(screen=True, user_desktop=user_desktop)
        if argv_override is not None:
            argv, popen_cwd = argv_override
        else:
            argv, popen_cwd = build_argv(command, cwd)
        self._tmp_ps1 = _extract_tmp_ps1(argv)
        with JOBS_LOCK:
            Job.counter += 1
            self.id = f"job{Job.counter}"
        folder = STATE_DIR / "jobs"
        folder.mkdir(parents=True, exist_ok=True)
        self.log_path = folder / f"{datetime.now().strftime('%m%d-%H%M%S')}-{self.id}.log"
        self.logf = open(self.log_path, "wb")
        try:
            self.proc = win_job(spawn(argv, cwd=popen_cwd, env=env, stdin=subprocess.DEVNULL,
                                      stdout=self.logf, stderr=subprocess.STDOUT, **NEW_GROUP))
        except OSError:
            self.logf.close()
            if self._tmp_ps1 is not None:
                try:
                    self._tmp_ps1.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        self.command, self.cwd, self.kind = command, cwd, kind
        self.started, self.ended = time.time(), None
        try:
            threading.Thread(target=self._reap, daemon=True).start()
        except BaseException:
            # Constructor failure after a successful spawn must not orphan a process.
            try:self.stop()
            except Exception:
                log(f"Background job {self.id} could not be stopped after reaper startup failure.")
            raise

    def _reap(self) -> None:
        try:
            self.proc.wait()
        except Exception:  # noqa: BLE001
            pass
        self.poll()
        with JOBS_LOCK:
            _compact_job_locked(self)

    def poll(self):
        rc = self.proc.poll()
        if rc is not None and self.ended is None:
            self.ended = time.time()
            try:
                self.logf.close()
            except OSError:
                pass
            win_job_close(self.proc)
            if self._tmp_ps1 is not None:
                try:
                    self._tmp_ps1.unlink(missing_ok=True)
                except OSError:
                    pass
                self._tmp_ps1 = None
            BUS.emit("job", self.info())
        return rc

    def info(self) -> dict:
        rc = self.proc.poll()
        return {"id": self.id, "command": self.command, "cwd": self.cwd, "running": rc is None, "rc": rc,
                "started": self.started, "ended": self.ended, "kind": self.kind}

    def describe(self) -> str:
        rc = self.poll()
        runtime = (self.ended or time.time()) - self.started
        st = "running" if rc is None else f"finished, exit code {rc}"
        return f"{self.id}: {st}, {runtime:.0f}s, cwd {self.cwd}\n  $ {self.command[:300]}"

    def read(self, offset: int, max_chars: int) -> dict:
        try:
            size = self.log_path.stat().st_size
        except OSError:
            size = 0
        offset = max(0, min(offset, size))
        # Cursor is a byte offset. Never skip the first diagnostic implicitly.
        max_chars = max(1, int(max_chars))
        with open(self.log_path, "rb") as f:
            f.seek(offset)
            data = f.read(min(max_chars, size - offset))
        # Avoid splitting a UTF-8 code point at a page boundary.
        if data and offset + len(data) < size:
            try:
                data.decode("utf-8", "strict")
            except UnicodeDecodeError as exc:
                if exc.reason == "unexpected end of data" and exc.start > 0:
                    data = data[:exc.start]
        text = data.decode("utf-8", "replace")
        return {"text": text, "next": offset + len(data), "total": size,
                "has_more": offset + len(data) < size}

    def stop(self) -> None:
        if self.poll() is None:
            kill_tree(self.proc, signal.SIGTERM)
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                kill_tree(self.proc, signal.SIGKILL)
                self.proc.wait(timeout=5)
        self.poll()


class CompletedJob:
    """Compact read-only record. No process handles or buffered file objects."""
    __slots__ = ("id", "command", "cwd", "kind", "started", "ended", "log_path", "returncode")

    def __init__(self, job, rc: int) -> None:
        self.id, self.cwd, self.kind = job.id, job.cwd, job.kind
        self.command = job.command if len(job.command)<=4096 else job.command[:4096]+" [command truncated]"
        self.started, self.ended, self.log_path = job.started, job.ended, job.log_path
        self.returncode = rc

    # Existing registry consumers ask j.proc.poll() for running status.
    @property
    def proc(self):
        return self

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def stop(self) -> None:
        pass

    info = Job.info
    describe = Job.describe
    read = Job.read


def _job_archive_path(job_id):
    if not re.fullmatch(r"job[1-9][0-9]{0,15}",str(job_id)):
        return None
    return STATE_DIR/"job-cursors"/f"completed-{_JOB_BOOT}-{job_id}.json"


def _job_archive_dir():
    import stat
    folder=STATE_DIR/"job-cursors"
    folder.mkdir(parents=True,mode=0o700,exist_ok=True)
    st=os.lstat(folder)
    if (not stat.S_ISDIR(st.st_mode) or getattr(st,"st_file_attributes",0)&0x400
            or Path(os.path.realpath(folder)).parent!=Path(os.path.realpath(STATE_DIR))):
        raise OSError("Unsafe cursor metadata directory")
    return folder


def _job_prepare_archive_locked():
    global _JOB_ARCHIVE_PREPARED
    folder=_job_archive_dir()
    if not _JOB_ARCHIVE_PREPARED:
        # Job IDs are session-local; previous boot metadata is not applicable.
        # Delete only our exact recognized sidecars, never a job log.
        for old in folder.glob("completed-*.json"):
            if re.fullmatch(r"completed-[0-9a-f]{16}-job[1-9][0-9]{0,15}\.json",old.name) and not old.name.startswith(f"completed-{_JOB_BOOT}-"):
                try:
                    if not old.is_symlink() and Path(os.path.realpath(old)).parent==Path(os.path.realpath(folder)):
                        old.unlink()
                except OSError:pass
        _JOB_ARCHIVE_PREPARED=True
    return folder


def _job_prune_archives_locked():
    now=time.time()
    while _JOB_ARCHIVE_ORDER and (len(_JOB_ARCHIVE_ORDER)>_JOB_ARCHIVE_MAX
                                  or now-_JOB_ARCHIVE_ORDER[0][0]>_JOB_ARCHIVE_TTL):
        _,path=_JOB_ARCHIVE_ORDER.popleft()
        try:
            if Path(os.path.realpath(path)).parent==Path(os.path.realpath(STATE_DIR/"job-cursors")) and path.name.startswith(f"completed-{_JOB_BOOT}-"):
                path.unlink(missing_ok=True)
        except OSError:
            log("Could not prune expired job cursor metadata; original job logs retained.")


def _archive_job_locked(job):
    """Tiny sidecar allows old job_id byte cursors after in-memory eviction.
    Existing log bytes are not moved or deleted; startup retention remains unchanged.
    """
    p=_job_archive_path(job.id)
    if p is None:return False
    name=Path(job.log_path).name
    if not name.endswith("-"+job.id+".log"):
        return False
    folder=Path(os.path.realpath(STATE_DIR/"jobs"))
    if Path(os.path.realpath(job.log_path)).parent!=folder:
        return False
    # Do not add a second persistent copy of command strings (which can embed
    # credentials). Archived output cursors need the log and process metadata only.
    record={"id":job.id,"command":"[archived command; see local command history]","cwd":job.cwd,"kind":job.kind,
            "started":job.started,"ended":job.ended,"returncode":job.returncode,"log_name":name}
    try:
        _job_prepare_archive_locked()
        atomic_write(str(p),json.dumps(record,ensure_ascii=False,separators=(",",":")).encode("utf-8"))
        _JOB_ARCHIVE_ORDER.append((time.time(),p))
        _job_prune_archives_locked()
        return True
    except (OSError,TypeError,ValueError):
        # Eviction must stay bounded even on a full disk. The log itself is retained.
        return False


def _load_archived_job(job_id):
    p=_job_archive_path(job_id)
    if p is None:return None
    try:
        if not p.is_file():return None
        folder=Path(os.path.realpath(_job_archive_dir()))
        import stat
        st=os.lstat(p)
        if (not stat.S_ISREG(st.st_mode) or getattr(st,"st_file_attributes",0)&0x400
                or st.st_nlink!=1 or Path(os.path.realpath(p)).parent!=folder or st.st_size>16384 or time.time()-st.st_mtime>_JOB_ARCHIVE_TTL):
            return None
        rec=json.loads(p.read_text(encoding="utf-8"))
        name=rec["log_name"]
        if rec["id"]!=job_id or Path(name).name!=name or not name.endswith("-"+job_id+".log"):
            return None
        folder=Path(os.path.realpath(STATE_DIR/"jobs"))
        log_path=folder/name
        lst=os.lstat(log_path)
        if (not stat.S_ISREG(lst.st_mode) or getattr(lst,"st_file_attributes",0)&0x400
                or lst.st_nlink!=1 or Path(os.path.realpath(log_path)).parent!=folder):
            return None
        archived=object.__new__(CompletedJob)
        archived.id=job_id
        archived.command=str(rec["command"])[:300]
        archived.cwd=str(rec["cwd"])
        archived.kind=str(rec["kind"])
        archived.started=float(rec["started"])
        archived.ended=float(rec["ended"])
        archived.returncode=int(rec["returncode"])
        archived.log_path=log_path
        return archived
    except (OSError,ValueError,TypeError,KeyError):
        return None


def _trim_completed_jobs_locked():
    complete=[j for j in JOBS.values() if isinstance(j,CompletedJob)]
    if len(complete)<=_MAX_COMPLETED_JOBS:return
    for j in sorted(complete,key=lambda item:(item.ended,item.started))[:len(complete)-_MAX_COMPLETED_JOBS]:
        archived=_archive_job_locked(j)
        JOBS.pop(j.id,None)
        if not archived:
            log(f"Completed job {j.id} metadata archive unavailable; log retained.")


def _compact_job_locked(job, _cap=256):
    """Caller holds JOBS_LOCK; only replace completed objects, never touch a live process."""
    if not isinstance(job, Job) or job.ended is None or JOBS.get(job.id) is not job:
        return job
    rc = job.proc.poll()
    if rc is None:
        return job
    archived = CompletedJob(job, rc)
    JOBS[job.id] = archived
    # Avoid unnecessary sweeps on ordinary small registries.
    if len(JOBS)>_cap:
        _trim_completed_jobs_locked()
    return archived


def stop_all_jobs() -> None:
    global _JOB_STOPPING
    with _JOB_COND:
        _JOB_STOPPING=True
        jobs=list(JOBS.values())
    for j in jobs:
        try:
            j.stop()
        except Exception:
            pass
    # Admissions already reserved before shutdown will notice stopping before
    # launch, or stop their just-created process before releasing their slot.
    with _JOB_COND:
        deadline=time.monotonic()+10
        while _JOB_PENDING and time.monotonic()<deadline:
            _JOB_COND.wait(timeout=max(0,deadline-time.monotonic()))
        pending=_JOB_PENDING
        late=[j for j in JOBS.values() if j.proc.poll() is None]
    for j in late:
        try:j.stop()
        except Exception:pass
    if pending:
        log(f"{pending} background job admission(s) still resolving during shutdown.")


CMD_HIST_FILE = STATE_DIR / "command_history.jsonl"
_CMD_HIST_LOCK = threading.Lock()
_CMD_HIST_MAX_BYTES = 512 * 1024  # 512 КБ до ротации в .1


def _log_cmd(command: str, cwd, rc) -> None:
    """Дописывает выполненную команду в журнал команд (для command_history) с ротацией."""
    try:
        with _CMD_HIST_LOCK:
            CMD_HIST_FILE.parent.mkdir(parents=True, exist_ok=True)
            if CMD_HIST_FILE.exists():
                try:
                    if CMD_HIST_FILE.stat().st_size >= _CMD_HIST_MAX_BYTES:
                        backup = CMD_HIST_FILE.with_name(CMD_HIST_FILE.name + ".1")
                        try:
                            backup.unlink(missing_ok=True)
                        except OSError:
                            pass
                        os.replace(CMD_HIST_FILE, backup)
                except OSError:
                    pass
            entry = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "cwd": str(cwd), "cmd": command[:2000], "rc": rc}
            with open(CMD_HIST_FILE, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def tool_command_history(args: dict) -> str:
    limit = _int(args, "limit", 20, 1, 200)
    if not CMD_HIST_FILE.exists():
        return "История команд пуста."
    try:
        size = CMD_HIST_FILE.stat().st_size
        read_tail = min(size, 196 * 1024)
        with open(CMD_HIST_FILE, "rb") as fh:
            if size > read_tail:
                fh.seek(size - read_tail)
            raw = fh.read().decode("utf-8", errors="replace")
        lines = raw.splitlines()
        if size > read_tail and lines:
            lines = lines[1:]  # отбрасываем потенциально обрезанную первую строку
        lines = lines[-limit:]
    except OSError:
        return "История команд пуста."
    out = []
    for ln in lines:
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        out.append(f"{e.get('t')}  rc={e.get('rc')}  [{e.get('cwd')}]\n    $ {e.get('cmd')}")
    return "\n".join(out) or "История команд пуста."


def tool_list_windows(args: dict) -> str:
    """Список видимых окон: заголовок и программа (только чтение, содержимое окон не читается)."""
    ps = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
          "Get-Process | Where-Object { $_.MainWindowTitle -ne '' } | "
          "Select-Object ProcessName, Id, MainWindowTitle | Format-Table -AutoSize | Out-String -Width 200")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        raise ToolError(f"Не удалось получить список окон: {e}")
    out = r.stdout.decode("utf-8", errors="replace").strip()
    err = r.stderr.decode("utf-8", errors="replace").strip()
    return out or err or "Открытых окон не найдено."


try:                                        # управление окнами пользователя (необязательный модуль)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ncodex_win as _WIN
except Exception as _e:  # noqa: BLE001
    _WIN = None
    log(f"ncodex_win не загружен: {_e}")


def _sync_win_overlay(cfg: dict | None = None) -> None:
    if not _WIN or not hasattr(_WIN, "set_overlay_config"):
        return
    c = cfg if isinstance(cfg, dict) else (CFG if isinstance(CFG, dict) else {})
    try:
        _WIN.set_overlay_config(
            enabled=bool(c.get("win_overlay", True)),
            mode=str(c.get("win_control_mode") or "control"),
            speed=str(c.get("win_mouse_speed") or "fast"),
            takeover_guard=bool(c.get("win_takeover_guard", True)),
            idle_timeout_sec=float(c.get("win_overlay_idle_sec") or 15.0),
        )
    except Exception:
        pass


def _win_call(fn, args: dict):
    _sync_win_overlay()
    try:
        return fn(args)
    except _WIN.UIError as e:
        raise ToolError(str(e))


def tool_run_command(args: dict) -> str:
    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ToolError("command is required")
    cwd = WS.resolve(args.get("cwd"))
    if not os.path.isdir(cwd):
        raise ToolError(f"cwd is not a directory: {cwd}")
    user_desktop = _bool(args, "user_desktop")
    if user_desktop and command_mode() != "full":
        raise ToolError("user_desktop=true works only when shell commands run in full mode; in sandbox mode "
                        "programs cannot reach the user's desktop. Use the agent screen (screen_open) instead.")
    if _bool(args, "background"):
        _reserve_background_job()
        job=None
        try:
            _trk=CmdTrack(command,cwd)
            with JOBS_LOCK:
                if _JOB_STOPPING:
                    raise ToolError("Ncodex stopped before the background job was launched.",
                                    error_code="server_stopping")
            job=Job(command,cwd,user_desktop=user_desktop)
            with JOBS_LOCK:
                stopping=_JOB_STOPPING
                JOBS[job.id]=job
                _compact_job_locked(job)
            if stopping:
                try:
                    job.stop()
                    confirmed=job.proc.poll() is not None
                except Exception:
                    confirmed=False
                return ToolOutcome(f"Background job {job.id} was interrupted by shutdown. Do not replay automatically.",
                                   ok=False,error_code="server_stopping",retryable=False,
                                   outcome_unknown=True,job_id=job.id,
                                   execution_state="finished" if confirmed else "running_or_unknown")
        finally:
            _release_background_job()
        track_job(job,_trk)
        BUS.emit("job",job.info())
        time.sleep(1.5)
        first=job.read(0,4000)
        rc=job.proc.poll()
        text=(f"Started background job {job.id}.\n{job.describe()}\n--- output so far ---\n"
              f"{first['text'].rstrip() or '(no output yet)'}\n"
              f"[next_offset={first['next']}] Use job_output(job_id=\"{job.id}\", offset={first['next']}) "
              "for more output, job_kill to stop it.")
        return ToolOutcome(text,ok=rc in (0,None),error_code="command_nonzero_exit" if rc not in (0,None) else None,
                           execution_state="running" if rc is None else "finished",exit_code=rc,
                           job_id=job.id,next_offset=first["next"])
    default_timeout = int(CFG.get("command_timeout") or 45)
    timeout = _int(args, "timeout_sec", default_timeout, 1, int(CFG.get("command_max_timeout") or 90))
    raw_output = _bool(args, "raw_output")
    _trk = CmdTrack(command, cwd)
    out = run_sync(command, cwd, timeout, user_desktop, raw_output=raw_output)
    status = getattr(out, "status", None)
    m_rc = re.search(r" - exit code (-?\d+) - ", out[:2000])
    rc = status.get("exit_code") if isinstance(status, dict) else (int(m_rc.group(1)) if m_rc else None)
    _log_cmd(command, cwd, rc)
    text = str(out) + _trk.finish(rc)
    if isinstance(status, dict):
        return ToolOutcome(text, **status)
    return text


def _get_job(args: dict) -> Job | CompletedJob:
    job_id=str(args.get("job_id") or "").strip()
    with JOBS_LOCK:
        job=JOBS.get(job_id)
        if job is not None:
            return _compact_job_locked(job)
        known=", ".join(list(JOBS)[-30:]) or "none"
    archived=_load_archived_job(job_id)
    if archived is not None:
        return archived
    if re.fullmatch(r"job[1-9][0-9]{0,15}",job_id) and int(job_id[3:])<=Job.counter:
        raise ToolError(f"Job {job_id} is no longer in the recent registry and an archived output cursor is unavailable. Its log may remain in local history.",
                        error_code="job_expired")
    raise ToolError(f"Unknown job_id {job_id!r}. Recent jobs: {known}",error_code="unknown_job")


def tool_job_output(args: dict) -> str:
    if not str(args.get("job_id") or "").strip():
        with JOBS_LOCK:
            jobs = list(JOBS.values())
        if not jobs:
            return "No background jobs in this ncodex session."
        return "Recent background jobs (older completed jobs can be requested by ID until cursor metadata expires):\n" + "\n".join(j.describe() for j in jobs)
    job = _get_job(args)
    offset = _int(args, "offset", 0, 0)
    wait = _int(args, "wait_sec", 0, 0, 30)
    deadline = time.time() + wait
    while time.time() < deadline and job.poll() is None:
        try:
            if job.log_path.stat().st_size > offset:
                time.sleep(0.3)
                break
        except OSError:
            pass
        time.sleep(0.3)
    out = job.read(offset, _out_limit())
    rc = job.poll()
    text = (f"{job.describe()}\n--- output from offset {offset} ---\n"
            f"{out['text'].rstrip() or '(no new output)'}\n[next_offset={out['next']}]"
            + (f" More output available; continue at {out['next']}." if out.get("has_more") else ""))
    return ToolOutcome(text, ok=rc in (0, None),
                       error_code="command_nonzero_exit" if rc not in (0, None) else None,
                       message="Background job running." if rc is None else f"Background job exited {rc}.",
                       execution_state="running" if rc is None else "finished", exit_code=rc,
                       job_id=job.id, next_offset=out["next"], total_bytes=out.get("total"),
                       has_more=bool(out.get("has_more")))


def tool_job_kill(args: dict) -> str:
    job = _get_job(args)
    if job.poll() is not None:
        return f"{job.id} has already finished.\n{job.describe()}"
    job.stop()
    tail = job.read(max(0, job.read(0, 1)["next"] - 3000), 3000)["text"].rstrip()
    return f"Stopped {job.id}.\n{job.describe()}\n--- last output ---\n{tail or '(none)'}"


