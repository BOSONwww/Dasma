"""Warm the operating system's cache for a folder the pointer rests on, so a click opens it at once.

Contains: warm(path) (reads the folder's entries on a low-priority background thread), cancel().
Reading 200 000 entries from a cold disk cache is what makes a big folder slow to open; the kernel keeps the result
(directory blocks and inodes), so doing it a moment earlier, in the background, makes the real open fast — with any
folder engine.  One folder at a time; a new request cancels the old one.
"""
from __future__ import annotations

import os
import threading

MAX_ENTRIES = 60000          # stop warming a monster folder after this many entries (the open takes over)
_gen = 0
_lock = threading.Lock()
_done: dict[str, int] = {}     # folders warmed lately (path -> generation); not repeated while the cache is hot


def _run(path: str, gen: int) -> None:
    try:
        os.nice(10)
    except (OSError, AttributeError):
        pass
    n = 0
    try:
        with os.scandir(path) as it:
            for e in it:
                if gen != _gen:
                    return
                try:
                    e.stat(follow_symlinks=False)           # fills the inode cache (size, dates, owner …)
                except OSError:
                    pass
                n += 1
                if n >= MAX_ENTRIES:
                    break
    except OSError:
        return


def warm(path: str) -> bool:
    """Start warming `path` (returns False when it was warmed a moment ago or is not a folder)."""
    global _gen
    with _lock:
        if _done.get(path) == -1:
            return False
        if len(_done) > 64:
            _done.clear()
        _done[path] = -1
        _gen += 1
        gen = _gen
    threading.Thread(target=_run, args=(path, gen), daemon=True, name="dasma-prefetch").start()
    return True


def cancel() -> None:
    global _gen
    with _lock:
        _gen += 1


def forget(path: str) -> None:
    """The folder changed: it may be warmed again."""
    _done.pop(path, None)
