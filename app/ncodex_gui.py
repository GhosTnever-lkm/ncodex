"""Окно ncodex: слева — встроенный браузер/чат ИИ, справа — панель ncodex.

Запускается командой «ncodex gui» или ярлыком «ncodex» в меню.
Нужен Qt WebEngine для Python — на CachyOS / Arch:
    sudo pacman -S pyside6 qt6-webengine
(или python-pyqt6 python-pyqt6-webengine); на Windows:
    py -m pip install --user PySide6
Без них ncodex gui открывает панель в браузере.

Безопасность: профиль встроенного браузера (вход в Notion) лежит в папке состояния ncodex
(~/.local/state/ncodex/web*, на Windows — %LOCALAPPDATA%/ncodex/web*), которую ИИ-агент не видит — ни файловыми инструментами, ни из песочницы.
Панель ncodex слушает только 127.0.0.1 и пускает по ключу.
"""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
from types import SimpleNamespace


class NoQt(Exception):
    """Qt WebEngine недоступен — ncodex откроет панель в обычном браузере."""


NOTION_HOSTS = ("notion.so", "notion.com", "notion.site", "notionusercontent.com", "notion-static.com")
AI_CHAT_HOSTS = (
    *NOTION_HOSTS,
    "claude.ai", "anthropic.com",
    "chatgpt.com", "chat.openai.com", "openai.com",
    "gemini.google.com", "aistudio.google.com",
    "chat.deepseek.com", "deepseek.com",
    "grok.com", "perplexity.ai", "poe.com",
)
AUTH_HOSTS = ("accounts.google.com", "accounts.youtube.com", "appleid.apple.com", "idmsa.apple.com",
              "login.microsoftonline.com", "login.live.com", "login.microsoft.com", "okta.com",
              "oktapreview.com", "onelogin.com", "auth0.com", "duosecurity.com", "jumpcloud.com",
              "pingidentity.com", "pingone.com", "challenges.cloudflare.com", "github.com")
BRIDGE_PREFIX = "ncodex-gui:"
START_TIMEOUT = 40


def host_in(host: str, domains) -> bool:
    host = (host or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


def load_qt() -> SimpleNamespace:
    errors = []
    order = ("PySide6", "PyQt6")
    if os.environ.get("NCODEX_QT", "").lower() == "pyqt6":  # выбрать привязку вручную
        order = ("PyQt6", "PySide6")
    for name in order:
        try:
            if name == "PySide6":
                from PySide6 import QtCore, QtGui, QtNetwork, QtWidgets  # noqa: F401
                from PySide6 import QtWebEngineCore, QtWebEngineWidgets
            else:
                from PyQt6 import QtCore, QtGui, QtNetwork, QtWidgets  # noqa: F401
                from PyQt6 import QtWebEngineCore, QtWebEngineWidgets
        except ImportError as e:
            errors.append(f"{name}: {e}")
            continue
        return SimpleNamespace(name=name, QtCore=QtCore, QtGui=QtGui, QtNetwork=QtNetwork, QtWidgets=QtWidgets,
                               Core=QtWebEngineCore, Web=QtWebEngineWidgets)
    raise NoQt("нет Qt WebEngine для Python (" + "; ".join(errors) + ")")


# ───────────────────────────── сервер ncodex ─────────────────────────────
class ServerControl:
    """Запуск/остановка ncodex для окна: служба systemd, уже запущенный ncodex или дочерний процесс."""

    def __init__(self, core):
        self.core = core
        self.child: subprocess.Popen | None = None
        self.log_path = core.STATE_DIR / "gui-server.log"
        self.restarted_old = False

    def cfg(self) -> dict:
        try:
            return self.core.load_config()
        except SystemExit as e:  # битый конфиг
            raise RuntimeError(str(e))

    def port(self) -> int:
        try:
            return int(self.cfg().get("port") or 8765)
        except (RuntimeError, TypeError, ValueError):
            return 8765

    def health(self, timeout: float = 1.0) -> dict:
        h = self.core.local_health(self.port(), timeout)
        return h if h.get("app") == self.core.APP else {}

    def child_alive(self) -> bool:
        return bool(self.child and self.child.poll() is None)

    def unit_enabled(self) -> bool:
        if getattr(self.core, "IS_WIN", False):
            return self.core.win_autostart_enabled()
        if not shutil.which("systemctl"):
            return False
        try:
            return self.core.systemctl("is-enabled", "--quiet", self.core.UNIT, quiet=True) == 0
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _ver(v) -> tuple:
        return tuple(int(x) for x in re.findall(r"\d+", str(v or ""))[:3])

    def _note(self, text: str) -> None:
        try:
            self.core.STATE_DIR.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} {text} =====\n")
        except OSError:
            pass

    def replace_if_old(self, h: dict) -> bool:
        """Сервер старой версии, оставленный в фоне прошлым окном (или «ncodex start» в терминале), —
        останавливаю, чтобы окно работало с новой. Службу systemd не трогаю: её перезапускают
        установщик и integrate. → True, если старый сервер остановлен."""
        if h.get("service") or not h.get("ui_port") or not h.get("version"):
            return False
        if self._ver(h.get("version")) >= self._ver(self.core.VERSION):
            return False
        try:
            self.ui_post(int(h["ui_port"]), "/api/shutdown", {}, timeout=5)
        except (OSError, RuntimeError, ValueError, TypeError):
            try:
                if int(h.get("pid") or 0) > 1:
                    os.kill(int(h["pid"]), signal.SIGTERM)
            except (OSError, ValueError, TypeError):
                return False
        deadline = time.time() + 12
        while self.health(0.5):
            if time.time() > deadline:
                return False
            time.sleep(0.3)
        self._note(f"остановлен ncodex {h.get('version')}, оставшийся от прошлого окна; запускаю {self.core.VERSION}")
        return True

    def start(self) -> str:
        """Возвращает: running | service | child."""
        h = self.health()
        if h and not self.replace_if_old(h):
            return "running"
        if self.child_alive():
            return "child"
        if self.unit_enabled():
            if getattr(self.core, "IS_WIN", False):
                if self.core.win_start_background():
                    return "service"
            elif self.core.systemctl("start", self.core.UNIT, quiet=True) == 0:
                return "service"
        env = dict(os.environ, NCODEX_GUI_CHILD="1", PYTHONUNBUFFERED="1")
        env.pop("NCODEX_SERVICE", None)
        self.core.STATE_DIR.mkdir(parents=True, exist_ok=True)
        try:
            if self.log_path.exists() and self.log_path.stat().st_size > 2_000_000:
                self.log_path.unlink()
        except OSError:
            pass
        with open(self.log_path, "ab") as logf:
            logf.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} ncodex gui запускает сервер =====\n".encode())
            logf.flush()
            self.child = subprocess.Popen([sys.executable, str(self.core.SCRIPT_PATH), "run"], env=env,
                                          stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                                          **self.core.NEW_GROUP)
        return "child"

    def log_tail(self, n: int = 4000) -> str:
        try:
            with open(self.log_path, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - n))
                return f.read().decode("utf-8", "replace").strip()
        except OSError:
            return ""

    def ui_post(self, ui_port: int, path: str, data: dict, timeout: float = 15) -> dict:
        body = json.dumps(data).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", ui_port, timeout=timeout)
        try:
            conn.request("POST", path, body=body, headers={
                "Content-Type": "application/json", "X-Ncodex-UI": "1", "X-Ncodex-Key": self.core.ui_key()})
            r = conn.getresponse()
            res = json.loads(r.read().decode("utf-8") or "{}")
            if r.status != 200:
                raise RuntimeError(res.get("error") or f"HTTP {r.status}")
            return res
        finally:
            conn.close()

    def stop_child(self, ui_port: int | None, wait: float = 8) -> None:
        if not self.child_alive():
            return
        asked = False
        if ui_port:
            try:
                self.ui_post(ui_port, "/api/shutdown", {}, timeout=5)
                asked = True
            except (OSError, RuntimeError, ValueError):
                pass
        if not asked:
            self.child.terminate()  # SIGTERM: ncodex сам аккуратно остановит туннель и задачи
        try:
            self.child.wait(wait)
        except subprocess.TimeoutExpired:
            self.child.terminate()
            try:
                self.child.wait(5)
            except subprocess.TimeoutExpired:
                self.child.kill()


