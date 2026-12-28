"""Temporarily publish plain text without overwriting another app's clipboard.

Snapshots and payload checks are made while the clipboard is actually open.
A private HWND identifies our temporary content across Windows format synthesis.
Never attempts to serialize images, files, private formats or delayed OLE objects.
Only create the invisible message-only clipboard owner for an actual paste.
"""
import ctypes
from ctypes import wintypes as wt
from contextlib import contextmanager
import time

u = ctypes.WinDLL("user32", use_last_error=True)
k = ctypes.WinDLL("kernel32", use_last_error=True)
H = ctypes.c_void_p
U = ctypes.c_uint
I = ctypes.c_int
P = ctypes.c_wchar_p
Z = ctypes.c_size_t
BOOL = wt.BOOL


def sig(dll, name, result, *args):
    f = getattr(dll, name)
    f.restype, f.argtypes = result, list(args)
    return f


_create = sig(u, "CreateWindowExW", H, U,P,P,U,I,I,I,I,H,H,H,H)
_destroy = sig(u, "DestroyWindow", BOOL,H)
_open = sig(u, "OpenClipboard", BOOL,H)
_close = sig(u, "CloseClipboard", BOOL)
_empty = sig(u, "EmptyClipboard", BOOL)
_formats = sig(u, "EnumClipboardFormats", U,U)
_get = sig(u, "GetClipboardData", H,U)
_set = sig(u, "SetClipboardData", H,U,H)
_seq = sig(u, "GetClipboardSequenceNumber", wt.DWORD)
_owner = sig(u, "GetClipboardOwner", H)
_alloc = sig(k, "GlobalAlloc", H,U,Z)
_free = sig(k, "GlobalFree", H,H)
_size = sig(k, "GlobalSize", Z,H)
_lock = sig(k, "GlobalLock", H,H)
_unlock = sig(k, "GlobalUnlock", BOOL,H)
_PLAIN = {1,7,13,16}  # TEXT, OEMTEXT, UNICODETEXT, LOCALE
_LIMIT = 2_000_000
_PASTE_SETTLE = .24  # best-effort allowance for an asynchronous target input loop
_RESTORE_TIMEOUT = 2.0


class ClipboardError(RuntimeError):
    pass


@contextmanager
def _opened(hwnd, timeout=.45):
    end = time.monotonic() + timeout
    while not _open(hwnd):
        if time.monotonic() >= end:
            raise ClipboardError("clipboard busy; could not acquire it")
        time.sleep(.01)
    try:
        yield
    finally:
        _close()


def _mem(data):
    h = _alloc(2, len(data))  # GMEM_MOVEABLE
    if not h:
        raise ClipboardError("cannot allocate clipboard memory")
    p = _lock(h)
    if not p:
        _free(h)
        raise ClipboardError("cannot lock clipboard memory")
    try:
        ctypes.memmove(p, data, len(data))
    finally:
        _unlock(h)
    return h


def _format_ids():
    formats, f = [], 0
    while True:
        ctypes.set_last_error(0)
        f = _formats(f)
        if not f:
            if ctypes.get_last_error():
                raise ClipboardError("cannot enumerate clipboard")
            return formats
        formats.append(f)


def _snapshot_into(saved):
    formats = _format_ids()
    if any(f not in _PLAIN for f in formats):
        raise ClipboardError("clipboard contains non-text data; left unchanged (use type or set_value)")
    total = 0
    for f in formats:
        h = _get(f)
        n = int(_size(h)) if h else 0
        total += n
        if not n or total > _LIMIT:
            raise ClipboardError("cannot safely snapshot clipboard; left unchanged")
        p = _lock(h)
        if not p:
            raise ClipboardError("cannot read existing clipboard; left unchanged")
        try:
            saved[f] = _mem(ctypes.string_at(p,n))
        finally:
            _unlock(h)


def _publish(blocks):
    if not _empty():
        raise ClipboardError("cannot empty clipboard")
    for f in list(blocks):
        if not _set(f, blocks[f]):
            raise ClipboardError("could not publish clipboard format")
        del blocks[f]  # memory ownership passed to Windows


def _free_all(blocks):
    for h in blocks.values():
        _free(h)
    blocks.clear()


def _ours(hwnd):
    return bool(hwnd and _owner() == hwnd)


