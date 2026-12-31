"""Regression tests on extracted source methods; no actual networking."""
import ast,collections,hashlib,threading,types,time,unittest
from pathlib import Path
SOURCE=ast.parse((Path(__file__).resolve().parents[1]/"app/transport/network_mcp.py").read_text(encoding='utf-8'))
def extract(wanted,methods=()):
 nodes=[n for n in SOURCE.body if getattr(n,'name',None) in wanted]
 for cl,meth in methods:
  c=next(n for n in SOURCE.body if isinstance(n,ast.ClassDef) and n.name==cl)
  nodes.append(next(n for n in c.body if isinstance(n,ast.FunctionDef) and n.name==meth))
 f=ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0)
 return compile(ast.fix_missing_locations(ast.Module(body=[f]+nodes,type_ignores=[])),'candidate','exec')
class Transport(unittest.TestCase):
 def setUp(self):
  self.events=[]
  self.ns=dict(CHAT_GAP=900,SID_CHAT=collections.OrderedDict(),SESSIONS=collections.OrderedDict(),
   CALLS=collections.deque(maxlen=400),ACTIVE_CALLS={},WIRE_INITIALIZED=collections.OrderedDict(),
   WIRE_REGISTRY_LIMIT=2000,WIRE_REGISTRY_EVICTED=False,ACTIVITY_STATS_REV=0,_COUNTERS={'call':0},
   ACT_LOCK=threading.RLock(),BUS=types.SimpleNamespace(boot='fake',emit=lambda *x:self.events.append(x)),
   time=time,hashlib=hashlib,_short_args=lambda a:'',_ui_value=lambda x,n:x,clip=lambda x,*a:x,log=lambda *_:None)
  exec(extract({'_chat_for','session_touch','session_close','session_initialized','activity_stats',
    '_emit_activity_stats','call_begin','call_end','_rpc_error','RpcError'},
    [('McpServer','handle'),('Handler','do_DELETE')]),self.ns)
 def f(self,n,*a):return self.ns[n](*a)
 def setup_group(self):
  keys=[self.f('session_touch','s'+str(i),'simulated',{'name':'same-client'},'2025-11-25') for i in range(6)]
  for i in range(6):self.f('session_initialized','s'+str(i))
  self.assertEqual(len(set(keys)),6);return keys[0]
 def test_6_sessions_distinct_mailboxes(self):
  self.setup_group();s=self.f('activity_stats')
  self.assertEqual(s['tracked_initialized_sessions'],6);self.assertEqual(s['estimated_recent_groups'],6)
  self.assertTrue(s['unknown_chatgpt_identity'])
 def test_concurrent_completion_retains_busy(self):
  g=self.setup_group();calls=[self.f('call_begin',g,'fake_noop_'+str(i),{}) for i in range(6)]
  self.assertEqual(self.f('activity_stats')['active_external_calls'],6)
  self.f('call_end',calls[0],True,'noop',[])
  self.assertEqual(self.f('activity_stats')['active_external_calls'],5)
  self.assertEqual(self.ns['SESSIONS'][g]['busy'],'fake_noop_5')
  for rec in calls[1:]:self.f('call_end',rec,True,'noop',[])
  self.assertEqual(self.f('activity_stats')['active_external_calls'],0)
  self.assertIsNone(self.ns['SESSIONS'][g]['busy'])
 def test_history_eviction_and_idempotence(self):
  g=self.setup_group();long=self.f('call_begin',g,'fake_long',{})
  for _ in range(405):self.f('call_end',self.f('call_begin',g,'fake_short',{}),True,'noop',[])
  self.assertNotIn(long,self.ns['CALLS']);self.assertEqual(self.f('activity_stats')['active_external_calls'],1)
  self.assertEqual(self.ns['SESSIONS'][g]['busy'],'fake_long')
  self.f('call_end',long,False,'expected failure',[]);errors=self.ns['SESSIONS'][g]['errors']
  self.f('call_end',long,False,'repeat',[])
  self.assertEqual(self.ns['SESSIONS'][g]['errors'],errors);self.assertEqual(self.f('activity_stats')['active_external_calls'],0)
 def test_invalid_sid_not_counted_and_close(self):
  self.setup_group();self.f('session_touch','unregistered','simulated',{},None);self.f('session_touch',None,'simulated',{},None)
  self.assertEqual(self.f('activity_stats')['tracked_initialized_sessions'],6)
  groups=self.f('activity_stats')['estimated_recent_groups']
  for i in range(6):self.f('session_close','s'+str(i))
  s=self.f('activity_stats');self.assertEqual(s['tracked_initialized_sessions'],0);self.assertEqual(s['estimated_recent_groups'],groups)
  self.f('session_initialized','fresh');self.f('session_initialized','fresh')
  self.assertEqual(self.f('activity_stats')['tracked_initialized_sessions'],1)
 def test_stats_revision_strictly_increasing(self):
  g=self.setup_group();r=self.f('call_begin',g,'fake',{});self.f('call_end',r,True,'ok',[])
  revisions=[v['rev'] for typ,v in self.events if typ=='activity_stats']
  self.assertTrue(revisions);self.assertEqual(revisions,sorted(set(revisions)))
 def test_tools_call_without_valid_id_has_no_side_effect(self):
  seen=[];h=types.SimpleNamespace(dispatch=lambda *args:seen.append(args) or {})
  for msg in ({'method':'tools/call'},{'method':'tools/call','id':True},{'method':'tools/call','id':None}):
   self.f('handle',h,msg,{'internal':True})
  self.assertEqual(seen,[])
  self.f('handle',h,{'method':'tools/call','id':1},{'internal':True})
  self.assertEqual(len(seen),1)
 def test_delete_auth_and_missing_sid(self):
  closed=[]
  class Fake:
   def __init__(self,authorized,sid,route='mcp'):
    self.auth=authorized;self.sid=sid;self.route=route
    self.server=types.SimpleNamespace(mcp=types.SimpleNamespace(desktop_cursors=types.SimpleNamespace(close_session=lambda sid:closed.append(sid))))
   def _discard_body(self):pass
   def _route(self):return self.route,None
   def _authorized(self,_):return self.auth
   def _session_id(self):return self.sid
   def _send(self,status,*a,**kw):return status
  self.f('session_initialized','s0')
  self.assertEqual(self.f('do_DELETE',Fake(False,'s0')),401)
  self.assertEqual(self.f('activity_stats')['tracked_initialized_sessions'],1)
  self.assertEqual(self.f('do_DELETE',Fake(True,None)),400)
  self.assertEqual(closed,[])
  self.assertEqual(self.f('do_DELETE',Fake(True,'s0')),204)
  self.assertEqual(closed,['s0'])
  self.assertEqual(self.f('activity_stats')['tracked_initialized_sessions'],0)
  self.assertEqual(self.f('do_DELETE',Fake(True,'s0','home')),404)

