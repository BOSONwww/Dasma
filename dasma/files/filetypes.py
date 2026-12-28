"""MIME types of files (by file name, cached).

Contains: mime_db (the shared QMimeDatabase), mime_name_for(), mime_comment().
Send this file for: file-type detection / the "Type" column text.
"""
from __future__ import annotations

from functools import lru_cache

from PyQt6.QtCore import QMimeDatabase


mime_db = QMimeDatabase()


_mime_cache: dict[str, str] = {}


def mime_name_for(name: str) -> str:
    """MIME type from the file *name* only, cached per extension (paint-time hot path)."""
    low = name.lower()
    dot = low.rfind(".")
    if dot > 0:
        key = low[dot + 1:]
        if low[:dot].endswith(".tar"):
            key = "tar." + key
    else:
        key = "\0" + low
    m = _mime_cache.get(key)
    if m is None:
        if len(_mime_cache) > 6000:
            _mime_cache.clear()
        m = mime_db.mimeTypeForFile(name, QMimeDatabase.MatchMode.MatchExtension).name()
        _mime_cache[key] = m
    return m


def prewarm() -> None:
    """Load the shared MIME database on a background thread.  Its first use reads the system database (~55 ms) and
    used to happen on the window thread, in the middle of the first paint.  (QMimeDatabase is thread-safe.)"""
    import threading

    def work():
        db = QMimeDatabase()
        for n in ("a.txt", "a.png", "a.jpg", "a.pdf", "a.zip", "a.mp4", "a.mp3", "a.py", "a.md"):
            db.mimeTypeForFile(n, QMimeDatabase.MatchMode.MatchExtension)
    threading.Thread(target=work, daemon=True, name="dasma-mime").start()


def clear_mime_cache() -> None:
    """Drop the cached MIME comments (call after a locale change so they show in the new language)."""
    mime_comment.cache_clear()


@lru_cache(maxsize=512)
def mime_comment(mime_name: str) -> str:
    return mime_db.mimeTypeForName(mime_name).comment() or mime_name
