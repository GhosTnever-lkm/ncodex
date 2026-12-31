"""Isolated regression tests for Smart Context 2.0. No live state or network."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

APP=Path(__file__).resolve().parents[1]/'app'
sys.path.insert(0,str(APP))
from core import smart_context as sc

class Context2(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='ncodex-smart-regression-')
        self.root=Path(os.path.realpath(self.temp.name))/'project'
        self.root.mkdir()
        self.cache=self.root.parent/'state'
    def tearDown(self):self.temp.cleanup()
    def put(self,rel,text):
        p=self.root/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text,encoding='utf-8');return p
    def search(self,q,**opts):
        return sc.smart_context(root=str(self.root),query=q,cache_dir=str(self.cache),resolve=os.path.realpath,max_chars=opts.pop('max_chars',2400),limit=opts.pop('limit',6),**opts)
    def test_partial_persists_when_file_unchanged(self):
        self.put('tail.md','ordinary\n'*56+'uniquesentinel\n')
        with patch.object(sc,'_MAX_WINDOWS',1):
            self.assertIn('scan=partial',self.search('uniquesentinel'))
            r=self.search('uniquesentinel')
            self.assertIn('parsed=0',r)
            self.assertIn('text_tail_limit',r)
            self.assertIn('scan=partial',r)
    def test_resumes_scan(self):
        for n in range(4):self.put(f'f{n}.py',f'def function{n}():\n    return {n}\n')
        with patch.object(sc,'_MAX_FILES',1):
            self.assertIn('scan=partial',self.search('function3'))
            r=''
            for _ in range(6):r=self.search('function3')
            self.assertIn('f3.py:1-2',r)
            self.assertIn('scan=complete',r)
    def test_force_refresh_and_revalidate(self):
        p=self.put('a.py','def initially():\n    pass\n')
        self.assertIn('a.py:1-2',self.search('initially'))
        p.write_text('def replacement():\n    pass\n',encoding='utf-8')
        self.assertNotIn('def initially',self.search('initially')) # watcher may already have refreshed
        r=self.search('replacement',refresh=True)
        self.assertIn('a.py:1-2',r)
        self.assertNotIn('def initially',r)
        p.unlink()
        self.assertNotIn('def replacement',self.search('replacement',refresh=True))
    def test_ignore_updates_and_authorization(self):
        self.put('a.py','def hiddenprobe():\n    pass\n')
        self.put('secret_token.py','def blockedprobe():\n    pass\n')
        self.assertIn('def hiddenprobe',self.search('hiddenprobe'))
        self.put('.gitignore','a.py\n')
        r=self.search('hiddenprobe');self.assertNotIn('def hiddenprobe',r)
        self.assertNotIn('def blockedprobe',self.search('blockedprobe'))
        self.put('safe.py','def aclprobe():\n    pass\n')
        self.assertIn('def aclprobe',self.search('aclprobe',refresh=True))
        def deny(p):
            if Path(p).name=='safe.py':raise PermissionError('policy changed')
            return os.path.realpath(p)
        r=sc.smart_context(root=str(self.root),query='aclprobe',cache_dir=str(self.cache),resolve=deny,max_chars=1000,limit=4)
        self.assertNotIn('def aclprobe',r)
    def test_metadata_redacts_values_and_guid(self):
        guid='cba12345678901234567890123456789'
        self.put('Assets/Example.cs.meta','guid: '+guid+'\n')
        self.put('Assets/Example.cs','public class Example : MonoBehaviour {}\n')
        self.put('Assets/Demo.prefab','m_Script: {fileID: 11500000, guid: '+guid+', type: 3}\nsecretValue: SENSITIVE_SENTINEL\n')
        self.put('Packages/com.example/ui/package.json','{"name":"com.example.ui","password":"SENSITIVE_SENTINEL"}')
        self.put('Tools/manifest.json','{"name":"Demo","password":"SENSITIVE_SENTINEL"}')
        r=self.search(guid)
        self.assertIn('Assets/Example.cs.meta:1-1',r);self.assertIn('Assets/Demo.prefab:1-1',r)
        self.assertNotIn('SENSITIVE_SENTINEL',r)
        r=self.search('com.example.ui',format='json')
        self.assertIn('package.json',r);self.assertNotIn('SENSITIVE_SENTINEL',r)
    def test_json_budget_paging(self):
        for n in range(4):self.put(f'f{n}.py','def identicalname():\n    return 42\n')
        r=json.loads(self.search('identicalname',format='json',limit=1))
        self.assertEqual(1,len(r['matches']))
        path=r['matches'][0]['path'];cursor=r['next_cursor']
        self.assertTrue(cursor)
        r2=json.loads(self.search('identicalname',format='json',limit=1,cursor=cursor))
        self.assertNotEqual(path,r2['matches'][0]['path'])
        self.assertFalse(r2['matches'][0]['next_read']['count_total'])
        small=self.search('identicalname',format='json',max_chars=512)
        self.assertLessEqual(len(small),512);json.loads(small)
        with self.assertRaisesRegex(ValueError,'stale'):
            self.search('identicalname',format='json',limit=1,cursor=cursor,refresh=True)
    def test_module_overview(self):
        self.put('a/a.py','def aa():pass\n')
        self.put('b/b.py','def bb():pass\n')
        r=json.loads(self.search('overview',format='json',mode='overview'))
        self.assertEqual({'a','b'},{x['module'] for x in r['modules']})
if __name__=='__main__':unittest.main(verbosity=2)
