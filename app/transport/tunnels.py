"""ncodex module: Outbound tunnels (cloudflared, ngrok, custom WebSocket relay)."""
from __future__ import annotations

# ───────────────────────────── туннель в интернет ─────────────────────────────
TRY_URL = re.compile(r"https://[a-z0-9]+(?:-[a-z0-9]+)+\.trycloudflare\.com")


def find_exe(name: str) -> str | None:
    p = shutil.which(name)
    if p:
        return p
    if IS_WIN:
        dirs = [BIN_DIR, DATA_DIR, WIN_LOCAL / "Microsoft" / "WinGet" / "Links", HOME / "scoop" / "shims",
                Path(os.environ.get("ProgramData") or "C:/ProgramData") / "chocolatey" / "bin"]
        for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
            if base:
                dirs.append(Path(base) / name)
        for d in dirs:
            c = d / (name + ".exe")
            if c.is_file():
                return str(c)
        pkgs = WIN_LOCAL / "Microsoft" / "WinGet" / "Packages"
        try:
            for c in pkgs.glob(f"*/{name}.exe"):
                return str(c)
        except OSError:
            pass
        return None
    for d in (HOME / ".local" / "bin", HOME / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path("/opt") / name):
        c = d / name
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


def detect_ngrok_authtoken() -> str:
    extra = ([WIN_LOCAL / "ngrok" / "ngrok.yml"] if IS_WIN else [])
    for p in extra + [HOME / ".config" / "ngrok" / "ngrok.yml", HOME / ".ngrok2" / "ngrok.yml"]:
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            continue
        m = re.search(r"^\s*authtoken:\s*['\"]?([A-Za-z0-9_\-]{20,})", text, re.M)
        if m:
            return m.group(1)
    return os.environ.get("NGROK_AUTHTOKEN", "")


def mcp_url(base: str) -> str:
    return base.rstrip("/") + "/mcp"


def secret_url(base: str, token: str | None = None) -> str:
    return base.rstrip("/") + "/mcp/" + (token or current_token())


def connect_block(base: str, token: str) -> str:
    return "\n".join([
        "подключение в ИИ-клиенте (Custom MCP / Streamable HTTP):",
        f"  вариант 1, одной строкой:  {secret_url(base, token)}",
        f"  вариант 2, адрес:          {mcp_url(base)}",
        f"             заголовок:      Authorization: Bearer {token}",
    ])


