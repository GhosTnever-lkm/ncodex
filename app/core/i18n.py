"""Shared localization (i18n) helper for Ncodex backend and Windows System Tray.

Single source of truth: app/ui/locales/<lang>.json (shared with the Web UI).
Fallback order: requested/detected locale -> English ('en') -> caller fallback -> key.
"""
from __future__ import annotations

import ctypes
import json
import locale
import os
import sys
import threading
from pathlib import Path

SUPPORTED_LANGS: tuple[str, ...] = (
    "en",
    "ru",
    "uk",
    "de",
    "fr",
    "es",
    "pt-BR",
    "pl",
    "tr",
    "zh-CN",
    "ja",
    "ko",
)

LANG_META: dict[str, dict[str, str]] = {
    "en": {"name": "English", "native": "English", "locale": "en-US"},
    "ru": {"name": "Russian", "native": "Русский", "locale": "ru-RU"},
    "uk": {"name": "Ukrainian", "native": "Українська", "locale": "uk-UA"},
    "de": {"name": "German", "native": "Deutsch", "locale": "de-DE"},
    "fr": {"name": "French", "native": "Français", "locale": "fr-FR"},
    "es": {"name": "Spanish", "native": "Español", "locale": "es-ES"},
    "pt-BR": {"name": "Portuguese (Brazil)", "native": "Português (BR)", "locale": "pt-BR"},
    "pl": {"name": "Polish", "native": "Polski", "locale": "pl-PL"},
    "tr": {"name": "Turkish", "native": "Türkçe", "locale": "tr-TR"},
    "zh-CN": {"name": "Chinese (Simplified)", "native": "简体中文", "locale": "zh-CN"},
    "ja": {"name": "Japanese", "native": "日本語", "locale": "ja-JP"},
    "ko": {"name": "Korean", "native": "한국어", "locale": "ko-KR"},
}

LOCALES_DIR = Path(__file__).resolve().parent.parent / "ui" / "locales"
_CACHE: dict[str, dict[str, str]] = {}
_LOCK = threading.Lock()


def normalize_lang(raw: str | None) -> str | None:
    if not raw:
        return None
    s = str(raw).strip().replace("_", "-")
    if not s:
        return None
    low = s.lower()
    if low == "auto":
        return "auto"
    for code in SUPPORTED_LANGS:
        if low == code.lower():
            return code
    if low.startswith("pt"):
        return "pt-BR"
    if low.startswith("zh"):
        return "zh-CN"
    if low.startswith("ua"):
        return "uk"
    base = low.split("-", 1)[0]
    for code in SUPPORTED_LANGS:
        if base == code.lower():
            return code
    return None


def detect_os_lang() -> str:
    # 1. Explicit env override
    for env_key in ("NCODEX_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
        norm = normalize_lang(os.environ.get(env_key))
        if norm and norm != "auto":
            return norm
    # 2. Windows UI language
    if sys.platform == "win32":
        try:
            buf = ctypes.create_unicode_buffer(85)
            if ctypes.windll.kernel32.GetUserDefaultLocaleName(buf, len(buf)):
                norm = normalize_lang(buf.value)
                if norm and norm != "auto":
                    return norm
        except Exception:
            pass
    # 3. Python locale fallback
    try:
        loc = locale.getlocale()[0] or ""
        norm = normalize_lang(loc)
        if norm and norm != "auto":
            return norm
    except Exception:
        pass
    return "en"


def resolve_lang(cfg_lang: str | None = None) -> str:
    norm = normalize_lang(cfg_lang)
    if norm and norm != "auto":
        return norm
    return detect_os_lang()


def load_locale(lang: str) -> dict[str, str]:
    code = resolve_lang(lang)
    with _LOCK:
        cached = _CACHE.get(code)
        if cached is not None:
            return cached
        path = LOCALES_DIR / f"{code}.json"
        data: dict[str, str] = {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}
        except (OSError, ValueError):
            data = {}
        _CACHE[code] = data
        return data


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def t(key: str, lang: str | None = None, default: str | None = None, **fmt) -> str:
    code = resolve_lang(lang)
    val = load_locale(code).get(key)
    if val is None and code != "en":
        val = load_locale("en").get(key)
    if val is None:
        val = default if default is not None else key
    if fmt:
        try:
            return val.format(**fmt)
        except Exception:
            return val
    return val
