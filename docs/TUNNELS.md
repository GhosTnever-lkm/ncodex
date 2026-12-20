# Tunnel Guide — Connecting Cloud AIs to Your PC

Ncodex binds its local MCP server strictly to `127.0.0.1` and opens an **outbound** tunnel so cloud AI clients (ChatGPT, Claude, Gemini, Notion AI, etc.) can reach your tools without router port forwarding or a public IP.

> Your local Web UI panel (`ui_port`) is **never** exposed through any tunnel.

## Comparison

| Mode (`tunnel`) | Account needed | URL stability | Proxy / VPN friendly | Best for |
|---|---|---|---|---|
| `cloudflared` (Quick Tunnel) | No | Changes on restart | Needs TUN mode or direct CF rule | Fastest first run & testing |
| `ngrok` | Free account | **Permanent** (1 free static domain) | **Yes** (HTTP & SOCKS5 proxy) | Daily use on Windows/macOS/Linux |
| `relay` (Self-hosted WebSocket) | Free Render / VPS / Docker | **Permanent** | **Yes** (outbound WSS over any proxy) | Restricted networks & zero third-party tunnel binaries |
| `cloudflared-token` (Named Tunnel) | Cloudflare account + domain | **Permanent** | Needs TUN or direct CF rule | Custom domain (`https://pc.example.com`) |
| `none` | No | Local only (`http://127.0.0.1:8765`) | N/A | Local clients (Claude Code, Cursor, Codex CLI) |

---

## 1. Quick Tunnel (`cloudflared`)

Zero registration required.

1. Install `cloudflared`:
   - **Windows**: check *"Install cloudflared via winget"* in the installer, or run `winget install Cloudflare.cloudflared`.
   - **macOS**: `brew install cloudflared`.
   - **Linux**: install from your distro repo (e.g. `sudo pacman -S cloudflared`) or Cloudflare's official package.
2. Open **Settings → Connection & Profiles → Tunnel → Cloudflare Quick Tunnel**.
3. Wait until the sidebar dot turns green, then click **MCP Link** to copy `https://<random>.trycloudflare.com/mcp/<token>`.

**Protocol tip:** `cloudflared_protocol: "http2"` (TCP 7844) is usually more reliable than `quic` (UDP) behind VPNs and corporate firewalls.

> Because the URL changes on restart, switch to **ngrok**, **relay**, or **cloudflared-token** for daily use.

---

## 2. ngrok (Permanent Free Static Domain)

Recommended for most users who want a permanent URL in 3 minutes.

1. Create a free account at [ngrok.com](https://ngrok.com) and copy your **Authtoken**.
2. In the ngrok dashboard, go to **Domains** and claim your free static domain (e.g. `your-name.ngrok-free.dev`).
3. Install `ngrok`:
   - Windows: `winget install Ngrok.Ngrok`
   - macOS: `brew install ngrok/ngrok/ngrok`
   - Linux: see [ngrok.com/download](https://ngrok.com/download)
4. In Ncodex **Settings → Connection & Profiles → Tunnel → ngrok**:
   - Paste your **Authtoken** (stored as secret, never shown back in plaintext).
   - Enter your **Domain** (`your-name.ngrok-free.dev`).
   - Leave **Proxy** on `auto` (detects local HTTP/SOCKS5 proxies automatically) or `off`.
5. Click **Save**. Your URL stays permanently `https://your-name.ngrok-free.dev/mcp/<token>`.

---

## 3. Custom WebSocket Relay (`relay`)

Best if `cloudflared` or `ngrok` are blocked, or if you want full control over your own endpoint.

```text
AI Client ──HTTPS──▶ Your Relay Server (Render / Docker / VPS) ◀──WSS── Ncodex on your PC
```

- Relay files live in `app/relay/` (`relay.py`, `requirements.txt`, `render.yaml`, `Dockerfile`, `README.md`).
- The relay is **stateless** — it stores no files or prompts and hides MCP tokens from logs.

### Deploy on Render (free tier, ~5 minutes)
1. In Ncodex **Settings → Tunnel → Custom Relay**, copy the auto-generated **Relay Secret** (`RELAY_SECRET`, >=24 chars).
2. Create a private GitHub repository (e.g. `ncodex-relay`) and upload the files from `app/relay/` to its root.
3. On [dashboard.render.com](https://dashboard.render.com), select **New → Blueprint**, pick your repo, set `RELAY_SECRET`, and deploy.
4. Copy the resulting URL (`https://ncodex-relay.onrender.com`) into Ncodex, click **Check relay server**, then **Save**.
5. Note: Render's free tier sleeps after 15 min idle, so Ncodex sends gentle keep-alives while running.

### Self-host with Docker / VPS
```bash
cd app/relay
docker build -t ncodex-relay .
docker run -d --restart unless-stopped -p 8080:8080 -e RELAY_SECRET="your-24+-char-secret" ncodex-relay
```
Put Caddy or nginx with HTTPS in front (forwarding WebSocket `Upgrade` / `Connection` headers).

---

## 4. Named Cloudflare Tunnel (`cloudflared-token`)

Best if you already own a domain managed by Cloudflare.

1. Open **Cloudflare Zero Trust → Networks → Tunnels → Create a tunnel**.
2. Add a Public Hostname (e.g. `pc.example.com`) pointing to `http://127.0.0.1:8765`.
3. Copy the tunnel **Token**.
4. In Ncodex **Settings → Tunnel → Named Cloudflare Tunnel**:
   - Paste the **Token** (masked secret).
   - Set **Public URL** to `https://pc.example.com`.
5. Click **Save**.

---

## 5. Local Only (`none`)

Use this when connecting local MCP clients on the same machine (no public exposure at all):
- Endpoint: `http://127.0.0.1:8765/mcp`
- Header: `Authorization: Bearer <token>` (or `http://127.0.0.1:8765/mcp/<token>`)

---

## Troubleshooting

- **Dot stays yellow / "tunnel reconnecting"**: click **Check network** in Settings. If using a VPN/proxy, try `cloudflared_protocol: "http2"` or switch to `ngrok` / `relay`.
- **"Address changed"**: normal for Quick Tunnel; copy the new URL from **MCP Link** or switch to a permanent tunnel.
- **Timeouts on long builds**: Cloudflare drops HTTP responses longer than ~100 seconds. Keep `command_max_timeout <= 90` and run long builds with `background=true` + `job_output`.
- **Rotating compromised URLs**: click **Rotate token** in Settings — the old secret URL immediately returns `401`.
