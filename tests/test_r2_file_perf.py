"""Text and search fixture regressions; fake corpus, own subprocesses only."""
from pathlib import Path
import ast,os,re,subprocess,sys,threading,time,types,unittest
import hashlib,io,tempfile
from unittest.mock import patch
SRC=(Path(__file__).resolve().parents[1]/'app/tools/files.py').read_text(encoding='utf-8')
def symbol(name):return ast.get_source_segment(SRC,next(n for n in ast.parse(SRC).body if isinstance(n,ast.FunctionDef) and n.name==name))
class ToolError(Exception):pass
SNS=types.SimpleNamespace
def ints(a,k,d,*bounds):return int(a.get(k,d))
def bools(a,k,d=False):return bool(a.get(k,d))
def read_fixture(args,n=100000,row='abc\n',budget=2000):
 # Adapt only the obsolete read mock: real isolated binary file gives valid
 # fileno/fstat/stat, real decoding and descriptor identity. Count each line
 # actually yielded to the tool, rather than relying on buffered byte reads.
 seen=0
 real_wrapper=io.TextIOWrapper
 class CountedText:
  def __init__(self,*a,**kw): self.stream=real_wrapper(*a,**kw)
  def __iter__(self): return self
  def __next__(self):
   nonlocal seen
   result=next(self.stream);seen+=1;return result
  def detach(self): return self.stream.detach()
 class Outcome(str):
  def __new__(cls,text,**kw):
   obj=str.__new__(cls,text);obj.status=kw;return obj
 with tempfile.TemporaryDirectory(prefix='ncodex-r2-read-fixture-') as tmp:
  p=Path(tmp)/'fixture.txt';p.write_text(row*n,encoding='utf8',newline='\n')
  ns=dict(WS=SNS(resolve=lambda _:str(p)),os=os,hashlib=hashlib,
    ToolError=ToolError,ToolOutcome=Outcome,_int=ints,_bool=bools,human_size=str,_out_limit=lambda:budget)
  exec(symbol('tool_read_file'),ns)
  with patch.object(io,'TextIOWrapper',CountedText):
   result=ns['tool_read_file']({'path':'fixture',**args})
  return result,seen
def fake_subprocess(child):
 def popen(argv,**kw):
  kw.pop('cwd',None)
  return subprocess.Popen([sys.executable,'-B','-c',child],**kw)
 return SNS(Popen=popen,PIPE=subprocess.PIPE,DEVNULL=subprocess.DEVNULL)
def find_rg_fixture(child,limit=10):
 ns=dict(shutil=SNS(which=lambda *a:'fixture'),_is_drive_root=lambda _:False,_TRACK_HEAVY_DIRS=set(),time=time,
 WS=SNS(is_blocked=lambda p:False),subprocess=fake_subprocess(child),threading=threading)
 exec(symbol('_find_files_rg').replace('+ 12.0','+ .75'),ns)
 t=time.perf_counter();r=ns['_find_files_rg']('/fixture','*.py',False,False,limit,set());return r,time.perf_counter()-t
def search_fixture(child,limit=200):
 ns=dict(shutil=SNS(which=lambda *a:'fixture'),time=time,
 WS=SNS(resolve=lambda p:'/fixture',is_blocked=lambda p:False,blocked=[]),subprocess=fake_subprocess(child),threading=threading,
 os=SNS(path=SNS(isdir=lambda p:True,join=os.path.join,isabs=os.path.isabs)),re=re,IS_WIN=False,ToolError=ToolError,
 _bool=bools,_int=ints,clip=lambda x,*a:x,_out_limit=lambda:12000,_RG_MATCH=re.compile(r'^((?:[A-Za-z]:)?.*?):(\d+):'))
 exec(symbol('_rg_path'),ns);exec(symbol('tool_search_text').replace('threading.Timer(30,','threading.Timer(.75,'),ns)
 return ns['tool_search_text']({'pattern':'needle','max_results':limit})
