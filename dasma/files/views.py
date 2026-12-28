"""The two file views and drag & drop onto them.

Contains: FileListView (icon view), FileTreeView (details view), drop handling, double-click-on-the-name = rename.
Send this file for: selection behaviour, drag & drop, view settings, what a double-click does.
"""
from __future__ import annotations

import os

from PyQt6.QtCore import (QItemSelection, QItemSelectionModel, QModelIndex, QPoint,
                          QPointF, QRectF, QSize, QTimer, Qt, pyqtSignal)
from PyQt6.QtGui import QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QAbstractItemView, QFrame, QListView, QStyle, QStyleOptionViewItem, QTreeView

from dasma.files.archive_model import archive_mime_paths
from dasma.files.delegates import IconDelegate, NameEditDelegate
from dasma.files.rubber import RubberBandMixin
from dasma.files.roles import PATH_ROLE
from dasma.style import depth
from dasma.style.theme import col, sel_fill, theme
from dasma.widgets.scroll import SmoothScroll


def _drop_ok(e) -> bool:
    """Only real local files may be dropped here.  A web link (text/uri-list
    with no local file) must be refused at dragEnter: accepting it and then
    falling through to Qt's internal item-view drop handling OOM-killed the
    app (4.8 audit BUG-1)."""
    md = e.mimeData()
    return bool(archive_mime_paths(md)) or (
        md.hasUrls() and any(u.isLocalFile() for u in md.urls()))


def _handle_drop(view, e) -> bool:
    """Files dropped on a pane: the window moves/copies them (also across filesystems)."""
    md = e.mimeData()
    # archive entries first: their uri-list (when offered) points at the
    # pre-extracted cache copies, but the virtual paths extract properly
    paths = archive_mime_paths(md)
    if not paths and md.hasUrls():
        paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
    if not paths:
        return False
    dest = ""
    idx = view.indexAt(e.position().toPoint())
    if idx.isValid():
        p = idx.siblingAtColumn(0).data(PATH_ROLE)
        if p and os.path.isdir(p):
            dest = p
    copy = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
    e.setDropAction(Qt.DropAction.CopyAction)      # tells the source it is handled (no row removal)
    e.accept()
    view.dropped.emit(paths, dest, copy)
    return True


def _drag_enter(view, e):
    # Never super(): Qt's internal handling accepts mime we cannot use
    # (web URLs, text) and its drop path then blows up on our proxy model.
    if _drop_ok(e):
        e.acceptProposedAction()
    else:
        e.ignore()


def _drop(view, e):
    if not _handle_drop(view, e):
        e.ignore()          # external mime we refused: never Qt's model-move drop


def _rename_on_dblclick(view, e) -> bool:
    """Double-click on a file NAME renames it in place instead of opening it.  True = handled.
    A double-click anywhere else on the row (icon, other columns, empty space) still opens the item."""
    mods = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier
    if e.button() != Qt.MouseButton.LeftButton or (e.modifiers() & mods):
        return False
    allowed = view.rename_allowed
    if allowed is not None and not allowed():
        return False
    idx = view.name_at(e.position().toPoint())
    if not idx.isValid() or not (idx.flags() & Qt.ItemFlag.ItemIsEditable):
        return False                                 # e.g. search results: nothing to rename, so open as usual
    view.edit(idx)
    e.accept()
    return True


def _middle_press(view, e) -> bool:
    """Middle button: remember the item under it (the release emits middle_clicked); never changes the selection."""
    if e.button() != Qt.MouseButton.MiddleButton:
        return False
    view._mid_idx = view.indexAt(e.position().toPoint()).siblingAtColumn(0)
    e.accept()
    return True


def _middle_release(view, e) -> bool:
    if e.button() != Qt.MouseButton.MiddleButton:
        return False
    idx, view._mid_idx = getattr(view, "_mid_idx", None), None
    here = view.indexAt(e.position().toPoint()).siblingAtColumn(0)
    if idx is not None and idx.isValid() and here == idx:
        view.middle_clicked.emit(idx)
    e.accept()
    return True


