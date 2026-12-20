# Settings & Recommended Presets

Ncodex groups all options under **Settings** across 4 clean tabs:
1. **Connection & Profiles** (Language selector, MCP URL, tool profiles, tunnel modes)
2. **Access & Commands** (Folder ACL, read-only & delete confirmation, shell, timeouts, log compaction)
3. **MCP Plugins** (Enable/disable external stdio MCP servers via `mcp_hub` without restarting)
4. **System & Screen** (Skydive Overlay 2.0 on Windows, hidden X11 screen on Linux, optional AI email account, autostart, theme, ports, diagnostics)

---

## Recommended Presets

### 1. Daily Coding (Best balance of speed & tokens)
| Setting | Value | Why |
|---|---|---|
| `tool_profile` | `code` | Cuts tool schema overhead substantially while keeping all file, patch, shell & `batch_run` tools |
| `compact_cmd_output` | `true` | Summarizes >6 KB build/test logs into errors + tail, saving full log to disk |
| `max_output_chars` | `12000` | Prevents giant command outputs from blowing up context |
| `command_timeout` / `max` | `45` / `90` | Fits safely under Cloudflare's ~100s HTTP timeout |
| `commands` | `sandbox` (Linux) / `full` (Windows) | Safe isolation on Linux; explicit approval recommended on Windows |
| `tunnel` | `ngrok` or `relay` | Permanent URL, no re-pasting after restarts |

### 2. Multi-Agent Swarm
| Setting | Value | Why |
|---|---|---|
| `tool_profile` | `swarm` | Includes Code + `swarm` + `swarm_read` + `mcp_hub` |
| `win_overlay` | `false` | Saves 0 extra tokens & 0 overlay processes during pure code swarms |
| `compact_cmd_output` | `true` | Keeps agent handoff notes crisp |

### 3. Desktop Automation (Windows)
| Setting | Value | Why |
|---|---|---|
| `tool_profile` | `desktop` | Focuses AI on windows, screen, OCR & browser tools |
| `win_overlay` | `true` | Enables native 60–144 fps Rust Skydive Overlay 2.0 |
| `win_control_mode` | `control` | Dual-cursor (UIA/background first + instant mouse restore) |
| `win_mouse_speed` | `fast` | Snappy yet visually traceable Bezier motion |
| `win_takeover_guard` | `true` | Global `2×Esc` / `Pause/Break` emergency stop |

### 4. 3D / CAD & Sculta
| Setting | Value | Why |
|---|---|---|
| `tool_profile` | `cad` | Keeps Files, Shell, Sculta & MCP Hub with minimal prompt bloat |
| `command_timeout` | `60` | Gives Blender/OpenSCAD renders breathing room |

### 5. Maximum Security
| Setting | Value |
|---|---|
| `tunnel` | `none` (local only) |
| `roots` | Only a dedicated project folder (remove `~`) |
| `read_only` | `true` (or `readonly_paths` for sensitive dirs) |
| `confirm_delete` | `true` |
| `commands` | `off` (or `sandbox` on Linux) |
| `ai_email_enabled` | `false` |

### 6. Lowest RAM (Background Daemon)
- Close the panel window to the tray — the native Rust WebView2 shell hibernates cleanly while the Python daemon stays online in the background.
- Keep `win_overlay: false` when not doing GUI automation.
