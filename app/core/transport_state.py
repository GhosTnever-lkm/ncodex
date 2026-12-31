"""Bounded, authentication-scoped local recovery state.

Stores receipt metadata and the minimum pending Activity inbox, never command
arguments/results or raw session/authorization tokens. Windows uses current
user DPAPI; POSIX rejects non-owner/private files. Atomic replace and fsync
precede mutation dispatch. No live network or provider access.
"""
from __future__ import annotations
import ctypes
import hashlib
import hmac
import json
import os
import stat
import tempfile
import threading
import time
from pathlib import Path

MAX_BYTES = 4 * 1024 * 1024
SESSION_TTL = 24 * 3600


class RecoveryError(RuntimeError):
    pass


def auth_scope(token: str) -> str:
    if not isinstance(token, str) or len(token) < 16:
        raise RecoveryError("Recovery requires an authenticated configuration")
    return hmac.new(token.encode("utf-8"), b"ncodex/recovery/v1", hashlib.sha256).hexdigest()


def owner_key(scope: str, sid: str) -> str:
    digest = hmac.new(bytes.fromhex(scope), ("sid:"+sid).encode("utf-8"), hashlib.sha256).hexdigest()
    return "chat-" + digest


def _dpapi(data: bytes, protect: bool) -> bytes:
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_ = [("size",wintypes.DWORD),("ptr",ctypes.POINTER(ctypes.c_ubyte))]
    buf = ctypes.create_string_buffer(data)
    src = Blob(len(data),ctypes.cast(buf,ctypes.POINTER(ctypes.c_ubyte)))
    result=Blob()
    crypt=ctypes.WinDLL("crypt32",use_last_error=True)
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    kernel.LocalFree.argtypes=[ctypes.c_void_p]
    kernel.LocalFree.restype=ctypes.c_void_p
    fn=crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    fn.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
    fn.restype=wintypes.BOOL
    # CRYPTPROTECT_UI_FORBIDDEN, default current-user protection.
    if not fn(ctypes.byref(src),None,None,None,None,1,ctypes.byref(result)):
        raise RecoveryError("Windows recovery-state encryption/decryption unavailable")
    try:
        if result.size > MAX_BYTES*2:
            raise RecoveryError("Encrypted recovery state exceeds size limit")
        return ctypes.string_at(result.ptr,result.size)
    finally:
        kernel.LocalFree(ctypes.cast(result.ptr,ctypes.c_void_p))


def _encode(obj):
    raw=json.dumps(obj,ensure_ascii=False,separators=(",",":")).encode("utf-8")
    if len(raw)>MAX_BYTES:
        raise RecoveryError("Recovery state capacity exceeded; no operation started")
    return b"NCX1W"+_dpapi(raw,True) if os.name=="nt" else b"NCX1P"+raw


def _decode(blob):
    if os.name=="nt" and blob.startswith(b"NCX1W"):
        raw=_dpapi(blob[5:],False)
    elif os.name!="nt" and blob.startswith(b"NCX1P"):
        raw=blob[5:]
    else:
        raise RecoveryError("Unrecognized or unsafe recovery state format")
    if len(raw)>MAX_BYTES:
        raise RecoveryError("Recovery state exceeds size limit")
    obj=json.loads(raw.decode("utf-8"))
    if (not isinstance(obj,dict) or obj.get("version")!=1 or not isinstance(obj.get("scope"),str)
            or not isinstance(obj.get("sessions"),dict) or not isinstance(obj.get("receipts"),dict)
            or not isinstance(obj.get("messages"),list)):
        raise RecoveryError("Recovery state has invalid schema")
    return obj


class RecoveryStore:
    def __init__(self,path):
        self.path=Path(path)
        self.lock=threading.RLock()
        self.scope=None
        self.data=None

    @staticmethod
    def _blank(scope):
        return {"version":1,"scope":scope,"sessions":{},"receipts":{},"messages":[],"msg_counter":0,"transport_uncertain":False}

    @staticmethod
    def _copy(value):
        # Return a detached JSON value, never expose mutable durable state.
        return json.loads(json.dumps(value,ensure_ascii=False,separators=(",",":")))

    def _private_parent(self):
        d=self.path.parent
        d.mkdir(mode=0o700,parents=True,exist_ok=True)
        info=d.stat()
        # Reject redirection of the private state folder (incl. Windows junction).
        if d.is_symlink() or (getattr(info,"st_file_attributes",0)&0x400):
            raise RecoveryError("Unsafe recovery state directory")
        if os.name!="nt" and (info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)&0o077):
            raise RecoveryError("Recovery directory must be owned and private")

    def _read(self):
        self._private_parent()
        try:
            st=self.path.lstat()
        except FileNotFoundError:
            return None
        if (not stat.S_ISREG(st.st_mode) or self.path.is_symlink() or
            getattr(st,"st_file_attributes",0)&0x400 or st.st_size>MAX_BYTES*2):
            raise RecoveryError("Unsafe recovery state file")
        if os.name!="nt" and (st.st_uid!=os.getuid() or stat.S_IMODE(st.st_mode)&0o077):
            raise RecoveryError("Recovery state file must be owned and private")
        flags=os.O_RDONLY | getattr(os,"O_NOFOLLOW",0) | getattr(os,"O_BINARY",0)
        with os.fdopen(os.open(self.path,flags),"rb") as f:
            return _decode(f.read(MAX_BYTES*2+1))

    def _write(self,obj):
        self._private_parent()
        data=_encode(obj)
        fd,tmp=tempfile.mkstemp(prefix=".resume-",dir=self.path.parent)
        try:
            with os.fdopen(fd,"wb") as f:
                if os.name!="nt":
                    os.fchmod(f.fileno(),0o600)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp,self.path)
            if os.name!="nt":
                dfd=os.open(self.path.parent,os.O_RDONLY | getattr(os,"O_DIRECTORY",0))
                try: os.fsync(dfd)
                finally: os.close(dfd)
        finally:
            try: os.unlink(tmp)
            except FileNotFoundError: pass

    def open(self,scope):
        with self.lock:
            if self.data is not None and self.scope==scope:
                return self._copy(self.data)
            # An explicit auth change discards old scope; never restore archived
            # state under a new token. A torn/corrupt file fails closed.
            previous=self._read()
            if previous is None or not hmac.compare_digest(previous["scope"],scope):
                previous=self._blank(scope)
                self._write(previous)
            self.data=previous
            self.scope=scope
            return self._copy(previous)

    def commit(self,scope,**sections):
        with self.lock:
            if self.scope!=scope or self.data is None:
                raise RecoveryError("Recovery authorization changed")
            if not set(sections).issubset({"sessions","receipts","messages","msg_counter","transport_uncertain"}):
                raise RecoveryError("Invalid recovery-state update")
            next_data=self._copy(self.data)
            next_data.update(self._copy(sections))
            self._write(next_data)
            self.data=next_data

    def snapshot(self,scope):
        with self.lock:
            if scope!=self.scope or self.data is None:
                raise RecoveryError("Recovery authorization changed")
            return self._copy(self.data)
