"""Material 3 Expressive building blocks for the Settings window.

Flux's settings language, in Qt Widgets: every row carries a soft icon disc,
controls are chunky pills, option groups are *connected* lists (2-3px gaps,
full outer corners, small inner corners), the area sidebar selects with a
primary-container pill and the sections inside an area are top pill tabs.
No borders anywhere — tonal containers only.  Everything paints from the
live theme roles (solid variants: Settings stays opaque even when the main
window is see-through), so a theme change is just a repaint.

Contains: ExpressiveSwitch, ChoiceGroup, Stepper, ExpressiveSlider,
PillTabs, NavItem, SettingRow, SettingGroup, ThemeCard, ChipToggle,
ColorChip, FlowLayout.
Send this file for: how a Settings control looks or behaves.
"""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import (QAbstractButton, QBoxLayout, QHBoxLayout, QLabel, QLayout,
                               QVBoxLayout, QWidget)

from dasma.style import expressive as ex
from dasma.style.icons import mat
from dasma.style.theme import body_font, col, display_font, mix


def _c(key: str) -> QColor:
    """Theme role following window opacity (Flux Settings: wallpaper shows
    through the translucent surfaces when the palette/user asks for it)."""
    return col(key)


class _HoverButton(QAbstractButton):
    """Base: animated hover/press state for painted pill controls."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._h = 0.0
        self._p = 0.0
        self._ah = QVariantAnimation(self, duration=150)
        self._ah.valueChanged.connect(lambda v: self._set("_h", v))
        self._ap = QVariantAnimation(self, duration=260)
        from PyQt6.QtCore import QEasingCurve
        self._ap.setEasingCurve(QEasingCurve.Type.OutBack)
        self._ap.valueChanged.connect(lambda v: self._set("_p", v))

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
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._go(self._ah, 0.0, self._h)
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        self._go(self._ap, 1.0, self._p)
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._go(self._ap, 0.0, self._p)
        super().mouseReleaseEvent(e)

    def _focus_ring(self, p: QPainter, rect: QRectF, radius: float):
        if self.hasFocus():
            ring = _c("accent")
            ring.setAlphaF(0.65)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(ring, 2))
            p.drawPath(ex.corner_path(rect, radius, radius, radius, radius))


# ═══════════════════════════ switch ════════════════════════════════════════
class ExpressiveSwitch(_HoverButton):
    """M3 switch: 52x32 track, thumb grows and gains a check when on."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(52, 32)
        self._x = 0.0
        self._anim = QVariantAnimation(self, duration=220)
        from PyQt6.QtCore import QEasingCurve
        self._anim.setEasingCurve(QEasingCurve.Type.OutBack)
        self._anim.valueChanged.connect(lambda v: self._set("_x", v))
        self.toggled.connect(self._slide)

    def _slide(self, on: bool):
        self._anim.stop()
        self._anim.setStartValue(self._x)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def set_silent(self, on: bool):
        self._anim.stop()
        self.blockSignals(True)
        self.setChecked(bool(on))
        self.blockSignals(False)
        self._x = 1.0 if on else 0.0
        self.update()

    def sizeHint(self):
        return QSize(52, 32)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.38)
        t = max(0.0, min(1.15, self._x))
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        track = mix(_c("surface_highest"), _c("accent"), min(1.0, t))
        if self._h > 0:
            track = mix(track, _c("fg"), 0.07 * self._h)
        ex.fill(p, ex.pill_path(rect), track)
        d = 16 + 8 * min(1.0, t)                       # thumb: 16 off, 24 on
        cx = rect.left() + 16 + (rect.width() - 32) * t
        cy = rect.center().y()
        thumb = mix(_c("fg_dim"), _c("on_accent"), min(1.0, t))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(thumb)
        p.drawEllipse(QPointF(cx, cy), d / 2, d / 2)
        if t > 0.55:                                   # check fades in on the thumb
            p.setOpacity(min(1.0, (t - 0.55) * 2.2))
            pm = mat("check", _c("accent"), 15)
            p.drawPixmap(int(cx - 7.5), int(cy - 7.5), pm)
            p.setOpacity(1.0)
        self._focus_ring(p, QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 16)


