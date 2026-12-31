"""Deterministic synthetic task52 job registry/admission regression; no spawn."""
from __future__ import annotations
import argparse,ast,collections,hashlib,json,os,re,secrets,signal,threading,time,types,tempfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace as NS

def load(source,tmp):
    ns=dict(globals())
    ns.update(STATE_DIR=tmp,WS=NS(resolve=lambda _:str(tmp)),CFG={},_bool=lambda a,k:bool(a.get(k)),
              command_mode=lambda:"full",track_job=lambda *a:None,BUS=NS(emit=lambda *a:None),
              log=lambda *a:None,_out_limit=lambda:4000,_int=lambda a,k,d,*args:a.get(k,d))
    ns["time"]=NS(time=time.time,sleep=lambda *a:None,monotonic=time.monotonic)
    class ToolError(Exception):
        def __init__(self,text="",**kw):super().__init__(text);self.status={"ok":False,**kw}
    class ToolOutcome(str):
        def __new__(cls,text,**kw):obj=str.__new__(cls,text);obj.status={"ok":True,**kw};return obj
    ns.update(ToolError=ToolError,ToolOutcome=ToolOutcome,
              atomic_write=lambda path,data,**kw:Path(path).write_bytes(data))
    p=source/"app/tools/shell.py"
    tree=ast.parse(p.read_text("utf8"))
    keep=[]
    for item in tree.body:
        if isinstance(item,ast.ImportFrom) and item.module=="__future__":keep.append(item);continue
        if isinstance(item,(ast.FunctionDef,ast.ClassDef)) and (item.name.startswith(("_job","_archive_job","_load_archived_job","_trim_completed","_reserve_background","_release_background","_register_background","_compact_job")) or item.name in {"Job","CompletedJob","stop_all_jobs","tool_run_command","_get_job","tool_job_output"}):
            keep.append(item);continue
        if isinstance(item,(ast.Assign,ast.AnnAssign)):
            targets=item.targets if isinstance(item,ast.Assign) else [item.target]
            if any(isinstance(t,ast.Name) and (t.id.startswith(("_JOB","JOBS","_MAX_COMPLETED","_MAX_BACKGROUND")) or t.id=="JOB_BOOT") for t in targets):keep.append(item)
    exec(compile(ast.Module(body=keep,type_ignores=[]),str(p),"exec"),ns)
    return ns
class Proc:
    def __init__(self,rc):self.rc=rc
    def poll(self):return self.rc
def invoke(n,*args):
    try:
        ret=n["tool_run_command"]({"command":"fixture","background":True})
        return dict(ok=getattr(ret,"status",{}).get("ok",True),status=getattr(ret,"status",{}))
    except Exception as exc:return dict(ok=False,error=type(exc).__name__,message=str(exc))
def mock_job(n,tmp,fail=False):
    calls=[];stops=[]
    class Fake:
        counter=7
        def __init__(self,*args,**kw):
            if fail: raise OSError("simulated spawn failure")
            type(self).counter+=1
            self.id="job"+str(type(self).counter);self.kind="cmd";self.proc=Proc(None)
            self.ended=None;self.started=time.time();self.log_path=tmp/(self.id+".log")
            calls.append(self.id)
        def stop(self):self.proc.rc=0;self.ended=time.time();stops.append(self.id)
        def info(self):return {"id":self.id}
        def describe(self):return self.id
        def read(self,*args):return {"text":"","next":0}
    n["Job"]=Fake
    return calls,stops
def seed_running(n,count):
    for i in range(count):n["JOBS"][f"seed{i}"]=NS(kind="cmd",proc=Proc(None),ended=None,stop=lambda:None)
def admission(n,tmp):
    calls,stops=mock_job(n,tmp);seed_running(n,7)
    entered=threading.Event();release=threading.Event();calls_to_track=[]
    def track(*a):
        calls_to_track.append(1)
        if len(calls_to_track)==1:
            entered.set();release.wait(5)
        return None
    n["CmdTrack"]=track
    with ThreadPoolExecutor(max_workers=2) as pool:
        one=pool.submit(invoke,n);assert entered.wait(4)
        two=pool.submit(invoke,n);second=two.result(timeout=4);release.set();first=one.result(timeout=4)
    running=sum(j.proc.poll() is None for j in n["JOBS"].values())
    return dict(passed=running==8 and sum(x["ok"] for x in (first,second))==1,running=running,created=len(calls),results=[first,second])
