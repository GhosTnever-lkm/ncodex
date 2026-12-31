"""Small nonblocking recursive Windows change watcher. Failure => bounded rescan.
No threads, external deps or writes. One pending I/O per watched fixed-volume root.
"""
from __future__ import annotations
import os
import struct
import threading
import uuid
from collections import OrderedDict

_MAX_WATCHERS=4
_BUFFER=32768
_MAX_BATCHES=8
_MAX_EVENTS=2048
_GUARD=threading.RLock()
_WATCHERS=OrderedDict()
_RETIRED=[]

if os.name=='nt':
    import ctypes as C
    from ctypes import wintypes as W
    class OVERLAPPED(C.Structure):
        _fields_=[('Internal',C.c_size_t),('InternalHigh',C.c_size_t),
                  ('Offset',W.DWORD),('OffsetHigh',W.DWORD),('hEvent',W.HANDLE)]
    K=C.WinDLL('kernel32',use_last_error=True)
    def _api(name,restype,args):
        f=getattr(K,name);f.restype=restype;f.argtypes=args;return f
    _open=_api('CreateFileW',W.HANDLE,[W.LPCWSTR,W.DWORD,W.DWORD,C.c_void_p,W.DWORD,W.DWORD,W.HANDLE])
    _event=_api('CreateEventW',W.HANDLE,[C.c_void_p,W.BOOL,W.BOOL,W.LPCWSTR])
    _read=_api('ReadDirectoryChangesW',W.BOOL,[W.HANDLE,C.c_void_p,W.DWORD,W.BOOL,W.DWORD,C.POINTER(W.DWORD),C.POINTER(OVERLAPPED),C.c_void_p])
    _wait=_api('WaitForSingleObject',W.DWORD,[W.HANDLE,W.DWORD])
    _get=_api('GetOverlappedResult',W.BOOL,[W.HANDLE,C.POINTER(OVERLAPPED),C.POINTER(W.DWORD),W.BOOL])
    _reset=_api('ResetEvent',W.BOOL,[W.HANDLE])
    _cancel=_api('CancelIoEx',W.BOOL,[W.HANDLE,C.POINTER(OVERLAPPED)])
    _close=_api('CloseHandle',W.BOOL,[W.HANDLE])
    _drive=_api('GetDriveTypeW',W.UINT,[W.LPCWSTR])
    _INVALID=C.c_void_p(-1).value

    class _Watch:
        def __init__(self,root,identity):
            drive=os.path.splitdrive(root)[0]
            if not drive or _drive(drive+'\\')!=3:raise OSError('not a fixed volume')
            self.identity=identity;self.token=uuid.uuid4().hex;self.handle=None;self.event=None;self.active=False
            self.handle=_open(root,0x1,0x7,None,3,0x42000000,None)
            if not self.handle or self.handle==_INVALID:raise OSError(C.get_last_error(),'watch root')
            try:
                self.event=_event(None,True,False,None)
                if not self.event:raise OSError(C.get_last_error(),'watch event')
                # DWORD-aligned buffer (uint32 array).
                self.buffer=(W.DWORD*(_BUFFER//4))()
                self.ov=OVERLAPPED();self.ov.hEvent=self.event
                self.arm()
            except BaseException:
                self.close()
                raise
        def arm(self):
            _reset(self.event)
            C.memset(C.byref(self.ov),0,C.sizeof(self.ov));self.ov.hEvent=self.event
            # file/dir names, attrs, size, last write, creation and security ACL.
            if not _read(self.handle,self.buffer,_BUFFER,True,0x15f,None,C.byref(self.ov),None):
                if C.get_last_error()!=997:raise OSError(C.get_last_error(),'watch arm')
            self.active=True
        def ready(self):
            status=_wait(self.event,0)
            if status==0:return True
            if status==258:return False
            raise OSError(C.get_last_error(),'watch wait')
        def drain(self):
            changes=set()
            for _ in range(_MAX_BATCHES):
                if not self.ready():return changes,False
                n=W.DWORD()
                success=_get(self.handle,C.byref(self.ov),C.byref(n),False)
                if not success and C.get_last_error()==996:
                    return changes,False # still pending: do not reuse OVERLAPPED
                self.active=False
                if not success or not n.value or n.value>_BUFFER:
                    # Kernel buffer overflow / error. Re-arm, caller must full scan.
                    self.arm()
                    return set(),True
                data=C.string_at(self.buffer,n.value)
                self.arm()
                offset=0
                while offset+12<=len(data):
                    step,action,size=struct.unpack_from('<III',data,offset)
                    if size%2 or offset+12+size>len(data) or not 1<=action<=5:
                        return set(),True
                    name=data[offset+12:offset+12+size].decode('utf-16le','strict')
                    changes.add(name.replace('\\','/'))
                    if len(changes)>_MAX_EVENTS:return set(),True
                    if not step:break
                    if step<12+size or step%4 or offset+step>len(data):return set(),True
                    offset+=step
            # Bounded backlog, fail closed to scan rather than assuming all changes captured.
            return changes,self.ready()
        def close(self):
            if self.active and self.handle and self.event:
                _cancel(self.handle,C.byref(self.ov))
                if _wait(self.event,100)!=0:return False
                n=W.DWORD();_get(self.handle,C.byref(self.ov),C.byref(n),False)
                self.active=False
            if self.handle and self.handle!=_INVALID:_close(self.handle)
            if self.event:_close(self.event)
            self.handle=None;self.event=None
            return True


def _retire(w):
    if not w.close():_RETIRED.append(w)


def changes(root,identity):
    """(watch token, paths, lost_event). None token means unavailable."""
    if os.name!='nt':return None,set(),True
    key=os.path.normcase(root)
    with _GUARD:
        # Keep canceled pending buffers alive until completion; bounded by capacity.
        for w in list(_RETIRED):
            if w.close():_RETIRED.remove(w)
        w=_WATCHERS.get(key)
        if w is not None and w.identity!=identity:
            _retire(_WATCHERS.pop(key));w=None
        if w is None:
            if len(_RETIRED)>=_MAX_WATCHERS:return None,set(),True
            if len(_WATCHERS)+len(_RETIRED)>=_MAX_WATCHERS:
                _,old=_WATCHERS.popitem(last=False);_retire(old)
                if len(_WATCHERS)+len(_RETIRED)>=_MAX_WATCHERS:return None,set(),True
            try:
                w=_Watch(root,identity);_WATCHERS[key]=w
            except OSError:return None,set(),True
        _WATCHERS.move_to_end(key)
        try:
            names,lost=w.drain()
            return w.token,names,lost
        except (OSError,UnicodeError,ValueError,struct.error):
            _retire(_WATCHERS.pop(key));return None,set(),True


def pending(root,token):
    if not token:return False
    with _GUARD:
        w=_WATCHERS.get(os.path.normcase(root))
        if w is None or w.token!=token:return True
        try:return w.ready()
        except OSError:return True


def close_all():
    """Deterministic teardown for tests. Runtime uses bounded LRU."""
    with _GUARD:
        for key in list(_WATCHERS):_retire(_WATCHERS.pop(key))
        for w in list(_RETIRED):
            if w.close():_RETIRED.remove(w)
