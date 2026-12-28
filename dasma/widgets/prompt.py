"""The one Material prompt: confirm / choice / text input / pick-from-list / info.

Contains: PromptDialog (frameless rounded card, icon chip + Fredoka title +
close circle, pill buttons on one right-aligned line) and the ask_* helpers
every call site uses instead of the stock Qt message/input boxes.  Also header_widget()
/ pill_button() / dialog_qss() so the bigger dialogs in ui/dialogs.py share the
exact same header and buttons.

Keyboard contract: Esc (and the close circle) always cancels.  Enter activates
the default button — the affirmative one, EXCEPT for destructive confirms where
the default is Cancel, so Enter can never delete/reset/discard by accident.
Focus starts on the default button (or the field/list for input prompts).

Send this file for: how any small question the app asks looks and behaves.
"""
from __future__ import annotations

import os
import tempfile
from collections.abc import Callable, Sequence

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QPainter, QPainterPath
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QVBoxLayout, QWidget,
)

from dasma.style.icons import mat, mat_icon
from dasma.style.theme import R, body_font, display_font, mix, solid, split_ext
from dasma.widgets.m3 import m3_qss

PAD = 22            # card padding, same on every side (buttons get PAD-2 bottom)
BTN_H = 40


def _check_png() -> str:
    path = os.path.join(tempfile.gettempdir(), f"dasma-check-{solid('on_accent').name().lstrip('#')}.png")
    if not os.path.exists(path):
        try:
            mat("check", solid("on_accent"), 14).save(path)
        except Exception:  # noqa: BLE001 - a missing tick image must not break the prompt
            return ""
    return path.replace("\\", "/")


def dialog_qss() -> str:
    """m3 control styling, but the card itself is painted round by PromptDialog."""
    return m3_qss() + "\nQDialog { background: transparent; }\n"


def pill_button(text: str, kind: str = "tonal") -> QPushButton:
    """kind: primary (accent fill) · danger (error fill) · danger_text (quiet,
    error-coloured) · tonal (secondary container) · text (quiet)."""
    c = {k: solid(k).name() for k in (
        "accent", "on_accent", "error", "on_error", "secondary_container",
        "on_secondary_container", "fg", "btn", "btn_hover", "fg_dim", "panel")}
    fills = {
        "primary": (c["accent"], c["on_accent"], mix(solid("accent"), solid("fg"), 0.14).name()),
        "danger": (c["error"], c["on_error"], mix(solid("error"), solid("fg"), 0.14).name()),
        "tonal": (c["secondary_container"], c["on_secondary_container"],
                  mix(solid("secondary_container"), solid("fg"), 0.10).name()),
        "text": ("transparent", c["fg"], c["btn"]),
        "danger_text": ("transparent", c["error"],
                        mix(solid("error_container"), solid("error"), 0.18).name()),
    }
    bg, fg, hover = fills.get(kind, fills["tonal"])
    b = QPushButton(text)
    b.setFont(body_font(13, 500))
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setAutoDefault(False)
    b.setMinimumHeight(BTN_H)
    b.setStyleSheet(
        f"QPushButton {{ background:{bg}; color:{fg}; border:2px solid transparent;"
        f" border-radius:{BTN_H // 2}px; padding:0 18px;"
        f" min-height:{BTN_H - 4}px; max-height:{BTN_H - 4}px; }}"
        f"QPushButton:hover {{ background:{hover}; }}"
        f"QPushButton:focus {{ border:2px solid {c['accent']}; }}"
        f"QPushButton:disabled {{ background:{c['panel']};"
        f" color:{mix(solid('fg_dim'), solid('frame'), 0.4).name()}; }}")
    return b


def icon_chip(icon: str, danger: bool = False, size: int = 42) -> QLabel:
    """Round tonal chip with a Material glyph — the dialog's one visual anchor."""
    lab = QLabel()
    lab.setFixedSize(size, size)
    lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
    bg = solid("error_container" if danger else "container")
    fg = solid("on_error_container" if danger else "on_container")
    lab.setPixmap(mat(icon, fg, 22))
    lab.setStyleSheet(f"background:{bg.name()}; border-radius:{size // 2}px;")
    return lab


