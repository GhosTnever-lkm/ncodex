"""Second-pass Windows watcher correctness and index privacy regression tests."""
import json,os,sqlite3,sys,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from core import smart_context as sc, project_watcher

class ContextPlus(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='ncodex-context-plus-')
        self.root=Path(os.path.realpath(self.temp.name))/'project';self.root.mkdir()
        self.cache=self.root.parent/'index'
    def tearDown(self):
        project_watcher.close_all()
        self.temp.cleanup()
    def put(self,rel,text):
        p=self.root/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text,encoding='utf-8');return p
    def search(self,q,**opts):
        return sc.smart_context(root=str(self.root),query=q,cache_dir=str(self.cache),resolve=opts.pop('resolve',os.path.realpath),max_chars=2400,limit=6,**opts)
    def watcher(self):
        stat=self.root.stat()
        token,_,_=project_watcher.changes(str(self.root),(stat.st_dev,stat.st_ino))
        if not token:self.skipTest('native watcher unavailable on this volume')
        return token
    def wait_event(self,token):
        t=time.monotonic()+1
        while time.monotonic()<t:
            if project_watcher.pending(str(self.root),token):return
            time.sleep(.01)
        self.fail('native event missing')
    @unittest.skipUnless(os.name=='nt','Windows watcher')
    def test_no_full_walk_after_ttl(self):
        for n in range(12):self.put(f'module{n}/deep/file.py',f'def probe{n}():pass\n')
        cold=json.loads(self.search('probe0',format='json'))
        self.watcher()
        with patch.object(sc,'_SNAPSHOT_TTL',0),patch.object(sc.os,'scandir',wraps=os.scandir) as scan:
            warm=json.loads(self.search('probe11',format='json'))
            self.assertEqual(0,scan.call_count)
        self.assertEqual(cold['revision'],warm['revision'])
        self.assertEqual(0,warm['parsed'])
        self.assertEqual('complete',warm['coverage'])
    @unittest.skipUnless(os.name=='nt','Windows watcher')
    def test_edit_delete_and_deep_subtree(self):
        path=self.put('first/deep/file.py','def prior_probe():pass\n')
        self.put('unrelated/tree/other.py','def unaffected():pass\n')
        self.assertIn('prior_probe',self.search('prior_probe'))
        token=self.watcher()
        path.write_text('def changed_probe():pass\n',encoding='utf-8')
        self.wait_event(token)
        with patch.object(sc.os,'scandir',wraps=os.scandir) as scan:
            changed=self.search('changed_probe')
            self.assertIn('first/deep/file.py:1-1',changed)
            self.assertEqual(0,scan.call_count)
        self.assertNotIn('def prior_probe',self.search('prior_probe'))
        path.unlink();self.wait_event(token)
        self.assertNotIn('def changed_probe',self.search('changed_probe'))
        self.put('brand/new/deeper/root.py','def newly_present():pass\n')
        self.wait_event(token)
        with patch.object(sc.os,'scandir',wraps=os.scandir) as scan:
            found=self.search('newly_present')
            self.assertIn('brand/new/deeper/root.py:1-1',found)
            self.assertTrue(scan.call_count)
            self.assertNotIn(str(self.root),[str(c.args[0]) for c in scan.call_args_list])
        self.assertIn('unrelated/tree/other.py:1-1',self.search('unaffected'))
    @unittest.skipUnless(os.name=='nt','Windows watcher')
    def test_overflow_fallback(self):
        self.put('a/deep/file.py','def initial_probe():pass\n')
        self.search('initial_probe');token=self.watcher()
        self.put('a/deep/file.py','def overflow_probe():pass\n')
        self.wait_event(token)
        with patch.object(project_watcher,'changes',return_value=(token,set(),True)),patch.object(sc.os,'scandir',wraps=os.scandir) as scan:
            r=self.search('overflow_probe')
            self.assertIn('def overflow_probe',r)
            self.assertIn(str(self.root),[str(c.args[0]) for c in scan.call_args_list])
    def test_fallback_ttl_stale_entry_refreshes_once(self):
        # Exercise the no-native-watcher path on every OS, including Windows CI.
        with patch.object(project_watcher,'changes',return_value=(None,set(),False)),patch.object(project_watcher,'pending',return_value=False),patch.object(sc,'_SNAPSHOT_TTL',60):
            path=self.put('nested/service.py','def parse_probe():\n    return 3\n')
            first=self.search('parse_probe')
            self.assertIn('return 3',first)
            path.write_text('def parse_probe():\n    return 8\n',encoding='utf-8')
            with patch.object(sc,'_refresh',wraps=sc._refresh) as calls:
                updated=self.search('parse_probe')
                self.assertEqual(calls.call_count,2)
            self.assertNotIn('return 3',updated)
            self.assertIn('return 8',updated)

    def test_policy_key_and_live_overview(self):
        self.put('allowed/okay.py','def public_probe():pass\n')
        self.put('previously_allowed/hidden.py','def private_probe():pass\n')
        self.assertIn('private_probe',self.search('private_probe',policy_key='old'))
        def deny(path):
            if 'previously_allowed' in Path(path).parts:raise PermissionError('denied')
            return os.path.realpath(path)
        r=self.search('overview',mode='overview',format='json',policy_key='new',resolve=deny)
        self.assertNotIn('previously_allowed',r)
        self.assertEqual({'allowed'},{m['module'] for m in json.loads(r)['modules']})
        # Even with an unchanged policy cache key, actual permission checks hide
        # the old module name and source evidence immediately.
        r=self.search('overview',mode='overview',format='json',policy_key='old',resolve=deny)
        self.assertNotIn('previously_allowed',r)
        self.assertNotIn('def private_probe',self.search('private_probe',policy_key='old',resolve=deny))
    def test_credential_literals_not_indexed(self):
        # Deliberately fictitious sentinels; never inspect real files/keys.
        canary='MYPRIVATEPEMBODY_CANARY'
        fake='sk-'+'Z'*40
        self.put('safe.md','publicmarker\n-----BEGIN RSA PRIVATE KEY-----\n'+canary+'\n-----END RSA PRIVATE KEY-----\nmykey='+fake+'\n')
        self.put('apiKeys.ts','export const private_marker = 1;')
        self.assertIn('publicmarker',self.search('publicmarker'))
        self.assertNotIn(canary,self.search(canary))
        self.assertNotIn(fake,self.search('mykey'))
        self.assertNotIn('apiKeys.ts:',self.search('private_marker'))
        for db_path in self.cache.glob('*.sqlite3'):
            db=sqlite3.connect(db_path)
            try:
                entries=str(db.execute('SELECT body FROM terms').fetchall())
                files=str(db.execute('SELECT path FROM files').fetchall())
                self.assertNotIn(canary.casefold(),entries.casefold())
                self.assertNotIn(('Z'*40).casefold(),entries.casefold())
                self.assertNotIn('apikeys.ts',files.casefold())
            finally:db.close()
    def test_ignored_subtree_change_not_reintroduced(self):
        self.put('.gitignore','hidden_branch/\n')
        self.put('allowed/file.py','def good():pass\n')
        self.search('good')
        self.put('hidden_branch/.gitignore','# ignored nested file\n')
        self.put('hidden_branch/ignored.py','def must_not_return():pass\n')
        r=self.search('must_not_return')
        self.assertNotIn('def must_not_return',r)
if __name__=='__main__':unittest.main(verbosity=2)
