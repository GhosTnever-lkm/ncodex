"""Fixed transport regressions, AST-loaded functions with isolated state, no live MCP or network."""
from __future__ import annotations
import argparse, ast, asyncio, base64, collections, hashlib, io, json, logging, os, re, signal, subprocess, tempfile, threading, time, traceback, types, uuid
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock
p=argparse.ArgumentParser()
p.add_argument("tree",type=Path)
p.add_argument("output",type=Path)
opts=p.parse_args()
src=opts.tree/"app"
def load(file, ns, classes=()):
    """Load definitions only; all state and dependencies are supplied as fixtures."""
    tree=ast.parse((src/file).read_text(encoding="utf-8"))
    nodes=[ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0)]
    nodes += [n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) or (isinstance(n,ast.ClassDef) and n.name in classes)]
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),str(src/file),"exec"),ns)
def filtered_load(file, ns, names):
    nodes=ast.parse((src/file).read_text(encoding="utf-8")).body
    selected=[n for n in nodes if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)) and n.name in names]
    exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0)]+selected,type_ignores=[])),str(src/file),"exec"),ns)
def fixture():
    ns=dict(globals())
    ns.update(CFG={},RUNTIME={},BUS=SimpleNamespace(boot="stub",emit=lambda *a:None),
        CTX=threading.local(),ACT_LOCK=threading.RLock(),SESSIONS=collections.OrderedDict(),
        SID_CHAT=collections.OrderedDict(),WIRE_INITIALIZED=collections.OrderedDict(),ACTIVE_CALLS={},
        MESSAGES=collections.deque(maxlen=400),_COUNTERS={"msg":0,"chat":0},CHAT_GAP=900,MSG_TTL=3600,
        AWAITING_REPLY={},REPLY_GATE_TTL=300,_BATCH_WRITE_TOOLS=set(),_BATCH_LOCKS_GUARD=threading.Lock(),_BATCH_PATH_LOCKS={},
        log=lambda *a:None, notify=lambda *a:None, now_iso=lambda:"fixture-time",
        _out_limit=lambda:4096, _int=lambda a,n,d,mi,ma=None:max(mi,min(ma if ma is not None else 1000000,int(a.get(n,d)))),
        _bool=lambda a,n:bool(a.get(n)),_WIN=SimpleNamespace(),IS_WIN=False,
        SWARM=SimpleNamespace(check_file_locks=lambda *a:None),WS=SimpleNamespace(resolve=lambda c:str(c or "fixture"),roots=[]))
    ns["MSG_COND"]=threading.Condition(ns["ACT_LOCK"])
    class CursorError(Exception): pass
    ns["CursorError"]=CursorError
    filtered_load("core/platform_config.py",ns,{"ToolError","ToolOutcome"})
    filtered_load("transport/network_mcp.py", ns, {"McpServer","_chat_for","session_key","session_touch","post_message",
        "_pending_for","_arm_reply_gate","_clear_reply_gate","_pending_reply_gate","take_user_messages","format_user_messages",
        "tool_check_user_messages","tool_message_user","_pending_revocations","take_revocation_notices",
        "tool_batch_run","_batch_lock_keys","_get_batch_locks","_summarize_args","_short_args","_rpc_error","RpcError",
        "ack_user_messages","_ack_user_messages","_pending_for_delivery","_tool_status","_tool_result","_normalized_status",
        "_bound_error_text","_compact_error","_clip_tool_error"})
    ns["audit"]=lambda *a:None
    return ns
def sessions():
    ns=fixture()
    a=ns["session_touch"]("wire-a","fixture",{"name":"same-host"})
    b=ns["session_touch"]("wire-b","fixture",{"name":"same-host"})
    ns["post_message"]("user","Task specifically for A",a)
    claimed=ns["take_user_messages"](b)
    return a!=b and not claimed,{"distinct":a!=b,"B_inbox_count":len(claimed)}