def header_widget(icon: str, title: str, sub: str = "", danger: bool = False,
                  close_cb: Callable | None = None) -> QWidget:
    """Icon chip + title (+ quiet subtitle) + optional close circle, one line."""
    box = QWidget()
    box.setStyleSheet("background:transparent;")
    h = QHBoxLayout(box)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(12)
    h.addWidget(icon_chip(icon, danger), 0, Qt.AlignmentFlag.AlignVCenter)
    col = QVBoxLayout()
    col.setSpacing(1)
    t = QLabel(title)
    t.setFont(display_font(19, 600))
    t.setStyleSheet(f"color:{solid('fg').name()}; background:transparent;")
    t.setWordWrap(True)
    col.addWidget(t)
    if sub:
        s = QLabel(sub)
        s.setFont(body_font(12, 400))
        s.setStyleSheet(f"color:{solid('fg_dim').name()}; background:transparent;")
        s.setWordWrap(True)
        col.addWidget(s)
    h.addLayout(col, 1)
    if close_cb is not None:
        x = QPushButton()
        x.setFixedSize(34, 34)
        x.setCursor(Qt.CursorShape.PointingHandCursor)
        x.setAutoDefault(False)
        x.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        x.setIcon(mat_icon("close", solid("fg_dim"), 16))
        x.setStyleSheet(
            f"QPushButton {{ background:transparent; border:none; border-radius:17px; }}"
            f"QPushButton:hover {{ background:{solid('btn_hover').name()}; }}")
        x.clicked.connect(close_cb)
        h.addWidget(x, 0, Qt.AlignmentFlag.AlignTop)
    return box


class PromptDialog(QDialog):
    """Frameless rounded Material card, modal, centred on the parent window.

    Build through confirm_dialog()/choice_dialog()/text_dialog()/item_dialog()/
    info_dialog(); read `.value` after exec().  The ask_* helpers do that and
    deleteLater() so no prompt is ever retained.
    """

    def __init__(self, parent, icon: str, title: str, sub: str = "", danger: bool = False):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet(dialog_qss())
        self.value = None
        self.buttons: dict[str, QPushButton] = {}
        self._default: QPushButton | None = None
        self._focus: QWidget | None = None
        self._centred = False
        self._drag: QPoint | None = None
        v = QVBoxLayout(self)
        v.setContentsMargins(PAD, PAD - 2, PAD, PAD - 4)
        v.setSpacing(14)
        v.addWidget(header_widget(icon, title, sub, danger, close_cb=self.reject))
        self.body = QVBoxLayout()
        self.body.setSpacing(10)
        v.addLayout(self.body)
        self.foot = QHBoxLayout()
        self.foot.setSpacing(8)
        v.addLayout(self.foot)
        self.setMinimumWidth(380)
        self.setMaximumWidth(540)

    # ── construction helpers ──────────────────────────────────────────────
    def add_body_text(self, text: str) -> QLabel:
        lab = QLabel(text)
        lab.setFont(body_font(13, 400))
        lab.setWordWrap(True)
        lab.setStyleSheet(f"color:{solid('fg_dim').name()}; background:transparent;")
        self.body.addWidget(lab)
        return lab

    def add_button(self, key: str, text: str, kind: str, value, default: bool = False) -> QPushButton:
        b = pill_button(text, kind)
        b.clicked.connect(lambda _=False, v=value: self._finish(v))
        self.buttons[key] = b
        self.foot.addWidget(b)
        if default:
            self._default = b
        return b

    def set_default(self, b: QPushButton) -> None:
        self._default = b

    def _finish(self, value) -> None:
        self.value = value
        if value is None or value is False:
            self.reject()
        else:
            self.accept()

    # ── behaviour ─────────────────────────────────────────────────────────
    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        if self._default is not None:
            self._default.setDefault(True)
        (self._focus or self._default or self).setFocus(Qt.FocusReason.OtherFocusReason)
        if not self._centred:
            self._centred = True
            self.adjustSize()
            centre_on_parent(self)

    def keyPressEvent(self, e):  # noqa: N802
        # Enter on a focused button presses THAT button (Qt would press the
        # default instead, so tabbing to the danger button + Enter cancelled).
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            fw = self.focusWidget()
            if isinstance(fw, QPushButton) and fw is not self._default:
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

    def mousePressEvent(self, e):  # noqa: N802 - drag the frameless card by its empty areas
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


