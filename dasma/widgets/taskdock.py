"""Progress cards for file operations (copy, move, extract, compress, delete …).

Contains: TaskDock (the stack of cards in the bottom-right corner of the file area), TaskCard (one operation: title,
current file, a smooth bar, bytes done, speed, time left, a cancel button), describe_ops().
The cards are plain child widgets of the window — they never take focus, never block the window and never open a
separate dialog; the file view stays fully usable underneath.  Quick operations (under ~0.35 s) show no card at all
(the usual toast appears instead).  Progress is polled from `Progress` (fileops.py) by one 60 ms timer.
Send this file for: the look of the progress popup.
"""
from __future__ import annotations

import time
from collections import deque
from pathlib import Path

from PyQt6.QtCore import QRectF, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from dasma.core.formatting import human_size
from dasma.style.icons import mat
from dasma.style import expressive as ex
from dasma.style.theme import col, display_font, theme, ui_font
from dasma.widgets.cornerstack import ORDER_PROGRESS, corner_stack

W, H = 392, 100
SHOW_AFTER_MS = 350            # operations faster than this never show a card
_KINDS = {"copy": ("Copying", "copy"), "move": ("Moving", "cut"), "move_as": ("Moving", "cut"),
          "copy_named": ("Copying", "copy"), "move_named": ("Moving", "cut"), "prune": ("Tidying up", "folder"),
          "trash": ("Moving to Trash", "trash"), "delete": ("Deleting", "delete_forever"),
          "extract": ("Extracting", "open"), "compress": ("Compressing", "save"),
          "restore": ("Restoring", "restore"), "link": ("Creating link", "link"),
          "replace_copy": ("Replacing", "duplicate"), "replace_move": ("Replacing", "duplicate"),
          "replace_as": ("Replacing", "duplicate")}


def describe_ops(ops) -> tuple[str, str]:
    """('Copying 3 items to Pictures', icon name) for a list of (kind, src, dest) operations."""
    kind, src, dest = ops[0]
    verb, icon = _KINDS.get(kind, ("Working on", "info"))
    n = (len(src) if isinstance(src,(list,tuple)) else len(src.split("\n"))) if kind == "compress" else len(ops)
    what = "1 item" if n == 1 else f"{n} items"
    if kind == "extract":
        what = Path(src).name if n == 1 else f"{n} archives"
    elif kind == "compress":
        return f"{verb} {what} to {Path(dest.partition('|')[2]).name}", icon
    to = ""
    if kind in ("copy", "move", "extract", "link", "copy_named", "move_named",
                "replace_copy", "replace_move") and dest:
        folder = dest.partition("\0")[0]
        to = f" to {Path(folder).name or '/'}"
    return f"{verb} {what}{to}", icon


def _clock(sec: float) -> str:
    sec = int(max(sec, 0) + 0.5)
    if sec >= 3600:
        return f"{sec // 3600} h {sec % 3600 // 60} min"
    if sec >= 60:
        return f"{sec // 60} min {sec % 60} s"
    return f"{sec} s"


