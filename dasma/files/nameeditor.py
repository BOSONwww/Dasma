"""The in-place name editor of the icon view: the SAME text as under the icon, only editable.

Contains: NameEditor - a frameless, transparent, centred, wrapping text box that sits exactly where the name is drawn
(same font, same colour, same width, so the words do not move when you start renaming; its background is the colour
of the selected tile, so a long name that needs more lines than the tile has grows downwards and stays readable); Enter keeps the new name,
Escape drops it, clicking away keeps it.  It is a child of the list - no separate window, no pop-up, no extra frame.

Validation (4.5): an unusable name (empty, “/”, “.”/“..”, over 255 bytes, or —
when set_context() was given the folder — a name already taken there) never
commits silently: Enter shows a small error pill under the editor and keeps
editing, fixing the text clears it live, Esc always cancels, and clicking
away with an invalid name reverts instead of getting stuck.
Send this file for: how renaming looks / behaves in the icon view.
"""
from __future__ import annotations

import os

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QTextOption
from PyQt6.QtWidgets import QFrame, QLabel, QTextEdit

from dasma.style.theme import body_font, solid, split_ext


def validate_name(name: str, folder: str | None = None, original: str = "") -> str | None:
    """Why `name` cannot be used, in plain words — or None when it is fine.
    The already-exists check only runs when `folder` is known; a pure
    case-change of `original` is allowed."""
    name = name.strip()
    if not name:
        return "A name cannot be empty."
    if "/" in name or "\0" in name:
        return "Names cannot contain “/”."
    if name in (".", ".."):
        return "That name is reserved."
    if len(name.encode("utf-8", "surrogateescape")) > 255:
        return "That name is too long."
    if folder and name != original and os.path.lexists(os.path.join(folder, name)):
        try:
            same = bool(original) and os.path.samefile(os.path.join(folder, name),
                                                       os.path.join(folder, original))
        except OSError:
            same = False
        if not same:
            return f"“{name}” already exists here."
    return None


