#!/usr/bin/env python3
"""ncodex — универсальный MCP-мост между любым ИИ-агентом и твоим компьютером («типа Codex»).

Любой ИИ-клиент с поддержкой Custom MCP подключается к нему и получает инструменты:
чтение, поиск и правка файлов, патчи, команды терминала (в песочнице bwrap),
фоновые задачи и откат любых изменений. Есть окно (ncodex gui): встроенный браузер/чат ИИ,
живая лента действий агента, сообщения агенту прямо во время работы и настройки.

* только стандартная библиотека Python 3.10+, ничего ставить через pip не надо;
* сделано под CachyOS / Arch Linux (systemd --user, pacman), есть порт на Windows 10/11
  (PowerShell, автозапуск через реестр, без песочницы bwrap и экрана агента);
* дружит с Happ: понимает режим TUN и умеет вести туннель через прокси Happ.

Быстрый старт:  ncodex gui   (или ncodex setup -> ncodex start; ncodex enable — автозапуск)
"""
from __future__ import annotations

import sys
if __name__ == "__main__":
    # Installed application source is immutable; keep generated Python
    # bytecode out of the application directory on direct and GUI launches.
    sys.dont_write_bytecode = True

import argparse
import base64
import collections
import concurrent.futures
import difflib
import errno
import getpass
import gzip
import hashlib
import hmac
import http.client
import json
import math
import os
import platform
import queue
import re
import secrets
import select
import shlex
import shutil
import signal
import socket
import ssl
import string
import struct
import subprocess
import tempfile
import threading
import time
import traceback
import urllib.parse
import uuid
import zlib
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import ncodex_managers as MANAGERS
import ncodex_sculta as SCULTA
import ncodex_mcp_hub as MCP_HUB
import ncodex_swarm as SWARM_MOD
SWARM = SWARM_MOD.SWARM
import ncodex_api_subagents as API_SUB_MOD
API_SUBAGENTS = API_SUB_MOD.API_SUBAGENTS
try:
    import ncodex_tray as TRAY
except Exception:
    TRAY = None
try:
    from core.i18n import t as _i18n_t
except Exception:
    def _i18n_t(key: str, lang: str | None = None, default: str | None = None, **fmt) -> str:
        val = default if default is not None else key
        return val.format(**fmt) if fmt else val


_CORE_MODULES = (
    "core/platform_config.py",
    "core/journal.py",
    "tools/files.py",
    "tools/smart_context_tool.py",
    "tools/shell.py",
    "screen/x11_screen.py",
    "transport/network_mcp.py",
    "transport/tunnels.py",
    "ui_server/panel.py",
    "cli/commands.py",
)


def _load_core_modules() -> None:
    base = Path(__file__).resolve().parent
    ns = globals()
    for rel in _CORE_MODULES:
        mod_path = base / rel
        code = compile(mod_path.read_text(encoding="utf-8"), str(mod_path), "exec")
        exec(code, ns)


_load_core_modules()

# ── Windows: экран агента на отдельном рабочем столе (ncodex_winscreen.py подменяет X11-часть) ──
if IS_WIN:
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import ncodex_winscreen
        ncodex_winscreen.install(globals())
    except Exception as _e:  # noqa: BLE001
        SCREEN["error"] = f"the Windows screen module did not load: {_e}"


if __name__ == "__main__":
    sys.exit(main())
