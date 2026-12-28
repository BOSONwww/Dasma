"""Bubbly location pills (3.3.0, user's design): the search bar is hidden.

Contains: CrumbBar — the location as beautiful pill buttons (Home) (Documents)
(Projects) floating where the search field used to be; a click on a pill opens
that folder, a click on the empty space after the last pill turns the bar into
a typing/search input (browse/pane.py owns that mode; Esc / click-away brings
the pills back).  A faded "Type to search" ghost hints at the empty space.
The line edit stays the one real text field underneath.
Send this file for: the look / behaviour of the location pills.
"""
from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QFontMetricsF, QPainter
from PyQt6.QtWidgets import QWidget

from dasma.style.icons import mat
from dasma.style.theme import body_font, col, theme

PAD, GAP, CHIP_PAD, PILL_H = 2, 6, 14, 32


class CrumbBar(QWidget):
    open_path = pyqtSignal(str)          # a part was clicked
    edit_requested = pyqtSignal()        # empty space / double click

    def __init__(self, field: QWidget):
        super().__init__(field.parentWidget())      # a SIBLING on top of the field, not its child: a press on a child would
                                                    # hand the keyboard focus to the field (Qt walks up to a focusable parent)
        self.field = field
        self.parts: list[tuple] = []                 # (label, full path[, icon name])
        self.boxes: list[tuple[QRectF, str]] = []    # where each part is painted (after eliding)
        self.hover = -1
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.IBeamCursor)
        theme.changed.connect(self.update)
        field.installEventFilter(self)
        self.setGeometry(field.geometry())

    def eventFilter(self, obj, e):
        if obj is self.field and e.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show):
            self.setGeometry(self.field.geometry())
            if self.isVisible():
                self.raise_()
        return False

    def set_parts(self, parts: list):
        """Explicit pills (label, path[, icon]) — e.g. an archive location,
        where the archive pill carries the archive glyph (4.3.0)."""
        self.parts = list(parts)
        self.hover = -1
        self.update()

    def set_path(self, path: str):
        # Trash is a place, not a raw ~/.local/share/Trash/files path (D7)
        try:
            from dasma.core.fileops import trash_dir
            if Path(path) == trash_dir() / "files":
                self.parts = [("Trash", path, "trash")]
                self.hover = -1
                self.update()
                return
        except Exception:  # noqa: BLE001 - crumbs must never break navigation
            pass
        home = str(Path.home())
        parts: list[tuple[str, str]] = []
        if path == home or path.startswith(home + os.sep):
            parts.append(("Home", home))
            rest = path[len(home):]
            cur = home
        else:
            parts.append(("/", "/"))
            rest = path
            cur = ""
        for name in [n for n in rest.split(os.sep) if n]:
            cur = cur + os.sep + name
            parts.append((name, cur))
        self.parts = parts
        self.hover = -1
        self.update()

    # ── layout ──────────────────────────────────────────────────────────────
    def _layout(self):
        fm = QFontMetricsF(body_font(13, 500))
        widths = [fm.horizontalAdvance(part[0]) + 2 * CHIP_PAD
                  + (22 if part[0] == "Home" or len(part) > 2 and part[2] else 0)
                  for part in self.parts]
        room = self.width() - 2 * PAD
        start = 0
        total = lambda s: sum(widths[s:]) + GAP * (len(widths) - s - 1) + (GAP + 36 if s else 0)  # noqa: E731
        while start < len(widths) - 1 and total(start) > room:
            start += 1
        x = float(PAD)
        y = max(0.0, (self.height() - PILL_H) / 2)
        out: list[tuple] = []
        if start:                                           # hidden beginning: "…" pill jumps to nearest hidden folder
            out.append((QRectF(x, y, 36, PILL_H), "…", self.parts[start - 1][1], ""))
            x += 36 + GAP
        for i in range(start, len(self.parts)):
            w = min(widths[i], max(44.0, room - (x - PAD)))
            part = self.parts[i]
            out.append((QRectF(x, y, w, PILL_H), part[0], part[1],
                        part[2] if len(part) > 2 else ""))
            x += w + GAP
        return out

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fm = QFontMetricsF(body_font(13, 500))
        dim = bool(self.field.property("inactive"))
        items = self._layout()
        self.boxes = [(r, path) for r, _t, path, _i in items]
        for i, (r, text, _path, icon) in enumerate(items):
            last = i == len(items) - 1
            # Standard M3 distribution: current place = primaryContainer,
            # ancestors = surfaceContainer, hover = surfaceContainerHigh.
            if i == self.hover and not dim:
                bg, fg = col("surface_high"), col("on_surface")
            elif last and not dim:
                bg, fg = col("primary_container"), col("on_primary_container")
            else:
                bg, fg = col("surface_container"), col("on_surface_variant")
            if dim:
                bg.setAlphaF(0.55)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(r, PILL_H / 2, PILL_H / 2)     # bubbly: full pill, always
            p.setFont(body_font(13, 500 if last else 400))
            p.setPen(fg)
            glyph = icon or ("home" if text == "Home" else "")
            icon_w = 22 if glyph else 0
            t = fm.elidedText(text, Qt.TextElideMode.ElideMiddle,
                              r.width() - 2 * CHIP_PAD - icon_w)
            if glyph:
                tw = fm.horizontalAdvance(t)
                x0 = r.center().x() - (tw + icon_w) / 2
                p.drawPixmap(int(x0), int(r.center().y() - 8.5), mat(glyph, fg, 17))
                p.drawText(QRectF(x0 + icon_w, r.top(), tw + 2, r.height()),
                           Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, t)
            else:
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, t)
        # Faded ghost in the empty space: this is where typing/search lives.
        if items and not dim:
            empty_x = items[-1][0].right() + 14
            hint = "Type a path…"
            hint_w = fm.horizontalAdvance(hint) + 24
            if self.width() - empty_x > hint_w + 8:
                ghost = col("on_surface_variant")
                ghost.setAlphaF(0.42 if self.hover >= 0 else 0.55)
                p.setFont(body_font(13, 300))
                p.setPen(ghost)
                p.drawPixmap(int(empty_x), int(self.height() / 2 - 8),
                             mat("edit", ghost, 15))
                p.drawText(QRectF(empty_x + 22, 0, hint_w, self.height()),
                           Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, hint)

    # ── mouse ───────────────────────────────────────────────────────────────
    def _at(self, pos: QPointF) -> int:
        for i, (r, _) in enumerate(self.boxes):
            if r.contains(pos):
                return i
        return -1

    def mouseMoveEvent(self, e):
        i = self._at(e.position())
        if i != self.hover:
            self.hover = i
            self.setCursor(Qt.CursorShape.PointingHandCursor if i >= 0 else Qt.CursorShape.IBeamCursor)
            self.update()

    def leaveEvent(self, e):
        self.hover = -1
        self.update()

    def mousePressEvent(self, e):
        e.accept()          # we own the click: without this it falls through to the text field, which grabs the focus (= typing mode)

    def mouseReleaseEvent(self, e):
        e.accept()
        if e.button() != Qt.MouseButton.LeftButton:
            return
        i = self._at(e.position())
        if i >= 0:
            self.open_path.emit(self.boxes[i][1])
        else:
            self.edit_requested.emit()

    def mouseDoubleClickEvent(self, e):
        e.accept()
        if self._at(e.position()) < 0:               # a quick second click on a part is just another open, not typing
            self.edit_requested.emit()
