"""One browsing pane — everything that belongs to a single folder view.

Contains: BrowserPane: its own model + views, location bar, back / forward / up, history, path
suggestions, search mode, rename-on-create, selection signals. Split view simply shows two of these.
Send this file for: navigation, location bar, search behaviour, how a pane is laid out.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import (
    QDir, QEvent, QItemSelection, QItemSelectionModel, QModelIndex, QObject,
    QRunnable, QSize, QThreadPool, QTimer, Qt, pyqtSignal,
)
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QStackedWidget,
    QVBoxLayout, QWidget,
)

from dasma.browse import search_engine
from dasma.browse.search_engine import Cancel, SearchJob, SearchSignals, all_roots
from dasma.browse.search_model import SearchProxy
from dasma.browse.search_popup import SearchPopup
from dasma.browse.suggest import SuggestBox, path_suggestions
from dasma.core import archives, prefetch, profile
from dasma.core.formatting import human_size
from dasma.files.archive_model import ArchiveProxy
from dasma.core.fileops import trash_dir
from dasma.files.delegates import ICON_BOX
from dasma.files.helpermodel import HelperFs, HelperProxy
from dasma.files.thumbnails import set_mem_px
from dasma.files.roles import PATH_ROLE
from dasma.files.views import FileListView, FileTreeView
from dasma.style.icons import mat
from dasma.style.theme import col, theme
from dasma.core.opener import open_path
from dasma.widgets.buttons import TextButton
from dasma.widgets.crumbs import CrumbBar
from dasma.widgets.expressive_widgets import Chip
from dasma.widgets.searchbar import SearchBar

if TYPE_CHECKING:  # only for readers / IDEs — never runs, so it cannot create import cycles
    from dasma.ui.window import FileManager


class _ArchiveListSignals(QObject):
    done = pyqtSignal(int, object, object)      # generation, ArchiveInfo|None, ArchiveError|None


class _ArchiveListJob(QRunnable):
    """Read an archive's entry list off the UI thread (a big .tar.gz scans
    the whole stream; a 10k-entry zip must not freeze the window)."""

    def __init__(self, gen: int, archive: str, sig: _ArchiveListSignals):
        super().__init__()
        self.gen, self.archive, self.sig = gen, archive, sig

    def run(self):
        try:
            self.sig.done.emit(self.gen, archives.list_archive(self.archive), None)
        except archives.ArchiveError as e:
            self.sig.done.emit(self.gen, None, e)
        except Exception as e:  # noqa: BLE001 - never leave the pane waiting
            self.sig.done.emit(self.gen, None, archives.ArchiveError(str(e)))


class BrowserPane(QWidget):
    """One independent browsing pane: location bar, file views, history and search.

    The window holds one pane, or two side by side (split view)."""

    def __init__(self, win: "FileManager"):
        super().__init__()
        self.win = win
        self.cwd = ""
        self.history: list[str] = []
        self.hidx = -1
        self.pending_edit: str | None = None
        self.mode = win.mode
        self.search_mode = False
        self.address_mode = False      # 3.4.0: typing an address (Chrome-style completion), NOT search
        self._addr_typed = ""          # exactly what he typed (guess preview restores this)
        self.search_scope = "here"
        self.sproxy: SearchProxy | None = None
        self._search_popup = None
        self._search_cancel: Cancel | None = None
        self._search_gen = 0
        self._pre_search_mode = self.mode
        self.suggest: SuggestBox | None = None
        self._last_edit = ""
        # archive-as-folder (4.3.0): cwd is a virtual path inside the archive
        self.archive_path = ""          # real archive file, "" when in a real folder
        self.archive_inner = ""         # inner folder being shown ("" = archive root)
        self.archive_info = None        # archives.ArchiveInfo once listed
        self.archive_error = None       # archives.ArchiveError when it cannot be read
        self.archive_loading = False
        self._archive_gen = 0
        self._archive_sig = _ArchiveListSignals()
        self._archive_sig.done.connect(self._archive_listed)

        # ── model ──
        self.fs, self.proxy = self._make_model(win)
        s = win.settings
        self.proxy.apply_sort(s.value("sort_key", "name"),
                              s.value("sort_asc", "true") == "true",
                              s.value("folders_first", "true") == "true",
                              s.value("hidden_last", "false") == "true")
        self.aproxy = ArchiveProxy()
        self.aproxy.apply_sort(s.value("sort_key", "name"),
                               s.value("sort_asc", "true") == "true",
                               s.value("folders_first", "true") == "true",
                               s.value("hidden_last", "false") == "true")
        self.aproxy.set_show_hidden(win.show_hidden)
        self.aproxy.rowsInserted.connect(lambda *_: self._update_empty())
        self.aproxy.modelReset.connect(lambda *_: self._update_empty())
        self.aproxy.layoutChanged.connect(lambda *_: self._update_empty())
        self._apply_filter()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        # ── location row: our own friendly search/address pill ──
        self.row = QHBoxLayout()
        self.row.setSpacing(8)
        self.bar = SearchBar()
        self.grp_left = self.bar
        self.b_back, self.b_fwd, self.b_up = self.bar.b_back, self.bar.b_fwd, self.bar.b_up
        self.path = self.bar.field
        self.b_search = self.bar.b_search
        self.setMinimumSize(240, 130)
        self.path.returnPressed.connect(self._path_entered)
        self.path.textChanged.connect(self._path_changed)
        # textChanged, not textEdited: programmatic setText (inline
        # completion, QA, paste helpers) must re-filter too (D25);
        # _inline_completing guards our own completion writes
        self.path.textChanged.connect(self._on_path_edited)
        self.path.installEventFilter(self)
        self.crumbs = CrumbBar(self.path)
        self.crumbs.open_path.connect(self._crumb_open)
        self.crumbs.edit_requested.connect(self.edit_address)  # click empty space = type the address continuation
        self.row.addWidget(self.bar, 1)
        lay.addLayout(self.row)
        self.b_back.clicked.connect(self.go_back)
        self.b_fwd.clicked.connect(self.go_forward)
        self.b_up.clicked.connect(self.go_up)
        self.b_search.clicked.connect(self._search_clicked)
        self.bar.clear_requested.connect(lambda: self._search_timer.start() if self.search_mode else None)
        for b, tip in ((self.b_back, "Back"), (self.b_fwd, "Forward"), (self.b_up, "Up"),
                       (self.b_search, "Search (Ctrl+F)")):
            b.setAccessibleName(tip)

        # search filter chips (only in search mode): type / date / scope tokens
        self.search_row = QWidget()
        sr = QHBoxLayout(self.search_row)
        sr.setContentsMargins(12, 2, 6, 2)
        sr.setSpacing(8)
        self.scope_chip = Chip("Everywhere", "drive")
        self.scope_chip.setAccessibleName("Search everywhere instead of this folder")
        self.scope_chip.toggled.connect(self._scope_toggled)
        sr.addWidget(self.scope_chip)
        self.filter_chips = {}
        for label, token in (("Videos", "type:video"), ("Pictures", "type:image"),
                             ("Audio", "type:audio"), ("PDFs", "type:pdf"),
                             ("Folders", "type:folder"), ("This week", "date:week"),
                             ("Large", "size:>100mb")):
            chip = Chip(label)
            chip.setAccessibleName(f"Filter: {token}")
            chip.toggled.connect(lambda on, t=token: self._filter_toggled(t, on))
            self.filter_chips[token] = chip
            sr.addWidget(chip)
        self.search_layout = sr
        self.recent_chips = []
        self._recent_shown = None
        sr.addStretch(1)
        self.search_row.hide()
        lay.addWidget(self.search_row)

        # archive banner (4.3.0): read-only indication + Extract, compact pill
        self.archive_banner = QFrame()
        self.archive_banner.setObjectName("archiveBanner")
        bl = QHBoxLayout(self.archive_banner)
        bl.setContentsMargins(14, 3, 6, 3)
        bl.setSpacing(10)
        self.archive_icon = QLabel()
        self.archive_icon.setFixedSize(20, 20)
        bl.addWidget(self.archive_icon)
        self.archive_label = QLabel("")
        bl.addWidget(self.archive_label)
        self.archive_detail = QLabel("")
        self.archive_detail.setMinimumWidth(0)
        from PyQt6.QtWidgets import QSizePolicy as _QSP
        self.archive_detail.setSizePolicy(_QSP.Policy.Ignored, _QSP.Policy.Preferred)
        bl.addWidget(self.archive_detail, 1)
        self.archive_extract_btn = TextButton("download", "Extract", 32)
        self.archive_extract_btn.clicked.connect(
            lambda: self.win.extract_archive_here(self.archive_path))
        bl.addWidget(self.archive_extract_btn)
        self.archive_open_btn = TextButton("open", "Open with…", 32)
        self.archive_open_btn.clicked.connect(
            lambda: self.win.open_archive_default(self.archive_path))
        self.archive_open_btn.hide()
        bl.addWidget(self.archive_open_btn)
        self.archive_banner.setFixedHeight(38)
        self.archive_banner.hide()
        lay.addWidget(self.archive_banner)

        # trash banner (D7): Trash is a place with actions, not a raw folder
        self.trash_banner = QFrame()
        self.trash_banner.setObjectName("archiveBanner")
        tl = QHBoxLayout(self.trash_banner)
        tl.setContentsMargins(14, 3, 6, 3)
        tl.setSpacing(10)
        self.trash_icon = QLabel()
        self.trash_icon.setFixedSize(20, 20)
        tl.addWidget(self.trash_icon)
        self.trash_label = QLabel("Trash")
        tl.addWidget(self.trash_label)
        self.trash_detail = QLabel("Deleted items")
        tl.addWidget(self.trash_detail, 1)
        self.trash_restore_btn = TextButton("restore", "Restore all", 32)
        self.trash_restore_btn.clicked.connect(lambda: self.win.restore_all_trash())
        tl.addWidget(self.trash_restore_btn)
        self.trash_empty_btn = TextButton("delete_forever", "Empty Trash", 32)
        self.trash_empty_btn.clicked.connect(lambda: self.win.empty_trash())
        tl.addWidget(self.trash_empty_btn)
        self.trash_banner.setFixedHeight(38)
        self.trash_banner.hide()
        lay.addWidget(self.trash_banner)
        theme.changed.connect(self._style_archive_banner)
        self._style_archive_banner()

        # ── views ──
        self.list = FileListView()
        self.tree = FileTreeView()
        self.list.setModel(self.proxy)
        self.tree.setModel(self.proxy)
        self._watch_model(self.proxy)
        self.tree.setSelectionModel(self.list.selectionModel())
        self.stack = QStackedWidget()
        self.stack.addWidget(self.list)
        self.stack.addWidget(self.tree)
        lay.addWidget(self.stack, 1)
        # empty state: a quiet centred note over the (empty) view; clicks pass through
        self.empty = QWidget(self)
        self.empty.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        ev = QVBoxLayout(self.empty)
        ev.setContentsMargins(24, 24, 24, 24)
        ev.setSpacing(6)
        ev.addStretch(1)
        self.empty_icon = QLabel()
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ev.addWidget(self.empty_icon)
        self.empty_title = QLabel("This folder is empty")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ev.addWidget(self.empty_title)
        self.empty_hint = QLabel("Drop files here, or right-click to create something new")
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint.setWordWrap(True)
        ev.addWidget(self.empty_hint)
        ev.addStretch(1)
        self.empty.hide()
        theme.changed.connect(self._style_empty)
        self._style_empty()
        # a folder the pointer rests on for a moment is read in the background first (core/prefetch.py)
        self._warm_path = ""
        self._warm_timer = QTimer(self, singleShot=True, interval=150)
        self._warm_timer.timeout.connect(self._warm_now)
        for v in (self.list, self.tree):
            v.entered.connect(self._hover_item)
            v.viewportEntered.connect(self._warm_timer.stop)
        self.fs.directoryLoaded.connect(profile.open_finished)
        self.status = QLabel("")
        self.status.setObjectName("status")
        self.status.hide()
        lay.addWidget(self.status)

        hd = self.tree.header()
        for i in range(4):
            hd.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
        hd.sectionClicked.connect(self._header_clicked)
        self._fit_details_columns()

        for v in (self.list, self.tree):
            v.activated.connect(self._activated)
            v.middle_clicked.connect(self._middle_clicked)
            v.customContextMenuRequested.connect(lambda pos, v=v: self.win.show_context_menu(self, v, pos))
            v.zoom_requested.connect(self.win.zoom_icons)
            v.dropped.connect(self._on_drop)
            v.rename_allowed = self._can_rename_inline
        self.list.selectionModel().selectionChanged.connect(self._emit_selection)
        self.proxy.rowsInserted.connect(self._rows_inserted)
        for sig in (self.proxy.rowsInserted, self.proxy.rowsRemoved,
                    self.proxy.modelReset, self.proxy.layoutChanged):
            sig.connect(lambda *_: self._update_empty())
        self.fs.directoryLoaded.connect(lambda *_: self._update_empty())
        self._regroup_timer = QTimer(self, singleShot=True, interval=30)      # many file events → one re-measure
        self._regroup_timer.timeout.connect(self._regroup_views)
        self.proxy.groups_changed.connect(self._regroup_timer.start)
        self.set_icon_size(win.icon_px)
        self.list.spacing_requested.connect(win.zoom_spacing)
        self.set_item_gap(win.item_gap)
        self.set_info_fields(win.info_fields)
        self.set_mode(win.mode)

    def apply_design(self):
        self.b_up.setVisible(theme.d["up_btn"] >= 1)
        # the bar keeps its own slim height; tool_h only nudges button glyphs
        for b in (self.b_back, self.b_fwd, self.b_up, self.b_search):
            b.update()
        self.row.setSpacing(max(4, theme.d["gap"]))

    def _style_empty(self):
        # Cookie-shape hero with a folder glyph, oversized Fredoka headline.
        from PyQt6.QtCore import QRectF
        from PyQt6.QtGui import QPainter, QPixmap
        from dasma.style import expressive as ex
        pm = QPixmap(132, 132)
        pm.fill(Qt.GlobalColor.transparent)
        q = QPainter(pm)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        ex.fill(q, ex.cookie_path(QRectF(6, 6, 120, 120), lobes=9, depth=0.055), col("container"))
        glyph = mat(getattr(self, "_empty_glyph", "folder"), col("on_container"), 56)
        q.drawPixmap(38, 38, glyph)
        q.end()
        self.empty_icon.setPixmap(pm)
        fam = theme.d.get("font_display") or "Fredoka"
        self.empty_title.setStyleSheet(
            f"color:{theme.c['fg']}; background:transparent;"
            f"font-family:'{fam}', Outfit, sans-serif; font-size:28px; font-weight:600;")
        self.empty_hint.setStyleSheet(
            f"color:{theme.c['fg_dim']}; background:transparent; font-size:13.5px;")
        self._update_empty()

    def _update_empty(self):
        if not hasattr(self, "empty"):
            return
        glyph = "folder"
        try:
            if self.search_mode and self.sproxy is not None:
                n = self.sproxy.rowCount()
                self.empty_title.setText("No results")
                self.empty_hint.setText("Try a different search")
            elif self.archive_path and self.archive_loading:
                n = 0
                glyph = "archive"
                self.empty_title.setText("Opening archive…")
                self.empty_hint.setText(Path(self.archive_path).name)
            elif self.archive_path and self.archive_error is not None:
                n = 0
                glyph = "archive"
                self.empty_title.setText("Can't open this archive")
                self.empty_hint.setText(str(self.archive_error))
            elif self.archive_path:
                n = self.aproxy.rowCount()
                glyph = "archive"
                self.empty_title.setText("This folder is empty")
                self.empty_hint.setText(f"Inside {Path(self.archive_path).name} — read-only")
            else:
                n = self.proxy.rowCount(self.list.rootIndex())
                self.empty_title.setText("This folder is empty")
                self.empty_hint.setText("Drop files here, or right-click to create something new")
        except Exception:  # noqa: BLE001 - model mid-reset
            n = 1
        if getattr(self, "_empty_glyph", None) != glyph:
            self._empty_glyph = glyph
            self._style_empty()
        self.empty.setVisible(n == 0 and bool(self.cwd))
        if self.empty.isVisible():
            self.empty.setGeometry(self.stack.geometry())
            self.empty.raise_()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "empty") and self.empty.isVisible():
            self.empty.setGeometry(self.stack.geometry())
        if hasattr(self, "tree"):
            self._fit_details_columns()
        if hasattr(self, "filter_chips"):
            # keep the friendly search row inside narrow tiled windows
            keep = {"type:video", "type:image", "type:pdf"} if self.width() < 760 else None
            for token, chip in self.filter_chips.items():
                chip.setVisible(keep is None or token in keep or chip.isChecked())

    # ── small helpers ───────────────────────────────────────────────────────
    def current_view(self):
        return self.list if self.mode == "icons" else self.tree

    def path_at_cursor(self) -> str | None:
        v = self.current_view()
        pos = v.viewport().mapFromGlobal(QCursor.pos())
        if not v.viewport().rect().contains(pos):
            return None
        idx = v.indexAt(pos)
        if not idx.isValid():
            return None
        idx = idx.siblingAtColumn(0)
        if idx.model() is self.proxy:
            return self.fs.filePath(self.proxy.mapToSource(idx))
        return idx.data(PATH_ROLE)

    # ── selection (fast paths: ranges + the models' own row lists) ─────────
    # 4.8 BUG-2/3: selectedRows(0) misses a plain icons-view click (only the
    # name cell is selected, not the whole 4-column row), and
    # selectedIndexes() materialises 4 indexes per row — at 10k rows that
    # made selected_paths() ~1.5 s and invert ~23 s.  Everything below works
    # from QItemSelection ranges and reads paths/sizes straight from the
    # row objects the models already hold.
    def _sel_ranges(self) -> list:
        """[(parent, top, bottom)] of the selection, one entry per range."""
        sm = self.list.selectionModel()
        if sm is None:
            return []
        return [(r.parent(), r.top(), r.bottom()) for r in sm.selection()]

    def selected_row_numbers(self) -> set:
        out = set()
        for _parent, top, bottom in self._sel_ranges():
            out.update(range(top, bottom + 1))
        return out

    def selected_count(self) -> int:
        return sum(bottom - top + 1 for _p, top, bottom in self._sel_ranges())

    def selected_rows(self) -> list:
        """The selected items as first-column indexes.  Counts a row as selected even when only some of its cells
        are (a plain click may select just the name cell), so one selected file is never missed."""
        model = self.list.model()
        if model is None:
            return []
        return [model.index(r, 0, parent)
                for parent, top, bottom in self._sel_ranges()
                for r in range(top, bottom + 1)]

    def _src_row(self, model, r: int, parent):
        """The model's own row object for proxy row `r` (Row / archive Entry /
        search tuple), or None when this model has no fast row list."""
        try:
            if model is self.proxy:
                src = r if not model.filter_text else model.mapToSource(
                    model.index(r, 0, parent)).row()
                rows = self.fs.model.rows
                return rows[src] if 0 <= src < len(rows) else None
            if model is self.aproxy:
                src = model.mapToSource(model.index(r, 0, parent)).row()
                rows = self.aproxy.src.rows
                return rows[src] if 0 <= src < len(rows) else None
            if self.sproxy is not None and model is self.sproxy:
                src = model.mapToSource(model.index(r, 0, parent)).row()
                rows = self.sproxy.src.rows
                return rows[src] if 0 <= src < len(rows) else None
        except Exception:  # noqa: BLE001 - fall back to the generic role path
            return None
        return None

    def _row_path(self, model, r: int, parent) -> str | None:
        row = self._src_row(model, r, parent)
        if row is not None:
            if model is self.aproxy:
                return archives.virtual_path(self.archive_path, row.path)
            if self.sproxy is not None and model is self.sproxy:
                return row[0]
            return row.path
        return model.index(r, 0, parent).data(PATH_ROLE)

    def selected_paths(self) -> list[str]:
        model = self.list.model()
        if model is None:
            return []
        ranges = self._sel_ranges()
        key = (id(model), self.cwd, getattr(self, "_sel_gen", 0),
               tuple((p.internalId(), t, b) for p, t, b in ranges))
        cache = getattr(self, "_sel_paths_cache", None)
        if cache is not None and cache[0] == key:
            return list(cache[1])
        out = []
        if model is self.proxy and not model.filter_text:
            rows = self.fs.model.rows          # bulk slice, no per-row calls
            for _parent, top, bottom in ranges:
                out.extend(row.path for row in rows[top:bottom + 1])
        else:
            for parent, top, bottom in ranges:
                for r in range(top, bottom + 1):
                    p = self._row_path(model, r, parent)
                    if p:
                        out.append(p)
        self._sel_paths_cache = (key, out)
        return list(out)

    def selection_summary(self) -> tuple[int, int, int]:
        """(selected count, total bytes of selected files, file count) from
        the row objects — no path materialisation, no lstat storm, so the
        status line stays instant at 10k selected."""
        model = self.list.model()
        if model is None:
            return 0, 0, 0
        count = total = files = 0
        if model is self.proxy and not model.filter_text:
            rows = self.fs.model.rows
            for _parent, top, bottom in self._sel_ranges():
                count += bottom - top + 1
                for row in rows[top:bottom + 1]:
                    if not row.is_dir and row.size > 0:
                        total += row.size
                        files += 1
            return count, total, files
        for parent, top, bottom in self._sel_ranges():
            count += bottom - top + 1
            for r in range(top, bottom + 1):
                row = self._src_row(model, r, parent)
                if row is None:
                    continue
                if self.sproxy is not None and model is self.sproxy:
                    is_dir, size = row[2], row[3]
                else:
                    is_dir, size = row.is_dir, row.size
                if not is_dir and size and size > 0:
                    total += size
                    files += 1
        return count, total, files

    def row_names(self) -> list[str]:
        """Every visible row's name, fast (select-by-pattern at 10k)."""
        model = self.list.model()
        if model is None:
            return []
        root = self.list.rootIndex()
        out = []
        for r in range(model.rowCount(root)):
            row = self._src_row(model, r, root)
            if row is not None:
                out.append(row[1] if (self.sproxy is not None and model is self.sproxy)
                           else row.name)
            else:
                out.append(model.index(r, 0, root).data(Qt.ItemDataRole.DisplayRole) or "")
        return out

    def _bump_sel_gen(self, *_):
        self._sel_gen = getattr(self, "_sel_gen", 0) + 1

    def _watch_model(self, model):
        """Invalidate the selected-paths cache when the model's rows change."""
        watched = getattr(self, "_watched_models", None)
        if watched is None:
            watched = self._watched_models = set()
        if id(model) in watched:
            return
        watched.add(id(model))
        for sig in (model.rowsInserted, model.rowsRemoved, model.modelReset,
                    model.layoutChanged, model.dataChanged):
            sig.connect(self._bump_sel_gen)

    @property
    def in_archive(self) -> bool:
        return bool(self.archive_path)

    def in_trash(self) -> bool:
        return not self.archive_path and Path(self.cwd) == trash_dir() / "files"

    def _middle_clicked(self, idx):
        """Middle button on a folder opens it in a new background tab (like links in a browser)."""
        path = idx.siblingAtColumn(0).data(PATH_ROLE)
        if not path:
            return
        split = archives.split_virtual(path)
        if os.path.isdir(path) or (split and (not split[1] or (
                self.archive_info is not None and self.archive_info.is_dir(split[1])))):
            self.win.new_tab(path, background=True)

    def _can_rename_inline(self) -> bool:
        """Double-click on a name renames it — but not in search results or in the trash (there it just opens)."""
        return not self.search_mode and not self.in_trash() and not self.archive_path

    def _make_model(self, win):
        """The folder engine's model (core/fscore + files/helpermodel.py): one engine call opens a folder, an inotify
        watch keeps it current."""
        fs = HelperFs(self)
        return fs, HelperProxy(fs)

    def _apply_filter(self):
        f = QDir.Filter.AllEntries | QDir.Filter.NoDotAndDotDot | QDir.Filter.AllDirs
        if self.win.show_hidden:
            f |= QDir.Filter.Hidden
        self.fs.setFilter(f)

    def _repolish(self, w):
        w.style().unpolish(w)
        w.style().polish(w)

    def set_inactive(self, flag: bool):
        """Dim the location text of the pane that is not the active one (split view)."""
        if bool(self.path.property("inactive")) != flag:
            self.path.setProperty("inactive", flag)
            self._repolish(self.path)
            self.crumbs.update()

    def _emit_selection(self, *_):
        self.win.pane_selection_changed(self)

    def set_icon_size(self, px: int):
        self.list.delegate.box = px
        if set_mem_px(px + 52, self.win.devicePixelRatioF()):             # tiles got bigger than the thumbnails kept: re-make
            self.proxy.reset_thumbs()
        self.list.fit_grid()
        t = max(18, round(28 * px / ICON_BOX))
        self.tree.setIconSize(QSize(t, t))
        self.list.viewport().update()
        self.tree.viewport().update()

    def set_item_gap(self, px: int):
        """Extra space between the files of the icon view (the files themselves keep their size)."""
        self.list.delegate.extra = int(px)
        self.list.fit_grid()
        self.list.viewport().update()

    def set_info_fields(self, keys):
        """Additional Information: the extra lines under each file name (icon view)."""
        self.list.delegate.info = list(keys)
        self.list.fit_grid()
        self.list.viewport().update()

    def set_single_click(self, on: bool):
        self.list.single_click = self.tree.single_click = bool(on)

    def set_mode(self, mode: str):
        had_focus = self.list.hasFocus() or self.tree.hasFocus()
        self.mode = mode
        self.stack.setCurrentWidget(self.list if mode == "icons" else self.tree)
        if mode != "icons":
            self._fit_details_columns()
        if had_focus:
            # hiding the focused view must not drop keyboard focus to None
            self.current_view().setFocus(Qt.FocusReason.OtherFocusReason)

    # ── drag & drop onto this pane ──────────────────────────────────────────
    def _on_drop(self, paths: list, dest: str, copy: bool):
        if self.archive_path or archives.split_virtual(dest or ""):
            self.win.toast.say("Archives are read-only — extract first, then add files")
            return
        if not dest:
            if self.search_mode:
                return
            dest = self.cwd
        self.win.drop_files(paths, dest, copy)

    def _hover_item(self, idx):
        """Pointer entered an item: when it is a folder and stays 150 ms, warm it (see _warm_now)."""
        path = idx.data(PATH_ROLE) if idx.isValid() else None
        if (path and not self.search_mode and not self.archive_path
                and idx.model() is self.proxy and self.fs.isDir(self.proxy.mapToSource(idx))):
            self._warm_path = path
            self._warm_timer.start()
        else:
            self._warm_timer.stop()

    def _warm_now(self):
        if self._warm_path and self._warm_path != self.cwd:
            prefetch.warm(self._warm_path)

    # ── navigation ──────────────────────────────────────────────────────────
    def navigate(self, path: str, push=True):
        path = os.path.abspath(os.path.expanduser(path))
        split = archives.split_virtual(path)
        if split is not None:
            self._navigate_archive(split[0], split[1], push)
            return
        if not os.path.isdir(path):
            self.win.toast.say("Not a folder: " + path)
            self.path.setText(self.cwd)
            return
        if not os.access(path, os.R_OK | os.X_OK):
            self.win.toast.say("Permission denied")
            return
        self._hide_suggest()
        self.address_mode = False
        if self.search_mode:
            self.stop_search(focus=False)
        self._leave_archive()
        if self.list.model() is not self.proxy:
            self._attach_model(self.proxy)
        self.cwd = path
        self._apply_group()
        self.proxy.reset_thumb_queue()
        if push:
            self.history = self.history[: self.hidx + 1] + [path]
            self.hidx = len(self.history) - 1
        profile.open_started(path)
        prefetch.cancel()                           # the open itself is what matters now
        idx = self.fs.setRootPath(path)
        root = self.proxy.mapFromSource(idx)
        self.list.setRootIndex(root)
        self.tree.setRootIndex(root)
        self.list.clearSelection()
        self._sync_trash_banner()
        self.path.setText(path)
        if not self.path.hasFocus():
            self._crumbs_show(True)
        self._update_nav_buttons()
        self._update_empty()
        self.win.pane_navigated(self)

    # ── archive-as-folder (4.3.0) ───────────────────────────────────────────
    def _leave_archive(self):
        if self.archive_path:
            self._archive_gen += 1                  # any listing still in flight is stale
            self.archive_path = ""
            self.archive_inner = ""
            self.archive_info = None
            self.archive_error = None
            self.archive_loading = False
            self.archive_banner.hide()

    def _navigate_archive(self, archive: str, inner: str, push=True):
        """Enter an archive (or an inner folder) like a folder.  The listing
        is read off the UI thread unless it is already cached; the banner
        says read-only and offers Extract."""
        inner = inner.strip("/")
        self._hide_suggest()
        self.address_mode = False
        if self.search_mode:
            self.stop_search(focus=False)
        same = archive == self.archive_path and self.archive_info is not None
        self.archive_path, self.archive_inner = archive, inner
        self.archive_error = None
        self.cwd = archives.virtual_path(archive, inner)
        if push:
            self.history = self.history[: self.hidx + 1] + [self.cwd]
            self.hidx = len(self.history) - 1
        if self.list.model() is not self.aproxy:
            self._attach_model(self.aproxy)
        for v in (self.list, self.tree):
            v.set_grouped(False)
            v.setRootIndex(QModelIndex())
        self.list.clearSelection()
        self.aproxy.set_show_hidden(self.win.show_hidden)
        info = self.archive_info if same else archives.cached_info(archive)
        if info is not None:
            self.archive_info = info
            self.archive_loading = False
            self._show_archive_rows()
        else:
            self.archive_info = None
            self.archive_loading = True
            self.aproxy.src.set_rows(archive, inner, [])
            self._archive_gen += 1
            QThreadPool.globalInstance().start(
                _ArchiveListJob(self._archive_gen, archive, self._archive_sig))
        self._sync_archive_banner()
        self.trash_banner.hide()
        self.path.setText(self.cwd)
        if not self.path.hasFocus():
            self._crumbs_show(True)
        self._update_nav_buttons()
        self._update_empty()
        self.win.pane_navigated(self)

    def _archive_listed(self, gen: int, info, error):
        if gen != self._archive_gen or not self.archive_path:
            return
        self.archive_loading = False
        if error is not None:
            self.archive_error = error
            self.archive_info = None
            self.aproxy.src.set_rows(self.archive_path, self.archive_inner, [])
        else:
            self.archive_info = info
            self._show_archive_rows()
        self._sync_archive_banner()
        self._update_empty()
        self.win.update_status()

    def _show_archive_rows(self):
        info, inner = self.archive_info, self.archive_inner
        if info is None:
            return
        if inner and not info.is_dir(inner):
            self.archive_error = archives.ArchiveError(
                f"“{inner}” is not a folder in this archive.", "not_found")
            self.aproxy.src.set_rows(self.archive_path, inner, [])
            return
        self.archive_error = None
        self.aproxy.src.set_rows(self.archive_path, inner, info.child_entries(inner))

    def _style_archive_banner(self):
        c = theme.c
        self.archive_banner.setStyleSheet(
            f"QFrame#archiveBanner {{ background:{c['surface_container']}; border:none;"
            f" border-radius:19px; }}")
        from dasma.style.theme import body_font
        self.archive_label.setFont(body_font(13, 500))
        self.archive_label.setStyleSheet(
            f"color:{c['on_surface']}; background:transparent;")
        self.archive_detail.setFont(body_font(12, 300))
        self.archive_detail.setStyleSheet(
            f"color:{c['on_surface_variant']}; background:transparent;")
        self.archive_icon.setPixmap(mat("archive", col("primary"), 20))
        if hasattr(self, "trash_banner"):
            self.trash_banner.setStyleSheet(
                f"QFrame#archiveBanner {{ background:{c['surface_container']}; border:none;"
                f" border-radius:19px; }}")
            self.trash_label.setFont(body_font(13, 500))
            self.trash_label.setStyleSheet(f"color:{c['on_surface']}; background:transparent;")
            self.trash_detail.setFont(body_font(12, 300))
            self.trash_detail.setStyleSheet(
                f"color:{c['on_surface_variant']}; background:transparent;")
            self.trash_icon.setPixmap(mat("trash", col("primary"), 20))

    def _sync_trash_banner(self):
        on = self.in_trash()
        if on:
            try:
                n = sum(1 for _ in (trash_dir() / "files").iterdir())
            except OSError:
                n = 0
            self.trash_detail.setText(
                f"{n} deleted item{'s' if n != 1 else ''}" if n else "Trash is empty")
            self.trash_restore_btn.setEnabled(n > 0)
            self.trash_empty_btn.setEnabled(n > 0)
        self.trash_banner.setVisible(on)

    def _sync_archive_banner(self):
        if not self.archive_path:
            self.archive_banner.hide()
            return
        name = Path(self.archive_path).name
        if self.archive_loading:
            self.archive_label.setText("Opening archive…")
            self.archive_detail.setText(name)
            self.archive_extract_btn.hide()
            self.archive_open_btn.hide()
        elif self.archive_error is not None:
            self.archive_label.setText("Archive — can't open")
            self.archive_detail.setText(str(self.archive_error))
            self.archive_extract_btn.setVisible(
                self.archive_error.kind not in ("missing_engine", "unsupported", "not_found"))
            self.archive_open_btn.show()
        else:
            info = self.archive_info
            self.archive_label.setText("Archive · read-only")
            detail = name
            if info is not None:
                detail = (f"{info.format} · {info.file_count + info.dir_count} items · "
                          f"{human_size(info.archive_size)}")
                if info.total_size:
                    detail += f" → {human_size(info.total_size)}"
                if info.encrypted:
                    detail += " · password-protected"
                elif info.warnings:
                    detail += " · " + info.warnings[0]
            self.archive_detail.setText(detail)
            self.archive_extract_btn.show()
            self.archive_open_btn.hide()
        self.archive_banner.show()

    def archive_entry(self, vpath: str):
        """The Entry for a virtual path in the archive being shown, if known."""
        split = archives.split_virtual(vpath)
        if split is None or self.archive_info is None:
            return None
        return self.archive_info.entry(split[1])

    def select_paths(self, paths: list):
        """Select rows by (virtual or real) path in the current model.
        One batched QItemSelection: per-row select() fired selectionChanged
        per row (seconds at 10k)."""
        model = self.list.model()
        sm = self.list.selectionModel()
        root = self.list.rootIndex()
        want = set(paths)
        sel = QItemSelection()
        last = None
        for r in range(model.rowCount(root)):
            if self._row_path(model, r, root) in want:
                idx = model.index(r, 0, root)
                sel.select(idx, idx)
                last = idx
        flags = QItemSelectionModel.SelectionFlag.ClearAndSelect
        if len(want) <= 2000:
            flags |= QItemSelectionModel.SelectionFlag.Rows
        sm.select(sel, flags)
        if last is not None:
            self.current_view().setCurrentIndex(last)

    # ── Group By (remembered per folder) ────────────────────────────────────
    def _group_map(self) -> dict:
        try:
            m = json.loads(self.win.settings.value("group_by_folder", "{}") or "{}")
            return m if isinstance(m, dict) else {}
        except (TypeError, ValueError):
            return {}

    def set_group(self, on: bool):
        """Show THIS folder in groups (other folders keep their own choice); the groups follow the sort key."""
        if self.archive_path:
            return
        m = self._group_map()
        if on:
            m[self.cwd] = True
        else:
            m.pop(self.cwd, None)
        self.win.settings.setValue("group_by_folder", json.dumps(m))
        self._apply_group()

    def _apply_group(self):
        if self.archive_path:
            for v in (self.list, self.tree):
                v.set_grouped(False)
            return
        on = bool(self._group_map().get(self.cwd))
        self.proxy.set_group(on)
        for v in (self.list, self.tree):
            v.set_grouped(on)

    def _regroup_views(self):
        self.list.regroup()
        self.tree.regroup()

    def restore_view(self, scroll: int, selection: list):
        """Scroll position + selection of a tab that is coming back (see tabs.py)."""
        if self.archive_path:
            def run(tries=20):
                if self.archive_loading and tries > 0:
                    QTimer.singleShot(100, lambda: run(tries - 1))
                    return
                self.select_paths(selection)
                self.current_view().verticalScrollBar().setValue(scroll)
            QTimer.singleShot(60, run)
            return
        from dasma.core import tabs
        tabs.restore_view(self, scroll, selection)

    def _update_nav_buttons(self):
        self.b_back.setEnabled(self.hidx > 0)
        self.b_fwd.setEnabled(self.hidx < len(self.history) - 1)
        self.b_back.setCursor(Qt.CursorShape.PointingHandCursor if self.hidx > 0 else Qt.CursorShape.ArrowCursor)

    def go_back(self):
        if self.hidx > 0:
            self.hidx -= 1
            self.navigate(self.history[self.hidx], push=False)

    def go_forward(self):
        if self.hidx < len(self.history) - 1:
            self.hidx += 1
            self.navigate(self.history[self.hidx], push=False)

    def go_up(self):
        parent = str(Path(self.cwd).parent)
        if parent != self.cwd:
            self.navigate(parent)

    def refresh(self):
        if self.search_mode:                       # F5 inside a search: search again, do not leave it
            self._run_search()
            return
        if self.archive_path:
            archives.forget(self.archive_path)
            self.archive_info = None
            self._navigate_archive(self.archive_path, self.archive_inner, push=False)
            return
        target = self.cwd or str(Path.home())
        while target != "/" and not os.path.isdir(target):     # the folder was deleted / unmounted: go up
            target = os.path.dirname(target)
        self.fs.setRootPath("")
        self.fs.setRootPath(target)
        self.navigate(target, push=target != self.cwd)

    def _crumb_open(self, d: str):
        """A part of the clickable path was clicked: go there and leave the keyboard on the files."""
        self.navigate(d)
        self.current_view().setFocus()

    def _crumbs_show(self, on: bool):
        """The clickable path covers the field while it is not being typed in (never during a search)."""
        on = on and not self.search_mode
        if on and self.archive_path:
            self.crumbs.set_parts(self._archive_crumb_parts())
        elif on:
            self.crumbs.set_path(self.cwd)
        if bool(self.path.property("crumbs")) != on:                # the plain text underneath turns invisible (see theme.py)
            self.path.setProperty("crumbs", on)
            self._repolish(self.path)
        self.crumbs.setVisible(on)
        if on:
            self.crumbs.raise_()

    def _archive_crumb_parts(self) -> list:
        """Containing folder pills + the archive pill (archive glyph) + the
        inner folder pills.  Clicking the archive pill = archive root;
        clicking a containing pill leaves the archive."""
        home = str(Path.home())
        containing = os.path.dirname(self.archive_path)
        parts: list = []
        if containing == home or containing.startswith(home + os.sep):
            parts.append(("Home", home))
            rest, cur = containing[len(home):], home
        else:
            parts.append(("/", "/"))
            rest, cur = containing, ""
        for name in [n for n in rest.split(os.sep) if n]:
            cur = cur + os.sep + name
            parts.append((name, cur))
        parts.append((Path(self.archive_path).name, self.archive_path, "archive"))
        inner = ""
        for name in [n for n in self.archive_inner.split("/") if n]:
            inner = f"{inner}/{name}" if inner else name
            parts.append((name, archives.virtual_path(self.archive_path, inner)))
        return parts

    def focus_path(self):
        """Ctrl+L: edit the whole address as text, all selected, with
        Chrome-style completion guesses as soon as typing starts."""
        if self.search_mode:
            self.stop_search(focus=False)
        self.address_mode = True
        self._crumbs_show(False)
        self.path.setText(self.cwd)
        self._last_edit = self.cwd
        self.path.setFocus()
        self.path.selectAll()

    def edit_address(self):
        """Click on the empty space after the last location pill (3.4.0,
        user): NOT search.  The address appears with a trailing slash and
        he types its continuation; a Chrome-style popup guesses child
        folders/files and recent locations, the best guess completes
        inline (tail selected, typing replaces it).  Enter navigates,
        Esc / click-away returns to the pills.  Full search is the
        search icon beside the pills — a different thing."""
        if self.search_mode:
            self.stop_search(focus=False)
        self.address_mode = True
        self._crumbs_show(False)
        text = self.cwd if self.cwd.endswith("/") else self.cwd + "/"
        self.path.setText(text)
        self._last_edit = text
        self._addr_typed = text
        self.path.setFocus()
        self.path.setCursorPosition(len(text))
        self.path.deselect()
        self._show_suggestions(text, inline=False)

    # Back-compat name (older QA / shortcuts).
    type_here = edit_address

    def _exit_address(self, focus_view: bool = True):
        """Leave address typing: guesses away, pills back, no stuck state."""
        self.address_mode = False
        self._hide_suggest()
        self.path.setText(self.cwd)
        self._last_edit = self.cwd
        if not self.search_mode:
            self._crumbs_show(True)
        if focus_view:
            self.current_view().setFocus()

    def _path_entered(self):
        text = self.path.text().strip()
        if self.search_mode:
            self._search_timer.stop()
            self._remember_search(text)
            self._run_search()
            return
        # Address mode: Enter goes to the highlighted guess, else to the
        # typed address (inline-completed tail included).
        if self.suggest is not None and self.suggest.isVisible() and self.suggest.current():
            self._suggest_chosen(self.suggest.current())
            return
        self._hide_suggest()
        self.address_mode = False
        self.go_to(text or self.cwd)

    def _path_changed(self, text):
        if self.search_mode:
            self._search_timer.start()

    # ── location-bar suggestions ────────────────────────────────────────────
    def _hide_suggest(self):
        if self.suggest is not None:
            self.suggest.hide()

    def _recent_locations(self) -> list[str]:
        out, seen = [], set()
        for p in reversed(self.history):
            if p != self.cwd and p not in seen:
                seen.add(p)
                out.append(p)
        return out[:24]

    def _archive_suggestions(self, text: str) -> list:
        """Address guesses inside the archive: children of the typed inner
        folder matching the typed tail (folders first)."""
        if self.archive_info is None:
            return []
        exp = os.path.expanduser(text)
        if not exp.startswith("/"):
            exp = os.path.join(self.cwd, exp)
        split = archives.split_virtual(exp)
        if split is None or split[0] != self.archive_path:
            return []
        folder, _, prefix = split[1].rpartition("/")
        pl = prefix.lower()
        out = []
        for e in self.archive_info.child_entries(folder):
            if e.name.startswith(".") and not self.win.show_hidden and not prefix.startswith("."):
                continue
            if pl and not e.name.lower().startswith(pl):
                continue
            out.append((archives.virtual_path(self.archive_path, e.path), e.is_dir, ""))
        out.sort(key=lambda t: (not t[1], os.path.basename(t[0]).lower()))
        return out[:60]

    def _show_suggestions(self, text: str, inline: bool = True, prev: str = ""):
        items = self._archive_suggestions(text) if self.archive_path else []
        if not items:
            items = path_suggestions(text, self.win.show_hidden, base=self.cwd,
                                     recents=self._recent_locations())
        if not items:
            self._hide_suggest()
            return
        if self.suggest is None:
            self.suggest = SuggestBox(self)
            self.suggest.chosen.connect(self._suggest_chosen)
        self.suggest.set_items(items)
        self.suggest.place(self.path, self)
        self.suggest.show()
        self.suggest.raise_()
        # Inline guess: only while typing forward, only a real child path
        # that extends exactly what was typed; the guessed tail stays
        # selected so the next keystroke replaces it (Chrome behaviour).
        if inline and len(text) > len(prev) and not text.endswith("/"):
            comp, isdir, tag = items[0]
            base = os.path.expanduser(text)
            if not base.startswith("/"):
                base = os.path.join(self.cwd, base)
            if not tag and comp.lower().startswith(base.lower()) and len(comp) > len(base):
                rest = comp[len(base):] + ("/" if isdir else "")
                if rest:
                    # setting the completed text must not re-run suggestions
                    # with an empty prefix (that listed every child — D25)
                    self._inline_completing = True
                    try:
                        self.path.setText(text + rest)
                    finally:
                        self._inline_completing = False
                    self._last_edit = text
                    self.path.setSelection(len(text), len(rest))

    def _on_path_edited(self, text: str):
        """Typing the address: guesses below, best one inline."""
        if getattr(self, "_inline_completing", False):
            return
        prev, self._last_edit = self._last_edit, text
        self._addr_tab_done = False          # typing re-arms Tab completion
        if self.search_mode or not self.address_mode:
            return
        self._addr_typed = text
        self._show_suggestions(text, inline=True, prev=prev)

    def _suggest_chosen(self, path: str):
        self._hide_suggest()
        self.address_mode = False
        self.go_to(path)

    def _suggest_key(self, e) -> bool:
        """Keys for the location bar while suggestions are showing. True = handled."""
        box, k = self.suggest, e.key()
        if k in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            box.move_sel(1 if k == Qt.Key.Key_Down else -1)
            # Chrome preview: the field shows the highlighted guess;
            # cycling back to no selection restores exactly what was typed.
            self._inline_completing = True
            try:
                if box.current():
                    guess = box.items[box.sel][0]
                    isdir = box.items[box.sel][1]
                    shown = guess + ("/" if isdir and not guess.endswith("/") else "")
                    self.path.setText(shown)
                    self.path.setCursorPosition(len(shown))
                    self._last_edit = shown
                else:
                    self.path.setText(self._addr_typed)
                    self.path.setCursorPosition(len(self._addr_typed))
                    self._last_edit = self._addr_typed
            finally:
                self._inline_completing = False
        elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and box.current():
            self._suggest_chosen(box.current())
        elif k in (Qt.Key.Key_Tab, Qt.Key.Key_Right) and box.items:
            # Complete to the highlighted (or best) guess and list its
            # children; Right only when the cursor is at the typed end.
            if k == Qt.Key.Key_Right and self.path.selectedText() == "":
                return False
            path, isdir, _tag = box.items[max(box.sel, 0)]
            new = path + ("/" if isdir and not path.endswith("/") else "")
            self._inline_completing = True
            try:
                self.path.setText(new)
            finally:
                self._inline_completing = False
            self.path.setCursorPosition(len(new))
            self._last_edit = new
            self._show_suggestions(new, inline=False)
        elif k == Qt.Key.Key_Escape:
            self._exit_address()
        else:
            return False
        return True

    def eventFilter(self, obj, e):
        if obj is self.path:
            t = e.type()
            if t == QEvent.Type.FocusIn:
                if not self.search_mode:
                    self.address_mode = True
                self._crumbs_show(False)
            elif t == QEvent.Type.FocusOut:
                self._hide_suggest()
                if self.address_mode:
                    # Clicked away mid-address: discard, pills back.
                    QTimer.singleShot(0, self._maybe_exit_address)
                else:
                    self._crumbs_show(True)
                if self.search_mode and not self.path.text().strip():
                    # Clicked away from an empty search: back to the pills.
                    QTimer.singleShot(0, self._maybe_leave_empty_search)
            elif t == QEvent.Type.KeyPress:
                if (self.address_mode and e.key() == Qt.Key.Key_Down
                        and (self.suggest is None or not self.suggest.isVisible())):
                    self._show_suggestions(self.path.text(), inline=False)
                    return True
                if (not self.search_mode and self.suggest is not None and self.suggest.isVisible()
                        and not (e.key() == Qt.Key.Key_Tab
                                 and getattr(self, "_addr_tab_done", False))
                        and self._suggest_key(e)):
                    if e.key() == Qt.Key.Key_Tab:
                        # one Tab completes; the next moves focus on (BUG-6)
                        self._addr_tab_done = True
                    return True
                if self.search_mode and e.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                    v = self.current_view()
                    v.setFocus()
                    if not v.selectionModel().hasSelection() and v.model() is not None and v.model().rowCount():
                        first = v.model().index(0, 0, v.rootIndex())
                        v.setCurrentIndex(first)
                        v.selectionModel().select(first, v.selectionModel().SelectionFlag.ClearAndSelect
                                                  | v.selectionModel().SelectionFlag.Rows)
                    return True
                if e.key() == Qt.Key.Key_Escape:
                    if self.search_mode:
                        self.stop_search()
                    elif self.address_mode:
                        self._exit_address()
                    else:
                        self.path.setText(self.cwd)
                        self.current_view().setFocus()
                    return True
                if self.address_mode and e.key() == Qt.Key.Key_Tab:
                    # Tab completes the address while guesses are showing;
                    # with nothing to complete it must move focus on — it
                    # used to be swallowed unconditionally, trapping Tab in
                    # the location bar for ever (4.8 BUG-6).  FocusOut then
                    # discards the half-typed address as usual.
                    if self.suggest is not None and self.suggest.isVisible() \
                            and self.suggest.items \
                            and not getattr(self, "_addr_tab_done", False):
                        handled = self._suggest_key(e)
                        # set after: completion setText fires textChanged ->
                        # _on_path_edited, which would clear the flag again
                        self._addr_tab_done = True   # a second Tab moves focus on
                        return handled
                    return False
        return super().eventFilter(obj, e)

    def _maybe_exit_address(self):
        if self.address_mode and not self.path.hasFocus():
            self._exit_address(focus_view=False)

    def _maybe_leave_empty_search(self):
        if self.search_mode and not self.path.text().strip() and not self.path.hasFocus():
            self.stop_search(focus=False)
            self._crumbs_show(True)

    def go_to(self, p: str):
        """Folder → open it; archive → enter it; file → open its folder and select it."""
        p = os.path.expanduser(p)
        p = os.path.abspath(os.path.join(self.cwd, p) if self.cwd else p)     # relative names start in this folder
        split = archives.split_virtual(p)
        if split is not None:
            archive, inner = split
            info = archives.cached_info(archive)
            e = info.entry(inner) if info is not None and inner else None
            if e is not None and not e.is_dir:
                parent = archives.virtual_path(archive, e.parent)
                self.navigate(parent)
                self._reveal_try(p, 20)
            else:
                self.navigate(p)
            self.current_view().setFocus()
        elif os.path.isdir(p):
            self.navigate(p)
            self.current_view().setFocus()
        elif os.path.exists(p):
            self.reveal(p)
        else:
            self.win.toast.say("No such path: " + p)
            self.path.setText(self.cwd)

    def reveal(self, path: str):
        split = archives.split_virtual(path)
        if split is not None and split[1]:
            info = archives.cached_info(split[0])
            e = info.entry(split[1]) if info is not None else None
            parent_inner = e.parent if e is not None else split[1].rpartition("/")[0]
            self.navigate(archives.virtual_path(split[0], parent_inner))
        else:
            self.navigate(os.path.dirname(path))
        self._reveal_try(path, 20)

    def _reveal_try(self, path: str, tries: int):
        if self.archive_path:
            if self.archive_loading and tries > 0:
                QTimer.singleShot(120, lambda: self._reveal_try(path, tries - 1))
                return
            self.select_paths([path])
            v = self.current_view()
            idx = v.currentIndex()
            if idx.isValid():
                v.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtCenter)
            v.setFocus()
            return
        idx = self.proxy.mapFromSource(self.fs.index(path))
        if idx.isValid():
            sm = self.list.selectionModel()
            sm.select(idx, sm.SelectionFlag.ClearAndSelect | sm.SelectionFlag.Rows)
            v = self.current_view()
            v.setCurrentIndex(idx)
            v.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtCenter)
            v.setFocus()
        elif tries > 0:
            QTimer.singleShot(150, lambda: self._reveal_try(path, tries - 1))

    # ── search ──────────────────────────────────────────────────────────────
    def _scope_toggled(self, on: bool):
        if self.archive_path:                   # inside an archive there is only "here"
            self.scope_chip.blockSignals(True)
            self.scope_chip.setChecked(False)
            self.scope_chip.blockSignals(False)
            return
        if self.search_mode:
            self.start_search("all" if on else "here")

    def _filter_toggled(self, token: str, on: bool):
        text = self.path.text()
        parts = [t for t in text.split() if t.lower() != token]
        if on:
            parts.append(token)
        self.path.setText(" ".join(parts))
        self.path.setFocus()

    def _remember_search(self, text: str):
        if not text:
            return
        try:
            recent = json.loads(str(self.win.settings.value("recent_searches", "[]")))
        except Exception:
            recent = []
        recent = [text] + [r for r in recent if r != text]
        self.win.settings.setValue("recent_searches", json.dumps(recent[:12]))

    def recent_searches(self) -> list:
        try:
            return [r for r in json.loads(str(self.win.settings.value("recent_searches", "[]"))) if isinstance(r, str)]
        except Exception:
            return []

    def _refresh_recent_chips(self):
        show = bool(self.search_mode and not self.path.text().strip() and self.width() > 760)
        if show == self._recent_shown and (not show or self.recent_chips):
            return
        self._recent_shown = show
        for chip in self.recent_chips:
            self.search_layout.removeWidget(chip)
            chip.deleteLater()
        self.recent_chips = []
        if not show:
            return
        room = max(0, self.width() - 640)         # chips must not jam the row end (D26)
        for query in self.recent_searches()[:max(1, min(3, room // 150))]:
            label = query if len(query) <= 18 else query[:17] + "…"
            chip = Chip(label, "history")
            chip.setAccessibleName(f"Recent search: {query}")
            chip.clicked.connect(lambda _c=False, q=query, ch=chip: (
                ch.setChecked(False), self.path.setText(q), self.path.setFocus()))
            self.search_layout.insertWidget(self.search_layout.count() - 1, chip)
            self.recent_chips.append(chip)

    def _search_clicked(self):
        if self.search_mode:
            self.stop_search()
        else:
            self.start_search("here")

    def search_shortcut(self):
        if self.search_mode:
            self.path.setFocus()
            self.path.selectAll()
        else:
            self.start_search("here")

    def _get_search_popup(self) -> "SearchPopup":
        if self._search_popup is None:
            sp = SearchPopup(self)
            sp.chosen.connect(self.start_search)
            sp.exit_requested.connect(self.stop_search)
            sp.closed.connect(lambda: self.grp_left.set_active(False))
            self._search_popup = sp
        return self._search_popup

    def _ensure_search(self):
        if self.sproxy is None:
            self.sproxy = SearchProxy()
            self.search_signals = SearchSignals()
            self.search_signals.batch.connect(self._search_batch)
            self.search_signals.done.connect(self._search_done)
            self._search_timer = QTimer(self, singleShot=True, interval=140)
            self._search_timer.timeout.connect(self._run_search)

    def start_search(self, scope: str = "here"):
        self._ensure_search()
        if self.archive_path:
            scope = "here"                      # recursive inside this archive folder
        self.search_scope = scope
        self.address_mode = False
        if not self.search_mode:
            self.search_mode = True
            self._pre_search_mode = self.mode
            self._hide_suggest()
            self.sproxy.reset_sort()
            self.sproxy.src.clear()
            self._attach_model(self.sproxy)
            self.list.setRootIndex(QModelIndex())
            self.tree.setRootIndex(QModelIndex())
            self.set_mode("details")                       # results need the Location column
            self.b_search.setChecked(True)
            self.bar.set_searching(True)
            self.search_row.show()
            self.path.setProperty("searching", True)
            self._crumbs_show(False)
            self._repolish(self.path)
            self.path.blockSignals(True)
            self.path.clear()
            self.path.blockSignals(False)
            self.bar.sync_clear()
        here = Path(self.archive_path).name if self.archive_path else (Path(self.cwd).name or "/")
        self.path.setPlaceholderText("Search everywhere — try type:video, size:>100mb…" if scope == "all" else f"Search in {here}…")
        self.scope_chip.setVisible(not self.archive_path)
        self.scope_chip.blockSignals(True); self.scope_chip.setChecked(scope == "all"); self.scope_chip.blockSignals(False)
        QTimer.singleShot(0, self.path.setFocus)
        self._run_search()

    def stop_search(self, focus: bool = True):
        if not self.search_mode:
            return
        self._cancel_search()
        self._search_timer.stop()
        self._search_gen += 1
        self.b_search.setChecked(False)
        self.bar.set_searching(False)
        self.search_row.hide()
        self.path.setProperty("searching", False)
        self._repolish(self.path)
        self.sproxy.src.clear()
        self._attach_model(self.aproxy if self.archive_path else self.proxy)
        self.search_mode = False
        for _v in (self.list, self.tree):
            _d = _v.itemDelegate()
            if hasattr(_d, "query_tokens"):
                _d.query_tokens = []
        if self.archive_path:
            self.list.setRootIndex(QModelIndex())
            self.tree.setRootIndex(QModelIndex())
            self._show_archive_rows()
        else:
            root = self.proxy.mapFromSource(self.fs.index(self.cwd))
            self.list.setRootIndex(root)
            self.tree.setRootIndex(root)
        self.set_mode(self._pre_search_mode)
        self.path.setPlaceholderText("")
        self.path.setText(self.cwd)
        if not self.path.hasFocus():
            self._crumbs_show(True)
        self.status.hide()
        if focus:
            self.current_view().setFocus()

    def _cancel_search(self):
        if self._search_cancel is not None:
            self._search_cancel.stop = True

    def _run_search(self):
        if not self.search_mode:
            return
        self._cancel_search()
        self._search_gen += 1
        self.sproxy.src.clear()
        if self.win.active is self:
            self.win.preview.clear()
        text = self.path.text().strip()
        self._refresh_recent_chips()
        present = {t.lower() for t in text.split()}
        for token, chip in self.filter_chips.items():
            chip.blockSignals(True); chip.setChecked(token in present); chip.blockSignals(False)
        from dasma.browse.search_engine import parse_query as _pq
        _tokens, _filters = _pq(text)
        for _v in (self.list, self.tree):
            _d = _v.itemDelegate()
            if hasattr(_d, "query_tokens"):
                _d.query_tokens = _tokens
        self.status.show()
        if not text:
            self.status.setText("Type to search " + ("everywhere" if self.search_scope == "all" else "this folder"))
            return
        if self.archive_path:
            self._run_archive_search(text)
            return
        passes = all_roots() if self.search_scope == "all" else [[self.cwd]]
        self._search_cancel = Cancel()
        job = SearchJob(self._search_gen, text, passes, self.win.show_hidden,
                        self.search_signals, self._search_cancel)
        self.status.setText("Searching…  (Esc to cancel)")
        QThreadPool.globalInstance().start(job)

    def _run_archive_search(self, text: str):
        """Recursive search inside the archive (name/path, type:/size:/date:
        filters), fed into the same results model as a folder search."""
        info = self.archive_info
        if info is None:
            self.status.setText("Opening archive…" if self.archive_loading
                                else str(self.archive_error or "Archive not readable"))
            return
        from dasma.browse.search_engine import parse_query, score_name, _date_ok, _size_ok
        from dasma.files.filetypes import mime_name_for
        tokens, filters = parse_query(text)
        under = self.archive_inner
        rows = []
        for e in info.entries:
            if under and not e.path.startswith(under + "/"):
                continue
            if e.name.startswith(".") and not self.win.show_hidden and filters.get("hidden") != "true":
                continue
            rank = score_name(tokens, e.name.lower()) if tokens else 50.0
            if rank is None:
                if tokens and all(t in e.path.lower() for t in tokens):
                    rank = 45.0
                else:
                    continue
            if "type" in filters:
                want = filters["type"]
                mime = mime_name_for(e.name)
                ok = (e.is_dir if want == "folder" else mime.startswith(want + "/")
                      or (want == "pdf" and mime == "application/pdf"))
                if not ok:
                    continue
            if "ext" in filters and not e.name.lower().endswith("." + filters["ext"].lstrip(".")):
                continue
            if "size" in filters and (e.is_dir or not _size_ok(filters["size"], max(e.size, 0))):
                continue
            if "date" in filters and not _date_ok(filters["date"], e.mtime):
                continue
            rows.append((archives.virtual_path(self.archive_path, e.path),
                         e.name, e.is_dir, max(e.size, 0), e.mtime, rank))
            if len(rows) >= search_engine.SEARCH_MAX:
                break
        self.sproxy.src.add_batch(rows)
        n = len(rows)
        if n > 0:
            self._remember_search(text)
        self.status.setText(f"{n} result{'s' if n != 1 else ''} in {Path(self.archive_path).name}"
                            if n else "No results")

    def _search_batch(self, gen: int, items: list):
        if gen != self._search_gen or not self.search_mode:
            return
        self.sproxy.src.add_batch(items)
        self.status.setText(f"Searching…  {self.sproxy.src.rowCount()} found")

    def _search_done(self, gen: int, truncated: bool):
        if gen != self._search_gen or not self.search_mode:
            return
        n = self.sproxy.src.rowCount()
        if n > 0:
            self._remember_search(self.path.text().strip())
        if n == 0:
            self.status.setText("No results")
        else:
            self.status.setText(f"{n} result{'s' if n != 1 else ''}"
                                + (f"  (showing the first {search_engine.SEARCH_MAX})" if truncated else ""))

    def search_forget(self, paths):
        if self.search_mode and self.sproxy is not None:
            self.sproxy.src.remove_paths(paths)

    # ── model swapping (folder view ⇄ search results) ───────────────────────
    def _attach_model(self, model):
        self.list.selectionModel().clear()          # selection + current index of the old model
        self._bump_sel_gen()
        self._watch_model(model)
        self.list.setRootIndex(QModelIndex())
        self.tree.setRootIndex(QModelIndex())
        self.list.setModel(model)
        self.tree.setModel(model)
        sm = self.list.selectionModel()
        self.tree.setSelectionModel(sm)
        sm.selectionChanged.connect(self._emit_selection)
        self._setup_tree_header()
        if self.win.active is self:
            self.win.preview.clear()

    def _setup_tree_header(self):
        hd = self.tree.header()
        for i in range(hd.count()):
            hd.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
        self._fit_details_columns()

    def _fit_details_columns(self):
        """Details column policy (D3): Name keeps a guaranteed share,
        Type/Date/Location shrink (and elide) first on narrow panes, and
        slack on wide panes is distributed to Type/Date/Location instead
        of parking a dead void inside Name while Type elides."""
        if not hasattr(self, "tree"):
            return
        hd = self.tree.header()
        n = hd.count()
        if n < 2:
            return
        # tree.width() is right even while hidden in icons mode (stacked
        # pages share the stack size); the viewport is stale then (D3)
        w = self.tree.viewport().width() if self.tree.isVisible() else self.tree.width() - 14
        if w <= 60:
            w = self.width()
        if w < 120:
            return
        ideals = [96, 168, 150, 220][:n - 1]      # Size, Type, Date, Location
        mins = [64, 84, 104, 110][:n - 1]
        name_min = max(150, min(300, int(w * 0.40)))
        if w - sum(ideals) >= name_min:
            others = list(ideals)
            extra = w - sum(others) - max(name_min, min(420, int(w * 0.42)))
            # distribute slack: Type first (it elided), then Location, Date, Size
            for i, cap in ((1, 130), (3, 160), (2, 80), (0, 40)):
                if i < len(others) and extra > 0:
                    add = min(cap, extra)
                    others[i] += add
                    extra -= add
            name = w - sum(others)
        else:
            # narrow: shrink the others towards (then below) their mins
            budget = max(120, w - name_min)
            others = list(mins)
            over = sum(others) - budget
            for i in (1, 3, 2, 0):                # Type, Location, Date, Size give way first
                if over <= 0:
                    break
                if i < len(others):
                    cut = min(over, others[i] - (56 if i == 0 else 64))
                    if cut > 0:
                        others[i] -= cut
                        over -= cut
            name = w - sum(others)
        hd.resizeSection(0, max(90, name))
        for i, ow in enumerate(others, 1):
            hd.resizeSection(i, max(48, ow))

    def _activated(self, idx):
        path = idx.siblingAtColumn(0).data(PATH_ROLE)
        if not path:
            return
        split = archives.split_virtual(path)
        if split is not None:
            archive, inner = split
            if not inner:
                self.navigate(path)                 # an archive file: enter it like a folder
                return
            info = archives.cached_info(archive)
            e = info.entry(inner) if info is not None else None
            if e is not None and e.is_dir:
                self.navigate(path)
            elif e is not None and archives.archive_ext(e.name) and e.kind == "file":
                self.win.open_nested_archive(path)
            else:
                self.win.open_archive_entry(path)
            return
        if os.path.isdir(path):
            self.navigate(path)
        else:
            open_path(path)

    def _header_clicked(self, i):
        if self.search_mode and self.sproxy is not None:
            key = ["name", "size", "type", "modified", "location"][i] if i < 5 else "name"
            asc = (not self.sproxy.ascending) if key == self.sproxy.sort_key else True
            self.sproxy.apply_sort(key, asc)
            return
        key = ["name", "size", "type", "modified"][i] if i < 4 else "name"
        asc = (not self.proxy.ascending) if key == self.proxy.sort_key else True
        self.win.set_sort(key, asc)

    # ── new-item editing ────────────────────────────────────────────────────
    def _rows_inserted(self, parent, first, last):
        if not self.pending_edit or self.archive_path:
            return
        for r in range(first, last + 1):
            idx = self.proxy.index(r, 0, parent)
            if self.fs.filePath(self.proxy.mapToSource(idx)) == self.pending_edit:
                self.pending_edit = None
                QTimer.singleShot(60, lambda i=idx: self._edit_new(i))
                return

    def _edit_new(self, idx):
        v = self.current_view()
        v.selectionModel().select(idx, v.selectionModel().SelectionFlag.ClearAndSelect | v.selectionModel().SelectionFlag.Rows)
        v.setCurrentIndex(idx)
        v.scrollTo(idx)
        v.edit(idx)