_WIN_TOAST = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$x = $t.GetElementsByTagName('text')
$x.Item(0).AppendChild($t.CreateTextNode($env:NCODEX_T)) > $null
$x.Item(1).AppendChild($t.CreateTextNode($env:NCODEX_B)) > $null
$n = [Windows.UI.Notifications.ToastNotification]::new($t)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show($n)
"""


def notify(title: str, body: str) -> None:
    if not CFG.get("notify", True):
        return
    if IS_WIN:
        try:
            win_ps(_WIN_TOAST, {"NCODEX_T": title[:200], "NCODEX_B": body[:900]}, wait=False)
        except OSError:
            pass
        return
    if IS_MAC:
        osa = shutil.which("osascript")
        if osa:
            esc = lambda s: str(s).replace("\\", "\\\\").replace('"', '\\"')[:220]
            script = f'display notification "{esc(body)}" with title "{esc(title)}"'
            try:
                subprocess.Popen([osa, "-e", script], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **NEW_GROUP)
            except OSError:
                pass
        return
    exe = shutil.which("notify-send")
    if not exe:
        return
    try:
        subprocess.Popen([exe, "-a", "ncodex", "-i", "network-server", title, body],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         **NEW_GROUP)
    except OSError:
        pass


def announce(url: str, foreground: bool, prev_url: str = "", local_only: bool = False) -> None:
    before = STATE.get("public_url") or prev_url
    same_process_same_url = STATE.get("public_url") == url
    STATE["public_url"] = url
    STATE["status"] = "online"
    BUS.emit("status", status_info())
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "public_url").write_text(url + "\n", encoding="utf-8")
    except OSError:
        pass
    if same_process_same_url:
        log("туннель снова на связи, адрес прежний")
        return
    changed = bool(before) and before != url
    if foreground:
        bar = "─" * 74
        out = [bar, "✅ ncodex запущен без туннеля" if local_only else "✅ ncodex на связи",
               connect_block(url, current_token())]
        if changed and not local_only:
            out.append("  ⚠ адрес изменился — обнови ссылку в подключённом ИИ-клиенте")
        if CFG.get("tunnel") == "cloudflared" and not local_only:
            out.append("  (адрес quick tunnel живёт, пока работает ncodex; для постоянного — ngrok, см. README)")
        out.append(bar)
        with _print_lock:
            print("\n".join(out), flush=True)
    else:
        log(f"адрес MCP: {mcp_url(url)}  (полная секретная ссылка: ncodex info или ncodex url)")
    if not local_only:
        if changed:
            notify("ncodex: адрес изменился", f"{mcp_url(url)}\nобнови подключение в ИИ-клиенте — ncodex url скопирует ссылку")
        else:
            notify("ncodex на связи", mcp_url(url))


def _safe_tunnel_diagnostic(value):
    text=str(value)
    for key in ("relay_secret","cloudflared_token","ngrok_authtoken","token"):
        private=str(CFG.get(key) or "")
        if private:
            text=text.replace(private,"[redacted]")
    text=re.sub(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+",r"\1[redacted]",text)
    text=re.sub(r"(?i)\b((?:https?|socks5h?)://)[^/\s@]+@",r"\1[redacted]@",text)
    return text[:1000]


class Tunnel(threading.Thread):
    """Держит cloudflared / ngrok запущенным и вытаскивает из его вывода публичный адрес."""

    def __init__(self, port: int, on_url, kind=None):
        super().__init__(daemon=True, name="tunnel")
        self.kind = str(kind or CFG.get("tunnel") or "cloudflared").lower()
        self.port = port
        self.on_url = on_url
        self.proc: subprocess.Popen | None = None
        self.stop_evt = threading.Event()
        self.tail: collections.deque = collections.deque(maxlen=60)
        self.ngrok_flag = "--url"
        self.ngrok_cfg_version = 3
        self.seen_errors: dict = {}

    def stop(self) -> None:
        self.stop_evt.set()
        p = self.proc
        if p and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()
            except OSError:
                pass

    def run(self) -> None:
        delay = 3
        while not self.stop_evt.is_set():
            t0 = time.time()
            try:
                self.run_once()
            except Exception as e:  # noqa: BLE001
                log(f"туннель: {_safe_tunnel_diagnostic(e)}")
                self.tail.append(_safe_tunnel_diagnostic(e))
            if self.stop_evt.is_set():
                break
            set_status("tunnel down")
            callback=getattr(self,"on_failure",None)
            if callback:
                callback()
            if time.time() - t0 > 120:
                delay = 3
            retry_now = self.explain_failure()
            wait = 1 if retry_now else delay
            log(f"туннель отключился — перезапуск через {wait} с")
            if self.stop_evt.wait(wait):
                break
            if not retry_now:
                delay = min(delay * 2, 60)

    def env(self) -> dict:
        env = dict(os.environ)
        np = env.get("NO_PROXY") or env.get("no_proxy") or ""
        env["NO_PROXY"] = env["no_proxy"] = ",".join(x for x in (np, "localhost,127.0.0.1,::1") if x)
        return env

    def write_ngrok_config(self) -> Path:
        token = str(CFG.get("ngrok_authtoken") or "").strip() or detect_ngrok_authtoken()
        if not token:
            raise RuntimeError("нужен ngrok authtoken (dashboard.ngrok.com → Your Authtoken), затем ncodex setup")
        proxy = detect_proxy(CFG)
        if self.ngrok_cfg_version == 3:
            lines = ['version: "3"', "agent:", f'  authtoken: "{token}"']
            if proxy:
                lines.append(f'  proxy_url: "{proxy}"')
        else:
            lines = ['version: "2"', f'authtoken: "{token}"']
            if proxy:
                lines.append(f'proxy_url: "{proxy}"')
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        path = STATE_DIR / "ngrok.yml"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        log(f"ngrok пойдёт через прокси {proxy}" if proxy else "ngrok пойдёт напрямую (прокси не найден/выключен)")
        return path

    def build(self) -> tuple[list[str], dict]:
        env = self.env()
        local = f"http://127.0.0.1:{self.port}"
        extra = [str(x) for x in (CFG.get("tunnel_extra_args") or [])]
        if self.kind in ("cloudflared", "cloudflared-token"):
            exe = find_exe("cloudflared")
            if not exe:
                raise RuntimeError("cloudflared не найден — поставь: " + (
                    "winget install --id Cloudflare.cloudflared" if IS_WIN else "sudo pacman -S cloudflared"))
            proto = str(CFG.get("cloudflared_protocol") or "http2")
            if self.kind == "cloudflared":
                return [exe, "tunnel", "--no-autoupdate", "--protocol", proto, *extra, "--url", local], env
            token = str(CFG.get("cloudflared_token") or "").strip()
            if not token:
                raise RuntimeError("нет cloudflared_token в настройках — ncodex setup")
            env["TUNNEL_TOKEN"] = token
            return [exe, "tunnel", "--no-autoupdate", "--protocol", proto, *extra, "run"], env
        if self.kind == "ngrok":
            exe = find_exe("ngrok")
            if not exe:
                raise RuntimeError("ngrok не найден — поставь: " + (
                    "winget install --id ngrok.ngrok" if IS_WIN else "paru -S ngrok")
                    + " (или скачай с ngrok.com/download)")
            argv = [exe, "http", local, "--config", str(self.write_ngrok_config()),
                    "--log", "stdout", "--log-format", "json"]
            dom = re.sub(r"^https?://", "", str(CFG.get("ngrok_domain") or "").strip()).strip("/")
            if dom:
                argv += [self.ngrok_flag, dom]
            return argv + extra, env
        raise RuntimeError(f"неизвестный тип туннеля: {self.kind!r} (cloudflared | ngrok | relay | cloudflared-token | none)")

    def log_error(self, line: str) -> None:
        line=_safe_tunnel_diagnostic(line)
        key = re.sub(r"\d+", "#", re.sub(r"^\S+\s+", "", line))[:160]
        now = time.time()
        previous=self.seen_errors.get(key)
        if previous is None or now-previous>60:
            self.seen_errors.pop(key,None)
            while len(self.seen_errors)>=256:
                self.seen_errors.pop(next(iter(self.seen_errors)))
            self.seen_errors[key] = now
            log("туннель: " + line[-400:])

    def parse_ngrok(self, line: str) -> str | None:
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            self.log_error(line)
            return None
        if not isinstance(d, dict):
            return None
        msg = str(d.get("msg") or "")
        url = str(d.get("url") or "")
        if msg == "started tunnel" and url.startswith("https://"):
            set_status("online")
            return url
        err = d.get("err")
        has_err = err not in (None, "", "<nil>")
        if str(d.get("lvl")) in ("eror", "error", "crit", "warn") and (has_err or msg):
            self.log_error(f"{msg}: {err}" if has_err else msg)
        return None

    def ngrok_api_url(self) -> str | None:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", 4040, timeout=3)
            conn.request("GET", "/api/tunnels")
            data = json.loads(conn.getresponse().read().decode("utf-8"))
            conn.close()
            for t in data.get("tunnels") or []:
                u = str(t.get("public_url") or "")
                if u.startswith("https://"):
                    return u
        except (OSError, ValueError, http.client.HTTPException, AttributeError):
            pass
        return None

    def run_once(self) -> None:
        argv, env = self.build()
        set_status("connecting")
        log(f"запускаю туннель ({self.kind})…")
        self.tail.clear()
        self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, env=env, text=True, encoding="utf-8",
                                     errors="replace", bufsize=1, **NEW_GROUP)
        win_job(self.proc)
        proc = self.proc
        state = {"pending": None, "announced": False}
        lock = threading.Lock()

        def publish(url: str) -> None:
            with lock:
                if state["announced"] or self.stop_evt.is_set() or proc.poll() is not None:
                    return
                state["announced"] = True
            self.on_url(url)

        def fallback(url: str | None) -> None:
            if self.kind == "ngrok":
                url = self.ngrok_api_url()
            if url and state["pending"] in (None, url):
                publish(url)

        if self.kind == "ngrok":
            t = threading.Timer(12, fallback, args=(None,))
            t.daemon = True
            t.start()
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            self.tail.append(_safe_tunnel_diagnostic(line))
            if self.kind == "ngrok":
                url = self.parse_ngrok(line)
                if url:
                    publish(url)
                continue
            m = TRY_URL.search(line)
            if m and self.kind == "cloudflared" and state["pending"] != m.group(0):
                state["pending"] = m.group(0)
                t = threading.Timer(15, fallback, args=(m.group(0),))
                t.daemon = True
                t.start()
            if "Registered tunnel connection" in line:
                set_status("online")
                if self.kind == "cloudflared":
                    if state["pending"]:
                        publish(state["pending"])
                elif not state["announced"]:
                    pub = str(CFG.get("public_url") or "").strip().rstrip("/")
                    if pub:
                        publish(pub)
                    else:
                        state["announced"] = True
                        log("Cloudflare Tunnel подключён. впиши свой адрес в \"public_url\" — "
                            "тогда ncodex будет его показывать")
            elif re.search(r"\b(ERR|error|failed)\b", line):
                self.log_error(line)
        proc.wait()

    def explain_failure(self) -> bool:
        """Печатает подсказки. True — сразу повторить с другими параметрами."""
        low = "\n".join(self.tail).lower()
        if self.kind == "ngrok":
            if "unknown flag: --url" in low and self.ngrok_flag == "--url":
                self.ngrok_flag = "--domain"
                log("старая версия ngrok — пробую флаг --domain")
                return True
            if self.ngrok_cfg_version == 3 and "config" in low and any(
                    w in low for w in ("version", "field", "unmarshal", "invalid")):
                self.ngrok_cfg_version = 2
                log("ngrok не понял конфиг формата 3 — пробую формат 2")
                return True
        hints = []
        if self.kind.startswith("cloudflared"):
            if "failed to request quick tunnel" in low or "api.trycloudflare.com" in low:
                hints.append("cloudflared не смог связаться с api.trycloudflare.com. включи в Happ режим TUN "
                             "(через обычный прокси cloudflared не ходит) или выбери ngrok: ncodex setup")
            if "429" in low or "too many requests" in low:
                hints.append("Cloudflare временно ограничил создание quick tunnel — подожди несколько минут")
            if "failed to dial" in low or "no recent network activity" in low or (
                    "edge" in low and "timeout" in low):
                hints.append("нет связи с Cloudflare edge (TCP 7844). включи в Happ режим TUN "
                             "или используй ngrok через прокси Happ (ncodex setup)")
            if "unauthorized" in low or ("token" in low and "invalid" in low):
                hints.append("токен Cloudflare Tunnel не подошёл — скопируй его заново (ncodex setup)")
        else:
            if "err_ngrok_105" in low or "err_ngrok_107" in low or (
                    "authtoken" in low and ("invalid" in low or "fail" in low)):
                hints.append("ngrok не принял authtoken — возьми его на dashboard.ngrok.com и запусти ncodex setup")
            if "err_ngrok_108" in low:
                hints.append("бесплатный ngrok разрешает одну сессию — закрой другой запущенный ngrok")
            if "domain" in low and ("not" in low or "invalid" in low):
                hints.append("проверь ngrok_domain: он должен быть создан в dashboard.ngrok.com → Domains")
            if "proxy" in low or "socks" in low:
                hints.append("ngrok не прошёл через прокси — проверь, что Happ запущен (ncodex doctor)")
            if not hints and any(w in low for w in ("timeout", "connection refused", "no such host", "reset")):
                hints.append("ngrok не достучался до своих серверов — включи Happ; ncodex doctor покажет детали")
        last = [ln for ln in self.tail if ln.strip()][-5:]
        if last:
            log("последние строки туннеля:\n" + "\n".join("    " + ln[-300:] for ln in last))
        for h in hints:
            log("подсказка: " + h)
        return False


# ───────────────────────────── свой сервер (relay, например на Render) ─────────────────────────────
# ncodex сам держит WebSocket к своему серверу-посреднику (relay/relay.py в архиве), принимает по нему
# запросы ИИ-клиентов и отправляет ответы. Адрес постоянный, компьютеру не нужны туннели.
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
RELAY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "proxy-connection", "te",
             "trailer", "trailers", "transfer-encoding", "upgrade", "host", "content-length"}
RELAY_METHODS = {"GET", "POST", "DELETE", "OPTIONS", "HEAD", "PUT", "PATCH"}
RELAY_MAX_MSG = 80 * 1024 * 1024


def relay_base(cfg: dict | None = None) -> str:
    cfg = CFG if cfg is None else cfg
    return normalize_relay_url(str(cfg.get("relay_url") or ""))


def normalize_relay_url(v: str) -> str:
    """https://name.onrender.com — без /mcp/<токен>, /_ncodex/… и слэша в конце (вставить можно что угодно из этого)."""
    v = v.strip().strip('"\'')
    if v and "://" not in v:
        v = "https://" + v
    v = re.sub(r"^wss://", "https://", re.sub(r"^ws://", "http://", v, flags=re.I), flags=re.I)
    v = re.sub(r"/(mcp|_ncodex)(/.*)?$", "", v.split("?")[0].split("#")[0]).rstrip("/")
    m = re.match(r"^(https?)://([^/]+)(.*)$", v, re.I)
    return f"{m.group(1).lower()}://{m.group(2).lower()}{m.group(3)}" if m else v


