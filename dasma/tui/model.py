"""Folder contents for the terminal UI: reading, sorting, grouping, bulk-rename names — no drawing.

Contains: Entry (one file; size/date are read only when asked), read_dir(), sort_entries() (folders first, hidden last,
Group By with the GUI's own group titles), group_of(), bulk_names(), SORT_KEYS, places().
Folders open fast because nothing is stat()ed while reading: the name and the folder-or-not flag come with the
directory listing; size and date are fetched for the rows on screen (or for the whole folder only when sorting or
grouping by them).
Send this file for: sorting / grouping rules, bulk rename patterns, what is read from the disk and when.
"""
from __future__ import annotations

import grp
import os
import pwd
import re
from dataclasses import dataclass, field

from dasma.core.formatting import natural_key
from dasma.files import grouping

SORT_KEYS = ("name", "size", "modified", "type")
GROUP_KEYS = [k for k, _ in grouping.GROUP_KEYS]            # "", name, size, modified, created, type, permissions…


@dataclass
class Entry:
    name: str
    path: str
    is_dir: bool
    is_link: bool = False
    _st: object = field(default=None, repr=False)
    _size: int | None = None                  # search results come with size / date already
    _mtime: float | None = None
    line: int = 0                             # text search: the line of the match
    _g: tuple = (0, "")                       # (rank, title) of its group, when grouping

    @property
    def hidden(self) -> bool:
        return os.path.basename(self.path).startswith(".")

    def stat(self):
        if self._st is None:
            try:
                self._st = os.stat(self.path, follow_symlinks=False)
            except OSError:
                self._st = False
        return self._st or None

    @property
    def size(self) -> int:
        if self._size is not None:
            return 0 if self.is_dir else self._size
        st = self.stat()
        return 0 if st is None or self.is_dir else st.st_size

    @property
    def mtime(self) -> float:
        if self._mtime is not None:
            return self._mtime
        st = self.stat()
        return st.st_mtime if st else 0.0

    @property
    def ext(self) -> str:
        n = os.path.basename(self.path)
        return n.rpartition(".")[2].lower() if "." in n.lstrip(".") else ""


def read_dir(path: str, cancelled=lambda: False) -> list[Entry]:
    """All entries of a folder (hidden ones included; the view filters).  `cancelled()` is polled so a folder you
    already left stops loading."""
    out: list[Entry] = []
    with os.scandir(path) as it:
        for n, e in enumerate(it):
            if n % 4096 == 0 and cancelled():
                return out
            try:
                is_dir = e.is_dir()                     # symlink to a folder counts as a folder
            except OSError:
                is_dir = False
            out.append(Entry(e.name, e.path, is_dir, e.is_symlink()))
    return out


# ── grouping (the GUI's own rules, files/grouping.py, fed with a tiny stand-in for QFileInfo) ─────────────────────
class _Ms:
    def __init__(self, ms: int, valid: bool = True):
        self.ms, self.valid = ms, valid

    def toMSecsSinceEpoch(self) -> int:
        return self.ms

    def isValid(self) -> bool:
        return self.valid


class _Perm:
    def __init__(self, mode: int):
        o, g, w = (mode >> 6) & 7, (mode >> 3) & 7, mode & 7
        self.value = (o << 12) | (o << 8) | (g << 4) | w          # Qt's QFile.Permission layout


_names: dict = {}


def _owner(uid: int, gid: bool = False) -> str:
    key = (uid, gid)
    if key not in _names:
        try:
            _names[key] = (grp.getgrgid(uid).gr_name if gid else pwd.getpwuid(uid).pw_name)
        except KeyError:
            _names[key] = ""
    return _names[key]


class _Info:
    """What grouping.bucket asks of a QFileInfo."""

    def __init__(self, e: Entry):
        self.e = e

    def lastModified(self):
        return _Ms(int(self.e.mtime * 1000))

    def birthTime(self):
        return _Ms(0, False)

    def permissions(self):
        st = self.e.stat()
        return _Perm(st.st_mode if st else 0)

    def owner(self):
        st = self.e.stat()
        return _owner(st.st_uid) if st else ""

    def group(self):
        st = self.e.stat()
        return _owner(st.st_gid, True) if st else ""


def group_of(key: str, e: Entry) -> tuple[int, str]:
    return grouping.bucket(key, os.path.basename(e.path), e.is_dir, e.size, _Info(e),
                           lambda: (e.ext.upper() + " file") if e.ext else "File")


