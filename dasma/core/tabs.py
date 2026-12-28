"""What one tab remembers.

Contains: TabState (folder, back/forward history, scroll position, selection, pinned) and helpers to take it from
a pane and give it back.  A tab used to be just a path, so switching tabs threw away the history and the place you
were looking at; now every tab keeps its own.
Send this file for: what a tab keeps when you switch away, how a tab is restored.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QItemSelectionModel, QTimer

if TYPE_CHECKING:
    from dasma.browse.pane import BrowserPane


@dataclass
class TabState:
    path: str
    history: list[str] = field(default_factory=list)
    hidx: int = -1
    scroll: int = 0
    selection: list[str] = field(default_factory=list)
    pinned: bool = False

    def copy(self) -> "TabState":
        return TabState(self.path, list(self.history), self.hidx, self.scroll, list(self.selection), self.pinned)

    def title(self) -> str:
        return Path(self.path).name or "/"

    def icon(self) -> str:
        """Material icon name that suits the folder."""
        home = str(Path.home())
        p = os.path.normpath(self.path)
        if p == home:
            return "home"
        if p.endswith("/.local/share/Trash") or "/.local/share/Trash/files" in p:
            return "trash"
        names = {"Downloads": "download", "Pictures": "pictures", "Videos": "videos", "Music": "music",
                 "Documents": "documents"}
        if os.path.dirname(p) == home and Path(p).name in names:
            return names[Path(p).name]
        return "folder"


def capture(state: TabState, pane: "BrowserPane") -> None:
    """Remember where this pane is (called just before another tab takes the pane over)."""
    if pane.search_mode or not pane.cwd:
        return
    view = pane.current_view()
    glide = getattr(view, "_ss", None)
    bar = view.verticalScrollBar()
    state.path = pane.cwd
    state.history = list(pane.history)
    state.hidx = pane.hidx
    state.scroll = int(round(glide.target)) if glide is not None and glide.active else bar.value()
    state.selection = pane.selected_paths()[:500]


def apply(state: TabState, pane: "BrowserPane") -> None:
    """Show this tab in the pane: its folder with its own history, then scroll position and selection."""
    if not os.path.isdir(state.path):                       # the folder is gone: show the nearest one above
        p = state.path
        while p != "/" and not os.path.isdir(p):
            p = os.path.dirname(p)
        state.path = p or str(Path.home())
        state.scroll, state.selection = 0, []
    if state.history and 0 <= state.hidx < len(state.history):
        pane.history, pane.hidx = list(state.history), state.hidx
        if pane.history[pane.hidx] != state.path:           # keep the invariant history[hidx] == current folder
            pane.history = pane.history[: pane.hidx + 1] + [state.path]
            pane.hidx = len(pane.history) - 1
        pane.navigate(state.path, push=False)
    else:                                                   # a brand-new tab starts with its own, empty history
        pane.history, pane.hidx = [], -1
        pane.navigate(state.path)
    if state.scroll or state.selection:
        pane.restore_view(state.scroll, state.selection)


def restore_view(pane: "BrowserPane", scroll: int, selection: list[str]) -> None:
    """Scroll and select once the folder has been read (also works for a folder that is already cached)."""
    done = {"v": False}
    cwd = pane.cwd

    def run():
        if done["v"]:
            return
        done["v"] = True
        try:
            pane.fs.directoryLoaded.disconnect(on_loaded)
        except (TypeError, RuntimeError):
            pass
        if pane.cwd != cwd:
            return
        try:
            pane.fs.directoryLoaded.disconnect(on_loaded)
        except (TypeError, RuntimeError):
            pass
        view = pane.current_view()
        sm = view.selectionModel()
        sm.clearSelection()
        for path in selection:
            idx = pane.proxy.mapFromSource(pane.fs.index(path))
            if idx.isValid():
                sm.select(idx, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        glide = getattr(view, "_ss", None)
        if glide is not None:
            glide.jump(scroll)
        else:
            view.verticalScrollBar().setValue(scroll)

    def on_loaded(path):
        if path == cwd:
            QTimer.singleShot(40, run)

    pane.fs.directoryLoaded.connect(on_loaded)
    QTimer.singleShot(160, run)                              # already cached: no directoryLoaded will come
