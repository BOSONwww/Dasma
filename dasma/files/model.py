"""The data model behind the file list.

Contains: FileProxy (sorting, filtering, which icon / thumbnail each row gets; hidden files and folders get a dimmed
icon and name), NoIcons.
Send this file for: sorting rules, folders-first, filtering, what columns show, how hidden items look.
"""
from __future__ import annotations

import time
import weakref
from collections import OrderedDict, deque

from PyQt6.QtCore import (
    QCollator, QFileInfo, QModelIndex, QPersistentModelIndex, QSize, QSortFilterProxyModel, Qt, QTimer, pyqtSignal,
)
from PyQt6.QtGui import QBrush, QColor, QIcon, QImage, QPainter, QPixmap
from PyQt6.QtWidgets import QFileIconProvider

from dasma.files.fileicons import dir_icon, system_icon
from dasma.files.filetypes import mime_comment, mime_name_for
from dasma.files.grouping import bucket
from dasma.core import housekeeping
from dasma.files.roles import GROUP_ROLE, IS_THUMB, PATH_ROLE
from dasma.files.thumbnails import ThumbJob, ThumbPolicy, ThumbSignals, compose_folder, submit
from dasma.style.theme import col, theme

HIDDEN_ALPHA = 0.40      # how visible hidden files / folders are (1.0 = normal, lower = darker / fainter)
_PROXIES: weakref.WeakSet = weakref.WeakSet()


def set_hidden_alpha(alpha: float) -> None:
    """Update the opacity used for hidden files and invalidate cached faded icons."""
    global HIDDEN_ALPHA
    try:
        value = float(alpha)
    except (TypeError, ValueError):
        value = 0.40
    HIDDEN_ALPHA = min(1.0, max(0.1, value))
    for proxy in list(_PROXIES):
        proxy._dim_cache.clear()


def _faded(pm: QPixmap, alpha: float) -> QPixmap:
    out = QPixmap(pm.size())
    out.setDevicePixelRatio(pm.devicePixelRatio())
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setOpacity(alpha)
    p.drawPixmap(0, 0, pm)
    p.end()
    return out


class NoIcons(QFileIconProvider):
    def icon(self, *a):
        return QIcon()


