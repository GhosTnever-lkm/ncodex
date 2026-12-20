# Architecture Overview

Ncodex is intentionally lightweight: the entire core bridge is **Python 3.10+ standard library only** (zero `pip` dependencies required), paired on Windows with two tiny native Rust binaries for ultra-low RAM desktop UI and 60–144 fps overlay rendering.

```mermaid
flowchart LR
    AI["AI Clients<br/>(ChatGPT / Claude / Gemini / Notion)"] -- "HTTPS / Streamable HTTP" --> T["Tunnel<br/>(ngrok / cloudflared / relay)"]
    T -- "localhost:8765" --> MCP["Ncodex MCP Server<br/>(Python stdlib)"]
    MCP --> ACL["Workspace ACL &<br/>Job Object / bwrap"]
    MCP --> SW["Swarm 2.0<br/>Coordinator"]
    MCP --> HUB["MCP Hub<br/>(external stdio plugins)"]
    MCP --> OV["Skydive Overlay 2.0<br/>(Rust, Windows only)"]
    UI["Web UI (12 languages)<br/>localhost:8766 + SSE"] <--> MCP
    WIN["ncodex-app.exe<br/>(Rust + WebView2)"] --> UI
```

## Module Layout

- `app/ncodex.py` — bootstrap entrypoint loading modular core components into a unified runtime.
- `app/core/platform_config.py` — OS primitives (`IS_WIN`, `IS_MAC`), portable paths, `default_config()`, Job Objects, `APP_FILES`.
- `app/core/i18n.py` — shared 12-language loader reading `app/ui/locales/*.json` (used by both Web UI and Windows System Tray).
- `app/core/journal.py` — event bus, change backups, undo engine, and rotated logs.
- `app/tools/files.py` — ACL-enforced file read/search/edit/patch/outline/undo tools.
- `app/tools/shell.py` — command runner (`bwrap` on Linux, Job Objects on Windows), background jobs, log compaction, parallel `batch_run`.
- `app/transport/network_mcp.py` — Streamable HTTP MCP endpoint, bearer/secret-URL auth, tool profile filtering.
- `app/transport/tunnels.py` — `cloudflared`, `cloudflared-token`, `ngrok`, custom WebSocket `relay`, proxy auto-detection with caching, OS notifications.
- `app/ui_server/panel.py` — localhost-only control panel HTTP + SSE server (`ui_key`, cookie, `Origin`, `X-Ncodex-UI`, strict CSP).
- `app/cli/commands.py` — CLI (`gui`, `run`, `setup`, `info`, `enable`, `disable`, `restart`, `status`, `logs`, `doctor`, `uninstall`), `systemd` & `launchd` integration, Windows tray wiring.
- `app/ncodex_swarm.py` — Swarm 2.0 state machine, DAG task board, sub-agent pool, locks, decision board, archive rotation.
- `app/ncodex_mcp_hub.py` — background-drained stdio MCP plugin multiplexer with `isError` preservation and token format warnings.
- `app/ncodex_overlay.py` & `overlay/src/main.rs` — zero-GIL native Rust click-through Skydive Overlay 2.0 (Windows).
- `app/ncodex_tray.py` — pure `ctypes` native Windows System Tray icon (<2 MB RAM, 12 languages, `TaskbarCreated` recovery).
- `desktop/src/main.rs` — native Rust/WebView2 desktop shell (`ncodex-app.exe`) with single-instance focus, tray hibernation, and bundled-Python discovery.
- `app/ui/` — modular vanilla JS/CSS frontend (`i18n.js`, `core.js`, `settings.js`, `swarm.js`, `web3d.js`, `styles.css`, `locales/*.json`).

## Security Boundaries

1. **Panel Isolation**: binds strictly to `127.0.0.1` on a separate port; protected by random `ui_key` + `HttpOnly; SameSite=Strict` cookie + `Origin` + `X-Ncodex-UI` + strict CSP.
2. **Tunnel Auth**: external `/mcp` requests fail closed (`401`) unless presenting the configured secret token.
3. **File ACL**: every file tool checks canonical resolved paths against `roots`, `readonly_paths`, and `blocked_paths`.
4. **Secret Masking**: tokens and passwords are never echoed back to the UI after saving.
5. **Process Hygiene**: `stderr` pipes are drained on background threads to prevent Windows 4 KB pipe deadlocks; subprocess trees terminate cleanly via Job Objects (Windows) or process groups/`bwrap` (Unix).
