"""ncodex module: Virtual hidden desktop (Xvfb/X11), PNG/OCR & screen tools."""
from __future__ import annotations

# ───────────────────────────── экран агента: свой невидимый рабочий стол (как в Codex) ─────────────────────────────
# Программы агента работают на виртуальном дисплее Xvfb: у пользователя ничего не всплывает и мышь не дёргается.
# Снимки, окна, мышь и клавиатура — через свой маленький клиент X11 (протокол + XTEST), без xdotool и python-xlib;
# текст на экране агент получает через OCR (tesseract). В панели ncodex экран видно, и управление можно забрать себе.
SCREEN_SIZES = ("1024x768", "1280x720", "1280x800", "1366x768", "1440x900", "1600x900", "1920x1080")
SCREEN_WMS = (("openbox", ["--sm-disable"]), ("xfwm4", ["--sm-client-disable", "--compositor=off"]),
              ("metacity", ["--sm-disable", "--no-composite"]), ("marco", ["--sm-disable", "--no-composite"]),
              ("icewm", []), ("fluxbox", []), ("jwm", []))
SCREEN_PROFILE = HOME / ".local" / "share" / "ncodex-screen"     # свой профиль программ агента (браузер и т. п.)
SCREEN_PKGS = "xorg-server-xvfb openbox tesseract tesseract-data-eng tesseract-data-rus"
FIREFOX_LIKE = ("firefox", "cachy-browser", "librewolf", "zen-browser", "floorp", "waterfox", "firefox-esr",
                "firefox-developer-edition", "mullvad-browser")
CHROMIUM_LIKE = ("chromium", "google-chrome-stable", "google-chrome", "brave", "brave-browser", "vivaldi-stable",
                 "vivaldi", "thorium-browser", "microsoft-edge-stable", "yandex-browser-stable", "yandex-browser",
                 "chromium-browser")
# переменные сеанса пользователя: программы агента не должны видеть его экран, шину, IME и масштаб
SCREEN_SESSION_VARS = (
    "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "SESSION_MANAGER",
    "DESKTOP_STARTUP_ID", "XDG_ACTIVATION_TOKEN", "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION",
    "KDE_FULL_SESSION", "KDE_SESSION_VERSION", "KDE_SESSION_UID", "GNOME_DESKTOP_SESSION_ID", "GNOME_SETUP_DISPLAY",
    "GTK_IM_MODULE", "QT_IM_MODULE", "QT_IM_MODULES", "XMODIFIERS", "SDL_IM_MODULE", "GLFW_IM_MODULE",
    "GDK_SCALE", "GDK_DPI_SCALE", "QT_SCALE_FACTOR", "QT_SCREEN_SCALE_FACTORS", "QT_AUTO_SCREEN_SCALE_FACTOR",
    "QT_ENABLE_HIGHDPI_SCALING", "ELECTRON_OZONE_PLATFORM_HINT", "MOZ_DBUS_REMOTE", "I3SOCK", "SWAYSOCK",
    "HYPRLAND_INSTANCE_SIGNATURE", "NIRI_SOCKET", "PIPEWIRE_REMOTE", "PULSE_SERVER")
SCREEN: dict = {"proc": None, "display": None, "cookie": b"", "dir": "", "auth": "", "bus": "", "dbus": None,
                "wm": None, "wm_name": "", "size": (0, 0), "started": 0.0, "error": "", "user": 0.0,
                "binds": {}, "conn": {}, "logf": None, "frame": None, "wm_ready": False, "sandboxed": False}
SCREEN_LOCK = threading.RLock()                         # запуск / остановка экрана
SCREEN_LOCKS = {"view": threading.Lock(), "act": threading.Lock(), "user": threading.Lock()}  # снимки / ввод агента / ввод из панели
SCREEN_SHOTS: collections.OrderedDict = collections.OrderedDict()   # снимки для ленты: id -> png
SCREEN_OCR: collections.OrderedDict = collections.OrderedDict()     # кэш OCR по снимку
SCREEN_TESS: dict = {}
SCREEN_COUNTER = {"shot": 0}
USER_CONTROL_IDLE = 180                                 # без ввода столько секунд — управление снова у агента
SCREEN_BG = 0x30343C


class XError(Exception):
    pass


X_ATOMS = {"PRIMARY": 1, "SECONDARY": 2, "ATOM": 4, "CARDINAL": 6, "STRING": 31, "WINDOW": 33,
           "WM_HINTS": 35, "WM_NAME": 39, "WM_NORMAL_HINTS": 40, "WM_CLASS": 67, "WM_TRANSIENT_FOR": 68}


def _pad4(b: bytes) -> bytes:
    return b + b"\0" * (-len(b) % 4)