def centre_on_parent(dlg: QDialog) -> None:
    parent = dlg.parentWidget()
    win = parent.window() if parent is not None else None
    if win is not None and win.isVisible():
        geo = win.frameGeometry()
        dlg.move(geo.center() - dlg.rect().center())
    screen = dlg.screen()
    if screen is not None:                       # never half off-screen
        avail = screen.availableGeometry()
        x = min(max(dlg.x(), avail.left()), max(avail.left(), avail.right() - dlg.width() + 1))
        y = min(max(dlg.y(), avail.top()), max(avail.top(), avail.bottom() - dlg.height() + 1))
        dlg.move(x, y)


def _run(dlg: PromptDialog):
    dlg.exec()
    value = dlg.value
    dlg.deleteLater()
    return value


# ── confirm ────────────────────────────────────────────────────────────────
def confirm_dialog(parent, title: str, body: str, ok: str = "OK", cancel: str = "Cancel",
                   danger: bool = False, icon: str | None = None,
                   default_ok: bool | None = None) -> PromptDialog:
    """Yes/no question.  Destructive confirms default to Cancel (Enter-safe)."""
    if default_ok is None:
        default_ok = not danger
    dlg = PromptDialog(parent, icon or ("delete_forever" if danger else "info"), title, danger=danger)
    if body:
        dlg.add_body_text(body)
    dlg.foot.addStretch(1)
    dlg.add_button("cancel", cancel, "text", False, default=not default_ok)
    dlg.add_button("ok", ok, "danger" if danger else "primary", True, default=default_ok)
    return dlg


def ask_confirm(parent, title: str, body: str, ok: str = "OK", cancel: str = "Cancel",
                danger: bool = False, icon: str | None = None,
                default_ok: bool | None = None) -> bool:
    return bool(_run(confirm_dialog(parent, title, body, ok, cancel, danger, icon, default_ok)))


# ── choice ─────────────────────────────────────────────────────────────────
def choice_dialog(parent, title: str, body: str,
                  choices: Sequence[tuple[str, str, str]], cancel: str = "Cancel",
                  icon: str = "info", default: str | None = None,
                  apply_all_label: str | None = None) -> PromptDialog:
    """Several named answers.  `choices` is (key, label, kind) left→right;
    Cancel sits left of them.  `.value` is the key, None when cancelled.
    With apply_all_label, `.apply_all` is a checkbox whose state is in
    `.apply_all_checked` after exec()."""
    dlg = PromptDialog(parent, icon, title)
    if body:
        dlg.add_body_text(body)
    dlg.apply_all = None
    dlg.apply_all_checked = False
    if apply_all_label:
        chk = _checkbox(apply_all_label)
        dlg.body.addWidget(chk)
        dlg.apply_all = chk
        chk.toggled.connect(lambda on: setattr(dlg, "apply_all_checked", on))
    dlg.foot.addStretch(1)
    dlg.add_button("cancel", cancel, "text", None)
    # hierarchy (D14): exactly one primary — the default choice when no
    # kind says so; unknown kinds are tonal, never disabled-looking grey
    kinds = {k: (kind if kind in ("primary", "danger", "danger_text", "tonal", "text")
                 else "tonal") for k, _l, kind in choices}
    if choices and "primary" not in kinds.values() and "danger" not in kinds.values():
        kinds[default or choices[-1][0]] = "primary"
    for key, label, _kind in choices:
        dlg.add_button(key, label, kinds[key], key, default=(key == default))
    if dlg._default is None and choices:         # default: the primary choice, else the last
        prim = [k for k, _l, kind in choices if kind == "primary"]
        dlg.set_default(dlg.buttons[prim[0] if prim else choices[-1][0]])
    return dlg


def ask_choice(parent, title: str, body: str, choices: Sequence[tuple[str, str, str]],
               cancel: str = "Cancel", icon: str = "info", default: str | None = None,
               apply_all_label: str | None = None) -> tuple[str | None, bool]:
    dlg = choice_dialog(parent, title, body, choices, cancel, icon, default, apply_all_label)
    return _run(dlg), dlg.apply_all_checked


