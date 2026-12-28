"""The Dasma top bar: navigation segment + location/search segment.

3.2 redesign (the old single giant pill was deleted at the user's request):
two flat tonal segments with a fixed 13px radius — a compact navigation
group (back / forward / up) and a separate location/search field — composed
with the window's control segment on the right.  Material You colour roles,
Apple-compact spacing, flat brutalist structure, no shadow, symmetrical.
The radius is a constant, so the rounding survives every window resize.
Inside the field: breadcrumbs painted over it by browse/pane.py
(widgets/crumbs.py), a clear button while searching, and the search toggle.
Focus lifts the field tone and shows a soft accent ring; searching tints
the field with the primary container.
"""
from __future__ import annotations

from PyQt6.QtCore import QEasingCurve, QRectF, QVariantAnimation, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QHBoxLayout, QLineEdit, QWidget

from dasma.style.theme import col, theme
from dasma.widgets.buttons import HoverButton

RADIUS = 20          # full pill at the bar height; constant, survives resize


class SearchBar(QWidget):
    """Nav segment + location/search segment, hand-painted, flat and slim."""

    clear_requested = pyqtSignal()

    HEIGHT = 40

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        self.setMinimumWidth(180)
        self._focus = 0.0
        self._searching = False
        self._anim = QVariantAnimation(self, duration=180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._set_focus_t)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        # navigation segment
        self._nav = QWidget()
        nav = QHBoxLayout(self._nav)
        nav.setContentsMargins(4, 4, 4, 4)
        nav.setSpacing(2)
        self.b_back = HoverButton("back", 17, 32, 32, radius=9, bg=None)
        self.b_fwd = HoverButton("forward", 17, 32, 32, radius=9, bg=None)
        self.b_up = HoverButton("up", 17, 32, 32, radius=9, bg=None)
        for w in (self.b_back, self.b_fwd, self.b_up):
            nav.addWidget(w)
        lay.addWidget(self._nav)
        # location / search segment
        self._field_wrap = QWidget()
        fw = QHBoxLayout(self._field_wrap)
        fw.setContentsMargins(4, 4, 4, 4)
        fw.setSpacing(2)
        self.field = QLineEdit()
        self.field.setObjectName("path")
        self.field.setFrame(False)
        self.field.setMinimumWidth(40)
        self.field.setFixedHeight(32)          # pill height: crumbs overlay matches exactly
        self.field.setStyleSheet(
            "QLineEdit#path { background: transparent; border: none; padding: 0 8px; }")
        self.b_clear = HoverButton("close", 15, 30, 32, radius=9, bg=None, fg="fg_dim")
        self.b_clear.setAccessibleName("Clear")
        self.b_clear.hide()
        # 3.4.0: the search icon beside the pills is THE full-search entry
        # (address typing lives in the empty space — a different thing).
        self.b_search = HoverButton("search", 17, 32, 32, radius=16, bg="surface_container", fg="on_surface")
        self.b_search.setAccessibleName("Search (Ctrl+F)")
        self.b_search.setCheckable(True)
        fw.addWidget(self.field, 1)
        fw.addWidget(self.b_clear)
        fw.addWidget(self.b_search)
        lay.addWidget(self._field_wrap, 1)
        self.field.textChanged.connect(self._sync_clear)
        self.field.installEventFilter(self)
        self.b_clear.clicked.connect(self._clear)
        theme.changed.connect(self.update)

    def resizeEvent(self, e):
        super().resizeEvent(e)   # search icon always visible: it is the search entry

    # -- state -------------------------------------------------------------
    def _set_focus_t(self, v):
        self._focus = float(v)
        self.update()

    def set_active(self, v: bool):
        self.update()

    def set_searching(self, on: bool):
        self._searching = bool(on)
        self.b_search.setChecked(bool(on))
        self._sync_clear(self.field.text())
        self.update()

    def sync_clear(self):
        self._sync_clear(self.field.text())

    def _sync_clear(self, text: str):
        self.b_clear.setVisible(bool(text) and self._searching)

    def _clear(self):
        self.field.clear()
        self.field.setFocus()
        self.clear_requested.emit()

    def eventFilter(self, obj, e):
        from PyQt6.QtCore import QEvent
        if obj is self.field:
            if e.type() == QEvent.Type.FocusIn:
                self._anim.stop()
                self._anim.setStartValue(self._focus)
                self._anim.setEndValue(1.0)
                self._anim.start()
            elif e.type() == QEvent.Type.FocusOut:
                self._anim.stop()
                self._anim.setStartValue(self._focus)
                self._anim.setEndValue(0.0)
                self._anim.start()
        return super().eventFilter(obj, e)

    # -- painting ------------------------------------------------------------
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # navigation segment: quiet surfaceContainer pill
        nav_rect = QRectF(self._nav.geometry()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(nav_rect, RADIUS, RADIUS)
        p.fillPath(path, col("surface_container"))
        # Location/search segment is HIDDEN while browsing (user: محو): the
        # bubbly location pills float on the panel with no bar behind them.
        # The pill fades in only while typing/searching.
        alpha = max(self._focus, 1.0 if self._searching else 0.0)
        if alpha > 0.01:
            rect = QRectF(self._field_wrap.geometry()).adjusted(0.5, 0.5, -0.5, -0.5)
            path = QPainterPath()
            path.addRoundedRect(rect, RADIUS, RADIUS)
            base = col("surface_high")                       # M3 search bar container
            base.setAlphaF(alpha)
            p.fillPath(path, base)
            ring = QColor(col("primary"))
            ring.setAlphaF(0.55 * alpha)
            p.setPen(QPen(ring, 1.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        p.end()
