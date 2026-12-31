"""ncodex module: OS primitives, portable paths, config, EventBus & Workspace ACL."""
from __future__ import annotations

# ───────────────────────────── Windows / macOS / Linux ─────────────────────────────
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
if not hasattr(signal, "SIGKILL"):
    signal.SIGKILL = signal.SIGTERM  # type: ignore[attr-defined]
if IS_WIN:
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001 — pythonw: потоков нет
            pass
_WIN_NO_WINDOW = 0x08000000
_WIN_NEW_GROUP = 0x00000200
_WIN_DETACHED = 0x00000008
_WIN_BREAKAWAY = 0x01000000
# «отдельная группа процессов»: на Linux — новая сессия, на Windows — своя группа и без окна консоли
NEW_GROUP: dict = ({"creationflags": _WIN_NEW_GROUP | _WIN_NO_WINDOW} if IS_WIN
                   else {"start_new_session": True})
QUIET_WIN: dict = {"creationflags": _WIN_NO_WINDOW} if IS_WIN else {}

if IS_WIN:
    # Фоновый ncodex работает под pythonw.exe без консоли: без этого флага каждая консольная программа
    # (rg, git, powershell, cloudflared…) на миг открывала бы своё чёрное окно.
    _popen_init = subprocess.Popen.__init__

    def _popen_no_window(self, *args, **kwargs):
        if not kwargs.get("creationflags"):
            kwargs["creationflags"] = _WIN_NO_WINDOW
        _popen_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = _popen_no_window  # type: ignore[method-assign]


def stdin_tty() -> bool:
    try:
        return bool(sys.stdin) and sys.stdin.isatty()
    except (AttributeError, ValueError, OSError):
        return False


def stdout_tty() -> bool:
    try:
        return bool(sys.stdout) and sys.stdout.isatty()
    except (AttributeError, ValueError, OSError):
        return False


if IS_WIN:
    import ctypes
    from ctypes import wintypes

    _K32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _K32.CreateJobObjectW.restype = wintypes.HANDLE
    _K32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _K32.SetInformationJobObject.restype = wintypes.BOOL
    _K32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _K32.AssignProcessToJobObject.restype = wintypes.BOOL
    _K32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _K32.TerminateJobObject.restype = wintypes.BOOL
    _K32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _K32.CloseHandle.restype = wintypes.BOOL
    _K32.CloseHandle.argtypes = [wintypes.HANDLE]
    _K32.OpenProcess.restype = wintypes.HANDLE
    _K32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _K32.WaitForSingleObject.restype = wintypes.DWORD
    _K32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _JOB_BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _JOB_EXT(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _JOB_BASIC), ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


def win_job(proc):
    """Windows: процесс и всё, что он запустит, — в отдельный Job Object. kill_tree убивает всё дерево,
    а при выходе ncodex дерево умирает само (аналог bwrap --die-with-parent / killpg на Linux)."""
    if not IS_WIN or proc is None:
        return proc
    try:
        job = _K32.CreateJobObjectW(None, None)
        if not job:
            return proc
        info = _JOB_EXT()
        info.BasicLimitInformation.LimitFlags = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _K32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        if _K32.AssignProcessToJobObject(job, int(proc._handle)):
            proc._ncodex_job = job
        else:
            _K32.CloseHandle(job)
    except Exception:  # noqa: BLE001
        pass
    return proc


def win_job_close(proc) -> None:
    """Закрывает дескриптор Windows Job Object после завершения процесса (устраняет утечку handle)."""
    if not IS_WIN or proc is None:
        return
    job = getattr(proc, "_ncodex_job", None)
    if job:
        proc._ncodex_job = None
        try:
            _K32.CloseHandle(job)
        except Exception:  # noqa: BLE001
            pass


def win_process_alive(handle) -> bool:
    return bool(handle) and _K32.WaitForSingleObject(handle, 0) != 0  # 0 = WAIT_OBJECT_0 (завершился)