class ProxyBase(QSortFilterProxyModel):
    """Everything a file proxy does except the two Python-side virtuals (filter, compare): Qt calls a Python
    override of those once per row, which for a 200 000-file folder is the slow part."""

    MAX_THUMBS = 2000
    MAX_THUMB_BYTES = 12 * 1024 * 1024        # thumbnails kept per view, in memory (the disk cache keeps the rest)
    groups_changed = pyqtSignal()          # the group layout may have changed (rows added / removed / re-sorted)

    def __init__(self, source, fs=None):
        """`source` is the model the rows come from; `fs` answers path / name / size questions about its indexes
        (the source itself for QFileSystemModel, a KdeFs for the C++ core)."""
        super().__init__()
        self.setSourceModel(source)
        self.fs = fs if fs is not None else source
        self.sort_key, self.ascending, self.folders_first = "name", True, True
        self.hidden_last = False
        self.grouped = False                 # "Show in Groups": groups follow the sort key (like Dolphin)
        self._gk: dict = {}                  # source node id -> (rank, title)
        self._fis: dict = {}                 # source node id -> QFileInfo read from the disk right now
        self._groot = QPersistentModelIndex()
        self._ginfo: list | None = None      # per proxy row: (title, position in group, group size)
        for sig in (self.rowsInserted, self.rowsRemoved, self.layoutChanged, self.modelReset):
            sig.connect(self._groups_dirty)
        source.dataChanged.connect(self._source_changed)
        source.rowsAboutToBeRemoved.connect(self._forget_all)     # a removed node's id may be handed to a new file
        self.fs.fileRenamed.connect(self._forget_all)
        self.fs.rootPathChanged.connect(self._groups_dirty)     # a new folder: the old group table is wrong for it
        self._keys: "OrderedDict[str, object]" = OrderedDict()
        self.filter_text = ""
        self.collator = QCollator()
        self.collator.setNumericMode(True)
        self.collator.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.setDynamicSortFilter(True)
        self.thumbs: "OrderedDict[str, QIcon]" = OrderedDict()
        self._thumb_bytes: dict = {}                         # path -> bytes of its thumbnail
        self._thumb_total = 0
        self.folder_jobs: set[str] = set()
        self.pending: set[str] = set()
        self.failed: set[str] = set()
        self.generation = 0
        self._dim_cache: "OrderedDict[int, QIcon]" = OrderedDict()
        _PROXIES.add(self)
        self.signals = ThumbSignals()
        self.signals.done.connect(self._thumb_arrived)
        self.signals.skipped.connect(self._thumb_skipped)
        self._arrived: deque = deque()                       # finished thumbnails waiting to be shown (see _drain_thumbs)
        self._drain = QTimer(self)
        self._drain.setSingleShot(True)
        self._drain.timeout.connect(self._drain_thumbs)
        theme.changed.connect(self._dim_cache.clear)
        theme.changed.connect(lambda: self.layoutChanged.emit())

    # --- sorting / filtering ------------------------------------------------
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
        self.invalidate()
        self.sort(0, Qt.SortOrder.AscendingOrder if self.ascending else Qt.SortOrder.DescendingOrder)

    # --- grouping -----------------------------------------------------------
    @property
    def group_key(self) -> str:
        """What the groups are made of: the current sort key while "Show in Groups" is on, else "" (no groups)."""
        return self.sort_key if self.grouped else ""

    def set_group(self, on: bool):
        if bool(on) != self.grouped:
            self.grouped = bool(on)
            self.apply_sort()                # members of a group must stay together → re-sort

    def _forget_all(self, *_):
        self._gk.clear()
        self._fis.clear()

    def _fi(self, src) -> QFileInfo:
        """The file's facts (size, dates, folder or not …) read from the disk, once, on first use.  QFileSystemModel
        fills its own copies from a background thread, so right after a folder opens they are still empty (size 0,
        date 1970 …); sorting and grouping by them put files in the wrong place and then moved them again and again
        as the real values trickled in — the main reason a big grouped folder took long to settle.  The key is the
        node's id: far cheaper than building the file's full path for every comparison of a sort."""
        k = src.internalId()
        fi = self._fis.get(k)
        if fi is None:
            fi = self._fis[k] = QFileInfo(self.fs.filePath(src))
        return fi

    def _gkey(self, src) -> tuple:
        k = src.internalId()
        g = self._gk.get(k)
        if g is None:
            fi = self._fi(src)
            name, is_dir = self.fs.fileName(src), fi.isDir()
            g = bucket(self.group_key, name, is_dir, 0 if is_dir else fi.size(), fi,
                       lambda: mime_comment(mime_name_for(name)))
            self._gk[k] = g
        return g

    def _source_changed(self, tl, br, *_):
        """QFileSystemModel reports updated files (a copy in progress, a rename …): forget just those, and rebuild
        the groups only when one of them really moved to another group."""
        n = br.row() - tl.row() + 1
        if not tl.isValid() or n > 300:
            self._forget_all()
            if self.grouped:
                self._groups_dirty()
            return
        fs, moved = self.fs, False
        for r in range(tl.row(), br.row() + 1):
            src = fs.index(r, 0, tl.parent())
            k = src.internalId()
            self._fis.pop(k, None)
            old = self._gk.pop(k, None)
            if self.grouped and old is not None and self._gkey(src) != old:
                moved = True
        if moved:
            self._groups_dirty()

    def _groups_dirty(self, *_):
        self._ginfo = None
        if self.grouped:
            self.groups_changed.emit()

    def _root(self) -> QModelIndex:
        """The folder being shown (the views' root index): its files are the children of this index."""
        return self.mapFromSource(self.fs.index(self.fs.rootPath()))

    def _group_rows(self) -> list:
        if self._ginfo is None:
            root = self._root()
            self._groot = QPersistentModelIndex(root)
            n = self.rowCount(root)
            titles = [self._gkey(self.mapToSource(self.index(r, 0, root))) for r in range(n)]
            info, start = [], 0
            for r in range(n + 1):
                if r == n or titles[r] != titles[start]:
                    size = r - start
                    info.extend((titles[start][1], i, size) for i in range(size))
                    start = r
            self._ginfo = info
        return self._ginfo

    def group_of(self, index):
        if not self.grouped:
            return None
        rows = self._group_rows()
        if index.parent() != QModelIndex(self._groot):             # only the files of the shown folder
            return None
        return rows[index.row()] if 0 <= index.row() < len(rows) else None

    def set_filter(self, text: str):
        self.filter_text = text.strip().lower()
        self.invalidateFilter()

    # --- icons --------------------------------------------------------------
    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        c = index.column()
        if role == Qt.ItemDataRole.DisplayRole and c != 2:
            return super().data(index, role)             # the common case: straight from the source, no Python work
        if role == GROUP_ROLE:
            return self.group_of(index)
        if c == 0 and role in (Qt.ItemDataRole.DecorationRole, IS_THUMB, PATH_ROLE):
            src = self.mapToSource(index)
            path = self.fs.filePath(src)
            if role == PATH_ROLE:
                return path
            if role == IS_THUMB:
                return path in self.thumbs and not self.fs.isDir(src)
            hidden = self.fs.fileName(src).startswith(".")
            if self.fs.isDir(src):
                ic = self.thumbs.get(path) if ThumbPolicy.enabled and ThumbPolicy.folders else None
                if ic is None:
                    if ThumbPolicy.enabled and ThumbPolicy.folders:
                        self._want_folder_thumb(path)
                    ic = dir_icon(path)
                return self._dim_icon(ic) if hidden else ic
            ic = self.thumbs.get(path)
            if ic is None:
                mime = mime_name_for(self.fs.fileName(src))
                self._want_thumb(path, mime, self.fs.size(src))
                ic = system_icon(mime, False)
            return self._dim_icon(ic) if hidden else ic
        if role == Qt.ItemDataRole.ForegroundRole and self.fs.fileName(self.mapToSource(index)).startswith("."):
            c = QColor(col("fg"))                    # hidden items: same text colour, but faded
            c.setAlphaF(HIDDEN_ALPHA)
            return QBrush(c)
        if c == 2 and role == Qt.ItemDataRole.DisplayRole:
            src = self.mapToSource(index)
            if self.fs.isDir(src):
                return "Folder"
            return mime_comment(mime_name_for(self.fs.fileName(src)))
        if c == 1 and role == Qt.ItemDataRole.TextAlignmentRole:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return super().data(index, role)

    def _dim_icon(self, icon: QIcon) -> QIcon:
        """Faded copy of an icon for hidden items (the selected look is left alone so a selection stays readable)."""
        if icon.isNull():
            return icon
        key = icon.cacheKey()
        dim = self._dim_cache.get(key)
        if dim is None:
            sizes = icon.availableSizes(QIcon.Mode.Normal)
            if not sizes:
                return icon
            big = max(sizes, key=lambda s: s.width() * s.height())
            dim = QIcon()
            dim.addPixmap(_faded(icon.pixmap(big, QIcon.Mode.Normal), HIDDEN_ALPHA), QIcon.Mode.Normal)
            dim.addPixmap(icon.pixmap(big, QIcon.Mode.Selected), QIcon.Mode.Selected)
            # LRU: drop the oldest entries instead of clearing the whole cache (avoids recompute spikes)
            self._dim_cache[key] = dim
            self._dim_cache.move_to_end(key)
            while len(self._dim_cache) > 3000:
                self._dim_cache.popitem(last=False)
        else:
            self._dim_cache.move_to_end(key)
        return dim

    def _nkey(self, name: str):
        """Collation key of a file name, cached: comparing two keys is far cheaper than collating two strings
        again and again while thousands of rows are sorted."""
        k = self._keys.get(name)
        if k is None:
            k = self.collator.sortKey(name)
            self._keys[name] = k
            # LRU: drop the oldest entries instead of clearing the whole cache (avoids recompute spikes)
            while len(self._keys) > 30000:
                self._keys.popitem(last=False)
        else:
            self._keys.move_to_end(name)
        return k

    def set_collation(self, numeric: bool, case_sensitive: bool):
        """Name ordering: file2 < file10 (numeric) and whether A and a differ."""
        self._keys.clear()
        self.collator.setNumericMode(numeric)
        self.collator.setCaseSensitivity(Qt.CaseSensitivity.CaseSensitive if case_sensitive
                                         else Qt.CaseSensitivity.CaseInsensitive)
        self.invalidate()

    def reset_thumbs(self):
        """Forget every thumbnail (the thumbnail settings changed)."""
        self.generation += 1
        self.thumbs.clear()
        self._thumb_bytes.clear()
        self._thumb_total = 0
        self._arrived.clear()
        self.pending.clear()
        self.failed.clear()
        self.layoutChanged.emit()

    def reset_thumb_queue(self):
        """Called on navigation: jobs still queued for the old folder become no-ops."""
        self.generation += 1
        self._arrived.clear()
        self.pending.clear()
        self.failed.clear()

    def _want_thumb(self, path, mime, size):
        kind = ("image" if mime.startswith("image/") else "video" if mime.startswith("video/")
                else "audio" if mime.startswith("audio/") else "pdf" if mime == "application/pdf" else None)
        if (not ThumbPolicy.enabled or ThumbPolicy.fast_scroll or not kind or path in self.pending or path in self.failed
                or (kind == "image" and size > ThumbPolicy.max_image_mb * 1024 * 1024)
                or (kind == "pdf" and size > 300 * 1024 * 1024)):
            return
        self.pending.add(path)
        gen = self.generation
        submit(ThumbJob(path, kind, self.signals, lambda: gen == self.generation))

    def _want_folder_thumb(self, path):
        if ThumbPolicy.fast_scroll or path in self.pending or path in self.failed:
            return
        self.pending.add(path)
        self.folder_jobs.add(path)
        gen = self.generation
        submit(ThumbJob(path, "folder", self.signals, lambda: gen == self.generation))

    def _store_thumb(self, path, pm: QPixmap):
        ic = QIcon()
        ic.addPixmap(pm, QIcon.Mode.Normal)
        ic.addPixmap(pm, QIcon.Mode.Selected)
        nb = pm.width() * pm.height() * 4
        self._thumb_total += nb - self._thumb_bytes.get(path, 0)
        self._thumb_bytes[path] = nb
        # LRU: most-recently stored stays, the oldest go first - by MEMORY (a thumbnail is 10 - 150 KB), so the cache
        # holds as many as fit in the budget instead of a fixed count
        self.thumbs[path] = ic
        self.thumbs.move_to_end(path)
        while len(self.thumbs) > 1 and (self._thumb_total > self.MAX_THUMB_BYTES or len(self.thumbs) > self.MAX_THUMBS):
            old, _ = self.thumbs.popitem(last=False)
            self._thumb_total -= self._thumb_bytes.pop(old, 0)

    def _thumb_skipped(self, path):
        self.pending.discard(path)
        self.folder_jobs.discard(path)

    def _thumb_arrived(self, path, img: QImage):
        """A thumbnail is ready.  Turning it into a pixmap and repainting costs 1-2 ms each, so a burst of them used to
        block the window for a moment: they are shown a few per slice, and not at all while the view is scrolling."""
        self._arrived.append((path, img))
        if not self._drain.isActive():
            self._drain.start(0)

    def _drain_thumbs(self):
        if ThumbPolicy.fast_scroll:                          # keep them (already decoded); show them when it slows down
            self._drain.start(60)
            return
        moving = ThumbPolicy.moving
        t0 = time.perf_counter()
        while self._arrived:
            path, img = self._arrived.popleft()
            self._thumb_done(path, img)
            if moving or time.perf_counter() - t0 > 0.004:   # moving: one per slice, so a frame never gets 4 ms longer
                break
        if self._arrived:
            self._drain.start(10 if moving else 0)
        else:
            housekeeping.touch()

    def _thumb_done(self, path, img: QImage):
        self.pending.discard(path)
        if img.isNull():
            self.failed.add(path)
            self.folder_jobs.discard(path)
            return
        if path in self.folder_jobs:
            self.folder_jobs.discard(path)
            base = dir_icon(path).pixmap(QSize(ThumbJob.SIZE, ThumbJob.SIZE))
            self._store_thumb(path, compose_folder(base, img))
        else:
            self._store_thumb(path, QPixmap.fromImage(img))
        try:
            idx = self.mapFromSource(self.fs.index(path))
            if idx.isValid():
                self.dataChanged.emit(idx, idx)
        except RuntimeError:                      # the pane (and its model) was closed while the picture was being made
            pass


