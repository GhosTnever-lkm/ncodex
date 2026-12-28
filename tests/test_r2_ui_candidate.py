import json,re,subprocess,unittest
from pathlib import Path
APP=Path(__file__).resolve().parents[1]/'app'
class UI(unittest.TestCase):
 def test_all_locale_keys_and_placeholders(self):
  files=list((APP/'ui/locales').glob('*.json'));self.assertEqual(len(files),12)
  en=json.loads((APP/'ui/locales/en.json').read_bytes())
  for p in files:
   d=json.loads(p.read_bytes());self.assertEqual(set(d),set(en),p)
   for k,v in d.items():self.assertEqual(sorted(re.findall(r'\{(\w+)\}',v)),sorted(re.findall(r'\{(\w+)\}',en[k])),(p,k))
 def test_js_syntax(self):
  for n in ('core.js','swarm.js','web3d.js'):
   r=subprocess.run(['node','--check',str(APP/'ui'/n)],capture_output=True,text=True)
   self.assertEqual(r.returncode,0,r.stderr)
 def test_ui_semantics(self):
  core=(APP/'ui/core.js').read_text(encoding='utf-8');a=core.index('function mcpLabelText(');b=core.index('function renderSessions()',a)
  script="""
const assert = require('assert');
const S={sess:new Map(),st:{chat_gap:900}};
const window={};
const now=()=>1000;
const when=v=>String(v);
const plural=(_n,a)=>a;
const toolTitle=x=>x;
"""+core[a:b]+"""
const g={id:'g1',client:'OpenMCP',created:100,last:999,calls:6,connections:6,errors:0,protocol:'2025-11-25',busy:'read',active_calls:6,closed:false};
S.sess.set(g.id,g);
assert.equal(visibleSess().filter(sessActive).length,1);
assert.equal(sessLabel(g.id),'MCP group 1');
const title=sessTitle(g);
assert(title.includes('MCP protocol version: 2025-11-25'));
assert(title.includes('Group created: 100'));
assert(title.includes('Last activity: 999'));
assert(title.includes('Observed MCP connections: 6'));
assert(title.includes('Active operations: 6'));
"""
  r=subprocess.run(['node','-e',script],capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr)
  self.assertIn("String(agents.length)",(APP/'ui/swarm.js').read_text(encoding='utf-8'))
  self.assertNotIn("String(agents.length + (d.locks || []).length)",(APP/'ui/swarm.js').read_text(encoding='utf-8'))
  self.assertIn("d.rev > S.st.activity_stats.rev",core)
  self.assertEqual(core.count("function actText("),1)
