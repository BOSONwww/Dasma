"""Fast native core (Rust, dasma/_lib/libdasma_core.so) with plain-Python fallbacks.

Contains: available(), NativeJob (poll a running job), search_names(), grep(), tree_stats().
The Rust source is in native_src/ (cargo build --release; copy target/release/libdasma_core.so to dasma/_lib/).
Every function returns None when the library is missing, so callers keep their old Python path.
Send this file for: anything about the native speed-ups.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time

_RS, _FS = "\x1e", "\x1f"
_lib = None
_tried = False
_load_lock = threading.Lock()


def _load():
    global _lib, _tried
    with _load_lock:
        if _tried:
            return _lib
        _tried = True
        return _load_locked()

def _load_locked():
    global _lib
    if os.environ.get("DASMA_NO_NATIVE"):
        return None
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_lib", "libdasma_core.so")
    try:
        lib = ctypes.CDLL(path)
        vp = ctypes.c_void_p
        lib.fm_search_names.restype = vp
        lib.fm_search_names.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.fm_grep.restype = vp
        lib.fm_grep.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int]
        lib.fm_tree_stats.restype = vp
        lib.fm_tree_stats.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
        lib.fm_poll.restype = ctypes.c_int
        lib.fm_poll.argtypes = [vp, ctypes.c_char_p, ctypes.c_int]
        lib.fm_state.restype = ctypes.c_int
        lib.fm_state.argtypes = [vp]
        lib.fm_stats.argtypes = [vp, ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64)]
        lib.fm_cancel.argtypes = [vp]
        lib.fm_free.argtypes = [vp]
        if lib.fm_version() != 1:
            return None
        _lib = lib
    except (OSError, AttributeError):
        _lib = None
    return _lib


def available() -> bool:
    return _load() is not None


def _b(s: str) -> bytes:
    return os.fsencode(s)


class NativeJob:
    """A job running on Rust threads.  poll() → (records, finished, cut_short)."""

    def __init__(self, handle):
        self.h = handle
        self.buf = ctypes.create_string_buffer(256 * 1024)
        self.tail = b""

    def poll(self) -> tuple[list[list[str]], bool, bool]:
        if not self.h or _lib is None:
            return [], True, False
        lib = _lib
        state = lib.fm_state(self.h)
        recs: list[list[str]] = []
        while True:
            n = lib.fm_poll(self.h, self.buf, len(self.buf))
            if n <= 0:
                break
            raw = self.tail + self.buf.raw[:n]
            parts = raw.split(_RS.encode())
            self.tail = parts.pop() if parts else b""
            for rec in parts:
                if rec:
                    recs.append(os.fsdecode(rec).split(_FS))
        if state != 0 and self.tail:
            recs.append(os.fsdecode(self.tail).split(_FS))
            self.tail = b""
        return recs, state != 0, state == 2

    def stats(self) -> tuple[int, int]:
        if not self.h or _lib is None:
            return 0, 0
        a, b = ctypes.c_uint64(), ctypes.c_uint64()
        _lib.fm_stats(self.h, ctypes.byref(a), ctypes.byref(b))
        return a.value, b.value

    def cancel(self):
        if self.h:
            _lib.fm_cancel(self.h)

    def close(self):
        if self.h:
            _lib.fm_free(self.h)
            self.h = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def search_names(roots: list[str], tokens: list[str], hidden: bool, limit: int) -> NativeJob | None:
    """Names containing every token (case-insensitive).  Records: [kind d|f, path, size, mtime]."""
    lib = _load()
    if lib is None or not roots or not tokens or any('\n' in r for r in roots):
        return None  # newline in a root would split the protocol; Python fallback handles it
    h = lib.fm_search_names(_b("\n".join(roots)), "\n".join(tokens).encode(), int(hidden), int(limit), 0)
    return NativeJob(h) if h else None


def grep(root: str, needle: str, case: bool, hidden: bool, limit: int) -> NativeJob | None:
    """Text inside files.  Records: [path, line number, text]."""
    lib = _load()
    if lib is None or not needle:
        return None
    h = lib.fm_grep(_b(root), needle.encode(), int(case), int(hidden), int(limit), 0)
    return NativeJob(h) if h else None


def tree_stats(path: str, check=None, budget: float = 0.0) -> tuple[int, int, bool] | None:
    """(bytes, files, complete) of a folder.  `check` is called while waiting (it may raise to cancel)."""
    lib = _load()
    if lib is None:
        return None
    h = lib.fm_tree_stats(_b(path), int(budget * 1000), 0)
    if not h:
        return None
    job = NativeJob(h)
    try:
        while True:
            if check is not None:
                check()
            if lib.fm_state(h) != 0:
                break
            time.sleep(0.01)
        a, b = job.stats()
        return a, b, lib.fm_state(h) != 2
    except BaseException:
        job.cancel()
        raise
    finally:
        job.close()