def recover_message():
    ns=fixture()
    key=ns["session_touch"]("wire-a","fixture",{"name":"fixture"})
    ns["CTX"].session=key
    message=ns["post_message"]("user","Resume this exact synthetic task",key)
    delivered=ns["take_user_messages"](key)
    ns["_arm_reply_gate"](key,delivered)
    recovered=ns["tool_check_user_messages"]({"wait_sec":0})
    ns["tool_message_user"]({"text":"acknowledged"})
    after=ns["tool_check_user_messages"]({"wait_sec":0})
    return "Resume this exact synthetic task" in recovered and "Resume this exact synthetic task" not in after,{"read_before_ack":recovered,"read_after_ack":after}
def hub_fixture():
    ns=dict(globals())
    filtered_load("ncodex_mcp_hub.py",ns,{"_StdioMcpClient"})
    class F(ns["_StdioMcpClient"]):
        def __init__(self, replies):
            self._lock=threading.Lock()
            self._tools_cache=None
            self._next_id=1
            self.calls=[]
            self.replies=iter(replies)
        def _cancel_idle_unlocked(self): pass
        def _arm_idle_unlocked(self): pass
        def is_alive(self): return True
        def _ensure_started_unlocked(self): pass
        def _send_unlocked(self,payload): self.calls.append(payload)
        def _recv_for_id_unlocked(self,req_id,timeout): return next(self.replies)
        def _close_unlocked(self): pass
    return F
def pages():
    F=hub_fixture()
    f=F([{"result":{"tools":[{"name":"first"}],"nextCursor":"page2"}},{"result":{"tools":[{"name":"second"}]}}])
    tools=f.list_tools()
    names=[t.get("name") for t in tools]
    return names==["first","second"] and len(f.calls)==2,{"names":names,"requests":len(f.calls)}
def links():
    f=hub_fixture()([{"result":{"structuredContent":{"answer":19},"content":[{"type":"resource_link","uri":"example:local","name":"fixture"}]}}])
    text,images,error=f.call_tool("demo",{})
    return "19" in str(text) and "example:local" in str(text) and not error,{"result":str(text),"utf8_bytes":len(str(text).encode("utf-8")),"is_error":error}
def shell_batch(timed_out):
    ns=fixture()
    filtered_load("tools/shell.py",ns,{"Capped","run_sync","tool_run_command","_condense_command_output","_is_build_or_test_log"})
    with tempfile.TemporaryDirectory(prefix="ncodex-bench-shell-") as td:
        class FakeProc:
            returncode=None
            def __init__(self): self.stdout=io.BufferedReader(io.BytesIO(b"synthetic compile diagnostic")); self.waits=0
            def wait(self,timeout=None):
                self.waits+=1
                if timed_out and self.waits==1: raise subprocess.TimeoutExpired("fixture",timeout)
                self.returncode=3 if not timed_out else -1
                return self.returncode
            def poll(self): return self.returncode
        proc=FakeProc()
        ns.update(CFG={"command_timeout":1,"command_max_timeout":1,"compact_cmd_output":False},
            command_env=lambda **kw:{},build_argv=lambda c,d:([c],d),_extract_tmp_ps1=lambda *a:None,
            subprocess=SimpleNamespace(Popen=lambda *a,**kw:proc,DEVNULL=-1,PIPE=-1,STDOUT=-2,TimeoutExpired=subprocess.TimeoutExpired),
            command_mode=lambda:"full", NEW_GROUP={},win_job=lambda x:x,kill_tree=lambda *a:None,signal=SimpleNamespace(SIGTERM=15,SIGKILL=9),
            CmdTrack=lambda *a:SimpleNamespace(finish=lambda *a:""),_log_cmd=lambda *a:None)
        performed=[]
        mcp=object.__new__(ns["McpServer"])
        mcp.by_name={"run_command":{"_fn":ns["tool_run_command"]},"step2":{"_fn":lambda a:performed.append(True) or "unwanted execution"}}
        mcp.all_names=set(mcp.by_name)
        ns["RUNTIME"]["mcp"]=mcp
        args={"sequential":True,"stop_on_error":True,"calls":[{"tool":"run_command","arguments":{"command":"fixture","cwd":td}},{"tool":"step2","arguments":{}}]}
        result=ns["tool_batch_run"](args)
        payload=json.loads(str(result[0] if isinstance(result,tuple) else result))
        return not performed and payload.get("failed_count")==1 and payload.get("skipped_count")==1,{"called_step2":bool(performed),"failed":payload.get("failed_count"),"skipped":payload.get("skipped_count"),"first":payload["results"][0]}
