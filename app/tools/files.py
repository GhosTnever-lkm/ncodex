"""ncodex module: Workspace file/search/outline tools & Codex apply_patch engine."""
from __future__ import annotations

# ───────────────────────────── инструменты: файлы ─────────────────────────────
SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", ".tox", ".next", ".nuxt", ".svelte-kit", ".turbo",
    ".parcel-cache", "dist", "build", "target", ".gradle", ".idea", ".cache",
}


def _int(args: dict, key: str, default, lo=None, hi=None) -> int:
    v = args.get(key, default)
    if v is None or v == "":
        v = default
    try:
        v = int(v)
    except (TypeError, ValueError):
        raise ToolError(f"'{key}' must be an integer")
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def _bool(args: dict, key: str, default: bool = False) -> bool:
    v = args.get(key, default)
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "y", "on")
    return bool(v)


def _out_limit() -> int:
    try:
        return max(2000, int(CFG.get("max_output_chars") or 12000))
    except (TypeError, ValueError):
        return 12000


_WS_INFO_CACHE: dict = {"ts": 0.0, "tools": None, "os": None}


def _cached_tools_on_path() -> list[str]:
    now = time.monotonic()
    if _WS_INFO_CACHE["tools"] is None or now - _WS_INFO_CACHE["ts"] > 300.0:
        _WS_INFO_CACHE["tools"] = [
            t for t in ("git", "rg", "python3", "node", "npm", "pnpm", "bun", "cargo",
                        "go", "make", "gcc", "clang", "docker", "podman", "paru", "yay",
                        "python", "py", "pwsh", "winget", "choco", "scoop", "sculta")
            if shutil.which(t)
        ]
        _WS_INFO_CACHE["os"] = read_os_release()
        _WS_INFO_CACHE["ts"] = now
    return _WS_INFO_CACHE["tools"]


def _capabilities_map_lines() -> list[str]:
    """Компактная динамическая карта реально доступных возможностей Ncodex для ИИ."""
    prof = str(CFG.get("tool_profile") or "all").strip().lower()
    mcp_srv = RUNTIME.get("mcp") if isinstance(RUNTIME, dict) else None
    active_tools = set(mcp_srv.by_name.keys()) if mcp_srv is not None else {t["name"] for t in tool_defs()}
    lines = [
        f"Capabilities Map (profile='{prof}', {len(active_tools)} tools active):",
    ]
    # Параллелизм и инспекция кода
    extras = []
    if "batch_run" in active_tools:
        extras.append("batch_run (up to 16 parallel calls)")
    if "smart_context" in active_tools:
        extras.append("smart_context(root, query): compact cross-file evidence")
    if "file_outline" in active_tools:
        extras.append("file_outline (AST/symbol map before read_file)")
    if "apply_patch" in active_tools:
        extras.append("apply_patch (atomic multi-file)")
    if extras:
        lines.append("- Code & batching: " + ", ".join(extras))
    # 3D / Sculta
    if "sculta" in active_tools:
        lines.append("- 3D/CAD engine: sculta (watertight Rust CAD, inline PNG previews, presets, .glb/.step/.stl export)")
    # MCP Hub плагины (читаем конфиг + кэш без запуска процессов)
    if "mcp_hub" in active_tools:
        try:
            hub_cfg = MCP_HUB.load_hub_config(CONFIG_DIR)
            hub_cache = MCP_HUB._load_tools_cache(CONFIG_DIR)
            enabled_srvs = []
            for sid, spec in (hub_cfg.get("servers") or {}).items():
                if spec.get("enabled"):
                    n_cached = len((hub_cache.get(sid) or {}).get("tools") or [])
                    enabled_srvs.append(f"{sid}({n_cached})" if n_cached else sid)
            if enabled_srvs:
                lines.append(
                    "- External MCP plugins (`mcp_hub`): " + ", ".join(enabled_srvs)
                    + " — use action='search_tools' / 'list_tools' / 'get_tool_schema' / 'call'"
                )
            else:
                lines.append("- External MCP plugins (`mcp_hub`): enabled, no plugins toggled on right now")
        except Exception:
            lines.append("- External MCP plugins (`mcp_hub`): available via action='list_servers'")
    # Десктоп и скрытый экран
    ui_caps = []
    if "win_look" in active_tools or "win_act" in active_tools:
        ui_caps.append("real desktop (list_windows, win_look, win_act — fast persistent STA UIA/OCR)")
    if "screen_open" in active_tools or "screen_look" in active_tools:
        ui_caps.append("hidden agent screen (screen_open/screen_look/screen_act + Chromium CDP)")
    if ui_caps:
        lines.append("- Desktop & Screen: " + "; ".join(ui_caps))
    # Рой
    if "swarm_read" in active_tools or "swarm" in active_tools:
        lines.append("- Multi-agent Swarm: swarm_read (read-only status/wait/inbox/board/decisions with since_ver delta) + swarm (join/resume/assign/board/lock/say/report)")
    # Почта
    if CFG.get("ai_email_enabled") and str(CFG.get("ai_email") or "").strip() and "get_ai_email_account" in active_tools:
        lines.append("- Dedicated AI email: get_ai_email_account is ENABLED")
    # Ленивая справка
    if "ncodex_help" in active_tools:
        lines.append("- Deep specs on demand: call ncodex_help(topic='all'|'swarm'|'sculta'|'patch'|'mcp_hub'|'screen'|'win'|'profiles'|'smart_context')")
    return lines


def tool_workspace_info(args: dict) -> str:
    tools_on_path = _cached_tools_on_path()
    blocked_cfg = list(CFG.get("blocked_paths") or [])
    lines = [
        f"ncodex {VERSION} on host '{socket.gethostname()}', user '{getpass.getuser()}' (home {HOME})",
        f"OS: {_WS_INFO_CACHE['os'] or read_os_release()}, kernel {platform.release()}, Python {platform.python_version()}",
        f"Local time: {now_iso()}",
        "Folders open to the AI agent (most specific rule wins; relative paths resolve against the first folder):",
        *WS.describe(),
    ]
    if DEFAULT_BLOCKED:
        lines.append(
            f"  (+ {len(DEFAULT_BLOCKED)} built-in secret locations are hidden: ~/.ssh, browser profiles, keyrings, VPN configs)"
        )
    elif blocked_cfg:
        lines.append(f"  ({len(blocked_cfg)} custom blocked path(s) configured in settings)")
    lines.extend([
        "Writes: " + ("DISABLED (read-only mode)" if CFG.get("read_only")
                      else ("enabled in read & write folders; every change is backed up (list_changes / undo_change)" if WS.rw
                            else "no folder is writable right now (all open folders are read-only)")),
        f"Shell commands: {command_mode_description()}",
        f"Command timeout: {CFG.get('command_timeout')}s default, max {CFG.get('command_max_timeout')}s; "
        f"output budget: {_out_limit()} chars (compact build logs={'on' if CFG.get('compact_cmd_output', True) else 'off'}, pass raw_output=true for full log)",
        "Programs on PATH: " + (", ".join(tools_on_path) or "-"),
        (f"run_command shell: {win_shell_desc()}" if IS_WIN else
         f"Login shell: {os.environ.get('SHELL', '?')} (run_command uses bash -lc)"),
        "Agent screen (screen_*): " + screen_info_line(),
    ])
    if str(CFG.get("tunnel") or "").lower() == "relay":
        lines.append(
            "Transport: relay (ncodex auto-pings /_ncodex/ping every 8 min, so it does not sleep after 15 min idle while running)"
        )
    lines.extend([
        "",
        *_capabilities_map_lines(),
        "",
        "Workflow tips:",
        "- Explore with file_outline / list_dir / find_files / search_text; read_file before editing; prefer edit_file / apply_patch; batch independent calls via batch_run.",
        "- User live messages arrive at the top of tool results ('[ncodex] URGENT LIVE MESSAGE') — reply immediately with message_user(text=...) and continue.",
    ])
    swarm_hint = SWARM.workspace_hint(getattr(CTX, "session", None))
    if swarm_hint:
        lines.append(swarm_hint)
    return "\n".join(lines)


