"""Bounded retrieval regression tests; isolated synthetic code only."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from core.smart_context import smart_context

class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.root = Path(self.tmp.name).resolve() / "fixture"
        self.root.mkdir()
        self.cache = Path(self.tmp.name) / "index"
        self.denied = set()
        self.put("a.py", "class Alpha:\n    def run(self):\n        return 1\n")
        self.put("z.py", "class Omega:\n    def run(self):\n        return 2\n")
        self.put("service.py", "def parse():\n    return 3\n")
        self.put("other.py", "def use():\n    return parse()\n")
        for i in range(24):
            self.put("callers/a%d.py" % i, "def client():\n    return parse()\n")
        self.put("tests/test_service.py", "def test_parse():\n    assert parse() == 3\n")
        self.put("private/hidden.py", "def parse():\n    return 'PRIVATE_MARKER'\n")
    def tearDown(self):
        self.tmp.cleanup()
    def put(self, rel, value):
        p = self.root / rel
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_text(value, encoding="utf-8")
    def resolve(self, p):
        path = Path(p).resolve()
        if not path.is_relative_to(self.root) or "private" in path.parts or path.name in self.denied:
            raise PermissionError(path)
        return str(path)
    def query(self, q, cap=2800, limit=4):
        return smart_context(root=str(self.root), query=q, cache_dir=str(self.cache), resolve=self.resolve, max_chars=cap, limit=limit)
    def test_qualified_name(self):
        out=self.query("Omega.run", limit=1)
        self.assertIn("z.py:",out)
        self.assertIn("Omega.run",out)
        self.assertNotIn("a.py:",out)
    def test_lowercase_symbol_in_question(self):
        out=self.query("who calls parse?",limit=1)
        self.assertIn("service.py:",out)
        self.assertIn("call candidate",out)
    def test_test_first(self):
        out=self.query("tests for parse",limit=1)
        self.assertIn("test candidate:",out)
        self.assertIn("tests/test_service.py:",out)
    def test_budget_and_revision(self):
        out=self.query("parse",cap=500,limit=1)
        self.assertLessEqual(len(out),500)
        self.assertIn("rev=",out)
        self.assertNotIn("PRIVATE_MARKER",out)
        self.put("service.py", "def parse():\n    return 8\n")
        out=self.query("parse",cap=500,limit=1)
        self.assertIn("return 8",out)
        self.assertNotIn("return 3",out)
    def test_revoked_acl_and_deleted_file(self):
        first=self.query("Omega.run",limit=1)
        self.assertIn("z.py:",first)
        self.denied.add("z.py")
        self.assertNotIn("z.py:",self.query("Omega.run",limit=1))
        self.denied.clear()
        self.assertIn("z.py:",self.query("Omega.run",limit=1))
        (self.root/"z.py").unlink()
        self.assertNotIn("z.py:",self.query("Omega.run",limit=1))
    def test_tiny_budget(self):
        for cap in (1,32,128,300):
            self.assertLessEqual(len(self.query("tests for parse",cap=cap)),cap)
    def test_cache_is_shared_and_incremental(self):
        first=self.query("parse")
        second=self.query("parse")
        self.assertIn("parsed=0",second)
        self.assertEqual(len(list(self.cache.glob("*.sqlite3"))),1)
        self.assertNotIn("private/hidden.py",first)
if __name__ == "__main__":
    unittest.main()
