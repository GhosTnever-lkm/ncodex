"""Fixed offline source/stub benchmark. Never imports the live application,
loads Win32 APIs, screenshots, spawns child processes or edits source trees.
Rust startup cases are static invariants, not native runtime tests.
"""
import ast
import collections
import hashlib
import importlib.util
import json
import pathlib
import queue
import re
import sys
import threading
import time

root = pathlib.Path(sys.argv[1]).resolve()
class ToolError(RuntimeError): pass
def extract(rel, names, env):
    p = root / rel
    tree = ast.parse(p.read_text(encoding="utf-8-sig"))
    funcs = {}
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names:
            funcs[n.name] = n
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)] + list(funcs.values()), type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(p), "exec"), env)
    return env

results = {}
def case(name, f):
    start = time.perf_counter()
    try:
        detail = f()
        ok = True
    except Exception as e:
        detail = str(e)
        ok = False
    results[name] = dict(ok=ok, detail=detail, ms=round((time.perf_counter()-start)*1000, 3))

def queue_case(started=False):
    q=queue.Queue()
    g=dict(ST={"q": q, "thread": None}, queue=queue, threading=threading, time=time,
           _err=lambda msg: ToolError(msg), G={"ToolError": ToolError})
    extract("app/ncodex_winscreen.py", {"_worker_loop","call"}, g)
    entered, release = threading.Event(), threading.Event()
    events = []
    def blocker():
        entered.set()
        if not release.wait(2): raise RuntimeError("synthetic gate expired")
    worker = threading.Thread(target=g["_worker_loop"], args=(q,), daemon=True)
    g["ST"]["thread"]=worker
    worker.start()
    first = None
    if not started:
        first = threading.Thread(target=lambda: g["call"](blocker, timeout=2), daemon=True)
        first.start()
        assert entered.wait(1)
    def target():
        if started:
            entered.set()
            release.wait(2)
        events.append("click")
        return "simulated click"
    exc=""
    try:
        g["call"](target, timeout=.07)
    except ToolError as e:
        exc=str(e)
    finally:
        release.set()
        if first: first.join(1)
        q.put(None)
        worker.join(1)
    assert exc, "Expected a timeout exception"
    assert not worker.is_alive(), "worker did not exit"
    if started:
        assert entered.is_set() and events==["click"], events
        assert "outcome unknown" in exc.lower(), "Timeout is ambiguous: "+exc
    else:
        assert events==[], "Timed out before start but executed: "+str(events)
        assert "not started" in exc.lower(), "No explicit not-started status: "+exc
    return {"error":exc,"target_executions":len(events)}

case("queue_timeout_expired", lambda: queue_case(False))
case("queue_timeout_started", lambda: queue_case(True))

def crop_case(region, expected):
    captures=[]
    template="__RX__,__RY__,__RW__,__RH__,__OX__,__OY__"
    def ps(script, timeout):
        captures.append(tuple(map(int,script.split(","))))
        return ""
    g=dict(_CAP_PS=template, _ps=ps, UIError=ToolError, time=time,
           _CACHE_LOCK=threading.RLock(), _OCR_CACHE={}, _merge_ocr=lambda e:[])
    extract("app/ncodex_win.py", {"_cap"}, g)
    w=dict(min=False,w=100,h=100,l=10,t=20,hwnd=1)
    try:
        g["_cap"](w, region)
    except ToolError as e:
        if expected is None:
            assert not captures
            return str(e)
        raise
    assert expected is not None, "Returned pixels from disjoint crop: "+str(captures)
    assert captures==[expected], f"{captures} != {expected}"
    return captures
case("crop_left_above", lambda: crop_case([0,0,30,40],(0,0,20,20,10,20)))
case("crop_disjoint_left", lambda: crop_case([-100,30,20,20],None))
case("crop_disjoint_above", lambda: crop_case([30,-100,20,20],None))
case("crop_negative_origin", lambda: crop_case([5,25,20,20],(0,5,15,20,10,25)))
case("crop_right_bottom", lambda: crop_case([100,110,50,50],(90,90,10,10,100,110)))