def screen_info_line() -> str:
    if IS_WIN and command_mode() != "off" and screen_enabled():
        if SCREEN.get("error") and not screen_running():
            return "unavailable: " + str(SCREEN["error"])
        return ("on, experimental: a separate hidden Windows desktop; input goes as window messages"
                + ("" if tess_langs() else "; Tesseract is not installed, so no text recognition (OCR)"))
    if command_mode() == "off":
        return "off (it needs shell commands)"
    if not screen_enabled():
        return "turned off in ncodex settings"
    d = screen_deps()
    if not d["xvfb"]:
        return f"not available - Xvfb is not installed (the user can run: sudo pacman -S --needed {SCREEN_PKGS})"
    run = screen_running()
    w, h = SCREEN["size"] if run else screen_size()
    return ", ".join([
        f"{w}x{h} invisible virtual desktop " + ("(running)" if run else "(starts on first use)"),
        "window manager " + (d["wm"] or "none (sudo pacman -S openbox)"),
        "text recognition " + ("+".join(d["ocr_langs"]) if d["ocr"] else "not installed - screenshots only"),
        "browser " + (os.path.basename(d["browser"]) if d["browser"] else "not found"),
        "sound muted" if not CFG.get("screen_sound") else "sound on"])


def tool_list_dir(args: dict) -> str:
    base = WS.resolve(args.get("path"))
    if not os.path.isdir(base):
        raise ToolError(f"Not a directory: {base}")
    depth = _int(args, "depth", 2, 1, 6)
    show_hidden = _bool(args, "show_hidden")
    max_entries = _int(args, "max_entries", 400, 1, 3000)
    base_mode = WS.mode(base)
    out = [base.rstrip("/\\") + os.sep + ("  [read-only]" if base_mode == "ro" else "")]
    state = {"count": 0, "hidden": 0, "truncated": False}
    tags = {"ro": "  [read-only]", "rw": "  [writable]"}

    def sort_key(e):
        try:
            is_dir = e.is_dir(follow_symlinks=False)
        except OSError:
            is_dir = False
        return (not is_dir, e.name.lower())

    def walk(folder: str, level: int) -> None:
        try:
            entries = sorted(os.scandir(folder), key=sort_key)
        except OSError as e:
            out.append("  " * level + f"[cannot read: {e.strerror}]")
            return
        for e in entries:
            if state["count"] >= max_entries:
                state["truncated"] = True
                return
            if not show_hidden and e.name.startswith("."):
                state["hidden"] += 1
                continue
            full = os.path.join(folder, e.name)
            if WS.is_blocked(os.path.realpath(full)):
                continue
            state["count"] += 1
            pad = "  " * level
            try:
                if e.is_symlink():
                    try:
                        target = os.readlink(full)
                    except OSError:
                        target = "?"
                    out.append(f"{pad}{e.name}@ -> {target}")
                elif e.is_dir(follow_symlinks=False):
                    if e.name in SKIP_DIRS:
                        out.append(f"{pad}{e.name}/  (not expanded)")
                    else:
                        m = WS.mode(full)
                        tag = tags.get(m, "") if m != WS.mode(folder) else ""
                        out.append(f"{pad}{e.name}/{tag}")
                        if level < depth:
                            walk(full, level + 1)
                else:
                    st = e.stat(follow_symlinks=False)
                    out.append(f"{pad}{e.name}  ({human_size(st.st_size)})")
            except OSError as ex:
                out.append(f"{pad}{e.name}  [error: {ex.strerror}]")

    walk(base, 1)
    if len(out) == 1:
        out.append("  (empty)")
    if state["hidden"]:
        out.append(f"({state['hidden']} hidden entries not shown; pass show_hidden=true)")
    if state["truncated"]:
        out.append(f"(listing truncated at max_entries={max_entries}; list a subfolder or raise max_entries)")
    return clip("\n".join(out), _out_limit(), "listing")


def tool_read_file(args: dict) -> str:
    import io
    path = WS.resolve(args.get("path"))
    if os.path.isdir(path):
        raise ToolError(f"{path} is a directory - use list_dir.")
    if not os.path.exists(path):
        raise ToolError(f"File not found: {path}")
    if not os.path.isfile(path):
        raise ToolError(f"{path} is not a regular file (device, socket or pipe) - not reading it.")
    offset = _int(args, "offset", 1, 1)
    limit = _int(args, "limit", 800, 1, 5000)
    count_total = _bool(args, "count_total", "limit" not in args)
    want_revision = _bool(args,"include_revision")
    budget = _out_limit()
    shown = []
    used = 0
    total = 0
    last = offset - 1
    full = False
    revision = None
    with open(path,"rb") as raw:
        before = os.fstat(raw.fileno())
        size = before.st_size
        head = raw.read(8192)
        if want_revision:
            h = hashlib.sha256(head)
            for chunk in iter(lambda:raw.read(1 << 20),b""):
                h.update(chunk)
            revision = h.hexdigest()
        raw.seek(0)
        if not size:
            text = f"{path} - empty file"
        elif b"\x00" in head:
            total=None
            text = (f"{path}: binary file ({human_size(size)}), not shown. "
                    "Inspect it with run_command (e.g. file, xxd | head).")
        else:
            f = io.TextIOWrapper(raw,encoding="utf-8",errors="replace",newline="")
            try:
                for n,line in enumerate(f,1):
                    total = n
                    if n < offset:
                        continue
                    if full or len(shown) >= limit:
                        full = True
                        if not count_total or size > 20 * 1024 * 1024:
                            total = None
                            break
                        continue
                    body = line.rstrip("\r\n")
                    if len(body)>2000:
                        body=body[:2000]+f" ... [+{len(body)-2000} chars]"
                    entry=f"{n:>6}\t{body}"
                    if shown and used+len(entry)>budget:
                        full=True
                        if not count_total or size>20*1024*1024:
                            total=None
                            break
                        continue
                    shown.append(entry)
                    used+=len(entry)+1
                    last=n
            finally:
                f.detach()
            if total is not None and offset>total:
                text=f"{path} has only {total} lines (requested offset={offset})."
            else:
                text=f"{path} - lines {offset}-{last} of {total if total is not None else '?'} ({human_size(size)})\n"+"\n".join(shown)
                if total is None or last<total:
                    text+=f"\n[... more lines below; continue with offset={last+1}]"
        after=os.fstat(raw.fileno())
        def stamp(st): return st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns
        # Confirm the descriptor remains the current authorized path. No hash cost
        # unless include_revision=true, and count_total is explicit for bounded reads.
        if stamp(before)!=stamp(after) or stamp(after)!=stamp(os.stat(path)) or WS.resolve(args.get("path"))!=path:
            raise ToolError(f"File changed during read: {path}. Read again.",error_code="revision_conflict",retryable=True)
    if want_revision:
        text+="\nrevision="+revision
    return ToolOutcome(text, revision=revision, next_offset=(last+1 if size and b"\x00" not in head and (total is None or last<total) else None),
                       total_lines=total)


