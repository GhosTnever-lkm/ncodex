<div align="center">

# Ncodex v2.2.0

**Подключай ChatGPT, Claude, Gemini, Notion AI или Cursor напрямую к своему ПК по MCP — с экономией до 70% токенов, командным центром Роя v3, встроенными туннелями и единым Windows-установщиком на 14.68 МБ (без ручной установки Python и Node).**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-2.2.0-34d399.svg)](CHANGELOG.md)
[![CI](https://img.shields.io/github/actions/workflow/status/GhosTnever-lkm/ncodex/ci.yml?label=CI)](https://github.com/GhosTnever-lkm/ncodex/actions/workflows/ci.yml)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Linux%20%7C%20macOS-6366f1.svg)](docs/CROSS_PLATFORM.md)
[![Python](https://img.shields.io/badge/python-3.10%2B%20stdlib-38bdf8.svg)](docs/ARCHITECTURE.md)

[English](README.md) · [Русский](README.ru.md) · [Туннели](docs/TUNNELS.md) · [ИИ-клиенты](docs/AI_CLIENTS.md) · [Настройки](docs/SETTINGS.md) · [Рой](docs/SWARM.md) · [Архитектура](docs/ARCHITECTURE.md)

![Живая демка Ncodex Рой 2.0 и 3D-паутина](docs/images/ncodex-demo.gif)

</div>

---

## Почему Ncodex?

- **Подключение любых облачных и локальных ИИ**: единый Streamable HTTP эндпоинт `/mcp` с 5 режимами туннеля (`cloudflared`, `ngrok`, свой WSS `relay`, именованный Cloudflare Tunnel или локально).
- **До −70% меньше токенов на шаг**: переключаемые профили инструментов MCP (`code`, `swarm`, `desktop`, `cad`, `all`) + умное сжатие длинных логов сборок и тестов.
- **Рой 2.0 между разными моделями**: координация ChatGPT, Gemini и Claude на одной DAG-доске задач с файловыми замками, ревью и пулом read-only суб-агентов.
- **Ноль `pip`-зависимостей и минималистичный нативный UI**: ядро на чистой **стандартной библиотеке Python 3.10+** с пресетами дизайна **Antigravity / Codex / Claude**, монохромными SVG-иконками, палитрой команд `Ctrl+K` и офлайн-просмотрщиком **Sculta 3D Studio** (`.stl` / `.obj` / `.glb`). На Windows один `.exe` (`14.68 МБ`) включает portable Python 3.12.9, оболочку **Rust/WebView2** (`600 КБ`, синхронизация темы DWM) и опциональный оверлей (`291 КБ`).

---

## Что конкретно умеет ИИ с Ncodex?

Каждый профиль открывает только нужные инструменты — всё лишнее не попадает в контекст (`0` лишних токенов):

| Профиль | Инструментов | Оценка токенов/ход | Что входит |
|---|---:|---:|---|
| **`code`** | 21 | 2 177 (**−63%**) | Файлы (`read_file`, `edit_file`, `apply_patch`, `file_outline`, `search_text`, `find_files`), история и откат (`undo_change`, `undo_all`), терминал (`run_command`, `job_output`, `job_kill`), параллельный и последовательный `batch_run`. |
| **`swarm`** | 24 | 3 141 (**−47%**) | Всё из `code` + Рой v3 (`swarm`, `swarm_read`: `rename`, дедуп `goal_ver`, мульти-адресаты, фильтры, экспорт `.md`) и хаб внешних MCP-плагинов (`mcp_hub`). |
| **`desktop`** | 18 | 2 805 (**−53%**) | Окна и ввод (`win_look`, `win_act`), скрытый экран агента (`screen_open`, `screen_look`, `screen_act`), опциональный оверлей и `mcp_hub`. |
| **`cad`** | 13 | 1 815 (**−70%**) | Файлы, терминал, `mcp_hub` и **Sculta 3D/CAD v2** (1-shot `eval` с историей сессии, мульти-камера, CAD-линт, экспорт GLB/STEP/STL/SVG). |
| **`all`** | 40 | 5 961 (0%) | Полный набор (включая системные менеджеры Windows и опциональную почту для ИИ). |

- **Что такое Skydive Overlay 2.0?** Опциональный click-through слой на Rust (`291 КБ`, только Windows): рисует отдельный неоновый курсор ИИ, подсветку кнопок, стрелки и перехват `2×Esc` / `Pause/Break` на 60–144 fps. Если выключить его в Настройках — процесс не запускается, а его инструкции полностью убираются из контекста ИИ (`0` токенов).
- **Зачем здесь Sculta (`cad`)?** Это опциональный 3D/CAD-модуль для генерации, превью и экспорта параметрических моделей. Если ты пишешь код или запускаешь Рой, просто выбери профиль `code` или `swarm` — Sculta не займёт ни одного токена.

### Как Рой 2.0 работает с веб-чатами?

Обычные браузерные вкладки ChatGPT, Gemini и Claude сами по себе не работают как фоновые демоны. Рой 2.0 координирует их через общее состояние на сервере MCP:
1. Одно окно запускается как **Командир** (`leader`), остальные — как **Исполнители** или **Суб-агенты** (ждут в правом столбике, по умолчанию строго read-only).
2. Все участники видят общую **DAG-доску задач**, **блокировки файлов**, **доску решений** и **inbox**. После задачи агент вызывает read-only `swarm_read(action="wait")` (keep-alive возвращает компактный ответ `unchanged:true` ~25 токенов в простое).
3. Для полностью автоматических вкладок в репозитории есть **опциональный** userscript (`firefox_userscripts/ncodex-swarm-autopilot.user.js`, **выключен по умолчанию**), который подчиняется глобальным кнопкам «Автопилот», «Пауза» и «Завершить рой».

---

## Модель безопасности (`/mcp` и локальная панель)

Поскольку Ncodex даёт ИИ доступ к реальному ПК (а `.exe` пока не подписан платным сертификатом), по умолчанию всё работает по принципу *fail-closed*:

- **Авторизация на `/mcp`**: любой внешний запрос без секретного пути `/mcp/<token>` или заголовка `Authorization: Bearer <token>` сразу получает `401`. Токен сбрасывается в 1 клик в Настройках.
- **Жёсткие границы папок (ACL)**: каждый файловый инструмент проверяет канонический путь по спискам `roots` (чтение/запись), `readonly_paths` и `blocked_paths`. Всё, чего нет в списке, закрыто.
- **Политика команд терминала**: на **Windows** команды по умолчанию **выключены (`off`)**, пока ты сам их не включишь (выполняются внутри kill-on-close Job Objects). На **Linux** в режиме песочницы они работают внутри **`bubblewrap` (`bwrap`)**. Опция `confirm_delete` требует подтверждения перед удалением файлов.
- **Обратимость и стоп-кран**: перед каждой правкой сохраняется бэкап, удаления уходят в корзину Ncodex, `undo_change` / `undo_all` откатывают работу агента, а кнопка **⏸ Стоп / Пауза** мгновенно останавливает фоновые задачи и блокирует новые вызовы ИИ.
- **Изолированная панель и ноль телеметрии**: веб-панель слушает строго `127.0.0.1` (`ui_key`, cookie `HttpOnly; SameSite=Strict`, `Origin`, `X-Ncodex-UI`, строгий CSP) и **никогда** не пробрасывается через туннель. Никакой аналитики и скрытых запросов.

---

## Архитектура

```mermaid
flowchart LR
    AI["ИИ-клиент<br/>(ChatGPT / Claude / Gemini / Cursor)"] -- "HTTPS Streamable HTTP<br/>/mcp/&lt;token&gt; или Bearer" --> TUN["Исходящий туннель<br/>(ngrok / cloudflared / WSS relay)"]
    TUN -- "127.0.0.1:8765<br/>(проверка токена)" --> MCP["MCP-сервер Ncodex<br/>(Python 3.10+ stdlib)"]
    MCP --> ACL["ACL папок<br/>roots / readonly / blocked"]
    ACL --> TOOLS["Инструменты и Рой 2.0<br/>(bwrap / Job Objects / Undo)"]
    MCP -. "опц., только Win" .-> OV["Skydive Overlay 2.0<br/>(Rust, 291 КБ)"]
    UI["Браузер /<br/>ncodex-app.exe (WebView2)"] -- "127.0.0.1:8766<br/>(ui_key + CSP, без туннеля)" --> PANEL["Локальная панель<br/>(12 языков + SSE)"]
    PANEL <--> MCP
```

### Структура проекта

```text
ncodex/
├── app/                          # Ядро на Python 3.10+ stdlib и веб-панель
│   ├── ncodex.py                 # Точка входа (загрузка модулей)
│   ├── core/                     # Пути, конфиг, Job Objects, i18n, журнал/откат
│   ├── transport/                # /mcp Streamable HTTP и 5 режимов туннеля
│   ├── tools/                    # ACL-файлы, терминал, bwrap, batch_run
│   ├── ui_server/panel.py        # Локальная панель управления (127.0.0.1 + SSE)
│   ├── cli/commands.py           # CLI, systemd (Linux), launchd (macOS), трей
│   ├── ncodex_swarm.py           # Рой 2.0 (DAG-доска, замки, пул суб-агентов)
│   ├── ncodex_mcp_hub.py         # Мультиплексор внешних stdio MCP-плагинов
│   ├── ncodex_win.py             # Windows UIA / PostMessage / SendInput и OCR
│   ├── ncodex_overlay.py         # IPC-мост к нативному Rust-оверлею
│   ├── ncodex_tray.py            # Системный трей Windows на ctypes (12 языков)
│   ├── ncodex_sculta.py          # Опциональный 3D/CAD-модуль (профиль cad)
│   ├── screen/x11_screen.py      # Скрытый рабочий стол Linux (Xvfb + Tesseract)
│   ├── relay/                    # Stateless WSS relay (Render / Docker / VPS)
│   └── ui/                       # Ванильный JS/CSS UI + locales/*.json (12 языков)
├── desktop/                      # Оболочка Rust + WebView2 (ncodex-app.exe)
├── overlay/                      # Оверлей Rust 60–144 fps (ncodex-overlay.exe)
├── installer/                    # Скрипт Inno Setup 6 и ChineseSimplified.isl
├── packaging/winget/             # Проверенные манифесты winget (v2.2.0)
├── scripts/                      # Сборка Windows .exe и Unix .tar.gz
├── firefox_userscripts/          # Опциональный Swarm Autopilot и хелперы
├── docs/                         # Гайды (туннели, ИИ-клиенты, пресеты, Рой)
├── tests/                        # Unit, i18n, кроссплатформ, overlay и E2E-тесты
├── install.sh / uninstall.sh     # Установщики Linux и macOS
└── .github/workflows/            # CI (тесты + Clean-VM E2E на 3 ОС) и Release
```

---

## Когда нужен Ncodex, а когда хватит обычного stdio MCP

| Критерий | Обычный stdio MCP-сервер | Ncodex v2.2.0 |
|---|---|---|
| Облачные веб-чаты (**ChatGPT / Gemini / Notion AI**) | Нужны отдельный туннель и авторизация | Из коробки (5 режимов туннеля + auth gate) |
| Установка **без Python / Node** на Windows | Обычно требует `npx` / `uv` / `pip` | Единый `.exe` (`14.68 МБ`) с встроенным Python 3.12 |
| **Экономия токенов** при 30–40 инструментах | Полные схемы на каждом ходу | Профили (**−47…−70%**) + сжатие логов |
| **Рой между разными ИИ** (DAG, замки, ревью) | Нет | Встроенный Рой 2.0 + пул суб-агентов |
| Один простой локальный инструмент (напр. только SQLite) | **Проще взять его напрямую** | Избыточен, если не нужны туннели/UI/откат |

---

## Быстрый старт

### Windows 10 / 11 (рекомендуется)
1. Скачай **`Ncodex-Setup-2.2.0-x64.exe`** со страницы [Releases](../../releases/latest).
2. Пройди мастер (установка для текущего пользователя, без прав администратора, опционально: ярлык, автозапуск и `cloudflared`).
3. Нажми **Ссылка MCP** в сайдбаре и вставь адрес в свой ИИ-клиент.

### Linux и macOS
Скачай `ncodex-2.2.0-linux.tar.gz` или `ncodex-2.2.0-macos.tar.gz` из [Releases](../../releases/latest):

```bash
tar xzf ncodex-2.2.0-linux.tar.gz   # или macos
cd ncodex-2.2.0-linux
chmod +x install.sh uninstall.sh
./install.sh --enable
```

Поддерживаются `pacman`, `apt`, `dnf`, `zypper` и `brew`; автозапуск через `systemd --user` (Linux) и `launchd` (macOS). Флаги: `--yes`, `--lang ru|en|...`, `--with-screen` (Linux Xvfb + Tesseract), `--no-setup`, `--dry-run`.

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

**Windows (манифесты winget):** готовые манифесты лежат в [packaging/winget/](packaging/winget/) и прошли `winget validate`.

> **Подпись `.exe` и SmartScreen:** `Ncodex-Setup-2.2.0-x64.exe` пока без сертификата Authenticode (подготовка к бесплатному open-source подписанию через SignPath Foundation описана в [Code Signing Policy](docs/CODE_SIGNING_POLICY.md)). Проверяй целостность через `SHA256SUMS.txt`. В скрипте [build_windows_installer.ps1](scripts/build_windows_installer.ps1) также встроен флаг `-SignCertThumbprint`.

### Из исходников
```bash
git clone https://github.com/GhosTnever-lkm/ncodex.git
cd ncodex
python app/ncodex.py gui
```

---

## Скриншоты

| Палитра команд (`Ctrl+K`) | Офлайн Sculta 3D Studio (`.stl` / `.obj` / `.glb`) |
|---|---|
| ![Палитра команд](docs/images/cmdk-palette.png) | ![Sculta 3D Studio](docs/images/sculta-3d.png) |

| Пресеты дизайна (`Antigravity` / `Codex` / `Claude`) и 12 языков | Skydive Overlay 2.0 (Windows) |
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

Наружу через туннель идёт **только** `/mcp` (веб-панель всегда остаётся на `127.0.0.1`). Подробные пошаговые гайды — в [docs/TUNNELS.md](docs/TUNNELS.md).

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

| Метрика | Значение |
|---|---|
| `detect_proxies()` холодный параллельный скан | **164.5 мс** |
| `detect_proxies()` из кэша | **0.005 мс** |
| `run_sync("echo bench-ok")` полный прогон | **563.0 мс** *(было ~11.4 с до кэша)* |
| Нативная оболочка (`ncodex-app.exe`) | **600 КБ** (614 400 Б) |
| Нативный Skydive Overlay (`ncodex-overlay.exe`) | **291 КБ** (297 984 Б) |
| Единый установщик (`Ncodex-Setup-2.2.0-x64.exe`) | **14.68 МБ** *(внутри Python 3.12.9 + оба Rust-бинарника + 12 языков)* |

---

## Локализация (12 языков)

Все 12 словарей лежат в `app/ui/locales/*.json` (по 554 ключа, автотест `tests/test_i18n.py` проверяет 100% совпадение ключей и `{placeholder}`, отсутствие пустых строк и UTF-8 без BOM) и переключаются на лету в панели, трее Windows и установщике:

`English` · `Русский` · `Українська` · `Deutsch` · `Français` · `Español` · `Português (BR)` · `Polski` · `Türkçe` · `简体中文` · `日本語` · `한국어` (+ `Авто`).

---

## Документация

- [Гайд по туннелям](docs/TUNNELS.md) — `cloudflared`, `ngrok`, свой `relay` (Render/Docker/VPS), именованный Cloudflare Tunnel, локальный режим.
- [Подключение ИИ-клиентов](docs/AI_CLIENTS.md) — ChatGPT, Claude / Claude Code, Gemini, Notion AI, Cursor, Windsurf и Swarm Autopilot.
- [Настройки и рекомендуемые пресеты](docs/SETTINGS.md) — готовые наборы для кода, Роя, десктопа, 3D/CAD, безопасности и минимума ОЗУ.
- [Рой 2.0](docs/SWARM.md) — Командир, Исполнители, пул суб-агентов, DAG-задачи, замки и доска решений.
- [Кроссплатформенность](docs/CROSS_PLATFORM.md) — матрица возможностей Windows / Linux / macOS.
- [Архитектура и безопасность](docs/ARCHITECTURE.md) — модули, границы доступа, защита панели и IPC.

## Проверки и CI

На каждый push запускаются **7 проверок** в [GitHub Actions](https://github.com/GhosTnever-lkm/ncodex/actions/workflows/ci.yml), включая **Clean-VM E2E** (установка → живой MCP/Swarm HTTP-прогон → удаление) на `windows-latest`, `ubuntu-latest` и `macos-latest`.

```bash
python -m unittest tests/test_i18n.py tests/test_cross_platform.py tests/test_ncodex_upgrades.py -v
python tests/test_e2e_live.py
node --check app/ui/i18n.js app/ui/icons.js app/ui/core.js app/ui/settings.js app/ui/swarm.js app/ui/web3d.js app/ui/cmdk.js app/ui/sculta3d.js
bash -n install.sh uninstall.sh
```

---

## Автор и лицензия

Независимый open-source проект от [@GhosTnever-lkm](https://github.com/GhosTnever-lkm), созданный с небольшой помощью ИИ.
Лицензия: [MIT](LICENSE). Безопасность: [SECURITY.md](SECURITY.md). Участие в разработке: [CONTRIBUTING.md](CONTRIBUTING.md).
