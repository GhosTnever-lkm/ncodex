"""Stable isolated filesystem benchmark. Run with -B, source path, --out file.
Executes real source helpers; no Ncodex import, startup, or live data. All writes
are in private temporary fixtures, with deterministic injected failures."""
from __future__ import annotations
import argparse, ast, collections, difflib, hashlib, json, os, re, secrets
import shutil, stat, sys, tempfile, threading, time, types
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

SOURCES = ["app/core/platform_config.py", "app/core/journal.py", "app/tools/files.py"]

def load(source, work):
    # Darwin temp roots are often lexical /var aliases for /private/var.
    # Grant and use the canonical fixture root; keep mutation link rejection strict.
    work = work.resolve()
    ns = dict(globals())
    ns.update(STATE_DIR=work/"state", HOME=work, UMASK=0o022, DEFAULT_BLOCKED=[],
              IS_WIN=os.name == "nt", IS_MAC=sys.platform == "darwin",
              BUS=types.SimpleNamespace(emit=lambda *args: None), log=lambda *args: None)
    p = source/SOURCES[0]
    tree=ast.parse(p.read_text(encoding="utf-8-sig"))
    active=False
    selected = []
    for n in tree.body:
        if getattr(n, "name", None)=="now_iso":
            active=True
        if isinstance(n,ast.ImportFrom) and n.module=="__future__":
            selected.append(n)
        elif active:
            selected.append(n)
    exec(compile(ast.Module(body=selected,type_ignores=[]),str(p),"exec"),ns)
    for rel in SOURCES[1:]:
        p=source/rel
        exec(compile(p.read_text(encoding="utf-8-sig"),str(p),"exec"),ns)
    root=work/"root"
    root.mkdir()
    ns["CFG"]={"roots":[str(root)],"max_output_chars":12000}
    ns["WS"]=ns["Workspace"](ns["CFG"])
    return ns,root

def invoke(fn,args):
    try:
        v=fn(args)
        status=getattr(v,"status",None)
        return {"ok":status.get("ok",True) if isinstance(status,dict) else True,
                "status":status or None,"text":str(v)}
    except Exception as e:
        return {"ok":False,"status":getattr(e,"status",None),"exception":type(e).__name__,"text":str(e)}

class GateLock:
    """First entry per thread synchronizes competing callers before true lock."""
    def __init__(self):
        self.inner=threading.RLock()
        self.sync=threading.Barrier(2)
        self.local=threading.local()
    def __enter__(self):
        if not getattr(self.local,"entered",False):
            self.local.entered=True
            self.sync.wait(timeout=5)
        self.inner.acquire()
        return self
    def __exit__(self,*args): self.inner.release()
    def acquire(self,*a,**k): return self.inner.acquire(*a,**k)
    def release(self): return self.inner.release()

