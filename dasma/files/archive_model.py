"""The rows shown while browsing inside an archive (4.3.0).

Contains: ArchiveModel (the entries of one inner folder; icons by type,
image thumbnails read out of the archive in the background, drag-out),
ArchiveProxy (the same sorting / hidden rules as a real folder).
Rows carry their virtual path ("/…/file.zip/inner/name") in PATH_ROLE, so
selection, context menus and Quick Look see one consistent kind of path.
Nothing here is editable or a drop target: an archive is read-only.
Send this file for: how archive entries look / sort / drag.
"""
from __future__ import annotations

import json

from PyQt6.QtCore import (
    QAbstractTableModel, QCollator, QDateTime, QLocale, QMimeData, QModelIndex,
    QObject, QRunnable, QSortFilterProxyModel, QThreadPool, QUrl, Qt, pyqtSignal,
)
from PyQt6.QtGui import QBrush, QColor, QIcon, QImage, QPixmap

from dasma.core import archives
from dasma.core.formatting import human_size
from dasma.files.fileicons import dir_icon, system_icon
from dasma.files.filetypes import mime_comment, mime_name_for
from dasma.files.roles import GROUP_ROLE, IS_THUMB, PATH_ROLE
from dasma.files.thumbnails import ThumbPolicy
from dasma.style.theme import col, theme

ARCHIVE_MIME = "application/x-dasma-archive-entries"
_DRAG_EXTRACT_MAX = 32 << 20        # drag-out pre-extracts at most this much (zip-family only)


def archive_mime_paths(md) -> list[str]:
    """Virtual paths carried by ARCHIVE_MIME in a drag/clipboard mime, or [].
    Drop targets use this so archive entries can be dropped inside Dasma
    even when no real-file uri-list is offered to other programs."""
    if md is None or not md.hasFormat(ARCHIVE_MIME):
        return []
    try:
        pairs = json.loads(bytes(md.data(ARCHIVE_MIME)).decode())
        return [archives.virtual_path(str(a), str(i)) for a, i in pairs if a]
    except (ValueError, TypeError):
        return []


class _ThumbSignals(QObject):
    done = pyqtSignal(str, QImage)


