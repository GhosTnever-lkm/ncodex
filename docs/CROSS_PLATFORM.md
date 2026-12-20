# Cross-Platform Support Matrix

| Feature | Windows 10/11 | Linux | macOS |
|---|---|---|---|
| MCP Bridge (Streamable HTTP) | ✅ Full | ✅ Full | ✅ Full |
| 12-Language Web UI & Settings | ✅ Full | ✅ Full | ✅ Full |
| Swarm 2.0 & Sub-agent Pool | ✅ Full | ✅ Full | ✅ Full |
| MCP Tool Profiles | ✅ Full | ✅ Full | ✅ Full |
| Tunnels (`cloudflared`, `ngrok`, `relay`, `none`) | ✅ Full | ✅ Full | ✅ Full |
| MCP Hub (external stdio plugins) | ✅ Full | ✅ Full | ✅ Full |
| Single-file installer | ✅ `Ncodex-Setup-2.0.0-x64.exe` (bundled Python 3.12) | ✅ `install.sh` (`.tar.gz`) | ✅ `install.sh` (`.tar.gz`) |
| Background autostart service | ✅ `HKCU\...\Run` | ✅ `systemd --user` | ✅ `launchd` (`LaunchAgents`) |
| Desktop notifications | ✅ WinRT Toast | ✅ `notify-send` | ✅ `osascript` |
| Native lightweight desktop shell | ✅ Rust/WebView2 (`ncodex-app.exe`) | Browser app mode (`ncodex gui --browser`) / Qt | Browser app mode / Qt |
| System tray icon | ✅ Native Win32 ctypes tray (12 langs) | — | — |
| Command sandbox | Kill-on-close **Job Objects** (defaults `off` until enabled) | **`bubblewrap` (`bwrap`)** | Native shell (use careful ACLs) |
| Skydive Overlay 2.0 (dual cursor / Bezier / UIA) | ✅ Native Rust 60–144 fps | Disabled (`win_overlay: false`, 0 tokens) | Disabled (`win_overlay: false`, 0 tokens) |
| Hidden Agent Screen | ✅ Separate Win32 Desktop | ✅ `Xvfb` + `openbox` + `tesseract` | Off by default |

## Default Paths

| OS | Config (`config.json`) | State & Logs | App Install Dir |
|---|---|---|---|
| Windows (installed) | `%APPDATA%\ncodex\config.json` | `%LOCALAPPDATA%\ncodex` | `%LOCALAPPDATA%\Programs\Ncodex` |
| Windows (portable*) | `<root>\data\config.json` | `<root>\data\state` | `<root>\app` |
| Linux | `~/.config/ncodex/config.json` | `~/.local/state/ncodex` | `~/.local/share/ncodex` |
| macOS | `~/Library/Application Support/ncodex/config.json` | `~/Library/Logs/ncodex` | `~/Library/Application Support/ncodex/app` |

*\*Portable mode activates automatically whenever `data/config.json` exists next to `app/`.*
