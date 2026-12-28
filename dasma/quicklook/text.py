"""Quick Look: text and code.

Contains: TextPage (floating pill toolbars, frameless code edge-to-edge, minimap, find & replace card,
go-to-line, file-info card, shortcuts card, overflow menu) and CodeEdit (the editor: tonal gutter
with a current-line pill, rounded current-line wash, indent guides, bracket match, occurrence and
find highlights painted under the text, rounded accent caret).
Colours come from syntax.py (derived from the theme roles).
Send this file for: the text viewer / editor.
"""
from __future__ import annotations

import os
import re

from PyQt6.QtCore import (
    QEasingCurve, QPointF, QPropertyAnimation, QRect, QRectF, QRegularExpression, QSize, Qt, QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QFontMetrics, QIntValidator, QPainter, QPalette, QTextCursor, QTextDocument,
    QTextOption,
)
from PyQt6.QtWidgets import (
    QAbstractButton, QApplication, QFrame, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QSizePolicy, QVBoxLayout, QWidget,
)

from dasma.core.formatting import human_size
from dasma.quicklook.common import (
    QL_LINE_GAP, QL_LINE_H, QL_LINE_INSET, QL_LINE_Y, QlPage, anchor_below, replace_file,
)
from dasma.quicklook.syntax import COMMENT_TOKEN, LANGUAGES, Highlighter, language_for
from dasma.style.icons import mat
from dasma.style.theme import body_font, code_font, display_font, mix, solid, theme
from dasma.ui.context_menu import ExpressiveMenu
from dasma.widgets.scroll import SmoothWheel

MIN_PT, MAX_PT, DEF_PT = 9, 32, 14
COLOR_LIMIT = 1024 * 1024                  # bigger files are shown without colours (they would open slowly)
BRACKETS = {"(": ")", "[": "]", "{": "}", ")": "(", "]": "[", "}": "{"}


def _c(key: str) -> QColor:
    return QColor(theme.q[key])


def _alpha(c: QColor, a: int) -> QColor:
    c = QColor(c)
    c.setAlpha(a)
    return c


def _round(p: QPainter, rect: QRectF, r: float, color: QColor):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawRoundedRect(rect, r, r)


