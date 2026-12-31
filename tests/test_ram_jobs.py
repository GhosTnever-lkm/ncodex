"""Synthetic Job record fixture: no actual subprocess or Ncodex server."""
import pathlib, tempfile, threading, time, signal, ast, unittest
root=pathlib.Path(__file__).resolve().parents[1]
source=(root/'app/tools/shell.py').read_text(encoding='utf-8')
tree=ast.parse(source)
names={'Job','CompletedJob','_compact_job_locked'}
selected=[n for n in tree.body if isinstance(n,(ast.ClassDef,ast.FunctionDef)) and n.name in names]
env=dict(threading=threading,time=time,signal=signal,JOBS={},JOBS_LOCK=threading.Lock())
exec(compile(ast.Module(body=selected,type_ignores=[]),'<job fixture>','exec',flags=__import__('__future__').annotations.compiler_flag),env)
class Proc:
    def __init__(self, rc): self.returncode=rc
    def poll(self): return self.returncode
class TestCompaction(unittest.TestCase):
    def fixture(self, path, i=1, finished=True):
        j=object.__new__(env['Job'])
        j.id=f'job{i}'; j.command='echo abc'; j.cwd='D:/fixture'; j.kind='cmd'
        j.started=1.0; j.ended=2.0 if finished else None
        j.proc=Proc(0 if finished else None); j.log_path=path
        return j
    def test_preserve_existing_output(self):
        with tempfile.TemporaryDirectory() as d:
            path=pathlib.Path(d)/'job.log'; path.write_text('abc\ndef\n',encoding='utf8')
            j=self.fixture(path)
            before=(j.info(),j.describe(),j.read(2,3))
            env['JOBS']={j.id:j}
            env['_compact_job_locked'](j)
            c=env['JOBS'][j.id]
            self.assertIsInstance(c,env['CompletedJob'])
            self.assertEqual(before,(c.info(),c.describe(),c.read(2,3)))
            self.assertEqual(c.proc.poll(),0); c.stop()
            self.assertFalse(hasattr(c,'__dict__'))
    def test_active_never_compacted(self):
        j=self.fixture(pathlib.Path('unused'),finished=False)
        env['JOBS']={j.id:j}
        env['_compact_job_locked'](j)
        self.assertIs(env['JOBS'][j.id],j)
if __name__=='__main__':unittest.main()
