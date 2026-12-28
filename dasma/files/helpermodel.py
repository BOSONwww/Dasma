"""The folder model: rows come from the folder engine (core/fscore), sorting / grouping / change merging happen here.

Contains: HelperFs (a small stand-in for QFileSystemModel: the same calls and signals the pane uses), HelperModel (the
flat table of the shown folder), HelperProxy (a pass-through; order and quick-filter live in the model).
A folder opens in one engine call (read, merged, sorted and grouped on a background thread for big folders).  The next time you visit it the
rows from last time show at once and the folder is re-read in the background; while it is open an inotify watch
notices changes and only the rows that really changed are inserted / removed / replaced, so selection and scroll
position stay where they are.
Send this file for: how a folder opens, sorting rules, groups, how file changes appear in the list.
"""
from __future__ import annotations

import bisect
import grp
import os
import pwd
import re
import threading
from functools import lru_cache
from operator import attrgetter
from typing import ClassVar
import time
from collections import OrderedDict

from PyQt6.QtCore import (
    QAbstractTableModel, QDateTime, QDir, QFileInfo, QLocale, QMimeData, QModelIndex, QObject, Qt, QTimer, QUrl,
    pyqtSignal,
)

from dasma.core import fsclient, housekeeping
from PyQt6.QtGui import QBrush, QColor

from dasma.files.fileicons import dir_icon, system_icon
from dasma.files.filetypes import mime_comment, mime_name_for
from dasma.files.grouping import _MONTHS, _WEEKDAYS, _perm_text, bucket
from dasma.files import model as _model
from dasma.files.model import ProxyBase
from dasma.files.roles import GROUP_ROLE, IS_THUMB, PATH_ROLE
from dasma.files.thumbnails import ThumbPolicy
from dasma.style.theme import col

ISDIR_ROLE = Qt.ItemDataRole.UserRole + 10
SIZE_ROLE = Qt.ItemDataRole.UserRole + 11
NAME_ROLE = Qt.ItemDataRole.UserRole + 12
MTIME_ROLE = Qt.ItemDataRole.UserRole + 13

MAX_RANGES = 200                    # more separate changes than this at once: one layout change instead of patching
_CACHE_MAX_ROWS = 40_000            # rows kept for quick re-opening (all folders together, ~7 MB at most)
_CACHE_MAX_FOLDER = 15_000          # a bigger folder is not kept: reading it again costs less than the memory it holds
_CACHE_MAX_AGE = 600.0              # s: a folder not opened for this long is forgotten


# ── rows ────────────────────────────────────────────────────────────────────
def _lazy(key: str) -> property:
    """A fact that is read only when needed (owner, permissions …) lives in the row's small dict `x`, so a plain row
    costs 8 fields instead of 14: 50 000 rows build in half the time and take a quarter less memory."""
    def get(self):
        x = self.x
        return x.get(key) if x else None

    def put(self, value):
        if self.x is None:
            self.x = {}
        self.x[key] = value
    return property(get, put)


class Row:
    """One file.  Immutable once built, except facts that are read lazily (owner, permissions …)."""
    __slots__ = ("path", "name", "is_dir", "hidden", "size", "mtime", "nat", "x")

    def __init__(self, path: str, name: str, is_dir: bool, size: int, mtime: int, nat):
        self.path, self.name, self.is_dir, self.size, self.mtime, self.nat = path, name, is_dir, size, mtime, nat
        self.hidden = name[:1] == "."
        self.x = None

    @property
    def ext(self) -> str:
        n = self.name
        dot = n.rfind(".")
        return n[dot + 1:].lower() if dot > 0 else ""

    btime = _lazy("btime")
    perm = _lazy("perm")
    owner = _lazy("owner")
    group = _lazy("group")
    size_text = _lazy("size_text")
    date_text = _lazy("date_text")


_DIGITS = re.compile(r"\d+")
_PAD = 18                                   # digits a run is padded to (longer runs still compare by length first)


def _pad_run(m) -> str:
    return "\x00" + m.group().zfill(_PAD)


def _natural_key_raw(name: str, numeric: bool = True, case_sensitive: bool = False) -> str:
    """Sort key where file2 < file10 (digit runs compare as numbers) and capitals do not matter.  It is ONE string:
    every digit run becomes NUL + the number padded with zeros, so plain string comparison gives the natural order
    (NUL sorts before everything, like the end of a shorter name did with the old tuple keys - the order is
    identical).  A tuple of strings and ints cost twice the memory and five times the sorting time."""
    s = name if case_sensitive else name.casefold()
    return _DIGITS.sub(_pad_run, s) if numeric else s


# Bounded at 16384 entries (~3 MB): at 65536 the cache retained ~13 MB of
# names+keys for the whole session after one visit to a huge folder
# (4.4.0 stress).  build_rows bypasses the cache entirely for folders
# bigger than the cache, where LRU thrash made repeat listings slower
# than recomputing (67 ms vs 52 ms per 50k names, measured).
natural_key = lru_cache(maxsize=16384)(_natural_key_raw)


def build_rows(payload: dict, numeric: bool = True, case_sensitive: bool = False) -> list:
    """Engine JSON -> rows (runs on the worker thread)."""
    out = []
    add = out.append
    mini = payload.get("rows")
    if mini is not None:                                  # compact answer: [name, isDir, size, mtime] per file
        base = (payload.get("dir") or {}).get("path", "")
        prefix = base if base.endswith("/") else base + "/"
        nat = natural_key if len(mini) <= 16384 else _natural_key_raw
        for name, is_dir, size, mtime in mini:
            add(Row(prefix + name, name, bool(is_dir), size, mtime, nat(name, numeric, case_sensitive)))
        return out
    for it in payload.get("items", ()):
        name = it["name"]
        add(Row(it["path"], name, bool(it.get("isDir")), int(it.get("size") or 0), int(it.get("mtime") or 0),
                natural_key(name, numeric, case_sensitive)))
    return out