def glob_to_regex(pattern: str) -> str:
    i, n, out = 0, len(pattern), []
    while i < n:
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = pattern.find("]", i + 1)
            if j == -1:
                out.append(re.escape(c))
            else:
                inner = pattern[i + 1:j]
                if inner.startswith("!"):
                    inner = "^" + inner[1:]
                out.append("[" + inner.replace("\\", "\\\\") + "]")
                i = j
        elif c == "{":
            j = pattern.find("}", i + 1)
            if j == -1:
                out.append(re.escape(c))
            else:
                alts = pattern[i + 1:j].split(",")
                out.append("(?:" + "|".join(glob_to_regex(a)[1:-1] for a in alts) + ")")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return "^" + "".join(out) + "$"


def _find_files_rg(base: str, pattern: str, ignore_case: bool, hidden: bool, max_results: int, skip: set[str]):
    """Быстрый поиск файлов через Rust ripgrep (`rg --files`) с ранней остановкой."""
    rg = shutil.which("rg")
    if not rg:
        return None
    glob_arg = pattern if "/" in pattern else f"**/{pattern}"
    argv = [rg, "--files", "--no-messages", "--color", "never",
            "--iglob" if ignore_case else "--glob", glob_arg]
    if hidden:
        argv.append("--hidden")
    for d in sorted(skip):
        argv += ["--glob", f"!**/{d}/**"]
    if _is_drive_root(base):
        for d in sorted(_TRACK_HEAVY_DIRS):
            if d.lower() not in pattern.lower():
                argv += ["--glob", f"!{d}/**"]
    argv.append(base)
    results: list[str] = []
    stopped = ""
    deadline = time.monotonic() + 12.0
    try:
        proc = subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        return None
    timed_out = threading.Event()
    def on_timeout():
        timed_out.set()
        try:
            proc.kill()
        except OSError:
            pass
    timer = threading.Timer(max(0, deadline - time.monotonic()), on_timeout)
    timer.daemon = True
    timer.start()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if time.monotonic() > deadline:
                stopped = "(search stopped after 12s; narrow the path or pattern)"
                break
            p = line.strip()
            if not p:
                continue
            if WS.is_blocked(p):
                continue
            results.append(p)
            if len(results) >= max_results:
                stopped = f"(stopped at max_results={max_results})"
                break
    finally:
        timer.cancel()
        try:
            proc.terminate()
            proc.wait(timeout=1)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1)
            except Exception:
                pass
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
    if timed_out.is_set() and not stopped:
        stopped = "(search stopped after 12s; narrow the path or pattern)"
    return results, stopped


def tool_find_files(args: dict) -> str:
    pattern = str(args.get("pattern") or "").strip()
    if not pattern:
        raise ToolError("pattern is required, e.g. '**/*.py' or '*.md'")
    if pattern.startswith("./"):
        pattern = pattern[2:]
    base = WS.resolve(args.get("path"))
    if not os.path.isdir(base):
        raise ToolError(f"Not a directory: {base}")
    hidden = _bool(args, "hidden")
    ignore_case = _bool(args, "ignore_case")
    max_results = _int(args, "max_results", 300, 1, 5000)
    try:
        rx = re.compile(glob_to_regex(pattern), re.I if ignore_case else 0)
    except re.error as e:
        raise ToolError(f"Bad pattern: {e}")
    by_name = "/" not in pattern
    skip = {d for d in SKIP_DIRS if d not in pattern}
    # Быстрый путь через Rust ripgrep для файловых шаблонов (ускоряет поиск в 20-100x)
    if not pattern.endswith("/"):
        rg_res = _find_files_rg(base, pattern, ignore_case, hidden, max_results, skip)
        if rg_res is not None and (rg_res[0] or rg_res[1]):
            results, stopped = rg_res
            text = f"{len(results)} match(es) for '{pattern}' under {base}:\n" + "\n".join(results[:max_results])
            if stopped:
                text += "\n" + stopped
            return clip(text, _out_limit(), "results")
    results: list[str] = []
    deadline = time.time() + 15
    stopped = ""
    skip_heavy = _is_drive_root(base)
    for folder, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs
                         if (hidden or not d.startswith(".")) and d not in skip
                         and not (skip_heavy and folder == base and d in _TRACK_HEAVY_DIRS)
                         and not WS.is_blocked(os.path.join(folder, d)))
        rel_folder = os.path.relpath(folder, base)
        rel_folder = "" if rel_folder == "." else rel_folder + "/"
        for name in dirs:
            if rx.match(name if by_name else rel_folder + name):
                results.append(os.path.join(folder, name) + "/")
        for name in sorted(files):
            if not hidden and name.startswith("."):
                continue
            if rx.match(name if by_name else rel_folder + name):
                full = os.path.join(folder, name)
                if not WS.is_blocked(full):
                    results.append(full)
        if len(results) >= max_results:
            stopped = f"(stopped at max_results={max_results})"
            break
        if time.time() > deadline:
            stopped = "(search stopped after 20s; narrow the path or pattern)"
            break
    if not results:
        return f"No files matching '{pattern}' under {base}" + (" " + stopped if stopped else "")
    results = results[:max_results]
    text = f"{len(results)} match(es) for '{pattern}' under {base}:\n" + "\n".join(results)
    if stopped:
        text += "\n" + stopped
    return clip(text, _out_limit(), "results")


_RG_MATCH = re.compile(r"^((?:[A-Za-z]:)?.*?):(\d+):")


def _rg_path(line: str) -> str:
    """Путь из строки вывода ripgrep «путь:строка:текст» (на Windows путь начинается с «C:»)."""
    if IS_WIN and re.match(r"^[A-Za-z]:[\\/]", line):
        return line[:2] + line[2:].split(":", 1)[0]
    return line.split(":", 1)[0]