class FilePerf(unittest.TestCase):
 def test_read_early_limit(self):
  r,n=read_fixture({'limit':1,'count_total':False});self.assertEqual(n,2);self.assertIn('of ?',r);self.assertIn('offset=2',r)
 def test_read_default_total(self):
  # Planned compact default with explicit limit: preserve old total behavior
  # when requested, and additionally assert the new early-stop default.
  r,n=read_fixture({'limit':1,'count_total':True},10);self.assertEqual(n,10);self.assertIn('of 10',r)
  r,n=read_fixture({'limit':1},10);self.assertEqual(n,2);self.assertIn('of ?',r)
  r,n=read_fixture({},10);self.assertEqual(n,10);self.assertIn('of 10',r)
 def test_read_exact_eof(self):
  r,n=read_fixture({'limit':1,'count_total':False},1);self.assertEqual(n,1);self.assertIn('of 1',r);self.assertNotIn('more lines',r)
 def test_read_offset_beyond(self):
  r,n=read_fixture({'offset':100,'count_total':False},10);self.assertEqual(n,10);self.assertIn('only 10 lines',r)
 def test_read_offset_page(self):
  r,n=read_fixture({'offset':3,'limit':2,'count_total':False},100);self.assertEqual(n,5);self.assertIn('offset=5',r)
 def test_read_budget(self):
  r,n=read_fixture({'limit':1000,'count_total':False},100,'x'*500+'\n');self.assertEqual(n,4);self.assertIn('offset=4',r)
 def test_find_silent_timeout(self):
  (r,reason),sec=find_rg_fixture('import time;time.sleep(1.75)');self.assertEqual(r,[]);self.assertIn('stopped',reason);self.assertLess(sec,3.5)
 def test_find_partial(self):
  (r,reason),_=find_rg_fixture('import time;print("a.py",flush=True);time.sleep(1.75)');self.assertEqual(r,['a.py']);self.assertIn('stopped',reason)
 def test_find_normal(self):
  (r,reason),_=find_rg_fixture('print("a.py")');self.assertEqual((r,reason),(['a.py'],''))
 def test_find_limit(self):
  (r,reason),_=find_rg_fixture('import time;print("a.py",flush=True);time.sleep(1.75)',1);self.assertEqual(r,['a.py']);self.assertIn('max_results=1',reason)
 def test_find_timeout_no_fallback(self):
  fallback=[]
  def walk(*a):fallback.append(True);return []
  ns=dict(WS=SNS(resolve=lambda p:p or '/fixture'),_bool=bools,_int=ints,ToolError=ToolError,
    os=SNS(path=SNS(isdir=lambda p:True),walk=walk),re=re,time=time,SKIP_DIRS=set(),_is_drive_root=lambda _:False,_TRACK_HEAVY_DIRS=set(),
    _find_files_rg=lambda *a:([],'(search stopped after 12s)'),clip=lambda s,*_:s,_out_limit=lambda:12000)
  exec(symbol('glob_to_regex'),ns);exec(symbol('tool_find_files'),ns)
  r=ns['tool_find_files']({'pattern':'*.py'});self.assertFalse(fallback);self.assertIn('stopped',r)
 def test_search_timeout(self):self.assertTrue(search_fixture('import time;time.sleep(1.75)').startswith('Search timed out'))
 def test_search_partial(self):
  r=search_fixture('import time;print("f.py:1:needle",flush=True);time.sleep(1.75)');self.assertIn('partial results',r)
 def test_search_no_match(self):self.assertTrue(search_fixture('pass').startswith('No matches'))
 def test_search_normal(self):self.assertTrue(search_fixture('print("f.py:1:needle")').startswith('1 match'))
 def test_search_limit(self):
  r=search_fixture('import time;print("f.py:1:needle",flush=True);time.sleep(1.75)',1);self.assertIn('stopped at 1 matches',r);self.assertNotIn('timed out',r)
