"""A thin drag handle on the inner edge of the sidebar: drag to make Places wider or narrower.

Contains: SidebarGrip.  It floats above the window (no layout space of its own), follows the sidebar by itself and
only reports the wanted width; the window applies and saves it.  Double-click = back to the default width.
Send this file for: the sidebar resize handle.
"""
from __future__ import annotations

from PyQt6.QtCore import QEvent, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QPainter
from PyQt6.QtWidgets import QWidget

from dasma.style.theme import col, theme

GRIP_W = 10


class SidebarGrip(QWidget):
    resized = pyqtSignal(int)          # wanted sidebar width while dragging
    finished = pyqtSignal(int)         # width when the button is released (or after a double-click reset)
    reset = pyqtSignal()

    def __init__(self, parent: QWidget, sidebar: QWidget):
        super().__init__(parent)
        self.sidebar = sidebar
        self.setFixedWidth(GRIP_W)
        self.setCursor(Qt.CursorShape.SplitHCursor)
        self.setMouseTracking(True)
        self.setAccessibleName("Drag to resize Places  •  double-click to reset")
        self.hover = self.drag = False
        self._x0 = self._w0 = 0
        sidebar.installEventFilter(self)
        self.place()

    def place(self):
        g = self.sidebar.geometry()
        gap = theme.d["gap"]
        if theme.d["sidebar_side"] == "right":
            cx = g.left() - gap / 2
        else:
            cx = g.right() + 1 + gap / 2
        self.setGeometry(int(cx - GRIP_W / 2), g.top(), GRIP_W, g.height())
        self.raise_()

    def eventFilter(self, obj, e):
        if obj is self.sidebar and e.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show):
            self.place()
        return False

    def paintEvent(self, _):
        if not (self.hover or self.drag):
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = col("accent")
        c.setAlphaF(0.9 if self.drag else 0.55)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        h = min(56.0, self.height() * 0.5)
        p.drawRoundedRect(QRectF((self.width() - 4) / 2, (self.height() - h) / 2, 4, h), 2, 2)

    def enterEvent(self, e):
        self.hover = True
        self.update()

    def leaveEvent(self, e):
        self.hover = False
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.drag = True
            self._x0, self._w0 = int(e.globalPosition().x()), self.sidebar.width()
            self.update()

    def mouseMoveEvent(self, e):
        if self.drag:
            dx = int(e.globalPosition().x()) - self._x0
            self.resized.emit(self._w0 + (-dx if theme.d["sidebar_side"] == "right" else dx))

    def mouseReleaseEvent(self, e):
        if self.drag:
            self.drag = False
            self.update()
            self.finished.emit(self.sidebar.width())

    def mouseDoubleClickEvent(self, e):
        self.reset.emit()