class Stress(unittest.TestCase):
 setUp=Transport.setUp
 f=Transport.f
 setup_group=Transport.setup_group
 def test_1000_seeded_counter_sequences(self):
  import random
  # Do not materialize history or emit logs into a growing list.
  self.ns['BUS'].emit=lambda *a:None
  g=self.setup_group();rng=random.Random(20261228)
  for scenario in range(1000):
   active=[]
   for step in range(12):
    if not active or rng.random()<0.6:
     active.append(self.f('call_begin',g,'fake_'+str(step),{}))
    else:
     rec=active.pop(rng.randrange(len(active)))
     ok=rng.random()<.85;self.f('call_end',rec,ok,'result',[])
     if rng.random()<.2:self.f('call_end',rec,False,'duplicate',[])
    s=self.f('activity_stats')
    self.assertEqual(s['active_external_calls'],len(active),(scenario,step))
    self.assertEqual(self.ns['SESSIONS'][g]['active_calls'],len(active))
    self.assertEqual(self.ns['SESSIONS'][g]['busy'],active[-1]['tool'] if active else None)
   rng.shuffle(active)
   for rec in active:self.f('call_end',rec,True,'done',[])
   self.assertEqual(self.f('activity_stats')['active_external_calls'],0)
 def test_threaded_six_concurrent_operations(self):
  g=self.setup_group();ready=threading.Barrier(7);release=threading.Barrier(7);threads=[]
  for i in range(6):
   def worker(i=i):
    rec=self.f('call_begin',g,'fake_'+str(i),{});ready.wait(3);release.wait(3)
    self.f('call_end',rec,True,'done',[])
   threads.append(threading.Thread(target=worker));threads[-1].start()
  ready.wait(3)
  self.assertEqual(self.f('activity_stats')['active_external_calls'],6)
  release.wait(3)
  for t in threads:t.join(3);self.assertFalse(t.is_alive())
  self.assertEqual(self.f('activity_stats')['active_external_calls'],0)