def concurrent(n,r):
    p=r/"demo.txt"; p.write_bytes(b"one\ntwo\n")
    n["CHANGE_LOCK"]=GateLock()
    f=n["tool_edit_file"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls=[pool.submit(invoke,f,{"path":"demo.txt","old_text":word,"new_text":word.upper()}) for word in ["one","two"]]
        outs=[c.result(timeout=8) for c in calls]
    actual=p.read_text()
    retained=sum(x in actual for x in ["ONE","TWO"])
    successes=sum(x["ok"] for x in outs)
    return dict(passed=(successes==retained and retained>=1),retained=retained,successes=successes,actual=actual,results=outs)

PATCH="*** Begin Patch\n*** Update File: a.txt\n@@\n-old-a\n+new-a\n*** Update File: b.txt\n@@\n-old-b\n+new-b\n*** End Patch"

def patch_fault(n,r):
    a=r/"a.txt"; b=r/"b.txt"
    a.write_bytes(b"old-a\n"); b.write_bytes(b"old-b\n")
    original=n["atomic_write"]
    def fail_second(path,data,**kw):
        if os.path.normcase(os.path.realpath(path))==os.path.normcase(os.path.realpath(b)):
            raise PermissionError("injected second-target failure")
        return original(path,data,**kw)
    n["atomic_write"]=fail_second
    out=invoke(n["tool_apply_patch"],{"patch":PATCH})
    after=[a.read_text(),b.read_text()]
    return dict(passed=(not out["ok"] and after==["old-a\n","old-b\n"]),after=after,result=out)

def locked_undo(n,r):
    a=r/"a.txt"; b=r/"b.txt"
    a.write_bytes(b"old-a\n"); b.write_bytes(b"old-b\n")
    initial=invoke(n["tool_apply_patch"],{"patch":PATCH})
    change=n["load_journal"]()[-1]["id"]
    original=n["restore_copy"]
    failed=[False]
    def busy(src,dst):
        if os.path.normcase(os.path.realpath(dst))==os.path.normcase(os.path.realpath(a)) and not failed[0]:
            failed[0]=True
            raise PermissionError("injected busy-file error")
        return original(src,dst)
    n["restore_copy"]=busy
    first=invoke(n["tool_undo_change"],{"change_id":change})
    marked=n["load_journal"]()[-1]["undone"]
    states=[a.read_text(),b.read_text()]
    # Successful reversal of b must not be repeated, even if newer legitimate edits occur.
    b.write_bytes(b"later-b\n")
    second=invoke(n["tool_undo_change"],{"change_id":change})
    after=[a.read_text(),b.read_text()]
    return dict(passed=(initial["ok"] and not first["ok"] and not marked and second["ok"] and states==["new-a\n","old-b\n"] and after==["old-a\n","later-b\n"]),first=first,marked_after_failure=marked,states=states,second=second,after=after)

def stale(n,r):
    p=r/"demo.txt"; original=b"one\ntwo\n"; p.write_bytes(original)
    oldrev=hashlib.sha256(original).hexdigest()
    p.write_bytes(b"one\nchanged\n")
    out=invoke(n["tool_edit_file"],{"path":"demo.txt","old_text":"one","new_text":"ONE","expected_revision":oldrev})
    return dict(passed=(not out["ok"] and p.read_bytes()==b"one\nchanged\n"),actual=p.read_text(),result=out)

def permission_change(n,r):
    p=r/"demo.txt"; p.write_bytes(b"old\n")
    class Revoke:
        def __init__(self): self.inner=threading.RLock()
        def __enter__(self):
            self.inner.acquire()
            n["CFG"]={**n["CFG"],"read_only":True}
            n["WS"]=n["Workspace"](n["CFG"])
            return self
        def __exit__(self,*args): self.inner.release()
        def acquire(self,*a,**k): return self.inner.acquire(*a,**k)
        def release(self): return self.inner.release()
    n["CHANGE_LOCK"]=Revoke()
    out=invoke(n["tool_edit_file"],{"path":"demo.txt","old_text":"old","new_text":"new"})
    return dict(passed=(not out["ok"] and p.read_bytes()==b"old\n"),actual=p.read_text(),result=out)

def permission_undo(n,r):
    p=r/"demo.txt"; p.write_bytes(b"old\n")
    initial=invoke(n["tool_edit_file"],{"path":"demo.txt","old_text":"old","new_text":"new"})
    change=n["load_journal"]()[-1]["id"]
    n["CFG"]={**n["CFG"],"read_only":True}
    n["WS"]=n["Workspace"](n["CFG"])
    out=invoke(n["tool_undo_change"],{"change_id":change})
    return dict(passed=(initial["ok"] and not out["ok"] and p.read_bytes()==b"new\n"),actual=p.read_text(),result=out)

def read_revision(n,r):
    p=r/"demo.txt"; p.write_bytes(b"first\nsecond\n")
    result=invoke(n["tool_read_file"],{"path":"demo.txt","offset":2,"limit":1,"count_total":False,"include_revision":True})
    rev=hashlib.sha256(p.read_bytes()).hexdigest()
    sr=result.get("status") or {}
    return dict(passed=(result["ok"] and (rev in result["text"] or sr.get("revision")==rev) and "second" in result["text"]),result=result)

def run(source,out):
    tests=[concurrent,patch_fault,locked_undo,stale,permission_change,permission_undo,read_revision]
    allresults={}
    for test in tests:
        with tempfile.TemporaryDirectory(prefix="ncodex-fs-bench-") as tmp:
            try:
                n,r=load(source,Path(tmp))
                allresults[test.__name__]=test(n,r)
            except Exception as e:
                allresults[test.__name__]=dict(passed=False,fixture_error=type(e).__name__+": "+str(e))
    report=dict(source=str(source),source_hashes={rel:hashlib.sha256((source/rel).read_bytes()).hexdigest() for rel in SOURCES},
                script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                python=sys.version.split()[0],platform=sys.platform,tests=allresults,
                passed=sum(bool(v["passed"]) for v in allresults.values()),total=len(allresults))
    out.write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k!="tests"},ensure_ascii=False))
    for name,item in allresults.items(): print(name,item["passed"],item.get("fixture_error",""))


import unittest
from unittest.mock import patch

PROJECT=Path(__file__).resolve().parents[1]

