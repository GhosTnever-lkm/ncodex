"""Isolated Ncodex regressions. No real Win32 calls, hooks, cursor or GUI."""
import ast
import contextlib
import ctypes
import sys
import threading
import time
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1] / "app"

def source(name):
    return (APP / name).read_text(encoding="utf-8-sig")

def block(src, name, owner=None, optional=False):
    nodes = ast.parse(src).body
    if owner:
        nodes = next(n.body for n in nodes if isinstance(n, ast.ClassDef) and n.name == owner)
    node = next((n for n in nodes if getattr(n, "name", None) == name), None)
    if node is None and optional:
        return ""
    start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
    return "\n".join(src.splitlines()[start-1:node.end_lineno])

class Fn:
    def __init__(self, impl): self.impl = impl
    def __call__(self, *args): return self.impl(*args)

def run_monitor(events, *, cursor_ok=True):
    ns = {}
    cursor = (100, 200)
    with mock.patch.object(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, create=True):
        exec(compile(source("ncodex_win_input.py"), "ncodex_win_input.py", "exec"), ns)
    mon = ns["PhysicalInputMonitor"]()
    tag = ns["INPUT_TAG"]
    outcomes = []
    clock = types.SimpleNamespace(now=100.0)
    clock.monotonic = lambda: clock.now
    ns["time"] = clock
    remaining = list(events)
    def get_cursor(point):
        assert not mon._ready.is_set()
        if cursor_ok:
            point._obj.x, point._obj.y = cursor
            return 1
        return 0
    def message(*_):
        assert mon._ready.is_set()
        if not remaining: return 0
        remaining.pop(0)(mon, tag, clock)
        outcomes.append((mon.snapshot()[0], mon.ambiguous_generation, mon.own_generation, mon.take_emergency()))
        return 1
    def fake_dll(_name, **_kw):
        funcs = {"SetWindowsHookExW": lambda *_: 1, "UnhookWindowsHookEx": lambda *_: 1,
                 "CallNextHookEx": lambda *_: 0, "PeekMessageW": lambda *_: 0,
                 "GetMessageW": message, "PostThreadMessageW": lambda *_: 1,
                 "GetAsyncKeyState": lambda _: 0, "GetCursorPos": get_cursor,
                 "GetModuleHandleW": lambda _: 1, "GetCurrentThreadId": lambda: 1}
        return types.SimpleNamespace(**{k: Fn(v) for k,v in funcs.items()})
    with mock.patch.object(ctypes, "WinDLL", fake_dll, create=True):
        mon._run()
    return outcomes

def move(x, y, *, flags=0, own=False):
    return lambda mon, tag, _c: mon.record_mouse(0x200, x, y, 0, flags, tag if own else 0)

def key(vk, down, *, dt=0, own=False):
    def event(mon, tag, clock):
        clock.now += dt
        mon.record_keyboard(vk, down, 0x10 if own else 0, tag if own else 0)
    return event

class InputBaselineRegression(unittest.TestCase):
    def test_first_same_position_is_not_movement(self):
        self.assertEqual(run_monitor([move(100,200)])[0][0],0)
    def test_real_movement_and_duplicate(self):
        rows=run_monitor([move(101,200),move(101,200),move(100,200)])
        self.assertEqual([x[0] for x in rows],[1,1,2])
    def test_failed_position_read_remains_conservative(self):
        self.assertEqual(run_monitor([move(100,200)],cursor_ok=False)[0][0],1)
    def test_tagged_input_and_real_movement(self):
        rows=run_monitor([key(0x12,True,own=True),key(0x10,True,own=True),
                          key(0x10,False,own=True),key(0x12,False,own=True),
                          move(101,200,flags=1,own=True),move(100,200,flags=1),move(101,200)])
        self.assertEqual([x[0] for x in rows],[0,0,0,0,0,0,1])
        self.assertEqual(rows[-1][1:3],(1,5))
    def test_double_escape_pause_and_late_second_escape(self):
        rows=run_monitor([key(0x1b,True),key(0x1b,True,dt=.1),key(0x1b,False),
                          key(0x1b,True,dt=.2),key(0x1b,False),key(0x13,True)])
        self.assertEqual([x[3] for x in rows],[None,None,None,"2×Esc",None,"Pause/Break"])
        rows=run_monitor([key(0x1b,True),key(0x1b,False),key(0x1b,True,dt=.51)])
        self.assertTrue(all(x[3] is None for x in rows))

