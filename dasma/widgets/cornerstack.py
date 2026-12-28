"""One stack for every floating card in the bottom-right corner (3.5.0).

The progress cards, the music miniplayer and the picture-in-picture video
used to pin themselves to the same corner independently, so a paste during
playback buried the player.  Now they register here and share one column:
music at the bottom (it is the persistent one), video above it, progress
cards on top (transient).  Right-aligned, one margin, one gap, animated
reflow when a card appears, disappears or changes height; snapped (not
animated) while the window itself is resizing, so it never lags the drag.

Send this file for: floating cards covering each other.
"""
from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, QPoint, QPropertyAnimation, QEasingCurve, QRect
from PyQt6.QtWidgets import QWidget

MARGIN = 16        # corner -> card
GAP = 10           # card -> card
# bottom -> top; lower sits closer to the corner
ORDER_PLAYER = 0
ORDER_VIDEO = 1
ORDER_PROGRESS = 2


class CornerStack(QObject):
    """Owns the placement of the registered cards inside one parent panel."""

    def __init__(self, panel: QWidget):
        super().__init__(panel)
        self.panel = panel
        self._cards: list[tuple[int, QWidget]] = []
        self._anims: dict[int, QPropertyAnimation] = {}
        self._relaying = False
        panel.installEventFilter(self)

    def register(self, widget: QWidget, order: int) -> None:
        if any(w is widget for _o, w in self._cards):
            return
        self._cards.append((order, widget))
        self._cards.sort(key=lambda t: t[0])
        widget.destroyed.connect(lambda _=None, w=widget: self._forget(w))

    def _forget(self, widget: QWidget) -> None:
        self._cards = [(o, w) for o, w in self._cards if w is not widget]
        # a card deleted mid-reflow must not leave its animation running
        # against a dead target (same deleted-wrapper class as the 3.5.0
        # context-menu fade traceback)
        anim = self._anims.pop(id(widget), None)
        if anim is not None:
            anim.stop()
            anim.deleteLater()

    def _anim_done(self, wid: int, anim: QPropertyAnimation) -> None:
        if self._anims.get(wid) is anim:
            self._anims.pop(wid, None)
        anim.deleteLater()

    def eventFilter(self, obj, e):                          # noqa: N802 - Qt name
        if obj is self.panel and e.type() == QEvent.Type.Resize:
            self.relayout(animate=False)
        return False

    def visible_cards(self) -> list[QWidget]:
        return [w for _o, w in self._cards if w.isVisible()]

    def bounds(self) -> QRect:
        """Union of the visible cards, empty QRect when none (toast avoidance)."""
        out = QRect()
        for w in self.visible_cards():
            out = out.united(w.geometry())
        return out

    def relayout(self, animate: bool = True) -> None:
        if self._relaying:
            return
        self._relaying = True
        try:
            self._relayout(animate)
        finally:
            self._relaying = False

    def _relayout(self, animate: bool = True) -> None:
        panel = self.panel
        for w in self.visible_cards():
            fit = getattr(w, "corner_fit", None)
            if fit is not None:
                fit()                                       # e.g. PiP shrinks to a narrow panel
        # free-placed cards (5.4.0: user dragged the PiP/miniplayer)
        # keep their spot, clamped inside the panel, never stacked
        for w in self.visible_cards():
            if w.property("corner_free"):
                x = max(8, min(w.x(), panel.width() - w.width() - 8))
                y = max(8, min(w.y(), panel.height() - w.height() - 8))
                if (x, y) != (w.x(), w.y()):
                    w.move(x, y)
                w.raise_()
        y = panel.height() - MARGIN
        for w in [c for c in self.visible_cards()
                  if not c.property("corner_free")]:        # bottom -> top
            x = max(8, panel.width() - w.width() - MARGIN)
            y -= w.height()
            target = QPoint(x, max(8, y))
            y -= GAP
            w.raise_()
            anim = self._anims.pop(id(w), None)
            if anim is not None:
                anim.stop()                 # finished -> _anim_done deletes it
            if animate and w.pos() != target and w.isVisible() \
                    and panel.isVisible() and w.property("corner_placed"):
                anim = QPropertyAnimation(w, b"pos", self)
                anim.setDuration(190)
                anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                anim.setStartValue(w.pos())
                anim.setEndValue(target)
                anim.finished.connect(lambda wid=id(w), a=anim: self._anim_done(wid, a))
                self._anims[id(w)] = anim
                anim.start()
            else:
                w.move(target)
            w.setProperty("corner_placed", True)


def corner_stack(panel: QWidget) -> CornerStack:
    """The panel's stack, created on first use and kept on the panel."""
    stack = getattr(panel, "_corner_stack", None)
    if stack is None:
        stack = CornerStack(panel)
        panel._corner_stack = stack
    return stack
