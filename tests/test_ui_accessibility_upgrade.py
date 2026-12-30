"""Isolated UI regression contracts for the upgrade. No production IO."""
import json
import re
import subprocess
import unittest
from pathlib import Path

APP=Path(__file__).resolve().parents[1]/"app"
UI=APP/"ui"

class UXUpgrade(unittest.TestCase):
    def test_geometry_and_preset_contract(self):
        css=(UI/"styles.css").read_text(encoding="utf-8")
        core=(UI/"core.js").read_text(encoding="utf-8")
        for token in ("--sb-w:216px","var(--sw-side-w,408px)","var(--dr-h,34vh)","var(--dr-w,420px)","width:54px"):
            self.assertIn(token,css)
        for token in ("ncodex-sw-side-w","ncodex-sb-w","ncodex-dr-w","ncodex-dr-h"):
            self.assertIn(token,core)
        for preset in ("antigravity","codex","claude"):
            self.assertIn('data-preset="'+preset+'"',css)

    def test_settings_search_normalization_and_anchors(self):
        src=(UI/"settings.js").read_text(encoding="utf-8")
        a=src.index("function settingsMatches(")
        b=src.index("function changedKeys(",a)
        script=src[a:b]+r"""
const assert=require('assert');
assert(settingsMatches('MCP Tool Profile', 'mcp profile'));
assert(!settingsMatches('MCP Tool Profile','screen profile'));
assert(settingsMatches('Écran de contrôle','écran contrôle'));
assert(settingsMatches('Настройки экрана','ЭКРАНА'));
assert(settingsMatches('Any text','   '));
assert(settingsMatches('hello world','  world   hello   '));
const a=settingsCardId('plugins','mcp-hub');
assert.strictEqual(a, 'set-plugins-mcp-hub');
assert.notStrictEqual(a,settingsCardId('system','mcp-hub'));
"""
        r=subprocess.run(["node","-e",script],capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn("settings-card-search",src)
        self.assertIn("settingsCardId",src)
        self.assertIn("dataset.key",src)
        self.assertIn("scrollIntoView",src)

    def test_session_groups_not_truncated(self):
        s=(UI/"core.js").read_text(encoding="utf-8")
        a=s.index("function renderSessions()")
        b=s.index("let sessTimer",a)
        group=s[a:b]
        self.assertIn("groupList",group)
        self.assertIn("aria-pressed",group)
        self.assertNotIn("list.slice(0, 12)",group)

    def test_keyboard_and_reduced_motion(self):
        css=(UI/"styles.css").read_text(encoding="utf-8")
        s=(UI/"settings.js").read_text(encoding="utf-8")
        core=(UI/"core.js").read_text(encoding="utf-8")
        self.assertIn(".switch input:focus-visible + span",css)
        self.assertIn("prefers-reduced-motion",css)
        self.assertIn("aria-label",s[s.index("function row("):s.index("function secretRow(")])
        self.assertIn("aria-current",core[core.index("function showTab("):core.index("function initSplitResizers(")])

    def test_all_new_locale_keys(self):
        en=json.loads((UI/"locales/en.json").read_bytes())
        keys=("settings.search_label","settings.search_empty","settings.quick_jump","settings.search_clear","act.groups_select")
        for p in (UI/"locales").glob("*.json"):
            d=json.loads(p.read_bytes())
            self.assertEqual(set(en),set(d),str(p))
            for k in keys:
                self.assertTrue(d[k].strip(),(p,k))

    def test_js_syntax(self):
        for js in UI.glob("*.js"):
            r=subprocess.run(["node","--check",str(js)],capture_output=True,text=True)
            self.assertEqual(r.returncode,0,str(js)+"\n"+r.stderr)

if __name__ == '__main__':
    unittest.main()
