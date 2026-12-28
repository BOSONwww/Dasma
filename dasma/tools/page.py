"""The Tools tab itself.

Contains: ToolsPage (tools grouped by category with live search, opening a
tool, the add-tool entry as a card in the grid).
Send this file for: the Tools tab layout and navigation.
"""
from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QStackedWidget,
    QVBoxLayout, QWidget,
)

from dasma.tools.add_page import AddToolPage
from dasma.tools.cards import AddToolCard, CardGrid, ToolCard
from dasma.tools.form import ToolForm
from dasma.tools.registry import TOOLS, reload_custom_tools
from dasma.widgets.toast import Toast

if TYPE_CHECKING:  # only for readers / IDEs — never runs, so it cannot create import cycles
    from dasma.ui.window import FileManager


def _category_of(cls) -> str:
    cat = (getattr(cls, "category", "") or "Custom").strip()
    return "Your tools" if cat.lower() in ("custom", "your tools") else cat


class ToolsPage(QWidget):
    """The Tools screen: search + one section per category; a click opens that tool."""

    def __init__(self, win: "FileManager"):
        super().__init__()
        self.win = win
        self.forms: dict = {}
        self.add_page = None
        for fname, err in reload_custom_tools():
            print(f"[tools] {fname}: {err}", file=sys.stderr)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 6, 6)
        lay.setSpacing(0)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack)
        self.home = self._build_home()
        self.stack.addWidget(self.home)
        self.toast = Toast(self)

    # ── home ──
    def _build_home(self) -> QWidget:
        home = QWidget()
        v = QVBoxLayout(home)
        v.setContentsMargins(0, 0, 4, 0)
        v.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(12)
        h = QLabel("Tools")
        h.setObjectName("thead")
        top.addWidget(h)
        self.search = QLineEdit()
        self.search.setObjectName("tsearch")
        self.search.setPlaceholderText("Search tools…")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(340)
        self.search.textChanged.connect(lambda _t: self._rebuild_sections())
        top.addStretch(1)
        top.addWidget(self.search)
        v.addLayout(top)

        sc = QScrollArea()
        sc.setObjectName("tscroll")
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sc.setStyleSheet("QScrollArea{background:transparent;border:none;}"
                         "QScrollArea>QWidget>QWidget{background:transparent;}")
        self.sections_host = QWidget()
        self.sections = QVBoxLayout(self.sections_host)
        self.sections.setContentsMargins(0, 2, 10, 12)
        self.sections.setSpacing(6)
        sc.setWidget(self.sections_host)
        v.addWidget(sc, 1)
        self._rebuild_sections()
        return home

    def _matches(self, cls, query: str) -> bool:
        if not query:
            return True
        hay = f"{cls.title} {cls.desc} {_category_of(cls)}".lower()
        return all(word in hay for word in query.split())

    def _rebuild_sections(self):
        while self.sections.count():
            item = self.sections.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        query = self.search.text().strip().lower()
        groups: dict = {}
        for cls in TOOLS:
            if self._matches(cls, query):
                groups.setdefault(_category_of(cls), []).append(cls)
        # "Your tools" (custom tools + the add card) always comes last
        names = [n for n in groups if n != "Your tools"]
        if "Your tools" in groups or not query or "add" in query or "custom" in query \
                or "your" in query or "ai" in query:
            names.append("Your tools")
        shown = 0
        for name in names:
            tools = groups.get(name, [])
            header = QHBoxLayout()
            header.setSpacing(8)
            lab = QLabel(name)
            lab.setObjectName("tcat")
            header.addWidget(lab)
            count = QLabel(str(len(tools) + (1 if name == "Your tools" else 0)))
            count.setObjectName("tchip")
            header.addWidget(count)
            header.addStretch(1)
            host = QWidget()
            host.setLayout(header)
            self.sections.addWidget(host)
            grid = CardGrid()
            for cls in tools:
                card = ToolCard(cls)
                card.clicked.connect(lambda _=False, c=cls: self.open_tool(c))
                grid.add(card)
                shown += 1
            if name == "Your tools":
                add = AddToolCard()
                add.clicked.connect(lambda _=False: self.open_add())
                grid.add(add)
            self.sections.addWidget(grid)
            self.sections.addSpacing(8)
        if query and shown == 0 and "Your tools" not in names:
            empty = QLabel(f"No tools match “{self.search.text().strip()}”")
            empty.setObjectName("tsub")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.sections.addWidget(empty)
        self.sections.addStretch(1)

    # ── navigation ──
    def open_tool(self, cls):
        form = self.forms.get(cls)
        if form is None:
            form = ToolForm(self, cls)
            form.back.connect(self.show_home)
            self.forms[cls] = form
            self.stack.addWidget(form)
        if form.list.count() == 0:
            sel = [p for p in self.win.active.selected_paths() if cls.accepts(p)]
            if sel:
                form.add_paths(sel)
        form.refresh_undo()
        self.stack.setCurrentWidget(form)

    def open_add(self):
        if self.add_page is None:
            self.add_page = AddToolPage(self)
            self.add_page.back.connect(self.show_home)
            self.add_page.changed.connect(self.refresh_home)
            self.stack.addWidget(self.add_page)
        self.add_page.refresh()
        self.stack.setCurrentWidget(self.add_page)

    def refresh_home(self):
        self._rebuild_sections()

    def enter(self):
        self._rebuild_sections()      # missing-deps state may have changed

    def show_home(self):
        self._rebuild_sections()
        self.stack.setCurrentWidget(self.home)

    def go_back(self) -> bool:
        """Mouse back button: close the open tool first, then leave Tools."""
        if self.stack.currentWidget() is not self.home:
            self.show_home()
            return True
        return False

    def say(self, msg: str):
        self.toast.say(msg)