def advertised():
    net = ast.parse((root/"app/transport/network_mcp.py").read_text(encoding="utf-8-sig"))
    candidates=[]
    for n in ast.walk(net):
        if isinstance(n, ast.Call) and n.args and isinstance(n.args[0],ast.Constant) and n.args[0].value=="screen_act":
            for node in ast.walk(n):
                if isinstance(node, ast.Dict):
                    for k,v in zip(node.keys,node.values):
                        if isinstance(k, ast.Constant) and k.value=="enum" and isinstance(v,(ast.List,ast.Tuple)):
                            vals={x.value for x in v.elts if isinstance(x,ast.Constant)}
                            if "click" in vals and "wait_text" in vals: candidates.append(vals)
    assert len(candidates)==1, candidates
    return candidates[0]
def names_in_dispatch(rel):
    module=ast.parse((root/rel).read_text(encoding="utf-8-sig"))
    dispatch=next(n for n in module.body if isinstance(n,ast.FunctionDef) and n.name=="_screen_action")
    found=set()
    for node in ast.walk(dispatch):
        if isinstance(node, ast.Compare) and isinstance(node.left,ast.Name) and node.left.id in ("act","kind"):
            for cmp in node.comparators:
                if isinstance(cmp,ast.Constant) and isinstance(cmp.value,str): found.add(cmp.value)
                elif isinstance(cmp,(ast.Tuple,ast.List)):
                    found.update(x.value for x in cmp.elts if isinstance(x,ast.Constant) and isinstance(x.value,str))
    return found
def action_parity():
    offered=advertised()
    missing=sorted(offered-names_in_dispatch("app/ncodex_winscreen.py"))
    assert not missing, "Advertised but not handled on Windows: "+str(missing)
    return len(offered)

case("windows_action_schema_parity", action_parity)
def action_click_type():
    logged=[]
    g=dict(G={"_xy":lambda a:(a["x"],a["y"]),"_bool":lambda a,k,d=False:a.get(k,d)},
           _err=lambda msg:ToolError(msg), VK={}, BTN_MSG={"left":None}, time=time,
           ST={}, _click=lambda *a:logged.append(("click",a)),
           _keys=lambda *a:logged.append(("keys",a)), _type=lambda *a:logged.append(("type",a)),
           call=lambda f,*a,**k:f(*a))
    extract("app/ncodex_winscreen.py", {"_screen_action","_num"},g)
    out=g["_screen_action"](None,dict(action="click_type",x=5,y=6,text="hello",clear=True,submit=True))
    assert [a[0] for a in logged]==["click","keys","keys","type","keys"], logged
    assert "5,6" in out
    return dict(output=out, operations=logged)
case("windows_click_type_offline", action_click_type)
def action_wait_change():
    bands=iter([[0]*25,[1]*25])
    g=dict(G={"_xy":lambda *a:None},_err=lambda msg:ToolError(msg),VK={},ST={},time=time,
           _screen_bands=lambda *a:next(bands),call=lambda f,*a,**k:f(*a))
    extract("app/ncodex_winscreen.py", {"_screen_action","_num"},g)
    out=g["_screen_action"](None,dict(action="wait_change",timeout=1))
    assert "screen changed" in out, out
    return out
case("windows_wait_change_offline", action_wait_change)

