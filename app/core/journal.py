"""ncodex module: File change journal, backups, rollback & CmdTrack."""
from __future__ import annotations

# ─────────────────────── журнал изменений и откат ───────────────────────
CFG: dict = {}
WS: Workspace = None  # type: ignore[assignment]
SANDBOX = {"ok": False, "why": "not checked"}
CHANGE_LOCK = threading.RLock()


def changes_dir() -> Path:
    return STATE_DIR / "changes"


def journal_path() -> Path:
    return changes_dir() / "journal.jsonl"


class Change:
    """Одна операция инструмента: бэкапы до изменения + запись в журнал."""

    def __init__(self, tool: str, summary: str):
        self.id = datetime.now().strftime("%m%d-%H%M%S-") + secrets.token_hex(2)
        self.tool = tool
        self.summary = summary
        self.items: list[dict] = []
        self.dir = changes_dir() / self.id

    def _slot(self, kind: str) -> str:
        self.dir.mkdir(parents=True, exist_ok=True)
        return str(self.dir / f"{len(self.items)}.{kind}")

    def before_write(self, path: str) -> None:
        if os.path.lexists(path):
            if os.path.isdir(path) and not os.path.islink(path):
                raise ToolError(f"{path} is a directory")
            slot = self._slot("bak")
            shutil.copy2(path, slot)
            self.items.append({"op": "write", "path": path, "backup": slot})
        else:
            self.items.append({"op": "write", "path": path, "backup": None})

    def delete(self, path: str) -> None:
        slot = self._slot("trash")
        shutil.move(path, slot)
        self.items.append({"op": "delete", "path": path, "trash": slot})

    def move(self, src: str, dst: str) -> None:
        backup = None
        if os.path.lexists(dst):
            backup = self._slot("trash")
            shutil.move(dst, backup)
        shutil.move(src, dst)
        self.items.append({"op": "move", "src": src, "dst": dst, "dst_backup": backup})

    def mkdir(self, path: str) -> None:
        missing = []
        p = path
        while p and not os.path.exists(p):
            missing.append(p)
            parent = os.path.dirname(p)
            if parent == p:
                break
            p = parent
        for d in reversed(missing):
            os.mkdir(d)
            self.items.append({"op": "mkdir", "path": d})

    def commit(self) -> None:
        if not self.items:
            return
        for it in self.items:
            if it["op"] == "write" and os.path.isfile(it["path"]):
                try:
                    it["after"] = sha256_file(it["path"])
                except OSError:
                    pass
        entry = {"id": self.id, "time": now_iso(), "tool": self.tool,
                 "summary": self.summary[:400], "items": self.items}
        changes_dir().mkdir(parents=True, exist_ok=True)
        with open(journal_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        BUS.emit("change", {"id": self.id})


def load_journal() -> list[dict]:
    entries, undone = [], set()
    try:
        with open(journal_path(), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if "undo" in e:
                    undone.add(e["undo"])
                else:
                    entries.append(e)
    except FileNotFoundError:
        pass
    for e in entries:
        e["undone"] = e.get("id") in undone
    return entries


def prune_changes(days: int) -> None:
    if not days or days <= 0:
        return
    cutoff = time.time() - days * 86400
    with CHANGE_LOCK:
        jp = journal_path()
        if not jp.exists():
            return
        keep, drop = [], set()
        for line in jp.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            try:
                ts = datetime.fromisoformat(e.get("time", "")).timestamp()
            except (TypeError, ValueError):
                ts = time.time()
            if "undo" not in e and ts < cutoff:
                drop.add(e.get("id"))
                continue
            keep.append((e, line))
        if not drop:
            return
        lines = [ln for e, ln in keep if e.get("undo") not in drop]
        for cid in drop:
            if isinstance(cid, str) and re.fullmatch(r"[0-9]{4}-[0-9]{6}-[0-9a-f]{4}", cid):
                shutil.rmtree(changes_dir() / cid, ignore_errors=True)
        tmp = jp.with_suffix(".tmp")
        tmp.write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
        os.replace(tmp, jp)


def _move_aside(path: str, change_dir: Path) -> None:
    change_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(path, str(change_dir / f"conflict-{secrets.token_hex(3)}-{os.path.basename(path)}"))


def undo_change(change_id: str | None, force: bool, guard=None) -> str:
    with CHANGE_LOCK:
        entries = load_journal()
        if change_id:
            match = [e for e in entries if e.get("id") == change_id]
            if not match:
                raise ToolError(f"Unknown change id: {change_id}. Use list_changes.")
            entry = match[0]
            if entry["undone"]:
                raise ToolError(f"Change {change_id} was already undone.")
        else:
            pending = [e for e in entries if not e["undone"]]
            if not pending:
                raise ToolError("Nothing to undo.")
            entry = pending[-1]
        items = entry.get("items") or []
        if guard:
            guard([it[k] for it in items if it.get("op") in ("write", "delete", "move", "mkdir")
                   for k in ("path", "src", "dst") if it.get(k)])
        problems = []
        for it in items:
            op = it.get("op")
            if op == "write":
                p = it["path"]
                if it.get("after"):
                    if not os.path.isfile(p) or sha256_file(p) != it["after"]:
                        problems.append(f"{p} was modified after this change")
                if it.get("backup") and not os.path.exists(it["backup"]):
                    problems.append(f"backup of {p} is missing")
            elif op == "delete":
                if os.path.lexists(it["path"]):
                    problems.append(f"{it['path']} exists again")
                if not os.path.lexists(it["trash"]):
                    problems.append(f"trash copy of {it['path']} is missing")
            elif op == "move":
                if not os.path.lexists(it["dst"]):
                    problems.append(f"{it['dst']} no longer exists")
                if os.path.lexists(it["src"]):
                    problems.append(f"{it['src']} exists again")
        if problems and not force:
            raise ToolError("Cannot undo safely:\n- " + "\n- ".join(problems)
                            + "\nNothing was changed. Re-run with force=true to overwrite anyway.")
        cdir = changes_dir() / entry["id"]
        done = []
        for it in reversed(items):
            op = it.get("op")
            try:
                if op == "write":
                    p = it["path"]
                    if (it.get("after") and os.path.isfile(p) and not os.path.islink(p)
                            and sha256_file(p) != it["after"]):
                        cdir.mkdir(parents=True, exist_ok=True)
                        kept = cdir / f"newer-{secrets.token_hex(3)}-{os.path.basename(p)}"
                        shutil.copy2(p, kept)
                        done.append(f"kept the newer version of {p} as {kept}")
                    if it.get("backup"):
                        if os.path.exists(it["backup"]):
                            restore_copy(it["backup"], p)
                            done.append(f"restored {p}")
                    elif os.path.isfile(p) or os.path.islink(p):
                        os.remove(p)
                        done.append(f"removed {p}")
                elif op == "delete":
                    p = it["path"]
                    if os.path.lexists(it["trash"]):
                        if os.path.lexists(p):
                            _move_aside(p, cdir)
                        os.makedirs(os.path.dirname(p), exist_ok=True)
                        shutil.move(it["trash"], p)
                        done.append(f"restored {p}")
                elif op == "move":
                    if os.path.lexists(it["dst"]):
                        if os.path.lexists(it["src"]):
                            _move_aside(it["src"], cdir)
                        shutil.move(it["dst"], it["src"])
                        done.append(f"moved back {it['dst']} -> {it['src']}")
                    if it.get("dst_backup") and os.path.lexists(it["dst_backup"]):
                        shutil.move(it["dst_backup"], it["dst"])
                        done.append(f"restored {it['dst']}")
                elif op == "mkdir":
                    try:
                        os.rmdir(it["path"])
                        done.append(f"removed empty folder {it['path']}")
                    except OSError:
                        pass
                elif op == "created":
                    p = it["path"]
                    if os.path.lexists(p):
                        dest = _trash_created(p, cdir)
                        done.append(f"moved {p} to ncodex trash ({dest})")
                elif op == "package":
                    done.append(_undo_package(it))
                elif op == "gone":
                    done.append(f"cannot bring back {it['path']} (the command deleted it, ncodex had no copy)")
            except OSError as ex:
                done.append(f"FAILED to revert {op} {it.get('path') or it.get('src')}: {ex}")
        with open(journal_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps({"undo": entry["id"], "time": now_iso()}) + "\n")
        BUS.emit("change", {"id": entry["id"], "undone": True})
        return f"Undid change {entry['id']} ({entry.get('summary', '')}):\n" + ("\n".join(done) or "(nothing to do)")



# ───────────────────────────── откат работы команд ─────────────────────────────
# Перед командой ncodex запоминает списки папок (только папки, с кэшем по mtime), после — сравнивает:
# всё новое в отслеживаемых папках (скачанное, распакованное, установленное в ~/Applications …) попадает
# в журнал изменений; при откате уходит в корзину ncodex. Пакеты pip/npm/pipx/cargo/flatpak/winget/scoop
# откатываются удалением, pacman/apt/choco/snap (нужны права администратора) — показываются пользователю.
TRACK_LOCK = threading.Lock()
DIRIDX: dict = {}
TRACK_MAX_DIRS = 80000
_PKG_SEP = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")
_PKG_WRAP = {"sudo", "doas", "pkexec", "env", "command", "exec", "nohup", "time", "run0"}


def _track_excluded() -> list[str]:
    ex = [str(STATE_DIR), str(SCREEN_PROFILE), os.path.join(str(HOME), ".cache"), str(changes_dir())]
    try:
        if CONFIG_DIR.name == APP:
            ex.append(str(CONFIG_DIR))
    except NameError:
        pass
    wl = globals().get("WIN_LOCAL")
    if IS_WIN and wl:
        ex.append(os.path.join(str(wl), APP))
    return [os.path.realpath(e) for e in ex]


def _track_skip(p: str, excl: list[str]) -> bool:
    if os.path.basename(p) in (".ncodex-trash",):
        return True
    return any(p == e or p.startswith(e + os.sep) for e in excl)


def _is_drive_root(p: str) -> bool:
    try:
        rp = os.path.realpath(p)
        return os.path.dirname(rp) == rp
    except OSError:
        return False


_TRACK_HEAVY_DIRS = {
    "Windows", "Program Files", "Program Files (x86)", "ProgramData",
    "$Recycle.Bin", "System Volume Information", "PerfLogs", "Recovery",
    "MSOCache", "SteamLibrary", "XboxGames", "WindowsApps",
}


def track_roots(cwd: str) -> list[tuple[str, int]]:
    H = str(HOME)
    cand = [(cwd, 1 if _is_drive_root(cwd) else 3)]
    try:
        cand += [(r, 1 if _is_drive_root(r) else 2) for r in WS.roots]
    except Exception:  # noqa: BLE001
        pass
    for n in ("Downloads", "Загрузки", "Desktop", "Рабочий стол", "Documents", "Документы", "Applications", "opt"):
        cand.append((os.path.join(H, n), 2))
    cand.append((H, 1))
    if IS_WIN:
        la, ap = os.environ.get("LOCALAPPDATA"), os.environ.get("APPDATA")
        if la:
            cand.append((os.path.join(la, "Programs"), 2))
        if ap:
            cand.append((os.path.join(ap, "Microsoft", "Windows", "Start Menu", "Programs"), 2))
        if os.environ.get("PUBLIC"):
            cand.append((os.path.join(os.environ["PUBLIC"], "Desktop"), 1))
    else:
        cand += [(os.path.join(H, ".local", "bin"), 1), (os.path.join(H, ".local", "share", "applications"), 1),
                 (os.path.join(H, ".local", "opt"), 2)]
    for x in CFG.get("track_dirs") or []:
        cand.append((expand(str(x)), 3))
    best: dict = {}
    for p, dep in cand:
        try:
            rp = os.path.realpath(p)
        except (OSError, ValueError):
            continue
        if os.path.isdir(rp) and dep > best.get(rp, -1):
            best[rp] = dep
    return sorted(best.items(), key=lambda kv: -kv[1])


def _dir_entry(d: str):
    try:
        st = os.lstat(d)
    except OSError:
        return None
    if not os.path.isdir(d) or os.path.islink(d):
        return None
    with TRACK_LOCK:
        idx = DIRIDX.get(d)
    if idx and idx[0] == st.st_mtime_ns:
        return idx
    names, subs = [], []
    try:
        with os.scandir(d) as it:
            for e in it:
                names.append(e.name)
                try:
                    if e.is_dir(follow_symlinks=False):
                        subs.append(e.name)
                except OSError:
                    pass
    except OSError:
        return None
    ent = (st.st_mtime_ns, frozenset(names), tuple(subs))
    with TRACK_LOCK:
        if len(DIRIDX) > 250000:
            DIRIDX.clear()
        DIRIDX[d] = ent
    return ent


def _track_scan(roots, base):
    """base=None: снимок «до» {папка: запись}; иначе — (созданное, исчезнувшее) относительно base."""
    deadline = time.monotonic() + float(CFG.get("track_budget_sec") or 0.6)
    excl = _track_excluded()
    snap, depth_seen, created, gone = {}, {}, [], []
    for root, depth in roots:
        stack = [(root, depth)]
        while stack:
            d, dep = stack.pop()
            if depth_seen.get(d, -1) >= dep:
                continue
            if time.monotonic() > deadline or len(depth_seen) > TRACK_MAX_DIRS:
                break
            depth_seen[d] = dep
            ent = snap.get(d) or _dir_entry(d)
            if ent is None:
                continue
            snap[d] = ent
            if base is not None:
                old = base.get(d)
                if old is None:
                    continue
                if old[0] != ent[0]:
                    for n in ent[1] - old[1]:
                        p = os.path.join(d, n)
                        if not _track_skip(p, excl):
                            created.append(p)
                    for n in old[1] - ent[1]:
                        p = os.path.join(d, n)
                        if not _track_skip(p, excl):
                            gone.append(p)
            if dep <= 0:
                continue
            for n in ent[2]:
                if n.startswith(".") or n in SKIP_DIRS or n in _TRACK_HEAVY_DIRS:
                    continue
                p = os.path.join(d, n)
                if _track_skip(p, excl) or (base is not None and p not in base):
                    continue
                stack.append((p, dep - 1))
    return snap if base is None else (created, gone)


def _pkg_names(tokens: list[str], takes_value=()) -> list[str]:
    out, skip = [], False
    for a in tokens:
        if skip:
            skip = False
            continue
        if a.startswith("-"):
            if a in takes_value:
                skip = True
            continue
        out.append(a)
    return out


def _pkg_installs(command: str) -> list[dict]:
    found = []
    for seg in _PKG_SEP.split(command or ""):
        try:
            t = shlex.split(seg, posix=not IS_WIN)
        except ValueError:
            t = seg.split()
        i = 0
        while i < len(t):
            if t[i] in _PKG_WRAP:
                i += 1
                while i < len(t) and t[i].startswith("-"):
                    i += 1
                continue
            if re.match(r"^[A-Za-z_]\w*=", t[i]):
                i += 1
                continue
            break
        t = [x.strip("'\"") for x in t[i:]]
        if not t:
            continue
        exe = os.path.basename(t[0]).lower()
        if exe.endswith(".exe"):
            exe = exe[:-4]
        a = t[1:]
        low = [x.lower() for x in a]
        rec = None
        if exe in ("pacman", "yay", "paru"):
            if any(re.fullmatch(r"-[yuw]*S[yuw]*", o) for o in a if not o.startswith("--")):
                n = _pkg_names(a)
                if n:
                    rec = (n, "sudo pacman -Rns " + " ".join(n), True)
        elif exe in ("apt", "apt-get", "dnf", "yum", "zypper") and "install" in low:
            n = _pkg_names(a[low.index("install") + 1:])
            if n:
                rec = (n, f"sudo {exe} remove " + " ".join(n), True)
        elif (re.fullmatch(r"pip[0-9.]*", exe) or (re.fullmatch(r"(python[0-9.]*|py)", exe) and low[:2] == ["-m", "pip"])
              or (exe == "uv" and low[:1] == ["pip"])) and "install" in low:
            k = low.index("install")
            rest = a[k + 1:]
            if not any(x in ("-r", "--requirement", "-e", "--editable") for x in rest):
                n = [re.split(r"[<>=!~;\[ @]", x)[0] for x in _pkg_names(rest, ("-t", "--target", "-i", "--index-url",
                     "--extra-index-url", "-f", "--find-links", "-c", "--constraint", "--python", "--prefix", "--root"))]
                n = [x for x in n if x and not re.search(r"[/\\]|\.(whl|zip|gz)$", x)]
                if n:
                    pre = " ".join(t[:k + 1])
                    rec = (n, f"{pre} uninstall " + ("" if exe == "uv" else "-y ") + " ".join(n), False)
        elif exe == "pipx" and low[:1] == ["install"]:
            n = _pkg_names(a[1:])
            if n:
                rec = (n, " && ".join(f"pipx uninstall {x}" for x in n), False)
        elif exe in ("npm", "pnpm", "bun") and ("-g" in low or "--global" in low) and low[:1] and low[0] in ("i", "install", "add"):
            n = [x if x.rfind("@") <= 0 else x[:x.rfind("@")] for x in _pkg_names(a[1:])]
            if n:
                rec = (n, f"{exe} {'uninstall' if exe == 'npm' else 'remove'} -g " + " ".join(n), False)
        elif exe == "yarn" and low[:2] == ["global", "add"]:
            n = _pkg_names(a[2:])
            if n:
                rec = (n, "yarn global remove " + " ".join(n), False)
        elif exe == "cargo" and low[:1] == ["install"]:
            n = _pkg_names(a[1:], ("--git", "--path", "--version", "--root", "--branch", "--tag", "--rev"))
            if n:
                rec = (n, "cargo uninstall " + " ".join(n), False)
        elif exe == "flatpak" and low[:1] == ["install"]:
            n = [x for x in _pkg_names(a[1:]) if "." in x and "/" not in x]
            if n:
                rec = (n, "flatpak uninstall -y " + ("--user " if "--user" in low else "") + " ".join(n), False)
        elif exe == "snap" and low[:1] == ["install"]:
            n = _pkg_names(a[1:])
            if n:
                rec = (n, "sudo snap remove " + " ".join(n), True)
        elif exe == "winget" and low[:1] in (["install"], ["add"]):
            pid = next((a[j + 1] for j, x in enumerate(low[:-1]) if x == "--id"), None)
            if pid:
                rec = ([pid], f"winget uninstall --id {pid} -e", False)
            else:
                n = _pkg_names(a[1:], ("--source", "-s", "--version", "-v", "--scope", "-l", "--location"))
                if n:
                    rec = (n, "winget uninstall " + " ".join(n), False)
        elif exe == "scoop" and low[:1] == ["install"]:
            n = _pkg_names(a[1:])
            if n:
                rec = (n, "scoop uninstall " + " ".join(n), False)
        elif exe == "choco" and low[:1] == ["install"]:
            n = _pkg_names(a[1:])
            if n:
                rec = (n, "choco uninstall -y " + " ".join(n), True)
        elif exe == "brew" and low[:1] == ["install"]:
            n = _pkg_names(a[1:])
            if n:
                rec = (n, "brew uninstall " + " ".join(n), False)
        if rec:
            found.append({"op": "package", "path": f"{exe}: " + " ".join(rec[0]), "manager": exe,
                          "pkgs": rec[0], "undo_cmd": rec[1], "root": rec[2]})
    return found


class CmdTrack:
    """Что команда (или программа на экране агента) создала — для отката."""

    def __init__(self, command: str, cwd: str):
        self.command, self.cwd, self.base, self.roots = command, cwd, {}, []
        self.on = bool(CFG.get("track_commands", True)) and command_mode() != "off"
        if self.on:
            try:
                self.roots = track_roots(cwd)
                self.base = _track_scan(self.roots, None)
            except Exception as e:  # noqa: BLE001
                log(f"отслеживание команды не удалось: {e}")
                self.on = False

    def finish(self, rc, label: str = "") -> str:
        if not self.on:
            return ""
        self.on = False
        try:
            created, gone = _track_scan(self.roots, self.base)
        except Exception as e:  # noqa: BLE001
            log(f"отслеживание команды не удалось: {e}")
            created, gone = [], []
        items = []
        for p in sorted(set(created))[:3000]:
            try:
                st = os.lstat(p)
            except OSError:
                continue
            isdir = os.path.isdir(p) and not os.path.islink(p)
            items.append({"op": "created", "path": p, "dir": isdir, "size": None if isdir else st.st_size,
                          "mtime": st.st_mtime_ns})
        for p in sorted(set(gone))[:500]:
            items.append({"op": "gone", "path": p})
        if rc == 0:
            try:
                items += _pkg_installs(self.command)
            except Exception:  # noqa: BLE001
                pass
        if not items:
            return ""
        with CHANGE_LOCK:
            ch = Change("run_command", (label + ": " if label else "") + "$ " + self.command[:300])
            ch.items = items
            ch.commit()
        nc = sum(1 for i in items if i["op"] == "created")
        ng = sum(1 for i in items if i["op"] == "gone")
        pk = [i["path"] for i in items if i["op"] == "package"]
        parts = ([f"created {nc} new item(s) in tracked folders"] if nc else []) + \
                ([f"removed {ng} item(s) (cannot be restored)"] if ng else []) + \
                (["installed " + "; ".join(pk)] if pk else [])
        return (f"\n[ncodex: change_id={ch.id} - this command " + ", ".join(parts)
                + ". undo_change(change_id) or undo_all rolls it back]")


def track_job(job, tr) -> None:
    if not tr or not tr.on:
        return

    def watch():
        try:
            job.proc.wait()
        except Exception:  # noqa: BLE001
            pass
        try:
            tr.finish(job.proc.returncode, job.id)
        except Exception as e:  # noqa: BLE001
            log(f"отслеживание {job.id} не удалось: {e}")

    th = threading.Thread(target=watch, daemon=True)
    th.start()
    job._track = th


def _trash_created(p: str, cdir: Path) -> str:
    cdir.mkdir(parents=True, exist_ok=True)
    dest = str(cdir / f"created-{secrets.token_hex(3)}-{os.path.basename(p)}")
    try:
        same = os.lstat(p).st_dev == os.stat(str(cdir)).st_dev
    except OSError:
        same = True
    if not same:    # другой диск: не копируем гигабайты, а прячем рядом
        side = os.path.join(os.path.dirname(p), ".ncodex-trash")
        os.makedirs(side, exist_ok=True)
        dest = os.path.join(side, f"{secrets.token_hex(3)}-{os.path.basename(p)}")
    shutil.move(p, dest)
    return dest


def _undo_package(it: dict) -> str:
    cmd = it.get("undo_cmd") or ""
    what = it.get("path") or "package"
    if not cmd:
        return f"{what}: no uninstall command known"
    if it.get("root"):
        return f"{what}: needs administrator rights - run it yourself: {cmd}"
    if command_mode() == "off":
        return f"{what}: shell commands are off - run it yourself: {cmd}"
    try:
        r = run_sync(cmd, str(HOME), 300)
    except Exception as e:  # noqa: BLE001
        return f"FAILED to uninstall {what} ({cmd}): {e}"
    lines = r.split("\n")
    status = lines[1] if len(lines) > 1 else r
    return f"uninstalled {what}: {cmd} {status}"


def _since_cutoff(since):
    s = str(since or "").strip()
    sl = s.lower()
    if not s or sl in ("all", "everything", "всё", "все"):
        return None
    if sl in ("today", "сегодня"):
        return datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    m = re.fullmatch(r"(\d+)\s*(m|min|h|d)", sl)
    if m:
        return time.time() - int(m.group(1)) * {"m": 60, "min": 60, "h": 3600, "d": 86400}[m.group(2)]
    if re.fullmatch(r"[0-9]{4}-[0-9]{6}-[0-9a-f]{4}", sl):
        return ("id", sl)
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        raise ToolError("since must be 'all', 'today', a duration like 30m / 2h / 1d, an ISO time or a change_id")


def _pending_since(since) -> list[dict]:
    entries = [e for e in load_journal() if not e["undone"]]
    c = _since_cutoff(since)
    if isinstance(c, tuple):
        ids = [e.get("id") for e in entries]
        if c[1] not in ids:
            raise ToolError(f"Unknown or already undone change id: {c[1]}")
        return entries[ids.index(c[1]):]
    if c is None:
        return entries
    out = []
    for e in entries:
        try:
            ts = datetime.fromisoformat(e.get("time", "")).timestamp()
        except (TypeError, ValueError):
            ts = 0
        if ts >= c:
            out.append(e)
    return out


def _running_jobs() -> list:
    with JOBS_LOCK:
        return [j for j in JOBS.values() if j.proc.poll() is None]


def undo_all_preview(since=None) -> dict:
    es = _pending_since(since)
    return {"count": len(es), "jobs": [j.id for j in _running_jobs()],
            "lines": [f"{e.get('time', '')[:16].replace('T', ' ')}  {e.get('summary', '')[:150]}" for e in reversed(es)]}


def undo_all(since=None, force: bool = False, guard=None, stop_jobs: bool = True) -> str:
    out = []
    if stop_jobs:
        js = _running_jobs()
        for j in js:
            try:
                j.stop()
                out.append(f"stopped {j.id}: {j.command[:120]}")
            except Exception as e:  # noqa: BLE001
                out.append(f"could not stop {j.id}: {e}")
        for j in js:
            th = getattr(j, "_track", None)
            if th:
                th.join(timeout=20)
    es = _pending_since(since)
    if not es:
        if out:
            return "Nothing in the change journal to undo.\n" + "\n".join(out)
        raise ToolError("Nothing to undo.")
    ok = skipped = 0
    for e in reversed(es):
        try:
            out.append(undo_change(e["id"], force, guard))
            ok += 1
        except ToolError as ex:
            out.append(f"SKIPPED {e['id']} ({e.get('summary', '')[:120]}): {ex}")
            skipped += 1
    head = f"Rolled back {ok} of {len(es)} changes" + (
        f", {skipped} skipped (files changed since - repeat with force=true to revert them anyway)" if skipped else "")
    return head + ".\n\n" + "\n\n".join(out)


def tool_undo_all(args: dict) -> str:
    since = args.get("since")
    if _bool(args, "dry_run"):
        p = undo_all_preview(since)
        if not p["count"] and not p["jobs"]:
            return "Nothing to undo."
        return (f"{p['count']} change(s) would be rolled back (newest first):\n" + "\n".join(p["lines"][:200])
                + (f"\nRunning jobs that would be stopped: {', '.join(p['jobs'])}" if p["jobs"] else ""))
    return undo_all(since, _bool(args, "force"), guard=_undo_guard, stop_jobs=_bool(args, "stop_jobs", True))


