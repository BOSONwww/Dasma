"""Keyboard shortcuts.

Contains: SHORTCUTS (the list: id, label, default key), ShortcutStore (saved / customised keys, conflict
check), ShortcutButton and ShortcutsPopup (the "Keyboard shortcut" editor).
Send this file for: adding / changing a shortcut or the shortcut editor. (The action that a shortcut
triggers is wired in window.py, `_build_actions`.)
"""
from __future__ import annotations

import json

from PyQt6.QtCore import QEvent, QObject, QRectF, QSettings, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QKeySequence, QPainter
from PyQt6.QtWidgets import QFrame, QGridLayout, QLabel, QScrollArea, QWidget

from dasma.config import APP_ID
from dasma.style.theme import R, col, mono_font, theme, ui_font
from dasma.widgets.popups import PopupPanel, PopupRow


class ShortcutButton(QWidget):
    changed = pyqtSignal(QKeySequence)

    def __init__(self, seq: QKeySequence):
        super().__init__()
        self.seq = seq
        self.capturing = False
        self.setFixedSize(140, 26)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_seq(self, s):
        self.seq = s
        self.update()

    def mousePressEvent(self, e):
        self.capturing = True
        self.setFocus()
        self.update()

    def focusOutEvent(self, e):
        self.capturing = False
        self.update()

    def event(self, e):
        if e.type() == QEvent.Type.ShortcutOverride and self.capturing:
            e.accept()
            return True
        return super().event(e)

    def keyPressEvent(self, e):
        if not self.capturing:
            return
        k = e.key()
        if k in (Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt, Qt.Key.Key_Meta,
                 Qt.Key.Key_AltGr, Qt.Key.Key_unknown):
            return
        mods = e.modifiers()
        if k == Qt.Key.Key_Escape and mods == Qt.KeyboardModifier.NoModifier:
            self.capturing = False
            self.update()
            return
        seq = QKeySequence(e.keyCombination())
        self.capturing = False
        self.seq = seq
        self.update()
        self.changed.emit(seq)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col("accent") if self.capturing else col("btn"))
        p.drawRoundedRect(QRectF(self.rect()), R(8), R(8))
        p.setPen(col("on_accent") if self.capturing else col("fg"))
        p.setFont(mono_font(12))
        txt = "Press keys…" if self.capturing else (self.seq.toString(QKeySequence.SequenceFormat.NativeText) or "—")
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, txt)


class ShortcutsPopup(PopupPanel):
    def __init__(self, parent, store: "ShortcutStore"):
        super().__init__(parent, 360, arrow=False)
        self.store = store
        title = QLabel("Keyboard shortcuts")
        title.setFont(ui_font(14))
        title.setContentsMargins(10, 4, 0, 4)
        self.v.addWidget(title)
        hint = QLabel("Click a shortcut, then press the new keys")
        hint.setFont(ui_font(11))
        hint.setContentsMargins(10, 0, 0, 6)
        hint.setStyleSheet("color:%s" % theme.c["fg_dim"])
        self.v.addWidget(hint)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setFixedHeight(340)
        scroll.setStyleSheet("background:transparent;")
        scroll.viewport().setStyleSheet("background:transparent;")
        inner = QWidget()
        inner.setStyleSheet("background:transparent;")
        grid = QGridLayout(inner)
        grid.setContentsMargins(6, 0, 6, 0)
        grid.setVerticalSpacing(6)
        self.buttons: dict[str, ShortcutButton] = {}
        for i, (sid, label, _d) in enumerate(SHORTCUTS):
            lb = QLabel(label)
            lb.setFont(ui_font(13))
            lb.setStyleSheet("color:%s" % theme.c["popup_fg"])
            b = ShortcutButton(store.get(sid))
            b.changed.connect(lambda seq, sid=sid: store.set(sid, seq))
            self.buttons[sid] = b
            grid.addWidget(lb, i, 0)
            grid.addWidget(b, i, 1, Qt.AlignmentFlag.AlignRight)
        scroll.setWidget(inner)
        self.v.addWidget(scroll)
        reset = PopupRow("Reset to defaults", "refresh", "action")
        reset.clicked.connect(store.reset)
        self.v.addWidget(reset)
        store.updated.connect(self.refresh)

    def refresh(self):
        for sid, b in self.buttons.items():
            b.set_seq(self.store.get(sid))


