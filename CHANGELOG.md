# Changelog

All notable changes to Ncodex are documented here.

## [2.3.0] — unreleased

- Conflict-aware file revisions, serialized read-modify-write, recoverable multi-file patch journal and truthful per-file undo/rollback statuses.
- Structured operation results, bounded batch/log output, cutoff after failed or unknown steps; isolated message delivery, acknowledgment, status receipts, paginated MCP catalogues, resource/structured output and profile refresh.
- Durable Swarm result receipts, readiness and terminal-state checks, board deltas/pagination, guarded execution leases and smaller API-agent histories.
- Smart Context 2.0: persistent incremental project structure/Unity metadata, explicit partial coverage, scoped snapshots, ranked references, exact next-read ranges and bounded result views.
- Windows queue deadline/cancellation handling, crop bounds, text-only UIA work, consistent schemas, safer desktop single-instance/slow-start behavior.
- Unified package version and CI tests built from the candidate itself; installer no longer kills unrelated processes by executable name.

Follow-up correction pass (Plus, separate unreleased 2.3.0 candidate):
- Private durable recovery of issued-session inbox/ACK and operation receipts across daemon restart. Unknown or expired uncertain effects inhibit automatic provider switching; bounded authenticated SSE GET notifications and explicit stable configured fallback policy.
- Optional Compact Code/Swarm catalogues with unchanged validation contracts and full active schema lookup; same-session fresh-read receipts prevent retransmitting an identical large result, without storing old source text.
- Bounded Windows project watcher + conservative fallback reconciliation, stronger index redaction and policy-bound caches; new incremental and privacy fixtures.
- Bounded background job admission, completed in-memory registry, private capped cursor sidecars, and bounded batch/diagnostic structures. No duplicate raw archived command text.

Validation: staged, fixed isolated regression fixtures and benchmark; native compilation and package/smoke checks tracked outside source. The candidate is not an installed or published release. Live UI, external provider interoperability, real model usage and a full clean-system install/rollback are not inferred from mocks.

## [2.2.2] - 2026-12-31

### Added
- Local Smart Context for bounded, project-scoped code navigation with compact source evidence and optional native parsers.
- Settings search, richer Activity filters, and owner-message withdrawal with honest delivered-context semantics.
- Focused MCP discovery caches and optional server/tool profiles.

### Fixed
- Revocation races across delivery paths and stale UI snapshots.
- Schema expiry, restart invalidation, mutable data-file fingerprints and concurrent MCP calls.
- Narrow Activity layout, keyboard focus, hidden-view updates, image lifecycle, completed-job metadata, and desktop hide/show races.

### Verification
- Existing and new regression suites, mock MCP concurrency, and isolated UI fixtures.
- Compact retrieval compared on real source projects; returned characters/bytes are not model token billing. Natural-language retrieval remains lexical; use code-language identifiers when possible.

## [2.2.1] - 2026-12-28

### Fixed
- Correct initialization of pointer tracking and stale-request cancellation after an emergency stop.
- Physical keyboard mapping and safer target-layout validation.
- Accurate concurrent MCP activity counters, transport timeouts and stale relay-response handling.
- File-search timeouts return partial results instead of silently reporting no matches.

### Improved
- Single screen capture for combined OCR and preview, optional bounded file reading, and clearer MCP group labels.
- Updated bilingual README, agent guidance, project map and regression tests.

### Known limitations
- Rapid automatic Unicode input can corrupt text on some Windows builds; physical typing is a verified workaround for compatible ASCII input.
- Hosted relay deployments must be updated separately. Windows installer signing depends on the configured signing service.

## [2.2.0] - 2026-12-22

### Added
- **Antigravity / Codex / Claude minimalist UI redesign**: 3 switchable visual design presets (`antigravity` default, `codex`, `claude`) × `dark`/`light`/`auto` themes with instant zero-FOUC `<head>` bootstrap and a style preset swatch selector in Settings.
- **Monochrome SVG Icon System (`app/ui/icons.js`)**: ~65 crisp Lucide-style stroke SVG icons replacing emojis across the control panel, Swarm Command Center, and all 12 locales.
- **Command Palette (`Ctrl+K`, `app/ui/cmdk.js`)**: instant keyboard-navigable palette for Swarm actions, MCP tool profiles, visual presets, themes, navigation, and quick actions.
- **Offline Sculta 3D Studio Viewer (`app/ui/sculta3d.js`)**: zero-CDN Canvas2D interactive 3D mesh inspector supporting binary/ASCII `.stl`, `.obj`, and `.glb` with orbit, zoom, persistent wireframe/grid toggles, bounding-box dimensions (`W×D×H`), triangle count, and 0% idle CPU.
- **Panel HTTP performance (`app/ui_server/panel.py`)**: in-memory static asset cache (`_ASSET_CACHE`), `ETag` + `304 Not Modified`, automatic `gzip` compression for HTML/UI/large JSON, and proper CAD/3D MIME types on `/api/sculta/file`.
- **Native Windows 11 DWM theme sync (`desktop/src/main.rs`)**: `theme:dark|light:#rrggbb` IPC with persistent `desktop_theme.json`, live titlebar/border/text color synchronization, and zero white-flash startup.

