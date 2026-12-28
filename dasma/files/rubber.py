"""Our own rubber-band (drag a rectangle on empty space to select), for the icon view and the details view.

Contains: RubberBandMixin.  Qt's built-in band toggles items back and forth with Ctrl held (the cause of "my selection
jumped"), cannot be drawn rounded and starts nothing when Ctrl is down on empty space.  This one:
  • plain drag            → selects exactly what the rectangle touches
  • Ctrl / Shift + drag   → keeps what was selected before and ADDS what the rectangle touches (nothing ever drops)
  • rounded, thin border  → drawn in the accent colour; follows the view while it scrolls (also auto-scrolls near the edges)
Send this file for: rubber-band selection (the rectangle's look and behaviour).
"""
from __future__ import annotations

from PyQt6.QtCore import QModelIndex, QPoint, QRect, QRectF, QTimer, Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtCore import QItemSelection, QItemSelectionModel

from dasma.style.theme import theme

EDGE = 28          # px from the viewport edge where dragging starts to scroll
MOVE_MIN = 3       # px before a press on empty space counts as a drag


class RubberBandMixin:
    """Put BEFORE the Qt view in the bases; call _rb_init() at the end of __init__.
    The view's mouse handlers call rb_press / rb_move / rb_release first and return when they say True."""
    rb_tile = None            # optional callable(QRect visualRect) -> QRectF: the part of a cell that really counts (icon view)

    def _rb_init(self):
        self._rb = None                      # dict while a band is being dragged
        self._rb_timer = QTimer(self, interval=30)
        self._rb_timer.timeout.connect(self._rb_autoscroll)

    # ── events ──
    def rb_press(self, e) -> bool:
        if e.button() != Qt.MouseButton.LeftButton or self.indexAt(e.position().toPoint()).isValid():
            return False
        add = bool(e.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier))
        sm = self.selectionModel()
        base = QItemSelection(sm.selection()) if (add and sm is not None) else QItemSelection()
        if not add:
            self.clearSelection()
        pos = e.position().toPoint()
        sb_h, sb_v = self.horizontalScrollBar().value(), self.verticalScrollBar().value()
        self._rb = {"origin": pos, "scroll0": (sb_h, sb_v), "cur": pos, "base": base, "active": False, "last": None}
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        e.accept()
        return True

    def rb_move(self, e) -> bool:
        rb = self._rb
        if rb is None:
            return False
        rb["cur"] = e.position().toPoint()
        if not rb["active"] and (rb["cur"] - rb["origin"]).manhattanLength() >= MOVE_MIN:
            rb["active"] = True
            self._rb_timer.start()
        if rb["active"]:
            self._rb_update()
        e.accept()
        return True

    def rb_release(self, e) -> bool:
        if self._rb is None or e.button() != Qt.MouseButton.LeftButton:
            return False
        self._rb = None
        self._rb_timer.stop()
        self.viewport().update()
        e.accept()
        return True

    # ── geometry ──
    def _rb_rect(self) -> QRect:
        """The band in viewport coordinates; its anchor moves with the content while the view scrolls."""
        rb = self._rb
        h0, v0 = rb["scroll0"]
        o = rb["origin"] - QPoint(self.horizontalScrollBar().value() - h0, self.verticalScrollBar().value() - v0)
        vp = self.viewport().rect()
        c = QPoint(min(max(rb["cur"].x(), 0), vp.width() - 1), min(max(rb["cur"].y(), -100000), 100000))
        return QRect(o, c).normalized()

    def _rb_hits(self, rect: QRect) -> list[QModelIndex]:
        m = self.model()
        if m is None:
            return []
        root = self.rootIndex()
        n = m.rowCount(root)
        if n == 0:
            return []

        def vr(r):
            return self.visualRect(m.index(r, 0, root))

        lo, hi = 0, n                              # first row whose bottom reaches the band (rows run top → bottom)
        while lo < hi:
            mid = (lo + hi) // 2
            if vr(mid).bottom() < rect.top():
                lo = mid + 1
            else:
                hi = mid
        out = []
        f = QRectF(rect)
        for r in range(lo, n):
            rr = vr(r)
            if rr.top() > rect.bottom():
                break
            if self.rb_tile is not None:
                hit = self.rb_tile(rr).intersects(f)
            else:
                hit = rr.bottom() >= rect.top()
            if hit:
                out.append(m.index(r, 0, root))
        return out

    def _rb_update(self):
        rb = self._rb
        rect = self._rb_rect()
        key = (rect.x(), rect.y(), rect.width(), rect.height())
        self.viewport().update()
        if key == rb["last"]:
            return
        rb["last"] = key
        sel = QItemSelection(rb["base"])
        hits = self._rb_hits(rect)
        for idx in hits:
            sel.select(idx, idx)
        flags = QItemSelectionModel.SelectionFlag.ClearAndSelect
        if len(hits) <= 2000:
            flags |= QItemSelectionModel.SelectionFlag.Rows
        # huge band: column-0 only, or Qt iterates every cell (BUG-3)
        self.selectionModel().select(sel, flags)

    def _rb_autoscroll(self):
        rb = self._rb
        if rb is None or not rb["active"]:
            return
        vp = self.viewport().rect()
        y = rb["cur"].y()
        dy = 0
        if y < EDGE:
            dy = -max(4, (EDGE - y) // 2)
        elif y > vp.height() - EDGE:
            dy = max(4, (y - (vp.height() - EDGE)) // 2)
        if dy:
            sb = self.verticalScrollBar()
            g = getattr(self, "_ss", None)
            if g is not None and g.active:
                g.jump(sb.value() + dy)            # stop the wheel glide so it does not fight the drag
            else:
                sb.setValue(sb.value() + dy)
            rb["last"] = None
            self._rb_update()

    # ── painting ──
    def paintEvent(self, e):
        super().paintEvent(e)
        rb = self._rb
        if rb is None or not rb["active"]:
            return
        r = QRectF(self._rb_rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if r.width() < 2 or r.height() < 2:
            return
        acc = QColor(theme.c["accent"])
        fill, line = QColor(acc), QColor(acc)
        fill.setAlpha(46)
        line.setAlpha(235)
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(fill)
        pen = p.pen()
        pen.setColor(line)
        pen.setWidthF(1.0)
        p.setPen(pen)
        rad = min(10.0 * theme.d["radius"], r.width() / 2, r.height() / 2)
        p.drawRoundedRect(r, rad, rad)
        p.end()