def tool_search_text(args: dict) -> str:
    pattern = args.get("pattern")
    if not isinstance(pattern, str) or pattern == "":
        raise ToolError("pattern is required")
    base = WS.resolve(args.get("path"))
    fixed = _bool(args, "fixed_strings")
    ctx = _int(args, "context_lines", 0, 0, 10)
    hidden = _bool(args, "hidden")
    max_results = _int(args, "max_results", 200, 1, 3000)
    globs = args.get("glob") or []
    if isinstance(globs, str):
        globs = globs.split(",")
    globs = [str(g).strip() for g in globs if str(g).strip()]
    cs = args.get("case_sensitive")
    lines: list[str] = []
    matches = 0
    truncated = False
    timed_out = False
    rg = shutil.which("rg")
    if rg:
        is_dir = os.path.isdir(base)
        cwd = base if is_dir else os.path.dirname(base)
        target = "." if is_dir else os.path.basename(base)
        argv = [rg, "--line-number", "--with-filename", "--no-heading", "--color", "never",
                "--max-columns", "300", "--max-columns-preview", "--max-filesize", "10M", "--no-messages"]
        if fixed:
            argv.append("--fixed-strings")
        if cs is None:
            argv.append("--smart-case")
        elif _bool(args, "case_sensitive"):
            argv.append("--case-sensitive")
        else:
            argv.append("--ignore-case")
        if hidden:
            argv.append("--hidden")
        if ctx:
            argv += ["--context", str(ctx)]
        for g in globs:
            argv += ["--glob", g]
        for b in WS.blocked:
            if within(b, cwd) and b != cwd:
                argv += ["--glob", "!" + os.path.relpath(b, cwd).replace(os.sep, "/")]
        argv += ["--regexp", pattern, "--", target]
        proc = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL)
        timeout_event = threading.Event()
        def on_timeout():
            timeout_event.set()
            try:
                proc.kill()
            except OSError:
                pass
        timer = threading.Timer(30, on_timeout)
        timer.daemon = True
        timer.start()
        try:
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").rstrip("\n")
                if line.startswith("./") or (IS_WIN and line.startswith(".\\")):
                    line = os.path.join(cwd, line[2:])
                elif line != "--" and not os.path.isabs(_rg_path(line)):
                    line = os.path.join(cwd, line)
                if line != "--" and WS.is_blocked(_rg_path(line)):
                    continue
                lines.append(line)
                if line != "--" and _RG_MATCH.match(line):
                    matches += 1
                    if matches >= max_results:
                        truncated = True
                        break
        finally:
            timer.cancel()
            try:
                if proc.poll() is None:
                    proc.kill()
                err = proc.stderr.read().decode("utf-8", "replace").strip() if proc.stderr else ""
                proc.wait()
            finally:
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()
        timed_out = timeout_event.is_set()
        if proc.returncode == 2 and not lines and err and not timed_out:
            raise ToolError(f"ripgrep error: {err[:500]}")
    else:
        flags = 0
        if cs is None:
            flags = 0 if any(ch.isupper() for ch in pattern) else re.I
        elif not _bool(args, "case_sensitive"):
            flags = re.I
        try:
            rx = re.compile(re.escape(pattern) if fixed else pattern, flags)
        except re.error as e:
            raise ToolError(f"Bad regex: {e}")
        files_iter = [base] if os.path.isfile(base) else None
        def iter_files():
            for folder, dirs, files in os.walk(base):
                dirs[:] = [d for d in dirs if (hidden or not d.startswith(".")) and d not in SKIP_DIRS
                           and not WS.is_blocked(os.path.join(folder, d))]
                for fn in files:
                    if not hidden and fn.startswith("."):
                        continue
                    yield os.path.join(folder, fn)
        deadline = time.time() + 30
        for fp in (files_iter or iter_files()):
            if WS.is_blocked(fp) or not os.path.isfile(fp):
                continue
            if os.path.islink(fp):
                real_fp = os.path.realpath(fp)
                if not WS.in_roots(real_fp) or WS.is_blocked(real_fp):
                    continue
            if globs:
                name = os.path.basename(fp)
                inc = [g for g in globs if not g.startswith("!")]
                exc = [g[1:] for g in globs if g.startswith("!")]
                if inc and not any(re.match(glob_to_regex(g), name) for g in inc):
                    continue
                if any(re.match(glob_to_regex(g), name) for g in exc):
                    continue
            try:
                if os.path.getsize(fp) > 10 * 1024 * 1024:
                    continue
                with open(fp, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            if b"\x00" in data[:8192]:
                continue
            for i, ln in enumerate(data.decode("utf-8", "replace").split("\n"), 1):
                if rx.search(ln):
                    lines.append(f"{fp}:{i}:{ln.rstrip()[:300]}")
                    matches += 1
                    if matches >= max_results:
                        truncated = True
                        break
            if truncated or time.time() > deadline:
                timed_out = not truncated
                truncated = True
                break
    if not lines and timed_out:
        return f"Search timed out for {pattern!r} under {base}; result incomplete, narrow the path/glob."
    if not lines:
        return f"No matches for {pattern!r} under {base}."
    text = f"{matches} match(es) for {pattern!r} under {base}:\n" + "\n".join(lines)
    if timed_out:
        text += "\n(search timed out; partial results, narrow the search with path/glob)"
    elif truncated:
        text += f"\n(stopped at {matches} matches; narrow the search with path/glob)"
    return clip(text, _out_limit(), "search results")


def _mutation_locked(fn):
    # Lock the entire read-modify-write operation, not merely the final replace.
    import functools
    @functools.wraps(fn)
    def locked(*args, **kwargs):
        with CHANGE_LOCK:
            return fn(*args, **kwargs)
    return locked


@_mutation_locked
def tool_write_file(args: dict) -> str:
    path = _mutation_path(args.get("path"))
    content = args.get("content")
    if not isinstance(content, str):
        raise ToolError("content (string) is required")
    if os.path.isdir(path):
        raise ToolError(f"{path} is a directory")
    parent = os.path.dirname(path)
    if not os.path.isdir(parent) and not _bool(args, "create_dirs", True):
        raise ToolError(f"Folder does not exist: {parent}")
    existed = os.path.isfile(path)
    _expect_revision(path, args.get("expected_revision"))
    before = _revision(path)
    old_text, bom = None, False
    if existed:
        try:
            raw = Path(path).read_bytes()
            before = hashlib.sha256(raw).hexdigest()
            old_text, bom = decode_text(raw)
        except UnicodeDecodeError:
            old_text = None
        if old_text is not None and newline_style(old_text) == "\r\n" and "\r\n" not in content:
            content = content.replace("\n", "\r\n")
    _expect_revision(path, args.get("expected_revision"))
    data = (b"\xef\xbb\xbf" if bom else b"") + content.encode("utf-8")
    ch = Change("write_file", f"{'overwrite' if existed else 'create'} {path}")
    try:
        it = ch.before_write(path, before)
        ch.mkdir(parent)
        ch.write_prepared(it, data, like=path if existed else None)
        ch.commit()
    except Exception as exc:
        return ch.abort(exc)
    nlines = content.count("\n") + (0 if (content.endswith("\n") or not content) else 1)
    msg = (f"{'Overwrote' if existed else 'Created'} {path} ({nlines} lines, {human_size(len(data))}). "
           f"change_id={ch.id}")
    if existed and old_text is not None:
        msg += "\n" + make_diff(old_text, content, path, 80)
    return ToolOutcome(msg, result_id=ch.id, revision=hashlib.sha256(data).hexdigest())


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _occurrence_lines(text: str, needle: str, limit: int = 10) -> str:
    found, start = [], 0
    while len(found) < limit:
        i = text.find(needle, start)
        if i < 0:
            break
        found.append(str(_line_of(text, i)))
        start = i + max(1, len(needle))
    return ", ".join(found)


def _closest_hint(text: str, needle: str) -> str:
    first = next((ln.strip() for ln in needle.splitlines() if ln.strip()), "")
    if not first:
        return ""
    lines = text.splitlines()
    if len(lines) > 20000:
        return ""
    stripped = [ln.strip() for ln in lines]
    best = difflib.get_close_matches(first, stripped, n=1, cutoff=0.6)
    if not best:
        return ""
    return f"\nMost similar line ({stripped.index(best[0]) + 1}): {best[0][:200]}"


_NUMBERED = re.compile(r"^\s*\d+\t")


@_mutation_locked
def tool_edit_file(args: dict) -> str:
    path = _mutation_path(args.get("path"))
    edits = args.get("edits")
    if edits is None and "old_text" in args:
        edits = [{"old_text": args.get("old_text"), "new_text": args.get("new_text", ""),
                  "replace_all": args.get("replace_all", False)}]
    if not isinstance(edits, list) or not edits:
        raise ToolError("Provide edits: [{old_text, new_text, replace_all?}]")
    if not os.path.isfile(path):
        raise ToolError(f"File not found: {path} (use write_file to create new files)")
    _expect_revision(path, args.get("expected_revision"))
    try:
        raw = Path(path).read_bytes()
        before = hashlib.sha256(raw).hexdigest()
        _expect_revision(path, args.get("expected_revision"))
        text, bom = decode_text(raw)
    except UnicodeDecodeError:
        raise ToolError("File is not valid UTF-8 text; refusing to edit it.")
    crlf = newline_style(text) == "\r\n"
    new = text
    report = []
    for i, ed in enumerate(edits, 1):
        if not isinstance(ed, dict):
            raise ToolError(f"Edit #{i} must be an object with old_text and new_text")
        old_t, new_t = ed.get("old_text"), ed.get("new_text", "")
        if not isinstance(old_t, str) or old_t == "":
            raise ToolError(f"Edit #{i}: old_text must be a non-empty string (to create a file use write_file)")
        if not isinstance(new_t, str):
            raise ToolError(f"Edit #{i}: new_text must be a string")
        if crlf:
            old_t = old_t.replace("\r\n", "\n").replace("\n", "\r\n")
            new_t = new_t.replace("\r\n", "\n").replace("\n", "\r\n")
        replace_all = _bool(ed, "replace_all")
        count = new.count(old_t)
        if count == 0:
            hint = _closest_hint(new, old_t)
            if all(_NUMBERED.match(ln) for ln in old_t.splitlines() if ln.strip()):
                hint += "\nIt looks like old_text contains line-number prefixes from read_file - remove them."
            raise ToolError(f"Edit #{i}: old_text not found in {path}. Nothing was changed.{hint}\n"
                            "Re-read the file and copy the text exactly (whitespace matters).")
        if count > 1 and not replace_all:
            raise ToolError(f"Edit #{i}: old_text occurs {count} times (lines {_occurrence_lines(new, old_t)}). "
                            "Include more surrounding lines to make it unique, or set replace_all=true. "
                            "Nothing was changed.")
        new = new.replace(old_t, new_t) if replace_all else new.replace(old_t, new_t, 1)
        report.append(f"#{i}: {count if replace_all else 1} replacement(s)")
    if new == text:
        return "No changes: new text is identical to the old text."
    if _bool(args, "dry_run"):
        return "Dry run - nothing written.\n" + make_diff(text, new, path)
    data = (b"\xef\xbb\xbf" if bom else b"") + new.encode("utf-8")
    ch = Change("edit_file", f"edit {path}")
    try:
        it = ch.before_write(path, before)
        ch.write_prepared(it, data, like=path)
        ch.commit()
    except Exception as exc:
        if not ch.items and isinstance(exc, ToolError):
            raise
        return ch.abort(exc)
    return ToolOutcome(f"Edited {path} ({', '.join(report)}). change_id={ch.id}\n" + make_diff(text, new, path),
                       result_id=ch.id, revision=hashlib.sha256(data).hexdigest())


def _refuse_protected_inside(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        inner = WS.protected_inside(path)
        if inner:
            raise ToolError(f"{path} contains hidden or read-only paths ({', '.join(inner[:3])}"
                            f"{'...' if len(inner) > 3 else ''}); ncodex will not move or delete it as a whole.")


def _check_tree_no_reparse(path):
    """Before a recursive copy/move, reject ambiguous links rather than following them."""
    import stat
    if not os.path.isdir(path):
        return
    pending=[path]
    visited=0
    while pending:
        directory=pending.pop()
        _recheck_mutation(directory)
        with os.scandir(directory) as entries:
            for entry in entries:
                visited+=1
                if visited>100000:
                    raise ToolError("Tree exceeds safe mutation scan limit; split into smaller operations.",
                                    error_code="tree_scan_limit")
                if WS.mode(entry.path)!="rw":
                    raise ToolError(f"Cannot mutate protected descendant: {entry.path}", error_code="permission_denied")
                info=entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode) or getattr(info,"st_file_attributes",0)&getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",0x400):
                    raise ToolError(f"Directory contains symbolic link or reparse point: {entry.path}",error_code="unsafe_path")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(entry.path)


@_mutation_locked
def tool_move_path(args: dict) -> str:
    src = _mutation_path(args.get("source"))
    dst = _mutation_path(args.get("destination"))
    if not os.path.lexists(src):
        raise ToolError(f"Source not found: {src}")
    if os.path.normcase(src) in {os.path.normcase(p) for p in WS.roots}:
        raise ToolError("Refusing to move a folder that is itself an access rule (open folder).")
    _refuse_protected_inside(src)
    if os.path.isdir(dst) and not os.path.islink(dst):
        dst = _mutation_path(os.path.join(dst, os.path.basename(src)))
    if src == dst:
        return "Source and destination are the same; nothing to do."
    if within(dst, src):
        raise ToolError("Cannot move a folder into itself.")
    if os.path.lexists(dst) and not _bool(args, "overwrite"):
        raise ToolError(f"Destination already exists: {dst} (pass overwrite=true to replace it)")
    if os.path.normcase(dst) in {os.path.normcase(p) for p in WS.roots}:
        raise ToolError("Cannot overwrite a workspace root.", error_code="permission_denied")
    _refuse_protected_inside(dst)
    ch = Change("move_path", f"move {src} -> {dst}")
    try:
        ch.mkdir(os.path.dirname(dst))
        ch.move(src, dst)
        ch.commit()
    except Exception as exc:
        return ch.abort(exc)
    return ToolOutcome(f"Moved {src} -> {dst}. change_id={ch.id}", result_id=ch.id)


def tool_file_outline(args: dict) -> str:
    import ast
    path = WS.resolve(args.get("path"), write=False)
    if not os.path.isfile(path):
        raise ToolError(f"Not a file: {path}")
    size = os.path.getsize(path)
    if size > 1_500_000:
        raise ToolError(f"File too large for outline ({size} bytes; max 1.5 MB).")
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    ext = Path(path).suffix.lower()
    flt = str(args.get("filter") or "").strip().lower()
    max_items = _int(args, "max_items", 200, 10, 1000)
    items: list[tuple[int, int | None, str]] = []

    if ext == ".py":
        try:
            tree = ast.parse(text)
            def _walk(nodes, indent=0):
                pref = "  " * indent
                for node in nodes:
                    if isinstance(node, ast.ClassDef):
                        items.append((node.lineno, getattr(node, "end_lineno", None), f"{pref}class {node.name}"))
                        _walk(node.body, indent + 1)
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        kw = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                        a_names = [a.arg for a in node.args.args[:6]]
                        if len(node.args.args) > 6:
                            a_names.append("...")
                        items.append((node.lineno, getattr(node, "end_lineno", None), f"{pref}{kw} {node.name}({', '.join(a_names)})"))
            _walk(tree.body)
        except SyntaxError:
            pass

    if not items:
        pats = []
        if ext in (".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs", ".html", ".htm"):
            pats = [
                re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\([^)]*\)"),
                re.compile(r"^\s*(?:export\s+)?class\s+([A-Za-z_$][\w$]*)"),
                re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"),
                re.compile(r"^\s*(?:export\s+)?(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)"),
            ]
        elif ext == ".rs":
            pats = [
                re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_][\w]*)"),
                re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|mod|type)\s+([A-Za-z_][\w]*)"),
                re.compile(r"^\s*impl(?:<[^>]*>)?\s+([^\{]+)"),
            ]
        elif ext == ".cs":
            pats = [
                re.compile(r"^\s*namespace\s+([\w.]+)"),
                re.compile(r"^\s*(?:public|private|protected|internal|static|sealed|abstract|partial|\s)*(?:class|struct|interface|enum|record)\s+([A-Za-z_][\w]*)"),
                re.compile(r"^\s*(?:public|private|protected|internal|static|virtual|override|async|\s)+[\w<>\[\],.?]+\s+([A-Za-z_][\w]*)\s*\([^;]*\)\s*(?:\{|$)"),
            ]
        elif ext == ".go":
            pats = [
                re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_][\w]*)\s*\("),
                re.compile(r"^\s*type\s+([A-Za-z_][\w]*)\s+(?:struct|interface)"),
            ]
        elif ext in (".md", ".markdown"):
            pats = [re.compile(r"^(#{1,4}\s+.+)$")]
        else:
            pats = [
                re.compile(r"^\s*(?:def|class|function|fn|func|struct|interface|enum)\s+([A-Za-z_][\w]*)"),
            ]
        for idx, ln in enumerate(lines, 1):
            for pat in pats:
                if pat.search(ln):
                    items.append((idx, None, ln.strip()[:110]))
                    break

    if flt:
        items = [it for it in items if flt in it[2].lower()]
    total = len(items)
    shown = items[:max_items]
    header = f"{path} ({len(lines)} lines, {total} symbols" + (f", showing {len(shown)}" if total > len(shown) else "") + ")"
    if not shown:
        return header + "\n(no symbols found)"
    out = [header]
    for s, e, label in shown:
        loc = f"L{s}-{e}" if e and e != s else f"L{s}"
        out.append(f"{loc:>10}  {label}")
    return "\n".join(out)


