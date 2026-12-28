"""Isolated API worker status handoff regression, no providers/net."""
import ast,threading,unittest
from pathlib import Path
APP=Path(__file__).resolve().parents[1]/'app'
def build_manager():
 src=(APP/'ncodex_api_subagents.py').read_text(encoding='utf-8-sig')
 owner=next(n for n in ast.parse(src).body if isinstance(n,ast.ClassDef) and n.name=='ApiSubagentManager')
 lines=src.splitlines();methods=[]
 for name in ('on_wake','on_stop','_worker_loop'):
  node=next(n for n in owner.body if isinstance(n,ast.FunctionDef) and n.name==name)
  methods.append('\n'.join(lines[node.lineno-1:node.end_lineno]))
 ns={};exec(compile('from __future__ import annotations\nimport threading\nclass Worker:\n'+'\n'.join(methods),'isolated','exec'),ns)
 m=ns['Worker']();m._lock=threading.RLock();m._workers={};return m
class FiniteWake:
 def __init__(self,w,n):self.worker=w;self.iterations=n;self.calls=0
 def set(self):pass
 def clear(self):pass
 def wait(self,timeout=None):
  self.calls+=1
  if self.calls>self.iterations:self.worker['alive']=False
class ApiWorkerStatus(unittest.TestCase):
 def setUp(self):self.manager=build_manager()
 def worker(self,n):
  w={'sid':'synthetic','alive':True,'busy':False,'request_id':'','task':None,'stop':threading.Event()}
  w['wake']=FiniteWake(w,n);self.manager._workers[w['sid']]=w;return w
 def finish_and_dispatch(self,next_id):
  m=self.manager;w=self.worker(2);seen=[]
  def run(w,task):
   seen.append((task['label'],w['busy'],w['request_id']))
   if task['label']=='old':m.on_wake(w['sid'],{'request_id':next_id,'label':'new'})
  m._run_task=run;m.on_wake(w['sid'],{'request_id':'q1','label':'old'});m._worker_loop(w)
  self.assertEqual(seen,[('old',True,'q1'),('new',True,next_id)])
  self.assertFalse(w['busy']);self.assertEqual(w['request_id'],'')
 def test_new_assignment_survives_old_completion(self):self.finish_and_dispatch('q2')
 def test_reused_id_preserves_status(self):self.finish_and_dispatch('q1')
 def test_cancel_before_claim_clears_status(self):
  m=self.manager;w=self.worker(1);ran=[]
  m._run_task=lambda *a:ran.append(a);m.on_wake(w['sid'],{'request_id':'q1'});m.on_stop(w['sid']);m._worker_loop(w)
  self.assertEqual(ran,[]);self.assertFalse(w['busy']);self.assertEqual(w['request_id'],'');self.assertTrue(w['stop'].is_set())
 def test_cancel_replacement_before_old_completion(self):
  m=self.manager;w=self.worker(2);ran=[]
  def run(w,t):
   ran.append(t['request_id']);m.on_wake(w['sid'],{'request_id':'q2'});m.on_stop(w['sid'])
  m._run_task=run;m.on_wake(w['sid'],{'request_id':'q1'});m._worker_loop(w)
  self.assertEqual(ran,['q1']);self.assertFalse(w['busy']);self.assertEqual(w['request_id'],'');self.assertTrue(w['stop'].is_set())
 def test_normal_completion(self):
  m=self.manager;w=self.worker(1);ran=[]
  m._run_task=lambda w,t:ran.append((t['request_id'],w['busy'],w['request_id']))
  m.on_wake(w['sid'],{'request_id':'q1'});m._worker_loop(w)
  self.assertEqual(ran,[('q1',True,'q1')]);self.assertFalse(w['busy']);self.assertEqual(w['request_id'],'')
