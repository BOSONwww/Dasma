"""The popup that opens from the search button.

Contains: SearchPopup (search here / search everywhere / exit search).
Send this file for: the search-scope popup.
"""
from __future__ import annotations

from PyQt6.QtCore import pyqtSignal

from dasma.widgets.popups import PopupPanel, PopupRow, PopupSeparator


class SearchPopup(PopupPanel):
    chosen = pyqtSignal(str)          # "here" | "all"
    exit_requested = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent, 240)
        self.r_here = PopupRow("Search here", "folder", "radio")
        self.r_all = PopupRow("Search everywhere", "drive", "radio")
        self.sep = PopupSeparator()
        self.r_exit = PopupRow("Exit search", "close", "action")
        for w in (self.r_here, self.r_all, self.sep, self.r_exit):
            self.v.addWidget(w)
        self.r_here.clicked.connect(lambda: self._pick("here"))
        self.r_all.clicked.connect(lambda: self._pick("all"))
        self.r_exit.clicked.connect(self._exit)

    def sync(self, searching: bool, scope: str):
        self.r_here.set_checked(searching and scope == "here")
        self.r_all.set_checked(searching and scope == "all")
        self.sep.setVisible(searching)
        self.r_exit.setVisible(searching)

    def _pick(self, scope):
        self.hide()
        self.chosen.emit(scope)

    def _exit(self):
        self.hide()
        self.exit_requested.emit()
