<div align="center">

# Ncodex v2.0.0

**Подключай любой ИИ-клиент (ChatGPT, Claude, Gemini, Notion AI, Cursor) напрямую к своему компьютеру по MCP — с панелью управления на 12 языках, командным центром Роя агентов, профилями экономии токенов и нативным приложением для Windows.**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-2.0.0-34d399.svg)](CHANGELOG.md)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Linux%20%7C%20macOS-6366f1.svg)](docs/CROSS_PLATFORM.md)
[![Languages](https://img.shields.io/badge/i18n-12%20языков-f59e0b.svg)](#12-языков)
[![Python](https://img.shields.io/badge/python-3.10%2B%20stdlib-38bdf8.svg)](docs/ARCHITECTURE.md)

[English](README.md) · [Русский](README.ru.md) · [Туннели](docs/TUNNELS.md) · [ИИ-клиенты](docs/AI_CLIENTS.md) · [Настройки](docs/SETTINGS.md) · [Рой](docs/SWARM.md) · [Архитектура](docs/ARCHITECTURE.md)

![Живая демка Ncodex Рой 2.0 и 3D-паутина](docs/images/ncodex-demo.gif)

</div>

---

## Почему Ncodex?

- **Ноль лишних Python-зависимостей**: всё ядро MCP-моста, локальная веб-панель, координатор Роя и иконка в трее написаны на **чистой стандартной библиотеке Python 3.10+**.
- **Единый установщик Windows (`13.31 МБ`)**: `Ncodex-Setup-2.0.0-x64.exe` уже включает portable Python 3.12.9, нативную оболочку Rust/WebView2 (`ncodex-app.exe`) и нативный Rust-оверлей 60–144 fps (`ncodex-overlay.exe`) — без прав администратора и без ручной установки Python.
- **Поддержка Linux и macOS**: `install.sh` / `uninstall.sh` с автоопределением пакетного менеджера (`pacman`, `apt`, `dnf`, `zypper`, `brew`), службой `systemd --user` на Linux и `launchd` на macOS.
- **Рой 2.0 (Command Center)**: координация нескольких моделей ИИ одновременно (Командир + Исполнители + пул read-only суб-агентов), DAG-задачи с `depends_on` и `check_cmd`, файловые замки, доска решений, нижняя горизонтальная полоса активных суб-агентов и обход узлов пунктирными связями.
- **До 70% экономии токенов**: переключаемые профили инструментов MCP (`all`, `code`, `swarm`, `desktop`, `cad`).
- **12 языков интерфейса**: мгновенное переключение в Настройках и системном трее Windows без перезагрузки окна.
- **Локально и без телеметрии**: панель слушает строго `127.0.0.1` (`ui_key`, cookie `SameSite=Strict`, CSP, проверка Origin) и никогда не открывается через туннель.

---

## Быстрый старт

### Windows 10 / 11 (рекомендуется)
1. Скачай **`Ncodex-Setup-2.0.0-x64.exe`** со страницы [Releases](../../releases/latest).
2. Пройди мастер установки (12 языков, установка для текущего пользователя, опционально: ярлык на рабочем столе, автозапуск и `cloudflared`).
3. Нажми **Ссылка MCP** в сайдбаре и вставь адрес в ChatGPT / Claude / Gemini / Notion AI / Cursor.

### Linux и macOS
Скачай `ncodex-2.0.0-linux.tar.gz` или `ncodex-2.0.0-macos.tar.gz` из [Releases](../../releases/latest):

```bash
tar xzf ncodex-2.0.0-linux.tar.gz   # или macos
cd ncodex-2.0.0-linux
chmod +x install.sh uninstall.sh
./install.sh --enable
```

Флаги: `--yes`, `--lang ru|en|...`, `--with-screen` (Linux Xvfb + Tesseract), `--no-setup`, `--dry-run`.

### Пакетные менеджеры (Scoop / Homebrew / winget)

**Windows (Scoop):**
```powershell
scoop bucket add ghostnever https://github.com/GhosTnever-lkm/scoop-bucket
scoop install ncodex
```

**macOS и Linux (Homebrew):**
```bash
brew tap GhosTnever-lkm/tap
brew install ncodex
```

**Windows (манифесты winget):** готовые манифесты лежат в [packaging/winget/](packaging/winget/) и проверены командой `winget validate`.

> **Подпись `.exe` и SmartScreen:** `Ncodex-Setup-2.0.0-x64.exe` пока без платного EV/OV сертификата Authenticode (доступна бесплатная программа SignPath для open-source). Проверяй целостность через `SHA256SUMS.txt`. В скрипте [build_windows_installer.ps1](scripts/build_windows_installer.ps1) уже встроен опциональный флаг `-SignCertThumbprint`.

### Из исходников
```bash
git clone https://github.com/GhosTnever-lkm/ncodex.git
cd ncodex
python app/ncodex.py gui
```

---

## Скриншоты

| Настройки и выбор из 12 языков | Skydive Overlay 2.0 (Windows) |
|---|---|
| ![Настройки](docs/images/settings-connect.png) | ![Skydive Overlay](docs/images/settings-overlay.png) |

| 3D-паутина инструментов и плагинов | Активность и инспектор изменений |
|---|---|
| ![3D Web](docs/images/web3d.png) | ![Activity](docs/images/activity.png) |

| Интерфейс на английском | Локализация на японском (CJK) |
|---|---|
| ![Swarm EN](docs/images/swarm-en.png) | ![Swarm JA](docs/images/i18n-ja.png) |

---

## Режимы туннеля

Через туннель наружу идёт **только** `/mcp` (веб-панель всегда остаётся на `127.0.0.1`). Подробные пошаговые инструкции — в [docs/TUNNELS.md](docs/TUNNELS.md).

| Режим | Аккаунт | Постоянный адрес | Работает через прокси/VPN |
|---|---|---|---|
| `cloudflared` (Quick Tunnel) | Не нужен | Меняется при перезапуске | TUN или direct-правило CF |
| `ngrok` | Бесплатный | **Да** (1 бесплатный домен) | **Да** (HTTP / SOCKS5) |
| `relay` (Свой сервер Render / Docker / VPS) | Бесплатный хостинг / VPS | **Да** | **Да** (исходящий WSS) |
| `cloudflared-token` (Именованный туннель) | Cloudflare + домен | **Да** | TUN или direct-правило CF |
| `none` (Только локально) | Не нужен | `http://127.0.0.1:8765` | Только локальные клиенты |

---

## Реально замеренные показатели

Замеры выполнены на Windows 11 (Python 3.12, Rust 1.100 MSVC release):

### Профили инструментов MCP

| Профиль | Инструментов | Оценка токенов/ход | Экономия к `all` |
|---|---:|---:|---:|
| `all` | 40 | 5 961 | 0% |
| `swarm` | 24 | 3 141 | **47%** |
| `desktop` | 18 | 2 805 | **53%** |
| `code` | 21 | 2 177 | **63%** |
| `cad` | 13 | 1 815 | **70%** |

### Скорость и размер

| Метрика | Значение |
|---|---|
| `detect_proxies()` холодный параллельный скан | **164.5 мс** |
| `detect_proxies()` из кэша | **0.005 мс** |
| `run_sync("echo bench-ok")` полный прогон | **563.0 мс** *(было ~11.4 с до кэша)* |
| Нативная оболочка (`ncodex-app.exe`) | **594 КБ** (608 256 Б) |
| Нативный Skydive Overlay (`ncodex-overlay.exe`) | **291 КБ** (297 984 Б) |
| Единый установщик (`Ncodex-Setup-2.0.0-x64.exe`) | **13.31 МБ** *(внутри Python 3.12.9 + оба Rust-бинарника + 12 языков)* |

---

## 12 языков

Все словари лежат в `app/ui/locales/*.json` (по 488 ключей, автоматический тест `tests/test_i18n.py` проверяет 100% совпадение ключей и `{placeholder}`, отсутствие пустых строк и UTF-8 без BOM):

`English` · `Русский` · `Українська` · `Deutsch` · `Français` · `Español` · `Português (BR)` · `Polski` · `Türkçe` · `简体中文` · `日本語` · `한국어` (+ `Авто`).

---

## Документация

- [Гайд по туннелям](docs/TUNNELS.md) — `cloudflared`, `ngrok`, свой `relay` (Render/Docker/VPS), именованный Cloudflare Tunnel, локальный режим.
- [Подключение ИИ-клиентов](docs/AI_CLIENTS.md) — ChatGPT, Claude / Claude Code, Gemini, Notion AI, Cursor, Windsurf и Swarm Autopilot.
- [Настройки и рекомендуемые пресеты](docs/SETTINGS.md) — готовые наборы для кода, Роя, десктопа, 3D/CAD, безопасности и минимума ОЗУ.
- [Рой 2.0](docs/SWARM.md) — Командир, Исполнители, пул суб-агентов, DAG-задачи, замки и доска решений.
- [Кроссплатформенность](docs/CROSS_PLATFORM.md) — матрица возможностей Windows / Linux / macOS.
- [Архитектура и безопасность](docs/ARCHITECTURE.md) — модули, границы доступа, защита панели и IPC.

## Тесты и сборка

```bash
python -m unittest tests/test_i18n.py tests/test_cross_platform.py tests/test_ncodex_upgrades.py -v
node --check app/ui/i18n.js app/ui/core.js app/ui/settings.js app/ui/swarm.js app/ui/web3d.js
bash -n install.sh uninstall.sh
```

Сборка Windows `.exe`-установщика:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_windows_installer.ps1
```

Сборка Unix-архивов (`.tar.gz`):
```bash
python scripts/build_unix_tarball.py linux macos
```

---

## Автор и лицензия

Независимый open-source проект от [@GhosTnever-lkm](https://github.com/GhosTnever-lkm), созданный с небольшой помощью ИИ.
Лицензия: [MIT](LICENSE). Безопасность: [SECURITY.md](SECURITY.md). Участие в разработке: [CONTRIBUTING.md](CONTRIBUTING.md).
