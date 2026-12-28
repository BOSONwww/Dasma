"""Material 3 Expressive components, custom-painted (PyQt6 Widgets).

PillButton / Chip / ConnectedGroup / SplitButton / WavyProgress /
LoadingCookie — the component language of the reference images: chunky pills,
connected groups with mixed corner radii (2px gaps, full outer corners,
small inner corners), shape-morphing selection, wavy progress, cookie shapes.
Press = corner radius tightens with a springy overshoot; selection changes
shape, not only colour.
"""
from __future__ import annotations

import math
import time

from PyQt6.QtCore import QEasingCurve, QRectF, QSize, QTimer, QVariantAnimation, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QPainter
from PyQt6.QtWidgets import QAbstractButton, QHBoxLayout, QLabel, QWidget

from dasma.style import expressive as ex
from dasma.style.icons import mat
from dasma.style.theme import body_font, col, mix, theme


class PillLabel(QLabel):
    """Hand-painted pill label (QLabel QSS radius is unreliable under the
    global stylesheet): tonal container, radius always height/2."""

    def __init__(self, text="", bg="tertiary_container", fg="on_tertiary_container", parent=None):
        super().__init__(text, parent)
        self._bg, self._fg = bg, fg
        self.setContentsMargins(16, 6, 16, 6)
        theme.changed.connect(self.update)

    def sizeHint(self):  # noqa: N802 - pill padding the paint elides into
        from PyQt6.QtCore import QSize
        from PyQt6.QtGui import QFontMetricsF
        w = QFontMetricsF(self.font()).horizontalAdvance(self.text())
        return QSize(int(w) + 36, max(26, super().sizeHint().height()))

    def minimumSizeHint(self):  # noqa: N802
        from PyQt6.QtCore import QSize
        return QSize(60, 26)

    def set_roles(self, bg, fg):
        self._bg, self._fg = bg, fg
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        ex.fill(p, ex.pill_path(rect), col(self._bg))
        p.setFont(self.font())
        p.setPen(col(self._fg))
        from PyQt6.QtGui import QFontMetricsF
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter,
                   QFontMetricsF(self.font()).elidedText(
                       self.text(), Qt.TextElideMode.ElideRight, max(10.0, rect.width() - 28)))
        p.end()


