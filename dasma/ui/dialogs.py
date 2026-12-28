"""Dialogs.

Contains: BulkRenameDialog, ContentSearchDialog, RecentDialog,
SelectPatternDialog, AppGridDialog — all on the shared Material header and
pill buttons from widgets/prompt.py (icon chip + Fredoka title + close
circle, compact rows, Enter/Esc, focus on open, inline validation, empty
states).  No tooltips anywhere.
Send this file for: bulk rename, searching inside files, recent files,
select-by-pattern, the "more apps" grid.
"""
from __future__ import annotations

import fnmatch
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from PyQt6.QtCore import QObject, QPoint, QRunnable, QSize, QThreadPool, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QSpinBox, QStackedWidget, QStyle, QStyledItemDelegate,
    QVBoxLayout, QWidget,
)

from dasma.core import native
from dasma.style.theme import body_font, solid
from dasma.ui.properties import PropertiesDialog  # noqa: F401  (the Properties window lives in properties.py)
from dasma.widgets.m3 import style
from dasma.widgets.prompt import header_widget, pill_button


def _split_ext(name: str) -> tuple[str, str]:
    if name.startswith(".") and name.count(".") == 1:
        return name, ""
    stem, dot, ext = name.rpartition(".")
    return (stem, "." + ext) if dot and stem else (name, "")


class _Dialog(QDialog):
    """Shared shell: Material header, body layout, one-line pill footer."""

    def __init__(self, parent, icon: str, title: str, sub: str = ""):
        super().__init__(parent)
        # one corner radius everywhere: same frameless rounded card as
        # the prompt family (D15)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._drag: QPoint | None = None
        style(self)
        self.setStyleSheet(self.styleSheet() + "\nQDialog { background: transparent; }")
        self.setWindowTitle(title)
        self.setModal(True)
        self._initial_focus: QWidget | None = None
        self._focused_once = False
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(12)
        v.addWidget(header_widget(icon, title, sub, close_cb=self.reject))
        self.body = QVBoxLayout()
        self.body.setSpacing(10)
        v.addLayout(self.body, 1)

    def footer(self, ok_text: str | None = None, cancel_text: str = "Cancel",
               left: list | None = None):
        """[left…]  stretch  Cancel  OK — returns the OK button (or None)."""
        row = QHBoxLayout()
        row.setSpacing(8)
        for b in left or []:
            row.addWidget(b)
        row.addStretch(1)
        cancel = pill_button(cancel_text, "text")
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        ok = None
        if ok_text is not None:
            ok = pill_button(ok_text, "primary")
            ok.setDefault(True)
            ok.clicked.connect(self.accept)
            row.addWidget(ok)
        self.layout().addLayout(row)
        return ok

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(0.5, 0.5, self.width() - 1, self.height() - 1, 28, 28)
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

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        if not self._focused_once:
            self._focused_once = True
            if self._initial_focus is not None:
                self._initial_focus.setFocus(Qt.FocusReason.OtherFocusReason)


def _field_row(label: str, widget: QWidget) -> QWidget:
    """Label + control on one line, labels in a fixed column so rows align."""
    box = QWidget()
    h = QHBoxLayout(box)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(12)
    lab = QLabel(label)
    lab.setFont(body_font(12, 500))
    lab.setStyleSheet(f"color:{solid('fg_dim').name()}; background:transparent;")
    lab.setFixedWidth(132)
    h.addWidget(lab)
    h.addWidget(widget, 1)
    box.label = lab
    return box


