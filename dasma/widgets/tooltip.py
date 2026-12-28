"""No hover popups (3.5.0, user order).

The tooltip popup rendered as a white/cream slab on his brown matugen
theme (inverse-surface is light there) and he ordered it deleted, not
restyled — including the Places hover popup.  TooltipBlocker is installed
once on the application and swallows every tooltip event, so no widget,
item view or model ToolTipRole can ever pop one up.  The seek-bar time
bubble (QToolTip.showText) was removed at its call site too.

Send this file for: hover popups (there are none, on purpose).
"""
from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject


class TooltipBlocker(QObject):
    def eventFilter(self, obj, e):
        if e.type() == QEvent.Type.ToolTip:
            return True                                     # swallowed: no popup, ever
        return False


# old name kept so stale imports fail loudly nowhere; it blocks now
TooltipStyler = TooltipBlocker
