# Changelog

All notable changes to Ncodex are documented here.

## [2.0.0] - 2026-12-20

### Added
- **Single-file Windows installer** (`Ncodex-Setup-2.0.0-x64.exe`) via Inno Setup 6 with bundled portable Python 3.12 embeddable, `ncodex-app.exe`, `ncodex-overlay.exe`, multi-language wizard, optional autostart, and clean uninstaller.
- **12-language localization (`i18n`)**: `en`, `ru`, `uk`, `de`, `fr`, `es`, `pt-BR`, `pl`, `tr`, `zh-CN`, `ja`, `ko` plus `auto` OS detection across Web UI, Settings, System Tray, and Windows installer.
- **Cross-platform macOS & Linux packaging**: `install.sh` and `uninstall.sh` with `pacman`/`apt`/`dnf`/`zypper`/`brew` detection, `systemd --user` on Linux, `launchd` (`LaunchAgents`) on macOS, and `.tar.gz` release archives.
- **Swarm 2.0 Command Center**: `subagent` role & docked pool, full-width active bottom lane, obstacle-avoiding rounded tether router, compact 1-line legend, DAG tasks (`depends_on`, `check_cmd`, `review`/`reject`), file locks, decision board, and autopilot support.
- **Skydive Overlay 2.0 (Windows)**: native Rust 60–144 fps click-through engine (`ncodex-overlay.exe`), ref-counted sticky sessions, dual-cursor support, Per-Monitor V2 DPI, DWM bounds, 3-tier Windows input, in-memory WinRT OCR, and zero-context toggle-off.
- **Native Windows Desktop Shell**: lightweight Rust/WebView2 `ncodex-app.exe` with single-instance focus, tray hibernation (~2–11 MB idle RAM), and clean minimize/close/reopen behavior.
- **MCP Tool Profiles**: switchable `all`, `code`, `swarm`, `desktop`, and `cad` profiles cutting per-turn tool schema overhead by up to ~68%.
- **Documentation & CI**: bilingual README (`EN` + `RU`), guides for all 5 tunnel modes, AI clients, recommended settings, Swarm, cross-platform matrix, architecture, and GitHub Actions CI/Release workflows.

### Fixed
- Eliminated ~10.4s per-command delay via parallel cached `detect_proxies()`.
- Fixed `NameError: name 'ROOTS' is not defined` under Swarm file locks (`WS.roots`).
- Fixed pause button calling non-existent `j.kill()` instead of `j.stop()`.
- Prevented stderr pipe deadlocks and blind mutating retries in `mcp_hub` and `sculta`.
- Synchronized portable `STATE_DIR` paths for `win_block.txt` and `command_history.jsonl`.
- Removed hardcoded absolute paths from desktop fallback, tests, and CLI shim.