def _ensure_view_focus(view):
    """A click in the files must leave keyboard focus here (Space = Quick
    Look, arrows) even if the window lost activation to Quick Look or a
    dialog: setFocus alone does nothing in an inactive window, which is
    how focus ended up nowhere after rubber-band/QL sequences (BUG-9)."""
    win = view.window()
    if win is not None and not win.isActiveWindow():
        win.activateWindow()
    if not view.hasFocus():
        view.setFocus(Qt.FocusReason.MouseFocusReason)


def _single_click_press(view, e):
    view._press_idx = (view.indexAt(e.position().toPoint()).siblingAtColumn(0)
                       if e.button() == Qt.MouseButton.LeftButton else None)


def _single_click_release(view, e):
    """Settings ▸ Behaviour ▸ "Open with a single click": a plain left click opens the item."""
    idx, view._press_idx = getattr(view, "_press_idx", None), None
    if not (view.single_click and idx is not None and idx.isValid()
            and e.button() == Qt.MouseButton.LeftButton and e.modifiers() == Qt.KeyboardModifier.NoModifier):
        return
    here = view.indexAt(e.position().toPoint()).siblingAtColumn(0)
    # selected-row count from ranges (selectedRows misses column-0-only
    # selections, which huge batched selections use)
    n_sel = sum(r.bottom() - r.top() + 1
                for r in view.selectionModel().selection())
    if here.isValid() and here == idx and n_sel <= 1:
        view.activated.emit(idx)


