"""Popup framework (the rounded panels that open under toolbar buttons).

Contains: PopupPanel (window, arrow notch, fixed size), PopupRow (radio / check / action row),
PopupSeparator, ExpandArea (collapsible section).
Send this file for: popup look, position, animation, row styles.
"""
from __future__ import annotations

from PyQt6.QtCore import QPoint, QPointF, QRectF, QVariantAnimation, Qt, pyqtSignal
from PyQt6.QtGui import QFontMetricsF, QPainter, QPainterPath
from PyQt6.QtWidgets import QFrame, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from dasma.style.icons import mat
from dasma.style.theme import col, theme, ui_font


class PopupPanel(QWidget):
    closed = pyqtSignal()
    ARROW = 10

    def __init__(self, parent, width=260, arrow=True):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.has_arrow = arrow
        self.arrow_x = width - 30
        self.setFixedWidth(width)
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(6, (self.ARROW + 6) if arrow else 6, 6, 6)  # M3 menu padding
        self.v.setSpacing(2)
        self.areas: list = []          # ExpandAreas living in this popup
        self.body_h: int | None = None  # painted height (the window itself stays fixed)
        self.base_h = 0                 # height with every ExpandArea closed
        self.expand_cap: int | None = None  # max ExpandArea height on short screens
        self._filler = QWidget()
        self._filler.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        theme.changed.connect(self.update)

    def _measure(self) -> int:
        """Height the content needs right now (without the trailing filler)."""
        return self.v.sizeHint().height() - self.v.spacing()

    def _reserve(self):
        """Size the window once for the fully expanded state.

        Resizing a popup window while it animates makes Wayland compositors
        reposition it (it crept sideways on every click). So the window is
        fixed and only the painted body grows / shrinks inside it."""
        self.v.removeWidget(self._filler)
        self.v.addWidget(self._filler, 1)
        # ExpandAreas are an accordion (opening one closes the others), so
        # reserve only the largest single expansion, not the sum (D2: the
        # sort popup reserved both areas and reached 904px).
        extra = max([max(0, a.full_height() - a.height()) for a in self.areas] or [0])
        self.body_h = self._measure()
        self.base_h = self.body_h - sum(a.height() for a in self.areas)
        self.expand_cap = None
        self.setFixedHeight(self.body_h + extra)

    def sync_body(self):
        self.body_h = self._measure()
        self.update()

    def mousePressEvent(self, e):
        if self.body_h is not None and e.position().y() > self.body_h:
            self.hide()            # click in the transparent spare area = click outside
            return
        super().mousePressEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        top = self.ARROW if self.has_arrow else 0
        h = self.body_h if self.body_h is not None else self.height()
        path = QPainterPath()
        path.addRoundedRect(QRectF(0.5, top + 0.5, self.width() - 1, h - top - 1), 18, 18)
        p.fillPath(path, col("popup"))                      # same look as the right-click menu: no outline

    def hideEvent(self, e):
        super().hideEvent(e)
        self.closed.emit()

    def show_below(self, widget: QWidget, right_pad=26):
        self._reserve()
        gp = widget.mapToGlobal(QPoint(widget.width() // 2, widget.height()))
        x = gp.x() - self.width() + right_pad
        scr = widget.screen().availableGeometry()
        x = max(scr.left() + 8, min(x, scr.right() - self.width() - 8))
        self.arrow_x = max(24, min(gp.x() - x, self.width() - 24))
        y = gp.y() + 2
        avail_below = scr.bottom() - y - 8
        if self.height() > avail_below:
            # Flip above the anchor when that fits whole; otherwise cap the
            # window to the space below and let the ExpandArea scroll inside
            # (never hang off-screen or eat clicks with transparent spare).
            avail_above = (gp.y() - widget.height()) - scr.top() - 10
            if self.height() <= avail_above and not self.has_arrow:
                y = gp.y() - widget.height() - self.height() - 2
            else:
                cap = max(160, avail_below)
                self.expand_cap = max(76, cap - self.base_h)
                for a in self.areas:
                    if a.open and a.height() > self.expand_cap:
                        a.setFixedHeight(self.expand_cap)
                self.setFixedHeight(cap)
                self.sync_body()
        self.move(x, y)
        self.show()


class PopupRow(QWidget):
    clicked = pyqtSignal()

    def __init__(self, text: str, icon: str | None = None, kind="action",
                 checked=False, parent=None):
        super().__init__(parent)
        self.text_, self.icon, self.kind, self.checked = text, icon, kind, checked
        self.expanded_t = 0.0
        self._h = 0.0
        self.setFixedHeight(36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self._ah = QVariantAnimation(self, duration=85)
        self._ah.valueChanged.connect(lambda v: (setattr(self, "_h", float(v)), self.update()))
        self._ae = QVariantAnimation(self, duration=145)
        self._ae.valueChanged.connect(lambda v: (setattr(self, "expanded_t", float(v)), self.update()))

    def set_text(self, t):
        self.text_ = t
        self.update()

    def set_checked(self, v):
        self.checked = v
        self.update()

    def set_expanded(self, v: bool):
        self._ae.stop()
        self._ae.setStartValue(self.expanded_t)
        self._ae.setEndValue(1.0 if v else 0.0)
        self._ae.start()

    def _go(self, t):
        self._ah.stop()
        self._ah.setStartValue(self._h)
        self._ah.setEndValue(t)
        self._ah.start()

    def enterEvent(self, e):
        self._go(1.0)

    def leaveEvent(self, e):
        self._go(0.0)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected = self.kind in ("radio", "check") and self.checked
        # Standard M3 menu (3.3.0): selected row = primaryContainer pill,
        # hover = onSurface 8% state layer, icons onSurfaceVariant,
        # checkbox/radio in primary.  Everything from the system palette.
        if selected:
            bg = col("primary_container")
        else:
            # one quiet frame for every row (checked or not) so the popup
            # reads as one list; hover deepens it (D13)
            bg = col("surface_container_high")
            bg.setAlphaF(0.45 + 0.55 * self._h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(self.rect()), 18, 18)      # full pill row
        fg = col("on_primary_container") if selected else col("on_surface")
        icon_fg = fg if selected else col("on_surface_variant")
        x = 12
        if self.kind in ("radio", "check"):
            box = QRectF(x, (self.height() - 18) / 2, 18, 18)
            if self.checked and self.kind == "check":
                p.setBrush(col("primary"))
                p.drawEllipse(box)                          # circle, harmonious with pill row
                p.drawPixmap(QPointF(box.x() + 3, box.y() + 3), mat("check", col("on_primary"), 12))
            elif self.checked:                       # radio
                p.setBrush(col("primary"))
                p.drawEllipse(box)
                p.setBrush(col("on_primary"))
                p.drawEllipse(box.adjusted(5.5, 5.5, -5.5, -5.5))
            else:
                ring = col("outline")
                p.setBrush(Qt.BrushStyle.NoBrush)
                from PyQt6.QtGui import QPen
                p.setPen(QPen(ring, 1.6))
                p.drawEllipse(box.adjusted(0.8, 0.8, -0.8, -0.8))
                p.setPen(Qt.PenStyle.NoPen)
        x += 29                     # check/radio slot reserved for every row
        if self.icon:
            p.drawPixmap(QPointF(x, (self.height() - 17) / 2), mat(self.icon, icon_fg, 17))
        x += 26                     # icon slot reserved too: one text column
        p.setPen(fg)
        p.setFont(ui_font(13, 500 if selected else 400))
        room = self.width() - x - (34 if self.kind == "expander" else 10)
        p.drawText(QRectF(x, 0, room, self.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   QFontMetricsF(ui_font(13)).elidedText(self.text_, Qt.TextElideMode.ElideRight, room))
        if self.kind == "expander":
            p.save()
            p.translate(self.width() - 20, self.height() / 2)
            p.rotate(180 * self.expanded_t)
            p.drawPixmap(QPointF(-10, -10), mat("arrow_down", fg, 20))
            p.restore()


class PopupSeparator(QFrame):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(8)

    def paintEvent(self, _):
        p = QPainter(self)
        c = col("outline_variant")
        c.setAlphaF(0.6)
        p.fillRect(QRectF(6, 3.5, self.width() - 12, 1), c)


class ExpandArea(QWidget):
    """Animated collapsible block (used for Sort / Theme).

    Accordion: opening one area closes the panel's other areas, so the
    popup only ever reserves the largest single expansion.  On short
    screens the panel caps the area height and the rows scroll inside
    instead of running off the bottom of the screen (D2)."""

    def __init__(self, panel: PopupPanel):
        super().__init__()
        self.panel = panel
        panel.areas.append(self)
        self.row = None                 # expander PopupRow, for chevron sync
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        self.lay = QVBoxLayout(inner)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(2)
        self._scroll = QScrollArea(self)
        self._scroll.setWidget(inner)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.viewport().setStyleSheet("background: transparent;")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._scroll)
        self.setFixedHeight(0)
        self.open = False
        self.anim = QVariantAnimation(self, duration=155)
        self.anim.valueChanged.connect(self._tick)

    def full_height(self) -> int:
        return self.lay.sizeHint().height()

    def _target(self) -> int:
        cap = getattr(self.panel, "expand_cap", None)
        return min(self.full_height(), cap) if cap else self.full_height()

    def _tick(self, v):
        self.setFixedHeight(int(v))
        self.panel.sync_body()

    def _animate(self, target):
        self.anim.stop()
        self.anim.setStartValue(self.height())
        self.anim.setEndValue(target)
        self.anim.start()

    def close_area(self):
        if self.open:
            self.open = False
            if self.row is not None:
                self.row.set_expanded(False)
            self._animate(0)

    def toggle(self) -> bool:
        self.open = not self.open
        if self.open:
            for other in self.panel.areas:
                if other is not self:
                    other.close_area()
        self._animate(self._target() if self.open else 0)
        return self.open