def log_page():
    ns=dict(globals())
    filtered_load("tools/shell.py",ns,{"Job","CompletedJob"})
    with tempfile.TemporaryDirectory(prefix="ncodex-bench-log-") as td:
        path=Path(td)/"synthetic.log"
        raw=b"FIRST diagnostic: missing function\n"+(b"boring filler not secret\n"*2000)+b"LAST diagnostic\n"
        path.write_bytes(raw)
        job=object.__new__(ns["Job"])
        job.log_path=path
        out=job.read(0,256)
        return "FIRST diagnostic" in out["text"] and len(out["text"].encode("utf-8"))<=1024 and 0<out["next"]<len(raw),{"text_bytes":len(out["text"].encode("utf-8")),"first_visible":"FIRST diagnostic" in out["text"],"next":out["next"],"total":len(raw)}
async def relay_fail():
    ns=dict(globals())
    async def send(data): raise asyncio.TimeoutError
    agent=SimpleNamespace(ws=SimpleNamespace(closed=False),inflight=0,pending={},send=send)
    ns.update(AGENT={"cur":agent},MAX_PENDING=64,REQUEST_TIMEOUT=3,HOP=set(),STRIP=(),log=Mock(),
        rpc_error=lambda status,text:{"status":status,"text":text}, client_ip=lambda r:"fixture", masked=lambda p:p)
    filtered_load("relay/relay.py",ns,{"forward"})
    async def read(): return b'{"synthetic":"mutation"}'
    request=SimpleNamespace(read=read,headers={},scheme="https",method="POST",path="/mcp",path_qs="/mcp")
    send_count=0
    async def once(d):
        nonlocal send_count
        send_count+=1
        await send(d)
    agent.send=once
    result=await ns["forward"](request)
    return send_count==1 and "outcome unknown" in str(result).lower() and not agent.pending and agent.inflight==0,{"send_count":send_count,"response":result,"pending":len(agent.pending)}
tests={
    "session_isolation":sessions,"lost_message_ack":recover_message,"hub_cursor_pages":pages,
    "hub_structured_resource":links,"batch_nonzero":lambda:shell_batch(False),"batch_timeout":lambda:shell_batch(True),
    "bounded_log_cursor":log_page,"relay_unknown_outcome_no_retry":lambda:asyncio.run(relay_fail())
}
results={}
for name,test in tests.items():
    t=time.perf_counter()
    try:
        ok,detail=test()
        results[name]={"pass":bool(ok),"detail":detail,"ms":round((time.perf_counter()-t)*1000,2)}
    except Exception:
        results[name]={"pass":False,"fixture_error":traceback.format_exc().splitlines()[-1],"ms":round((time.perf_counter()-t)*1000,2)}
files=["transport/network_mcp.py","transport/tunnels.py","tools/shell.py","ncodex_mcp_hub.py","relay/relay.py","core/platform_config.py"]
record={"test_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    "source_sha256":{f:hashlib.sha256((src/f).read_bytes()).hexdigest() for f in files},
    "passed":sum(r["pass"] for r in results.values()),"count":len(results),"tests":results}
opts.output.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding="utf-8")
print(json.dumps(record,ensure_ascii=True,indent=2))