# ── local Material primitives (common.py is shared; these stay here) ─────────
class _CircleBtn(QAbstractButton):
    """40px circle: transparent at rest, hover wash, checked = primary container,
    primary = filled accent.  Optional dirty dot badge."""

    def __init__(self, icon: str, tip: str = "", fn=None, checkable: bool = False, primary: bool = False):
        super().__init__()
        self.icon, self.primary, self._hov, self.dot = icon, primary, False, False
        self.setCheckable(checkable)
        self.setAccessibleName(tip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(34, 34)
        if fn is not None:
            self.clicked.connect(lambda _=False: fn())
        theme.changed.connect(self.update)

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
            p.setOpacity(0.38)
        if self.primary:
            bg, fg = _c("accent"), _c("on_accent")
        elif self.isChecked():
            bg, fg = _c("primary_container"), _c("on_primary_container")
        elif self._hov:
            bg, fg = _alpha(_c("surface_container_highest"), 190), _c("fg")
        elif self.isDown():
            bg, fg = _c("surface_container_highest"), _c("fg")
        else:
            bg, fg = QColor(0, 0, 0, 0), _c("fg")
        _round(p, QRectF(self.rect()), 20, bg)
        p.drawPixmap(QPointF((self.width() - 20) / 2, (self.height() - 20) / 2), mat(self.icon, fg, 20))
        if self.dot:
            _round(p, QRectF(self.width() - 11, 3, 8, 8), 4, _c("tertiary"))
        p.end()


class _PillBtn(QAbstractButton):
    """Fredoka label pill, 40 high, full-round.  tonal / primary / checked states."""

    def __init__(self, text: str = "", icon: str | None = None, chevron: bool = False, tip: str = "",
                 fn=None, checkable: bool = False, tonal: bool = False, primary: bool = False):
        super().__init__()
        self.icon, self.chevron, self.tonal, self.primary, self._hov = icon, chevron, tonal, primary, False
        self.setText(text)
        self.setCheckable(checkable)
        self.setAccessibleName(tip or text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        if fn is not None:
            self.clicked.connect(lambda _=False: fn())
        theme.changed.connect(self.update)
        self._fit()

    def setText(self, text: str):  # noqa: N802 - Qt name
        super().setText(text)
        self._fit()
        self.update()

    def _fit(self):
        fm = QFontMetrics(display_font(14, 600))
        w = fm.horizontalAdvance(self.text()) + 30
        if self.icon:
            w += 24
        if self.chevron:
            w += 18
        self.setFixedWidth(max(44, w))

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
            p.setOpacity(0.38)
        if self.primary:
            bg, fg = _c("accent"), _c("on_accent")
        elif self.isChecked():
            bg, fg = _c("primary_container"), _c("on_primary_container")
        elif self.tonal:
            bg = _c("surface_container_highest") if self._hov else _alpha(_c("surface_container_highest"), 165)
            fg = _c("fg")
        elif self._hov:
            bg, fg = _alpha(_c("surface_container_highest"), 190), _c("fg")
        else:
            bg, fg = QColor(0, 0, 0, 0), _c("fg")
        _round(p, QRectF(self.rect()), 20, bg)
        x = 15.0
        if self.icon:
            p.drawPixmap(QPointF(x, (self.height() - 19) / 2), mat(self.icon, fg, 19))
            x += 24
        p.setPen(fg)
        p.setFont(display_font(14, 600))
        tw = self.width() - x - (26 if self.chevron else 12)
        p.drawText(QRectF(x, 0, tw, self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        if self.chevron:
            p.drawPixmap(QPointF(self.width() - 24, (self.height() - 16) / 2), mat("arrow_down", fg, 16))
        p.end()


class _ToggleChip(QAbstractButton):
    """Small checkable pill (Aa / W / .* and card options)."""

    def __init__(self, text: str, tip: str = "", fn=None):
        super().__init__()
        self.setText(text)
        self.setCheckable(True)
        self.setAccessibleName(tip or text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(32)
        fm = QFontMetrics(display_font(13, 600))
        self.setFixedWidth(max(40, fm.horizontalAdvance(text) + 26))
        self._hov = False
        if fn is not None:
            self.clicked.connect(lambda _=False: fn())
        theme.changed.connect(self.update)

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
            p.setOpacity(0.38)
        if self.isChecked():
            bg, fg = _c("primary_container"), _c("on_primary_container")
        elif self._hov:
            bg, fg = _c("surface_container_highest"), _c("fg")
        else:
            bg, fg = _alpha(_c("surface_container_highest"), 140), _c("fg_dim")
        _round(p, QRectF(self.rect()), 16, bg)
        p.setPen(fg)
        p.setFont(display_font(13, 600))
        p.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, self.text())
        p.end()


class _Chip(QAbstractButton):
    """Status / info chip: quiet tonal pill, optionally clickable."""

    def __init__(self, text: str = "", fn=None, strong: bool = False, h: int = 30):
        super().__init__()
        self.strong, self._hov, self.keep = strong, False, False
        self.setText(text)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(h)
        if fn is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.clicked.connect(lambda _=False: fn())
        theme.changed.connect(self.update)
        self._fit()

    def setText(self, text: str):  # noqa: N802 - Qt name
        super().setText(text)
        self._fit()
        self.update()

    def _fit(self):
        fm = QFontMetrics(display_font(12, 500))
        w = max(34, fm.horizontalAdvance(self.text()) + 24) if self.text() else 0
        self.setFixedWidth(max(w, 56) if getattr(self, "keep", False) else w)
        self.setVisible(bool(self.text()) or getattr(self, "keep", False))

    def enterEvent(self, e):
        self._hov = True
        self.update()

    def leaveEvent(self, e):
        self._hov = False
        self.update()

    def paintEvent(self, _):
        if not self.text():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.strong:
            bg, fg = _c("tertiary_container"), _c("on_tertiary_container")
        elif self._hov and self.cursor().shape() == Qt.CursorShape.PointingHandCursor:
            bg, fg = _c("surface_container_highest"), _c("fg")
        else:
            bg, fg = _alpha(_c("surface_container_highest"), 120), _c("fg_dim")
        _round(p, QRectF(self.rect()), self.height() / 2, bg)
        p.setPen(fg)
        p.setFont(display_font(12, 500))
        p.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, self.text())
        p.end()


class _Pill(QFrame):
    """A floating toolbar island on the shared Quick Look line:
    y=QL_LINE_Y, height QL_LINE_H (42) — same line as every other page
    and the overlay prev/next/close dock."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(QL_LINE_H)
        theme.changed.connect(self.update)

    def minimumSizeHint(self):  # noqa: N802 - Qt name
        # shrinkable: the page overflow logic hides buttons as width drops;
        # a hard minimum here would stop a tiled window ever getting narrow
        return QSize(0, QL_LINE_H)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        _round(p, QRectF(self.rect()), QL_LINE_H / 2, _c("surface_container_high"))
        p.end()


class _Card(QWidget):
    """Floating rounded card (search / info / goto / shortcuts / zoom)."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.hide()
        self._fx = QGraphicsOpacityEffect(self)
        self._fx.setOpacity(1.0)
        self.setGraphicsEffect(self._fx)
        self._anim = QPropertyAnimation(self._fx, b"opacity", self)
        self._anim.setDuration(170)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        theme.changed.connect(self.update)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        _round(p, QRectF(self.rect()), 24, _c("surface_container_high"))
        p.end()

    def pop(self):
        self.adjustSize()
        self.show()
        self.raise_()
        self._anim.stop()
        self._fx.setOpacity(0.0)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()


class _Field(QLineEdit):
    """Pill text field; Enter / Shift+Enter / Esc routed to callbacks."""

    def __init__(self, placeholder: str = ""):
        super().__init__()
        self.setPlaceholderText(placeholder)
        self.setFixedHeight(34)
        self.setFont(body_font(14, 400))
        self.on_enter = None
        self.on_shift_enter = None
        self.on_escape = None
        self.error = False
        theme.changed.connect(self._style)
        self._style()

    def _style(self):
        bg = theme.c["error_container"] if self.error else theme.c["surface_container_low"]
        fg = theme.c["on_error_container"] if self.error else theme.c["fg"]
        self.setStyleSheet(
            f"QLineEdit{{background:{bg}; color:{fg}; border:2px solid transparent; border-radius:16px;"
            f" padding:0 16px; selection-background-color:{theme.c['primary_container']};"
            f" selection-color:{theme.c['on_primary_container']};}}"
            f"QLineEdit:focus{{border:2px solid {theme.c['accent']};}}")

    def set_error(self, on: bool):
        if self.error != on:
            self.error = on
            self._style()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            fn = self.on_shift_enter if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else self.on_enter
            if fn is not None:
                fn()
                e.accept()
                return
        elif e.key() == Qt.Key.Key_Escape and self.on_escape is not None:
            self.on_escape()
            e.accept()
            return
        super().keyPressEvent(e)


class _Slider(QWidget):
    """Round Material slider: pill track, filled part, circle thumb."""

    changed = pyqtSignal(int)

    def __init__(self, lo: int, hi: int, value: int):
        super().__init__()
        self.lo, self.hi, self.value = lo, hi, value
        self.setFixedHeight(34)
        self.setMinimumWidth(150)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.changed.connect(self.update)

    def set_value(self, v: int, emit: bool = False):
        v = max(self.lo, min(self.hi, int(v)))
        if v != self.value:
            self.value = v
            self.update()
            if emit:
                self.changed.emit(v)

    def _x(self) -> float:
        return 14 + (self.width() - 28) * (self.value - self.lo) / max(1, self.hi - self.lo)

    def _set_from_x(self, x: float):
        frac = max(0.0, min(1.0, (x - 14) / max(1, self.width() - 28)))
        self.set_value(round(self.lo + frac * (self.hi - self.lo)), emit=True)

    def mousePressEvent(self, e):
        self._set_from_x(e.position().x())

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.MouseButton.LeftButton:
            self._set_from_x(e.position().x())

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cy = self.height() / 2
        _round(p, QRectF(4, cy - 4, self.width() - 8, 8), 4, _alpha(_c("surface_container_highest"), 200))
        _round(p, QRectF(4, cy - 4, max(8.0, self._x() - 4), 8), 4, _c("accent"))
        _round(p, QRectF(self._x() - 11, cy - 11, 22, 22), 11, _c("accent"))
        _round(p, QRectF(self._x() - 4, cy - 4, 8, 8), 4, _c("on_accent"))
        p.end()


class _Gutter(QWidget):
    """Line numbers, frameless on the page surface (4.3.0: no tonal strip);
    current line gets a pill.  Click / drag selects lines."""

    def __init__(self, ed: "CodeEdit"):
        super().__init__(ed)
        self.ed = ed
        self._anchor = -1
        theme.changed.connect(self.update)

    def _line_at(self, y: int) -> int:
        blk = self.ed.firstVisibleBlock()
        top = round(self.ed.blockBoundingGeometry(blk).translated(self.ed.contentOffset()).top())
        while blk.isValid():
            bottom = top + round(self.ed.blockBoundingRect(blk).height())
            if y < bottom:
                return blk.blockNumber()
            blk = blk.next()
            top = bottom
        return self.ed.blockCount() - 1

    def mousePressEvent(self, e):
        self._anchor = self._line_at(int(e.position().y()))
        self.ed.select_lines(self._anchor, self._anchor)
        self.ed.setFocus()

    def mouseMoveEvent(self, e):
        if self._anchor >= 0 and e.buttons() & Qt.MouseButton.LeftButton:
            self.ed.select_lines(self._anchor, self._line_at(int(e.position().y())))

    def wheelEvent(self, e):
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.ed.wheel_zoom(e)
            e.accept()
            return
        sb = self.ed.verticalScrollBar()
        sb.setValue(sb.value() - int(e.angleDelta().y() / 120 * 3))
        e.accept()

    def paintEvent(self, e):
        ed = self.ed
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()          # no strip: numbers sit on the flat surface
        cur = ed.textCursor().blockNumber()
        blk = ed.firstVisibleBlock()
        top = round(ed.blockBoundingGeometry(blk).translated(ed.contentOffset()).top())
        lh = ed.fontMetrics().height()
        while blk.isValid() and top <= e.rect().bottom():
            bottom = top + round(ed.blockBoundingRect(blk).height())
            if blk.isVisible() and bottom >= e.rect().top():
                n = blk.blockNumber()
                if n == cur and ed.curline:
                    _round(p, QRectF(5, top + 1, w - 10, lh - 2), (lh - 2) / 2, _c("primary_container"))
                    p.setPen(_c("on_primary_container"))
                    p.setFont(display_font(ed.gutter_px(), 600))
                else:
                    p.setPen(_alpha(_c("fg_dim"), 175))
                    p.setFont(display_font(ed.gutter_px(), 500))
                p.drawText(QRectF(0, top, w - 10, lh),
                           Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(n + 1))
            blk = blk.next()
            top = bottom
        p.end()


class _Minimap(QWidget):
    """Painted whole-file overview: syntax-coloured line bars, rounded viewport
    indicator, find ticks, click / drag to scroll."""

    def __init__(self, ed: "CodeEdit"):
        super().__init__()
        self.ed = ed
        self.setFixedWidth(88)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cache = None
        self._cache_key = None
        self._drag = False
        theme.changed.connect(self.invalidate)
        ed.verticalScrollBar().valueChanged.connect(lambda _v: self.update())
        ed.cursorPositionChanged.connect(self.update)

    def invalidate(self, *_):
        self._cache = None
        self.update()

    def pitch(self, lines: int | None = None) -> float:
        """Bar pitch: grows with text zoom, shrinks to fit long files."""
        lines = max(1, lines if lines is not None else self.ed.blockCount())
        top = max(3.4, min(8.0, 5.4 * self.ed.pt / DEF_PT))
        return min(top, max(1.4, (self.height() - 18) / lines))

    def _rebuild(self):
        from PyQt6.QtGui import QPixmap
        w, h = max(10, self.width()), max(10, self.height())
        pm = QPixmap(w, h)
        pm.fill(QColor(0, 0, 0, 0))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        doc = self.ed.document()
        lines = max(1, doc.blockCount())
        pad = 9.0
        lh = self.pitch(lines)
        bar_h = max(1.4, lh * 0.62)
        char_w = (w - pad * 2) / 44.0
        plain = _alpha(_c("fg_dim"), 150)
        blk = doc.firstBlock()
        i = 0
        stride = max(1, lines // 6000)          # huge files: sample, never stall the UI
        while blk.isValid():
            y = pad + i * lh
            text = blk.text()
            if text.strip():
                lead = len(text) - len(text.lstrip())
                x0 = pad + min(lead, 40) * char_w
                segs = blk.layout().formats() if blk.layout() else []
                if segs:
                    for r in segs:
                        sx = pad + r.start * char_w
                        sw = max(1.6, r.length * char_w)
                        if sx > w - pad:
                            break
                        col = r.format.foreground().color()
                        col.setAlpha(205)
                        _round(p, QRectF(sx, y, min(sw, w - pad - sx), bar_h), bar_h / 2, col)
                else:
                    sw = min(len(text) * char_w, w - pad - x0)
                    _round(p, QRectF(x0, y, max(2.0, sw), bar_h), bar_h / 2, plain)
            for _ in range(stride):
                if blk.isValid():
                    blk = blk.next()
            i += stride
        p.end()
        self._cache = pm

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # frameless (4.3.0): no card behind the minimap bars
        if self._cache is None or self._cache.size() != self.size():
            self._rebuild()
        p.drawPixmap(0, 0, self._cache)
        lines = max(1, self.ed.blockCount())
        pad = 9.0
        lh = self.pitch(lines)
        sb = self.ed.verticalScrollBar()
        total = sb.maximum() + sb.pageStep()
        if total > 0 and sb.maximum() > 0 and sb.pageStep() / total < 0.92:
            frac_h = sb.pageStep() / total
            frac_y = sb.value() / total
            vh = max(26.0, (self.height() - pad * 2) * frac_h)
            vy = pad + (self.height() - pad * 2) * frac_y
            vy = min(vy, self.height() - pad - vh)
            _round(p, QRectF(3, vy, self.width() - 6, vh), 12, _alpha(_c("primary_container"), 48))
            p.setPen(_alpha(_c("accent"), 95))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(3.5, vy + 0.5, self.width() - 7, vh - 1), 12, 12)
        # find ticks + cursor line tick
        page = getattr(self.ed, "page", None)
        if page is not None and page.hits:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_c("tertiary"))
            seen = set()
            for s, _e in page.hits[:800]:
                ln = self.ed.document().findBlock(s).blockNumber()
                if ln in seen:
                    continue
                seen.add(ln)
                _round(p, QRectF(self.width() - 7, pad + ln * lh, 4, max(2.0, lh)), 2, _c("tertiary"))
        cur = self.ed.textCursor().blockNumber()
        _round(p, QRectF(3, pad + cur * lh - 0.5, 4, max(2.5, lh + 1)), 2, _c("accent"))
        p.end()

    def _jump(self, y: float):
        sb = self.ed.verticalScrollBar()
        total = sb.maximum() + sb.pageStep()
        if total <= 0:
            return
        frac = max(0.0, min(1.0, (y - 9) / max(1, self.height() - 18)))
        sb.setValue(int(frac * total - sb.pageStep() / 2))

    def mousePressEvent(self, e):
        self._drag = True
        self._jump(e.position().y())

    def mouseMoveEvent(self, e):
        if self._drag:
            self._jump(e.position().y())

    def mouseReleaseEvent(self, _e):
        self._drag = False

    def wheelEvent(self, e):
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.ed.wheel_zoom(e)
            e.accept()
            return
        sb = self.ed.verticalScrollBar()
        sb.setValue(sb.value() - int(e.angleDelta().y() / 120 * 3))
        e.accept()


class CodeEdit(QPlainTextEdit):
    zoomed = pyqtSignal(int)               # Ctrl + wheel: +1 / -1

    def __init__(self):
        super().__init__()
        self.page = None                   # TextPage, set by its owner
        self.numbers = True
        self.guides = True
        self.curline = True
        self.brackets_on = True
        self.tab_w = 4
        self.pt = DEF_PT
        self._wheel_acc = 0.0
        self.bg = solid("panel")   # frameless: same surface as the overlay
        self.bracket_pair: tuple[int, int] | None = None
        self.occurrences: list[tuple[int, int]] = []
        self.gutter = _Gutter(self)
        self.setObjectName("qlcode")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setCursorWidth(0)             # caret is painted (rounded, accent, blinking)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(2)  # tiny: wrap lines must (nearly) align with first lines
        self.viewport().setAutoFillBackground(False)
        self.setAutoFillBackground(False)
        self._caret_on = True
        self._blink = QTimer(self)
        self._blink.setInterval(530)
        self._blink.timeout.connect(self._tick)
        self.blockCountChanged.connect(self._margin)
        self.updateRequest.connect(self._scrolled)
        self.cursorPositionChanged.connect(self._cursor)
        self._margin()
        self._restyle()

    # ── theme / zoom ──
    def gutter_px(self) -> int:
        return max(10, min(19, round(self.pt * 0.86)))

    def apply_pt(self, pt: int):
        """Apply the zoom size for real.  setFont() alone never worked:
        the app stylesheet pins QPlainTextEdit to fs(11)px and stylesheet
        fonts beat widget fonts, so the % changed but the glyphs did not
        (the user's 'code zoom doesn't work').  The size therefore also
        goes into this editor's own #qlcode stylesheet (higher
        specificity) and the document default font."""
        self.pt = max(MIN_PT, min(MAX_PT, int(pt)))
        font = code_font(self.pt)
        self.setFont(font)
        self.document().setDefaultFont(font)
        self.setTabStopDistance(QFontMetrics(font).horizontalAdvance(" ") * self.tab_w)
        self._restyle()
        self._margin()
        self.gutter.update()
        self.viewport().update()

    def wheel_zoom(self, e):
        """Ctrl+wheel, accumulated: a mouse notch (120) is one step,
        touchpad pixel deltas add up instead of every tiny event
        jumping a whole step (or a horizontal delta zooming out)."""
        ad, pd = e.angleDelta(), e.pixelDelta()
        delta = ad.y() if ad.y() else pd.y() * 2.4
        if not delta:
            return
        self._wheel_acc += delta
        steps = int(self._wheel_acc / 120)          # truncates toward zero
        if steps:
            self._wheel_acc -= steps * 120
            self.zoomed.emit(steps)

    def _restyle(self):
        self.bg = solid("panel")   # no lighter code rectangle (4.3.0)
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.Base, QColor(0, 0, 0, 0))
        pal.setColor(QPalette.ColorRole.Text, _c("fg"))
        pal.setColor(QPalette.ColorRole.Highlight, _c("primary_container"))
        pal.setColor(QPalette.ColorRole.HighlightedText, _c("on_primary_container"))
        self.setPalette(pal)
        font = code_font(self.pt)
        fams = ", ".join(f'"{f}"' for f in font.families()) or "monospace"
        self.setStyleSheet(
            f"QPlainTextEdit#qlcode{{background:transparent; border:none; padding:0;"
            f" font-family:{fams}, monospace; font-size:{font.pixelSize()}px;"
            f" color:{theme.c['fg']};}}"
            "QScrollBar:vertical{background:transparent; width:11px; margin:6px 2px 6px 0;}"
            f"QScrollBar::handle:vertical{{background:{theme.c['surface_container_highest']};"
            " border-radius:5px; min-height:34px;}"
            f"QScrollBar::handle:vertical:hover{{background:{theme.c['accent']};}}"
            "QScrollBar:horizontal{background:transparent; height:11px; margin:0 6px 2px 6px;}"
            f"QScrollBar::handle:horizontal{{background:{theme.c['surface_container_highest']};"
            " border-radius:5px; min-width:34px;}"
            f"QScrollBar::handle:horizontal:hover{{background:{theme.c['accent']};}}"
            "QScrollBar::add-line,QScrollBar::sub-line{width:0;height:0;}"
            "QScrollBar::add-page,QScrollBar::sub-page{background:transparent;}")
        self.gutter.update()
        self.viewport().update()

    def _tick(self):
        self._caret_on = not self._caret_on
        self.viewport().update(self.cursorRect().adjusted(-3, -2, 5, 2))

    def _cursor(self):
        self._caret_on = True
        if self.hasFocus():
            self._blink.start()
        self.viewport().update()
        self.gutter.update()

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self._caret_on = True
        self._blink.start()
        self.viewport().update()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self._blink.stop()
        self.viewport().update()

    # ── gutter geometry ──
    def gutter_width(self) -> int:
        if not self.numbers:
            return 8
        digits = max(3, len(str(self.blockCount())))
        adv = QFontMetrics(display_font(self.gutter_px(), 600)).horizontalAdvance("9")
        return round(self.pt * 0.8) + 12 + adv * digits

    def set_numbers(self, on: bool):
        self.numbers = on
        self._margin()
        self.gutter.setVisible(True)

    def _margin(self, *_):
        self.setViewportMargins(self.gutter_width(), 6, 4, 6)
        self._place()

    def _place(self):
        vp = self.viewport().geometry()
        w = self.gutter_width()
        self.gutter.setGeometry(QRect(vp.left() - w, 0, w, self.height()))

    def _scrolled(self, rect, dy):
        if dy:
            self.gutter.scroll(0, dy)
            self.gutter.update()
        else:
            self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._margin()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place()               # frameless: no rounded mask/clip

    def select_lines(self, a: int, b: int):
        doc = self.document()
        lo, hi = min(a, b), max(a, b)
        start = doc.findBlockByNumber(lo)
        end = doc.findBlockByNumber(hi)
        c = self.textCursor()
        c.setPosition(start.position())
        c.setPosition(end.position() + max(0, end.length() - 1), QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(c)

    # ── painting under / over the text ──
    def _visible_range(self) -> tuple[int, int]:
        first = self.firstVisibleBlock()
        blk, top = first, round(self.blockBoundingGeometry(first).translated(self.contentOffset()).top())
        last = first
        while blk.isValid() and top <= self.viewport().height():
            last = blk
            top += round(self.blockBoundingRect(blk).height())
            blk = blk.next()
        return first.position(), last.position() + last.length()

    def _span_rects(self, s: int, e: int):
        """Viewport rects covering document span [s, e) (one per visual line)."""
        doc = self.document()
        blk = doc.findBlock(s)
        while blk.isValid() and blk.position() < e:
            bs, be = blk.position(), blk.position() + max(0, blk.length() - 1)
            lo, hi = max(s, bs), min(e, be)
            if hi >= lo:
                c1, c2 = QTextCursor(doc), QTextCursor(doc)
                c1.setPosition(lo)
                c2.setPosition(hi)
                r1, r2 = self.cursorRect(c1), self.cursorRect(c2)
                if r1.top() == r2.top():
                    yield QRectF(r1.x(), r1.y(), max(3.0, r2.x() - r1.x()), r1.height())
                else:                                # wrapped span: wash to the line ends
                    yield QRectF(r1.x(), r1.y(), self.viewport().width() - r1.x() - 14, r1.height())
                    y = r1.bottom()
                    while y < r2.top():
                        yield QRectF(2, y, self.viewport().width() - 16, r1.height())
                        y += r1.height()
                    yield QRectF(2, r2.y(), max(3.0, r2.x() - 2), r2.height())
            blk = blk.next()

    def paintEvent(self, e):
        vp = self.viewport()
        p = QPainter(vp)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(vp.rect(), self.bg)
        page = self.page
        lo_pos, hi_pos = self._visible_range()
        # current-line rounded wash
        if self.curline:
            blk = self.textCursor().block()
            geo = self.blockBoundingGeometry(blk).translated(self.contentOffset())
            wash = mix(self.bg, _c("primary"), 0.13)
            _round(p, QRectF(6, geo.top() + 1, vp.width() - 18, geo.height() - 2),
                   min(11.0, geo.height() / 2), wash)
        # indent guides
        if self.guides:
            char_w = QFontMetrics(self.font()).horizontalAdvance(" ")
            step = char_w * self.tab_w
            p.setPen(_alpha(_c("fg_dim"), 78))
            blk = self.firstVisibleBlock()
            top = round(self.blockBoundingGeometry(blk).translated(self.contentOffset()).top())
            while blk.isValid() and top <= vp.height():
                hgt = round(self.blockBoundingRect(blk).height())
                text = blk.text()
                indent = 0
                for ch in text:
                    if ch == " ":
                        indent += 1
                    elif ch == "\t":
                        indent += self.tab_w - (indent % self.tab_w)
                    else:
                        break
                depth = indent // self.tab_w if text.strip() else 0
                for d in range(depth):
                    x = 2 + d * step + 0.5
                    p.drawLine(QPointF(x, top + 2), QPointF(x, top + hgt - 2))
                blk = blk.next()
                top += hgt
        # occurrence + find highlights (rounded, under the glyphs)
        def wash_spans(spans, color, current=-1, current_color=None):
            for i, (s, e2) in enumerate(spans[:600]):
                if e2 < lo_pos or s > hi_pos:
                    continue
                col = current_color if i == current and current_color is not None else color
                for r in self._span_rects(s, e2):
                    _round(p, r.adjusted(-2, 1, 2, -1), 6, col)
        if page is not None and page.hits:
            wash_spans(page.hits, mix(self.bg, _c("tertiary"), 0.55),
                       current=page.hit_i, current_color=mix(self.bg, _c("accent"), 0.72))
        elif self.occurrences:
            wash_spans(self.occurrences, mix(self.bg, _c("primary"), 0.20))
        # bracket pair
        if self.brackets_on and self.bracket_pair:
            for pos in self.bracket_pair:
                if lo_pos <= pos <= hi_pos:
                    for r in self._span_rects(pos, pos + 1):
                        _round(p, r.adjusted(-2, 1, 2, -1), 6, _alpha(_c("primary_container"), 220))
        p.end()
        super().paintEvent(e)
        # rounded accent caret
        if self.hasFocus() and self._caret_on and not self.isReadOnly():
            r = self.cursorRect()
            p = QPainter(vp)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            _round(p, QRectF(r.x() - 1, r.y() + 2, 2.6, max(8, r.height() - 4)), 1.3, _c("accent"))
            p.end()

    # ── keys / wheel / menu ──
    def wheelEvent(self, e):
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.wheel_zoom(e)
            e.accept()
            return
        super().wheelEvent(e)

    def keyPressEvent(self, e):
        page, k, m = self.page, e.key(), e.modifiers()
        ctrl = bool(m & Qt.KeyboardModifier.ControlModifier)
        alt = bool(m & Qt.KeyboardModifier.AltModifier)
        shift = bool(m & Qt.KeyboardModifier.ShiftModifier)
        if page is not None:
            if k == Qt.Key.Key_Escape and page.escape():
                e.accept()
                return
            if k == Qt.Key.Key_F1:
                page.toggle_shortcuts()
                e.accept()
                return
            if k == Qt.Key.Key_F11:
                page.toggle_full()
                e.accept()
                return
            if ctrl and k in (Qt.Key.Key_Plus, Qt.Key.Key_Equal, Qt.Key.Key_Minus,
                              Qt.Key.Key_Underscore, Qt.Key.Key_0):
                page.zoom_key(k)
                e.accept()
                return
            if ctrl and k == Qt.Key.Key_Slash:
                page.toggle_comment()
                e.accept()
                return
            if ctrl and k == Qt.Key.Key_H:
                page.toggle_search(True, replace=True)
                e.accept()
                return
            if alt and k == Qt.Key.Key_Z:
                page.set_wrap(not page.wrap.isChecked())
                e.accept()
                return
            if ctrl and shift and k == Qt.Key.Key_D:
                page.duplicate_line()
                e.accept()
                return
            if alt and k in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                page.move_line(-1 if k == Qt.Key.Key_Up else 1)
                e.accept()
                return
            if k == Qt.Key.Key_Tab and self.textCursor().hasSelection():
                page.indent_selection(1)
                e.accept()
                return
            if k == Qt.Key.Key_Backtab:
                page.indent_selection(-1)
                e.accept()
                return
        super().keyPressEvent(e)

    def contextMenuEvent(self, e):
        page = self.page
        if page is None:
            return
        sel = self.textCursor().hasSelection()
        ro = self.isReadOnly()
        # standard ExpressiveMenu (icon chips, left labels, quiet checked
        # wash, shortcut pills) — plain/compact centred the labels, painted
        # checked rows as solid blocks and let pills overlap the text
        m = ExpressiveMenu(self, organize=False)
        m.add_entry("Copy", "copy", lambda: self.copy(), enabled=sel, shortcut="Ctrl+C")
        m.add_entry("Cut", "cut", lambda: self.cut(), enabled=sel and not ro, shortcut="Ctrl+X")
        m.add_entry("Paste", "paste", lambda: self.paste(), enabled=not ro, shortcut="Ctrl+V")
        m.add_entry("Select all", "select_all", lambda: self.selectAll(), shortcut="Ctrl+A")
        m.addSeparator()
        m.add_entry("Comment / uncomment", "rename", page.toggle_comment, enabled=not ro,
                    shortcut="Ctrl+/")
        m.add_entry("Duplicate line", "copy", page.duplicate_line, enabled=not ro,
                    shortcut="Ctrl+Shift+D")
        m.addSeparator()
        m.add_entry("Find & replace", "search", lambda: page.toggle_search(True), shortcut="Ctrl+F")
        m.add_entry("Go to line", "sort", lambda: page.toggle_goto(True), shortcut="Ctrl+G")
        m.popup(e.globalPos())


def _label(text: str, px: int = 13, weight: int = 400, dim: bool = False, display: bool = False) -> QLabel:
    lb = QLabel(text)
    lb.setFont(display_font(px, weight) if display else body_font(px, weight))
    lb.setStyleSheet(f"color:{theme.c['fg_dim'] if dim else theme.c['fg']}; background:transparent;")
    theme.changed.connect(lambda: lb.setStyleSheet(
        f"color:{theme.c['fg_dim'] if dim else theme.c['fg']}; background:transparent;"))
    return lb


class _Stage(QFrame):
    """Frameless (4.3.0): transparent — no rounded panel around the code;
    the overlay's flat surface shows through edge-to-edge."""


class _CodeFrame(QFrame):
    """Frameless (4.3.0): transparent holder, no code card/rectangle."""


class _StatusPill(QFrame):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(36)
        theme.changed.connect(self.update)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        _round(p, QRectF(self.rect()), 18, _c("surface_container"))
        p.end()


class TextPage(QlPage):
    LIMIT = 3 * 1024 * 1024

    def __init__(self, ql):
        super().__init__(ql)
        self.path = ""
        self.crlf = False
        self.mixed_endings = False
        self.encoding = "UTF-8"
        self.file_size = 0
        self.lang = "Plain text"
        self.big = False
        self.pt = self._get_int("ql_text_pt", DEF_PT, MIN_PT, MAX_PT)
        self.tab_w = self._get_int("ql_text_tab", 4, 2, 8)
        self.hits: list[tuple[int, int]] = []
        self.hit_i = -1
        self._regex_error = False

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        # ── floating pill islands in the top corners (4.0.0): no layout
        # row, no slab behind them; the code shows all around ──
        left = _Pill()
        self.left_pill = left
        lh = QHBoxLayout(left)
        lh.setContentsMargins(4, 4, 4, 4)
        lh.setSpacing(2)
        self.b_lang = _PillBtn("Plain text", chevron=True, tonal=True,
                               tip="Language used for the colours", fn=self._lang_menu)
        lh.addWidget(self.b_lang)
        lh.addSpacing(10)
        self.b_undo = _CircleBtn("undo", "Undo (Ctrl+Z)", lambda: self.edit.undo())
        self.b_redo = _CircleBtn("redo", "Redo (Ctrl+Shift+Z)", lambda: self.edit.redo())
        lh.addWidget(self.b_undo)
        lh.addWidget(self.b_redo)
        lh.addSpacing(10)
        self.b_find = _CircleBtn("search", "Find & replace (Ctrl+F)", lambda: self.toggle_search(),
                                 checkable=True)
        self.b_goto = _CircleBtn("sort", "Go to line (Ctrl+G)", lambda: self.toggle_goto())
        lh.addWidget(self.b_find)
        lh.addWidget(self.b_goto)
        right = _Pill()
        self.right_pill = right
        rh = QHBoxLayout(right)
        rh.setContentsMargins(4, 4, 4, 4)
        rh.setSpacing(2)
        self.b_zoom_out = _CircleBtn("zoom_out", "Smaller text (Ctrl+-)", lambda: self.set_pt(self.pt - 1))
        self.b_pt = _PillBtn("100%", tonal=True, tip="Text size", fn=lambda: self.toggle_zoom())
        self.b_zoom_in = _CircleBtn("zoom_in", "Bigger text (Ctrl++)", lambda: self.set_pt(self.pt + 1))
        rh.addWidget(self.b_zoom_out)
        rh.addWidget(self.b_pt)
        rh.addWidget(self.b_zoom_in)
        rh.addSpacing(10)
        self.wrap = _CircleBtn("wrap", "Wrap long lines (Alt+Z)", lambda: self.set_wrap(self.wrap.isChecked()),
                               checkable=True)
        self.b_num = _PillBtn("123", tip="Line numbers", checkable=True,
                              fn=lambda: self._set_numbers(self.b_num.isChecked()))
        self.b_num.setFixedWidth(52)
        self.b_minimap = _CircleBtn("preview", "Minimap", lambda: self.set_minimap(self.b_minimap.isChecked()),
                                    checkable=True)
        rh.addWidget(self.wrap)
        rh.addWidget(self.b_num)
        rh.addWidget(self.b_minimap)
        rh.addSpacing(10)
        self.b_info = _CircleBtn("info", "File info", lambda: self.toggle_info(), checkable=True)
        self.b_keys = _CircleBtn("keyboard", "Keyboard shortcuts (F1)", lambda: self.toggle_shortcuts())
        self.b_copy = _CircleBtn("copy", "Copy", self._copy_smart)
        self.b_save = _PillBtn("Save", icon="save", tip="Save (Ctrl+S)", fn=lambda: self.save(False), tonal=True)
        self.b_more = _CircleBtn("menu", "More options", self._more_menu)
        rh.addWidget(self.b_info)
        rh.addWidget(self.b_keys)
        rh.addWidget(self.b_copy)
        rh.addSpacing(6)
        rh.addWidget(self.b_save)
        rh.addWidget(self.b_more)

        # ── frameless code + minimap, status pill floats over it ──
        self.stage = _Stage()
        sv = QVBoxLayout(self.stage)
        self._stage_lay = sv
        sv.setContentsMargins(0, QL_LINE_Y + QL_LINE_H + QL_LINE_GAP, 0, 0)  # below the one line, else edge-to-edge
        sv.setSpacing(0)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.code_frame = _CodeFrame()
        cf = QVBoxLayout(self.code_frame)
        cf.setContentsMargins(0, 0, 0, 0)
        self.edit = CodeEdit()
        self.edit.page = self
        cf.addWidget(self.edit)
        row.addWidget(self.code_frame, 1)
        self.minimap = _Minimap(self.edit)
        row.addWidget(self.minimap, 0, Qt.AlignmentFlag.AlignTop)
        sv.addLayout(row, 1)

        status = _StatusPill()
        sh = QHBoxLayout(status)
        sh.setContentsMargins(4, 4, 4, 4)
        sh.setSpacing(4)
        self.pos = _Chip("Ln 1, Col 1", h=28,
                         fn=lambda: self.toggle_goto(True, anchor=self.pos, align="left"))
        self.note = _Chip("", h=28)
        self.state_chip = _Chip("", h=28)
        self.sel_chip = _Chip("", h=28)
        self.words_chip = _Chip("", h=28)
        self.enc_chip = _Chip("UTF-8 · LF", h=28,
                              fn=lambda: self.toggle_info(True, anchor=self.enc_chip, align="left"))
        sh.addWidget(self.pos)
        sh.addWidget(self.note)
        sh.addWidget(self.state_chip)
        sh.addWidget(self.sel_chip)
        sh.addWidget(self.words_chip)
        sh.addWidget(self.enc_chip)
        self.status_pill = status
        status.setParent(self)         # floats over code bottom, no row
        v.addWidget(self.stage, 1)
        self.left_pill.setParent(self)
        self.right_pill.setParent(self)

        self.hl = Highlighter(self.edit.document(), "Plain text", self._dark(), theme.c)
        self.wheel = SmoothWheel(self.edit, 12)                # (the editor scrolls in lines)
        self.edit.zoomed.connect(lambda d: self.set_pt(self.pt + d))
        self.edit.cursorPositionChanged.connect(self._cursor_moved)
        self.edit.undoAvailable.connect(self.b_undo.setEnabled)
        self.edit.redoAvailable.connect(self.b_redo.setEnabled)
        self.edit.textChanged.connect(self._text_changed)

        self._build_search_card()
        self._build_goto_card()
        self._build_zoom_card()
        self._build_info_card()
        self._build_shortcuts_card()
        # every card opens directly below the button that invoked it
        # (anchor, align); toggles re-point this when invoked elsewhere
        self._anchors = {
            self.sbar: (self.b_find, "left"),
            self.goto_card: (self.b_goto, "left"),
            self.zoom_card: (self.b_pt, "center"),
            self.info_card: (self.b_info, "right"),
            self.keys_card: (self.b_keys, "right"),
        }

        self._stimer = QTimer(self)
        self._stimer.setSingleShot(True)
        self._stimer.setInterval(120)
        self._stimer.timeout.connect(lambda: self._search(True))
        self._stats_timer = QTimer(self)
        self._stats_timer.setSingleShot(True)
        self._stats_timer.setInterval(300)
        self._stats_timer.timeout.connect(self._refresh_stats)
        self._mini_timer = QTimer(self)
        self._mini_timer.setSingleShot(True)
        self._mini_timer.setInterval(250)
        self._mini_timer.timeout.connect(self.minimap.invalidate)

        # persisted view options
        self.wrap.setChecked(self._get_bool("ql_text_wrap", True))
        self.set_wrap(self.wrap.isChecked(), save=False)
        self.b_num.setChecked(self._get_bool("ql_text_numbers", True))
        self._set_numbers(self.b_num.isChecked(), save=False)
        self.b_minimap.setChecked(self._get_bool("ql_text_minimap", True))
        self.set_minimap(self.b_minimap.isChecked(), save=False)
        self.edit.curline = self._get_bool("ql_text_curline", True)
        self.edit.guides = self._get_bool("ql_text_guides", True)
        self.edit.brackets_on = self._get_bool("ql_text_brackets", True)
        self._whitespace = self._get_bool("ql_text_whitespace", False)
        self._apply_whitespace()
        self.set_pt(self.pt, save=False)
        self.b_undo.setEnabled(False)
        self.b_redo.setEnabled(False)
        theme.changed.connect(self._restyle)
        self._restyle()
        self._refresh_stats()

    # ── overlay cards ──
    def _build_search_card(self):
        card = _Card(self)
        self.sbar = card
        cv = QVBoxLayout(card)
        cv.setContentsMargins(14, 14, 14, 14)
        cv.setSpacing(10)
        r1 = QHBoxLayout()
        r1.setSpacing(6)
        self.sedit = _Field("Find")
        self.sedit.setMinimumWidth(150)
        self.sedit.textChanged.connect(lambda _t: self._stimer.start())
        self.sedit.on_enter = lambda: self.next_hit(1)
        self.sedit.on_shift_enter = lambda: self.next_hit(-1)
        self.sedit.on_escape = lambda: self.toggle_search(False)
        self.scount = _Chip("")
        self.b_prev = _CircleBtn("up", "Previous match (Shift+F3)", lambda: self.next_hit(-1))
        self.b_next = _CircleBtn("arrow_down", "Next match (F3)", lambda: self.next_hit(1))
        r1.addWidget(self.sedit, 1)
        r1.addWidget(self.scount)
        r1.addWidget(self.b_prev)
        r1.addWidget(self.b_next)
        r1.addWidget(_CircleBtn("close", "Close (Esc)", lambda: self.toggle_search(False)))
        cv.addLayout(r1)
        r2 = QHBoxLayout()
        r2.setSpacing(6)
        self.redit = _Field("Replace with")
        self.redit.setMinimumWidth(150)
        self.redit.on_enter = self.replace_one
        self.redit.on_escape = lambda: self.toggle_search(False)
        self.b_rep = _PillBtn("Replace", tonal=True, fn=self.replace_one)
        self.b_repall = _PillBtn("All", tonal=True, tip="Replace every match", fn=self.replace_all)
        r2.addWidget(self.redit, 1)
        r2.addWidget(self.b_rep)
        r2.addWidget(self.b_repall)
        cv.addLayout(r2)
        r3 = QHBoxLayout()
        r3.setSpacing(6)
        self.b_case = _ToggleChip("Aa", "Match case", lambda: self._search(False))
        self.b_word = _ToggleChip("Whole word", "Whole words only", lambda: self._search(False))
        self.b_regex = _ToggleChip(".*", "Regular expression", lambda: self._search(False))
        r3.addWidget(self.b_case)
        r3.addWidget(self.b_word)
        r3.addWidget(self.b_regex)
        r3.addStretch(1)
        r3.addWidget(_label("Enter next · Shift+Enter previous", 11, 400, dim=True))
        cv.addLayout(r3)
        card.setFixedWidth(470)

    def _build_goto_card(self):
        card = _Card(self)
        self.goto_card = card
        cv = QVBoxLayout(card)
        cv.setContentsMargins(16, 14, 16, 16)
        cv.setSpacing(10)
        cv.addWidget(_label("Go to line", 16, 600, display=True))
        r = QHBoxLayout()
        r.setSpacing(6)
        self.goto_ed = _Field("Line number")
        self.goto_ed.setValidator(QIntValidator(1, 99999999, self))
        self.goto_ed.on_enter = self._goto_typed
        self.goto_ed.on_escape = lambda: self.toggle_goto(False)
        self.goto_of = _Chip("of 1")
        r.addWidget(self.goto_ed, 1)
        r.addWidget(self.goto_of)
        r.addWidget(_PillBtn("Go", primary=True, fn=self._goto_typed))
        cv.addLayout(r)
        card.setFixedWidth(330)

    def _build_zoom_card(self):
        card = _Card(self)
        self.zoom_card = card
        cv = QVBoxLayout(card)
        cv.setContentsMargins(16, 14, 16, 16)
        cv.setSpacing(8)
        r = QHBoxLayout()
        r.addWidget(_label("Text size", 16, 600, display=True))
        r.addStretch(1)
        self.zoom_pct = _Chip("100%", strong=True)
        r.addWidget(self.zoom_pct)
        cv.addLayout(r)
        self.zoom_slider = _Slider(MIN_PT, MAX_PT, self.pt)
        self.zoom_slider.changed.connect(lambda v: self.set_pt(v))
        cv.addWidget(self.zoom_slider)
        r2 = QHBoxLayout()
        r2.setSpacing(6)
        r2.addWidget(_CircleBtn("zoom_out", "Smaller", lambda: self.set_pt(self.pt - 1)))
        r2.addWidget(_CircleBtn("zoom_in", "Bigger", lambda: self.set_pt(self.pt + 1)))
        r2.addStretch(1)
        self.zoom_pt = _Chip("")
        r2.addWidget(self.zoom_pt)
        r2.addWidget(_PillBtn("Reset", tonal=True, fn=lambda: self.set_pt(DEF_PT)))
        cv.addLayout(r2)
        card.setFixedWidth(330)

    def _build_info_card(self):
        card = _Card(self)
        self.info_card = card
        cv = QVBoxLayout(card)
        cv.setContentsMargins(16, 14, 16, 16)
        cv.setSpacing(6)
        r = QHBoxLayout()
        r.addWidget(_label("File info", 17, 600, display=True))
        r.addStretch(1)
        r.addWidget(_CircleBtn("close", "Close", lambda: self.toggle_info(False)))
        cv.addLayout(r)
        self.info_rows: dict[str, _Chip] = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        for i, name in enumerate(("Lines", "Words", "Characters", "File size", "Encoding",
                                  "Line endings", "Language", "Tab width", "State")):
            grid.addWidget(_label(name, 13, 400, dim=True), i, 0)
            chip = _Chip("—", h=26)
            self.info_rows[name] = chip
            grid.addWidget(chip, i, 1, Qt.AlignmentFlag.AlignRight)
        grid.setColumnStretch(0, 1)
        cv.addLayout(grid)
        card.setFixedWidth(340)

    def _build_shortcuts_card(self):
        card = _Card(self)
        self.keys_card = card
        cv = QVBoxLayout(card)
        cv.setContentsMargins(18, 14, 18, 18)
        cv.setSpacing(10)
        r = QHBoxLayout()
        r.addWidget(_label("Keyboard shortcuts", 17, 600, display=True))
        r.addStretch(1)
        r.addWidget(_CircleBtn("close", "Close", lambda: self.toggle_shortcuts(False)))
        cv.addLayout(r)
        pairs = [("Ctrl+F", "Find"), ("Ctrl+H", "Replace"), ("F3 / Shift+F3", "Next / previous match"),
                 ("Ctrl+G", "Go to line"), ("Ctrl+S", "Save"), ("Ctrl+Z / Ctrl+Shift+Z", "Undo / redo"),
                 ("Ctrl+ + / − / 0", "Text size"), ("Ctrl+wheel", "Text size"),
                 ("Alt+Z", "Wrap lines"), ("Ctrl+/", "Comment / uncomment"),
                 ("Ctrl+Shift+D", "Duplicate line"), ("Alt+↑ / ↓", "Move line"),
                 ("Tab / Shift+Tab", "Indent / dedent"), ("F1", "This card"), ("Esc", "Close card")]
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(5)
        half = (len(pairs) + 1) // 2
        for i, (key, what) in enumerate(pairs):
            col = 0 if i < half else 2
            row = i if i < half else i - half
            grid.addWidget(_Chip(key, strong=True, h=26), row, col)
            grid.addWidget(_label(what, 13, 400), row, col + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        cv.addLayout(grid)
        card.setFixedWidth(600)

    def _fit_minimap(self):
        """Minimap height hugs the file: a 25-line file gets a compact
        strip aligned with the code top, not a full-height empty slab
        with bars floating at the top (the screenshot complaint)."""
        if not hasattr(self, "minimap"):
            return
        avail = max(120, self.height() - (QL_LINE_Y + QL_LINE_H + QL_LINE_GAP) - 16)
        lines = max(1, self.edit.blockCount())
        want = int(lines * max(3.4, min(8.0, 5.4 * self.pt / DEF_PT))) + 18
        self.minimap.setFixedHeight(max(110, min(avail, want)))

    def _place_status(self):
        if hasattr(self, "status_pill"):
            self.status_pill.adjustSize()
            self.status_pill.move(QL_LINE_INSET,
                                  max(8, self.height() - self.status_pill.height() - QL_LINE_INSET))
            self.status_pill.raise_()

    def _place_overlays(self):
        if hasattr(self, "left_pill"):
            reserve = self.ql.nav_reserve() if hasattr(self.ql, "nav_reserve") else 0
            for pill, right in ((self.left_pill, False), (self.right_pill, True)):
                pill.adjustSize()
                x = (max(QL_LINE_INSET, self.width() - reserve - pill.width() - QL_LINE_INSET)
                     if right else QL_LINE_INSET)
                pill.move(x, QL_LINE_Y)          # one line: y=10, height 42
                pill.raise_()
        self._fit_minimap()
        self._place_status()
        # cards: directly below their invoking button, edge-aligned,
        # 8px gap; anchor_below flips/clamps only at the host edges.
        # A hidden invoker (narrow window) falls back to the ⋯ button.
        for card, want_w in ((self.sbar, 470), (self.goto_card, 330), (self.zoom_card, 330),
                             (self.info_card, 340), (self.keys_card, 600)):
            card.setFixedWidth(min(want_w, max(280, self.width() - 32)))
            anchor, align = self._anchors.get(card, (self.b_more, "right"))
            if not anchor.isVisible():
                anchor, align = self.b_more, "right"
            anchor_below(card, anchor, self, gap=QL_LINE_GAP, align=align)
            if card.isVisible():
                card.raise_()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        w = self.width()
        # overflow: quieter buttons leave first; everything stays in the ⋯ menu
        self.b_keys.setVisible(w >= 1120)
        self.b_minimap.setVisible(w >= 980)
        self.b_info.setVisible(w >= 900)
        self.b_undo.setVisible(w >= 860)
        self.b_redo.setVisible(w >= 860)
        self.b_zoom_out.setVisible(w >= 780)
        self.b_zoom_in.setVisible(w >= 780)
        self.b_copy.setVisible(w >= 720)
        self.b_goto.setVisible(w >= 660)
        self.b_num.setVisible(w >= 680)
        self.wrap.setVisible(w >= 640)
        self.b_save.setVisible(w >= 600)
        self.b_pt.setVisible(w >= 540)
        self.words_chip.setVisible(w >= 600)
        self.enc_chip.setVisible(w >= 560)
        self.minimap.setVisible(self.b_minimap.isChecked() and w >= 700)
        self._place_overlays()

    # ── settings ──
    def _get_int(self, key: str, default: int, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int(str(self.ql.win.settings.value(key, default)))))
        except (TypeError, ValueError, AttributeError):
            return default

    def _get_bool(self, key: str, default: bool) -> bool:
        try:
            return str(self.ql.win.settings.value(key, "true" if default else "false")).lower() == "true"
        except AttributeError:
            return default

    def _put(self, key: str, value):
        try:
            self.ql.win.settings.setValue(key, value)
        except AttributeError:
            pass

    # ── look ──
    @staticmethod
    def _dark() -> bool:
        return QColor(theme.c["surface_container_low"]).lightness() < 140

    def _restyle(self):
        self.edit._restyle()
        self.code_frame.bg = self.edit.bg
        self.code_frame.update()
        self.hl.set_language(self.lang, self._dark(), theme.c)
        self.minimap.invalidate()
        self._place_overlays()

    def set_pt(self, pt: int, save: bool = True):
        pt = max(MIN_PT, min(MAX_PT, int(pt)))
        top = self.edit.verticalScrollBar().value()   # keep the same line at the top
        self.pt = pt
        self.edit.tab_w = self.tab_w
        self.edit.apply_pt(pt)
        self.edit.verticalScrollBar().setValue(top)
        pct = f"{round(pt / DEF_PT * 100)}%"
        self.b_pt.setText(pct)
        self.zoom_pct.setText(pct)
        self.zoom_pt.setText(f"{code_font(pt).pixelSize()} px")
        self.zoom_slider.set_value(pt)
        self.b_zoom_out.setEnabled(pt > MIN_PT)
        self.b_zoom_in.setEnabled(pt < MAX_PT)
        self.minimap.invalidate()
        self._fit_minimap()
        if save:
            self._put("ql_text_pt", pt)

    def zoom_key(self, k) -> bool:
        if k in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.set_pt(self.pt + 1)
        elif k in (Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
            self.set_pt(self.pt - 1)
        elif k == Qt.Key.Key_0:
            self.set_pt(DEF_PT)
        else:
            return False
        return True

    def keyPressEvent(self, e):
        # focus may sit on a card field/slider: Ctrl+zoom still works here
        # (the editor handles it itself; the overlay routes it too)
        if e.key() == Qt.Key.Key_F11:
            self.toggle_full()
            e.accept()
            return
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier and self.zoom_key(e.key()):
            e.accept()
            return
        super().keyPressEvent(e)

    # ── view options (all persisted, all mirrored in the ⋯ menu) ──
    def set_wrap(self, on: bool, save: bool = True):
        self.wrap.setChecked(bool(on))
        self.edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth if on
                                  else QPlainTextEdit.LineWrapMode.NoWrap)
        # no stray full-width scrollbar track reading as a rule through
        # the document (D23): hidden when wrapping, as-needed otherwise
        self.edit.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff if on
            else Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        if save:
            self._put("ql_text_wrap", "true" if on else "false")

    _set_wrap = set_wrap

    def _set_numbers(self, on: bool, save: bool = True):
        self.b_num.setChecked(bool(on))
        self.edit.set_numbers(bool(on))
        if save:
            self._put("ql_text_numbers", "true" if on else "false")

    def set_minimap(self, on: bool, save: bool = True):
        self.b_minimap.setChecked(bool(on))
        self.minimap.setVisible(bool(on) and self.width() >= 700)
        if on:
            self.minimap.invalidate()
        self._place_overlays()
        if save:
            self._put("ql_text_minimap", "true" if on else "false")

    def _set_edit_flag(self, attr: str, key: str, on: bool):
        setattr(self.edit, attr, bool(on))
        self.edit.viewport().update()
        self.edit.gutter.update()
        self._put(key, "true" if on else "false")

    def _apply_whitespace(self):
        opt = self.edit.document().defaultTextOption()
        flags = opt.flags()
        if self._whitespace:
            flags |= QTextOption.Flag.ShowTabsAndSpaces
        else:
            flags &= ~QTextOption.Flag.ShowTabsAndSpaces
        opt.setFlags(flags)
        self.edit.document().setDefaultTextOption(opt)
        self.edit.viewport().update()

    def set_whitespace(self, on: bool):
        self._whitespace = bool(on)
        self._apply_whitespace()
        self._put("ql_text_whitespace", "true" if on else "false")

    def set_tab_w(self, n: int):
        self.tab_w = max(2, min(8, int(n)))
        self.edit.tab_w = self.tab_w
        self.set_pt(self.pt, save=False)
        self.edit.viewport().update()
        self._put("ql_text_tab", self.tab_w)
        self._refresh_stats()

    def set_language(self, name: str):
        self.lang = name
        self.b_lang.setText(name if not self.big else "Big file")
        if self.big:
            return
        self.hl.set_language(name, self._dark(), theme.c)
        self.minimap.invalidate()
        self._refresh_stats()

    def _lang_menu(self):
        # standard menu, not plain/compact: left-aligned labels, icon/check
        # chips, quiet checked wash (plain centred labels on solid blocks)
        m = ExpressiveMenu(self, organize=False)
        for name in LANGUAGES:
            m.add_entry(name, None, lambda n=name: self.set_language(n),
                        checked=(name == self.lang), group="view")
        m.exec_anchored(self.b_lang, above=False, align="left")

    def _more_menu(self):
        m = ExpressiveMenu(self, organize=False)
        # toggles show a check chip when on — not checked=True, whose row
        # wash merged six on-rows into one brown block (the complaint)
        def toggle(label, icon, fn, on, shortcut=None):
            m.add_entry(label, "check" if on else icon, fn, group="view", shortcut=shortcut)
        toggle("Line numbers", "view_details",
               lambda: self._set_numbers(not self.b_num.isChecked()), self.b_num.isChecked())
        toggle("Wrap long lines", "wrap",
               lambda: self.set_wrap(not self.wrap.isChecked()), self.wrap.isChecked(), "Alt+Z")
        toggle("Minimap", "preview",
               lambda: self.set_minimap(not self.b_minimap.isChecked()), self.b_minimap.isChecked())
        toggle("Current line highlight", "eye",
               lambda: self._set_edit_flag("curline", "ql_text_curline", not self.edit.curline),
               self.edit.curline)
        toggle("Indent guides", "sort",
               lambda: self._set_edit_flag("guides", "ql_text_guides", not self.edit.guides),
               self.edit.guides)
        toggle("Bracket match", "terminal",
               lambda: self._set_edit_flag("brackets_on", "ql_text_brackets", not self.edit.brackets_on),
               self.edit.brackets_on)
        toggle("Show whitespace", "text_t",
               lambda: self.set_whitespace(not self._whitespace), self._whitespace)
        m.addSeparator()
        tab = m.add_submenu(f"Tab width · {self.tab_w}", "tab")
        for n in (2, 4, 8):
            tab.add_entry(f"{n} spaces", None, lambda n=n: self.set_tab_w(n),
                          checked=(n == self.tab_w), group="view")
        lang = m.add_submenu(f"Language · {self.lang}", "terminal")
        for name in LANGUAGES:
            lang.add_entry(name, None, lambda n=name: self.set_language(n),
                           checked=(name == self.lang), group="view")
        m.addSeparator()
        m.add_entry("Text bigger", "zoom_in", lambda: self.set_pt(self.pt + 1),
                    enabled=self.pt < MAX_PT, shortcut="Ctrl++")
        m.add_entry("Text smaller", "zoom_out", lambda: self.set_pt(self.pt - 1),
                    enabled=self.pt > MIN_PT, shortcut="Ctrl+-")
        m.add_entry("Reset text size", "fit", lambda: self.set_pt(DEF_PT), shortcut="Ctrl+0")
        m.addSeparator()
        m.add_entry("Find & replace", "search",
                    lambda: self.toggle_search(True, anchor=self.b_more, align="right"),
                    shortcut="Ctrl+F")
        m.add_entry("Go to line", "sort",
                    lambda: self.toggle_goto(True, anchor=self.b_more, align="right"),
                    shortcut="Ctrl+G")
        m.add_entry("Copy all", "copy", self._copy_all)
        m.add_entry("Copy selection", "copy", lambda: self.edit.copy(),
                    enabled=self.edit.textCursor().hasSelection())
        m.add_entry("Select all", "select_all", lambda: self.edit.selectAll(), shortcut="Ctrl+A")
        m.addSeparator()
        ro = self.edit.isReadOnly()
        m.add_entry("Comment / uncomment", "rename", self.toggle_comment, enabled=not ro, shortcut="Ctrl+/")
        m.add_entry("Duplicate line", "copy", self.duplicate_line, enabled=not ro, shortcut="Ctrl+Shift+D")
        m.add_entry("File info", "info",
                    lambda: self.toggle_info(True, anchor=self.b_more, align="right"))
        m.add_entry("Keyboard shortcuts", "keyboard",
                    lambda: self.toggle_shortcuts(True, anchor=self.b_more, align="right"),
                    shortcut="F1")
        m.add_entry("Full screen", "fullscreen", self.toggle_full,
                    shortcut="F11")
        m.exec_anchored(self.b_more, above=False, align="right")

    # ── loading / saving ──
    def load(self, path: str) -> bool:
        try:
            with open(path, "rb") as f:
                data = f.read(self.LIMIT + 1)
            self.file_size = os.path.getsize(path)
        except OSError:
            return False
        if b"\0" in data[:8192]:
            return False
        trunc = len(data) > self.LIMIT
        data = data[:self.LIMIT]
        ro, note = trunc, ("Large file — first 3 MB, read only" if trunc else "")
        self.encoding = "UTF-8"
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text, ro, note = data.decode("utf-8", errors="replace"), True, "Not UTF-8 — read only"
            self.encoding = "UTF-8 (invalid bytes)"
        self.path = path
        self.crlf = "\r\n" in text
        self.mixed_endings = self.crlf and bool(re.search(r"(?<!\r)\n", text))
        first = text.split("\n", 1)[0]
        lang = language_for(path, first)
        self.hl.setDocument(None)                          # no colouring work while the text is swapped in
        self.edit.setPlainText(text)
        self.edit.setReadOnly(ro)
        self.edit.document().setModified(False)
        self.edit.document().clearUndoRedoStacks()
        self.big = len(data) > COLOR_LIMIT
        if not self.big:
            self.hl.setDocument(self.edit.document())
        self.lang = lang
        self.b_lang.setText(lang if not self.big else "Big file")
        self.b_lang.setEnabled(not self.big)
        if not self.big:
            self.hl.set_language(lang, self._dark(), theme.c, rehighlight=False)
            self.hl.rehighlight()
        for w in (self.b_rep, self.b_repall, self.redit):
            w.setEnabled(not ro)
        self.b_save.setEnabled(not ro)
        self.note.setText(note)
        self.hits, self.hit_i = [], -1
        self.edit.occurrences = []
        self.edit.bracket_pair = None
        self.edit.moveCursor(QTextCursor.MoveOperation.Start)
        self.edit.verticalScrollBar().setValue(0)
        self._cursor_moved()
        self._text_changed()
        self._refresh_stats()
        self.minimap.invalidate()
        if self.sbar.isVisible():
            self._search(False)
        self._place_overlays()
        self.edit.setFocus()
        return True

    def dirty(self) -> bool:
        return self.edit.document().isModified() and not self.edit.isReadOnly()

    def save(self, copy: bool = False) -> bool:
        if self.edit.isReadOnly():
            self.ql.say("This file is read only here")
            return False
        tmp = ""
        try:
            text = self.edit.toPlainText()
            if self.crlf:
                text = text.replace("\n", "\r\n")
            real = os.path.realpath(self.path)             # saving through a symlink must not replace the link
            tmp = real + ".dasma-tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            replace_file(tmp, real)
            self.file_size = os.path.getsize(real)
        except OSError as e:
            if tmp:
                try:
                    os.remove(tmp)                         # no half-written leftovers next to the file
                except OSError:
                    pass
            self.ql.say(f"Save failed: {e}")
            return False
        self.edit.document().setModified(False)
        self._refresh_state()
        self._refresh_stats()
        self.ql.say("Saved")
        return True

    def _copy_all(self):
        QApplication.clipboard().setText(self.edit.toPlainText())
        self.ql.say("Copied the whole text")

    def _copy_smart(self):
        if self.edit.textCursor().hasSelection():
            self.edit.copy()
            self.ql.say("Copied the selection")
        else:
            self._copy_all()

    # ── status / stats ──
    def _refresh_state(self):
        if self.edit.isReadOnly():
            self.state_chip.strong = False
            self.state_chip.setText("Read only")
            self.b_save.primary = False
        elif self.dirty():
            self.state_chip.strong = True
            self.state_chip.setText("Modified")
            self.b_save.primary = True
        else:
            self.state_chip.strong = False
            self.state_chip.setText("Saved")
            self.b_save.primary = False
        self.state_chip.update()
        self.b_save.update()

    def _refresh_stats(self):
        text = self.edit.toPlainText()
        lines = self.edit.blockCount()
        words = len(re.findall(r"\S+", text)) if len(text) < 512 * 1024 else len(text) // 6
        endings = "Mixed" if self.mixed_endings else "CRLF" if self.crlf else "LF"
        self.words_chip.setText(f"{lines} lines · {words} words")
        self.enc_chip.setText(f"{self.encoding.split()[0]} · {endings}")
        rows = self.info_rows
        rows["Lines"].setText(str(lines))
        rows["Words"].setText(str(words))
        rows["Characters"].setText(str(len(text)))
        rows["File size"].setText(human_size(self.file_size) if self.file_size else "—")
        rows["Encoding"].setText(self.encoding)
        rows["Line endings"].setText(endings)
        rows["Language"].setText(self.lang + (" (no colours, big file)" if self.big else ""))
        rows["Tab width"].setText(f"{self.tab_w} spaces")
        rows["State"].setText("Read only" if self.edit.isReadOnly() else "Modified" if self.dirty() else "Saved")
        if self.width() < 600:
            self.words_chip.setVisible(False)
        if self.width() < 560:
            self.enc_chip.setVisible(False)

    def _cursor_moved(self):
        c = self.edit.textCursor()
        self.pos.setText(f"Ln {c.blockNumber() + 1}, Col {c.positionInBlock() + 1}")
        sel = c.selectedText()
        if sel:
            nlines = sel.count("\u2029") + 1
            self.sel_chip.setText(f"{len(sel)} selected" + (f" · {nlines} lines" if nlines > 1 else ""))
        else:
            self.sel_chip.setText("")
        self._place_status()
        self._update_bracket(c)
        self._update_occurrences(c)
        self.edit.viewport().update()

    def _update_bracket(self, c: QTextCursor):
        self.edit.bracket_pair = None
        if not self.edit.brackets_on:
            return
        doc = self.edit.document()
        text_len = doc.characterCount() - 1
        for pos in (c.position() - 1, c.position()):
            if 0 <= pos < text_len:
                ch = doc.characterAt(pos)
                if ch in BRACKETS:
                    mate = self._find_mate(pos, ch)
                    if mate is not None:
                        self.edit.bracket_pair = (pos, mate)
                        return

    def _find_mate(self, pos: int, ch: str) -> int | None:
        doc = self.edit.document()
        mate_ch = BRACKETS[ch]
        step = 1 if ch in "([{" else -1
        depth, i, limit = 0, pos, 60000
        while 0 <= i < doc.characterCount() - 1 and limit > 0:
            cur = doc.characterAt(i)
            if cur == ch:
                depth += 1
            elif cur == mate_ch:
                depth -= 1
                if depth == 0:
                    return i
            i += step
            limit -= 1
        return None

    def _update_occurrences(self, c: QTextCursor):
        self.edit.occurrences = []
        if self.sbar.isVisible():
            return
        sel = c.selectedText()
        if not (2 <= len(sel) <= 60) or not re.fullmatch(r"[\w.\-]+", sel):
            return
        doc = self.edit.document()
        cur = QTextCursor(doc)
        out = []
        while len(out) < 300:
            cur = doc.find(sel, cur)
            if cur.isNull():
                break
            out.append((cur.selectionStart(), cur.selectionEnd()))
        if len(out) > 1:
            self.edit.occurrences = out

    def _text_changed(self):
        self._refresh_state()
        self._stats_timer.start()
        self._mini_timer.start()
        if self.sbar.isVisible() and self.sedit.text():
            self._stimer.start()

    # ── editing operations ──
    def _selected_blocks(self) -> tuple[int, int]:
        c = self.edit.textCursor()
        a = self.edit.document().findBlock(c.selectionStart()).blockNumber()
        b = self.edit.document().findBlock(max(c.selectionStart(), c.selectionEnd() - 1)).blockNumber()
        return a, b

    def toggle_comment(self):
        if self.edit.isReadOnly():
            return
        token = COMMENT_TOKEN.get(self.lang, "")
        if not token:
            self.ql.say(f"No line comment in {self.lang}")
            return
        doc = self.edit.document()
        a, b = self._selected_blocks()
        lines = [doc.findBlockByNumber(i).text() for i in range(a, b + 1)]
        uncomment = all((not ln.strip()) or ln.lstrip().startswith(token) for ln in lines) \
            and any(ln.strip() for ln in lines)
        cur = QTextCursor(doc)
        cur.beginEditBlock()
        for i in range(a, b + 1):
            blk = doc.findBlockByNumber(i)
            text = blk.text()
            if not text.strip():
                continue
            c = QTextCursor(doc)
            if uncomment:
                idx = text.index(token)
                c.setPosition(blk.position() + idx)
                end = idx + len(token) + (1 if text[idx + len(token):idx + len(token) + 1] == " " else 0)
                c.setPosition(blk.position() + end, QTextCursor.MoveMode.KeepAnchor)
                c.removeSelectedText()
            else:
                indent = len(text) - len(text.lstrip())
                c.setPosition(blk.position() + indent)
                c.insertText(token + " ")
        cur.endEditBlock()

    def duplicate_line(self):
        if self.edit.isReadOnly():
            return
        doc = self.edit.document()
        a, b = self._selected_blocks()
        start = doc.findBlockByNumber(a).position()
        end_blk = doc.findBlockByNumber(b)
        end = end_blk.position() + end_blk.length() - 1
        c = QTextCursor(doc)
        c.setPosition(start)
        c.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        text = c.selectedText().replace("\u2029", "\n")
        c.setPosition(end)
        c.beginEditBlock()
        c.insertText("\n" + text)
        c.endEditBlock()
        c.setPosition(end + 1)
        c.setPosition(end + 1 + len(text), QTextCursor.MoveMode.KeepAnchor)
        self.edit.setTextCursor(c)

    def move_line(self, d: int):
        if self.edit.isReadOnly():
            return
        doc = self.edit.document()
        a, b = self._selected_blocks()
        if (d < 0 and a == 0) or (d > 0 and b >= doc.blockCount() - 1):
            return
        other = a - 1 if d < 0 else b + 1
        texts = [doc.findBlockByNumber(i).text() for i in range(min(a, other), max(b, other) + 1)]
        if d < 0:
            texts = texts[1:] + texts[:1]
        else:
            texts = texts[-1:] + texts[:-1]
        start = doc.findBlockByNumber(min(a, other)).position()
        end_blk = doc.findBlockByNumber(max(b, other))
        c = QTextCursor(doc)
        c.setPosition(start)
        c.setPosition(end_blk.position() + end_blk.length() - 1, QTextCursor.MoveMode.KeepAnchor)
        col = self.edit.textCursor().positionInBlock()
        c.beginEditBlock()
        c.insertText("\n".join(texts))
        c.endEditBlock()
        nb = doc.findBlockByNumber(a + d)
        c.setPosition(nb.position() + min(col, max(0, nb.length() - 1)))
        self.edit.setTextCursor(c)

    def indent_selection(self, d: int):
        if self.edit.isReadOnly():
            return
        doc = self.edit.document()
        a, b = self._selected_blocks()
        cur = QTextCursor(doc)
        cur.beginEditBlock()
        for i in range(a, b + 1):
            blk = doc.findBlockByNumber(i)
            text = blk.text()
            c = QTextCursor(doc)
            if d > 0:
                if text.strip():
                    c.setPosition(blk.position())
                    c.insertText(" " * self.tab_w)
            else:
                cut = min(len(text) - len(text.lstrip(" ")), self.tab_w)
                if text.startswith("\t"):
                    cut = 1
                if cut:
                    c.setPosition(blk.position())
                    c.setPosition(blk.position() + cut, QTextCursor.MoveMode.KeepAnchor)
                    c.removeSelectedText()
        cur.endEditBlock()
        self.edit.select_lines(a, b)

    # ── overlay toggles ──
    def _close_cards(self, keep: QWidget | None = None):
        for card in (self.sbar, self.goto_card, self.zoom_card, self.info_card, self.keys_card):
            if card is not keep:
                card.hide()
        self.b_find.setChecked(self.sbar.isVisible())
        self.b_info.setChecked(self.info_card.isVisible())

    def _set_anchor(self, card, anchor, align):
        if anchor is not None:
            self._anchors[card] = (anchor, align or "left")

    def toggle_goto(self, on: bool | None = None, anchor=None, align: str | None = None):
        on = (not self.goto_card.isVisible()) if on is None else bool(on)
        if on:
            self._set_anchor(self.goto_card, anchor, align)
            self._close_cards(keep=self.goto_card)
            self.goto_of.setText(f"of {self.edit.blockCount()}")
            self._place_overlays()
            self.goto_card.pop()
            self._place_overlays()
            self.goto_ed.setFocus()
            self.goto_ed.selectAll()
        else:
            self.goto_card.hide()
            self.edit.setFocus()

    def toggle_zoom(self, on: bool | None = None, anchor=None, align: str | None = None):
        on = (not self.zoom_card.isVisible()) if on is None else bool(on)
        if on:
            self._set_anchor(self.zoom_card, anchor, align)
            self._close_cards(keep=self.zoom_card)
            self._place_overlays()
            self.zoom_card.pop()
            self._place_overlays()
        else:
            self.zoom_card.hide()
            self.edit.setFocus()

    def toggle_info(self, on: bool | None = None, anchor=None, align: str | None = None):
        on = (not self.info_card.isVisible()) if on is None else bool(on)
        if on:
            self._set_anchor(self.info_card, anchor, align)
            self._close_cards(keep=self.info_card)
            self._refresh_stats()
            self._place_overlays()
            self.info_card.pop()
            self._place_overlays()
        else:
            self.info_card.hide()
            self.b_info.setChecked(False)
            self.edit.setFocus()
        self.b_info.setChecked(self.info_card.isVisible())

    def toggle_shortcuts(self, on: bool | None = None, anchor=None, align: str | None = None):
        on = (not self.keys_card.isVisible()) if on is None else bool(on)
        if on:
            self._set_anchor(self.keys_card, anchor, align)
            self._close_cards(keep=self.keys_card)
            self._place_overlays()
            self.keys_card.pop()
            self._place_overlays()
        else:
            self.keys_card.hide()
            self.edit.setFocus()

    def _goto_typed(self):
        t = self.goto_ed.text().strip()
        if t.isdigit():
            self.goto_line(int(t))
        self.goto_ed.clear()
        self.toggle_goto(False)

    def goto_line(self, n: int):
        n = max(1, min(self.edit.blockCount(), int(n)))
        b = self.edit.document().findBlockByNumber(n - 1)
        c = self.edit.textCursor()
        c.setPosition(b.position())
        self.edit.setTextCursor(c)
        self.edit.centerCursor()

    # ── find / replace ──
    def toggle_search(self, on: bool | None = None, replace: bool = False,
                      anchor=None, align: str | None = None):
        on = (not self.sbar.isVisible()) if on is None else bool(on)
        if on:
            self._set_anchor(self.sbar, anchor, align)
            self._close_cards(keep=self.sbar)
            self._place_overlays()
            self.sbar.pop()
            self._place_overlays()
            sel = self.edit.textCursor().selectedText()
            if sel and "\u2029" not in sel and len(sel) < 200 and not self.b_regex.isChecked():
                self.sedit.setText(sel)
            (self.redit if replace else self.sedit).setFocus()
            (self.redit if replace else self.sedit).selectAll()
            self._search(False)
        else:
            self.sbar.hide()
            self.hits, self.hit_i = [], -1
            self.scount.setText("")
            self.sedit.set_error(False)
            self.edit.viewport().update()
            self.minimap.update()
            self.edit.setFocus()
        self.b_find.setChecked(self.sbar.isVisible())

    def _pattern(self) -> QRegularExpression | None:
        q = self.sedit.text()
        if not q:
            return None
        pat = q if self.b_regex.isChecked() else re.escape(q)
        if self.b_word.isChecked():
            pat = rf"\b(?:{pat})\b"
        opts = QRegularExpression.PatternOption(0)
        if not self.b_case.isChecked():
            opts |= QRegularExpression.PatternOption.CaseInsensitiveOption
        rx = QRegularExpression(pat, opts)
        return rx if rx.isValid() else None

    def _search(self, jump: bool = True):
        """Collect every match (painted rounded under the text) and, when `jump`,
        move to the first one at/after the cursor."""
        self.hits, self.hit_i = [], -1
        self._regex_error = False
        q = self.sedit.text()
        if q and self.sbar.isVisible():
            rx = self._pattern()
            if rx is None:
                self._regex_error = True
            else:
                doc = self.edit.document()
                c = QTextCursor(doc)
                # QTextDocument.find takes case sensitivity from FindFlags, not the pattern
                flags = (QTextDocument.FindFlag.FindCaseSensitively if self.b_case.isChecked()
                         else QTextDocument.FindFlag(0))
                while len(self.hits) < 5000:
                    c = doc.find(rx, c, flags)
                    if c.isNull():
                        break
                    if c.selectionEnd() == c.selectionStart():      # empty regex match: step over it
                        if c.position() >= doc.characterCount() - 1:
                            break
                        c.movePosition(QTextCursor.MoveOperation.NextCharacter)
                        continue
                    self.hits.append((c.selectionStart(), c.selectionEnd()))
        self.sedit.set_error(self._regex_error)
        if self.hits:
            pos = self.edit.textCursor().selectionStart() if jump else self.edit.textCursor().position()
            self.hit_i = next((i for i, (s, _e) in enumerate(self.hits) if s >= pos), 0)
            if jump:
                self._select_hit()
        self._count()
        self.edit.viewport().update()
        self.minimap.update()

    def _count(self):
        if self._regex_error:
            self.scount.setText("Bad regex")
        elif not self.sedit.text():
            self.scount.setText("")
        elif not self.hits:
            self.scount.setText("No matches")
        else:
            more = "+" if len(self.hits) >= 5000 else ""
            self.scount.setText(f"{self.hit_i + 1} / {len(self.hits)}{more}")

    def _select_hit(self):
        s, e = self.hits[self.hit_i]
        c = self.edit.textCursor()
        c.setPosition(s)
        c.setPosition(e, QTextCursor.MoveMode.KeepAnchor)
        self.edit.setTextCursor(c)
        self.edit.centerCursor()

    def next_hit(self, d: int = 1):
        if not self.hits:
            if not self.sbar.isVisible():
                self.toggle_search(True)
            else:
                self._search(True)
            return
        cur = self.edit.textCursor().selectionStart()
        if d > 0:
            self.hit_i = next((i for i, (s, _e) in enumerate(self.hits) if s > cur), 0)
        else:
            self.hit_i = next((i for i in range(len(self.hits) - 1, -1, -1) if self.hits[i][0] < cur),
                              len(self.hits) - 1)
        self._select_hit()
        self._count()
        self.edit.viewport().update()

    def _expand_repl(self, match_text: str) -> str:
        """Replacement text, expanding \\1 / \\g<name> in regex mode."""
        repl = self.redit.text()
        if not self.b_regex.isChecked():
            return repl
        rx = self._pattern()
        if rx is None:
            return repl
        m = rx.match(match_text)
        if not m.hasMatch():
            return repl

        def sub(mm: re.Match) -> str:
            token = mm.group(1)
            if token == "\\":
                return "\\"
            if token.startswith("g<"):
                return m.captured(token[2:-1])
            return m.captured(int(token))
        return re.sub(r"\\(g<[^>]+>|\d+|\\)", sub, repl)

    def replace_one(self):
        if self.edit.isReadOnly() or not self.sedit.text() or not self.hits:
            return
        if self.hit_i < 0:
            self.next_hit(1)
            return
        s, e = self.hits[self.hit_i]
        c = self.edit.textCursor()
        if (c.selectionStart(), c.selectionEnd()) != (s, e):
            self._select_hit()
            return
        c.beginEditBlock()
        c.insertText(self._expand_repl(c.selectedText()))
        c.endEditBlock()
        self._search(True)

    def replace_all(self):
        if self.edit.isReadOnly() or not self.sedit.text():
            return
        self._search(False)
        if not self.hits:
            self.ql.say("Bad regex" if self._regex_error else "No matches")
            return
        doc = self.edit.document()
        hits = list(self.hits)
        cur = QTextCursor(doc)
        cur.beginEditBlock()
        for s, e in reversed(hits):                       # back to front: earlier offsets stay valid
            c = QTextCursor(doc)
            c.setPosition(s)
            c.setPosition(e, QTextCursor.MoveMode.KeepAnchor)
            c.insertText(self._expand_repl(c.selectedText()))
        cur.endEditBlock()
        self._search(False)
        self.ql.say(f"Replaced {len(hits)} match{'es' if len(hits) != 1 else ''}")

    def setFocus(self, *a):  # noqa: N802 - Qt name
        self.edit.setFocus()

    # windowed: never auto-hides (you are typing).  Fullscreen: the
    # overlay hides the top line and the top edge reveals it (4.7.0);
    # an open card/find pins it, typing in the editor does not.
    def chrome_bars(self):
        return [self.left_pill, self.right_pill]

    def chrome_pinned(self):
        return any(c.isVisible() for c in (self.sbar, self.goto_card,
                                           self.zoom_card, self.info_card,
                                           self.keys_card))

    def fs_sync(self, on: bool):
        # fullscreen code runs edge-to-edge; the pills float over it
        top = 0 if on else QL_LINE_Y + QL_LINE_H + QL_LINE_GAP
        self._stage_lay.setContentsMargins(0, top, 0, 0)
        self._place_overlays()

    def toggle_full(self):
        on = not self.ql.immersive
        self.ql.set_immersive(on)      # overlay shows, then auto-hides, the line
        self.edit.setFocus()
        if on:
            self.ql.say("Full screen — mouse to the top for controls, F11 or Esc to leave")

    # ── keys ──
    def escape(self) -> bool:
        for card, close in ((self.keys_card, self.toggle_shortcuts), (self.info_card, self.toggle_info),
                            (self.zoom_card, self.toggle_zoom), (self.goto_card, self.toggle_goto),
                            (self.sbar, self.toggle_search)):
            if card.isVisible():
                close(False)
                return True
        if self.ql.immersive:
            self.toggle_full()
            return True
        return False

    def shortcut(self, sid: str) -> bool:
        """Window shortcuts that mean something else here: find, go to line, undo / redo, F3, copy / paste …"""
        fw = QApplication.focusWidget()
        tgt = fw if isinstance(fw, (QLineEdit, QPlainTextEdit)) else self.edit
        if sid == "undo":
            tgt.undo()
        elif sid == "redo":
            tgt.redo()
        elif sid == "search":
            self.toggle_search(True)
        elif sid == "groups":
            self.toggle_goto(True)
        elif sid == "split":                                # F3
            self.next_hit(1)
        elif sid == "preview":                              # Shift+F3
            self.next_hit(-1)
        elif sid == "select_all":
            tgt.selectAll()
        elif sid == "copy":
            tgt.copy()
        elif sid == "cut":
            tgt.cut()
        elif sid == "paste":
            tgt.paste()
        elif sid == "view_icons":
            self.set_pt(DEF_PT)
        else:
            return False
        return True