class TaskCard(QWidget):
    cancel_clicked = pyqtSignal()

    def __init__(self, dock: "TaskDock", prog, title: str, icon: str):
        super().__init__(dock)
        self.prog, self.title, self.icon = prog, title, icon
        self.state = "run"                     # run | done | error
        self.message = ""                      # final line (done / error)
        self.detail_text = ""
        self.revealed = False
        self.closing = False
        self.cancelling = False
        self.alpha = 0.0
        self.shown = 0.0                       # smoothed fraction that is actually drawn
        self.phase = 0.0
        self.t0 = time.monotonic()
        self.samples: deque = deque()
        self.hover_x = False
        self.setFixedSize(W, H)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.ArrowCursor)

    # ── state ──
    def tick(self, dt: float):
        target = 0.0 if self.closing else 1.0
        self.alpha += (target - self.alpha) * min(1.0, dt * 14)
        if abs(target - self.alpha) < 0.01:
            self.alpha = target
        if self.state == "run":
            f = self.prog.fraction
            if f >= 0:
                self.shown += (f - self.shown) * min(1.0, dt * 9)       # glide, never jump
            self.phase = (self.phase + dt * 0.9) % 2.0
            now = time.monotonic()
            self.samples.append((now, self.prog.bytes_done))
            while self.samples and now - self.samples[0][0] > 4.0:
                self.samples.popleft()
        else:
            self.shown += (1.0 - self.shown) * min(1.0, dt * 10)
        self.update()

    def finish(self, state: str, message: str, detail: str):
        self.state, self.message, self.detail_text = state, message, detail

    def _x_rect(self) -> QRectF:
        return QRectF(W - 6 - 14 - 24, 4 + 8, 24, 24)

    # ── mouse ──
    def mouseMoveEvent(self, e):
        h = self._x_rect().contains(e.position())
        if h != self.hover_x:
            self.hover_x = h
            self.setCursor(Qt.CursorShape.PointingHandCursor if h else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, e):
        self.hover_x = False
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._x_rect().contains(e.position()):
            if self.state == "run":
                if not self.cancelling:
                    self.cancelling = True
                    self.cancel_clicked.emit()
            else:
                self.closing = True
        e.accept()

    # ── text ──
    def _detail(self) -> tuple[str, str]:
        p = self.prog
        if self.state != "run":
            return self.detail_text, ""
        if self.cancelling:
            return "Cancelling…", ""
        if p.indeterminate:
            return p.phase if p.items == 0 else "Working…", ""
        count = f"{min(p.files_done, p.files_total)} of {p.files_total} items   ·   " if p.files_total > 1 else ""
        if p.bytes_total > 0:
            left = count + f"{human_size(min(p.bytes_done, p.bytes_total))} of {human_size(p.bytes_total)}"
            right = ""
            if len(self.samples) >= 2:
                (t1, b1), (t2, b2) = self.samples[0], self.samples[-1]
                if t2 - t1 >= 0.6 and b2 > b1:
                    speed = (b2 - b1) / (t2 - t1)
                    right = f"{human_size(speed)}/s"
                    rest = max(p.bytes_total - p.bytes_done, 0)
                    if time.monotonic() - self.t0 > 1.5 and rest > 0:
                        right += f"  ·  {_clock(rest / speed)} left"
            return left, right
        return f"{min(p.files_done + 1, p.files_total)} of {p.files_total}" if p.files_total > 1 else "", ""

    # ── painting ──
    def paintEvent(self, _):
        c = theme.c
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(self.alpha)
        slide = (1.0 - self.alpha) * 14                      # slides up while fading in
        p.translate(0, slide)
        r = QRectF(self.rect()).adjusted(6, 4, -6, -10)
        rad = 24
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col("surface_container_high"))
        p.drawRoundedRect(r, rad, rad)
        accent = QColor(c["accent"])
        fg, dim = QColor(c["fg"]), QColor(c["fg_dim"])

        # badge with the operation icon (a check mark when finished)
        bx, by, bd = r.left() + 14, r.top() + 14, 36
        p.setBrush(col("error_container") if self.state == "error" else col("primary_container"))
        p.drawEllipse(QRectF(bx, by, bd, bd))
        glyph = mat("check" if self.state == "done" else ("info" if self.state == "error" else self.icon),
                    col("on_error_container") if self.state == "error" else col("on_primary_container"), 18)
        p.drawPixmap(int(bx + (bd - 18) / 2), int(by + (bd - 18) / 2), glyph)

        tx = r.left() + 60
        right_edge = r.right() - 14
        # percent + cancel / close
        f = self.prog.fraction if self.state == "run" else 1.0
        pct = f"{int(self.shown * 100)}%" if (self.state == "run" and f >= 0 and not self.cancelling) else ""
        xr = QRectF(r.right() - 14 - 22, r.top() + 10, 22, 22)
        if self.hover_x:
            hv = QColor(c["btn_hover"])
            p.setBrush(hv)
            p.drawEllipse(xr)
        p.drawPixmap(int(xr.center().x() - 7), int(xr.center().y() - 7), mat("close", dim, 14))
        text_right = xr.left() - 6
        if pct:
            p.setFont(display_font(18, 600))
            p.setPen(fg)
            pw = QFontMetrics(p.font()).horizontalAdvance(pct)
            p.drawText(QRectF(text_right - pw, r.top() + 11, pw, 20), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, pct)
            text_right -= pw + 8
        # title
        tf = ui_font(13)
        tf.setWeight(QFont.Weight.Medium)
        p.setFont(tf)
        p.setPen(fg)
        title = self.message if self.state != "run" else self.title
        p.drawText(QRectF(tx, r.top() + 10, text_right - tx, 20), Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(tf).elidedText(title, Qt.TextElideMode.ElideMiddle, int(text_right - tx)))
        # current file / error text
        sf = ui_font(12)
        p.setFont(sf)
        p.setPen(dim)
        sub = self.prog.current if self.state == "run" else (self.detail_text if self.state == "error" else "")
        if self.state == "error":
            sub = self.detail_text
        if sub:
            p.drawText(QRectF(tx, r.top() + 31, right_edge - tx, 18), Qt.AlignmentFlag.AlignVCenter,
                       QFontMetrics(sf).elidedText(sub, Qt.TextElideMode.ElideMiddle, int(right_edge - tx)))
        # wavy expressive progress
        bar = QRectF(tx, r.top() + 52, right_edge - tx, 14)
        if self.state == "run" and (self.prog.indeterminate or f < 0):
            ph = self.phase if self.phase <= 1.0 else 2.0 - self.phase
            ex.draw_wavy_progress(p, bar, 0.32 + 0.4 * ph, accent, col("surface_container_highest"), width=5.0)
        else:
            ex.draw_wavy_progress(p, bar, min(self.shown, 1.0),
                                  col("error") if self.state == "error" else accent,
                                  col("surface_container_highest"), width=5.0)
        # bytes done · speed · time left
        left, right = self._detail()
        p.setFont(ui_font(11))
        p.setPen(dim)
        fm = QFontMetrics(p.font())
        room = int(right_edge - tx - (fm.horizontalAdvance(right) + 12 if right else 0))
        p.drawText(QRectF(tx, r.top() + 66, room, 16), Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(left if self.state == "run" else "", Qt.TextElideMode.ElideRight, room))
        if right:
            p.drawText(QRectF(tx, r.top() + 66, right_edge - tx, 16), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, right)
        elif self.state != "run":
            p.drawText(QRectF(tx, r.top() + 66, right_edge - tx, 16), Qt.AlignmentFlag.AlignVCenter,
                       self.detail_text if self.state == "done" else "")
        p.end()