# ═══════════════════════════ choice group ══════════════════════════════════
class FlowLayout(QLayout):
    """Wrapping row layout (choice pills that do not fit on one line)."""

    def __init__(self, parent=None, spacing=3, columns=None):
        super().__init__(parent)
        self._items = []
        self.columns = columns          # grid mode: equal columns, no orphan row (D20)
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._lay(QRect(0, 0, w, 0), apply=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._lay(rect, apply=True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return s + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _lay(self, rect, apply):
        if self.columns:
            col_w = max((it.sizeHint().width() for it in self._items), default=0)
            # shrink columns to fit the available width when needed
            avail = rect.width()
            cols = max(1, min(self.columns, (avail + self.spacing()) // max(1, col_w + self.spacing())
                              if avail > 0 else self.columns))
            y = rect.y()
            for start in range(0, len(self._items), cols):
                row = self._items[start:start + cols]
                line_h = max(it.sizeHint().height() for it in row)
                for j, it in enumerate(row):
                    if apply:
                        it.setGeometry(QRect(rect.x() + j * (col_w + self.spacing()), y,
                                             col_w, it.sizeHint().height()))
                y += line_h + self.spacing()
            return y - self.spacing() - rect.y() if self._items else 0
        x, y, line_h = rect.x(), rect.y(), 0
        for it in self._items:
            w, h = it.sizeHint().width(), it.sizeHint().height()
            if x + w > rect.right() + 1 and line_h > 0:
                x, y, line_h = rect.x(), y + line_h + self.spacing(), 0
            if apply:
                it.setGeometry(QRect(QPointF(x, y).toPoint(), QSize(w, h)))
            x += w + self.spacing()
            line_h = max(line_h, h)
        return y + line_h - rect.y()


class _ChoiceSegment(_HoverButton):
    def __init__(self, label: str, icon: str, parent=None):
        super().__init__(parent)
        self.label, self.icon = label, icon
        self.setCheckable(True)
        self.setFixedHeight(38)
        fm = QFontMetrics(body_font(13, 500))
        self.setFixedWidth(fm.horizontalAdvance(label) + 34 + (24 if icon else 0))
        self.corners = (19.0, 19.0, 19.0, 19.0)       # tl tr br bl, set by the group

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.38)
        rect = QRectF(self.rect())
        sel = self.isChecked()
        if sel:                                        # selected morphs to a full pill
            half = rect.height() / 2
            r = max(11.0, half - (half - 12.0) * min(self._p, 1.25))
            corners = (r, r, r, r)
            bg, fg = _c("primary_container"), _c("on_primary_container")
        else:
            corners = self.corners
            bg, fg = _c("surface_container"), _c("fg_dim")
            if self._h > 0:
                bg, fg = mix(bg, _c("fg"), 0.08 * self._h), _c("fg")
        ex.fill(p, ex.corner_path(rect, *corners), bg)
        font = body_font(13, 500 if sel else 400)
        p.setFont(font)
        p.setPen(fg)
        tw = QFontMetrics(font).horizontalAdvance(self.label)
        total = tw + (24 if self.icon else 0)
        x = rect.center().x() - total / 2
        if self.icon:
            p.drawPixmap(int(x), int(rect.center().y() - 8.5), mat(self.icon, fg, 17))
            x += 24
        p.drawText(QRectF(x, rect.top(), tw + 2, rect.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.label)
        self._focus_ring(p, rect.adjusted(0.5, 0.5, -0.5, -0.5), corners[0])


class ChoiceGroup(QWidget):
    """Connected exclusive choices: 2px gaps, full outer / 5px inner corners,
    the selected segment is a primary-container pill.  Wraps when asked."""
    changed = pyqtSignal(object)

    def __init__(self, options, parent=None, wrap: bool = False):
        """options: [(label, value)] or [(label, value, icon)]."""
        super().__init__(parent)
        self._values = [o[1] for o in options]
        self._segs: list[_ChoiceSegment] = []
        lay = FlowLayout(self, spacing=3, columns=3) if wrap else QHBoxLayout(self)
        if not wrap:
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(2)
        n = len(options)
        for i, o in enumerate(options):
            seg = _ChoiceSegment(o[0], o[2] if len(o) > 2 else "", self)
            if not wrap:                               # connected corners only on one line
                half, inner = 19.0, 5.0
                seg.corners = (half if i == 0 else inner, half if i == n - 1 else inner,
                               half if i == n - 1 else inner, half if i == 0 else inner)
            seg.clicked.connect(lambda _c=False, v=o[1]: self._pick(v))
            lay.addWidget(seg)
            self._segs.append(seg)
        if self._segs:
            self._segs[0].setChecked(True)

    def _pick(self, value):
        self.set_value(value)
        self.changed.emit(value)

    def set_value(self, value):
        for seg, v in zip(self._segs, self._values):
            seg.setChecked(v == value)
            seg.update()

    def value(self):
        for seg, v in zip(self._segs, self._values):
            if seg.isChecked():
                return v
        return None


# ═══════════════════════════ stepper ═══════════════════════════════════════
class Stepper(QWidget):
    """One compact tonal pill: minus, value, plus (Flux SettingStepper)."""
    changed = pyqtSignal(int)

    def __init__(self, lo: int, hi: int, step: int, fmt, parent=None):
        super().__init__(parent)
        self.lo, self.hi, self.step, self.fmt = lo, hi, step, fmt
        self._value = lo
        self.setFixedHeight(40)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(2)
        self._minus = self._btn("−", -1)
        self._label = QLabel(fmt(lo))
        self._label.setObjectName("stepValue")
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.setMinimumWidth(64)
        self._plus = self._btn("+", 1)
        lay.addWidget(self._minus)
        lay.addWidget(self._label)
        lay.addWidget(self._plus)

    def _btn(self, text, direction):
        b = _HoverButton(self)
        b.setFixedSize(34, 32)
        b._glyph = text

        def paint(_e, b=b):
            p = QPainter(b)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not b.isEnabled():
                p.setOpacity(0.35)
            if b._h > 0:
                bg = mix(_c("surface_high"), _c("fg"), 0.10 * b._h)
                ex.fill(p, ex.pill_path(QRectF(b.rect())), bg)
            p.setFont(body_font(17, 500))
            p.setPen(_c("fg"))
            p.drawText(b.rect(), Qt.AlignmentFlag.AlignCenter, b._glyph)
        b.paintEvent = paint
        b.clicked.connect(lambda _c=False, d=direction: self._bump(d))
        return b

    def _bump(self, direction):
        v = max(self.lo, min(self.hi, self._value + direction * self.step))
        if v != self._value:
            self.set_value(v)
            self.changed.emit(v)

    def set_value(self, v):
        self._value = max(self.lo, min(self.hi, int(v)))
        self._label.setText(self.fmt(self._value))
        self._minus.setEnabled(self._value > self.lo)
        self._plus.setEnabled(self._value < self.hi)

    def value(self):
        return self._value

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ex.fill(p, ex.pill_path(QRectF(self.rect())), _c("surface_container"))


# ═══════════════════════════ slider ════════════════════════════════════════
class ExpressiveSlider(QWidget):
    """M3 Expressive slider: thick tonal track, narrow handle pill, stop dots.
    Drag, click, wheel and arrow keys; `moved` fires live, `released` at end."""
    moved = pyqtSignal(int)
    released = pyqtSignal(int)

    def __init__(self, lo: int, hi: int, step: int, parent=None, width: int = 210):
        super().__init__(parent)
        self.lo, self.hi, self.step = lo, hi, step
        self._value = lo
        self.setFixedSize(width, 36)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_value(self, v):
        self._value = self._snap(int(v))
        self.update()

    def value(self):
        return self._value

    def _snap(self, v):
        return max(self.lo, min(self.hi, self.lo + round((v - self.lo) / self.step) * self.step))

    def _frac(self):
        return (self._value - self.lo) / max(1, self.hi - self.lo)

    def _from_x(self, x):
        frac = max(0.0, min(1.0, (x - 8) / max(1, self.width() - 16)))
        return self._snap(round(self.lo + frac * (self.hi - self.lo)))

    def _set_from_x(self, x):
        v = self._from_x(x)
        if v != self._value:
            self._value = v
            self.update()
            self.moved.emit(v)

    def mousePressEvent(self, e):
        self.setFocus()
        self._set_from_x(e.position().x())

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.MouseButton.LeftButton:
            self._set_from_x(e.position().x())

    def mouseReleaseEvent(self, _e):
        self.released.emit(self._value)

    def wheelEvent(self, e):
        d = 1 if e.angleDelta().y() > 0 else -1
        v = self._snap(self._value + d * self.step)
        if v != self._value:
            self._value = v
            self.update()
            self.moved.emit(v)
            self.released.emit(v)
        e.accept()

    def keyPressEvent(self, e):
        d = {Qt.Key.Key_Left: -1, Qt.Key.Key_Down: -1,
             Qt.Key.Key_Right: 1, Qt.Key.Key_Up: 1}.get(e.key())
        if d is None:
            return super().keyPressEvent(e)
        v = self._snap(self._value + d * self.step)
        if v != self._value:
            self._value = v
            self.update()
            self.moved.emit(v)
            self.released.emit(v)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.38)
        w, cy = self.width(), self.height() / 2
        track = QRectF(2, cy - 8, w - 4, 16)
        ex.fill(p, ex.pill_path(track), _c("surface_highest"))
        frac = self._frac()
        split = 8 + (w - 16) * frac
        if frac > 0:                                   # active track
            active = QRectF(track.left(), track.top(), split - track.left() + 2, 16)
            ex.fill(p, ex.corner_path(active, 8, 3, 3, 8), _c("accent"))
        # stop dots at both ends of the inactive/active track (M3E detail)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_c("fg_dim"))
        if frac < 0.97:
            p.drawEllipse(QPointF(w - 9, cy), 2.2, 2.2)
        # handle: narrow vertical pill with a gap cut in the track
        hx = max(6.0, min(w - 6.0, split))
        p.setBrush(_c("surface_low"))
        p.drawRect(QRectF(hx - 7, cy - 10, 14, 20))
        handle = QRectF(hx - 3, cy - 15, 6, 30)
        ex.fill(p, ex.pill_path(handle), _c("accent"))
        if self.hasFocus():
            ring = _c("accent")
            ring.setAlphaF(0.5)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(ring, 2))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 18, 18)


