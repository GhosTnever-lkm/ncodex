"""Synthetic offline before/after contract tests. No live Ncodex, credentials, or API."""
from pathlib import Path
import argparse, sys, json, time, threading, tempfile, hashlib, statistics
from unittest.mock import Mock
p=argparse.ArgumentParser()
p.add_argument("--source", required=True, type=Path)
p.add_argument("--out", required=True, type=Path)
a=p.parse_args()
sys.path.insert(0,str(a.source/"app"))
from ncodex_swarm import SwarmManager
from ncodex_api_subagents import ApiSubagentManager

def sizes(s):
    return {"chars":len(s),"bytes_utf8":len(s.encode("utf-8"))}
def open_swarm():
    s=SwarmManager()
    assert s._state_path is None
    return s
def call(s, action, session="local-benchmark", **kw):
    return json.loads(s.tool_swarm({"action":action,**kw},session))
def read(s, action, session="local-benchmark", **kw):
    return json.loads(s.tool_swarm_read({"action":action,**kw},session))
def join(s,role,name):
    return call(s,"join",name,role=role,name=name)["your_agent_id"]
def add(s,lid,title,**kw):
    return call(s,"board",agent_id=lid,session="leader",op="add",title=title,**kw)["task"]["id"]
def fixture(s):
    lead=join(s,"leader","leader")
    sub=join(s,"subagent","helper")
    r=call(s,"subagent",session="leader",agent_id=lead,op="request",task="Read synthetic module A, verify line 7")
    rid=r["request_id"]
    return lead,sub,rid
def execute_case(name,expected,f):
    t=time.perf_counter()
    try:
        pass_,actual=f()
    except Exception as e:
        pass_,actual=False,{"error":f"{type(e).__name__}: {e}"}
    return {"name":name,"expected":expected,"pass":bool(pass_),"actual":actual,"ms":round((time.perf_counter()-t)*1000,3)}
def durable():
    with tempfile.TemporaryDirectory(prefix="ncodex-synthetic-swarm-") as d:
        s=open_swarm(); s._state_path=Path(d)/"state.json"
        l,sub,r=fixture(s)
        call(s,"subagent",session="helper",agent_id=sub,op="return",request_id=r,summary="SYNTHETIC_RESULT module.py:7",result_files=["module.py"])
        for i in range(35):
            with s._lock: s._notify_agent(l,{"wake":"noise","i":i})
        s._flush_save()
        s2=open_swarm();s2._state_path=s._state_path; s2._load();s2._rebuild_msg_index()
        before=read(s2,"inbox",agent_id=l,session="leader")
        one=read(s2,"results",agent_id=l,session="leader",request_id=r)
        two=read(s2,"results",agent_id=l,session="leader",request_id=r)
        ack=call(s2,"subagent",agent_id=l,session="leader",op="ack",request_id=r)
        after=read(s2,"results",agent_id=l,session="leader",request_id=r)
        yes=lambda item:"SYNTHETIC_RESULT module.py:7" in json.dumps(item)
        ok=yes(one) and yes(two) and ack.get("ok") and not yes(after)
        return ok,{"inbox":before,"result_before_ack":one,"repeat":two,"ack":ack,"result_after_ack":after}
def queue():
    s=open_swarm();p=ApiSubagentManager();p._swarm=s;p._cfg.update(enabled=True,pool_size=1)
    p._usable_keys_count_unlocked=lambda:1; p._worker_loop=lambda w:None
    s.api_set_callbacks(p.on_wake,p.on_stop)
    l=join(s,"leader","leader")
    r=call(s,"subagent",agent_id=l,session="leader",op="request",task="Synthetic queue")["request_id"]
    p.sync_swarm_pool();w=p._workers["api-sub-1"]
    return bool(w.get("task") and w["task"]["request_id"]==r and w["wake"].is_set()),{"swarm_state":s._agents["api-sub-1"]["subagent_state"],"task_arrived":bool(w.get("task")),"wake":w["wake"].is_set()}