SHORTCUTS = [
    ("back", "Back", "Alt+Left"),
    ("forward", "Forward", "Alt+Right"),
    ("up", "Parent folder", "Alt+Up"),
    ("home", "Home", "Alt+Home"),
    ("refresh", "Refresh", "F5"),
    ("focus_path", "Edit path", "Ctrl+L"),
    ("search", "Search in folder", "Ctrl+F"),
    ("view_icons", "Icons view", "Ctrl+1"),
    ("view_details", "Details view", "Ctrl+2"),
    ("hidden", "Show hidden files", "Ctrl+H"),
    ("groups", "Show in groups", "Ctrl+G"),
    ("split", "Split view", "F3"),
    ("preview", "Toggle preview", "Shift+F3"),
    ("terminal", "Open terminal here", "F4"),
    ("select_all", "Select all", "Ctrl+A"),
    ("undo", "Undo", "Ctrl+Z"),
    ("redo", "Redo", "Ctrl+Shift+Z"),
    ("copy", "Copy", "Ctrl+C"),
    ("cut", "Cut", "Ctrl+X"),
    ("paste", "Paste", "Ctrl+V"),
    ("rename", "Rename", "F2"),
    ("new_folder", "New folder", "Ctrl+Shift+N"),
    ("trash", "Move to trash", "Delete"),
    ("delete_perm", "Delete permanently", "Shift+Delete"),
    ("properties", "Properties", "Alt+Return"),
    ("new_tab", "New tab", "Ctrl+T"),
    ("close_tab", "Close tab", "Ctrl+W"),
    ("reopen_tab", "Reopen closed tab", "Ctrl+Shift+T"),
    ("next_tab", "Next tab", "Ctrl+Tab"),
    ("prev_tab", "Previous tab", "Ctrl+Shift+Tab"),
    ("invert_sel", "Invert selection", "Ctrl+I"),
    ("select_pattern", "Select by pattern", "Ctrl+Shift+S"),
    ("content_search", "Search in file contents", "Ctrl+Shift+F"),
    ("recent", "Recent files", "Ctrl+Shift+R"),
    ("connect_server", "Connect to server", "Ctrl+Shift+K"),
    ("mount_drive", "Mount drive", "Ctrl+Shift+M"),
]


class ShortcutStore(QObject):
    updated = pyqtSignal()
    conflict = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.settings = QSettings(APP_ID, APP_ID)
        self.defaults = {s: d for s, _, d in SHORTCUTS}
        self.labels = {s: l for s, l, _ in SHORTCUTS}
        try:
            saved = json.loads(self.settings.value("shortcuts", "{}"))
            if not isinstance(saved, dict):
                saved = {}
        except Exception:
            saved = {}
        def canon(v):
            return QKeySequence(str(v)).toString() if v else ""
        self.defaults = {s: canon(d) for s, d in self.defaults.items()}
        self.map = {s: canon(saved.get(s, d)) for s, d in self.defaults.items()}
        self.callbacks: dict[str, QAction] = {}

    def get(self, sid) -> QKeySequence:
        # Missing optional shortcuts should behave as unassigned, not crash the UI.
        return QKeySequence(self.map.get(sid, ""))

    def attach(self, sid: str, action: QAction):
        self.callbacks[sid] = action
        action.setShortcut(self.get(sid))
        action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)

    def _save(self):
        # reload first so a second window's changes are not clobbered
        try:
            cur = json.loads(self.settings.value("shortcuts", "{}"))
            if isinstance(cur, dict):
                for k, v in cur.items():
                    if k not in self.map:
                        self.map[k] = v
        except Exception:
            pass
        self.settings.setValue("shortcuts", json.dumps(self.map))

    def set(self, sid, seq: QKeySequence):
        text = seq.toString()
        if text:
            for other, v in self.map.items():
                if other != sid and QKeySequence(v).toString() == text:
                    self.map[other] = ""
                    if other in self.callbacks:
                        self.callbacks[other].setShortcut(QKeySequence())
                    self.conflict.emit(f"“{text}” moved from {self.labels[other]}")
        self.map[sid] = text
        if sid in self.callbacks:
            self.callbacks[sid].setShortcut(seq)
        self._save()
        self.updated.emit()

    def reset(self):
        self.map = dict(self.defaults)
        for sid, a in self.callbacks.items():
            a.setShortcut(self.get(sid))
        self._save()
        self.updated.emit()
