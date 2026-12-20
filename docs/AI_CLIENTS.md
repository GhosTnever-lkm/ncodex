# Connecting AI Clients to Ncodex

Ncodex speaks **MCP Streamable HTTP** (supporting protocol versions `2025-11-25`, `2025-06-18`, `2025-03-26`, and `2024-11-05`).

You can authenticate in either of two ways:
1. **Secret URL (one line)**: `https://<your-tunnel>/mcp/<token>` *(click **MCP Link** in the sidebar)*
2. **Header auth**: URL `https://<your-tunnel>/mcp` + header `Authorization: Bearer <token>`

---

## ChatGPT (Custom MCP / Connectors)

1. Open **Settings → Connectors / Apps → Create Custom MCP** (available on plans supporting custom MCP).
2. Paste your **secret MCP URL** (`https://<your-tunnel>/mcp/<token>`).
3. Choose **No authentication** (the secret token is already inside the URL).
4. Recommended: set **MCP Profile** in Ncodex sidebar to `code` or `swarm` to reduce per-turn token usage by ~52–68%.
5. Test with: *"Use ncodex `workspace_info` to tell me what folders are open."*

## Claude (Web / Desktop / Claude Code)

- **Claude Web / Integrations**: Settings → Integrations → Add custom connector → paste your secret MCP URL.
- **Claude Code (local, no tunnel needed)**:
  ```bash
  claude mcp add --transport http ncodex http://127.0.0.1:8765/mcp/<token>
  ```

## Gemini / AI Studio / Custom Agents

- Point the Streamable HTTP MCP endpoint to your secret URL (`https://<your-tunnel>/mcp/<token>`).
- For **Swarm**, Gemini works seamlessly with both `swarm` and `swarm_read`.

## Notion AI (Custom MCP)

1. In Notion (Business/Enterprise with custom MCP enabled): **Settings → Connections → Discover → Add Custom MCP**.
2. Paste the secret MCP URL from Ncodex.
3. Optional: use **Swarm Autopilot** or direct chat to manage projects.

## Cursor / Windsurf / VS Code MCP Clients

Add Ncodex to your client's MCP configuration JSON:

```json
{
  "mcpServers": {
    "ncodex": {
      "url": "http://127.0.0.1:8765/mcp/<token>"
    }
  }
}
```

*(Replace `http://127.0.0.1:8765` with your tunnel URL if connecting remotely.)*

---

## Swarm Autopilot Userscript (Optional)

`firefox_userscripts/ncodex-swarm-autopilot.user.js` lets browser-based AI chat tabs automatically keep waiting inside the Swarm without manually typing "continue":

1. Install **Tampermonkey** or **Violentmonkey** in Firefox/Chrome.
2. Import `firefox_userscripts/ncodex-swarm-autopilot.user.js`.
3. In Ncodex **Swarm** tab, click the **🔑** button to copy your `X-Ncodex-Key`.
4. Paste the key into the userscript's key prompt, then toggle **⚡ Autopilot: ON** in the Swarm top bar.

> For security, keep Autopilot **OFF** when you are not actively running a Swarm session.
