"""The result list of a search.

Contains: SearchModel (rows added in batches), SearchProxy (sorting of results).
Send this file for: the columns / sorting of search results.
"""
from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import (
    QAbstractTableModel, QCollator, QDateTime, QLocale, QMimeData, QModelIndex, QSortFilterProxyModel,
    QUrl, Qt,
)
from PyQt6.QtGui import QIcon, QImage, QPixmap

from dasma.files.fileicons import dir_icon, system_icon
from dasma.files.filetypes import mime_comment, mime_name_for
from dasma.files.roles import IS_THUMB, PATH_ROLE
from dasma.files.thumbnails import ThumbJob, ThumbPolicy, ThumbSignals, submit
from dasma.core import archives
from dasma.core.formatting import human_size
from dasma.style.theme import theme


class SearchModel(QAbstractTableModel):
    """Flat list of hits: (path, name, is_dir, size, mtime, rank)."""
    HEAD = ("Name", "Size", "Type", "Modified", "Location")

    def __init__(self):
        super().__init__()
        self.rows: list[tuple] = []
        self.pos: dict[str, int] = {}
        self.thumbs: dict[str, QIcon] = {}
        self.pending: set[str] = set()
        self.failed: set[str] = set()
        self.generation = 0
        self.tsig = ThumbSignals()
        self.tsig.done.connect(self._thumb_done)
        self.tsig.skipped.connect(lambda path: self.pending.discard(path))
        self.home = str(Path.home())

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.HEAD)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEAD[section]
        return None

    def reset_thumbs(self):
        self.generation += 1
        self.thumbs.clear()
        self.pending.clear()
        self.failed.clear()
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, 0))

    # drag results out of the list (to the other pane, the sidebar or another program)
    def flags(self, index):
        f = super().flags(index)
        return f | Qt.ItemFlag.ItemIsDragEnabled if index.isValid() else f

    def mimeTypes(self):
        return ["text/uri-list"]

    def mimeData(self, indexes):
        paths, seen = [], set()
        for i in indexes:
            if i.isValid() and i.row() not in seen:
                seen.add(i.row())
                paths.append(self.rows[i.row()][0])
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(p) for p in paths])
        return md

    def clear(self):
        self.beginResetModel()
        self.rows, self.pos = [], {}
        self.pending.clear()
        self.failed.clear()
        self.generation += 1
        self.endResetModel()

    def add_batch(self, items: list):
        n = len(self.rows)
        self.beginInsertRows(QModelIndex(), n, n + len(items) - 1)
        for i, it in enumerate(items):
            self.pos[it[0]] = n + i
        self.rows.extend(items)
        self.endInsertRows()

    def remove_paths(self, paths):
        gone = set(paths)
        self.beginResetModel()
        self.rows = [r for r in self.rows if r[0] not in gone]
        self.pos = {r[0]: i for i, r in enumerate(self.rows)}
        self.endResetModel()

    def _location(self, path: str) -> str:
        split = archives.split_virtual(path)
        if split is not None and split[1]:
            parent = split[1].rpartition("/")[0]
            return os.path.basename(split[0]) + ("/" + parent if parent else "")
        d = os.path.dirname(path)
        if d == self.home or d.startswith(self.home + os.sep):
            return "~" + d[len(self.home):]
        return d

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        path, name, isdir, size, mtime, _rank = self.rows[index.row()]
        c = index.column()
        if role == PATH_ROLE:
            return path
        if c == 0 and role == Qt.ItemDataRole.DecorationRole:
            if isdir:
                return dir_icon(path)
            ic = self.thumbs.get(path)
            if ic is not None:
                return ic
            mime = mime_name_for(name)
            self._want_thumb(path, mime, size)
            return system_icon(mime, False)
        if c == 0 and role == IS_THUMB:
            return path in self.thumbs
        if role == Qt.ItemDataRole.TextAlignmentRole and c == 1:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.DisplayRole:
            if c == 0:
                return name
            if c == 1:
                return "" if isdir else human_size(size)
            if c == 2:
                return "Folder" if isdir else mime_comment(mime_name_for(name))
            if c == 3:
                return QLocale().toString(QDateTime.fromSecsSinceEpoch(int(mtime)),
                                          QLocale.FormatType.ShortFormat)
            if c == 4:
                return self._location(path)
        return None

    # thumbnails (same policy as FileProxy)
    def _want_thumb(self, path, mime, size):
        split = archives.split_virtual(path)
        if split is not None and split[1]:
            # a result inside an archive: read the image out of the archive
            if (not ThumbPolicy.enabled or ThumbPolicy.fast_scroll
                    or not mime.startswith("image/")
                    or size > min(ThumbPolicy.max_image_mb << 20, archives.THUMB_MAX_BYTES)
                    or path in self.pending or path in self.failed or len(self.pending) > 40):
                return
            from PyQt6.QtCore import QThreadPool
            from dasma.files.archive_model import _ThumbJob
            self.pending.add(path)
            QThreadPool.globalInstance().start(
                _ThumbJob(split[0], split[1], path, self.generation, self.tsig, self))
            return
        kind = ("image" if mime.startswith("image/") else "video" if mime.startswith("video/")
                else "audio" if mime.startswith("audio/") else "pdf" if mime == "application/pdf" else None)
        if (not ThumbPolicy.enabled or ThumbPolicy.fast_scroll or not kind or path in self.pending or path in self.failed
                or (kind == "image" and size > ThumbPolicy.max_image_mb * 1024 * 1024)
                or (kind == "pdf" and size > 300 * 1024 * 1024)
                or len(self.pending) > 40):
            return
        self.pending.add(path)
        gen = self.generation
        submit(ThumbJob(path, kind, self.tsig, lambda: gen == self.generation))

    def _store_thumb(self, path, pm: QPixmap):
        ic = QIcon()
        ic.addPixmap(pm, QIcon.Mode.Normal)
        ic.addPixmap(pm, QIcon.Mode.Selected)
        self.thumbs[path] = ic
        if len(self.thumbs) > 800:
            for k in list(self.thumbs)[:200]:
                del self.thumbs[k]

    def _thumb_done(self, path, img: QImage):
        self.pending.discard(path)
        if img.isNull():
            self.failed.add(path)
            return
        self._store_thumb(path, QPixmap.fromImage(img))
        r = self.pos.get(path)
        if r is not None:
            i = self.index(r, 0)
            self.dataChanged.emit(i, i)