class NameEditor(QTextEdit):
    committed = pyqtSignal()
    cancelled = pyqtSignal()
    resized = pyqtSignal()                       # its height changed (the name needs more / fewer lines)

    def __init__(self, parent, font: QFont, fg: QColor, sel_bg: QColor, sel_fg: QColor, bg: QColor, max_height: int = 0):
        super().__init__(parent)
        self._max_h = max_height                 # 0 = grow without limit; else longer names scroll inside
        self._folder: str | None = None
        self._original = ""
        self._validator = None                   # optional extra check: fn(name) -> error | None
        self._done = False                       # committed/cancelled fire once, never twice
        self._attempted = False                  # Enter was pressed with a bad name: validate live now
        self._err: QLabel | None = None
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAcceptRichText(False)
        self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setTabChangesFocus(True)
        self.setFont(font)
        doc = self.document()
        doc.setDocumentMargin(0)
        opt = doc.defaultTextOption()
        opt.setAlignment(Qt.AlignmentFlag.AlignHCenter)          # like the name under the icon
        doc.setDefaultTextOption(opt)
        self.setStyleSheet(
            f"QTextEdit {{ background: {bg.name()}; border: none; border-radius: 10px; padding: 0; color: {fg.name()};"
            f" selection-background-color: {sel_bg.name()}; selection-color: {sel_fg.name()}; }}")
        self._slot = (0, 0, 0)                                   # x, y, width the tile gives the name
        self.textChanged.connect(self.fit)
        self.textChanged.connect(self._live_validate)

    # ── context / validation ──────────────────────────────────────────────
    def set_context(self, folder: str | None, original: str = "") -> None:
        """Tell the editor where the item lives, so an already-taken name is
        flagged inline.  Without it, clashes keep the caller's own flow
        (the icon view opens the Replace / Keep both window)."""
        self._folder, self._original = folder, original

    def set_validator(self, fn) -> None:
        self._validator = fn

    def error(self) -> str | None:
        msg = validate_name(self.name(), self._folder, self._original)
        if msg is None and self._validator is not None:
            msg = self._validator(self.name())
        return msg

    def _live_validate(self) -> None:
        if self._done:
            return
        msg = self.error()
        # Flag a forbidden character the moment it is typed; softer problems
        # (empty, taken) wait for an Enter attempt so deleting text to retype
        # does not flash errors.
        if msg and (self._attempted or "/" in self.name()):
            self._show_error(msg)
        elif not msg:
            self._hide_error()

    def _show_error(self, msg: str) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        if self._err is None:
            err = QLabel(parent)
            err.setFont(body_font(12, 500))
            err.setAlignment(Qt.AlignmentFlag.AlignCenter)
            err.setStyleSheet(
                f"background:{solid('error_container').name()};"
                f" color:{solid('on_error_container').name()};"
                f" border-radius:13px; padding:5px 14px;")
            err.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self._err = err
            self.destroyed.connect(lambda *_: err.deleteLater())
        self._err.setText(msg)
        self._err.adjustSize()
        x = self.x() + (self.width() - self._err.width()) // 2
        x = max(4, min(x, max(4, parent.width() - self._err.width() - 4)))
        y = self.y() + self.height() + 6
        if y + self._err.height() > parent.height():             # no room below: sit above the name
            y = max(4, self.y() - self._err.height() - 6)
        self._err.move(x, y)
        self._err.show()
        self._err.raise_()

    def _hide_error(self) -> None:
        if self._err is not None:
            self._err.hide()

    # ── name / geometry (unchanged contract) ──────────────────────────────
    def set_name(self, name: str) -> None:
        """Show `name` with only the part before the extension selected (what you normally want to change)."""
        self._done = False
        self._attempted = False
        self._original = self._original or name
        self._hide_error()
        self.setPlainText(name)
        stem, _ext = split_ext(name)
        c = self.textCursor()
        c.setPosition(0)
        c.setPosition(len(stem), c.MoveMode.KeepAnchor)
        self.setTextCursor(c)

    def name(self) -> str:
        return self.toPlainText().replace("\n", "").replace("\r", "").strip()

    def place(self, x: int, y: int, width: int) -> None:
        self._slot = (x, y, width)
        self.setGeometry(x, y, width, self.height())
        self.fit()

    def fit(self) -> None:
        """Grow / shrink so every line of the name is visible (a long name wraps onto more lines while typing)."""
        x, y, w = self._slot
        if w <= 0:
            return
        self.document().setTextWidth(w)
        h = max(self.fontMetrics().lineSpacing(), int(self.document().size().height() + 0.999)) + 1
        if self._max_h and h > self._max_h:                       # a very long name: stop growing, scroll instead
            h = self._max_h
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        else:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        changed = h != self.height()
        self.setGeometry(x, y, w, h)
        if changed:
            self.resized.emit()
        if self._err is not None and self._err.isVisible():
            self._show_error(self._err.text())                   # follow the editor as it grows

    # ── finishing ─────────────────────────────────────────────────────────
    def _finish(self, commit: bool) -> None:
        if self._done:
            return
        self._done = True
        self._hide_error()
        (self.committed if commit else self.cancelled).emit()

    def keyPressEvent(self, e) -> None:
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            e.accept()
            msg = self.error()
            if msg:                                              # stay editing, say why, keep focus
                self._attempted = True
                self._show_error(msg)
                return
            self._finish(True)
            return
        if e.key() == Qt.Key.Key_Escape:
            e.accept()
            self._finish(False)
            return
        super().keyPressEvent(e)

    def focusOutEvent(self, e) -> None:
        super().focusOutEvent(e)
        if not self._done and self.error():
            self._finish(False)                                  # click away with a bad name: revert, never stuck
        else:
            self._hide_error()

    def hideEvent(self, e) -> None:
        self._hide_error()
        super().hideEvent(e)

    def insertFromMimeData(self, source) -> None:
        """A pasted name is one line."""
        self.textCursor().insertText(source.text().replace("\r", "").replace("\n", " "))