def look_case():
    w=dict(hwnd=1,title="Synthetic controls",proc="stub")
    test_items=[dict(t="Button",x=i,y=i,w=20,h=20,name=f"Button {i} synthetic label",value="",aid=f"button-{i}",state="",flags="") for i in range(80)]
    captures=[]
    def cap(_w,region,**k):
        captures.append(region)
        return {"items":[],"how":"","scale":1.0,"ox":0,"oy":0,"data":b"", "grid":False}
    filters=[]
    def uia(_,mode,**k):
        filters.append(k)
        if k.get("automation_id")=="button-5": return [test_items[5]]
        return test_items
    g=dict(_exact_match=lambda a:a.get("match")=="exact",_ov=lambda:None,_agent=lambda a:"stub",
           _resolve=lambda w_spec:w,_check=lambda w:None,_MODES={"text","controls","all","ocr"},_fmt_win=lambda w:w["title"],
           _uia2=uia,_match=lambda i,*a,**k:i,_ABBR2={"Button":"btn"},_CACHE_LOCK=threading.RLock(),
           _LAST_LOOK=collections.OrderedDict(),_window_pid=lambda _:1,_cls=lambda _:"Test",
           _cap=cap,_ocr_text=lambda *a:"",UIError=ToolError)
    extract("app/ncodex_win.py", {"win_look","_fmt_item"},g)
    def run(args):
        begin=time.perf_counter_ns()
        out=g["win_look"](args)
        return dict(bytes=len(out.encode("utf8")),elapsed_us=(time.perf_counter_ns()-begin)//1000,text=out)
    full=[run(dict(mode="controls",limit=80)) for _ in range(3)]
    exact=[run(dict(mode="controls",automation_id="button-5",match="exact",limit=5)) for _ in range(3)]
    nodelta=[run(dict(mode="controls",fast=True,limit=40,diff=True)) for _ in range(3)]
    assert "button-5" in exact[-1]["text"] and "button-6 " not in exact[-1]["text"]
    assert "diff:" in nodelta[-1]["text"]
    assert all("text" in s for s in exact)
    assert not captures
    return dict(full=full,exact=exact,diff=nodelta,model_tokens=None)
case("uia_compact_response", look_case)

def look_region():
    captures=[]
    w=dict(hwnd=1,title="Synthetic window")
    def cap(_w,region,**k):
        captures.append(region)
        return dict(items=[],how="",scale=1,ox=0,oy=0,data=b"")
    g=dict(_exact_match=lambda a:False, _ov=lambda:None,_agent=lambda a:"stub",_resolve=lambda _:w,
           _check=lambda w:None,_MODES={"controls"},_fmt_win=lambda w:w["title"],_uia2=lambda *a,**k:[],
           _CACHE_LOCK=threading.Lock(),_LAST_LOOK=collections.OrderedDict(),_window_pid=lambda _:1,
           _cap=cap,_ocr_text=lambda *a:"",UIError=ToolError)
    extract("app/ncodex_win.py", {"win_look"},g)
    region=[10,10,30,30]
    g["win_look"](dict(mode="controls",region=region,image=False))
    assert captures==[region], f"Fallback OCR used {captures} instead of the requested area"
    return captures
case("uia_fallback_honors_region", look_region)

def rust_policy(kind):
    source=(root/"desktop/src/main.rs").read_text(encoding="utf-8-sig")
    if kind=="single_instance":
        part=source.split("fn main()",1)[1].split("let event_loop =",1)[0]
        part=part.split("let already_running",1)[-1]
        assert "terminate_process_tree(" not in part and "TerminateProcess(" not in part, "Duplicate launch may terminate existing tree"
        return "duplicate does not directly terminate existing tree (static)"
    if kind=="port":
        part=source.split("fn resolve_target_url(",1)[1].split("fn prepare_fresh_webview_dir",1)[0]
        assert '127.0.0.1:8766' not in part, "Slow-start fallback ignores configured port"
        assert 'port' in part
        return "no hard-coded fallback port (static)"
case("rust_single_instance_source_policy",lambda: rust_policy("single_instance"))
case("rust_custom_port_source_policy", lambda:rust_policy("port"))
report=dict(benchmark_sha256=hashlib.sha256(pathlib.Path(__file__).read_bytes()).hexdigest(),
            root=str(root), source_sha256={p:hashlib.sha256((root/p).read_bytes()).hexdigest() for p in ["app/ncodex_winscreen.py","app/ncodex_win.py","app/transport/network_mcp.py","desktop/src/main.rs"]},
            cases=results, passed=sum(x["ok"] for x in results.values()),total=len(results),
            native_runtime_measured=False)
print(json.dumps(report, indent=2,ensure_ascii=True))