def steps():
    p=ApiSubagentManager(); p._swarm=Mock();p._cfg["max_steps"]=3
    p._call_with_failover=lambda *a:({"tool_calls":[{"name":"file_outline","id":"c","args":{}}]},"stub")
    p._exec_ro_tool=lambda *a:"stubbed outline"
    p._run_task({"sid":"worker","stop":threading.Event()},{"request_id":"demo","task":"simulated unfinished task"})
    r=p._swarm.api_subagent_finish.call_args.kwargs
    return not r["ok"] and r["reason"] in ("max_steps","limit_reached","partial"),r
def delta():
    s=open_swarm();l=join(s,"leader","leader")
    for n in range(1,21): add(s,l,f"Analyze module {n}", details="example "*125)
    before=read(s,"board_list",agent_id=l,session="leader",limit=100)
    old=before["v"]
    un=s.tool_swarm_read({"action":"board_list","agent_id":l,"since_ver":old,"limit":100},"leader")
    # Simulate one update through manager's persistence barrier, avoiding unrelated messages.
    with s._lock:
        s._tasks[0]["title"]="Review module 1";s._save()
    raw=s.tool_swarm_read({"action":"board_list","agent_id":l,"since_ver":old,"limit":100},"leader")
    changed=json.loads(raw); records=changed.get("tasks",[])
    passed=[t["id"] for t in records]==["T1"] and records[0]["title"]=="Review module 1"
    return passed,{"initial_cards":len(before.get("tasks",[])),"unchanged":sizes(un),"single_update":sizes(raw),"cards_returned":len(records),"ids":[t["id"] for t in records]}
def detail():
    s=open_swarm(); l=join(s,"leader","leader")
    tid=add(s,l,"Module A",details="SYNTHETIC_DETAIL "*60)
    d=read(s,"board_list",agent_id=l,session="leader")
    raw=s.tool_swarm_read({"action":"task","agent_id":l,"task_id":tid},"leader")
    return "SYNTHETIC_DETAIL" not in json.dumps(d) and "SYNTHETIC_DETAIL" in raw,{"list":sizes(json.dumps(d)),"detail":sizes(raw)}
def cursors():
    s=open_swarm();l=join(s,"leader","leader")
    a=add(s,l,"part A");b=add(s,l,"part B");c=add(s,l,"part C")
    first=read(s,"board_list",agent_id=l,session="leader",limit=1)
    cur=first.get("next_cursor")
    second=read(s,"board_list",agent_id=l,session="leader",limit=1,cursor=cur)
    call(s,"board",op="delete",agent_id=l,session="leader",task_id=a)
    stale=read(s,"board_list",agent_id=l,session="leader",limit=1,cursor=cur)
    delta=read(s,"board_list",agent_id=l,session="leader",since_ver=first["v"],limit=10)
    future=read(s,"board_list",agent_id=l,session="leader",since_ver=1000000,limit=1)
    old=read(s,"board_list",agent_id=l,session="leader",since_ver=1,limit=1)
    ok=bool(cur) and len(first.get("tasks",[]))==len(second.get("tasks",[]))==1
    ok=ok and first.get("tasks")[0]["id"]!=second.get("tasks")[0]["id"] and stale.get("resync_required")==True
    ok=ok and a in delta.get("tombstones",[]) and future.get("resync_required")==True and len(old.get("tasks",[]))<=1
    return ok,{"first":first,"second":second,"stale":stale,"deleted":delta,"future":future,"old_card_count":len(old.get("tasks",[]))}
def concurrent():
    s=open_swarm(); l=join(s,"leader","leader"); t=add(s,l,"only one task")
    ids=[join(s,"worker",f"worker-{i}") for i in range(2)]
    out=[];bar=threading.Barrier(2)
    def claimant(i):
        aid=ids[i]; bar.wait()
        try:out.append(call(s,"board",op="claim",agent_id=aid,session=f"worker-{i}",task_id=t,operation_id=f"claim-{i}"))
        except Exception as e:out.append({"ok":False,"error":str(e)})
    threads=[threading.Thread(target=claimant,args=(i,)) for i in range(2)]
    for th in threads:th.start()
    for th in threads:th.join()
    return sum(bool(x.get("ok")) for x in out)==1,{"success":sum(bool(x.get("ok")) for x in out),"responses":out}