class XConn:
    """Минимальный клиент протокола X11 для экрана агента: окна и их свойства, снимок экрана,
    сообщения оконному менеджеру, мышь и клавиатура через расширение XTEST."""

    def __init__(self, display: int, cookie: bytes, timeout: float = 20.0):
        path = f"/tmp/.X11-unix/X{display}"
        err: Exception | None = None
        for addr in (path, "\0" + path):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(timeout)
            try:
                s.connect(addr)
                break
            except OSError as e:
                s.close()
                err = e
        else:
            raise XError(f"cannot connect to the agent screen :{display} ({err})")
        self.sock, self.timeout, self.broken = s, timeout, False
        name = b"MIT-MAGIC-COOKIE-1"
        s.sendall(struct.pack("<BxHHHHxx", 0x6C, 11, 0, len(name), len(cookie)) + _pad4(name) + _pad4(cookie))
        head = self._recv(8)
        body = self._recv(struct.unpack_from("<H", head, 6)[0] * 4)
        if head[0] != 1:
            s.close()
            why = bytes(body[:head[1]]).decode("latin-1", "replace").strip() if head[0] == 0 else "authentication"
            raise XError(f"the agent screen refused the connection: {why}")
        (_rel, self.rid_base, self.rid_mask, _mb, vlen, _maxreq, _nscr, nfmt, order, _bo, _su, _sp,
         self.min_kc, self.max_kc) = struct.unpack_from("<IIIIHHBBBBBBBB", body, 0)
        self.msb = order == 1
        off = 32 + vlen + (-vlen % 4)
        self.bpp = {}
        for _ in range(nfmt):
            depth, bpp = struct.unpack_from("<BB", body, off)
            self.bpp[depth] = bpp
            off += 8
        (self.root, _cm, _wp, _bp, _em, self.width, self.height, _wmm, _hmm, _mi, _ma, rvis, _bs, _su2,
         self.depth, ndep) = struct.unpack_from("<IIIIIHHHHHHIBBBB", body, off)
        off += 40
        self.masks = (0xFF0000, 0xFF00, 0xFF)
        for _ in range(ndep):
            nvis = struct.unpack_from("<H", body, off + 2)[0]
            off += 8
            for _ in range(nvis):
                vid, _c, _b, _e, rm, gm, bm = struct.unpack_from("<IBBHIII", body, off)
                if vid == rvis:
                    self.masks = (rm, gm, bm)
                off += 24
        self.seq = 0
        self.atoms = dict(X_ATOMS)
        self.events: collections.deque = collections.deque(maxlen=64)
        self.next_id = 0
        self._xtest: int | None = None

    def close(self) -> None:
        self.broken = True
        try:
            self.sock.close()
        except OSError:
            pass

    def _recv(self, n: int) -> bytearray:
        buf = bytearray(n)
        mv = memoryview(buf)
        got = 0
        try:
            while got < n:
                k = self.sock.recv_into(mv[got:], n - got)
                if not k:
                    raise XError("the agent screen closed the connection")
                got += k
        except OSError as e:
            self.broken = True
            raise XError(f"agent screen connection: {e}") from None
        except XError:
            self.broken = True
            raise
        return buf

    def send(self, data: bytes, count: int = 1) -> None:
        """Запросы без ответа (несколько сразу — одним пакетом)."""
        try:
            self.sock.sendall(data)
        except OSError as e:
            self.broken = True
            raise XError(f"agent screen connection: {e}") from None
        self.seq = (self.seq + count) & 0xFFFF

    def _packet(self) -> bytearray:
        pkt = self._recv(32)
        t = pkt[0] & 0x7F
        if t == 1 or t == 35:                       # ответ или GenericEvent: есть продолжение
            n = struct.unpack_from("<I", pkt, 4)[0]
            if n:
                pkt += self._recv(n * 4)
        return pkt

    def req(self, data: bytes) -> bytearray:
        self.send(data)
        want = self.seq
        while True:
            pkt = self._packet()
            t = pkt[0] & 0x7F
            rseq = struct.unpack_from("<H", pkt, 2)[0]
            if t == 1 and rseq == want:
                return pkt
            if t == 0 and rseq == want:
                raise XError(f"X error {pkt[1]} for request {data[0]} (value 0x{struct.unpack_from('<I', pkt, 4)[0]:x})")
            if t == 31:
                self.events.append(bytes(pkt))

    def sync(self) -> None:
        self.req(struct.pack("<BxH", 43, 1))

    def wait_event(self, etype: int, timeout: float) -> bytes | None:
        deadline = time.time() + timeout
        while True:
            for ev in list(self.events):
                if ev[0] & 0x7F == etype:
                    self.events.remove(ev)
                    return ev
            left = deadline - time.time()
            if left <= 0:
                return None
            r, _, _ = select.select([self.sock], [], [], left)
            if r:
                pkt = self._packet()
                if pkt[0] & 0x7F not in (0, 1):
                    self.events.append(bytes(pkt))

    def atom(self, name: str, create: bool = False) -> int:
        a = self.atoms.get(name)
        if a:
            return a
        b = name.encode()
        r = self.req(struct.pack("<BBHH2x", 16, 0 if create else 1, 2 + (len(b) + 3) // 4, len(b)) + _pad4(b))
        a = struct.unpack_from("<I", r, 8)[0]
        if a:
            self.atoms[name] = a
        return a

    def prop(self, win: int, name: str, delete: bool = False, words: int = 1 << 16) -> tuple[int, int, bytes]:
        a = self.atom(name)
        if not a:
            return 0, 0, b""
        r = self.req(struct.pack("<BBHIIIII", 20, 1 if delete else 0, 6, win, a, 0, 0, words))
        fmt = r[1]
        typ, _after, n = struct.unpack_from("<III", r, 8)
        return typ, fmt, (bytes(r[32:32 + n * (fmt // 8)]) if fmt else b"")

    def cards(self, win: int, name: str) -> list[int]:
        _t, fmt, v = self.prop(win, name)
        if fmt != 32 or not v:
            return []
        return list(struct.unpack(f"<{len(v) // 4}I", v[:len(v) // 4 * 4]))

    def title(self, win: int) -> str:
        _t, fmt, v = self.prop(win, "_NET_WM_NAME")
        if fmt == 8 and v:
            return v.decode("utf-8", "replace")
        _t, fmt, v = self.prop(win, "WM_NAME")
        if fmt == 8 and v:
            try:
                return v.decode("utf-8")
            except UnicodeDecodeError:
                return v.decode("latin-1")
        return ""

    def wm_class(self, win: int) -> str:
        _t, fmt, v = self.prop(win, "WM_CLASS")
        parts = [p.decode("utf-8", "replace") for p in v.split(b"\0") if p] if fmt == 8 else []
        return parts[-1] if parts else ""

    def geometry(self, win: int) -> tuple[int, int, int, int]:
        r = self.req(struct.pack("<BxHI", 14, 2, win))
        return struct.unpack_from("<hhHH", r, 12)

    def to_root(self, win: int) -> tuple[int, int]:
        r = self.req(struct.pack("<BxHIIhh", 40, 4, win, self.root, 0, 0))
        return struct.unpack_from("<hh", r, 12)

    def tree(self, win: int) -> tuple[int, list[int]]:
        r = self.req(struct.pack("<BxHI", 15, 2, win))
        parent, n = struct.unpack_from("<IH", r, 12)
        return parent, list(struct.unpack_from(f"<{n}I", r, 32))

    def attrs(self, win: int) -> tuple[int, bool, int]:
        r = self.req(struct.pack("<BxHI", 3, 2, win))
        return r[26], bool(r[27]), struct.unpack_from("<H", r, 12)[0]      # map_state, override, class

    def pointer(self) -> tuple[int, int]:
        r = self.req(struct.pack("<BxHI", 38, 2, self.root))
        return struct.unpack_from("<hh", r, 16)

    def focus(self) -> int:
        r = self.req(struct.pack("<BxH", 43, 1))
        return struct.unpack_from("<I", r, 8)[0]

    def image(self, x: int, y: int, w: int, h: int) -> memoryview:
        """Пиксели экрана (ZPixmap, 32 бита на точку)."""
        if self.bpp.get(self.depth) != 32:
            raise XError(f"unsupported screen format: depth {self.depth}")
        r = self.req(struct.pack("<BBHIhhHHI", 73, 2, 5, self.root, x, y, w, h, 0xFFFFFFFF))
        return memoryview(r)[32:32 + w * h * 4]

    def client_message(self, win: int, mtype: str, data: list[int], to_root: bool = True) -> None:
        a = self.atom(mtype, create=True)
        ev = struct.pack("<BBHII5I", 33, 32, 0, win, a, *(list(data) + [0] * 5)[:5])
        dest, mask = (self.root, 0x180000) if to_root else (win, 0)
        self.send(struct.pack("<BBHII", 25, 0, 11, dest, mask) + ev)

    def configure(self, win: int, x=None, y=None, w=None, h=None, raise_: bool = False) -> None:
        mask, vals = 0, []
        for bit, v in ((1, x), (2, y), (4, w), (8, h)):
            if v is not None:
                mask |= bit
                vals.append(int(v) & 0xFFFFFFFF)
        if raise_:
            mask |= 0x40
            vals.append(0)
        if mask:
            self.send(struct.pack("<BxHIH2x", 12, 3 + len(vals), win, mask) + struct.pack(f"<{len(vals)}I", *vals))

    def set_focus(self, win: int) -> None:
        self.send(struct.pack("<BBHII", 42, 1, 3, win, 0))

    def kill_client(self, win: int) -> None:
        self.send(struct.pack("<BxHI", 113, 2, win))

    def set_background(self, pixel: int) -> None:
        self.send(struct.pack("<BxHIII", 2, 4, self.root, 0x2, pixel))
        self.send(struct.pack("<BBHIhhHH", 61, 0, 4, self.root, 0, 0, 0, 0))

    def xtest(self) -> int:
        if self._xtest is None:
            b = b"XTEST"
            r = self.req(struct.pack("<BxHH2x", 98, 2 + (len(b) + 3) // 4, len(b)) + _pad4(b))
            if not r[8]:
                raise XError("the agent screen has no XTEST extension")
            self._xtest = r[9]
        return self._xtest

    def fake(self, kind: int, detail: int, x: int = 0, y: int = 0, delay: int = 0) -> bytes:
        """Запрос XTEST FakeInput: 2/3 — клавиша вниз/вверх, 4/5 — кнопка мыши, 6 — движение (delay — мс)."""
        return struct.pack("<BBHBBHIIIIhhIHBB", self.xtest(), 2, 9, kind, detail, 0, delay,
                           self.root if kind == 6 else 0, 0, 0, x, y, 0, 0, 0, 0)

    def run(self, reqs: list[bytes]) -> None:
        for i in range(0, len(reqs), 200):
            part = reqs[i:i + 200]
            self.send(b"".join(part), len(part))
            self.sync()

    def keymap(self) -> tuple[int, list[int]]:
        n = self.max_kc - self.min_kc + 1
        r = self.req(struct.pack("<BxHBB2x", 101, 2, self.min_kc, n))
        kpk = r[1]
        return kpk, list(struct.unpack_from(f"<{n * kpk}I", r, 32))

    def set_keysyms(self, keycode: int, kpk: int, syms: list[int]) -> None:
        syms = (list(syms) + [0] * kpk)[:kpk]
        self.send(struct.pack("<BBHBB2x", 100, 1, 2 + kpk, keycode, kpk) + struct.pack(f"<{kpk}I", *syms))

    def new_id(self) -> int:
        self.next_id += 1
        return self.rid_base | (self.next_id & self.rid_mask)

    def read_selection(self, name: str = "CLIPBOARD", timeout: float = 2.0) -> str | None:
        win = self.new_id()
        self.send(struct.pack("<BBHIIhhHHHHII", 1, 0, 8, win, self.root, -10, -10, 1, 1, 0, 2, 0, 0))
        try:
            sel, utf8 = self.atom(name, True), self.atom("UTF8_STRING", True)
            prop = self.atom("NCODEX_SELECTION", True)
            self.send(struct.pack("<BxHIIIII", 24, 6, win, sel, utf8, prop, 0))
            ev = self.wait_event(31, timeout)
            if ev is None or not struct.unpack_from("<I", ev, 20)[0]:
                return None
            typ, fmt, v = self.prop(win, "NCODEX_SELECTION", delete=True, words=1 << 20)
            if typ and typ == self.atom("INCR"):
                return None
            return v.decode("utf-8", "replace") if fmt == 8 else None
        finally:
            self.send(struct.pack("<BxHI", 4, 2, win))


# ── клавиши: имена → keysym ──
KEY_NAMES = {
    "return": 0xFF0D, "enter": 0xFF0D, "kp_enter": 0xFF8D, "tab": 0xFF09, "escape": 0xFF1B, "esc": 0xFF1B,
    "backspace": 0xFF08, "delete": 0xFFFF, "del": 0xFFFF, "insert": 0xFF63, "ins": 0xFF63, "home": 0xFF50,
    "end": 0xFF57, "page_up": 0xFF55, "pageup": 0xFF55, "pgup": 0xFF55, "prior": 0xFF55, "page_down": 0xFF56,
    "pagedown": 0xFF56, "pgdn": 0xFF56, "next": 0xFF56, "left": 0xFF51, "up": 0xFF52, "right": 0xFF53,
    "down": 0xFF54, "arrowleft": 0xFF51, "arrowup": 0xFF52, "arrowright": 0xFF53, "arrowdown": 0xFF54,
    "space": 0x20, "spacebar": 0x20, "menu": 0xFF67, "contextmenu": 0xFF67, "print": 0xFF61,
    "printscreen": 0xFF61, "pause": 0xFF13, "caps_lock": 0xFFE5, "capslock": 0xFFE5, "num_lock": 0xFF7F,
    "numlock": 0xFF7F, "scroll_lock": 0xFF14, "scrolllock": 0xFF14, "plus": 0x2B, "minus": 0x2D,
    "equal": 0x3D, "comma": 0x2C, "period": 0x2E, "slash": 0x2F, "backslash": 0x5C, "semicolon": 0x3B,
    "apostrophe": 0x27, "quote": 0x27, "grave": 0x60, "bracketleft": 0x5B, "bracketright": 0x5D,
    "shift_l": 0xFFE1, "shift_r": 0xFFE2, "control_l": 0xFFE3, "control_r": 0xFFE4, "alt_l": 0xFFE9,
    "alt_r": 0xFFEA, "super_l": 0xFFEB, "super_r": 0xFFEC, "meta_l": 0xFFEB, "iso_level3_shift": 0xFE03,
}
MOD_KEYS = {"shift": 0xFFE1, "ctrl": 0xFFE3, "control": 0xFFE3, "alt": 0xFFE9, "option": 0xFFE9,
            "super": 0xFFEB, "win": 0xFFEB, "windows": 0xFFEB, "meta": 0xFFEB, "cmd": 0xFFEB, "command": 0xFFEB,
            "altgr": 0xFE03}
MOD_SYMS = set(MOD_KEYS.values()) | {0xFFE2, 0xFFE4, 0xFFEA, 0xFFEC}
SHIFT = 0xFFE1
BUTTONS = {"left": 1, "middle": 2, "right": 3, "back": 8, "forward": 9}


def char_keysym(ch: str) -> int:
    if ch == "\n":
        return 0xFF0D
    if ch == "\t":
        return 0xFF09
    o = ord(ch)
    if 0x20 <= o <= 0x7E or 0xA0 <= o <= 0xFF:
        return o
    return 0x01000000 | o


def key_keysym(name: str) -> int:
    n = str(name).strip()
    if len(n) == 1:
        return char_keysym(n)
    low = n.lower()
    if low in KEY_NAMES:
        return KEY_NAMES[low]
    if low in MOD_KEYS:
        return MOD_KEYS[low]
    m = re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", low)
    if m:
        return 0xFFBE + int(m.group(1)) - 1
    m = re.fullmatch(r"kp_?([0-9])", low)
    if m:
        return 0xFFB0 + int(m.group(1))
    if re.fullmatch(r"0x[0-9a-f]{2,8}", low):
        return int(low, 16)
    raise ToolError(f"Unknown key {n!r}. Use names like Return, Escape, Tab, BackSpace, Delete, Home, End, "
                    "Page_Up, Page_Down, Up/Down/Left/Right, F1-F12, space or a single character, combined with "
                    "ctrl/alt/shift/super, e.g. 'ctrl+s', 'ctrl+shift+t', 'alt+F4'.")


def parse_combo(combo: str) -> tuple[list[int], int]:
    """'ctrl+shift+t' → ([Control_L, Shift_L], 't')."""
    c = str(combo).strip()
    if not c:
        raise ToolError("empty key name")
    if c == "+" or c.endswith("++"):
        parts = [p for p in c[:-1].split("+") if p] + ["+"]
    else:
        parts = [p for p in c.split("+") if p.strip()]
    *mods, key = [p.strip() for p in parts]
    mod_syms = []
    for m in mods:
        ks = MOD_KEYS.get(m.lower()) or KEY_NAMES.get(m.lower())
        if not ks or ks not in MOD_SYMS:
            raise ToolError(f"{m!r} in {c!r} is not a modifier (use ctrl, alt, shift, super)")
        mod_syms.append(ks)
    if mods and len(key) == 1 and key.isalpha():
        key = key.lower()
    return mod_syms, key_keysym(key)


def _key_table(x: XConn, needed: set[int]) -> dict[int, tuple[int, int]]:
    """keysym → (keycode, уровень). Чего нет в раскладке, временно назначается на свободные клавиши
    (и остаётся там, чтобы программы успели перечитать раскладку — так не теряются буквы)."""
    kpk, syms = x.keymap()
    table: dict[int, tuple[int, int]] = {}
    spare = []
    for i in range(x.max_kc - x.min_kc + 1):
        kc = x.min_kc + i
        row = syms[i * kpk:(i + 1) * kpk]
        if not any(row):
            spare.append(kc)
            continue
        for level in range(min(2, kpk)):
            if row[level] and row[level] not in table:
                table[row[level]] = (kc, level)
    missing = [k for k in needed if k not in table]
    if not missing:
        return table
    binds = SCREEN["binds"]
    ours = set(binds.values())
    free = [kc for kc in spare if kc not in ours]
    for ks in missing:
        if free:
            kc = free.pop(0)
        else:
            old = next((k for k in binds if k not in needed), None)
            if old is None:
                raise ToolError("too many different characters at once - type the text in smaller parts")
            kc = binds.pop(old)
            table.pop(old, None)
        binds[ks] = kc
        x.set_keysyms(kc, kpk, [ks, ks])
        table[ks] = (kc, 0)
    x.sync()
    time.sleep(0.15)          # программы получают MappingNotify и перечитывают раскладку
    return table


def x_type(x: XConn, text: str, delay_ms: int = 4) -> None:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    syms = [char_keysym(c) for c in text]
    for start in range(0, len(syms), 300):           # частями: свободных клавиш на всё может не хватить
        part = syms[start:start + 300]
        table = _key_table(x, set(part) | {SHIFT})
        shift = table.get(SHIFT, (0, 0))[0]
        reqs: list[bytes] = []
        for ks in part:
            kc, level = table[ks]
            if level == 1 and shift:
                reqs.append(x.fake(2, shift))
            reqs += [x.fake(2, kc, delay=delay_ms), x.fake(3, kc)]
            if level == 1 and shift:
                reqs.append(x.fake(3, shift))
        x.run(reqs)


def x_combo(x: XConn, combo: str, repeat: int = 1) -> None:
    mods, ks = parse_combo(combo)
    table = _key_table(x, set(mods) | {ks, SHIFT})
    kc, level = table[ks]
    if level == 1 and SHIFT not in mods and ks not in MOD_SYMS:
        mods = mods + [SHIFT]
    mkc = [table[m][0] for m in mods]
    reqs: list[bytes] = []
    for _ in range(max(1, repeat)):
        reqs += [x.fake(2, k) for k in mkc]
        reqs += [x.fake(2, kc, delay=8), x.fake(3, kc, delay=8)]
        reqs += [x.fake(3, k) for k in reversed(mkc)]
    x.run(reqs)


def x_click(x: XConn, px: int, py: int, button: int = 1, count: int = 1, mods: list[int] | None = None) -> None:
    table = _key_table(x, set(mods)) if mods else {}
    mkc = [table[m][0] for m in mods or []]
    reqs = [x.fake(6, 0, px, py)] + [x.fake(2, k) for k in mkc]
    for i in range(max(1, count)):
        reqs += [x.fake(4, button, delay=70 if i else 30), x.fake(5, button, delay=15)]
    reqs += [x.fake(3, k) for k in reversed(mkc)]
    x.run(reqs)


def x_drag(x: XConn, x1: int, y1: int, x2: int, y2: int, button: int = 1) -> None:
    steps = max(6, min(40, int(math.hypot(x2 - x1, y2 - y1) / 25)))
    reqs = [x.fake(6, 0, x1, y1), x.fake(4, button, delay=40)]
    for i in range(1, steps + 1):
        reqs.append(x.fake(6, 0, x1 + (x2 - x1) * i // steps, y1 + (y2 - y1) * i // steps, delay=12))
    reqs.append(x.fake(5, button, delay=60))
    x.run(reqs)


def x_scroll(x: XConn, px: int, py: int, direction: str, amount: int) -> None:
    b = {"up": 4, "down": 5, "left": 6, "right": 7}[direction]
    reqs = [x.fake(6, 0, px, py)]
    for i in range(amount):
        reqs += [x.fake(4, b, delay=25 if i else 20), x.fake(5, b)]
    x.run(reqs)


# ── запуск и остановка экрана ──
class _XUse:
    """with _XUse('view') as x: — своё соединение и замок для снимков ('view') и для ввода ('act')."""

    def __init__(self, kind: str, timeout: float = 30.0):
        self.kind, self.lock, self.timeout = kind, SCREEN_LOCKS[kind], timeout

    def __enter__(self) -> XConn:
        if not self.lock.acquire(timeout=self.timeout):
            raise ToolError("the agent screen is busy with another action - try again in a few seconds")
        try:
            if SCREEN.get("display") is None:
                raise ToolError("the agent screen is not running")
            x = SCREEN["conn"].get(self.kind)
            if x is None or x.broken:
                try:
                    x = XConn(SCREEN["display"], SCREEN["cookie"])
                except (XError, OSError) as e:
                    raise ToolError(f"agent screen: {e}") from None
                SCREEN["conn"][self.kind] = x
            return x
        except BaseException:
            self.lock.release()
            raise

    def __exit__(self, et, ev, tb):
        try:
            if et is not None and issubclass(et, (XError, OSError)):
                x = SCREEN["conn"].pop(self.kind, None)
                if x:
                    x.close()
        finally:
            self.lock.release()
        if et is not None and issubclass(et, XError):
            raise ToolError(f"agent screen: {ev}") from None
        return False


def screen_enabled() -> bool:
    return str(CFG.get("screen") or "on") != "off"


def screen_size() -> tuple[int, int]:
    m = re.fullmatch(r"(\d{3,4})x(\d{3,4})", str(CFG.get("screen_size") or ""))
    return (int(m.group(1)), int(m.group(2))) if m else (1280, 800)


def screen_running() -> bool:
    p = SCREEN.get("proc")
    return bool(p) and p.poll() is None


def screen_wm_found() -> str:
    return next((n for n, _ in SCREEN_WMS if shutil.which(n)), "")


def tess_langs() -> list[str]:
    exe = shutil.which("tesseract")
    if not exe:
        return []
    if SCREEN_TESS.get("exe") != exe:
        try:
            r = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=20)
            langs = [ln.strip() for ln in (r.stdout + r.stderr).splitlines()[1:]
                     if re.fullmatch(r"[a-z_]{3,12}", ln.strip()) and ln.strip() != "osd"]
        except (OSError, subprocess.SubprocessError):
            langs = []
        SCREEN_TESS.update(exe=exe, langs=langs)
    return SCREEN_TESS["langs"]


def screen_deps() -> dict:
    langs = tess_langs()
    return {"xvfb": bool(shutil.which("Xvfb")), "wm": screen_wm_found(), "ocr": bool(langs),
            "ocr_langs": [lng for lng in ("rus", "eng") if lng in langs] or langs[:3],
            "dbus": bool(shutil.which("dbus-daemon")), "browser": _browser_found()[0]}


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _screen_cleanup_stale() -> None:
    """Экраны от упавшего ncodex: владелец уже не работает — гасим их Xvfb и шину, папку убираем."""
    for d in Path("/tmp").glob(f"ncodex-screen-{os.getuid()}-*"):
        try:
            st = os.lstat(d)
            if st.st_uid != os.getuid() or not os.path.isdir(d) or os.path.islink(d):
                continue
            owner = int((d / "owner").read_text() or 0)
        except (OSError, ValueError):
            owner = 0
        if owner and owner != os.getpid() and _pid_alive(owner):
            continue
        if str(d) == SCREEN.get("dir"):
            continue
        for name in ("xvfb.pid", "dbus.pid", "wm.pid"):
            try:
                pid_s, _, mark = (d / name).read_text().strip().partition(" ")
                pid = int(pid_s)
                cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
            except (OSError, ValueError):
                continue
            if (mark.encode() if mark else str(d).encode()) in cmd:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
        shutil.rmtree(d, ignore_errors=True)


def _xauth_entry(display: int, cookie: bytes) -> bytes:
    def f(b: bytes) -> bytes:
        return struct.pack(">H", len(b)) + b
    return struct.pack(">H", 0xFFFF) + f(b"") + f(str(display).encode()) + f(b"MIT-MAGIC-COOKIE-1") + f(cookie)


def _wait_ready(r: int, proc: subprocess.Popen, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        ready, _, _ = select.select([r], [], [], 0.2)
        if ready:
            return bool(os.read(r, 64).strip())
        if proc.poll() is not None:
            return False
    return False


def _screen_profile_dirs() -> Path:
    prof = Path(os.path.realpath(SCREEN_PROFILE))
    for sub in ("config", "data", "cache", "state"):
        (prof / sub).mkdir(parents=True, exist_ok=True)
    real = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local" / "share")
    for sub in ("fonts", "icons", "applications", "flatpak"):         # шрифты и программы пользователя — общие
        link, target = prof / "data" / sub, real / sub
        if target.is_dir() and not os.path.lexists(link):
            try:
                os.symlink(target, link)
            except OSError:
                pass
    return prof


def screen_env(env: dict, apps: bool = False) -> dict:
    """Окружение программ на экране агента: свой DISPLAY и D-Bus, без Wayland, IME и масштаба пользователя.
    apps=True — ещё и свой профиль (настройки, кэш), чтобы не задеть открытые у пользователя программы."""
    env = dict(env)
    n = SCREEN.get("display")
    if n is None:
        return env
    real_run = env.get("XDG_RUNTIME_DIR") or os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    for k in SCREEN_SESSION_VARS:
        env.pop(k, None)
    env.update({"DISPLAY": f":{n}", "XAUTHORITY": SCREEN["auth"], "XDG_SESSION_TYPE": "x11", "GDK_BACKEND": "x11",
                "QT_QPA_PLATFORM": "xcb", "SDL_VIDEODRIVER": "x11", "MOZ_ENABLE_WAYLAND": "0",
                "ELECTRON_OZONE_PLATFORM_HINT": "x11", "CLUTTER_BACKEND": "x11", "LIBGL_ALWAYS_SOFTWARE": "1"})
    env.update(NO_AT_BRIDGE="1", GTK_A11Y="none")
    # своя шина D-Bus: программы с «одним экземпляром» не найдут уже открытые у пользователя окна
    env["DBUS_SESSION_BUS_ADDRESS"] = SCREEN.get("bus") or f"unix:path={SCREEN['dir']}/no-bus"
    if apps:
        prof = _screen_profile_dirs()
        for sub, var in (("config", "XDG_CONFIG_HOME"), ("data", "XDG_DATA_HOME"), ("cache", "XDG_CACHE_HOME"),
                         ("state", "XDG_STATE_HOME")):
            env[var] = str(prof / sub)
        env["XDG_RUNTIME_DIR"] = str(Path(SCREEN["dir"]) / "run")
    if CFG.get("screen_sound"):
        if apps:
            env["PULSE_SERVER"] = f"unix:{real_run}/pulse/native"
            env["PIPEWIRE_RUNTIME_DIR"] = real_run
    else:
        env.update(PULSE_SERVER="unix:/dev/null", PIPEWIRE_REMOTE="ncodex-muted", SDL_AUDIODRIVER="dummy",
                   AUDIODEV="null")
        env.pop("PIPEWIRE_RUNTIME_DIR", None)
    return env


def _screen_start() -> None:
    mode = command_mode()
    if mode == "off":
        raise ToolError("The agent screen needs shell commands, which are turned off in ncodex settings.")
    if mode == "sandbox" and not SANDBOX["ok"]:
        raise ToolError(f"The command sandbox is unavailable ({SANDBOX['why']}), so the agent screen cannot start "
                        "safely. Install bubblewrap (sudo pacman -S bubblewrap) or switch commands to full mode.")
    xvfb = shutil.which("Xvfb")
    if not xvfb:
        raise ToolError("The agent screen needs Xvfb, which is not installed on this computer. Ask the user to run "
                        f"`sudo pacman -S --needed {SCREEN_PKGS}` (or re-run the ncodex installer), then try again.")
    _screen_cleanup_stale()
    w, h = screen_size()
    d = Path(tempfile.mkdtemp(prefix=f"ncodex-screen-{os.getuid()}-", dir="/tmp"))
    (d / "owner").write_text(str(os.getpid()))
    (d / "run").mkdir(mode=0o700)
    logf = open(d / "screen.log", "ab")
    cookie = secrets.token_bytes(16)
    auth = d / "Xauthority"
    proc, n, why = None, None, ""
    for n in range(70, 130):
        if os.path.exists(f"/tmp/.X{n}-lock") or os.path.exists(f"/tmp/.X11-unix/X{n}"):
            continue
        auth.write_bytes(_xauth_entry(n, cookie))
        os.chmod(auth, 0o600)
        r, wfd = os.pipe()
        try:
            proc = subprocess.Popen(
                [xvfb, f":{n}", "-screen", "0", f"{w}x{h}x24", "-nolisten", "tcp", "-auth", str(auth), "-noreset",
                 "-dpi", "96", "-displayfd", str(wfd)], pass_fds=(wfd,), stdin=subprocess.DEVNULL, stdout=logf,
                stderr=subprocess.STDOUT, **NEW_GROUP, cwd=str(d))
        except OSError as e:
            os.close(r)
            os.close(wfd)
            shutil.rmtree(d, ignore_errors=True)
            raise ToolError(f"cannot start Xvfb: {e}")
        os.close(wfd)
        ok = _wait_ready(r, proc, 15)
        os.close(r)
        if ok:
            break
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc = None
        logf.flush()
        try:
            why = (d / "screen.log").read_text(errors="replace")[-600:]
        except OSError:
            why = ""
        if not re.search(r"already active|server already running|listening sockets|in use", why, re.I):
            break
    if proc is None:
        logf.close()
        shutil.rmtree(d, ignore_errors=True)
        raise ToolError("Xvfb could not start the agent screen" + (f": {why.strip()[-400:]}" if why.strip() else ""))
    (d / "xvfb.pid").write_text(str(proc.pid))
    SCREEN.update(proc=proc, display=n, cookie=cookie, dir=str(d), auth=str(auth), size=(w, h), started=time.time(),
                  error="", binds={}, conn={}, bus="", dbus=None, wm=None, wm_name="", logf=logf, frame=None)
    for attempt in range(4):
        try:
            with _XUse("view") as x:
                SCREEN["size"] = (x.width, x.height)
                x.set_background(SCREEN_BG)
                x.sync()
            break
        except ToolError as e:
            if attempt < 3 and proc.poll() is None:
                time.sleep(0.4)
                continue
            try:
                tail = (d / "screen.log").read_text(errors="replace").strip()[-300:]
            except OSError:
                tail = ""
            _screen_teardown()
            raise ToolError(f"the agent screen started but does not answer: {e}" + (f" ({tail})" if tail else ""))
    sandboxed = mode == "sandbox"
    SCREEN["sandboxed"] = sandboxed

    def infra(argv: list[str]) -> list[str]:
        """Шина и оконный менеджер — в той же песочнице, что и команды: из меню WM или через запуск
        служб D-Bus программы не выйдут за её пределы."""
        if not sandboxed:
            return argv
        return sandbox_prefix(WS.roots[0] if WS and WS.roots and os.path.isdir(WS.roots[0]) else "/") + argv
    dbus = shutil.which("dbus-daemon")
    if dbus:
        sock = d / "bus"
        try:
            env = screen_env(command_env(), apps=True)
            p = spawn(infra([dbus, "--session", "--nofork", "--nopidfile", f"--address=unix:path={sock}"]),
                      env=env, stdin=subprocess.DEVNULL, stdout=logf,
                      stderr=subprocess.STDOUT, **NEW_GROUP, cwd=str(d))
            for _ in range(40):
                if sock.exists() or p.poll() is not None:
                    break
                time.sleep(0.05)
            if sock.exists():
                SCREEN.update(dbus=p, bus=f"unix:path={sock}")
                (d / "dbus.pid").write_text(str(p.pid))
            elif p.poll() is None:
                _stop_proc(p)
        except (OSError, ToolError):
            pass
    for name, extra in SCREEN_WMS:
        exe = shutil.which(name)
        if not exe:
            continue
        try:
            env = screen_env(command_env(), apps=True)
            p = spawn(infra([exe, *extra]), env=env, stdin=subprocess.DEVNULL,
                      stdout=logf, stderr=subprocess.STDOUT, **NEW_GROUP, cwd=str(d))
        except (OSError, ToolError):
            continue
        SCREEN.update(wm=p, wm_name=name)
        (d / "wm.pid").write_text(f"{p.pid} {name}")
        break
    w, h = SCREEN["size"]
    log(f"экран агента запущен: :{n}, {w}×{h}" + (f", окна — {SCREEN['wm_name']}" if SCREEN["wm"] else
                                                  ", без оконного менеджера (sudo pacman -S openbox)"))
    BUS.emit("screen", screen_status())


def _wait_wm(timeout: float = 4.0) -> None:
    p = SCREEN.get("wm")
    if not p or SCREEN.get("wm_ready"):
        return
    deadline = time.time() + timeout
    while time.time() < deadline and p.poll() is None:
        try:
            with _XUse("view") as x:
                if x.cards(x.root, "_NET_SUPPORTING_WM_CHECK"):
                    SCREEN["wm_ready"] = True
                    return
        except ToolError:
            return
        time.sleep(0.1)


def screen_ensure(wait_wm: bool = True, quick: bool = False) -> None:
    """Запустить экран агента, если он ещё не работает. quick=True (для обычных команд): после неудачного
    запуска две минуты не пробовать снова, чтобы каждая команда не ждала Xvfb."""
    if not screen_enabled():
        raise ToolError("The agent screen is turned off in ncodex settings (Settings → Экран агента). Ask the user "
                        "to turn it on.")
    with SCREEN_LOCK:
        if not screen_running():
            if quick and SCREEN.get("error") and time.time() - float(SCREEN.get("fail_at") or 0) < 120:
                raise ToolError(SCREEN["error"])
            if SCREEN.get("proc") is not None:
                log("экран агента перестал отвечать — запускаю заново")
                _screen_teardown()
            try:
                _screen_start()
            except ToolError as e:
                SCREEN.update(error=str(e), fail_at=time.time())
                BUS.emit("screen", screen_status())
                raise
    if wait_wm:
        _wait_wm()


def _stop_proc(p: subprocess.Popen | None) -> None:
    if not p or p.poll() is not None:
        return
    for sig, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 3)):
        try:
            os.killpg(p.pid, sig)
        except OSError:
            try:
                p.send_signal(sig)
            except OSError:
                pass
        try:
            p.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def _screen_teardown() -> None:
    for x in list(SCREEN["conn"].values()):
        x.close()
    SCREEN["conn"] = {}
    for key in ("wm", "dbus", "proc"):
        _stop_proc(SCREEN.get(key))
    if SCREEN.get("logf"):
        try:
            SCREEN["logf"].close()
        except OSError:
            pass
    if SCREEN.get("dir"):
        shutil.rmtree(SCREEN["dir"], ignore_errors=True)
    SCREEN.update(proc=None, display=None, cookie=b"", dir="", auth="", bus="", dbus=None, wm=None, wm_name="",
                  started=0.0, binds={}, logf=None, frame=None, user=0.0, wm_ready=False, sandboxed=False)


def screen_stop(reason: str = "") -> bool:
    with SCREEN_LOCK:
        if SCREEN.get("proc") is None:
            return False
        with JOBS_LOCK:
            jobs = [j for j in JOBS.values() if j.kind == "screen" and j.poll() is None]
        for j in jobs:
            try:
                j.stop()
            except Exception:  # noqa: BLE001
                pass
        _screen_teardown()
    log("экран агента остановлен" + (f" ({reason})" if reason else ""))
    BUS.emit("screen", screen_status())
    return True


def screen_restart() -> None:
    screen_stop("перезапуск")
    screen_ensure(wait_wm=False)


def user_controls() -> bool:
    t = SCREEN.get("user") or 0.0
    if t and time.time() - t > USER_CONTROL_IDLE:
        SCREEN["user"] = 0.0
        log("управление экраном агента вернулось к ИИ-агенту (3 минуты без действий)")
        BUS.emit("screen", screen_status())
    return bool(SCREEN.get("user"))


def _check_user_control() -> None:
    if user_controls():
        raise ToolError("The user is controlling the agent screen right now (ncodex window → Экран tab), so your "
                        "screen actions are paused. Wait for them (e.g. check_user_messages with wait_sec=20) and "
                        "try again; screen_look still works if you want to watch.")


def screen_status() -> dict:
    run = screen_running()
    return {"enabled": screen_enabled(), "running": run, "display": SCREEN.get("display") if run else None,
            "size": list(SCREEN["size"]) if run else list(screen_size()), "wm": SCREEN.get("wm_name") if run else "",
            "started": SCREEN.get("started") if run else None, "user": bool(SCREEN.get("user")) and run,
            "sandboxed": bool(SCREEN.get("sandboxed")) and run, "error": "" if run else SCREEN.get("error") or "",
            "deps": screen_deps()}


# ── снимок экрана: пиксели → PNG (без сторонних библиотек) ──
CURSOR = ("B", "BB", "BWB", "BWWB", "BWWWB", "BWWWWB", "BWWWWWB", "BWWWWWWB", "BWWWWWWWB", "BWWWWWWWWB",
          "BWWWWWWWWWB", "BWWWWWWBBBBB", "BWWWBWWB", "BWWBBWWB", "BWB  BWWB", "BB   BWWB", "B     BWWB",
          "      BWWB", "       BB")


def screen_grab(region: tuple[int, int, int, int] | None = None) -> dict:
    with _XUse("view") as x:
        W, H = x.width, x.height
        rx, ry, rw, rh = region or (0, 0, W, H)
        data = bytes(x.image(rx, ry, rw, rh))
        mx, my = x.pointer()
        shifts = [m.bit_length() - 8 for m in x.masks]
        msb = x.msb
    idx = [(3 - s // 8) if msb else s // 8 for s in shifts]
    rgb = bytearray(rw * rh * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = data[idx[0]::4], data[idx[1]::4], data[idx[2]::4]
    return {"x": rx, "y": ry, "w": rw, "h": rh, "W": W, "H": H, "rgb": rgb, "crc": zlib.crc32(data),
            "mouse": (mx, my), "time": time.time()}


def _screen_bands(n: int = 25) -> list[int]:
    with _XUse("view") as x:
        W, H = x.width, x.height
        data = bytes(x.image(0, 0, W, H))
    step = max(1, (H + n - 1) // n) * W * 4
    return [zlib.crc32(data[i:i + step]) for i in range(0, len(data), step)]


def screen_settle(max_sec: float, quiet: float = 0.6, busy=None) -> bool:
    """Ждёт, пока картинка успокоится (страница догрузилась, окно дорисовалось): за `quiet` секунд
    поменялись максимум две полосы экрана — мигающий курсор и крутилка загрузки не мешают.
    busy() → True — ещё рано (например, у браузера ещё нет заголовка страницы)."""
    end = time.time() + max(0.0, max_sec)
    ref, since = None, time.time()
    while True:
        try:
            cur = _screen_bands()
        except (ToolError, OSError):
            return False
        now = time.time()
        if ref is None or sum(a != b for a, b in zip(ref, cur)) > 2:
            ref, since = cur, now
        elif now - since >= quiet and not (busy and busy()):
            return True
        if now >= end:
            return False
        time.sleep(0.2)


_GENERIC_TITLE = re.compile(r"^(?:(?:mozilla )?firefox|librewolf|waterfox|floorp|zen browser|chromium|"
                            r"(?:google )?chrome(?: for testing)?|brave|vivaldi|microsoft edge|yandex|"
                            r"new tab|новая вкладка|untitled|без названия)(?:\s*[-—–].*)?$", re.I)


def _window_title(wid: int) -> str:
    with _XUse("view") as x:
        wins, _active = screen_windows(x)
    return next((w["title"] for w in wins if w["id"] == wid), "")


def _draw_cursor(fr: dict) -> bytearray:
    rgb = bytearray(fr["rgb"])
    mx, my = fr["mouse"][0] - fr["x"], fr["mouse"][1] - fr["y"]
    w, h = fr["w"], fr["h"]
    for dy, row in enumerate(CURSOR):
        y = my + dy
        if not 0 <= y < h:
            continue
        for dx, c in enumerate(row):
            px = mx + dx
            if c == " " or not 0 <= px < w:
                continue
            o = (y * w + px) * 3
            rgb[o:o + 3] = b"\x00\x00\x00" if c == "B" else b"\xff\xff\xff"
    return rgb


def png_encode(w: int, h: int, rgb: bytes | bytearray, level: int = 6) -> bytes:
    stride = w * 3
    src = bytes(rgb)
    raw = b"".join(b"\0" + src[y * stride:(y + 1) * stride] for y in range(h))

    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, level)) + chunk(b"IEND", b""))


_POSTERIZE = bytes((v & 0xF0) | 0x08 for v in range(256))


def screen_png(fr: dict, cursor: bool = True, level: int = 2, limit: int = 900_000) -> bytes:
    rgb = _draw_cursor(fr) if cursor else fr["rgb"]
    png = png_encode(fr["w"], fr["h"], rgb, level)
    if len(png) > limit:                                 # много мелких деталей: меньше оттенков — меньше байт
        png = png_encode(fr["w"], fr["h"], bytes(rgb).translate(_POSTERIZE), 4)
    return png


_FONT5X7: dict[str, tuple[str, ...]] = {
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("01110", "10000", "11110", "10001", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
    ":": ("00000", "00100", "00100", "00000", "00100", "00100", "00000"),
    ".": ("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    "+": ("00000", "00100", "00100", "11111", "00100", "00100", "00000"),
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
    "s": ("00000", "00000", "01111", "10000", "01110", "00001", "11110"),
    ",": ("00000", "00000", "00000", "00000", "00100", "00100", "01000"),
    "x": ("00000", "00000", "10001", "01010", "00100", "01010", "10001"),
    " ": ("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
}


def _stamp_text(rgb: bytearray, w: int, h: int, x: int, y: int, text: str,
                fg: tuple[int, int, int] = (255, 255, 255),
                bg: tuple[int, int, int] = (15, 23, 42), scale: int = 1) -> None:
    if not text or w <= 0 or h <= 0:
        return
    pad = 2 * scale
    tw = len(text) * 6 * scale - scale + pad * 2
    th = 7 * scale + pad * 2
    x0 = max(0, min(x, w - tw))
    y0 = max(0, min(y, h - th))
    if x0 < 0 or y0 < 0:
        return
    br, bgc, bb = bg
    fr_, fg_, fb = fg
    for py in range(y0, min(h, y0 + th)):
        row_off = py * w * 3
        for px in range(x0, min(w, x0 + tw)):
            o = row_off + px * 3
            rgb[o] = (rgb[o] + br * 3) >> 2
            rgb[o + 1] = (rgb[o + 1] + bgc * 3) >> 2
            rgb[o + 2] = (rgb[o + 2] + bb * 3) >> 2
    cx = x0 + pad
    cy = y0 + pad
    for ch in text:
        glyph = _FONT5X7.get(ch.lower()) or _FONT5X7[" "]
        for gy, grow in enumerate(glyph):
            for gx, bit in enumerate(grow):
                if bit != "1":
                    continue
                for sy in range(scale):
                    py = cy + gy * scale + sy
                    if not (0 <= py < h):
                        continue
                    row_off = py * w * 3
                    for sx in range(scale):
                        px = cx + gx * scale + sx
                        if 0 <= px < w:
                            o = row_off + px * 3
                            rgb[o] = fr_
                            rgb[o + 1] = fg_
                            rgb[o + 2] = fb
        cx += 6 * scale


def _draw_grid(rgb: bytearray, w: int, h: int, x0: int = 0, y0: int = 0, step: int = 0) -> int:
    if step <= 0:
        step = 50 if min(w, h) <= 460 else 100
    step = max(25, min(step, 400))
    first_x = ((x0 + step - 1) // step) * step
    first_y = ((y0 + step - 1) // step) * step
    xs = [gx - x0 for gx in range(first_x, x0 + w, step) if 0 < (gx - x0) < w]
    ys = [gy - y0 for gy in range(first_y, y0 + h, step) if 0 < (gy - y0) < h]
    try:
        import numpy as np  # type: ignore
        arr = np.frombuffer(rgb, dtype=np.uint8).reshape((h, w, 3))
        line_col = np.array([56, 189, 248], dtype=np.uint16)
        for lx in xs:
            arr[:, lx, :] = ((arr[:, lx, :].astype(np.uint16) * 5 + line_col * 3) >> 3).astype(np.uint8)
        for ly in ys:
            arr[ly, :, :] = ((arr[ly, :, :].astype(np.uint16) * 5 + line_col * 3) >> 3).astype(np.uint8)
    except Exception:
        for lx in xs:
            for py in range(0, h, 2):
                o = (py * w + lx) * 3
                rgb[o] = (rgb[o] * 5 + 56 * 3) >> 3
                rgb[o + 1] = (rgb[o + 1] * 5 + 189 * 3) >> 3
                rgb[o + 2] = (rgb[o + 2] * 5 + 248 * 3) >> 3
        for ly in ys:
            row_off = ly * w * 3
            for px in range(0, w, 2):
                o = row_off + px * 3
                rgb[o] = (rgb[o] * 5 + 56 * 3) >> 3
                rgb[o + 1] = (rgb[o + 1] * 5 + 189 * 3) >> 3
                rgb[o + 2] = (rgb[o + 2] * 5 + 248 * 3) >> 3
    for lx in xs:
        lbl = str(x0 + lx)
        _stamp_text(rgb, w, h, max(0, lx - len(lbl) * 3), 2, lbl, fg=(125, 211, 252))
        if h >= 220:
            _stamp_text(rgb, w, h, max(0, lx - len(lbl) * 3), h - 13, lbl, fg=(125, 211, 252))
    for ly in ys:
        lbl = str(y0 + ly)
        _stamp_text(rgb, w, h, 2, max(0, ly - 5), lbl, fg=(253, 224, 71))
        if w >= 320:
            _stamp_text(rgb, w, h, w - (len(lbl) * 6 + 5), max(0, ly - 5), lbl, fg=(253, 224, 71))
    return step


def _ffmpeg_bin(name: str = "ffmpeg") -> str | None:
    return shutil.which(name)


def _rgb_to_jpeg(w: int, h: int, rgb: bytes | bytearray, quality: int = 82) -> bytes | None:
    ff = _ffmpeg_bin("ffmpeg")
    if not ff:
        return None
    qscale = max(2, min(18, int(round((100 - max(30, min(98, quality))) / 4.2)) + 2))
    kw: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(
            [ff, "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
             "-s", f"{w}x{h}", "-i", "pipe:0", "-frames:v", "1", "-q:v", str(qscale),
             "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
            input=bytes(rgb), timeout=8, **kw,
        )
        if p.returncode == 0 and p.stdout and p.stdout.startswith(b"\xff\xd8"):
            return p.stdout
    except Exception:
        pass
    return None


def _encode_screen_image(w: int, h: int, rgb: bytes | bytearray, prefer_jpeg: bool = False,
                         limit: int = 900_000) -> tuple[str, bytes]:
    if prefer_jpeg:
        jpg = _rgb_to_jpeg(w, h, rgb, quality=82)
        if jpg:
            return "image/jpeg", jpg
    png = png_encode(w, h, rgb, 2)
    if len(png) <= limit:
        return "image/png", png
    jpg = _rgb_to_jpeg(w, h, rgb, quality=84)
    if jpg and len(jpg) < len(png):
        return "image/jpeg", jpg
    return "image/png", png_encode(w, h, bytes(rgb).translate(_POSTERIZE), 4)


def _resize_rgb(rgb: bytes | bytearray, w: int, h: int, tw: int, th: int) -> bytes:
    if w == tw and h == th:
        return bytes(rgb)
    try:
        import numpy as np  # type: ignore
        arr = np.frombuffer(rgb, dtype=np.uint8).reshape((h, w, 3))
        yi = np.linspace(0, h - 1, th).astype(np.int32)
        xi = np.linspace(0, w - 1, tw).astype(np.int32)
        return arr[yi][:, xi].tobytes()
    except Exception:
        out = bytearray(tw * th * 3)
        for ty in range(th):
            sy = (ty * h) // th
            srow = sy * w * 3
            drow = ty * tw * 3
            for tx in range(tw):
                sx = (tx * w) // tw
                so = srow + sx * 3
                do = drow + tx * 3
                out[do:do + 3] = rgb[so:so + 3]
        return bytes(out)


def _build_storyboard(frames: list[tuple[int, int, bytes, str]], max_w: int = 1280) -> tuple[int, int, bytearray]:
    n = len(frames)
    cols = 1 if n == 1 else (2 if n <= 4 else (3 if n <= 9 else 4))
    rows = (n + cols - 1) // cols
    gap = 4
    w0, h0 = frames[0][0], frames[0][1]
    tile_w = max(160, (max_w - gap * (cols + 1)) // cols)
    tile_h = max(90, int(round(tile_w * (h0 / max(1, w0)))))
    cw = cols * tile_w + gap * (cols + 1)
    ch = rows * tile_h + gap * (rows + 1)
    try:
        import numpy as np  # type: ignore
        canvas = np.full((ch, cw, 3), 18, dtype=np.uint8)
        for idx, (fw, fh, frgb, label) in enumerate(frames):
            r, c = divmod(idx, cols)
            resized = _resize_rgb(frgb, fw, fh, tile_w, tile_h)
            tile = np.frombuffer(resized, dtype=np.uint8).reshape((tile_h, tile_w, 3))
            oy = gap + r * (tile_h + gap)
            ox = gap + c * (tile_w + gap)
            canvas[oy:oy + tile_h, ox:ox + tile_w, :] = tile
        buf = bytearray(canvas.tobytes())
    except Exception:
        buf = bytearray(b"\x12" * (cw * ch * 3))
        for idx, (fw, fh, frgb, label) in enumerate(frames):
            r, c = divmod(idx, cols)
            resized = _resize_rgb(frgb, fw, fh, tile_w, tile_h)
            oy = gap + r * (tile_h + gap)
            ox = gap + c * (tile_w + gap)
            for ty in range(tile_h):
                src_o = ty * tile_w * 3
                dst_o = ((oy + ty) * cw + ox) * 3
                buf[dst_o:dst_o + tile_w * 3] = resized[src_o:src_o + tile_w * 3]
    for idx, (_fw, _fh, _frgb, label) in enumerate(frames):
        if label:
            r, c = divmod(idx, cols)
            oy = gap + r * (tile_h + gap)
            ox = gap + c * (tile_w + gap)
            _stamp_text(buf, cw, ch, ox + 4, oy + 4, label, fg=(253, 224, 71), bg=(0, 0, 0), scale=2 if tile_w >= 480 else 1)
    return cw, ch, buf


def _fmt_vid_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _probe_video(path: str) -> dict:
    ffp = _ffmpeg_bin("ffprobe")
    if not ffp:
        raise ToolError("ffprobe is not installed on this computer")
    kw: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.run([ffp, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
                       timeout=12, **kw)
    if p.returncode != 0:
        raise ToolError(f"ffprobe failed: {(p.stderr or '').strip()[:300]}")
    info = json.loads(p.stdout or "{}")
    vstream = next((s for s in (info.get("streams") or []) if s.get("codec_type") == "video"), None)
    astream = next((s for s in (info.get("streams") or []) if s.get("codec_type") == "audio"), None)
    if not vstream:
        raise ToolError("no video stream found in file")
    fmt = info.get("format") or {}
    dur = float(fmt.get("duration") or vstream.get("duration") or 0.0)
    w = int(vstream.get("width") or 0)
    h = int(vstream.get("height") or 0)
    fps_s = str(vstream.get("avg_frame_rate") or vstream.get("r_frame_rate") or "0/1")
    try:
        num, den = fps_s.split("/")
        fps = round(float(num) / max(1.0, float(den)), 2)
    except Exception:
        fps = 0.0
    return {
        "duration": dur, "width": w, "height": h, "fps": fps,
        "vcodec": vstream.get("codec_name") or "", "acodec": (astream or {}).get("codec_name") or "",
        "size": int(fmt.get("size") or os.path.getsize(path)),
    }


def _extract_video_frames(path: str, timestamps: list[float], orig_w: int, orig_h: int,
                          max_w: int = 640) -> list[tuple[int, int, bytes, str]]:
    ff = _ffmpeg_bin("ffmpeg")
    if not ff:
        raise ToolError("ffmpeg is not installed on this computer")
    tw = min(orig_w, max_w) if orig_w > 0 else max_w
    tw = max(160, tw - (tw % 2))
    th = max(90, int(round(tw * (orig_h / max(1, orig_w))))) if orig_w > 0 and orig_h > 0 else 360
    th = th - (th % 2)
    expected = tw * th * 3
    kw: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def _grab_one(ts: float) -> tuple[int, int, bytes, str] | None:
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, ts):.3f}",
               "-i", path, "-frames:v", "1", "-vf", f"scale={tw}:{th}",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
        try:
            p = subprocess.run(cmd, timeout=15, **kw)
            if p.returncode == 0 and len(p.stdout) >= expected:
                return (tw, th, p.stdout[:expected], _fmt_vid_ts(ts))
        except Exception:
            pass
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, len(timestamps)))) as ex:
        res = list(ex.map(_grab_one, timestamps))
    frames = [r for r in res if r is not None]
    if not frames:
        raise ToolError("ffmpeg could not extract frames from this video")
    return frames


def _save_image_file(save_path: str, data: bytes) -> str:
    target = WS.resolve(save_path)
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    with open(target, "wb") as f:
        f.write(data)
    return target


def _keep_shot(png: bytes) -> int:
    with ACT_LOCK:
        SCREEN_COUNTER["shot"] += 1
        sid = SCREEN_COUNTER["shot"]
        SCREEN_SHOTS[sid] = png
        while len(SCREEN_SHOTS) > 40 or sum(len(v) for v in SCREEN_SHOTS.values()) > 24_000_000:
            SCREEN_SHOTS.popitem(last=False)
    return sid


# ── OCR: текст на экране с координатами ──
def _ocr_strips(h: int, n: int, pad: int = 40) -> list[tuple[int, int, int, int]]:
    """Полосы (y0, y1, keep0, keep1) для параллельного OCR большого экрана: каждая с запасом `pad` px
    сверху и снизу, чтобы строка на границе целиком попала хотя бы в одну; слово берётся из той
    полосы, в чьей части (keep0..keep1) его центр."""
    edges = [h * i // n for i in range(n + 1)]
    return [(max(0, a - pad), min(h, b + pad), a, b) for a, b in zip(edges, edges[1:])]


def screen_ocr(fr: dict) -> list[dict] | None:
    exe = shutil.which("tesseract")
    langs = tess_langs()
    if not exe or not langs:
        return None
    key = (fr["crc"], fr["x"], fr["y"], fr["w"], fr["h"])
    hit = SCREEN_OCR.get(key)
    if hit is not None:
        return hit
    use = "+".join(lng for lng in ("rus", "eng") if lng in langs) or langs[0]
    w, h, rgb = fr["w"], fr["h"], fr["rgb"]
    scale = 2 if w * h <= 400_000 else 1               # мелкий участок — увеличиваем: OCR читает точнее
    if scale == 2:
        b = bytes(rgb)
        wide = bytearray(len(b) * 2)
        for c in range(3):
            wide[c::6] = wide[c + 3::6] = b[c::3]
        s2 = w * 6
        wide_b = bytes(wide)
        whole = b"".join(wide_b[y * s2:(y + 1) * s2] * 2 for y in range(h))
        parts = [(0, h, 0, h)]
    else:
        whole = b""
        try:
            n = int(os.environ.get("NCODEX_OCR_STRIPS") or 0)
        except ValueError:
            n = 0
        n = n or max(1, min(4, (os.cpu_count() or 2) // 2))   # весь экран — по полосам на нескольких ядрах
        parts = _ocr_strips(h, n) if n > 1 and h >= 300 else [(0, h, 0, h)]
    outs: list = [None] * len(parts)

    def work(i: int, y0: int, y1: int) -> None:
        img = whole if scale == 2 else bytes(rgb[y0 * w * 3:y1 * w * 3])
        ppm = b"P6\n%d %d\n255\n" % (w * scale, (y1 - y0) * scale) + img
        try:
            outs[i] = subprocess.run(
                [exe, "stdin", "stdout", "-l", use, "--psm", "11", "tsv"], input=ppm, capture_output=True,
                timeout=90, env={"PATH": os.environ.get("PATH") or "/usr/bin:/bin",
                                 "OMP_THREAD_LIMIT": "1" if len(parts) > 1 else "2",
                                 "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
                                 # Windows: без TEMP/TMP tesseract не читает картинку из stdin
                                 **{k: os.environ[k] for k in ("TEMP", "TMP", "SYSTEMROOT") if k in os.environ}}).stdout
        except (OSError, subprocess.SubprocessError) as e:
            outs[i] = e
    if len(parts) == 1:
        work(0, 0, h)
    else:
        ths = [threading.Thread(target=work, args=(i, y0, y1), daemon=True) for i, (y0, y1, _k0, _k1) in enumerate(parts)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
    if not any(isinstance(o, bytes) for o in outs):
        log(f"OCR не сработал: {next((o for o in outs if o is not None), 'нет ответа')}")
        return None
    lines: dict[tuple, list] = {}
    for i, ((y0, _y1, k0, k1), out) in enumerate(zip(parts, outs)):
        if not isinstance(out, bytes):
            continue
        for row in out.decode("utf-8", "replace").splitlines()[1:]:
            p = row.split("\t")
            if len(p) < 12 or p[0] != "5":
                continue
            text = p[11].strip()
            try:
                conf = float(p[10])
                left, top, ww, hh = (int(v) for v in p[6:10])
            except ValueError:
                continue
            if not text or conf < 0 or (conf < 45 and len(text) <= 2 and not text.isalnum()):
                continue
            top_f = top / scale + y0
            if len(parts) > 1 and not k0 <= top_f + hh / scale / 2 < k1:
                continue                                 # слово из запаса соседней полосы
            lines.setdefault((i, p[1], p[2], p[3], p[4]), []).append(
                (left / scale + fr["x"], top_f + fr["y"], ww / scale, hh / scale, text, conf))
    items: list[dict] = []
    for words in lines.values():
        words.sort(key=lambda t: t[0])
        words = _fix_scripts(words)
        hs = sorted(t[3] for t in words)
        gap = max(14.0, 1.4 * hs[len(hs) // 2])
        seg: list = []
        for wd in words + [None]:
            if seg and (wd is None or wd[0] - (seg[-1][0] + seg[-1][2]) > gap):
                l0 = min(t[0] for t in seg)
                t0 = min(t[1] for t in seg)
                r0 = max(t[0] + t[2] for t in seg)
                b0 = max(t[1] + t[3] for t in seg)
                items.append({"text": " ".join(t[4] for t in seg), "x": int((l0 + r0) / 2), "y": int((t0 + b0) / 2),
                              "box": [int(l0), int(t0), int(r0 - l0), int(b0 - t0)],
                              "conf": int(sum(t[5] for t in seg) / len(seg)),
                              "words": [(t[4], int(t[0]), int(t[1]), int(t[2]), int(t[3])) for t in seg]})
                seg = []
            if wd is not None:
                seg.append(wd)
    items.sort(key=lambda i: (i["y"], i["x"]))
    SCREEN_OCR[key] = items
    while len(SCREEN_OCR) > 12:
        SCREEN_OCR.popitem(last=False)
    return items


# буквы, которые в кириллице и латинице выглядят одинаково: OCR с rus+eng их путает («Press Ме», «Туре here»)
_CYR2LAT = dict(zip("АВЕКМНОРСТХУаеорсух", "ABEKMHOPCTXYaeopcyx"))
_LAT2CYR = {v: k for k, v in _CYR2LAT.items()}
_NORM_HOMO = str.maketrans("аеёорсухкмтнвіј", "aeeopcyxkmthbij")


def _script_counts(text: str) -> tuple[int, int]:
    """(однозначно латинских, однозначно кириллических) букв."""
    lat = sum(1 for c in text if ("a" <= c.lower() <= "z") and c not in _LAT2CYR)
    cyr = sum(1 for c in text if "\u0400" <= c <= "\u04ff" and c not in _CYR2LAT)
    return lat, cyr


def _fix_word(w: str, prefer_lat: bool) -> str:
    lat, cyr = _script_counts(w)
    has_cyr = any("\u0400" <= c <= "\u04ff" for c in w)
    has_lat = any("a" <= c.lower() <= "z" for c in w)
    if not (has_cyr and (has_lat or not cyr)) and not (has_lat and (has_cyr or not lat)):
        return w
    if cyr and not lat:
        to_lat = False
    elif lat and not cyr:
        to_lat = True
    elif not lat and not cyr:
        to_lat = prefer_lat
    else:
        return w
    table = _CYR2LAT if to_lat else _LAT2CYR
    return "".join(table.get(c, c) for c in w)


def _fix_scripts(words: list) -> list:
    """Слова из одних «двуликих» букв — в алфавит соседей; в смешанных словах — в алфавит слова."""
    lat = cyr = 0
    for t in words:
        a, b = _script_counts(t[4])
        lat, cyr = lat + a, cyr + b
    prefer_lat = lat > cyr
    return [t[:4] + (_fix_word(t[4], prefer_lat),) + t[5:] for t in words]


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", str(s).lower().translate(_NORM_HOMO)).strip()


def screen_find(items: list[dict], query: str) -> list[dict]:
    """Где на экране текст: точное совпадение (без регистра) или похожее (ошибки OCR)."""
    q = _norm_text(query)
    if not q:
        return []
    found: list[tuple] = []
    qn = max(1, len(q.split()))
    for it in items:
        ws = it["words"]
        norm = [_norm_text(w[0]) for w in ws]
        for i in range(len(ws)):
            acc = ""
            for j in range(i, len(ws)):
                acc = (acc + " " + norm[j]).strip()
                if q in acc:
                    found.append((1.0, ws[i:j + 1]))
                    break
                if len(acc) > len(q) + 30:
                    break
        if not any(f[0] == 1.0 for f in found):
            for i in range(len(ws)):
                for k in (qn - 1, qn, qn + 1):
                    if k < 1 or i + k > len(ws):
                        continue
                    cand = " ".join(norm[i:i + k])
                    score = difflib.SequenceMatcher(None, q, cand).ratio()
                    if score >= 0.78:
                        found.append((round(score, 2), ws[i:i + k]))
    out: list[dict] = []
    for score, ws in sorted(found, key=lambda f: (-f[0], sum(w[3] for w in f[1]))):
        l0 = min(w[1] for w in ws)
        t0 = min(w[2] for w in ws)
        r0 = max(w[1] + w[3] for w in ws)
        b0 = max(w[2] + w[4] for w in ws)
        cx, cy = (l0 + r0) // 2, (t0 + b0) // 2
        if any(abs(o["x"] - cx) < 6 and abs(o["y"] - cy) < 6 for o in out) or any(
                o["box"][0] <= cx <= o["box"][0] + o["box"][2] and o["box"][1] <= cy <= o["box"][1] + o["box"][3]
                for o in out if o["score"] >= score):
            continue
        out.append({"text": " ".join(w[0] for w in ws), "x": cx, "y": cy, "box": [l0, t0, r0 - l0, b0 - t0],
                    "score": score})
    exact = [o for o in out if o["score"] == 1.0]
    res = exact or out
    res.sort(key=lambda o: (-o["score"], o["y"], o["x"]))
    return res[:20]


def _ocr_lines(items: list[dict], limit: int) -> str:
    rows: list[list] = []
    for it in items:
        if rows and abs(rows[-1][0] - it["y"]) <= 7:
            rows[-1][1].append(it)
        else:
            rows.append([it["y"], [it]])
    out, size = [], 0
    for _y, its in rows:
        its.sort(key=lambda i: i["x"])
        ln = "  " + "   |   ".join(f"({i['x']},{i['y']}) {i['text']}" for i in its)
        if size + len(ln) > limit:
            out.append(f"  [... {len(rows) - len(out)} more rows: use region=[x,y,w,h] or find='text' "
                       "to read a part ...]")
            break
        out.append(ln)
        size += len(ln) + 1
    return "\n".join(out)


# ── окна ──
WIN_TYPES = ("NORMAL", "DIALOG", "UTILITY", "SPLASH", "MENU", "POPUP_MENU", "DROPDOWN_MENU", "TOOLTIP",
             "NOTIFICATION", "TOOLBAR", "DOCK", "DESKTOP", "COMBO", "DND")


def screen_windows(x: XConn) -> tuple[list[dict], int]:
    root = x.root
    ids = x.cards(root, "_NET_CLIENT_LIST_STACKING") or x.cards(root, "_NET_CLIENT_LIST")
    managed = bool(ids)
    if not managed:
        ids = x.tree(root)[1]
    types = {x.atoms.get(f"_NET_WM_WINDOW_TYPE_{t}") or x.atom(f"_NET_WM_WINDOW_TYPE_{t}"): t.lower()
             for t in WIN_TYPES}
    st_hidden, st_mv, st_mh, st_fs = (x.atom(f"_NET_WM_STATE_{s}") for s in
                                      ("HIDDEN", "MAXIMIZED_VERT", "MAXIMIZED_HORZ", "FULLSCREEN"))
    out = []
    for wid in ids:
        try:
            mstate, override, wclass = x.attrs(wid)
            if wclass == 2 or (not managed and (override or mstate != 2)):
                continue
            title, cls = x.title(wid), x.wm_class(wid)
            if not managed and not title and not cls:
                continue
            _gx, _gy, gw, gh = x.geometry(wid)
            if gw <= 2 or gh <= 2:
                continue
            ax, ay = x.to_root(wid)
            states = set(x.cards(wid, "_NET_WM_STATE"))
            wt = next((types[t] for t in x.cards(wid, "_NET_WM_WINDOW_TYPE") if t in types), "normal")
            out.append({"id": wid, "title": title, "class": cls, "pid": (x.cards(wid, "_NET_WM_PID") or [0])[0],
                        "x": ax, "y": ay, "w": gw, "h": gh, "type": wt,
                        "minimized": bool(st_hidden and st_hidden in states) or mstate != 2,
                        "maximized": bool(st_mv and st_mv in states and st_mh in states),
                        "fullscreen": bool(st_fs and st_fs in states)})
        except XError:
            if x.broken:
                raise
            continue
    out.reverse()
    active = (x.cards(root, "_NET_ACTIVE_WINDOW") or [0])[0]
    if not active:
        f = x.focus()
        ids_set = {w["id"] for w in out}
        for _ in range(20):
            if f in ids_set or f in (0, 1, root):
                break
            try:
                f = x.tree(f)[0]
            except XError:
                break
        active = f if f in ids_set else 0
    return out, active


def _win_line(w: dict, active: int) -> str:
    flags = [f for f, on in (("ACTIVE", w["id"] == active), ("minimized", w["minimized"]),
                             ("maximized", w["maximized"]), ("fullscreen", w["fullscreen"])) if on]
    if w["type"] not in ("normal", ""):
        flags.append(w["type"])
    return (f"  0x{w['id']:x}  \"{w['title'][:120]}\"" + (f"  [{w['class']}]" if w["class"] else "")
            + (f" pid {w['pid']}" if w["pid"] else "") + f"  at {w['x']},{w['y']} size {w['w']}x{w['h']}"
            + (f"  ({', '.join(flags)})" if flags else ""))


def _find_window(x: XConn, spec) -> dict:
    wins, active = screen_windows(x)
    s = str(spec if spec is not None else "").strip()
    if not s:
        hit = next((w for w in wins if w["id"] == active), None)
        if hit:
            return hit
        raise ToolError("no active window - pass window (id like 0x1a00003 or part of the title)")
    if re.fullmatch(r"0x[0-9a-fA-F]+|\d+", s):
        wid = int(s, 0)
        hit = next((w for w in wins if w["id"] == wid), None)
        if hit:
            return hit
    q = _norm_text(s)
    hits = [w for w in wins if q in _norm_text(w["title"]) or q == _norm_text(w["class"])]
    if hits:
        return hits[0]
    listing = "\n".join(_win_line(w, active) for w in wins) or "  (no windows)"
    raise ToolError(f"no window matches {s!r}. Windows:\n{listing}")


def _has_wm(x: XConn) -> bool:
    return bool(SCREEN.get("wm")) and SCREEN["wm"].poll() is None and bool(x.cards(x.root, "_NET_SUPPORTING_WM_CHECK"))


def win_focus(x: XConn, wid: int) -> None:
    if _has_wm(x):
        x.client_message(wid, "_NET_ACTIVE_WINDOW", [2, 0, 0])
    else:
        x.configure(wid, raise_=True)
        x.set_focus(wid)
    x.sync()


def win_close(x: XConn, wid: int) -> None:
    if _has_wm(x):
        x.client_message(wid, "_NET_CLOSE_WINDOW", [0, 2])
    else:
        protos = x.cards(wid, "WM_PROTOCOLS")
        delete = x.atom("WM_DELETE_WINDOW")
        if delete and delete in protos:
            x.client_message(wid, "WM_PROTOCOLS", [delete, 0], to_root=False)
        else:
            x.kill_client(wid)
    x.sync()


def win_maximize(x: XConn, wid: int) -> None:
    if _has_wm(x):
        x.client_message(wid, "_NET_WM_STATE", [1, x.atom("_NET_WM_STATE_MAXIMIZED_VERT", True),
                                                x.atom("_NET_WM_STATE_MAXIMIZED_HORZ", True), 2])
    else:
        x.configure(wid, 0, 0, x.width, x.height, raise_=True)
    x.sync()


# ── инструменты MCP ──
def _region_arg(v) -> tuple[int, int, int, int] | None:
    if v in (None, "", []):
        return None
    if isinstance(v, str):
        v = [p for p in re.split(r"[\s,;x×]+", v.strip()) if p]
    if isinstance(v, dict):
        v = [v.get("x"), v.get("y"), v.get("w", v.get("width")), v.get("h", v.get("height"))]
    try:
        x0, y0, w0, h0 = (int(float(p)) for p in list(v)[:4])
    except (TypeError, ValueError):
        raise ToolError("region must be [x, y, width, height]")
    W, H = SCREEN.get("size") or screen_size()
    x0, y0 = max(0, min(x0, W - 1)), max(0, min(y0, H - 1))
    w0, h0 = max(1, min(w0, W - x0)), max(1, min(h0, H - y0))
    return x0, y0, w0, h0


def screen_report(region=None, ocr: bool = True, image: bool = True, find: str = "",
                  limit: int = 7000, grid: bool = False, grid_step: int = 0,
                  fast: bool = False, save_path: str = "") -> tuple[str, list]:
    fr = screen_grab(region)
    with _XUse("view") as x:
        wins, active = screen_windows(x)
    W, H = fr["W"], fr["H"]
    lines = [f"Agent screen :{SCREEN.get('display')}  {W}x{H}  (a separate virtual desktop: the user does not see it "
             "unless they open the Экран tab in the ncodex window). Mouse at "
             f"{fr['mouse'][0]},{fr['mouse'][1]}."]
    if user_controls():
        lines.append("NOTE: the user is controlling this screen right now - your actions are paused.")
    vis = [w for w in wins if w["type"] not in ("desktop", "dock")]
    if vis:
        lines.append("Windows (top first):")
        lines += [_win_line(w, active) for w in vis[:25]]
    else:
        lines.append("Windows: none (empty desktop). Start something with screen_open.")
    items = screen_ocr(fr) if ocr or find else None
    if find:
        if items is None:
            lines.append(f"find {find!r}: OCR is not available (install tesseract).")
        else:
            hits = screen_find(items, find)
            if hits:
                lines.append(f"Matches for {find!r} (x,y = center, use it to click):")
                lines += [f"  ({h_['x']},{h_['y']}) \"{h_['text']}\""
                          + ("" if h_["score"] == 1.0 else f" ~{int(h_['score'] * 100)}% similar") for h_ in hits]
            else:
                lines.append(f"{find!r} was not found on the screen (OCR).")
    if ocr:
        where = (f" in region x={fr['x']} y={fr['y']} {fr['w']}x{fr['h']}" if region else "")
        if items is None:
            lines.append("Text on screen: OCR is not available (ask the user to install tesseract "
                         "tesseract-data-eng tesseract-data-rus); rely on the screenshot.")
        elif items:
            lines.append(f"Text on screen{where} (OCR, may contain mistakes; (x,y) = center of each piece):")
            lines.append(_ocr_lines(items, limit))
        else:
            lines.append(f"Text on screen{where}: none recognized.")
    # Text-only callers do not need cursor rendering, image encoding, or
    # a retained screenshot in the journal. OCR above still observes pixels.
    if not image and not save_path:
        return "\n".join(lines), []
    rgb = _draw_cursor(fr)
    used_step = 0
    if grid:
        used_step = _draw_grid(rgb, fr["w"], fr["h"], fr["x"], fr["y"], grid_step)
    mime, img_bytes = _encode_screen_image(fr["w"], fr["h"], rgb, prefer_jpeg=fast)
    if mime == "image/png":
        sid = _keep_shot(img_bytes)
    else:
        sid = _keep_shot(png_encode(fr["w"], fr["h"], rgb, 1)) if not fast else 0
    rec = getattr(CTX, "call", None)
    if isinstance(rec, dict) and sid:
        rec["shot"] = sid
    if save_path:
        saved = _save_image_file(save_path, img_bytes)
        lines.append(f"Saved screenshot to: {saved} ({len(img_bytes)} bytes, {mime})")
    images = []
    if image:
        images.append((mime, img_bytes))
        fmt_tag = "JPEG" if mime == "image/jpeg" else "PNG"
        grid_note = f"; coordinate grid {used_step}px (labels = exact screen x,y)" if used_step else ""
        lines.append(f"Screenshot attached ({fr['w']}x{fr['h']} {fmt_tag}{grid_note}"
                     + (f" of region at {fr['x']},{fr['y']} - add these offsets to positions in it)" if region
                        else "; 1 image pixel = 1 screen coordinate)"))
    return "\n".join(lines), images


def _screen_image_default(args: dict) -> bool:
    return _bool(args, "image", bool(CFG.get("screen_images", True)))


def tool_screen_look(args: dict):
    save_path = str(args.get("save_path") or "").strip()
    video_path = str(args.get("video_path") or "").strip()
    if video_path:
        resolved = WS.resolve(video_path)
        if not os.path.isfile(resolved):
            raise ToolError(f"Video file not found: {resolved}")
        meta = _probe_video(resolved)
        dur = meta["duration"]
        start = max(0.0, float(args.get("start") or 0.0))
        if dur > 0 and start >= dur:
            start = max(0.0, dur - 0.5)
        req_dur = args.get("duration")
        span = max(0.5, float(req_dur)) if req_dur is not None else max(0.5, dur - start)
        if dur > 0:
            span = min(span, max(0.1, dur - start))
        n_frames = _int(args, "frames", 6, 1, 12)
        storyboard = _bool(args, "storyboard", True)
        if n_frames == 1:
            timestamps = [start]
        else:
            step = span / max(1, n_frames)
            timestamps = [start + step * (i + 0.35) for i in range(n_frames)]
            if dur > 0:
                timestamps = [min(t, max(0.0, dur - 0.1)) for t in timestamps]
        tile_w = 1280 if n_frames == 1 else (640 if n_frames <= 4 else 426)
        frames = _extract_video_frames(resolved, timestamps, meta["width"], meta["height"], max_w=tile_w)
        lines = [
            f"Video: {resolved}",
            f"Info: {meta['width']}x{meta['height']}, {meta['fps']} fps, duration {_fmt_vid_ts(dur)} ({dur:.1f}s), "
            f"video={meta['vcodec'] or '?'}, audio={meta['acodec'] or 'none'}, {meta['size'] / (1024 * 1024):.1f} MB",
            f"Extracted {len(frames)} frame(s) from {_fmt_vid_ts(start)} to {_fmt_vid_ts(start + span)}: "
            + ", ".join(f[3] for f in frames),
        ]
        images = []
        if len(frames) == 1 or storyboard:
            if len(frames) == 1:
                cw, ch, buf = frames[0][0], frames[0][1], bytearray(frames[0][2])
                _stamp_text(buf, cw, ch, 6, 6, frames[0][3], fg=(253, 224, 71), bg=(0, 0, 0), scale=2)
            else:
                cw, ch, buf = _build_storyboard(frames, max_w=1280)
            mime, img_bytes = _encode_screen_image(cw, ch, buf, prefer_jpeg=True)
            if save_path:
                saved = _save_image_file(save_path, img_bytes)
                lines.append(f"Saved storyboard to: {saved} ({len(img_bytes)} bytes)")
            if _screen_image_default(args):
                images.append((mime, img_bytes))
                lines.append(f"Storyboard attached ({cw}x{ch} {'JPEG' if mime == 'image/jpeg' else 'PNG'}).")
        else:
            for idx, (fw, fh, frgb, lbl) in enumerate(frames[:4]):
                buf = bytearray(frgb)
                _stamp_text(buf, fw, fh, 6, 6, lbl, fg=(253, 224, 71), bg=(0, 0, 0), scale=2)
                mime, img_bytes = _encode_screen_image(fw, fh, buf, prefer_jpeg=True)
                if save_path and idx == 0:
                    saved = _save_image_file(save_path, img_bytes)
                    lines.append(f"Saved first frame to: {saved}")
                if _screen_image_default(args):
                    images.append((mime, img_bytes))
            lines.append(f"Attached {len(images)} individual frame(s).")
        return "\n".join(lines), images

    screen_ensure()
    region = _region_arg(args.get("region"))
    grid = _bool(args, "grid", False)
    grid_step = _int(args, "grid_step", 0, 0, 400)
    fast = _bool(args, "fast", False)
    n_frames = _int(args, "frames", 1, 1, 12)
    if n_frames > 1:
        interval = max(0.1, min(10.0, float(args.get("interval") if args.get("interval") is not None else 0.8)))
        storyboard = _bool(args, "storyboard", True)
        captured: list[tuple[int, int, bytes, str]] = []
        t0 = time.time()
        for i in range(n_frames):
            if i > 0:
                target_t = t0 + i * interval
                dt = target_t - time.time()
                if dt > 0:
                    time.sleep(dt)
            fr = screen_grab(region)
            rgb = _draw_cursor(fr)
            if grid:
                _draw_grid(rgb, fr["w"], fr["h"], fr["x"], fr["y"], grid_step)
            # Store only tile-size RGB for a storyboard (up to 12 frames),
            # instead of holding every full-resolution screen in RAM.
            fw, fh = fr["w"], fr["h"]
            if storyboard:
                cols = 2 if n_frames <= 4 else (3 if n_frames <= 9 else 4)
                tw = max(160, (1280 - 4 * (cols + 1)) // cols)
                # Same first-frame geometry as _build_storyboard.
                th = captured[0][1] if captured else max(90, int(round(tw * (fh / max(1, fw)))))
                captured.append((tw, th, _resize_rgb(rgb, fw, fh, tw, th), f"+{time.time() - t0:.1f}s"))
            else:
                captured.append((fw, fh, bytes(rgb) if i < 4 else b"", f"+{time.time() - t0:.1f}s"))
        lines = [
            f"Captured {len(captured)} live frames from agent screen over {time.time() - t0:.1f}s "
            f"(interval {interval:g}s" + (f", region={list(region)}" if region else "") + ").",
            "Timestamps: " + ", ".join(c[3] for c in captured),
        ]
        images = []
        if storyboard:
            cw, ch, buf = _build_storyboard(captured, max_w=1280)
            mime, img_bytes = _encode_screen_image(cw, ch, buf, prefer_jpeg=True)
            if save_path:
                saved = _save_image_file(save_path, img_bytes)
                lines.append(f"Saved storyboard to: {saved} ({len(img_bytes)} bytes)")
            if _screen_image_default(args):
                images.append((mime, img_bytes))
                lines.append(f"Storyboard attached ({cw}x{ch} {'JPEG' if mime == 'image/jpeg' else 'PNG'}).")
        else:
            for idx, (fw, fh, frgb, lbl) in enumerate(captured[:4]):
                buf = bytearray(frgb)
                _stamp_text(buf, fw, fh, 6, 6, lbl, fg=(253, 224, 71), bg=(0, 0, 0), scale=2)
                mime, img_bytes = _encode_screen_image(fw, fh, buf, prefer_jpeg=True)
                if save_path and idx == 0:
                    saved = _save_image_file(save_path, img_bytes)
                    lines.append(f"Saved first frame to: {saved}")
                if _screen_image_default(args):
                    images.append((mime, img_bytes))
            lines.append(f"Attached {len(images)} individual live frame(s).")
        return "\n".join(lines), images

    default_ocr = False if fast else True
    return screen_report(region, _bool(args, "ocr", default_ocr), _screen_image_default(args),
                         str(args.get("find") or "").strip(), max(2000, min(_out_limit(), 9000)),
                         grid=grid, grid_step=grid_step, fast=fast, save_path=save_path)


def _xy(a: dict, kx: str = "x", ky: str = "y", required: bool = True) -> tuple[int, int] | None:
    vx, vy = a.get(kx), a.get(ky)
    if vx is None or vy is None:
        if required:
            raise ToolError(f"{kx} and {ky} are required (screen pixels)")
        return None
    try:
        px, py = int(round(float(vx))), int(round(float(vy)))
    except (TypeError, ValueError):
        raise ToolError(f"{kx}/{ky} must be numbers")
    W, H = SCREEN.get("size") or screen_size()
    if not (0 <= px < W and 0 <= py < H):
        raise ToolError(f"point {px},{py} is outside the screen {W}x{H}")
    return px, py


def _mods_arg(a: dict) -> list[int]:
    m = a.get("modifiers") or a.get("hold") or ""
    if isinstance(m, list):
        m = "+".join(str(i) for i in m)
    out = []
    for p in [p for p in re.split(r"[+\s,]+", str(m)) if p]:
        ks = MOD_KEYS.get(p.lower())
        if not ks:
            raise ToolError(f"unknown modifier {p!r} (use ctrl, alt, shift, super)")
        out.append(ks)
    return out


def _screen_action(x: XConn, a: dict) -> str:
    kind = str(a.get("action") or a.get("type") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if kind in ("click", "left_click", "double_click", "triple_click", "right_click", "middle_click"):
        px, py = _xy(a)
        button = {"right_click": 3, "middle_click": 2}.get(kind) or BUTTONS.get(str(a.get("button") or "left").lower())
        if not button:
            raise ToolError("button must be left, right or middle")
        count = {"double_click": 2, "triple_click": 3}.get(kind) or _int(a, "count", 1, 1, 3)
        x_click(x, px, py, button, count, _mods_arg(a))
        return f"{kind if kind != 'left_click' else 'click'} at {px},{py}" + (f" x{count}" if count > 1 and kind == "click" else "")
    if kind in ("move", "mouse_move", "hover"):
        px, py = _xy(a)
        x.run([x.fake(6, 0, px, py)])
        return f"mouse moved to {px},{py}"
    if kind in ("drag", "left_click_drag"):
        p1 = _xy(a, required=False) or tuple(x.pointer())
        p2 = _xy(a, "to_x", "to_y")
        x_drag(x, p1[0], p1[1], p2[0], p2[1], BUTTONS.get(str(a.get("button") or "left").lower(), 1))
        return f"dragged {p1[0]},{p1[1]} -> {p2[0]},{p2[1]}"
    if kind == "scroll":
        p = _xy(a, required=False) or tuple(x.pointer())
        direction = str(a.get("direction") or "down").lower()
        if direction not in ("up", "down", "left", "right"):
            raise ToolError("direction must be up, down, left or right")
        amount = _int(a, "amount", 3, 1, 50)
        x_scroll(x, p[0], p[1], direction, amount)
        return f"scrolled {direction} x{amount} at {p[0]},{p[1]}"
    if kind in ("type", "type_text", "write"):
        text = a.get("text")
        if not isinstance(text, str) or not text:
            raise ToolError("type needs text")
        if len(text) > 20000:
            raise ToolError("text is too long (max 20000 characters per action)")
        x_type(x, text)
        return f"typed {len(text)} characters"
    if kind in ("key", "keys", "press", "hotkey", "shortcut"):
        keys = a.get("keys", a.get("key", a.get("text")))
        seq = keys if isinstance(keys, list) else str(keys or "").split()
        if not seq:
            raise ToolError("key needs keys, e.g. 'ctrl+s' or 'Return'")
        rep = _int(a, "repeat", 1, 1, 100)
        for k in seq:
            x_combo(x, str(k), rep)
        return "pressed " + " ".join(str(k) for k in seq) + (f" x{rep}" if rep > 1 else "")
    if kind == "click_text":
        text = str(a.get("text") or "").strip()
        if not text:
            raise ToolError("click_text needs text")
        items = screen_ocr(screen_grab(_region_arg(a.get("region"))))
        if items is None:
            raise ToolError("OCR is not available (install tesseract) - use click with x,y from the screenshot")
        hits = screen_find(items, text)
        if not hits:
            near = ", ".join(f"\"{i['text']}\"" for i in items[:12])
            raise ToolError(f"text {text!r} not found on the screen. Visible text includes: {near or 'nothing'}")
        n = _int(a, "index", 1, 1, len(hits))
        h_ = hits[n - 1]
        button = BUTTONS.get(str(a.get("button") or "left").lower(), 1)
        x_click(x, h_["x"], h_["y"], button, _int(a, "count", 1, 1, 3), _mods_arg(a))
        return (f"clicked \"{h_['text']}\" at {h_['x']},{h_['y']}" + (f" (match {n} of {len(hits)})" if len(hits) > 1
                                                                   else ""))
    if kind in ("wait", "sleep"):
        sec = max(0.1, min(30.0, float(a.get("seconds") or a.get("sec") or 1)))
        time.sleep(sec)
        return f"waited {sec:g}s"
    if kind == "wait_text":
        text = str(a.get("text") or "").strip()
        if not text:
            raise ToolError("wait_text needs text")
        timeout = max(1.0, min(90.0, float(a.get("timeout") or a.get("seconds") or 15)))
        deadline = time.time() + timeout
        while True:
            items = screen_ocr(screen_grab())
            if items is None:
                raise ToolError("OCR is not available (install tesseract)")
            hits = screen_find(items, text)
            if hits:
                return f"\"{text}\" appeared at {hits[0]['x']},{hits[0]['y']}"
            if time.time() > deadline:
                raise ToolError(f"\"{text}\" did not appear within {timeout:g}s")
            time.sleep(0.8)
    if kind == "click_type":
        px, py = _xy(a)
        text = a.get("text")
        if not isinstance(text, str) or not text:
            raise ToolError("click_type needs text")
        if len(text) > 20000:
            raise ToolError("text is too long (max 20000 characters per action)")
        x_click(x, px, py, 1, 1, [])
        time.sleep(0.08)
        if _bool(a, "clear", False):
            x_combo(x, "ctrl+a", 1)
            time.sleep(0.04)
            x_combo(x, "BackSpace", 1)
            time.sleep(0.04)
        x_type(x, text)
        if _bool(a, "submit", False):
            time.sleep(0.05)
            x_combo(x, "Return", 1)
        return (f"clicked {px},{py}, typed {len(text)} chars"
                + (" (cleared)" if _bool(a, "clear", False) else "")
                + (" + Enter" if _bool(a, "submit", False) else ""))
    if kind == "wait_change":
        timeout = max(0.5, min(30.0, float(a.get("timeout") or a.get("seconds") or 5)))
        ref = _screen_bands()
        deadline = time.time() + timeout
        t0 = time.time()
        while time.time() < deadline:
            time.sleep(0.15)
            cur = _screen_bands()
            if sum(b1 != b2 for b1, b2 in zip(ref, cur)) > 1:
                return f"screen changed after {time.time() - t0:.2f}s"
        return f"screen did not change within {timeout:g}s"
    if kind in ("focus_window", "activate_window", "close_window", "maximize_window"):
        w = _find_window(x, a.get("window", a.get("title")))
        {"close_window": win_close, "maximize_window": win_maximize}.get(kind, win_focus)(x, w["id"])
        time.sleep(0.3)
        return f"{kind.split('_')[0]} window 0x{w['id']:x} \"{w['title'][:80]}\""
    if kind in ("read_clipboard", "get_clipboard", "clipboard"):
        txt = x.read_selection("CLIPBOARD")
        if txt is None:
            txt = x.read_selection("PRIMARY")
        if txt is None:
            return "clipboard is empty"
        return f"clipboard ({len(txt)} chars):\n{clip(txt, 8000, 'clipboard')}"
    raise ToolError(f"unknown action {kind!r}. Use click, double_click, right_click, move, drag, scroll, type, "
                    "click_type, key, click_text, wait, wait_text, wait_change, focus_window, close_window, "
                    "maximize_window, read_clipboard")


def tool_screen_act(args: dict):
    actions = args.get("actions")
    if actions is None and (args.get("action") or args.get("type")):
        actions = [{k: v for k, v in args.items() if k not in ("actions", "look", "ocr", "image", "fast", "grid", "grid_step", "region", "save_path", "settle")}]
    if isinstance(actions, str):
        try:
            actions = json.loads(actions)
        except json.JSONDecodeError:
            raise ToolError("actions must be a list of objects like [{\"action\": \"click\", \"x\": 100, \"y\": 200}]")
    if isinstance(actions, dict):
        actions = [actions]
    if not isinstance(actions, list) or not actions or not all(isinstance(a, dict) for a in actions):
        raise ToolError("actions must be a list of objects like [{\"action\": \"click\", \"x\": 100, \"y\": 200}]")
    if len(actions) > 60:
        raise ToolError("at most 60 actions per call")
    screen_ensure()
    _check_user_control()
    fast = _bool(args, "fast", False)
    grid = _bool(args, "grid", False)
    grid_step = _int(args, "grid_step", 0, 0, 400)
    region = _region_arg(args.get("region"))
    save_path = str(args.get("save_path") or "").strip()
    done: list[str] = []
    failed = ""
    failure = None
    with _XUse("act", timeout=60) as x:
        for i, a in enumerate(actions, 1):
            if user_controls():
                failed = f"stopped before action {i}: the user took control of the agent screen"
                break
            try:
                done.append(f"{i}. {_screen_action(x, a)}")
            except ToolError as e:
                failure = e
                failed = f"action {i} ({a.get('action') or a.get('type')}) failed: {e}"
                break
    head = ("Sent (verify the resulting UI separately):\n" + "\n".join(done)) if done else ""
    if failed:
        head = (head + "\n" if head else "") + failed
    if failed:
        status = getattr(failure, "status", None) or {}
        # A timed-out in-flight action is not safe to repeat. Don't risk
        # another hanging capture or conceal the original failure.
        if status.get("outcome_unknown") or status.get("error_code") == "screen_not_started":
            raise ToolError(head, error_code=status.get("error_code") or "screen_failure",
                            retryable=bool(status.get("retryable") and not done),
                            outcome_unknown=bool(status.get("outcome_unknown")),
                            completed_actions=len(done))
    default_settle = 0.15 if fast else 0.6
    try:
        settle = max(0.0, min(10.0, float(args.get("settle") if args.get("settle") is not None else default_settle)))
    except (TypeError, ValueError):
        settle = default_settle
    if settle > 0:
        time.sleep(settle)
    if not failed and _bool(args, "look", True) and settle > 0 and not fast:
        screen_settle(2.5, 0.5)         # страница ещё грузится — подождать, пока картинка не успокоится
    if not _bool(args, "look", True):
        if failed:
            raise ToolError(head, retryable=False, completed_actions=len(done))
        return head
    default_ocr = False if fast else True
    try:
        text, images = screen_report(region, _bool(args, "ocr", default_ocr), _screen_image_default(args),
                                     grid=grid, grid_step=grid_step, fast=fast, save_path=save_path)
    except ToolError as e:
        raise ToolError(head + "\nVerification failed: " + str(e),
                        error_code="screen_verification_failed", retryable=False,
                        outcome_unknown=bool(done), completed_actions=len(done)) from e
    if failed:
        raise ToolError(head + "\n\n" + text)
    return head + "\n\n" + text, images


def _browser_found() -> tuple[str, str]:
    pref = str(CFG.get("screen_browser") or "auto").strip()
    order = list(FIREFOX_LIKE[:5]) + list(CHROMIUM_LIKE) + list(FIREFOX_LIKE[5:])
    if pref and pref.lower() != "auto":
        order.insert(0, pref)
    for name in order:
        exe = shutil.which(expand(name)) if "/" in name else shutil.which(name)
        if exe:
            base = os.path.basename(exe).lower()
            fam = ("firefox" if any(base.startswith(f.split("-")[0]) for f in FIREFOX_LIKE) or "wolf" in base
                   else "chromium" if any(base.startswith(c.split("-")[0]) for c in CHROMIUM_LIKE) or "chrom" in base
                   else "other")
            return exe, fam
    return "", ""


def screen_browser_command(url: str) -> str:
    exe, fam = _browser_found()
    if not exe:
        raise ToolError("No web browser found on this computer. Ask the user to install one "
                        "(sudo pacman -S firefox) or set screen_browser in ncodex settings.")
    q = shlex.quote
    prof = _screen_profile_dirs() / "browsers" / re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(exe))
    prof.mkdir(parents=True, exist_ok=True)
    if fam == "firefox":
        uj = prof / "user.js"
        text = "\n".join(f'user_pref("{k}", {v});' for k, v in (
            ("browser.aboutwelcome.enabled", "false"), ("browser.shell.checkDefaultBrowser", "false"),
            ("browser.startup.homepage_override.mstone", '"ignore"'),
            ("datareporting.policy.dataSubmissionPolicyBypassNotification", "true"),
            ("toolkit.telemetry.reportingpolicy.firstRun", "false"),
            ("trailhead.firstrun.didSeeAboutWelcome", "true"), ("browser.tabs.warnOnClose", "false"),
            ("browser.warnOnQuit", "false"), ("browser.sessionstore.resume_from_crash", "false"),
            ("media.autoplay.default", "1"), ("browser.translations.automaticallyPopup", "false"),
            ("extensions.pocket.enabled", "false"), ("security.sandbox.warn_unprivileged_namespaces", "false"),
            ("browser.startup.page", "0"))) + "\n"
        try:
            if not uj.exists() or uj.read_text() != text:
                uj.write_text(text)
        except OSError:
            pass
        return f"{q(exe)} --profile {q(str(prof))} {q(url)}"
    if fam == "chromium" and not _browser_running(prof):
        _chromium_fresh(prof)
    if fam == "chromium":
        extra = ""
        if command_mode() == "sandbox" and not sandbox_nested_ok():
            extra = "--no-sandbox --test-type "      # своя песочница Chromium внутри bwrap не заводится
        return (f"{q(exe)} --user-data-dir={q(str(prof))} --no-first-run --no-default-browser-check "
                f"--password-store=basic --disable-features=TranslateUI {extra}{q(url)}")
    return f"{q(exe)} {q(url)}"


def _browser_running(prof: Path) -> bool:
    with JOBS_LOCK:
        return any(j.poll() is None and str(prof) in j.command for j in JOBS.values())


def _chromium_fresh(prof: Path) -> None:
    """Старт без прошлых вкладок (иначе их с каждым запуском копится больше) и без «Chromium был закрыт неправильно»."""
    d = prof / "Default"
    shutil.rmtree(d / "Sessions", ignore_errors=True)
    for f in ("Current Session", "Current Tabs", "Last Session", "Last Tabs"):
        try:
            (d / f).unlink()
        except OSError:
            pass
    pf = d / "Preferences"
    try:
        data = json.loads(pf.read_text(encoding="utf-8"))
        pr = data.setdefault("profile", {})
        if pr.get("exit_type") != "Normal" or pr.get("exited_cleanly") is False:
            pr["exit_type"], pr["exited_cleanly"] = "Normal", True
            pf.write_text(json.dumps(data), encoding="utf-8")
    except (OSError, ValueError, AttributeError):
        pass


def _agent_browser_window() -> dict | None:
    """Окно браузера, который уже открыт на экране агента (запущен через screen_open или панель)."""
    b = SCREEN.get("browser") or {}
    job = JOBS.get(b.get("job") or "")
    if not job or job.poll() is not None:
        return None
    with _XUse("view") as x:
        wins, _active = screen_windows(x)
    normal = [w for w in wins if w["type"] == "normal"]
    return (next((w for w in normal if w["id"] == b.get("win")), None)
            or next((w for w in normal if b.get("class") and w["class"] == b["class"]), None))


def _remember_browser(job: Job, win: dict) -> None:
    SCREEN["browser"] = {"job": job.id, "win": win["id"], "class": win.get("class") or ""}


def _watch_browser(job: Job, before: set, timeout: float = 40.0) -> None:
    """Для запуска из панели: запомнить окно браузера, когда оно появится."""
    end = time.time() + timeout
    while time.time() < end and job.poll() is None:
        time.sleep(0.5)
        try:
            with _XUse("view") as x:
                wins, _active = screen_windows(x)
        except Exception:  # noqa: BLE001 — экран остановили
            return
        new = [w for w in wins if w["id"] not in before and w["type"] == "normal"]
        if new:
            _remember_browser(job, new[0])
            return


def browser_navigate(win: dict, url: str, new_tab: bool = False) -> None:
    """Адрес — в уже открытый браузер агента, как это сделал бы человек: Ctrl+L (Ctrl+T), набрать, Enter.
    Надёжнее, чем отдавать адрес новому процессу: в песочнице у каждой команды свои PID, и копии
    браузера не всегда находят друг друга."""
    with _XUse("act") as x:
        win_focus(x, win["id"])
    time.sleep(0.3)
    ref = _screen_bands()
    with _XUse("act") as x:
        _screen_action(x, {"action": "key", "keys": "ctrl+t" if new_tab else "ctrl+l"})
    # Firefox сначала спрашивает страницу, не её ли это сочетание, и только потом переводит фокус в
    # адресную строку; напечатанное раньше уйдёт в страницу. Ждём, пока это станет видно.
    end = time.time() + 2.5
    while time.time() < end:
        time.sleep(0.1)
        if _screen_bands() != ref:
            break
    time.sleep(0.35)
    with _XUse("act") as x:
        x_type(x, url)
        time.sleep(0.2)
        _screen_action(x, {"action": "key", "keys": "Delete Return"})     # Delete — убрать автодополнение


def _page_pending(wid: int, old: str, t0: float) -> bool:
    """Страница ещё не открылась: у окна общий заголовок браузера или (недолго) прежний."""
    t = _window_title(wid).strip()
    if not t:
        return False
    if _GENERIC_TITLE.match(t):
        return True
    return bool(old) and t == old and time.time() - t0 < 6


def _screen_new_job(command: str, cwd: str) -> Job:
    with JOBS_LOCK:
        running = sum(1 for j in JOBS.values() if j.proc.poll() is None)
    if running >= 12:
        raise ToolError("12 background jobs are already running. Stop some with job_kill first.")
    job = Job(command, cwd, env=screen_env(command_env(), apps=True), kind="screen")
    with JOBS_LOCK:
        JOBS[job.id] = job
    BUS.emit("job", job.info())
    return job


def tool_screen_open(args: dict):
    url = str(args.get("url") or "").strip()
    command = str(args.get("command") or "").strip()
    if not url and not command:
        raise ToolError("give url (a web page) or command (a program to start)")
    if url and not re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I):
        url = "https://" + url
    cwd = WS.resolve(args.get("cwd"))
    if not os.path.isdir(cwd):
        raise ToolError(f"cwd is not a directory: {cwd}")
    screen_ensure()
    _check_user_control()
    wait = _int(args, "wait_sec", 15, 1, 60)
    if url and not command:
        bw = _agent_browser_window()
        if bw:
            new_tab = _bool(args, "new_tab", False)
            t0 = time.time()
            browser_navigate(bw, url, new_tab)
            screen_settle(min(15.0, max(4.0, float(wait))), 0.8,
                          busy=lambda: _page_pending(bw["id"], "" if new_tab else bw["title"], t0))
            title = _window_title(bw["id"]) or bw["title"]
            head = (f"Opened {url} in the agent's browser ({'new tab' if new_tab else 'same tab'}): "
                    f"window 0x{bw['id']:x} \"{title[:100]}\"")
            text, images = screen_report(None, _bool(args, "ocr", True), _screen_image_default(args))
            return head + "\n\n" + text, images
    with _XUse("view") as x:
        before = {w["id"] for w in screen_windows(x)[0]}
    cmd = screen_browser_command(url) if url else command
    _trk = CmdTrack(cmd, cwd)
    job = _screen_new_job(cmd, cwd)
    track_job(job, _trk)
    new: list[dict] = []
    deadline = time.time() + wait
    exited_at = None
    while time.time() < deadline:
        time.sleep(0.4)
        with _XUse("view") as x:
            wins, _active = screen_windows(x)
        new = [w for w in wins if w["id"] not in before and not w["minimized"]
               and w["type"] in ("normal", "dialog", "splash")]
        if new and new[0]["type"] != "splash":
            break
        if job.poll() is not None:
            exited_at = exited_at or time.time()
            if not url or job.poll() != 0 or time.time() - exited_at > 3:   # браузер уже открыт: адрес ушёл ему
                break
    lines = []
    rc = job.poll()
    if new:
        time.sleep(0.5)
        main = new[0]
        with _XUse("act") as x:
            if _bool(args, "maximize", True) and main["type"] == "normal":
                win_maximize(x, main["id"])
            win_focus(x, main["id"])
        time.sleep(0.5)
        if url:     # дождаться страницы: у окна появится её заголовок, картинка перестанет меняться
            if not command:
                _remember_browser(job, main)
            t0 = time.time()
            screen_settle(min(15.0, max(4.0, deadline - time.time())), 0.8,
                          busy=lambda: _page_pending(main["id"], "", t0))
        else:
            screen_settle(4.0, 0.6)
        title = _window_title(main["id"]) or main["title"]
        lines.append(f"Opened on the agent screen ({job.id}): new window 0x{main['id']:x} \"{title[:100]}\"")
    elif rc not in (None, 0):
        out = job.read(0, 3000)["text"].strip()
        lines.append(f"{job.id} exited with code {rc} without opening a window."
                     + (f"\n--- output ---\n{out}" if out else ""))
    elif rc is not None and url:
        screen_settle(8.0, 0.8)
        lines.append(f"Sent {url} to the agent's browser (it was already open).")
    elif rc is not None:
        out = job.read(0, 3000)["text"].strip()
        lines.append(f"{job.id} exited with code {job.proc.returncode} without opening a window."
                     + (f"\n--- output ---\n{out}" if out else ""))
    else:
        lines.append(f"Started {job.id} but no new window appeared within {wait}s (it may still be loading; "
                     "check with screen_look, output with job_output).")
    lines.append(f"$ {cmd}")
    text, images = screen_report(None, _bool(args, "ocr", True), _screen_image_default(args))
    return "\n".join(lines) + "\n\n" + text, images


