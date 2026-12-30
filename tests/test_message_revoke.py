"""Isolated activity-message tests; never import production ncodex or open desktop."""
import ast, collections, datetime, pathlib, threading, time, unittest, types, sys, json, tempfile
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parent.parent / 'app'))
from ncodex_swarm import SwarmManager
P=pathlib.Path(__file__).resolve().parents[1] / "app" / "transport" / "network_mcp.py"
NAMES={"post_message","cancel_message","revoke_message","_pending_for","_arm_reply_gate","_pending_reply_gate","_clear_reply_gate","take_user_messages","_pending_revocations","take_revocation_notices","tool_check_user_messages","format_user_messages"}
class FakeBus:
    boot="fixture-boot"
    def __init__(self):self.events=[]
    def emit(self,kind,obj):self.events.append((kind,obj))
class FakeSwarm:
    def __init__(self):self.revoked=[]
    def revoke_user_message(self,mid):self.revoked.append(mid)
class MessageRevoke(unittest.TestCase):
    def setUp(self):
        tree=ast.parse(P.read_text(encoding="utf-8"))
        tree.body=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in NAMES]
        lock=threading.RLock()
        self.g=dict(time=time,datetime=datetime.datetime,CTX=types.SimpleNamespace(session='a',call=None),_int=lambda a,k,d,lo,hi:a.get(k,d),ACT_LOCK=lock,MSG_COND=threading.Condition(lock),BUS=FakeBus(),SWARM=FakeSwarm(),_COUNTERS={"msg":0},MESSAGES=collections.deque(maxlen=400),AWAITING_REPLY={},REPLY_GATE_TTL=300,MSG_TTL=1200,log=lambda *_:None)
        exec(compile(tree,str(P),"exec"),self.g)
    def post(self,text="alpha",target=None,sender="user",atts=None):
        return self.g["post_message"](sender,text,target,attachments=atts)
    def revoke(self,msg):
        return self.g["revoke_message"](msg["id"],"fixture-boot")
    def take(self,key):
        return self.g["take_user_messages"](key)
    def test_revoke_queued(self):
        m=self.post(atts=[{"name":"a"}])
        result=self.revoke(m)
        self.assertEqual(result["status"],"revoked")
        self.assertEqual(result["text"],"")
        self.assertEqual(result["attachments"],[])
        self.assertEqual(self.take("one"),[])
        self.assertEqual(self.revoke(m),result)
    def test_wrong_boot_and_ai(self):
        m=self.post(sender="agent")
        self.assertIsNone(self.revoke(m))
        u=self.post()
        self.assertIsNone(self.g["revoke_message"](u["id"],"other-boot"))
        self.assertEqual(len(self.take("one")),1)
    def test_partial_and_gate(self):
        a=self.post("same"); b=self.post("same")
        taken=self.take("a")
        self.g["_arm_reply_gate"]("a",taken)
        self.assertEqual(self.revoke(a)["delivered_to"],["a"])
        self.assertEqual(self.g["_pending_reply_gate"]("a"),["Activity message #"+str(b["id"])])
        self.assertEqual([m["id"] for m in self.take("b")],[b["id"]])
        self.g["_arm_reply_gate"]("a",taken) # stale delivery snapshot
        self.assertEqual(self.g["_pending_reply_gate"]("a"),["Activity message #"+str(b["id"])])
    def test_queued_direct_and_race(self):
        for i in range(20):
            m=self.post(str(i),"t")
            gate=threading.Barrier(2); out=[]
            def send():gate.wait();out.extend(self.take("t"))
            th=threading.Thread(target=send);th.start();gate.wait()
            revoked=self.revoke(m);th.join(2)
            self.assertFalse(th.is_alive())
            self.assertEqual(bool(revoked["delivered_to"]),bool(out))
            self.assertEqual(self.take("t"),[])
            self.assertEqual(self.take("other"),[])
            if out:self.assertEqual(out[0]["text"],str(i))
    def test_corrective_notice_only_for_recipient(self):
        m=self.post("private original")
        self.take("a")
        self.revoke(m)
        notice=self.g["take_revocation_notices"]
        self.assertEqual(notice("b"),"")
        s=notice("a")
        self.assertIn("#"+str(m["id"]),s)
        self.assertIn("not erased",s)
        self.assertNotIn("private original",s)
        self.assertEqual(notice("a"),"")
    def test_swarm_race(self):
        # Real manager, never configure live state or invoke desktop.
        sm=SwarmManager()
        sm._agents={"a":{"state":"working"},"b":{"state":"working"}}
        self.g["SWARM"]=sm
        lock=self.g["ACT_LOCK"]
        for i in range(30):
            m=self.post("secret-"+str(i))
            mid=m["id"]
            gate=threading.Barrier(2)
            def valid():
                with lock:
                    return any(x["id"]==mid and x["status"]!="revoked" for x in self.g["MESSAGES"])
            def wake():gate.wait();sm.notify_user_message(None,mid,valid)
            th=threading.Thread(target=wake);th.start();gate.wait()
            self.revoke(m);th.join(2)
            self.assertFalse(th.is_alive())
            self.assertFalse(any(ev.get("message_id")==mid for q in sm._wake_queues.values() for ev in q))
            self.assertNotIn("secret-",str(sm._wake_queues))
        m=self.post("direct","not-an-agent")
        sm._leader_sid="a"
        sm.notify_user_message("not-an-agent",m["id"],lambda:True)
        self.assertFalse(any(ev.get("message_id")==m["id"] for q in sm._wake_queues.values() for ev in q))
    def test_revoke_http_handler(self):
        class UIError(Exception):
            def __init__(self,msg,code): self.code=code
        pp=P.parent.parent/"ui_server"/"panel.py"
        ast_tree=ast.parse(pp.read_text(encoding="utf-8"))
        ast_tree.body=[n for n in ast_tree.body if isinstance(n,ast.FunctionDef) and n.name=="_ui_revoke_message"]
        self.g["UIError"]=UIError
        exec(compile(ast_tree,str(pp),"exec"),self.g)
        handler=self.g["_ui_revoke_message"]
        with self.assertRaises(UIError) as err:handler({"id":1,"boot":"other"})
        self.assertEqual(err.exception.code,409)
        agent=self.post(sender="agent")
        with self.assertRaises(UIError) as err:handler({"id":agent["id"],"boot":"fixture-boot"})
        self.assertEqual(err.exception.code,404)
        m=self.post("alpha",atts=[{"name":"a"}])
        result=handler({"id":m["id"],"boot":"fixture-boot"})
        self.assertEqual(result["message"]["text"],"")
        self.assertEqual(result["message"]["attachments"],[])
        self.assertEqual(result,handler({"id":m["id"],"boot":"fixture-boot"}))
    def test_check_user_messages_and_correction(self):
        get=self.g["tool_check_user_messages"]
        m=self.post("withdrawn before delivery","a")
        self.revoke(m)
        self.assertNotIn("withdrawn before delivery",get({}))
        n=self.post("original delivered","a")
        self.assertIn("original delivered",get({}))
        self.revoke(n)
        s=get({})
        self.assertIn("revoked Activity message",s)
        self.assertNotIn("original delivered",s)
        self.assertEqual(get({}),"No new messages from the user.")
    def test_legacy_cancel_and_event_revision(self):
        m=self.post("alpha","a")
        self.assertTrue(self.g["cancel_message"](m["id"]))
        self.assertEqual(self.take("a"),[])
        self.assertTrue(self.g["cancel_message"](m["id"]))
        events=[obj for k,obj in self.g["BUS"].events if k=="message"]
        self.assertGreater(events[-1]["rev"],events[0]["rev"])
        self.assertEqual(events[-1]["text"],"")
if __name__=="__main__":unittest.main()