# ── sorting / grouping (also used on the worker thread) ─────────────────────
_uid: dict = {}
_gid: dict = {}


def _who(table, getter, key):
    v = table.get(key)
    if v is None:
        try:
            v = getter(key)[0]
        except KeyError:
            v = str(key)
        table[key] = v
    return v


def _qt_perm(mode: int) -> int:
    """POSIX mode -> the number QFile.Permission uses (what grouping._perm_text reads)."""
    return (((mode >> 6) & 7) << 12) | (((mode >> 3) & 7) << 4) | (mode & 7)


def _load_facts(rows, key: str) -> None:
    """Read the facts a sort / group needs and the engine does not send (once per row)."""
    if key == "created":
        for r in rows:
            if r.btime is None:
                t = QFileInfo(r.path).birthTime()
                r.btime = t.toMSecsSinceEpoch() if t.isValid() else r.mtime
    elif key in ("permissions", "owner", "group"):
        for r in rows:
            if r.perm is None:
                try:
                    st = os.lstat(r.path)
                    r.perm, r.owner, r.group = _qt_perm(st.st_mode), _who(_uid, pwd.getpwuid, st.st_uid), \
                        _who(_gid, grp.getgrgid, st.st_gid)
                except OSError:
                    r.perm, r.owner, r.group = 0, "", ""


def _ordinal(y: int, m: int, d: int) -> int:
    """date(y, m, d).toordinal() by arithmetic (days-from-civil)."""
    y -= m <= 2
    era = (y if y >= 0 else y - 399) // 400
    yoe = y - era * 400
    doy = (153 * ((m + 9) % 12) + 2) // 5 + d - 1
    return era * 146097 + yoe * 365 + yoe // 4 - yoe // 100 + doy - 719468 + 719163


def _date_gmap(rows: list, key: str) -> dict:
    """{path: (rank, title)} for date grouping — grouping._date_bucket's exact
    titles/ranks, but "today" is read once and each distinct local day is
    bucketed once (the old per-row datetime+today cost ~125 ms per 50k)."""
    lt = time.localtime()
    today = _ordinal(lt.tm_year, lt.tm_mon, lt.tm_mday)
    ty, tm = lt.tm_year, lt.tm_mon
    cache: dict = {}
    gmap = {}
    for r in rows:
        ms = r.mtime if key == "modified" else (r.btime or r.mtime)
        if ms > 0:
            t = time.localtime(ms / 1000.0)
            y, mo, d = t.tm_year, t.tm_mon, t.tm_mday
        else:
            y, mo, d = 1970, 1, 1
        o = _ordinal(y, mo, d)
        v = cache.get(o)
        if v is None:
            days = today - o
            tail = f"{_MONTHS[mo - 1]}, {y}"
            if days <= 0:
                v = (today, "Today")
            elif days == 1:
                v = (today - 1, f"Yesterday ({tail})")
            elif days <= 7:
                v = (o, f"{_WEEKDAYS[(o - 1) % 7]} ({tail})")
            elif days <= 14:
                v = (today - 14, f"One Week Ago ({tail})")
            elif days <= 21:
                v = (today - 21, f"Two Weeks Ago ({tail})")
            elif days <= 28:
                v = (today - 28, f"Three Weeks Ago ({tail})")
            else:
                months = (ty - y) * 12 + tm - mo
                first = _ordinal(y, mo, 1)
                if months == 0:
                    v = (first, "Earlier this Month")
                elif months == 1:
                    v = (first, f"Last Month ({tail})")
                else:
                    v = (first, tail)
            cache[o] = v
        gmap[r.path] = v
    return gmap


def _group_of(key: str, r: Row) -> tuple:
    if key in ("name", "size", "type"):
        return bucket(key, r.name, r.is_dir, 0 if r.is_dir else r.size, None,
                      lambda: _type_text(r))
    if key in ("modified", "created"):
        return _date_gmap([r], key)[r.path]
    if key == "permissions":
        return 0, _perm_text(r.perm or 0)
    if key == "owner":
        return 0, r.owner or "Unknown"
    if key == "group":
        return 0, r.group or "Unknown"
    return 0, ""


@lru_cache(maxsize=4096)
def _type_text_ext(ext: str, is_dir: bool) -> str:
    from dasma.files.filetypes import mime_comment, mime_name_for
    return mime_comment(mime_name_for("x" + ext if ext else "x"))

def _type_text(r: Row) -> str:
    return _type_text_ext(r.ext, r.is_dir)


_PRIMARY = {"size": attrgetter("size"), "type": attrgetter("ext"), "modified": attrgetter("mtime"),
            "created": lambda r: r.btime or r.mtime, "permissions": lambda r: r.perm or 0,
            "owner": lambda r: (r.owner or "").lower(), "group": lambda r: (r.group or "").lower()}


