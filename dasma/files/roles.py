"""Custom item-data roles used by the file models and delegates.

Contains: IS_THUMB, PATH_ROLE, GROUP_ROLE (title, position in its group, group size — None when not grouped).
"""
from __future__ import annotations

from PyQt6.QtCore import Qt


IS_THUMB = Qt.ItemDataRole.UserRole + 1
PATH_ROLE = Qt.ItemDataRole.UserRole + 2
GROUP_ROLE = Qt.ItemDataRole.UserRole + 3