def sort_entries(entries: list[Entry], key: str = "name", asc: bool = True, folders_first: bool = True,
                 hidden_last: bool = False, group: str = "") -> list[Entry]:
    """Three stable passes: the key, then folders first / hidden last (kept in both directions), then the group."""
    if key == "size":
        sub = lambda e: (e.size, natural_key(e.name))                  # noqa: E731
    elif key == "modified":
        sub = lambda e: (e.mtime, natural_key(e.name))                 # noqa: E731
    elif key == "type":
        sub = lambda e: (e.ext, natural_key(e.name))                   # noqa: E731
    else:
        sub = lambda e: natural_key(e.name)                            # noqa: E731
    out = sorted(entries, key=sub, reverse=not asc)
    if folders_first:
        out.sort(key=lambda e: not e.is_dir)
    if hidden_last:
        out.sort(key=lambda e: e.hidden)
    if group:
        for e in out:
            e._g = group_of(group, e)
        out.sort(key=lambda e: e._g, reverse=not asc)
        if not asc and (folders_first or hidden_last):         # the reversed pass also reversed them inside a group
            out = _fix_desc(out, folders_first, hidden_last)
    return out


def _fix_desc(out: list[Entry], folders_first: bool, hidden_last: bool) -> list[Entry]:
    """Descending groups: keep the groups in their (reversed) order, folders first / hidden last inside each."""
    res, i = [], 0
    while i < len(out):
        j = i
        while j < len(out) and out[j]._g == out[i]._g:
            j += 1
        chunk = out[i:j]
        if folders_first:
            chunk.sort(key=lambda e: not e.is_dir)
        if hidden_last:
            chunk.sort(key=lambda e: e.hidden)
        res += chunk
        i = j
    return res


# ── bulk rename ─────────────────────────────────────────────────────────────────────────────────────────────────
def bulk_names(names: list[str], spec: str) -> list[str]:
    """New names for `names`.  Two forms:
         s/old/new/[i]      regular-expression replace in every name
         photo-{n:03}{ext}  a template: {n} counter (from 1), {name} stem, {ext} extension with the dot
       A spec with neither (just `holiday`) means `holiday-{n}{ext}`.  Raises ValueError for a bad spec."""
    spec = spec.strip()
    if not spec:
        raise ValueError("empty")
    m = re.fullmatch(r"s/((?:[^/\\]|\\.)*)/((?:[^/\\]|\\.)*)/(i?)", spec)
    if m:
        try:
            rx = re.compile(m.group(1), re.I if m.group(3) else 0)
        except re.error as e:
            raise ValueError(str(e)) from None
        out = [rx.sub(m.group(2), n) for n in names]
    else:
        tpl = spec if "{" in spec else spec + "-{n}{ext}"
        out = []
        for i, n in enumerate(names, 1):
            stem, dot, ext = n.rpartition(".")
            if not dot or not stem:
                stem, ext = n, ""
            else:
                ext = "." + ext
            try:
                out.append(tpl.format(n=i, name=stem, ext=ext))
            except (KeyError, IndexError, ValueError) as e:
                raise ValueError(f"bad template: {e}") from None
    for n in out:
        if not n or "/" in n or n in (".", ".."):
            raise ValueError(f"bad name: {n!r}")
    if len(set(out)) != len(out):
        raise ValueError("two files would get the same name")
    return out


def places() -> list[tuple[str, str]]:
    """The sidebar: (label, path) for the folders that exist."""
    home = os.path.expanduser("~")
    out = [("Home", home)]
    for label in ("Desktop", "Documents", "Downloads", "Music", "Pictures", "Videos"):
        p = os.path.join(home, label)
        if os.path.isdir(p):
            out.append((label, p))
    out.append(("Trash", trash_files()))
    out.append(("Root", "/"))
    return [(a, b) for a, b in out if os.path.isdir(b)]


def trash_files() -> str:
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share"),
                        "Trash", "files")


def devices() -> list[tuple[str, str]]:
    """Mounted external disks (/run/media/<user>/*, /media/*, /mnt/*)."""
    out = []
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) > 1:
                    mp = parts[1].replace("\\040", " ")
                    if mp.startswith(("/run/media/", "/media/", "/mnt/")) and os.path.isdir(mp):
                        out.append((os.path.basename(mp) or mp, mp))
    except OSError:
        pass
    return out
