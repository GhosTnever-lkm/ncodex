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



def _append_journal(record):
    changes_dir().mkdir(parents=True, exist_ok=True)
    with open(journal_path(), "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


class Change:
    """Recoverable intent log. Regular file writes are prepared and revision checked."""
    def __init__(self, tool: str, summary: str):
        self.id = datetime.now().strftime("%m%d-%H%M%S-") + secrets.token_hex(8)
        self.tool = tool
        self.summary = summary
        self.items: list[dict] = []
        self.dir = changes_dir() / self.id
        self.state = "prepared"
        self._apply_order = 0

    def _entry(self):
        return {"id": self.id, "time": now_iso(), "tool": self.tool,
                "summary": self.summary[:400], "items": self.items,
                "transaction_state": self.state}

    def _persist(self):
        if self.items:
            self.dir.mkdir(parents=True, exist_ok=True)
            atomic_write(str(self.dir / "pending.json"),
                         json.dumps(self._entry(), ensure_ascii=False).encode("utf-8"))

    def _applying(self, it):
        self._apply_order += 1
        it["apply_order"] = self._apply_order
        it["state"] = "applying"
        self._persist()

    def _slot(self, kind: str) -> str:
        self.dir.mkdir(parents=True, exist_ok=True)
        return str(self.dir / f"{len(self.items)}.{kind}")

    def before_write(self, path: str, expected=None) -> dict:
        _recheck_mutation(path)
        current = _revision(path)
        if expected is not None:
            _expect_revision(path, expected)
        slot = None
        if current != "missing":
            slot = self._slot("bak")
            shutil.copy2(path, slot)
            if sha256_file(slot) != current:
                raise ToolError(f"File changed during backup: {path}", error_code="revision_conflict", retryable=True)
        it = {"op": "write", "path": path, "backup": slot, "before": current, "state": "prepared"}
        self.items.append(it)
        self._persist()
        return it

    def write_prepared(self, it: dict, data: bytes, like=None) -> None:
        path = it["path"]
        _recheck_mutation(path)
        _expect_revision(path, it["before"])
        it["after"] = hashlib.sha256(data).hexdigest()
        self._applying(it)
        _recheck_mutation(path)
        _expect_revision(path, it["before"])
        def verify():
            _recheck_mutation(path)
            _expect_revision(path,it["before"])
        atomic_write(path, data, like=like, verify=verify)
        it["state"] = "applied"
        self._persist()

    def prepare_delete_file(self, path, expected=None):
        _recheck_mutation(path)
        revision = _revision(path)
        _expect_revision(path,expected)
        if expected is not None and revision != expected:
            raise ToolError(f"File changed before deletion: {path}", error_code="revision_conflict", retryable=True)
        if revision == "missing":
            raise ToolError(f"File not found: {path}")
        slot = self._slot("trash")
        shutil.copy2(path, slot)
        if sha256_file(slot) != revision:
            raise ToolError(f"File changed during backup: {path}", error_code="revision_conflict", retryable=True)
        it = {"op": "delete", "path": path, "trash": slot, "before": revision, "state": "prepared",
              "backup_copy": True}
        self.items.append(it)
        self._persist()
        return it

    def delete_prepared(self, it):
        path = it["path"]
        _recheck_mutation(path)
        _expect_revision(path, it["before"])
        self._applying(it)
        _recheck_mutation(path)
        _expect_revision(path, it["before"])
        os.unlink(path)
        it["state"] = "applied"
        self._persist()

    def delete(self, path: str) -> None:
        _recheck_mutation(path)
        if os.path.isfile(path):
            self.delete_prepared(self.prepare_delete_file(path))
            return
        _refuse_protected_inside(path)
        _check_tree_no_reparse(path)
        slot = self._slot("trash")
        it = {"op": "delete", "path": path, "trash": slot, "state": "applying"}
        self.items.append(it)
        self._applying(it)
        _recheck_mutation(path)
        _refuse_protected_inside(path)
        shutil.move(path, slot)
        it["state"] = "applied"
        self._persist()

    def move(self, src: str, dst: str) -> None:
        _recheck_mutation(src)
        _recheck_mutation(dst)
        _refuse_protected_inside(src)
        _refuse_protected_inside(dst)
        _check_tree_no_reparse(src)
        _check_tree_no_reparse(dst)
        backup = self._slot("trash") if os.path.lexists(dst) else None
        it = {"op": "move", "src": src, "dst": dst, "dst_backup": backup, "state": "applying"}
        self.items.append(it)
        self._applying(it)
        if backup:
            _recheck_mutation(dst)
            shutil.move(dst, backup)
            it["dst_saved"] = True
            self._persist()
        _recheck_mutation(src)
        _recheck_mutation(dst)
        if os.path.lexists(dst):
            raise ToolError(f"Move destination appeared concurrently: {dst}", error_code="revision_conflict")
        shutil.move(src, dst)
        it["state"] = "applied"
        if os.path.isfile(dst):
            it["after"] = _revision(dst)
        else:
            it["after_stat"] = list(_path_stamp(dst))
        self._persist()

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
            _recheck_mutation(d)
            it = {"op": "mkdir", "path": d, "state": "applying"}
            self.items.append(it)
            self._applying(it)
            _recheck_mutation(d)
            os.mkdir(d)
            it["state"] = "applied"
            self._persist()

    def commit(self) -> None:
        if not self.items:
            return
        self.state = "committed"
        self.items.sort(key=lambda item:item.get("apply_order",0))
        self._persist()
        _append_journal(self._entry())
        # Completed records are authoritative; leftover intents after a crash are harmless.
        try:
            (self.dir / "pending.json").unlink(missing_ok=True)
        except OSError:
            pass
        BUS.emit("change", {"id": self.id})

    def abort(self, error):
        """Revert confirmed mutations in reverse order; never guess after an uncertain I/O."""
        failures = []
        for it in sorted(self.items,key=lambda item:item.get("apply_order",0),reverse=True):
            try:
                if it["state"] == "prepared":
                    continue
                if it["state"] == "applying":
                    # Atomic file replacement/delete can be classified from the revision.
                    if it["op"] == "write":
                        _recheck_mutation(it["path"])
                        rev = _revision(it["path"])
                        if rev == it.get("before"):
                            it["state"] = "reverted"
                            continue
                        if rev != it.get("after"):
                            raise OSError("file changed concurrently; cannot determine outcome")
                    elif it["op"] == "delete" and it.get("backup_copy"):
                        _recheck_mutation(it["path"])
                        rev = _revision(it["path"])
                        if rev == it["before"]:
                            it["state"] = "reverted"
                            continue
                        if rev != "missing":
                            raise OSError("delete outcome is uncertain")
                    elif it["op"] == "mkdir" and not os.path.lexists(it["path"]):
                        it["state"] = "reverted"
                        continue
                    elif it["op"] == "move" and it.get("dst_saved") and os.path.lexists(it["src"]) and not os.path.lexists(it["dst"]):
                        _recheck_mutation(it["dst"])
                        shutil.move(it["dst_backup"], it["dst"])
                        it["state"] = "reverted"
                        continue
                    else:
                        raise OSError("operation outcome uncertain")
                for key in ("path", "src", "dst"):
                    if it.get(key):
                        _recheck_mutation(it[key])
                _undo_one(it, self.dir, False)
                it["state"] = "reverted"
            except Exception as exc:
                it["state"] = "rollback_failed"
                failures.append(f"{it.get('path') or it.get('dst')}: {exc}")
        self.state = "rollback_failed" if failures else "rolled_back"
        try:
            self._persist()
            _append_journal(self._entry())
            if not failures:
                (self.dir / "pending.json").unlink(missing_ok=True)
        except OSError as exc:
            failures.append(f"Could not record rollback: {exc}")
        cause = getattr(error,"status",{}).get("error_code")
        code = "rollback_failed" if failures else "transaction_rolled_back"
        msg = f"{error}. " + ("Rollback incomplete: " + "; ".join(failures) if failures else "All applied steps rolled back.")
        return ToolOutcome(msg, ok=False, error_code=code, retryable=not failures,
                           outcome_unknown=bool(failures), result_id=self.id,
                           transaction_state=code, cause_error_code=cause)


def load_journal() -> list[dict]:
    entries, undone, progress = [], set(), {}
    try:
        with open(journal_path(), encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if "undo_step" in e:
                    progress.setdefault(e["undo_step"], {})[str(e["index"])] = e.get("status", "unknown")
                elif "undo" in e:
                    undone.add(e["undo"])
                elif isinstance(e, dict) and e.get("id"):
                    entries.append(e)
    except FileNotFoundError:
        pass
    seen = {e.get("id") for e in entries}
    # Crash between intent and journal commit: expose it, do not silently replay.
    if changes_dir().is_dir():
        for pending in changes_dir().glob("*/pending.json"):
            if pending.parent.name in seen:
                continue
            try:
                e = json.loads(pending.read_text(encoding="utf-8"))
                if e.get("id") == pending.parent.name:
                    e["transaction_state"] = "interrupted"
                    entries.append(e)
            except (OSError, ValueError):
                pass
    for e in entries:
        cid = e.get("id")
        e["undone"] = cid in undone or e.get("transaction_state") == "rolled_back"
        e["undo_progress"] = progress.get(cid, {})
        e["undo_status"] = ("undone" if e["undone"] else "partial" if e["undo_progress"] else
                            "recovery_required" if e.get("transaction_state") in ("interrupted", "rollback_failed") else "pending")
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
        records = []
        for line in jp.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
                if isinstance(e,dict): records.append((e,line))
            except json.JSONDecodeError:
                continue
        final = {e.get("undo") for e,_ in records if "undo" in e}
        partial = {e.get("undo_step") for e,_ in records if "undo_step" in e} - final
        for e,line in records:
            try:
                ts = datetime.fromisoformat(e.get("time", "")).timestamp()
            except (TypeError, ValueError):
                ts = time.time()
            if "undo" not in e and "undo_step" not in e and ts < cutoff and e.get("id") not in partial and e.get("transaction_state") not in ("interrupted", "rollback_failed"):
                drop.add(e.get("id"))
                continue
            keep.append((e, line))
        if not drop:
            return
        lines = [ln for e,ln in keep if e.get("undo") not in drop and e.get("undo_step") not in drop]
        atomic_write(str(jp), "".join(ln+"\n" for ln in lines).encode("utf-8"))
        for cid in drop:
            if isinstance(cid,str) and re.fullmatch(r"[0-9]{4}-[0-9]{6}-[0-9a-f]{4,16}",cid):
                shutil.rmtree(changes_dir()/cid,ignore_errors=True)


def _move_aside(path: str, change_dir: Path) -> None:
    change_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(path, str(change_dir / f"conflict-{secrets.token_hex(3)}-{os.path.basename(path)}"))



def _path_stamp(path):
    st = os.lstat(path)
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _item_paths(it):
    if it.get("op") in ("write", "delete", "move", "mkdir", "created"):
        return [it[k] for k in ("path", "src", "dst") if it.get(k)]
    return []


def _undo_conflicts(it):
    op = it.get("op")
    if op == "write":
        path = it["path"]
        if it.get("after") and (not os.path.isfile(path) or _revision(path) != it["after"]):
            return f"{path} was modified after this change"
        if it.get("backup") and not os.path.exists(it["backup"]):
            return f"backup of {path} is missing"
    elif op == "delete":
        if os.path.lexists(it["path"]):
            return f"{it['path']} exists again"
        if not os.path.lexists(it["trash"]):
            return f"trash copy of {it['path']} is missing"
    elif op == "move":
        if not os.path.lexists(it["dst"]):
            return f"{it['dst']} no longer exists"
        if os.path.lexists(it["src"]):
            return f"{it['src']} exists again"
        if it.get("after") and (not os.path.isfile(it["dst"]) or _revision(it["dst"]) != it["after"]):
            return f"{it['dst']} was modified after this change"
        if it.get("after_stat") and list(_path_stamp(it["dst"])) != it["after_stat"]:
            return f"{it['dst']} changed after this move"
        if it.get("dst_backup") and not os.path.lexists(it["dst_backup"]):
            return f"backup of destination {it['dst']} is missing"
    elif op == "created" and os.path.lexists(it["path"]) and not it.get("dir"):
        st = os.lstat(it["path"])
        if st.st_size != it.get("size", st.st_size) or st.st_mtime_ns != it.get("mtime", st.st_mtime_ns):
            return f"{it['path']} changed after the command"
    return None


def _undo_one(it, cdir, force, guard=None, move_back_done=False, on_move_back=None):
    op = it.get("op")
    paths = _item_paths(it)
    for p in paths:
        _reject_reparse(p)
    if guard:
        guard(paths)
    conflict = _undo_conflicts(it) if not move_back_done else None
    if conflict and not force:
        raise ToolError("Cannot undo safely: " + conflict + ". Re-run with force=true only after reviewing.",
                        error_code="revision_conflict", retryable=True)
    if op == "write":
        path = it["path"]
        if it.get("after") and os.path.isfile(path) and _revision(path) != it["after"]:
            cdir.mkdir(parents=True, exist_ok=True)
            kept = cdir / f"newer-{secrets.token_hex(3)}-{os.path.basename(path)}"
            shutil.copy2(path, kept)
        if it.get("backup"):
            if not os.path.exists(it["backup"]):
                raise OSError(f"Missing backup of {path}")
            _reject_reparse(path)
            if guard:
                guard([path])
            restore_copy(it["backup"], path)
            return f"restored {path}"
        if os.path.lexists(path):
            if not os.path.isfile(path):
                raise OSError(f"Not a regular file: {path}")
            os.remove(path)
        return f"removed {path}"
    if op == "delete":
        path = it["path"]
        if not os.path.lexists(it["trash"]):
            raise OSError(f"Missing trash copy of {path}")
        if os.path.lexists(path):
            if not force:
                raise OSError(f"{path} exists again")
            if guard:
                _refuse_protected_inside(path)
            _move_aside(path, cdir)
        if it.get("backup_copy"):
            restore_copy(it["trash"], path)
        else:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            shutil.move(it["trash"], path)
        return f"restored {path}"
    if op == "move":
        if not move_back_done:
            if not os.path.lexists(it["dst"]):
                raise OSError(f"Missing moved item {it['dst']}")
            if guard:
                _refuse_protected_inside(it["dst"])
                _check_tree_no_reparse(it["dst"])
            if os.path.lexists(it["src"]):
                if not force:
                    raise OSError(f"{it['src']} exists again")
                if guard:
                    _refuse_protected_inside(it["src"])
                _move_aside(it["src"], cdir)
            shutil.move(it["dst"], it["src"])
            if on_move_back:
                on_move_back()
        if it.get("dst_backup"):
            if os.path.lexists(it["dst"]):
                raise OSError(f"{it['dst']} now exists; not overwriting during retry")
            if not os.path.lexists(it["dst_backup"]):
                raise OSError(f"Missing moved destination backup {it['dst']}")
            shutil.move(it["dst_backup"], it["dst"])
        return f"moved back {it['dst']} -> {it['src']}"
    if op == "mkdir":
        try:
            os.rmdir(it["path"])
        except FileNotFoundError:
            pass
        return f"removed empty folder {it['path']}"
    if op == "created":
        if os.path.lexists(it["path"]):
            if guard:
                _refuse_protected_inside(it["path"])
                _check_tree_no_reparse(it["path"])
            dest = _trash_created(it["path"], cdir)
            return f"moved {it['path']} to ncodex trash ({dest})"
        return f"{it['path']} already absent"
    if op == "package":
        out = _undo_package(it)
        if not getattr(out, "status", {}).get("ok", False):
            raise ToolError(str(out), error_code="package_undo_failed",
                            outcome_unknown=getattr(out,"status",{}).get("outcome_unknown",False))
        return str(out)
    if op == "gone":
        raise OSError(f"Cannot bring back {it['path']} (the command deleted it without a backup)")
    raise OSError(f"Unknown undo operation {op}")


def undo_change(change_id: str | None, force: bool, guard=None) -> str:
    with CHANGE_LOCK:
        entries = load_journal()
        if change_id:
            match = [e for e in entries if e.get("id") == change_id]
            if not match:
                raise ToolError(f"Unknown change id: {change_id}. Use list_changes.")
            entry = match[-1]
            if entry["undone"]:
                raise ToolError(f"Change {change_id} was already undone.")
        else:
            pending = [e for e in entries if not e["undone"]]
            if not pending:
                raise ToolError("Nothing to undo.")
            entry = pending[-1]
        cid = entry["id"]
        if entry.get("transaction_state") in ("interrupted", "rollback_failed"):
            raise ToolError(f"Change {cid} requires manual reconciliation of the transaction journal. Do not replay automatically.",
                            error_code="recovery_required", outcome_unknown=True, result_id=cid)
        items = entry.get("items") or []
        progress = dict(entry.get("undo_progress") or {})
        indexes = [i for i in range(len(items)) if progress.get(str(i)) != "done"]
        if any(progress.get(str(i)) in ("started", "unknown") for i in indexes):
            raise ToolError("An earlier undo was interrupted with unknown outcome. Review the journal before retrying.",
                            error_code="recovery_required", outcome_unknown=True, result_id=cid)
        # Preflight all remaining steps; preserve successful reversals from an earlier attempt.
        for i in indexes:
            it = items[i]
            if guard:
                guard(_item_paths(it))
            for p in _item_paths(it):
                _reject_reparse(p)
            conflict = _undo_conflicts(it) if progress.get(str(i)) != "move_back_done" else None
            if conflict and not force:
                raise ToolError("Cannot undo safely: " + conflict + ". Nothing was changed. Re-run with force=true only after review.",
                                error_code="revision_conflict", retryable=True, result_id=cid)
        cdir = changes_dir() / cid
        done, failed = [], []
        def step(i,status):
            _append_journal({"undo_step":cid,"index":i,"status":status,"time":now_iso()})
            progress[str(i)] = status
        for i in reversed(indexes):
            it = items[i]
            moved = progress.get(str(i)) == "move_back_done"
            try:
                if not moved:
                    step(i,"started")
                detail = _undo_one(it, cdir, force, guard, moved,
                                   lambda: step(i,"move_back_done"))
                step(i,"done")
                done.append(detail)
            except (OSError, ToolError) as ex:
                status = getattr(ex, "status", {})
                # File replacement is atomic; a failed operation can retry only after
                # fresh preflight. Non-atomic moves/packages can have unknown results.
                mark = "move_back_done" if progress.get(str(i)) == "move_back_done" else (
                    "unknown" if status.get("outcome_unknown") or it.get("op") in ("move","package") else "failed")
                step(i,mark)
                failed.append(f"FAILED to revert {it.get('op')} {it.get('path') or it.get('src')}: {ex}")
        if failed:
            BUS.emit("change", {"id":cid,"undone":False,"undo_status":"partial"})
            unknown = "unknown" in progress.values()
            return ToolOutcome(f"Partially undid change {cid}:\n" + "\n".join(done + failed),
                               ok=False, error_code="partial_undo", retryable=not unknown,
                               outcome_unknown=unknown, result_id=cid, undo_progress=progress)
        _append_journal({"undo":cid,"time":now_iso()})
        BUS.emit("change", {"id":cid,"undone":True})
        return ToolOutcome(f"Undid change {cid} ({entry.get('summary', '')}):\n" + ("\n".join(done) or "(nothing to do)"),
                           result_id=cid, undo_progress=progress)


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
    def failed(message, unknown=False):
        return ToolOutcome(message, ok=False, error_code="package_undo_failed", outcome_unknown=unknown)
    if not cmd:
        return failed(f"{what}: no uninstall command known")
    if it.get("root"):
        return failed(f"{what}: administrator rights needed; uninstall manually: {cmd}")
    if command_mode() == "off":
        return failed(f"{what}: shell commands are off")
    try:
        r = run_sync(cmd, str(HOME), 300)
    except Exception as e:
        return failed(f"FAILED to uninstall {what}: {e}", True)
    outcome = getattr(r, "status", {})
    if not outcome.get("ok", False):
        return failed(f"Could not verify uninstall of {what}: {r}", outcome.get("outcome_unknown", not bool(outcome)))
    return ToolOutcome(f"uninstalled {what}: {r}")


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
            result = undo_change(e["id"], force, guard)
            if getattr(result,"status",{}).get("ok",True):
                out.append(str(result))
                ok += 1
            else:
                out.append("SKIPPED/PARTIAL " + str(result))
                skipped += 1
                break
        except ToolError as ex:
            out.append(f"SKIPPED {e['id']} ({e.get('summary', '')[:120]}): {ex}")
            skipped += 1
            break
    not_processed = max(0,len(es)-ok-skipped)
    head = f"Rolled back {ok} of {len(es)} changes" + (
        f", {skipped} skipped or partial; inspect the per-change result before retrying" if skipped else "")
    return ToolOutcome(head + (f", {not_processed} not attempted" if not_processed else "") + ".\n\n" + "\n\n".join(out), ok=not skipped and not not_processed,
                       error_code="partial_undo" if skipped else None, retryable=False,
                       changes_undone=ok, changes_skipped=skipped, changes_not_attempted=not_processed)


def tool_undo_all(args: dict) -> str:
    since = args.get("since")
    if _bool(args, "dry_run"):
        p = undo_all_preview(since)
        if not p["count"] and not p["jobs"]:
            return "Nothing to undo."
        return (f"{p['count']} change(s) would be rolled back (newest first):\n" + "\n".join(p["lines"][:200])
                + (f"\nRunning jobs that would be stopped: {', '.join(p['jobs'])}" if p["jobs"] else ""))
    return undo_all(since, _bool(args, "force"), guard=_undo_guard, stop_jobs=_bool(args, "stop_jobs", True))


