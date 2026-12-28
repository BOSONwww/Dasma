"""The tab strip: one rounded track with pill-shaped tabs inside.

Contains: TabStrip (add / remove / pin / re-order / flash tabs; mouse: click, middle-click closes, drag re-orders,
right-click asks for a menu, wheel switches, double-click on empty space adds a tab) and its painted _Chip.
The strip only draws and reports; what a tab *contains* (folder, history, scroll position) lives in tabs.py and
the window.
Send this file for: how tabs look and how they react to the mouse.
"""
from __future__ import annotations

from PyQt6.QtCore import QPoint, QRectF, QSize, QTimer, QVariantAnimation, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QSizePolicy, QToolButton, QWidget

from dasma.style.icons import mat, mat_icon
from dasma.style.theme import col, mix, theme, ui_font

CHIP_H = 34
CHIP_MAX = 220
CHIP_MIN = 64
PIN_W = 46


class _Chip(QWidget):
    clicked = pyqtSignal()
    close_clicked = pyqtSignal()
    context_requested = pyqtSignal(QPoint)
    drag_moved = pyqtSignal(int)                    # global x while the tab is being dragged
    drag_done = pyqtSignal()

    def __init__(self, text: str, tip: str, icon: str, pinned: bool):
        super().__init__()
        self.text = {"home": "Home", "trash": "Trash"}.get(icon, text)   # same names as crumbs/Places (D12)
        self.icon_name, self.pinned = icon, pinned
        self.active = self.hover = self.close_hover = False
        self.drop_hover = False          # files are being dragged over this tab
        self.kb_focus = False            # the strip has keyboard focus (ring on active chip)
        self.flash = 0.0
        self._press: QPoint | None = None
        self._dragging = False
        self.setAccessibleName(tip)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(CHIP_H)
        self._grow = QVariantAnimation(self, duration=150)
        self._grow.valueChanged.connect(lambda v: self._apply_width(float(v)))
        self._pulse = QVariantAnimation(self, duration=650)
        self._pulse.setStartValue(1.0)
        self._pulse.setEndValue(0.0)
        self._pulse.valueChanged.connect(self._on_pulse)
        self._width_factor = 1.0
        self._apply_width(1.0)

    # sizing: tabs share the strip, between CHIP_MIN and CHIP_MAX; pinned tabs are small squares
    def _apply_width(self, t: float):
        self._width_factor = t
        if self.pinned:
            self.setMinimumWidth(int(PIN_W * t))
            self.setMaximumWidth(int(PIN_W * t))
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        else:
            self.setMinimumWidth(int(CHIP_MIN * t))
            self.setMaximumWidth(max(1, int(CHIP_MAX * t)))
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.updateGeometry()

    def appear(self):
        self._grow.setStartValue(0.0)
        self._grow.setEndValue(1.0)
        self._grow.start()

    def pulse(self):
        self._pulse.stop()
        self._pulse.start()

    def _on_pulse(self, v):
        self.flash = float(v)
        self.update()

    def sizeHint(self):
        return QSize(PIN_W if self.pinned else 150, CHIP_H)

    def set_state(self, *, text=None, tip=None, icon=None, pinned=None, active=None):
        if text is not None:
            self.text = {"home": "Home", "trash": "Trash"}.get(icon or self.icon_name, text)
        if tip is not None:
            self.setAccessibleName(tip)
        if icon is not None:
            self.icon_name = icon
        if pinned is not None and pinned != self.pinned:
            self.pinned = pinned
            self._apply_width(1.0)
        if active is not None:
            self.active = active
        self.update()

    # painting
    def _close_rect(self) -> QRectF:
        return QRectF(self.width() - 25, (self.height() - 20) / 2, 20, 20)

    def _show_close(self) -> bool:
        return not self.pinned and (self.active or self.hover) and self.width() >= 92

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = self.height() / 2          # full pill, active and inactive alike (D12)
        if self.drop_hover:
            bg, fg = col("primary"), col("on_primary")
        elif self.active:
            bg, fg = col("primary_container"), col("on_primary_container")
        elif self.hover:
            bg, fg = col("surface_high"), col("on_surface")
        else:
            bg = col("surface_container")   # quiet pill: an inactive tab still reads as a tab
            bg.setAlphaF(0.65)
            fg = mix(col("fg"), col("fg_dim"), 0.45)
        if self.flash > 0.01:
            base = bg if bg is not None else col("btn")
            bg = mix(base, col("accent"), self.flash)
            fg = mix(fg, col("on_accent"), self.flash * 0.8)
        if bg is not None:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(r, radius, radius)
        if self.drop_hover or (self.kb_focus and self.active):
            ring = col("primary"); ring.setAlphaF(0.9)
            p.setPen(QPen(ring, 2.0)); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), radius, radius)
        pm = mat(self.icon_name, fg, 16)
        if self.pinned:
            p.drawPixmap(int((self.width() - 16) / 2), int((self.height() - 16) / 2), pm)
            return
        p.drawPixmap(11, int((self.height() - 16) / 2), pm)
        right = self.width() - (28 if self._show_close() else 12)
        left = 11 + 16 + 7
        font = ui_font(13)
        font.setWeight(QFont.Weight.Medium if self.active else QFont.Weight.Normal)
        p.setFont(font)
        p.setPen(fg)
        text = QFontMetrics(font).elidedText(self.text, Qt.TextElideMode.ElideRight, max(0, right - left))
        p.drawText(QRectF(left, 0, max(0, right - left), self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        if self._show_close():
            c = self._close_rect()
            if self.close_hover:
                p.setPen(Qt.PenStyle.NoPen)
                shade = col("scrim")
                shade.setAlpha(55 if self.active else 255)
                if not self.active:
                    shade = QColor(col("fg"))
                if not self.active:
                    shade.setAlpha(40)
                p.setBrush(shade)
                p.drawEllipse(c)
            p.drawPixmap(int(c.center().x() - 6), int(c.center().y() - 6), mat("close", fg, 12))

    # mouse
    def enterEvent(self, e):
        self.hover = True
        self.update()

    def leaveEvent(self, e):
        self.hover = self.close_hover = False
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.MiddleButton:
            if not self.pinned:
                self.close_clicked.emit()
        elif e.button() == Qt.MouseButton.LeftButton:
            if self._show_close() and self._close_rect().adjusted(-3, -3, 3, 3).contains(e.position()):
                self.close_clicked.emit()
                return
            self._press = e.globalPosition().toPoint()
            self.clicked.emit()
        elif e.button() == Qt.MouseButton.RightButton:
            self.context_requested.emit(e.globalPosition().toPoint())

    def mouseMoveEvent(self, e):
        over = self._show_close() and self._close_rect().adjusted(-3, -3, 3, 3).contains(e.position())
        if over != self.close_hover:
            self.close_hover = over
            self.update()
        if self._press is not None and e.buttons() & Qt.MouseButton.LeftButton:
            if (self._dragging
                    or (e.globalPosition().toPoint() - self._press).manhattanLength() >= QApplication.startDragDistance()):
                if not self._dragging:
                    self._dragging = True
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.drag_moved.emit(int(e.globalPosition().x()))

    def mouseReleaseEvent(self, e):
        if self._dragging:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.drag_done.emit()
        self._press, self._dragging = None, False


class TabStrip(QWidget):
    currentChanged = pyqtSignal(int)
    closeRequested = pyqtSignal(int)
    newRequested = pyqtSignal()
    moved = pyqtSignal(int, int)                    # from, to (the strip has already re-ordered itself)
    contextRequested = pyqtSignal(int, QPoint)
    filesDropped = pyqtSignal(int, list, bool)      # tab index, local paths, copy? (Ctrl)

    def __init__(self):
        super().__init__()
        self._chips: list[_Chip] = []
        self._cur = -1
        self._wheel = 0
        self._h = QHBoxLayout(self)
        self._h.setContentsMargins(4, 3, 4, 3)
        self._h.setSpacing(3)
        self.plus = QToolButton()
        self.plus.setObjectName("tabplus")
        self.plus.setFixedSize(CHIP_H, CHIP_H)
        self.plus.setCursor(Qt.CursorShape.PointingHandCursor)
        self.plus.setAccessibleName("New tab")
        self.plus.clicked.connect(self.newRequested.emit)
        self._h.addWidget(self.plus)
        self._h.addStretch(1)
        self.setFixedHeight(CHIP_H + 6)
        # drop files on a tab = move/copy into that tab's folder (4.8 BUG-7);
        # TabFocus + arrows = keyboard tab switching
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._drop_chip = -1
        self._hover_switch = QTimer(self, singleShot=True, interval=650)
        self._hover_switch.timeout.connect(self._do_hover_switch)
        self.restyle()
        theme.changed.connect(self.restyle)

    def restyle(self):
        c = theme.c
        self.plus.setStyleSheet(f"QToolButton#tabplus {{ background:{c.get('surface_container', c['btn'])};"
                                f" border:none; border-radius:{CHIP_H // 2}px; }}"
                                f"QToolButton#tabplus:hover {{ background:{c['btn_hover']}; }}")
        self.plus.setIcon(mat_icon("add", col("fg"), 18))
        self.plus.setIconSize(QSize(18, 18))
        self.update()

    def paintEvent(self, _):
        pass          # no full-width track slab; chips are the pills

    # ── API ──
    def count(self) -> int:
        return len(self._chips)

    def current(self) -> int:
        return self._cur

    currentIndex = current

    def add_tab(self, text: str, tip: str = "", icon: str = "folder", pinned: bool = False,
                animate: bool = False) -> int:
        ch = _Chip(text, tip, icon, pinned)
        self._chips.append(ch)
        self._h.insertWidget(len(self._chips) - 1, ch)
        ch.clicked.connect(lambda ch=ch: self.set_current(self._chips.index(ch)))
        ch.close_clicked.connect(lambda ch=ch: self.closeRequested.emit(self._chips.index(ch)))
        ch.context_requested.connect(lambda pos, ch=ch: self.contextRequested.emit(self._chips.index(ch), pos))
        ch.drag_moved.connect(lambda gx, ch=ch: self._drag_to(ch, gx))
        if animate:
            ch.appear()
        if self._cur < 0:
            self.set_current(0)
        else:
            ch.set_state(active=False)
        return len(self._chips) - 1

    def remove_tab(self, i: int):
        ch = self._chips.pop(i)
        self._h.removeWidget(ch)
        ch.deleteLater()
        if self._cur >= len(self._chips):
            self._cur = len(self._chips) - 1
        elif i < self._cur:
            self._cur -= 1
        for k, c in enumerate(self._chips):
            c.set_state(active=k == self._cur)

    def set_current(self, i: int):
        if not (0 <= i < len(self._chips)):
            return
        changed = i != self._cur
        self._cur = i
        for k, c in enumerate(self._chips):
            c.set_state(active=k == i)
        if changed:
            self.currentChanged.emit(i)

    def set_text(self, i: int, text: str, tip: str = "", icon: str | None = None):
        if 0 <= i < len(self._chips):
            self._chips[i].set_state(text=text, tip=tip, icon=icon)

    def set_pinned(self, i: int, on: bool):
        if 0 <= i < len(self._chips):
            self._chips[i].set_state(pinned=on)

    def flash(self, i: int):
        if 0 <= i < len(self._chips):
            self._chips[i].pulse()

    def move_tab(self, src: int, dst: int):
        """Re-order the chips (used by the strip itself while dragging and by the window after Pin)."""
        if src == dst or not (0 <= src < len(self._chips)) or not (0 <= dst < len(self._chips)):
            return
        ch = self._chips.pop(src)
        self._chips.insert(dst, ch)
        self._h.removeWidget(ch)
        self._h.insertWidget(dst, ch)
        if self._cur == src:
            self._cur = dst
        elif src < self._cur <= dst:
            self._cur -= 1
        elif dst <= self._cur < src:
            self._cur += 1
        self.moved.emit(src, dst)

    # ── mouse on the strip ──
    def _drag_to(self, chip: _Chip, gx: int):
        x = self.mapFromGlobal(QPoint(gx, 0)).x()
        src = self._chips.index(chip)
        for dst, other in enumerate(self._chips):
            if other is chip or other.pinned != chip.pinned:
                continue
            g = other.geometry()
            if g.left() <= x <= g.right():
                if dst != src:
                    self.move_tab(src, dst)
                return

    def wheelEvent(self, e):
        if len(self._chips) < 2:
            return
        self._wheel += e.angleDelta().y() or e.angleDelta().x()
        steps = int(self._wheel / 120)
        if steps:
            self._wheel -= steps * 120
            self.set_current(max(0, min(len(self._chips) - 1, self._cur - steps)))
        e.accept()

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.newRequested.emit()

    # ── keyboard ──
    def focusInEvent(self, e):
        super().focusInEvent(e)
        for c in self._chips:
            c.kb_focus = True
            c.update()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        for c in self._chips:
            c.kb_focus = False
            c.update()

    def keyPressEvent(self, e):
        k = e.key()
        if k in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Home, Qt.Key.Key_End) \
                and self._chips:
            if k == Qt.Key.Key_Left:
                i = max(0, self._cur - 1)
            elif k == Qt.Key.Key_Right:
                i = min(len(self._chips) - 1, self._cur + 1)
            elif k == Qt.Key.Key_Home:
                i = 0
            else:
                i = len(self._chips) - 1
            self.set_current(i)
            e.accept()
            return
        super().keyPressEvent(e)

    # ── drop files on a tab ──
    def _chip_at(self, pos) -> int:
        for i, c in enumerate(self._chips):
            if c.geometry().contains(pos):
                return i
        return -1

    @staticmethod
    def _local_paths(e) -> list:
        from dasma.files.archive_model import archive_mime_paths
        md = e.mimeData()
        paths = archive_mime_paths(md)
        if paths:
            return paths
        if not md.hasUrls():
            return []
        return [u.toLocalFile() for u in md.urls() if u.isLocalFile()]

    def _set_drop_chip(self, i: int):
        if i == self._drop_chip:
            return
        self._drop_chip = i
        for k, c in enumerate(self._chips):
            if c.drop_hover != (k == i):
                c.drop_hover = k == i
                c.update()
        # resting on a tab mid-drag switches to it (Dolphin/Chrome style),
        # so the drop can land in the folder you are looking at
        if 0 <= i < len(self._chips) and i != self._cur:
            self._hover_switch.start()
        else:
            self._hover_switch.stop()

    def _do_hover_switch(self):
        i = self._drop_chip
        if 0 <= i < len(self._chips) and i != self._cur:
            self.set_current(i)

    def _end_tab_drag(self):
        self._hover_switch.stop()
        self._set_drop_chip(-1)
        self._hover_switch.stop()

    def dragEnterEvent(self, e):
        if self._local_paths(e) and self._chip_at(e.position().toPoint()) >= 0:
            e.acceptProposedAction()
            self._set_drop_chip(self._chip_at(e.position().toPoint()))
        else:
            e.ignore()          # web links / text / empty strip: refused

    def dragMoveEvent(self, e):
        i = self._chip_at(e.position().toPoint())
        if self._local_paths(e) and i >= 0:
            e.acceptProposedAction()
            self._set_drop_chip(i)
        else:
            self._set_drop_chip(-1)
            e.ignore()

    def dragLeaveEvent(self, e):
        self._end_tab_drag()
        super().dragLeaveEvent(e)

    def dropEvent(self, e):
        i = self._chip_at(e.position().toPoint())
        paths = self._local_paths(e)
        self._end_tab_drag()
        if i < 0 or not paths:
            e.ignore()
            return
        copy = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
        e.setDropAction(Qt.DropAction.CopyAction)   # handled here; source keeps its rows
        e.accept()
        self.filesDropped.emit(i, paths, copy)
