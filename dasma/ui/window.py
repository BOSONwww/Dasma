"""The main window.

Contains: FileManager — builds the layout (sidebar + one or two panes + preview + Tools tab), the toolbar
buttons, split view, active-pane handling, context menus, clipboard / trash / rename / new item,
Quick Look and mini-player wiring, keyboard shortcuts (`_build_actions`), event filters.
Send this file for: window-level behaviour, context menus, file operations, split view, toolbar.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import unquote

from PyQt6.QtCore import (
    QEvent, QMimeData, QObject, QRunnable, QSettings, QThreadPool, QTimer,
    QUrl, Qt, pyqtSignal,
)
from PyQt6.QtCore import QItemSelection, QItemSelectionModel
from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPainterPath
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QHBoxLayout, QLineEdit,
    QMainWindow, QMenu, QPlainTextEdit, QSizePolicy, QSplitter,
    QTextEdit, QVBoxLayout, QWidget,
)

from dasma.core import archives, openwith
from dasma.browse.pane import BrowserPane
from dasma.config import APP_ID
from dasma.core.contextmenus import group_keys, menu_key
from dasma.core.fileop_worker import FileOpWorker
from dasma.core.fileops import Progress, trash_dir, unique_dest
from dasma.files.archive_model import ARCHIVE_MIME
from dasma.browse import search_engine
from dasma.files import model as files_model
from dasma.files.thumbnails import set_thumb_policy
from dasma.files.delegates import ICON_BOX, ICON_MAX, ICON_MIN, ICON_STEP
from dasma.files.filetypes import mime_name_for
from dasma.files.roles import PATH_ROLE
from dasma.files.views import FileListView
from dasma.style.icons import mat, mat_icon
from dasma.ui.preview_panel import PreviewPanel
from dasma.quicklook.common import QL_AUDIO
from dasma.style.designprefs import apply_saved_design
from dasma.core.shortcuts import SHORTCUTS, ShortcutStore
from dasma.ui.sidebar import Sidebar, TOOLS_PATH
from dasma.ui.properties import (  # noqa: E402 - one Properties system for every variant
    ArchivePropertiesDialog as _ArchivePropertiesDialog,
    DrivePropertiesDialog, PropertiesDialog, is_mount_root,
)
from dasma.core import system
from dasma.core.system import spawn, terminal_in
from dasma.core.formatting import human_size
from dasma.style import depth
from dasma.style import expressive as ex
from dasma.style.theme import DESIGN_DEFAULT, DESIGN_LIMITS, R, build_qss, col, theme, ui_font
from dasma.core.opener import open_path
from dasma.widgets.buttons import HoverButton, TextButton, ToolGroup
from dasma.widgets.expressive_widgets import PillLabel
from dasma.widgets.grip import SidebarGrip
from dasma.widgets.conflict import ConflictDialog
from dasma.widgets.taskdock import TaskDock, describe_ops
from dasma.widgets import prompt
from dasma.widgets import scroll as smooth
from dasma.core import tabs as tabmod
from dasma.core.tabs import TabState
from dasma.widgets.tabstrip import TabStrip
from dasma.widgets.toast import Toast
from dasma.widgets.toolbar_popups import MenuPopup, ViewPopup


ITEM_GAP_STEP, ITEM_GAP_MAX = 4, 64


_WATCHED = frozenset((QEvent.Type.Wheel, QEvent.Type.MouseMove, QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress,
                      QEvent.Type.FocusIn))


class Panel(QFrame):
    """Main area. Default (user, 3.3.0): NO big background frame — files
    and the location bar sit directly on the window background; only the
    Places sidebar keeps its panel. Settings > Appearance > Layout can
    re-enable the framed surfaceContainerLow panel with dotted texture."""

    framed = False

    def paintEvent(self, _):
        if not self.framed:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 28, 28)
        p.setClipPath(clip)
        p.fillPath(clip, col("surface_low"))
        # dotted texture, top band only (quiet, like the reference posters)
        dot = QColor(col("on_surface_variant"))
        dot.setAlpha(13)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot)
        for yy in range(18, 130, 26):
            for xx in range(18, int(rect.width()), 26):
                p.drawEllipse(QRectF(xx, yy, 3, 3))
        # soft cookie shapes, top-right and bottom-left
        for cx, cy, size, key, alpha in ((rect.width() - 40, -30, 170, "tertiary_container", 42),
                                         (10, rect.height() - 30, 140, "container", 38)):
            c = QColor(col(key))
            c.setAlpha(alpha)
            ex.fill(p, ex.cookie_path(QRectF(cx - size / 2, cy - size / 2, size, size),
                                      lobes=9, depth=0.055), c)
        p.end()


class _ArchiveSignals(QObject):
    done = pyqtSignal(object, object)           # result, error


class _ArchiveJob(QRunnable):
    """One archive job off the UI thread (extract selected / copy-out /
    extract-to-cache for Quick Look, open, preview).  `fn(progress)` returns
    a result; progress feeds the task dock card when one is shown."""

    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.progress = Progress()
        self.signals = _ArchiveSignals()

    def cancel(self):
        self.progress.cancelled = True

    def run(self):
        try:
            self.signals.done.emit(self.fn(self.progress), None)
        except Exception as e:  # noqa: BLE001 - reported to the user as a toast
            self.signals.done.emit(None, e)


class FileManager(QMainWindow):
    ql = None                      # Quick Look overlay (created on first use)
    tools_on = False
    daemon = False              # started with --daemon
    _quitting = False
    mini_audio = None              # corner music player (created on first use)
    mini_vid = None                # corner video player (picture in picture)
    _mm_t = _kk_t = 0.0

    @property
    def mini(self):                # whichever corner player is on screen
        for m in (self.mini_audio, self.mini_vid):
            if m is not None and m.isVisible():
                return m
        return None

    def __init__(self, start: str, restore_saved_tabs: bool = False):
        super().__init__()
        self.setWindowTitle("Dasma")
        self.resize(1000, 640)
        # The surface must be created with an alpha channel for a theme's "alpha" (glass) to show through the
        # compositor, and that cannot be switched on after the window exists — so it is always on; opaque themes paint
        # every pixel themselves (the style sheet fills the whole window), so they look exactly as before.
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(460, 340)               # small windows are supported: the layout adapts (see _adapt_layout)
        self.settings = QSettings(APP_ID, APP_ID)
        if self._bool("remember_geometry", True):
            geo = self.settings.value("geometry")
            if geo:
                self.restoreGeometry(geo)
        self.mode = self.settings.value("view", "icons")
        self.show_hidden = self.settings.value("hidden", "false") == "true"
        try:
            self.icon_px = max(ICON_MIN, min(ICON_MAX, int(self.settings.value("icon_size", ICON_BOX))))
        except (TypeError, ValueError):
            self.icon_px = ICON_BOX
        self.info_fields = self._load_info_fields()                                  # "Additional Information" under file names
        self.item_gap = self._setting_int("item_gap", 0, 0, ITEM_GAP_MAX)           # Ctrl + Shift + wheel in the file area
        self.scroll_speed = self._setting_int("scroll_speed", 100, 30, 300)        # Settings window (percent)
        self.scroll_glide = self._setting_int("scroll_glide", 100, 50, 250)
        self.hidden_alpha = self._setting_int("hidden_alpha", 40, 10, 100)
        self.rename_dblclick = self.settings.value("rename_dblclick", "true") == "true"
        self.confirm_delete = self.settings.value("confirm_delete", "true") == "true"
        smooth.configure(self.scroll_speed / 100, self.scroll_glide / 100)
        files_model.set_hidden_alpha(self.hidden_alpha / 100)
        self._settings_dlg = None
        self.menu_colors = self._load_menu_colors()           # per-entry icon colours chosen in Settings
        self.menu_off = self._load_menu_off()                 # right-click entries switched off in Settings
        self._menu_group = "item"                             # which right-click menu is being built
        self.store = ShortcutStore()
        self.undo_stack: list[dict] = []      # {"label", "ops"}: ops that reverse a finished file operation
        self.redo_stack: list[dict] = []
        self._sel_size_cache: tuple = ((), "")
        self._view_popup = None      # popups are built on first use (faster start-up)
        self._menu_popup = None

        # ── layout ──
        root = QWidget()
        self.setCentralWidget(root)
        h = QHBoxLayout(root)
        h.setContentsMargins(8, 8, 8, 8)
        h.setSpacing(8)
        self.sidebar = Sidebar(self.settings)
        self.sidebar.setFixedWidth(184)
        h.addWidget(self.sidebar)
        self.main_frame = self.settings.value("appearance/main_frame", "false") == "true"
        self.panel = Panel()
        self.panel.framed = self.main_frame
        self.panel.setObjectName("panel")
        self.panel.setStyleSheet("QFrame#panel { background: transparent; border: none; }")
        h.addWidget(self.panel, 1)
        self.ql = None
        self._mm_t = self._kk_t = 0.0
        self.tools_on = False
        self.tools = None                         # the Tools page is built the first time it is opened
        self._root_lay = h
        pv = QVBoxLayout(self.panel)
        pv.setContentsMargins(8, 8, 8, 6)
        pv.setSpacing(6)

        # one pane now; the second one is created the first time split view is switched on
        self.pane1 = BrowserPane(self)
        self.pane2: BrowserPane | None = None
        self.panes: list[BrowserPane] = [self.pane1]
        self.active: BrowserPane = self.pane1
        self.pane_split = QSplitter(Qt.Orientation.Horizontal)
        self.pane_split.setHandleWidth(6)
        self.pane_split.setChildrenCollapsible(False)
        self.pane_split.addWidget(self.pane1)
        self.preview = PreviewPanel()
        self.preview.hide()
        if self.settings.value("preview_visible", "false") == "true":
            self.preview.show()
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setHandleWidth(6)
        self.split.setChildrenCollapsible(False)
        self.split.addWidget(self.pane_split)
        self.split.addWidget(self.preview)
        self.split.setStretchFactor(0, 1)
        self.split.setSizes([680, 280])
        self.tabbar = TabStrip()                  # sits right under the search bar of the active pane
        self.tabs: list[TabState] = [TabState(start)]      # one entry per tab; the strip only draws them
        self._cur_tab = 0
        self._closed_tabs: list[TabState] = []             # for "Reopen closed tab"
        self._tab_lock = False
        self.tabbar.add_tab(self.tabs[0].title(), start, self.tabs[0].icon())
        self.tabbar.currentChanged.connect(self._tab_changed)
        self.tabbar.closeRequested.connect(self.close_tab)
        self.tabbar.newRequested.connect(lambda: self.new_tab())
        self.tabbar.moved.connect(self._tab_moved)
        self.tabbar.contextRequested.connect(self._tab_menu)
        self.tabbar.filesDropped.connect(self._tab_drop)
        pv.addWidget(self.split, 1)
        self.status = PillLabel("", "secondary_container", "on_secondary_container")
        self.status.setObjectName("statusbar")
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.status.setContentsMargins(0, 0, 0, 0)
        self.status.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.status.setStyleSheet("border:none;")
        self.status.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.status.setMinimumWidth(0)
        self._adapt_state = ("wide", "wide", "wide")           # (places, preview, split) — only changes act, see _adapt_layout
        self._adapt_timer = QTimer(self, singleShot=True, interval=45)
        self._adapt_timer.timeout.connect(self._adapt_layout)
        pv.addWidget(self.status, 0, Qt.AlignmentFlag.AlignLeft)
        self._status_timer = QTimer(self, singleShot=True, interval=80)
        self._status_timer.timeout.connect(self._do_status)
        self._status_poll = QTimer(self, interval=1500)          # also catches search results arriving
        self._status_poll.timeout.connect(self._do_status)
        self._status_poll.start()
        self._build_right_group()
        self.pane1.row.addWidget(self.grp_right)
        self.toast = Toast(self.panel)
        self.taskdock = TaskDock(self.panel)                                # progress cards (copy / extract …)
        # (3.2: FAB and floating selection toolbar deleted at the user's
        # request — their actions live in the context menu / shortcuts.)
        self.store.conflict.connect(self.toast.say)

        # ── wiring ──
        self.sidebar.navigate.connect(self.navigate)
        self.sidebar.mount_requested.connect(self.mount_device)
        self.sidebar.tools_requested.connect(self._tools_clicked)
        self.sidebar.new_tab_requested.connect(lambda p: self.new_tab(p, background=True))
        self.sidebar.zoom_requested.connect(self._sidebar_zoom)
        self.grip = SidebarGrip(self.centralWidget(), self.sidebar)       # drag the edge of Places to resize it
        self.grip.resized.connect(self._sidebar_resize)
        self.grip.finished.connect(lambda w: self.settings.setValue("appearance/sidebar_w", int(w)))
        self.grip.reset.connect(self._sidebar_reset_width)
        self.sidebar.context_requested.connect(self._sidebar_menu)
        self.sidebar.files_dropped.connect(self._sidebar_drop)
        self.sidebar.message.connect(self.toast.say)
        self.preview_timer = QTimer(self, singleShot=True, interval=140)
        self.preview_timer.timeout.connect(self._update_preview)
        self._hook_pane(self.pane1)
        self._place_tabbar()
        self._build_actions()
        # keyboard path (4.8 BUG-6): Places -> nav -> location -> search ->
        # sort/view/split/menu -> tabs -> files, then it wraps
        _tab_chain = [self.sidebar, self.pane1.b_back, self.pane1.b_fwd,
                      self.pane1.b_up, self.pane1.path, self.pane1.b_search,
                      self.b_sort, self.b_view, self.b_split, self.b_menu,
                      self.tabbar, self.pane1.list, self.pane1.tree]
        for _i in range(len(_tab_chain) - 1):
            QWidget.setTabOrder(_tab_chain[_i], _tab_chain[_i + 1])
        self._style_status()
        theme.changed.connect(self._retheme)
        theme.opacity_changed.connect(self._reopacity)
        QTimer.singleShot(0, self.apply_design)
        # follow the system palette live (qt6ct / portal / KDE switch while we run)
        self._pal_timer = QTimer(self, singleShot=True, interval=150)
        self._pal_timer.timeout.connect(theme.refresh_system)
        self._app_filter(self.isVisible())

        self._update_view_button()
        self.apply_prefs()
        self.pane1.navigate(start)
        if restore_saved_tabs:
            try:
                saved_tabs = json.loads(str(self.settings.value("saved_tabs", "[]")))
            except (TypeError, ValueError):
                saved_tabs = []
            seen = {os.path.normpath(start)}
            try:
                pins = json.loads(str(self.settings.value("pinned_tabs", "[]")))
            except (TypeError, ValueError):
                pins = []
            pinned_paths = {os.path.normpath(str(p)) for p in pins if isinstance(p, str)}
            for saved_path in saved_tabs:
                path = os.path.abspath(str(saved_path)) if saved_path else ""
                if path and (os.path.isdir(path) or archives.split_virtual(path)) \
                        and os.path.normpath(path) not in seen:
                    seen.add(os.path.normpath(path))
                    self.new_tab(path, background=True)
            for t in list(self.tabs):
                if os.path.normpath(t.path) in pinned_paths:
                    self.pin_tab(self.tabs.index(t), True)
        self.pane1.list.setFocus()
        if self.settings.value("split_on_start", "false") == "true":
            QTimer.singleShot(0, lambda: self.b_split.setChecked(True))

    # ── toolbar buttons that belong to the window (not to one pane) ─────────
    def _build_right_group(self):
        """The top bar's control cluster (3.4.0 redesign, user): exactly one
        sort entry point — the sort pill, which opens the one Sort & view
        popup — then a view toggle, split and menu.  The eye button and the
        second sort entry (view arrow + Sort By row) are deleted; hidden
        files live in the popup, the hamburger menu, context menu, Ctrl+H.
        Flat circular hover states, no lines, no shadow."""
        self.grp_right = ToolGroup()
        rh = QHBoxLayout(self.grp_right)
        rh.setContentsMargins(4, 4, 4, 4)
        rh.setSpacing(2)
        self.b_sort = TextButton("sort", "Name ↑", 32)
        self.b_sort.setAccessibleName("Sort & view")
        self.b_view = HoverButton("view_icons", 18, 32, 32, radius=16, bg=None)
        self.b_split = HoverButton("preview", 18, 32, 32, radius=16, bg=None)
        self.b_split.setCheckable(True)
        self.b_menu = HoverButton("menu", 18, 32, 32, radius=16, bg=None)
        rh.addWidget(self.b_sort)
        rh.addWidget(self.b_view)
        rh.addWidget(self.b_split)
        rh.addWidget(self.b_menu)
        self.b_sort.clicked.connect(self._open_view_popup)
        self.b_view.clicked.connect(lambda: self.set_mode("details" if self.mode == "icons" else "icons"))
        self.b_split.toggled.connect(self.toggle_split)
        self.b_menu.clicked.connect(self._open_menu_popup)
        for b, tip in ((self.b_view, "Switch view"), (self.b_split, "Split view"),
                       (self.b_menu, "Menu")):
            b.setAccessibleName(tip)
        self._sync_top_controls()

    _SORT_LABELS = {"name": "Name", "size": "Size", "modified": "Date", "date": "Date",
                    "created": "Created", "type": "Type", "permissions": "Permissions",
                    "owner": "Owner", "group": "Group"}

    def _sync_top_controls(self):
        """Keep the Sort label + hidden toggle honest after any change."""
        if not hasattr(self, "b_sort"):
            return
        px = None
        if getattr(self, "active", None) is not None:
            px = self.active.aproxy if self.active.archive_path else self.active.proxy
        if px is not None:
            label = self._SORT_LABELS.get(getattr(px, "sort_key", "name"), "Name")
            self.b_sort.set_text(f"{label} {'↑' if px.ascending else '↓'}")
        if getattr(self, "_view_popup", None) is not None:
            self._view_popup.set_hidden(bool(getattr(self, "show_hidden", False)))

    def _get_view_popup(self) -> "ViewPopup":
        if self._view_popup is None:
            vp = ViewPopup(self)
            vp.mode_changed.connect(self.set_mode)
            vp.sort_changed.connect(lambda k, a: self.set_sort(k, a))
            vp.folders_first_changed.connect(self.set_folders_first)
            vp.hidden_last_changed.connect(self.set_hidden_last)
            vp.group_changed.connect(self.set_group)
            vp.hidden_toggled.connect(self.set_hidden)
            vp.info_changed.connect(self.set_info_fields)
            vp.set_info(self.info_fields)
            vp.closed.connect(lambda: self.grp_right.set_active(False))
            self._view_popup = vp
        return self._view_popup

    def _get_menu_popup(self) -> "MenuPopup":
        if self._menu_popup is None:
            mp = MenuPopup(self, self.store)
            mp.closed.connect(lambda: self.grp_right.set_active(False))
            mp.settings_requested.connect(self.show_settings)
            mp.new_folder_requested.connect(lambda: self.new_item(True))
            mp.new_file_requested.connect(lambda: self.new_item(False))
            mp.terminal_requested.connect(self.open_terminal)
            mp.hidden_toggled.connect(self.set_hidden)
            mp.preview_toggled.connect(self.set_preview)
            mp.keep_toggled.connect(self.set_keep_running)
            mp.set_keep(self.keep_running)
            mp.theme_chosen.connect(self._set_theme)
            mp.set_hidden(self.show_hidden)
            mp.set_preview(self.preview.isVisible())
            self._menu_popup = mp
        return self._menu_popup

    def _open_view_popup(self):
        vp = self._get_view_popup()
        px = self.active.aproxy if self.active.archive_path else self.active.proxy
        vp.sync(self.mode, px.sort_key, px.ascending, px.folders_first, px.hidden_last, px.grouped)
        vp.set_hidden(self.show_hidden)
        vp.set_info(self.info_fields)
        self.grp_right.set_active(True)
        vp.show_below(self.b_sort, right_pad=30)

    def _open_menu_popup(self):
        mp = self._get_menu_popup()
        self.grp_right.set_active(True)
        mp.show_below(self.b_menu, right_pad=26)

    def _set_theme(self, name: str):
        theme.set(name)
        self.settings.setValue("theme", name)
        apply_saved_design(self.settings)
        self._retheme()
        if self._menu_popup is not None:
            self._menu_popup.sync_theme()

    def themes_changed(self):
        """Theme list changed (menu popup rebuild)."""
        if self._menu_popup is not None:
            self._menu_popup.rebuild_themes()

    # ── actions / shortcuts ─────────────────────────────────────────────────
    def _build_actions(self):
        self.acts: dict[str, QAction] = {}
        table = {
            "back": lambda: self.active.go_back(), "forward": lambda: self.active.go_forward(),
            "up": lambda: self.active.go_up(),
            "home": lambda: self.navigate(str(Path.home())),
            "refresh": self.refresh, "focus_path": lambda: self.active.focus_path(),
            "search": lambda: self.active.search_shortcut(),
            "view_icons": lambda: self.set_mode("icons"),
            "view_details": lambda: self.set_mode("details"),
            "hidden": lambda: self.set_hidden(not self.show_hidden),
            "groups": lambda: self.set_group(not self.active.proxy.grouped),
            "split": lambda: self.b_split.setChecked(not self.b_split.isChecked()),
            "preview": lambda: self.set_preview(not self.preview.isVisible()),
            "terminal": self.open_terminal, "select_all": lambda: self.current_view().selectAll(),
            "copy": lambda: self.clip_set(False), "cut": lambda: self.clip_set(True),
            "paste": self.paste, "rename": self.rename_selected,
            "new_folder": lambda: self.new_item(True), "trash": self.trash_selected,
            "delete_perm": self.delete_selected, "properties": self.show_properties,
            "undo": self.undo, "redo": self.redo,
            "new_tab": lambda: self.new_tab(), "close_tab": lambda: self.close_tab(self._cur_tab),
            "reopen_tab": self.reopen_tab,
            "next_tab": lambda: self._step_tab(1), "prev_tab": lambda: self._step_tab(-1),
            "invert_sel": self.invert_selection, "select_pattern": self.select_pattern,
            "content_search": self.content_search, "recent": self.show_recent,
            "connect_server": self.connect_server, "mount_drive": self.mount_drive,
            "settings": self.show_settings,
        }
        for n in range(1, 10):                       # Alt+1 … Alt+9 jump to a tab (Alt+9 = the last one)
            a = QAction(f"Tab {n}", self)
            a.setShortcut(f"Alt+{n}")
            a.triggered.connect(lambda _=False, n=n: self.goto_tab(len(self.tabs) - 1 if n == 9 else n - 1))
            self.addAction(a)
        quit_act = QAction("Quit", self)
        quit_act.setShortcut("Ctrl+Q")
        quit_act.triggered.connect(self.quit_app)
        self.addAction(quit_act)
        for sid, label, _ in SHORTCUTS:
            a = QAction(label, self)
            a.triggered.connect(lambda _=False, f=table[sid], sid=sid: self._run_shortcut(sid, f))
            self.addAction(a)
            self.store.attach(sid, a)
            self.acts[sid] = a

    # ── what the active pane says (so the file operations below stay simple) ─
    @property
    def cwd(self) -> str:
        return self.active.cwd

    def current_view(self):
        return self.active.current_view()

    def selected_paths(self) -> list[str]:
        return self.active.selected_paths()

    def in_trash(self) -> bool:
        return self.active.in_trash()

    def navigate(self, path: str, push=True):
        if self.tools_on:
            self.show_tools(False)
        self.active.navigate(path, push)

    # ── Tools tab ───────────────────────────────────────────────────────────
    def _tools_clicked(self):
        if self.tools_on:
            self.tools.show_home()
        else:
            self.show_tools(True)

    def show_tools(self, on: bool):
        """Swap the whole file area (search bar, folders, preview) for the Tools page."""
        if on == self.tools_on:
            return
        if on and self.tools is None:
            from dasma.tools.page import ToolsPage
            self.tools = ToolsPage(self)
            self._root_lay.addWidget(self.tools, 1)
        self.tools_on = on
        self.panel.setVisible(not on)
        if self.tools is not None:
            self.tools.setVisible(on)
        if on:
            self.sidebar.select_path(TOOLS_PATH)
            self.tools.enter()
            self.setWindowTitle("Tools — Dasma")
        else:
            self._sync_chrome()
            self.active.current_view().setFocus()

    def refresh(self):
        self.sidebar.rebuild(force=True)
        self.active.refresh()

    def paintEvent(self, e):
        """The window background: the theme's `frame` colour, see-through by the theme's `alpha` (1 = solid)."""
        p = QPainter(self)
        c = QColor(theme.q["frame"])
        c.setAlphaF(max(0.0, min(1.0, theme.d["alpha"] * theme.opacity)))
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.fillRect(self.rect(), c)
        d = depth.strength()
        if d > 0 and getattr(self, "panel", None) is not None and self.panel.isVisible():
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)     # the file panel floats on a soft shadow
            g = self.panel.geometry()
            tl = self.panel.mapTo(self, g.topLeft() - g.topLeft())
            dpr = self.devicePixelRatioF()
            pl, m = depth.plate("card", g.width(), g.height(), dpr, R(12) * 1.0, QColor(0, 0, 0), QColor(0, 0, 0), d)
            p.drawPixmap(tl.x() - m, tl.y() - m, pl)

    def apply_design(self):
        """Spacing, sizes and the sidebar side from the theme's design."""
        d = theme.d
        h = self.centralWidget().layout()
        h.setContentsMargins(d["gap"], d["gap"], d["gap"], d["gap"])
        h.setSpacing(d["gap"])
        self.sidebar.setFixedWidth(d["sidebar_w"])
        right = d["sidebar_side"] == "right"
        want = h.count() - 1 if right else 0
        if h.indexOf(self.sidebar) != want:
            h.removeWidget(self.sidebar)
            h.insertWidget(want, self.sidebar) if not right else h.addWidget(self.sidebar)
        pv = self.panel.layout()
        pv.setContentsMargins(d["pad"], d["pad"], d["pad"], max(2, d["pad"] - 2))
        pv.setSpacing(max(2, d["pad"] - 2))
        t = min(d["tool_h"], 34)          # slim top bar, never bulky
        ic = max(12, round(t * 0.58))
        for b in (self.b_view, self.b_split, self.b_menu):
            b.setFixedSize(t, t)
            b.isize = ic
        for p in self.panes:
            p.apply_design()
        self.sidebar.doItemsLayout()
        self.sidebar.viewport().update()
        if getattr(self, "grip", None) is not None:
            self.grip.place()
        self.update()

    def _sidebar_resize(self, w: int):
        lo, hi = DESIGN_LIMITS["sidebar_w"]
        hi = min(hi, max(lo, self.width() - 420))   # never starve the panel
        w = max(lo, min(hi, int(w)))
        if w == theme.d["sidebar_w"]:
            return
        theme.d["sidebar_w"] = w
        self.sidebar.setFixedWidth(w)
        self.grip.place()
        self.sidebar.viewport().update()

    def _sidebar_reset_width(self):
        self._sidebar_resize(DESIGN_DEFAULT["sidebar_w"])
        self.settings.remove("appearance/sidebar_w")

    def _sidebar_zoom(self, steps: int):
        """Ctrl + wheel over Places: taller / shorter rows (the space between the folders)."""
        lo, hi = DESIGN_LIMITS["row_h"]
        h = max(lo, min(hi, theme.d["row_h"] + 2 * steps))
        if h == theme.d["row_h"]:
            return
        theme.d["row_h"] = h
        self.settings.setValue("appearance/row_h", h)
        self.sidebar.doItemsLayout()
        self.sidebar.viewport().update()
        self.toast.say(f"Places row height: {h} px")

    def _toolbar_zoom(self, steps: int):
        """Ctrl + wheel over the location bar / toolbar: taller or shorter buttons and address bar."""
        lo, hi = DESIGN_LIMITS["tool_h"]
        h = max(lo, min(hi, theme.d["tool_h"] + 2 * steps))
        if h == theme.d["tool_h"]:
            return
        theme.d["tool_h"] = h
        self.settings.setValue("appearance/tool_h", h)
        self.apply_design()
        self.toast.say(f"Toolbar height: {h} px")

    @staticmethod
    def _apply_app_qss():
        """Set the application style sheet — only when it really differs.  Every window listens to the theme and
        they all ask for the same sheet; applying it once is enough (each application re-polishes every widget)."""
        app, qss = QApplication.instance(), build_qss()
        if app.styleSheet() != qss:
            app.setStyleSheet(qss)

    def _reopacity(self):
        """Window opacity moved: new sheet + repaint, nothing else (no relayout, no cache rebuild)."""
        self._apply_app_qss()
        self._style_status()
        for p in self.panes:
            p.list.viewport().update()
            p.tree.viewport().update()
        self.update()

    def _retheme(self):
        self._apply_app_qss()
        self._style_status()
        self.apply_design()
        for p in self.panes:
            p.list.viewport().update()
            p.tree.viewport().update()

    # ── split view ──────────────────────────────────────────────────────────
    def toggle_split(self, on: bool):
        if on == (len(self.panes) > 1):
            return
        self.settings.setValue("split_on_start", "true" if on else "false")
        if on:
            if self.pane2 is None:
                self.pane2 = BrowserPane(self)
                self._hook_pane(self.pane2)
                self.pane_split.addWidget(self.pane2)
                self.apply_prefs()
            self.pane2.show()
            self.pane2.apply_design()
            self.pane2.navigate(self.pane1.cwd)          # starts where you are, then goes its own way
            self.panes = [self.pane1, self.pane2]
            self.pane1.row.removeWidget(self.grp_right)
            self.pane2.row.addWidget(self.grp_right)
            self.grp_right.show()
            self.pane_split.setSizes([1000, 1000])
            self.set_active(self.pane2)
            self.pane2.list.setFocus()
        else:
            keep = self.active
            if keep is self.pane2:                       # closing the left one: the right one's folder stays
                self.pane1.navigate(self.pane2.cwd)
            self.pane2.stop_search(focus=False)
            self.pane2.hide()
            self.panes = [self.pane1]
            self.pane2.row.removeWidget(self.grp_right)
            self.pane1.row.addWidget(self.grp_right)
            self.grp_right.show()
            self.active = self.pane1
            self._place_tabbar()
            self._mark_active()
            self._sync_chrome()
            self.pane1.current_view().setFocus()
        self.b_split.blockSignals(True)
        self.b_split.setChecked(on)
        self.b_split.blockSignals(False)
        self._adapt_layout(force=True)

    def set_active(self, pane: "BrowserPane"):
        if pane is self.active:
            return
        self.active = pane
        self._mark_active()
        self._sync_chrome()
        self._place_tabbar()
        self.update_status()

    def _mark_active(self):
        split = len(self.panes) > 1
        for p in self.panes:
            p.set_inactive(split and p is not self.active)

    def _sync_chrome(self):
        """Sidebar highlight, title and preview follow the active pane."""
        p = self.active
        if p.cwd:
            self.sidebar.select_path(os.path.dirname(p.archive_path) if p.archive_path else p.cwd)
            self._update_title()
        self._update_preview()

    def _pane_of(self, w) -> "BrowserPane | None":
        while w is not None:
            if isinstance(w, BrowserPane):
                return w
            w = w.parentWidget() if isinstance(w, QWidget) else None
        return None

    # ── small windows ───────────────────────────────────────────────────────
    PLACES_MIN, PREVIEW_MIN, SPLIT_MIN = 700, 940, 780          # window widths below which things make room
    HYST = 40                                                   # so a window sitting on the edge does not flicker

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._adapt_timer.start()                               # once per pause in the drag, not per pixel

    def _adapt_layout(self, force: bool = False):
        """Make room when the window is small: Places gets narrower below ~700 px (it stays visible), the preview panel below ~940 px and two
        panes stack on top of each other below ~780 px.  Nothing is saved — widening the window brings it all back."""
        w = self.width()
        old = self._adapt_state

        def pick(prev, limit):
            # hysteresis: enter narrow below limit, leave above limit+HYST
            return "narrow" if w < limit + (self.HYST if prev == "narrow" else 0) else "wide"
        st = (pick(old[0], self.PLACES_MIN), pick(old[1], self.PREVIEW_MIN), pick(old[2], self.SPLIT_MIN))
        narrow_places, narrow_prev, narrow_split = (x == "narrow" for x in st)
        full = theme.d["sidebar_w"]                             # Places never disappears: it only gets narrower
        if w >= 1600:
            full = max(full, 220)                               # keep proportion at fullscreen (D28)
        # sidebar width grows GRADUALLY out of the icon rail (68@760 ->
        # full@1100) so the file panel never shrinks while the window
        # grows (5.5.0 audit: 735->760 jumped panel 637->494)
        if w < 760:
            side_w = 68
        elif w < 1100:
            side_w = int(68 + (full - 68) * (w - 760) / 340)
        else:
            side_w = full
        if self.sidebar.width() != side_w:
            self.sidebar.setFixedWidth(side_w)
        if st == old and not force:
            return
        self._adapt_state = st
        # compact toolbar: drop the least essential buttons before anything clips
        compact = w < 820
        tiny = w < 580
        for pane in self.panes:
            pane.b_up.setVisible(theme.d["up_btn"] >= 1 and not compact)
        split = len(self.panes) > 1
        self.b_sort.setVisible(w >= (980 if split else 700))
        self.b_split.setVisible(not tiny and not (split and w < 900))
        if self.settings.value("preview_visible", "false") == "true":
            self.preview.setVisible(not narrow_prev)
            if not narrow_prev:
                self._update_preview()
        panel_w = self.panel.width() if hasattr(self, "panel") else w
        orient = Qt.Orientation.Vertical if (len(self.panes) > 1
                    and (narrow_split or panel_w < 640)) else Qt.Orientation.Horizontal
        if self.pane_split.orientation() != orient:
            self.pane_split.setOrientation(orient)
            self.pane_split.setSizes([1000, 1000])

    # ── tabs (each tab remembers a folder; the active pane shows the current one) ──
    def _sync_tabbar_visibility(self):
        """No always-open tab (4.2.0): with a single tab the strip is
        hidden entirely — it appears only when the user opens a new tab
        and hides again when back to one.  Layout reflows via the
        pane layout, so no space is wasted."""
        self.tabbar.setVisible(len(self.tabs) > 1)

    def _place_tabbar(self):
        """The tab strip lives directly under the active pane's search bar."""
        pane = self.active
        lay = pane.layout()
        if self.tabbar.parentWidget() is not pane:
            lay.insertWidget(1, self.tabbar)
        self._sync_tabbar_visibility()

    @property
    def _tab_paths(self) -> list[str]:
        return [t.path for t in self.tabs]

    def _titles(self):
        """Tab titles; two tabs with the same folder name also show the parent folder."""
        names = [t.title() for t in self.tabs]
        for i, t in enumerate(self.tabs):
            icon = "archive" if archives.split_virtual(t.path) else t.icon()
            if names.count(names[i]) > 1:
                parent = Path(t.path).parent.name or "/"
                self.tabbar.set_text(i, f"{names[i]} — {parent}", t.path, icon)
            else:
                self.tabbar.set_text(i, names[i], t.path, icon)

    def _capture_tab(self, i: int | None = None):
        i = self._cur_tab if i is None else i
        if 0 <= i < len(self.tabs):
            tabmod.capture(self.tabs[i], self.active)

    def _show_tab(self, i: int):
        """Make tab i the visible one (its folder, history, scroll position and selection come back)."""
        self._cur_tab = i
        if self.tools_on:
            self.show_tools(False)
        state = self.tabs[i]
        if archives.split_virtual(state.path):
            pane = self.active
            if state.history and 0 <= state.hidx < len(state.history):
                pane.history, pane.hidx = list(state.history), state.hidx
                if pane.history[pane.hidx] != state.path:
                    pane.history = pane.history[: pane.hidx + 1] + [state.path]
                    pane.hidx = len(pane.history) - 1
                pane.navigate(state.path, push=False)
            else:
                pane.history, pane.hidx = [], -1
                pane.navigate(state.path)
            if state.scroll or state.selection:
                pane.restore_view(state.scroll, state.selection)
        else:
            tabmod.apply(state, self.active)
        self._titles()

    def new_tab(self, path: str | None = None, background: bool = False, state: TabState | None = None):
        """Open a tab.  background=True (middle click on a folder) keeps the current tab in front."""
        if state is None:
            if path is None:
                default_location = self.settings.value("new_tab_location", "current")
                path = str(Path.home()) if default_location == "home" else (self.cwd or str(Path.home()))
            state = TabState(path)
        self._capture_tab()
        self.tabs.append(state)
        self._tab_lock = True
        i = self.tabbar.add_tab(state.title(), state.path, state.icon(), animate=True)
        self._sync_tabbar_visibility()
        if not background:
            self.tabbar.set_current(i)
        self._tab_lock = False
        if background:
            self.tabbar.flash(i)
        else:
            self._show_tab(i)
        self._titles()

    def duplicate_tab(self, i: int):
        self._capture_tab()
        self.new_tab(state=self.tabs[i].copy())

    def pin_tab(self, i: int, on: bool):
        if not (0 <= i < len(self.tabs)) or self.tabs[i].pinned == on:
            return
        self.tabs[i].pinned = on
        self.tabbar.set_pinned(i, on)
        pinned = sum(1 for t in self.tabs if t.pinned)
        dst = pinned - 1 if on else pinned                    # pinned tabs stay together at the left
        if dst != i:
            self._tab_lock = True
            self.tabbar.move_tab(i, min(dst, len(self.tabs) - 1))
            self._tab_lock = False
        self._titles()

    def _tab_moved(self, src: int, dst: int):
        t = self.tabs.pop(src)
        self.tabs.insert(dst, t)
        if self._cur_tab == src:
            self._cur_tab = dst
        elif src < self._cur_tab <= dst:
            self._cur_tab -= 1
        elif dst <= self._cur_tab < src:
            self._cur_tab += 1

    def close_tab(self, i: int):
        if len(self.tabs) <= 1 or not (0 <= i < len(self.tabs)):
            return
        was_current = i == self._cur_tab
        if was_current:
            self._capture_tab(i)
        self._closed_tabs.append(self.tabs.pop(i))
        del self._closed_tabs[:-10]
        self._tab_lock = True
        self.tabbar.remove_tab(i)
        self._tab_lock = False
        if was_current:
            self._show_tab(min(i, len(self.tabs) - 1))
            self.tabbar.set_current(self._cur_tab)
        elif i < self._cur_tab:
            self._cur_tab -= 1
        self._sync_tabbar_visibility()
        self._titles()

    def close_other_tabs(self, keep: int):
        keep_tab = self.tabs[keep]
        for t in list(self.tabs):
            if t is not keep_tab and not t.pinned and t in self.tabs:
                self.close_tab(self.tabs.index(t))

    def close_tabs_right(self, i: int):
        for k in range(len(self.tabs) - 1, i, -1):
            if not self.tabs[k].pinned:
                self.close_tab(k)

    def reopen_tab(self):
        while self._closed_tabs:
            st = self._closed_tabs.pop()
            if os.path.isdir(st.path) or archives.split_virtual(st.path):
                st.pinned = False
                self.new_tab(state=st)
                return
        self.toast.say("No closed tab to reopen")

    def goto_tab(self, n: int):
        if 0 <= n < len(self.tabs):
            self.tabbar.set_current(n)

    def _step_tab(self, d: int):
        n = len(self.tabs)
        if n > 1:
            self.tabbar.set_current((self._cur_tab + d) % n)

    def _tab_changed(self, i: int):
        if self._tab_lock or not (0 <= i < len(self.tabs)) or i == self._cur_tab:
            return
        self._capture_tab()                                   # remember the tab we are leaving
        self._show_tab(i)

    def _tab_drop(self, i: int, paths: list, copy: bool):
        """Files dropped on a tab: move (Ctrl = copy) into that tab's folder."""
        if not (0 <= i < len(self.tabs)) or not paths:
            return
        dest = self.tabs[i].path
        if archives.split_virtual(dest or ""):
            self.toast.say("Archives are read-only — extract first, then add files")
            return
        self.drop_files(paths, dest, copy)

    def _tab_menu(self, i: int, pos):
        t = self.tabs[i]
        m = self._menu()
        self._menu_group = "tabs"
        self._add(m, "Duplicate tab", "copy", lambda: self.duplicate_tab(i))
        self._add(m, "Unpin tab" if t.pinned else "Pin tab", "bookmark",
                  lambda: self.pin_tab(i, not t.pinned))
        self._add(m, "Reopen closed tab", "restore", self.reopen_tab,
                  enabled=bool(self._closed_tabs))
        m.addSeparator()
        self._add(m, "Close tab", "close", lambda: self.close_tab(i),
                  enabled=len(self.tabs) > 1)
        self._add(m, "Close other tabs", "view_icons", lambda: self.close_other_tabs(i),
                  enabled=len(self.tabs) > 1)
        self._add(m, "Close tabs to the right", "forward",
                  lambda: self.close_tabs_right(i), enabled=i < len(self.tabs) - 1)
        self._exec_menu(m, pos)

    def _sync_tab(self, pane):
        i = self._cur_tab
        if pane is self.active and 0 <= i < len(self.tabs) and pane.cwd and not pane.search_mode:
            self.tabs[i].path = pane.cwd
            self._titles()

    # ── status bar ──────────────────────────────────────────────────────────
    def _style_status(self):
        self.status.setFont(ui_font(12, 500))
        self.status.set_roles("secondary_container", "on_secondary_container")
        self.status.update()

    def _hook_pane(self, pane: "BrowserPane"):
        """Keep the status bar and the Undo history in step with what this pane's model reports."""
        pane.fs.fileRenamed.connect(self.record_rename)
        for sig in (pane.proxy.rowsInserted, pane.proxy.rowsRemoved, pane.proxy.modelReset, pane.proxy.layoutChanged):
            sig.connect(self._kick_status)

    def _kick_status(self, *_):
        try:
            self._status_timer.start()
        except RuntimeError:                      # the window is already being torn down
            pass

    def update_status(self):
        self._status_timer.start()

    def _selection_size(self, sel: list[str]) -> str:
        key = tuple(sel)
        if self._sel_size_cache[0] == key:
            return self._sel_size_cache[1]
        total, files = 0, 0
        for p in sel[:3000]:
            split = archives.split_virtual(p)
            if split is not None and split[1]:
                info = archives.cached_info(split[0])
                e = info.entry(split[1]) if info is not None else None
                if e is not None and not e.is_dir and e.size > 0:
                    total += e.size
                    files += 1
                continue
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if not os.path.isdir(p):
                total += st.st_size
                files += 1
        out = human_size(total) if files else ""
        self._sel_size_cache = (key, out)
        return out

    def _do_status(self):
        if self.tools_on or not self.isVisible():
            return
        pane = self.active
        v = pane.current_view()
        m = v.model()
        n = m.rowCount(v.rootIndex()) if m is not None else 0
        # while searching, the pane's own status line owns the result count;
        # the window pill must not repeat it stacked underneath (D6)
        parts = [] if pane.search_mode else [f"{n} item{'s' if n != 1 else ''}"]
        if pane.archive_path and not pane.search_mode:
            parts.append("Archive · read-only" if pane.archive_error is None
                         else "Archive — can't open")
        # count + size straight from the selection ranges / row objects:
        # materialising 10k paths and lstat-ing 3000 of them made this
        # take seconds (4.8 BUG-3); the status poll runs every 1.5 s
        count, total, files = pane.selection_summary()
        if count:
            sz = human_size(total) if files else ""
            parts.append(f"{count} selected" + (f" ({sz})" if sz else ""))
        if self.status_free and pane.cwd and not pane.search_mode and os.path.isdir(pane.cwd):
            try:
                parts.append(f"{human_size(shutil.disk_usage(pane.cwd).free)} free")
            except OSError:
                pass
        self.status.setText("   ·   ".join(parts))
        self.status.setVisible(bool(parts) and getattr(self, "show_status_bar", True))

    # ── Undo / Redo of file operations ──────────────────────────────────────
    @staticmethod
    def _inverse(results) -> list[tuple]:
        """Operations that reverse the given finished operations (last one first)."""
        ops = []
        for kind, src, res in reversed(results):
            if not res and kind != "delete":
                continue
            if kind in ("copy", "copy_named", "link", "compress", "extract"):
                ops.append(("trash", str(res), ""))
            elif kind in ("move", "move_named") and str(res) != src:
                ops.append(("move_as", str(res), src))
            elif kind == "trash":
                ops.append(("restore", str(res), ""))
            elif kind == "restore":
                ops.append(("trash", str(res), ""))
            elif kind == "move_as":
                ops.append(("move_as", str(res), src))
            elif kind in ("replace_copy", "replace_move", "replace_as"):
                final, trashed = res
                ops.append(("trash", str(final), ""))
                if trashed:
                    ops.append(("restore", str(trashed), ""))
        return ops

    def _push_history(self, stack: list, label: str, ops: list):
        if ops:
            stack.append({"label": label, "ops": ops})
            del stack[:-50]

    def record_rename(self, folder: str, old: str, new: str):
        self.redo_stack.clear()
        self._push_history(self.undo_stack, f"Rename {old}",
                           [("move_as", os.path.join(folder, new), os.path.join(folder, old))])

    def _run_shortcut(self, sid: str, f):
        ql = self.ql
        if ql is not None and ql.isVisible() and ql.page is not None:      # Quick Look open: its page may want the key
            typing = isinstance(QApplication.focusWidget(), (QLineEdit, QTextEdit, QPlainTextEdit))
            if not (typing and sid in ("undo", "redo")) and ql.page.shortcut(sid):
                return
        if (self.tools_on and sid not in ("home", "terminal", "settings")) or (
                sid in ("undo", "redo") and self._text_has_focus()):
            return
        f()

    def _text_has_focus(self) -> bool:
        fw = QApplication.focusWidget()
        return (self.ql is not None and self.ql.isVisible()) or isinstance(fw, (QLineEdit, QTextEdit, QPlainTextEdit))

    def undo(self):
        if not self.undo_stack:
            self.toast.say("Nothing to undo")
            return
        e = self.undo_stack.pop()
        self._run_file_operations(e["ops"], "Undone: " + e["label"], history="redo", label=e["label"],
                                  keep=(self.undo_stack, e))

    def redo(self):
        if not self.redo_stack:
            self.toast.say("Nothing to redo")
            return
        e = self.redo_stack.pop()
        self._run_file_operations(e["ops"], "Redone: " + e["label"], history="undo", label=e["label"],
                                  keep=(self.redo_stack, e))

    def pane_navigated(self, pane: "BrowserPane"):
        self.update_status()
        self._sync_tab(pane)
        if pane is self.active:
            self.sidebar.select_path(os.path.dirname(pane.archive_path) if pane.archive_path else pane.cwd)
            self._update_title()
            self.preview.clear()

    def pane_selection_changed(self, pane: "BrowserPane"):
        self.update_status()
        if pane is self.active and self.preview.isVisible():
            self.preview_timer.start()

    def drop_files(self, paths: list, dest: str, copy: bool):
        """Files dropped on a pane (from either pane, or from outside)."""
        if archives.split_virtual(dest or ""):
            self.toast.say("Archives are read-only — extract first, then add files")
            return
        if any(archives.split_virtual(p) and archives.split_virtual(p)[1] for p in paths):
            self._extract_virtual(paths, dest)      # dragged out of an archive: copy-out
            return
        d = Path(dest)
        paths = [p for p in paths if Path(p) != d and (copy or Path(p).parent != d)]
        if paths:
            self._sidebar_drop(paths, dest, copy)

    # ── view state ──────────────────────────────────────────────────────────
    def _update_view_button(self):
        self.b_view.set_icon("view_icons" if self.mode == "icons" else "view_details")
        self.b_view.setAccessibleName("Switch to Details" if self.mode == "icons" else "Switch to Icons")

    def set_icon_size(self, px: int, save=True):
        self.icon_px = max(ICON_MIN, min(ICON_MAX, int(px)))
        for p in self._all_panes():
            p.set_icon_size(self.icon_px)
        if save:
            self.settings.setValue("icon_size", self.icon_px)

    def _load_info_fields(self) -> list:
        from dasma.files.info import KEYS
        try:
            v = json.loads(self.settings.value("info_fields", "[]") or "[]")
        except (TypeError, ValueError):
            v = []
        return [k for k in KEYS if k in v]

    def set_info_fields(self, keys, save=True):
        """Extra lines (item count / size, date, type …) under every file name in the icon view."""
        from dasma.files.info import KEYS
        self.info_fields = [k for k in KEYS if k in keys]
        for p in self._all_panes():
            p.set_info_fields(self.info_fields)
        if save:
            self.settings.setValue("info_fields", json.dumps(self.info_fields))

    def set_item_gap(self, px: int, save=True):
        self.item_gap = max(0, min(ITEM_GAP_MAX, int(px)))
        for p in self._all_panes():
            p.set_item_gap(self.item_gap)
        if save:
            self.settings.setValue("item_gap", self.item_gap)

    def zoom_spacing(self, steps: int):
        """Ctrl + Shift + wheel over the files: change the space between them (sizes stay)."""
        before = self.item_gap
        self.set_item_gap(before + steps * ITEM_GAP_STEP)
        self.toast.say(f"Space between files: {self.item_gap} px")

    def zoom_icons(self, steps: int):
        self.set_icon_size(self.icon_px + steps * ICON_STEP)

    def set_mode(self, mode: str, save=True):
        self.mode = mode
        for p in (self.pane1, self.pane2):
            if p is not None:
                p.set_mode(mode)
        self._update_view_button()
        if save:
            self.settings.setValue("view", mode)

    def _all_panes(self):
        return [p for p in (self.pane1, self.pane2) if p is not None]

    def set_sort(self, key, asc):
        for p in self._all_panes():
            p.proxy.apply_sort(key, asc)
            p.aproxy.apply_sort(key, asc)
            if p.search_mode and p.sproxy is not None:
                p.sproxy.apply_sort(key, asc)
        self.settings.setValue("sort_key", key)
        self.settings.setValue("sort_asc", "true" if asc else "false")
        self._sync_top_controls()

    def set_group(self, on: bool):
        """Show in Groups — only for the folder the active pane is showing (every folder remembers its own)."""
        p = self.active
        if p.search_mode:
            self.toast.say("Groups work inside a folder, not in search results")
            return
        if p.archive_path:
            self.toast.say("Groups work inside a folder, not inside an archive")
            return
        p.set_group(bool(on))

    def set_folders_first(self, v):
        for p in self._all_panes():
            p.proxy.apply_sort(folders_first=v)
            p.aproxy.apply_sort(folders_first=v)
            if p.search_mode and p.sproxy is not None:
                p.sproxy.apply_sort(folders_first=v)
        self.settings.setValue("folders_first", "true" if v else "false")

    def set_hidden_last(self, v):
        for p in self._all_panes():
            p.proxy.apply_sort(hidden_last=v)
            p.aproxy.apply_sort(hidden_last=v)
            if p.search_mode and p.sproxy is not None:
                p.sproxy.apply_sort(hidden_last=v)
        self.settings.setValue("hidden_last", "true" if v else "false")

    def set_main_frame(self, on: bool):
        self.main_frame = bool(on)
        self.panel.framed = self.main_frame
        self.settings.setValue("appearance/main_frame", "true" if on else "false")
        self.panel.update()
        self.update()

    def set_hidden(self, v: bool):
        self.show_hidden = v
        for p in self._all_panes():
            p._apply_filter()
            p.aproxy.set_show_hidden(v)
        self._sync_top_controls()
        if self._menu_popup is not None:
            self._menu_popup.set_hidden(v)
        self.settings.setValue("hidden", "true" if v else "false")

    # ── Settings window ─────────────────────────────────────────────────────
    def _bool(self, key: str, default: bool) -> bool:
        return str(self.settings.value(key, "true" if default else "false")).lower() == "true"

    def apply_prefs(self):
        """(Re)read the options of the Settings window that are plain values and apply them everywhere.
        Called at start-up, after a new pane is created and whenever Settings changes one of them."""
        s = self.settings
        self.single_click = self._bool("single_click", False)
        self.space_quicklook = self._bool("space_quicklook", True)
        self.remember_geometry = self._bool("remember_geometry", True)
        self.keep_running = self._bool("keep_running", True) or self.daemon      # fast start: on unless switched off
        self.title_path = self._bool("title_path", False)
        self.show_status_bar = self._bool("show_status_bar", True)
        self.status_free = self._bool("status_free", True)
        self.conflict_action = str(s.value("conflict_action", "ask"))
        for p in self._all_panes():
            p.set_single_click(self.single_click)
        numeric, case = self._bool("sort_numeric", True), self._bool("sort_case", False)
        for p in self._all_panes():
            p.proxy.set_collation(numeric, case)
            p.aproxy.set_collation(numeric, case)
            if p.sproxy is not None:
                p.sproxy.set_collation(numeric, case)
        if set_thumb_policy(self._bool("thumbs", True), self._setting_int("thumb_max_mb", 80, 5, 500),
                            self._bool("folder_thumbs", False)):
            for p in self._all_panes():
                p.proxy.reset_thumbs()
                p.aproxy.src.reset_thumbs()
                if p.sproxy is not None:
                    p.sproxy.src.reset_thumbs()
        search_engine.SEARCH_MAX = self._setting_int("search_max", 4000, 500, 50000)
        system.set_terminal(str(s.value("terminal", "")))
        self.toast.duration = self._setting_int("toast_ms", 3200, 1000, 10000)
        self.sidebar.set_show_devices(self._bool("show_devices", True))
        self.status.setVisible(self.show_status_bar)
        self._update_title()
        self._do_status()

    def _update_title(self):
        if self.tools_on:
            return
        p = self.active
        if not p.cwd:
            return
        name = p.cwd if self.title_path else (Path(p.cwd).name or "/")
        self.setWindowTitle(f"{name} — Dasma")

    def _setting_int(self, key: str, default: int, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int(self.settings.value(key, default))))
        except (TypeError, ValueError):
            return default

    def show_settings(self, area: str | None = None, tab: str | None = None):
        """Open the (non-modal) Settings window, so you can try a change in the file list while it is open."""
        if self._settings_dlg is None:
            from dasma.ui.settings_dialog import SettingsDialog
            self._settings_dlg = SettingsDialog(self)
        dlg = self._settings_dlg
        if area:
            dlg.goto_area(area, tab)
        dlg.sync()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def set_scroll(self, speed: int, glide: int):
        self.scroll_speed, self.scroll_glide = int(speed), int(glide)
        smooth.configure(self.scroll_speed / 100, self.scroll_glide / 100)
        self.settings.setValue("scroll_speed", self.scroll_speed)
        self.settings.setValue("scroll_glide", self.scroll_glide)

    def set_ui_opacity(self, pct: int):
        """Settings ▸ Window opacity: backgrounds of the whole window become see-through, text and icons do not."""
        pct = max(30, min(100, int(pct)))
        self.settings.setValue("ui_opacity", pct)
        theme.set_opacity(pct / 100)            # every window repaints itself through theme.opacity_changed

    def set_hidden_alpha(self, pct: int):
        self.hidden_alpha = int(pct)
        files_model.set_hidden_alpha(self.hidden_alpha / 100)
        for p in self._all_panes():
            p.list.viewport().update()
            p.tree.viewport().update()
        self.settings.setValue("hidden_alpha", self.hidden_alpha)

    def _set_confirm_delete(self, on: bool):
        self.confirm_delete = bool(on)
        self.settings.setValue("confirm_delete", "true" if on else "false")

    def set_rename_dblclick(self, on: bool):
        self.rename_dblclick = bool(on)
        self.settings.setValue("rename_dblclick", "true" if on else "false")

    def _load_menu_off(self) -> set:
        try:
            return {str(k) for k in json.loads(str(self.settings.value("menu_off", "[]")))}
        except (TypeError, ValueError):
            return set()

    def _save_menu_off(self):
        self.settings.setValue("menu_off", json.dumps(sorted(self.menu_off)))

    def set_menu_item(self, key: str, on: bool):
        """Settings window: show / hide one right-click entry (key like "item.rename")."""
        (self.menu_off.discard if on else self.menu_off.add)(key)
        self._save_menu_off()

    def _load_menu_colors(self) -> dict:
        try:
            d = json.loads(str(self.settings.value("menu_colors", "{}")))
            return {str(k): str(v) for k, v in d.items() if QColor(str(v)).isValid()}
        except (TypeError, ValueError, AttributeError):
            return {}

    def set_menu_color(self, key: str, color: str | None):
        """Settings window: tint one right-click entry (any colour); None puts the theme colour back."""
        if color:
            self.menu_colors[key] = QColor(color).name()
        else:
            self.menu_colors.pop(key, None)
        self.settings.setValue("menu_colors", json.dumps(self.menu_colors))

    def set_menu_group(self, group: str, on: bool):
        for key in group_keys(group):
            (self.menu_off.discard if on else self.menu_off.add)(key)
        self._save_menu_off()

    def set_keep_running(self, on: bool):
        """Fast start: after the first launch a hidden copy stays alive, so later launches open at once."""
        self.settings.setValue("keep_running", "true" if on else "false")
        for w in self.all_windows():
            w.apply_prefs()
        if self._menu_popup is not None:
            self._menu_popup.set_keep(self.keep_running)
        self.toast.say("Fast start on – the app stays loaded in the background" if on
                       else "Fast start off – closing the last window quits the app")

    def set_preview(self, on: bool):
        self.preview.setVisible(on)
        self.settings.setValue("preview_visible", "true" if on else "false")
        if self._menu_popup is not None:
            self._menu_popup.set_preview(on)
        if on:
            self._update_preview()
        else:
            self.preview.clear()

    def _update_preview(self):
        if not self.preview.isVisible():
            return
        pane = self.active
        sel = pane.selected_paths()
        if pane.archive_path and sel:
            vpath = sel[0]
            split = archives.split_virtual(vpath)
            e = pane.archive_entry(vpath) if split else None
            if len(sel) != 1 or e is None or e.is_dir or e.size > (128 << 20):
                self.preview.clear()
                return
            cache = archives.cache_path_for(split[0], split[1])
            if cache.is_file():
                self.preview.show_paths([str(cache)])
                return
            self.preview.clear()
            gen = getattr(self, "_preview_gen", 0) + 1
            self._preview_gen = gen
            job = _ArchiveJob(lambda _p: archives.extract_entry_to_cache(
                split[0], split[1], 128 << 20))
            def done(result, error, gen=gen, vpath=vpath):
                if error is None and gen == getattr(self, "_preview_gen", 0) \
                        and self.active.selected_paths() == [vpath] and self.preview.isVisible():
                    self.preview.show_paths([str(result)])
            job.signals.done.connect(done)
            self._keep_job(job)
            QThreadPool.globalInstance().start(job)
            return
        self.preview.show_paths(sel)

    def _keep_job(self, job):
        if not hasattr(self, "_archive_jobs"):
            self._archive_jobs = []
        self._archive_jobs.append(job)
        job.signals.done.connect(
            lambda *_: self._archive_jobs.remove(job) if job in self._archive_jobs else None)

    # ── context menu ────────────────────────────────────────────────────────
    def _menu(self) -> QMenu:
        from dasma.ui.context_menu import make_menu
        return make_menu(self)

    def _ctx_header_on(self) -> bool:
        # Settings > Right-click menu > "File name at the top".  Default on
        # (the header always showed); 3.5 fix: off now really removes it —
        # before, the switch only gated click-to-rename, so the name/icon
        # header could never be turned off.
        return self._bool("ctx_name_header", True)

    def _add_name_header(self, m, sel, editable=True, **kw) -> None:
        """Header card for the selection, unless switched off in Settings."""
        if not self._ctx_header_on():
            return
        m.add_header(sel, editable=editable,
                     on_rename=lambda new, p=sel[0]: self.rename_from_menu(p, new), **kw)

    def rename_from_menu(self, path: str, new: str) -> None:
        """Enter in the menu's name field: rename like the in-place editor does (a taken name opens the clash window)."""
        if not new or new == os.path.basename(path) or "/" in new or not os.path.lexists(path):
            return
        target = os.path.join(os.path.dirname(path), new)
        try:
            clash = os.path.lexists(target) and not os.path.samefile(path, target)
        except OSError:
            clash = True
        if clash:
            self.rename_clash(path, new)
            return
        pane = self.active
        idx = pane.fs.index(path) if os.path.dirname(path) == pane.cwd else None
        if idx is not None and idx.isValid() and pane.fs.setData(idx, new):
            return                                           # the model renamed it, told the undo history, updated the list
        try:
            os.rename(path, target)                          # not in this list (another folder / hidden): plain rename
        except OSError as exc:
            self.toast.say(f"Could not rename: {exc.strerror or exc}")
            return
        self.record_rename(os.path.dirname(path), os.path.basename(path), new)
        self.active.refresh()

    def _menu_hidden(self, name: str) -> bool:
        return f"{self._menu_group}.{name}" in self.menu_off

    def keyPressEvent(self, e):                              # noqa: N802 - Qt name
        """Menu key / Shift+F10 opens the context menu at the selection with
        keyboard focus (ARIA pattern; the menu was mouse-only before 3.6)."""
        is_menu_key = e.key() == Qt.Key.Key_Menu or (
            e.key() == Qt.Key.Key_F10
            and e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        focus = QApplication.focusWidget()
        if is_menu_key and not isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
            pane = self.active
            view = pane.current_view()
            idx = view.currentIndex()
            if idx.isValid():
                pos = view.visualRect(idx.siblingAtColumn(0)).center()
            else:
                pos = view.viewport().rect().center()
            self._ctx_keyboard = True
            self.show_context_menu(pane, view, pos)
            e.accept()
            return
        super().keyPressEvent(e)

    def _exec_menu(self, m: QMenu, where):
        """Show a right-click menu; separators left dangling by switched-off entries are dropped first."""
        if getattr(self, "_ctx_keyboard", False):
            self._ctx_keyboard = False
            if hasattr(m, "open_keyboard"):
                m.open_keyboard()
        for a in m.actions():
            w = a.defaultWidget() if hasattr(a, "defaultWidget") else None
            title = getattr(w, "title", None)
            if title:
                m.setAccessibleName(f"Context menu, {title}")
                break
        prev_sep = True
        for a in m.actions():
            if a.isSeparator():
                if prev_sep:
                    m.removeAction(a)
                prev_sep = True
            else:
                prev_sep = False
        acts = m.actions()
        if acts and acts[-1].isSeparator():
            m.removeAction(acts[-1])
        if m.actions():
            m.exec(where)

    def _menu_icon(self, icon: str, key: str | None = None) -> QIcon:
        ico = QIcon()
        tint = self.menu_colors.get(key) if key else None
        ico.addPixmap(mat(icon, tint or col("popup_fg"), 20), QIcon.Mode.Normal, QIcon.State.Off)
        ico.addPixmap(mat(icon, col("on_accent"), 20), QIcon.Mode.Selected, QIcon.State.Off)
        return ico

    def _record_recent(self, key: str) -> None:
        """Frequent-actions history (split-menu copies, Settings-gated)."""
        try:
            recent = [str(k) for k in json.loads(
                str(self.settings.value("ctx_recent_keys", "[]")))]
        except (TypeError, ValueError):
            recent = []
        recent = [key] + [k for k in recent if k != key]
        self.settings.setValue("ctx_recent_keys", json.dumps(recent[:12]))

    def _add(self, m: QMenu, text, icon, fn, sid=None, enabled=True, shown=None):
        key = menu_key(self._menu_group, text)
        if key is not None and key in self.menu_off:
            return None
        ico = self._menu_icon(icon, key)
        a = m.addAction(ico, shown or text)           # `text` picks the menu key, `shown` is what the person reads
        a.setData({"key": key, "icon_name": icon})
        a.setEnabled(enabled)
        if sid and sid in self.store.map:
            a.setShortcut(self.store.get(sid))
            a.setShortcutVisibleInContextMenu(True)
        a.triggered.connect(lambda _=False, fn=fn, key=key: (
            self._record_recent(key) if key else None, fn()))
        return a

    def _context_item_path(self, pane: "BrowserPane", idx) -> str | None:
        """Resolve the file under the pointer for either normal or search results."""
        if not idx.isValid():
            return None
        idx = idx.siblingAtColumn(0)
        if pane.search_mode and pane.sproxy is not None and idx.model() is pane.sproxy:
            return idx.data(PATH_ROLE)
        if idx.model() is pane.proxy:
            try:
                return pane.fs.filePath(pane.proxy.mapToSource(idx))
            except (RuntimeError, AttributeError):
                return idx.data(PATH_ROLE)
        return idx.data(PATH_ROLE)

    def _trash_paths(self, paths: list[str]):
        """Move the supplied paths to Trash, independent of current selection state."""
        if any(archives.split_virtual(p) and archives.split_virtual(p)[1] for p in paths):
            self.toast.say("Archives are read-only — nothing to move to Trash")
            return
        paths = [p for p in paths if p and os.path.lexists(p)]
        if not paths or self.active.in_trash():
            return
        self._run_file_operations(
            [("trash", p, "") for p in paths],
            "Moved {done} item(s) to Trash", affected_paths=paths)

    def show_context_menu(self, pane: "BrowserPane", view, pos):
        self.set_active(pane)
        if pane.search_mode:
            return self._search_context(pane, view, pos)
        if pane.archive_path:
            return self._archive_context(pane, view, pos)
        idx = view.item_hit_at(pos) if isinstance(view, FileListView) else view.indexAt(pos)
        sm = view.selectionModel()
        if idx.isValid():
            row_idx = idx.siblingAtColumn(0)
            if not sm.isSelected(row_idx):
                sm.select(row_idx, sm.SelectionFlag.ClearAndSelect | sm.SelectionFlag.Rows)
        sel = pane.selected_paths()
        clicked_path = self._context_item_path(pane, idx)
        if clicked_path and not sel:
            sel = [clicked_path]
        m = self._menu()
        self._menu_group = "item" if (idx.isValid() and sel) else "empty"
        if idx.isValid() and sel:
            self._add_name_header(m, sel, editable=len(sel) == 1 and not pane.in_trash(),
                                  kind="trash" if pane.in_trash() else None)
        elif pane.in_trash():
            if self._ctx_header_on():
                m.add_header([pane.cwd], editable=False, title="Trash",
                             subtitle="Deleted items", kind="trash")
        elif self._ctx_header_on():
            m.add_header([pane.cwd], editable=False, subtitle="Current folder")
        if idx.isValid() and sel:
            single = len(sel) == 1
            is_dir = single and os.path.isdir(sel[0])
            is_arch = single and archives.is_archive(sel[0])
            self._add(m, "Open", "open", lambda: [self._open(p) for p in sel])
            if is_arch:
                self._add(m, "Open as folder", "archive", lambda: self.navigate(sel[0]))
                self._add(m, "Open in new tab", "tab", lambda: self.new_tab(sel[0]))
            self._open_with_menu(m, sel)
            if is_dir:
                self._add(m, "Open in terminal", "terminal", lambda: self.open_terminal(sel[0]))
                if not pane.in_trash():
                    self._add(m, "Add to Places", "bookmark", lambda: self.add_place(sel[0]))
                    other = [q for q in self.panes if q is not pane]
                    if other:
                        self._add(m, "Open in other pane", "preview", lambda: other[0].navigate(sel[0]))
            m.addSeparator()
            if pane.in_trash():
                self._add(m, "Restore", "restore", self.restore_selected)
                self._add(m, "Delete permanently", "delete_forever", self.delete_selected, "delete_perm")
            else:
                self._add(m, "Cut", "cut", lambda: self.clip_set(True), "cut")
                self._add(m, "Copy", "copy", lambda: self.clip_set(False), "copy")
                if is_dir:
                    self._add(m, "Paste into folder", "paste", lambda: self.paste(sel[0]), None, self.clip_has(),
                              shown=self.clip_label("Paste into folder"))
                m.addSeparator()
                self._add(m, "Rename" if single else f"Rename {len(sel)} items…", "rename", self.rename_selected,
                          "rename")
                if is_dir:
                    self._add(m, "Open in new tab", "tab", lambda: self.new_tab(sel[0]))
                arch = [p for p in sel if archives.is_archive(p)]
                if arch and len(arch) == len(sel):
                    self._add(m, "Extract here", "download", lambda: self.extract_selected(arch, True))
                    self._add(m, "Extract to…", "folder", lambda: self.extract_selected(arch, False))
                if menu_key(self._menu_group, "Compress…") not in self.menu_off:
                    sub = m.addMenu(self._menu_icon("archive", "item.compress"), "Compress")   # the formats open right beside the menu
                    sub.setWindowFlags(sub.windowFlags() | Qt.WindowType.FramelessWindowHint
                                       | Qt.WindowType.NoDropShadowWindowHint)
                    sub.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)          # rounded corners
                    for label, (ext, kind) in archives.available_formats().items():
                        sub.addAction(label, lambda e=ext, k=kind: self.compress_selected(sel, e, k))
                self._add(m, "Create link", "link", lambda: self.link_selected(sel))
                self._add(m, "Copy path", "text_t", lambda: QApplication.clipboard().setText("\n".join(sel)))
                m.addSeparator()
                self._add(m, "Move to Trash", "trash",
                          lambda paths=sel: self._trash_paths(paths), "trash")
                self._add(m, "Delete permanently", "delete_forever", self.delete_selected, "delete_perm")
            self._service_menu_entries(m, sel)
            m.addSeparator()
            props = list(sel)                              # the items this menu was opened on (not "whatever is selected later")
            self._customize_entry(m)
            self._add(m, "Properties", "info", lambda: self.show_properties(props), "properties")
        else:
            self._add(m, "New Folder", "new_folder", lambda: self.new_item(True), "new_folder")
            self._add(m, "New File", "new_file", lambda: self.new_item(False))
            m.addSeparator()
            self._add(m, "Paste", "paste", self.paste, "paste", self.clip_has() and not pane.in_trash(),
                      shown=self.clip_label("Paste"))
            self._add(m, f"Undo {self.undo_stack[-1]['label']}" if self.undo_stack else "Undo", "undo",
                      self.undo, "undo", bool(self.undo_stack))
            if self.redo_stack:
                self._add(m, f"Redo {self.redo_stack[-1]['label']}", "redo", self.redo, "redo")
            self._add(m, "Select all", "select_all", lambda: pane.current_view().selectAll(), "select_all")
            self._add(m, "Select by pattern…", "text_t", self.select_pattern, "select_pattern")
            self._add(m, "Invert selection", "invert", self.invert_selection, "invert_sel")
            m.addSeparator()
            self._add(m, "Search in file contents…", "search", self.content_search, "content_search")
            self._add(m, "Recent files…", "restore", self.show_recent, "recent")
            self._add(m, "New tab", "tab", lambda: self.new_tab(), "new_tab")
            self._add(m, "Connect to server…", "link", self.connect_server, "connect_server")
            self._add(m, "Mount drive…", "drive", self.mount_drive, "mount_drive")
            m.addSeparator()
            self._add(m, "Open terminal here", "terminal", self.open_terminal, "terminal")
            if not pane.in_trash():
                self._add(m, "Add this folder to Places", "bookmark", lambda: self.add_place(pane.cwd))
            self._add(m, "Hide hidden files" if self.show_hidden else "Show hidden files", "eye",
                      lambda: self.set_hidden(not self.show_hidden), "hidden")
            if pane.in_trash():
                self._add(m, "Empty Trash", "delete_forever", self.empty_trash)
            self._add(m, "Refresh", "refresh", self.refresh, "refresh")
            m.addSeparator()
            if "empty.view" not in self.menu_off:
                from dasma.ui.context_menu import build_view_submenu
                px = pane.proxy
                build_view_submenu(m, mode=self.mode, sort_key=px.sort_key, ascending=px.ascending,
                                   folders_first=px.folders_first, hidden_last=px.hidden_last,
                                   grouped=px.grouped, set_mode=self.set_mode, set_sort=self.set_sort,
                                   set_folders_first=self.set_folders_first,
                                   set_hidden_last=self.set_hidden_last,
                                   set_grouped=self.set_group,
                                   shortcuts={sid: self.store.get(sid)
                                              for sid in ("view_icons", "view_details", "groups")
                                              if sid in self.store.map})
            self._add(m, "Settings…", "settings", self.show_settings)
            folder = pane.cwd
            self._customize_entry(m)
            self._add(m, "Properties", "info", lambda: self.show_properties([folder]), "properties")
        self._exec_menu(m, view.viewport().mapToGlobal(pos))

    def _archive_context(self, pane: "BrowserPane", view, pos):
        """Right-click inside an archive: read-only actions only — open,
        copy out, extract, properties.  No rename/delete/new/paste."""
        idx = view.item_hit_at(pos) if isinstance(view, FileListView) else view.indexAt(pos)
        sm = view.selectionModel()
        if idx.isValid():
            row_idx = idx.siblingAtColumn(0)
            if not sm.isSelected(row_idx):
                sm.select(row_idx, sm.SelectionFlag.ClearAndSelect | sm.SelectionFlag.Rows)
        sel = pane.selected_paths()
        clicked = self._context_item_path(pane, idx)
        if clicked and not sel:
            sel = [clicked]
        m = self._menu()
        archive = pane.archive_path
        if idx.isValid() and sel:
            self._menu_group = "item"
            single = len(sel) == 1
            entry = pane.archive_entry(sel[0]) if single else None
            if self._ctx_header_on():
                m.add_header(sel, editable=False,
                             kind="folder" if entry is not None and entry.is_dir else None,
                             subtitle=f"in {Path(archive).name} · read-only")
            self._add(m, "Open", "open", lambda: [self._open(p) for p in sel])
            if single and entry is not None and not entry.is_dir:
                self._add(m, "Quick Look", "eye", lambda: self.open_quicklook(sel[0]))
                self._archive_open_with_menu(m, sel[0])
            if single and entry is not None and entry.is_dir:
                self._add(m, "Open in new tab", "tab", lambda: self.new_tab(sel[0]))
                other = [q for q in self.panes if q is not pane]
                if other:
                    self._add(m, "Open in other pane", "preview",
                              lambda: other[0].navigate(sel[0]))
            m.addSeparator()
            self._add(m, "Copy", "copy", lambda: self.clip_set(False), "copy")
            containing = os.path.dirname(archive)
            self._add(m, "Extract selected", "download",
                      lambda: self._extract_virtual(sel, containing))
            self._add(m, "Extract to…", "folder",
                      lambda: self._extract_virtual_to(sel))
            self._add(m, "Extract all", "download",
                      lambda: self.extract_archive_here(archive))
            self._add(m, "Copy path", "text_t",
                      lambda: QApplication.clipboard().setText("\n".join(sel)))
            m.addSeparator()
            props = list(sel)
            self._customize_entry(m)
            self._add(m, "Properties", "info", lambda: self.show_properties(props), "properties")
        else:
            self._menu_group = "empty"
            if self._ctx_header_on():
                m.add_header([archive], editable=False, title=Path(archive).name,
                             subtitle="Archive · read-only")
            if pane.archive_error is None:
                self._add(m, "Extract all", "download",
                          lambda: self.extract_archive_here(archive))
                self._add(m, "Extract to…", "folder",
                          lambda: self.extract_selected([archive], False))
            else:
                self._add(m, "Open with…", "open",
                          lambda: self.open_archive_default(archive))
            m.addSeparator()
            self._add(m, "Select all", "select_all", lambda: pane.current_view().selectAll(),
                      "select_all")
            self._add(m, "Hide hidden files" if self.show_hidden else "Show hidden files",
                      "eye", lambda: self.set_hidden(not self.show_hidden), "hidden")
            self._add(m, "Refresh", "refresh", self.refresh, "refresh")
            m.addSeparator()
            if "empty.view" not in self.menu_off:
                from dasma.ui.context_menu import build_view_submenu
                px = pane.aproxy
                build_view_submenu(m, mode=self.mode, sort_key=px.sort_key, ascending=px.ascending,
                                   folders_first=px.folders_first, hidden_last=px.hidden_last,
                                   grouped=False, set_mode=self.set_mode, set_sort=self.set_sort,
                                   set_folders_first=self.set_folders_first,
                                   set_hidden_last=self.set_hidden_last,
                                   set_grouped=self.set_group,
                                   shortcuts={sid: self.store.get(sid)
                                              for sid in ("view_icons", "view_details")
                                              if sid in self.store.map})
            self._add(m, "Settings…", "settings", self.show_settings)
            self._customize_entry(m)
            self._add(m, "Properties", "info",
                      lambda: self.show_properties([pane.cwd]), "properties")
        self._exec_menu(m, view.viewport().mapToGlobal(pos))

    def _archive_search_context(self, pane: "BrowserPane", view, pos, sel):
        m = self._menu()
        self._menu_group = "search"
        single = len(sel) == 1
        if self._ctx_header_on():
            split = archives.split_virtual(sel[0])
            m.add_header(sel, editable=False,
                         subtitle=f"in {Path(split[0]).name} · read-only" if split else None)
        self._add(m, "Open", "open", lambda: [self._open(p) for p in sel])
        if single:
            self._add(m, "Open containing folder", "folder", lambda: pane.reveal(sel[0]))
        m.addSeparator()
        self._add(m, "Copy", "copy", lambda: self.clip_set(False), "copy")
        containing = os.path.dirname(archives.split_virtual(sel[0])[0])
        self._add(m, "Extract selected", "download",
                  lambda: self._extract_virtual(sel, containing))
        self._add(m, "Copy path", "text_t",
                  lambda: QApplication.clipboard().setText("\n".join(sel)))
        m.addSeparator()
        props = list(sel)
        self._add(m, "Properties", "info", lambda: self.show_properties(props), "properties")
        self._exec_menu(m, view.viewport().mapToGlobal(pos))

    def _archive_open_with_menu(self, m: QMenu, vpath: str):
        """Open with… for an entry inside an archive (extracts to cache first)."""
        if self._menu_hidden("open_with"):
            return
        mime = mime_name_for(os.path.basename(vpath))
        apps = openwith.apps_for(mime)
        if not apps:
            return
        sub = m.addMenu(self._menu_icon("view_icons", "item.open_with"), "Open with")
        sub.setWindowFlags(sub.windowFlags() | Qt.WindowType.FramelessWindowHint
                           | Qt.WindowType.NoDropShadowWindowHint)
        sub.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        for i, app in enumerate(apps[:7]):
            ic = openwith.icon_for(app) or mat_icon("open", col("popup_fg"), 20)
            a = sub.addAction(ic, app.name + ("   ·  default" if i == 0 else ""))
            a.triggered.connect(lambda _=False, app=app: self._open_archive_with(app, vpath))

    def _open_archive_with(self, app, vpath: str):
        split = archives.split_virtual(vpath)
        if split is None:
            return
        job = _ArchiveJob(lambda _p: archives.extract_entry_to_cache(split[0], split[1]))
        def done(result, error):
            if error is not None:
                self.toast.say(str(error))
            elif not openwith.launch(app, [str(result)]):
                self.toast.say(f"Could not start {app.name}")
        job.signals.done.connect(done)
        self._keep_job(job)
        QThreadPool.globalInstance().start(job)

    def _search_context(self, pane: "BrowserPane", view, pos):
        idx = view.item_hit_at(pos) if isinstance(view, FileListView) else view.indexAt(pos)
        if not idx.isValid():
            return
        sm = view.selectionModel()
        row_idx = idx.siblingAtColumn(0)
        if not sm.isSelected(row_idx):
            sm.select(row_idx, sm.SelectionFlag.ClearAndSelect | sm.SelectionFlag.Rows)
        sel = pane.selected_paths()
        clicked_path = self._context_item_path(pane, idx)
        if clicked_path and not sel:
            sel = [clicked_path]
        if not sel:
            return
        if any(archives.split_virtual(p) and archives.split_virtual(p)[1] for p in sel):
            return self._archive_search_context(pane, view, pos, sel)
        single = len(sel) == 1
        m = self._menu()
        self._menu_group = "search"
        if single:
            parent, home = os.path.dirname(sel[0]), os.path.expanduser("~")
            if parent == home or parent.startswith(home + "/"):
                parent = "~" + parent[len(home):]
            self._add_name_header(m, sel, editable=False, subtitle=f"in {parent}")
        else:
            self._add_name_header(m, sel, editable=False)
        self._add(m, "Open", "open", lambda: [self._open(p) for p in sel])
        self._open_with_menu(m, sel)
        self._add(m, "Open containing folder", "folder", lambda: pane.reveal(sel[0]), None, single)
        if single and os.path.isdir(sel[0]):
            self._add(m, "Open in terminal", "terminal", lambda: self.open_terminal(sel[0]))
        m.addSeparator()
        self._add(m, "Copy", "copy", lambda: self.clip_set(False), "copy")
        self._add(m, "Cut", "cut", lambda: self.clip_set(True), "cut")
        self._add(m, "Copy path", "text_t", lambda: QApplication.clipboard().setText("\n".join(sel)))
        m.addSeparator()
        self._add(m, "Move to Trash", "trash",
                  lambda paths=sel: self._trash_paths(paths), "trash")
        self._add(m, "Delete permanently", "delete_forever", self.delete_selected, "delete_perm")
        m.addSeparator()
        props = list(sel)
        self._add(m, "Properties", "info", lambda: self.show_properties(props), "properties")
        self._exec_menu(m, view.viewport().mapToGlobal(pos))

    def _service_menu_entries(self, m: QMenu, sel: list[str]) -> None:
        """KDE/Dolphin service-menu actions for this selection (Settings-gated,
        default on).  Parsed from cache; executed only on activation."""
        if not self._bool("ctx_service_menus", True) or not sel:
            return
        from dasma.core import servicemenus
        mimes = ["inode/directory" if os.path.isdir(p) else mime_name_for(os.path.basename(p))
                 for p in sel]
        actions = servicemenus.service_actions(sel, mimes)[:12]
        submenus: dict = {}
        for act in actions:
            icon = QIcon.fromTheme(act.icon) if act.icon else QIcon()
            if icon.isNull():
                icon = self._menu_icon("tools")
            if act.submenu:
                sub = submenus.get(act.submenu)
                if sub is None:
                    sub = m.addMenu(self._menu_icon("tools"), act.submenu)
                    sub.setWindowFlags(sub.windowFlags() | Qt.WindowType.FramelessWindowHint
                                       | Qt.WindowType.NoDropShadowWindowHint)
                    sub.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
                    submenus[act.submenu] = sub
                target = sub
            else:
                target = m
            a = target.addAction(icon, act.name)
            a.setData({"icon_name": None})
            a.triggered.connect(lambda _=False, act=act, sel=list(sel):
                                None if servicemenus.run_service(act, sel)
                                else self.toast.say(f"Could not run: {act.name}"))

    def _customize_entry(self, m: QMenu) -> None:
        """Optional "Customize menu…" entry (Windows 2026 discoverability);
        off by default because the user wants the menu compact."""
        if self._bool("ctx_customize_entry", False):
            self._add(m, "Customize menu…", "tune",
                      lambda: self.show_settings("Right-click menu", "Behaviour"))

    def _open_with_menu(self, m: QMenu, sel: list[str]):
        """“Open with” submenu: the programs registered for the files' type (files of one type only)."""
        files = [p for p in sel if os.path.isfile(p)]
        if self._menu_hidden("open_with") or not files or len(files) != len(sel):
            return
        mimes = {mime_name_for(os.path.basename(p)) for p in files}
        if len(mimes) != 1:
            return
        mime = mimes.pop()
        apps = openwith.apps_for(mime)
        sub_icon = QIcon()
        sub_icon.addPixmap(mat("view_icons", col("popup_fg"), 20), QIcon.Mode.Normal, QIcon.State.Off)
        sub_icon.addPixmap(mat("view_icons", col("on_accent"), 20), QIcon.Mode.Selected, QIcon.State.Off)
        sub = m.addMenu(sub_icon, "Open with")
        sub.setWindowFlags(sub.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        sub.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        for i, app in enumerate(apps[:7]):
            ic = openwith.icon_for(app) or mat_icon("open", col("popup_fg"), 20)
            a = sub.addAction(ic, app.name + ("   ·  default" if i == 0 else ""))
            a.triggered.connect(lambda _=False, app=app: self._launch_with(app, files))
        if apps:
            sub.addSeparator()
        more_icon = QIcon()
        more_icon.addPixmap(mat("select_all", col("popup_fg"), 20), QIcon.Mode.Normal, QIcon.State.Off)
        more_icon.addPixmap(mat("select_all", col("on_accent"), 20), QIcon.Mode.Selected, QIcon.State.Off)
        sub.addAction(more_icon, "More apps…").triggered.connect(
            lambda _=False: self._more_apps(files, mime))

    def _more_apps(self, files: list[str], mime: str):
        from dasma.ui.dialogs import AppGridDialog
        dlg = AppGridDialog(self, files, mime, self._launch_with, self._open_with_command)
        dlg.exec()
        dlg.deleteLater()

    def _launch_with(self, app, files: list[str]):
        if not openwith.launch(app, files):
            self.toast.say(f"Could not start {app.name}")

    def _open_with_command(self, files: list[str]):
        cmd = prompt.ask_text(
            self, "Open with a command", "Command — the file name is added at the end",
            ok="Open", icon="terminal", placeholder="e.g. mpv --fullscreen",
            validator=lambda t: None if t.strip() else "Type a command first.")
        if cmd and cmd.strip() and not openwith.launch_command(cmd.strip(), files):
            self.toast.say(f"Could not run: {cmd.strip()}")

    def _open(self, p):
        split = archives.split_virtual(p)
        if split is not None and split[1]:
            info = archives.cached_info(split[0])
            e = info.entry(split[1]) if info is not None else None
            if e is not None and e.is_dir:
                self.navigate(p)
            elif e is not None and archives.archive_ext(e.name) and e.kind == "file":
                self.open_nested_archive(p)
            else:
                self.open_archive_entry(p)
        elif split is not None or os.path.isdir(p):
            self.navigate(p)                # a folder, or an archive: enter it like a folder
        else:
            self.add_recent(p)
            open_path(p)

    # ── sidebar: Places ─────────────────────────────────────────────────────
    def add_place(self, path: str):
        self.toast.say(self.sidebar.add_place(path))

    def _sidebar_menu(self, path: str, custom: bool, gpos):
        from dasma.ui.sidebar import GVFS_VOLUME, UNMOUNTED
        m = self._menu()
        self._menu_group = "places"
        if os.path.isdir(path) and self._ctx_header_on():
            m.add_header([path], editable=False, kind="place")
        kinds = {d[1]: d[2] for d in getattr(self.sidebar, "devs", [])}
        if path.startswith((UNMOUNTED, GVFS_VOLUME)):                  # plugged in, not opened yet
            self._add(m, "Mount and open", "open_in_full", lambda: self.mount_device(path))
            self._add(m, "Mount only", "drive", lambda: self.mount_device(path, go=False))
            m.addSeparator()
            self._add(m, "Properties", "info", lambda: self.device_info(path))
            self._exec_menu(m, gpos)
            return
        self._add(m, "Open", "open", lambda: self.navigate(path))
        if len(self.panes) > 1:
            other = [q for q in self.panes if q is not self.active][0]
            self._add(m, "Open in other pane", "preview", lambda: other.navigate(path))
        self._add(m, "New tab here", "tab", lambda: self.new_tab(path))
        self._add(m, "Open in terminal", "terminal", lambda: self.open_terminal(path))
        if path in kinds:                                              # a plugged-in drive or phone
            m.addSeparator()
            self._add(m, "Copy path", "text_t", lambda: QApplication.clipboard().setText(path))
            self._add(m, "Properties", "info", lambda: self.device_info(path))
            m.addSeparator()
            self._add(m, "Unmount", "drive", lambda: self.unmount_path(path))
            self._add(m, "Safely remove (eject)", "eject", lambda: self.unmount_path(path, True))
        if path not in kinds:                                          # a plain place (Home, Trash, pinned…)
            m.addSeparator()
            self._add(m, "Copy path", "text_t", lambda: QApplication.clipboard().setText(path))
            self._add(m, "Properties", "info", lambda: self.show_properties([path]))
        if custom:
            m.addSeparator()
            self._add(m, "Remove from Places", "close", lambda: self.sidebar.remove_place(path))
        self._exec_menu(m, gpos)

    def mount_device(self, spec: str, go: bool = True):
        """A plugged-in drive / phone that is not mounted yet: mount it (udisks / gvfs), then open it."""
        from dasma.ui.sidebar import GVFS_VOLUME, UNMOUNTED
        where = ""
        if spec.startswith(UNMOUNTED) and shutil.which("udisksctl"):
            res = self._run_cmd(["udisksctl", "mount", "-b", spec[len(UNMOUNTED):]], "Mounted", 30)
            if res:
                where = res.strip().split(" at ", 1)[-1].rstrip(".")      # "Mounted /dev/sdb1 at /run/media/u/LABEL."
        elif spec.startswith(GVFS_VOLUME) and shutil.which("gio"):
            uri = spec[len(GVFS_VOLUME):]
            if self._run_cmd(["gio", "mount", uri], "Opened", 40) is not None:
                host = uri.split("://", 1)[1].strip("/")
                gv = Path(f"/run/user/{os.getuid()}/gvfs")
                for d in (sorted(gv.iterdir()) if gv.is_dir() else []):
                    if host in unquote(d.name):
                        where = str(d)
                        break
        else:
            self.toast.say("udisks2 / gvfs is needed to mount this")
            return
        self.sidebar.rebuild(force=True)
        if go and where and os.path.isdir(where):
            self.navigate(where)

    def device_info(self, path: str):
        """Properties of a drive / device in Places: the drive window (label,
        capacity, used / free with a usage bar, file system, device, model,
        mount point), probed off the UI thread.  Mount / unmount / eject are
        wired to the same machinery as the sidebar menu."""
        label = next((d[0] for d in getattr(self.sidebar, "devs", []) if d[1] == path), "")
        dlg = DrivePropertiesDialog(self, path, label=label, actions={
            "open": self.navigate,
            "mount": lambda spec, go=True: self.mount_device(spec, go),
            "unmount": lambda mnt, eject=False: self.unmount_path(mnt, eject),
            "folder_properties": lambda mnt: self._folder_properties(mnt),
            "restore": lambda ps: self._run_file_operations(
                [("restore", p, "") for p in ps], "Restored {done} item(s)", affected_paths=ps),
            "empty_trash": self.empty_trash,
            "extract": self.extract_archive_here,
        })
        dlg.show()
        dlg.raise_()
        self._drive_props = dlg

    def _folder_properties(self, path: str):
        """Folder Properties even for a mount root (the drive window's escape hatch)."""
        dlg = PropertiesDialog(self, [path], actions=self._props_actions())
        dlg.show()
        dlg.raise_()
        self._props = dlg

    def _props_actions(self) -> dict:
        return {
            "restore": lambda ps: self._run_file_operations(
                [("restore", p, "") for p in ps], "Restored {done} item(s)", affected_paths=ps),
            "empty_trash": self.empty_trash,
            "extract": self.extract_archive_here,
            "open": self.navigate,
            "mount": lambda spec, go=True: self.mount_device(spec, go),
            "unmount": lambda mnt, eject=False: self.unmount_path(mnt, eject),
            "folder_properties": lambda mnt: self._folder_properties(mnt),
        }

    def _sidebar_drop(self, paths: list, dest: str, copy: bool):
        if archives.split_virtual(dest or ""):
            self.toast.say("Archives are read-only — extract first, then add files")
            return
        if any(archives.split_virtual(p) and archives.split_virtual(p)[1] for p in paths):
            if Path(dest) == trash_dir() / "files":
                self.toast.say("Archives are read-only — nothing to move to Trash")
                return
            self._extract_virtual(paths, dest)
            return
        d = Path(dest)
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self.toast.say(f"Error: {e}")
            return
        if d == trash_dir() / "files":
            self._run_file_operations([("trash", p, "") for p in paths], "Moved {done} item(s) to Trash",
                                      affected_paths=paths)
            return
        # conflicts resolve when the batch starts (serialised queue), so a
        # rapid second drop sees the first drop's files already in place
        self._run_file_operations(
            [("copy" if copy else "move", p, str(d)) for p in paths],
            ("Copied" if copy else "Moved") + f" {{done}} item(s) to {d.name or '/'}",
            affected_paths=paths, resolve=True)

    def _resolve_conflicts(self, ops):
        """Decide what happens when an item of the same name already exists in the destination.

        Each clash opens the conflict dialog (existing item vs incoming one, with sizes / dates / "identical" check):
        Replace (the old one goes to Trash, so Undo works) · Replace if newer · Merge (folders: the contents go into
        the existing folder and the clashes inside are asked about in turn) · Keep both / Rename · Skip · Cancel.
        "Do this for all remaining …" remembers the answer for the same kind of clash (files / folders).
        Settings ▸ Behaviour ▸ conflict action can answer automatically.
        Returns the (possibly changed) operations, or None when the user cancels the *whole* batch.
        Cancelling only the current clash (Skip in the fallback) keeps the items that were already decided."""
        from collections import deque

        def clashes(kind, src, dest):
            if kind not in ("copy", "move"):
                return None
            target = Path(dest) / Path(src).name
            if not os.path.lexists(target):
                return None
            if os.path.abspath(src) == str(target):
                return target if kind == "copy" else None      # copying an item into its own folder needs a new name
            return target

        queue, out = deque(ops), []
        pol = self.conflict_action if self.conflict_action in ("both", "replace", "skip") else None
        policy = {"file": pol, "dir": pol}                 # remembered answers ("all remaining")
        planned: set[str] = set()                          # destinations earlier ops in this batch will create
        while queue:
            kind, src, dest = queue.popleft()
            target = clashes(kind, src, dest)
            if target is None and kind in ("copy", "move"):
                want = str(Path(dest) / Path(src).name)
                if want in planned:
                    # two incoming items with the same name: the second gets a
                    # planned free name instead of silently landing as "(copy)"
                    taken = {Path(t).name for t in planned if str(Path(t).parent) == str(dest)}
                    name = Path(src).name
                    stem, suf = Path(name).stem, Path(name).suffix
                    n = 1
                    while name in taken or os.path.lexists(Path(dest) / name):
                        n += 1
                        name = f"{stem} ({n}){suf}"
                    out.append((kind + "_named", src, f"{dest}\0{name}"))
                    planned.add(str(Path(dest) / name))
                    continue
                planned.add(want)
                out.append((kind, src, dest))
                continue
            if target is None:
                out.append((kind, src, dest))
                continue
            same_place = os.path.abspath(src) == str(target)               # copy into the folder it is already in
            if not same_place:
                try:
                    same_place = os.path.samefile(src, target)              # hard link / bind: same item
                except OSError:
                    pass
            both_dirs = (not same_place and os.path.isdir(target) and not target.is_symlink()
                         and os.path.isdir(src) and not os.path.islink(src))
            scope = "dir" if both_dirs else "file"
            action, new_name = policy[scope], ""
            if action is None:
                remaining = sum(1 for k, s_, d_ in queue if clashes(k, s_, d_) is not None
                                and (os.path.isdir(Path(d_) / Path(s_).name)
                                     and os.path.isdir(s_) == both_dirs))
                try:
                    dlg = ConflictDialog(self, src, str(target), remaining, kind == "move", same_place)
                    dlg.show()
                    dlg.raise_()
                    dlg.activateWindow()
                    dlg.exec()
                    dec = dlg.decision
                    dlg.deleteLater()
                except Exception as e:  # noqa: BLE001 - never let a dialog problem block a paste
                    self.toast.say(f"Conflict window error: {e}")
                    dec = self._conflict_fallback(target)
                if dec is None or dec.action == "cancel":
                    # Nothing has run yet (resolution happens before the batch),
                    # so Cancel really cancels — no half-decided batch proceeds.
                    self.toast.say("Cancelled — nothing was copied or moved")
                    return []
                action, new_name = dec.action, dec.name
                if dec.all and action != "rename":
                    policy[scope] = action
                elif dec.all:
                    policy[scope] = "both"
            if action == "skip":
                continue
            if same_place and action in ("replace", "newer", "merge"):
                action = "both"                            # replacing an item with itself makes no sense
            if action == "newer":                          # files: only when the incoming one is really newer
                try:
                    newer = os.stat(src).st_mtime > os.stat(target).st_mtime + 1.0
                except OSError:
                    newer = True
                action = "replace" if newer and not both_dirs else ("merge" if both_dirs else "skip")
                if action == "skip":
                    continue
            if action == "merge" and not both_dirs:
                action = "replace"
            if action == "merge":                          # the contents go in one by one (clashes inside are asked too)
                try:
                    kids = sorted(os.listdir(src))
                except OSError:
                    kids = []
                tail = [(kind, os.path.join(src, k), str(target)) for k in kids]
                if kind == "move":
                    tail.append(("prune", src, ""))        # the emptied source folder disappears afterwards
                queue.extendleft(reversed(tail))
                continue
            if action == "replace":
                # one composite op: old item to Trash, incoming in its place,
                # original restored automatically if the copy/move fails
                out.append((f"replace_{kind}", src, dest))
                planned.add(str(target))
            elif action == "rename":
                out.append((kind + "_named", src, f"{dest}\0{new_name}"))
                planned.add(str(Path(dest) / new_name))
            else:                                          # "both": the usual free "(copy)" name
                out.append((kind, src, dest))
        return out

    def _conflict_fallback(self, target):
        """Plain question used only if the conflict window itself failed.  Returns a Decision, or None to cancel
        just this clash (the rest of the batch keeps going)."""
        from dasma.widgets.conflict import Decision
        act, _all = prompt.ask_choice(
            self, "Name already exists",
            f"“{Path(target).name}” is already in the destination folder. "
            "Replace sends the existing item to the Trash, so Undo can bring it back.",
            [("replace", "Replace", "danger_text"), ("skip", "Skip", "tonal"),
             ("both", "Keep both", "primary")],
            icon="paste", default="both")
        if act is None:
            return Decision("cancel")          # stop the *rest* of the batch (already-decided items keep going)
        return Decision(act)

    # ── file operations (always on the active pane) ─────────────────────────
    def guard(self, fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            self.toast.say(f"Error: {e}")

    def clip_has(self) -> bool:
        md = QApplication.clipboard().mimeData()          # None when nothing was ever copied (seen on some platforms)
        return bool(md is not None and (md.hasUrls() or md.hasFormat(ARCHIVE_MIME)))

    def clip_label(self, base: str) -> str:
        """"Paste (3 items)": how many items are waiting on the clipboard (says "cut" when they will be moved)."""
        md = QApplication.clipboard().mimeData()
        n = sum(1 for u in md.urls() if u.isLocalFile()) if md is not None and md.hasUrls() else 0
        if n == 0 and md is not None and md.hasFormat(ARCHIVE_MIME):
            try:
                n = len(json.loads(bytes(md.data(ARCHIVE_MIME)).decode()))
            except (ValueError, TypeError):
                n = 0
        if n == 0:
            return base
        cut = bytes(md.data("application/x-kde-cutselection")).strip() == b"1" \
            or bytes(md.data("x-special/gnome-copied-files")).decode(errors="ignore").startswith("cut")
        return f"{base} ({n} item{'s' if n != 1 else ''}{', cut' if cut else ''})"

    def clip_set(self, cut: bool):
        paths = self.selected_paths()
        if not paths:
            return
        virtual = [archives.split_virtual(p) for p in paths]
        if any(v and v[1] for v in virtual):
            if cut:
                self.toast.say("Archives are read-only — copied instead of cut")
                cut = False
            md = QMimeData()
            md.setData(ARCHIVE_MIME, json.dumps(
                [[v[0], v[1]] for v in virtual if v]).encode())
            # no uri-list: the virtual paths do not exist for other
            # programs (BUG-8); Dasma paste reads ARCHIVE_MIME
            QApplication.clipboard().setMimeData(md)
            self.toast.say(f"Copied {len(paths)} item(s) from archive")
            return
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(p) for p in paths])
        uris = "\n".join(QUrl.fromLocalFile(p).toString() for p in paths)
        md.setData("x-special/gnome-copied-files", f"{'cut' if cut else 'copy'}\n{uris}".encode())
        if cut:
            md.setData("application/x-kde-cutselection", b"1")
        QApplication.clipboard().setMimeData(md)
        self.toast.say(f"{'Cut' if cut else 'Copied'} {len(paths)} item(s)")

    # ── serialised file-operation batches (4.8 BUG-4) ─────────────────────
    # Batches used to run concurrently in the thread pool: hammering Ctrl+V
    # resolved every paste against the folder as it was before the previous
    # copies landed, several workers picked the same destination name and
    # overwrote each other (20 pastes -> 17 files).  Now one batch runs at
    # a time, in order; conflict resolution for paste/drop happens when the
    # batch starts, against the folder as the previous batch left it.
    def _enqueue_batch(self, worker, start):
        if not hasattr(self, "_batch_queue"):
            from collections import deque
            self._batch_queue = deque()
            self._batch_active = False
            self._file_workers = []      # queued + running (idle indicator)
        self._batch_queue.append((worker, start))
        self._file_workers.append(worker)
        self._pump_batches()

    def _pump_batches(self):
        if getattr(self, "_batch_active", False) or not self._batch_queue:
            return
        self._batch_active = True
        worker, start = self._batch_queue.popleft()
        try:
            start(worker)
        except Exception as e:  # noqa: BLE001 - never wedge the queue
            self.toast.say(f"Error: {e}")
            self._batch_done(worker)

    def _batch_done(self, worker):
        if worker in getattr(self, "_file_workers", []):
            self._file_workers.remove(worker)
        self._batch_active = False
        self._pump_batches()

    def _run_file_operations(self, operations, success_text, affected_paths=None, on_success=None,
                             history="new", label=None, keep=None, resolve=False):
        if not operations:
            return
        worker = FileOpWorker(list(operations))

        def start(worker=worker):
            ops = self._resolve_conflicts(list(operations)) if resolve else list(operations)
            if not ops:                  # every clash skipped/cancelled
                self._batch_done(worker)
                return
            worker.operations = ops
            title, icon = describe_ops(ops)
            card = self.taskdock.add(worker.progress, title, icon, worker.cancel)     # a card only appears for slow jobs
            def finished(done, errors, cancelled):
                if affected_paths:
                    self._search_forget(affected_paths)
                if on_success:
                    on_success()
                inv = self._inverse(worker.results)
                # When the whole batch failed (nothing done, at least one error) keep the Undo/Redo
                # entry available so the user can retry it. `keep` is (stack, entry) from undo()/redo().
                if keep is not None and not inv and errors:
                    keep[0].append(keep[1])
                if inv:
                    text = label or success_text.format(done=done)
                    if history == "redo":
                        self._push_history(self.redo_stack, text, inv)
                    else:
                        if history == "new":
                            self.redo_stack.clear()
                        self._push_history(self.undo_stack, text, inv)
                msg = success_text.format(done=done)
                if cancelled:
                    msg += " (cancelled)"
                if errors:
                    msg += f"; {len(errors)} failed: " + " | ".join(errors[:3])
                if not self.taskdock.finish(card, success_text.format(done=done), errors, cancelled):
                    self.toast.say(msg)                                   # fast job: no card was shown
                for pane in self._all_panes():
                    if not pane.archive_path:
                        pane.refresh()
                self.update_status()
                self._batch_done(worker)
            worker.signals.finished.connect(finished)
            QThreadPool.globalInstance().start(worker)

        self._enqueue_batch(worker, start)

    def paste(self, folder: str | None = None):
        if self.in_trash() and folder is None:
            return
        dest = str(Path(folder or self.cwd))
        if self.active.archive_path and folder is None or archives.split_virtual(dest):
            self.toast.say("Archives are read-only — paste into a real folder to extract")
            return
        md = QApplication.clipboard().mimeData()
        if md is None:
            return
        if md.hasFormat(ARCHIVE_MIME):
            try:
                pairs = [(str(a), str(i)) for a, i in
                         json.loads(bytes(md.data(ARCHIVE_MIME)).decode())]
            except (ValueError, TypeError):
                pairs = []
            if pairs:
                self._extract_pairs(pairs, dest)
                return
        if not md.hasUrls():
            return
        cut = bytes(md.data("application/x-kde-cutselection")).strip() == b"1"
        g = bytes(md.data("x-special/gnome-copied-files")).decode(errors="ignore")
        if g.startswith("cut"):
            cut = True
        ops = []
        paths = []
        for u in md.urls():
            if u.isLocalFile():
                src = u.toLocalFile()
                paths.append(src)
                ops.append(("move" if cut else "copy", src, dest))
        if not ops:
            self.toast.say("No local files to paste")
            return
        # resolve=True: clashes are decided when this batch starts, after
        # any earlier queued paste has landed (rapid-paste race, BUG-4)
        self._run_file_operations(
            ops, ("Moved {done} item(s)" if cut else "Pasted {done} item(s)"),
            affected_paths=paths, resolve=True,
            on_success=(lambda: QApplication.clipboard().clear()) if cut else None)

    def _search_forget(self, paths):
        for p in self._all_panes():
            p.search_forget(paths)

    def trash_selected(self):
        self._trash_paths(self.selected_paths())

    def delete_selected(self):
        paths = self.selected_paths()
        if not paths:
            return
        if self.active.archive_path:
            self.toast.say("Archives are read-only — nothing to delete")
            return
        # The confirmation setting keeps the safer default while allowing experienced users to opt out.
        if not self.confirm_delete:
            self._del_armed = 0
            self._run_file_operations(
                [("delete", p, "") for p in paths],
                "Permanently deleted {done} item(s)", affected_paths=paths)
            return
        # second press within 3 s confirms
        now = time.time()
        if getattr(self, "_del_armed", 0) > now and getattr(self, "_del_paths", None) == paths:
            self._del_armed = 0

            self._run_file_operations(
                [("delete", p, "") for p in paths],
                "Permanently deleted {done} item(s)", affected_paths=paths)
        else:
            self._del_armed, self._del_paths = now + 3, paths
            self.toast.say("Press delete again to permanently remove")

    def restore_selected(self):
        paths = self.selected_paths()

        if not paths:
            return
        self._run_file_operations([("restore", p, "") for p in paths], "Restored {done} item(s)",
                                  affected_paths=paths)

    def restore_all_trash(self):
        files = trash_dir() / "files"
        paths = [str(e) for e in files.iterdir()] if files.is_dir() else []
        if not paths:
            self.toast.say("Trash is already empty")
            return
        self._run_file_operations([("restore", p, "") for p in paths],
                                  "Restored {done} item(s)", affected_paths=paths)

    def _confirm(self, title: str, text: str, ok_text: str) -> bool:
        """Destructive question: Enter means Cancel, never the destructive answer."""
        return prompt.ask_confirm(self, title, text, ok=ok_text, danger=True, icon="trash")

    def empty_trash(self):
        t = trash_dir()
        files, info = t / "files", t / "info"
        ops = []
        if files.is_dir():
            # deleting an item also removes its .trashinfo, so only the item itself is listed
            ops += [("delete", str(e), "") for e in files.iterdir()]
        if info.is_dir():
            # .trashinfo leftovers whose item is already gone
            for e in info.iterdir():
                if not os.path.lexists(files / e.name.removesuffix(".trashinfo")):
                    ops.append(("delete", str(e), ""))
        if not ops:
            self.toast.say("Trash is already empty")
            return
        if self.confirm_delete and not self._confirm(
                "Empty Trash?",
                f"Permanently delete {len(ops)} item{'s' if len(ops) != 1 else ''} in the Trash? "
                "This cannot be undone — the items will not go anywhere else first.",
                "Empty Trash"):
            return
        self._run_file_operations(ops, "Removed {done} item(s) from Trash")

    def rename_selected(self):
        p = self.active
        if p.archive_path:
            self.toast.say("Archives are read-only — extract first to rename")
            return
        if p.in_trash():
            return
        view = p.current_view()
        sm = view.selectionModel()
        sel = list(sm.selectedRows(0)) or [i for i in sm.selectedIndexes() if i.column() == 0]
        if len(sel) > 1:
            self.bulk_rename()
            return
        idx = sel[0] if sel else view.currentIndex().siblingAtColumn(0)
        if not idx.isValid():
            return
        if not (idx.flags() & Qt.ItemFlag.ItemIsEditable):
            self.toast.say("This item cannot be renamed here")
            return
        view.setFocus()
        view.setCurrentIndex(idx)

        def start():                       # after the context menu / shortcut has returned the focus to the view
            if view.state() != view.State.EditingState and idx.isValid():
                view.edit(idx)
        QTimer.singleShot(60, start)

    def rename_clash(self, src: str, new_name: str):
        """Renaming to a name that is taken: the same Replace / New name / Keep both / Skip window as for a paste."""
        target = os.path.join(os.path.dirname(src), new_name)
        if not os.path.lexists(target) or not os.path.lexists(src):
            return
        folder = os.path.dirname(src)
        try:
            dlg = ConflictDialog(self, src, target, 0, True, False)
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
            dlg.exec()
            dec = dlg.decision
            dlg.deleteLater()
        except Exception:  # noqa: BLE001
            dec = self._conflict_fallback(Path(target))
            if dec is None or dec.action == "cancel":
                return
        act = dec.action
        if act in ("cancel", "skip"):
            return
        ops: list = []
        if act == "rename" and dec.name:
            ops = [("move_as", src, os.path.join(folder, dec.name))]
        elif act == "both":
            ops = [("move_as", src, str(unique_dest(Path(folder), new_name)))]
        elif act == "merge" and os.path.isdir(src) and os.path.isdir(target):
            kids = [("move", os.path.join(src, k), target) for k in sorted(os.listdir(src))]
            ops = (self._resolve_conflicts(kids) if kids else []) or []
            if ops or not kids:
                ops.append(("prune", src, ""))
        elif act == "newer":
            try:
                if os.stat(src).st_mtime > os.stat(target).st_mtime + 1.0:
                    ops = [("replace_as", src, target)]
                else:
                    self.toast.say("Kept the existing item — it is newer")
            except OSError:
                ops = [("replace_as", src, target)]
        elif act in ("replace", "merge"):
            ops = [("replace_as", src, target)]            # old item to Trash, restored if the move fails
        if ops:
            self._run_file_operations(ops, "Renamed {done} item(s)", affected_paths=[src])

    def bulk_rename(self):
        paths = self.selected_paths()
        if len(paths) < 2 or self.in_trash() or self.active.archive_path:
            return
        from dasma.ui.dialogs import BulkRenameDialog
        dlg = BulkRenameDialog(self, paths)
        accepted = dlg.exec() == dlg.DialogCode.Accepted
        pairs = dlg.pairs() if accepted else []
        dlg.deleteLater()
        if not accepted:
            return
        ops = [("move_as", p, os.path.join(os.path.dirname(p), new)) for p, new in pairs]
        self._run_file_operations(ops, "Renamed {done} item(s)", affected_paths=paths)

    # ── select helpers ──────────────────────────────────────────────────────
    def _rows(self):
        v = self.current_view()
        m = v.model()
        root = v.rootIndex()
        return v, [m.index(r, 0, root) for r in range(m.rowCount(root))]

    def _select_rows_batched(self, view, row_numbers) -> int:
        """Select exactly these rows with ONE QItemSelection (one
        selectionChanged).  Per-row select() at 10k rows fired 10k signals
        and took ~23 s to invert (4.8 BUG-3)."""
        model = view.model()
        root = view.rootIndex()
        sel = QItemSelection()
        rows = sorted(row_numbers)
        if rows:
            start = prev = rows[0]
            for r in rows[1:] + [None]:
                if r is None or r != prev + 1:
                    sel.select(model.index(start, 0, root),
                               model.index(prev, 0, root))
                    start = r
                prev = r if r is not None else prev
        flags = QItemSelectionModel.SelectionFlag.ClearAndSelect
        if len(rows) <= 2000:
            flags |= QItemSelectionModel.SelectionFlag.Rows
        # huge selection: column-0 only.  The Rows flag makes Qt iterate
        # every cell of every row (flags() per cell) — 580 ms vs 75 ms at
        # 10k rows.  Row identity everywhere is range-based, and the
        # details pill is drawn from the column-0 selection.
        view.selectionModel().select(sel, flags)
        return len(rows)

    def invert_selection(self):
        v = self.current_view()
        model = v.model()
        if model is None:
            return
        # pane.selected_row_numbers() counts a row selected when any cell
        # is (icons plain click) — selectedRows(0) missed it and invert
        # selected everything (4.8 BUG-2)
        chosen = self.active.selected_row_numbers()
        n = model.rowCount(v.rootIndex())
        self._select_rows_batched(v, [r for r in range(n) if r not in chosen])

    def select_pattern(self):
        from dasma.ui.dialogs import SelectPatternDialog
        dlg = SelectPatternDialog(self)
        accepted = dlg.exec() == dlg.DialogCode.Accepted
        matches = dlg.matches if accepted else None
        dlg.deleteLater()
        if matches is None:                              # cancelled: selection stays as it was
            return
        v = self.current_view()
        rows = [r for r, name in enumerate(self.active.row_names()) if matches(name)]
        n = self._select_rows_batched(v, rows)
        self.toast.say(f"{n} item(s) selected")

    # ── archives, links ─────────────────────────────────────────────────────
    def compress_selected(self, paths: list[str] | None = None, ext: str | None = None, kind: str | None = None):
        """With a type (from the Compress submenu) the archive is made at once with the usual name; without one, ask."""
        paths = paths or self.selected_paths()
        if not paths or self.in_trash():
            return
        if self.active.archive_path or any(
                archives.split_virtual(p) and archives.split_virtual(p)[1] for p in paths):
            self.toast.say("Archives are read-only — extract first, then compress")
            return
        if ext is None:
            fmts = archives.available_formats()
            label = prompt.ask_item(
                self, "Compress", f"{len(paths)} item{'s' if len(paths) != 1 else ''} into one archive. "
                "Pick the archive type:", list(fmts), ok="Continue", icon="archive")
            if label is None:
                return
            ext, kind = fmts[label]
            name = prompt.ask_text(
                self, "Compress", "Archive name", archives.default_archive_name(paths, ext),
                ok="Compress", icon="archive", select_stem=True,
                validator=lambda t: ("Give the archive a name." if not t.strip()
                                     else "Names cannot contain “/”." if "/" in t else None))
            if name is None:
                return
            name = name.strip()
        else:
            name = archives.default_archive_name(paths, ext)
            if not name.endswith(ext):
                name += ext
            name = unique_dest(Path(self.cwd), name).name                 # never overwrite an existing archive
        if not name.endswith(ext):
            name += ext
        self._run_file_operations([("compress", list(paths), f"{kind}|{os.path.join(self.cwd, name)}")],
                                  "Created archive {done}")

    def extract_selected(self, paths: list[str], here: bool = True):
        # inside an archive, "here" means the folder containing the archive
        dest = os.path.dirname(self.active.archive_path) if self.active.archive_path else self.cwd
        if not here:
            from PyQt6.QtWidgets import QFileDialog
            dest = QFileDialog.getExistingDirectory(self, "Extract to…", dest)
            if not dest:
                return
        self._run_file_operations([("extract", p, dest) for p in paths], "Extracted {done} archive(s)")

    def extract_archive_here(self, archive: str):
        """Extract the whole archive into the folder that contains it."""
        if archive:
            self._run_file_operations(
                [("extract", archive, os.path.dirname(archive) or "/")],
                "Extracted {done} archive(s)")

    def open_archive_default(self, archive: str):
        if archive:
            open_path(archive)

    def _extract_virtual(self, vpaths: list, dest: str):
        pairs = []
        for p in vpaths:
            split = archives.split_virtual(p)
            if split is not None and split[1]:
                pairs.append(split)
        if pairs:
            self._extract_pairs(pairs, dest)

    def _extract_virtual_to(self, vpaths: list):
        from PyQt6.QtWidgets import QFileDialog
        start = os.path.dirname(self.active.archive_path) if self.active.archive_path else self.cwd
        dest = QFileDialog.getExistingDirectory(self, "Extract to…", start)
        if dest:
            self._extract_virtual(vpaths, dest)

    def _extract_pairs(self, pairs: list, dest: str):
        """Copy-out / Extract selected: extract entries into a real folder
        off the UI thread, with a progress card for slow jobs and Undo."""
        if archives.split_virtual(dest or "") or not os.path.isdir(dest):
            self.toast.say("Choose a real folder to extract into")
            return
        by_archive: dict[str, list] = {}
        for archive, inner in pairs:
            by_archive.setdefault(archive, []).append(inner)

        def work(prog):
            created = []
            for archive, inners in by_archive.items():
                created += [str(p) for p in
                            archives.extract_entries(archive, inners, dest, prog)]
            return created

        job = _ArchiveJob(work)
        n = len(pairs)

        def start(job=job):
            card = self.taskdock.add(job.progress, f"Extracting {n} item{'s' if n != 1 else ''}",
                                     "download", job.cancel)
            def done(created, error):
                if error is not None:
                    if not self.taskdock.finish(card, "", [str(error)], False):
                        self.toast.say(str(error))
                    self._batch_done(job)
                    return
                if created:
                    self.redo_stack.clear()
                    self._push_history(self.undo_stack, f"Extract {n} item(s)",
                                       [("trash", p, "") for p in reversed(created)])
                if not self.taskdock.finish(card, f"Extracted {n} item(s)", [], False):
                    self.toast.say(f"Extracted {n} item(s) to {Path(dest).name or '/'}")
                for pane in self._all_panes():
                    if not pane.archive_path:
                        pane.refresh()
                self.update_status()
                self._batch_done(job)
            job.signals.done.connect(done)
            QThreadPool.globalInstance().start(job)

        # same serial queue as paste/drop: rapid extract-pastes cannot race
        self._keep_job(job)
        self._enqueue_batch(job, start)

    def open_archive_entry(self, vpath: str):
        """Double-click a file inside an archive: extract to cache, open it."""
        split = archives.split_virtual(vpath)
        if split is None or not split[1]:
            return
        cache = archives.cache_path_for(split[0], split[1])
        if cache.is_file():
            self.add_recent(vpath)
            open_path(str(cache))
            return
        self.toast.say(f"Extracting {Path(split[1]).name}…")
        job = _ArchiveJob(lambda _p: archives.extract_entry_to_cache(split[0], split[1]))
        def done(result, error):
            if error is not None:
                self.toast.say(str(error))
            else:
                self.add_recent(vpath)
                open_path(str(result))
        job.signals.done.connect(done)
        self._keep_job(job)
        QThreadPool.globalInstance().start(job)

    def open_nested_archive(self, vpath: str):
        """An archive inside an archive: extract it to cache and enter that
        copy like a folder (the breadcrumb shows the temporary copy)."""
        split = archives.split_virtual(vpath)
        if split is None or not split[1]:
            return
        self.toast.say(f"Opening nested archive {Path(split[1]).name}…")
        job = _ArchiveJob(lambda _p: archives.extract_entry_to_cache(split[0], split[1]))
        def done(result, error):
            if error is not None:
                self.toast.say(str(error))
            else:
                self.navigate(str(result))
        job.signals.done.connect(done)
        self._keep_job(job)
        QThreadPool.globalInstance().start(job)

    def link_selected(self, paths: list[str]):
        if self.active.archive_path:
            self.toast.say("Archives are read-only")
            return
        self._run_file_operations([("link", p, self.cwd) for p in paths], "Created {done} link(s)")

    # ── search inside files / recent files ──────────────────────────────────
    def content_search(self):
        if self.active.archive_path:
            self.active.start_search("here")     # name search inside the archive
            return
        if self.in_trash():
            return
        from dasma.ui.dialogs import ContentSearchDialog
        old = getattr(self, "_content_dlg", None)
        if old is not None:
            old.close()                                  # one search window at a time, never a pile
        dlg = ContentSearchDialog(self, self.cwd, self.show_hidden, self._open_from_search)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.finished.connect(lambda _r: setattr(self, "_content_dlg", None)
                             if getattr(self, "_content_dlg", None) is dlg else None)
        dlg.show()
        self._content_dlg = dlg                         # keep it alive (it is not modal)

    def _open_from_search(self, path: str):
        self._open(path)

    def recent_list(self) -> list[str]:
        try:
            return list(json.loads(str(self.settings.value("recent", "[]"))))
        except (ValueError, TypeError):
            return []

    def add_recent(self, path: str):
        r = [p for p in self.recent_list() if p != path]
        r.insert(0, path)
        self.settings.setValue("recent", json.dumps(r[:40]))

    def show_recent(self):
        from dasma.ui.dialogs import RecentDialog
        dlg = RecentDialog(self, self.recent_list(), self._open,
                           lambda p: self.active.reveal(p),
                           lambda: self.settings.setValue("recent", "[]"))
        dlg.exec()
        dlg.deleteLater()

    # ── drives and servers ──────────────────────────────────────────────────
    def _run_cmd(self, cmd: list[str], ok_text: str, timeout: int = 20) -> str | None:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            self.toast.say(f"{cmd[0]}: {e}")
            return None
        if r.returncode != 0:
            self.toast.say((r.stderr or r.stdout).strip().splitlines()[-1][:160] if (r.stderr or r.stdout).strip()
                           else f"{cmd[0]} failed")
            return None
        if ok_text:
            self.toast.say(ok_text)
        return r.stdout

    def unmount_path(self, path: str, eject: bool = False):
        if self.cwd.startswith(path.rstrip("/") + "/") or self.cwd == path:
            self.navigate(str(Path.home()))
        dev = ""
        if shutil.which("findmnt"):
            dev = (self._run_cmd(["findmnt", "-no", "SOURCE", "--target", path], "") or "").strip()
        done = False
        if dev.startswith("/dev/") and shutil.which("udisksctl"):
            done = self._run_cmd(["udisksctl", "unmount", "-b", dev], "Unmounted") is not None
            if done and eject:
                self._run_cmd(["udisksctl", "power-off", "-b", dev], "Safe to remove")
        elif shutil.which("gio"):
            done = self._run_cmd(["gio", "mount", "-e" if eject else "-u", path], "Unmounted") is not None
        elif shutil.which("umount"):
            done = self._run_cmd(["umount", path], "Unmounted") is not None
        if done:
            self.sidebar.rebuild(force=True)

    def mount_drive(self):
        if not shutil.which("lsblk"):
            self.toast.say("lsblk not found")
            return
        out = self._run_cmd(["lsblk", "-rnpo", "PATH,SIZE,FSTYPE,LABEL,MOUNTPOINT,TYPE"], "") or ""
        choices = {}
        for line in out.splitlines():
            f = [c.replace("\\x20", " ") for c in line.split(" ")]      # lsblk -r escapes spaces as \x20
            if (len(f) >= 6 and f[2] and not f[4] and f[5] in ("part", "disk", "crypt", "lvm")
                    and f[2] not in ("swap", "crypto_LUKS", "LVM2_member", "linux_raid_member")):
                choices[f"{f[0]}   {f[1]}   {f[2]}   {f[3]}".strip()] = f[0]
        if not choices:
            self.toast.say("No unmounted drives found")
            return
        label = prompt.ask_item(self, "Mount drive", "Pick a drive to mount:",
                                list(choices), ok="Mount", icon="drive")
        if label is None:
            return
        res = self._run_cmd(["udisksctl", "mount", "-b", choices[label]], "") if shutil.which("udisksctl") else None
        if res:
            where = res.strip().split(" at ", 1)[-1].rstrip(".")    # "Mounted /dev/sdb1 at /run/media/u/LABEL."
            self.sidebar.rebuild(force=True)
            if os.path.isdir(where):
                self.navigate(where)

    def connect_server(self):
        if not shutil.which("gio"):
            self.toast.say("gio is needed to connect to servers")
            return
        uri = prompt.ask_text(
            self, "Connect to server", "Server address", ok="Connect", icon="link",
            placeholder="smb://host/share",
            validator=lambda t: None if "://" in t.strip() else
            "Use a full address, like smb://host/share or sftp://user@host/path.")
        if uri is None:
            return
        uri = uri.strip()
        if self._run_cmd(["gio", "mount", uri], "Connected", 60) is None:
            return
        self.sidebar.rebuild(force=True)
        r = self._run_cmd(["gio", "info", "-a", "standard::target-uri", uri], "") or ""
        for line in r.splitlines():
            if "target-uri:" in line:
                from urllib.parse import unquote, urlparse
                u = urlparse(line.split(":", 1)[1].strip())
                if u.scheme == "file" and os.path.isdir(unquote(u.path)):
                    self.navigate(unquote(u.path))
                    return

    def new_item(self, folder: bool):
        p = self.active
        if p.archive_path:
            self.toast.say("Archives are read-only — extract first to add files")
            return
        if p.in_trash() or p.search_mode:
            return

        def run():
            name = "New Folder" if folder else "New File"
            dest = unique_dest(Path(p.cwd), name)
            if folder:
                dest.mkdir()
            else:
                dest.touch()
            p.pending_edit = str(dest)
            self.redo_stack.clear()
            self._push_history(self.undo_stack, f"New {'folder' if folder else 'file'} {dest.name}",
                               [("trash", str(dest), "")])
            QTimer.singleShot(1500, lambda: setattr(p, "pending_edit", None))
        self.guard(run)

    def show_properties(self, paths=None):
        """Properties of `paths` (the menu passes the items it was opened on); with no argument (the shortcut)
        the selection, or the current folder when nothing is selected."""
        sel = [p for p in paths if isinstance(p, str)] if isinstance(paths, (list, tuple)) else self.selected_paths()
        target = sel[0] if len(sel) == 1 else (self.cwd if not sel else None)
        split = archives.split_virtual(target) if target else None
        if split is None and sel and all(
                archives.split_virtual(p) and archives.split_virtual(p)[1] for p in sel):
            split = (archives.split_virtual(sel[0])[0], "")   # several entries: the archive itself
        if split is not None:
            dlg = _ArchivePropertiesDialog(self, split[0], split[1],
                                           actions=self._props_actions())
            dlg.show()
            dlg.raise_()
            self._archive_props = dlg
            return
        paths = sel if sel else [self.cwd]
        if len(paths) == 1 and is_mount_root(paths[0]):
            self.device_info(paths[0])       # a drive root is a drive, not a folder to count
            return
        dlg = PropertiesDialog(self, paths, actions=self._props_actions())
        dlg.show()
        dlg.raise_()
        self._props = dlg

    def open_terminal(self, folder: str | bool | None = None):
        d = folder if isinstance(folder, str) else self.cwd
        split = archives.split_virtual(d)
        if split is not None:
            d = os.path.dirname(split[0]) or "/"     # a terminal in the containing folder
        cmd = terminal_in(d)
        if not cmd or not spawn(cmd, cwd=d):
            self.toast.say("No terminal found — set $TERMINAL")

    # ── events ──────────────────────────────────────────────────────────────
    def open_quicklook(self, path: str):
        split = archives.split_virtual(path)
        if split is not None and split[1]:
            self._quicklook_archive_entry(split[0], split[1], path)
            return
        self.add_recent(path)
        if self.ql is None:
            from dasma.quicklook.overlay import QuickLook
            self.ql = QuickLook(self)
        if Path(path).suffix.lower() in QL_AUDIO:          # music always opens in the small player
            pg = self.ql._page("media")
            if pg.load(path):
                self.ql.page = pg
                if self.mini_audio is None:
                    from dasma.ui.miniplayer import MiniPlayer
                    self.mini_audio = MiniPlayer(self)
                if self.mini_vid is not None:
                    self.mini_vid.hide()
                self.mini_audio.start(pg)
                self.toast.say("▶  " + Path(path).name)
                return
        self.ql.show_file(path)

    def _quicklook_archive_entry(self, archive: str, inner: str, vpath: str):
        """Quick Look a file inside an archive: extract it (and, in the
        background, its folder-mates so prev/next can step) to the cache,
        then show the cached copy.  Bounded by archives.QL_MAX_BYTES."""
        cache = archives.cache_path_for(archive, inner)
        if cache.is_file():
            self.open_quicklook(str(cache))
            self._extract_ql_siblings(archive, inner)
            return
        self.toast.say(f"Extracting {Path(inner).name} for Quick Look…")
        job = _ArchiveJob(lambda _p: archives.extract_entry_to_cache(archive, inner))
        def done(result, error):
            if error is not None:
                self.toast.say(str(error))
                return
            self.open_quicklook(str(result))
            self._extract_ql_siblings(archive, inner)
        job.signals.done.connect(done)
        self._keep_job(job)
        QThreadPool.globalInstance().start(job)

    def _extract_ql_siblings(self, archive: str, inner: str):
        job = _ArchiveJob(lambda _p: archives.extract_siblings_to_cache(archive, inner))
        def done(_result, _error):
            ql = self.ql
            if ql is not None and ql.isVisible():
                try:
                    ql.b_prev.setEnabled(bool(ql._neighbour(-1)))
                    ql.b_next.setEnabled(bool(ql._neighbour(1)))
                except Exception:  # noqa: BLE001 - nav refresh is a nicety
                    pass
        job.signals.done.connect(done)
        self._keep_job(job)
        QThreadPool.globalInstance().start(job)

    def _quicklook_key(self) -> bool:
        if not self.space_quicklook or self.tools_on or (self.ql is not None and self.ql.isVisible()):
            return False
        fw = QApplication.focusWidget()
        if not isinstance(fw, QAbstractItemView) or fw.state() == QAbstractItemView.State.EditingState:
            return False
        pane = self._pane_of(fw)
        if pane is None:
            return False
        path = None
        if self._mm_t > self._kk_t:                       # the mouse moved last → the item under it
            path = pane.path_at_cursor()
        if not path:
            sel = pane.selected_paths()
            path = sel[0] if sel else pane.path_at_cursor()
        if not path or os.path.isdir(path):
            return False
        split = archives.split_virtual(path)
        if split is not None:
            if not split[1]:
                return False                    # the archive itself: Enter opens it as a folder
            e = pane.archive_entry(path)
            if e is not None and e.is_dir:
                return False
        elif not os.path.exists(path):
            return False
        self.open_quicklook(path)
        return True

    def _in_toolbar(self, w) -> bool:
        """True for the location bar, the toolbar button groups and the big folder title."""
        while isinstance(w, QWidget) and w is not self:
            if w.objectName() in ("group", "bigtitle"):
                return True
            w = w.parentWidget()
        return False

    def _restore_view_focus(self):
        if self.isVisible():
            self.activateWindow()
            self.active.current_view().setFocus()

    def eventFilter(self, obj, e):
        t = e.type()
        if t == QEvent.Type.Hide and obj is getattr(self, "ql", None):
            # Quick Look is its own window: closing it left keyboard focus
            # nowhere (audit BUG-9) — hand it back to the file view
            QTimer.singleShot(0, self._restore_view_focus)
            return False
        if t not in _WATCHED:
            return False                                          # almost every event: leave at once
        if (t == QEvent.Type.Wheel and (e.modifiers() & Qt.KeyboardModifier.ControlModifier)
                and isinstance(obj, QWidget) and self.isActiveWindow() and self._in_toolbar(obj)):
            dy = e.angleDelta().y()
            if dy:
                self._toolbar_zoom(1 if dy > 0 else -1)
            return True                                       # Ctrl + wheel over the toolbar: bigger / smaller toolbar
        if t == QEvent.Type.MouseMove:
            self._mm_t = time.monotonic()
        elif t == QEvent.Type.KeyPress and self.isActiveWindow():
            if e.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right,
                           Qt.Key.Key_Home, Qt.Key.Key_End, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
                self._kk_t = time.monotonic()
            elif (e.key() == Qt.Key.Key_Space and e.modifiers() == Qt.KeyboardModifier.NoModifier
                  and not e.isAutoRepeat() and self._quicklook_key()):
                return True
        if (t in (QEvent.Type.MouseButtonPress, QEvent.Type.FocusIn) and len(self.panes) > 1
                and isinstance(obj, QWidget)):
            p = self._pane_of(obj)
            if p is not None and p is not self.active:
                self.set_active(p)               # whichever pane you click or focus becomes the active one
        if t == QEvent.Type.MouseButtonPress and self.isActiveWindow():
            if e.button() == Qt.MouseButton.BackButton:
                if self.tools_on:
                    if not self.tools.go_back():
                        self.show_tools(False)
                    return True
                self.active.go_back()
                return True
            if e.button() == Qt.MouseButton.ForwardButton:
                self.active.go_forward()
                return True
        return super().eventFilter(obj, e)

    def changeEvent(self, e):
        if (e.type() == QEvent.Type.ApplicationPaletteChange and theme.follows_system()
                and getattr(self, "_pal_timer", None) is not None):
            self._pal_timer.start()
        # Pause the always-on status poll when the window is hidden (daemon mode, minimised while
        # other windows are shown…): it only updates the status line, which nobody sees. It is
        # restarted in showEvent / bring_to_front.
        if e.type() == QEvent.Type.WindowStateChange and hasattr(self, "_status_poll"):
            if self.isVisible() and not self.isMinimized():
                if not self._status_poll.isActive():
                    self._status_poll.start()
            else:
                self._status_poll.stop()
        super().changeEvent(e)

    def _app_filter(self, on: bool):
        """The app-wide event filter (Ctrl+wheel on the toolbar, Back/Forward buttons, Space = Quick Look …) runs
        Python for EVERY event of the application, so a hidden spare window must not keep one installed."""
        app = QApplication.instance()
        if on:
            app.installEventFilter(self)
        else:
            app.removeEventFilter(self)

    def hideEvent(self, e):
        super().hideEvent(e)
        self._app_filter(False)

    def showEvent(self, e):
        super().showEvent(e)
        self._app_filter(True)
        if hasattr(self, "_status_poll") and not self._status_poll.isActive():
            self._status_poll.start()

    def bring_to_front(self):
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()
        if hasattr(self, "_status_poll") and not self._status_poll.isActive():
            self._status_poll.start()
        self._do_status()

    @staticmethod
    def all_windows() -> list:
        return [w for w in QApplication.topLevelWidgets() if isinstance(w, FileManager)]

    def quit_app(self):
        """Quit the whole application (every window)."""
        for w in self.all_windows():
            w._quitting = True
        for w in self.all_windows():
            w.close()
        QApplication.quit()

    def stop_media(self):
        """Silence everything this window plays (corner players, Quick Look, preview video)."""
        for m in (self.mini_audio, self.mini_vid):
            if m is not None:
                try:
                    m.stop()
                except Exception:
                    pass
        if self.ql is not None:
            try:
                self.ql.shutdown()
            except Exception:
                pass
        if self.preview.video:
            self.preview.video.stop()

    def _save_state(self):
        try:
            split = archives.split_virtual(self.cwd or "")
            current = (os.path.dirname(split[0]) if split else
                       self.cwd if self.cwd and os.path.isdir(self.cwd) else str(Path.home()))
            self.settings.setValue("last_directory", current)
            self._capture_tab()
            self.settings.setValue("saved_tabs", json.dumps(
                [p for p in self._tab_paths if os.path.isdir(p) or archives.split_virtual(p)]))
            self.settings.setValue("pinned_tabs", json.dumps([t.path for t in self.tabs if t.pinned]))
            if self.remember_geometry:
                self.settings.setValue("geometry", self.saveGeometry())
        except Exception:
            pass

    def closeEvent(self, e):
        self._save_state()
        self.stop_media()                                  # closing the window must also end the music / video
        others = [w for w in self.all_windows() if w is not self]
        if self.keep_running and not self._quitting and not any(w.isVisible() for w in others):
            # the last visible window only hides: the next launch shows it at once.  Give back what is cheap to rebuild.
            if self.ql is not None and self.ql.isVisible():
                self.ql.close()
            for p in self._all_panes():
                p.proxy.reset_thumbs()
                p.aproxy.src.reset_thumbs()
                if p.sproxy is not None:
                    p.sproxy.src.reset_thumbs()
            e.ignore()
            self.hide()
            return
        super().closeEvent(e)
        if not any(w.isVisible() for w in others):           # nothing left to see (a hidden spare window does not count)
            QApplication.quit()