@_mutation_locked
def tool_delete_path(args: dict) -> str:
    path = _mutation_path(args.get("path"))
    if not os.path.lexists(path):
        raise ToolError(f"Not found: {path}")
    if os.path.normcase(path) in {os.path.normcase(p) for p in WS.roots}:
        raise ToolError("Refusing to delete a folder that is itself an access rule (open folder).")
    _refuse_protected_inside(path)
    if CFG.get("confirm_delete") and not _bool(args, "confirm"):
        raise ToolError(
            f"Подтверждение удаления включено в настройках ncodex. "
            f"Спроси у пользователя разрешение удалить {path}, затем вызови delete_path с confirm=true."
        )
    if os.path.isdir(path) and not os.path.islink(path) and os.listdir(path) and not _bool(args, "recursive"):
        raise ToolError(f"{path} is a non-empty folder; pass recursive=true to delete it with its contents.")
    ch = Change("delete_path", f"delete {path}")
    try:
        ch.delete(path)
        ch.commit()
    except Exception as exc:
        return ch.abort(exc)
    return ToolOutcome(f"Deleted {path} (kept in ncodex trash; undo_change with change_id={ch.id} restores it).", result_id=ch.id)


@_mutation_locked
def tool_make_dir(args: dict) -> str:
    path = _mutation_path(args.get("path"))
    if os.path.isdir(path):
        return f"Already exists: {path}"
    if os.path.lexists(path):
        raise ToolError(f"A file with this name already exists: {path}")
    ch = Change("make_dir", f"mkdir {path}")
    try:
        ch.mkdir(path)
        ch.commit()
    except Exception as exc:
        return ch.abort(exc)
    return ToolOutcome(f"Created folder {path}. change_id={ch.id}", result_id=ch.id)


