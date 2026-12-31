"""Independent stress checks: integrated hub, isolated temporary mock MCP only."""
import concurrent.futures
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

root=Path(__file__).resolve().parents[1]
sys.dont_write_bytecode=True
sys.path.insert(0,str(root/"app"))
import ncodex_mcp_hub as h
FIXTURE=r'''
import json,sys,time
from pathlib import Path
count=Path(sys.argv[1])
for line in sys.stdin:
    msg=json.loads(line)
    if "id" not in msg:continue
    method=msg["method"]
    if method=="initialize":
        result={"protocolVersion":"2024-11-05","capabilities":{"tools":{}},"serverInfo":{"name":"fixture","version":"1"}}
    elif method=="tools/list":
        result={"tools":[{"name":"echo","inputSchema":{"type":"object","properties":{"q":{"type":"string"}},"required":["q"]}},{"name":"error","inputSchema":{"type":"object"}}]}
    elif method=="tools/call":
        name=msg["params"]["name"]
        q=msg["params"]["arguments"].get("q","")
        with count.open("a",encoding="utf8") as f:f.write(q+"\n")
        if q=="invalid":
            print("bad JSON",flush=True);sys.exit(0)
        time.sleep(0.02)
        result={"content":[{"type":"text","text":"fixture error" if name=="error" else q}],"isError":name=="error"}
    else:
        result={}
    print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":result}),flush=True)
'''
class Stress(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.p=Path(self.tmp.name)
        self.fixture=self.p/"fixture.py";self.fixture.write_text(FIXTURE,encoding="utf8")
        self.log=self.p/"count.txt"
        self.spec={"enabled":True,"command":sys.executable,"args":[str(self.fixture),str(self.log)],"env":{}}
        h.save_hub_config(self.p,{"servers":{"mock":self.spec,"other":self.spec}})
        self.roots=[str(self.p)]
    def tearDown(self):
        h._close_client();self.tmp.cleanup()
    def call(self,q,name="echo"):
        return h.hub_tool({"action":"call","server":"mock","tool":name,"arguments":{"q":q} if name=="echo" else {}},self.p,self.roots)
    def test_concurrent_1_3_6_exactly_once(self):
        self.call("warm")
        sent=[]
        for workers in (1,3,6):
            payloads=[f"worker{workers}-{i}" for i in range(workers)]
            barrier=threading.Barrier(workers)
            def invoke(q):barrier.wait(timeout=5);return self.call(q)
            start=time.perf_counter()
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
                results=list(ex.map(invoke,payloads))
            elapsed=time.perf_counter()-start
            self.assertEqual(results,payloads)
            sent.extend(payloads)
            print(f"PERF concurrency={workers} aggregate={elapsed:.3f}s ops={workers} throughput={workers/elapsed:.1f}/s")
        self.assertCountEqual(self.log.read_text(encoding="utf8").splitlines(),["warm",*sent])
    def test_error_preserved_no_duplicate(self):
        result=self.call("",name="error")
        self.assertEqual(result,("fixture error",[],True))
        self.assertEqual(self.log.read_text(encoding="utf8").splitlines(),[""])
    def test_invalid_json_exit_not_replayed(self):
        with self.assertRaises(Exception):self.call("invalid")
        self.assertEqual(self.log.read_text(encoding="utf8").splitlines(),["invalid"])
    def test_timeout_not_replayed(self):
        client=h._get_client(self.p,"mock",self.roots)
        client.list_tools(refresh=True)
        with patch.object(client,"_send_unlocked",wraps=client._send_unlocked) as send,patch.object(client,"_recv_for_id_unlocked",side_effect=TimeoutError("fixture timeout")):
            with self.assertRaises(TimeoutError):client.call_tool("echo",{"q":"timeout"})
            self.assertEqual(send.call_count,1)
    def test_expire_restart_and_profiles(self):
        d=h.load_hub_config(self.p);d["discovery_profiles"]={"dev":["mock"]};d["discovery_profile"]="dev";d["servers"]["mock"]["allowed_tools"]=["echo"];h.save_hub_config(self.p,d)
        result=json.loads(h.hub_tool({"action":"search_tools","refresh":True},self.p,self.roots))
        self.assertEqual([(x["server"],x["tool"]) for x in result["results"]],[("mock","echo")])
        self.assertNotIn("other",h._CLIENTS)
        with self.assertRaises(ValueError):self.call("",name="error")
        cache=h._load_tools_cache(self.p);cache["mock"]["updated"]=0;h._save_tools_cache(self.p,cache)
        client=h._CLIENTS["mock"]
        with patch.object(client,"list_tools",wraps=client.list_tools) as call:
            h.hub_tool({"action":"get_tool_schema","server":"mock","tool":"echo"},self.p,self.roots)
            call.assert_called_with(refresh=True)
        h.hub_tool({"action":"restart","server":"mock"},self.p,self.roots)
        self.assertNotIn("mock",h._load_tools_cache(self.p))
        self.assertNotIn("mock",h._CLIENTS)
        self.assertEqual(self.call("after-restart"),"after-restart")
    def test_active_call_stale_timer_cannot_close(self):
        self.call("warm")
        c=h._CLIENTS["mock"]
        generation=c._idle_generation
        h._IDLE_TIMEOUT_SEC=getattr(h,"IDLE_TIMEOUT_SEC",300)
        with c._lock:
            c._cancel_idle_unlocked()
            thread=threading.Thread(target=c._on_idle_timeout,args=(generation,))
            thread.start()
            time.sleep(.03)
            self.assertTrue(c.is_alive())
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(c.is_alive())
        self.assertEqual(self.call("still-active"),"still-active")
    def test_config_change_during_schema_blocks_call(self):
        self.call("warm")
        c=h._CLIENTS["mock"]
        old=c.list_tools
        def listing(**kw):
            result=old(**kw)
            d=h.load_hub_config(self.p);d["servers"]["mock"]["allowed_tools"]=["error"];h.save_hub_config(self.p,d)
            return result
        with patch.object(c,"list_tools",side_effect=listing):
            with self.assertRaises(ValueError):self.call("denied")
        self.assertEqual(self.log.read_text(encoding="utf8").splitlines(),["warm"])
if __name__=="__main__":unittest.main(verbosity=2)