### Changed
- **3D Web & Swarm Canvas performance**: replaced costly `shadowBlur` with cached offscreen glow sprites (`glowCache`) and halo strokes, added `routeCache` for corridor-guided sub-agent tethers (no diagonal overlap across nodes or right rail), widened Commander spacing, adaptive RAF (`0%` idle CPU when `!autoOrbit`), incremental log rendering (`renderedLogCount`), and hidden-tab timer throttling.
- **Skydive Overlay 2.0 (`overlay/src/main.rs`)**: refined minimalist graphite fills `(15,16,19)`/`(21,22,25)` and restrained accent palette.
- **12-Language Locales (`app/ui/locales/*.json`)**: expanded to **554 keys × 12 locales** with 100% key/placeholder parity, clean ISO codes, and stripped legacy emojis / `(Tahoe)` labels.

### Tests
- Expanded `tests/test_ncodex_upgrades.py` with HTTP `gzip` / `ETag -> 304`, Sculta MIME types, new UI asset routes, and preset/icon/canvas cache checks.

## [2.1.0] - 2026-12-22

### Added
- **Sculta 3D/CAD v2 (1-shot workflows)**: session script history (`eval` / `tx` `checkpoint`/`rollback`/`undo`/`reset`), `eval(path=..., reset=true, dir=..., name=..., formats=[...], camera=/cameras=[...])`, automatic parent directory creation, active-session fallback for `render_camera` and `lint_cli`, and multi-camera batch rendering.
- **Sequential `batch_run`**: new `sequential=true` and `stop_on_error` options returning `mode`, `stopped_at`, and `skipped_count` for dependent `edit -> build -> test` chains in a single tool turn.
- **Swarm v3 upgrades**:
  - Raised hard limits across Swarm (`goal` and `details` up to `12,000` chars, `title` `300`, `acceptance` `2,000`, `check_cmd` `1,000`, `decisions` `1,000`, `say`/`report` `8,000`, `subagent_task` `4,000`, `subagent` summary `6,000`) with zero-loss `_split_title_and_details()` auto-splitting.
  - Added `goal_ver` + server-side per-agent deduplication so large goals are delivered once on `join`/`resume`/change instead of repeating on every `status`/`board list`.
  - Added `rename` action (`/api/swarm/rename`) and automatic short task-descriptive names for workers and sub-agents.
  - Added multi-recipient targeting (`to: [...]`) in `/api/swarm/say`, longer `wait` polling (`28–35s`), and free sub-agent pool hints.
- **Swarm UI & Layout improvements**:
  - Draggable split resizers (`initSplitResizers`) for sidebar, Swarm 3D graph/panel, and Inspector drawer with `localStorage` persistence and double-click reset.
  - Multi-line `<textarea>` inputs preserving newlines, full-text Goal editor modal (`⤢`) with live counter, clickable full-text Task modal (including archive), and clickable Agent node modal (`openAgentModal`) with rename/unlock/reply/release/dismiss actions.
  - Multi-select recipient checkbox popover (`sw-to-wrap`), Swarm chat filters (`All` / `To me` / `Reports`) + search, inline Reply button, soft Web Audio notification chime toggle, and one-click Markdown session report export (`.md`).
- **Userscript v2.1.0**: custom searchable/styled `agent_id` dropdown picker with role icons in `ncodex-swarm-autopilot.user.js`.

### Fixed
- Fixed `ReferenceError: _t is not defined` in `app/ui/swarm.js` (`updateToTriggerLabel`, `renderToMenu`, `formatMsgTo`) by hoisting `_t` to `SWARM_UI` scope.
- Fixed Agent card modal buttons in `app/ui/swarm.js` querying non-existent `.modal-bg` instead of calling `closeModal()`.
- Updated `test_chatgpt_swarm_schema_priority_annotations_and_diet` instructions length bound (`900` → `1100`) to match `build_instructions()`.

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
