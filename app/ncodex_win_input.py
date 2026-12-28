"""Transparent Win32 low-level observation for physical desktop arbitration.

No hooks suppress input, no keystroke history or logging. Only transient currently
held key/button codes and generation counters are kept. Our own SendInput events
are tagged with a per-process marker and ignored for takeover accounting.
"""
from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes as wt
import secrets
import threading
import time

INPUT_TAG = secrets.randbits(ctypes.sizeof(ctypes.c_size_t)*8-1) or 0x4E43
ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t
H = ctypes.c_void_p
U = ctypes.c_uint
BOOL = wt.BOOL
_CB = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)


class _Keyboard(ctypes.Structure):
    _fields_ = [("vk",wt.DWORD),("scan",wt.DWORD),("flags",wt.DWORD),
                ("time",wt.DWORD),("extra",ULONG_PTR)]


class _Mouse(ctypes.Structure):
    _fields_ = [("pt",wt.POINT),("data",wt.DWORD),("flags",wt.DWORD),
                ("time",wt.DWORD),("extra",ULONG_PTR)]


class PhysicalInputMonitor:
    def __init__(self):
        self._lock = threading.Lock()
        self._startup = threading.Lock()
        self._ready = threading.Event()
        self._thread = None
        self._tid = 0
        self._available = False
        self._confirmed = False
        self._own_generation = 0
        self._generation = 0
        self._ambiguous = 0
        self._held = set()
        self._last_point = None
        self._escape_at = -999.0
        self._emergency = None
        self._thread_shutdown = None

    def snapshot(self):
        with self._lock:
            held = set(self._held)
            for generic, pair in ((0x10,(0xa0,0xa1)),(0x11,(0xa2,0xa3)),(0x12,(0xa4,0xa5))):
                if held.intersection(pair):
                    held.add(generic)
            return self._generation, frozenset(held)

    @property
    def starting(self):
        t=self._thread
        return bool(t and t.is_alive() and not self._ready.is_set())

    @property
    def available(self):
        return self._available

    @property
    def confirmed(self):
        return self._confirmed

    @property
    def own_generation(self):
        return self._own_generation

    @property
    def ambiguous_generation(self):
        return self._ambiguous

    def record_keyboard(self, vk, down, flags, extra):
        # No event or content history: this is the current physical state only.
        with self._lock:
            if flags & 0x10 and extra == INPUT_TAG:
                self._confirmed = True
                self._own_generation += 1
                return
            self._generation += 1
            if down and vk not in self._held:
                now=time.monotonic()
                if vk==0x13:
                    self._emergency=(now,'Pause/Break')
                elif vk==0x1b:
                    if now-self._escape_at<=.5:
                        self._emergency=(now,'2×Esc')
                    self._escape_at=now
            if down:
                self._held.add(vk)
            else:
                self._held.discard(vk)
                # An initial GetAsyncKeyState snapshot may have seen the generic
                # modifier alias instead of the actual left/right key.
                for generic,pair in ((0x10,(0xa0,0xa1)),(0x11,(0xa2,0xa3)),(0x12,(0xa4,0xa5))):
                    if vk in pair:
                        self._held.discard(generic)

    def record_mouse(self, msg, x, y, data, flags, extra):
        with self._lock:
            same = self._last_point == (x,y)
            self._last_point = (x,y)
            if flags & 1 and extra == INPUT_TAG:
                self._confirmed = True
                self._own_generation += 1
                return
            if msg == 0x200:
                if same:
                    return
                # Other software may warp the pointer. It invalidates the current
                # action, but an injected warp alone is not proof of a physical
                # owner's mouse movement.
                if flags & 1:
                    self._ambiguous += 1
                else:
                    self._generation += 1
                return
            mapping = {0x201:(1,True),0x202:(1,False),0x204:(2,True),
                       0x205:(2,False),0x207:(4,True),0x208:(4,False),
                       0x20B:(5 if data>>16==1 else 6,True),
                       0x20C:(5 if data>>16==1 else 6,False)}
            if msg in mapping:
                vk, down = mapping[msg]
                if down:
                    self._held.add(vk)
                else:
                    self._held.discard(vk)
                self._generation += 1
            elif msg in (0x20a,0x20e):
                self._generation += 1

    def start(self):
        with self._startup:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run,daemon=True,name="ncodex-input-monitor")
                self._thread.start()
        self._ready.wait(.35)
        return self

    def _run(self):
        u = ctypes.WinDLL("user32",use_last_error=True)
        k = ctypes.WinDLL("kernel32",use_last_error=True)
        def sig(d,name,ret,*args):
            f=getattr(d,name);f.restype=ret;f.argtypes=list(args);return f
        install=sig(u,"SetWindowsHookExW",H,ctypes.c_int,_CB,H,wt.DWORD)
        uninstall=sig(u,"UnhookWindowsHookEx",BOOL,H)
        next_hook=sig(u,"CallNextHookEx",LRESULT,H,ctypes.c_int,wt.WPARAM,wt.LPARAM)
        peek=sig(u,"PeekMessageW",BOOL,ctypes.POINTER(wt.MSG),H,U,U,U)
        get=sig(u,"GetMessageW",ctypes.c_int,ctypes.POINTER(wt.MSG),H,U,U)
        post=sig(u,"PostThreadMessageW",BOOL,wt.DWORD,U,wt.WPARAM,wt.LPARAM)
        get_async=sig(u,"GetAsyncKeyState",ctypes.c_short,ctypes.c_int)
        get_cursor=sig(u,"GetCursorPos",BOOL,ctypes.POINTER(wt.POINT))
        module=sig(k,"GetModuleHandleW",H,wt.LPCWSTR)
        tid=sig(k,"GetCurrentThreadId",wt.DWORD)
        self._tid = tid()
        self._thread_shutdown = post
        hk=hm=None
        @_CB
        def keyboard(code,msg,ptr):
            try:
                if code>=0 and msg in (0x100,0x101,0x104,0x105):
                    event=ctypes.cast(ptr,ctypes.POINTER(_Keyboard)).contents
                    self.record_keyboard(event.vk,msg in (0x100,0x104),event.flags,event.extra)
            except Exception:
                pass
            return next_hook(None,code,msg,ptr)
        @_CB
        def mouse(code,msg,ptr):
            try:
                if code>=0:
                    e=ctypes.cast(ptr,ctypes.POINTER(_Mouse)).contents
                    self.record_mouse(msg,e.pt.x,e.pt.y,e.data,e.flags,e.extra)
            except Exception:
                pass
            return next_hook(None,code,msg,ptr)
        try:
            msg=wt.MSG()
            peek(ctypes.byref(msg),None,0,0,0)  # ensure the thread's queue exists
            mod=module(None)
            hk=install(13,keyboard,mod,0)
            hm=install(14,mouse,mod,0)
            if not hk or not hm:
                return
            # Snapshot pre-existing held inputs before sending any of our own.
            with self._lock:
                self._held={v for v in range(1,255) if get_async(v)&0x8000}
                point=wt.POINT()
                if get_cursor(ctypes.byref(point)):
                    self._last_point=(point.x,point.y)
            self._available=True
            self._ready.set()
            while get(ctypes.byref(msg),None,0,0)>0:
                pass  # hooks run as messages are dispatched by GetMessage
        finally:
            self._available=False
            self._ready.set()
            for h in (hk,hm):
                if h:
                    uninstall(h)
            with self._lock:
                self._held.clear()

    def stop(self):
        if self._thread_shutdown and self._tid:
            self._thread_shutdown(self._tid,0x12,0,0)
        t=self._thread
        if t and t is not threading.current_thread():
            t.join(.5)

    def take_emergency(self):
        with self._lock:
            value,self._emergency=self._emergency,None
        if value and time.monotonic()-value[0]<=.8:
            return value[1]
        return None

    def physical_key_down(self,vk):
        if not self.available or not self.confirmed:
            return None
        return vk in self.snapshot()[1]


monitor=PhysicalInputMonitor()
atexit.register(monitor.stop)


def physical_key_down(vk):
    return monitor.physical_key_down(vk)


def take_emergency():
    return monitor.take_emergency()