class _ThumbJob(QRunnable):
    def __init__(self, archive: str, inner: str, vpath: str, gen: int, sig: _ThumbSignals, model):
        super().__init__()
        self.archive, self.inner, self.vpath, self.gen, self.sig, self.model = \
            archive, inner, vpath, gen, sig, model

    def run(self):
        img = QImage()
        try:
            data = archives.read_entry_bytes(self.archive, self.inner, archives.THUMB_MAX_BYTES)
            img = QImage.fromData(data)
            if not img.isNull() and max(img.width(), img.height()) > 256:
                img = img.scaled(256, 256, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        except Exception:  # noqa: BLE001 - a thumbnail is a nicety
            img = QImage()
        if self.gen == self.model.generation:
            self.sig.done.emit(self.vpath, img)


class ArchiveModel(QAbstractTableModel):
    HEAD = ("Name", "Size", "Type", "Modified")

    def __init__(self):
        super().__init__()
        self.archive = ""
        self.inner = ""
        self.rows: list = []                # list[archives.Entry]
        self.pos: dict[str, int] = {}
        self.thumbs: dict[str, QIcon] = {}
        self.pending: set[str] = set()
        self.failed: set[str] = set()
        self.generation = 0
        self.tsig = _ThumbSignals()
        self.tsig.done.connect(self._thumb_done)

    def set_rows(self, archive: str, inner: str, rows: list):
        self.beginResetModel()
        self.archive, self.inner, self.rows = archive, inner, list(rows)
        self.pos = {archives.virtual_path(archive, e.path): i for i, e in enumerate(self.rows)}
        self.pending.clear()
        self.failed.clear()
        self.generation += 1
        self.endResetModel()

    def clear(self):
        self.set_rows("", "", [])

    def reset_thumbs(self):
        self.generation += 1
        self.thumbs.clear()
        self.pending.clear()
        self.failed.clear()
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, 0))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.HEAD)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEAD[section]
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        # read-only: draggable out, never editable, never a drop target
        return (Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsDragEnabled)

    def mimeTypes(self):
        return ["text/uri-list", ARCHIVE_MIME]

    def mimeData(self, indexes):
        entries, seen = [], set()
        for i in indexes:
            if i.isValid() and i.column() == 0 and i.row() not in seen and i.row() < len(self.rows):
                seen.add(i.row())
                entries.append(self.rows[i.row()])
        md = QMimeData()
        md.setData(ARCHIVE_MIME, json.dumps(
            [[self.archive, e.path] for e in entries]).encode())
        # Dragging to another program needs real files: pre-extract small
        # zip-family entries to the cache (fast, random access) — folders
        # too, recursively, so one folder in the selection no longer
        # poisons the whole batch (4.8 BUG-8).  When pre-extraction is not
        # possible (tar, >32 MB, encrypted/unsafe) we offer NO uri-list at
        # all rather than bogus virtual paths other programs cannot open;
        # Dasma's own drop targets read ARCHIVE_MIME and extract properly.
        urls = self._drag_urls(entries)
        if urls:
            md.setUrls(urls)
        return md

    def _drag_urls(self, entries) -> list:
        info = archives.cached_info(self.archive)
        if info is None or info.engine not in ("zip", "single") or not entries:
            return []
        # expand folders: total size + safety of everything underneath
        total = 0
        for e in entries:
            group = [e] + [x for x in info.entries
                           if x.path.startswith(e.path + "/")] if e.is_dir else [e]
            for x in group:
                if x.unsafe or x.encrypted or x.kind == "other":
                    return []
                if not x.is_dir:
                    if x.size < 0:
                        return []
                    total += x.size
                    if total > _DRAG_EXTRACT_MAX:
                        return []
        try:
            import os
            import shutil
            import time
            root = archives.cache_root() / "drag"
            root.mkdir(parents=True, exist_ok=True)
            # prune stale drag extractions (keep the newest few: a target
            # app may still be reading the last drop)
            old = sorted((d for d in root.iterdir() if d.is_dir()),
                         key=lambda d: d.stat().st_mtime)
            for d in old[:-4]:
                shutil.rmtree(d, ignore_errors=True)
            dest = root / f"{os.getpid()}-{int(time.time() * 1000)}"
            made = archives.extract_entries(
                self.archive, [e.path for e in entries], str(dest),
                max_total=_DRAG_EXTRACT_MAX)
            if len(made) != len(entries) or not all(
                    os.path.lexists(str(p)) for p in made):
                return []
            return [QUrl.fromLocalFile(str(p)) for p in made]
        except Exception:  # noqa: BLE001 - clean refusal: ARCHIVE_MIME only
            return []

    def supportedDragActions(self):
        return Qt.DropAction.CopyAction

    def _vpath(self, e) -> str:
        return archives.virtual_path(self.archive, e.path)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        e = self.rows[index.row()]
        c = index.column()
        if role == PATH_ROLE:
            return self._vpath(e)
        if role == GROUP_ROLE:
            return None
        if c == 0 and role == Qt.ItemDataRole.DecorationRole:
            if e.is_dir:
                return dir_icon("")
            vpath = self._vpath(e)
            ic = self.thumbs.get(vpath)
            if ic is not None:
                return ic
            mime = mime_name_for(e.name)
            self._want_thumb(e, mime, vpath)
            return system_icon(mime, False)
        if c == 0 and role == IS_THUMB:
            return self._vpath(e) in self.thumbs
        if role == Qt.ItemDataRole.ForegroundRole and e.name.startswith("."):
            from dasma.files import model as files_model
            colour = QColor(col("fg"))
            colour.setAlphaF(files_model.HIDDEN_ALPHA)
            return QBrush(colour)
        if role == Qt.ItemDataRole.TextAlignmentRole and c == 1:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.DisplayRole:
            if c == 0:
                return e.name
            if c == 1:
                if e.is_dir:
                    return ""
                return human_size(e.size) if e.size >= 0 else "—"
            if c == 2:
                if e.is_dir:
                    return "Folder"
                if e.kind == "symlink":
                    return "Link"
                return mime_comment(mime_name_for(e.name))
            if c == 3:
                if not e.mtime:
                    return ""
                return QLocale().toString(QDateTime.fromSecsSinceEpoch(int(e.mtime)),
                                          QLocale.FormatType.ShortFormat)
        return None

    # image thumbnails, read out of the archive off the UI thread
    def _want_thumb(self, e, mime: str, vpath: str):
        if (not ThumbPolicy.enabled or ThumbPolicy.fast_scroll
                or not mime.startswith("image/") or e.unsafe or e.encrypted
                or e.kind not in ("file", "hardlink")
                or e.size < 0 or e.size > min(ThumbPolicy.max_image_mb << 20,
                                               archives.THUMB_MAX_BYTES)
                or vpath in self.pending or vpath in self.failed or len(self.pending) > 40):
            return
        self.pending.add(vpath)
        QThreadPool.globalInstance().start(
            _ThumbJob(self.archive, e.path, vpath, self.generation, self.tsig, self))

    def _thumb_done(self, vpath: str, img: QImage):
        self.pending.discard(vpath)
        if img.isNull():
            self.failed.add(vpath)
            return
        pm = QPixmap.fromImage(img)
        ic = QIcon()
        ic.addPixmap(pm, QIcon.Mode.Normal)
        ic.addPixmap(pm, QIcon.Mode.Selected)
        self.thumbs[vpath] = ic
        if len(self.thumbs) > 800:
            for k in list(self.thumbs)[:200]:
                del self.thumbs[k]
        r = self.pos.get(vpath)
        if r is not None:
            i = self.index(r, 0)
            self.dataChanged.emit(i, i)