def sort_rows(rows: list, order: tuple) -> tuple[list, dict | None]:
    """Order rows like the old proxy did: groups together, folders first, hidden last, then the sort key, then the
    name.  A few stable sorts (least important first) instead of one slow Python comparison per pair.
    Returns (rows, {path: (rank, title)} when grouped else None).  Runs on a worker thread for big folders."""
    key, asc, folders_first, hidden_last, group = order
    desc = not asc
    rows.sort(key=attrgetter("nat"), reverse=desc)
    if key != "name":
        _load_facts(rows, key)
        rows.sort(key=_PRIMARY.get(key, _PRIMARY["size"]), reverse=desc)
    if hidden_last:
        rows.sort(key=attrgetter("hidden"))
    if folders_first:
        rows.sort(key=attrgetter("is_dir"), reverse=True)   # stable: equal rows keep their order
    gmap = None
    if group:
        _load_facts(rows, group)
        gmap = _date_gmap(rows, group) if group in ("modified", "created") else \
            {r.path: _group_of(group, r) for r in rows}
        get = gmap.get
        rows.sort(key=lambda r: get(r.path)[0], reverse=desc)
    return rows, gmap


def filtered_rows(rows: list, query: str, case_sensitive: bool = False) -> list:
    """Quick-filter: case-insensitive substring of the name, in list order.
    A Python list-comp over the already-sorted rows (~5 ms at 50k) replaces
    QSortFilterProxyModel's fixed-string filter (~320 ms at 50k: Qt called
    back into Python data()/rowCount() for every row).  A digit-free query
    can match against `nat` (the casefolded natural key: digit runs are
    NUL-padded there, which a digit-free query can never span), avoiding a
    lower() allocation per row."""
    if not query:
        return list(rows)
    if not case_sensitive and not any(c.isdigit() for c in query):
        q = query.casefold()
        return [r for r in rows if q in r.nat]
    return [r for r in rows if query in r.name.lower()]


def _ranges(idx: list[int]) -> list[tuple[int, int]]:
    """[1,2,3,7,8] -> [(1,3),(7,8)]"""
    out: list[tuple[int, int]] = []
    for i in idx:
        if out and out[-1][1] == i - 1:
            out[-1] = (out[-1][0], i)
        else:
            out.append((i, i))
    return out