def new_relay_secret() -> str:
    """40 букв и цифр (~238 бит): копируется двойным щелчком целиком, без «-» и «_» по краям."""
    abc = string.ascii_letters + string.digits
    return "".join(secrets.choice(abc) for _ in range(40))


def ensure_relay_secret(cfg: dict) -> str:
    sec = str(cfg.get("relay_secret") or "").strip()
    if len(sec) < 24:
        sec = cfg["relay_secret"] = new_relay_secret()
        save_config(cfg)
    return sec


def relay_files_dir() -> Path:
    for d in (DATA_DIR / "relay", SCRIPT_PATH.parent / "relay"):
        if (d / "relay.py").is_file():
            return d
    return SCRIPT_PATH.parent / "relay"


def _ws_mask(data: bytes, mask: bytes) -> bytes:
    n = len(data)
    if not n:
        return b""
    m = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "little") ^ int.from_bytes(m, "little")).to_bytes(n, "little")


class RelayHTTPError(OSError):
    def __init__(self, status: int, text: str):
        super().__init__(f"сервер ответил HTTP {status}" + (f": {text.strip()[:200]}" if text.strip() else ""))
        self.status, self.text = status, text


class WSClosed(ConnectionError):
    def __init__(self, code: int, reason: str):
        super().__init__(f"сервер закрыл соединение ({code}{', ' + reason if reason else ''})")
        self.code, self.reason = code, reason


