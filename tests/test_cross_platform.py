"""Cross-platform packaging, config, macOS launchd, and hygiene tests."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import ncodex  # noqa: E402


class TestCrossPlatformRelease(unittest.TestCase):
    def test_version_unified_across_repo(self) -> None:
        self.assertRegex(ncodex.VERSION, r"^\d+\.\d+\.\d+$")
        for cargo in (ROOT / "desktop" / "Cargo.toml", ROOT / "overlay" / "Cargo.toml"):
            txt = cargo.read_text(encoding="utf-8")
            self.assertIn(f'version = "{ncodex.VERSION}"', txt, f"Version mismatch in {cargo}")
        iss = (ROOT / "installer" / "ncodex.iss").read_text(encoding="utf-8-sig")
        self.assertIn(f'#define MyAppVersion "{ncodex.VERSION}"', iss)

    def test_app_files_all_exist(self) -> None:
        missing = [rel for rel in ncodex.APP_FILES if not (APP_DIR / rel).is_file()]
        self.assertEqual(missing, [], f"APP_FILES missing: {missing}")

    def test_ui_lang_validator_accepts_all_locales(self) -> None:
        validator = ncodex.CONFIG_FIELDS["ui_lang"]
        for code in ("auto", "en", "ru", "uk", "de", "fr", "es", "pt-BR", "pl", "tr", "zh-CN", "ja", "ko"):
            self.assertEqual(validator("ui_lang", code), code)
        with self.assertRaises(ncodex.UIError):
            validator("ui_lang", "invalid-lang")

    def test_macos_launchd_plist_well_formed(self) -> None:
        import xml.etree.ElementTree as ET
        plist_xml = ncodex.launchd_plist_text()
        root = ET.fromstring(plist_xml)
        self.assertEqual(root.tag, "plist")
        self.assertIn("io.ncodex.agent", plist_xml)
        self.assertIn("NCODEX_SERVICE", plist_xml)

    def test_unix_install_scripts_lf_and_no_bom(self) -> None:
        for name in ("install.sh", "uninstall.sh"):
            raw = (ROOT / name).read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"{name} must not have BOM")
            self.assertNotIn(b"\r\n", raw, f"{name} must use LF line endings")
            self.assertTrue(raw.startswith(b"#!/usr/bin/env bash\n"))

    def test_no_hardcoded_personal_paths_in_release_code(self) -> None:
        rx_user = re.compile(r"[A-Z]:\\{1,2}Users\\{1,2}[A-Z0-9_-]+", re.I)
        rx_abs = re.compile(r"[A-Z]:\\{1,2}Ncodex[-_]Upgrade", re.I)
        targets = [
            APP_DIR / "ncodex.py",
            APP_DIR / "ncodex_overlay.py",
            APP_DIR / "ncodex_tray.py",
            APP_DIR / "core" / "i18n.py",
            APP_DIR / "core" / "platform_config.py",
            APP_DIR / "ui" / "i18n.js",
            ROOT / "desktop" / "src" / "main.rs",
            ROOT / "install.sh",
            ROOT / "uninstall.sh",
        ]
        for p in targets:
            txt = p.read_text(encoding="utf-8", errors="ignore")
            self.assertIsNone(rx_user.search(txt), f"Personal path leaked in {p}")
            self.assertIsNone(rx_abs.search(txt), f"Absolute dev path leaked in {p}")


if __name__ == "__main__":
    unittest.main()