def win_ps_argv(script: str, sta: bool = False, exe: str | None = None) -> list[str]:
    """PowerShell без профиля, скрипт через -EncodedCommand (никаких проблем с кавычками)."""
    exe = exe or shutil.which("powershell") or "powershell.exe"
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"] + \
        (["-STA"] if sta else []) + ["-EncodedCommand", enc]


def win_ps(script: str, env_extra: dict | None = None, wait: bool = True, timeout: float = 30,
           sta: bool = False):
    env = dict(os.environ, **(env_extra or {}))
    argv = win_ps_argv(script, sta=sta)
    if not wait:
        return subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, **NEW_GROUP)
    return subprocess.run(argv, env=env, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                          **QUIET_WIN)


def win_open(target: str) -> bool:
    try:
        os.startfile(target)  # type: ignore[attr-defined]
        return True
    except OSError:
        return False


VERSION = "2.3.0"
APP = "ncodex"
HOME = Path.home()
if IS_WIN:
    WIN_ROAMING = Path(os.environ.get("APPDATA") or HOME / "AppData" / "Roaming")
    WIN_LOCAL = Path(os.environ.get("LOCALAPPDATA") or HOME / "AppData" / "Local")
PORTABLE_DATA = Path(__file__).resolve().parent.parent / "data"
_HAS_PORTABLE = (PORTABLE_DATA / "config.json").is_file()
CONFIG_PATH = Path(
    os.environ.get("NCODEX_CONFIG")
    or (PORTABLE_DATA / "config.json" if _HAS_PORTABLE else
        WIN_ROAMING / APP / "config.json" if IS_WIN else
        Path(os.environ.get("XDG_CONFIG_HOME") or (HOME / "Library" / "Application Support" if IS_MAC else HOME / ".config")) / APP / "config.json")
)
CONFIG_DIR = CONFIG_PATH.parent
STATE_DIR = Path(
    os.environ.get("NCODEX_STATE")
    or (PORTABLE_DATA / "state" if _HAS_PORTABLE else
        WIN_LOCAL / APP if IS_WIN else
        Path(os.environ.get("XDG_STATE_HOME") or (HOME / "Library" / "Logs" if IS_MAC else HOME / ".local" / "state")) / APP)
)
SCRIPT_PATH = Path(os.path.realpath(__file__))
if IS_WIN:
    DATA_DIR = WIN_LOCAL / "Programs" / APP           # сюда установщик кладёт программу
    BIN_DIR = DATA_DIR / "bin"                         # ncodex.cmd (папка добавляется в PATH)
elif IS_MAC:
    DATA_DIR = HOME / "Library" / "Application Support" / APP / "app"
    BIN_DIR = HOME / ".local" / "bin"
else:
    DATA_DIR = HOME / ".local" / "share" / APP          # сюда install.sh кладёт программу
    BIN_DIR = HOME / ".local" / "bin"
APP_FILES = ("ncodex.py", "ncodex_gui.py", "ncodex_ui.html", "ncodex_inline.js", "ncodex.svg", "ncodex.ico",
             "ncodex_api_subagents.py", "ncodex_managers.py", "ncodex_mcp_hub.py", "ncodex_overlay.py", "ncodex_sculta.py", "ncodex_swarm.py",
             "ncodex_tray.py", "ncodex_win.py", "ncodex_win_scheduler.py", "ncodex_win_clipboard.py", "ncodex_win_input.py", "ncodex_winscreen.py",
             "ui/styles.css", "ui/i18n.js", "ui/icons.js", "ui/core.js", "ui/settings.js", "ui/web3d.js", "ui/swarm.js", "ui/cmdk.js", "ui/sculta3d.js",
             "ui/locales/en.json", "ui/locales/ru.json", "ui/locales/uk.json", "ui/locales/de.json",
             "ui/locales/fr.json", "ui/locales/es.json", "ui/locales/pt-BR.json", "ui/locales/pl.json",
             "ui/locales/tr.json", "ui/locales/zh-CN.json", "ui/locales/ja.json", "ui/locales/ko.json",
             "core/platform_config.py", "core/i18n.py", "core/journal.py", "core/desktop_cursors.py",
             "core/smart_context.py", "core/smart_context_parser.py", "core/project_structure.py", "core/compact_results.py", "core/transport_state.py", "core/project_watcher.py", "core/context_redaction.py",
             "tools/smart_context_tool.py", "tools/files.py", "tools/shell.py", "screen/x11_screen.py",
             "transport/network_mcp.py", "transport/tunnels.py",
             "ui_server/panel.py", "cli/commands.py",
             "README.md", "README-Windows.md",
             "relay/relay.py", "relay/requirements.txt", "relay/render.yaml", "relay/Dockerfile", "relay/README.md")
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_BODY = 32 * 1024 * 1024
UMASK = os.umask(0o022)
os.umask(UMASK)