def tool_list_changes(args: dict) -> str:
    limit = _int(args, "limit", 20, 1, 200)
    entries = load_journal()
    if not entries:
        return "No changes recorded yet."
    out = [f"{e.get('id')}  {e.get('time')}  {e.get('tool')}: {e.get('summary')}"
           + ("  [undone]" if e.get("undone") else " [" + e.get("undo_status","pending") + "]") for e in reversed(entries[-limit:])]
    return "Recent changes made through ncodex (newest first):\n" + "\n".join(out)


def _undo_guard(paths: list[str]) -> None:
    """Агент откатывает только то, что сейчас разрешено менять (правила могли поменяться)."""
    for p in paths:
        _recheck_mutation(p)
        m = WS.mode(p)
        if m != "rw":
            what = {"ro": "read-only", "hidden": "hidden", None: "outside the open folders"}[m]
            raise ToolError(f"Cannot undo: {p} is now {what} for the AI agent. Nothing was changed. "
                            "The user can undo it in the ncodex window (\u00abИзменения\u00bb / Changes tab).")


def tool_undo_change(args: dict) -> str:
    cid = args.get("change_id")
    return undo_change(str(cid).strip() if cid else None, _bool(args, "force"), guard=_undo_guard)


# ───────────────────────────── apply_patch (формат Codex) ─────────────────────────────
P_ADD, P_DEL, P_UPD, P_MOVE = "*** Add File: ", "*** Delete File: ", "*** Update File: ", "*** Move to: "
_UNIFIED_HUNK = re.compile(r"^-(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_PUNCT = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-",
                        "\u2014": "-", "\u2212": "-", "\u00a0": " ", "\u2026": "..."})


