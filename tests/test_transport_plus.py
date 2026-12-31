"""Staging-only synthetic restart/notification/provider tests."""
from __future__ import annotations
import json, os, pathlib, subprocess, sys, tempfile, threading, time, types
APP=pathlib.Path(__file__).resolve().parent.parent/"app"
OUT=pathlib.Path(__file__).parent
TOKEN="fixture-auth-not-a-real-token-123456789"
SID="fixture-issued-session-a"
SID2="fixture-issued-session-b"
def load():
    sys.path.insert(0,str(APP))
    import ncodex as n
    n.CFG={"token":TOKEN,"tunnel":"none"}
    n.log=lambda *a:None
    n.notify=lambda *a:None
    n.BUS.emit=lambda *a:None
    assert n.resume_sync(), "recovery unavailable"
    return n
def stage1(path):
    n=load()
    n.session_initialized(SID)
    n.session_initialized(SID2)
    a=n.session_touch(SID,"fake")
    b=n.session_touch(SID2,"fake")
    assert a!=b
    n.CTX.wire_sid=SID;n.CTX.session=a
    n.post_message("user","synthetic Activity body, no private data",a)
    msg=n.take_user_messages(a)
    n._arm_reply_gate(a,msg)
    op=json.loads(n.tool_operation_status({"action":"reserve"}))["operation_id"]
    fixture={"a":a,"b":b,"op":op}
    (path/"fixture.json").write_text(json.dumps(fixture),encoding="utf-8")
    def interrupted(p,c):
        snap=n._RESUME_STORE.snapshot(n._RESUME_SCOPE)
        assert snap["receipts"][op]["state"]=="running"
        # Simulated abrupt daemon death after durable intent, before completion.
        os._exit(0)
    mcp=types.SimpleNamespace(call_tool=interrupted)
    n._dispatch_reserved(mcp,{"name":"fixture_write","arguments":{"x":"unchanged","ncodex_operation_id":op}},{"sid":SID,"key":a})
    raise AssertionError("fixture must terminate during operation")
