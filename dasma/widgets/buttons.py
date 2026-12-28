"""Toolbar buttons.

Contains: HoverButton (animated icon button used all over the toolbar), ToolGroup (rounded group behind
a set of buttons).
Send this file for: how toolbar buttons look / animate.
"""
from __future__ import annotations

from PyQt6.QtCore import QEasingCurve, QPointF, QRectF, QVariantAnimation, Qt
from PyQt6.QtGui import QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QAbstractButton, QFrame

from dasma.style.icons import mat
from dasma.style.theme import R, body_font, col, mix, theme


def _focus_ring(p: QPainter, rect: QRectF, radius: float):
    """Soft Material ring for keyboard focus (never for mouse hover)."""
    ring = col("primary")
    ring.setAlphaF(0.8)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(ring, 2.0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(rect.adjusted(1.5, 1.5, -1.5, -1.5), radius, radius)
    p.restore()


class HoverButton(QAbstractButton):
    """Flat toolbar button: animated hover colour + press squish."""

    def __init__(self, icon: str, size=18, w=30, h=30, radius=8, bg: str | None = "btn",
                 fg="fg", sides="all", icon_dy=0, parent=None):
        super().__init__(parent)
        self.icon_name, self.isize, self.radius = icon, size, radius
        self.bgkey, self.fgkey, self.sides, self.icon_dy = bg, fg, sides, icon_dy
        self.setFixedSize(w, h)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # TabFocus only: keyboard can reach every toolbar button, a mouse
        # click never steals focus from the files (4.8 BUG-6)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._h = 0.0
        self._p = 0.0
        self._ah = QVariantAnimation(self, duration=160)
        self._ah.valueChanged.connect(lambda v: self._set("_h", v))
        self._ap = QVariantAnimation(self, duration=110)
        self._ap.valueChanged.connect(lambda v: self._set("_p", v))
        theme.changed.connect(self.update)

    def _set(self, name, v):
        setattr(self, name, float(v))
        self.update()

    def _go(self, anim: QVariantAnimation, target: float, cur: float):
        anim.stop()
        anim.setStartValue(cur)
        anim.setEndValue(target)
        anim.start()

    def set_icon(self, name: str):
        self.icon_name = name
        self.update()

    def enterEvent(self, e):
        self._go(self._ah, 1.0, self._h)

    def leaveEvent(self, e):
        self._go(self._ah, 0.0, self._h)

    def mousePressEvent(self, e):
        if theme.d["morph"] >= 1:                              # spring-like overshoot on the shape morph
            self._ap.setDuration(260)
            self._ap.setEasingCurve(QEasingCurve.Type.OutBack)
        else:
            self._ap.setDuration(110)
            self._ap.setEasingCurve(QEasingCurve.Type.Linear)
        self._go(self._ap, 1.0, self._p)
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._go(self._ap, 0.0, self._p)
        super().mouseReleaseEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        if not self.isEnabled():
            p.setOpacity(0.4)
        if self.isChecked():
            bg, fg = col("primary_container"), col("on_primary_container")
        else:
            fg = col(self.fgkey)
            if self.bgkey:
                bg = mix(col(self.bgkey), col("btn_hover"), self._h)
            else:
                bg = col("btn_hover")
                bg.setAlphaF(0.45 * self._h)
        r = R(self.radius)
        if theme.d["morph"] >= 1:                              # Material 3 Expressive: round at rest, squarer when pressed / on
            half = min(rect.width(), rect.height()) / 2
            t = max(0.0, 1.0 if self.isChecked() else self._p)
            r = max(2.0, half + (min(half, 10.0) - half) * min(t, 1.3))
        p.save()
        p.setClipRect(rect)
        draw = rect
        if self.sides == "l":
            draw = rect.adjusted(0, 0, r * 2, 0)
        elif self.sides == "r":
            draw = rect.adjusted(-r * 2, 0, 0, 0)
        path = QPainterPath()
        path.addRoundedRect(draw, r, r)
        # Flat always (3.4.0): the old depth gradient drew a lit top edge
        # that read as a stray white line above hovered toolbar buttons.
        p.fillPath(path, bg)
        p.restore()
        pm = mat(self.icon_name, fg, self.isize)
        s = 1.0 - 0.12 * self._p
        c = rect.center() + QPointF(0, self.icon_dy)
        p.save()
        p.translate(c)
        p.scale(s, s)
        p.drawPixmap(QPointF(-self.isize / 2, -self.isize / 2), pm)
        p.restore()
        if self.hasFocus():
            _focus_ring(p, rect, r)


class TextButton(QAbstractButton):
    """Compact icon+label button (the top bar's Sort control).  Flat tonal,
    radius 9, checked = primary container.  Width follows the label."""

    def __init__(self, icon: str, text: str, h=32, parent=None):
        super().__init__(parent)
        self.icon_name, self._text, self._hgt = icon, text, h
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # TabFocus only: keyboard can reach every toolbar button, a mouse
        # click never steals focus from the files (4.8 BUG-6)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._h = 0.0
        self._ah = QVariantAnimation(self, duration=140)
        self._ah.valueChanged.connect(lambda v: (setattr(self, "_h", float(v)), self.update()))
        theme.changed.connect(self.update)
        self._fit()

    def set_text(self, text: str):
        if text != self._text:
            self._text = text
            self._fit()
            self.update()

    def _fit(self):
        from PyQt6.QtGui import QFontMetricsF
        w = QFontMetricsF(body_font(13, 500)).horizontalAdvance(self._text)
        self.setFixedSize(int(w) + 52, self._hgt)

    def enterEvent(self, e):
        self._ah.stop(); self._ah.setStartValue(self._h); self._ah.setEndValue(1.0); self._ah.start()

    def leaveEvent(self, e):
        self._ah.stop(); self._ah.setStartValue(self._h); self._ah.setEndValue(0.0); self._ah.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        if self.isChecked():
            bg, fg = col("primary_container"), col("on_primary_container")
        else:
            bg = col("on_surface")
            bg.setAlphaF(0.08 * self._h)             # M3 hover state layer
            fg = col("on_surface")
        path = QPainterPath()
        path.addRoundedRect(rect, rect.height() / 2, rect.height() / 2)  # pill sort button
        p.fillPath(path, bg)
        p.drawPixmap(QPointF(9, rect.center().y() - 8), mat(self.icon_name, fg, 16))
        p.setPen(fg)
        p.setFont(body_font(13, 500))
        p.drawText(QRectF(30, 0, rect.width() - 36, rect.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._text)
        if self.hasFocus():
            _focus_ring(p, rect, rect.height() / 2)
        p.end()


class ToolGroup(QFrame):
    """The top bar's control segment: flat surfaceContainer pill (radius 20,
    constant at every resize), matching the navigation segment."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("toolgroup")
        self.setStyleSheet("QFrame#toolgroup { background: transparent; border: none; }")
        self.active = False
        theme.changed.connect(self.update)

    def set_active(self, v: bool):
        self.active = v
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 20, 20)
        p.fillPath(path, col("surface_high") if self.active else col("surface_container"))
        p.end()