def spawn_failure(n,tmp):
    seed_running(n,7);n["CmdTrack"]=lambda *a:None
    mock_job(n,tmp,fail=True)
    first=invoke(n)
    calls,_=mock_job(n,tmp)
    second=invoke(n)
    return dict(passed=not first["ok"] and second["ok"] and len(calls)==1,reservation_released=second["ok"])
def retention(n,tmp):
    # Actual completed Job fixture, actual compact/lookup logic; only synthetic log files.
    folder=tmp/"jobs";folder.mkdir()
    old_id="job1";selected=None
    for i in range(1,301):
        j=object.__new__(n["Job"]);j.id=f"job{i}";j.command="echo fixture";j.cwd=str(tmp);j.kind="cmd"
        j.started=float(i);j.ended=float(i)+0.5;j.proc=Proc(0)
        j.log_path=folder/f"fixture-{j.id}.log";j.log_path.write_bytes(b"abcdef")
        n["JOBS"][j.id]=j;n["_compact_job_locked"](j)
        if i==1:selected=j.log_path
    n["Job"].counter=301
    active=object.__new__(n["Job"]);active.id="job301";active.kind="cmd";active.proc=Proc(None);active.ended=None
    n["JOBS"][active.id]=active
    old=n["_get_job"]({"job_id":old_id})
    data=old.read(2,3)
    count=len(n["JOBS"])
    return dict(passed=count<=257 and n["JOBS"].get(active.id)is active and selected.is_file() and data["text"]=="cde" and data["next"]==5,
                registry_count=count,active_preserved=n["JOBS"].get(active.id)is active,old_cursor=data,old_log_exists=selected.is_file())
def shutdown_race(n,tmp):
    calls,stops=mock_job(n,tmp);entered=threading.Event();release=threading.Event()
    def track(*a): entered.set();release.wait(5)
    n["CmdTrack"]=track
    with ThreadPoolExecutor(max_workers=2) as pool:
        start=pool.submit(invoke,n);assert entered.wait(4)
        stop=pool.submit(n["stop_all_jobs"])
        # Shutdown has time to set stopping, then pending admission attempts finalize.
        time.sleep(.05);release.set()
        first=start.result(timeout=5);stop.result(timeout=6)
    remaining=sum(j.proc.poll() is None for j in n["JOBS"].values())
    return dict(passed=remaining==0 and not first["ok"],created=len(calls),stopped=len(stops),remaining=remaining,result=first)
def run(source,out):
    checks={}
    for f in [admission,spawn_failure,retention,shutdown_race]:
        with tempfile.TemporaryDirectory(prefix="ncodex-job-qa-") as td:
            tmp=Path(td).resolve()
            try:checks[f.__name__]=f(load(source,tmp),tmp)
            except Exception as e:checks[f.__name__]={"passed":False,"fixture_error":type(e).__name__+": "+str(e)}
    report=dict(source=str(source),script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        shell_sha256=hashlib.sha256((source/"app/tools/shell.py").read_bytes()).hexdigest(),checks=checks,
        passed=sum(x["passed"] for x in checks.values()),total=len(checks))
    out.write_text(json.dumps(report,indent=2));print(json.dumps(report))

import unittest
PROJECT=Path(__file__).resolve().parents[1]