class SearchProxy(QSortFilterProxyModel):
    """Best match first by default; every other sort key works too."""

    def __init__(self):
        super().__init__()
        self.src = SearchModel()
        self.setSourceModel(self.src)
        self.sort_key, self.ascending, self.folders_first = "relevance", True, True
        self.hidden_last = False
        self.collator = QCollator()
        self.collator.setNumericMode(True)
        self.collator.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.setDynamicSortFilter(True)
        theme.changed.connect(lambda: self.layoutChanged.emit())
        self.sort(0, Qt.SortOrder.AscendingOrder)

    def apply_sort(self, key=None, ascending=None, folders_first=None, hidden_last=None):
        if hidden_last is not None:
            self.hidden_last = hidden_last
        if key is not None:
            self.sort_key = key
        if ascending is not None:
            self.ascending = ascending
        if folders_first is not None:
            self.folders_first = folders_first
        self.invalidate()
        asc = self.ascending or self.sort_key == "relevance"
        self.sort(0, Qt.SortOrder.AscendingOrder if asc else Qt.SortOrder.DescendingOrder)

    def set_collation(self, numeric: bool, case_sensitive: bool):
        self.collator.setNumericMode(numeric)
        self.collator.setCaseSensitivity(Qt.CaseSensitivity.CaseSensitive if case_sensitive
                                         else Qt.CaseSensitivity.CaseInsensitive)
        self.invalidate()

    def reset_sort(self):
        self.apply_sort("relevance", True)

    def lessThan(self, l, r):
        a, b = self.src.rows[l.row()], self.src.rows[r.row()]
        k = self.sort_key
        if k == "relevance":
            if a[5] != b[5]:
                return a[5] < b[5]
            da, db = a[0].count("/"), b[0].count("/")
            if da != db:
                return da < db
            return self.collator.compare(a[0], b[0]) < 0
        asc = self.sortOrder() == Qt.SortOrder.AscendingOrder
        if self.folders_first and a[2] != b[2]:
            return a[2] if asc else b[2]
        if self.hidden_last:
            ha, hb = a[1].startswith("."), b[1].startswith(".")
            if ha != hb:
                return (not ha) if asc else (not hb)
        by_name = self.collator.compare(a[1], b[1]) < 0
        if k in ("name", "permissions", "owner", "group"):
            return by_name
        if k == "size":
            x, y = (0 if a[2] else a[3]), (0 if b[2] else b[3])
        elif k == "type":
            x = a[1].rpartition(".")[2].lower() if "." in a[1] else ""
            y = b[1].rpartition(".")[2].lower() if "." in b[1] else ""
        elif k == "location":
            x, y = os.path.dirname(a[0]).lower(), os.path.dirname(b[0]).lower()
        else:                                   # modified / created
            x, y = a[4], b[4]
        if x == y:
            return by_name
        return x < y