def stage2(path):
    n=load()
    f=json.loads((path/"fixture.json").read_text(encoding="utf-8"))
    a=n.session_touch(SID,"fake")
    b=n.session_touch(SID2,"fake")
    n.CTX.wire_sid=SID;n.CTX.session=a
    checks={}
    checks["stable_auth_scoped_session"]=a==f["a"] and b==f["b"] and a!=b
    checks["other_session_inbox_private"]=not n.take_user_messages(b,include_unacked=True)
    recovered=n.tool_check_user_messages({"wait_sec":0})
    checks["inbox_recovered_before_ack"]="synthetic Activity body" in str(recovered)
    checks["reply_gate_recovered"]=bool(n._pending_reply_gate(a))
    n.tool_message_user({"text":"synthetic acknowledgment"})
    checks["inbox_ack_removes"]=not n._pending_for(a,include_unacked=True)
    # A second independent process reads the persisted ACK before token rotation.
    proof=subprocess.run([sys.executable,"-B",__file__,"ack_restart",str(path)],capture_output=True,text=True,timeout=15)
    checks["ack_retained_after_another_restart"]=proof.returncode==0
    status=json.loads(n.tool_operation_status({"operation_id":f["op"]}))
    called=[]
    mcp=types.SimpleNamespace(call_tool=lambda p,c:called.append(True) or n._tool_result("fixture"))
    ret=n._dispatch_reserved(mcp,{"name":"fixture_write","arguments":{"x":"unchanged","ncodex_operation_id":f["op"]}},{"sid":SID,"key":a})
    checks["crash_receipt_unknown_no_replay"]=status["state"]=="unknown" and status["outcome_unknown"] and ret["isError"] and not called
    raw=(path/"state"/"transport-recovery"/"state.bin").read_bytes()
    checks["no_raw_token_or_sid"]=TOKEN.encode() not in raw and SID.encode() not in raw
    checks["windows_dpapi_or_posix_private"]=raw.startswith(b"NCX1W") if os.name=="nt" else raw.startswith(b"NCX1P")
    checks["auto_switch_blocked_unknown"]=not n.transport_switch_begin(automatic=True)
    # Exact Handler method under synthetic context; no socket opened.
    request=types.SimpleNamespace(_route=lambda:("mcp",None),command="GET",
        headers={"Accept":"text/event-stream"},_client_ip=lambda:"fixture",_authorized=lambda _:True,
        _session_id=lambda:SID, server=types.SimpleNamespace(mcp=types.SimpleNamespace(wait_for_schema=lambda _:"changed")),
        _send=lambda code,body,**kw:(code,body,kw))
    status,body,headers=n.Handler.do_GET(request)
    request.headers={"Accept":"application/json"}
    legacy=n.Handler.do_GET(request)
    request.headers={"Accept":"text/event-stream"}
    request._authorized=lambda _:False
    saved_failure=n._note_failure
    n._note_failure=lambda _:None
    deny=n.Handler.do_GET(request)
    n._note_failure=saved_failure
    checks["get_sse_protocol_auth"]=status==200 and "notifications/tools/list_changed" in body and headers["ctype"].startswith("text/event-stream") and legacy[0]==405 and deny[0]==401
    # Store failure before dispatch must not start the stub mutation.
    fresh=json.loads(n.tool_operation_status({"action":"reserve"}))["operation_id"]
    original_commit=n._RESUME_STORE.commit
    def denied_commit(*a,**kw): raise OSError("synthetic write error")
    n._RESUME_STORE.commit=denied_commit
    refused=n._dispatch_reserved(mcp,{"name":"fixture_write","arguments":{"ncodex_operation_id":fresh}},{"sid":SID,"key":a})
    n._RESUME_STORE.commit=original_commit
    checks["commit_failure_no_dispatch"]=refused["isError"] and not called
    locks=n._get_batch_locks([str(i) for i in range(5000)])
    checks["bounded_batch_lock_stripes"]=len(locks)<=128 and len(set(locks))==len(locks)
    n.CFG["token"]="different-fixture-auth-token-12345678"
    assert n.resume_sync()
    new=n.session_touch(SID,"fake")
    n.CTX.session=new
    checks["rotation_isolates"]=new!=a and not n._pending_for(new,include_unacked=True) and not n._RECEIPTS
    # Condition wake test without sockets: a real subscription is waiting.
    m=object.__new__(n.McpServer)
    m._schema_lock=threading.RLock();m._schema_cond=threading.Condition(m._schema_lock);m._schema_seen={SID:"old"};m._schema_waiters=set();m.schema_revision="old"
    r=[]
    t=threading.Thread(target=lambda:r.append(m.wait_for_schema(SID,2)))
    t.start()
    for _ in range(100):
        if SID in m._schema_waiters:break
        time.sleep(.001)
    start=time.monotonic()
    with m._schema_cond:
        m.schema_revision="new"
        m._schema_cond.notify_all()
    t.join(timeout=1)
    checks["immediate_get_wake"]=r==["changed"] and time.monotonic()-start<1
    # No provider contacted: pure selection, explicit stable config only.
    cfg={"tunnel_fallbacks":["cloudflared","none","ngrok","relay"],"ngrok_domain":"example.invalid",
         "ngrok_authtoken":"fixture","relay_url":"https://relay.example.invalid","relay_secret":"fixture-not-real-012345678901"}
    policy=n.FailoverPolicy("cloudflared",cfg)
    policy.failed(); one=policy.next_provider()
    policy.failed(); two=policy.advance()
    checks["configured_failover_only"]=policy.providers==["cloudflared","ngrok","relay"] and one is None and two=="ngrok"
    checks["endpoint_match_guard"]=n._endpoint_matches("ngrok","https://example.invalid",cfg) and not n._endpoint_matches("ngrok","https://other.invalid",cfg)
    checks["default_no_failover"]=n.FailoverPolicy("relay",{}).providers==["relay"]
    checks["transport_active_blocks"]=(setattr(n,"_TRANSPORT_ACTIVE",1) is None and not n.transport_switch_begin(automatic=True))
    n._TRANSPORT_ACTIVE=0
    # Run the actual supervisor against fake child workers. An alternate is
    # started only after the previous worker stops, without any network calls.
    launched=[]
    active=[]
    class Child(threading.Thread):
        def __init__(self,port,on_url,kind="relay"):
            super().__init__(daemon=True)
            self.kind=kind;self.on_url=on_url;self.stop_evt=threading.Event()
        def run(self):
            launched.append(self.kind);active.append(self.kind)
            if len(active)>1:
                launched.append("overlap")
            self.stop_evt.wait()
            active.remove(self.kind)
        def stop(self):self.stop_evt.set()
    original_tunnel=n.Tunnel;original_relay=n.RelayTunnel
    n.Tunnel=Child;n.RelayTunnel=Child
    supervisor=n.TunnelFailover(12345,lambda _:None,"cloudflared",cfg)
    supervisor.start()
    for _ in range(100):
        if supervisor.child and launched:break
        time.sleep(.01)
    supervisor._failed();supervisor._failed()
    for _ in range(200):
        if len(launched)>1:break
        time.sleep(.01)
    stopped=supervisor.stop()
    n.Tunnel=original_tunnel;n.RelayTunnel=original_relay
    checks["supervisor_switch_no_overlap"]=launched==["cloudflared","ngrok"] and not active and stopped
    # The original provider line must never be logged or retained verbatim.
    messages=[]
    saved_log=n.log
    n.log=lambda text:messages.append(str(text))
    n.CFG["relay_secret"]="synthetic-relay-secret-for-test-only"
    fake=object.__new__(original_tunnel);fake.seen_errors={}
    original_tunnel.log_error(fake,"ERROR synthetic-relay-secret-for-test-only proxy https://fixture-user:fixture-pass@example.invalid")
    for i in range(300):
        suffix=chr(65+i//26)+chr(65+i%26)
        original_tunnel.log_error(fake,"ERROR unique "+suffix)
    n.log=saved_log
    checks["provider_diagnostic_redacted_bounded"]=(len(fake.seen_errors)<=256 and
        not any(x in " ".join(messages+list(fake.seen_errors)) for x in
                ("synthetic-relay-secret-for-test-only","fixture-user","fixture-pass")))
    (path/"stage2.json").write_text(json.dumps(checks,indent=2),encoding="utf-8")
def ack_restart(path):
    n=load()
    f=json.loads((path/"fixture.json").read_text(encoding="utf-8"))
    a=n.session_touch(SID,"fake")
    n.CTX.wire_sid=SID;n.CTX.session=a
    assert a==f["a"] and not n._pending_for(a,include_unacked=True) and not n._pending_reply_gate(a)


def expired_setup(path):
    n=load()
    n.session_initialized(SID)
    owner=n.session_touch(SID,"fixture")
    # This older running receipt would be pruned immediately at next startup.
    # Its uncertain effects must still prohibit automatic endpoint switching.
    n._RESUME_STORE.commit(n._RESUME_SCOPE,receipts={"e"*32:{
        "owner":owner,"state":"running","time":time.time()-7200,"digest":"f"*64}},
        transport_uncertain=False)


def expired_restart(path):
    n=load()
    assert not n._RECEIPTS
    assert n._AUTO_SWITCH_BLOCKED
    assert n._RESUME_STORE.snapshot(n._RESUME_SCOPE)["transport_uncertain"] is True
    assert not n.transport_switch_begin(automatic=True)
    (path/"expired-proof.json").write_text(json.dumps({"expired_unknown_remains_blocked":True}),encoding="utf-8")


import unittest
class TransportPlus(unittest.TestCase):
    def test_recovery_schema_and_failover_in_isolation(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-recovery-plus-") as d:
            p=pathlib.Path(d)
            env={**os.environ,"NCODEX_STATE":str(p/"state"),"NCODEX_CONFIG":str(p/"no-config.json"),"PYTHONDONTWRITEBYTECODE":"1"}
            for stage in ("stage1","stage2"):
                proc=subprocess.run([sys.executable,"-B",__file__,stage,d],env=env,capture_output=True,text=True,timeout=45)
                self.assertEqual(proc.returncode,0,proc.stderr[-3000:])
            results=json.loads((p/"stage2.json").read_text(encoding="utf-8"))
            self.assertTrue(all(v is True for v in results.values()),results)

    def test_expired_unknown_still_blocks_auto_failover(self):
        with tempfile.TemporaryDirectory(prefix="ncodex-expired-receipt-") as d:
            p=pathlib.Path(d)
            env={**os.environ,"NCODEX_STATE":str(p/"state"),"NCODEX_CONFIG":str(p/"no-config.json"),"PYTHONDONTWRITEBYTECODE":"1"}
            for stage in ("expired_setup","expired_restart"):
                proc=subprocess.run([sys.executable,"-B",__file__,stage,d],env=env,capture_output=True,text=True,timeout=30)
                self.assertEqual(proc.returncode,0,proc.stderr[-3000:])
            self.assertTrue(json.loads((p/"expired-proof.json").read_text(encoding="utf-8"))["expired_unknown_remains_blocked"])

if __name__=="__main__":
    if len(sys.argv)>1 and sys.argv[1] in ("stage1","stage2","ack_restart","expired_setup","expired_restart"):
        path=pathlib.Path(sys.argv[2])
        ({"stage1":stage1,"stage2":stage2,"ack_restart":ack_restart,
          "expired_setup":expired_setup,"expired_restart":expired_restart}[sys.argv[1]])(path)
    else:
        unittest.main()
