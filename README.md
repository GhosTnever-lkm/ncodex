<div align="center">

# Ncodex v2.2.0

**Give ChatGPT, Claude, Gemini, Notion AI, or Cursor safe, token-efficient access to your PC over MCP — with a multi-model Swarm v3 Command Center, built-in tunnels, and a 14.68 MB Windows installer that needs no pre-installed Python or Node.**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-2.2.0-34d399.svg)](CHANGELOG.md)
[![CI](https://img.shields.io/github/actions/workflow/status/GhosTnever-lkm/ncodex/ci.yml?label=CI)](https://github.com/GhosTnever-lkm/ncodex/actions/workflows/ci.yml)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Linux%20%7C%20macOS-6366f1.svg)](docs/CROSS_PLATFORM.md)
[![Python](https://img.shields.io/badge/python-3.10%2B%20stdlib-38bdf8.svg)](docs/ARCHITECTURE.md)

[English](README.md) · [Русский](README.ru.md) · [Tunnels](docs/TUNNELS.md) · [AI Clients](docs/AI_CLIENTS.md) · [Settings](docs/SETTINGS.md) · [Swarm](docs/SWARM.md) · [Architecture](docs/ARCHITECTURE.md)

![Ncodex Swarm 2.0 & 3D Web live demo](docs/images/ncodex-demo.gif)

</div>

---

## Why Ncodex?

- **Works with any cloud or local AI client**: Exposes a single Streamable HTTP `/mcp` endpoint with 5 built-in tunnel options (`cloudflared`, `ngrok`, custom WSS `relay`, named Cloudflare Tunnel, or local-only).
- **Up to 70% fewer tokens per turn**: Switchable MCP tool profiles (`code`, `swarm`, `desktop`, `cad`, `all`) plus automatic build/test log compaction keep prompts fast and cheap.
- **Multi-model Swarm 2.0**: Coordinate ChatGPT, Gemini, and Claude together on one shared DAG task board with file locks, code review states, and a docked read-only sub-agent pool.
- **Zero-dependency core & minimalist native UI**: Pure **Python 3.10+ stdlib** backend (0 `pip` packages) with switchable **Antigravity / Codex / Claude** presets, monochrome SVG icons, a `Ctrl+K` Command Palette, and an offline **Sculta 3D Studio** viewer (`.stl` / `.obj` / `.glb`). On Windows, a single `14.68 MB` `.exe` bundles portable Python 3.12.9, a `600 KB` Rust/WebView2 desktop app (DWM theme sync), and an optional `291 KB` Rust visual overlay.

---

## What Can AI Do With Ncodex?

Each profile exposes only the tools you need for that workflow — keeping unrelated modules out of AI context (`0` extra tokens):

| Profile | Tools | Est. Tokens / Turn | What's Included |
|---|---:|---:|---|
| **`code`** | 21 | 2,177 (**−63%**) | Files (`read_file`, `edit_file`, `apply_patch`, `file_outline`, `search_text`, `find_files`), change history & undo (`undo_change`, `undo_all`), shell (`run_command`, `job_output`, `job_kill`), parallel & sequential `batch_run`. |
| **`swarm`** | 24 | 3,141 (**−47%**) | Everything in `code` + Swarm v3 (`swarm`, `swarm_read`: `rename`, `goal_ver` dedup, multi-recipient chat, filters, `.md` export) and external stdio plugin hub (`mcp_hub`). |
| **`desktop`** | 18 | 2,805 (**−53%**) | Window inspection & input (`win_look`, `win_act`), hidden agent desktop (`screen_open`, `screen_look`, `screen_act`), optional visual overlay, and `mcp_hub`. |
| **`cad`** | 13 | 1,815 (**−70%**) | Files, shell, `mcp_hub`, and **Sculta 3D/CAD v2** (1-shot `eval` with session history, multi-camera renders, lint, GLB/STEP/STL/SVG export). |
| **`all`** | 40 | 5,961 (0%) | Full toolset (including Windows system/software/network managers and opt-in AI email helper). |

- **What is Skydive Overlay 2.0?** An optional Windows-only `291 KB` Rust click-through layer that renders a separate neon AI cursor, active button highlights, arrows, and a `2×Esc` / `Pause/Break` emergency stop at 60–144 fps. Turn it off in Settings to unload the process and drop its docs/params from AI context (`0` extra tokens).
- **What is Sculta (`cad` profile)?** An optional 3D/CAD helper for building, previewing, linting, and exporting parametric models. If you only code or run swarms, switch to `code` or `swarm` and Sculta stays completely out of context.

### How Does Swarm 2.0 Work With Web Chats?

Browser-based AI chats (ChatGPT, Gemini, Claude) do not run as independent background daemons on their own. Swarm 2.0 coordinates them cleanly through MCP state:
1. You open one window as **Commander** (`leader`) and additional windows as **Workers** (or read-only **Sub-agents** docked in the right rail).
2. All agents share one server-side **DAG task board**, **file lock table**, **decision log**, and **message inbox**. After each task, agents call read-only `swarm_read(action="wait")` (keep-alive loop returning a tiny ~25-token `unchanged:true` delta when idle).
3. For hands-free web chat tabs, the repository includes an **optional opt-in** userscript (`firefox_userscripts/ncodex-swarm-autopilot.user.js`, **OFF by default**) that resumes waiting tabs while obeying the panel's global Autopilot / Pause / End Swarm switches.

---

## Security Model (`/mcp` & Local Control)

Because Ncodex connects an AI client to a real computer (and the Windows `.exe` is currently unsigned), everything fails closed by default:

- **Authenticated `/mcp` endpoint**: External requests are rejected (`401`) unless they present the secret URL path `/mcp/<token>` or `Authorization: Bearer <token>`. Rotate the token in one click in Settings to immediately revoke old links.
- **Strict workspace ACL**: Every file tool resolves canonical paths against your allowed `roots` (read/write), `readonly_paths`, and `blocked_paths`. Anything outside the list is denied.
- **Safe command policy**: On **Windows**, terminal commands default to **`off`** until you explicitly enable them (and execute inside kill-on-close Job Objects). On **Linux**, commands run inside **`bubblewrap` (`bwrap`)** when sandbox mode is enabled. Optional `confirm_delete` requires confirmation before `delete_path`.
- **Reversible work & kill switch**: Every file edit saves a backup, deletions go to Ncodex's trash, `undo_change` / `undo_all` roll back agent actions, and **⏸ Stop / Pause** immediately terminates active background jobs and blocks further AI calls.
- **Local-only panel & zero telemetry**: The Web UI listens strictly on `127.0.0.1` (`ui_key` + `HttpOnly; SameSite=Strict` cookie + `Origin` + `X-Ncodex-UI` + strict CSP) and is **never** exposed through any tunnel. No analytics or hidden outbound requests.

---

## Architecture

```mermaid
flowchart LR
    AI["AI Client<br/>(ChatGPT / Claude / Gemini / Cursor)"] -- "HTTPS Streamable HTTP<br/>/mcp/&lt;token&gt; or Bearer" --> TUN["Outbound Tunnel<br/>(ngrok / cloudflared / WSS relay)"]
    TUN -- "127.0.0.1:8765<br/>(auth enforced)" --> MCP["Ncodex MCP Server<br/>(Python 3.10+ stdlib)"]
    MCP --> ACL["Workspace ACL<br/>roots / readonly / blocked"]
    ACL --> TOOLS["Tools &amp; Swarm 2.0<br/>(bwrap / Job Objects / Undo)"]
    MCP -. "optional, Win only" .-> OV["Skydive Overlay 2.0<br/>(Rust, 291 KB)"]
    UI["Your Browser /<br/>ncodex-app.exe (WebView2)"] -- "127.0.0.1:8766<br/>(ui_key + CSP, never tunneled)" --> PANEL["Local Control Panel<br/>(12 languages + SSE)"]
    PANEL <--> MCP
```

### Project Structure

```text
ncodex/
├── app/                          # Python 3.10+ stdlib backend & Web UI
│   ├── ncodex.py                 # Entrypoint loading core modules
│   ├── core/                     # Paths, config, Job Objects, i18n, journal/undo
│   ├── transport/                # /mcp Streamable HTTP server & 5 tunnel modes
│   ├── tools/                    # ACL-enforced file ops, shell, bwrap, batch_run
│   ├── ui_server/panel.py        # Localhost-only control panel (127.0.0.1 + SSE)
│   ├── cli/commands.py           # CLI, systemd (Linux), launchd (macOS), tray hook
│   ├── ncodex_swarm.py           # Swarm 2.0 (DAG board, locks, sub-agent pool)
│   ├── ncodex_mcp_hub.py         # External stdio MCP plugin multiplexer
│   ├── ncodex_win.py             # Windows UIA / PostMessage / SendInput & OCR
│   ├── ncodex_overlay.py         # Thin IPC bridge to native Rust overlay
│   ├── ncodex_tray.py            # Pure-ctypes Windows System Tray (12 languages)
│   ├── ncodex_sculta.py          # Optional 3D/CAD helper (cad profile)
│   ├── screen/x11_screen.py      # Hidden Linux X11 desktop (Xvfb + Tesseract)
│   ├── relay/                    # Stateless WSS relay (Render / Docker / VPS)
│   └── ui/                       # Vanilla JS/CSS UI + locales/*.json (12 langs)
├── desktop/                      # Rust + WebView2 desktop shell (ncodex-app.exe)
├── overlay/                      # Rust 60–144 fps overlay (ncodex-overlay.exe)
├── installer/                    # Inno Setup 6 script + Simplified Chinese .isl
├── packaging/winget/             # Validated winget manifests (v2.2.0)
├── scripts/                      # Windows .exe & Unix .tar.gz build scripts
├── firefox_userscripts/          # Optional Swarm Autopilot & browser helpers
├── docs/                         # Guides (tunnels, AI clients, settings, swarm)
├── tests/                        # Unit, i18n, cross-platform, overlay & E2E tests
├── install.sh / uninstall.sh     # Linux & macOS installers
└── .github/workflows/            # CI (3-OS tests + Clean-VM E2E) & Release
```

---

## When Ncodex Makes Sense vs Standard stdio MCP

| Scenario | Standard stdio MCP server | Ncodex v2.2.0 |
|---|---|---|
| Connecting **cloud web chats** (ChatGPT / Gemini / Notion AI) | Usually needs separate tunnel + auth proxy | Built-in (5 tunnel modes + auth gate) |
| **No Python/Node** installed on target Windows PC | Often requires `npx` / `uv` / `pip` | Single `14.68 MB` `.exe` with embedded Python 3.12 |
| **Token budget** across 30–40 tools | Sends full schemas every turn | Profiles cut schema tokens by **47–70%** + log compaction |
| **Multi-model coordination** (DAG, locks, reviews) | Not included | Built-in Swarm 2.0 + Sub-agent pool |
| Single minimal local tool (e.g. only SQLite in Claude Desktop) | **Simpler — use that directly** | Overkill unless you want remote/UI/undo |

---

## Quick Start

### Windows 10 / 11 (Recommended)
1. Download **`Ncodex-Setup-2.2.0-x64.exe`** from [Releases](../../releases/latest).
2. Run the wizard (per-user install, no admin required, optional shortcut/autostart/`cloudflared`).
3. Click **MCP Link** in the sidebar and paste the URL into your AI client.

### Linux & macOS
Download `ncodex-2.2.0-linux.tar.gz` or `ncodex-2.2.0-macos.tar.gz` from [Releases](../../releases/latest):

```bash
tar xzf ncodex-2.2.0-linux.tar.gz   # or macos
cd ncodex-2.2.0-linux
chmod +x install.sh uninstall.sh
./install.sh --enable
```

Supports `pacman`, `apt`, `dnf`, `zypper`, and `brew`, with `systemd --user` on Linux and `launchd` on macOS. Flags: `--yes`, `--lang en|ru|...`, `--with-screen` (Linux Xvfb + Tesseract), `--no-setup`, `--dry-run`.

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

**Windows (winget manifests):** ready-to-submit manifests live in [packaging/winget/](packaging/winget/) and pass `winget validate`.

> **SmartScreen / Code Signing note:** `Ncodex-Setup-2.2.0-x64.exe` is currently unsigned (Authenticode certificates require paid OV/EV verification or free OSS approval via SignPath Foundation — see [Code Signing Policy](docs/CODE_SIGNING_POLICY.md)). Verify integrity via `SHA256SUMS.txt`. Maintainers can also sign locally with `scripts/build_windows_installer.ps1 -SignCertThumbprint <THUMBPRINT>`.

### From Source
```bash
git clone https://github.com/GhosTnever-lkm/ncodex.git
cd ncodex
python app/ncodex.py gui
```

---

## Screenshots

| Command Palette (`Ctrl+K`) | Offline Sculta 3D Studio (`.stl` / `.obj` / `.glb`) |
|---|---|
| ![Command Palette](docs/images/cmdk-palette.png) | ![Sculta 3D Studio](docs/images/sculta-3d.png) |

| Design Presets (`Antigravity` / `Codex` / `Claude`) & 12 Languages | Skydive Overlay 2.0 (Windows) |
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

Only `/mcp` is ever exposed through a tunnel (never the local Web UI). See [docs/TUNNELS.md](docs/TUNNELS.md) for step-by-step guides.

| Mode | Account | Permanent URL | Proxy / VPN Friendly |
|---|---|---|---|
| `cloudflared` (Quick Tunnel) | No | Changes on restart | TUN or direct CF rule |
| `ngrok` | Free account | **Yes** | **Yes** (HTTP / SOCKS5) |
| `relay` (Self-hosted Render / Docker / VPS) | Free host / VPS | **Yes** | **Yes** (outbound WSS) |
| `cloudflared-token` (Named Tunnel) | Cloudflare + domain | **Yes** | TUN or direct CF rule |
| `none` (Local only) | No | `http://127.0.0.1:8765` | Local clients only |

---

## Measured Benchmarks & Footprint

Measured directly on Windows 11 (Python 3.12, Rust 1.100 MSVC release):

| Metric | Measured Value |
|---|---|
| `detect_proxies()` cold scan (parallel) | **164.5 ms** |
| `detect_proxies()` warm cache hit | **0.005 ms** |
| `run_sync("echo bench-ok")` end-to-end | **563.0 ms** *(was ~11.4 s before parallel cache)* |
| Native desktop shell (`ncodex-app.exe`) | **600 KB** (614,400 B) |
| Native Skydive Overlay (`ncodex-overlay.exe`) | **291 KB** (297,984 B) |
| Single-file Windows installer (`Ncodex-Setup-2.2.0-x64.exe`) | **14.68 MB** *(incl. Python 3.12.9 + both Rust exes + 12 langs)* |

---

## Localization (12 Languages)

All 12 locales live in `app/ui/locales/*.json` (554 keys each, verified automatically by `tests/test_i18n.py` for 100% key and `{placeholder}` parity, zero empty strings, UTF-8 without BOM) and switch live across Web UI, Settings, Windows System Tray, and installer:

`English` · `Русский` · `Українська` · `Deutsch` · `Français` · `Español` · `Português (BR)` · `Polski` · `Türkçe` · `简体中文` · `日本語` · `한국어` (+ `Auto`).

> Translations are structurally verified by CI; native-speaker PRs improving phrasing are welcome!

---

## Documentation

- [Tunnel Setup Guide](docs/TUNNELS.md) — `cloudflared`, `ngrok`, custom `relay` (Render/Docker/VPS), named Cloudflare Tunnel, local-only.
- [Connecting AI Clients](docs/AI_CLIENTS.md) — ChatGPT, Claude / Claude Code, Gemini, Notion AI, Cursor, Windsurf, Swarm Autopilot userscript.
- [Settings & Recommended Presets](docs/SETTINGS.md) — tuned presets for Coding, Swarm, Desktop, 3D/CAD, Security, and Low RAM.
- [Swarm 2.0 Guide](docs/SWARM.md) — Commander, Workers, Sub-agent pool, DAG tasks, file locks, decision board.
- [Cross-Platform Matrix](docs/CROSS_PLATFORM.md) — exact feature parity & paths across Windows, Linux, and macOS.
- [Architecture & Security](docs/ARCHITECTURE.md) — module map, ACL boundaries, subprocess safety, Rust IPC.

## Verification & CI

Every push runs **7 jobs** in [GitHub Actions](https://github.com/GhosTnever-lkm/ncodex/actions/workflows/ci.yml), including **Clean-VM E2E** install → live MCP/Swarm HTTP check → uninstall on `windows-latest`, `ubuntu-latest`, and `macos-latest`.

```bash
python -m unittest tests/test_i18n.py tests/test_cross_platform.py tests/test_ncodex_upgrades.py -v
python tests/test_e2e_live.py
node --check app/ui/i18n.js app/ui/icons.js app/ui/core.js app/ui/settings.js app/ui/swarm.js app/ui/web3d.js app/ui/cmdk.js app/ui/sculta3d.js
bash -n install.sh uninstall.sh
```

---

## Author & License

Created by [@GhosTnever-lkm](https://github.com/GhosTnever-lkm) as an independent open-source project, built with light AI assistance.
Released under the [MIT License](LICENSE). See [SECURITY.md](SECURITY.md) for vulnerability reporting and [CONTRIBUTING.md](CONTRIBUTING.md) for PR guidelines.
