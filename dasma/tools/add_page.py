"""The "Add a tool" page (paste code, copy the AI prompt).

Contains: AddToolPage.
Send this file for: adding / managing custom tools in the UI.
"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit,
    QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from dasma.tools.prompt import build_prompt
from dasma.tools.registry import TOOLS, install_tool_code, reload_custom_tools
from dasma.widgets.buttons import HoverButton

if TYPE_CHECKING:  # only for readers / IDEs — never runs, so it cannot create import cycles
    from dasma.tools.page import ToolsPage


class AddToolPage(QWidget):
    """Write what you want → copy the prompt → paste the AI's answer → the tool appears."""
    back = pyqtSignal()
    changed = pyqtSignal()

    def __init__(self, page: "ToolsPage"):
        super().__init__()
        self.page = page
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 4, 0)
        root.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(10)
        bb = HoverButton("back", 16, 34, 34)
        bb.setAccessibleName("All tools")
        bb.clicked.connect(lambda _=False: self.back.emit())
        head.addWidget(bb)
        t = QLabel("Add a tool")
        t.setObjectName("ttitle")
        head.addWidget(t)
        d = QLabel("Describe it, give the prompt to any AI, paste the code it writes")
        d.setObjectName("tsub")
        d.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        head.addWidget(d, 1)
        root.addLayout(head)

        sc = QScrollArea()
        sc.setObjectName("tscroll")
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sc.setStyleSheet("QScrollArea{background:transparent;border:none;}"
                         "QScrollArea>QWidget>QWidget{background:transparent;}")
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 8, 4)
        bl.setSpacing(10)

        c1, v1 = self._card("1 · What should the tool do?")
        self.req = QPlainTextEdit()
        self.req.setObjectName("tedit")
        self.req.setPlaceholderText("e.g. Take images and make a contact-sheet PDF, with a choice of columns …")
        self.req.setFixedHeight(120)
        v1.addWidget(self.req)
        r1 = QHBoxLayout()
        b_copy = QPushButton("Copy prompt for AI")
        b_copy.setObjectName("trun")
        b_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        b_copy.clicked.connect(self._copy)
        hint = QLabel("The prompt already contains the app's tool format and your current theme.")
        hint.setObjectName("thint")
        hint.setWordWrap(True)
        r1.addWidget(b_copy)
        r1.addWidget(hint, 1)
        v1.addLayout(r1)
        bl.addWidget(c1)

        c2, v2 = self._card("2 · Paste the AI's code")
        self.code = QPlainTextEdit()
        self.code.setObjectName("tedit")
        self.code.setPlaceholderText("Paste the python code (or the whole answer) here")
        self.code.setFixedHeight(180)
        v2.addWidget(self.code)
        r2 = QHBoxLayout()
        b_add = QPushButton("Add tool")
        b_add.setObjectName("trun")
        b_add.setCursor(Qt.CursorShape.PointingHandCursor)
        b_add.clicked.connect(self._add)
        warn = QLabel("Only paste code you trust — a tool can run anything on your computer.")
        warn.setObjectName("thint")
        warn.setWordWrap(True)
        r2.addWidget(b_add)
        r2.addWidget(warn, 1)
        v2.addLayout(r2)
        bl.addWidget(c2)

        c3, v3 = self._card("Your tools")
        self.lst = QListWidget()
        self.lst.setObjectName("tflist")
        self.lst.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        v3.addWidget(self.lst)
        self.b_rm = QPushButton("Remove selected")
        self.b_rm.setObjectName("tbtn")
        self.b_rm.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_rm.clicked.connect(self._remove)
        self.lst.itemSelectionChanged.connect(
            lambda: self.b_rm.setEnabled(self.lst.currentItem() is not None
                                         and bool(self.lst.currentItem().data(Qt.ItemDataRole.UserRole))))
        v3.addWidget(self.b_rm, 0, Qt.AlignmentFlag.AlignLeft)
        bl.addWidget(c3)
        bl.addStretch(1)
        sc.setWidget(body)
        root.addWidget(sc, 1)
        self.refresh()

    def _card(self, title: str):
        fr = QFrame()
        fr.setObjectName("tcard")
        v = QVBoxLayout(fr)
        v.setContentsMargins(14, 12, 14, 14)
        v.setSpacing(8)
        lab = QLabel(title.upper())
        lab.setObjectName("tsec")
        v.addWidget(lab)
        return fr, v

    def refresh(self):
        self.lst.clear()
        custom = [t for t in TOOLS if getattr(t, "_file", None)]
        for t in custom:
            it = QListWidgetItem(f"{t.title}   ·   {t._file.name}")
            it.setData(Qt.ItemDataRole.UserRole, str(t._file))
            self.lst.addItem(it)
        if not custom:
            it = QListWidgetItem("No custom tools yet — your first one will appear here")
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.lst.addItem(it)
        self.lst.setFixedHeight(max(44, min(150, 28 * max(1, len(custom)) + 10)))
        if hasattr(self, "b_rm"):
            self.b_rm.setEnabled(False)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.back.emit()
            e.accept()
            return
        super().keyPressEvent(e)

    def _copy(self):
        if not self.req.toPlainText().strip():
            self.page.say("Describe the tool first")
            return
        QApplication.clipboard().setText(build_prompt(self.req.toPlainText()))
        self.page.say("Prompt copied — paste it into your AI")

    def _add(self):
        try:
            title = install_tool_code(self.code.toPlainText())
        except Exception as e:  # noqa: BLE001
            self.page.say(f"Could not add: {str(e)[:120]}")
            return
        self.code.clear()
        self.refresh()
        self.changed.emit()
        self.page.say(f"Added “{title}”")

    def _remove(self):
        it = self.lst.currentItem()
        if it is None:
            self.page.say("Select a tool first")
            return
        try:
            os.remove(it.data(Qt.ItemDataRole.UserRole))
        except OSError as e:
            self.page.say(str(e))
            return
        reload_custom_tools()
        self.refresh()
        self.changed.emit()