class WSConn:
    """Минимальный клиент WebSocket (RFC 6455): TLS, прокси SOCKS5 / HTTP CONNECT, ping/pong.
    Сокетом пользуется один поток, поэтому блокировок нет."""

    def __init__(self, url: str, headers: dict, proxy: str | None, timeout: float = 100.0,
                 cancel: threading.Event | None = None):
        u = urllib.parse.urlsplit(url)
        secure = u.scheme.lower() in ("https", "wss")
        host = u.hostname or ""
        port = u.port or (443 if secure else 80)
        self.buf = bytearray()
        self.frag_op: int | None = None
        self.frags: list[bytes] = []
        raw = proxy_connect(proxy, host, port, min(timeout, 30.0))
        raw.settimeout(timeout)
        try:
            self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if secure else raw
        except Exception:
            raw.close()
            raise
        try:
            if cancel is not None and cancel.is_set():
                raise ConnectionError("отменено")
            key = base64.b64encode(os.urandom(16)).decode()
            path = (u.path or "/") + ("?" + u.query if u.query else "")
            lines = [f"GET {path} HTTP/1.1", f"Host: {host if u.port is None else f'{host}:{port}'}",
                     "Upgrade: websocket", "Connection: Upgrade", f"Sec-WebSocket-Key: {key}",
                     "Sec-WebSocket-Version: 13", f"User-Agent: ncodex/{VERSION}"]
            lines += [f"{k}: {v}" for k, v in headers.items()]
            self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8"))
            while b"\r\n\r\n" not in self.buf:
                chunk = self.sock.recv(16384)
                if not chunk:
                    raise ConnectionError("сервер закрыл соединение, не ответив")
                self.buf += chunk
                if len(self.buf) > 65536:
                    raise ConnectionError("слишком длинный ответ сервера")
            head, _, rest = bytes(self.buf).partition(b"\r\n\r\n")
            self.buf = bytearray(rest)
            first, *hlines = head.decode("latin-1").split("\r\n")
            parts = first.split(" ", 2)
            code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
            hdrs = {}
            for ln in hlines:
                k, _, v = ln.partition(":")
                hdrs[k.strip().lower()] = v.strip()
            if code != 101:
                raise RelayHTTPError(code, self._body_text(hdrs))
            expect = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
            if hdrs.get("sec-websocket-accept") != expect:
                raise ConnectionError("сервер ответил не по протоколу WebSocket")
        except Exception:
            self.close()
            raise

    def _body_text(self, hdrs: dict) -> str:
        try:
            want = min(int(hdrs.get("content-length") or 0), 4096)
        except ValueError:
            want = 0
        try:
            self.sock.settimeout(3)
            while len(self.buf) < want:
                chunk = self.sock.recv(4096)
                if not chunk:
                    break
                self.buf += chunk
        except OSError:
            pass
        return bytes(self.buf[:4096]).decode("utf-8", "replace")

    def fileno(self) -> int:
        return self.sock.fileno()

    def has_buffered(self) -> bool:
        return bool(self.buf) or (isinstance(self.sock, ssl.SSLSocket) and self.sock.pending() > 0)

    def _need(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self.buf)))
            if not chunk:
                raise ConnectionError("сервер закрыл соединение")
            self.buf += chunk
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def send(self, op: int, data: bytes = b"") -> None:
        n = len(data)
        head = bytearray([0x80 | op])
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += n.to_bytes(2, "big")
        else:
            head.append(0x80 | 127)
            head += n.to_bytes(8, "big")
        mask = os.urandom(4)
        self.sock.sendall(bytes(head) + mask + _ws_mask(data, mask))

    def recv(self) -> tuple[int, bytes]:
        """Следующий кадр: (opcode, данные). На ping отвечает сам; закрытие → WSClosed."""
        while True:
            b1, b2 = self._need(2)
            fin, op = b1 & 0x80, b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = int.from_bytes(self._need(2), "big")
            elif n == 127:
                n = int.from_bytes(self._need(8), "big")
            if n > RELAY_MAX_MSG:
                raise ConnectionError("слишком большое сообщение от сервера")
            mask = self._need(4) if b2 & 0x80 else None
            data = self._need(n) if n else b""
            if mask:
                data = _ws_mask(data, mask)
            if op == 0x8:
                code = int.from_bytes(data[:2], "big") if len(data) >= 2 else 1005
                try:
                    self.send(0x8, data[:2])
                except OSError:
                    pass
                raise WSClosed(code, data[2:].decode("utf-8", "replace"))
            if op == 0x9:
                self.send(0xA, data)
                return op, data
            if op == 0xA:
                return op, data
            if op in (0x1, 0x2):
                self.frag_op, self.frags = op, [data]
            elif op == 0x0 and self.frag_op is not None:
                self.frags.append(data)
            else:
                raise ConnectionError(f"непонятный кадр WebSocket (opcode {op})")
            if sum(len(x) for x in self.frags) > RELAY_MAX_MSG:
                raise ConnectionError("слишком большое сообщение от сервера")
            if fin:
                op, msg = self.frag_op or 0x1, b"".join(self.frags)
                self.frag_op, self.frags = None, []
                return op, msg

    def shutdown(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def relay_check(cfg: dict, proxy: str | None = None, timeout: float = 75.0) -> dict:
    """Проверка своего сервера: отвечает ли (бесплатный Render просыпается до минуты), подходит ли
    секрет, подключён ли сейчас этот компьютер."""
    base = relay_base(cfg)
    out: dict = {"url": base, "ping": None}
    if not base:
        out["error"] = "не задан адрес своего сервера"
        return out
    routes = [proxy, None] if proxy else [None]
    for px in routes:
        t0 = time.time()
        try:
            st, _, body = https_request(base + "/_ncodex/ping", px, timeout, headers={"Cache-Control": "no-cache"})
            out.update(ping=st, ms=int((time.time() - t0) * 1000), via=px, ping_body=body[:80].decode("utf-8", "replace"))
            out.pop("error", None)
            break
        except Exception as e:  # noqa: BLE001
            out["error"] = (f"через {px}: " if px else "напрямую: ") + (str(e) or type(e).__name__)
    if out.get("ping") == 200 and out.get("ping_body", "").strip() == "ok":
        try:
            st, _, body = https_request(base + "/_ncodex/status", out.get("via"), 20,
                                        headers={"Authorization": "Bearer " + str(cfg.get("relay_secret") or "")})
            out["auth"] = st
            if st == 200:
                d = json.loads(body.decode("utf-8") or "{}")
                if isinstance(d, dict):
                    out.update(agent=bool(d.get("agent")), agent_version=d.get("agent_version"),
                               relay=d.get("relay"), connected_for=d.get("connected_for"))
        except Exception as e:  # noqa: BLE001
            out["status_error"] = str(e) or type(e).__name__
    elif out.get("ping") is not None and "error" not in out:
        out["error"] = (f"по этому адресу не ncodex relay (HTTP {out['ping']})" if out["ping"] != 200
                        else "по этому адресу отвечает что-то другое, не ncodex relay")
    return out


def relay_check_text(r: dict) -> list[tuple[str, str]]:
    """[(ok|warn|bad, текст)] — для ncodex doctor и окна ncodex."""
    out = []
    if r.get("error") and r.get("ping") != 200:
        hint = ""
        if "onrender.com" in str(r.get("url")):
            hint = " — проверь адрес и что сервис в Render в статусе Live (первый запуск после сна — до минуты)"
        out.append(("bad", f"свой сервер не отвечает: {r['error']}{hint}"))
        return out
    if r.get("error"):
        out.append(("bad", r["error"]))
        return out
    via = f" через {r['via']}" if r.get("via") else " напрямую"
    out.append(("ok", f"свой сервер отвечает{via} ({r.get('ms', '?')} мс)" +
                (" — похоже, он просыпался" if (r.get("ms") or 0) > 15000 else "")))
    if r.get("auth") == 401:
        out.append(("bad", "секрет не подошёл: RELAY_SECRET в Render должен совпадать с секретом в ncodex"))
    elif r.get("auth") == 200:
        if r.get("agent"):
            out.append(("ok", f"этот компьютер подключён к серверу (ncodex {r.get('agent_version')})"))
        else:
            out.append(("warn", "секрет подходит, но ncodex сейчас к серверу не подключён"))
    elif r.get("status_error"):
        out.append(("warn", f"не удалось спросить статус: {r['status_error']}"))
    return out


class _RelayEpoch:
    """One connection's queue; queued work cannot migrate across reconnects."""
    def __init__(self):
        self.lock = threading.Lock()
        self.active = True
        self.outq = collections.deque()
        self.futures = set()
        self.by_id = {}
        self.cancelled = set()

    def submit(self, pool, fn, data):
        with self.lock:
            if not self.active:
                return None
            data = dict(data)
            budget = data.get('budget_ms')
            if isinstance(budget,(int,float)) and not isinstance(budget,bool):
                data['_local_deadline'] = time.monotonic() + max(0,min(300000,budget))/1000
            future = pool.submit(fn, data, self)
            self.futures.add(future)
            self.by_id[str(data.get('id') or '')] = future
        future.add_done_callback(self._done)
        return future

    def _done(self, future):
        with self.lock:
            self.futures.discard(future)
            for rid,f in list(self.by_id.items()):
                if f is future:
                    self.by_id.pop(rid,None)
                    self.cancelled.discard(rid)

    def cancel(self,rid):
        with self.lock:
            future = self.by_id.get(rid)
            if future is None:
                return
            self.cancelled.add(rid)
        future.cancel()

    def begin_dispatch(self,data=None):
        with self.lock:
            if not self.active:
                return False
            if data is not None:
                if str(data.get("id") or "") in self.cancelled:
                    return False
                if data.get("_local_deadline",float("inf")) <= time.monotonic():
                    return False
            return True

    def push(self, response):
        with self.lock:
            if not self.active:
                return False
            self.outq.append(response)
            return True

    def close(self):
        with self.lock:
            self.active = False
            self.outq.clear()
            futures = tuple(self.futures)
        for future in futures:
            future.cancel()


class RelayTunnel(threading.Thread):
    """Туннель через свой сервер: держит WebSocket, выполняет присланные запросы на локальном
    MCP-порту ncodex и отправляет ответы обратно."""

    PING_EVERY = 20
    DEAD_AFTER = 75
    WAKE_EVERY = 8 * 60          # бесплатный Render засыпает через 15 минут без входящих HTTP-запросов

    def __init__(self, port: int, on_url):
        super().__init__(daemon=True, name="relay")
        self.kind = "relay"
        self.port = port
        self.on_url = on_url
        self.stop_evt = threading.Event()
        self.wake_r, self.wake_w = socket.socketpair()
        self.wake_r.setblocking(False)
        self.wake_w.setblocking(False)
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=32, thread_name_prefix="relay-req")
        self.conn: WSConn | None = None
        self.alt_route = False
        self.relay_version = None
        self.replaced_at = 0.0

    def stop(self) -> None:
        self.stop_evt.set()
        self.kick()
        c = self.conn
        if c:
            c.shutdown()

    def kick(self) -> None:
        try:
            self.wake_w.send(b"x")
        except OSError:
            pass

    def pick_proxy(self) -> str | None:
        px = detect_proxy(CFG)
        auto = str(CFG.get("proxy") or "auto").strip().lower() in ("auto", "")
        return None if (auto and px and self.alt_route) else px

    def run(self) -> None:
        delay = 2
        while not self.stop_evt.is_set():
            t0 = time.time()
            wait = None
            try:
                self.session()
            except RelayHTTPError as e:
                wait = self.explain(e)
            except WSClosed as e:
                if e.code == 4000 and not self.stop_evt.is_set():
                    # к серверу подключился другой ncodex с тем же секретом (или прошлое соединение
                    # этого же ncodex после смены настроек). второй раз подряд — значит, другой компьютер
                    again = time.time() - self.replaced_at < 120
                    self.replaced_at = time.time()
                    if again:
                        log("свой сервер: к нему подключается ещё один ncodex с тем же секретом — "
                            "работать может только один компьютер")
                    wait = 30 if again else 3
                elif not self.stop_evt.is_set():
                    log(f"свой сервер: {_safe_tunnel_diagnostic(e)}")
            except (OSError, ValueError) as e:
                log(f"свой сервер: {_safe_tunnel_diagnostic(e or type(e).__name__)}")
            except Exception as e:  # noqa: BLE001
                log(f"свой сервер: ошибка {_safe_tunnel_diagnostic(e)}")
            finally:
                c, self.conn = self.conn, None
                if c:
                    c.close()
            if self.stop_evt.is_set():
                break
            set_status("tunnel down")
            callback=getattr(self,"on_failure",None)
            if callback:
                callback()
            if time.time() - t0 > 120:
                delay = 2
            w = wait or delay
            log(f"связь со своим сервером потеряна — переподключение через {w} с")
            if self.stop_evt.wait(w):
                break
            if wait is None:
                delay = min(delay * 2, 60)
        self.pool.shutdown(wait=False, cancel_futures=True)
        for s in (self.wake_r, self.wake_w):
            try:
                s.close()
            except OSError:
                pass

    def explain(self, e: RelayHTTPError) -> int | None:
        txt = (e.text or "").lower()
        if e.status == 401:
            log("свой сервер не принял секрет: RELAY_SECRET в Render должен совпадать с секретом в окне ncodex "
                "(Настройки → Туннель → Свой сервер → Скопировать)")
            return 60
        if e.status == 503 and "relay_secret" in txt:
            log("на своём сервере не задан RELAY_SECRET: в Render → сервис → Environment добавь RELAY_SECRET "
                "с секретом из окна ncodex")
            return 60
        if e.status == 404:
            log(f"по адресу {relay_base()} нет ncodex relay — проверь адрес (вида https://имя.onrender.com) "
                "и что сервис в Render запущен")
            return 60
        log(f"свой сервер: {_safe_tunnel_diagnostic(e)}")
        return None

    def session(self) -> None:
        base = relay_base()
        if not base:
            log("свой сервер: не задан адрес (Настройки → Туннель → Свой сервер)")
            raise ValueError("нет адреса своего сервера")
        secret = str(CFG.get("relay_secret") or "")
        if len(secret) < 24:
            raise ValueError("нет секрета для своего сервера (окно ncodex → Настройки → Туннель)")
        proxy = self.pick_proxy()
        set_status("connecting")
        log(f"подключаюсь к своему серверу {base}" + (f" через прокси {proxy}" if proxy else "") + "…")
        t0 = time.time()
        try:
            conn = WSConn(base + "/_ncodex/agent", {"Authorization": "Bearer " + secret,
                                                    "X-Ncodex-Version": VERSION}, proxy, cancel=self.stop_evt)
        except RelayHTTPError:
            raise
        except (OSError, ValueError):
            if str(CFG.get("proxy") or "auto").strip().lower() in ("auto", "") and detect_proxy(CFG):
                self.alt_route = not self.alt_route   # в следующий раз — другим путём (прокси ↔ напрямую)
            raise
        self.conn = conn
        if self.stop_evt.is_set():
            return
        if time.time() - t0 > 15:
            log(f"сервер ответил через {int(time.time() - t0)} с — бесплатный Render просыпался")
        epoch = _RelayEpoch()
        try:
            conn.send(0x1, json.dumps({"t": "hello", "app": APP, "version": VERSION}).encode("utf-8"))
            conn.sock.settimeout(30)
            set_status("online")
            self.on_url(base)
            self.loop(conn, proxy, epoch)
        finally:
            epoch.close()

    def loop(self, conn: WSConn, proxy: str | None, epoch: _RelayEpoch) -> None:
        last_rx = last_ping = last_wake = time.time()
        while not self.stop_evt.is_set():
            while epoch.outq:
                conn.send(0x1, epoch.outq.popleft())
            ready = conn.has_buffered()
            if not ready:
                r, _, _ = select.select([conn, self.wake_r], [], [], 1.0)
                if self.wake_r in r:
                    try:
                        while self.wake_r.recv(4096):
                            pass
                    except (BlockingIOError, OSError):
                        pass
                ready = conn in r
            if ready:
                op, data = conn.recv()
                last_rx = time.time()
                if op == 0x1:
                    self.on_message(data, epoch)
            now = time.time()
            if now - last_ping >= self.PING_EVERY:
                conn.send(0x9, b"ncodex")
                last_ping = now
            if now - last_rx > self.DEAD_AFTER:
                raise ConnectionError(f"сервер не отвечает {self.DEAD_AFTER} с")
            if now - last_wake >= self.WAKE_EVERY:
                last_wake = now
                threading.Thread(target=self.wake, args=(relay_base(), proxy), daemon=True).start()

    def wake(self, base: str, proxy: str | None) -> None:
        try:
            https_request(base + "/_ncodex/ping", proxy, 30)
        except Exception:  # noqa: BLE001
            pass

    def on_message(self, data: bytes, epoch: _RelayEpoch) -> None:
        try:
            d = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return
        if not isinstance(d, dict):
            return
        if d.get("t") == "req":
            try:
                epoch.submit(self.pool, self.handle, d)
            except RuntimeError:
                pass
        elif d.get("t") == "cancel":
            epoch.cancel(str(d.get("id") or ""))
        elif d.get("t") == "welcome" and d.get("relay") != self.relay_version:
            self.relay_version = d.get("relay")
            log(f"свой сервер на связи (ncodex relay {self.relay_version})")

    def handle(self, d: dict, epoch: _RelayEpoch) -> None:
        if not epoch.begin_dispatch(d):
            return
        rid = str(d.get("id") or "")
        try:
            method = str(d.get("m") or "GET").upper()
            path = str(d.get("p") or "/")
            if method not in RELAY_METHODS or not path.startswith("/") or re.search(r"[\s\x00-\x1f]", path):
                raise ValueError("bad request")
            body = base64.b64decode(d.get("b") or "")
            headers: dict = {}
            for item in d.get("h") or []:
                if not (isinstance(item, list) and len(item) == 2):
                    continue
                k, v = str(item[0]), str(item[1])
                lk = k.lower()
                if (lk in RELAY_HOP or lk.startswith("x-ncodex-") or not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,100}", k)
                        or re.search(r"[\r\n\x00]", v)):
                    continue
                headers[k] = v
            if not any(k.lower() == "x-forwarded-for" for k in headers):
                headers["X-Forwarded-For"] = "relay"
            headers["X-Ncodex-Relay"] = "1"     # для ncodex это всегда запрос «из интернета»
            timeout = max(60, int(CFG.get("command_max_timeout") or 90) + 60)
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
            try:
                if not epoch.begin_dispatch(d):
                    return
                c.request(method, path, body=body if (body or method in ("POST", "PUT", "PATCH")) else None,
                          headers=headers)
                r = c.getresponse()
                data = r.read()
                status = r.status
                rh = [[k, v] for k, v in r.getheaders() if k.lower() not in RELAY_HOP]
            finally:
                c.close()
        except Exception as e:  # noqa: BLE001
            status, rh = 502, [["Content-Type", "application/json"]]
            data = json.dumps(_rpc_error(None, -32000, f"ncodex local response failed ({type(e).__name__}); outcome unknown; do not automatically replay state-changing requests.")).encode()
        response = json.dumps({"t": "res", "id": rid, "s": status, "h": rh,
                               "b": base64.b64encode(data).decode()}).encode("utf-8")
        if epoch.push(response):
            self.kick()




