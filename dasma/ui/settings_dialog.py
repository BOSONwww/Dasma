"""Settings window — Material 3 Expressive, Flux's settings model.

A scalable sidebar picks the main area (General, Appearance, Views, …),
top pill tabs pick the section inside that area, and a search box jumps
straight to any option and flashes it.  Every control applies immediately
(or on the next launch / tab / Quick Look where that is the honest
behaviour, and the row says so) and is stored in QSettings.  There are no
decorative options: each one is wired to a real key the app reads or a
real window method.  Legacy custom-theme machinery is gone — the five
Expressive presets are picked from preview cards.

Contains: SettingsDialog (same public interface as before: constructor
takes the FileManager, sync() refreshes every control), apply_saved_design
re-exported for start-up compatibility.  Painted controls live in
dasma/widgets/settings_widgets.py.
Send this file for: anything in the Settings window.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from PyQt6.QtCore import PYQT_VERSION_STR, QT_VERSION_STR, QEvent, QRectF, QTimer, QUrl, Qt
from PyQt6.QtGui import QColor, QDesktopServices, QPainter
from PyQt6.QtWidgets import (
    QColorDialog, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

import dasma
from dasma.core import fsclient, system
from dasma.core.contextmenus import CONTEXT_MENUS, entry_icon

# Every shortcut row its own glyph too (3.5.2: they all showed "keyboard")
SHORTCUT_ICONS = {
    "back": "back", "forward": "forward", "up": "up", "home": "home",
    "refresh": "refresh", "focus_path": "rename", "search": "search",
    "view_icons": "view_icons", "view_details": "view_details",
    "hidden": "eye", "groups": "sort", "split": "preview",
    "preview": "preview", "terminal": "terminal", "select_all": "select_all",
    "undo": "undo", "redo": "redo", "copy": "copy", "cut": "cut",
    "paste": "paste", "rename": "rename", "new_folder": "new_folder",
    "trash": "trash", "delete_perm": "delete_forever", "properties": "info",
    "new_tab": "tab", "close_tab": "close", "reopen_tab": "restore",
    "next_tab": "forward", "prev_tab": "back", "invert_sel": "invert",
    "select_pattern": "text_t", "content_search": "documents",
    "recent": "restore", "connect_server": "link", "mount_drive": "drive",
}
from dasma.core.shortcuts import SHORTCUTS, ShortcutButton
from dasma.files import fileicons
from dasma.files.delegates import ICON_BOX, ICON_MAX, ICON_MIN, ICON_STEP
from dasma.files.info import INFO_FIELDS
from dasma.style import expressive as ex
from dasma.style.designprefs import DESIGN_FIELDS, _FLOAT_DESIGN, apply_saved_design  # noqa: F401
from dasma.style.icons import mat, mat_icon
from dasma.style.theme import DESIGN_LIMITS, THEME_NAMES, body_font, code_font, display_font, line_height, mono_font, theme, ui_font, wrap_elide
from dasma.widgets.expressive_widgets import PillButton
from dasma.widgets.settings_widgets import (
    ChipToggle, ChoiceGroup, ExpressiveSlider, ExpressiveSwitch, FlowLayout, NavItem, PillTabs,
    InfoPill, SettingGroup, SettingRow, Stepper, ThemeCard,
)

if TYPE_CHECKING:
    from dasma.ui.window import FileManager

Switch = ExpressiveSwitch          # old name, kept for anything importing it


class _Tab:
    def __init__(self, label: str, icon: str):
        self.label, self.icon = label, icon
        self.page = QWidget()
        self.page.setObjectName("sPage")
        self.lay = QVBoxLayout(self.page)
        self.lay.setContentsMargins(2, 4, 12, 28)
        self.lay.setSpacing(22)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("sScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setWidget(self.page)
        self.groups: list[SettingGroup] = []

    def finish(self):
        self.lay.addStretch(1)


class _Area:
    def __init__(self, label: str, icon: str, desc: str, reset: Callable[[], None] | None):
        self.label, self.icon, self.desc, self.reset = label, icon, desc, reset
        self.tabs: list[_Tab] = []


class _CookieBadge(QWidget):
    """Settings glyph on a scalloped cookie — the M3E signature shape."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(48, 48)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ex.fill(p, ex.cookie_path(QRectF(2, 2, 44, 44), lobes=8, depth=0.07),
                QColor(theme.c["container"]))
        p.drawPixmap(13, 13, mat("settings", QColor(theme.c["on_container"]), 22))


