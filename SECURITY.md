# Security Policy

## Reporting a Vulnerability

If you discover a security issue in Ncodex (authentication bypass, path ACL escape, command injection, token leak, etc.), please **do not** open a public issue with exploit details.

Instead, report it privately via GitHub Security Advisories (**Security → Report a vulnerability**) on this repository. Include:
- Affected version (`ncodex --version` or release tag) and OS
- Minimal reproduction steps
- Potential impact

## Security Model Overview

- **Local UI isolation**: The web panel binds only to `127.0.0.1` on a dedicated port and requires a random `ui_key` (rotated in `STATE_DIR/ui_key`), `HttpOnly; SameSite=Strict` cookies, `Origin` validation, `X-Ncodex-UI` header checks, and a strict Content Security Policy. It is never exposed through the tunnel.
- **MCP authentication**: External requests must carry either the secret URL path `/mcp/<token>` or `Authorization: Bearer <token>`.
- **Workspace ACL**: File tools enforce `roots`, `readonly_paths`, and `blocked_paths` before reading or writing.
- **Command safety**: On Linux, commands run inside `bubblewrap` (`bwrap`) when enabled; on Windows, commands run inside kill-on-close Job Objects. Command mode defaults to `off` on Windows until explicitly enabled.
- **Secret handling**: Tokens (`cloudflared_token`, `ngrok_authtoken`, `relay_secret`, `ai_email_password`) are masked and never returned in plaintext to the UI.
- **Zero telemetry**: Ncodex collects no analytics and makes no outbound requests other than the tunnel/proxy/MCP endpoints you explicitly configure.
