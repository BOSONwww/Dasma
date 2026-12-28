"""Quick Look: anything else — shows file information.

Contains: InfoPage.
Send this file for: the info page for unknown file types.
"""
from __future__ import annotations

from PyQt6.QtCore import QFileInfo, QSize, Qt
from PyQt6.QtWidgets import QLabel, QVBoxLayout

from dasma.files.fileicons import system_icon
from dasma.files.filetypes import mime_db
from dasma.quicklook.common import QlPage
from dasma.core.opener import open_path
from dasma.style.theme import display_font
from dasma.widgets.expressive_widgets import PillButton


class InfoPage(QlPage):
    def __init__(self, ql):
        super().__init__(ql)
        v = QVBoxLayout(self)
        v.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.txt = QLabel("No preview for this type of file")
        self.txt.setFont(display_font(17, 600))
        self.txt.setWordWrap(True)
        self.txt.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.btn = PillButton("Open with the default app", "open", "filled", height=44)
        self.btn.clicked.connect(lambda _=False: open_path(self.path))
        self.path = ""
        v.addWidget(self.icon)
        v.addWidget(self.txt)
        v.addSpacing(10)
        v.addWidget(self.btn, 0, Qt.AlignmentFlag.AlignCenter)

    def load(self, path: str, msg: str = "") -> bool:
        self.path = path
        mt = mime_db.mimeTypeForFile(QFileInfo(path))
        self.icon.setPixmap(system_icon(mt.name(), False).pixmap(QSize(128, 128)))
        self.txt.setText(msg or "No preview for this type of file")
        return True