class PatchError(ToolError):
    pass


def _clean_diff_path(p: str):
    p = p.split("\t")[0].strip()
    if p == "/dev/null":
        return None
    if p.startswith(("a/", "b/")):
        p = p[2:]
    return p


def _unified_to_codex(lines: list[str]) -> list[str]:
    out = ["*** Begin Patch"]
    i, n = 0, len(lines)
    meta = ("index ", "new file mode", "deleted file mode", "similarity index", "rename from",
            "rename to", "old mode", "new mode", "dissimilarity index", "copy from", "copy to")
    while i < n:
        if lines[i].startswith("--- ") and i + 1 < n and lines[i + 1].startswith("+++ "):
            old, new = _clean_diff_path(lines[i][4:]), _clean_diff_path(lines[i + 1][4:])
            i += 2
            body = []
            while i < n and not lines[i].startswith("diff --git") and not (
                    lines[i].startswith("--- ") and i + 1 < n and lines[i + 1].startswith("+++ ")):
                body.append(lines[i])
                i += 1
            if old is None and new:
                out.append(P_ADD + new)
                out += ["+" + b[1:] for b in body if b.startswith("+")]
            elif new is None and old:
                out.append(P_DEL + old)
            elif old and new:
                out.append(P_UPD + old)
                if new != old:
                    out.append(P_MOVE + new)
                out += [b for b in body if not b.startswith(meta)]
            continue
        i += 1
    out.append("*** End Patch")
    return out


def _new_hunk() -> dict:
    return {"anchors": [], "lines": [], "eof": False, "hint": None}


def parse_patch(text: str) -> list[dict]:
    lines = text.replace("\r\n", "\n").strip("\n").split("\n")
    if lines and lines[0].lstrip().startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    if not any(ln.startswith(("*** Begin Patch", P_ADD, P_DEL, P_UPD)) for ln in lines):
        if any(ln.startswith("+++ ") for ln in lines) and any(ln.startswith("--- ") for ln in lines):
            lines = _unified_to_codex(lines)
        else:
            raise PatchError("Unrecognized patch format. Use '*** Begin Patch' ... '*** End Patch' "
                             "(Codex format) or a unified diff (---/+++/@@).")
    ops: list[dict] = []
    i, n = 0, len(lines)
    while i < n and not lines[i].startswith("*** "):
        i += 1
    while i < n:
        line = lines[i]
        s = line.strip()
        if s == "*** End Patch":
            break
        if s == "*** Begin Patch" or s == "":
            i += 1
            continue
        if line.startswith(P_ADD):
            path = line[len(P_ADD):].strip()
            i += 1
            content: list = []
            while i < n and not lines[i].startswith("*** "):
                ln = lines[i]
                if ln.startswith("+"):
                    content.append(ln[1:])
                elif ln == "":
                    content.append(None)  # «голая» пустая строка
                else:
                    raise PatchError(f"Add File {path}: every line must start with '+' (got {ln[:80]!r})")
                i += 1
            while content and content[-1] is None:  # хвост из пустых строк перед *** End Patch
                content.pop()
            ops.append({"op": "add", "path": path, "lines": ["" if x is None else x for x in content]})
        elif line.startswith(P_DEL):
            ops.append({"op": "delete", "path": line[len(P_DEL):].strip()})
            i += 1
        elif line.startswith(P_UPD):
            path = line[len(P_UPD):].strip()
            i += 1
            move_to = None
            if i < n and lines[i].startswith(P_MOVE):
                move_to = lines[i][len(P_MOVE):].strip()
                i += 1
            hunks: list[dict] = []
            cur = None
            while i < n:
                ln = lines[i]
                if ln.startswith("*** End of File"):
                    if cur is None:
                        cur = _new_hunk()
                        hunks.append(cur)
                    cur["eof"] = True
                    i += 1
                    continue
                if ln.startswith("*** "):
                    break
                if ln.startswith("@@"):
                    header = ln[2:].strip()
                    m = _UNIFIED_HUNK.match(header)
                    if cur is None or cur["lines"]:
                        cur = _new_hunk()
                        hunks.append(cur)
                    if m:
                        cur["hint"] = int(m.group(1))
                    elif header:
                        cur["anchors"].append(header)
                    i += 1
                    continue
                if cur is None:
                    cur = _new_hunk()
                    hunks.append(cur)
                if ln[:1] in (" ", "-", "+"):
                    cur["lines"].append((ln[0], ln[1:]))
                elif ln == "":
                    cur["lines"].append((" ", ""))
                elif ln.startswith("\\"):
                    pass  # "\ No newline at end of file"
                else:
                    raise PatchError(f"Update File {path}: line must start with ' ', '-', '+' or '@@' "
                                     f"(got {ln[:80]!r})")
                i += 1
            hunks = [h for h in hunks if h["lines"]]
            if not hunks and not move_to:
                raise PatchError(f"Update File {path}: no changes in this section")
            ops.append({"op": "update", "path": path, "move_to": move_to, "hunks": hunks})
        else:
            raise PatchError(f"Unexpected line in patch: {line[:100]!r}")
    if not ops:
        raise PatchError("The patch contains no file operations.")
    return ops


def _norms():
    return (lambda s: s, lambda s: s.rstrip(), lambda s: s.strip(), lambda s: s.strip().translate(_PUNCT))


def _find_block(lines: list[str], block: list[str], start: int, eof: bool, hint: int | None):
    nb = len(block)
    if nb == 0 or nb > len(lines):
        return None
    for norm in _norms():
        target = [norm(x) for x in block]
        if eof:
            idx = len(lines) - nb
            if idx >= start and [norm(x) for x in lines[idx:]] == target:
                return idx
        cands = []
        for idx in range(max(0, start), len(lines) - nb + 1):
            if norm(lines[idx]) == target[0] and [norm(x) for x in lines[idx:idx + nb]] == target:
                if hint is None:
                    return idx
                cands.append(idx)
        if cands:
            return min(cands, key=lambda k: abs(k - (hint - 1)))
    return None


def _find_anchor(lines: list[str], anchor: str, start: int):
    a = anchor.strip()
    for norm in _norms():
        na = norm(a)
        for idx in range(max(0, start), len(lines)):
            if norm(lines[idx]) == na:
                return idx
    for idx in range(max(0, start), len(lines)):
        if a and a in lines[idx]:
            return idx
    return None


def _trim_blank_context(hl):
    hl = list(hl)
    while hl and hl[0] == (" ", ""):
        hl.pop(0)
    while hl and hl[-1] == (" ", ""):
        hl.pop()
    return hl


