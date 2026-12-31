<div align="center">

<img src="app/ncodex.svg" width="88" alt="Ncodex logo">

# Ncodex

**A local MCP bridge for AI-assisted work on your computer.**

Connect an MCP-capable AI client to a controlled workspace, automate desktop tasks, or coordinate a team of agents — with a local dashboard that shows what is happening.

[![License: MIT](https://img.shields.io/badge/license-MIT-475569.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/GhosTnever-lkm/ncodex?color=2563eb)](../../releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/GhosTnever-lkm/ncodex/ci.yml?label=CI)](../../actions/workflows/ci.yml)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Linux%20%7C%20macOS-475569)](docs/CROSS_PLATFORM.md)

[Download](../../releases/latest) · [Русский](README.ru.md) · [Connect a client](docs/AI_CLIENTS.md) · [Configure access](docs/SETTINGS.md) · [Contribute](CONTRIBUTING.md)

![Ncodex 2.2.2 UI screenshot demonstration using synthetic test data](docs/images/ncodex-ui-demo.gif)

*UI screenshot slideshow with synthetic data.* [MP4](docs/images/ncodex-ui-demo.mp4) · [Swarm demo](docs/images/ncodex-demo.gif)

</div>

## What Ncodex does

Ncodex runs on the computer you want to work with. It exposes tools through **Model Context Protocol (MCP)**, while you keep control of the workspace, permissions and connection.

| Workflow | What you get |
|---|---|
| **Coding and files** | Read, search and outline code; make patches; run configured terminal commands; inspect change history and backups. |
| **Agent teams** | Shared task board, roles, messages, file locks, review states, and a configurable subagent pool. |
| **Windows desktop** | Window inspection, OCR, keyboard and mouse actions, optional visual cursors and bounded action batches. |
| **3D and CAD** | Optional Sculta tooling for parametric models, previews and supported exports. |
| **Connected tools** | External MCP plugin hub and five ways to connect locally or through a tunnel. |

Use a narrow tool profile when possible: `code`, `swarm`, `desktop`, `cad`, or `all`. Profiles keep unrelated tool definitions out of the client's context. A particular client may impose its own permissions, limits or supported tool schemas.

## Quick start

### Windows 10 / 11

1. Download the Windows installer from [Releases](../../releases/latest).
2. Run the installer, launch Ncodex and open **Settings**.
3. Choose the folders and operations the AI may access. Start with local-only access; configure a tunnel only if your client needs remote access.
4. Copy your MCP connection link into a supported client. Keep the authenticated link private.

The Windows installer bundles its Python runtime and native Windows components. Check the release tag for the installed version; source changes are not automatically included in existing installers.

> The published Windows installer is unsigned. Verify the release checksum before installing. See the [code-signing policy](docs/CODE_SIGNING_POLICY.md).

### Linux and macOS

Download the appropriate archive from [Releases](../../releases/latest), extract it and run the included installer.

```bash
chmod +x install.sh uninstall.sh
./install.sh --enable
```

See the [platform matrix](docs/CROSS_PLATFORM.md) before installing. Desktop, overlay and isolation features differ by operating system.

### Work from source

```bash
git clone https://github.com/GhosTnever-lkm/ncodex.git
cd ncodex
python app/ncodex.py gui
```

The Python core uses the standard library (Python 3.10+); the optional native applications, relay and other plugins have their own build/runtime requirements. For maintainer workflows, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Control panel

| Agent coordination | Activity feed |
|---|---|
| ![Swarm command center](docs/images/swarm-en.png) | ![Compact Activity feed (synthetic data)](docs/images/ncodex-ui-activity-compact.png) |

| Command palette | Sculta Studio |
|---|---|
| ![Command palette](docs/images/cmdk-palette.png) | ![Sculta Studio](docs/images/sculta-3d.png) |

![Settings search (synthetic test fixture)](docs/images/ncodex-ui-settings-ru.png)

The UI includes 12 languages, theme presets, settings search, a command palette and a tool activity feed. The new Activity and settings screenshots use synthetic test data. The activity feed distinguishes estimated MCP groups from actual active operations — an AI provider may create multiple connections for one chat, or share a connection among agents.

## How the architecture works

```mermaid
flowchart LR
    C["AI client"] -->|"MCP HTTP"| M["Ncodex server"]
    C -. "optional HTTPS tunnel" .-> R["Relay / tunnel"]
    R --> M
    M --> P["Workspace & permission checks"]
    P --> F["Files and terminal"]
    P --> S["Swarm and plugins"]
    P --> D["Desktop control"]
    U["Owner's local dashboard"] <-->|"localhost"| M
    D -. "Windows optional" .-> O["Skydive overlay"]
```

Ncodex does not make one physical Windows mouse into six physical mice. Logical agent lanes can operate independently where the target windows allow it; conflicting physical input is serialized. Agents share task state through Swarm, not merely by opening more browser tabs.

See [Architecture](docs/ARCHITECTURE.md), [Project map](docs/PROJECT_MAP.md) and [Swarm](docs/SWARM.md).

## Access and safety

Ncodex can carry out consequential changes on a real computer. Configure it accordingly.

- Authenticate the MCP endpoint and rotate a shared connection token if you suspect exposure.
- Restrict read/write folders and commands to the task; Windows command execution is off by default.
- Keep the dashboard local and use the existing stop controls. On Windows, the input guard and optional overlay support **double Escape within 500 ms** and **Pause/Break**.
- Back up important work before automated edits or upgrades. Change history and undo are provided, but they are not a replacement for independent backups.
- Treat an interrupted or timed-out change as unknown until checked. Do not automatically replay it.
- Never expose your token, local configuration, user data or credentials in a public repository.

For the complete configuration and vulnerability reporting guidance, see [Settings](docs/SETTINGS.md) and [SECURITY.md](SECURITY.md).

## Connectivity

| Mode | Use it when |
|---|---|
| `none` | Client and Ncodex are on the same computer or local network configuration permits it. |
| `cloudflared` | You need a temporary HTTPS URL. |
| `ngrok` | You have an ngrok account and want its configured endpoint. |
| `relay` | You operate a self-hosted relay with an outbound connection. |
| `cloudflared-token` | You operate a named Cloudflare tunnel. |

[Read the connection guide →](docs/TUNNELS.md)

## Testing and current reliability work

**2.3.0 development candidate (not yet released).** This branch adds conflict-aware
file transactions, truthful operation recovery, durable message acknowledgements,
bounded project indexing, compact results and resource limits. See
[Smart Context](docs/SMART_CONTEXT.md), [compact protocol](docs/COMPACT_PROTOCOL.md),
[transport recovery](docs/TRANSPORT_RECOVERY.md) and
[regression provenance](docs/UPSTREAM_TEST_PROVENANCE.md). Downloads still refer to
the latest published release. A native clean-machine installer run and real
provider interoperability remain to be verified; the source tests do not replace them.


This source update integrates Windows input, scheduling, timeout, session counter, file search, API-worker status and relay lifecycle improvements.

The earlier 2.2.x integrated regression suite passed **70/70 checks** on Windows 11 and in a separate cloud environment, including 1,000 seeded session-counter sequences. A live Notepad test also verified a physical-key batch by saving and independently reading the exact 16-character test string. These are scoped results, not a guarantee of performance or availability in every application.

**Known limitation:** rapid Unicode packet input can repeat or drop characters in some Windows applications. Verify actual text before sending a command. The physical-key mode works with supported target keyboard layouts; use a different supported input method when necessary. The remote hosted relay must be deployed separately for its server-side fixes to take effect.

```bash
python -X utf8 -B -m unittest discover -s tests -p 'test_r2_*.py' -v
```

The [test guide](docs/TESTING.md) describes the regression fixtures, scope, benchmarks and outstanding checks. See [CHANGELOG.md](CHANGELOG.md) for released versions.

## Documentation

| Start here | Develop |
|---|---|
| [AI clients](docs/AI_CLIENTS.md) | [Architecture](docs/ARCHITECTURE.md) |
| [Connection modes](docs/TUNNELS.md) | [Project map](docs/PROJECT_MAP.md) |
| [Settings](docs/SETTINGS.md) | [Testing](docs/TESTING.md) |
| [Platform support](docs/CROSS_PLATFORM.md) | [Agent contributor guide](AGENTS.md) |
| [Swarm guide](docs/SWARM.md) | [Contributing](CONTRIBUTING.md) |

Created by [@GhosTnever-lkm](https://github.com/GhosTnever-lkm). Independent open-source project, released under the [MIT License](LICENSE).
