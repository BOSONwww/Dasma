"""Small themed controls shared by the tool forms and Quick Look.

Contains: qbtn() (text button), IconBtn / ibtn() (icon-only button with a tooltip), edit() (line edit),
Combo (drop-down), Check (checkbox).
These names are also promised to custom tools (see tools/prompt.py).
Send this file for: look of these controls.
"""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QAbstractButton, QComboBox, QLineEdit, QPushButton, QSizePolicy

from dasma.style.icons import mat
from dasma.style.theme import col, mono_font, theme


# ── small themed widgets used by the tool forms ─────────────────────────────
def edit(text: str = "", placeholder: str = "") -> QLineEdit:
    e = QLineEdit(text)
    e.setObjectName("tf")
    e.setPlaceholderText(placeholder)
    e.setMinimumWidth(0)                      # narrow windows: shrink, never clip the card
    e.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return e


class Combo(QComboBox):
    def __init__(self, items=(), current: str | None = None):
        super().__init__()
        self.setObjectName("tf")
        self.addItems(list(items))
        if current is not None:
            self.setCurrentText(current)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMaximumWidth(420)
        self.setMinimumWidth(90)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(10)

    def wheelEvent(self, e):                      # scrolling the form must not change values
        if self.hasFocus():
            super().wheelEvent(e)
        else:
            e.ignore()

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.drawPixmap(QPointF(self.width() - 22, (self.height() - 14) / 2), mat("arrow_down", col("fg"), 14))
        p.end()


class Check(QAbstractButton):
    def __init__(self, text: str, checked: bool = False):
        super().__init__()
        self.setText(text)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(text)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self.update)

    def sizeHint(self):
        return QSize(28 + QFontMetrics(mono_font(12)).horizontalAdvance(self.text()) + 4, 26)

    def minimumSizeHint(self):
        return QSize(60, 26)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(1, (self.height() - 18) / 2, 18, 18)
        on = self.isChecked()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col("accent") if on else col("btn_hover"))
        p.drawRoundedRect(box, 5, 5)
        if on:
            p.drawPixmap(QPointF(box.left() + 2, box.top() + 2), mat("check", col("on_accent"), 14))
        if self.hasFocus():
            p.setPen(QPen(col("accent"), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75), 8, 8)
        p.setPen(col("fg"))
        p.setFont(mono_font(12))
        avail = max(10, self.width() - 32)
        p.drawText(QRectF(28, 0, avail, self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   QFontMetrics(mono_font(12)).elidedText(
                       self.text(), Qt.TextElideMode.ElideRight, avail))


def qbtn(text: str, fn=None, primary: bool = False, checkable: bool = False) -> QPushButton:
    b = QPushButton(text)
    b.setObjectName("trun" if primary else "tbtn")
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b.setCheckable(checkable)
    if fn is not None:
        b.clicked.connect(lambda _=False: fn())
    return b


class IconBtn(QAbstractButton):
    """Toolbar button that shows an icon only (the name is its accessible name;
    the app has no tooltips)."""

    def __init__(self, icon: str, tip: str = "", primary: bool = False, checkable: bool = False, size: int = 18):
        super().__init__()
        self.icon, self.primary, self.isz, self._hov = icon, primary, size, False
        self.setCheckable(checkable)
        self.setAccessibleName(tip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(38, 34)
        theme.changed.connect(self.update)

    def set_icon(self, name: str):
        self.icon = name
        self.update()

    def enterEvent(self, e):
        self._hov = True
        self.update()

    def leaveEvent(self, e):
        self._hov = False
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.4)
        # M3 state layers (3.7.0): hover is a quiet wash, checked is a
        # container fill, only the one primary action is full accent
        if self.primary:
            bg, fg = col("accent"), col("on_accent")
        elif self.isChecked():
            bg, fg = col("primary_container"), col("on_primary_container")
        elif self._hov:
            bg, fg = col("surface_highest"), col("fg")
        else:
            bg, fg = col("btn_hover"), col("fg")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        r = min(12.0, self.height() / 2)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), r, r)
        p.drawPixmap(QPointF((self.width() - self.isz) / 2, (self.height() - self.isz) / 2),
                     mat(self.icon, fg, self.isz))


def ibtn(icon: str, tip: str = "", fn=None, primary: bool = False, checkable: bool = False) -> IconBtn:
    b = IconBtn(icon, tip, primary, checkable)
    if fn is not None:
        b.clicked.connect(lambda _=False: fn())
    return b
