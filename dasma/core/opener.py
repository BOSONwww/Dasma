"""Opening files (and telling whether a file is a video).

Contains: open_path() (THE way the app opens a file: it goes to the default app through xdg-open), is_video().
Send this file for: how a double-clicked file is opened.
"""
from __future__ import annotations

import os

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices

from dasma.files.filetypes import mime_name_for
from dasma.core.system import spawn


def is_video(path: str) -> bool:
    if path.lower().endswith(".ts"):                # .ts is also TypeScript / Qt Linguist: only MPEG-TS starts with 0x47
        try:
            with open(path, "rb") as fh:
                return fh.read(1) == b"\x47"
        except OSError:
            return False
    return mime_name_for(os.path.basename(path)).startswith("video/")


def open_path(path: str):
    if not spawn(["xdg-open", path]):
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))
