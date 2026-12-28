# Ncodex project map

This map supplements the existing ARCHITECTURE.md. Use this map as a navigation aid; update it when moving modules or changing test entry points.

| Subsystem | Canonical entry points | Regression focus |
|---|---|---|
| Bootstrap | app/ncodex.py, app/core/platform_config.py | module load order, config, version |
| MCP | app/transport/network_mcp.py, tunnels.py | auth, IDs, deadlines, reconnect, counts |
| GUI | app/ncodex_win.py, ncodex_win_input.py, ncodex_win_scheduler.py, ncodex_win_clipboard.py, ncodex_overlay.py | stop, scope, layout, clipboard, scheduling |
| Cursor ownership | app/core/desktop_cursors.py | lifecycle, allocation, cancellation |
| Panel | app/ui_server/panel.py, app/ui/core.js, swarm.js, web3d.js, locales/ | labels, state revisions, recipient scope, permissions |
| Jobs | app/tools/shell.py, app/core/journal.py | ownership, limits, rollback |
| Files | app/tools/files.py | ACL, search, pagination, atomic changes |
| Swarm / API | app/ncodex_swarm.py, app/ncodex_api_subagents.py | readiness, task generations, identity |
| Plugins | app/ncodex_mcp_hub.py | idle unload, active calls, resource bounds |
| Native | desktop/, overlay/ | safe lifecycle, real Windows input |
| Packaging | installer/, scripts/, .github/workflows/ | exact artifact, rollback, install/uninstall |
| Tests | tests/ | unit, contract, integration, isolated Windows E2E, benchmarks |

Exclude runtime data, credentials, build outputs and backup archives from the
normal code-search scope. Do not delete ignored paths merely because ignored.
Catalog archives by origin, hashes and purpose before any owner-approved move.
