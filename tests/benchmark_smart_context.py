"""Compare two Smart Context versions, deterministic synthetic source; no tokens claimed."""
import argparse
import importlib.util
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE/"app"))
from core.smart_context import smart_context

def load_old(path):
    spec=importlib.util.spec_from_file_location("sc_baseline",path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.smart_context

def benchmark(before):
    with tempfile.TemporaryDirectory(dir=BASE) as td:
        base=Path(td).resolve()
        root=base/"fixture"
        root.mkdir()
        def put(name,source):
            p=root/name
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_text(source,encoding="utf-8")
        tasks=[]
        for i in range(10):
            name=f"parse_{i}"
            source=f"def {name}():\n"+"".join(f"    value_{j} = {j}  # ordinary function body work\n" for j in range(40))+"    return 1\n"
            put(f"service_{i}.py",source)
            tasks.append((name,f"service_{i}.py:",None))
        for i in range(5):
            put(f"a_{i}.py",f"class Other{i}:\n    def run(self):\n        return 0\n")
            put(f"z_{i}.py",f"class Engine{i}:\n    def run(self):\n        return {i}\n")
            tasks.append((f"Engine{i}.run",f"z_{i}.py:",f"Engine{i}.run"))
        for i in range(5):
            for j in range(24):
                put(f"callers/caller_{i}_{j}.py",f"def caller():\n    return parse_{i}()\n")
            put(f"tests/test_service_{i}.py",f"def test_parse_{i}():\n    assert parse_{i}() == 1\n")
            tasks.append((f"tests for parse_{i}",f"service_{i}.py:",f"test candidate: tests/test_service_{i}.py:"))
        def resolve(p):
            path=Path(p).resolve()
            if not path.is_relative_to(root):raise PermissionError(path)
            return str(path)
        results={}
        for key,fn in (("before",before),("after",smart_context)):
            cache=base/key
            def ask(q):
                return fn(root=str(root),query=q,resolve=resolve,cache_dir=str(cache),max_chars=2400,limit=3)
            t0=time.perf_counter()
            ask(tasks[0][0])
            cold=(time.perf_counter()-t0)*1000
            ms=[]; chars=[]; success=0; detail=[]
            for q,a,b in tasks:
                t0=time.perf_counter()
                packet=ask(q)
                ms.append((time.perf_counter()-t0)*1000)
                chars.append(len(packet))
                ok=a in packet and (b is None or b in packet)
                success+=int(ok)
                detail.append({"q":q,"pass":ok,"chars":len(packet)})
            results[key]={"passed":success,"tasks":len(tasks),"chars":sum(chars),"cold_ms":round(cold,1),"p50_ms":round(statistics.median(ms),1),"p95_ms":round(sorted(ms)[18],1),"detail":detail}
        print(json.dumps(results,indent=2))
        return results
if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("baseline",type=Path)
    args=p.parse_args()
    benchmark(load_old(args.baseline))
