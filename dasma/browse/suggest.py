"""Address completion (3.4.0, Chrome-omnibox style — NOT search).

Clicking the empty space after the location pills turns the bar into an
address field: the current path appears, he types the continuation, and
this popup guesses where he is going — child folders/files of the typed
folder first, then recent locations that match.  Full search is a
different thing and lives behind the search icon (browse/pane.py).

Contains: path_suggestions() (what matches the typed text), SuggestBox
(the popup under the address field, drawn inside the window so it
behaves the same on Wayland and X11).
"""
from __future__ import annotations

import os

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QFontMetricsF, QPainter
from PyQt6.QtWidgets import QFrame, QWidget

from dasma.style.icons import mat
from dasma.style.theme import body_font, col, theme


def path_suggestions(text: str, hidden: bool, base: str = "",
                     recents: list[str] | None = None,
                     limit: int = 60) -> list[tuple[str, bool, str]]:
    """(path, is_dir, tag) guesses for the typed address.

    Children of the typed folder whose names start with the typed tail
    (folders first), then recent locations whose name/path matches.
    Relative text is read against `base` (the current folder)."""
    if not text:
        return []
    exp = os.path.expanduser(text)
    if not exp.startswith("/"):
        if not base:
            return []
        exp = os.path.join(base, exp)
    folder, _, prefix = exp.rpartition("/")
    folder = folder or "/"
    pl = prefix.lower()
    out: list[tuple[str, bool, str]] = []
    seen: set[str] = set()
    try:
        with os.scandir(folder) as it:
            for e in it:
                n = e.name
                if n.startswith(".") and not hidden and not prefix.startswith("."):
                    continue
                if pl and not n.lower().startswith(pl):
                    continue
                try:
                    d = e.is_dir()
                except OSError:
                    d = False
                out.append((e.path, d, ""))
                seen.add(os.path.normpath(e.path))
                if len(out) >= limit:
                    break
    except OSError:
        pass
    out.sort(key=lambda t: (not t[1], os.path.basename(t[0]).lower()))
    # Recent locations that match the tail (Chrome guesses from history).
    if recents and pl:
        for r in recents:
            rp = os.path.normpath(os.path.expanduser(r))
            if rp in seen or not os.path.isdir(rp):
                continue
            name = os.path.basename(rp).lower()
            if name.startswith(pl):      # prefix only — substring matches read as noise (D25)
                out.append((rp, True, "Recent"))
                seen.add(rp)
                if len(out) >= limit:
                    break
    return out


