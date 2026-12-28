"""Gives memory back when nothing is going on.

Contains: touch() - "something was loaded; tidy up once it has been quiet for a few seconds".
What it does then: forgets folders that have not been opened for a while (their rows), runs one garbage collection (it is
switched off while scrolling), and asks the C library to return freed memory to the system (malloc_trim) - without that a
folder with 50 000 files leaves its memory in the process even after it is closed.
Send this file for: why memory goes down some seconds after you stop.
"""
from __future__ import annotations

import ctypes
import gc

from PyQt6.QtCore import QTimer

_timer: QTimer | None = None
_trim = None


def _malloc_trim() -> None:
    global _trim
    if _trim is None:
        try:
            _trim = ctypes.CDLL("libc.so.6").malloc_trim
        except (OSError, AttributeError):
            _trim = False
    if _trim:
        _trim(0)


def _run() -> None:
    from dasma.files.thumbnails import ThumbPolicy
    if ThumbPolicy.moving:                       # still scrolling: try again later
        _timer.start(2000)
        return
    from dasma.files.helpermodel import HelperFs
    HelperFs.purge_cache()
    gc.collect()
    _malloc_trim()


def touch(delay_ms: int = 4000) -> None:
    """Call after something was loaded; the tidy-up runs `delay_ms` after the LAST call.  GUI thread only."""
    global _timer
    if _timer is None:
        _timer = QTimer()
        _timer.setSingleShot(True)
        _timer.timeout.connect(_run)
    _timer.start(delay_ms)
