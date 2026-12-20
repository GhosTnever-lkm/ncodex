"""Tests verifying all 12 Ncodex UI locales and backend core.i18n loader."""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
LOCALES_DIR = APP_DIR / "ui" / "locales"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core import i18n  # noqa: E402

PLACEHOLDER_RX = re.compile(r"\{([A-Za-z0-9_]+)\}")


class TestI18N(unittest.TestCase):
    def test_all_12_locales_present_valid_and_complete(self) -> None:
        expected = set(i18n.SUPPORTED_LANGS)
        self.assertEqual(len(expected), 12)
        en_bytes = (LOCALES_DIR / "en.json").read_bytes()
        self.assertFalse(en_bytes.startswith(b"\xef\xbb\xbf"), "en.json must not have UTF-8 BOM")
        en = json.loads(en_bytes.decode("utf-8"))
        self.assertGreaterEqual(len(en), 400)
        en_keys = set(en.keys())

        for code in sorted(expected):
            path = LOCALES_DIR / f"{code}.json"
            self.assertTrue(path.is_file(), f"Missing locale file: {path}")
            raw = path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"{code}.json must not have UTF-8 BOM")
            data = json.loads(raw.decode("utf-8"))
            self.assertIsInstance(data, dict)
            keys = set(data.keys())
            missing = sorted(en_keys - keys)
            extra = sorted(keys - en_keys)
            self.assertEqual(missing, [], f"{code}.json missing keys: {missing[:10]}")
            self.assertEqual(extra, [], f"{code}.json extra keys: {extra[:10]}")
            for k, v in data.items():
                self.assertIsInstance(v, str, f"{code}.{k} must be str")
                self.assertTrue(v.strip(), f"{code}.{k} must not be empty")
                en_ph = sorted(PLACEHOLDER_RX.findall(en[k]))
                lo_ph = sorted(PLACEHOLDER_RX.findall(v))
                self.assertEqual(lo_ph, en_ph, f"{code}.{k} placeholder mismatch: {lo_ph} != {en_ph}")

    def test_i18n_normalize_resolve_and_format(self) -> None:
        i18n.clear_cache()
        self.assertEqual(i18n.normalize_lang("pt_BR"), "pt-BR")
        self.assertEqual(i18n.normalize_lang("zh_CN.UTF-8".split(".")[0]), "zh-CN")
        self.assertEqual(i18n.normalize_lang("de-DE"), "de")
        self.assertEqual(i18n.normalize_lang("ua"), "uk")
        self.assertEqual(i18n.resolve_lang("ja"), "ja")
        self.assertEqual(
            i18n.t("tray.tooltip_swarm", "en", live=3, done=4, total=10),
            "ncodex — Swarm: 3 active · 4/10 tasks",
        )
        self.assertIn("3", i18n.t("tray.tooltip_swarm", "ru", live=3, done=4, total=10))
        # Unknown locale string falls back to detected OS language (or 'en')
        self.assertIn(i18n.resolve_lang("xx-UNKNOWN"), i18n.SUPPORTED_LANGS)
        self.assertEqual(i18n.t("common.save", "en"), "Save")
        self.assertEqual(i18n.t("nonexistent.key", "en"), "nonexistent.key")


if __name__ == "__main__":
    unittest.main()
