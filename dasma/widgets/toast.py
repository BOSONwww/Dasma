"""The small message that fades in at the bottom of the window.

Contains: Toast.
Send this file for: how notifications look.
"""
from __future__ import annotations

from PyQt6.QtCore import QRectF, QTimer, Qt
from PyQt6.QtGui import QPainter
from PyQt6.QtWidgets import QLabel

from dasma.style import expressive as ex
from dasma.style.theme import col, ui_font


class Toast(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.setFont(ui_font(12))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.duration = 3200                       # ms (Settings ▸ General)
        self.t = QTimer(self, singleShot=True)
        self.t.timeout.connect(self.hide)
        self.hide()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # M3 snackbar: inverseSurface pill, inverseOnSurface text
        ex.fill(p, ex.pill_path(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)),
                col("inverse_surface"))
        p.setFont(self.font())
        p.setPen(col("inverse_on_surface"))
        p.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, self.text())

    def say(self, msg: str):
        self.setStyleSheet("QLabel { background:transparent; padding:7px 18px; }")
        self.setText(msg)
        self.adjustSize()
        par = self.parentWidget()
        x = (par.width() - self.width()) // 2
        y = par.height() - self.height() - 18
        stack = getattr(par, "_corner_stack", None)         # 3.5: never under the corner cards
        if stack is not None:
            b = stack.bounds()
            if not b.isEmpty() and x + self.width() > b.left() - 10 and y + self.height() > b.top() - 10:
                x = max(8, b.left() - self.width() - 12)    # slide left of the stack
                if x + self.width() > b.left() - 10:        # too narrow: sit above it instead
                    x = max(8, par.width() - self.width() - 16)
                    y = max(8, b.top() - self.height() - 10)
        self.move(x, y)
        self.show()
        self.raise_()
        self.t.start(self.duration)