class _MorphButton(QAbstractButton):
    """Base: hover/press animation state + shape-morph painting helpers."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._h = 0.0
        self._p = 0.0
        self._ah = QVariantAnimation(self, duration=160)
        self._ah.valueChanged.connect(lambda v: self._set("_h", v))
        self._ap = QVariantAnimation(self, duration=280)
        self._ap.setEasingCurve(QEasingCurve.Type.OutBack)
        self._ap.valueChanged.connect(lambda v: self._set("_p", v))
        theme.changed.connect(self.update)

    def _set(self, name, v):
        setattr(self, name, float(v))
        self.update()

    def _go(self, anim, target, cur):
        anim.stop()
        anim.setStartValue(cur)
        anim.setEndValue(target)
        anim.start()

    def enterEvent(self, e):
        self._go(self._ah, 1.0, self._h)

    def leaveEvent(self, e):
        self._go(self._ah, 0.0, self._h)

    def mousePressEvent(self, e):
        self._go(self._ap, 1.0, self._p)
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._go(self._ap, 0.0, self._p)
        super().mouseReleaseEvent(e)


class PillButton(_MorphButton):
    """Chunky pill button: filled / tonal / text, optional icon, press morph."""

    def __init__(self, text: str, icon: str = "", kind: str = "tonal", parent=None, height: int = 40):
        super().__init__(parent)
        self.text_label, self.icon_name, self.kind = text, icon, kind
        self.setFixedHeight(height)
        self._sync_width()

    def set_text(self, text: str):
        self.text_label = text
        self._sync_width()
        self.update()

    def _sync_width(self):
        fm = QFontMetrics(body_font(14, 500))
        w = fm.horizontalAdvance(self.text_label) + 36 + (26 if self.icon_name else 0)
        self.setFixedWidth(max(64, w))

    def sizeHint(self):
        return QSize(self.width(), self.height())

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if not self.isEnabled():
            p.setOpacity(0.38)
        if self.kind == "filled":
            bg, fg = col("accent"), col("on_accent")
        elif self.kind == "tertiary":
            bg, fg = col("tertiary"), col("on_tertiary")
        elif self.kind == "error":
            bg, fg = col("error_container"), col("on_error_container")
        elif self.kind == "text":
            bg, fg = QColor(0, 0, 0, 0), col("accent")
            if self._h > 0:
                bg = col("btn")
                bg.setAlphaF(0.7 * self._h)
        else:                                            # tonal
            bg, fg = col("primary_container"), col("on_primary_container")
            if self.isChecked():
                bg, fg = col("container"), col("on_container")
        if self._h > 0 and self.kind != "text":
            bg = mix(bg, col("fg"), 0.08 * self._h)      # state layer
        # press morph: full pill -> squarer (M3E button shape morph)
        half = rect.height() / 2
        r = max(9.0, half - (half - 11.0) * min(self._p, 1.25))
        if bg.alpha() > 0:
            ex.fill(p, ex.corner_path(rect, r, r, r, r), bg)
        font = body_font(14, 500 if self.kind == "filled" else 400)
        p.setFont(font)
        p.setPen(fg)
        tw = QFontMetrics(font).horizontalAdvance(self.text_label)
        total = tw + (26 if self.icon_name else 0)
        x = rect.center().x() - total / 2
        if self.icon_name:
            pm = mat(self.icon_name, fg, 19)
            p.drawPixmap(int(x), int(rect.center().y() - 9.5), pm)
            x += 26
        p.drawText(QRectF(x, rect.top(), tw + 2, rect.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text_label)


class Chip(_MorphButton):
    """Filter/assist chip: pill, check morphs in when selected."""

    def __init__(self, text: str, icon: str = "", parent=None):
        super().__init__(parent)
        self.text_label, self.icon_name = text, icon
        self.setCheckable(True)
        self.setFixedHeight(34)
        self.toggled.connect(lambda _c: self._sync_width())
        self._sync_width()

    def _sync_width(self):
        fm = QFontMetrics(body_font(13, 500))
        extra = 24 if (self.icon_name or self.isChecked()) else 0
        self.setFixedWidth(fm.horizontalAdvance(self.text_label) + 38 + extra)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if not self.isEnabled():
            p.setOpacity(0.38)
        if self.isChecked():
            bg, fg = col("primary_container"), col("on_primary_container")
        else:
            bg, fg = col("surface_container"), col("on_surface_variant")
            if self._h > 0:
                bg = mix(bg, col("fg"), 0.08 * self._h)
                fg = col("fg")
        half = rect.height() / 2
        r = max(8.0, half - (half - 10.0) * min(self._p, 1.25))
        ex.fill(p, ex.corner_path(rect, r, r, r, r), bg)
        font = body_font(13, 500 if self.isChecked() else 400)
        p.setFont(font)
        p.setPen(fg)
        tw = QFontMetrics(font).horizontalAdvance(self.text_label)
        icon = "check" if self.isChecked() else self.icon_name
        total = tw + (24 if icon else 0)
        x = rect.center().x() - total / 2
        if icon:
            p.drawPixmap(int(x), int(rect.center().y() - 8.5), mat(icon, fg, 17))
            x += 24
        p.drawText(QRectF(x, rect.top(), tw + 2, rect.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text_label)


class _Segment(_MorphButton):
    def __init__(self, text: str, icon: str, parent=None):
        super().__init__(parent)
        self.text_label, self.icon_name = text, icon
        self.setCheckable(True)
        self.setFixedHeight(38)
        fm = QFontMetrics(body_font(13, 500))
        self.setMinimumWidth(fm.horizontalAdvance(text) + 34 + (24 if icon else 0))

    def paintEvent(self, _):
        # Painted by the group (it knows outer/inner corners); see ConnectedGroup.
        pass


class ConnectedGroup(QWidget):
    """Connected button group: 2px gaps, full outer corners, small inner
    corners; the selected segment morphs into a full pill (M3E signature)."""
    changed = pyqtSignal(int)

    def __init__(self, options: list[tuple[str, str]], parent=None, height: int = 38):
        super().__init__(parent)
        self._hgt = height
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.segments: list[_Segment] = []
        for i, (text, icon) in enumerate(options):
            seg = _Segment(text, icon, self)
            seg.setFixedHeight(height)
            seg.clicked.connect(lambda _c=False, i=i: self.set_current(i, emit=True))
            lay.addWidget(seg)
            self.segments.append(seg)
        self._cur = 0
        if self.segments:
            self.segments[0].setChecked(True)
        theme.changed.connect(self.update)

    def current(self) -> int:
        return self._cur

    def set_current(self, i: int, emit: bool = False):
        if not (0 <= i < len(self.segments)):
            return
        self._cur = i
        for j, seg in enumerate(self.segments):
            seg.setChecked(j == i)
        self.update()
        if emit:
            self.changed.emit(i)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        n = len(self.segments)
        for i, seg in enumerate(self.segments):
            r = QRectF(seg.geometry())
            sel = i == self._cur
            half = r.height() / 2
            inner = 5.0
            if sel:                                      # selected morphs to full pill
                tl = tr = bl = br = max(10.0, half - (half - 12.0) * min(seg._p, 1.25))
                bg, fg = col("accent"), col("on_accent")
            else:
                tl = bl = half if i == 0 else inner
                tr = br = half if i == n - 1 else inner
                bg, fg = col("btn"), col("fg_dim")
                if seg._h > 0:
                    bg = mix(bg, col("fg"), 0.08 * seg._h)
                    fg = col("fg")
            if not seg.isEnabled():
                p.setOpacity(0.38)
            ex.fill(p, ex.corner_path(r, tl, tr, br, bl), bg)
            p.setOpacity(1.0)
            font = body_font(13, 500 if sel else 400)
            p.setFont(font)
            p.setPen(fg)
            tw = QFontMetrics(font).horizontalAdvance(seg.text_label)
            total = tw + (24 if seg.icon_name else 0)
            x = r.center().x() - total / 2
            if seg.icon_name:
                p.drawPixmap(int(x), int(r.center().y() - 8.5), mat(seg.icon_name, fg, 17))
                x += 24
            p.drawText(QRectF(x, r.top(), tw + 2, r.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, seg.text_label)


class WavyProgress(QWidget):
    """M3E wavy progress: active part waves (amp 3, wavelength 40), rest is a
    quiet track with a stop dot; flattens when complete."""

    def __init__(self, parent=None, height: int = 14):
        super().__init__(parent)
        self.setFixedHeight(height)
        self._frac = 0.0
        self._phase = 0.0
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._tick)
        theme.changed.connect(self.update)

    def set_fraction(self, frac: float):
        self._frac = max(0.0, min(1.0, float(frac)))
        if 0.0 < self._frac < 1.0 and not self._timer.isActive():
            self._timer.start()
        elif self._frac >= 1.0:
            self._timer.stop()
        self.update()

    def fraction(self) -> float:
        return self._frac

    def _tick(self):
        self._phase += 2 * math.pi * 0.033               # one wavelength per second
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        ex.draw_wavy_progress(p, QRectF(self.rect()).adjusted(2, 0, -2, 0), self._frac,
                              col("accent"), col("secondary_container"),
                              phase=self._phase, width=5.0)


class LoadingCookie(QWidget):
    """M3E loading indicator: a cookie shape that morphs/rotates while waiting."""

    def __init__(self, parent=None, size: int = 48):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._t0 = time.monotonic()
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self.update)
        theme.changed.connect(self.update)

    def showEvent(self, e):
        self._t0 = time.monotonic()
        self._timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def paintEvent(self, _):
        t = time.monotonic() - self._t0
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(5, 5, -5, -5)
        lobes = (9, 6, 12, 4, 7)[int(t / 0.65) % 5]     # morph through cookie family
        ex.fill(p, ex.cookie_path(rect, lobes=lobes, depth=0.07, phase=t * 0.9), col("container"))
        inner = rect.adjusted(rect.width() * 0.32, rect.height() * 0.32,
                              -rect.width() * 0.32, -rect.height() * 0.32)
        ex.fill(p, ex.cookie_path(inner, lobes=lobes, depth=0.07, phase=-t * 0.9), col("accent"))