def _checkbox(text: str) -> QCheckBox:
    chk = QCheckBox(text)
    chk.setFont(body_font(13, 400))
    png = _check_png()
    img = f"image:url({png});" if png else ""
    r = max(4, round(R(6)))
    chk.setStyleSheet(
        f"QCheckBox {{ color:{solid('fg').name()}; spacing:9px; background:transparent; }}"
        f"QCheckBox::indicator {{ width:20px; height:20px; border-radius:{r}px;"
        f" border:2px solid {solid('fg_dim').name()}; background:transparent; }}"
        f"QCheckBox::indicator:checked {{ background:{solid('accent').name()};"
        f" border-color:{solid('accent').name()}; {img} }}")
    return chk


# ── text input ─────────────────────────────────────────────────────────────
def text_dialog(parent, title: str, label: str, text: str = "", ok: str = "OK",
                cancel: str = "Cancel", icon: str = "rename",
                validator: Callable[[str], str | None] | None = None,
                placeholder: str = "", select_stem: bool = False,
                password: bool = False) -> PromptDialog:
    """One-line input with inline validation: a bad value shows the error under
    the field and keeps the prompt open instead of failing silently later."""
    dlg = PromptDialog(parent, icon, title)
    if label:
        lab = QLabel(label)
        lab.setFont(body_font(12, 500))
        lab.setStyleSheet(f"color:{solid('fg_dim').name()}; background:transparent;")
        lab.setWordWrap(True)
        dlg.body.addWidget(lab)
    field = QLineEdit(text)
    field.setFont(body_font(14, 400))
    field.setPlaceholderText(placeholder)
    if password:
        field.setEchoMode(QLineEdit.EchoMode.Password)
    err = QLabel("")
    err.setFont(body_font(12, 500))
    err.setWordWrap(True)
    err.setStyleSheet(f"color:{solid('error').name()}; background:transparent;")
    err.hide()
    dlg.field, dlg.error_label = field, err

    def field_qss(bad: bool) -> str:
        border = solid("error").name() if bad else "transparent"
        focus = solid("error").name() if bad else solid("accent").name()
        return (f"QLineEdit {{ background:{solid('frame').name()}; color:{solid('fg').name()};"
                f" border:2px solid {border}; border-radius:{round(R(16))}px; padding:0 16px;"
                f" min-height:44px; selection-background-color:{solid('accent').name()};"
                f" selection-color:{solid('on_accent').name()}; }}"
                f"QLineEdit:focus {{ border:2px solid {focus}; }}")

    field.setStyleSheet(field_qss(False))

    def validate(show: bool = True) -> bool:
        msg = validator(field.text()) if validator else None
        if msg and show:
            err.setText(msg)
            err.show()
            field.setStyleSheet(field_qss(True))
        elif not msg:
            err.hide()
            field.setStyleSheet(field_qss(False))
        return msg is None

    def submit():
        if validate():
            dlg.value = field.text()
            dlg.accept()
        else:
            field.setFocus(Qt.FocusReason.OtherFocusReason)

    field.textChanged.connect(lambda _t: validate(show=err.isVisible()))
    dlg.body.addWidget(field)
    dlg.body.addWidget(err)
    dlg.foot.addStretch(1)
    dlg.add_button("cancel", cancel, "text", None)
    ok_btn = pill_button(ok, "primary")
    ok_btn.clicked.connect(submit)
    dlg.buttons["ok"] = ok_btn
    dlg.foot.addWidget(ok_btn)
    dlg.set_default(ok_btn)
    dlg._focus = field
    if select_stem and text:
        stem, _ext = split_ext(text)
        field.setSelection(0, len(stem))
    elif text:
        field.selectAll()
    return dlg


def ask_text(parent, title: str, label: str, text: str = "", ok: str = "OK",
             cancel: str = "Cancel", icon: str = "rename",
             validator: Callable[[str], str | None] | None = None,
             placeholder: str = "", select_stem: bool = False,
             password: bool = False) -> str | None:
    return _run(text_dialog(parent, title, label, text, ok, cancel, icon,
                            validator, placeholder, select_stem, password))


