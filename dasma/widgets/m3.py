"""Material-You building blocks for the newer dialogs and the tab strip.

Contains: m3_qss() / style() (rounded, tonal dialog look from the live theme colours), pill() (filled / tonal /
text buttons), button_row(), ask_text() / ask_item() (styled input dialogs).  The tab strip is widgets/tabstrip.py.
Send this file for: how dialogs and tabs look.
"""
from __future__ import annotations

import os
import tempfile

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QWidget,
)

from dasma.style.icons import mat, mat_icon
from dasma.style.theme import col, mix, theme, ui_font


def _r(n: float) -> int:
    return max(0, round(n * theme.d["radius"]))


def _check_png() -> str:
    """A small check-mark image in the “on accent” colour (used inside checked boxes)."""
    path = os.path.join(tempfile.gettempdir(), f"dasma-check-{theme.c['on_accent'].lstrip('#')}.png")
    if not os.path.exists(path):
        try:
            mat("check", col("on_accent"), 14).save(path)
        except Exception:
            return ""
    return path.replace("\\", "/")


def m3_qss() -> str:
    c = theme.c
    chk = _check_png()
    chk_css = f"image:url({chk});" if chk else ""
    r = _r
    return f"""
    QDialog {{ background:{c['frame']}; }}
    QLabel {{ color:{c['fg']}; background:transparent; font-size:{ui_font(13).pixelSize()}px; }}
    QLabel#m3title {{ font-family:Fredoka, Outfit, sans-serif; font-size:26px; font-weight:600; }}
    QLabel#m3sub {{ color:{c['fg_dim']}; font-size:{ui_font(12).pixelSize()}px; }}
    QLineEdit, QSpinBox, QComboBox {{ background:{c['btn']}; color:{c['fg']}; border:1px solid transparent;
        border-radius:{r(16)}px; padding:0 16px; min-height:40px; selection-background-color:{c['accent']};
        selection-color:{c['on_accent']}; }}
    QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{ border:1px solid {c['accent']}; }}
    QSpinBox::up-button, QSpinBox::down-button {{ width:0; }}
    QComboBox::drop-down {{ border:none; width:22px; }}
    QComboBox QAbstractItemView {{ background:{c['popup']}; color:{c['popup_fg']}; border:none; outline:0;
        padding:6px; border-radius:{r(20)}px; selection-background-color:{c['accent']};
        selection-color:{c['on_accent']}; }}
    QListWidget {{ background:{c['panel']}; color:{c['fg']}; border:none; border-radius:{r(20)}px; padding:6px;
        outline:0; }}
    QListWidget::item {{ padding:8px 14px; border-radius:{r(14)}px; margin:1px 0; }}
    QListWidget::item:hover {{ background:{c['btn_hover']}; }}
    QListWidget::item:selected {{ background:{c['container']}; color:{c['on_container']}; }}
    QCheckBox {{ color:{c['fg']}; spacing:8px; }}
    QCheckBox::indicator {{ width:20px; height:20px; border-radius:{r(6)}px; border:1px solid {c['fg_dim']};
        background:transparent; }}
    QCheckBox::indicator:checked {{ background:{c['accent']}; border-color:{c['accent']}; {chk_css} }}
    QCheckBox::indicator:disabled {{ border-color:{c['btn_hover']}; }}
    QPushButton {{ background:{c['btn']}; color:{c['fg']}; border:none; border-radius:{r(20)}px;
        padding:0 22px; min-height:40px; font-size:{ui_font(13).pixelSize()}px; }}
    QPushButton:hover {{ background:{c['btn_hover']}; }}
    QPushButton:pressed {{ background:{c['accent']}; color:{c['on_accent']}; }}
    QPushButton:disabled {{ background:{c['panel']}; color:{c['fg_dim']}; }}
    QPushButton#m3primary {{ background:{c['accent']}; color:{c['on_accent']}; font-weight:500;
        border:none; border-radius:{r(20)}px; }}
    QPushButton#m3primary:hover {{ background:{mix(col('accent'), col('fg'), 0.15).name()}; }}
    QPushButton#m3primary:disabled {{ background:{c['btn']}; color:{c['fg_dim']}; }}
    QPushButton#m3text {{ background:transparent; color:{c['fg']}; padding:0 12px; }}
    QPushButton#m3text:hover {{ background:{c['btn']}; }}
    QScrollBar:vertical {{ background:transparent; width:8px; margin:3px 1px; }}
    QScrollBar::handle:vertical {{ background:{c['btn_hover']}; border-radius:3px; min-height:28px; }}
    QScrollBar::handle:vertical:hover {{ background:{c['accent']}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height:0; }}
    """


def style(w: QWidget):
    """Give a dialog / message box the Material-You look of the current theme."""
    w.setStyleSheet(m3_qss())
    if isinstance(w, QDialog):
        w.setSizeGripEnabled(False)


def pill(text: str, kind: str = "tonal", icon: str | None = None) -> QPushButton:
    """kind: "filled" (main action) · "tonal" (default) · "text" (quiet)."""
    b = QPushButton(text)
    if kind == "filled":
        b.setObjectName("m3primary")
    elif kind == "text":
        b.setObjectName("m3text")
    if icon:
        b.setIcon(mat_icon(icon, col("on_accent") if kind == "filled" else col("fg"), 18))
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setAutoDefault(False)
    return b


def button_row(dlg: QDialog, ok_text: str = "OK", cancel_text: str = "Cancel", extra: list | None = None):
    """Right-aligned [extra…]  Cancel  OK row.  Returns (layout, ok_button)."""
    row = QHBoxLayout()
    row.setSpacing(8)
    for b in extra or []:
        row.addWidget(b)
    row.addStretch(1)
    cancel = pill(cancel_text, "text")
    cancel.clicked.connect(dlg.reject)
    ok = pill(ok_text, "filled")
    ok.setDefault(True)
    ok.clicked.connect(dlg.accept)
    row.addWidget(cancel)
    row.addWidget(ok)
    return row, ok


def title_label(text: str, sub: str = "") -> QWidget:
    box = QWidget()
    from PyQt6.QtWidgets import QVBoxLayout
    v = QVBoxLayout(box)
    v.setContentsMargins(2, 0, 2, 6)
    v.setSpacing(2)
    t = QLabel(text)
    t.setObjectName("m3title")
    t.setWordWrap(True)
    v.addWidget(t)
    if sub:
        s = QLabel(sub)
        s.setObjectName("m3sub")
        s.setWordWrap(True)
        v.addWidget(s)
    return box

