"""Keyboard planning only. No desktop, clipboard or real API access."""
import ast
import re
import time
import types
import unittest
from pathlib import Path

APP=Path(__file__).resolve().parents[1]/"app"
SRC=ast.parse((APP/"ncodex_win.py").read_text(encoding='utf-8'))
TARGETS={"_keyboard_layout","_validate_key_token","_key_plan","_vk","_mods","_chord_events","_combo","_keys","_type_hardware","_type"}
class KeyboardCandidate(unittest.TestCase):
 def setUp(self):
  self.events=[]; self.layout=0x409;self.target=123
  def scan(c,l):
   if c=='`':return 0xc0 if l==0x409 else -1
   if c=='_':return 0x100|0xbd
   if c=='@':return 0x200|0x32
   if c=='a':return 65 if l==0x409 else -1
   return -1
  self.ns=dict(re=re,time=types.SimpleNamespace(sleep=lambda *_:None),INPUT=tuple,UIError=RuntimeError,
    _CTX=types.SimpleNamespace(target=(123,1)),user32=types.SimpleNamespace(
    GetForegroundWindow=lambda:999,GetWindowThreadProcessId=lambda h,_:2 if h==123 else 0,
    GetKeyboardLayout=lambda _:self.layout,MapVirtualKeyExW=lambda s,t,h:0xc0 if s==0x29 else 0,
    VkKeyScanExW=scan),_kb=lambda vk,sc,fl:(vk,sc,fl),_kd=lambda vk:(vk,0,0),
    _ku=lambda vk:(vk,0,2),_send=lambda events:self.events.extend(events),
    _ensure_running=lambda:None,_check_target=lambda **kw:None,_ctx_speed=lambda:"instant",
    _ov=lambda:None,MAX_TYPE=1000)
  nodes=[n for n in SRC.body if (isinstance(n,ast.FunctionDef) and n.name in TARGETS) or
         (isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in {"_NAMED","_SCAN_ALIASES"} for t in n.targets))]
  exec(compile(ast.Module(body=nodes,type_ignores=[]),"key-plan","exec"),self.ns)
 def f(self,n,*args):return self.ns[n](*args)
 def test_physical_grave_english(self):
  self.assertEqual(self.f("_key_plan","grave"),(0xc0,False,0x29))
 def test_physical_grave_russian(self):
  self.layout=0x419;self.assertEqual(self.f("_key_plan","OEM_3"),(0xc0,False,0x29))
 def test_grave_scan_events(self):
  self.f("_keys","grave");self.assertEqual(self.events,[(0xc0,0x29,8),(0xc0,0x29,10)])
 def test_shift_grave(self):
  self.f("_keys","shift+grave");self.assertEqual(self.events,[(16,0,0),(0xc0,0x29,8),(0xc0,0x29,10),(16,0,2)])
 def test_literal_grave_target(self):
  self.assertEqual(self.f("_key_plan","`"),(0xc0,False,0));self.layout=0x419
  with self.assertRaises(RuntimeError):self.f("_key_plan","`")
 def test_underscore(self):
  self.f("_keys","_");self.assertEqual(self.events,[(16,0,0),(0xbd,0,0),(0xbd,0,2),(16,0,2)])
 def test_unknown(self):
  with self.assertRaises(RuntimeError):self.f("_keys","a totally_unknown")
  self.assertEqual(self.events,[])
 def test_unsupported_modifier_mapping_no_partial(self):
  with self.assertRaises(RuntimeError):self.f("_keys","a @")
  self.assertEqual(self.events,[])
 def test_switch_layout_aborts_remainder(self):
  def send(events):self.events.extend(events);self.layout=0x419
  self.ns["_send"]=send
  with self.assertRaises(RuntimeError):self.f("_keys","a a")
  self.assertEqual(len(self.events),2)
 def test_stop_guard(self):
  def stop():raise RuntimeError("stopped")
  self.ns["_ensure_running"]=stop
  with self.assertRaises(RuntimeError):self.f("_keys","grave")
  self.assertEqual(self.events,[])
 def test_ctrl_v(self):
  self.f("_keys","ctrl+v");self.assertEqual(self.events,[(17,0,0),(86,0,0),(86,0,2),(17,0,2)])
 def test_russian_hardware_refuses_partial_unicode_exact(self):
  self.layout=0x419
  with self.assertRaises(RuntimeError):self.f("_type_hardware","a")
  self.assertEqual(self.events,[])
  text="ae 1000 convoy_1";self.f("_type",text)
  result="".join(chr(s) for v,s,f in self.events if f==4)
  self.assertEqual(result,text)