OVERLAY_HEAD = '''
import contextlib, contextvars, types, re
_DEFAULT = "default"
_AGENT_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
VK_ESCAPE = 0x1b
VK_PAUSE = 0x13
user32 = types.SimpleNamespace(GetAsyncKeyState=lambda *_: 0)
class TakeoverAborted(Exception): pass
'''
OVERLAY_STUB = '''
class Overlay:
    def __init__(self):
        self._epoch=0
        self._lock=threading.RLock()
        self._scopes=set()
        self._scope=contextvars.ContextVar("cursor_scope",default=None)
        self._aborted=False
        self._abort_reason=""
        self._lanes={}
        self._native_cursors=[]
        self._last_esc_ts=0.
        self._last_esc_down=False
        self._clock=time.monotonic
        self.takeover_guard=True
        self.enabled=True
    def _raw(self,*args,**kwargs): return True
    def is_aborted(self): return self.poll_escape_key()
'''
class OwnerStopRegression(unittest.TestCase):
    def setUp(self):
        overlay=source("ncodex_overlay.py")
        win=source("ncodex_win.py")
        name="_ncodex_regression_"+uuid.uuid4().hex
        m=self.m=types.ModuleType(name)
        sys.modules[name]=m
        self.addCleanup(sys.modules.pop,name,None)
        p=mock.patch.dict(sys.modules,{"ncodex_win_input": types.SimpleNamespace(
            physical_key_down=lambda _:False,take_emergency=lambda:None)})
        p.start(); self.addCleanup(p.stop)
        methods=("cursor_scope","_owner","_revoked","_permit","_latch","trigger_abort",
                 "_clear_state","clear_all","poll_escape_key")
        code=(source("ncodex_win_scheduler.py")+"\n"+OVERLAY_HEAD+"\n"+
              block(overlay,"_identity")+"\n"+block(overlay,"_Scope")+"\n"+
              OVERLAY_STUB+"\n"+"\n".join(block(overlay,n,"OverlayManager") for n in methods)+"\n"+
              "from contextlib import nullcontext\n"+
              "\n".join(block(win,n,optional=n=="_win_act_scoped") for n in
                        ("_stopped","_owner_takeover","win_act","_win_act_scoped")))
        exec(compile(code,name,"exec"),m.__dict__)
        m._SCHED=m.Scheduler(timeout=2);m._OVERLAY=m.Overlay();m._CTX=threading.local()
        m.STOP_FILE=types.SimpleNamespace(exists=lambda:False)
        m.take_emergency=lambda:None;m.physical_key_down=lambda _:False;m._observed_owner=lambda:False
        m.UIError=RuntimeError;m._agent=lambda _: "preflight";m._MODES=();m.MAX_ACTIONS=128
        m._preflight_batch=lambda *a:None;m._exact_match=lambda _:None;m._check=lambda _:None
        m._window_pid=lambda _:101
    def test_request_in_preflight_cannot_survive_stop_resume(self):
        m=self.m;resolving=threading.Event();proceed=threading.Event();entered=[];errors=[]
        def resolve(_):
            resolving.set();assert proceed.wait(2);return {"hwnd":1}
        m._resolve=resolve
        def execute(_): entered.append("action body");return "stub"
        m._win_act_batch=execute
        def call():
            try: m.win_act({"actions":[{"action":"click","window":"test"}]})
            except Exception as e: errors.append(e)
        t=threading.Thread(target=call);t.start()
        try:
            self.assertTrue(resolving.wait(1))
            self.assertEqual(m._SCHED.snapshot()["batch"]["active"],0)
            m._owner_takeover("synthetic owner stop");m._OVERLAY.clear_all()
        finally: proceed.set();t.join(2)
        self.assertFalse(t.is_alive());self.assertEqual(entered,[]);self.assertEqual(len(errors),1)
        self.assertIn("canceled",str(errors[0]))
        self.assertEqual(m.win_act({"actions":[{"action":"click","window":"test"}]}),"stub")
        self.assertEqual(entered,["action body"])
    def test_queued_scope_stays_revoked_after_immediate_resume(self):
        m=self.m
        for genuine in (True,False):
            active=threading.Event();waiting=threading.Event();release=threading.Event();probe=threading.Event();results={}
            def running():
                with m._OVERLAY.cursor_scope("A"):
                    with m._SCHED.batch("A",[1],stopped=m._stopped) as lease:
                        m._CTX.lease=lease;active.set();assert release.wait(2)
                        results["active"]=m._stopped()
            def queued():
                def blocked_probe(): waiting.set();assert probe.wait(2);return m._stopped()
                try:
                    with m._OVERLAY.cursor_scope("B"):
                        with m._SCHED.batch("B",[1],stopped=blocked_probe): results["queued"]="wrongly granted"
                except m.SchedulingError as e: results["queued"]=e.code
            a=threading.Thread(target=running);b=threading.Thread(target=queued);a.start()
            try:
                self.assertTrue(active.wait(1));b.start();self.assertTrue(waiting.wait(1))
                if genuine: m._owner_takeover("synthetic")
                else: m._OVERLAY.trigger_abort("panel synthetic")
                m._OVERLAY.clear_all()
            finally:
                release.set();probe.set();a.join(2)
                if b.ident is not None:b.join(2)
            self.assertEqual(results,{"active":True,"queued":"cancelled"})
            self.assertFalse(a.is_alive() or b.is_alive())
if __name__=="__main__": unittest.main()