# ── the model ───────────────────────────────────────────────────────────────
class HelperModel(QAbstractTableModel):
    """Flat table (name, size, type, date) of the folder shown.  `rows` are the visible rows, already in order."""
    NAMES = ("Name", "Size", "Type", "Date Modified")
    fs = None                                    # the HelperFs that owns this model (set by it): renaming lives there

    def setData(self, idx, value, role=Qt.ItemDataRole.EditRole):
        """Rename: the views' in-place editor calls this (through the proxy).  Without it Enter changed nothing."""
        return self.fs.setData(idx, value, role) if self.fs is not None else False

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[Row] = []
        self._pos: dict | None = None
        self._group_bounds: tuple | None = None   # (starts, titles) of the groups in `rows`
        self._grouped = False
        self._gmap: dict | None = None
        self._locale = QLocale()

    # --- bookkeeping ---
    def row_of(self, path: str) -> int:
        if self._pos is None:
            self._pos = {r.path: i for i, r in enumerate(self.rows)}
        return self._pos.get(path, -1)

    def _touched(self) -> None:
        self._pos = None
        self._group_bounds = None

    # --- Qt interface ---
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 4

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole and 0 <= section < 4:
            return self.NAMES[section]
        return None

    # precomputed flag combos: Qt asks flags() for every cell on selection
    # changes (40k calls at 10k rows), and building them with enum | each
    # time cost ~0.3 s of a select-all (4.8 BUG-3)
    _FLAGS: ClassVar[dict] = {(is_dir, col0): (Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                               | Qt.ItemFlag.ItemIsDragEnabled
                               | (Qt.ItemFlag.ItemIsEditable if col0 else Qt.ItemFlag.NoItemFlags)
                               | (Qt.ItemFlag.ItemIsDropEnabled if is_dir else Qt.ItemFlag.NoItemFlags))
              for is_dir in (False, True) for col0 in (False, True)}

    def flags(self, idx):
        if not idx.isValid():
            return Qt.ItemFlag.NoItemFlags
        return self._FLAGS[(self.rows[idx.row()].is_dir, idx.column() == 0)]

    def data(self, idx, role=Qt.ItemDataRole.DisplayRole):
        r = idx.row()
        if not idx.isValid() or r >= len(self.rows):
            return None
        row = self.rows[r]
        if role == Qt.ItemDataRole.DisplayRole:
            return self.cell_text(row, idx.column())
        if role == PATH_ROLE:
            return row.path
        if role == ISDIR_ROLE:
            return row.is_dir
        if role == NAME_ROLE or role == Qt.ItemDataRole.EditRole:
            return row.name if (role == NAME_ROLE or idx.column() == 0) else None
        if role == SIZE_ROLE:
            return row.size
        if role == MTIME_ROLE:
            return row.mtime
        if role == GROUP_ROLE:
            if not self._grouped:
                return None
            starts, titles = self._groups()
            i = bisect.bisect_right(starts, r) - 1
            if i < 0:
                return None
            end = starts[i + 1] if i + 1 < len(starts) else len(self.rows)
            return [titles[i], r - starts[i], end - starts[i]]
        return None

    def cell_text(self, row: Row, c: int) -> str:
        if c == 0:
            return row.name
        if c == 1:
            if row.is_dir:
                return ""
            if row.size_text is None:
                row.size_text = self._locale.formattedDataSize(row.size)
            return row.size_text
        if c == 2:
            return "Folder" if row.is_dir else row.ext
        if row.date_text is None:
            row.date_text = self._locale.toString(QDateTime.fromMSecsSinceEpoch(row.mtime),
                                                  QLocale.FormatType.ShortFormat)
        return row.date_text

    def _groups(self) -> tuple:
        """(group start rows, group titles) — boundaries only, not a tuple per
        row (50k grouped rows used to build 50k tuples on first paint)."""
        if self._group_bounds is None:
            g, starts, titles, prev = self._gmap or {}, [], [], None
            get = g.get
            for i, r in enumerate(self.rows):
                k = get(r.path, (0, ""))
                if k != prev:
                    starts.append(i)
                    titles.append(k[1])
                    prev = k
            self._group_bounds = (starts, titles)
        return self._group_bounds

    def mimeTypes(self):
        return ["text/uri-list"]

    def mimeData(self, indexes):
        md = QMimeData()
        urls = [QUrl.fromLocalFile(self.rows[i.row()].path) for i in indexes
                if i.isValid() and i.column() == 0 and i.row() < len(self.rows)]
        md.setUrls(urls)
        return md

    def supportedDragActions(self):
        return Qt.DropAction.CopyAction | Qt.DropAction.MoveAction | Qt.DropAction.LinkAction

    # --- changing the rows (called by HelperFs) ---
    def reset_to(self, rows: list, grouped: bool, gmap: dict | None = None) -> None:
        self.beginResetModel()
        self.rows = rows
        self._grouped = grouped
        self._gmap = gmap
        self._touched()
        self.endResetModel()

    def apply(self, target: list, grouped: bool, gmap: dict | None = None,
              permutation: bool = False) -> None:
        """Make the visible rows equal `target` (already ordered) by inserting / removing / replacing only what
        differs.  Fast paths first (4.8.0): identical rows (the common watch reload — was two 50k dicts,
        ~125 ms), a pure narrowing/widening (quick-filter, a few files appearing), and a pure permutation
        (resort) all avoid the dict diff; a mass change is one layout change that keeps selection/current
        through persistent indexes instead of a model reset that dropped them."""
        old = self.rows
        regrouped = grouped != self._grouped or gmap is not self._gmap
        self._grouped, self._gmap = grouped, gmap
        self._touched()
        if not old:
            self.reset_to(target, grouped, gmap)
            return
        if target is old or target == old:   # Row has no __eq__: list == is a C identity scan
            if regrouped:
                self.layoutChanged.emit()        # same rows, new groups: views must re-measure
            return
        if permutation and len(target) == len(old):
            # caller verified on the worker that target is old reordered
            self._layout_to(target)
            return
        root = QModelIndex()
        if len(target) != len(old):
            if abs(len(target) - len(old)) <= 2000:
                diff = self._subsequence_diff(old, target)
                if diff is not None:
                    gone, added = diff
                    if len(_ranges(gone)) + len(_ranges(added)) <= MAX_RANGES:
                        for a, b in reversed(_ranges(gone)):
                            self.beginRemoveRows(root, a, b)
                            del self.rows[a:b + 1]
                            self._touched()
                            self.endRemoveRows()
                        for a, b in _ranges(added):
                            pos = min(a, len(self.rows))
                            self.beginInsertRows(root, pos, pos + (b - a))
                            self.rows[pos:pos] = target[a:b + 1]
                            self._touched()
                            self.endInsertRows()
                        return
            self._layout_to(target)              # filter narrowing/widening, mass change
            return
        # same length: a resort (same objects, new order) needs no dict diff
        moved = 0
        for x, y in zip(old, target):
            if x is not y:
                moved += 1
                if moved > 1000:
                    break
        if moved > 1000:
            old_ids = {id(r) for r in old}
            if all(id(r) in old_ids for r in target):
                self._layout_to(target)
                return
        old_paths = {r.path for r in old}
        new_by = {r.path: r for r in target}
        gone = [i for i, r in enumerate(old) if r.path not in new_by]
        added = [j for j, r in enumerate(target) if r.path not in old_paths]
        gone_ranges, added_ranges = _ranges(gone), _ranges(added)
        if len(gone_ranges) + len(added_ranges) > MAX_RANGES:
            self._layout_to(target)
            return
        for a, b in reversed(gone_ranges):                            # 1. rows that are gone
            self.beginRemoveRows(root, a, b)
            del self.rows[a:b + 1]
            self._touched()
            self.endRemoveRows()
        changed_paths = set()                                         # 2. rows replaced by a newer read
        for i, r in enumerate(self.rows):
            n = new_by[r.path]
            if n is not r:
                self.rows[i] = n
                changed_paths.add(r.path)
        for a, b in added_ranges:                                     # 3. new rows, at their final place
            pos = min(a, len(self.rows))
            self.beginInsertRows(root, pos, pos + (b - a))
            self.rows[pos:pos] = target[a:b + 1]
            self._touched()
            self.endInsertRows()
        if any(x is not y for x, y in zip(self.rows, target)):        # 4. survivors that moved (renamed / re-dated)
            self._layout_to(target)
            return
        self._touched()
        if changed_paths:
            rows_now = [i for i, r in enumerate(self.rows) if r.path in changed_paths]
            for a, b in _ranges(rows_now)[:MAX_RANGES]:
                self.dataChanged.emit(self.index(a, 0), self.index(b, 3))

    @staticmethod
    def _subsequence_diff(old: list, target: list):
        """(gone indexes in old, added indexes in target) when one list is the
        other with rows only removed or only inserted (same objects, same
        order) — else None.  Identity scan, no hashing."""
        gone, added = [], []
        i = j = 0
        n, m = len(old), len(target)
        while i < n and j < m:
            if old[i] is target[j]:
                i += 1
                j += 1
            elif n - i > m - j:
                gone.append(i)
                i += 1
            elif m - j > n - i:
                added.append(j)
                j += 1
            else:
                return None
        gone.extend(range(i, n))
        added.extend(range(j, m))
        if gone and added:
            return None
        return gone, added

    def _layout_to(self, target: list) -> None:
        """Swap in `target` as one layout change, remapping persistent indexes
        (selection, current item) by row identity; rows that are gone become
        invalid, exactly as a removal would leave them."""
        self.layoutAboutToBeChanged.emit()
        old_idx = self.persistentIndexList()
        old_rows = [(self.rows[i.row()] if 0 <= i.row() < len(self.rows) else None, i.column())
                    for i in old_idx]
        self.rows = target
        self._touched()
        if old_idx:
            pos = {id(r): i for i, r in enumerate(target)}
            new_idx = [self.index(pos[id(r)], c) if r is not None and id(r) in pos else QModelIndex()
                       for r, c in old_rows]
            self.changePersistentIndexList(old_idx, new_idx)
        self.layoutChanged.emit()

    _reorder = _layout_to


