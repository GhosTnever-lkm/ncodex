"""Relay and epoch regression; fake connections only."""
import ast,asyncio,base64,collections,concurrent.futures,json,re,threading,time,types,unittest,uuid
from pathlib import Path
APP=Path(__file__).resolve().parents[1]/'app'
relay_src=(APP/'relay/relay.py').read_text(encoding='utf-8')
tunnel_src=(APP/'transport/tunnels.py').read_text(encoding='utf-8')
def extract(src,names,cls=None,ns=None):
 nodes=ast.parse(src).body
 if cls:nodes=next(n.body for n in nodes if isinstance(n,ast.ClassDef) and n.name==cls)
 nodes=[n for n in nodes if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)) and n.name in names]
 future=ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0)
 exec(compile(ast.fix_missing_locations(ast.Module(body=[future]+nodes,type_ignores=[])),'candidate','exec'),ns)
 return ns
class Headers:
 def add(self,*args):pass
class MockLog:
 def warning(self,*x):pass
 def info(self,*x):pass
class Web:
 HTTPRequestEntityTooLarge=ValueError
 def Response(self,**kw):return kw['status']
class Req:
 method='POST';path='/mcp';path_qs='/mcp';headers={};scheme='https'
 def __init__(self,body=None):self.body=body
 async def read(self):return await self.body() if self.body else b'{}'
class Agent:
 def __init__(self,send=None):
  self.ws=types.SimpleNamespace(closed=False);self.inflight=0;self.pending={};self.send_callback=send;self.sent=[];self.packets=[]
 async def send(self,d):
  self.sent.append(d['id']);self.packets.append(dict(d))
  if self.send_callback:return await self.send_callback(self,d)
  self.pending[d['id']].set_result({'s':200,'b':'','h':[]})
def setup(agent,cap=64,timeout=.05):
 ns=dict(asyncio=asyncio,base64=base64,time=time,web=Web(),CIMultiDict=Headers,AGENT={'cur':agent},MAX_PENDING=cap,HOP=set(),STRIP=(),uuid=uuid,REQUEST_TIMEOUT=timeout,client_ip=lambda r:'fake',offline=lambda r:503,rpc_error=lambda code,msg:code,log=MockLog(),masked=lambda p:p)
 return extract(relay_src,{'forward'},ns=ns)
