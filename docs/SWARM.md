# Swarm 2.0 — Multi-Agent Command Center

Swarm coordinates multiple AI windows (even across **different models**, e.g. ChatGPT + Gemini + Claude) through a single shared board, lock table, decision log, and docked sub-agent pool.

## Roles

| Role | Responsibility | Default Permissions |
|---|---|---|
| **Commander (`leader`)** | Splits the goal into DAG tasks, maintains decisions, delegates reviews, closes or rejects completed work | Full workspace + board administration |
| **Worker (`worker`)** | Claims pending unblocked tasks, locks edited files, runs checks, submits work to `review` with `auto_claim=true` | Read/write inside locked paths |
| **Sub-agent (`subagent`)** | Waits docked in the **right vertical rail** until requested for fast scouting, QA, code review, or 3D inspection | **Strictly read-only** unless requester grants `allow_write_paths` |

## Canvas Layout

- **Main 3D Graph**: shows Commander and Workers with directional message links, live waiting rings, and file lock badges (`🔒`).
- **Compact 1-Line Legend**: pinned cleanly at the top-left of the canvas.
- **Right Vertical Rail (`SUB-AGENTS · N`)**: holds idle/docked sub-agents. Click to copy the sub-agent prompt if empty.
- **Full-Width Bottom Active Lane (`ACTIVE · M`)**: when any agent requests a sub-agent, it smoothly flies into the lane under its requester's X position and connects via an **obstacle-avoiding rounded dashed tether** that automatically routes around other agent pills.

## Core Coordination Tools

- **`swarm_read`**: lightweight read-only calls (`status`, `inbox`, `subagents`, `wait`) safe for all MCP clients including strict read/write classifiers.
- **`swarm`**: state-changing actions (`join`, `say`, `report`, `board`, `lock`, `unlock`, `build_lock`, `decisions`, `subagent`, `heartbeat`, `resume`, `dismiss`, `shutdown`).

## DAG Tasks, Checks & Reviews

Tasks support:
- `priority`: `critical`, `high`, `normal`, `low`
- `depends_on`: list of task IDs (e.g. `["T1", "T2"]`) — blocked tasks cannot be claimed until dependencies are `done`
- `acceptance`: explicit acceptance criteria
- `check_cmd` / `check_cwd`: automated verification command run **without** holding the global Swarm lock
- `review` / `reject` / `done`: workers submit to `review`; Commander verifies and approves or sends back with feedback

Resetting the Swarm automatically rotates the previous run's archive into `swarm_archives/` so old task IDs never collide with new `T1..Tn` DAG dependencies.

## Quick Start

1. Open the **Swarm** tab and click **Enable Swarm**.
2. Enter your shared **goal** and click **Save**.
3. Click **👑 Commander** and paste the copied prompt into your primary AI chat.
4. Click **🤖 Worker** for each additional worker AI window.
5. Optional: click **🧩 Sub-agent** to populate the right-rail helper pool.
6. Monitor live links, tasks, locks, and decisions in the 2-zone workspace.