def _empty_label(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setFont(body_font(13, 400))
    lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lab.setWordWrap(True)
    lab.setStyleSheet(f"color:{solid('fg_dim').name()}; background:{solid('panel').name()};"
                      f" border-radius:20px; padding:24px;")
    return lab


class _RoundedItemDelegate(QStyledItemDelegate):
    """Inset rounded selection/hover (D16): QSS ::item border-radius is
    ignored by Fusion's selection paint, so rows read as square bars."""

    def sizeHint(self, option, index):  # noqa: N802
        hint = super().sizeHint(option, index)
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if icon is None or icon.isNull():
            hint.setHeight(max(hint.height(), 40))
        return hint

    def paint(self, painter, option, index):
        from PyQt6.QtCore import QRectF
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(option.rect).adjusted(4, 2, -4, -2)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected or hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(solid("container" if selected else "btn_hover"))
            painter.drawRoundedRect(rect, 14, 14)
        fg = solid("on_container" if selected else "fg")
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        painter.setFont(option.font)
        painter.setPen(fg)
        if icon is not None and not icon.isNull():
            pm = icon.pixmap(48, 48)
            painter.drawPixmap(int(rect.center().x() - 24), int(rect.top() + 8), pm)
            painter.drawText(rect.adjusted(6, 60, -6, -4),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
                             | Qt.TextFlag.TextWordWrap, text)
        else:
            elided = painter.fontMetrics().elidedText(
                text, Qt.TextElideMode.ElideMiddle, int(rect.width()) - 28)
            painter.drawText(rect.adjusted(14, 0, -14, 0),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             elided)
        painter.restore()


def _list_style(lst: QListWidget) -> None:
    """Rounded rows on a panel card (the stock item paint is square-edged)."""
    from dasma.style.theme import R
    lst.setStyleSheet(
        f"QListWidget {{ background:{solid('panel').name()}; color:{solid('fg').name()};"
        f" border:none; border-radius:{round(R(20))}px; padding:6px; outline:0; }}"
        f"QListWidget::item {{ padding:9px 14px; border-radius:{round(R(14))}px; margin:2px 6px; }}")
    lst.setItemDelegate(_RoundedItemDelegate(lst))


def _msg_label() -> QLabel:
    lab = QLabel("")
    lab.setFont(body_font(12, 500))
    lab.setWordWrap(True)
    lab.setStyleSheet(f"color:{solid('fg_dim').name()}; background:transparent;")
    return lab


def _set_msg(lab: QLabel, text: str, bad: bool = False) -> None:
    lab.setText(text)
    lab.setStyleSheet(f"color:{solid('error' if bad else 'fg_dim').name()}; background:transparent;")


class BulkRenameDialog(_Dialog):
    """Rename many files at once with a live preview.  `pairs()` gives (old path, new name) for the changed ones.
    Only the fields the chosen mode needs are shown; conflicts are highlighted
    in the preview and block the rename until they are fixed."""

    MODES = ("Find & replace", "Add prefix", "Add suffix (before extension)", "Number the files",
             "UPPERCASE", "lowercase", "Title Case", "Remove spaces → underscores")

    def __init__(self, parent, paths: list[str]):
        super().__init__(parent, "rename", f"Rename {len(paths)} items",
                         "Pick how the names change — the preview shows the result before anything moves.")
        self.setMinimumSize(560, 460)
        self.resize(620, max(520, min(640, 385 + 42 * len(paths))))   # hug the preview, scroll when long
        self.paths = paths
        self.mode = QComboBox()
        self.mode.addItems(self.MODES)
        self.mode.setFont(body_font(13, 400))
        self.body.addWidget(self.mode)
        self.a, self.b = QLineEdit(), QLineEdit()
        for e in (self.a, self.b):
            e.setFont(body_font(13, 400))
        self.row_a = _field_row("Find", self.a)
        self.row_b = _field_row("Replace with", self.b)
        self.regex = QCheckBox("Regular expression")
        self.start = QSpinBox()
        self.start.setRange(0, 999999)
        self.start.setValue(1)
        self.pad = QSpinBox()
        self.pad.setRange(1, 8)
        self.pad.setValue(2)
        numbers = QWidget()
        nb = QHBoxLayout(numbers)
        nb.setContentsMargins(0, 0, 0, 0)
        nb.setSpacing(8)
        for lab, spin in (("Start at", self.start), ("Digits", self.pad)):
            t = QLabel(lab)
            t.setFont(body_font(12, 400))
            t.setStyleSheet(f"color:{solid('fg_dim').name()}; background:transparent;")
            nb.addWidget(t)
            nb.addWidget(spin)
        nb.addStretch(1)
        self.row_numbers = _field_row("Numbering", numbers)
        self.keep_ext = QCheckBox("Keep file extension")
        self.keep_ext.setChecked(True)
        for w in (self.row_a, self.row_b, self.regex, self.row_numbers, self.keep_ext):
            self.body.addWidget(w)
        self.list = QListWidget()
        self.list.setFont(body_font(13, 400))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        _list_style(self.list)
        self.body.addWidget(self.list, 1)
        self.msg = _msg_label()
        self.body.addWidget(self.msg)
        self.ok = self.footer("Rename")
        for w in (self.a, self.b):
            w.textChanged.connect(self._refresh)
        self.mode.currentIndexChanged.connect(self._refresh)
        for w in (self.regex, self.keep_ext):
            w.toggled.connect(self._refresh)
        for w in (self.start, self.pad):
            w.valueChanged.connect(self._refresh)
        self._initial_focus = self.a
        self._refresh()

    def _new_name(self, i: int, name: str) -> str:
        m = self.mode.currentIndex()
        stem, ext = _split_ext(name) if self.keep_ext.isChecked() else (name, "")
        a, b = self.a.text(), self.b.text()
        if m == 0:
            if not a:
                return name
            if self.regex.isChecked():
                stem = re.sub(a, b, stem)
            else:
                stem = stem.replace(a, b)
        elif m == 1:
            stem = a + stem
        elif m == 2:
            stem = stem + a
        elif m == 3:
            stem = f"{a}{str(self.start.value() + i).zfill(self.pad.value())}{b}" if (a or b) else \
                f"{stem}_{str(self.start.value() + i).zfill(self.pad.value())}"
        elif m == 4:
            stem = stem.upper()
        elif m == 5:
            stem = stem.lower()
        elif m == 6:
            stem = stem.title()
        elif m == 7:
            stem = stem.replace(" ", "_")
        return stem + ext

    def _refresh(self, *_):
        m = self.mode.currentIndex()
        self.row_a.label.setText({0: "Find", 1: "Prefix", 2: "Suffix", 3: "Before number"}.get(m, ""))
        self.row_b.label.setText("Replace with" if m == 0 else "After number")
        self.row_a.setVisible(m in (0, 1, 2, 3))
        self.row_b.setVisible(m in (0, 3))
        self.regex.setVisible(m == 0)
        self.row_numbers.setVisible(m == 3)
        self.list.clear()
        self._pairs: list[tuple[str, str]] = []
        problems, taken = 0, {}
        names = [Path(p).name for p in self.paths]
        for i, (p, old) in enumerate(zip(self.paths, names)):
            try:
                new = self._new_name(i, old)
            except re.error as e:
                _set_msg(self.msg, f"That pattern is not valid: {e}", bad=True)
                self.ok.setEnabled(False)
                self.ok.setText("Rename")
                return
            bad = ""
            if not new.strip() or "/" in new or new in (".", "..") or not _split_ext(new)[0].strip(". "):
                bad = "not a usable name"
            elif new != old:
                key = os.path.join(os.path.dirname(p), new)
                if key in taken:
                    bad = "two items would get this name"
                elif os.path.lexists(key):
                    bad = "name already used here"
                taken[key] = True
            it = QListWidgetItem(f"{old}   →   {new}" + (f"    ·  {bad}" if bad else ""))
            if bad:
                problems += 1
                it.setForeground(QColor(solid("error")))
                f = it.font()
                f.setWeight(600)
                it.setFont(f)
            elif new != old:
                self._pairs.append((p, new))
                it.setForeground(QColor(solid("fg")))
            else:
                it.setForeground(QColor(solid("fg_dim")))
            self.list.addItem(it)
        n = len(self._pairs)
        if problems:
            _set_msg(self.msg, f"{n} ready to rename · {problems} with problems (highlighted) — "
                               "fix those first.", bad=True)
        elif n:
            _set_msg(self.msg, f"{n} of {len(self.paths)} will be renamed. Undo can bring the old names back.")
        else:
            _set_msg(self.msg, "Nothing would change with these settings yet.")
        self.ok.setText(f"Rename {n}" if n else "Rename")
        self.ok.setEnabled(bool(n) and not problems)

    def pairs(self) -> list[tuple[str, str]]:
        return list(self._pairs)


class SelectPatternDialog(_Dialog):
    """Ask for a wildcard pattern such as *.jpg (used by Select by pattern)."""

    def __init__(self, parent):
        super().__init__(parent, "select_all", "Select by pattern",
                         "Wildcards:  *.jpg   ·   img_??.png   ·   report*")
        self.setMinimumWidth(440)
        self.edit = QLineEdit("*")
        self.edit.setFont(body_font(14, 400))
        self.body.addWidget(_field_row("Pattern", self.edit))
        self.case = QCheckBox("Case sensitive")
        self.body.addWidget(self.case)
        self.msg = _msg_label()
        self.body.addWidget(self.msg)
        self.ok = self.footer("Select")
        self.edit.textChanged.connect(self._validate)
        self._initial_focus = self.edit
        self.edit.selectAll()
        self._validate()

    def _validate(self, *_):
        empty = not self.edit.text().strip()
        _set_msg(self.msg, "Type a pattern first — * selects everything." if empty else "", bad=empty)
        self.ok.setEnabled(not empty)

    def matches(self, name: str) -> bool:
        pat = self.edit.text().strip() or "*"
        return fnmatch.fnmatchcase(name, pat) if self.case.isChecked() else fnmatch.fnmatch(name.lower(), pat.lower())


class _GrepSignals(QObject):
    hit = pyqtSignal(int, str, int, str)
    done = pyqtSignal(int, bool)


class _GrepJob(QRunnable):
    LIMIT = 2000

    def __init__(self, gen, folder, text, hidden, case, signals, cancel):
        super().__init__()
        self.gen, self.folder, self.text, self.hidden, self.case = gen, folder, text, hidden, case
        self.signals, self.cancel = signals, cancel

    def run(self):
        n, cut = 0, False
        try:
            rg = shutil.which("rg")
            if rg:
                cmd = [rg, "-n", "-F", "-H", "--null", "--no-heading", "--color", "never", "--max-columns", "300"]
                if not self.case:
                    cmd.append("-i")
                if self.hidden:
                    cmd.append("--hidden")
                cmd += ["--", self.text, self.folder]
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace")
                for line in proc.stdout:
                    if self.cancel[0]:
                        break
                    m = re.match(r"^(.*?)\0(\d+):(.*)$", line.rstrip("\n"))        # --null: path NUL line:text
                    if m:
                        self.signals.hit.emit(self.gen, m.group(1), int(m.group(2)), m.group(3).strip())
                        n += 1
                        if n >= self.LIMIT:
                            cut = True
                            break
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
            elif native.available():
                job = native.grep(self.folder, self.text, self.case, self.hidden, self.LIMIT + 1)
                while job is not None:
                    recs, fin, cut_ = job.poll()
                    for fp, ln, txt in recs:
                        if n >= self.LIMIT:
                            cut = True
                            break
                        self.signals.hit.emit(self.gen, fp, int(ln), txt)
                        n += 1
                    if cut or self.cancel[0] or fin:
                        cut = cut or cut_
                        job.cancel()
                        job.close()
                        break
                    time.sleep(0.01)
            else:
                needle = self.text if self.case else self.text.lower()
                for root, dirs, files in os.walk(self.folder):
                    if not self.hidden:
                        dirs[:] = [d for d in dirs if not d.startswith(".")]
                        files = [f for f in files if not f.startswith(".")]
                    for f in files:
                        if self.cancel[0] or cut:
                            break
                        fp = os.path.join(root, f)
                        try:
                            if os.path.islink(fp) or os.path.getsize(fp) > 20 * 2**20:
                                continue
                            with open(fp, "rb") as fh:
                                if b"\0" in fh.read(4096):
                                    continue
                            with open(fp, "r", errors="replace") as fh:
                                for ln, line in enumerate(fh, 1):
                                    if (needle in (line if self.case else line.lower())):
                                        self.signals.hit.emit(self.gen, fp, ln, line.strip()[:300])
                                        n += 1
                                        if n >= self.LIMIT:
                                            cut = True
                                            break
                        except OSError:
                            pass
                    if self.cancel[0] or cut:
                        break
        except Exception:
            pass
        self.signals.done.emit(self.gen, cut)



class ContentSearchDialog(_Dialog):
    """Search the text inside files of a folder (ripgrep when installed).
    Enter searches, Enter/double-click on a result opens the file, Esc closes."""

    def __init__(self, parent, folder: str, hidden: bool, open_cb):
        super().__init__(parent, "search", "Search in file contents", folder)
        self.setModal(False)                       # keep working in the window behind it
        self.resize(780, 540)
        self.setMinimumSize(560, 420)
        self.folder, self.hidden, self.open_cb = folder, hidden, open_cb
        self.gen = 0
        self.cancel = [False]
        self.sig = _GrepSignals()
        self.sig.hit.connect(self._hit)
        self.sig.done.connect(self._done)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.edit = QLineEdit()
        self.edit.setFont(body_font(14, 400))
        self.edit.setPlaceholderText("Text to find inside files…")
        self.edit.returnPressed.connect(self.start)
        self.case = QCheckBox("Match case")
        go = pill_button("Search", "primary")
        from dasma.style.icons import mat_icon
        go.setIcon(mat_icon("search", solid("on_accent"), 17))
        go.clicked.connect(self.start)
        row.addWidget(self.edit, 1)
        row.addWidget(self.case)
        row.addWidget(go)
        self.body.addLayout(row)
        self.list = QListWidget()
        self.list.setFont(body_font(13, 400))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        _list_style(self.list)
        self.list.itemActivated.connect(self._open)
        self.empty = _empty_label("Type some text and press Enter.\n"
                                  "Every file in this folder is searched, results open on Enter.")
        self.stack = QStackedWidget()
        self.stack.addWidget(self.empty)
        self.stack.addWidget(self.list)
        self.body.addWidget(self.stack, 1)
        self.msg = _msg_label()
        self.body.addWidget(self.msg)
        self.footer(None, cancel_text="Close")
        self._initial_focus = self.edit
        self._searched = ""

    def start(self):
        text = self.edit.text()
        if not text:
            _set_msg(self.msg, "Type the text to look for first.", bad=True)
            return
        self.cancel[0] = True                       # stop the previous run
        self.cancel = [False]
        self.gen += 1
        self._searched = text
        self.list.clear()
        self.stack.setCurrentWidget(self.list)
        _set_msg(self.msg, "Searching…")
        QThreadPool.globalInstance().start(
            _GrepJob(self.gen, self.folder, text, self.hidden, self.case.isChecked(), self.sig, self.cancel))

    def _hit(self, gen, path, line, text):
        if gen != self.gen:
            return
        rel = os.path.relpath(path, self.folder)
        it = QListWidgetItem(f"{rel}:{line}    {text}")
        it.setData(Qt.ItemDataRole.UserRole, path)
        self.list.addItem(it)
        if self.list.currentRow() < 0:
            self.list.setCurrentRow(0)
        _set_msg(self.msg, f"{self.list.count()} match{'es' if self.list.count() != 1 else ''}…")

    def _done(self, gen, cut):
        if gen != self.gen:
            return
        n = self.list.count()
        if not n:
            self.empty.setText(f"No matches for “{self._searched}” in this folder.")
            self.stack.setCurrentWidget(self.empty)
            _set_msg(self.msg, "")
        else:
            _set_msg(self.msg, f"{n} match{'es' if n != 1 else ''}"
                               + (" (stopped at the limit — narrow the text)" if cut else "")
                               + " · Enter opens the file")

    def _open(self, it):
        self.open_cb(it.data(Qt.ItemDataRole.UserRole))

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key.Key_Down and self.edit.hasFocus() and self.list.count():
            self.list.setFocus(Qt.FocusReason.OtherFocusReason)
            e.accept()
            return
        super().keyPressEvent(e)

    def done(self, r):
        self.cancel[0] = True
        super().done(r)


class RecentDialog(_Dialog):
    """Files opened recently from this file manager (newest first)."""

    def __init__(self, parent, paths: list[str], open_cb, reveal_cb, clear_cb):
        super().__init__(parent, "restore", "Recent files",
                         "Files you opened from this file manager, newest first.")
        self.resize(620, 480)
        self.setMinimumSize(480, 360)
        self.open_cb, self.reveal_cb, self.clear_cb = open_cb, reveal_cb, clear_cb
        self.list = QListWidget()
        self.list.setFont(body_font(13, 400))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        _list_style(self.list)
        for p in paths:
            if os.path.exists(p):
                it = QListWidgetItem(f"{Path(p).name}      {Path(p).parent}")
                it.setData(Qt.ItemDataRole.UserRole, p)
                self.list.addItem(it)
        self.list.itemActivated.connect(lambda it: (open_cb(it.data(Qt.ItemDataRole.UserRole)), self.accept()))
        self.empty = _empty_label("Nothing opened yet.\nFiles you open from here will show up in this list.")
        self.stack = QStackedWidget()
        self.stack.addWidget(self.list)
        self.stack.addWidget(self.empty)
        self.body.addWidget(self.stack, 1)
        self.show_btn = pill_button("Show in folder", "tonal")
        self.show_btn.clicked.connect(self._reveal)
        self.clear_btn = pill_button("Clear list", "text")
        self.clear_btn.clicked.connect(self._clear)
        self.footer(None, cancel_text="Close", left=[self.clear_btn, self.show_btn])
        self.list.currentItemChanged.connect(lambda *_: self._sync())
        if self.list.count():
            self.list.setCurrentRow(0)
        self._initial_focus = self.list
        self._sync()

    def _sync(self):
        has = self.list.count() > 0
        self.stack.setCurrentWidget(self.list if has else self.empty)
        self.show_btn.setEnabled(has and self.list.currentItem() is not None)
        self.clear_btn.setEnabled(has)

    def _clear(self):
        self.clear_cb()
        self.list.clear()
        self._sync()

    def _reveal(self):
        it = self.list.currentItem()
        if it:
            self.reveal_cb(it.data(Qt.ItemDataRole.UserRole))
            self.accept()


class AppGridDialog(_Dialog):
    """“More apps”: every installed program as an icon grid with a search box.  Pick one to open the files."""

    def __init__(self, parent, files: list[str], mime: str, launch_cb, command_cb):
        from dasma.core import openwith
        name = Path(files[0]).name + (f" and {len(files) - 1} more" if len(files) > 1 else "")
        super().__init__(parent, "open", "Open with", name)
        self.resize(740, 580)
        self.setMinimumSize(600, 360)
        self.files, self.mime, self.launch_cb = files, mime, launch_cb
        self.apps = openwith.all_apps()
        recommended = {a.desktop_id for a in openwith.apps_for(mime)}
        self.search = QLineEdit()
        self.search.setFont(body_font(14, 400))
        self.search.setPlaceholderText("Search apps…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.body.addWidget(self.search)
        self.grid = QListWidget()
        self.grid.setViewMode(QListWidget.ViewMode.IconMode)
        self.grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.grid.setMovement(QListWidget.Movement.Static)
        self.grid.setWrapping(True)
        self.grid.setUniformItemSizes(True)
        self.grid.setIconSize(QSize(48, 48))
        self.grid.setGridSize(QSize(136, 112))   # wider cells: names wrap, not elide (D16)
        self.grid.setWordWrap(True)
        self.grid.setTextElideMode(Qt.TextElideMode.ElideNone)
        _list_style(self.grid)
        self.grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        from PyQt6.QtGui import QIcon
        fallback = QIcon()
        try:
            from dasma.style.icons import mat_icon
            from dasma.style.theme import col
            fallback = mat_icon("open", col("fg"), 40)
        except Exception:  # noqa: BLE001
            pass
        ordered = sorted(self.apps, key=lambda a: (a.desktop_id not in recommended, a.name.lower()))
        for a in ordered:
            it = QListWidgetItem(openwith.icon_for(a) or fallback, a.name)
            it.setData(Qt.ItemDataRole.UserRole, a)
            it.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
            self.grid.addItem(it)
        self.grid.itemActivated.connect(self._chosen)
        self.empty = _empty_label("No apps match that search.")
        self.stack = QStackedWidget()
        self.stack.addWidget(self.grid)
        self.stack.addWidget(self.empty)
        self.body.addWidget(self.stack, 1)
        self.make_default = QCheckBox(f"Always use this app for {mime}")
        self.body.addWidget(self.make_default)
        cmd = pill_button("Custom command…", "text")
        cmd.clicked.connect(lambda: (self.accept(), command_cb(files)))
        self.ok = self.footer("Open", left=[cmd])
        self.ok.clicked.disconnect()
        self.ok.clicked.connect(lambda: self.grid.currentItem() and self._chosen(self.grid.currentItem()))
        self.grid.currentItemChanged.connect(lambda *_: self._sync_ok())
        if self.grid.count():
            self.grid.setCurrentRow(0)
        self._sync_ok()
        self._initial_focus = self.search
        # size to content: two apps must not float in a 580px void (D16)
        rows = max(1, -(-self.grid.count() // 5))
        self.resize(740, max(380, min(580, 250 + rows * 112)))

    def _sync_ok(self):
        it = self.grid.currentItem()
        self.ok.setEnabled(it is not None and not it.isHidden())

    def _filter(self, text: str):
        words = text.lower().split()
        first, visible = None, 0
        for i in range(self.grid.count()):
            it = self.grid.item(i)
            a = it.data(Qt.ItemDataRole.UserRole)
            hay = f"{a.name} {a.generic} {a.keywords} {a.exec}".lower()
            hide = not all(w in hay for w in words)
            it.setHidden(hide)
            if not hide:
                visible += 1
                if first is None:
                    first = it
        if first is not None and words:
            self.grid.setCurrentItem(first)
        if visible == 0:
            self.empty.setText(f"No apps match “{text.strip()}”.")
        self.stack.setCurrentWidget(self.grid if visible else self.empty)
        self._sync_ok()

    def _chosen(self, it):
        from dasma.core import openwith
        a = it.data(Qt.ItemDataRole.UserRole)
        if self.make_default.isChecked():
            openwith.set_default(self.mime, a)
        self.accept()
        self.launch_cb(a, self.files)

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.grid.currentItem() \
                and not self.grid.currentItem().isHidden():
            self._chosen(self.grid.currentItem())
            e.accept()
            return
        if e.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up) and self.search.hasFocus():
            self.grid.setFocus(Qt.FocusReason.OtherFocusReason)
            e.accept()
            return
        super().keyPressEvent(e)