def pick_proxy(core, cfg: dict):
    """Прокси для встроенного браузера: (url | None, описание)."""
    val = str(cfg.get("gui_proxy") or "auto").strip()
    if val.lower() in ("off", "none", "direct"):
        return None, "напрямую (так задано в настройках)"
    if val.lower() not in ("auto", ""):
        return val, f"через прокси {val} (так задано в настройках)"
    try:
        tun, dev = core.detect_tun(), core.route_dev()
        if dev and dev in tun:
            return None, f"напрямую — интернет и так идёт через VPN ({dev})"
        found = core.detect_proxies()
    except Exception:  # noqa: BLE001
        return None, "напрямую"
    url = found.get("socks") or found.get("http")
    if url:
        return url, f"через прокси Happ {url}"
    return None, "напрямую (прокси Happ не найден)"


def page_html(title: str, body: str, button: str = "", log: str = "") -> str:
    import html as _h
    btn = (f'<p><button onclick="console.log(\'{BRIDGE_PREFIX}\'+JSON.stringify({{cmd:\'start-server\',id:0}}));'
           f'this.disabled=true;this.textContent=\'запускаю…\'">{_h.escape(button)}</button></p>') if button else ""
    pre = f"<pre>{_h.escape(log)}</pre>" if log else ""
    spin = '<div class="spin"></div>' if not button and not log else ""
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><style>
:root{{color-scheme:light dark}}
body{{font:14px/1.55 system-ui,"Segoe UI",sans-serif;margin:0;padding:48px 28px;color:#37352f;background:#fff}}
h2{{font-size:18px;margin:0 0 10px}} p{{margin:8px 0;color:#6b6a66}} code{{background:#f1f1ef;padding:1px 5px;border-radius:4px}}
pre{{white-space:pre-wrap;font:12px/1.45 ui-monospace,monospace;background:#f7f7f5;border:1px solid #e9e9e7;
border-radius:8px;padding:10px;max-height:55vh;overflow:auto;color:#37352f}}
button{{font:inherit;background:#2383e2;color:#fff;border:0;border-radius:6px;padding:7px 14px;cursor:pointer}}
.spin{{width:22px;height:22px;border:3px solid #e3e2e0;border-top-color:#2383e2;border-radius:50%;
animation:s 0.8s linear infinite;margin:18px 0}} @keyframes s{{to{{transform:rotate(360deg)}}}}
@media (prefers-color-scheme:dark){{body{{background:#191919;color:#e3e2e0}} p{{color:#9b9a97}}
pre{{background:#202020;border-color:#2f2f2f;color:#e3e2e0}} code{{background:#2f2f2f}}}}
</style></head><body><h2>{_h.escape(title)}</h2>{body}{spin}{btn}{pre}</body></html>"""


# ───────────────────────────── окно ─────────────────────────────
def build(qt, core):
    QtCore, QtGui, QtWidgets, QtNetwork, WCore, Web = (qt.QtCore, qt.QtGui, qt.QtWidgets, qt.QtNetwork,
                                                        qt.Core, qt.Web)
    Qt = QtCore.Qt
    QUrl = QtCore.QUrl
    Page = WCore.QWebEnginePage
    NavType = Page.NavigationType
    Settings = WCore.QWebEngineSettings
    Attr = Settings.WebAttribute

    def open_external(url) -> None:
        url = QUrl(url) if isinstance(url, str) else url
        if url.scheme() in ("http", "https", "mailto", "tel"):
            QtGui.QDesktopServices.openUrl(url)

    def make_profile(name: str, folder: str, parent):
        prof = WCore.QWebEngineProfile(name, parent)
        base = core.STATE_DIR
        for sub in (folder, folder + "-cache"):
            p = base / sub
            p.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(p, 0o700)
            except OSError:
                pass
        prof.setPersistentStoragePath(str(base / folder))
        prof.setCachePath(str(base / (folder + "-cache")))
        prof.setPersistentCookiesPolicy(WCore.QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        prof.setHttpCacheType(WCore.QWebEngineProfile.HttpCacheType.DiskHttpCache)
        ua = re.sub(r"\s*QtWebEngine/\S+", "", prof.httpUserAgent())
        prof.setHttpUserAgent(ua)
        prof.setHttpAcceptLanguage("ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7")
        s = prof.settings()
        for name_, val in (("JavascriptCanOpenWindows", True), ("JavascriptCanAccessClipboard", True),
                           ("JavascriptCanPaste", True), ("LocalStorageEnabled", True),
                           ("FullScreenSupportEnabled", True), ("PluginsEnabled", False),
                           ("PdfViewerEnabled", True), ("ScrollAnimatorEnabled", False),
                           ("FocusOnNavigationEnabled", True)):
            a = getattr(Attr, name_, None)
            if a is not None:
                s.setAttribute(a, val)
        return prof

    def grant_permissions(page, allow_hosts) -> None:
        """Буфер обмена — Notion можно, остальное (камера, микрофон, гео, уведомления) — нет."""
        if hasattr(page, "permissionRequested"):  # Qt 6.8+
            def on_perm(perm):
                try:
                    PT = WCore.QWebEnginePermission.PermissionType
                    ok_types = {getattr(PT, n) for n in ("ClipboardReadWrite",) if hasattr(PT, n)}
                    host = perm.origin().host()
                    if perm.permissionType() in ok_types and host_in(host, allow_hosts):
                        perm.grant()
                    else:
                        perm.deny()
                except Exception:  # noqa: BLE001
                    perm.deny()
            page.permissionRequested.connect(on_perm)
        elif hasattr(page, "featurePermissionRequested"):
            def on_feature(origin, feature):
                ok = False
                f = getattr(Page.Feature, "ClipboardReadWrite", None)
                if f is not None and feature == f and host_in(origin.host(), allow_hosts):
                    ok = True
                policy = Page.PermissionPolicy.PermissionGrantedByUser if ok else \
                    Page.PermissionPolicy.PermissionDeniedByUser
                page.setFeaturePermission(origin, feature, policy)
            page.featurePermissionRequested.connect(on_feature)

    # ── страница Notion (и всплывающие окна входа) ──
    class NotionPage(Page):
        def __init__(self, profile, parent, win, popup=None):
            super().__init__(profile, parent)
            self.win, self.popup = win, popup
            self.decided = popup is None
            self.newWindowRequested.connect(self.on_new_window)
            grant_permissions(self, NOTION_HOSTS)
            if popup is None:
                try:
                    source = (Path(__file__).resolve().parent / "ncodex_inline.js").read_text(encoding="utf-8")
                    sc = WCore.QWebEngineScript()
                    sc.setName("ncodex-inline-actions")
                    sc.setSourceCode(source)
                    sc.setInjectionPoint(WCore.QWebEngineScript.InjectionPoint.DocumentReady)
                    sc.setWorldId(WCore.QWebEngineScript.ScriptWorldId.ApplicationWorld)
                    sc.setRunsOnSubFrames(False)
                    self.scripts().insert(sc)
                except OSError:
                    # The existing panel remains usable if the optional script is missing.
                    pass

        def acceptNavigationRequest(self, url, ntype, is_main):
            scheme, host = url.scheme(), url.host()
            if not is_main:
                return True
            if scheme in ("about", "data", "blob", "chrome", "qrc"):
                return True
            if scheme not in ("http", "https"):
                open_external(url)
                return False
            if host in ("127.0.0.1", "localhost", "::1") and self.popup is None:
                return False
            allowed_hosts = self.win.allowed_chat_hosts()
            if self.popup is not None and not self.decided:
                self.decided = True
                if not (host_in(host, allowed_hosts) or host_in(host, AUTH_HOSTS)):
                    open_external(url)
                    QtCore.QTimer.singleShot(0, self.popup.close)
                    return False
                QtCore.QTimer.singleShot(0, self.popup.show_now)
                return True
            if ntype == NavType.NavigationTypeLinkClicked and not (
                    host_in(host, allowed_hosts) or host_in(host, AUTH_HOSTS)):
                open_external(url)
                return False
            return True

        def on_new_window(self, req):
            url = req.requestedUrl()
            host = url.host()
            allowed_hosts = self.win.allowed_chat_hosts()
            Dest = type(req).DestinationType
            dialog = req.destination() == Dest.InNewDialog
            if url.scheme() in ("http", "https") and host_in(host, allowed_hosts) and not dialog:
                self.win.open_notion(url)
                return
            if url.isEmpty() or url.scheme() in ("about", "") or host_in(host, AUTH_HOSTS) or \
                    host_in(host, allowed_hosts):
                pop = PopupWindow(self.win, self.profile())
                req.openIn(pop.page)
                if host_in(host, AUTH_HOSTS) or host_in(host, allowed_hosts):
                    pop.page.decided = True
                    pop.show_now()
                return
            open_external(url)

        def javaScriptConsoleMessage(self, level, message, line, source):
            if (self.popup is None and message == "ncodex-inline-unavailable"
                    and self.url().scheme() == "https" and host_in(self.url().host(), ("notion.so", "notion.com"))):
                QtCore.QTimer.singleShot(0, self.win.inline_unavailable)

    class PopupWindow(QtWidgets.QWidget):
        def __init__(self, win, profile):
            super().__init__(None, Qt.WindowType.Window)
            self.win = win
            self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            self.setWindowTitle("ncodex — вход")
            self.resize(560, 720)
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            self.view = Web.QWebEngineView(self)
            self.page = NotionPage(profile, self.view, win, popup=self)
            self.view.setPage(self.page)
            lay.addWidget(self.view)
            self.page.windowCloseRequested.connect(self.close)
            self.page.titleChanged.connect(lambda t: self.setWindowTitle(t or "ncodex — вход"))
            win.popups.add(self)
            self.destroyed.connect(lambda *_: win.popups.discard(self))
            self.shown = False

        def show_now(self):
            if not self.shown:
                self.shown = True
                self.show()
                self.raise_()
                self.activateWindow()

        def closeEvent(self, ev):
            self.win.popups.discard(self)
            super().closeEvent(ev)

    # ── страница панели ncodex (с мостом к окну) ──
    class DashPage(Page):
        def __init__(self, profile, parent, win):
            super().__init__(profile, parent)
            self.win = win
            self.placeholder = True
            grant_permissions(self, ())
            sc = WCore.QWebEngineScript()
            sc.setName("ncodex-gui-flag")
            sc.setSourceCode("window.NCODEX_GUI = {version: 1};")
            sc.setInjectionPoint(WCore.QWebEngineScript.InjectionPoint.DocumentCreation)
            sc.setWorldId(WCore.QWebEngineScript.ScriptWorldId.MainWorld)
            sc.setRunsOnSubFrames(False)
            self.scripts().insert(sc)

        def is_panel_url(self, url) -> bool:
            return (url.scheme() == "http" and url.host() == "127.0.0.1"
                    and url.port() == (self.win.ui_port or -2))

        def acceptNavigationRequest(self, url, ntype, is_main):
            if not is_main or url.scheme() in ("about", "data"):
                return True
            if self.is_panel_url(url):
                return True
            if url.scheme() in ("http", "https") and host_in(url.host(), NOTION_HOSTS):
                self.win.open_notion(url)
            else:
                open_external(url)
            return False

        def createWindow(self, wtype):
            return None

        def javaScriptConsoleMessage(self, level, message, line, source):
            if not isinstance(message, str) or not message.startswith(BRIDGE_PREFIX):
                return
            try:
                msg = json.loads(message[len(BRIDGE_PREFIX):])
            except ValueError:
                return
            if not isinstance(msg, dict):
                return
            panel = self.is_panel_url(self.url())
            if not panel and not (self.placeholder and msg.get("cmd") == "start-server"):
                return
            QtCore.QTimer.singleShot(0, lambda: self.win.bridge(msg, self))

        def reply(self, mid, res) -> None:
            if not isinstance(mid, int) or mid <= 0:
                return
            self.runJavaScript(f"window.ncodexGuiReply && window.ncodexGuiReply({mid}, {json.dumps(res)});")

    # ── главное окно ──
    class MainWindow(QtWidgets.QMainWindow):
        def __init__(self, app, server: ServerControl, settings, proxy_note: str):
            super().__init__()
            self.app, self.server, self.st = app, server, settings
            self.proxy_note = proxy_note
            self.ui_port = 0
            self.phase = "starting"
            self.started_at = time.time()
            self.health = {}
            self.popups = set()
            self.quitting = False
            self.devtools = None
            self.setWindowTitle("ncodex — MCP для ИИ")
            self.setMinimumSize(720, 480)

            self.notion_profile = make_profile("ncodex-notion", "web", app)
            self.panel_profile = make_profile("ncodex-panel", "web-panel", app)
            self.notion_profile.downloadRequested.connect(self.on_download)

            self.notion_view = Web.QWebEngineView()
            self.notion_page = NotionPage(self.notion_profile, self.notion_view, self)
            self.notion_view.setPage(self.notion_page)
            self.dash_view = Web.QWebEngineView()
            self.dash_page = DashPage(self.panel_profile, self.dash_view, self)
            self.dash_view.setPage(self.dash_page)
            self.dash_view.setMinimumWidth(330)
            for v in (self.notion_view, self.dash_view):
                v.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)
            self.notion_page.titleChanged.connect(self.on_title)
            self.notion_page.urlChanged.connect(self.on_notion_url)
            self.notion_page.renderProcessTerminated.connect(
                lambda status, code: self.on_crash(self.notion_view, status))
            self.dash_page.renderProcessTerminated.connect(
                lambda status, code: self.on_crash(self.dash_view, status))
            self.dash_page.urlChanged.connect(self.on_dash_url)

            left = QtWidgets.QWidget()
            lv = QtWidgets.QVBoxLayout(left)
            lv.setContentsMargins(0, 0, 0, 0)
            lv.setSpacing(0)
            self.findbar = self.make_findbar()
            lv.addWidget(self.findbar)
            lv.addWidget(self.notion_view, 1)
            self.split = QtWidgets.QSplitter(Qt.Orientation.Horizontal)
            self.split.addWidget(left)
            self.split.addWidget(self.dash_view)
            self.split.setStretchFactor(0, 3)
            self.split.setStretchFactor(1, 2)
            self.split.setChildrenCollapsible(False)
            self.setCentralWidget(self.split)
            self.make_toolbar()
            sb = self.statusBar()
            sb.setSizeGripEnabled(False)
            sb.messageChanged.connect(lambda m: sb.setVisible(bool(m)))
            sb.hide()
            self.how = ""

            self.nam = QtNetwork.QNetworkAccessManager(self)
            self.nam.setProxy(QtNetwork.QNetworkProxy(QtNetwork.QNetworkProxy.ProxyType.NoProxy))
            self.poll_reply = None
            self.timer = QtCore.QTimer(self)
            self.timer.timeout.connect(self.poll)
            self.restore()
            self.show_placeholder("Запускаю ncodex…", "<p>Подключи любой ИИ-клиент через ссылку MCP.</p>")
            self.notion_view.load(QUrl(self.start_url()))
            QtCore.QTimer.singleShot(0, self.start_server)

        # ── интерфейс ──
        def icon(self, theme: str, fallback):
            ic = QtGui.QIcon.fromTheme(theme)
            return ic if not ic.isNull() else self.style().standardIcon(fallback)

        def make_toolbar(self):
            SP = QtWidgets.QStyle.StandardPixmap
            tb = QtWidgets.QToolBar("Навигация", self)
            tb.setObjectName("main-toolbar")
            tb.setMovable(False)
            tb.setIconSize(QtCore.QSize(18, 18))
            tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)

            def act(text, theme, fb, slot, keys=(), tip=None, checkable=False, show=True):
                a = QtGui.QAction(self.icon(theme, fb) if theme else QtGui.QIcon(), text, self)
                a.setToolTip(tip or text)
                if keys:
                    a.setShortcuts([QtGui.QKeySequence(k) for k in keys])
                a.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
                a.setCheckable(checkable)
                a.triggered.connect(slot)
                self.addAction(a)
                if show:
                    tb.addAction(a)
                return a

            act("Назад", "go-previous", SP.SP_ArrowBack, lambda: self.notion_view.back(), ("Alt+Left",))
            act("Вперёд", "go-next", SP.SP_ArrowForward, lambda: self.notion_view.forward(), ("Alt+Right",))
            act("Обновить", "view-refresh", SP.SP_BrowserReload, lambda: self.notion_view.reload(), ("F5", "Ctrl+R"))
            act("Главная", "go-home", SP.SP_DirHomeIcon,
                lambda: self.notion_view.load(QUrl(self.home_url())), (), "Открыть стартовую страницу")
            tb.addSeparator()
            self.status = QtWidgets.QLabel(" ncodex: запускаю…")
            self.status.setTextFormat(Qt.TextFormat.RichText)
            self.status.setToolTip("Браузер в окне ходит в интернет " + self.proxy_note)
            tb.addWidget(self.status)
            spacer = QtWidgets.QWidget()
            spacer.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Preferred)
            tb.addWidget(spacer)
            self.link_btn = QtWidgets.QToolButton()
            self.link_btn.setText("Ссылка MCP")
            self.link_btn.setToolTip("Скопировать секретную ссылку Custom MCP для любого ИИ-клиента")
            self.link_btn.clicked.connect(self.copy_link)
            tb.addWidget(self.link_btn)
            act("Открыть в браузере", "internet-web-browser", SP.SP_DesktopIcon,
                lambda: open_external(self.notion_view.url()), (), "Открыть текущую страницу в обычном браузере")
            self.panel_act = act("Панель ncodex", "view-split-left-right", SP.SP_FileDialogDetailedView,
                                 self.toggle_panel, ("F9",), "Показать/скрыть панель ncodex (F9)", True)
            self.panel_act.setChecked(True)
            act("Найти", "", SP.SP_FileDialogContentsView, self.show_find, ("Ctrl+F",), show=False)
            act("Крупнее", "", SP.SP_ArrowUp, lambda: self.zoom(+0.1), ("Ctrl++", "Ctrl+="), show=False)
            act("Мельче", "", SP.SP_ArrowDown, lambda: self.zoom(-0.1), ("Ctrl+-",), show=False)
            act("Обычный размер", "", SP.SP_ArrowRight, lambda: self.zoom(0), ("Ctrl+0",), show=False)
            act("Инструменты разработчика", "", SP.SP_ComputerIcon, self.open_devtools, ("F12",), show=False)
            act("Выход", "", SP.SP_DialogCloseButton, self.close, ("Ctrl+Q",), show=False)

        def make_findbar(self):
            bar = QtWidgets.QWidget()
            h = QtWidgets.QHBoxLayout(bar)
            h.setContentsMargins(6, 3, 6, 3)
            self.find_edit = QtWidgets.QLineEdit()
            self.find_edit.setPlaceholderText("Найти на странице…")
            self.find_edit.setClearButtonEnabled(True)
            self.find_edit.returnPressed.connect(lambda: self.find(False))
            self.find_edit.textChanged.connect(lambda t: self.notion_page.findText(t))
            prev_b, next_b, close_b = (QtWidgets.QToolButton() for _ in range(3))
            for b, theme, text, tip in ((prev_b, "go-up", "↑", "Предыдущее"), (next_b, "go-down", "↓", "Следующее"),
                                        (close_b, "window-close", "×", "Закрыть (Esc)")):
                ic = QtGui.QIcon.fromTheme(theme)
                if ic.isNull():
                    b.setText(text)
                else:
                    b.setIcon(ic)
                b.setToolTip(tip)
                b.setAutoRaise(True)
            prev_b.clicked.connect(lambda: self.find(True))
            next_b.clicked.connect(lambda: self.find(False))
            close_b.clicked.connect(self.hide_find)
            h.addWidget(self.find_edit, 1)
            for b in (prev_b, next_b, close_b):
                h.addWidget(b)
            esc = QtGui.QShortcut(QtGui.QKeySequence("Escape"), bar)
            esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            esc.activated.connect(self.hide_find)
            bar.hide()
            return bar

        def show_find(self):
            self.findbar.show()
            self.find_edit.setFocus()
            self.find_edit.selectAll()

        def hide_find(self):
            self.notion_page.findText("")
            self.findbar.hide()
            self.notion_view.setFocus()

        def find(self, back: bool):
            t = self.find_edit.text()
            if back:
                self.notion_page.findText(t, Page.FindFlag.FindBackward)
            else:
                self.notion_page.findText(t)

        def focused_view(self):
            w = QtWidgets.QApplication.focusWidget()
            while w is not None:
                if w is self.dash_view:
                    return self.dash_view
                w = w.parentWidget()
            return self.notion_view

        def zoom(self, delta: float):
            v = self.focused_view()
            f = 1.0 if delta == 0 else min(3.0, max(0.4, round(v.zoomFactor() + delta, 2)))
            v.setZoomFactor(f)
            self.st.setValue("zoom/dash" if v is self.dash_view else "zoom/notion", f)

        def open_devtools(self):
            if self.devtools is not None:
                try:
                    self.devtools.close()
                except RuntimeError:
                    pass
                self.devtools = None
            v = self.focused_view()
            win = QtWidgets.QWidget(None, Qt.WindowType.Window)
            win.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            win.setWindowTitle("Инструменты разработчика — " + ("панель" if v is self.dash_view else "браузер"))
            win.resize(1000, 700)
            lay = QtWidgets.QVBoxLayout(win)
            lay.setContentsMargins(0, 0, 0, 0)
            dv = Web.QWebEngineView(win)
            lay.addWidget(dv)
            dv.page().setInspectedPage(v.page())
            win.destroyed.connect(lambda *_: setattr(self, "devtools", None) if self.devtools is win else None)
            win.show()
            self.devtools = win

        def allowed_chat_hosts(self) -> tuple[str, ...]:
            hosts = list(AI_CHAT_HOSTS)
            try:
                u = QUrl(str(self.server.cfg().get("notion_url") or "").strip())
                h = (u.host() or "").strip().lower()
                if h and h not in hosts:
                    hosts.append(h)
            except Exception:  # noqa: BLE001
                pass
            return tuple(hosts)

        def toggle_panel(self, checked=None):
            vis = (not self.dash_view.isVisible()) if not isinstance(checked, bool) else checked
            self.dash_view.setVisible(vis)
            self.panel_act.setChecked(vis)
            self.st.setValue("panel/visible", vis)

        def on_title(self, t: str):
            t = (t or "").strip()
            self.setWindowTitle((t + " — " if t and t != "Notion" else "") + "ncodex · MCP для ИИ")

        def on_notion_url(self, url):
            p = url.path()
            if url.scheme() == "https" and host_in(url.host(), self.allowed_chat_hosts()) and not \
                    re.match(r"^/(login|signup|logout|oauth|sso|onboarding|install-integration)", p):
                self.st.setValue("notion/last_url", url.toString())

        def on_dash_url(self, url):
            self.dash_page.placeholder = not self.dash_page.is_panel_url(url)

        def on_crash(self, view, status):
            if status == WCore.QWebEnginePage.RenderProcessTerminationStatus.NormalTerminationStatus:
                return
            QtCore.QTimer.singleShot(1500, view.reload)

        def on_download(self, d):
            folder = QtCore.QStandardPaths.writableLocation(
                QtCore.QStandardPaths.StandardLocation.DownloadLocation) or os.path.expanduser("~/Downloads")
            os.makedirs(folder, exist_ok=True)
            try:
                d.setDownloadDirectory(folder)
            except AttributeError:
                pass
            d.accept()
            self.statusBar().showMessage(f"скачиваю в {folder}…", 4000)

            def done():
                try:
                    if d.isFinished():
                        name = os.path.join(d.downloadDirectory(), d.downloadFileName())
                        ok = d.state() == WCore.QWebEngineDownloadRequest.DownloadState.DownloadCompleted
                        self.statusBar().showMessage(("скачано: " if ok else "не скачалось: ") + name, 10000)
                except RuntimeError:
                    pass
            try:
                d.isFinishedChanged.connect(done)
            except AttributeError:
                pass

        def home_url(self) -> str:
            try:
                u = str(self.server.cfg().get("notion_url") or "").strip()
            except RuntimeError:
                u = ""
            return u if re.match(r"^https://", u) else "https://www.notion.so/"

        def start_url(self) -> str:
            last = str(self.st.value("notion/last_url") or "")
            q = QUrl(last)
            if last and q.scheme() == "https" and host_in(q.host(), self.allowed_chat_hosts()):
                return last
            return self.home_url()

        def open_notion(self, url) -> None:
            self.notion_view.load(QUrl(url) if isinstance(url, str) else url)
            self.notion_view.setFocus()

        def restore(self):
            g = self.st.value("window/geometry")
            if g is not None:
                self.restoreGeometry(g)
            else:
                scr = self.screen().availableGeometry() if self.screen() else None
                if scr:
                    self.resize(min(1500, int(scr.width() * 0.88)), min(950, int(scr.height() * 0.88)))
                else:
                    self.resize(1400, 900)
            s = self.st.value("window/splitter")
            if s is not None:
                self.split.restoreState(s)
            else:
                w = self.width()
                self.split.setSizes([int(w * 0.6), int(w * 0.4)])
            # On upgrade, start with one chat window; subsequent F9 choices are remembered.
            if not self.st.value("panel/unified-default-v1"):
                self.st.setValue("panel/visible", False)
                self.st.setValue("panel/unified-default-v1", True)
            vis = str(self.st.value("panel/visible", "false")).lower() not in ("false", "0")
            self.dash_view.setVisible(vis)
            self.panel_act.setChecked(vis)
            for key, v in (("zoom/notion", self.notion_view), ("zoom/dash", self.dash_view)):
                try:
                    f = float(self.st.value(key) or 1.0)
                    if 0.4 <= f <= 3.0:
                        v.setZoomFactor(f)
                except (TypeError, ValueError):
                    pass

        def save(self):
            self.st.setValue("window/geometry", self.saveGeometry())
            self.st.setValue("window/splitter", self.split.saveState())
            self.st.sync()

        def bring_to_front(self):
            if self.isMinimized():
                self.showNormal()
            self.show()
            self.raise_()
            self.activateWindow()

        # ── сервер и панель ──
        def show_placeholder(self, title, body="", button="", log=""):
            self.dash_page.placeholder = True
            self.dash_page.setHtml(page_html(title, body, button, log), QUrl("about:blank"))

        def start_server(self):
            self.phase = "starting"
            self.started_at = time.time()
            self.set_status("starting", "запускаю…")
            try:
                how = self.server.start()
            except Exception as e:  # noqa: BLE001
                self.fail(f"Не удалось запустить ncodex: {e}")
                return
            self.how = how
            self.timer.start(400)
            self.poll()

        def fail(self, text: str, log: str | None = None):
            self.phase = "error"
            self.timer.start(3000)
            self.set_status("error", "не запущен")
            tail = self.server.log_tail() if log is None else log
            self.show_placeholder("ncodex не запустился", f"<p>{text}</p><p>Подробности — ниже и в "
                                  f"<code>ncodex doctor</code>.</p>", "Попробовать снова", tail)

        def poll(self):
            if self.poll_reply is not None:
                return
            req = QtNetwork.QNetworkRequest(QUrl(f"http://127.0.0.1:{self.server.port()}/health"))
            try:
                req.setTransferTimeout(1500)
            except AttributeError:
                pass
            r = self.nam.get(req)
            self.poll_reply = r
            r.finished.connect(lambda: self.on_health(r))

        def on_health(self, r):
            self.poll_reply = None
            data = {}
            try:
                if r.error() == QtNetwork.QNetworkReply.NetworkError.NoError:
                    data = json.loads(bytes(r.readAll()).decode("utf-8") or "{}")
            except (ValueError, RuntimeError):
                data = {}
            r.deleteLater()
            if not isinstance(data, dict) or data.get("app") != core.APP:
                data = {}
            self.health = data
            if data:
                self.on_alive(data)
            else:
                self.on_dead()

        def on_alive(self, data):
            ui = int(data.get("ui_port") or 0)
            st = str(data.get("status") or "")
            txt = {"online": "на связи", "starting": "запускается…", "connecting": "подключает туннель…",
                   "tunnel down": "туннель упал — переподключаю"}.get(st, st or "работает")
            if data.get("tunnel") == "none" and self.public_url() is None:
                txt = "работает без туннеля"
            self.set_status("ok" if st == "online" else "warn", txt)
            self.link_btn.setEnabled(self.public_url() is not None)
            if not ui:
                # старая версия ncodex без панели (например, служба ещё не перезапущена)
                if not self.server.restarted_old and self.server.unit_enabled():
                    self.server.restarted_old = True
                    if getattr(core, "IS_WIN", False):
                        port = self.server.port()
                        core.threading.Thread(target=lambda: (core.win_stop_background(port),
                                                              core.win_start_background()), daemon=True).start()
                    else:
                        core.threading.Thread(target=lambda: core.systemctl("restart", core.UNIT, quiet=True), daemon=True).start()
                    self.show_placeholder("Обновляю фоновый ncodex…")
                    return
                if self.phase != "old":
                    self.phase = "old"
                    self.show_placeholder("Запущен ncodex старой версии", "<p>У него ещё нет панели. Останови его "
                                          "(Ctrl+C в терминале или <code>ncodex restart</code>) и нажми кнопку.</p>",
                                          "Попробовать снова")
                self.timer.start(3000)
                return
            if ui != self.ui_port or self.phase != "ready":
                self.ui_port = ui
                self.phase = "ready"
                self.dash_view.load(QUrl(f"http://127.0.0.1:{ui}/?key={core.ui_key()}"))
            self.timer.start(3000)

        def on_dead(self):
            if self.phase == "starting":
                if self.server.child and self.server.child.poll() is not None:
                    self.fail(f"Сервер ncodex завершился с кодом {self.server.child.returncode}.")
                elif time.time() - self.started_at > START_TIMEOUT:
                    self.fail("Сервер ncodex не ответил за 40 секунд.")
                return
            if self.phase == "ready":
                # панель сама покажет «нет связи» и кнопку «Запустить снова»; тут — только статус
                child_dead = self.server.child is not None and self.server.child.poll() is not None
                self.set_status("error" if child_dead else "warn", "остановлен" if child_dead else "нет связи…")

        def set_status(self, kind: str, text: str):
            color = {"ok": "#2f9e44", "warn": "#e8a33d", "error": "#e03e3e", "starting": "#9b9a97"}.get(kind, "#9b9a97")
            self.status.setText(f'&nbsp;<span style="color:{color}">●</span> ncodex: {text}&nbsp;')

        def public_url(self):
            pub = str(self.health.get("public_url") or "").strip().rstrip("/")
            if not pub or re.match(r"^https?://(127\.0\.0\.1|localhost)(:|/|$)", pub):
                return None
            return pub

        def copy_link(self):
            pub = self.public_url()
            if not pub:
                self.statusBar().showMessage("туннель выключен или ещё подключается — ссылки MCP пока нет", 6000)
                return
            try:
                token = core.current_token() if hasattr(core, "current_token") else self.server.cfg().get("token")
            except Exception:  # noqa: BLE001
                token = self.server.cfg().get("token")
            QtWidgets.QApplication.clipboard().setText(core.secret_url(pub, token))
            self.statusBar().showMessage("ссылка MCP скопирована — вставь её в любой ИИ-клиент с Custom MCP: "
                                         "Add custom MCP", 8000)

        def inline_unavailable(self):
            self.toggle_panel(True)
            self.statusBar().showMessage("Не удалось встроить действия в этот чат. Полная лента открыта справа (F9).", 12000)

        def inline_call(self, data):
            url = self.notion_page.url()
            if not (url.scheme() == "https" and host_in(url.host(), ("notion.so", "notion.com")) and isinstance(data, dict)):
                return
            # Transfer only action display data, never local keys, cookies or the MCP URL.
            clean = {k: str(data.get(k) or "")[:limit] for k, limit in
                     (("id", 100), ("icon", 12), ("title", 120), ("arg", 400), ("detail", 4000), ("result", 6000))}
            clean["ok"] = data.get("ok") if isinstance(data.get("ok"), bool) else None
            ms = data.get("ms")
            clean["ms"] = min(ms, 86400000) if isinstance(ms, (int, float)) and 0 <= ms <= 86400000 else None
            if not clean["id"]:
                return
            script = "Boolean(window.__ncodexInline && (window.__ncodexInline.receive(" + json.dumps(clean, ensure_ascii=True) + "), true))"
            # The isolated world has DOM access but does not expose this function to the page.
            world = WCore.QWebEngineScript.ScriptWorldId.ApplicationWorld
            self.notion_page.runJavaScript(script, int(getattr(world, "value", world)),
                lambda ok: None if ok else self.inline_unavailable())

        def bridge(self, msg: dict, page):
            cmd, mid = msg.get("cmd"), msg.get("id")
            try:
                if cmd == "inline-call":
                    self.inline_call(msg.get("call"))
                elif cmd == "inline-clear":
                    url = self.notion_page.url()
                    if url.scheme() == "https" and host_in(url.host(), ("notion.so", "notion.com")):
                        world = WCore.QWebEngineScript.ScriptWorldId.ApplicationWorld
                        self.notion_page.runJavaScript("window.__ncodexInline && window.__ncodexInline.clear()", int(getattr(world, "value", world)))
                elif cmd == "copy":
                    QtWidgets.QApplication.clipboard().setText(str(msg.get("text") or ""))
                    page.reply(mid, True)
                elif cmd == "pick-folder":
                    start = os.path.expanduser(str(msg.get("start") or "~"))
                    if not os.path.isdir(start):
                        start = os.path.expanduser("~")
                    path = QtWidgets.QFileDialog.getExistingDirectory(self, "Папка для ИИ-агента", start)
                    page.reply(mid, {"path": path or None})
                elif cmd == "start-server":
                    page.reply(mid, True)
                    self.show_placeholder("Запускаю ncodex…")
                    self.start_server()
                elif cmd == "open-notion":
                    url = QUrl(str(msg.get("url") or ""))
                    ok = url.scheme() == "https" and host_in(url.host(), self.allowed_chat_hosts())
                    if ok:
                        self.open_notion(url)
                    page.reply(mid, ok)
                elif cmd == "open-external":
                    url = QUrl(str(msg.get("url") or ""))
                    ok = url.scheme() in ("http", "https")
                    if ok:
                        open_external(url)
                    page.reply(mid, ok)
                elif cmd == "toggle-panel":
                    self.toggle_panel()
                    page.reply(mid, True)
                else:
                    page.reply(mid, None)
            except Exception as e:  # noqa: BLE001
                page.reply(mid, {"error": str(e)})

        # ── закрытие ──
        def close_action(self) -> str:
            try:
                v = str(self.server.cfg().get("gui_close") or "ask")
            except RuntimeError:
                v = "ask"
            return v if v in ("ask", "stop", "background") else "ask"

        def ask_close(self) -> str | None:
            box = QtWidgets.QMessageBox(self)
            box.setIcon(QtWidgets.QMessageBox.Icon.Question)
            box.setWindowTitle("Закрыть ncodex?")
            box.setText("ncodex сейчас работает, пока открыто это окно.")
            quick = self.health.get("tunnel") == "cloudflared"
            box.setInformativeText("Если его остановить, ИИ-агент потеряет доступ к компьютеру. "
                                   "В фоне ncodex работает как служба и запускается сам при входе в систему."
                                   + (" Адрес quick tunnel при переезде в фон сменится — ссылку MCP в ИИ-клиенте "
                                      "нужно будет обновить." if quick else ""))
            stop = box.addButton("Остановить и закрыть", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
            bg = None
            if getattr(core, "IS_WIN", False) or shutil.which("systemctl"):
                bg = box.addButton("Работать в фоне", QtWidgets.QMessageBox.ButtonRole.ActionRole)
            box.addButton("Отмена", QtWidgets.QMessageBox.ButtonRole.RejectRole)
            remember = QtWidgets.QCheckBox("Запомнить и больше не спрашивать")
            box.setCheckBox(remember)
            box.setDefaultButton(bg or stop)
            box.exec()
            clicked = box.clickedButton()
            choice = "stop" if clicked is stop else "background" if bg is not None and clicked is bg else None
            if choice and remember.isChecked() and self.ui_port:
                try:
                    self.server.ui_post(self.ui_port, "/api/config", {"changes": {"gui_close": choice}}, 10)
                except (OSError, RuntimeError, ValueError):
                    pass
            return choice

        def closeEvent(self, ev):
            if self.quitting:
                ev.accept()
                return
            if self.server.child_alive():
                choice = self.close_action()
                if choice == "ask":
                    choice = self.ask_close()
                if choice is None:
                    ev.ignore()
                    return
                QtWidgets.QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                try:
                    if choice == "background":
                        try:
                            if not self.ui_port:
                                raise RuntimeError("панель ещё не инициализировалась")
                            self.server.ui_post(self.ui_port, "/api/autostart", {"enable": True}, 20)
                            self.server.child.wait(15)
                        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
                            QtWidgets.QApplication.restoreOverrideCursor()
                            QtWidgets.QMessageBox.warning(self, "ncodex", f"Не получилось включить фоновый режим: {e}")
                            ev.ignore()
                            return
                    else:
                        self.server.stop_child(self.ui_port)
                finally:
                    if QtWidgets.QApplication.overrideCursor() is not None:
                        QtWidgets.QApplication.restoreOverrideCursor()
            self.quitting = True
            self.timer.stop()
            self.save()
            for p in list(self.popups):
                p.close()
            if self.devtools is not None:
                try:
                    self.devtools.close()
                except RuntimeError:
                    pass
            ev.accept()
            QtCore.QTimer.singleShot(0, self.app.quit)

    return SimpleNamespace(MainWindow=MainWindow)


def apply_proxy(qt, url: str | None) -> None:
    QtNetwork = qt.QtNetwork
    P = QtNetwork.QNetworkProxy
    if not url:
        P.setApplicationProxy(P(P.ProxyType.NoProxy))
        return
    from urllib.parse import urlsplit
    u = urlsplit(url)
    kind = P.ProxyType.HttpProxy if u.scheme == "http" else P.ProxyType.Socks5Proxy
    p = P(kind, u.hostname or "127.0.0.1", int(u.port or (10809 if u.scheme == "http" else 10808)))
    if u.username:
        p.setUser(u.username)
        p.setPassword(u.password or "")
    P.setApplicationProxy(p)


def run(core, args=None) -> int:
    if not getattr(core, "IS_WIN", False) and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
                                                    or os.environ.get("QT_QPA_PLATFORM")):
        raise NoQt("нет графического сеанса (не заданы DISPLAY / WAYLAND_DISPLAY)")
    if os.environ.get("NCODEX_GUI_SOFTWARE") == "1":  # если окно чёрное/мигает (бывает с NVIDIA)
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "") +
                                                    " --disable-gpu --disable-gpu-compositing").strip()
        os.environ.setdefault("QT_QUICK_BACKEND", "software")
    if getattr(core, "IS_WIN", False):
        try:  # своя кнопка на панели задач со значком ncodex, а не значок Python
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ncodex.gui")
        except (AttributeError, OSError):
            pass
    qt = load_qt()
    QtCore, QtGui, QtWidgets, QtNetwork = qt.QtCore, qt.QtGui, qt.QtWidgets, qt.QtNetwork
    cfg = core.ensure_config_quiet()

    QtCore.QCoreApplication.setAttribute(QtCore.Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    QtCore.QCoreApplication.setOrganizationName("ncodex")
    QtCore.QCoreApplication.setApplicationName("ncodex")
    QtGui.QGuiApplication.setDesktopFileName("ncodex")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([sys.argv[0]])
    app.setApplicationDisplayName("ncodex")
    icon = QtGui.QIcon.fromTheme("ncodex")
    if icon.isNull():
        svg = core.SCRIPT_PATH.with_name("ncodex.svg")
        if getattr(core, "IS_WIN", False) and svg.with_suffix(".ico").exists():
            svg = svg.with_suffix(".ico")
        if svg.exists():
            icon = QtGui.QIcon(str(svg))
    if not icon.isNull():
        app.setWindowIcon(icon)

    # одно окно на пользователя: второй запуск просто показывает первое
    uid = os.getuid() if hasattr(os, "getuid") else re.sub(r"[^A-Za-z0-9_.-]", "_", os.environ.get("USERNAME") or "user")
    name = f"ncodex-gui-{uid}"
    sock = QtNetwork.QLocalSocket()
    sock.connectToServer(name)
    if sock.waitForConnected(400):
        sock.write(b"show\n")
        sock.flush()
        sock.waitForBytesWritten(400)
        sock.disconnectFromServer()
        print("окно ncodex уже открыто — показываю его")
        return 0
    QtNetwork.QLocalServer.removeServer(name)
    local = QtNetwork.QLocalServer()
    try:
        local.setSocketOptions(QtNetwork.QLocalServer.SocketOption.UserAccessOption)
    except AttributeError:
        pass
    local.listen(name)

    proxy, note = pick_proxy(core, cfg)
    apply_proxy(qt, proxy)

    settings = QtCore.QSettings(str(core.STATE_DIR / "gui.ini"), QtCore.QSettings.Format.IniFormat)
    ns = build(qt, core)
    server = ServerControl(core)
    win = ns.MainWindow(app, server, settings, note)

    def on_conn():
        c = local.nextPendingConnection()
        if c is not None:
            c.readyRead.connect(lambda: c.readAll())
            c.disconnected.connect(c.deleteLater)
        win.bring_to_front()
    local.newConnection.connect(on_conn)
    win.show()

    # Ctrl+C в терминале закрывает окно как обычно
    import signal

    def on_sigint(*_):
        QtCore.QTimer.singleShot(0, win.close)
    try:
        signal.signal(signal.SIGINT, on_sigint)
        signal.signal(signal.SIGTERM, on_sigint)
    except (ValueError, OSError):
        pass
    tick = QtCore.QTimer()
    tick.timeout.connect(lambda: None)  # даёт Python обработать сигналы
    tick.start(500)

    rc = app.exec()
    tick.stop()
    local.close()
    # сначала страницы, потом профили — иначе Qt WebEngine ругается при выходе
    for v in (win.notion_view, win.dash_view):
        v.deleteLater()
    win.deleteLater()
    DD = QtCore.QEvent.Type.DeferredDelete
    QtCore.QCoreApplication.sendPostedEvents(None, getattr(DD, "value", DD))
    for p in (win.notion_profile, win.panel_profile):
        p.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, getattr(DD, "value", DD))
    return int(rc or 0)