# Встроенный список скрытых путей отключён по запросу пользователя.
DEFAULT_BLOCKED: list[str] = []


def default_config() -> dict:
    return {
        "host": "127.0.0.1",
        "port": 8765,
        "token": "",
        "roots": ["~"],                 # чтение и запись
        "readonly_paths": [],           # только чтение (более точное правило важнее)
        "read_only": False,
        "confirm_delete": False,
        "commands": "off" if IS_WIN else "sandbox",  # sandbox | full | off (на Windows песочницы нет)
        "shell": "auto",                # Windows: auto (pwsh, иначе powershell) | powershell | pwsh | cmd | bash
        "command_timeout": 45,
        "command_max_timeout": 90,      # Cloudflare рвёт HTTP-ответы дольше ~100 с
        "max_output_chars": 12000,
        "compact_cmd_output": True,     # сжимать длинные логи сборок/тестов с сохранением полного лога в файл
        "blocked_paths": list(DEFAULT_BLOCKED),
        "sandbox_writable": [
            "~/.cache", "~/.npm", "~/.cargo", "~/.rustup", "~/go", "~/.bun",
            "~/.local/share/pnpm", "~/.gradle", "~/.m2", "~/.local/share/virtualenvs",
        ],                              # кэши сборки: на запись командам, если папка им видна
        "sandbox_readable": [],         # что ещё показать только командам (только чтение); по умолчанию ничего
        "commands_use_proxy": False,
        "tunnel": "cloudflared",        # cloudflared | ngrok | relay | cloudflared-token | none
        "tunnel_fallbacks": [],       # explicit, configured stable endpoints only; off by default
        "cloudflared_protocol": "http2",
        "cloudflared_token": "",
        "ngrok_authtoken": "",
        "ngrok_domain": "",
        "relay_url": "",                # свой сервер (relay/relay.py, например на Render): https://имя.onrender.com
        "relay_secret": "",             # секрет для него (RELAY_SECRET); создаётся сам
        "public_url": "",
        "proxy": "auto",                # auto | off | socks5://127.0.0.1:10808 | http://127.0.0.1:10809
        "notify": True,
        "keep_changes_days": 14,
        "track_commands": True,         # запоминать, что создали команды агента (для «Откатить всю работу»)
        "track_dirs": [],               # ещё папки, где следить за новым (кроме открытых, Загрузок, ~/Applications …)
        "ui_port": 0,                   # панель ncodex (только 127.0.0.1); 0 = port + 1
        "notion_url": "https://www.notion.so/",
        "gui_proxy": "auto",            # окно ncodex: auto (TUN или прокси Happ) | off | socks5://…
        "gui_close": "ask",             # при закрытии окна: ask | stop | background
        "screen": "off" if IS_MAC else "on",          # экран агента — невидимый рабочий стол для программ с окнами: on | off
        "screen_size": "1280x800",
        "screen_sound": False,          # звук программ на экране агента (по умолчанию выключен)
        "screen_images": True,          # прикладывать снимки экрана к ответам (иначе только текст OCR)
        "screen_browser": "auto",       # браузер для screen_open(url): auto | firefox | chromium | путь
        "ai_email": "",                 # отдельный email-аккаунт для ИИ (используется только при ai_email_enabled=True)
        "ai_email_password": "",        # пароль от этого email (хранится в SECRET_KEYS)
        "ai_email_enabled": False,      # тумблер «разрешить ИИ пользоваться почтой»
        "tool_profile": "all",          # all | code | swarm | desktop | cad — экономия токенов на tools/list
        "ui_lang": "auto",              # auto | en | ru | uk | de | fr | es | pt-BR | pl | tr | zh-CN | ja | ko
        "win_overlay": IS_WIN,          # нативный 60-144fps Rust Skydive Overlay (только Windows)
        "win_control_mode": "control",  # control (два курсора + автовозврат мыши) | guide (только подсказки и стрелки)
        "win_mouse_speed": "fast",      # turbo | fast | normal | smooth | instant
        "win_takeover_guard": True,     # глобальный перехват: 2×Esc или Pause/Break (+ дёрг мыши при drag)
        "win_overlay_idle_sec": 15,     # автоскрытие липкого курсора ИИ после паузы (3..120 сек)
    }


