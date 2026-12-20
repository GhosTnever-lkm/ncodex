<div align="center">

# Ncodex v2.0.0

**Connect any AI client (ChatGPT, Claude, Gemini, Notion AI, Cursor) directly to your computer over MCP — with a 12-language control panel, multi-agent Swarm Command Center, token-saving tool profiles, and native Windows desktop & overlay apps.**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-2.0.0-34d399.svg)](CHANGELOG.md)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Linux%20%7C%20macOS-6366f1.svg)](docs/CROSS_PLATFORM.md)
[![Languages](https://img.shields.io/badge/i18n-12%20languages-f59e0b.svg)](#12-languages)
[![Python](https://img.shields.io/badge/python-3.10%2B%20stdlib-38bdf8.svg)](docs/ARCHITECTURE.md)

[English](README.md) · [Русский](README.ru.md) · [Tunnels](docs/TUNNELS.md) · [AI Clients](docs/AI_CLIENTS.md) · [Settings](docs/SETTINGS.md) · [Swarm](docs/SWARM.md) · [Architecture](docs/ARCHITECTURE.md)

![Ncodex Swarm 2.0 & 3D Web live demo](docs/images/ncodex-demo.gif)

</div>

---

## Why Ncodex?

- **Zero Python dependencies**: The entire core MCP bridge, Web UI server, Swarm coordinator, and tray icon run purely on the **Python 3.10+ standard library**.
- **One-click Windows installer (`13.31 MB`)**: `Ncodex-Setup-2.0.0-x64.exe` bundles portable Python 3.12.9, the native Rust/WebView2 desktop app (`ncodex-app.exe`), and the native Rust 60–144 fps click-through Skydive Overlay (`ncodex-overlay.exe`) — no admin rights, no pre-installed Python needed.
- **Linux & macOS ready**: `install.sh` / `uninstall.sh` with automatic package manager detection (`pacman`, `apt`, `dnf`, `zypper`, `brew`), `systemd --user` on Linux, and `launchd` on macOS.
- **Swarm 2.0 Command Center**: Coordinate multiple AI models together (Commander + Workers + docked read-only Sub-agent pool) with DAG tasks, automated `check_cmd` verification, file locks, decision board, full-width active sub-agent lane, and obstacle-avoiding rounded tether routing.
- **Up to 70% fewer tokens per turn**: Switchable MCP tool profiles (`all`, `code`, `swarm`, `desktop`, `cad`) trim tool schema overhead immediately.
- **12 UI languages**: Instant switching in Settings and Windows System Tray — zero page reload needed.
- **Private & local-first**: The panel binds strictly to `127.0.0.1` (`ui_key`, `SameSite=Strict` cookie, CSP, Origin check) and is never exposed through your tunnel. Zero telemetry.

---

## Quick Start

### Windows 10 / 11 (Recommended)
1. Download **`Ncodex-Setup-2.0.0-x64.exe`** from [Releases](../../releases/latest).
2. Run the wizard (12 languages supported, per-user install, optional desktop shortcut, optional autostart, optional `cloudflared`).
3. Click **MCP Link** in the sidebar and paste the URL into ChatGPT / Claude / Gemini / Notion AI / Cursor.

### Linux & macOS
Download `ncodex-2.0.0-linux.tar.gz` or `ncodex-2.0.0-macos.tar.gz` from [Releases](../../releases/latest) (or clone this repo):

```bash
tar xzf ncodex-2.0.0-linux.tar.gz   # or macos
cd ncodex-2.0.0-linux
chmod +x install.sh uninstall.sh
./install.sh --enable
```

Optional flags: `--yes`, `--lang en|ru|...`, `--with-screen` (Linux Xvfb + Tesseract), `--no-setup`, `--dry-run`.

### Package Managers (Scoop / Homebrew / winget)

**Windows (Scoop):**
```powershell
scoop bucket add ghostnever https://github.com/GhosTnever-lkm/scoop-bucket
scoop install ncodex
```

**macOS & Linux (Homebrew):**
```bash
brew tap GhosTnever-lkm/tap
brew install ncodex
```

**Windows (winget manifests):** ready-to-submit manifests live in [packaging/winget/](packaging/winget/) and are validated with `winget validate`.

> **SmartScreen / Code Signing note:** `Ncodex-Setup-2.0.0-x64.exe` is currently unsigned (Authenticode certificates require paid OV/EV verification or free OSS approval via SignPath). You can verify its exact checksum against `SHA256SUMS.txt`. Maintainers can sign builds automatically with `scripts/build_windows_installer.ps1 -SignCertThumbprint <THUMBPRINT>`.

### From Source
```bash
git clone https://github.com/GhosTnever-lkm/ncodex.git
cd ncodex
python app/ncodex.py gui
```

---

## Screenshots

| Settings & 12-Language Selector | Skydive Overlay 2.0 (Windows) |
|---|---|
| ![Settings](docs/images/settings-connect.png) | ![Skydive Overlay Settings](docs/images/settings-overlay.png) |

| 3D Tool & Plugin Web | Activity Feed & Inspector Drawer |
|---|---|
| ![3D Web](docs/images/web3d.png) | ![Activity](docs/images/activity.png) |

| Russian Localization | Japanese (CJK) Localization |
|---|---|
| ![Swarm RU](docs/images/swarm-ru.png) | ![Swarm JA](docs/images/i18n-ja.png) |

---

## Tunnel Modes

Ncodex opens an **outbound** tunnel to expose only `/mcp` (never the control panel). See [docs/TUNNELS.md](docs/TUNNELS.md) for step-by-step setup guides.

| Mode | Account | Permanent URL | Proxy / VPN Friendly |
|---|---|---|---|
| `cloudflared` (Quick Tunnel) | No | Changes on restart | TUN or direct CF rule |
| `ngrok` | Free account | **Yes** | **Yes** (HTTP / SOCKS5) |
| `relay` (Self-hosted Render / Docker / VPS) | Free host / VPS | **Yes** | **Yes** (outbound WSS) |
| `cloudflared-token` (Named Tunnel) | Cloudflare + domain | **Yes** | TUN or direct CF rule |
| `none` (Local only) | No | `http://127.0.0.1:8765` | Local clients only |

---

## Measured Benchmarks & Token Savings

Measured directly on Windows 11 (Python 3.12, Rust 1.100 MSVC release) using the scripts in this repo:

### MCP Tool Profiles (`tools/list` schema estimate)

| Profile | Tools | Est. Tokens / Turn | Savings vs `all` |
|---|---:|---:|---:|
| `all` | 40 | 5,961 | 0% |
| `swarm` | 24 | 3,141 | **47%** |
| `desktop` | 18 | 2,805 | **53%** |
| `code` | 21 | 2,177 | **63%** |
| `cad` | 13 | 1,815 | **70%** |

### Runtime Speed & Footprint

| Metric | Measured Value |
|---|---|
| `detect_proxies()` cold scan (parallel) | **164.5 ms** |
| `detect_proxies()` warm cache hit | **0.005 ms** |
| `run_sync("echo bench-ok")` end-to-end | **563.0 ms** *(was ~11.4 s before parallel cache)* |
| Native desktop shell (`ncodex-app.exe`) | **594 KB** (608,256 B) |
| Native Skydive Overlay (`ncodex-overlay.exe`) | **291 KB** (297,984 B) |
| Single-file Windows installer (`Ncodex-Setup-2.0.0-x64.exe`) | **13.31 MB** *(incl. Python 3.12.9 + both Rust exes + 12 langs)* |

---

## 12 Languages

All 12 locales live in `app/ui/locales/*.json` (488 keys each, validated automatically by `tests/test_i18n.py` for 100% key and `{placeholder}` parity, zero empty strings, UTF-8 without BOM):

`English` · `Русский` · `Українська` · `Deutsch` · `Français` · `Español` · `Português (BR)` · `Polski` · `Türkçe` · `简体中文` · `日本語` · `한국어` (+ `Auto (System)`).

> Translations are verified structurally by CI; native-speaker PRs improving phrasing are always welcome!

---

## Documentation

- [Tunnel Setup Guide](docs/TUNNELS.md) — `cloudflared`, `ngrok`, custom `relay` (Render/Docker/VPS), named Cloudflare Tunnel, local-only.
- [Connecting AI Clients](docs/AI_CLIENTS.md) — ChatGPT, Claude / Claude Code, Gemini, Notion AI, Cursor, Windsurf, Swarm Autopilot userscript.
- [Settings & Recommended Presets](docs/SETTINGS.md) — tuned presets for Coding, Swarm, Desktop, 3D/CAD, Security, and Low RAM.
- [Swarm 2.0 Guide](docs/SWARM.md) — Commander, Workers, Sub-agent pool, DAG tasks, file locks, decision board.
- [Cross-Platform Matrix](docs/CROSS_PLATFORM.md) — exact feature parity & paths across Windows, Linux, and macOS.
- [Architecture & Security](docs/ARCHITECTURE.md) — module map, ACL boundaries, subprocess safety, Rust IPC.

## Verification & Tests

```bash
python -m unittest tests/test_i18n.py tests/test_cross_platform.py tests/test_ncodex_upgrades.py -v
node --check app/ui/i18n.js app/ui/core.js app/ui/settings.js app/ui/swarm.js app/ui/web3d.js
bash -n install.sh uninstall.sh
```

Building the Windows installer locally (requires Rust MSVC + Inno Setup 6):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_windows_installer.ps1
```

Building Linux & macOS release archives:

```bash
python scripts/build_unix_tarball.py linux macos
```

---

## Author & License

Created by [@GhosTnever-lkm](https://github.com/GhosTnever-lkm) as an independent open-source project, built with light AI assistance.
Released under the [MIT License](LICENSE). See [SECURITY.md](SECURITY.md) for vulnerability reporting and [CONTRIBUTING.md](CONTRIBUTING.md) for PR guidelines.