class TaskDock(QWidget):
    """Progress cards in the shared bottom-right corner stack (above the players, 3.5.0)."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.cards: list[TaskCard] = []
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(0)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.timer = QTimer(self, interval=60)
        self.timer.timeout.connect(self._tick)
        self._last = time.monotonic()
        corner_stack(parent).register(self, ORDER_PROGRESS)   # 3.5: never over the players
        self.hide()

    # ── API used by the window ──
    def add(self, prog, title: str, icon: str, on_cancel) -> TaskCard:
        card = TaskCard(self, prog, title, icon)
        card.cancel_clicked.connect(on_cancel)
        card.hide()
        self.cards.append(card)
        QTimer.singleShot(SHOW_AFTER_MS, lambda c=card: self._reveal(c))
        return card

    def finish(self, card: TaskCard, ok_text: str, errors: list, cancelled: bool) -> bool:
        """Tell the card the work is over.  False = it was never shown (fast operation): the caller shows a toast."""
        if not card.revealed:
            if card in self.cards:
                self.cards.remove(card)
            card.deleteLater()
            return False
        if errors:
            card.finish("error", f"{len(errors)} failed" + (" (cancelled)" if cancelled else ""), errors[0])
            hold = 9000
        else:
            card.finish("done", ok_text + (" (cancelled)" if cancelled else ""),
                        f"Finished in {_clock(time.monotonic() - card.t0)}")
            hold = 2400
        QTimer.singleShot(hold, lambda c=card: self._close(c))
        return True

    # ── internals ──
    def _reveal(self, card: TaskCard):
        if card not in self.cards or card.revealed:
            return
        card.revealed = True
        self.lay.addWidget(card)
        card.show()
        self._fit()
        self.show()
        self.raise_()
        if not self.timer.isActive():
            self._last = time.monotonic()
            self.timer.start()

    def _close(self, card: TaskCard):
        card.closing = True

    def _fit(self):
        n = sum(1 for c in self.cards if c.revealed)
        self.setFixedSize(W, max(n, 1) * H)
        self._place()

    def _place(self):
        corner_stack(self.parentWidget()).relayout()

    def showEvent(self, e):                                # noqa: N802 - Qt name
        super().showEvent(e)
        corner_stack(self.parentWidget()).relayout()

    def hideEvent(self, e):                                # noqa: N802 - Qt name
        super().hideEvent(e)
        corner_stack(self.parentWidget()).relayout()

    def _tick(self):
        now = time.monotonic()
        dt, self._last = min(now - self._last, 0.25), now
        gone = []
        for c in self.cards:
            if c.revealed:
                c.tick(dt)
                if c.closing and c.alpha <= 0.0:
                    gone.append(c)
        for c in gone:
            self.cards.remove(c)
            self.lay.removeWidget(c)
            c.deleteLater()
        if gone:
            self._fit()
        if not any(c.revealed for c in self.cards):
            self.timer.stop()
            self.hide()