def _configured_fallback(kind,cfg):
    """Pure validation of explicitly supplied stable endpoint configuration."""
    try:
        if kind=="relay":
            return bool(relay_base(cfg) and relay_base(cfg).startswith("https://") and len(str(cfg.get("relay_secret") or ""))>=24)
        if kind=="ngrok":
            domain=str(cfg.get("ngrok_domain") or "").strip()
            host=urllib.parse.urlsplit(domain if "://" in domain else "https://"+domain)
            return bool(host.scheme=="https" and host.hostname and not host.username and not host.password and
                        not host.query and not host.fragment and host.path in ("","/") and str(cfg.get("ngrok_authtoken") or "").strip())
        if kind=="cloudflared-token":
            url=urllib.parse.urlsplit(str(cfg.get("public_url") or ""))
            return bool(url.scheme=="https" and url.hostname and not url.username and not url.password and
                        not url.query and not url.fragment and url.path in ("","/") and str(cfg.get("cloudflared_token") or "").strip())
    except (ValueError,TypeError):
        return False
    return False


class FailoverPolicy:
    def __init__(self,primary,cfg):
        self.providers=[primary]
        for provider in list(cfg.get("tunnel_fallbacks") or [])[:32]:
            if provider not in self.providers and _configured_fallback(provider,cfg):
                self.providers.append(provider)
                if len(self.providers)>=4:
                    break
        self.index=0
        self.failures=0

    @property
    def kind(self):
        return self.providers[self.index]

    def failed(self):
        self.failures+=1

    def online(self):
        self.failures=0

    def next_provider(self):
        if self.failures>=2 and self.index+1<len(self.providers):
            return self.providers[self.index+1]
        return None

    def advance(self):
        nxt=self.next_provider()
        if nxt:
            self.index+=1
            self.failures=0
        return nxt