class HelperFs(QObject):
    """What the pane talks to (the same calls QFileSystemModel / the old C++ core offered): setRootPath, index(path),
    filePath, isDir … plus set_order for sorting and grouping."""
    directoryLoaded = pyqtSignal(str)
    rootPathChanged = pyqtSignal(str)
    fileRenamed = pyqtSignal(str, str, str)
    _show_done = pyqtSignal(int, object)                         # worker sort/group/merge finished
    _nat_done = pyqtSignal(int)                                  # worker natural-key recompute finished
    # folder -> (all rows, sorted rows, gmap, order, show_hidden) from the last
    # read (shared by panes); sorted rows make a cached revisit instant
    _CACHE: "OrderedDict[str, tuple]" = OrderedDict()
    _CACHE_T: dict = {}                                          # folder -> when it was last opened (monotonic seconds)
    _ASYNC_MIN = 4000                                            # bigger folders sort/group/merge off the GUI thread

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = HelperModel(self)
        self.model.fs = self
        self._root = ""
        self._all: list[Row] = []                                 # every row of the folder, hidden ones too
        self._sorted: list[Row] = []                              # visible rows in order, before quick-filter
        self._gmap_sorted: dict | None = None
        self._filter = ""                                         # quick-filter text (lower-cased)
        self._show_hidden = False
        self._order = ("name", True, True, False, "")
        self._numeric, self._case = True, False
        self._token = 0
        self._show_token = 0
        self._show_pending = False
        self._nat_token = 0
        self._nat_then: tuple | None = None                       # (first, emit_loaded) to show after nat recompute
        self._job: fsclient.ListJob | None = None
        self._force = False
        self._loaded = False
        self._show_done.connect(self._show_ready)
        self._nat_done.connect(self._nat_ready)
        self._watch = fsclient.Watcher(self)
        self._watch.changed.connect(self._changed)
        self._watch.ready.connect(self._watch_ready)
        self._dir_mtime = None
        self._reload_timer = QTimer(self, singleShot=True, interval=60)
        self._reload_timer.timeout.connect(self._reload)
        self._resort_timer = QTimer(self, singleShot=True, interval=0)
        self._resort_timer.timeout.connect(self._resort)

    # --- folder ---
    def rootPath(self) -> str:
        return self._root

    def setRootPath(self, path: str) -> QModelIndex:
        if not path:                                              # "" = the refresh trick: the next call re-reads
            self._force = True
            return QModelIndex()
        same = path == self._root
        if same and self._job is not None and not self._force:    # already being read: nothing to start again
            return QModelIndex()
        if not same:
            self._resort_timer.stop()                             # the new folder is sorted with the order set by now
            self._root = path
            self._loaded = False
            self._cancel_job()
            self._show_token += 1                                 # a pending sort belongs to the old folder
            self._show_pending = False
            self._nat_then = None
            self._all = []
            self._sorted = []
            self._gmap_sorted = None
            cached = self._CACHE.get(path) if not self._force else None
            if cached is not None:
                self._CACHE.move_to_end(path)
                self._CACHE_T[path] = time.monotonic()
                rows, sorted_rows, gmap, order, show_hidden = cached
                self._all = list(rows)
                self._loaded = True
                if sorted_rows is not None and order == self._order and show_hidden == self._show_hidden:
                    # last time's sorted rows, at once (re-read follows)
                    self._sorted = list(sorted_rows)
                    self._gmap_sorted = gmap
                    self.model.reset_to(filtered_rows(self._sorted, self._filter, self._case),
                                        bool(self._order[4]), gmap)
                else:
                    self._show(first=True, clear_first=True)
            else:
                self.model.reset_to([], self._order[4] != "", None)
            self.rootPathChanged.emit(path)
        self._force = False
        self._watch.watch(path)
        self._start_job(path)
        return QModelIndex()

    def _cancel_job(self) -> None:
        if self._job is not None:
            self._job.cancel()
            self._job.deleteLater()
            self._job = None

    def _settings(self) -> tuple:
        return (self._order, self._show_hidden, self._filter, self._numeric, self._case)

    @staticmethod
    def _compute(all_rows: list, settings: tuple, prev_target: list | None = None):
        """(sorted rows, gmap, filtered target, target-is-permutation-of-prev)
        — pure row work, worker-safe.  The permutation check (an id-set build
        over 50k rows) happens here so the GUI apply is a bare layout change."""
        order, show_hidden, query, _numeric, case = settings
        visible = all_rows if show_hidden else [r for r in all_rows if not r.hidden]
        sorted_rows, gmap = sort_rows(list(visible), order)
        target = filtered_rows(sorted_rows, query, case)
        permutation = (prev_target is not None and len(target) == len(prev_target)
                       and {id(r) for r in target} == {id(r) for r in prev_target})
        return sorted_rows, gmap, target, permutation

    def _start_job(self, path: str) -> None:
        self._cancel_job()
        self._token += 1
        numeric, case = self._numeric, self._case
        self._job_numeric = (numeric, case)
        settings = self._settings()
        old_snapshot = list(self._all)
        prev_target = list(self.model.rows)

        def build(payload, _n=numeric, _c=case, _settings=settings, _old=old_snapshot,
                  _prev=prev_target):
            # on the ListJob worker: build rows, merge with the previous read
            # (unchanged files keep their Row object, so selection/scroll and
            # the apply diff stay small), then sort/group/filter — none of it
            # on the GUI thread any more
            rows = build_rows(payload, _n, _c)
            old = {r.path: r for r in _old}
            merged = []
            for r in rows:
                o = old.get(r.path)
                merged.append(o if o is not None and (o.size, o.mtime, o.is_dir) == (r.size, r.mtime, r.is_dir)
                              else r)
            return merged, HelperFs._compute(merged, _settings, _prev), _settings

        job = fsclient.ListJob(self._token, path, hidden=True, peek=False, build=build, parent=self)
        job.done.connect(self._listed)
        self._job = job
        job.start()

    def _listed(self, token: int, payload: dict) -> None:
        if token != self._token:
            return
        if self._job is not None:
            # the job is parented to this model; without deleteLater every
            # navigation left one (with its Popen buffers) alive for the
            # session — the 4.4.0 nav-churn leak, ~0.7 MB per big listing
            self._job.deleteLater()
            self._job = None
        path = self._root
        if not payload.get("ok"):
            self._all = []
            self._sorted = []
            self._gmap_sorted = None
            self._loaded = True
            self._show(first=True)
            self.directoryLoaded.emit(path)
            return
        self._dir_mtime = (payload.get("dir") or {}).get("mtime")
        built = payload.get("rows")
        first = not self._loaded
        self._loaded = True
        if not isinstance(built, tuple):                          # no build result: plain rows
            self._all = built or []
            self._remember()
            self._show(first=first, emit_loaded=True)
            housekeeping.touch()
            return
        merged, result, settings = built
        self._all = merged
        if settings == self._settings():
            self._show_token += 1          # a pending resort snapshot predates this read
            self._show_pending = False
            self._remember(result[0], result[1])
            self._apply_show(result, first=first)
            self.directoryLoaded.emit(path)
        elif (self._numeric, self._case) != self._job_numeric:
            # collation changed while reading: natural keys are stale
            self._remember()
            self._recompute_nat(merged, first=first, emit_loaded=True)
        else:
            # order/filter/hidden changed while reading: re-sort off-thread
            self._remember()
            self._show(first=first, emit_loaded=True)
        housekeeping.touch()

    def _remember(self, sorted_rows: list | None = None, gmap: dict | None = None) -> None:
        c, t = self._CACHE, self._CACHE_T
        if len(self._all) > _CACHE_MAX_FOLDER:
            c.pop(self._root, None)
            t.pop(self._root, None)
            return
        c[self._root] = (list(self._all),
                         list(sorted_rows) if sorted_rows is not None else None,
                         gmap, self._order, self._show_hidden)
        c.move_to_end(self._root)
        t[self._root] = time.monotonic()
        total = sum(len(v[0]) for v in c.values())
        while total > _CACHE_MAX_ROWS and len(c) > 1:
            k, v = c.popitem(last=False)
            t.pop(k, None)
            total -= len(v[0])

    @classmethod
    def purge_cache(cls, max_age: float = _CACHE_MAX_AGE) -> int:
        """Forget folders not opened for `max_age` seconds; returns how many rows were released."""
        now, freed = time.monotonic(), 0
        for k in [k for k, ts in cls._CACHE_T.items() if now - ts > max_age]:
            entry = cls._CACHE.pop(k, None)
            freed += len(entry[0]) if entry else 0
            cls._CACHE_T.pop(k, None)
        return freed

    def _visible(self) -> list:
        return self._all if self._show_hidden else [r for r in self._all if not r.hidden]

    def _apply_show(self, result: tuple, first: bool = False) -> None:
        sorted_rows, gmap, target, permutation = result
        self._sorted = sorted_rows
        self._gmap_sorted = gmap
        grouped = bool(self._order[4])
        if first:
            self.model.reset_to(target, grouped, gmap)
        else:
            self.model.apply(target, grouped, gmap, permutation=permutation)

    def _show(self, first: bool = False, emit_loaded: bool = False, clear_first: bool = False) -> None:
        """Sort what should be visible and hand it to the model (patching it when
        only a little changed).  Big folders sort/group on a worker thread —
        the GUI thread only applies the diff — so resort/reload of 50k rows
        no longer freezes the window; small folders stay synchronous so
        navigation/selection restore see rows immediately."""
        self._show_token += 1
        token = self._show_token
        snapshot = list(self._all)
        settings = self._settings()
        root = self._root
        prev_target = None if first else list(self.model.rows)
        if len(snapshot) <= self._ASYNC_MIN:
            self._show_pending = False
            self._apply_show(self._compute(snapshot, settings, prev_target), first=first)
            if emit_loaded:
                self.directoryLoaded.emit(root)
            return
        self._show_pending = True
        if clear_first:
            # navigating: never leave the previous folder's rows clickable
            # while the worker sorts this one
            self.model.reset_to([], bool(self._order[4]), None)

        def work():
            try:
                result = HelperFs._compute(snapshot, settings, prev_target)
            except Exception:                                     # noqa: BLE001 - never strand the pane
                result = ([], None, [], False)
            try:
                self._show_done.emit(token, (root, first, emit_loaded, result))
            except RuntimeError:                                  # pane closed meanwhile
                pass

        threading.Thread(target=work, daemon=True, name="dasma-sort").start()

    def _show_ready(self, token: int, payload: tuple) -> None:
        root, first, emit_loaded, result = payload
        if token != self._show_token:
            # superseded by a newer show (which applied fresher rows); a
            # deferred directoryLoaded is still owed for this folder
            if emit_loaded and root == self._root and self._loaded:
                self.directoryLoaded.emit(root)
            return
        self._show_pending = False
        if root != self._root:
            return
        self._apply_show(result, first=first)
        if emit_loaded:
            self.directoryLoaded.emit(root)

    def set_filter_text(self, text: str) -> None:
        """Quick-filter keystroke: filter the already-sorted rows in Python
        and apply the diff — no QSortFilterProxyModel, no re-sort."""
        query = text.strip().lower()
        if query == self._filter:
            return
        self._filter = query
        if not self._loaded:
            return                                                # applied when the listing lands
        if self._show_pending:
            self._show()                                          # re-sort worker picks up the new filter
            return
        target = filtered_rows(self._sorted, query, self._case)
        self.model.apply(target, bool(self._order[4]), self._gmap_sorted)

    def _recompute_nat(self, rows: list, first: bool = False, emit_loaded: bool = False) -> None:
        """Natural keys for `rows` (and the folder cache) after a collation
        change; off the GUI thread for big folders, then re-show."""
        numeric, case = self._numeric, self._case
        cached = [entry[0] for entry in self._CACHE.values()]
        if len(rows) + sum(len(v) for v in cached) <= self._ASYNC_MIN:
            for lst in [rows, *cached]:
                for r in lst:
                    r.nat = natural_key(r.name, numeric, case)
            if self._loaded:
                self._show(first=first, emit_loaded=emit_loaded)
            return
        self._nat_token += 1
        token = self._nat_token
        self._nat_then = (first, emit_loaded)

        def work():
            for lst in [rows, *cached]:
                for r in lst:
                    r.nat = natural_key(r.name, numeric, case)
            try:
                self._nat_done.emit(token)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True, name="dasma-nat").start()

    def _nat_ready(self, token: int) -> None:
        if token != self._nat_token or self._nat_then is None:
            return
        first, emit_loaded = self._nat_then
        self._nat_then = None
        if self._loaded:
            self._show(first=first, emit_loaded=emit_loaded)

    # --- changes on disk ---
    def _changed(self, path: str) -> None:
        if path == self._root and self._job is None:
            self._reload_timer.start()

    def _watch_ready(self, path: str) -> None:
        """The watch is on now.  Anything created / removed between reading the folder and this moment made no
        event, so compare the folder's date with the one seen at read time and read again when it moved."""
        if path != self._root or self._job is not None or self._dir_mtime is None:
            return
        try:
            now = int(os.stat(path).st_mtime * 1000)
        except OSError:
            return
        if now != self._dir_mtime:
            self._start_job(path)

    def _reload(self) -> None:
        if self._root and self._job is None:
            self._start_job(self._root)

    def reload_soon(self, ms: int = 60) -> None:
        self._reload_timer.start(ms)

    # --- view settings ---
    def setFilter(self, flags) -> None:
        show = QDir.Filter.Hidden in flags
        if show != self._show_hidden:
            self._show_hidden = show
            if self._loaded:
                self._show()

    def set_order(self, key: str, asc: bool, folders_first: bool, hidden_last: bool, group: str) -> None:
        new = (key or "name", bool(asc), bool(folders_first), bool(hidden_last), group or "")
        if new != self._order:
            self._order = new
            if self._loaded:
                self._resort_timer.start()                        # once, after the pane has finished changing settings
            else:
                self.model._grouped = bool(new[4])

    def _resort(self) -> None:
        if self._loaded:
            self._show()

    def set_collation(self, numeric: bool, case_sensitive: bool) -> None:
        if (numeric, case_sensitive) != (self._numeric, self._case):
            self._numeric, self._case = numeric, case_sensitive
            self._recompute_nat(list(self._all))

    # --- the QFileSystemModel look-alike ---
    def setReadOnly(self, *_): pass
    def setOption(self, *_): pass
    def setIconProvider(self, *_): pass

    def index(self, a, b=0, parent=None):
        if isinstance(a, str):
            row = self.model.row_of(a) if a else -1
            return self.model.index(row, 0) if row >= 0 else QModelIndex()
        return self.model.index(a, b, parent if parent is not None else QModelIndex())

    def filePath(self, idx) -> str:
        return (idx.data(PATH_ROLE) if idx.isValid() else None) or self._root

    def fileName(self, idx) -> str:
        return (idx.data(NAME_ROLE) if idx.isValid() else None) or ""

    def isDir(self, idx) -> bool:
        return bool(idx.isValid() and idx.data(ISDIR_ROLE))

    def size(self, idx) -> int:
        return int(idx.data(SIZE_ROLE) or 0) if idx.isValid() else 0

    def fileInfo(self, idx) -> QFileInfo:
        return QFileInfo(self.filePath(idx))

    def data(self, idx, role=Qt.ItemDataRole.DisplayRole):
        return self.model.data(idx, role)

    def setData(self, idx, value, role=Qt.ItemDataRole.EditRole) -> bool:
        """Rename (what inline editing and the Properties box call)."""
        if role != Qt.ItemDataRole.EditRole or not idx.isValid() or idx.column() != 0:
            return False
        row = self.model.rows[idx.row()]
        new = str(value)
        if not new or new == row.name or "/" in new or new in (".", ".."):
            return False
        folder = os.path.dirname(row.path)
        dest = os.path.join(folder, new)
        if os.path.lexists(dest):
            return False
        try:
            os.rename(row.path, dest)
        except OSError:
            return False
        old = row.name
        QTimer.singleShot(0, lambda: self.fileRenamed.emit(folder, old, new))
        self._renamed_locally(row, dest, new)
        return True

    def _renamed_locally(self, row: Row, dest: str, new: str) -> None:
        """Show the new name at once; the next read (a moment later) puts the row at its sorted place."""
        fresh = Row(dest, new, row.is_dir, row.size, row.mtime, natural_key(new, self._numeric, self._case))
        for lst in (self._all, self._sorted):
            for i, r in enumerate(lst):
                if r is row:
                    lst[i] = fresh
                    break
        m = self.model
        i = m.row_of(row.path)
        if i >= 0:
            m.rows[i] = fresh
            m._touched()
            m.dataChanged.emit(m.index(i, 0), m.index(i, 3))
        self.reload_soon(80)

    def dispose(self) -> None:
        self._watch.stop()
        self._cancel_job()
        self._show_token += 1
        self._nat_token += 1
        self._show_pending = False


