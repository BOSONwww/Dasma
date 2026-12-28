"""Tool tiles on the Tools tab.

Contains: ToolCard (one tool), AddToolCard (the "add a tool" tile),
CardGrid (the responsive grid of tiles).
Send this file for: the look of the tool grid.
"""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, QVariantAnimation, Qt
from PyQt6.QtGui import QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QAbstractButton, QWidget

from dasma.style.icons import mat
from dasma.style import expressive as ex
from dasma.style.theme import R, body_font, col, display_font, mix, theme


class _BaseCard(QAbstractButton):
    """A compact tonal tile: cookie icon chip, title, one elided desc line,
    and — when something is missing — the need, on the card itself."""

    def __init__(self, title: str, desc: str, icon: str, lacks=(), hint: str = ""):
        super().__init__()
        self.title, self.desc, self.icon = title, desc, icon
        self.lacks = list(lacks)
        self.hint = hint
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(title)
        self._h = 0.0
        self._ah = QVariantAnimation(self, duration=160)
        self._ah.valueChanged.connect(self._hover)
        theme.changed.connect(self.update)

    def _hover(self, v):
        self._h = float(v)
        self.update()

    def _go(self, t: float):
        self._ah.stop()
        self._ah.setStartValue(self._h)
        self._ah.setEndValue(t)
        self._ah.start()

    def enterEvent(self, e):
        self._go(1.0)

    def leaveEvent(self, e):
        self._go(0.0)

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.update()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.update()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            e.accept()
            return
        super().keyPressEvent(e)      # Space press/release is built in

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        fill = mix(col("btn"), col("surface_highest"), self._h * 0.7)
        if self.isDown():
            fill = mix(fill, col("surface_highest"), 0.6)
        ex.fill(p, ex.corner_path(r, R(24), R(24), R(24), R(24)), fill)
        if self.hasFocus():
            p.setPen(QPen(col("accent"), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(1.5, 1.5, -1.5, -1.5), R(23), R(23))
        if self.lacks:
            p.setOpacity(0.75)
        chip = QRectF(r.left() + 14, r.center().y() - 22, 44, 44)
        ex.fill(p, ex.cookie_path(chip, lobes=9, depth=0.055), col("primary_container"))
        p.drawPixmap(QPointF(chip.center().x() - 11, chip.center().y() - 11),
                     mat(self.icon, col("on_primary_container"), 22))
        x = chip.right() + 12
        w = max(10, int(r.right() - x - 14))
        f1, f2 = display_font(16, 600), body_font(12)
        ty = r.top() + (10 if self.lacks else 17)
        p.setFont(f1)
        p.setPen(col("fg"))
        p.drawText(QRectF(x, ty, w, 22),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   QFontMetrics(f1).elidedText(self.title, Qt.TextElideMode.ElideRight, w))
        p.setFont(f2)
        p.setPen(col("fg_dim"))
        p.drawText(QRectF(x, ty + 23, w, 18),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   QFontMetrics(f2).elidedText(self.desc, Qt.TextElideMode.ElideRight, w))
        if self.lacks:
            p.setOpacity(1.0)
            p.setPen(col("error"))
            need = f"Needs {', '.join(self.lacks)}"
            if self.hint:
                need += f" · sudo pacman -S {self.hint}"
            p.drawText(QRectF(x, ty + 42, w, 18),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       QFontMetrics(f2).elidedText(need, Qt.TextElideMode.ElideRight, w))
        p.end()


class ToolCard(_BaseCard):
    """One tile on the Tools home page."""

    def __init__(self, cls):
        super().__init__(cls.title, cls.desc, cls.icon, cls.missing(), cls.hint)
        self.cls = cls


class AddToolCard(_BaseCard):
    """The add-a-tool entry, as a tile in the grid like everything else."""

    def __init__(self):
        super().__init__("Add a tool", "Describe it — an AI writes the code", "add")


class CardGrid(QWidget):
    GAP, MINW, CH = 10, 280, 82

    def __init__(self):
        super().__init__()
        self.cards: list = []

    def add(self, w):
        w.setParent(self)
        self.cards.append(w)
        w.show()
        self._relayout()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._relayout()

    def _relayout(self):
        n, W = len(self.cards), max(self.width(), 1)
        if not n:
            self.setFixedHeight(0)
            return
        cols = max(1, (W + self.GAP) // (self.MINW + self.GAP))
        cw = (W - self.GAP * (cols - 1)) / cols
        for i, c in enumerate(self.cards):
            r, k = divmod(i, cols)
            c.setGeometry(int(k * (cw + self.GAP)), r * (self.CH + self.GAP), int(cw), self.CH)
        self.setFixedHeight(-(-n // cols) * (self.CH + self.GAP) - self.GAP)