class TestFileTransactions(unittest.TestCase):
    def _case(self,fn):
        with tempfile.TemporaryDirectory(prefix="ncodex-fs-unit-") as tmp:
            n,r=load(PROJECT,Path(tmp))
            result=fn(n,r)
            self.assertTrue(result["passed"],json.dumps(result,ensure_ascii=False))

    def test_concurrent(self): self._case(concurrent)
    def test_patch_fault(self): self._case(patch_fault)
    def test_partial_undo_retry(self): self._case(locked_undo)
    def test_stale_revision(self): self._case(stale)
    def test_permission_revoked_at_lock(self): self._case(permission_change)
    def test_permission_undo(self): self._case(permission_undo)
    def test_read_revision(self): self._case(read_revision)

    def test_new_parent_partial_patch_rollback(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-fs-unit-") as tmp:
            n,r=load(PROJECT,Path(tmp))
            (r/"b.txt").write_bytes(b"before\n")
            original=n["atomic_write"]
            def fail(path,data,**kw):
                if Path(path).name=="b.txt":
                    raise PermissionError("busy target")
                return original(path,data,**kw)
            n["atomic_write"]=fail
            result=invoke(n["tool_apply_patch"],{"patch":"*** Begin Patch\n*** Add File: new/folder/a.txt\n+new\n*** Update File: b.txt\n@@\n-before\n+after\n*** End Patch"})
            self.assertFalse(result["ok"],result)
            self.assertEqual(result["status"]["error_code"],"transaction_rolled_back",result)
            self.assertFalse((r/"new").exists())
            self.assertEqual((r/"b.txt").read_bytes(),b"before\n")

    def test_patch_success_undo_added_nested_parents(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-fs-unit-") as tmp:
            n,r=load(PROJECT,Path(tmp))
            result=invoke(n["tool_apply_patch"],{"patch":"*** Begin Patch\n*** Add File: new/folder/a.txt\n+new\n*** End Patch"})
            self.assertTrue(result["ok"],result)
            undo=invoke(n["tool_undo_change"],{"change_id":result["status"]["result_id"]})
            self.assertTrue(undo["ok"],undo)
            self.assertFalse((r/"new").exists())

    def test_rollback_failure_not_false_success(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-fs-unit-") as tmp:
            n,r=load(PROJECT,Path(tmp))
            (r/"a.txt").write_bytes(b"old-a\n")
            (r/"b.txt").write_bytes(b"old-b\n")
            original=n["atomic_write"]
            def fail(path,data,**kw):
                if Path(path).name=="b.txt":
                    raise PermissionError("busy target")
                return original(path,data,**kw)
            n["atomic_write"]=fail
            def fail_restore(*args):
                raise PermissionError("backup restore busy")
            n["restore_copy"]=fail_restore
            result=invoke(n["tool_apply_patch"],{"patch":PATCH})
            self.assertFalse(result["ok"],result)
            self.assertTrue(result["status"]["outcome_unknown"])
            self.assertEqual(result["status"]["error_code"],"rollback_failed")
            change=n["load_journal"]()[-1]
            self.assertEqual(change["transaction_state"],"rollback_failed")
            self.assertFalse(change["undone"])

    def test_stale_write_before_atomic_replace(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-fs-unit-") as tmp:
            n,r=load(PROJECT,Path(tmp))
            target=r/"a.txt"
            target.write_bytes(b"before")
            original=n["atomic_write"]
            def change_before_replace(path,data,**kw):
                if Path(path).name=="a.txt":
                    target.write_bytes(b"external change")
                return original(path,data,**kw)
            n["atomic_write"]=change_before_replace
            result=invoke(n["tool_edit_file"],{"path":"a.txt","old_text":"before","new_text":"after"})
            self.assertFalse(result["ok"],result)
            self.assertEqual(target.read_bytes(),b"external change")

    def test_protected_child_no_folder_deletion(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-fs-unit-") as tmp:
            n,r=load(PROJECT,Path(tmp))
            d=r/"assets"; d.mkdir(); target=d/"private.txt"; target.write_bytes(b"fixture")
            n["CFG"]={**n["CFG"],"blocked_paths":[str(target)]}
            n["WS"]=n["Workspace"](n["CFG"])
            result=invoke(n["tool_delete_path"],{"path":"assets","recursive":True,"confirm":True})
            self.assertFalse(result["ok"],result)
            self.assertEqual(target.read_bytes(),b"fixture")

    def test_reparse_point_rejected(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-fs-unit-") as tmp:
            n,r=load(PROJECT,Path(tmp))
            d=r/"junction"; d.mkdir()
            original=os.lstat
            def fake(path,*args,**kwargs):
                st=original(path,*args,**kwargs)
                if Path(path).name=="junction":
                    return types.SimpleNamespace(st_mode=st.st_mode,st_file_attributes=0x400,st_reparse_tag=0xA0000003)
                return st
            with patch.object(os,"lstat",fake):
                with self.assertRaises(n["ToolError"]) as e:
                    n["_reject_reparse"](str(d))
            self.assertEqual(e.exception.status["error_code"],"unsafe_path")

    def test_internal_backups_and_credentials_hidden(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-fs-unit-") as tmp:
            n,r=load(PROJECT,Path(tmp))
            n["STATE_DIR"]=r/"state"
            n["CONFIG_PATH"]=r/"config.json"
            (r/"state"/"changes").mkdir(parents=True)
            files=[r/"state"/"changes"/"backup.txt",r/"config.json",r/"mcp_servers.json",
                   r/"subagent_api_keys.json",r/"swarm_state.json"]
            for path in files: path.write_text("synthetic private marker",encoding="utf8")
            n["WS"]=n["Workspace"](n["CFG"])
            for path in files:
                result=invoke(n["tool_read_file"],{"path":str(path)})
                self.assertFalse(result["ok"],result)
                self.assertNotIn("synthetic private marker",result["text"])
            public=r/"public.txt"; public.write_text("public source",encoding="utf8")
            self.assertTrue(invoke(n["tool_read_file"],{"path":str(public)})["ok"])
            edit=invoke(n["tool_edit_file"],{"path":str(public),"old_text":"public","new_text":"updated"})
            self.assertTrue(edit["ok"],edit)
            self.assertTrue(invoke(n["tool_undo_change"],{"change_id":edit["status"]["result_id"]})["ok"])
            self.assertEqual(public.read_text(),"public source")

    def test_interrupted_transaction_not_replayed(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-fs-unit-") as tmp:
            n,r=load(PROJECT,Path(tmp))
            p=r/"a.txt"; p.write_bytes(b"initial")
            ch=n["Change"]("edit_file","interrupted fixture")
            it=ch.before_write(n["_mutation_path"](str(p)))
            ch.write_prepared(it,b"written")
            # Simulated process interruption after write, before journal commit.
            e=n["load_journal"]()[-1]
            self.assertEqual(e["undo_status"],"recovery_required")
            outcome=invoke(n["tool_undo_change"],{"change_id":ch.id})
            self.assertFalse(outcome["ok"])
            self.assertEqual(outcome["status"]["error_code"],"recovery_required")
            self.assertTrue(outcome["status"]["outcome_unknown"])
            self.assertEqual(p.read_bytes(),b"written")

    def test_forced_undo_retains_newer_version(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-fs-unit-") as tmp:
            n,r=load(PROJECT,Path(tmp))
            p=r/"a.txt"; p.write_bytes(b"before")
            edit=invoke(n["tool_edit_file"],{"path":"a.txt","old_text":"before","new_text":"after"})
            self.assertTrue(edit["ok"])
            cid=edit["status"]["result_id"]
            p.write_bytes(b"external")
            self.assertFalse(invoke(n["tool_undo_change"],{"change_id":cid})["ok"])
            self.assertEqual(p.read_bytes(),b"external")
            outcome=invoke(n["tool_undo_change"],{"change_id":cid,"force":True})
            self.assertTrue(outcome["ok"],outcome)
            self.assertEqual(p.read_bytes(),b"before")
            copies=list((n["changes_dir"]()/cid).glob("newer-*"))
            self.assertEqual([x.read_bytes() for x in copies],[b"external"])

    def test_patch_delete_confirmation(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-fs-unit-") as tmp:
            n,r=load(PROJECT,Path(tmp))
            (r/"a.txt").write_bytes(b"before")
            n["CFG"]["confirm_delete"]=True
            p="*** Begin Patch\n*** Delete File: a.txt\n*** End Patch"
            self.assertTrue(invoke(n["tool_apply_patch"],{"patch":p,"dry_run":True})["ok"])
            self.assertFalse(invoke(n["tool_apply_patch"],{"patch":p})["ok"])
            d=invoke(n["tool_apply_patch"],{"patch":p,"confirm":True})
            self.assertTrue(d["ok"],d)
            self.assertFalse((r/"a.txt").exists())
            u=invoke(n["tool_undo_change"],{"change_id":d["status"]["result_id"]})
            self.assertTrue(u["ok"],u)
            self.assertEqual((r/"a.txt").read_bytes(),b"before")

if __name__=="__main__":
    unittest.main()