class HelperProxy(ProxyBase):
    """Proxy for HelperModel: a pure pass-through.  The order comes from the
    model, and the quick-filter is applied to the model's rows in Python
    (HelperFs.set_filter_text) — QSortFilterProxyModel's own fixed-string
    filter cost ~320 ms per keystroke at 50k rows because Qt called back
    into Python data()/rowCount() for every row.  Proxy row == source row."""

    def __init__(self, fs: HelperFs):
        super().__init__(fs.model, fs)
        self.setDynamicSortFilter(False)
        self.sort(-1)                                              # no sorting/filtering here: the model did it

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        """The roles a tile asks for on every paint, answered straight from the row.  The generic path (map to the
        source, ask the source by role, three Python <-> Qt hops) cost 15 - 55 us per call; this costs ~3 us."""
        if index.isValid():
            r = index.row()                                        # pass-through: proxy row == source row
            rows = self.fs.model.rows
            if 0 <= r < len(rows):
                row = rows[r]
                c = index.column()
                if role == Qt.ItemDataRole.DisplayRole:
                    if c == 2:                                   # Type: the file type's name ("JPEG image"), cached
                        return "Folder" if row.is_dir else mime_comment(mime_name_for(row.name))
                    return self.fs.model.cell_text(row, c)
                if c == 1 and role == Qt.ItemDataRole.TextAlignmentRole:
                    return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if c == 0:
                    if role == Qt.ItemDataRole.DecorationRole:
                        path, hidden = row.path, row.hidden
                        if row.is_dir:
                            folder_thumbs = ThumbPolicy.enabled and ThumbPolicy.folders
                            ic = self.thumbs.get(path) if folder_thumbs else None
                            if ic is None:
                                if folder_thumbs:
                                    self._want_folder_thumb(path)
                                ic = dir_icon(path)
                        else:
                            ic = self.thumbs.get(path)
                            if ic is None:
                                mime = mime_name_for(row.name)
                                self._want_thumb(path, mime, row.size)
                                ic = system_icon(mime, False)
                        return self._dim_icon(ic) if hidden else ic
                    if role == IS_THUMB:
                        return row.path in self.thumbs and not row.is_dir
                    if role == PATH_ROLE:
                        return row.path
                if role == Qt.ItemDataRole.ForegroundRole and row.hidden:
                    c = QColor(col("fg"))
                    c.setAlphaF(_model.HIDDEN_ALPHA)          # read at use: Settings can change it
                    return QBrush(c)
        return super().data(index, role)

    def apply_sort(self, key=None, ascending=None, folders_first=None, hidden_last=None):
        if hidden_last is not None:
            self.hidden_last = hidden_last
        if key is not None:
            self.sort_key = key
        if ascending is not None:
            self.ascending = ascending
        if folders_first is not None:
            self.folders_first = folders_first
        self._forget_all()
        self._ginfo = None
        self.fs.set_order(self.sort_key, self.ascending, self.folders_first, self.hidden_last, self.group_key)

    def set_collation(self, numeric: bool, case_sensitive: bool):
        self.fs.set_collation(numeric, case_sensitive)

    def set_filter(self, text: str):
        self.filter_text = text.strip().lower()
        self.fs.set_filter_text(text)

    def _groups_dirty(self, *_):
        """Rows were added / removed / re-sorted: Qt measures the views again by itself after these signals, so only
        forget the group table here (a second, explicit pass doubled the time of a big grouped folder)."""
        self._ginfo = None

    def _source_changed(self, *_):
        """Rows were replaced in place (a file changed): its group may differ, which Qt does not re-measure."""
        self._forget_all()
        self._ginfo = None
        if self.grouped:
            self.groups_changed.emit()

    def group_of(self, index):
        if not self.grouped or not index.isValid():
            return None
        info = self.fs.model.data(self.fs.model.index(index.row(), 0), GROUP_ROLE)
        return tuple(info) if info else None