# ── pick from a list ───────────────────────────────────────────────────────
def item_dialog(parent, title: str, label: str, items: Sequence[str], ok: str = "OK",
                cancel: str = "Cancel", icon: str = "info",
                current: str | None = None) -> PromptDialog:
    """Pick one of a few named options: compact rows, arrows + Enter, double-click."""
    dlg = PromptDialog(parent, icon, title)
    if label:
        dlg.add_body_text(label)
    lst = QListWidget()
    lst.setFont(body_font(13, 400))
    lst.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    lst.setTextElideMode(Qt.TextElideMode.ElideRight)
    for it in items:
        QListWidgetItem(it, lst)
    lst.setCurrentRow(list(items).index(current) if current in items else 0)
    lst.setFixedHeight(min(44 * max(1, len(items)) + 12, 44 * 6 + 12))
    lst.setStyleSheet(
        f"QListWidget {{ background:{solid('frame').name()}; color:{solid('fg').name()};"
        f" border:none; border-radius:{round(R(20))}px; padding:6px; outline:0; }}"
        f"QListWidget::item {{ padding:10px 14px; border-radius:{round(R(14))}px; margin:1px 0; }}"
        f"QListWidget::item:hover {{ background:{solid('btn_hover').name()}; }}"
        f"QListWidget::item:selected {{ background:{solid('container').name()};"
        f" color:{solid('on_container').name()}; }}")
    dlg.list = lst

    def submit(item=None):
        it = item or lst.currentItem()
        if it is not None:
            dlg.value = it.text()
            dlg.accept()

    lst.itemActivated.connect(submit)
    lst.itemDoubleClicked.connect(submit)
    dlg.body.addWidget(lst)
    dlg.foot.addStretch(1)
    dlg.add_button("cancel", cancel, "text", None)
    ok_btn = pill_button(ok, "primary")
    ok_btn.clicked.connect(lambda: submit())
    dlg.buttons["ok"] = ok_btn
    dlg.foot.addWidget(ok_btn)
    dlg.set_default(ok_btn)
    dlg._focus = lst
    dlg.setMinimumWidth(440)
    return dlg


def ask_item(parent, title: str, label: str, items: Sequence[str], ok: str = "OK",
             cancel: str = "Cancel", icon: str = "info",
             current: str | None = None) -> str | None:
    return _run(item_dialog(parent, title, label, items, ok, cancel, icon, current))


# ── info / error ───────────────────────────────────────────────────────────
def info_dialog(parent, title: str, body: str = "", ok: str = "Done", icon: str = "info",
                rows: Sequence[tuple[str, str]] | None = None, danger: bool = False) -> PromptDialog:
    """Read-only facts: a short body and/or label/value rows on one rhythm."""
    dlg = PromptDialog(parent, icon, title, danger=danger)
    if body:
        dlg.add_body_text(body)
    if rows:
        card = QFrame()
        card.setObjectName("inforows")
        card.setStyleSheet(f"QFrame#inforows {{ background:{solid('frame').name()};"
                           f" border-radius:{round(R(20))}px; }} QLabel {{ background:transparent; }}")
        grid = QVBoxLayout(card)
        grid.setContentsMargins(6, 6, 6, 6)
        grid.setSpacing(0)
        for i, (k, v) in enumerate(rows):
            row = QHBoxLayout()
            row.setContentsMargins(16, 9, 16, 9)
            row.setSpacing(16)
            kl = QLabel(k)
            kl.setFont(body_font(12, 500))
            kl.setStyleSheet(f"color:{solid('fg_dim').name()}; background:transparent;")
            kl.setFixedWidth(110)
            vl = QLabel(v)
            vl.setFont(body_font(13, 400))
            vl.setWordWrap(True)
            vl.setStyleSheet(f"color:{solid('fg').name()}; background:transparent;")
            row.addWidget(kl)
            row.addWidget(vl, 1)
            holder = QWidget()
            holder.setStyleSheet("background:transparent;")
            holder.setLayout(row)
            grid.addWidget(holder)
        dlg.body.addWidget(card)
        dlg.setMinimumWidth(460)
    dlg.foot.addStretch(1)
    dlg.add_button("ok", ok, "primary", True, default=True)
    return dlg


def show_info(parent, title: str, body: str = "", ok: str = "Done", icon: str = "info",
              rows: Sequence[tuple[str, str]] | None = None) -> None:
    _run(info_dialog(parent, title, body, ok, icon, rows))


def show_error(parent, title: str, body: str) -> None:
    _run(info_dialog(parent, title, body, ok="OK", icon="info", danger=True))
