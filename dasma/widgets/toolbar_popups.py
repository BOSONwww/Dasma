"""The two popups behind the toolbar buttons.

Contains: ViewPopup (view mode, Dolphin-style sort menu) and MenuPopup (hidden files, preview panel,
theme list, shortcuts).
Send this file for: adding an item to the menu popup or the view popup.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QWidget

from dasma.files.info import INFO_FIELDS
from dasma.core.shortcuts import ShortcutsPopup
from dasma.style.theme import THEME_NAMES, theme
from dasma.widgets.popups import ExpandArea, PopupPanel, PopupRow, PopupSeparator

if TYPE_CHECKING:  # only for readers / IDEs — never runs, so it cannot create import cycles
    from dasma.core.shortcuts import ShortcutStore


class _Section(QWidget):
    """Tiny section label inside a popup (SORT / ORDER / SHOW)."""
    def __init__(self, text):
        super().__init__()
        self.text_ = text
        self.setFixedHeight(22)

    def paintEvent(self, _):
        from PyQt6.QtCore import QRectF, Qt
        from PyQt6.QtGui import QPainter
        from dasma.style.theme import body_font, col
        p = QPainter(self)
        p.setFont(body_font(10.5, 600))
        c = col("on_surface_variant"); c.setAlphaF(0.75)
        p.setPen(c)
        p.drawText(QRectF(14, 2, self.width() - 28, self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text_)
        p.end()


class _Caption(QWidget):
    """Small always-visible explanation under a row (no hover popups)."""
    def __init__(self, text):
        super().__init__()
        self.text_ = text
        from PyQt6.QtGui import QFontMetricsF
        from dasma.style.theme import body_font
        fm = QFontMetricsF(body_font(11))
        lines = max(1, -(-int(fm.horizontalAdvance(text)) // 172))
        self.setFixedHeight(16 * lines + 6)

    def paintEvent(self, _):
        from PyQt6.QtCore import QRectF, Qt
        from PyQt6.QtGui import QPainter
        from dasma.style.theme import body_font, col
        p = QPainter(self)
        p.setFont(body_font(11))
        c = col("on_surface_variant"); c.setAlphaF(0.85)
        p.setPen(c)
        p.drawText(QRectF(41, 0, self.width() - 52, self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
                   | Qt.TextFlag.TextWordWrap, self.text_)
        p.end()


class ViewPopup(PopupPanel):
    """The ONE Sort & view popup (3.4.0 redesign, user): opened only from
    the sort pill.  No duplicate sort entry, no Icons/Details rows (the
    view toggle in the cluster owns that), every option grouped where it
    belongs: SORT (key + order + folders/hidden placement), SHOW (groups,
    hidden files, extra info lines).  The sort row shows its current
    value instead of a bare "Sort By"."""
    mode_changed = pyqtSignal(str)
    sort_changed = pyqtSignal(str, bool)
    folders_first_changed = pyqtSignal(bool)
    hidden_last_changed = pyqtSignal(bool)
    group_changed = pyqtSignal(bool)
    hidden_toggled = pyqtSignal(bool)
    info_changed = pyqtSignal(list)

    KEYS = [("name", "Name"), ("size", "Size"), ("modified", "Date Modified"), ("created", "Date Created"),
            ("type", "Type"), ("permissions", "Permissions"), ("owner", "Owner"), ("group", "Group")]

    def __init__(self, parent):
        super().__init__(parent, 248, arrow=False)
        self.mode, self.key, self.asc, self.ff, self.hl = "icons", "name", True, True, False
        self.grouped = False
        self.v.addWidget(_Section("SORT"))
        self.sort_row = PopupRow("Sort by · Name", "sort", "expander")
        self.v.addWidget(self.sort_row)
        self.area = ExpandArea(self)
        self.area.row = self.sort_row
        self.v.addWidget(self.area)
        self.sort_row.clicked.connect(lambda: self.sort_row.set_expanded(self.area.toggle()))
        self.key_rows = {}
        for k, label in self.KEYS:
            r = PopupRow(label, None, "radio", k == "name")
            r.clicked.connect(lambda k=k: self._key(k))
            self.key_rows[k] = r
            self.area.lay.addWidget(r)
        self.r_asc = PopupRow("Ascending", "up", "radio", True)
        self.r_desc = PopupRow("Descending", "arrow_down", "radio")
        self.r_asc.clicked.connect(lambda: self._order(True))
        self.r_desc.clicked.connect(lambda: self._order(False))
        self.v.addWidget(self.r_asc)
        self.v.addWidget(self.r_desc)
        self.r_ff = PopupRow("Folders First", "folder", "check", True)
        self.r_ff.clicked.connect(self._ff)
        self.v.addWidget(self.r_ff)
        self.r_hl = PopupRow("Hidden Files Last", None, "check", False)
        self.r_hl.clicked.connect(self._hl)
        self.v.addWidget(self.r_hl)
        self.v.addWidget(PopupSeparator())
        self.v.addWidget(_Section("SHOW"))
        self.r_group = PopupRow("Show in Groups", "view_details", "check", False)
        self.r_group.setAccessibleName("Groups the files of this folder by the sort key — this folder only")
        self.r_group.clicked.connect(self._group)
        self.v.addWidget(self.r_group)
        self.v.addWidget(_Caption("Groups by the sort key — this folder only"))
        self.r_hidden = PopupRow("Show Hidden Files", "eye", "check", False)
        self.r_hidden.setAccessibleName("Show hidden files (Ctrl+H)")
        self.r_hidden.clicked.connect(self._hidden)
        self.v.addWidget(self.r_hidden)
        self.info_row = PopupRow("Additional Information", "info", "expander")
        self.v.addWidget(self.info_row)
        self.info_area = ExpandArea(self)
        self.info_area.row = self.info_row
        self.v.addWidget(self.info_area)
        self.info_row.clicked.connect(lambda: self.info_row.set_expanded(self.info_area.toggle()))
        self.info_rows = {}
        for k, label in INFO_FIELDS:
            r = PopupRow(label, None, "check", False)
            r.clicked.connect(lambda k=k: self._info(k))
            self.info_rows[k] = r
            self.info_area.lay.addWidget(r)

    def set_info(self, keys):
        for k, r in self.info_rows.items():
            r.set_checked(k in keys)

    def set_hidden(self, v):
        self.r_hidden.set_checked(bool(v))

    def _info(self, k):
        keys = [f for f, _ in INFO_FIELDS if bool(self.info_rows[f].checked) != (f == k)]
        self.set_info(keys)
        self.info_changed.emit(keys)

    def sync(self, mode, key, asc, ff, hl=False, group=None):
        if group is not None:
            self.grouped = bool(group)
            self.r_group.set_checked(self.grouped)
        self.mode, self.key, self.asc, self.ff, self.hl = mode, key, asc, ff, hl
        label = dict(self.KEYS).get(key, "Name")
        self.sort_row.set_text(f"Sort by · {label}")
        for k, r in self.key_rows.items():
            r.set_checked(k == key)
        self.r_asc.set_checked(asc)
        self.r_desc.set_checked(not asc)
        self.r_ff.set_checked(ff)
        self.r_hl.set_checked(hl)

    def _key(self, k):
        self.sync(self.mode, k, self.asc, self.ff, self.hl)
        self.sort_changed.emit(k, self.asc)

    def _order(self, asc):
        self.sync(self.mode, self.key, asc, self.ff, self.hl)
        self.sort_changed.emit(self.key, asc)

    def _ff(self):
        self.sync(self.mode, self.key, self.asc, not self.ff, self.hl)
        self.folders_first_changed.emit(self.ff)

    def _hl(self):
        self.sync(self.mode, self.key, self.asc, self.ff, not self.hl)
        self.hidden_last_changed.emit(self.hl)

    def _group(self):
        self.sync(self.mode, self.key, self.asc, self.ff, self.hl, not self.grouped)
        self.group_changed.emit(self.grouped)

    def _hidden(self):
        v = not self.r_hidden.checked
        self.r_hidden.set_checked(v)
        self.hidden_toggled.emit(v)


class MenuPopup(PopupPanel):
    settings_requested = pyqtSignal()
    new_folder_requested = pyqtSignal()
    new_file_requested = pyqtSignal()
    terminal_requested = pyqtSignal()
    hidden_toggled = pyqtSignal(bool)
    preview_toggled = pyqtSignal(bool)
    keep_toggled = pyqtSignal(bool)       # Fast start: stay in the background after the window is closed
    theme_chosen = pyqtSignal(str)

    def __init__(self, parent, store: "ShortcutStore"):
        super().__init__(parent, 248, arrow=False)
        self.store = store
        self.shortcuts = None
        # creation actions (the FAB that used to hold these was deleted in 3.2)
        for label, icon, sig in (("New folder", "new_folder", self.new_folder_requested),
                                 ("New file", "new_file", self.new_file_requested),
                                 ("Terminal here", "terminal", self.terminal_requested)):
            r = PopupRow(label, icon, "action")
            r.clicked.connect(sig.emit)
            self.v.addWidget(r)
        self.v.addWidget(PopupSeparator())
        self.r_hidden = PopupRow("Show Hidden Files", "eye", "check", False)
        self.r_hidden.clicked.connect(self._hidden)
        self.v.addWidget(self.r_hidden)
        self.r_prev = PopupRow("Preview Panel", "preview", "check", False)
        self.r_prev.clicked.connect(self._preview)
        self.v.addWidget(self.r_prev)
        self.r_keep = PopupRow("Fast start", "bolt", "check", True)
        self.r_keep.setAccessibleName("The first launch keeps a hidden copy running, so every later launch opens at once.\n"
                               "Turn off to load only when you open it (closing the window then quits).")
        self.r_keep.clicked.connect(self._keep)
        self.v.addWidget(self.r_keep)
        self.v.addWidget(_Caption("Keeps a hidden copy running, so later launches open at once. "
                                  "Off: closing the window quits."))
        self.r_keys = PopupRow("Keyboard shortcut", "keyboard", "action")
        self.r_keys.clicked.connect(self._show_shortcuts)
        self.v.addWidget(self.r_keys)
        self.theme_row = PopupRow("Theme", "theme", "expander")
        self.v.addWidget(self.theme_row)
        self.area = ExpandArea(self)
        self.area.row = self.theme_row
        self.v.addWidget(self.area)
        self.theme_row.clicked.connect(lambda: self.theme_row.set_expanded(self.area.toggle()))
        self.theme_rows = {}
        for name in THEME_NAMES:
            r = PopupRow(name, None, "radio", name == theme.name)
            r.clicked.connect(lambda n=name: self._theme(n))
            self.theme_rows[name] = r
            self.area.lay.addWidget(r)
        self.v.addWidget(PopupSeparator())
        self.r_settings = PopupRow("Settings…", "settings", "action")
        self.r_settings.clicked.connect(self.settings_requested.emit)
        self.v.addWidget(self.r_settings)

    def rebuild_themes(self):
        """The list of themes changed (added / removed in Tools): rebuild the radio rows."""
        for r in self.theme_rows.values():
            self.area.lay.removeWidget(r)
            r.deleteLater()
        self.theme_rows = {}
        for name in THEME_NAMES:
            r = PopupRow(name, None, "radio", name == theme.name)
            r.clicked.connect(lambda _=False, n=name: self._theme(n))
            self.theme_rows[name] = r
            self.area.lay.addWidget(r)
        if self.area.open:
            self.area.setFixedHeight(self.area._target())
        self.sync_body()

    def sync_theme(self):
        for n, r in self.theme_rows.items():
            r.set_checked(n == theme.name)

    def set_hidden(self, v):
        self.r_hidden.set_checked(v)

    def set_keep(self, v):
        self.r_keep.set_checked(v)

    def _keep(self):
        self.r_keep.set_checked(not self.r_keep.checked)
        self.keep_toggled.emit(bool(self.r_keep.checked))

    def set_preview(self, v):
        self.r_prev.set_checked(v)

    def _preview(self):
        v = not self.r_prev.checked
        self.r_prev.set_checked(v)
        self.preview_toggled.emit(v)

    def _hidden(self):
        v = not self.r_hidden.checked
        self.r_hidden.set_checked(v)
        self.hidden_toggled.emit(v)

    def _theme(self, name):
        for n, r in self.theme_rows.items():
            r.set_checked(n == name)
        self.theme_chosen.emit(name)

    def _show_shortcuts(self):
        if self.shortcuts is None:
            self.shortcuts = ShortcutsPopup(self, self.store)
        sp = self.shortcuts
        sp.adjustSize()
        scr = self.screen().availableGeometry()
        x = self.x() - sp.width() - 8
        if x < scr.left() + 8:
            x = self.x() + self.width() + 8
        y = max(scr.top() + 8, min(self.y(), scr.bottom() - sp.height() - 8))
        sp.move(x, y)
        sp.show()