class ArchiveProxy(QSortFilterProxyModel):
    """Sorting + hidden-file rules for archive rows, mirroring FileProxy."""

    def __init__(self):
        super().__init__()
        self.src = ArchiveModel()
        self.setSourceModel(self.src)
        self.sort_key, self.ascending, self.folders_first = "name", True, True
        self.hidden_last = False
        self.grouped = False
        self.show_hidden = False
        self.filter_text = ""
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
        self.sort(0, Qt.SortOrder.AscendingOrder if self.ascending
                  else Qt.SortOrder.DescendingOrder)

    def set_collation(self, numeric: bool, case_sensitive: bool):
        self.collator.setNumericMode(numeric)
        self.collator.setCaseSensitivity(Qt.CaseSensitivity.CaseSensitive if case_sensitive
                                         else Qt.CaseSensitivity.CaseInsensitive)
        self.invalidate()

    def set_show_hidden(self, on: bool):
        if bool(on) != self.show_hidden:
            self.show_hidden = bool(on)
            self.invalidateFilter()

    def set_filter(self, text: str):
        self.filter_text = text.strip().lower()
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        e = self.src.rows[row]
        if e.name.startswith(".") and not self.show_hidden:
            return False
        return not self.filter_text or self.filter_text in e.name.lower()

    def lessThan(self, l, r):
        a, b = self.src.rows[l.row()], self.src.rows[r.row()]
        asc = self.sortOrder() == Qt.SortOrder.AscendingOrder
        if self.folders_first and a.is_dir != b.is_dir:
            return a.is_dir if asc else b.is_dir
        if self.hidden_last:
            ha, hb = a.name.startswith("."), b.name.startswith(".")
            if ha != hb:
                return (not ha) if asc else (not hb)
        by_name = self.collator.compare(a.name, b.name) < 0
        k = self.sort_key
        if k == "name":
            return by_name
        if k == "size":
            x, y = (0 if a.is_dir else max(a.size, 0)), (0 if b.is_dir else max(b.size, 0))
        elif k == "type":
            x = a.name.rpartition(".")[2].lower() if "." in a.name else ""
            y = b.name.rpartition(".")[2].lower() if "." in b.name else ""
        elif k in ("modified", "created"):
            x, y = a.mtime, b.mtime
        elif k == "permissions":
            x, y = a.mode, b.mode
        else:                                   # owner / group: not stored per entry
            return by_name
        return by_name if x == y else x < y