def apply_hunks(lines: list[str], hunks: list[dict], name: str) -> list[str]:
    out = list(lines)
    pos = 0
    delta = 0
    for hn, h in enumerate(hunks, 1):
        variants = [h["lines"]]
        trimmed = _trim_blank_context(h["lines"])
        if trimmed != h["lines"] and trimmed:
            variants.append(trimmed)
        start = pos
        anchor_idx = None
        for anchor in h["anchors"]:
            a = _find_anchor(out, anchor, start)
            if a is None:
                a = _find_anchor(out, anchor, 0)
            if a is None:
                raise PatchError(f"{name}: hunk #{hn}: anchor line '@@ {anchor}' was not found in the file")
            anchor_idx = a
            start = a + 1
        hint = h["hint"] + delta if h["hint"] else None
        done = False
        for hl in variants:
            old = [t for k, t in hl if k in (" ", "-")]
            new = [t for k, t in hl if k in (" ", "+")]
            if not old:
                idx = start if h["anchors"] else len(out)
                out[idx:idx] = new
                pos = idx + len(new)
                delta += len(new)
                done = True
                break
            idx = None
            tries = [start]
            if anchor_idx is not None:
                tries.append(anchor_idx)
            tries += [pos, 0]
            for st in tries:
                idx = _find_block(out, old, st, h["eof"], hint)
                if idx is not None:
                    break
            if idx is not None:
                out[idx:idx + len(old)] = new
                pos = idx + len(new)
                delta += len(new) - len(old)
                done = True
                break
        if not done:
            old = [t for k, t in h["lines"] if k in (" ", "-")]
            preview = "\n".join("    " + x for x in old[:12])
            raise PatchError(f"{name}: hunk #{hn} does not match the current file. Expected lines:\n{preview}\n"
                             "Nothing was changed. Re-read the file (read_file) and rebuild the patch.")
    return out


@_mutation_locked
def tool_apply_patch(args: dict) -> str:
    patch = args.get("patch")
    if not isinstance(patch, str) or not patch.strip():
        raise ToolError("patch (string) is required")
    base = WS.resolve(args.get("base_dir")) if args.get("base_dir") else WS.roots[0]
    if not os.path.isdir(base):
        raise ToolError(f"base_dir is not a directory: {base}")
    ops = parse_patch(patch)
    planned = []
    expected = args.get("expected_revisions") or {}
    if not isinstance(expected, dict):
        raise ToolError("expected_revisions must be a mapping of paths to SHA256 revisions")
    expected = {os.path.normcase(_mutation_path(key,base=base)): rev for key,rev in expected.items()}
    seen: set[str] = set()
    for op in ops:
        p = _mutation_path(op["path"], base=base)
        key = os.path.normcase(p)
        _expect_revision(p,expected.get(key))
        if key in seen:
            raise PatchError(f"{op['path']} appears more than once in the patch; merge its sections")
        seen.add(key)
        if op["op"] == "add":
            if os.path.lexists(p):
                raise PatchError(f"Add File: {p} already exists (use Update File or write_file)")
            text = "\n".join(op["lines"]) + ("\n" if op["lines"] else "")
            planned.append({"kind": "add", "path": p, "data": text.encode("utf-8"), "old": None, "new": text, "before":"missing"})
        elif op["op"] == "delete":
            if not os.path.lexists(p):
                raise PatchError(f"Delete File: {p} does not exist")
            if os.path.isdir(p) and not os.path.islink(p):
                raise PatchError(f"Delete File works on files; use delete_path for folders ({p})")
            if CFG.get("confirm_delete") and not _bool(args,"confirm") and not _bool(args,"dry_run"):
                raise ToolError("Patch contains a file deletion; ask the user and pass confirm=true.")
            planned.append({"kind":"delete","path":p,"before":_revision(p)})
        else:
            if not os.path.isfile(p):
                raise PatchError(f"Update File: {p} not found")
            try:
                raw = Path(p).read_bytes()
                text, bom = decode_text(raw)
            except UnicodeDecodeError:
                raise PatchError(f"{p} is not UTF-8 text")
            lines, nl, trailing = split_lines(text)
            new_lines = apply_hunks(lines, op["hunks"], op["path"]) if op["hunks"] else lines
            new_text = join_lines(new_lines, nl, trailing or not lines)
            dest = _mutation_path(op["move_to"], base=base) if op.get("move_to") else p
            if dest != p:
                destkey = os.path.normcase(dest)
                _expect_revision(dest,expected.get(destkey))
                if destkey in seen:
                    raise PatchError(f"{dest} is used twice in the patch")
                seen.add(destkey)
                if os.path.lexists(dest):
                    raise PatchError(f"Move to: {dest} already exists")
            planned.append({"kind": "update", "path": p, "dest": dest, "old": text, "new": new_text,
                            "before":hashlib.sha256(raw).hexdigest(), "data": (b"\xef\xbb\xbf" if bom else b"") + new_text.encode("utf-8")})
    if expected.keys() - seen:
        raise ToolError("expected_revisions contains a path not used by the patch")
    summary = []
    for it in planned:
        if it["kind"] == "add":
            summary.append(f"A {it['path']}")
        elif it["kind"] == "delete":
            summary.append(f"D {it['path']}")
        else:
            summary.append(f"M {it['path']}" + (f" -> {it['dest']}" if it["dest"] != it["path"] else ""))
    diffs = []
    for it in planned:
        if it["kind"] == "update":
            diffs.append(make_diff(it["old"], it["new"], it["dest"], 120))
    if _bool(args, "dry_run"):
        return "Dry run OK - the patch applies cleanly. Would change:\n" + "\n".join(summary) + "\n\n" + "\n".join(diffs)
    ch = Change("apply_patch", "; ".join(summary))
    try:
        # Stage all backups/revisions before touching any target. Each step logs intent
        # and revalidates its revision immediately before the atomic per-file mutation.
        for it in planned:
            path = it["path"]
            _expect_revision(path,it["before"])
            _expect_revision(path,expected.get(os.path.normcase(path)))
            if it["kind"] == "delete":
                it["prepared_delete"] = ch.prepare_delete_file(path,it["before"])
            else:
                dest = it.get("dest",path)
                it["prepared_write"] = ch.before_write(dest,it["before"] if dest==path else "missing")
                if dest != path:
                    it["prepared_delete"] = ch.prepare_delete_file(path,it["before"])
        for it in planned:
            if it["kind"] == "delete":
                ch.delete_prepared(it["prepared_delete"])
            else:
                path = it["path"]
                dest = it.get("dest",path)
                ch.mkdir(os.path.dirname(dest))
                ch.write_prepared(it["prepared_write"],it["data"],like=path if it["kind"]=="update" else None)
                if dest != path:
                    ch.delete_prepared(it["prepared_delete"])
        ch.commit()
    except Exception as exc:
        if not ch.items and isinstance(exc,ToolError):
            raise
        return ch.abort(exc)
    text = f"Patch applied. change_id={ch.id}\n" + "\n".join(summary)
    if diffs:
        text += "\n\n" + "\n".join(diffs)
    return ToolOutcome(clip(text, _out_limit(), "diff"), result_id=ch.id, transaction_state="committed")