class _CircleBackButton(QPushButton):
    """Settings back/done: a true painted circle (3.7.0 — the QSS
    border-radius version did not read as round on the user's machine:
    global dialog-button padding/radius fought it).  Painted, so the
    shape cannot be overridden by any stylesheet."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(44, 44)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet("QPushButton{background:transparent;border:none;padding:0;"
                           "min-width:44px;max-width:44px;min-height:44px;max-height:44px;}")
        self._hover = False
        self._down = False

    def enterEvent(self, e):
        self._hover = True; self.update(); super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False; self._down = False; self.update(); super().leaveEvent(e)

    def mousePressEvent(self, e):
        self._down = True; self.update(); super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._down = False; self.update(); super().mouseReleaseEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = theme.c
        if self._down:
            bg = QColor(c["primary_container"]).darker(108)
            fg = QColor(c["on_primary_container"])
        elif self._hover or self.hasFocus():
            bg, fg = QColor(c["primary_container"]), QColor(c["on_primary_container"])
        else:
            bg, fg = QColor(c["surface_container"]), QColor(c["fg"])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawEllipse(QRectF(0.5, 0.5, 43, 43))          # exact circle
        if self.hasFocus():
            p.setPen(QColor(c["accent"])); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(1.5, 1.5, 41, 41))
        pm = mat("back", fg, 20)
        p.drawPixmap(12, 12, pm)
        p.end()


class SettingsDialog(QDialog):
    def __init__(self, win: "FileManager"):
        super().__init__(win)
        self.win = win
        self.setObjectName("dasmaSettings")
        self.setWindowTitle("Settings — Dasma")
        self.setModal(False)
        self.setMinimumSize(640, 480)   # narrow/tiled windows must fit (D9)
        self.resize(1080, 720)
        self.areas: list[_Area] = []
        self._binds: list[tuple[Callable, Callable]] = []
        self._registry: list[dict] = []        # searchable targets
        self._area_i = 0
        self._tab_i: dict[int, int] = {}       # remembered tab per area (Flux)
        self.shortcut_buttons: dict[str, ShortcutButton] = {}
        self._shortcut_rows: list[SettingRow] = []
        self._theme_cards: dict[str, ThemeCard] = {}
        self._cur_area: _Area | None = None
        self._cur_tab: _Tab | None = None

        # ── Flux Settings layout (3.3.0, exactly his reference image):
        # Fredoka title + subtitle top-left, search pill + back circle
        # top-right, sidebar = one big rounded tonal panel with pill
        # selected row, top pill tabs, content in tonal cards.  Surfaces
        # follow window opacity so wallpaper shows through like Flux.
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)
        header = QHBoxLayout()
        header.setSpacing(14)
        header.addWidget(_CookieBadge(), 0, Qt.AlignmentFlag.AlignVCenter)
        htext = QVBoxLayout()
        htext.setSpacing(0)
        title = QLabel("Settings")
        title.setObjectName("sNavTitle")
        subtitle = QLabel("Changes save automatically.")
        subtitle.setObjectName("sSubtitle")
        htext.addWidget(title)
        htext.addWidget(subtitle)
        header.addLayout(htext)
        header.addStretch(1)
        self.search = QLineEdit()
        self.search.setObjectName("sSearch")
        self.search.setPlaceholderText("Search settings…")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(250)
        self.search.addAction(mat_icon("search", QColor(theme.c["fg_dim"]), 18),
                              QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self._on_search)
        self.search.installEventFilter(self)
        header.addWidget(self.search, 0, Qt.AlignmentFlag.AlignVCenter)
        back = _CircleBackButton()
        back.setObjectName("sBack")
        back.clicked.connect(self.accept)
        self._back_btn = back
        header.addWidget(back, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(16)
        # sidebar: one big rounded tonal panel, pill selected row
        side_frame = QFrame()
        side_frame.setObjectName("sSide")
        side_frame.setFixedWidth(248)
        self._side_frame = side_frame
        self._subtitle = subtitle
        side = QVBoxLayout(side_frame)
        side.setContentsMargins(10, 12, 10, 12)
        side.setSpacing(4)
        nav_scroll = QScrollArea()
        nav_scroll.setObjectName("sScroll")
        nav_scroll.setWidgetResizable(True)
        nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav_host = QWidget()
        nav_host.setObjectName("sPage")
        self._nav_lay = QVBoxLayout(nav_host)
        self._nav_lay.setContentsMargins(0, 0, 0, 0)
        self._nav_lay.setSpacing(4)
        nav_scroll.setWidget(nav_host)
        side.addWidget(nav_scroll, 1)
        body.addWidget(side_frame)

        # content: area header, pill tabs, tab pages
        content = QVBoxLayout()
        content.setSpacing(12)
        chead = QHBoxLayout()
        chead.setSpacing(12)
        ctext = QVBoxLayout()
        ctext.setSpacing(2)
        self.area_title = QLabel()
        self.area_title.setObjectName("sAreaTitle")
        self.area_desc = QLabel()
        self.area_desc.setObjectName("sAreaDesc")
        self.area_desc.setWordWrap(True)
        ctext.addWidget(self.area_title)
        ctext.addWidget(self.area_desc)
        chead.addLayout(ctext, 1)
        self.reset_btn = PillButton("Reset area", "refresh", "text", height=38)
        self.reset_btn.clicked.connect(self._reset_area)
        chead.addWidget(self.reset_btn, 0, Qt.AlignmentFlag.AlignTop)
        content.addLayout(chead)
        self.tabs = PillTabs()
        self.tabs.picked.connect(self._pick_tab)
        content.addWidget(self.tabs)
        self.stack = QStackedWidget()
        content.addWidget(self.stack, 1)
        body.addLayout(content, 1)
        root.addLayout(body, 1)

        # search results overlay
        self.results = QListWidget(self)
        self.results.setObjectName("sResults")
        self.results.hide()
        self.results.itemClicked.connect(lambda it: self._jump(it.data(Qt.ItemDataRole.UserRole)))

        self._build_all()
        for i, area in enumerate(self.areas):
            item = NavItem(area.icon, area.label)
            item.clicked.connect(lambda _c=False, i=i: self._goto(i))
            self._nav_lay.addWidget(item)
            area.nav = item
            for tab in area.tabs:
                self.stack.addWidget(tab.scroll)
        self._nav_lay.addStretch(1)
        self._restyle()
        theme.changed.connect(self._on_theme_changed)
        self.win.store.updated.connect(self._sync_shortcuts)
        self._goto(0)
        self.sync()

    # ═══════════════════════ style ═══════════════════════════════════════
    def _css(self) -> str:
        c = theme.ca          # see-through surfaces: wallpaper shows through (Flux)
        fs = lambda n: max(8, round(n * theme.d["font_scale"]))  # noqa: E731
        disp = theme.d.get("font_display") or "Fredoka"
        body = theme.d.get("font_body") or "Outfit"
        return f"""
        QDialog#dasmaSettings {{ background:{c['frame']}; }}
        QLabel#sNavTitle {{ color:{c['fg']}; font-family:'{disp}', '{body}', sans-serif;
            font-size:{fs(30)}px; font-weight:600; }}
        QLabel#sAreaTitle {{ color:{c['fg']}; font-family:'{disp}', '{body}', sans-serif;
            font-size:{fs(24)}px; font-weight:600; }}
        QLabel#sSubtitle {{ color:{c['fg_dim']}; font-family:'{body}', sans-serif;
            font-size:{fs(13)}px; font-weight:400; }}
        QLabel#sAreaDesc, QLabel#sHint {{ color:{c['fg_dim']}; font-family:'{body}', sans-serif;
            font-size:{fs(12)}px; font-weight:400; }}
        QLabel#sGroup {{ color:{c['accent']}; font-family:'{disp}', '{body}', sans-serif;
            font-size:{fs(16)}px; font-weight:600; }}
        QLabel#sTitle {{ color:{c['fg']}; font-family:'{body}', sans-serif;
            font-size:{fs(14)}px; font-weight:500; }}
        QLabel#sDesc {{ color:{c['fg_dim']}; font-family:'{body}', sans-serif; font-size:{fs(12)}px; }}
        QLabel#sValue {{ color:{c['on_surface_variant']}; background:{c['surface_container']};
            border:1px solid transparent; border-radius:15px; padding:5px 14px; font-family:'{body}', sans-serif;
            font-size:{fs(12)}px; font-weight:500; }}
        QLabel#stepValue {{ color:{c['fg']}; font-family:'{body}', sans-serif;
            font-size:{fs(13)}px; font-weight:500; }}
        QLabel#sliderValue {{ color:{c['fg']}; font-family:'{body}', sans-serif;
            font-size:{fs(13)}px; font-weight:500; }}
        QFrame#sSide {{ background:{c['surface_low']}; border:none; border-radius:24px; }}
        QLineEdit#sSearch {{ background:{c['surface_container']}; color:{c['fg']}; border:none; border-radius:22px;
            min-height:44px; padding:0 14px 0 6px; font-family:'{body}', sans-serif; font-size:{fs(14)}px;
            selection-background-color:{c['accent']}; selection-color:{c['on_accent']}; }}
        QLineEdit#sSearch:focus {{ background:{c['surface_high']}; }}
        QPushButton#sBack {{ background:{c['surface_container']}; border:none; border-radius:22px; }}
        QPushButton#sBack:hover {{ background:{c['primary_container']}; }}
        QLineEdit#sField {{ background:{c['surface_high']}; color:{c['fg']}; border:none; border-radius:19px;
            min-height:38px; min-width:250px; padding:0 16px; font-family:'{body}', sans-serif;
            font-size:{fs(13)}px; selection-background-color:{c['accent']};
            selection-color:{c['on_accent']}; }}
        QLineEdit#sField:focus {{ background:{c['surface_highest']}; }}
        QScrollArea#sScroll, QWidget#sPage {{ background:transparent; border:none; }}
        QListWidget#sResults {{ background:{c['popup']}; color:{c['popup_fg']}; border:none;
            border-radius:20px; padding:6px; outline:0; font-family:'{body}', sans-serif;
            font-size:{fs(13)}px; }}
        QListWidget#sResults::item {{ padding:9px 14px; border-radius:18px; }}
        QListWidget#sResults::item:selected {{ background:{c['primary_container']}; color:{c['on_primary_container']}; }}
        QListWidget#sResults::item:hover:!selected {{ background:{c['surface_high']}; }}
        QScrollBar:vertical {{ background:transparent; width:9px; margin:2px; }}
        QScrollBar::handle:vertical {{ background:{c['surface_highest']}; border-radius:4px; min-height:32px; }}
        QScrollBar::handle:vertical:hover {{ background:{c['fg_dim']}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background:transparent; }}
        """

    def _restyle(self):
        self.setStyleSheet(self._css())
        for area in self.areas:
            for tab in area.tabs:
                for g in tab.groups:
                    g.refresh_icon()
        for w in self.findChildren(QWidget):
            w.update()

    def _on_theme_changed(self):
        self._restyle()
        self.sync()

    def showEvent(self, e):
        self._restyle()
        super().showEvent(e)
        self._adapt_width()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._adapt_width()

    def _adapt_width(self):
        """Below 860px the area rail collapses to icons; search shrinks (D9)."""
        if not hasattr(self, "_side_frame"):
            return
        w = self.width()
        compact = w < 860
        self._side_frame.setFixedWidth(76 if compact else 248)
        for area in self.areas:
            if getattr(area, "nav", None) is not None:
                area.nav.set_compact(compact)
        self.search.setFixedWidth(170 if w < 760 else 250)
        self._subtitle.setVisible(w >= 700)

    # ═══════════════════════ navigation + search ═════════════════════════
    def _goto(self, i: int):
        """Show area i (also the hook qa/shot.py uses)."""
        if not 0 <= i < len(self.areas):
            return
        self._area_i = i
        area = self.areas[i]
        for j, a in enumerate(self.areas):
            a.nav.setChecked(j == i)
            a.nav.update()
        self.area_title.setText(area.label)
        self.area_desc.setText(area.desc)
        self.reset_btn.setVisible(area.reset is not None)
        self.tabs.set_tabs([(t.label, t.icon) for t in area.tabs])
        self.tabs.setVisible(len(area.tabs) > 1)
        self._pick_tab(self._tab_i.get(i, 0))

    def goto_area(self, label: str, tab_label: str | None = None):
        for i, a in enumerate(self.areas):
            if a.label == label:
                self._goto(i)
                if tab_label:
                    for j, t in enumerate(a.tabs):
                        if t.label == tab_label:
                            self.tabs.set_current(j)
                            self._pick_tab(j)
                return

    def _pick_tab(self, j: int):
        area = self.areas[self._area_i]
        j = max(0, min(j, len(area.tabs) - 1))
        self._tab_i[self._area_i] = j
        self.tabs.set_current(j)
        self.stack.setCurrentWidget(area.tabs[j].scroll)

    def _reset_area(self):
        reset = self.areas[self._area_i].reset
        if reset:
            reset()
            self.sync()

    def _on_search(self, text: str):
        q = text.strip().lower()
        self.results.clear()
        if not q:
            self.results.hide()
            return
        hits = [r for r in self._registry if q in r["text"]]
        hits.sort(key=lambda r: (0 if q in r["title"].lower() else 1, r["title"].lower()))
        for r in hits[:9]:
            it = QListWidgetItem(f"{r['title']}   ·   {r['area']} › {r['tab']}")
            it.setData(Qt.ItemDataRole.UserRole, r)
            self.results.addItem(it)
        if not hits:
            it = QListWidgetItem("No settings match")
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.results.addItem(it)
        pos = self.search.mapTo(self, self.search.rect().bottomLeft())
        self.results.setGeometry(pos.x(), pos.y() + 6, 470,
                                 min(9, max(1, self.results.count())) * 42 + 14)
        self.results.setCurrentRow(0)
        self.results.show()
        self.results.raise_()

    def eventFilter(self, obj, e):
        if obj is self.search and e.type() == QEvent.Type.KeyPress and self.results.isVisible():
            row, n = self.results.currentRow(), self.results.count()
            if e.key() == Qt.Key.Key_Down:
                self.results.setCurrentRow(min(n - 1, row + 1))
                return True
            if e.key() == Qt.Key.Key_Up:
                self.results.setCurrentRow(max(0, row - 1))
                return True
            if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                it = self.results.currentItem()
                if it is not None and it.data(Qt.ItemDataRole.UserRole):
                    self._jump(it.data(Qt.ItemDataRole.UserRole))
                return True
            if e.key() == Qt.Key.Key_Escape:
                self.results.hide()
                return True
        return super().eventFilter(obj, e)

    def _jump(self, r: dict):
        self.results.hide()
        self.goto_area(r["area"], r["tab"])
        widget = r["widget"]
        if widget.isHidden():                       # a local filter hid it (shortcuts)
            widget.setVisible(True)
            for area in self.areas:
                for tab in area.tabs:
                    for g in tab.groups:
                        g.refresh_corners()
        tab = self.areas[self._area_i].tabs[self._tab_i[self._area_i]]

        def reveal():
            tab.scroll.ensureWidgetVisible(widget, 40, 90)
            if isinstance(widget, SettingRow):
                widget.flash()
        QTimer.singleShot(40, reveal)

    # ═══════════════════════ builders ════════════════════════════════════
    def _area(self, label, icon, desc, reset=None) -> _Area:
        area = _Area(label, icon, desc, reset)
        self.areas.append(area)
        self._cur_area = area
        return area

    def _tab(self, label, icon="") -> _Tab:
        tab = _Tab(label, icon)
        self._cur_area.tabs.append(tab)
        self._cur_tab = tab
        return tab

    def _group(self, title, icon="", actions=()) -> SettingGroup:
        g = SettingGroup(title, icon, actions)
        self._cur_tab.lay.addWidget(g)
        self._cur_tab.groups.append(g)
        self._register(g, title, f"{title} {self._cur_area.label}")
        return g

    def _register(self, widget, title, text):
        self._registry.append({"widget": widget, "title": title,
                               "area": self._cur_area.label, "tab": self._cur_tab.label,
                               "text": text.lower()})

    def _row(self, group, icon, title, desc, control, kw="", compact=False) -> SettingRow:
        row = SettingRow(icon, title, desc, control, keywords=kw, compact=compact)
        group.add(row)
        self._register(row, title, row.search_text)
        return row

    def _bind(self, put: Callable, read: Callable):
        self._binds.append((put, read))

    def _set(self, key, value):
        self.win.settings.setValue(key, value)

    def _bool_set(self, key, on):
        self._set(key, "true" if on else "false")
        self.win.apply_prefs()

    def _switch(self, group, icon, title, desc, *, get, set_, kw="", compact=False, extra=None):
        sw = ExpressiveSwitch()
        sw.toggled.connect(lambda on: (set_(on), self._after_toggle()))
        self._bind(sw.set_silent, get)
        ctl = sw
        if extra is not None:
            ctl = QWidget()
            hl = QHBoxLayout(ctl)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(10)
            hl.addWidget(extra)
            hl.addWidget(sw)
        row = self._row(group, icon, title, desc, ctl, kw, compact)
        row.switch = sw
        return sw

    def _after_toggle(self):
        for w in self.findChildren(SettingRow):
            w.update()                              # icon discs follow their switch

    def _choice(self, group, icon, title, desc, options, *, get, set_, kw="", wrap=False):
        cg = ChoiceGroup(options, wrap=wrap)
        if wrap:
            cg.setFixedWidth(364)
        cg.changed.connect(set_)
        self._bind(cg.set_value, get)
        self._row(group, icon, title, desc, cg, kw)
        return cg

    def _slider(self, group, icon, title, desc, lo, hi, step, fmt, *, get, set_, kw="",
                live=False, width=210):
        box = QWidget()
        hl = QHBoxLayout(box)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(12)
        slider = ExpressiveSlider(lo, hi, step, width=width)
        val = QLabel(fmt(lo))
        val.setObjectName("sliderValue")
        val.setMinimumWidth(58)
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        hl.addWidget(slider)
        hl.addWidget(val)
        tick = QTimer(slider, singleShot=True, interval=40)
        tick.timeout.connect(lambda: set_(slider.value()))

        def moved(v):
            val.setText(fmt(v))
            if live:
                tick.start()
        slider.moved.connect(moved)
        slider.released.connect(lambda v: (tick.stop(), val.setText(fmt(v)), set_(v)))

        def put(v):
            slider.set_value(int(v))
            val.setText(fmt(slider.value()))
        self._bind(put, get)
        self._row(group, icon, title, desc, box, kw)
        return slider

    def _stepper(self, group, icon, title, desc, lo, hi, step, fmt, *, get, set_, kw=""):
        st = Stepper(lo, hi, step, fmt)
        st.changed.connect(set_)
        self._bind(st.set_value, get)
        self._row(group, icon, title, desc, st, kw)
        return st

    def _field(self, group, icon, title, desc, *, get, set_, placeholder="", kw=""):
        e = QLineEdit()
        e.setObjectName("sField")
        e.setPlaceholderText(placeholder)
        e.editingFinished.connect(lambda: set_(e.text().strip()))
        self._bind(lambda v: e.setText(str(v)) if not e.hasFocus() else None, get)
        self._row(group, icon, title, desc, e, kw)
        return e

    def _button_row(self, group, icon, title, desc, label, fn, *, kind="tonal", kw="",
                    btn_icon=""):
        b = PillButton(label, btn_icon, kind, height=38)
        b.clicked.connect(lambda _c=False: fn())
        self._row(group, icon, title, desc, b, kw)
        return b

    def _info_row(self, group, icon, title, desc, *, get, kw=""):
        lab = InfoPill()
        self._bind(lambda v: lab.setText(str(v)), get)
        self._row(group, icon, title, desc, lab, kw)
        return lab

    def _reset_keys(self, keys, after=None):
        for k in keys:
            self.win.settings.remove(k)
        self.win.apply_prefs()
        if after:
            after()

    # ═══════════════════════ the areas ═══════════════════════════════════
    def _build_all(self):
        self._build_general()
        self._build_appearance()
        self._build_views()
        self._build_preview()
        self._build_thumbnails()
        self._build_files()
        self._build_search()
        self._build_menu()
        self._build_shortcuts()
        self._build_performance()
        self._build_about()
        for area in self.areas:
            for tab in area.tabs:
                tab.finish()

    # ── General ──────────────────────────────────────────────────────────
    def _build_general(self):
        w = self.win

        def reset():
            self._reset_keys(("startup_location", "restore_tabs", "remember_geometry",
                              "title_path", "show_status_bar", "status_free", "toast_ms",
                              "terminal"))
            w.set_scroll(100, 100)
        self._area("General", "settings",
                   "How the app starts, what the window shows, and how it stays fast.", reset)

        self._tab("Start-up", "home")
        g = self._group("When Dasma opens", "home")
        self._choice(g, "home", "Open at start-up",
                     "Where a new window starts when no folder was given. Applies next launch.",
                     [("Home folder", "home"), ("Last folder", "last")],
                     get=lambda: "last" if str(w.settings.value("startup_location", "home")) == "last" else "home",
                     set_=lambda v: self._set("startup_location", v), kw="startup home last folder")
        self._switch(g, "tab", "Restore tabs",
                     "Reopen the folders that were open in tabs when you closed the window. "
                     "Applies next launch.",
                     get=lambda: w._bool("restore_tabs", False),
                     set_=lambda on: self._set("restore_tabs", "true" if on else "false"),
                     kw="session tabs reopen")
        self._switch(g, "fit", "Remember window size",
                     "Open at the size and place the window had when it was closed.",
                     get=lambda: w._bool("remember_geometry", True),
                     set_=lambda on: self._bool_set("remember_geometry", on),
                     kw="geometry position size")

        self._tab("Window", "view_details")
        g = self._group("Title & status", "info")
        self._switch(g, "link", "Full path in the title",
                     "Show the whole path instead of only the folder name.",
                     get=lambda: w._bool("title_path", False),
                     set_=lambda on: self._bool_set("title_path", on), kw="title bar path")
        self._switch(g, "menu", "Status bar",
                     "Item count and selection size at the bottom of the window.",
                     get=lambda: w._bool("show_status_bar", True),
                     set_=lambda on: self._bool_set("show_status_bar", on), kw="footer status")
        self._switch(g, "drive", "Free disk space",
                     "Added to the status bar.",
                     get=lambda: w._bool("status_free", True),
                     set_=lambda on: self._bool_set("status_free", on), kw="storage space disk")
        g = self._group("Messages", "info")
        self._slider(g, "restore", "Message duration",
                     "How long the small messages at the bottom stay visible.",
                     1000, 10000, 500, lambda v: f"{v / 1000:.1f} s",
                     get=lambda: w._setting_int("toast_ms", 3200, 1000, 10000),
                     set_=lambda v: (self._set("toast_ms", v), w.apply_prefs()),
                     kw="toast popup notification")

        self._tab("Background", "refresh")
        g = self._group("Fast start", "refresh")
        self._switch(g, "play", "Keep running in the background",
                     "After the first launch a hidden copy stays loaded, so the next launches "
                     "open instantly — no autostart entry needed. Closing the window only hides "
                     "it; quit with Ctrl+Q. Off = it loads on every launch.",
                     get=lambda: w._bool("keep_running", True),
                     set_=w.set_keep_running, kw="daemon autostart fast startup background tray")
        self._info_row(g, "copy", "Background copy",
                       "Whether this window is the hidden fast-start copy.",
                       get=lambda: "running" if getattr(w, "daemon", False) else "not this window",
                       kw="daemon status")

        self._tab("Input", "tune")
        g = self._group("Scrolling", "tune")
        self._slider(g, "refresh", "Wheel speed", "Distance scrolled per notch.",
                     30, 300, 5, lambda v: f"{v / 100:.2f}×",
                     get=lambda: w.scroll_speed,
                     set_=lambda v: w.set_scroll(v, w.scroll_glide), kw="mouse wheel scroll")
        self._slider(g, "forward", "Glide length", "How far scrolling coasts after you stop.",
                     50, 250, 5, lambda v: f"{v / 100:.2f}×",
                     get=lambda: w.scroll_glide,
                     set_=lambda v: w.set_scroll(w.scroll_speed, v),
                     kw="smooth inertia glide scroll")
        g = self._group("Terminal", "terminal")
        detected = system.find_terminal() or "none found"
        self._field(g, "terminal", "Terminal command",
                    "Used by “Open terminal here” (F4). Empty = detect automatically.",
                    get=lambda: str(w.settings.value("terminal", "")),
                    set_=lambda v: (self._set("terminal", v), w.apply_prefs()),
                    placeholder=f"automatic ({detected})",
                    kw="kitty foot alacritty console shell")

    # ── Appearance ───────────────────────────────────────────────────────
    def _build_appearance(self):
        w = self.win

        def reset():
            self._reset_design()
            self.win.settings.remove("density")
            self._set_theme_name("Expressive")
            w.set_ui_opacity(100)
        self._area("Appearance", "palette",
                   "One expressive design system, five colour presets — plus shape and spacing.",
                   reset)

        self._tab("Theme", "palette")
        g = self._group("Colour preset", "palette")
        notes = {"Expressive": "Follows your desktop", "Expressive Dark": "Deep purple",
                 "Expressive Light": "Soft lavender", "Expressive Brown": "Brown & sage",
                 "Expressive Coral": "Coral on plum"}
        host = QWidget()
        flow = FlowLayout(host, spacing=10, columns=3)   # 3+2 grid, no orphan card (D20)
        for name in THEME_NAMES:
            try:
                palette = theme._colors(name)
            except Exception:  # noqa: BLE001 — a card must never break Settings
                palette = dict(theme.c)
            card = ThemeCard(name, palette, notes.get(name, ""))
            card.clicked.connect(lambda _c=False, n=name: self._set_theme_name(n))
            flow.addWidget(card)
            self._theme_cards[name] = card
            self._register(card, f"{name} theme", f"theme colour preset {name} dark light")

        def put_theme(name):
            for n, card in self._theme_cards.items():
                card.setChecked(n == name)
                if n == "Expressive":
                    try:
                        card.palette = theme._colors("Expressive")
                    except Exception:  # noqa: BLE001
                        pass
                card.update()
        self._bind(put_theme, lambda: theme.name)
        g.add_widget(host)

        g = self._group("Window", "theme")
        self._slider(g, "theme", "Window opacity",
                     "How see-through the window background is; text and icons stay solid. "
                     "Blur comes from your compositor (Hyprland: decoration:blur).",
                     30, 100, 5, lambda v: f"{v}%",
                     get=lambda: round(theme.opacity * 100),
                     set_=w.set_ui_opacity, kw="transparency transparent glass blur opacity",
                     live=True)
        self._info_row(g, "palette", "System icon theme",
                       "File icons always come from your system icon theme, exactly like "
                       "Dolphin — detected from KDE / GTK / qt6ct config and followed live.",
                       get=lambda: fileicons.detected_theme_info(),
                       kw="icons theme folder dolphin kde gtk detected")

        self._tab("Layout", "view_details")
        g = self._group("Density & text", "tune")
        self._choice(g, "resize", "Density",
                     "Row and toolbar size. Compact fits more files on screen.",
                     [("Compact", "compact"), ("Standard", "standard"),
                      ("Comfortable", "comfortable")],
                     get=lambda: str(w.settings.value("density", "standard")),
                     set_=self._set_density, kw="compact comfortable spacing size density")
        self._design_slider(g, "font_scale", "text_t", "Text size",
                            "Scales all text in the application (Fredoka headings, Outfit body).",
                            5, lambda v: f"{v}%", scale=100, kw="font zoom text size")
        g = self._group("Places sidebar", "bookmark")
        self._choice(g, "bookmark", "Sidebar position", "",
                     [("Left", "left"), ("Right", "right")],
                     get=lambda: theme.d.get("sidebar_side", "left"),
                     set_=lambda v: self._set_design("sidebar_side", v), kw="places panel side")
        self._design_slider(g, "sidebar_w", "resize", "Sidebar width", "", 4,
                            lambda v: f"{v} px", kw="places width", live=True)
        self._design_slider(g, "row_h", "view_details", "Sidebar row height", "", 2,
                            lambda v: f"{v} px", live=True)
        g = self._group("Panels", "view_icons")
        self._switch(g, "fit", "Main background frame",
                     "The big rounded panel behind the files and the location bar. "
                     "Off: content sits directly on the window background; Places keeps its panel.",
                     get=lambda: bool(getattr(w, "main_frame", False)),
                     set_=w.set_main_frame, kw="frame background panel main surface")
        self._design_slider(g, "tool_h", "tune", "Toolbar height",
                            "Buttons and the address bar.", 2, lambda v: f"{v} px", live=True)
        self._design_slider(g, "gap", "resize", "Space between panels", "", 1,
                            lambda v: f"{v} px", kw="margin spacing gap", live=True)
        self._design_slider(g, "pad", "resize", "Panel padding", "", 1,
                            lambda v: f"{v} px", kw="margin spacing padding", live=True)

        self._tab("Shape", "theme")
        g = self._group("Corners & depth", "theme")
        self._design_slider(g, "radius", "theme", "Corner roundness",
                            "From square corners to pills, everywhere at once.", 5,
                            lambda v: f"{v}%", scale=100, kw="radius round corners", live=True)
        self._design_slider(g, "depth", "theme", "Depth",
                            "Soft shadows and a lit edge on selected files and panels. "
                            "0 = completely flat.", 5,
                            lambda v: "flat" if v == 0 else f"{v}%", scale=100,
                            kw="shadow elevation depth flat", live=True)
        self._design_slider(g, "panel_border", "theme", "Panel outline", "", 1,
                            lambda v: "none" if v == 0 else f"{v} px", kw="border outline",
                            live=True)
        self._design_slider(g, "scroll_w", "tune", "Scroll bar width", "", 1,
                            lambda v: f"{v} px", kw="scrollbar", live=True)

    def _design_slider(self, group, key, icon, title, desc, step, fmt, scale=1, kw="",
                       live=False):
        lo, hi = DESIGN_LIMITS[key]
        lo, hi = round(lo * scale), round(hi * scale)
        self._slider(group, icon, title, desc, lo, hi, step, fmt,
                     get=lambda: round(theme.d[key] * scale),
                     set_=lambda v: self._set_design(key, v / scale), kw=kw, live=live)

    def _set_design(self, key, value):
        if key == "sidebar_side":
            theme.d[key] = "right" if str(value) == "right" else "left"
        else:
            lo, hi = DESIGN_LIMITS[key]
            v = max(lo, min(hi, float(value)))
            theme.d[key] = round(v, 2) if key in _FLOAT_DESIGN else int(round(v))
        self.win.settings.setValue(f"appearance/{key}", theme.d[key])
        if key == "font_scale":
            for fn in (mono_font, ui_font, body_font, display_font, code_font,
                       line_height, wrap_elide):
                getattr(fn, "cache_clear", lambda: None)()  # mono_font is uncached
            self.win._retheme()
            self._restyle()
        else:
            self.win._retheme()

    def _set_density(self, v):
        presets = {"compact": (32, 34, 8), "standard": (38, 38, 10),
                   "comfortable": (44, 42, 12)}
        row_h, tool_h, pad = presets.get(str(v), presets["standard"])
        self.win.settings.setValue("density", str(v))
        for key, val in (("row_h", row_h), ("tool_h", tool_h), ("pad", pad)):
            theme.d[key] = val
            self.win.settings.setValue(f"appearance/{key}", val)
        self.win._retheme()
        self.sync()

    def _reset_design(self):
        for key in DESIGN_FIELDS:
            self.win.settings.remove(f"appearance/{key}")
        if theme.name in THEME_NAMES:
            theme._apply(theme._colors(theme.name), theme._extra(theme.name))
            apply_saved_design(self.win.settings)
        for fn in (mono_font, ui_font, body_font, display_font, code_font,
                   line_height, wrap_elide):
            getattr(fn, "cache_clear", lambda: None)()  # mono_font is uncached
        self.win._retheme()
        self._restyle()

    def _set_theme_name(self, name: str):
        if name in THEME_NAMES:
            self.win._set_theme(name)
            self._restyle()
            self.sync()

    # ── Views ────────────────────────────────────────────────────────────
    def _build_views(self):
        w = self.win

        def reset():
            w.set_mode("icons")
            w.set_icon_size(ICON_BOX)
            w.set_item_gap(0)
            w.set_info_fields([])
            w.set_hidden(False)
            w.set_hidden_alpha(40)
            w.set_folders_first(True)
            w.set_hidden_last(False)
            w.set_sort("name", True)
            w.settings.remove("group_by_folder")
            for pane in w._all_panes():
                pane._apply_group()
            self._reset_keys(("sort_numeric", "sort_case"))
        self._area("Views", "view_icons",
                   "How folders look, how they are sorted, and what sits under each name.", reset)

        self._tab("Browsing", "view_icons")
        g = self._group("Folder view", "view_icons")
        self._choice(g, "view_icons", "Default view",
                     "Icons show thumbnails, Details shows a table.",
                     [("Icons", "icons", "view_icons"), ("Details", "details", "view_details")],
                     get=lambda: w.mode, set_=lambda v: w.set_mode(str(v)),
                     kw="list grid icons details view")
        self._slider(g, "zoom_in", "Icon size", "Ctrl + scroll wheel changes this too.",
                     ICON_MIN, ICON_MAX, ICON_STEP, lambda v: f"{v} px",
                     get=lambda: w.icon_px, set_=w.set_icon_size,
                     kw="zoom icon size thumbnails", live=True)
        self._slider(g, "resize", "Space between files",
                     "Ctrl + Shift + scroll wheel changes this too.",
                     0, 64, 4, lambda v: f"{v} px",
                     get=lambda: w.item_gap, set_=w.set_item_gap,
                     kw="gap spacing item", live=True)
        # extra info lines under names (multi-select chips)
        chips_host = QWidget()
        chips_host.setMinimumWidth(320)
        flow = FlowLayout(chips_host, spacing=6, columns=3)   # gridded chips (D20)
        chips: dict[str, ChipToggle] = {}
        for key, label in INFO_FIELDS:
            chip = ChipToggle(label)
            chips[key] = chip
            flow.addWidget(chip)

            def toggled(_on, chips=chips):
                w.set_info_fields([k for k, _l in INFO_FIELDS if chips[k].isChecked()])
            chip.toggled.connect(toggled)

        def put_info(fields):
            for k, chip in chips.items():
                chip.blockSignals(True)
                chip.setChecked(k in fields)
                chip.blockSignals(False)
                chip._sync_width()
        self._bind(put_info, lambda: list(w.info_fields))
        self._row(g, "info", "Info under names",
                  "Extra lines under every file name in the icon view.",
                  chips_host, kw="additional information size date type owner permissions")
        g = self._group("Hidden files", "search")
        self._switch(g, "eye", "Show hidden files",
                     "Files and folders whose name starts with a dot (Ctrl+H).",
                     get=lambda: w.show_hidden, set_=w.set_hidden, kw="dotfiles hidden ctrl+h")
        self._slider(g, "eye", "Hidden file opacity",
                     "How faint hidden items are drawn.", 10, 100, 5, lambda v: f"{v}%",
                     get=lambda: w.hidden_alpha, set_=w.set_hidden_alpha,
                     kw="dim fade opacity hidden", live=True)

        self._tab("Sorting", "sort")
        g = self._group("Order", "sort")
        self._choice(g, "sort", "Sort by", "",
                     [("Name", "name"), ("Size", "size"), ("Modified", "modified"),
                      ("Created", "created"), ("Type", "type"),
                      ("Permissions", "permissions"), ("Owner", "owner"), ("Group", "group")],
                     get=lambda: w.active.proxy.sort_key,
                     set_=lambda k: self._set_sort(str(k), None),
                     kw="sort order name size date", wrap=True)
        self._switch(g, "sort", "Descending order", "Z to A, biggest first, newest first.",
                     get=lambda: not w.active.proxy.ascending,
                     set_=lambda on: self._set_sort(None, not on), kw="reverse descending")
        self._switch(g, "folder", "Folders first", "Keep folders above files.",
                     get=lambda: w.active.proxy.folders_first, set_=w.set_folders_first,
                     kw="folders first")
        self._switch(g, "eye", "Hidden files last", "Dotfiles stay at the end of the list.",
                     get=lambda: w.active.proxy.hidden_last, set_=w.set_hidden_last,
                     kw="dotfiles hidden last")
        self._switch(g, "view_icons", "Group this folder",
                     "Show the current folder in groups. Every folder remembers its own choice.",
                     get=lambda: bool(getattr(w.active.proxy, "grouped", False)),
                     set_=w.set_group, kw="groups group by")
        g = self._group("Name ordering", "text_t")
        self._switch(g, "sort", "Sort numbers naturally", "file2 comes before file10.",
                     get=lambda: w._bool("sort_numeric", True),
                     set_=lambda on: self._bool_set("sort_numeric", on),
                     kw="natural numeric numbers")
        self._switch(g, "text_t", "Case-sensitive names",
                     "“B” and “a” are ordered by their letter case.",
                     get=lambda: w._bool("sort_case", False),
                     set_=lambda on: self._bool_set("sort_case", on),
                     kw="uppercase lowercase case")

        self._tab("Tabs & places", "bookmark")
        g = self._group("Tabs and panes", "bookmark")
        self._choice(g, "add", "New tabs open in", "",
                     [("Current folder", "current"), ("Home folder", "home")],
                     get=lambda: str(w.settings.value("new_tab_location", "current")),
                     set_=lambda v: self._set("new_tab_location", v), kw="ctrl+t new tab")
        self._switch(g, "view_details", "Two panes",
                     "Split the window into two folder panes (F3). Remembered for next launch.",
                     get=lambda: len(w.panes) > 1, set_=w.toggle_split,
                     kw="split dual pane two panes")
        g = self._group("Places", "bookmark")
        self._switch(g, "drive", "Show drives and devices",
                     "Mounted disks and phones under Places.",
                     get=lambda: w._bool("show_devices", True),
                     set_=lambda on: self._bool_set("show_devices", on),
                     kw="usb disks devices sidebar places")

    def _set_sort(self, key, ascending):
        pane = self.win.active
        self.win.set_sort(key if key is not None else pane.proxy.sort_key,
                          bool(ascending if ascending is not None else pane.proxy.ascending))

    # ── Preview ──────────────────────────────────────────────────────────
    def _build_preview(self):
        w = self.win

        def reset():
            w.set_preview(False)
            self._reset_keys(("space_quicklook", "ql_text_wrap", "ql_text_numbers",
                              "ql_text_pt", "player/resume", "player/subtitles_auto",
                              "player/sub_size"))
        self._area("Preview", "preview",
                   "The side panel and Quick Look — glance at a file without opening it.", reset)

        self._tab("Panel", "preview")
        g = self._group("Preview panel", "preview")
        self._switch(g, "preview", "Show the preview panel",
                     "A side panel for the selected file (Shift+F3).",
                     get=lambda: w.preview.isVisible(), set_=w.set_preview,
                     kw="preview panel side shift+f3")
        self._switch(g, "preview", "Space opens Quick Look",
                     "Preview the file under the pointer or selection with the Space key.",
                     get=lambda: w._bool("space_quicklook", True),
                     set_=lambda on: self._bool_set("space_quicklook", on),
                     kw="quick look space preview")

        self._tab("Video", "videos")
        g = self._group("Video player", "videos")
        self._switch(g, "history", "Resume videos where you left off",
                     "Reopening a video longer than a minute continues from the "
                     "saved position. Saved per file, capped, cleared at the end.",
                     get=lambda: str(w.settings.value("player/resume", "true")).lower() not in ("false", "0"),
                     set_=lambda on: w.settings.setValue("player/resume", "true" if on else "false"),
                     kw="video resume position continue playback")
        self._switch(g, "subtitles", "Subtitles on automatically",
                     "Embedded subtitle track first, otherwise a subtitle file "
                     "next to the video (.srt/.vtt/.ass). Toggle with C while watching.",
                     get=lambda: str(w.settings.value("player/subtitles_auto", "true")).lower() not in ("false", "0"),
                     set_=lambda on: w.settings.setValue("player/subtitles_auto", "true" if on else "false"),
                     kw="video subtitles captions srt automatic")
        self._info_row(g, "bolt", "Video decoding",
                       "Software decoding is the safe default (graphics-chip decoding "
                       "crashed on some older Intel chips). Opt in by launching with "
                       "QT_FFMPEG_DECODING_HW_DEVICE_TYPES=vaapi.",
                       get=lambda: __import__("dasma.core.multimedia", fromlist=["hw_decode_mode"]).hw_decode_mode(),
                       kw="video hardware decode vaapi gpu ffmpeg")

        self._tab("Text", "documents")
        g = self._group("Quick Look text", "documents")
        self._switch(g, "wrap", "Wrap long lines",
                     "Wrap text to the Quick Look width instead of scrolling sideways. "
                     "Applies the next time Quick Look opens.",
                     get=lambda: w._bool("ql_text_wrap", False),
                     set_=lambda on: self._set("ql_text_wrap", "true" if on else "false"),
                     kw="quick look text wrap lines")
        self._switch(g, "view_details", "Line numbers",
                     "Show line numbers in Quick Look text and code. "
                     "Applies the next time Quick Look opens.",
                     get=lambda: w._bool("ql_text_numbers", True),
                     set_=lambda on: self._set("ql_text_numbers", "true" if on else "false"),
                     kw="quick look text line numbers code")
        self._stepper(g, "text_t", "Text size",
                      "Quick Look text size. Applies the next time Quick Look opens.",
                      8, 40, 1, lambda v: f"{v} pt",
                      get=lambda: w._setting_int("ql_text_pt", 13, 8, 40),
                      set_=lambda v: self._set("ql_text_pt", v),
                      kw="quick look text font size pt")

    # ── Thumbnails ───────────────────────────────────────────────────────
    def _build_thumbnails(self):
        w = self.win

        def reset():
            self._reset_keys(("thumbs", "folder_thumbs", "thumb_max_mb"))
        self._area("Thumbnails", "pictures",
                   "Pictures, videos, covers and PDFs inside the icon view.", reset)

        self._tab("Generation", "pictures")
        g = self._group("What gets a thumbnail", "pictures")
        self._switch(g, "pictures", "Show thumbnails",
                     "Pictures, videos, music covers and PDFs in the icon view.",
                     get=lambda: w._bool("thumbs", True),
                     set_=lambda on: self._bool_set("thumbs", on),
                     kw="thumbnails preview images videos pdf")
        self._switch(g, "folder", "Folder previews",
                     "A folder shows a small picture from inside it, like Dolphin.",
                     get=lambda: w._bool("folder_thumbs", False),
                     set_=lambda on: self._bool_set("folder_thumbs", on),
                     kw="folder thumbnail content preview dolphin")
        self._slider(g, "resize", "Skip pictures bigger than",
                     "Large files make folders slow to open.", 5, 500, 5,
                     lambda v: f"{v} MB",
                     get=lambda: w._setting_int("thumb_max_mb", 80, 5, 500),
                     set_=lambda v: (self._set("thumb_max_mb", v), w.apply_prefs()),
                     kw="size limit megabytes large")

        self._tab("Cache", "drive")
        g = self._group("Thumbnail cache", "drive")
        self._info_row(g, "save", "Cache size",
                       "Thumbnails Dasma generated and kept on disk.",
                       get=lambda: self._human(self._thumb_cache_bytes()),
                       kw="cache size disk thumbnails")
        self._button_row(g, "trash", "Clear thumbnail cache",
                         "Deletes generated thumbnails; they are rebuilt as you browse.",
                         "Clear cache", self._clear_thumb_cache, kind="error",
                         btn_icon="trash", kw="clear cache delete thumbnails")

    def _thumb_cache_dir(self) -> Path:
        import os
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        return base / "dasma" / "thumbs"

    def _thumb_cache_bytes(self) -> int:
        total = 0
        try:
            for p in self._thumb_cache_dir().rglob("*"):
                if p.is_file():
                    total += p.stat().st_size
        except OSError:
            pass
        return total

    @staticmethod
    def _human(n: int) -> str:
        for unit in ("B", "KB", "MB", "GB"):
            if n < 1024 or unit == "GB":
                return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
            n /= 1024
        return f"{n:.1f} GB"

    def _clear_thumb_cache(self):
        d = self._thumb_cache_dir()
        try:
            if d.is_dir():
                shutil.rmtree(d)
            msg = "Thumbnail cache cleared"
        except OSError as e:
            msg = f"Could not clear cache: {e}"
        for pane in self.win._all_panes():
            try:
                pane.proxy.reset_thumbs()
                if pane.sproxy is not None:
                    pane.sproxy.src.reset_thumbs()
            except Exception:  # noqa: BLE001
                pass
        self.win.toast.say(msg)
        self.sync()

    # ── Files ────────────────────────────────────────────────────────────
    def _build_files(self):
        w = self.win

        def reset():
            w.set_rename_dblclick(True)
            w._set_confirm_delete(True)
            self._reset_keys(("single_click", "conflict_action"))
        self._area("Files", "folder",
                   "Opening, renaming, deleting and pasting — the everyday file work.", reset)

        self._tab("Opening", "open")
        g = self._group("Clicks", "open")
        self._switch(g, "open", "Open with a single click",
                     "Instead of a double click. Use Ctrl or Shift to select.",
                     get=lambda: w._bool("single_click", False),
                     set_=lambda on: self._bool_set("single_click", on),
                     kw="single click mouse open")
        self._switch(g, "rename", "Double-click a name to rename",
                     "Double-clicking the icon still opens the item.",
                     get=lambda: w.rename_dblclick, set_=w.set_rename_dblclick,
                     kw="rename double click edit name")

        self._tab("Safety", "trash")
        g = self._group("Deleting & conflicts", "trash")
        self._switch(g, "delete_forever", "Confirm permanent deletion",
                     "Press Delete twice (and confirm “Empty Trash”).",
                     get=lambda: w.confirm_delete, set_=w._set_confirm_delete,
                     kw="shift+delete trash confirm permanent")
        self._choice(g, "copy", "When a name already exists",
                     "What to do when pasting or dropping onto an existing file.",
                     [("Ask me", "ask"), ("Keep both", "both"),
                      ("Replace", "replace"), ("Skip", "skip")],
                     get=lambda: str(w.settings.value("conflict_action", "ask")),
                     set_=lambda v: (self._set("conflict_action", v), w.apply_prefs()),
                     kw="overwrite duplicate conflict paste", wrap=True)

    # ── Search ───────────────────────────────────────────────────────────
    def _build_search(self):
        w = self.win

        def reset():
            self._reset_keys(("search_max",))
        self._area("Search", "search",
                   "Finding files by name and by content, and your recent files.", reset)

        self._tab("Search", "search")
        g = self._group("Results", "search")
        self._choice(g, "search", "Result limit",
                     "Search stops after this many matches.",
                     [(f"{n:,}", n) for n in (1000, 4000, 10000, 20000, 50000)],
                     get=lambda: w._setting_int("search_max", 4000, 500, 50000),
                     set_=lambda v: (self._set("search_max", v), w.apply_prefs()),
                     kw="find maximum limit results", wrap=True)
        self._info_row(g, "documents", "Search inside files",
                       "Full-text search across a folder, from the right-click menu or:",
                       get=lambda: w.store.get("content_search").toString() or "—",
                       kw="content search text grep shortcut")
        g = self._group("History", "restore")
        self._info_row(g, "restore", "Recent files",
                       "Files you opened, kept for the Recent list.",
                       get=lambda: f"{len(w.recent_list())} files",
                       kw="recent history count")
        self._button_row(g, "trash", "Clear recent files",
                         "Forget the list of recently opened files.",
                         "Clear recent", self._clear_recent, kind="error",
                         btn_icon="trash", kw="clear recent history")

    def _clear_recent(self):
        self.win.settings.setValue("recent", "[]")
        self.win.toast.say("Recent files cleared")
        self.sync()

    # ── Context menu ─────────────────────────────────────────────────────
    def _build_menu(self):
        w = self.win
        ctx_keys = ("ctx_name_header", "ctx_spacing", "ctx_animation_ms",
                    "ctx_submenu_delay", "ctx_safe_triangle", "ctx_icons",
                    "ctx_shortcuts", "ctx_grouping", "ctx_fold",
                    "ctx_filter_typing", "ctx_letter_activate", "ctx_frequent",
                    "ctx_opacity", "ctx_font_px", "ctx_width",
                    "ctx_highlight_first", "ctx_service_menus",
                    "ctx_customize_entry", "ctx_recent_keys")

        def reset():
            for gid, _t, _d, entries in CONTEXT_MENUS:
                w.set_menu_group(gid, True)
                for name, _l in entries:
                    w.set_menu_color(f"{gid}.{name}", None)
            self._reset_keys(ctx_keys)
        self._area("Right-click menu", "menu",
                   "How the right-click menu behaves and looks, and which entries "
                   "each menu shows. Changes apply to the next right-click.",
                   reset)

        def switch(group, icon, title, desc, key, default, kw):
            return self._switch(group, icon, title, desc,
                                get=lambda k=key, d=default: w._bool(k, d),
                                set_=lambda on, k=key: self._set(k, "true" if on else "false"),
                                kw=kw)

        self._tab("Behaviour", "tune")
        g = self._group("Look", "palette")
        switch(g, "rename", "File name at the top",
               "Show the name and icon of what you right-clicked on top of the "
               "menu; click the name to rename right there (Enter renames).",
               "ctx_name_header", True, "rename name title header menu top editable")
        self._slider(g, "menu", "Menu spacing",
                     "Breathing room per row. Low is compact, high is roomy.",
                     0, 12, 1,
                     lambda v: "Compact" if v <= 1 else "Roomy" if v >= 9 else f"{v} px",
                     get=lambda: w._setting_int("ctx_spacing", 3, 0, 12),
                     set_=lambda v: self._set("ctx_spacing", v),
                     kw="context menu spacing density row height padding compact roomy")
        self._slider(g, "text_t", "Menu text size",
                     "Label size inside the menu.",
                     12, 16, 1, lambda v: f"{v} px",
                     get=lambda: w._setting_int("ctx_font_px", 13, 12, 16),
                     set_=lambda v: self._set("ctx_font_px", v),
                     kw="context menu font size text accessibility")
        self._choice(g, "fit", "Menu width",
                     "How wide the menu panel is. Content can still widen it.",
                     [("Compact", "compact"), ("Standard", "standard"), ("Wide", "wide")],
                     get=lambda: str(w.settings.value("ctx_width", "standard")),
                     set_=lambda v: self._set("ctx_width", v),
                     kw="context menu width narrow wide panel")
        self._slider(g, "theme", "Panel opacity",
                     "How see-through the menu panel is. Text stays fully opaque.",
                     60, 100, 5, lambda v: f"{v}%",
                     get=lambda: w._setting_int("ctx_opacity", 100, 60, 100),
                     set_=lambda v: self._set("ctx_opacity", v),
                     kw="context menu opacity transparency alpha glass")
        switch(g, "view_icons", "Entry icons",
               "Icon chip beside every entry. Off is text-only and narrower.",
               "ctx_icons", True, "context menu icons chips glyphs")
        switch(g, "keyboard", "Shortcut pills",
               "Show keyboard shortcuts at the right of entries that have one.",
               "ctx_shortcuts", True, "context menu shortcuts keys pills")

        g = self._group("Focus & speed", "play")
        self._slider(g, "play", "Open animation",
                     "Fade-in time when the menu opens. 0 is instant and "
                     "reduced-motion friendly; clicks work during the fade.",
                     0, 300, 10, lambda v: "Off" if v == 0 else f"{v} ms",
                     get=lambda: w._setting_int("ctx_animation_ms", 110, 0, 300),
                     set_=lambda v: self._set("ctx_animation_ms", v),
                     kw="context menu animation fade duration motion speed")
        self._slider(g, "restore", "Submenu delay",
                     "Hover time before a submenu opens. Clicking or the right "
                     "arrow key always opens it instantly.",
                     0, 600, 25, lambda v: "Instant" if v == 0 else f"{v} ms",
                     get=lambda: w._setting_int("ctx_submenu_delay", 150, 0, 600),
                     set_=lambda v: self._set("ctx_submenu_delay", v),
                     kw="context menu submenu delay hover intent timing")
        switch(g, "forward", "Safe triangle",
               "Moving diagonally toward an open submenu does not switch it "
               "when you cross other entries on the way.",
               "ctx_safe_triangle", True, "context menu safe triangle diagonal steering sloppy")
        switch(g, "check", "Highlight first entry",
               "Highlight the first entry when the menu opens with the mouse. "
               "Keyboard opening (Menu key / Shift+F10) always does.",
               "ctx_highlight_first", False, "context menu highlight first focus open")
        self._choice(g, "text_t", "Letter keys",
                     "Jump: typing letters moves the highlight (type-ahead). "
                     "Activate: the underlined letter runs its entry at once.",
                     [("Jump", False), ("Activate", True)],
                     get=lambda: w._bool("ctx_letter_activate", False),
                     set_=lambda v: self._set("ctx_letter_activate",
                                              "true" if v else "false"),
                     kw="context menu letter keys mnemonic access type ahead activate")
        switch(g, "search", "Type to filter",
               "Typing letters filters the menu to matching entries. "
               "The / key or Ctrl+F starts filtering either way; Esc clears.",
               "ctx_filter_typing", False, "context menu filter search type find")

        g = self._group("Content", "view_details")
        switch(g, "sort", "Group entries",
               "Order entries into logical groups (open, edit, transform, "
               "danger, properties) with space between groups.",
               "ctx_grouping", True, "context menu grouping order sections")
        switch(g, "menu", "Fold secondary entries",
               "Secondary entries fold into New / Select / Open in / Go / More "
               "submenus so the menu itself stays short.",
               "ctx_fold", True, "context menu fold collapse submenu more compact")
        switch(g, "restore", "Frequent actions at the top",
               "Copy up to three recently used entries to the top. The rest "
               "of the menu never moves or reorders.",
               "ctx_frequent", False, "context menu frequent recent split top")
        switch(g, "tools", "KDE service menus",
               "Custom actions from Dolphin service menus "
               "(~/.local/share/kio/servicemenus), matched by file type.",
               "ctx_service_menus", True, "context menu kde dolphin service custom actions")
        switch(g, "tune", "Customize entry",
               "Add a “Customize menu…” entry that opens this Settings page.",
               "ctx_customize_entry", False, "context menu customize entry settings")

        icons = {"item": "folder", "empty": "view_icons", "search": "search",
                 "tabs": "tab", "places": "bookmark"}
        for gid, title, desc, entries in CONTEXT_MENUS:
            self._tab(title, icons.get(gid, "menu"))
            show = PillButton("Show all", "", "text", height=34)
            hide = PillButton("Hide all", "", "text", height=34)
            show.clicked.connect(lambda _c=False, g=gid: (w.set_menu_group(g, True), self.sync()))
            hide.clicked.connect(lambda _c=False, g=gid: (w.set_menu_group(g, False), self.sync()))
            g = self._group(title, icons.get(gid, "menu"), actions=(show, hide))
            for name, label in entries:
                key = f"{gid}.{name}"
                self._switch(g, entry_icon(name), label, "",
                             get=lambda k=key: k not in w.menu_off,
                             set_=lambda on, k=key: w.set_menu_item(k, on),
                             kw=f"{title} menu entry colour {label}",
                             compact=True, extra=self._color_chip(key))

    def _color_chip(self, key: str) -> QWidget:
        """Round swatch picking one menu entry's icon colour, plus reset."""
        w = self.win
        box = QWidget()
        hl = QHBoxLayout(box)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(4)
        chip = QPushButton()
        chip.setFixedSize(24, 24)
        chip.setCursor(Qt.CursorShape.PointingHandCursor)
        reset = QPushButton("✕")
        reset.setFixedSize(24, 24)
        reset.setStyleSheet("QPushButton{border:none;background:transparent;padding:0;"
                            "min-width:24px;max-width:24px;min-height:24px;max-height:24px;}")
        reset.setFlat(True)
        reset.setAccessibleName("Back to the theme colour")
        reset.setCursor(Qt.CursorShape.PointingHandCursor)

        def paint(_v=None):
            cur = w.menu_colors.get(key)
            shown = cur or theme.c["fg_dim"]
            # explicit min/max + padding: global button QSS stretched this
            # into a tombstone; it is a 24px circle, fully inside the row (D19)
            chip.setStyleSheet(f"QPushButton{{background:{shown};border:none;padding:0;"
                               f"min-width:24px;max-width:24px;min-height:24px;max-height:24px;"
                               f"border-radius:12px;}}")
            chip.setAccessibleName(f"Icon colour: {cur or 'theme default'} (click to change)")
            reset.setVisible(bool(cur))

        def pick():
            start = QColor(w.menu_colors.get(key) or theme.c["popup_fg"])
            c = QColorDialog.getColor(start, self, "Choose a colour")
            if c.isValid():
                w.set_menu_color(key, c.name())
                paint()
        chip.clicked.connect(pick)
        reset.clicked.connect(lambda: (w.set_menu_color(key, None), paint()))
        hl.addWidget(chip)
        hl.addWidget(reset)
        self._bind(paint, lambda: None)
        paint()
        return box

    # ── Shortcuts ────────────────────────────────────────────────────────
    def _build_shortcuts(self):
        w = self.win
        self._area("Keyboard", "keyboard",
                   "Click a key field, then press the new combination. A key that is "
                   "already used is taken from the other action.",
                   lambda: w.store.reset())
        self._tab("Shortcuts", "keyboard")
        filt = QLineEdit()
        filt.setObjectName("sField")
        filt.setPlaceholderText("Filter shortcuts…")
        filt.setClearButtonEnabled(True)
        filt.addAction(mat_icon("search", QColor(theme.c["fg_dim"]), 17),
                       QLineEdit.ActionPosition.LeadingPosition)
        filt.textChanged.connect(self._filter_shortcuts)
        self._cur_tab.lay.addWidget(filt)
        restore = PillButton("Restore defaults", "refresh", "text", height=34)
        restore.clicked.connect(lambda _c=False: w.store.reset())
        g = self._group("Shortcut keys", "keyboard", actions=(restore,))
        self._shortcut_group = g
        for sid, label, default in SHORTCUTS:
            b = ShortcutButton(w.store.get(sid))
            b.changed.connect(lambda seq, k=sid: w.store.set(k, seq))
            self.shortcut_buttons[sid] = b
            row = self._row(g, SHORTCUT_ICONS.get(sid, "keyboard"), label, "", b,
                            kw=f"keyboard key shortcut {default}", compact=True)
            self._shortcut_rows.append(row)

    def _filter_shortcuts(self, text: str):
        q = text.strip().lower()
        for row in self._shortcut_rows:
            row.setVisible(not q or q in row.search_text)
        self._shortcut_group.refresh_corners()

    def _sync_shortcuts(self):
        for sid, b in self.shortcut_buttons.items():
            b.set_seq(self.win.store.get(sid))

    # ── Performance ──────────────────────────────────────────────────────
    def _build_performance(self):
        self._area("Performance", "tune",
                   "The folder engine and the caches that keep browsing instant.")
        self._tab("Engine", "tune")
        g = self._group("Folder engine", "tune")
        self._info_row(g, "tune", "Engine in use",
                       "Opens, searches and watches folders (dasma/core/fscore).",
                       get=lambda: "native C++" if fsclient.engine_info()["native"]
                       else "Python (slower)",
                       kw="folder engine cpp native python")
        self._button_row(g, "tools", "Rebuild folder engine",
                         "The C++ engine needs only g++; rebuild it here if it is missing "
                         "or after a compiler update.",
                         "Rebuild", self._rebuild_engine, btn_icon="tools",
                         kw="rebuild compile engine cpp")
        self._tab("Caches", "drive")
        g = self._group("Caches", "drive")
        self._info_row(g, "pictures", "Thumbnail cache",
                       "Generated thumbnails kept on disk.",
                       get=lambda: self._human(self._thumb_cache_bytes()),
                       kw="cache size thumbnails")
        self._button_row(g, "trash", "Clear thumbnail cache",
                         "Deletes generated thumbnails; they are rebuilt as you browse.",
                         "Clear cache", self._clear_thumb_cache, kind="error",
                         btn_icon="trash", kw="clear cache thumbnails")
        self._button_row(g, "view_icons", "Clear icon cache",
                         "Forget cached file icons and file-type lookups; they reload "
                         "from your system icon theme.",
                         "Clear icons", self._clear_icon_cache, btn_icon="refresh",
                         kw="clear icon cache mime")

    def _clear_icon_cache(self):
        fileicons.clear_cache()
        try:
            from dasma.files import filetypes
            filetypes.clear_mime_cache()
        except Exception:  # noqa: BLE001
            pass
        self.win._retheme()
        self.win.toast.say("Icon cache cleared")

    def _rebuild_engine(self):
        """Compile core/fscore/fs_helper.cpp again, then use it from the next folder opened."""
        import subprocess
        from dasma.config import APP_ROOT
        script = APP_ROOT / "dasma" / "core" / "fscore" / "build.sh"
        self.win.toast.say("Rebuilding folder engine…")
        try:
            r = subprocess.run(["bash", str(script), "build"], capture_output=True,
                               text=True, timeout=180)
            ok = r.returncode == 0
            msg = "Folder engine rebuilt" if ok else \
                (r.stdout.strip() or r.stderr.strip() or "Build failed")[:160]
        except (OSError, subprocess.SubprocessError) as e:
            ok, msg = False, str(e)[:160]
        if ok:
            fsclient._base = None
        self.win.toast.say(msg)
        self.sync()

    # ── About ────────────────────────────────────────────────────────────
    def _build_about(self):
        w = self.win
        self._area("About", "info",
                   "Versions, where your settings live, and a way to start over.")
        self._tab("About", "info")
        g = self._group("Dasma", "info")
        self._info_row(g, "info", "Version", "Material 3 Expressive file manager.",
                       get=lambda: str(getattr(dasma, "__version__", "?")),
                       kw="version about dasma")
        self._info_row(g, "info", "Qt / PyQt", "",
                       get=lambda: f"{QT_VERSION_STR} / {PYQT_VERSION_STR}", kw="qt version")
        self._info_row(g, "terminal", "Python", "",
                       get=lambda: sys.version.split()[0], kw="python version")
        self._info_row(g, "palette", "Colour preset", "",
                       get=lambda: theme.name, kw="theme preset current")
        self._info_row(g, "palette", "System icon theme",
                       "Detected from your desktop configuration.",
                       get=lambda: fileicons.detected_theme_info(), kw="icon theme detected")
        cfg = Path(w.settings.fileName())
        self._button_row(g, "settings", "Settings file", str(cfg), "Open folder",
                         lambda: QDesktopServices.openUrl(
                             QUrl.fromLocalFile(str(cfg.parent))),
                         btn_icon="folder", kw="config settings file folder")

        self._tab("Reset", "refresh")
        g = self._group("Start over", "refresh")
        self._button_row(g, "palette", "Reset appearance",
                         "Back to the Expressive preset, standard density, full opacity.",
                         "Reset look", lambda: (self._reset_design(),
                                                self.win.settings.remove("density"),
                                                self._set_theme_name("Expressive"),
                                                w.set_ui_opacity(100), self.sync()),
                         btn_icon="refresh", kw="reset appearance theme defaults")
        self._button_row(g, "keyboard", "Reset shortcuts",
                         "Every key back to its default combination.",
                         "Reset keys", lambda: w.store.reset(),
                         btn_icon="refresh", kw="reset shortcuts keys defaults")
        self._button_row(g, "delete_forever", "Reset all settings",
                         "Puts every option, shortcut and layout value back to its default "
                         "and restarts the app.",
                         "Reset everything…", self._reset_everything, kind="error",
                         btn_icon="delete_forever", kw="reset everything factory defaults")

    def _reset_everything(self):
        from dasma.widgets import prompt
        if not prompt.ask_confirm(
                self, "Reset all settings?",
                "Every option, shortcut and layout value goes back to its default, "
                "then Dasma restarts. Your files are not touched.",
                ok="Reset everything", danger=True, icon="refresh"):
            return
        self.win.settings.clear()
        self.win.settings.sync()
        system.restart_app()

    # ═══════════════════════ refresh ═════════════════════════════════════
    def sync(self):
        """Put the live values into every control (window calls this on open)."""
        for put, read in self._binds:
            try:
                put(read())
            except Exception:  # noqa: BLE001 — one odd value must not break Settings
                pass
        self._sync_shortcuts()
        self._after_toggle()
