"""The "this name already exists" dialog shown while pasting / dropping files.

Contains: ConflictDialog (existing vs incoming as two symmetrical comparison
cards with thumbnail, size, date and newer/larger highlighting; Keep both as
the safe default, Replace as quiet danger, one "apply to all remaining"
checkbox instead of a row of All-buttons), Decision, describe(), compare().
Send this file for: the look or the choices of the name-conflict popup.
"""
from __future__ import annotations

import filecmp
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QPoint, Qt, QSize
from PyQt6.QtGui import QImageReader, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QVBoxLayout,
)

from dasma.core.fileops import dir_size, unique_dest
from dasma.core.formatting import human_size
from dasma.files.fileicons import dir_icon, system_icon
from dasma.files.filetypes import mime_name_for
from dasma.style.theme import R, body_font, solid
from dasma.widgets.prompt import centre_on_parent, dialog_qss, header_widget, pill_button

SAME_TIME = 2.0              # seconds: file times closer than this count as the same moment
CMP_MAX = 8 * 1024 * 1024    # identical check reads at most this much on the UI thread
THUMB = 76                   # comparison-card thumbnail edge


@dataclass
class Decision:
    action: str              # replace | newer | merge | both | rename | skip | cancel
    name: str = ""           # the new name when action == "rename"
    all: bool = False        # "do this for all remaining conflicts"


def describe(path: str) -> dict:
    """What the dialog shows about one item (lstat: a broken symlink still describes)."""
    p = Path(path)
    try:
        st = os.lstat(path)
    except OSError:
        return {"path": path, "name": p.name, "dir": False, "link": False, "size": 0,
                "mtime": 0.0, "text": "unavailable", "when": "", "where": str(p.parent)}
    is_link = os.path.islink(path)
    is_dir = os.path.isdir(path) and not is_link
    if is_dir:
        try:
            n = len(os.listdir(path))
        except OSError:
            n = 0
        total, complete = dir_size(path, 0.15)
        text = f"{n} item{'s' if n != 1 else ''} · {'' if complete else '≥ '}{human_size(total)}"
        size = total
    elif is_link:
        try:
            text = f"link → {os.readlink(path)}"
        except OSError:
            text = "link"
        size = st.st_size
    else:
        size, text = st.st_size, human_size(st.st_size)
    when = datetime.fromtimestamp(st.st_mtime).strftime("%d %b %Y, %H:%M")
    return {"path": path, "name": p.name, "dir": is_dir, "link": is_link, "size": size,
            "mtime": st.st_mtime, "text": text, "when": when, "where": str(p.parent)}


def compare(old: dict, new: dict) -> tuple[list[str], str, bool]:
    """(badges for the incoming item, one-line verdict, identical?)"""
    badges: list[str] = []
    if old["dir"] or new["dir"]:
        if old["dir"] and new["dir"]:
            return badges, "Both are folders. Merge puts the incoming contents inside — clashes in there are asked about too.", False
        return badges, "One is a folder and the other is a file, so they cannot merge.", False
    if old.get("link") or new.get("link"):
        return badges, "One of them is a link. Replace swaps the link itself, never what it points at.", False
    dt = new["mtime"] - old["mtime"]
    same_time = abs(dt) < SAME_TIME
    if not same_time:
        badges.append("Newer" if dt > 0 else "Older")
    if new["size"] != old["size"]:
        badges.append("Larger" if new["size"] > old["size"] else "Smaller")
    if same_time and new["size"] == old["size"]:
        same = False
        if new["size"] <= CMP_MAX:
            try:
                same = filecmp.cmp(old["path"], new["path"], shallow=False)
            except OSError:
                same = False
        if same:
            return badges, "They are identical — replacing would change nothing.", True
        return badges, "Same size and date, but the content is different.", False
    if "Newer" in badges and "Larger" in badges:
        return badges, "The incoming file is newer and larger.", False
    if "Newer" in badges:
        return badges, "The incoming file is newer than the one here.", False
    if "Older" in badges:
        return badges, "The incoming file is older than the one here.", False
    return badges, "Same date, different size.", False


