"""Offline regression fixtures frozen during Ncodex 2.2.2 audit."""
from pathlib import Path
import json, subprocess, sys, tempfile
root=Path(__file__).resolve().parents[2]
here=Path(__file__).resolve().parent
with tempfile.TemporaryDirectory(prefix="ncodex-contracts-") as d:
    out=Path(d)
    jobs=[
        ("swarm", [here/"swarm_bench.py","--source",root,"--out",out/"swarm.json"],out/"swarm.json","total"),
        ("transport", [here/"transport_bench.py",root,out/"transport.json"],out/"transport.json","count"),
        ("desktop", [here/"desktop_bench.py",root],None,"total"),
    ]
    for name,args,result,denom in jobs:
        cp=subprocess.run([sys.executable,"-I","-B",*map(str,args)],stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,text=True,encoding="utf-8",errors="replace",timeout=180)
        if cp.returncode:
            raise SystemExit(name + " failed:\n" + cp.stderr[-3000:])
        data=json.loads(result.read_text(encoding="utf-8") if result else cp.stdout)
        if data.get("passed") != data.get(denom):
            raise SystemExit(name + " contract failures:\n"+json.dumps(data,ensure_ascii=True)[-8000:])
        print(name,data["passed"],"/",data[denom])