# ───────────────────────────── утилиты ─────────────────────────────
_print_lock = threading.Lock()
_QUIET = {"on": False}


class EventBus:
    """Лента событий для панели ncodex (SSE): логи, действия агента, сообщения, статус."""

    def __init__(self):
        self.cond = threading.Condition()
        self.seq = 0
        self.boot = secrets.token_hex(4)
        self.events: collections.deque = collections.deque(maxlen=3000)

    def emit(self, kind: str, data) -> None:
        with self.cond:
            self.seq += 1
            self.events.append((self.seq, kind, data))
            self.cond.notify_all()

    def wait_since(self, seq: int, timeout: float) -> tuple[list, bool]:
        """События после seq; второе значение — часть событий уже вытеснена (клиенту нужен resync)."""
        with self.cond:
            if self.seq <= seq:
                self.cond.wait(timeout)
            if self.seq <= seq:
                return [], False
            evs = [e for e in self.events if e[0] > seq]
            return evs, bool(evs) and evs[0][0] > seq + 1


BUS = EventBus()
LOG_RING: collections.deque = collections.deque(maxlen=800)


def log(msg: str) -> None:
    if _QUIET["on"]:
        return
    entry = {"t": time.time(), "msg": msg}
    LOG_RING.append(entry)
    BUS.emit("log", entry)
    with _print_lock:
        try:
            print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
        except (OSError, ValueError):
            pass


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{int(n)} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def clip(text: str, limit: int, what: str = "output") -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    head = limit // 3
    tail = limit - head
    skipped = len(text) - head - tail
    return f"{text[:head]}\n\n[... {skipped} characters of {what} skipped ...]\n\n{text[-tail:]}"


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def within(path: str, root: str) -> bool:
    if IS_WIN:      # буква диска, обратные слэши, регистр не важен
        p = os.path.normcase(str(path)).rstrip("\\/")
        r = os.path.normcase(str(root)).rstrip("\\/")
        return p == r or p.startswith(r + "\\")
    if root == "/":
        return path.startswith("/")
    return path == root or path.startswith(root.rstrip("/") + "/")


def expand(p) -> str:
    return os.path.expandvars(os.path.expanduser(str(p)))


