"""Mock-only latency and capture contract tests."""
import ast,collections,queue,threading,types,unittest
from pathlib import Path
SRC=ast.parse((Path(__file__).resolve().parents[1]/"app/ncodex_win.py").read_text(encoding='utf-8'))
def fn(name,ns):
 node=[n for n in SRC.body if isinstance(n,ast.FunctionDef) and n.name==name][-1]
 exec(compile(ast.Module(body=[node],type_ignores=[]),"mock", "exec"),ns)
 return ns[name]
class GuiPerf(unittest.TestCase):
 def make_ps(self,attrs):
  self.calls=[]
  class Worker:
   def run(_,script,timeout,**kw):
    self.calls.append(timeout);return 'ok'
  pool=queue.LifoQueue(1);pool.put(Worker())
  ns=dict(time=types.SimpleNamespace(monotonic=lambda:100),_CTX=types.SimpleNamespace(**attrs),
    _ensure_running=lambda:None,_PS_POOL=pool,queue=queue,UIError=RuntimeError)
  return fn('_ps',ns)
 def test_budget_macro(self):
  self.assertEqual(self.make_ps({'macro_deadline':100.5})('fake',60),'ok')
  self.assertEqual(self.calls,[0.5])
 def test_budget_minimum(self):
  self.make_ps({'macro_deadline':101,'deadline':102})('fake',60);self.assertEqual(self.calls,[1])
 def test_no_macro_same(self):
  self.make_ps({})('fake',25);self.assertEqual(self.calls,[25])
 def test_expired_no_worker(self):
  with self.assertRaises(RuntimeError):self.make_ps({'macro_deadline':99})('fake',25)
  self.assertEqual(self.calls,[])
 def make_look(self,fail=False,items=None):
  self.caps=[]
  def cap(w,region,**opts):
   self.caps.append((region,opts))
   if fail and opts.get('ocr'):raise RuntimeError('OCR failed')
   return dict(items=[],how='window',data=b'fake',scale=1,ox=0,oy=0)
  ns=dict(_exact_match=lambda *_:False,_ov=lambda:None,_agent=lambda *_:'mock',_resolve=lambda *_:{'hwnd':1},
   _check=lambda *_:None,_MODES=('controls','all','text','ocr'),UIError=RuntimeError,_fmt_win=lambda *_:'fake-window',
   _cap=cap,_ocr_text=lambda *_:'fake OCR',_uia2=lambda *a,**kw:items or [],_window_pid=lambda *_:2,
   _fmt_item=lambda *a:'mock-control',_CACHE_LOCK=threading.RLock(),_LAST_LOOK=collections.OrderedDict(),
   _cls=lambda *a:'mock')
  return fn('win_look',ns)
 def test_one_full_capture(self):
  text,imgs=self.make_look()({'image':True})
  self.assertEqual(len(self.caps),1);self.assertTrue(self.caps[0][1]['ocr'])
  self.assertEqual(imgs,[('image/jpeg',b'fake')]);self.assertIn('fake OCR',text)
 def test_cropped_never_captures_full_window(self):
  self.make_look()({'image':True,'region':[1,2,3,4]})
  self.assertEqual(len(self.caps),1);self.assertEqual(self.caps[0][0],[1,2,3,4]);self.assertTrue(self.caps[0][1]['ocr'])
 def test_explicit_ocr(self):
  self.make_look()({'mode':'ocr','image':True,'region':[1,2,3,4]})
  self.assertEqual(len(self.caps),1);self.assertTrue(self.caps[0][1]['ocr'])
 def test_text_only(self):
  self.assertIsInstance(self.make_look()({}),str);self.assertEqual(len(self.caps),1)
 def test_ocr_error_fallback(self):
  text,imgs=self.make_look(fail=True)({'image':True})
  self.assertEqual(len(self.caps),2);self.assertIn('OCR',text);self.assertEqual(imgs,[('image/jpeg',b'fake')])
 def test_uia_control_result(self):
  self.make_look(items=[{'t':'Button'}])({'image':True})
  self.assertEqual(len(self.caps),1);self.assertNotIn('ocr',self.caps[0][1])
