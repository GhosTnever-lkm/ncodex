# Compact catalogue and read receipts (2.3.0 correction candidate)

These are opt-in; ordinary MCP clients retain the standard complete catalogue and ordinary full tool results.

## Choose a scope
- **Code / Swarm**: full structured schemas for the relevant subset, compatible with existing clients.
- **Compact Code / Compact Swarm**: same permissions, names, required parameters, validation types, enums, defaults, limits and policy annotations as the corresponding full profile. Optional prose is shortened; no tool access is added.
- For any active profile, a client may use `tools/list` with `params._meta.ncodex_compact=true`. Explicit false requests the full catalogue even in a compact profile.
- Retrieve the complete active schema for an individual tool on demand using `ncodex_help(topic="tool", tool="read_file")`. Disabled tools cannot be re-enabled by this request. The ordinary `tools/list` is always valid MCP; the compact variant is also valid.

Do not estimate billed model usage from UTF-8 bytes or characters. Only the provider's measured usage is a token/quota measurement.

## Repeat a safe read without receiving the same large output again

For a client that stores its previous response, request an exact receipt in the normal MCP `tools/call` parameters:

```json
{
  "name": "read_file",
  "arguments": {"path":"src/example.py","offset":40,"limit":15,"count_total":false},
  "_meta":{"ncodex_dedup":true}
}
```

An opted-in successful read may include `structuredContent.result_receipt`. Retain it locally with the full response and include it in the next **identical** call:

```json
{
  "name":"read_file",
  "arguments":{"path":"src/example.py","offset":40,"limit":15,"count_total":false},
  "_meta":{"ncodex_dedup":true,"ncodex_previous_receipt":"<receipt from previous result>"}
}
```

Only when the newly executed, authorized output and its status are exactly equal in the same issued wire session does the server return a small unchanged marker. There is no source-content cache or old response replay. A new process/session, a different query or output, expired identity, a changed status, a denied read, or notifications/images return the ordinary result. Mutations and unknown outcomes are never deduplicated by this mechanism. Omit the previous receipt to obtain full current output. Never substitute a receipt for original evidence after the source changes.

Receipts reduce repeated result **bytes**, not the actual filesystem search/authorization work or number of calls. They do not suppress user messages or Swarm notices. Existing result_page and Swarm versioned deltas remain separate mechanisms.

## Low-cost workflow
Known precise literal or symbol: targeted `search_text`, then exact `read_file(offset,limit,count_total=false)`. Cross-module/config/Unity associations and unfamiliar project: `smart_context` in a focused root, follow the returned precise `next_read` and verify evidence as needed. Use batch_run for independent short reads and sequential error-aware build/test chains. A compact schema is not a license to guess arguments.