def atomic_write(path: str, data: bytes, like: str | None = None, verify=None) -> None:
    folder = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".ncodex-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if like and os.path.exists(like):
            shutil.copymode(like, tmp)
        else:
            os.chmod(tmp, 0o666 & ~UMASK)
        if verify:
            verify()
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def restore_copy(src: str, dst: str) -> None:
    folder = os.path.dirname(dst) or "."
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ncodex-", suffix=".tmp", dir=folder)
    os.close(fd)
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def decode_text(raw: bytes) -> tuple[str, bool]:
    """(текст, был ли BOM). Бросает UnicodeDecodeError для не-UTF-8."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8"), True
    return raw.decode("utf-8"), False


def newline_style(text: str) -> str:
    crlf = text.count("\r\n")
    return "\r\n" if crlf and crlf >= text.count("\n") - crlf else "\n"


def split_lines(text: str):
    nl = newline_style(text)
    trailing = text.endswith("\n")
    body = text[:-1] if trailing else text
    if nl == "\r\n" and trailing and body.endswith("\r"):
        body = body[:-1]
    lines = body.split("\n") if (body or trailing) else []
    if nl == "\r\n":
        lines = [ln[:-1] if ln.endswith("\r") else ln for ln in lines]
    return lines, nl, trailing


def join_lines(lines, nl: str, trailing: bool) -> str:
    if not lines:
        return ""
    return nl.join(lines) + (nl if trailing else "")


def make_diff(old: str, new: str, label: str, max_lines: int = 160) -> str:
    a, b = old.splitlines(), new.splitlines()
    if len(a) + len(b) > 40000:
        return f"(diff skipped: file is large; {len(a)} -> {len(b)} lines)"
    diff = list(difflib.unified_diff(a, b, fromfile=label, tofile=label, lineterm="", n=2))
    if not diff:
        return "(no textual changes)"
    if len(diff) > max_lines:
        rest = len(diff) - max_lines
        diff = diff[:max_lines] + [f"... ({rest} more diff lines not shown)"]
    return "\n".join(diff)


def read_os_release() -> str:
    if IS_WIN:
        return f"Windows {platform.release()} (build {platform.version()})"
    try:
        data = Path("/etc/os-release").read_text(encoding="utf-8", errors="replace")
        m = re.search(r'^PRETTY_NAME="?([^"\n]+)"?', data, re.M)
        return m.group(1) if m else "Linux"
    except OSError:
        return platform.system()


# ───────────────────────────── конфиг ─────────────────────────────
def load_config() -> dict:
    cfg = default_config()
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            raise SystemExit(f"не могу прочитать {CONFIG_PATH}: {e}")
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if not str(k).startswith("_")})
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(CONFIG_DIR, 0o700)
    except OSError:
        pass
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG_PATH)
    invalidate_proxy_cache()



class ToolOutcome(str):
    """Legacy text answer with a machine-readable result, including partial failure."""
    @staticmethod
    def _outcome_status(text, ok=True, error_code=None, message=None, retryable=False,
                        outcome_unknown=False, result_id=None, **fields):
        summary = str(message) if message is not None else str(text).split("\n", 1)[0][:500]
        return {"ok": bool(ok), "error_code": error_code, "message": summary,
                "retryable": bool(retryable), "outcome_unknown": bool(outcome_unknown),
                "result_id": result_id, **fields}

    def __new__(cls, text, *, ok=True, error_code=None, message=None, retryable=False,
                outcome_unknown=False, result_id=None, **fields):
        self = str.__new__(cls, str(text))
        self.status = ToolOutcome._outcome_status(text, ok, error_code, message, retryable,
                                      outcome_unknown, result_id, **fields)
        return self


class ToolError(Exception):
    def __init__(self, message="", *, error_code="tool_error", retryable=False,
                 outcome_unknown=False, result_id=None, **fields):
        super().__init__(message)
        self.status = ToolOutcome._outcome_status(message, False, error_code, message, retryable,
                                      outcome_unknown, result_id, **fields)


def _revision(path):
    if not os.path.lexists(path):
        return "missing"
    if not os.path.isfile(path) or os.path.islink(path):
        raise ToolError("Cannot determine a safe file revision: " + str(path),
                        error_code="not_regular_file")
    return sha256_file(path)


def _expect_revision(path, expected):
    if expected is None:
        return
    expected = str(expected).lower().removeprefix("sha256:")
    actual = _revision(path)
    if expected != actual:
        raise ToolError(f"Revision conflict: {path}; expected {expected}, current {actual}. Re-read before editing.",
                        error_code="revision_conflict", retryable=True, revision=actual)


def _reject_reparse(path):
    """Reject traversal through symbolic links or Windows reparse points for mutations."""
    import stat
    here = Path(os.path.abspath(path))
    for component in reversed((here, *here.parents)):
        try:
            info = os.lstat(component)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            raise ToolError(f"Refusing to mutate through symbolic link or reparse point: {component}",
                            error_code="unsafe_path")


def _mutation_path(path=None, *, base=None):
    """Validate current ACL and the lexical path before canonicalization."""
    if not WS.roots:
        raise ToolError("No folders are open to the AI agent.", error_code="permission_denied")
    raw = str(path).strip() if path is not None else ""
    raw = expand(raw or (base or WS.roots[0]))
    if not os.path.isabs(raw):
        raw = os.path.join(base or WS.roots[0], raw)
    raw = os.path.normpath(raw)
    # Validate ACL first, then check the original non-resolved path for links.
    resolved = WS.resolve(raw, follow_last=False, write=True)
    _reject_reparse(raw)
    if os.path.normcase(os.path.realpath(raw)) != os.path.normcase(resolved):
        raise ToolError("File path changed during validation; retry after refreshing.",
                        error_code="path_changed", retryable=True)
    return resolved


def _recheck_mutation(path):
    checked = _mutation_path(path)
    if os.path.normcase(checked) != os.path.normcase(path):
        raise ToolError("File path changed; re-read the target before retrying.",
                        error_code="path_changed", retryable=True)
    return checked


MODE_RANK = {"rw": 1, "ro": 2, "hidden": 3}
MODE_TEXT = {"rw": "read & write", "ro": "read-only", "hidden": "hidden"}


class Workspace:
    """Какие папки открыты для ИИ-агента: чтение и запись (roots), только чтение (readonly_paths),
    скрыто (blocked_paths + встроенный список секретов). Более точное (длинное) правило важнее;
    собственные файлы ncodex (конфиг с токеном, журнал) скрыты всегда."""

    def __init__(self, cfg: dict):
        self.read_only = bool(cfg.get("read_only"))
        self.rw: list[str] = []
        self.ro: list[str] = []
        self.hidden: list[str] = []
        for r in cfg.get("roots") or []:
            rp = os.path.realpath(expand(r))
            if os.path.isdir(rp) and rp not in self.rw:
                self.rw.append(rp)
        for r in cfg.get("readonly_paths") or []:
            rp = os.path.realpath(expand(r))
            if os.path.exists(rp) and rp not in self.ro:
                self.ro.append(rp)
        for b in list(DEFAULT_BLOCKED) + list(cfg.get("blocked_paths") or []):
            bp = os.path.realpath(expand(b))
            if bp not in self.hidden:
                self.hidden.append(bp)
        # Защита собственных файлов ncodex (config/state) отключена по запросу пользователя.
        # A derived code index can contain material from formerly readable files.
        # Unlike normal source files, its private storage must never be directly served.
        # Application-owned credential files and private backups stay hidden
        # even if the user grants a broad source workspace (UI retains its own access).
        state = Path(os.path.realpath(STATE_DIR))
        internal = [state/"smart-context", state/"changes", state/"transport-recovery", state/"job-cursors"]
        config = globals().get("CONFIG_PATH")
        if config is not None:
            config = Path(config)
            internal.extend((config,config.with_name(config.name+".tmp")))
            internal.extend(config.parent/name for name in (
                "mcp_servers.json","mcp_servers.json.tmp","mcp_tools_cache.json","mcp_tools_cache.tmp",
                "subagent_api_keys.json","subagent_api_keys.tmp","memory_db",
                "swarm_state.json","swarm_state.tmp","swarm_archive.json","swarm_archive.tmp","swarm_archives"))
        self.hard: list[str] = [os.path.realpath(h) for h in internal]

        # всё, что скрыто (для фильтров в поиске и обходах)
        self.blocked: list[str] = self.hidden + [h for h in self.hard if h not in self.hidden]
        # открытые папки верхнего уровня (папки из правил чтения/записи и только чтения)
        self.roots: list[str] = self.rw + [p for p in self.ro if p not in self.rw and os.path.isdir(p)]
        self.rules: list[tuple[str, str]] = ([(p, "rw") for p in self.rw] + [(p, "ro") for p in self.ro]
                                             + [(p, "hidden") for p in self.hidden])

    def mode(self, real: str) -> str | None:
        """rw / ro / hidden / None (вне открытых папок) для уже нормализованного пути."""
        if any(within(real, h) for h in self.hard):
            return "hidden"
        best, best_len = None, -1
        for p, m in self.rules:
            if within(real, p):
                n = len(p.rstrip("/\\"))
                if n > best_len or (n == best_len and MODE_RANK[m] > MODE_RANK[best]):
                    best, best_len = m, n
        if best == "rw" and self.read_only:
            return "ro"
        return best

    def is_blocked(self, real: str) -> bool:
        return self.mode(real) == "hidden"

    def in_roots(self, real: str) -> bool:
        return self.mode(real) in ("rw", "ro")

    def protected_inside(self, folder: str) -> list[str]:
        """Скрытые / только для чтения пути внутри папки (её нельзя целиком удалить или перенести)."""
        out = []
        for p, m in self.rules + [(h, "hidden") for h in self.hard]:
            if m != "rw" and p != folder and within(p, folder) and os.path.lexists(p) and p not in out:
                out.append(p)
        return out

    def describe(self) -> list[str]:
        """Правила доступа строками для workspace_info / doctor."""
        out = []
        for p in self.rw:
            out.append(f"  - {p}  ({MODE_TEXT['ro'] if self.read_only else MODE_TEXT['rw']})")
        for p in self.ro:
            if p not in self.rw:
                out.append(f"  - {p}  (read-only)")
        default = {os.path.realpath(expand(b)) for b in DEFAULT_BLOCKED}
        user_hidden = [h for h in self.hidden if h not in default]
        for h in user_hidden:
            out.append(f"  - {h}  (hidden)")
        return out

    def resolve(self, p=None, *, base: str | None = None, follow_last: bool = True,
                write: bool = False) -> str:
        if not self.roots:
            raise ToolError("No folders are open to the AI agent (ncodex window -> Settings -> Folders).")
        raw = "" if p is None else str(p).strip()
        start = base or self.roots[0]
        if raw == "":
            raw = start
        raw = expand(raw)
        if not os.path.isabs(raw):
            raw = os.path.join(start, raw)
        raw = os.path.normpath(raw)
        if follow_last:
            real = os.path.realpath(raw)
        else:
            parent, name = os.path.split(raw)
            real = os.path.join(os.path.realpath(parent), name) if name else os.path.realpath(raw)
        m = self.mode(real)
        if m is None:
            raise ToolError(
                f"Path is outside the folders open to the AI agent: {raw}\nOpen folders: {', '.join(self.roots)}"
                "\nThe user can open more folders in the ncodex window (Settings -> Folders and access)."
            )
        if m == "hidden":
            raise ToolError(f"This path is hidden by ncodex settings (secrets / private data): {raw}")
        if write and m == "ro":
            why = ("ncodex is in read-only mode" if self.read_only
                   else "this folder is marked read-only for the AI agent")
            raise ToolError(f"Read-only: {raw} ({why}). Nothing was changed. If a change is really needed, "
                            "ask the user; they can allow writes in the ncodex window "
                            "(Settings -> Folders and access).")
        return real


def access_summary(cfg: dict) -> str:
    """Правила доступа по-русски одной строкой: «~ (запись), ~/Documents (чтение), ~/Taxes (скрыта)»."""
    default = set(DEFAULT_BLOCKED)
    parts = [f"{r} ({'чтение' if cfg.get('read_only') else 'запись'})" for r in cfg.get("roots") or []]
    parts += [f"{r} (чтение)" for r in cfg.get("readonly_paths") or [] if r not in (cfg.get("roots") or [])]
    parts += [f"{r} (скрыта)" for r in cfg.get("blocked_paths") or [] if r not in default]
    return ", ".join(parts) or "нет"


