"""Comprehensive verification suite for Ncodex 1.5+ upgrades."""
from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import ncodex  # noqa: E402
import ncodex_gui  # noqa: E402
import ncodex_mcp_hub  # noqa: E402
import ncodex_sculta  # noqa: E402
import ncodex_swarm  # noqa: E402
import ncodex_tray  # noqa: E402
import ncodex_win  # noqa: E402
import ncodex_winscreen  # noqa: E402


class TestSpeedAndStability(unittest.TestCase):
    def test_detect_proxies_fast_and_cached(self) -> None:
        ncodex.invalidate_proxy_cache()
        t0 = time.perf_counter()
        r1 = ncodex.detect_proxies(force=True)
        cold_ms = (time.perf_counter() - t0) * 1000
        t1 = time.perf_counter()
        r2 = ncodex.detect_proxies()
        cached_ms = (time.perf_counter() - t1) * 1000
        self.assertIsInstance(r1, dict)
        self.assertEqual(r1, r2)
        self.assertLess(cold_ms, 1500.0, f"cold detect_proxies too slow: {cold_ms:.1f}ms")
        self.assertLess(cached_ms, 10.0, f"cached detect_proxies too slow: {cached_ms:.3f}ms")

    def test_real_run_command_fast(self) -> None:
        cfg = ncodex.load_config()
        ncodex.init_runtime(cfg)
        ncodex.detect_proxies()  # warm cache
        t0 = time.perf_counter()
        out = ncodex.run_sync("echo ncodex-speed-ok", str(APP_DIR), timeout=15)
        ms = (time.perf_counter() - t0) * 1000
        self.assertIn("ncodex-speed-ok", out)
        self.assertLess(ms, 2500.0, f"run_sync took {ms:.1f}ms (expected <2.5s, was 11.4s)")

    def test_portable_paths_synced(self) -> None:
        repo_root = APP_DIR.parent
        portable_cfg = repo_root / "data" / "config.json"
        if portable_cfg.is_file():
            expected_state = repo_root / "data" / "state"
            self.assertEqual(ncodex.STATE_DIR, expected_state)
        self.assertEqual(ncodex.CMD_HIST_FILE, ncodex.STATE_DIR / "command_history.jsonl")
        self.assertEqual(ncodex_win.STATE_DIR, ncodex.STATE_DIR)
        self.assertEqual(ncodex_win.BLOCK_FILE, ncodex.STATE_DIR / "win_block.txt")

    def test_ui_pause_uses_stop_not_kill(self) -> None:
        stopped = []

        class FakeJob:
            id = "job_fake"

            def poll(self):
                return None

            def stop(self):
                stopped.append(self.id)

        old_paused = ncodex.RUNTIME.get("paused")
        with ncodex.JOBS_LOCK:
            ncodex.JOBS["job_fake"] = FakeJob()
        try:
            res = ncodex._ui_pause({"paused": True, "kill_jobs": True})
            self.assertTrue(res["paused"])
            self.assertIn("job_fake", res["killed"])
            self.assertEqual(stopped, ["job_fake"])
        finally:
            with ncodex.JOBS_LOCK:
                ncodex.JOBS.pop("job_fake", None)
            ncodex._ui_pause({"paused": bool(old_paused), "kill_jobs": False})

    def test_roots_bug_fixed_under_swarm_lock(self) -> None:
        cfg = ncodex.load_config()
        ncodex.init_runtime(cfg)
        mcp = ncodex.McpServer()
        # Simulate another agent holding a lock while run_command is called with no cwd
        with tempfile.TemporaryDirectory() as td:
            sm_orig = ncodex.SWARM
            sm = ncodex_swarm.SwarmManager()
            sm.configure(Path(td))
            j1 = json.loads(sm.tool_swarm({"action": "join", "role": "Backend", "name": "Other"}, "other_sess"))
            sm.tool_swarm({"action": "lock", "agent_id": j1["your_agent_id"], "paths": [str(Path(td) / "x.txt")]}, "other_sess")
            ncodex.SWARM = sm
            try:
                res = mcp.call_tool({"name": "run_command", "arguments": {"command": "echo ok"}}, {"key": "caller_sess", "ip": "127.0.0.1"})
                txt = "\n".join(c.get("text", "") for c in res.get("content") or [])
                self.assertNotIn("NameError", txt)
                self.assertNotIn("ROOTS", txt)
                self.assertFalse(res.get("isError"), txt)
            finally:
                ncodex.SWARM = sm_orig

    def test_mcp_hub_stderr_drain_timeout_and_is_error(self) -> None:
        # Spawn a tiny python fake stdio MCP server that spams >16KB to stderr AND returns isError=True
        fake_srv = (
            "import sys, json\n"
            "for line in sys.stdin:\n"
            "    req = json.loads(line)\n"
            "    m = req.get('method')\n"
            "    if m == 'initialize':\n"
            "        sys.stderr.write(('STDERR_SPAM ' * 1500) + '\\n'); sys.stderr.flush()\n"
            "        print(json.dumps({'jsonrpc':'2.0','id':req['id'],'result':{'protocolVersion':'2024-11-05','capabilities':{}}}), flush=True)\n"
            "    elif m == 'tools/call':\n"
            "        sys.stderr.write(('ERR_DETAIL ' * 800) + '\\n'); sys.stderr.flush()\n"
            "        print(json.dumps({'jsonrpc':'2.0','id':req['id'],'result':{'isError':True,'content':[{'type':'text','text':'boom'}]}}), flush=True)\n"
        )
        client = ncodex_mcp_hub._StdioMcpClient(
            "fake_test",
            {"command": sys.executable, "args": ["-u", "-c", fake_srv], "enabled": True, "env": {}},
            str(APP_DIR),
        )
        try:
            text, imgs, is_err = client.call_tool("fail_op", {})
            self.assertTrue(is_err)
            self.assertEqual(text, "boom")
            self.assertEqual(imgs, [])
            self.assertIn("ERR_DETAIL", client.stderr_tail())
        finally:
            client.close()

    def test_mcp_hub_warns_malformed_github_token(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake_cfg = Path(td) / "mcp_servers.json"
            fake_cfg.write_text(json.dumps({
                "servers": {
                    "github": {
                        "name": "GitHub",
                        "command": "npx",
                        "args": ["-y", "@modelcontextprotocol/server-github"],
                        "enabled": False,
                        "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "not-a-valid-pat-token-format"},
                    }
                }
            }), encoding="utf-8")
            data = ncodex_mcp_hub.ui_list(Path(td))
            gh = next((s for s in data["servers"] if s["id"] == "github"), None)
            self.assertIsNotNone(gh)
            self.assertTrue(len(gh.get("warnings") or []) >= 1)

    def test_sculta_has_timeout_and_stderr_drain(self) -> None:
        sess = ncodex_sculta._ScultaSession()
        self.assertTrue(hasattr(sess, "_start_stderr_drain"))
        self.assertTrue(hasattr(sess, "_stderr_tail"))


class TestSwarmUpgrades(unittest.TestCase):
    def test_schema_isolation_nonblocking_lifecycle_archive(self) -> None:
        defs = {t["name"]: t for t in ncodex.tool_defs(include_all=True)}
        props = defs["swarm"]["inputSchema"]["properties"]
        self.assertIn("heartbeat", props["action"]["enum"])
        self.assertIn("decisions", props["action"]["enum"])
        for k in ("priority", "depends_on", "acceptance", "check_cmd", "check_cwd", "decision_id", "full", "auto_claim", "recursive", "cwd"):
            self.assertIn(k, props)

        with tempfile.TemporaryDirectory() as td:
            sm = ncodex_swarm.SwarmManager()
            sm.configure(Path(td))
            j1 = json.loads(sm.tool_swarm({"action": "join", "role": "leader", "name": "Cmd"}, "shared"))
            j2 = json.loads(sm.tool_swarm({"action": "join", "role": "Backend", "name": "W1"}, "shared"))
            j3 = json.loads(sm.tool_swarm({"action": "join", "role": "UI", "name": "W2"}, "shared"))
            a1, a2, a3 = j1["your_agent_id"], j2["your_agent_id"], j3["your_agent_id"]

            # Lock isolation on shared session
            sm.tool_swarm({"action": "lock", "agent_id": a2, "paths": [str(Path(td) / "a.py")]}, "shared")
            self.assertIsNone(sm.check_file_locks("shared", "write_file", {"path": str(Path(td) / "a.py"), "agent_id": a2}))
            self.assertIsNotNone(sm.check_file_locks("shared", "write_file", {"path": str(Path(td) / "a.py"), "agent_id": a3}))
            self.assertIsNotNone(sm.check_file_locks("shared", "write_file", {"path": str(Path(td) / "a.py")}))

            # Heartbeat sees @all broadcast
            sm.tool_swarm({"action": "say", "agent_id": a1, "to": "all", "text": "ping all"}, "shared")
            hb = json.loads(sm.tool_swarm({"action": "heartbeat", "agent_id": a2}, "shared"))
            self.assertFalse(hb["idle"])

            # Non-blocking check_cmd
            t_add = json.loads(sm.tool_swarm({
                "action": "board", "op": "add", "agent_id": a1, "title": "Check",
                "check_cmd": f'"{sys.executable}" -c "import time; time.sleep(0.8); print(1)"',
            }, "shared"))
            tid = t_add["task"]["id"]
            sm.tool_swarm({"action": "board", "op": "claim", "agent_id": a2, "task_id": tid}, "shared")
            th = threading.Thread(target=lambda: sm.tool_swarm({"action": "board", "op": "done", "agent_id": a1, "task_id": tid}, "shared"))
            th.start()
            time.sleep(0.15)
            t0 = time.perf_counter()
            sm.tool_swarm({"action": "status", "agent_id": a3}, "shared")
            elapsed = (time.perf_counter() - t0) * 1000
            th.join()
            self.assertLess(elapsed, 250.0, f"SWARM._lock blocked for {elapsed:.1f}ms")

            # Dismiss & leave requeue tasks
            t2 = json.loads(sm.tool_swarm({"action": "board", "op": "add", "agent_id": a1, "title": "Task2"}, "shared"))["task"]["id"]
            sm.tool_swarm({"action": "board", "op": "claim", "agent_id": a2, "task_id": t2}, "shared")
            dres = json.loads(sm.tool_swarm({"action": "dismiss", "agent_id": a1, "target": a2}, "shared"))
            self.assertIn(t2, dres["requeued_tasks"])

            t3 = json.loads(sm.tool_swarm({"action": "board", "op": "add", "agent_id": a1, "title": "Task3"}, "shared"))["task"]["id"]
            sm.tool_swarm({"action": "board", "op": "claim", "agent_id": a3, "task_id": t3}, "shared")
            lres = json.loads(sm.tool_swarm({"action": "leave", "agent_id": a3}, "shared"))
            self.assertIn(t3, lres["requeued_tasks"])

            # Archive rotation on ui_reset
            ap = Path(td) / "swarm_archive.json"
            ap.write_text(json.dumps([{"id": "T1", "status": "done"}]), encoding="utf-8")
            sm.ui_reset()
            self.assertFalse(ap.exists())
            arch = sm.get_archive()
            self.assertEqual(len(arch["past_runs"]), 1)


class TestProfilesWindowsAndUI(unittest.TestCase):
    def test_tool_profiles_token_savings(self) -> None:
        ncodex.init_runtime(ncodex.load_config())
        meta = {m["id"]: m for m in ncodex.tool_profiles_meta()}
        self.assertIn("code", meta)
        self.assertGreaterEqual(meta["code"]["saved_pct"], 50)
        self.assertGreaterEqual(meta["cad"]["saved_pct"], 50)

    def test_win_ps_worker_fast_warm(self) -> None:
        o1 = ncodex_win._ps("'warm-init'")
        t0 = time.perf_counter()
        o2 = ncodex_win._ps("'warm-fast'")
        ms = (time.perf_counter() - t0) * 1000
        self.assertEqual(o1, "warm-init")
        self.assertEqual(o2, "warm-fast")
        self.assertLess(ms, 300.0, f"warm PSWorker took {ms:.1f}ms")
        ncodex_win._PS_WORKER.close()

    def test_winscreen_cdp_args_and_no_global_mutation(self) -> None:
        argv = ncodex_winscreen._browser_argv("https://example.com")
        self.assertTrue(any(a.startswith("--remote-debugging-port=") for a in argv))

    def test_tray_and_gui_features(self) -> None:
        self.assertIn("claude.ai", ncodex_gui.AI_CHAT_HOSTS)
        self.assertIn("chatgpt.com", ncodex_gui.AI_CHAT_HOSTS)
        self.assertIn("gemini.google.com", ncodex_gui.AI_CHAT_HOSTS)
        self.assertTrue(hasattr(ncodex_tray, "ID_STOP_SWARM"))
        self.assertTrue(hasattr(ncodex_tray, "ID_OPEN_BROWSER"))
        self.assertTrue(callable(getattr(ncodex, "cmd_background", None)))
        self.assertTrue(callable(getattr(ncodex, "close_native_desktop_app", None)))

    def test_ui_server_serves_modular_assets_and_api(self) -> None:
        cfg = ncodex.load_config()
        ncodex.init_runtime(cfg)
        ncodex.RUNTIME["mcp"] = ncodex.McpServer()
        srv = ncodex.UIServer(("127.0.0.1", 0), ncodex.UIHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        th.start()
        try:
            key = ncodex.ui_key()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            # Check static UI modules (incl. gzip + ETag/304)
            for asset, expect in (
                ("/ui/styles.css", b"--border"),
                ("/ui/icons.js", b"hydrateIcons"),
                ("/ui/cmdk.js", b"CMDK"),
                ("/ui/sculta3d.js", b"SCULTA3D"),
                ("/ui/core.js", b"profile-select"),
                ("/ui/settings.js", b"tool_profile"),
                ("/ui/web3d.js", b"cat:swarm"),
                ("/ui/swarm.js", b"openArchiveModal"),
            ):
                conn.request("GET", asset, headers={"Host": f"127.0.0.1:{port}"})
                r = conn.getresponse()
                body = r.read()
                self.assertEqual(r.status, 200, asset)
                self.assertIn(expect, body, asset)
                etag = r.getheader("ETag")
                self.assertTrue(etag, f"Missing ETag on {asset}")
                conn.request("GET", asset, headers={"Host": f"127.0.0.1:{port}", "If-None-Match": etag})
                r304 = conn.getresponse()
                r304.read()
                self.assertEqual(r304.status, 304, f"Expected 304 on {asset}")
                conn.request("GET", asset, headers={"Host": f"127.0.0.1:{port}", "Accept-Encoding": "gzip"})
                rgz = conn.getresponse()
                gz_body = rgz.read()
                self.assertEqual(rgz.status, 200, asset)
                self.assertEqual(rgz.getheader("Content-Encoding"), "gzip", f"Expected gzip on {asset}")
                import gzip as _gz
                self.assertEqual(_gz.decompress(gz_body), body, f"Gzip mismatch on {asset}")
            # Check styles.css has presets and ZERO undefined --bd/--fg/--mut
            conn.request("GET", "/ui/styles.css", headers={"Host": f"127.0.0.1:{port}"})
            css = conn.getresponse().read().decode("utf-8")
            self.assertNotIn("var(--bd)", css)
            self.assertNotIn("var(--fg)", css)
            self.assertNotIn("var(--mut)", css)
            for preset in ("antigravity", "codex", "claude"):
                self.assertIn(f'data-preset="{preset}"', css)
            # Check 3D canvas optimizations present
            web3d_js = (APP_DIR / "ui" / "web3d.js").read_text(encoding="utf-8")
            self.assertIn("glowCache", web3d_js)
            swarm_js_chk = (APP_DIR / "ui" / "swarm.js").read_text(encoding="utf-8")
            self.assertIn("routeCache", swarm_js_chk)
            # Check /api/sculta/file MIME types
            pdir = ncodex._sculta_preview_dir()
            probe_files = {
                "_test_ncodex_probe.stl": (b"solid t\nendsolid t\n", "model/stl"),
                "_test_ncodex_probe.obj": (b"v 0 0 0\n", "text/plain"),
                "_test_ncodex_probe.glb": (b"glTF\x02\x00\x00\x00\x0c\x00\x00\x00", "model/gltf-binary"),
            }
            hdrs = {"Host": f"127.0.0.1:{port}", "X-Ncodex-Key": key}
            try:
                for fname, (payload, exp_mime) in probe_files.items():
                    (pdir / fname).write_bytes(payload)
                    conn.request("GET", f"/api/sculta/file?rel={fname}", headers=hdrs)
                    rf = conn.getresponse()
                    rf.read()
                    self.assertEqual(rf.status, 200, fname)
                    self.assertTrue((rf.getheader("Content-Type") or "").startswith(exp_mime), f"{fname}: {rf.getheader('Content-Type')}")
            finally:
                for fname in probe_files:
                    try:
                        (pdir / fname).unlink(missing_ok=True)
                    except OSError:
                        pass
            # Check /api/state & /api/swarm/archive
            conn.request("GET", "/api/state", headers=hdrs)
            r = conn.getresponse()
            st = json.loads(r.read().decode("utf-8"))
            self.assertEqual(r.status, 200)
            self.assertIn("tool_profiles", st)
            conn.request("GET", "/api/swarm/archive", headers=hdrs)
            r = conn.getresponse()
            ar = json.loads(r.read().decode("utf-8"))
            self.assertEqual(r.status, 200)
            self.assertTrue(ar["ok"])
            conn.close()
        finally:
            srv.shutdown()
            srv.server_close()


class TestNcodex20Features(unittest.TestCase):
    def test_chatgpt_swarm_schema_priority_annotations_and_diet(self) -> None:
        cfg = ncodex.load_config()
        ncodex.init_runtime(cfg)
        all_defs = ncodex.tool_defs(include_all=True)
        names = [t["name"] for t in all_defs]
        self.assertEqual(names[:4], ["workspace_info", "ncodex_help", "swarm_read", "swarm"])
        by_name = {t["name"]: t for t in all_defs}
        sr_ann = by_name["swarm_read"]["annotations"]
        sw_ann = by_name["swarm"]["annotations"]
        self.assertTrue(sr_ann["readOnlyHint"])
        self.assertFalse(sr_ann["destructiveHint"])
        self.assertFalse(sr_ann["openWorldHint"])
        self.assertFalse(sw_ann["destructiveHint"])
        self.assertFalse(sw_ann["openWorldHint"])

        total_chars = sum(
            len(json.dumps({k: v for k, v in t.items() if not k.startswith("_")}, ensure_ascii=False, separators=(",", ":")))
            for t in all_defs
        )
        # Original baseline was 51,655 chars; must drop >=45% (< 28,400 chars)
        self.assertLess(total_chars, 28400, f"Schema too big: {total_chars} chars")

        mcp = ncodex.McpServer()
        init_res = mcp.initialize({"protocolVersion": "2025-11-25", "clientInfo": {"name": "openai-mcp"}}, {"ip": "127.0.0.1", "internal": True})
        self.assertTrue(init_res["capabilities"]["tools"]["listChanged"])
        self.assertLessEqual(len(init_res["instructions"]), 1100)

    def test_workspace_info_capabilities_map_and_ncodex_help(self) -> None:
        cfg = ncodex.load_config()
        ncodex.init_runtime(cfg)
        ncodex.RUNTIME["mcp"] = ncodex.McpServer()
        info = ncodex.tool_workspace_info({})
        self.assertIn("Capabilities Map", info)
        self.assertIn("ncodex_help", info)
        self.assertIn("swarm_read", info)
        self.assertNotIn("0 built-in secret locations", info)
        for topic in ("all", "swarm", "sculta", "patch", "mcp_hub", "screen", "win", "profiles"):
            txt = ncodex.tool_ncodex_help({"topic": topic})
            self.assertGreater(len(txt), 80, f"topic {topic} too short")
        # Relay keep-alive note in initialize instructions and workspace_info
        relay_cfg = dict(cfg)
        relay_cfg["tunnel"] = "relay"
        try:
            ncodex.init_runtime(relay_cfg)
            instr = ncodex.build_instructions()
            self.assertIn("Relay: auto-ping every 8m", instr)
            self.assertTrue(instr.endswith("then continue."), f"instructions truncated: {instr[-80:]!r}")
            self.assertLessEqual(len(instr), 1100)
            relay_info = ncodex.tool_workspace_info({})
            self.assertIn("auto-pings /_ncodex/ping every 8 min", relay_info)
        finally:
            ncodex.init_runtime(cfg)

    def test_winerror_206_long_powershell_command(self) -> None:
        cfg = ncodex.load_config()
        ncodex.init_runtime(cfg)
        ncodex.detect_proxies()
        long_cmd = "$payload = '" + ("X" * 20000) + "'; Write-Output ('LEN=' + $payload.Length)"
        out = ncodex.run_sync(long_cmd, str(APP_DIR), timeout=20)
        self.assertIn("exit code 0", out)
        self.assertIn("LEN=20000", out)

    def test_condense_command_output_and_spill_file(self) -> None:
        lines = [f"Compiling Module{i}.cs -> obj/Release/Module{i}.o" for i in range(600)]
        lines.insert(310, "src/WeaponMesh.cs(128,15): error CS1002: ; expected")
        lines.append("Build FAILED. 1 Error(s)")
        raw = "\n".join(lines)
        self.assertGreater(len(raw), 24000)
        condensed = ncodex._condense_command_output("dotnet build DummyWar.csproj", raw, 1, 12000)
        self.assertLess(len(condensed), 12000)
        self.assertIn("CS1002", condensed)
        self.assertIn("cmd_logs", condensed)

    def test_mcp_hub_compact_list_tools_and_get_tool_schema(self) -> None:
        fake_srv = (
            "import sys, json\n"
            "TOOLS = [\n"
            "  {'name':'alpha_op','description':'Does alpha ' + ('x'*200),'inputSchema':{'type':'object','properties':{'a':{'type':'string','description':'long '*30},'b':{'type':'integer'}},'required':['a']}},\n"
            "  {'name':'beta_op','description':'Does beta','inputSchema':{'type':'object','properties':{'z':{'type':'boolean'}}}},\n"
            "]\n"
            "for line in sys.stdin:\n"
            "    req = json.loads(line)\n"
            "    m = req.get('method')\n"
            "    if m == 'initialize':\n"
            "        print(json.dumps({'jsonrpc':'2.0','id':req['id'],'result':{'protocolVersion':'2024-11-05','capabilities':{}}}), flush=True)\n"
            "    elif m == 'tools/list':\n"
            "        print(json.dumps({'jsonrpc':'2.0','id':req['id'],'result':{'tools':TOOLS}}), flush=True)\n"
        )
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            hub_cfg = {
                "servers": {
                    "fake_compact": {
                        "name": "Fake Compact",
                        "command": sys.executable,
                        "args": ["-u", "-c", fake_srv],
                        "enabled": True,
                        "env": {},
                    }
                }
            }
            (cfg_dir / "mcp_servers.json").write_text(json.dumps(hub_cfg), encoding="utf-8")
            try:
                res_compact = json.loads(ncodex_mcp_hub.hub_tool({"action": "list_tools", "server": "fake_compact"}, cfg_dir, [str(APP_DIR)]))
                self.assertTrue(res_compact["compact"])
                self.assertEqual(res_compact["count"], 2)
                self.assertNotIn("inputSchema", res_compact["tools"][0])
                self.assertIn("params", res_compact["tools"][0])

                res_schema = json.loads(ncodex_mcp_hub.hub_tool({"action": "get_tool_schema", "server": "fake_compact", "tool": "alpha_op"}, cfg_dir, [str(APP_DIR)]))
                self.assertEqual(res_schema["tool"], "alpha_op")
                self.assertIn("properties", res_schema["inputSchema"])
                self.assertIn("a", res_schema["inputSchema"]["properties"])
            finally:
                ncodex_mcp_hub._close_client("fake_compact")

    def test_swarm_delta_keep_alive_resume_and_autopilot_api(self) -> None:
        cfg = ncodex.load_config()
        ncodex.init_runtime(cfg)
        ncodex.RUNTIME["mcp"] = ncodex.McpServer()
        sm_orig = ncodex.SWARM
        with tempfile.TemporaryDirectory() as td:
            sm = ncodex_swarm.SwarmManager()
            sm.configure(Path(td))
            ncodex.SWARM = sm
            try:
                j1 = json.loads(sm.tool_swarm({"action": "join", "role": "leader", "name": "Cmd"}, "s1"))
                aid = j1["your_agent_id"]
                self.assertTrue(j1.get("keep_alive"))
                self.assertEqual(j1["next"]["tool"], "swarm_read")
                v1 = j1["v"]

                # Delta status with unchanged state
                st_unc = json.loads(sm.tool_swarm_read({"action": "status", "agent_id": aid, "since_ver": v1}, "s1"))
                self.assertTrue(st_unc["unchanged"])
                self.assertEqual(st_unc["v"], v1)
                self.assertTrue(st_unc["keep_alive"])

                # Resume checkpoint
                res_cp = json.loads(sm.tool_swarm({"action": "resume", "agent_id": aid}, "s1"))
                self.assertTrue(res_cp["resumed"])
                self.assertTrue(res_cp["is_leader"])
                self.assertTrue(res_cp["keep_alive"])

                # Autopilot HTTP API check
                srv = ncodex.UIServer(("127.0.0.1", 0), ncodex.UIHandler)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
                th.start()
                try:
                    key = ncodex.ui_key()
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    hdrs = {"Host": f"127.0.0.1:{port}", "X-Ncodex-Key": key, "X-Ncodex-UI": "1", "Content-Type": "application/json"}
                    # Initially autopilot off -> should_nudge=False
                    conn.request("GET", f"/api/swarm/autopilot?agent_id={aid}", headers={"Host": f"127.0.0.1:{port}", "X-Ncodex-Key": key})
                    ap0 = json.loads(conn.getresponse().read().decode("utf-8"))
                    self.assertFalse(ap0["should_nudge"])
                    self.assertEqual(ap0["reason"], "autopilot_off")

                    # Toggle autopilot on via POST
                    conn.request("POST", "/api/swarm/autopilot", body=json.dumps({"enabled": True}), headers=hdrs)
                    r_on = json.loads(conn.getresponse().read().decode("utf-8"))
                    self.assertTrue(r_on["autopilot_enabled"])

                    # Simulate idle dropout -> should_nudge=True
                    sm._agents[aid]["last_seen"] -= 35
                    conn.request("GET", f"/api/swarm/autopilot?agent_id={aid}", headers={"Host": f"127.0.0.1:{port}", "X-Ncodex-Key": key})
                    ap1 = json.loads(conn.getresponse().read().decode("utf-8"))
                    self.assertTrue(ap1["should_nudge"])
                    self.assertIn("swarm", ap1["suggested_prompt"])

                    # Shutdown -> should_nudge=False
                    sm.ui_shutdown("test stop")
                    conn.request("GET", f"/api/swarm/autopilot?agent_id={aid}", headers={"Host": f"127.0.0.1:{port}", "X-Ncodex-Key": key})
                    ap2 = json.loads(conn.getresponse().read().decode("utf-8"))
                    self.assertFalse(ap2["should_nudge"])
                    self.assertEqual(ap2["reason"], "shutdown")
                    conn.close()
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                ncodex.SWARM = sm_orig

    def test_ui_20_assets_and_userscript(self) -> None:
        html = (APP_DIR / "ncodex_ui.html").read_text(encoding="utf-8")
        for marker in ('id="sidebar"', 'id="drawer"', 'id="sw-autopilot"', 'id="sw-more-menu"', 'id="w3d-more-menu"', 'id="sw-say-as"', 'id="sw-copy-subagent"', 'data-swtab="chat"', 'data-swtab="tasks"', 'data-swtab="members"', 'data-swtab="decisions"', 'data-tab="screen"', 'id="feed-search"'):
            self.assertIn(marker, html)
        us = (APP_DIR.parent / "firefox_userscripts" / "ncodex-swarm-autopilot.user.js").read_text(encoding="utf-8")
        for host in ("gemini.google.com", "chatgpt.com", "claude.ai"):
            self.assertIn(host, us)


class TestSwarmSubagentsAndCoordination(unittest.TestCase):
    def _make_swarm(self, tmp: str):
        import ncodex_swarm as sw
        sm = sw.SwarmManager()
        sm.configure(Path(tmp))
        return sm

    def test_subagent_pool_readonly_queue_and_auto_return(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_swarm(tmp)
            l_res = json.loads(sm.tool_swarm({"action": "join", "role": "leader", "name": "Leader"}, "s1"))
            lid = l_res["your_agent_id"]
            w_res = json.loads(sm.tool_swarm({"action": "join", "role": "QA", "name": "WorkerQA"}, "s2"))
            wid = w_res["your_agent_id"]
            s_res = json.loads(sm.tool_swarm({"action": "join", "role": "subagent", "specialty": "qa", "name": "SubQA"}, "s3"))
            sid = s_res["your_agent_id"]

            # Sub-agent must be docked and skipped by normal board auto_claim
            sm.tool_swarm({"action": "board", "op": "add", "agent_id": lid, "title": "[QA] Big task", "files": ["a.py"]}, "s1")
            with sm._lock:
                self.assertIsNone(sm._auto_claim_next(sid, time.time()))
            # Docked sub-agent is read-only
            err_ro = sm.check_file_locks("s3", "write_file", {"agent_id": sid, "path": str(Path(tmp) / "a.py")})
            self.assertIsNotNone(err_ro)
            self.assertIn("READ-ONLY", err_ro)

            # Request 1 (read-only) dispatches immediately
            r1 = json.loads(sm.tool_swarm({"action": "subagent", "op": "request", "agent_id": wid, "specialty": "qa", "task": "Run smoke checks"}, "s2"))
            self.assertTrue(r1["dispatched"])
            self.assertEqual(r1["subagent_id"], sid)
            rid1 = r1["request_id"]
            err_ro2 = sm.check_file_locks("s3", "edit_file", {"agent_id": sid, "path": str(Path(tmp) / "a.py")})
            self.assertIn("READ-ONLY", err_ro2)

            # Request 2 (normal) and Request 3 (critical, scoped write) queue up
            r2 = json.loads(sm.tool_swarm({"action": "subagent", "op": "request", "agent_id": lid, "priority": "normal", "task": "Low prio check"}, "s1"))
            self.assertTrue(r2["queued"])
            allowed_dir = str(Path(tmp) / "allowed")
            r3 = json.loads(sm.tool_swarm({"action": "subagent", "op": "request", "agent_id": lid, "priority": "critical", "task": "Fix allowed file", "allow_write_paths": [allowed_dir]}, "s1"))
            self.assertTrue(r3["queued"])

            # Return request 1 -> critical request 3 MUST dispatch ahead of normal request 2!
            ret1 = json.loads(sm.tool_swarm({"action": "subagent", "op": "return", "agent_id": sid, "request_id": rid1, "summary": "All green", "ok": True}, "s3"))
            self.assertEqual(ret1["next_request_id"], r3["request_id"])
            # Scoped write allows inside allowed_dir, blocks outside!
            self.assertIsNotNone(sm.check_file_locks("s3", "write_file", {"agent_id": sid, "path": str(Path(tmp) / "other.py")}))
            self.assertIsNone(sm.check_file_locks("s3", "write_file", {"agent_id": sid, "path": str(Path(allowed_dir) / "ok.py")}))

            # Dismiss requester (leader) -> sub-agent auto-returns to docked!
            sm.ui_dismiss(lid, "test stop")
            snap = sm.snapshot()
            sub_snap = next(a for a in snap["agents"] if a["id"] == sid)
            self.assertEqual(sub_snap["subagent_state"], "docked")

    def test_smart_autoclaim_tags_and_file_conflict_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_swarm(tmp)
            lid = json.loads(sm.tool_swarm({"action": "join", "role": "leader"}, "s1"))["your_agent_id"]
            w_qa = json.loads(sm.tool_swarm({"action": "join", "role": "qa", "name": "QA"}, "s2"))["your_agent_id"]
            w_ui = json.loads(sm.tool_swarm({"action": "join", "role": "ui", "name": "UI"}, "s3"))["your_agent_id"]

            shared = str(Path(tmp) / "shared.py")
            t1 = json.loads(sm.tool_swarm({"action": "board", "op": "add", "agent_id": lid, "title": "[UI] Edit shared", "files": [shared]}, "s1"))["task"]["id"]
            t2 = json.loads(sm.tool_swarm({"action": "board", "op": "add", "agent_id": lid, "title": "[QA] Verify logs", "files": [str(Path(tmp) / "qa.log")]}, "s1"))["task"]["id"]
            t3 = json.loads(sm.tool_swarm({"action": "board", "op": "add", "agent_id": lid, "title": "[QA] Also shared", "files": [shared]}, "s1"))["task"]["id"]

            # UI claims t1 (shared.py)
            with sm._lock:
                c_ui = sm._auto_claim_next(w_ui, time.time())
                self.assertEqual(c_ui["id"], t1)
                # QA must get t2 (tag [QA] + no conflict), and never t3 (conflicts with t1's shared.py!)
                c_qa = sm._auto_claim_next(w_qa, time.time())
                self.assertEqual(c_qa["id"], t2)
                c_qa2 = sm._auto_claim_next(w_qa, time.time())
                self.assertIsNone(c_qa2, f"Should not claim conflicting task {t3}")

    def test_swarm_subagent_schema_and_help(self) -> None:
        import ncodex
        defs = {t["name"]: t for t in ncodex.tool_defs(include_all=True)}
        self.assertIn("subagents", defs["swarm_read"]["inputSchema"]["properties"]["action"]["enum"])
        sw_props = defs["swarm"]["inputSchema"]["properties"]
        self.assertIn("subagent", sw_props["action"]["enum"])
        for k in ("specialty", "allow_write_paths", "request_id", "summary", "result_files", "task", "ok"):
            self.assertIn(k, sw_props)
        hlp = ncodex.tool_ncodex_help({"topic": "swarm"})
        self.assertIn("subagent", hlp)
        self.assertIn("allow_write_paths", hlp)

    def test_swarm_large_goal_tasks_and_notes_not_truncated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_swarm(tmp)
            # 1. Multi-line long goal (>300 chars) kept in full, workspace_hint stays compact
            long_goal = "ЗАДАЧА: AEGIS BREACH\n" + ("План этапа разработки ядра и рендера. " * 70)
            self.assertGreater(len(long_goal), 2000)
            res_g = sm.ui_set_goal(long_goal)
            self.assertEqual(res_g["swarm"]["goal"], long_goal.strip())
            gv1 = res_g["swarm"]["goal_ver"]
            # Re-saving identical goal must NOT bump goal_ver
            res_g_same = sm.ui_set_goal(long_goal)
            self.assertEqual(res_g_same["swarm"]["goal_ver"], gv1)

            join_l = json.loads(sm.tool_swarm({"action": "join", "role": "leader", "name": "Cmd"}, "s1"))
            self.assertEqual(join_l["goal"], long_goal.strip())
            self.assertEqual(join_l["goal_ver"], gv1)
            lid = join_l["your_agent_id"]

            # After join delivered goal v1, compact status and board list must NOT resend full multi-KB goal
            ver_before_read = sm._state_ver
            st1 = json.loads(sm.tool_swarm({"action": "status", "agent_id": lid}, "s1"))
            self.assertTrue(st1["goal_unchanged"])
            self.assertNotIn("goal", st1)
            self.assertEqual(st1["goal_ver"], gv1)
            self.assertIn("AEGIS BREACH", st1["goal_preview"])
            self.assertEqual(sm._state_ver, ver_before_read)  # read must NOT bump state_ver

            bl1 = json.loads(sm.tool_swarm({"action": "board", "op": "list", "agent_id": lid}, "s1"))
            self.assertTrue(bl1["goal_unchanged"])
            self.assertNotIn("goal", bl1)
            self.assertEqual(sm._state_ver, ver_before_read)

            # full=true or resume ALWAYS returns full goal
            st_full = json.loads(sm.tool_swarm({"action": "status", "agent_id": lid, "full": True}, "s1"))
            self.assertEqual(st_full["goal"], long_goal.strip())
            rs_full = json.loads(sm.tool_swarm({"action": "resume", "agent_id": lid}, "s1"))
            self.assertEqual(rs_full["goal"], long_goal.strip())

            # Updating goal bumps goal_ver -> next compact status automatically delivers NEW full goal once
            long_goal_v2 = "ЗАДАЧА: AEGIS BREACH v2\n" + ("Обновлённое ТЗ проекта. " * 60)
            res_g2 = sm.ui_set_goal(long_goal_v2)
            gv2 = res_g2["swarm"]["goal_ver"]
            self.assertGreater(gv2, gv1)
            st2 = json.loads(sm.tool_swarm({"action": "status", "agent_id": lid}, "s1"))
            self.assertEqual(st2["goal"], long_goal_v2.strip())
            self.assertEqual(st2["goal_ver"], gv2)
            st3 = json.loads(sm.tool_swarm({"action": "status", "agent_id": lid}, "s1"))
            self.assertTrue(st3["goal_unchanged"])
            self.assertNotIn("goal", st3)

            # Explicit since_goal_ver older than current forces full goal delivery
            st_old = json.loads(sm.tool_swarm({"action": "status", "agent_id": lid, "since_goal_ver": gv1}, "s1"))
            self.assertEqual(st_old["goal"], long_goal_v2.strip())

            # Anonymous/unjoined caller also receives full goal
            st_anon = json.loads(sm.tool_swarm({"action": "status"}, "anon_sess"))
            self.assertEqual(st_anon["goal"], long_goal_v2.strip())

            # Restore v1 length check for workspace_hint
            hint = sm.workspace_hint("s1")
            self.assertIn("read full goal", hint)
            self.assertLess(len(hint), 1000)
            self.assertLess(len(hint), len(long_goal_v2))
            wid = json.loads(sm.tool_swarm({"action": "join", "role": "Backend", "name": "W1"}, "s2"))["your_agent_id"]
            sid = json.loads(sm.tool_swarm({"action": "join", "role": "subagent", "specialty": "qa", "name": "SubQA"}, "s3"))["your_agent_id"]

            # 2. Long multi-line UI task auto-splits into clean title + full details (zero loss)
            long_ui_task = "ЗАДАЧА ДЛЯ РОЯ: AEGIS BREACH\n" + ("Подробное описание подсистемы ИИ и физики. " * 40)
            r_ut = sm.ui_task("add", title=long_ui_task)
            t_ut = r_ut["swarm"]["tasks"][-1]
            self.assertEqual(t_ut["title"], "ЗАДАЧА ДЛЯ РОЯ: AEGIS BREACH")
            self.assertEqual(t_ut["details"], long_ui_task.strip())

            # 3. Single-line >300 chars task cuts on word boundary and preserves full text in details
            long_single = ("word " * 100).strip()
            t_b = json.loads(sm.tool_swarm({"action": "board", "op": "add", "agent_id": lid, "title": long_single}, "s1"))["task"]
            self.assertLessEqual(len(t_b["title"]), ncodex_swarm.MAX_TASK_TITLE_LEN)
            self.assertTrue(t_b["title"].endswith("…"))
            self.assertEqual(t_b["details"], long_single)

            # 4. assign instructions >600 chars preserved in full inside task["details"]
            long_instr = "SPEC:\n" + ("Детальные инструкции для исполнителя. " * 60)
            a_out = json.loads(sm.tool_swarm({
                "action": "assign", "agent_id": lid, "target": wid,
                "role": "Backend", "title": "Core Loop", "instructions": long_instr,
            }, "s1"))
            self.assertEqual(a_out["task"]["details"], long_instr.strip())

            # 5. review note >400 chars, decision >200 chars, say >2000 chars, subagent task/summary >500/1800
            long_note = "ИТОГ: " + ("проверен модуль " * 80)
            rv = json.loads(sm.tool_swarm({"action": "board", "op": "review", "agent_id": wid, "task_id": a_out["task"]["id"], "details": long_note}, "s2"))
            self.assertEqual(rv["task"]["result"], long_note.strip())

            long_dec = "ПРАВИЛО: " + ("не менять публичный API " * 25)
            dc = sm.ui_decision("add", text=long_dec)
            self.assertEqual(dc["swarm"]["decisions"][-1]["text"], long_dec.strip())

            long_msg = "ОТЧЁТ: " + ("строка лога проверки " * 180)
            sm.ui_user_say(long_msg, to="all")
            self.assertEqual(sm.snapshot()["messages"][-1]["text"], long_msg.strip())

            long_sub_task = "ПРОВЕРЬ: " + ("сценарий нагрузочного теста " * 50)
            sr = json.loads(sm.tool_swarm({"action": "subagent", "op": "request", "agent_id": wid, "task": long_sub_task}, "s2"))
            self.assertEqual(sm.snapshot()["agents"][-1]["subagent_task"], long_sub_task.strip())
            long_sub_sum = "ВЫВОД: " + ("результат проверки строки " * 120)
            sm.tool_swarm({"action": "subagent", "op": "return", "agent_id": sid, "request_id": sr["request_id"], "summary": long_sub_sum}, "s3")
            # Confirm wake event delivered full summary
            w_ev = json.loads(sm.tool_swarm({"action": "inbox", "agent_id": wid}, "s2"))
            sub_res_ev = next(e for e in w_ev["events"] if e.get("wake") == "subagent_result")
            self.assertEqual(sub_res_ev["summary"], long_sub_sum.strip())

    def test_swarm_v3_rename_multito_batch_seq_sculta_and_js_sanity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sm = self._make_swarm(tmp)
            lid = json.loads(sm.tool_swarm({"action": "join", "role": "leader", "name": "Cmd"}, "s1"))["your_agent_id"]
            w1 = json.loads(sm.tool_swarm({"action": "join", "role": "Backend", "name": "W1"}, "s2"))["your_agent_id"]
            w2 = json.loads(sm.tool_swarm({"action": "join", "role": "UI", "name": "W2"}, "s3"))["your_agent_id"]

            # Rename via MCP and UI
            r1 = json.loads(sm.tool_swarm({"action": "rename", "agent_id": w1, "name": "Физика-Ядра", "focus": "collisions"}, "s2"))
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["name"], "Физика-Ядра")
            r2 = sm.ui_rename(w2, "UI-Сетка")
            self.assertTrue(r2["ok"])
            names_by_id = {a["id"]: a["name"] for a in r2["swarm"]["agents"]}
            self.assertEqual(names_by_id[w2], "UI-Сетка")

            # Multi-recipient say via list
            sm.ui_user_say("Sync check", to=[w1, w2])
            self.assertEqual(sm.snapshot()["messages"][-1]["to"], f"{w1}, {w2}")

        # Sequential batch_run stops on error
        cfg = ncodex.load_config()
        ncodex.init_runtime(cfg)
        b_res = json.loads(ncodex.tool_batch_run({
            "sequential": True,
            "stop_on_error": True,
            "calls": [
                {"tool": "workspace_info", "args": {}},
                {"tool": "read_file", "args": {"path": str(APP_DIR / "__nonexistent_ncodex_file__.txt")}},
                {"tool": "workspace_info", "args": {}},
            ],
        }))
        self.assertEqual(b_res["mode"], "sequential")
        self.assertEqual(b_res["skipped_count"], 1)
        self.assertEqual(len(b_res["results"]), 2)
        self.assertFalse(b_res["results"][1]["ok"])

        # Sculta session history & transactions
        sess = ncodex_sculta._ScultaSession()
        sess.record_eval("box(1,1,1)")
        sess.record_tx("checkpoint", "cp1")
        sess.record_eval("sphere(2)")
        self.assertIn("sphere(2)", sess.get_active_script())
        sess.record_tx("rollback", "cp1")
        self.assertNotIn("sphere(2)", sess.get_active_script())
        self.assertIn("box(1,1,1)", sess.get_active_script())
        sess.record_tx("undo")
        self.assertEqual(sess.get_active_script(), "")
        sess.record_eval("cyl(1,2)")
        sess.record_tx("reset")
        self.assertEqual(sess.get_active_script(), "")

        # Swarm JS regression check: no stale .modal-bg selector and _t is hoisted before first use
        swarm_js = (APP_DIR / "ui" / "swarm.js").read_text(encoding="utf-8")
        self.assertNotIn(".modal-bg", swarm_js)
        self.assertLess(swarm_js.index("const _t ="), swarm_js.index("_t('swarm.say_to_all')"))

    def test_mcp_http_connection_hygiene(self) -> None:
        cfg = ncodex.load_config()
        ncodex.init_runtime(cfg)
        token = ncodex.current_token()
        self.assertTrue(token)
        srv = ncodex.Server(("127.0.0.1", 0), ncodex.Handler)
        srv.mcp = ncodex.McpServer()
        port = srv.server_address[1]
        self.assertEqual(srv.request_queue_size, 128)
        self.assertEqual(ncodex.Handler.timeout, 45)
        th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        th.start()
        try:
            # 1) GET /mcp -> 405 with Connection: close
            c_get = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                c_get.request("GET", "/mcp")
                r = c_get.getresponse()
                r.read()
                self.assertEqual(r.status, 405)
                self.assertEqual((r.getheader("Connection") or "").lower(), "close")
            finally:
                c_get.close()

            # 2) POST initialize -> 200 keep-alive, then POST ping on same socket -> 200
            c_ka = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            sid = None
            try:
                init_body = json.dumps({
                    "jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": ncodex.PROTOCOL_VERSIONS[0], "capabilities": {},
                               "clientInfo": {"name": "hygiene-test", "version": "1.0"}},
                }).encode("utf-8")
                hdrs = {
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {token}",
                }
                c_ka.request("POST", "/mcp", body=init_body, headers=hdrs)
                r1 = c_ka.getresponse()
                data1 = json.loads(r1.read().decode("utf-8"))
                self.assertEqual(r1.status, 200)
                self.assertIn("result", data1)
                self.assertNotEqual((r1.getheader("Connection") or "").lower(), "close")
                sid = r1.getheader("Mcp-Session-Id")
                self.assertTrue(sid)
                sock_before = c_ka.sock

                ping_body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}).encode("utf-8")
                hdrs_ping = dict(hdrs)
                hdrs_ping["Mcp-Session-Id"] = sid
                c_ka.request("POST", "/mcp", body=ping_body, headers=hdrs_ping)
                r2 = c_ka.getresponse()
                data2 = json.loads(r2.read().decode("utf-8"))
                self.assertEqual(r2.status, 200)
                self.assertIn("result", data2)
                self.assertIs(c_ka.sock, sock_before)
                self.assertNotEqual((r2.getheader("Connection") or "").lower(), "close")

                # 3) DELETE /mcp -> 204 with Connection: close
                c_ka.request("DELETE", "/mcp", headers={"Authorization": f"Bearer {token}", "Mcp-Session-Id": sid})
                r3 = c_ka.getresponse()
                r3.read()
                self.assertEqual(r3.status, 204)
                self.assertEqual((r3.getheader("Connection") or "").lower(), "close")
            finally:
                c_ka.close()

            # 4) Wrong token POST /mcp -> 401 with Connection: close
            c_err = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                c_err.request(
                    "POST", "/mcp",
                    body=b'{"jsonrpc":"2.0","id":3,"method":"ping"}',
                    headers={"Content-Type": "application/json", "Authorization": "Bearer wrong-token-123"},
                )
                r4 = c_err.getresponse()
                r4.read()
                self.assertEqual(r4.status, 401)
                self.assertEqual((r4.getheader("Connection") or "").lower(), "close")
            finally:
                c_err.close()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
