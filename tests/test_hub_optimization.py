import json, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import ncodex_mcp_hub as h
TOOL = {"name":"search", "description":"Find symbols", "inputSchema":{"type":"object", "required":["q"],"properties":{"q":{"type":"string"}},"additionalProperties":False}}
class HubTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.p=Path(self.tmp.name)
        h.save_hub_config(self.p, {"servers":{x:{"enabled":True,"command":sys.executable,"args":[],"env":{}} for x in ("a","b")}})
        self.client=Mock()
        self.client.list_tools.return_value=[TOOL]
        self.client.call_tool.return_value=("OK",[],False)
    def tearDown(self):
        h._close_client()
        self.tmp.cleanup()
    def test_refresh_only_named(self):
        with patch.object(h,"_get_client",return_value=self.client) as get:
            r=json.loads(h.hub_tool({"action":"search_tools","query":"search","server":"a","refresh":True},self.p))
            self.assertEqual([a.args[1] for a in get.call_args_list],["a"])
            self.assertEqual([x["server"] for x in r["results"]],["a"])
    def test_schema_cached_no_wake(self):
        with patch.object(h,"_get_client",return_value=self.client) as get:
            h.hub_tool({"action":"list_tools","server":"a"},self.p)
            get.reset_mock()
            r=json.loads(h.hub_tool({"action":"get_tool_schema","server":"a","tool":"search"},self.p))
            self.assertEqual(r["inputSchema"],TOOL["inputSchema"])
            get.assert_not_called()
    def test_call_validates(self):
        with patch.object(h,"_get_client",return_value=self.client):
            for tool,args in [("unknown",{}),("search",{}),("search",{"q":42}),("search",{"q":"ok","extra":True})]:
                with self.assertRaises(ValueError): h.hub_tool({"action":"call","server":"a","tool":tool,"arguments":args},self.p)
            self.client.call_tool.assert_not_called()
            self.assertEqual(h.hub_tool({"action":"call","server":"a","tool":"search","arguments":{"q":"ok"}},self.p),"OK")
    def test_fingerprint_config_change(self):
        with patch.object(h,"_get_client",return_value=self.client) as get:
            h.hub_tool({"action":"list_tools","server":"a"},self.p)
            data=h.load_hub_config(self.p)
            data["servers"]["a"]["args"]=["changed"]
            h.save_hub_config(self.p,data)
            get.reset_mock()
            h.hub_tool({"action":"get_tool_schema","server":"a","tool":"search"},self.p)
            get.assert_called_once()
    def test_profile_filter_and_direct_call_unchanged(self):
        d=h.load_hub_config(self.p); d["discovery_profiles"]={"dev":["a"]};d["discovery_profile"]="dev";h.save_hub_config(self.p,d)
        with patch.object(h,"_get_client",return_value=self.client) as get:
            h.hub_tool({"action":"search_tools","refresh":True},self.p)
            self.assertEqual([a.args[1] for a in get.call_args_list],["a"])
            self.assertEqual(h.hub_tool({"action":"call","server":"b","tool":"search","arguments":{"q":"ok"}},self.p),"OK")
    def test_idle_stale_callback(self):
        c=h._StdioMcpClient("a",{},str(self.p))
        c._proc=Mock();c._proc.poll.return_value=None
        with patch.object(h.threading,"Timer") as timer:
            c._arm_idle_unlocked(); old=timer.call_args
            c._arm_idle_unlocked()
            old.args[1](*old.kwargs.get("args",()))
            self.assertTrue(c.is_alive())
    def test_allowed_tool_does_not_wake(self):
        d=h.load_hub_config(self.p); d["servers"]["a"]["allowed_tools"]=["other"];h.save_hub_config(self.p,d)
        with patch.object(h,"_get_client",return_value=self.client) as get:
            with self.assertRaises(ValueError): h.hub_tool({"action":"call","server":"a","tool":"search","arguments":{"q":"x"}},self.p)
            get.assert_not_called()
    def test_native_budget(self):
        tool={"name":"markdown","inputSchema":{"properties":{"max_chars":{"type":"integer"}}}}
        spec={"result_budgets":{"markdown":{"parameter":"max_chars","max":100}}}
        self.assertEqual(h._budget_args(spec,tool,{}),{"max_chars":100})
        self.assertEqual(h._budget_args(spec,tool,{"max_chars":200}),{"max_chars":200})
        self.assertEqual(h._budget_args({},tool,{}),{})
    def test_project_root_rejected_before_spawn(self):
        d=h.load_hub_config(self.p); d["servers"]["a"]["project_root"]=str(self.p.parent);h.save_hub_config(self.p,d)
        with self.assertRaises(ValueError):h._get_client(self.p,"a",[str(self.p)])
    def test_real_mock_stdio_roundtrip(self):
        fixture=self.p/"fixture.py"
        fixture.write_text("import sys,json\nfor line in sys.stdin:\n m=json.loads(line)\n if 'id' not in m: continue\n method=m['method']\n if method=='initialize': r={'protocolVersion':'2024-11-05','capabilities':{'tools':{}},'serverInfo':{'name':'fixture','version':'1'}}\n elif method=='tools/list': r={'tools':[{ 'name':'search','inputSchema':{'type':'object','properties':{'q':{'type':'string'}},'required':['q']}}]}\n elif method=='tools/call': r={'content':[{'type':'text','text':m['params']['arguments']['q']}]}\n else: r={}\n print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':r}),flush=True)\n",encoding="utf-8")
        d=h.load_hub_config(self.p);d["servers"]["a"]["args"]=[str(fixture)];h.save_hub_config(self.p,d)
        result=h.hub_tool({"action":"call","server":"a","tool":"search","arguments":{"q":"hello"}},self.p,[str(self.p)])
        self.assertEqual(result,"hello")
        h._close_client("a")
        self.assertEqual(json.loads(h.hub_tool({"action":"get_tool_schema","server":"a","tool":"search"},self.p,[str(self.p)]))["tool"],"search")
        self.assertNotIn("a",h._CLIENTS)
    def test_refresh_requests_live_listing(self):
        with patch.object(h,"_get_client",return_value=self.client):
            h.hub_tool({"action":"list_tools","server":"a"},self.p)
            self.client.list_tools.reset_mock()
            h.hub_tool({"action":"list_tools","server":"a","refresh":True},self.p)
            self.client.list_tools.assert_called_once_with(refresh=True)
    def test_restart_invalidates_cache(self):
        with patch.object(h,"_get_client",return_value=self.client) as get:
            h.hub_tool({"action":"list_tools","server":"a"},self.p)
            h.hub_tool({"action":"restart","server":"a"},self.p)
            get.reset_mock()
            h.hub_tool({"action":"get_tool_schema","server":"a","tool":"search"},self.p)
            get.assert_called_once()
    def test_scope_cache_cannot_bypass_new_root(self):
        d=h.load_hub_config(self.p);d["servers"]["a"]["project_root"]=str(self.p);h.save_hub_config(self.p,d)
        with patch.object(h,"_get_client",return_value=self.client):
            h.hub_tool({"action":"list_tools","server":"a"},self.p,[str(self.p)])
        with self.assertRaises(ValueError):
            h.hub_tool({"action":"get_tool_schema","server":"a","tool":"search"},self.p,[str(self.p/"other")])
    def test_config_changes_during_rpc_no_cache_no_call(self):
        def mutate(**kwargs):
            d=h.load_hub_config(self.p);d["servers"]["a"]["allowed_tools"]=["other"];h.save_hub_config(self.p,d)
            return [TOOL]
        self.client.list_tools.side_effect=mutate
        with patch.object(h,"_get_client",return_value=self.client):
            with self.assertRaises(ValueError):
                h.hub_tool({"action":"call","server":"a","tool":"search","arguments":{"q":"ok"}},self.p)
            self.client.call_tool.assert_not_called()
            self.assertNotIn("a",h._load_tools_cache(self.p))
    def test_config_change_during_schema_list_no_publish(self):
        def mutate(**kwargs):
            d=h.load_hub_config(self.p);d["servers"]["a"]["allowed_tools"]=["other"];h.save_hub_config(self.p,d)
            return [TOOL]
        self.client.list_tools.side_effect=mutate
        with patch.object(h,"_get_client",return_value=self.client):
            with self.assertRaises(ValueError): h.hub_tool({"action":"list_tools","server":"a"},self.p)
            self.assertNotIn("a",h._load_tools_cache(self.p))
    def test_expired_disk_cache_forces_live_refresh(self):
        with patch.object(h,"_get_client",return_value=self.client):
            h.hub_tool({"action":"list_tools","server":"a"},self.p)
            cache=h._load_tools_cache(self.p)
            cache["a"]["updated"]=0
            h._save_tools_cache(self.p,cache)
            self.client.list_tools.reset_mock()
            h.hub_tool({"action":"get_tool_schema","server":"a","tool":"search"},self.p)
            self.client.list_tools.assert_called_once_with(refresh=True)
    def test_regular_call_does_not_extend_schema_ttl(self):
        with patch.object(h,"_get_client",return_value=self.client):
            h.hub_tool({"action":"list_tools","server":"a"},self.p)
            cache=h._load_tools_cache(self.p)
            earlier=cache["a"]["updated"]-120
            cache["a"]["updated"]=earlier
            h._save_tools_cache(self.p,cache)
            h.hub_tool({"action":"call","server":"a","tool":"search","arguments":{"q":"ok"}},self.p)
            self.assertEqual(h._load_tools_cache(self.p)["a"]["updated"],earlier)
    def test_runtime_stamp_tracks_entrypoint_not_mutable_data(self):
        script=self.p/"server.py";script.write_text("#v1")
        log=self.p/"log.db"
        unrelated=self.p/"payload.py"
        spec={"command":sys.executable,"args":["-u",str(script),str(log),str(unrelated)]}
        before=h._runtime_stamp(spec,str(self.p))
        log.write_text("changing log")
        unrelated.write_text("data file, not executed")
        self.assertEqual(h._runtime_stamp(spec,str(self.p)),before)
        script.write_text("#v2 changed")
        self.assertNotEqual(h._runtime_stamp(spec,str(self.p)),before)
if __name__=="__main__":unittest.main()
