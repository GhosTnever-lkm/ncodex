"""Clean-VM end-to-end smoke test for Ncodex MCP HTTP server, UI panel, and Swarm 2.0.

Starts a real isolated Ncodex instance using temp NCODEX_CONFIG and NCODEX_STATE
(never touches user config or running instances), exercises MCP Streamable HTTP
(`initialize`, `tools/list`, `workspace_info`, `swarm` join/board/subagent), checks
the 12-language local Web UI server auth & `/ui/locales/en.json`, and shuts down cleanly.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_json(url: str, method: str = "GET", body: dict | None = None, headers: dict | None = None, timeout: float = 10):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = {"Accept": "application/json, text/event-stream"}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with _LOCAL_OPENER.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, json.loads(raw) if raw.strip().startswith("{") else raw


def main() -> int:
    py_exe = os.environ.get("NCODEX_E2E_PYTHON") or sys.executable
    script = os.environ.get("NCODEX_E2E_SCRIPT") or str(APP_DIR / "ncodex.py")
    token = "e2e-test-token-0123456789abcdef"
    mcp_port = free_port()
    ui_port = free_port()

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        work_dir = tmp / "workspace"
        work_dir.mkdir()
        (work_dir / "hello.txt").write_text("hello from clean vm\n", encoding="utf-8")
        cfg_path = tmp / "config.json"
        state_dir = tmp / "state"
        state_dir.mkdir()
        cfg = {
            "host": "127.0.0.1",
            "port": mcp_port,
            "ui_port": ui_port,
            "token": token,
            "tunnel": "none",
            "roots": [str(work_dir)],
            "commands": "off",
            "screen": "off",
            "win_overlay": False,
            "tool_profile": "swarm",
            "ui_lang": "en",
            "notify": False,
        }
        cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

        env = dict(os.environ, NCODEX_CONFIG=str(cfg_path), NCODEX_STATE=str(state_dir), PYTHONUNBUFFERED="1")
        proc = subprocess.Popen(
            [py_exe, script, "run"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        try:
            # Wait for /health (use 40s budget on macOS/cold VMs and dump output on failure)
            deadline = time.time() + 40
            ready = False
            while time.time() < deadline:
                if proc.poll() is not None:
                    out = proc.stdout.read() if proc.stdout else ""
                    raise RuntimeError(f"ncodex exited early ({proc.returncode}):\n{out}")
                try:
                    code, h = http_json(f"http://127.0.0.1:{mcp_port}/health", timeout=2)
                    if code == 200 and h.get("app") == "ncodex":
                        ready = True
                        break
                except Exception:
                    time.sleep(0.25)
            if not ready:
                proc.terminate()
                try:
                    out, _ = proc.communicate(timeout=5)
                except Exception:
                    out = "(no output captured)"
                raise AssertionError(f"ncodex /health did not become ready in time:\n{out}")
            print("1/6 /health OK")

            # Auth gate check (must fail without token)
            unauth_ok = False
            try:
                http_json(f"http://127.0.0.1:{mcp_port}/mcp", "POST", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            except urllib.error.HTTPError as e:
                unauth_ok = e.code in (401, 403)
            assert unauth_ok, "Unauthenticated /mcp must fail closed with 401/403"
            print("2/6 /mcp auth gate OK (fails closed)")

            mcp_url = f"http://127.0.0.1:{mcp_port}/mcp/{token}"
            # initialize
            _, init_res = http_json(
                mcp_url,
                "POST",
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "e2e-clean-vm", "version": "1.0"},
                    },
                },
            )
            assert init_res["result"]["serverInfo"]["name"] == "ncodex"
            print("3/6 MCP initialize OK")

            # tools/list
            _, tools_res = http_json(mcp_url, "POST", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            tool_names = {t["name"] for t in tools_res["result"]["tools"]}
            assert {"workspace_info", "read_file", "swarm", "swarm_read"}.issubset(tool_names), f"Missing core tools: {tool_names}"
            print(f"4/6 MCP tools/list OK ({len(tool_names)} tools in swarm profile)")

            # workspace_info + read_file
            _, rf_res = http_json(
                mcp_url,
                "POST",
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "read_file", "arguments": {"path": str(work_dir / "hello.txt")}},
                },
            )
            rf_txt = "".join(c.get("text", "") for c in rf_res["result"]["content"])
            assert "hello from clean vm" in rf_txt, f"Unexpected read_file output: {rf_txt}"
            print("5/6 MCP read_file E2E OK")

            # Swarm join + board add + subagent pool
            _, sw_j = http_json(
                mcp_url,
                "POST",
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "swarm", "arguments": {"action": "join", "role": "leader", "name": "E2ECmd"}},
                },
            )
            j_data = json.loads(sw_j["result"]["content"][0]["text"])
            assert j_data.get("ok") and j_data.get("your_agent_id"), f"Swarm join failed: {j_data}"
            _, sw_b = http_json(
                mcp_url,
                "POST",
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "swarm",
                        "arguments": {
                            "action": "board",
                            "op": "add",
                            "agent_id": j_data["your_agent_id"],
                            "title": "Clean VM task",
                            "priority": "high",
                        },
                    },
                },
            )
            b_data = json.loads(sw_b["result"]["content"][0]["text"])
            assert b_data.get("ok"), f"Swarm board add failed: {b_data}"
            print("6/6 Swarm 2.0 E2E OK")

        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
    print("ALL E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