def _thumbnail(info: dict) -> QPixmap:
    """Real picture for images (scaled decode, centre-cropped square), icon otherwise."""
    if not info["dir"] and not info.get("link"):
        reader = QImageReader(info["path"])
        if reader.canRead():
            size = reader.size()
            if size.isValid() and size.width() > 0 and size.height() > 0:
                scale = (THUMB * 2) / min(size.width(), size.height())
                reader.setScaledSize(QSize(max(1, round(size.width() * scale)),
                                           max(1, round(size.height() * scale))))
                img = reader.read()
                if not img.isNull():
                    pm = QPixmap.fromImage(img)
                    x = max(0, (pm.width() - THUMB * 2) // 2)
                    y = max(0, (pm.height() - THUMB * 2) // 2)
                    return pm.copy(x, y, THUMB * 2, THUMB * 2).scaled(
                        THUMB, THUMB, Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)
    ic = dir_icon("") if info["dir"] else system_icon(mime_name_for(info["name"]), False)
    return ic.pixmap(QSize(44, 44))


def _chip(text: str, good: bool) -> QLabel:
    lab = QLabel(text)
    lab.setFont(body_font(11, 600))
    lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lab.setFixedHeight(22)
    bg = solid("container") if good else solid("secondary_container")
    fg = solid("on_container") if good else solid("on_secondary_container")
    lab.setStyleSheet(f"background:{bg.name()}; color:{fg.name()}; border-radius:11px; padding:0 10px;")
    return lab


class _Card(QFrame):
    """One side of the comparison. Both cards share geometry — mirror symmetrical."""

    def __init__(self, role: str, info: dict, badges: list[str], highlight: set[str]):
        super().__init__()
        self.setObjectName("ccard")
        self.setStyleSheet(
            f"QFrame#ccard {{ background:{solid('btn').name()}; border-radius:{int(R(20))}px; }}"
            "QLabel { background:transparent; }")
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(6)
        role_lab = QLabel(role)
        role_lab.setFont(body_font(11, 700))
        role_lab.setStyleSheet(f"color:{solid('fg_dim').name()}; letter-spacing:1px;")
        head.addWidget(role_lab)
        head.addStretch(1)
        for b in badges:
            head.addWidget(_chip(b, b in ("Newer", "Larger")))
        v.addLayout(head)
        pic = QLabel()
        pic.setFixedSize(THUMB, THUMB)
        pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pm = _thumbnail(info)
        if pm.width() >= THUMB:                      # real picture: rounded corners
            rounded = QPixmap(THUMB, THUMB)
            rounded.fill(Qt.GlobalColor.transparent)
            p = QPainter(rounded)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            path = QPainterPath()
            path.addRoundedRect(0, 0, THUMB, THUMB, 14, 14)
            p.setClipPath(path)
            p.drawPixmap(0, 0, pm)
            p.end()
            pic.setPixmap(rounded)
        else:
            pic.setPixmap(pm)
            pic.setStyleSheet(f"background:{solid('panel').name()}; border-radius:14px;")
        v.addWidget(pic, 0, Qt.AlignmentFlag.AlignHCenter)
        for key, value in (("size", info["text"]), ("when", info["when"])):
            lab = QLabel(value)
            lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lab.setWordWrap(True)
            hot = key in highlight
            lab.setFont(body_font(13, 600 if hot else 400))
            lab.setStyleSheet(f"color:{solid('accent' if hot else 'fg').name()};")
            v.addWidget(lab)
        where_text = info["where"]
        if len(where_text) > 34:
            where_text = "…" + where_text[-33:]
        where = QLabel(where_text)
        where.setAlignment(Qt.AlignmentFlag.AlignCenter)
        where.setFont(body_font(11, 400))
        where.setStyleSheet(f"color:{solid('fg_dim').name()};")
        where.setAccessibleName(info["path"])
        v.addWidget(where)


class ConflictDialog(QDialog):
    def __init__(self, parent, src: str, target: str, remaining: int, moving: bool,
                 same_place: bool = False):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet(dialog_qss())
        self.setModal(True)
        self.setMinimumWidth(620)
        self.setMaximumWidth(680)
        self._drag: QPoint | None = None
        self._centred = False
        self.target_path = Path(target)
        self.decision = Decision("cancel")
        old, new = describe(target), describe(src)
        badges, verdict, same = compare(old, new)
        both_dirs = old["dir"] and new["dir"] and not same_place
        what = "folder" if old["dir"] else "file"
        self.setWindowTitle("File Already Exists" if what == "file" else "Folder Already Exists")

        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 18)
        v.setSpacing(14)
        where = self.target_path.parent
        if same_place:
            title = f"“{old['name']}” is already here"
            sub = "A copy needs another name."
        else:
            title = f"“{old['name']}” already exists"
            sub = f"In “{where.name or '/'}”"
        if remaining:
            sub += f"  ·  {remaining} more conflict{'s' if remaining != 1 else ''} after this"
        v.addWidget(header_widget("folder" if both_dirs else "duplicate", title, sub,
                                  close_cb=self.reject))

        # symmetrical comparison: existing | incoming, differences highlighted
        highlight: set[str] = set()
        if "Newer" in badges or "Older" in badges:
            highlight.add("when")
        if "Larger" in badges or "Smaller" in badges:
            highlight.add("size")
        cards = QHBoxLayout()
        cards.setSpacing(12)
        cards.addWidget(_Card("EXISTING", old, [], set()), 1)
        if not same_place:
            cards.addWidget(_Card("MOVING IN" if moving else "COPYING IN", new, badges, highlight), 1)
        v.addLayout(cards)

        if verdict:
            lab = QLabel(verdict)
            lab.setWordWrap(True)
            lab.setFont(body_font(13, 600 if same else 400))
            lab.setStyleSheet(f"color:{solid('accent' if same else 'fg').name()}; background:transparent;")
            v.addWidget(lab)

        try:
            writable = bool(os.stat(where).st_mode & 0o222) and os.access(where, os.W_OK)
        except OSError:
            writable = False
        if same_place:
            note_text = "This is the same item, so it cannot replace itself."
        elif not writable:
            note_text = "This folder is read-only, so the existing item cannot be replaced."
        else:
            note_text = "Replace sends the existing item to the Trash first — Undo brings it back."
        note = QLabel(note_text)
        note.setWordWrap(True)
        note.setFont(body_font(12, 400))
        note.setStyleSheet(f"color:{solid('fg_dim').name()}; background:transparent;")
        v.addWidget(note)

        # keep-both name, editable, with a quiet reset
        nr = QHBoxLayout()
        nr.setSpacing(8)
        lab = QLabel("Keep both as")
        lab.setFont(body_font(12, 500))
        lab.setStyleSheet(f"color:{solid('fg_dim').name()}; background:transparent;")
        self.default_name = unique_dest(where, self.target_path.name).name
        self.name = QLineEdit(self.default_name)
        self.name.setAccessibleName("Name for the incoming copy when keeping both")
        reset = pill_button("Reset", "text")
        reset.setAccessibleName("Put back the automatic free name")
        reset.clicked.connect(lambda: (self.name.setText(self.default_name), self.name.selectAll()))
        nr.addWidget(lab)
        nr.addWidget(self.name, 1)
        nr.addWidget(reset)
        v.addLayout(nr)
        self.hint = QLabel("")
        self.hint.setFont(body_font(12, 500))
        self.hint.setStyleSheet(f"color:{solid('error').name()}; background:transparent;")
        self.hint.setVisible(False)
        v.addWidget(self.hint)

        # one apply-to-all switch replaces Skip All / Overwrite All / Merge All
        self.apply_all = QCheckBox(
            f"Apply to all {remaining + 1} conflicts" if remaining else "Apply to all conflicts")
        self.apply_all.setFont(body_font(12, 500))
        self.apply_all.setStyleSheet(
            f"QCheckBox {{ background:transparent; color:{solid('fg').name()}; spacing:10px; }}"
            f"QCheckBox::indicator {{ width:20px; height:20px; border-radius:6px;"
            f" border:2px solid {solid('fg_dim').name()}; background:transparent; }}"
            f"QCheckBox::indicator:checked {{ background:{solid('accent').name()};"
            f" border-color:{solid('accent').name()}; }}")
        self.apply_all.setVisible(bool(remaining))
        self.apply_all.setAccessibleName("Use this answer for every remaining conflict of the same kind")
        v.addWidget(self.apply_all)

        # one line: Cancel ··· Skip · Replace · Keep both (safe default, rightmost)
        cancel = pill_button("Cancel", "text")
        cancel.setAccessibleName("Stop — nothing in this batch is copied or moved")
        cancel.clicked.connect(lambda: self._done("cancel"))
        skip = pill_button("Skip", "tonal")
        skip.setAccessibleName("Leave the existing item alone and go on")
        skip.clicked.connect(lambda: self._done("skip"))
        self.replace = pill_button("Replace", "danger_text")
        self.replace.setAccessibleName("Existing item goes to the Trash first; Undo brings it back")
        self.replace.clicked.connect(lambda: self._done("replace"))
        self.keep = pill_button("Merge" if both_dirs else "Keep both", "primary")
        self.keep.setAccessibleName(
            "Put the incoming contents into the existing folder" if both_dirs
            else "Keep the existing item and add the incoming one with the name above")
        self.keep.clicked.connect(
            lambda: self._done("merge" if both_dirs else ("rename" if self._renamed() else "both")))
        if same_place or not writable:
            self.replace.setEnabled(False)
        if both_dirs and not writable:
            self.keep.setEnabled(False)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(cancel)
        row.addStretch(1)
        row.addWidget(skip)
        row.addWidget(self.replace)
        row.addWidget(self.keep)
        v.addLayout(row)

        # Enter is never destructive: identical -> Skip, otherwise Keep both / Merge
        self.default_btn = skip if same else self.keep
        self.default_btn.setDefault(True)
        self.name.textChanged.connect(self._check)
        self.name.returnPressed.connect(self._enter_in_name)
        self._check()
        self.default_btn.setFocus()

    # ── behaviour ──────────────────────────────────────────────────────────
    def _renamed(self) -> bool:
        return self.name.text().strip() != self.default_name

    def _check(self):
        n = self.name.text().strip()
        bad = ""
        if not n or n in (".", ".."):
            bad = "Type a name."
        elif "/" in n or "\0" in n:
            bad = "A name cannot contain “/”."
        elif os.path.lexists(self.target_path.parent / n):
            bad = "That name is taken too."
        self.hint.setText(bad)
        self.hint.setVisible(bool(bad))
        if self.keep.text() == "Keep both":
            self.keep.setEnabled(not bad)

    def _enter_in_name(self):
        if self.keep.isEnabled():
            self.keep.click()

    def _done(self, action: str):
        self.decision = Decision(
            action,
            self.name.text().strip() if action == "rename" else "",
            bool(self.apply_all.isChecked()) and action != "cancel")
        self.accept()

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        if not self._centred:
            self._centred = True
            self.adjustSize()
            centre_on_parent(self)
            from PyQt6.QtCore import QTimer
            QTimer.singleShot(0, lambda: centre_on_parent(self))   # layout may settle a tick later
        self.default_btn.setFocus()

    def keyPressEvent(self, e):  # noqa: N802
        # Enter on a focused button presses THAT button, not the default
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            fw = self.focusWidget()
            if isinstance(fw, QPushButton) and fw is not self.default_btn:
                fw.click()
                e.accept()
                return
        super().keyPressEvent(e)

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(0.5, 0.5, self.width() - 1, self.height() - 1, R(28), R(28))
        p.fillPath(path, solid("popup"))

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._drag is not None and e.buttons() & Qt.MouseButton.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._drag = None
        super().mouseReleaseEvent(e)

    def reject(self):                        # Esc / close circle = cancel the batch
        self.decision = Decision("cancel")
        super().reject()
