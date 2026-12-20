"""Smoke, performance & functional tests for Skydive Overlay 2.0 (Rust Native + dual-cursor + precision win_look/win_act)."""
from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))


@unittest.skipUnless(os.name == "nt", "Windows only")
class TestVisualOverlay(unittest.TestCase):
    def tearDown(self) -> None:
        import ncodex_overlay as ov
        ov.OVERLAY.clear_all()

    def test_rust_overlay_guide_session_and_sticky_thinking(self):
        import ncodex_overlay as ov
        import ncodex_win as win

        ov.OVERLAY.configure(enabled=True, idle_timeout_sec=12.0, takeover_guard=True)
        res = win.win_act({
            "mode": "guide",
            "speed": "turbo",
            "actions": [
                {"action": "highlight", "x": 520, "y": 340, "w": 180, "h": 52, "label": "Подсветка кнопки", "seconds": 1.6},
                {"action": "arrow", "x": 920, "y": 460, "label": "Rust Native Overlay!", "seconds": 1.6},
                {"action": "click", "x": 920, "y": 460},
                {"action": "hover", "x": 760, "y": 420, "seconds": 0.1},
            ],
        })
        time.sleep(0.35)
        st = ov.OVERLAY.status(request_stats=True)
        time.sleep(0.15)
        st = ov.OVERLAY.status()
        print("OVERLAY STATUS:", st)
        self.assertEqual(st["backend"], "rust", "Expected native Rust ncodex-overlay.exe backend")
        self.assertTrue(st["window_ready"], "Layered overlay window did not initialize")
        self.assertTrue(st["wda_ok"], "WDA_EXCLUDEFROMCAPTURE failed on one or more windows")
        self.assertGreaterEqual(st["refresh_hz"], 60)
        self.assertGreater(st["last_render_ms"], 0.0, "No frame was rendered")
        self.assertLess(st["last_render_ms"], 15.0, "Frame render unexpectedly slow")
        # Sticky session: win_act returns into 'thinking' instead of hiding!
        self.assertEqual(st["state"], "thinking", f"Expected sticky 'thinking' state, got {st['state']}")
        self.assertIn("mode: guide", res)
        self.assertIn("highlight 520,340", res)
        self.assertIn("arrow -> 920,460", res)
        self.assertIn("hover 760,420", res)

    def test_refcount_session_and_nonblocking_dual_cursor(self):
        import ncodex_overlay as ov
        import ncodex_win as win

        before = win._get_real_cursor()
        ov.OVERLAY.begin_session(mode="control", label="Тест 1")
        ov.OVERLAY.begin_session(mode="control", label="Тест 2")
        t0 = time.perf_counter()
        for i in range(10):
            ov.OVERLAY.smooth_move_to(300 + i * 40, 260 + i * 15, label=f"Шаг {i}", move_real_cursor=False)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        print(f"10 virtual moves IPC dispatch: {elapsed_ms:.2f} ms")
        self.assertLess(elapsed_ms, 80.0, "Virtual cursor move should be non-blocking IPC")
        after = win._get_real_cursor()
        if before and after:
            self.assertEqual(before, after, "Virtual AI cursor moved user's physical mouse!")
        ov.OVERLAY.end_session(keep_thinking=True)
        self.assertTrue(ov.OVERLAY.status()["active"], "Nested session prematurely ended!")
        ov.OVERLAY.end_session(keep_thinking=True)
        self.assertEqual(ov.OVERLAY.status()["state"], "thinking")

    def test_real_mouse_restore_helper(self):
        import ncodex_win as win

        orig = win._get_real_cursor()
        if not orig:
            self.skipTest("No cursor position available")
        target = (max(40, orig[0] - 80), max(40, orig[1] - 60))

        def _jump():
            win.user32.SetCursorPos(target[0], target[1])
            time.sleep(0.01)

        win._with_real_mouse_restore(_jump)
        restored = win._get_real_cursor()
        self.assertIsNotNone(restored)
        self.assertLessEqual(abs(restored[0] - orig[0]), 2)
        self.assertLessEqual(abs(restored[1] - orig[1]), 2)

    def test_takeover_abort_flag(self):
        import ncodex_overlay as ov

        ov.OVERLAY.begin_session(mode="control", label="Тест перехвата")
        ov.OVERLAY.trigger_abort("2×Esc")
        self.assertTrue(ov.OVERLAY.is_aborted())
        with self.assertRaises(ov.TakeoverAborted):
            ov.OVERLAY.check_abort()
        ov.OVERLAY.end_session(keep_thinking=False)
        ov.OVERLAY.clear_all()

    def test_wait_for_fast_diff_and_grid_image(self):
        import ncodex_win as win

        ws = win._windows()
        target = next((w for w in ws if not w["min"] and w["w"] >= 200 and w["h"] >= 150 and "ncodex" not in w["title"].lower()), None)
        if not target:
            self.skipTest("No non-blocked visible window available")

        res = win.win_act({
            "mode": "guide",
            "speed": "turbo",
            "actions": [
                {"action": "wait_for", "window": hex(target["hwnd"]), "seconds": 2.0},
            ],
        })
        self.assertIn("wait_for ok", res)

        first = win.win_look({"window": hex(target["hwnd"]), "fast": True, "diff": True})
        second = win.win_look({"window": hex(target["hwnd"]), "fast": True, "diff": True})
        self.assertIsInstance(first, str)
        self.assertIsInstance(second, str)
        self.assertIn("diff:", second)

        # Verify grid=true returns valid JPEG image with coordinate grid metadata
        img_res = win.win_look({"window": hex(target["hwnd"]), "image": True, "grid": True, "grid_step": 100})
        self.assertIsInstance(img_res, tuple)
        txt, imgs = img_res
        self.assertIn("grid=100px", txt)
        self.assertTrue(imgs and imgs[0][0] == "image/jpeg" and imgs[0][1].startswith(b"\xff\xd8"))
        print(f"Grid JPEG size: {len(imgs[0][1])} bytes")

    def test_win_help_and_schema_complete(self):
        import ncodex

        orig = bool(ncodex.CFG.get("win_overlay", True))
        try:
            # 1. Enabled -> full overlay schema & help
            ncodex.CFG["win_overlay"] = True
            help_txt = ncodex.tool_ncodex_help({"topic": "win"})
            for kw in ("automation_id", "control_type", "grid", "strategy", "guide", "highlight", "arrow", "annotate", "wait_for", "hover", "hw+restore"):
                self.assertIn(kw, help_txt, f"Missing '{kw}' in WIN_HELP")
            defs = {t["name"]: t for t in ncodex.tool_defs(include_all=True)}
            wl_props = defs["win_look"]["inputSchema"]["properties"]
            wa_top = defs["win_act"]["inputSchema"]["properties"]
            wa_props = wa_top["actions"]["items"]["properties"]
            for k in ("grid", "grid_step", "automation_id", "control_type"):
                self.assertIn(k, wl_props)
            for k in ("automation_id", "control_type", "strategy", "from_x", "from_y", "w", "h", "color"):
                self.assertIn(k, wa_props)
            self.assertIn("mode", wa_top)
            self.assertIn("speed", wa_top)
            self.assertIn("hover", wa_props["action"]["enum"])
            self.assertIn("highlight", wa_props["action"]["enum"])

            # 2. Disabled -> ZERO overlay context in schema, description, help, and action!
            ncodex.CFG["win_overlay"] = False
            import ncodex_overlay as ov
            ov.OVERLAY.configure(enabled=False)
            help_off = ncodex.tool_ncodex_help({"topic": "win"}).lower()
            for banned in ("skydive", "overlay", "guide", "highlight", "arrow", "annotate", "clear_overlay", "dual-cursor"):
                self.assertNotIn(banned, help_off, f"Found '{banned}' in WIN_HELP while win_overlay=False!")
            defs_off = {t["name"]: t for t in ncodex.tool_defs(include_all=True)}
            wa_off = defs_off["win_act"]
            for banned in ("skydive", "overlay", "guide mode", "dual-cursor"):
                self.assertNotIn(banned, wa_off["description"].lower())
            wa_off_top = wa_off["inputSchema"]["properties"]
            wa_off_props = wa_off_top["actions"]["items"]["properties"]
            self.assertNotIn("mode", wa_off_top)
            self.assertNotIn("speed", wa_off_top)
            for banned_prop in ("from_x", "from_y", "w", "h", "color"):
                self.assertNotIn(banned_prop, wa_off_props)
            for banned_act in ("highlight", "arrow", "annotate", "clear_overlay"):
                self.assertNotIn(banned_act, wa_off_props["action"]["enum"])
            self.assertIsNone(ov.OVERLAY._client._proc)
            self.assertFalse(ov.OVERLAY.run_demo_async())
        finally:
            ncodex.CFG["win_overlay"] = orig
            import ncodex_overlay as ov
            ov.OVERLAY.configure(enabled=orig)

    def test_z_eof_shutdown_no_zombie(self):
        import ncodex_overlay as ov

        ov.OVERLAY.begin_session(mode="guide", label="Shutdown test")
        proc = ov.OVERLAY._client._proc
        self.assertIsNotNone(proc)
        pid = proc.pid
        ov.OVERLAY.shutdown()
        self.assertIsNone(ov.OVERLAY._client._proc)
        self.assertIsNotNone(proc.poll(), f"ncodex-overlay.exe PID {pid} did not exit cleanly!")


if __name__ == "__main__":
    unittest.main(verbosity=2)