class FileProxy(ProxyBase):
    """The proxy for QFileSystemModel: filters and compares rows in Python."""

    def filterAcceptsRow(self, row, parent):
        if not self.filter_text:
            return True
        idx = self.fs.index(row, 0, parent)
        return self.filter_text in self.fs.fileName(idx).lower()

    def lessThan(self, l, r):
        fs = self.fs
        if self.grouped:
            gl, gr = self._gkey(l), self._gkey(r)
            if gl != gr:                                   # groups stay together (the view flips it for Descending)
                return gl < gr
        ld, rd = self._fi(l).isDir(), self._fi(r).isDir()
        asc = self.sortOrder() == Qt.SortOrder.AscendingOrder
        if self.folders_first and ld != rd:
            return ld if asc else rd
        k = self.sort_key
        ln, rn = fs.fileName(l), fs.fileName(r)
        if self.hidden_last:
            lh, rh = ln.startswith("."), rn.startswith(".")
            if lh != rh:                                   # hidden entries stay at the end in both directions
                return (not lh) if asc else (not rh)
        by_name = self._nkey(ln).compare(self._nkey(rn)) < 0
        if k == "name":
            return by_name
        if k == "size":
            a, b = (0 if ld else self._fi(l).size()), (0 if rd else self._fi(r).size())
        elif k == "type":
            a = ln.rpartition(".")[2].lower() if "." in ln else ""
            b = rn.rpartition(".")[2].lower() if "." in rn else ""
        elif k == "permissions":
            a, b = int(self._fi(l).permissions().value), int(self._fi(r).permissions().value)
        elif k == "owner":
            a, b = self._fi(l).owner().lower(), self._fi(r).owner().lower()
        elif k == "group":
            a, b = self._fi(l).group().lower(), self._fi(r).group().lower()
        elif k == "modified":
            a = self._fi(l).lastModified().toMSecsSinceEpoch()
            b = self._fi(r).lastModified().toMSecsSinceEpoch()
        else:  # created
            def born(i):
                t = i.birthTime()
                return (t if t.isValid() else i.lastModified()).toMSecsSinceEpoch()
            a, b = born(self._fi(l)), born(self._fi(r))
        if a == b:
            return by_name
        return a < b