def lease():
    s=open_swarm();l=join(s,"leader","leader");w=join(s,"worker","worker");t=add(s,l,"one task",revision="repo:r1",context_ref="map:synthetic",scope=["module.py"],expected_result="verified anchors")
    x=call(s,"board",op="claim",agent_id=w,session="worker",task_id=t,operation_id="claim-1")
    y=call(s,"board",op="claim",agent_id=w,session="worker",task_id=t,operation_id="claim-1")
    lease=x.get("task",{}).get("lease_id") or x.get("lease_id")
    replay=y.get("task",{}).get("lease_id") or y.get("lease_id")
    if lease: call(s,"board",op="confirm",agent_id=w,session="worker",task_id=t,lease_id=lease)
    with s._lock:
        s._agents[w]["last_seen"]=time.time()-1000
        s._prune()
    rec=s._tasks[0]
    ok=bool(lease) and lease==replay and rec.get("status")=="blocked" and rec.get("lease_state")=="outcome_unknown" and rec.get("revision")=="repo:r1"
    return ok,{"same_claim":bool(lease and lease==replay),"task_status_after_loss":rec.get("status"),"execution_status_after_loss":rec.get("lease_state"),"revision":rec.get("revision"),"context_ref":rec.get("context_ref")}
def history():
    p=ApiSubagentManager();p._swarm=Mock();p._cfg["max_steps"]=15
    prompt="Preserve required instruction A; synthetic module B."
    snap=[]
    def model(system,history,defs,deadline,stop):
        raw=json.dumps(history,ensure_ascii=False)
        snap.append({"size":sizes(raw),"instruction_preserved":prompt in raw,"evidence_preserved":"module.py:7" in raw})
        n=len(snap)
        if n==15:return {"text":"Verified module.py:7; no changes."},"stub"
        return {"tool_calls":[{"name":"read_file","id":str(n),"args":{"path":"module.py","offset":7}}]},"stub"
    p._call_with_failover=model;p._exec_ro_tool=lambda *a:"module.py:7 verified exact evidence. "+"T"*11000
    p._run_task({"sid":"worker","stop":threading.Event()},{"request_id":"hist","task":prompt})
    res=p._swarm.api_subagent_finish.call_args.kwargs
    ok=snap[-1]["size"]["bytes_utf8"]<=60000 and all(x["instruction_preserved"] for x in snap) and snap[-1]["evidence_preserved"] and res["ok"]
    return ok,{"calls":len(snap),"total_request_history_bytes":sum(x["size"]["bytes_utf8"] for x in snap),"last_history":snap[-1],"instructions_preserved_every_call":all(x["instruction_preserved"] for x in snap),"outcome":res}
tests=[
 ("durable-ack","Result survives restart and queue overflow, repeats until owner ACK; ACK removes delivery",durable),
 ("queued-before-enable","Previously queued task reaches newly ready worker",queue),
 ("max-steps","No final answer => non-success, explicit limit",steps),
 ("one-card-delta","20 synthetic cards, one title updated: exactly T1 returned",delta),
 ("task-details","Compact list excludes long task detail; lookup by ID includes it",detail),
 ("pagination-tombstone-resync","Stable bounded pages; stale/future cursor requires resync; deletion gives ID",cursors),
 ("concurrent-claim","Exactly one caller claims one task concurrently",concurrent),
 ("lease-outcome","Repeat claim keeps lease; confirmed work with lost agent remains blocked/outcome_unknown with revision",lease),
 ("history-budget","15 provider-stub cycles; final request history <=60000 bytes with original instruction and citation",history),
]
results=[execute_case(*t) for t in tests]
summary={"source":str(a.source),"test_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),"source_sha256":{str(f.relative_to(a.source)):hashlib.sha256(f.read_bytes()).hexdigest() for f in [a.source/"app"/"ncodex_swarm.py",a.source/"app"/"ncodex_api_subagents.py"]},"test_data":"fixed synthetic fixtures in script, no external APIs","billing_tokens":"not measured","passed":sum(r["pass"] for r in results),"total":len(results),"cases":results}
a.out.write_text(json.dumps(summary,indent=2,ensure_ascii=False),encoding="utf-8")
print(json.dumps({"passed":summary["passed"],"total":summary["total"],"cases":[{"test":r["name"],"pass":r["pass"],"actual":r["actual"] if r["name"] in ("one-card-delta","history-budget","queued-before-enable","max-steps","lease-outcome") else r["actual"].get("error","see JSON")} for r in results]},ensure_ascii=True))