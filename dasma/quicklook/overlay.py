"""The Quick Look window itself.

Contains: QuickLook (opens on Space, picks the right page for a file, previous /
next / close inline in the viewers' top control line, fullscreen / immersive mode,
save / close handling).  No header bar (4.0.0): the filename lives in the
window title and the info cards, content gets the whole window.  Frameless
(4.3.0): no inset, no rounded panel around the page — content runs
edge-to-edge and the pills float over it.
Send this file for: opening / closing Quick Look, which page is chosen, its docks.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QEvent, QFileInfo, QTimer, Qt, QVariantAnimation
from PyQt6.QtGui import QColor, QCursor, QKeySequence, QPainter
from PyQt6.QtWidgets import (
    QApplication, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget,
)

from dasma.files.filetypes import mime_db
from dasma.core.formatting import human_size, natural_key
from dasma.quicklook.common import (
    QL_AUDIO, QL_LINE_GAP, QL_LINE_H, QL_LINE_INSET, QL_LINE_Y, QL_TEXT_MIMES, QL_VIDEO, bar_css, compact_btn,
)
from dasma.style.theme import solid, theme
from dasma.widgets.toast import Toast

# Page modules are imported on first use of their kind (4.8.0): importing
# the overlay used to pull in every page (PDF, media, slides, text…) plus
# the mini-player and preview panel, so the first Quick Look of any kind
# paid for all of them (~210 ms).  Now an image QL imports only the image
# page.  _SLIDE_EXT mirrors quicklook.slides.SLIDE_EXT (kept in sync by
# qa/test48_perf.py) so kind_of need not import slides to rule it out.
_PAGE_MODULES = {"image": ("dasma.quicklook.image", "ImagePage"),
                 "pdf": ("dasma.quicklook.pdf", "PdfPage"),
                 "media": ("dasma.quicklook.media_page", "MediaPage"),
                 "text": ("dasma.quicklook.text", "TextPage"),
                 "slides": ("dasma.quicklook.slides", "SlidesPage"),
                 "info": ("dasma.quicklook.info", "InfoPage")}
_SLIDE_EXT = {".ppt", ".pptx", ".odp", ".pps", ".ppsx"}

if TYPE_CHECKING:  # only for readers / IDEs — never runs, so it cannot create import cycles
    from dasma.quicklook.common import QlPage
    from dasma.ui.window import FileManager

# Fullscreen chrome (4.7.0, user order): in fullscreen the whole top
# control line — page pills plus prev/next/close — hides; moving the
# mouse into the top edge zone brings it back, moving away hides it
# again after a short delay.  Windowed behaviour is unchanged (visual
# pages auto-hide after ~2.6 s idle, text pages never do).
FS_TOP_ZONE = QL_LINE_Y + QL_LINE_H + 12     # mouse y ≤ this reveals (64)
FS_ENTER_MS = 1800                           # brief show on entering / stepping
FS_HIDE_MS = 1100                            # hide this long after leaving the zone
FS_CURSOR_MS = 2000                          # blank the cursor after this idle
WIN_HIDE_MS = 2600                           # windowed auto-hide (unchanged)


class QuickLook(QWidget):
    def __init__(self, win: "FileManager"):
        super().__init__(win.centralWidget())
        self.win = win
        self.path = ""
        self.page: QlPage | None = None
        self.pages: dict = {}
        self.hide()
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.parentWidget().installEventFilter(self)
        theme.changed.connect(self.update)
        self.immersive = False
        self._was = (False, False)
        v = QVBoxLayout(self)
        self.lay = v
        v.setContentsMargins(0, 0, 0, 0)       # frameless: page = whole overlay
        v.setSpacing(0)
        self.stack = QStackedWidget()
        v.addWidget(self.stack, 1)
        # One control line (4.1.0, user correction): previous / next /
        # close sit IN LINE with each viewer's other options at the top
        # right — never bottom docks.  Pages reserve this width so their
        # own right pill ends before it; one coherent line, no slab.
        self.nav_dock = QFrame(self)
        self.nav_dock.setObjectName("pdfbar")
        dr = QHBoxLayout(self.nav_dock)
        dr.setContentsMargins(6, 4, 6, 4)
        dr.setSpacing(2)
        self.b_prev = compact_btn("back", "Previous file  (Alt+Left)", lambda: self.step(-1))
        self.b_mini = compact_btn("pip", "Minimize to a small player in the corner", self.minimize)
        self.b_mini.hide()
        self.b_next = compact_btn("forward", "Next file  (Alt+Right)", lambda: self.step(1))
        self.b_close = compact_btn("close", "Close  ·  Esc", self.request_close)
        for b in (self.b_prev, self.b_mini, self.b_next, self.b_close):
            dr.addWidget(b)
        self._title_before = None
        self._restyle_docks()
        theme.changed.connect(self._restyle_docks)
        self.toast = Toast(self)
        self.base_info = ""
        # smart chrome (3.9.0): on visual pages the docks + page bars
        # auto-hide after a short idle; the layout collapses and the
        # content takes the whole window.  Any mouse move / wheel / key
        # brings it back.  Editing, searching or hovering the chrome
        # pins it.  Text pages never auto-hide windowed (you are typing
        # there).  Fullscreen (4.7.0): every page's top line hides and
        # only the mouse entering the top edge zone reveals it; keys
        # keep working hidden and never reveal it.
        self.chrome_shown = True
        # chrome fades (4.6.0, Apple HUD feel) instead of popping; the
        # dock + page pills fade together and hide only once fully
        # faded, show instantly then fade in
        # opacity effect installed only while a fade runs: a permanent
        # effect re-renders the dock subtree offscreen on every frame
        # painted under it (5.5.0 smoothness audit)
        self._dock_fx = QGraphicsOpacityEffect(self.nav_dock)
        self._dock_fx.setOpacity(1.0)
        self._dock_opacity = 1.0
        self._bar_fx: dict = {}          # page pill -> its fade effect
        self._fade_bars: list = []       # pills in the current fade
        self._chrome_anim = QVariantAnimation(self, duration=220)
        self._chrome_anim.valueChanged.connect(self._chrome_fade)
        self._chrome_anim.finished.connect(self._chrome_fade_done)
        self._chrome_t = QTimer(self, singleShot=True, interval=WIN_HIDE_MS)
        self._chrome_t.timeout.connect(self._chrome_idle)
        self._cursor_t = QTimer(self, singleShot=True, interval=FS_CURSOR_MS)
        self._cursor_t.timeout.connect(self._cursor_idle)
        self._cursor_blank = False
        QApplication.instance().installEventFilter(self)

    def _restyle_docks(self):
        self.nav_dock.setStyleSheet(bar_css())

    def nav_reserve(self) -> int:
        """Width pages must leave at the top-right for prev/next/close:
        the dock plus the QL_LINE_GAP between the page pill and the dock
        (page and overlay share edges now — frameless, 4.3.0)."""
        if not hasattr(self, "nav_dock"):
            return 0
        self.nav_dock.adjustSize()
        return self.nav_dock.width() + QL_LINE_GAP

    def _place_docks(self):
        """Prev/next/close inline at the end of the top control line.

        Frameless (4.3.0): the page fills the overlay, so page pills and
        the dock share QL_LINE_Y / QL_LINE_INSET exactly — one line, same
        y, height and vertical centre, symmetrical insets."""
        if not hasattr(self, "nav_dock"):
            return
        d = self.nav_dock
        d.adjustSize()
        d.move(max(QL_LINE_INSET, self.width() - d.width() - QL_LINE_INSET),
               QL_LINE_Y)
        d.raise_()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.isVisible():
            if self._fs():
                self._fs_reveal(FS_ENTER_MS)   # entering / monitor change
            else:
                self._chrome_activity()        # resizing wakes the chrome
        self._place_docks()

    def say(self, msg: str):
        self.toast.say(msg)

    def set_info(self, extra: str = ""):
        # no header bar any more (4.0.0): detail lives in info cards;
        # kept as data so pages can still report it
        self.detail_info = self.base_info + (f"   ·   {extra}" if extra else "")

    def eventFilter(self, obj, e):
        if self.isVisible() and e.type() in (QEvent.Type.MouseMove, QEvent.Type.Wheel,
                                             QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress):
            if self._fs():
                self._fs_activity(obj, e)
            else:
                self._chrome_activity()
        if obj is self.parentWidget() and e.type() == QEvent.Type.Resize and self.isVisible():
            self.setGeometry(self.parentWidget().rect())
        elif (e.type() == QEvent.Type.KeyPress and self.isVisible() and obj is self.win
              and QApplication.focusWidget() is None):       # nobody has focus (full screen just changed): do not lose the key
            self.setFocus()
            self.keyPressEvent(e)
            return True
        return super().eventFilter(obj, e)

    def set_immersive(self, on: bool):
        """Full screen: the whole window becomes just the player."""
        if on == self.immersive:
            return
        self.immersive = on
        w = self.win
        if on:
            self._was = (w.isFullScreen(), w.isMaximized())
            self.setParent(w)                       # cover the whole window, margins and all
            w.installEventFilter(self)
            w.showFullScreen()
        else:
            self.setParent(w.centralWidget())
            if not self._was[0]:
                w.showMaximized() if self._was[1] else w.showNormal()
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.update()
        self._refocus()                                   # re-parenting dropped the keyboard focus: Esc / F must still reach us
        def _settle():
            if self.geometry() != self.parentWidget().rect():
                self.setGeometry(self.parentWidget().rect())
                self._refocus()
        QTimer.singleShot(120, _settle)   # after the compositor resizes us
        # top line follows the chrome state in both modes (4.7.0):
        # entering shows it briefly, then it hides until the mouse
        # visits the top edge; leaving shows it under windowed rules
        if self.page is not None:
            self.page.fs_sync(on)
        if on:
            self._fs_reveal(FS_ENTER_MS)
        else:
            self._unblank_cursor()
            self._cursor_t.stop()
            self._set_chrome(True)
            self._arm_chrome_timer()

    def _refocus(self):
        if self.isVisible():
            self.activateWindow()
            self.setFocus(Qt.FocusReason.OtherFocusReason)

    # ── smart auto-hiding chrome ──
    def _fs(self) -> bool:
        """Fullscreen for chrome purposes: Quick Look immersive, or the
        whole window fullscreened by the compositor."""
        return bool(self.immersive or self.win.isFullScreen())

    def _chrome_page(self):
        pg = self.page
        return pg if (pg is not None and getattr(pg, "auto_hide_chrome", False)) else None

    def _arm_chrome_timer(self, ms: int | None = None):
        """(Re)start the hide timer with the right delay for the mode;
        stopped entirely when windowed chrome may never hide."""
        if ms is None:
            if self._fs():
                ms = FS_HIDE_MS
            elif self._chrome_page() is not None:
                ms = WIN_HIDE_MS
            else:
                self._chrome_t.stop()
                return
        self._chrome_t.setInterval(ms)
        self._chrome_t.start()

    def _chrome_activity(self):
        """Windowed activity: any move / wheel / key / click wakes the
        chrome on auto-hide pages and restarts the idle timer."""
        if self._chrome_page() is None:
            return
        if not self.chrome_shown:
            self._set_chrome(True)
        self._arm_chrome_timer()

    def _fs_reveal(self, hide_after: int | None = FS_HIDE_MS):
        if not self.chrome_shown:
            self._set_chrome(True)
        self._unblank_cursor()
        self._cursor_t.start()
        if hide_after is None:
            self._chrome_t.stop()        # mouse is in the top zone: stay
        else:
            self._arm_chrome_timer(hide_after)

    def _fs_activity(self, obj, e):
        """Fullscreen activity: only the mouse in the top edge zone
        reveals the top line.  Keys / wheel / clicks elsewhere keep
        working hidden; any mouse move un-blanks the cursor."""
        t = e.type()
        if t not in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress):
            return
        y = self._event_y(obj, e)
        if y is None:
            return
        self._unblank_cursor()
        self._cursor_t.start()
        if y <= FS_TOP_ZONE:
            self._fs_reveal(None)        # in the zone: shown, no timer
        elif self.chrome_shown:
            self._arm_chrome_timer(FS_HIDE_MS)   # moved away: hide soon

    def _event_y(self, obj, e) -> int | None:
        """Mouse y in overlay coordinates, or None outside the overlay."""
        try:
            p = self.mapFromGlobal(e.globalPosition().toPoint())
        except Exception:  # noqa: BLE001 - synthetic events may lack it
            if not isinstance(obj, QWidget):
                return None
            try:
                p = obj.mapTo(self, e.position().toPoint())
            except Exception:  # noqa: BLE001
                return None
        if not self.rect().contains(p):
            return None
        return p.y()

    def _chrome_pinned(self) -> bool:
        """Chrome must stay: a tool/card/search is open in the line, a
        menu popup is up, or keyboard focus sits inside the chrome
        itself (find field, page number…).  Focus in the content —
        typing code, for one — never pins it."""
        pg = self.page
        if pg is not None and pg.chrome_pinned():
            return True
        if QApplication.activePopupWidget() is not None:
            return True
        fw = QApplication.focusWidget()
        if fw is None:
            return False
        hosts = [self.nav_dock] + (pg.chrome_bars() if pg is not None else [])
        return any(fw is h or h.isAncestorOf(fw) for h in hosts)

    def _chrome_idle(self):
        if not self.isVisible() or self.page is None:
            return
        if not self._fs() and self._chrome_page() is None:
            return                       # windowed text/info: never hides
        if self._chrome_pinned():
            self._arm_chrome_timer(700)  # check again once the tool closes
            return
        # a parked pointer does not pin chrome (video-player behaviour)
        self._set_chrome(False)

    # ── cursor blanking: fullscreen + hidden chrome + idle mouse ──
    def _cursor_idle(self):
        if self.isVisible() and self._fs() and not self.chrome_shown \
                and not self._cursor_blank:
            QApplication.setOverrideCursor(QCursor(Qt.CursorShape.BlankCursor))
            self._cursor_blank = True

    def _unblank_cursor(self):
        if self._cursor_blank:
            QApplication.restoreOverrideCursor()
            self._cursor_blank = False

    def _dock_attach(self):
        try:
            attached = self.nav_dock.graphicsEffect() is self._dock_fx
        except RuntimeError:
            attached = False
        if not attached:
            self._dock_fx = QGraphicsOpacityEffect(self.nav_dock)
            self._dock_fx.setOpacity(self._dock_opacity)
            self.nav_dock.setGraphicsEffect(self._dock_fx)

    def _bar_effect(self, bar) -> QGraphicsOpacityEffect:
        fx = self._bar_fx.get(bar)
        if fx is None:
            fx = QGraphicsOpacityEffect(bar)
            fx.setOpacity(self._dock_opacity)
            bar.setGraphicsEffect(fx)
            self._bar_fx[bar] = fx
        return fx

    def _chrome_fade(self, x):
        v = float(x)
        self._dock_opacity = v
        self._dock_fx.setOpacity(v)
        for bar in self._fade_bars:
            fx = self._bar_fx.get(bar)
            if fx is not None:
                try:
                    fx.setOpacity(v)
                except RuntimeError:     # pill deleted mid-fade
                    pass

    def _chrome_fade_done(self):
        if not self.chrome_shown:
            self.nav_dock.hide()
            for bar in self._fade_bars:
                try:
                    bar.hide()
                except RuntimeError:
                    pass
        # back to native painting once the fade is over
        for bar in self._fade_bars:
            fx = self._bar_fx.pop(bar, None)
            if fx is not None:
                try:
                    if bar.graphicsEffect() is fx:
                        bar.setGraphicsEffect(None)
                except RuntimeError:
                    pass
        self._fade_bars = []
        if self.chrome_shown:
            try:
                if self.nav_dock.graphicsEffect() is self._dock_fx:
                    self.nav_dock.setGraphicsEffect(None)   # native at rest
            except RuntimeError:
                pass
        if not self.chrome_shown and self.page is not None:
            refresh = getattr(self.page, "_refresh_chrome", None)
            if refresh is not None:
                refresh()                # placement sees the hidden line

    def _set_chrome(self, on: bool):
        self.chrome_shown = on
        pg = self.page
        bars = pg.chrome_bars() if pg is not None else []
        # interrupted fade: strip effects from pills no longer fading
        # (they accumulated per fullscreen toggle, 5.5.0 audit)
        for bar, fx in list(self._bar_fx.items()):
            if bar not in bars:
                self._bar_fx.pop(bar, None)
                try:
                    if bar.graphicsEffect() is fx:
                        bar.setGraphicsEffect(None)
                except RuntimeError:
                    pass
        self._fade_bars = list(bars)
        self._dock_attach()
        if on:
            self.nav_dock.show()
            self._place_docks()
            for b in bars:
                self._bar_effect(b)      # start from the dock's opacity
                b.setVisible(True)
            self._unblank_cursor()
            if pg is not None:
                refresh = getattr(pg, "_refresh_chrome", None)
                if refresh is not None:
                    refresh()
        else:
            for b in bars:
                self._bar_effect(b)
        self._chrome_anim.stop()
        self._chrome_anim.setStartValue(self._dock_opacity)
        self._chrome_anim.setEndValue(1.0 if on else 0.0)
        self._chrome_anim.start()

    def _reset_chrome_visual(self):
        """Instant fully-shown chrome (new file, restore): no fade
        leftovers on the dock or either page's pills."""
        self._chrome_anim.stop()
        self._fade_bars = []
        for bar, fx in list(self._bar_fx.items()):
            try:
                if bar.graphicsEffect() is fx:
                    bar.setGraphicsEffect(None)
            except RuntimeError:
                pass
        self._bar_fx.clear()
        self.chrome_shown = True
        self._dock_opacity = 1.0
        try:
            if self.nav_dock.graphicsEffect() is self._dock_fx:
                self.nav_dock.setGraphicsEffect(None)
        except RuntimeError:
            pass
        self.nav_dock.setVisible(True)
        self._place_docks()
        if self.page is not None:
            for b in self.page.chrome_bars():
                b.setVisible(True)
            refresh = getattr(self.page, "_refresh_chrome", None)
            if refresh is not None:
                refresh()

    def paintEvent(self, _):
        # frameless (4.3.0): one flat full-bleed surface, square corners —
        # no rounded panel outlining the view
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#000") if self.immersive else solid("panel"))

    # ── choosing a page ──
    def _page(self, kind: str) -> QlPage:
        pg = self.pages.get(kind)
        if pg is None:
            import importlib
            module, cls = _PAGE_MODULES[kind]
            pg = getattr(importlib.import_module(module), cls)(self)
            self.pages[kind] = pg
            self.stack.addWidget(pg)
        return pg

    def _is(self, kind: str, pg=None) -> bool:
        """Is `pg` (default: the current page) the `kind` page?  Identity
        against the pages dict, so no page module is imported to ask."""
        pg = self.page if pg is None else pg
        return pg is not None and pg is self.pages.get(kind)

    @staticmethod
    def kind_of(path: str) -> str:
        ext = Path(path).suffix.lower()
        mime = mime_db.mimeTypeForFile(QFileInfo(path)).name()
        if ext in QL_AUDIO or ext in QL_VIDEO or mime.startswith(("audio/", "video/")):
            return "media"
        if mime.startswith("image/") or ext == ".svg":
            return "image"
        if mime == "application/pdf" or ext == ".pdf":
            return "pdf"
        if ext in _SLIDE_EXT or "presentation" in mime:
            return "slides"
        if mime.startswith("text/") or mime in QL_TEXT_MIMES:
            return "text"
        # last resort extension list lives on the preview panel; importing
        # it here is free in the real app (the window already has it) and
        # only happens for files no earlier rule claimed
        from dasma.ui.preview_panel import PreviewPanel
        if ext in PreviewPanel.TEXT_EXT:
            return "text"
        return "sniff"

    def _header(self, path: str):
        fi = QFileInfo(path)
        mt = mime_db.mimeTypeForFile(fi)
        self.path = path
        self._full_name = fi.fileName()
        self.base_info = f"{mt.comment() or mt.name()}   ·   {human_size(fi.size())}"
        self.detail_info = self.base_info
        if self._title_before is None:
            self._title_before = self.win.windowTitle()
        self.win.setWindowTitle(f"{self._full_name} — Dasma")

    def _restore_title(self):
        if self._title_before is not None:
            self.win.setWindowTitle(self._title_before)
            self._title_before = None

    def minimize(self):
        pg = self.page
        if not self._is("media", pg):
            return
        from dasma.ui.miniplayer import MiniPlayer, MiniVideo
        self.set_immersive(False)
        w = self.win
        if pg.is_video:
            if w.mini_vid is None:
                w.mini_vid = MiniVideo(w)
            if w.mini_audio is not None:
                w.mini_audio.hide()
            m = w.mini_vid
        else:
            if w.mini_audio is None:
                w.mini_audio = MiniPlayer(w)
            if w.mini_vid is not None:
                w.mini_vid.hide()
            m = w.mini_audio
        self.hide()
        self._restore_title()
        m.start(pg)
        w.active.current_view().setFocus()

    def restore_media(self):
        pg = self.pages.get("media")
        if pg is None or not pg.path:
            return
        self._header(pg.path)
        self.page = pg
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.show()
        self.stack.setCurrentWidget(pg)
        self.b_mini.setVisible(True)
        self.b_prev.setEnabled(bool(self._neighbour(-1)))
        self.b_next.setEnabled(bool(self._neighbour(1)))
        self._reset_chrome_visual()
        self._arm_chrome_timer()
        pg.setFocus()

    def show_file(self, path: str):
        if self.isVisible() and not self._confirm_leave():
            return
        kind = self.kind_of(path)
        self._header(path)
        mini = self.win.mini
        if mini is not None and mini.isVisible() and kind == "media":
            mini.hide()                                       # the full player takes over
        keep = (mini is not None and mini.isVisible() and kind != "media"
                and self._is("media"))         # music keeps playing under other previews
        if self.page is not None and not keep:
            self.page.unload()
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.show()
        ok = False
        pg = None
        order = [kind] if kind != "sniff" else ["text"]
        for k in order:
            try:
                pg = self._page(k)
                ok = pg.load(path)
            except Exception as e:  # noqa: BLE001
                print(f"[quicklook] {k}: {e}", file=sys.stderr)
                ok = False
            if ok:
                break
        msg = ""
        if not ok:
            if kind in ("media", "pdf"):
                msg = {"media": "Playing media needs QtMultimedia:  sudo pacman -S qt6-multimedia qt6-multimedia-ffmpeg",
                       "pdf": "Showing PDFs needs QtPdf or poppler:  sudo pacman -S poppler"}[kind]
            pg = self._page("info")
            pg.load(path, msg)
        self.page = pg
        self.b_mini.setVisible(self._is("media", pg))
        # fullscreen survives stepping to the next/previous file
        # (4.7.0): prev/next revealed at the top edge must stay usable
        self.stack.setCurrentWidget(pg)
        self.b_prev.setEnabled(bool(self._neighbour(-1)))
        self.b_next.setEnabled(bool(self._neighbour(1)))
        pg.fs_sync(self.immersive)
        self._reset_chrome_visual()
        if self._fs():
            self._unblank_cursor()
            self._cursor_t.start()
            self._arm_chrome_timer(FS_ENTER_MS)
        else:
            self._arm_chrome_timer()
        self.setFocus()
        if self._is("text", pg) or self._is("media", pg):
            pg.setFocus()

    # ── moving between files of the folder ──
    def _siblings(self) -> list:
        d = os.path.dirname(self.path)
        try:
            names = [n for n in os.listdir(d) if os.path.isfile(os.path.join(d, n))
                     and (self.win.show_hidden or not n.startswith("."))]
        except OSError:
            return []
        return [os.path.join(d, n) for n in sorted(names, key=natural_key)]

    def _neighbour(self, d: int) -> str | None:
        sib = self._siblings()
        if self.path in sib:
            i = sib.index(self.path) + d
            if 0 <= i < len(sib):
                return sib[i]
        return None

    def step(self, d: int):
        n = self._neighbour(d)
        if n:
            self.show_file(n)

    # ── leaving ──
    def _confirm_leave(self) -> bool:
        if self.page is None or not self.page.dirty():
            return True
        from dasma.widgets import prompt
        r, _all = prompt.ask_choice(
            self, "Unsaved changes",
            f"“{os.path.basename(self.path)}” has changes that are not saved yet. "
            "Discard throws them away for good.",
            [("discard", "Discard", "danger_text"), ("save", "Save", "primary")],
            icon="save", default="save")
        if r == "save":
            return self.page.save(False)
        return r == "discard"

    def request_close(self):
        if not self._confirm_leave():
            return
        self.set_immersive(False)
        self._chrome_t.stop()
        self._cursor_t.stop()
        self._unblank_cursor()
        self.shutdown(keep_music=True)
        self.hide()
        self._restore_title()
        self.win.active.current_view().setFocus()

    def shutdown(self, keep_music: bool = False):
        mini = self.win.mini
        playing_mini = keep_music and mini is not None and mini.isVisible()
        for pg in self.pages.values():
            if playing_mini and self._is("media", pg):
                continue                                      # the mini player is still using it
            pg.unload()

    def keyPressEvent(self, e):
        k, m = e.key(), e.modifiers()
        if k == Qt.Key.Key_Escape:
            if not (self.page and self.page.escape()):
                self.request_close()
        elif e.matches(QKeySequence.StandardKey.Save):
            if self.page:
                self.page.save(False)
        elif (m & Qt.KeyboardModifier.ControlModifier and hasattr(self.page, "zoom_key")
              and self.page.zoom_key(k)):
            pass
        elif (self._is("image") and not (m & ~Qt.KeyboardModifier.ShiftModifier)
              and self.page.zoom_key(k)):
            pass
        elif hasattr(self.page, "nav_key") and self.page.nav_key(e):
            pass
        elif m & Qt.KeyboardModifier.AltModifier and k in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.step(-1 if k == Qt.Key.Key_Left else 1)
        elif k in (Qt.Key.Key_Left, Qt.Key.Key_Right) and (self._is("image") or self._is("info")) and not m:
            self.step(-1 if k == Qt.Key.Key_Left else 1)
        else:
            super().keyPressEvent(e)
