# MCP Hub: compact discovery and opt-in safeguards

This change does not alter or reinstall existing servers. The default behaviour preserves compatibility. The production configuration is not a test fixture.

- `search_tools` accepts an existing `server` parameter; discovery and lazy refresh are restricted to that server. With no server, optional config-level `discovery_profile` selects a named list of server IDs in `discovery_profiles`. Profiles affect discovery only; explicit calls remain available.
- The schema cache stores the authoritative listed schema, a non-secret fingerprint based on config and executable/argument-file metadata, and a one-hour freshness window. Tool names/arguments are checked against a live server listing on call; unsupported JSON Schema keywords are left to the server, not silently claimed as validated.
- `allowed_tools` is an optional per-server list; only these names are discoverable or callable. It does not constitute OS process sandboxing.
- `project_root` is an optional per-server cwd under a configured allowed root. A cwd is not an OS sandbox and does not restrict the capabilities of external tools by itself.
- `inherit_env` optionally restricts inherited environment variables to platform basics and specified names; existing explicit plugin env configuration is preserved. Review plugins individually before enabling this, since language servers and network tools may need additional variables.
- `result_budgets` optionally sets a native output argument for a known text research tool, only if the advertised schema exposes that argument and the caller has not provided it. Supported names are `max_chars`, `max_output_tokens`, and `max_tokens`. This does not truncate actual returned content, errors, or images. The caller can explicitly request a larger result.
- Idle timer duration remains 300 seconds. Cached live list access refreshes it, and stale timer callbacks cannot close a newer active session.

Example opt-in configuration (merge only after reviewing all plugins):

```json
{
  "discovery_profile": "development",
  "discovery_profiles": {
    "development": ["codebase_memory", "context7", "github"],
    "web": ["obscura", "playwright", "chrome_devtools"]
  }
}
```

Example server option (only if `browser_markdown` has `max_chars` in its currently advertised schema):

```json
{"result_budgets":{"browser_markdown":{"parameter":"max_chars","max":4000}}}
```

Tests: `python tests/test_hub_optimization.py` with temporary fixture configs and mock stdio process. No access to live credentials or remote services. Baseline and post-change performance benchmark on actual projects, per-plugin restrictive settings/Windows language-server compatibility, and adoption of optional Serena remain unverified and are not auto-enabled.