class JobResourceTests(unittest.TestCase):
    def case(self,fn):
        with tempfile.TemporaryDirectory(prefix="ncodex-job-unit-") as td:
            tmp=Path(td).resolve()
            result=fn(load(PROJECT,tmp),tmp)
            self.assertTrue(result["passed"],result)

    def test_admission_race(self):self.case(admission)
    def test_spawn_failure_releases(self):self.case(spawn_failure)
    def test_bounded_retention_preserves_cursor(self):self.case(retention)
    def test_shutdown_before_spawn(self):self.case(shutdown_race)

    def test_shutdown_during_spawn(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-job-unit-") as td:
            tmp=Path(td).resolve(); n=load(PROJECT,tmp)
            calls,stops=mock_job(n,tmp)
            base=n["Job"]
            enter=threading.Event();allow=threading.Event()
            class Delayed(base):
                def __init__(self,*a,**kw):
                    enter.set();allow.wait(5);super().__init__(*a,**kw)
            n["Job"]=Delayed;n["CmdTrack"]=lambda *a:None
            with ThreadPoolExecutor(max_workers=2) as pool:
                start=pool.submit(invoke,n);self.assertTrue(enter.wait(4))
                end=pool.submit(n["stop_all_jobs"])
                deadline=time.monotonic()+4
                while not n["_JOB_STOPPING"] and time.monotonic()<deadline:
                    time.sleep(.001)
                self.assertTrue(n["_JOB_STOPPING"])
                allow.set()
                result=start.result(timeout=5);end.result(timeout=5)
            self.assertFalse(result["ok"],result)
            self.assertTrue(result["status"]["outcome_unknown"],result)
            self.assertEqual(len(calls),1)
            self.assertEqual(len(stops),1)
            self.assertEqual(n["_JOB_PENDING"],0)
            self.assertTrue(all(j.proc.poll() is not None for j in n["JOBS"].values()))

    def test_archived_metadata_does_not_duplicate_command(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-job-unit-") as td:
            tmp=Path(td).resolve(); n=load(PROJECT,tmp); folder=tmp/"jobs";folder.mkdir()
            n["_MAX_COMPLETED_JOBS"]=1
            canary="QA_SYNTHETIC_PRIVATE_COMMAND_995"
            for i in (1,2):
                j=object.__new__(n["Job"]);j.id=f"job{i}";j.command=canary;j.cwd=str(tmp);j.kind="cmd"
                j.started=float(i);j.ended=float(i)+.5;j.proc=Proc(0);j.log_path=folder/f"fixture-job{i}.log"
                j.log_path.write_bytes(b"abcdef");n["JOBS"][j.id]=j;n["_compact_job_locked"](j,_cap=1)
            archive=n["_job_archive_path"]("job1")
            self.assertTrue(archive.is_file())
            self.assertNotIn(canary,archive.read_text(encoding="utf8"))
            self.assertEqual(n["_get_job"]({"job_id":"job1"}).read(2,3)["text"],"cde")

    def test_archive_disk_cap_preserves_logs(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-job-unit-") as td:
            tmp=Path(td).resolve(); n=load(PROJECT,tmp); folder=tmp/"jobs";folder.mkdir()
            n["_MAX_COMPLETED_JOBS"]=1;n["_JOB_ARCHIVE_MAX"]=1
            for i in (1,2,3):
                j=object.__new__(n["Job"]);j.id=f"job{i}";j.command="fixture";j.cwd=str(tmp);j.kind="cmd"
                j.started=float(i);j.ended=float(i)+.5;j.proc=Proc(0);j.log_path=folder/f"fixture-job{i}.log"
                j.log_path.write_bytes(b"abcdef");n["JOBS"][j.id]=j;n["_compact_job_locked"](j,_cap=1)
            n["Job"].counter=3
            self.assertEqual(len(list((tmp/"job-cursors").glob("*.json"))),1)
            self.assertEqual(len(list(folder.glob("*.log"))),3)
            with self.assertRaises(n["ToolError"]) as err:n["_get_job"]({"job_id":"job1"})
            self.assertEqual(err.exception.status.get("error_code"),"job_expired")
            self.assertEqual(n["_get_job"]({"job_id":"job2"}).read(2,3)["text"],"cde")

    def test_archive_write_failure_retains_log(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-job-unit-") as td:
            tmp=Path(td).resolve(); n=load(PROJECT,tmp); folder=tmp/"jobs";folder.mkdir()
            n["_MAX_COMPLETED_JOBS"]=1
            def fail(*a,**k):raise PermissionError("synthetic full disk")
            n["atomic_write"]=fail
            for i in (1,2):
                j=object.__new__(n["Job"]);j.id=f"job{i}";j.command="example";j.cwd=str(tmp);j.kind="cmd"
                j.started=float(i);j.ended=float(i)+.5;j.proc=Proc(0);j.log_path=folder/f"fixture-job{i}.log"
                j.log_path.write_bytes(b"preserve")
                n["JOBS"][j.id]=j;n["_compact_job_locked"](j,_cap=1)
            n["Job"].counter=2
            self.assertEqual(len(n["JOBS"]),1)
            self.assertEqual((folder/"fixture-job1.log").read_bytes(),b"preserve")
            with self.assertRaises(n["ToolError"]) as err:n["_get_job"]({"job_id":"job1"})
            self.assertEqual(err.exception.status.get("error_code"),"job_expired")

if __name__=="__main__":unittest.main()
