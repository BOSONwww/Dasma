"""The small extra lines under a file name in the icon view ("Additional Information").

Contains: INFO_FIELDS (key, label), info_lines(path, fields) -> list of short texts.  Folder item counts are cached
(keyed by the folder's modification time) and the count stops at 10000 so a huge folder never stalls painting.
Send this file for: what the extra lines say, adding another kind of information.
"""
from __future__ import annotations

import os
import pwd
import stat as stmod
from datetime import datetime

from collections import OrderedDict

from dasma.core.formatting import human_size
from dasma.files.filetypes import mime_comment, mime_name_for

INFO_FIELDS = [("size", "Size / Items"), ("modified", "Date Modified"), ("created", "Date Created"),
               ("type", "Type"), ("permissions", "Permissions"), ("owner", "Owner")]
KEYS = [k for k, _ in INFO_FIELDS]
_CAP = 10000
_counts: "OrderedDict[str, tuple]" = OrderedDict()                        # path -> (mtime_ns, text) — LRU


def _count(path: str, mtime: int) -> str:
    hit = _counts.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    n = 0
    try:
        with os.scandir(path) as it:
            for e in it:
                if not e.name.startswith("."):
                    n += 1
                    if n >= _CAP:
                        break
    except OSError:
        return "No access"
    text = "Empty" if n == 0 else (f"{_CAP}+ items" if n >= _CAP else f"{n} item{'s' if n != 1 else ''}")
    # LRU: evict oldest entries one at a time (clearing the whole cache made a freshly visited folder recount).
    _counts[path] = (mtime, text)
    _counts.move_to_end(path)
    while len(_counts) > 4000:
        _counts.popitem(last=False)
    return text


def _when(t: float) -> str:
    d = datetime.fromtimestamp(t)
    now = datetime.now()
    return d.strftime("%H:%M") if d.date() == now.date() else d.strftime("%Y-%m-%d") if d.year != now.year else d.strftime("%b %d")


def _archive_info_lines(path: str, fields: list[str]) -> "list[str] | None":
    """Info lines for a place inside an archive (from the cached listing
    only — painting must never read the disk).  None = not an archive path."""
    from dasma.core import archives
    split = archives.split_virtual(path)
    if split is None or not split[1]:
        return None
    info = archives.cached_info(split[0])
    e = info.entry(split[1]) if info is not None else None
    if e is None:
        return [""] * len(fields)
    out = []
    for f in fields:
        if f == "size":
            if e.is_dir:
                n = len(info.child_entries(e.path))
                out.append("Empty" if n == 0 else f"{n} item{'s' if n != 1 else ''}")
            else:
                out.append(human_size(e.size) if e.size >= 0 else "—")
        elif f in ("modified", "created"):
            out.append(_when(e.mtime) if e.mtime else "")
        elif f == "type":
            out.append("Folder" if e.is_dir else mime_comment(mime_name_for(e.name)))
        elif f == "permissions":
            out.append(stmod.filemode(e.mode)[1:] if e.mode else "r--r--r--")
        elif f == "owner":
            out.append("Archive")
        else:
            out.append("")
    return out


def info_lines(path: str, fields: list[str]) -> list[str]:
    try:
        st = os.lstat(path)
    except OSError:
        arch = _archive_info_lines(path, fields)
        return arch if arch is not None else [""] * len(fields)
    isdir = stmod.S_ISDIR(st.st_mode) or (stmod.S_ISLNK(st.st_mode) and os.path.isdir(path))
    out = []
    for f in fields:
        if f == "size":
            out.append(_count(path, st.st_mtime_ns) if isdir else human_size(st.st_size))
        elif f == "modified":
            out.append(_when(st.st_mtime))
        elif f == "created":
            out.append(_when(getattr(st, "st_birthtime", st.st_ctime)))
        elif f == "type":
            out.append("Folder" if isdir else mime_comment(mime_name_for(os.path.basename(path))))
        elif f == "permissions":
            out.append(stmod.filemode(st.st_mode)[1:])
        elif f == "owner":
            try:
                out.append(pwd.getpwuid(st.st_uid).pw_name)
            except KeyError:
                out.append(str(st.st_uid))
    return out