# ═══════════════════════════ pill tabs + sidebar nav ═══════════════════════
class _TabButton(_HoverButton):
    def __init__(self, label: str, icon: str, parent=None):
        super().__init__(parent)
        self.label, self.icon = label, icon
        self.setCheckable(True)
        self.setFixedHeight(38)
        fm = QFontMetrics(display_font(14, 600))
        self.setMinimumWidth(fm.horizontalAdvance(label) + 36 + (24 if icon else 0))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        sel = self.isChecked()
        if sel:
            ex.fill(p, ex.pill_path(rect), _c("primary_container"))  # Flux top pill tab
            fg = _c("on_primary_container")
        else:
            fg = _c("fg_dim")
            if self._h > 0:
                bg = _c("on_surface"); bg.setAlphaF(0.08 * self._h)
                ex.fill(p, ex.pill_path(rect), bg)
                fg = _c("fg")
        font = display_font(14, 600)
        p.setFont(font)
        p.setPen(fg)
        tw = QFontMetrics(font).horizontalAdvance(self.label)
        total = tw + (24 if self.icon else 0)
        x = rect.center().x() - total / 2
        if self.icon:
            p.drawPixmap(int(x), int(rect.center().y() - 8.5), mat(self.icon, fg, 17))
            x += 24
        p.drawText(QRectF(x, rect.top(), tw + 2, rect.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.label)


class PillTabs(QWidget):
    """Top pill tabs inside one area (Flux SettingTabs): tonal track,
    selected pill = primary container + Fredoka."""
    picked = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(44)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(3, 3, 3, 3)
        self._lay.setSpacing(2)
        self._btns: list[_TabButton] = []
        self._cur = 0

    def set_tabs(self, tabs):
        """tabs: [(label, icon)]"""
        for b in self._btns:
            self._lay.removeWidget(b)
            b.hide()
            b.setParent(None)
            b.deleteLater()
        self._btns = []
        for i, (label, icon) in enumerate(tabs):
            b = _TabButton(label, icon, self)
            b.clicked.connect(lambda _c=False, i=i: self.set_current(i, emit=True))
            self._lay.addWidget(b, 1)
            self._btns.append(b)
        self.set_current(0)

    def set_current(self, i: int, emit: bool = False):
        if not 0 <= i < len(self._btns):
            return
        self._cur = i
        for j, b in enumerate(self._btns):
            b.setChecked(j == i)
            b.update()
        if emit:
            self.picked.emit(i)

    def current(self):
        return self._cur

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ex.fill(p, ex.corner_path(QRectF(self.rect()), 22, 22, 22, 22), _c("surface_low"))


class NavItem(_HoverButton):
    """One area in the Settings sidebar; selected = container pill."""

    def __init__(self, icon: str, label: str, parent=None):
        super().__init__(parent)
        self.icon, self.label = icon, label
        self.compact = False
        self.setCheckable(True)
        self.setFixedHeight(44)
        self.setMinimumWidth(200)
        self.setAccessibleName(label)

    def set_compact(self, on: bool):
        self.compact = bool(on)
        self.setMinimumWidth(0 if on else 200)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        sel = self.isChecked()
        if sel:
            ex.fill(p, ex.pill_path(rect), _c("primary_container"))  # Flux pill selected row
            fg = _c("on_primary_container")
        else:
            fg = _c("fg_dim")
            if self._h > 0:
                bg = _c("on_surface"); bg.setAlphaF(0.08 * self._h)
                ex.fill(p, ex.pill_path(rect), bg)
                fg = _c("fg")
        if self.compact:
            p.drawPixmap(int(rect.center().x() - 10), int(rect.center().y() - 10),
                         mat(self.icon, fg, 20))
            self._focus_ring(p, rect.adjusted(0.5, 0.5, -0.5, -0.5), 22)
            return
        p.drawPixmap(14, int(rect.center().y() - 10), mat(self.icon, fg, 20))
        p.setFont(body_font(14, 500 if sel else 400))
        p.setPen(fg)
        p.drawText(QRectF(44, rect.top(), rect.width() - 52, rect.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.label)
        self._focus_ring(p, rect.adjusted(0.5, 0.5, -0.5, -0.5), 22)


# ═══════════════════════════ rows + connected groups ═══════════════════════
class SettingRow(QWidget):
    """One option: icon disc, title + description, control on the right.
    Paints its own tonal background; the group sets its corner radii so a
    stack of rows reads as one connected M3 list.  Clicking a switch row
    anywhere toggles it (Flux SettingToggle)."""

    def __init__(self, icon: str, title: str, desc: str = "", control: QWidget | None = None,
                 *, keywords: str = "", compact: bool = False, parent=None):
        super().__init__(parent)
        self.icon, self.title = icon, title
        self.search_text = f"{title} {desc} {keywords}".lower()
        self.corners = (18.0, 18.0, 18.0, 18.0)
        self._hover = False
        self._flash = 0.0
        self._flash_anim = QVariantAnimation(self, duration=1100)
        self._flash_anim.valueChanged.connect(lambda v: self._set_flash(v))
        self.switch: ExpressiveSwitch | None = None
        self.setMouseTracking(True)
        pad = 8 if compact else 12
        self._pad = pad
        self._narrow = False
        self._control = control
        lay = QHBoxLayout(self)
        self._lay = lay
        lay.setContentsMargins(58, pad, 16, pad)
        lay.setSpacing(16)
        text = QVBoxLayout()
        text.setSpacing(1)
        t = QLabel(title)
        t.setObjectName("sTitle")
        t.setWordWrap(True)
        text.addWidget(t)
        if desc:
            d = QLabel(desc)
            d.setObjectName("sDesc")
            d.setWordWrap(True)
            text.addWidget(d)
        lay.addLayout(text, 1)
        lay.setAlignment(text, Qt.AlignmentFlag.AlignVCenter)
        if control is not None:
            lay.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
            if isinstance(control, ExpressiveSwitch):
                self.switch = control
                self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(48 if compact else 58)

    def resizeEvent(self, e):
        # Narrow tile: control drops under the text instead of squeezing it.
        narrow = self.width() < 600 and self._control is not None
        if narrow != self._narrow:
            self._narrow = narrow
            if narrow:
                self._lay.setDirection(QBoxLayout.Direction.TopToBottom)
                self._lay.setContentsMargins(58, self._pad, 16, self._pad + 2)
                self._lay.setSpacing(8)
                self._lay.setAlignment(self._control, Qt.AlignmentFlag.AlignLeft)
            else:
                self._lay.setDirection(QBoxLayout.Direction.LeftToRight)
                self._lay.setContentsMargins(58, self._pad, 16, self._pad)
                self._lay.setSpacing(16)
                self._lay.setAlignment(self._control,
                                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
            self.updateGeometry()
        super().resizeEvent(e)

    def _set_flash(self, v):
        self._flash = float(v)
        self.update()

    def flash(self):
        """Search landed here: brief container-colour pulse."""
        self._flash_anim.stop()
        self._flash_anim.setStartValue(1.0)
        self._flash_anim.setEndValue(0.0)
        self._flash_anim.start()

    def enterEvent(self, e):
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if self.switch is not None and e.button() == Qt.MouseButton.LeftButton:
            # the switch itself handles its own clicks; anywhere else toggles too
            if not self.switch.geometry().contains(e.position().toPoint()):
                self.switch.toggle()
                e.accept()
                return
        super().mousePressEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        bg = _c("surface_low")   # content tonal card (Flux)
        if self._hover:
            bg = mix(bg, _c("fg"), 0.045)
        if self._flash > 0:
            bg = mix(bg, _c("container"), 0.75 * self._flash)
        ex.fill(p, ex.corner_path(rect, *self.corners), bg)
        # icon disc: container when its switch is on, tonal otherwise
        on = self.switch is not None and self.switch.isChecked()
        disc = QRectF(13, rect.center().y() - 16, 32, 32)
        ex.fill(p, ex.pill_path(disc), _c("container") if on else _c("surface_container"))
        fg = _c("on_container") if on else _c("fg_dim")
        p.drawPixmap(int(disc.center().x() - 9.5), int(disc.center().y() - 9.5),
                     mat(self.icon, fg, 19))


class SettingGroup(QWidget):
    """Fredoka heading + a connected stack of rows (3px gaps, mixed radii)."""

    def __init__(self, title: str, icon: str = "", actions=(), parent=None):
        super().__init__(parent)
        self.title = title
        self.rows: list[SettingRow] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setContentsMargins(10, 0, 4, 0)
        head.setSpacing(8)
        self._icon = icon
        self._head_icon = QLabel()
        self._head_icon.setFixedSize(19, 19)
        head.addWidget(self._head_icon)
        lab = QLabel(title)
        lab.setObjectName("sGroup")
        head.addWidget(lab)
        head.addStretch(1)
        for a in actions:
            head.addWidget(a)
        lay.addLayout(head)
        self._rows_lay = QVBoxLayout()
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        self._rows_lay.setSpacing(3)
        lay.addLayout(self._rows_lay)
        self.refresh_icon()

    def refresh_icon(self):
        if self._icon:
            self._head_icon.setPixmap(mat(self._icon, _c("accent"), 19))
            self._head_icon.show()
        else:
            self._head_icon.hide()

    def add(self, row: SettingRow) -> SettingRow:
        self._rows_lay.addWidget(row)
        self.rows.append(row)
        self.refresh_corners()
        return row

    def add_widget(self, w: QWidget):
        """A non-row block (theme cards, chips) under the heading."""
        self._rows_lay.addWidget(w)
        return w

    def refresh_corners(self):
        vis = [r for r in self.rows if not r.isHidden()]
        for i, r in enumerate(vis):
            top = 20.0 if i == 0 else 5.0
            bot = 20.0 if i == len(vis) - 1 else 5.0
            r.corners = (top, top, bot, bot)
            r.update()
        self.setVisible(bool(vis) or self._rows_lay.count() > len(self.rows))


# ═══════════════════════════ theme cards, chips, colour chip ═══════════════
class ThemeCard(_HoverButton):
    """A colour-preset card: mini window mock in that preset's own palette,
    name underneath, cookie check when selected."""

    def __init__(self, name: str, palette: dict, note: str, parent=None):
        super().__init__(parent)
        self.name, self.palette, self.note = name, palette, note
        self.setCheckable(True)
        self.setFixedSize(158, 118)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette
        sel = self.isChecked()
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        bg = _c("container") if sel else _c("panel")
        if self._h > 0 and not sel:
            bg = mix(bg, _c("fg"), 0.05 * self._h)
        ex.fill(p, ex.corner_path(rect, 24, 24, 24, 24), bg)
        # mini window
        win = QRectF(rect.left() + 14, rect.top() + 13, rect.width() - 28, 58)
        ex.fill(p, ex.corner_path(win, 14, 14, 14, 14), QColor(pal.get("frame", pal.get("panel", "transparent"))))
        side = QRectF(win.left() + 7, win.top() + 7, 34, win.height() - 14)
        ex.fill(p, ex.corner_path(side, 9, 9, 9, 9), QColor(pal.get("container", pal.get("accent", "transparent"))))
        body = QRectF(side.right() + 6, win.top() + 7, win.right() - side.right() - 13,
                      win.height() - 14)
        ex.fill(p, ex.corner_path(body, 9, 9, 9, 9), QColor(pal.get("panel", pal.get("frame", "transparent"))))
        ex.fill(p, ex.pill_path(QRectF(body.left() + 7, body.top() + 7, body.width() * 0.55, 10)),
                QColor(pal.get("accent", pal.get("fg", "transparent"))))
        ex.fill(p, ex.pill_path(QRectF(body.left() + 7, body.top() + 22, body.width() * 0.8, 8)),
                QColor(pal.get("btn", pal.get("panel", "transparent"))))
        # three role dots: primary / secondary / tertiary
        for i, key in enumerate(("accent", "secondary", "tertiary")):
            cx = body.left() + 11 + i * 15
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal.get(key, pal.get("accent", pal.get("fg", "transparent")))))
            p.drawEllipse(QPointF(cx, body.bottom() - 8), 4.5, 4.5)
        fg = _c("on_container") if sel else _c("fg")
        p.setFont(display_font(13, 600))
        p.setPen(fg)
        p.drawText(QRectF(rect.left() + 14, win.bottom() + 5, rect.width() - 28, 20),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.name)
        p.setFont(body_font(10, 500))
        p.setPen(mix(fg, bg, 0.35))
        p.drawText(QRectF(rect.left() + 14, win.bottom() + 23, rect.width() - 28, 16),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.note)
        if sel:
            badge = QRectF(rect.right() - 34, rect.top() + 10, 24, 24)
            ex.fill(p, ex.cookie_path(badge, lobes=8, depth=0.07), _c("accent"))
            p.drawPixmap(int(badge.center().x() - 7), int(badge.center().y() - 7),
                         mat("check", _c("on_accent"), 14))
        self._focus_ring(p, rect, 24)


class ChipToggle(_HoverButton):
    """Multi-select chip (info fields): check morphs in when on."""

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.label = text
        self.setCheckable(True)
        self.setFixedHeight(36)
        self.toggled.connect(lambda _c: self._sync_width())
        self._sync_width()

    def _sync_width(self):
        fm = QFontMetrics(body_font(13, 500))
        self.setFixedWidth(fm.horizontalAdvance(self.label) + 32 + (22 if self.isChecked() else 0))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        sel = self.isChecked()
        bg, fg = (_c("primary_container"), _c("on_primary_container")) if sel \
            else (_c("surface_high"), _c("fg_dim"))
        if self._h > 0 and not sel:
            bg, fg = mix(bg, _c("fg"), 0.08 * self._h), _c("fg")
        ex.fill(p, ex.pill_path(rect), bg)
        font = body_font(13, 500 if sel else 400)
        p.setFont(font)
        p.setPen(fg)
        tw = QFontMetrics(font).horizontalAdvance(self.label)
        total = tw + (22 if sel else 0)
        x = rect.center().x() - total / 2
        if sel:
            p.drawPixmap(int(x), int(rect.center().y() - 8), mat("check", fg, 16))
            x += 22
        p.drawText(QRectF(x, rect.top(), tw + 2, rect.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.label)


class InfoPill(QWidget):
    """Read-only value pill (detected icon theme, cache size, version…)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = ""
        self.setFixedHeight(30)

    def setText(self, text: str):
        self._text = str(text)
        fm = QFontMetrics(body_font(12, 500))
        self.setFixedWidth(fm.horizontalAdvance(self._text) + 30)
        self.update()

    def text(self):
        return self._text

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ex.fill(p, ex.pill_path(QRectF(self.rect())),
                _c("surface_container"))
        p.setFont(body_font(12, 500))
        p.setPen(_c("on_surface_variant"))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._text)