class DepthPaintMixin:
    """Soft hover (3.7.0) with no trace left behind (3.9.0).

    Every row that has ever been hovered keeps its own alpha in a dict and
    fades toward its target (1 for the row under the pointer, 0 for every
    other row) on one shared timer.  The old design remembered only the
    current row and the single previous row: a fast A->B->C sweep overwrote
    "previous" before A had finished fading, so A was never repainted and
    its wash stayed on screen as a trace.  Here a row leaves the dict only
    after a final repaint at alpha 0, so a residue is impossible.
    Scrolling, model resets and layout changes clear hover instantly (row
    numbers stop meaning the same file), with a full viewport repaint."""
    _hover_row = -1
    _hover_alphas = None      # row -> 0..1, only rows still visible/fading
    _hover_timer = None

    def hover_alpha(self, row: int) -> float:
        if not self._hover_alphas:
            return 0.0
        return self._hover_alphas.get(row, 0.0)

    def _hover_ensure(self):
        if self._hover_alphas is None:
            self._hover_alphas = {}
        if self._hover_timer is None:
            t = QTimer(self, interval=16)
            t.timeout.connect(self._hover_step)
            self._hover_timer = t
            # row identity changes under the pointer: drop hover, repaint all
            for bar in (self.verticalScrollBar(), self.horizontalScrollBar()):
                if bar is not None:
                    bar.valueChanged.connect(lambda _v: self._hover_clear())
            m = self.model()
            if m is not None:
                m.modelReset.connect(self._hover_clear)
                m.layoutChanged.connect(self._hover_clear)
                m.rowsRemoved.connect(lambda *_a: self._hover_clear())
                m.rowsInserted.connect(lambda *_a: self._hover_clear())

    def setModel(self, model):
        old = self.model()
        if old is not None and old is not model:
            for sig in (old.modelReset, old.layoutChanged,
                        old.rowsRemoved, old.rowsInserted):
                try:
                    sig.disconnect(self._hover_clear)
                except (TypeError, RuntimeError):
                    pass
        super().setModel(model)
        # keep the one hover timer (4.4.0 soak: orphaning it here leaked a
        # QTimer + closures on every model swap — search/archive/navigation)
        self._hover_alphas = {}
        self._hover_row = -1
        if self._hover_timer is not None:
            self._hover_timer.stop()
            m = self.model()
            if m is not None:
                m.modelReset.connect(self._hover_clear)
                m.layoutChanged.connect(self._hover_clear)
                m.rowsRemoved.connect(self._hover_clear)
                m.rowsInserted.connect(self._hover_clear)
        else:
            self._hover_ensure()

    def _hover_clear(self):
        """Instant, traceless: forget every alpha and repaint the viewport."""
        if self._hover_alphas:
            self._hover_alphas = {}
        self._hover_row = -1
        if self._hover_timer is not None:
            self._hover_timer.stop()
        self.viewport().update()

    def _hover_step(self):
        alphas = self._hover_alphas or {}
        step = 16.0 / 110.0           # full fade in ~110 ms, soft and fast
        done = []
        for row, a in list(alphas.items()):
            target = 1.0 if row == self._hover_row else 0.0
            a = min(target, a + step) if a < target else max(target, a - step)
            alphas[row] = a
            if self.model() is not None and 0 <= row < self.model().rowCount():
                self._depth_dirty(self.model().index(row, 0))
            if a == target and target == 0.0:
                done.append(row)      # repainted at 0 above: safe to forget
        for row in done:
            alphas.pop(row, None)
        if not alphas or all(a == (1.0 if r == self._hover_row else 0.0)
                             for r, a in alphas.items()):
            self._hover_timer.stop()

    def _hover_to(self, row: int):
        self._hover_ensure()
        if row == self._hover_row:
            return
        self._hover_row = row
        if row >= 0:
            self._hover_alphas.setdefault(row, 0.0)
        if self._hover_alphas and not self._hover_timer.isActive():
            self._hover_timer.start()
        self._hover_step()            # first frame now, not after 16 ms

    def _depth_rect(self, index):
        r = self.visualRect(index)
        if isinstance(self, QTreeView):                       # a list row is one piece across all columns
            r.setLeft(0)
            r.setRight(self.viewport().width())
        m = depth.margin("sel", depth.strength()) + 2
        return r.adjusted(-m, -m, m, m)

    def _depth_dirty(self, index) -> None:
        if index.isValid():
            self.viewport().update(self._depth_rect(index))

    def selectAll(self):
        """Ctrl+A.  Qt's selectAll selects every cell; at 10k rows that
        iterates 40k cells through the Python model's flags() and took
        ~0.5-2.5 s.  A huge folder selects column 0 in one range instead
        (row identity is range-based everywhere; the pill draws from
        column 0).  Small folders keep Qt's exact behaviour."""
        model = self.model()
        root = self.rootIndex()
        n = model.rowCount(root) if model is not None else 0
        if n <= 2000:
            super().selectAll()
            return
        sel = QItemSelection()
        sel.select(model.index(0, 0, root), model.index(n - 1, 0, root))
        self.selectionModel().select(
            sel, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def selectionChanged(self, selected, deselected):
        super().selectionChanged(selected, deselected)
        # Count from the ranges, never r.indexes(): materialising 40k indexes
        # for a 10k select-all cost ~1 s on its own (4.8 audit BUG-3).
        n = sum((r.bottom() - r.top() + 1) * (r.right() - r.left() + 1)
                for r in list(selected) + list(deselected))
        if n > 300:
            self.viewport().update()
            return
        for sel in (selected, deselected):
            for i in sel.indexes():
                self._depth_dirty(i)

    def currentChanged(self, current, previous):
        super().currentChanged(current, previous)
        # the keyboard-cursor ring must move with the current index
        self._depth_dirty(previous)
        self._depth_dirty(current)

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.viewport().update()          # keyboard cursor appears

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.viewport().update()          # …and goes away again

    def _depth_hover(self, pos) -> None:
        """Called on every mouse move: track the row under the pointer."""
        idx = self.indexAt(pos)
        self._hover_to(idx.row() if idx.isValid() else -1)

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self._hover_to(-1)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        # cells moved: a wash painted at the old geometry must not linger
        if self._hover_alphas:
            self.viewport().update()


class FileListView(DepthPaintMixin, RubberBandMixin, SmoothScroll, QListView):
    empty_context = pyqtSignal(QPoint)
    zoom_requested = pyqtSignal(int)
    spacing_requested = pyqtSignal(int)      # Ctrl + Shift + wheel: more / less space between the files
    middle_clicked = pyqtSignal(QModelIndex)
    dropped = pyqtSignal(list, str, bool)
    rename_allowed = None            # the pane sets a callable: False while renaming makes no sense (search, trash)
    single_click = False             # the pane sets this from the settings
    grouped = False                  # Group By is on for this folder (the pane sets it)
    _grid_state = None

    def dragEnterEvent(self, e):
        _drag_enter(self, e)

    def dragMoveEvent(self, e):
        if _drop_ok(e):
            super().dragMoveEvent(e)      # draws the drop indicator on the folder under the cursor
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        _drop(self, e)

    def __init__(self):
        super().__init__()
        self.setViewMode(QListView.ViewMode.IconMode)
        # Qt still wraps the fixed-width cells to the current viewport, but the cells
        # themselves no longer change width on every pixel of a window resize.
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setWrapping(True)
        self.setUniformItemSizes(True)
        self.setLayoutMode(QListView.LayoutMode.Batched)      # a huge folder lays out in slices: the window never freezes
        self.setBatchSize(300)
        self.setSpacing(0)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSelectionRectVisible(False)           # RubberBandMixin draws the band
        self.rb_tile = self._rb_tile
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setMouseTracking(True)
        self.delegate = IconDelegate(self)
        self.setItemDelegate(self.delegate)
        self.setGridSize(self.delegate.cell())
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self._smooth_init()
        self._rb_init()
        self._grid_pending = False                   # a resize came in while the cool-down was running
        self._grid_timer = QTimer(self, singleShot=True, interval=45)
        self._grid_timer.timeout.connect(self._grid_tick)
        theme.changed.connect(self._settle_grid)     # font / design change → re-measure the cells

    def fit_grid(self):
        """Fit grid cells to the viewport while keeping a stable, readable maximum."""
        self._settle_grid()

    def _settle_grid(self):
        """Files keep their size; the columns share the leftover width, so the GAPS between files stretch.
        A new column appears as soon as one more file (plus the minimum gap) fits in the row."""
        d = getattr(self, "delegate", None)
        if d is None:
            return
        # Qt lays the icons out inside the viewport *minus* the scrollbar's width (even while
        # the scrollbar is hidden) – use exactly that width, otherwise the last column wraps.
        reserve = self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None,
                                           self.verticalScrollBar())
        usable = self.maximumViewportSize().width() - reserve - 1
        if usable <= 0:
            return
        base = d.cell().width()                      # narrowest a cell may be
        columns = max(1, usable // base)             # as many columns as fit at that width …
        cell_width = max(base, usable // columns)    # … and the rest of the row is spread between them
        state = (self.grouped, columns, cell_width, d.cell().height(), base)
        if state == self._grid_state:
            return
        self._grid_state = state
        if self.grouped:
            # Grouped: every file reports its own size (the delegate pads the last file of a group so the next group
            # starts on a fresh row and adds the title band to the first row), so no fixed grid.
            d.cols, d.cell_w = columns, cell_width
            self.setUniformItemSizes(False)
            self.setGridSize(QSize())
        else:
            d.cols = d.cell_w = 0
            self.setUniformItemSizes(True)
            self.setGridSize(QSize(cell_width, d.cell().height()))
        self.doItemsLayout()

    def set_grouped(self, on: bool):
        if on != self.grouped:
            self.grouped = on
            self._grid_state = None
            self._settle_grid()

    def regroup(self):
        """The groups changed (files added / removed / re-sorted): measure every file again.  A view that is not on
        screen (the other view mode) waits until it is shown: measuring 50 000 hidden files took seconds."""
        if not self.grouped:
            return
        if not self.isVisible():
            self._regroup_pending = True
            return
        self._regroup_pending = False
        self.doItemsLayout()

    def showEvent(self, e):
        super().showEvent(e)
        if getattr(self, "_regroup_pending", False):
            self._regroup_pending = False
            QTimer.singleShot(0, self.doItemsLayout)

    def indexAt(self, pos: QPoint) -> QModelIndex:
        """An item only counts when the pointer is over its visible tile.  The gaps between files (which grow
        when the window is wide) behave like empty space: rubber-band selection starts there, a click clears the
        selection, a drop there goes to the current folder, and the hover highlight stays off."""
        idx = super().indexAt(pos)
        if not idx.isValid():
            return idx
        tile = self.delegate.tile(self.visualRect(idx))
        return idx if tile.contains(QPointF(pos)) else QModelIndex()

    def _rb_tile(self, cell):
        return self.delegate.tile(cell)

    def item_hit_at(self, pos: QPoint) -> QModelIndex:
        return self.indexAt(pos)

    def name_at(self, pos: QPoint) -> QModelIndex:
        """The item whose NAME TEXT is under the pointer (not its icon or the rest of the tile)."""
        idx = self.indexAt(pos)
        if not idx.isValid():
            return idx
        r = self.delegate.name_rect(self.visualRect(idx), idx.data(Qt.ItemDataRole.DisplayRole) or "")
        return idx if r.contains(QPointF(pos)) else QModelIndex()

    def mouseDoubleClickEvent(self, e):
        if self.single_click:                 # the first click already opened it; the second must not open another item
            e.accept()
            return
        if not _rename_on_dblclick(self, e):
            super().mouseDoubleClickEvent(e)

    def mouseMoveEvent(self, e):
        self._depth_hover(e.position().toPoint())
        if not self.rb_move(e):
            super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.rb_release(e) or _middle_release(self, e):
            return
        super().mouseReleaseEvent(e)
        _single_click_release(self, e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        t = getattr(self, "_grid_timer", None)
        if t is None:
            return
        # Live while the window is dragged (the gaps stretch with the mouse), but at most every ~30 ms.
        if t.isActive():
            self._grid_pending = True                # the cool-down's end will catch up with the last size
            return
        self._settle_grid()
        t.start()

    def _grid_tick(self):
        if self._grid_pending:
            self._grid_pending = False
            self._settle_grid()

    def mousePressEvent(self, e):
        if _middle_press(self, e):
            return
        if self.rb_press(e):                         # empty space or a gap between files: our rubber band
            _ensure_view_focus(self)
            return
        super().mousePressEvent(e)
        _ensure_view_focus(self)
        _single_click_press(self, e)


class FileTreeView(DepthPaintMixin, RubberBandMixin, SmoothScroll, QTreeView):
    zoom_requested = pyqtSignal(int)
    middle_clicked = pyqtSignal(QModelIndex)
    dropped = pyqtSignal(list, str, bool)
    rename_allowed = None            # the pane sets a callable: False while renaming makes no sense (search, trash)
    single_click = False             # the pane sets this from the settings
    grouped = False

    def dragEnterEvent(self, e):
        _drag_enter(self, e)

    def dragMoveEvent(self, e):
        if _drop_ok(e):
            super().dragMoveEvent(e)      # draws the drop indicator on the folder under the cursor
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        _drop(self, e)

    def set_grouped(self, on: bool):
        if on != self.grouped:
            self.grouped = on
            self.setUniformRowHeights(not on)        # the first row of a group is taller (title band)
            self.doItemsLayout()

    def regroup(self):
        if not self.grouped:
            return
        if not self.isVisible():                 # measured when it is shown (see FileListView.regroup)
            self._regroup_pending = True
            return
        self._regroup_pending = False
        self.relayout()

    def relayout(self):
        self.doItemsLayout()

    def showEvent(self, e):
        super().showEvent(e)
        if getattr(self, "_regroup_pending", False):
            self._regroup_pending = False
            QTimer.singleShot(0, self.relayout)

    def __init__(self):
        super().__init__()
        self.setRootIsDecorated(False)
        self.setItemsExpandable(False)
        self.setAllColumnsShowFocus(False)  # drawRow pill marks selection; Qt focus row paints navy
        self.setUniformRowHeights(True)
        self.setIconSize(QSize(28, 28))
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSortingEnabled(False)
        self.setItemDelegate(NameEditDelegate(self))
        self.header().setSectionsClickable(True)
        self.header().setStretchLastSection(False)
        self._smooth_init()
        self._rb_init()

    def drawRow(self, painter, option, index):
        """Expressive rows: hover is a tonal pill; a contiguous multi-selection
        becomes one connected group (large outer corners, small inner corners,
        2px gaps) — the signature M3 Expressive segmented shape."""
        from dasma.style import expressive as ex
        sm = self.selectionModel()
        sel = bool(sm is not None and sm.isSelected(index))
        # 3.7.0 (user): hover back, but only a very soft fast tonal wash —
        # no frame, no outline; selected+hover = selection + extra wash.
        ha = self.hover_alpha(index.row())
        if ha > 0:
            from dasma.style.theme import col as _col
            wash = _col("fg"); wash.setAlphaF(0.055 * ha)
            r = QRectF(option.rect).adjusted(6, 1, -6, -1)
            painter.save(); painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(wash)
            painter.drawRoundedRect(r, min(r.height() / 2, 20.0), min(r.height() / 2, 20.0))
            painter.restore()
        if sel:
            r = QRectF(option.rect).adjusted(6, 1, -6, -1)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if True:
                model = index.model()
                row = index.row()
                above = bool(sm.isSelected(model.index(row - 1, 0))) if row > 0 else False
                below = bool(sm.isSelected(model.index(row + 1, 0))) if row + 1 < model.rowCount() else False
                big, small = min(r.height() / 2, 20.0), 5.0
                tl = tr = small if above else big
                bl = br = small if below else big
                ex.fill(painter, ex.corner_path(r, tl, tr, br, bl), sel_fill())
            painter.restore()
        super().drawRow(painter, option, index)
        # Keyboard cursor (4.8 BUG-5): the current row gets a soft Material
        # ring while the view has focus — without it Ctrl+arrows move an
        # invisible cursor and Ctrl+Space toggles an unseen item.  On a
        # selected row the ring uses the on-container tone so it still reads.
        cur = self.currentIndex()
        if self.hasFocus() and cur.isValid() and cur.row() == index.row() \
                and cur.parent() == index.parent():
            r = QRectF(option.rect).adjusted(7, 2, -7, -2)
            ring = col("on_primary_container" if sel else "primary")
            ring.setAlphaF(0.85 if sel else 0.75)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not sel:
                wash = col("primary"); wash.setAlphaF(0.08)
                painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(wash)
                painter.drawRoundedRect(r, min(r.height() / 2, 19.0), min(r.height() / 2, 19.0))
            painter.setPen(QPen(ring, 2.0)); painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(r, min(r.height() / 2, 19.0), min(r.height() / 2, 19.0))
            painter.restore()

    def name_at(self, pos: QPoint) -> QModelIndex:
        """The item whose NAME TEXT (first column) is under the pointer — not the icon, not the empty space
        to the right of the name, not the other columns."""
        idx = self.indexAt(pos)
        if not idx.isValid() or idx.column() != 0:
            return QModelIndex()
        text = idx.data(Qt.ItemDataRole.DisplayRole) or ""
        opt = QStyleOptionViewItem()
        opt.initFrom(self.viewport())
        opt.font = self.font()
        opt.fontMetrics = self.fontMetrics()
        opt.rect = self.visualRect(idx)
        opt.decorationSize = self.iconSize()
        opt.features = (QStyleOptionViewItem.ViewItemFeature.HasDisplay
                        | QStyleOptionViewItem.ViewItemFeature.HasDecoration)
        opt.text = text
        tr = self.style().subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, self.viewport())
        w = min(tr.width(), QFontMetrics(self.font()).horizontalAdvance(text) + 12)
        return idx if (tr.left() <= pos.x() <= tr.left() + w and tr.top() <= pos.y() <= tr.bottom()) else QModelIndex()

    def mouseDoubleClickEvent(self, e):
        if self.single_click:                 # the first click already opened it; the second must not open another item
            e.accept()
            return
        if not _rename_on_dblclick(self, e):
            super().mouseDoubleClickEvent(e)

    def mouseMoveEvent(self, e):
        self._depth_hover(e.position().toPoint())
        if not self.rb_move(e):
            super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.rb_release(e) or _middle_release(self, e):
            return
        super().mouseReleaseEvent(e)
        _single_click_release(self, e)

    def mousePressEvent(self, e):
        if _middle_press(self, e):
            return
        if self.rb_press(e):
            _ensure_view_focus(self)
            return
        super().mousePressEvent(e)
        _ensure_view_focus(self)
        _single_click_press(self, e)