def _endpoint_matches(kind,url,cfg):
    try:
        endpoint=urllib.parse.urlsplit(url)
        if endpoint.scheme!="https" or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
            return False
        if kind=="relay":
            expected=urllib.parse.urlsplit(relay_base(cfg))
        elif kind=="cloudflared-token":
            expected=urllib.parse.urlsplit(str(cfg.get("public_url") or ""))
        elif kind=="ngrok":
            domain=str(cfg.get("ngrok_domain") or "")
            expected=urllib.parse.urlsplit(domain if "://" in domain else "https://"+domain)
        else:
            return False
        return endpoint.hostname.casefold()==expected.hostname.casefold() and endpoint.port==expected.port and endpoint.path.rstrip("/")==expected.path.rstrip("/")
    except (ValueError,AttributeError,TypeError):
        return False


class TunnelFailover(threading.Thread):
    """Opt-in fallback watcher; one provider at a time, no replay of requests.

    The user's AI client must update its URL if the endpoint changes. This
    controller does not expose a newly generated quick tunnel as a fallback.
    """
    def __init__(self,port,on_url,primary,cfg):
        super().__init__(daemon=True,name="tunnel-failover")
        self.port=port
        self.on_url=on_url
        self.cfg=dict(cfg)
        self.policy=FailoverPolicy(primary,self.cfg)
        self.stop_evt=threading.Event()
        self.wake=threading.Event()
        self.lock=threading.RLock()
        self.child=None
        self.invalid_endpoint=False
        self.warned=False

    @property
    def kind(self):
        return self.policy.kind

    def _failed(self):
        with self.lock:
            self.policy.failed()
        self.wake.set()

    def _online(self,provider,url):
        with self.lock:
            if self.stop_evt.is_set() or provider!=self.kind:
                return
            if self.policy.index and not _endpoint_matches(provider,url,self.cfg):
                self.invalid_endpoint=True
                self.policy.failed()
                self.policy.failed()
                self.wake.set()
                return
            self.policy.online()
            self.warned=False
        self.on_url(url)

    def _start_provider(self):
        provider=self.kind
        STATE.update(tunnel=provider,status="connecting",transport_phase="connecting")
        BUS.emit("status",status_info())
        callback=lambda url:self._online(provider,url)
        child=RelayTunnel(self.port,callback) if provider=="relay" else Tunnel(self.port,callback,kind=provider)
        child.on_failure=self._failed
        self.child=child
        child.start()

    def _stop_provider(self):
        child=self.child
        if child is None:
            return True
        child.stop()
        child.join(timeout=12)
        if child.is_alive():
            return False
        self.child=None
        return True

    def stop(self):
        self.stop_evt.set()
        self.wake.set()
        # The supervisor owns child stop/join. Do not start parallel exposure.
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=15)
        return not self.is_alive() and (self.child is None or not self.child.is_alive())

    def run(self):
        try:
            self._start_provider()
            while not self.stop_evt.is_set():
                self.wake.wait(3)
                self.wake.clear()
                with self.lock:
                    nxt=self.policy.next_provider()
                    invalid=self.invalid_endpoint
                if invalid:
                    # Do not keep a provider whose reported address disagrees
                    # with the explicitly configured stable endpoint.
                    if not self._stop_provider():
                        STATE["transport_phase"]="waiting_old_provider_stop"
                        continue
                    self.invalid_endpoint=False
                    if not nxt:
                        set_status("tunnel down")
                        STATE["transport_phase"]="endpoint_mismatch"
                        log("Configured fallback reported an unexpected endpoint; it was stopped.")
                        break
                if not nxt:
                    continue
                if not transport_switch_begin(automatic=True):
                    STATE["transport_phase"]="failover_blocked_uncertain"
                    if not self.warned:
                        log("Automatic provider switch postponed: active or unconfirmed actions. Choose a provider manually after verifying the prior result.")
                        self.warned=True
                    continue
                try:
                    STATE["transport_phase"]="switching"
                    if not self._stop_provider():
                        STATE["transport_phase"]="waiting_old_provider_stop"
                        continue
                    if self.stop_evt.is_set():
                        break
                    with self.lock:
                        self.policy.advance()
                    log(f"Switching to explicitly configured fallback provider: {self.kind}")
                    self._start_provider()
                finally:
                    transport_switch_end()
        finally:
            # Retain supervision while a child has not exited. Manual restart
            # must never open a second provider merely due to a join timeout.
            while not self._stop_provider():
                STATE["transport_phase"]="waiting_old_provider_stop"
                time.sleep(1)