class SuggestBox(QFrame):
    """Address guesses under the field: name first, full path dimmed,
    selected row in primary-container, hover in surface-high.  NoFocus —
    the field keeps the keyboard at all times (no focus traps)."""
    chosen = pyqtSignal(str)
    ROW, MAXROWS = 38, 8

    def __init__(self, parent):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.items: list[tuple[str, bool, str]] = []
        self.sel = self.hover = -1
        self.top = 0
        self.hide()
        theme.changed.connect(self.update)

    def set_items(self, items):
        # Normalise old 2-tuples, keep selection reset on every new list.
        self.items = [(i[0], i[1], i[2] if len(i) > 2 else "") for i in items]
        self.sel = self.hover = -1
        self.top = 0
        self.setFixedHeight(min(len(self.items), self.MAXROWS) * self.ROW + 12)
        self.update()

    def place(self, field: QWidget, host: QWidget):
        self.setFixedWidth(max(320, field.width()))
        self.move(field.mapTo(host, QPoint(0, field.height() + 6)))
        self.raise_()

    def current(self) -> str | None:
        return self.items[self.sel][0] if 0 <= self.sel < len(self.items) else None

    def move_sel(self, d: int):
        n = len(self.items)
        if not n:
            return
        # Cycle through the rows and back to "no selection" (-1), so
        # Up past the first guess returns to exactly what was typed.
        order = [-1] + list(range(n))
        i = order.index(self.sel) if self.sel in order else 0
        self.sel = order[(i + d) % len(order)]
        if self.sel >= 0:
            if self.sel < self.top:
                self.top = self.sel
            elif self.sel >= self.top + self.MAXROWS:
                self.top = self.sel - self.MAXROWS + 1
        self.update()

    def _row_at(self, y: float) -> int:
        if y < 6:
            return -1
        i = int((y - 6) // self.ROW) + self.top
        return i if 0 <= i < len(self.items) else -1

    def wheelEvent(self, e):
        step = -1 if e.angleDelta().y() > 0 else 1
        self.top = max(0, min(max(0, len(self.items) - self.MAXROWS), self.top + step))
        self.update()

    def mouseMoveEvent(self, e):
        i = self._row_at(e.position().y())
        if i != self.hover:
            self.hover = i
            self.setCursor(Qt.CursorShape.PointingHandCursor if i >= 0
                           else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, e):
        self.hover = -1
        self.update()

    def mousePressEvent(self, e):
        i = self._row_at(e.position().y())
        if i >= 0:
            e.accept()
            self.chosen.emit(self.items[i][0])

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col("surface_container_high"))
        p.drawRoundedRect(rect, 18, 18)
        name_font = body_font(13.5, 500)
        path_font = body_font(11.5, 300)
        nfm, pfm = QFontMetricsF(name_font), QFontMetricsF(path_font)
        w = self.width()
        # when every row shares one parent (the typed folder), repeating it
        # on each row is noise — the field already shows it (D25)
        parents = {os.path.dirname(i[0].rstrip("/")) or "/" for i in self.items}
        common_parent = parents.pop() if len(parents) == 1 else None
        for row in range(self.MAXROWS):
            i = row + self.top
            if i >= len(self.items):
                break
            path, isdir, tag = self.items[i]
            r = QRectF(6, 6 + row * self.ROW, w - 12 - (8 if len(self.items) > self.MAXROWS else 0),
                       self.ROW - 2)
            if i == self.sel:
                bg, fg, dim = col("primary_container"), col("on_primary_container"), col("on_primary_container")
                dim.setAlphaF(0.72)
            elif i == self.hover:
                bg, fg, dim = col("surface_highest"), col("on_surface"), col("on_surface_variant")
            else:
                bg, fg, dim = None, col("on_surface"), col("on_surface_variant")
            if bg is not None:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(bg)
                p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
            # icon in a quiet circle, concentric with the pill row
            chip = QRectF(r.left() + 4, r.center().y() - 13, 26, 26)
            chip_bg = col("surface_container") if i != self.sel else col("primary")
            if i == self.sel:
                chip_bg.setAlphaF(0.35)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(chip_bg)
            p.drawEllipse(chip)
            p.drawPixmap(QPointF(chip.center().x() - 8, chip.center().y() - 8),
                         mat("folder" if isdir else "file", fg, 16))
            name = os.path.basename(path.rstrip("/")) or path
            if isdir:
                name += "/"
            x = r.left() + 40
            tag_w = 0
            if tag:
                tag_w = pfm.horizontalAdvance(tag) + 18
                tr = QRectF(r.right() - tag_w - 6, r.center().y() - 10, tag_w, 20)
                tb = col("secondary_container"); tb.setAlphaF(0.9)
                p.setBrush(tb)
                p.drawRoundedRect(tr, 10, 10)
                p.setFont(path_font)
                p.setPen(col("on_secondary_container"))
                p.drawText(tr, Qt.AlignmentFlag.AlignCenter, tag)
            avail = r.right() - x - tag_w - 14
            name_w = min(nfm.horizontalAdvance(name), avail * 0.55)
            p.setFont(name_font)
            p.setPen(fg)
            p.drawText(QRectF(x, r.top(), name_w + 4, r.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       nfm.elidedText(name, Qt.TextElideMode.ElideRight, name_w + 4))
            parent = os.path.dirname(path.rstrip("/")) or "/"
            if parent == common_parent:
                parent = ""
            elif parent.startswith(os.path.expanduser("~")):
                parent = "~" + parent[len(os.path.expanduser("~")):]
            p.setFont(path_font)
            p.setPen(dim)
            p.drawText(QRectF(x + name_w + 10, r.top(), max(0, avail - name_w - 10), r.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       pfm.elidedText(parent, Qt.TextElideMode.ElideMiddle,
                                      max(0, avail - name_w - 10)))
        if len(self.items) > self.MAXROWS:
            span = self.MAXROWS * self.ROW
            h = max(16, span * self.MAXROWS / len(self.items))
            y = 6 + (span - h) * self.top / (len(self.items) - self.MAXROWS)
            c = col("on_surface_variant")
            c.setAlphaF(0.5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(QRectF(w - 9, y, 3, h), 1.5, 1.5)
        p.end()