def _matches_locked(hwnd, payload):
    """Requires an open clipboard: never overwrite content from a new owner.

    Windows automatically creates compatible text formats and sometimes advances
    the clipboard sequence at CloseClipboard or a later read. Exact ownership
    plus the complete NUL-terminated Unicode payload are stronger evidence than
    comparing a sequence sampled before CloseClipboard.
    """
    if not _ours(hwnd):
        return False
    formats = _format_ids()
    if 13 not in formats or any(f not in _PLAIN for f in formats):
        return False
    h = _get(13)
    if not h or int(_size(h)) < len(payload):
        return False
    p = _lock(h)
    if not p:
        raise ClipboardError("cannot verify clipboard content")
    try:
        return ctypes.string_at(p, len(payload)) == payload
    finally:
        _unlock(h)


def _settle(hwnd):
    # SendInput acknowledgement means keys were queued, not that the target
    # pasted. Keep the text available briefly for asynchronous UI loops. If the
    # owner copies something else, stop waiting immediately, never roll it back.
    end = time.monotonic() + _PASTE_SETTLE
    while _ours(hwnd):
        remaining = end - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(.025, remaining))


def _restore(hwnd, saved, payload):
    # A target may hold the clipboard open while it consumes Ctrl+V. Wait
    # boundedly for it, then check ownership and content under the same lock as
    # EmptyClipboard. Comparing an old sequence here would lose the original
    # text if Windows rendered an implicit text format during the paste.
    if not _ours(hwnd):
        return False
    with _opened(hwnd, timeout=_RESTORE_TIMEOUT):
        if not _matches_locked(hwnd, payload):
            return False
        _publish(saved)
        return True


def paste(text, validate_target, send_chord):
    """Publish text, queue Ctrl+V, then restore only our exact temporary content.

    True means the old clipboard was restored; False means a new clipboard was
    preserved. Neither reports that the target application accepted the paste.
    """
    if "\0" in text:
        raise ClipboardError("paste text contains NUL")
    validate_target()
    hwnd = _create(0, "STATIC", "", 0, 0,0,0,0, H(-3), None,None,None)
    if not hwnd:
        raise ClipboardError("cannot create private clipboard owner")
    saved, new = {}, {}
    published = False
    chord_attempted = False
    payload = (text+"\0").encode("utf-16-le")
    try:
        new[13] = _mem(payload)
        with _opened(hwnd):
            _snapshot_into(saved)
            if not _seq():
                raise ClipboardError("cannot verify clipboard sequence; left unchanged")
            validate_target()
            try:
                _publish(new)
            except ClipboardError:
                # EmptyClipboard establishes our unique owner. If it failed,
                # the old content was never replaced and must not be emptied.
                if _ours(hwnd):
                    _publish(saved)
                raise
            published = True

        # Verify AFTER publishing and closing. Re-open for an atomic owner +
        # content check, not a brittle pre-/post-close sequence comparison.
        try:
            with _opened(hwnd):
                if not _matches_locked(hwnd, payload) or not _seq():
                    raise ClipboardError("clipboard changed before paste; input not sent")
                validate_target()
            # The recipient needs the clipboard unlocked. The tiny unavoidable
            # release-to-SendInput race is narrowed by rechecking both target
            # and owner immediately before injecting the chord.
            post_close_seq = _seq()
            validate_target()
            current_seq = _seq()
            if not _ours(hwnd) or not post_close_seq or not current_seq:
                raise ClipboardError("clipboard changed before paste; input not sent")
            if current_seq != post_close_seq:
                # A clipboard format may have been rendered while checking focus.
                # Revalidate instead of treating every sequence increment as a
                # different owner, or accepting an unexpected payload.
                with _opened(hwnd):
                    if not _matches_locked(hwnd, payload) or not _seq():
                        raise ClipboardError("clipboard changed before paste; input not sent")
                    validate_target()
                if not _ours(hwnd) or not _seq():
                    raise ClipboardError("clipboard changed before paste; input not sent")
            chord_attempted = True
            send_chord()
        finally:
            if published:
                if chord_attempted:
                    _settle(hwnd)
                try:
                    restored = _restore(hwnd, saved, payload)
                except ClipboardError as exc:
                    phase = "paste chord attempted; " if chord_attempted else "input not sent; "
                    raise ClipboardError(phase + "clipboard restoration could not be verified; inspect before retrying: " + str(exc)) from exc
        return restored
    finally:
        _free_all(saved)
        _free_all(new)
        _destroy(hwnd)