class Relay(unittest.IsolatedAsyncioTestCase):
 async def test_capacity(self):
  reads=0;peak=0;hold=asyncio.Event();send_gate=asyncio.Event();sends=0
  async def body():
   nonlocal reads
   reads+=1
   if reads==2:hold.set()
   await hold.wait();return b'{}'
  async def send(agent,d):
   nonlocal sends,peak
   peak=max(peak,agent.inflight);sends+=1
   if sends==2:send_gate.set()
   await send_gate.wait();agent.pending[d['id']].set_result({'s':200,'b':'','h':[]})
  agent=Agent(send);ns=setup(agent,cap=2,timeout=.5)
  result=await asyncio.wait_for(asyncio.gather(*(ns['forward'](Req(body)) for _ in range(3))),1)
  self.assertEqual(sorted(result),[200,200,503]);self.assertEqual(peak,2);self.assertEqual(reads,2);self.assertFalse(agent.pending);self.assertEqual(agent.inflight,0)
 async def test_body_timeout_no_send(self):
  async def stall():await asyncio.Event().wait()
  agent=Agent();ns=setup(agent,timeout=.03)
  self.assertEqual(await ns['forward'](Req(stall)),408);self.assertFalse(agent.sent);self.assertEqual(agent.inflight,0)
 async def test_send_timeout_unknown(self):
  async def stall(agent,d):await asyncio.Event().wait()
  agent=Agent(stall);ns=setup(agent,timeout=.03)
  self.assertEqual(await ns['forward'](Req()),504);self.assertEqual(len(agent.sent),1);self.assertFalse(agent.pending);self.assertEqual(agent.inflight,0)
 async def test_response_timeout_unknown(self):
  async def no_response(agent,d):pass
  agent=Agent(no_response);ns=setup(agent,timeout=.03)
  self.assertEqual(await ns['forward'](Req()),504);self.assertEqual([p['t'] for p in agent.packets],['req','cancel']);self.assertEqual(agent.packets[0]['id'],agent.packets[1]['id']);self.assertFalse(agent.pending);self.assertEqual(agent.inflight,0)
 async def test_reconnect_before_send(self):
  agent=Agent();ns=setup(agent);replacement=Agent()
  async def reconnect():ns['AGENT']['cur']=replacement;return b'{}'
  self.assertEqual(await ns['forward'](Req(reconnect)),502);self.assertFalse(agent.sent or replacement.sent);self.assertEqual(agent.inflight,0)
 async def test_cancel_releases_reservation(self):
  async def stall(agent,d):await asyncio.Event().wait()
  agent=Agent(stall);ns=setup(agent,timeout=5);task=asyncio.create_task(ns['forward'](Req()))
  for _ in range(20):
   if agent.sent:break
   await asyncio.sleep(.001)
  task.cancel();await asyncio.gather(task,return_exceptions=True)
  self.assertEqual(len(agent.sent),1);self.assertFalse(agent.pending);self.assertEqual(agent.inflight,0)
 async def test_unique_ids(self):
  agent=Agent();ns=setup(agent)
  self.assertEqual(await ns['forward'](Req()),200);self.assertEqual(await ns['forward'](Req()),200)
  self.assertEqual(len(set(agent.sent)),2);self.assertTrue(all(len(x)==32 and uuid.UUID(hex=x) for x in agent.sent))
class Epoch(unittest.TestCase):
 def test_old_responses_and_queued_tasks_cannot_migrate(self):
  old_started=threading.Event();release_old=threading.Event();seen=[]
  class LocalResponse:
   status=200
   def __init__(self,body):self.body=body
   def read(self):return self.body
   def getheaders(self):return []
  class LocalConnection:
   def __init__(self,*a,**k):self.body=b''
   def request(self,method,path,body,headers):self.body=body;seen.append(body)
   def getresponse(self):
    if self.body==b'old':old_started.set();assert release_old.wait(2)
    return LocalResponse(self.body)
   def close(self):pass
  ns=dict(threading=threading,collections=collections,re=re,json=json,base64=base64,time=time,CFG={},http=types.SimpleNamespace(client=types.SimpleNamespace(HTTPConnection=LocalConnection)),RELAY_METHODS={'POST'},RELAY_HOP=set(),_rpc_error=lambda *a:{})
  extract(tunnel_src,{'_RelayEpoch'},ns=ns);extract(tunnel_src,{'handle'},cls='RelayTunnel',ns=ns)
  E=ns['_RelayEpoch'];handle=ns['handle'];t=types.SimpleNamespace(port=0,kick=lambda:None)
  def dispatch(data,epoch):return handle(t,data,epoch)
  def packet(id,body):return {'id':id,'m':'POST','p':'/mcp','b':base64.b64encode(body).decode(),'h':[]}
  old,new=E(),E()
  with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
   a=old.submit(pool,dispatch,packet('old',b'old'));self.assertTrue(old_started.wait(2))
   b=old.submit(pool,dispatch,packet('queued',b'queued'));old.close();self.assertTrue(b.cancelled())
   release_old.set();a.result(timeout=2)
   c=new.submit(pool,dispatch,packet('new',b'new'));c.result(timeout=2)
   self.assertIsNone(old.submit(pool,dispatch,packet('not_started',b'not_started')))
   self.assertFalse(old.outq);self.assertEqual(len(new.outq),1);self.assertEqual(seen,[b'old',b'new'])
   reply=json.loads(new.outq.popleft());self.assertEqual(reply['id'],'new');self.assertEqual(base64.b64decode(reply['b']),b'new')
   new.close()
