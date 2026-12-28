"""Quick Look: presentations (PPT/PPTX/ODP) — filmstrip, canvas, notes,
sorter, present mode (3.7.0, research in VIEWER_RESEARCH.md).

Engine, honestly: there is no native slide renderer in-tree, so slides are
converted to PDF by LibreOffice headless (async, cached by path+mtime+size
under the cache dir) and rendered by the same paged engine as the PDF page.
Animations/transitions are not played, and the UI says so.  Without
LibreOffice the deck still opens: slide text + speaker notes are parsed
from the pptx/odp zip with the stdlib and shown as a readable outline.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile

from PyQt6.QtCore import QObject, QRectF, QRunnable, QSize, QThreadPool, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QStackedWidget, QVBoxLayout, QWidget,
)

from dasma.quicklook.common import (
    QL_LINE_GAP, QL_LINE_H, QL_LINE_INSET, QL_LINE_Y, QlPage, anchor_below, bar_css, compact_btn,
)
from dasma.quicklook.pdf import (
    SIDE_MAX, SIDE_MIN, PdfRenderer, PdfSource, _EdgeGrip, _PdfSig, _save_side_width,
    _saved_side_width,
)
from dasma.style.theme import display_font, theme
from dasma.widgets.expressive_widgets import LoadingCookie

SLIDE_EXT = {".ppt", ".pptx", ".odp", ".pps", ".ppsx"}
_NS = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main",
       "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
       "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0"}


def _cache_pdf(path: str) -> str:
    st = os.stat(path)
    key = hashlib.sha256(f"{os.path.realpath(path)}|{st.st_mtime_ns}|{st.st_size}".encode()).hexdigest()[:24]
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    d = os.path.join(base, "dasma", "slides")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, key + ".pdf")


def _convert(path: str, cancel) -> str:
    """LibreOffice headless → cached PDF.  Returns '' when unavailable/failed."""
    out = _cache_pdf(path)
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return out
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return ""
    tmpdir = out + ".tmpdir"
    shutil.rmtree(tmpdir, ignore_errors=True)
    os.makedirs(tmpdir, exist_ok=True)
    try:
        proc = subprocess.Popen(
            [soffice, "--headless", "--norestore", "--convert-to", "pdf",
             "--outdir", tmpdir, path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={**os.environ, "HOME": tmpdir})
        while proc.poll() is None:
            if cancel():
                proc.kill()
                return ""
            try:
                proc.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                pass
        made = [os.path.join(tmpdir, f) for f in os.listdir(tmpdir) if f.endswith(".pdf")]
        if made and os.path.getsize(made[0]) > 0:
            os.replace(made[0], out)
            return out
        return ""
    except OSError:
        return ""
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _slide_texts(path: str) -> tuple[list[str], list[str]]:
    """(slide texts, speaker notes) parsed from pptx/odp zip, stdlib only."""
    texts: list[str] = []
    notes: list[str] = []
    try:
        zf = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile):
        return texts, notes
    names = zf.namelist()
    def num(n):
        m = re.search(r"(\d+)", os.path.basename(n))
        return int(m.group(1)) if m else 0
    slide_files = sorted((n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)), key=num)
    note_files = {num(n): n for n in names if re.match(r"ppt/notesSlides/notesSlide\d+\.xml$", n)}
    for i, name in enumerate(slide_files, 1):
        try:
            root = ET.fromstring(zf.read(name))
            texts.append("\n".join(t.text or "" for t in root.iter(f"{{{_NS['a']}}}t")).strip())
        except ET.ParseError:
            texts.append("")
        note = ""
        if i in note_files:
            try:
                root = ET.fromstring(zf.read(note_files[i]))
                lines = [t.text or "" for t in root.iter(f"{{{_NS['a']}}}t")]
                note = "\n".join(x for x in lines if x.strip() and not x.strip().isdigit()).strip()
            except ET.ParseError:
                note = ""
        notes.append(note)
    if not texts and "content.xml" in names:            # ODP
        try:
            root = ET.fromstring(zf.read("content.xml"))
            for page in root.iter():
                if page.tag.endswith("}page"):
                    texts.append("\n".join(t.text or "" for t in page.iter(f"{{{_NS['text']}}}p")).strip())
                    notes.append("")
        except ET.ParseError:
            pass
    return texts, notes


class _Sig(QObject):
    done = pyqtSignal(int, str, object, object)     # gen, pdf path, texts, notes


class _Job(QRunnable):
    def __init__(self, gen, path, sig):
        super().__init__()
        self.gen, self.path, self.sig = gen, path, sig
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        texts, notes = _slide_texts(self.path)
        pdf = "" if self._cancelled else _convert(self.path, lambda: self._cancelled)
        if not self._cancelled:
            try:
                self.sig.done.emit(self.gen, pdf, texts, notes)
            except RuntimeError:
                pass


class _Canvas(QWidget):
    """One slide, fit-page centred edge-to-edge (frameless, 4.3.0); click
    thirds navigate in present mode; B/W black/white-out."""

    def __init__(self, page: "SlidesPage"):
        super().__init__()
        self.page = page
        self.img: QImage | None = None
        self.blank = ""                  # "", "black", "white"
        self.setMinimumSize(320, 200)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self.blank:
            p.fillRect(self.rect(), QColor("#000" if self.blank == "black" else "#fff"))
            return
        if self.img is None or self.img.isNull():
            return
        iw, ih = self.img.width(), self.img.height()
        scale = min(self.width() / iw, self.height() / ih)   # no inset frame
        w, h = iw * scale, ih * scale
        rect = QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
        p.setClipRect(rect)
        p.drawImage(rect, self.img)

    def mousePressEvent(self, e):
        if self.page.presenting:
            x = e.position().x()
            self.page.goto(self.page.cur + (1 if x > self.width() / 3 else -1))


class SlidesPage(QlPage):
    THUMB_W = 304
    CANVAS_W = 1600

    def __init__(self, ql):
        super().__init__(ql)
        self.path = ""
        self.cur = 0
        self.n = 0
        self.texts: list[str] = []
        self.notes: list[str] = []
        self.src: PdfSource | None = None
        self.renderer: PdfRenderer | None = None
        self.rid = 0
        self.gen = 0
        self._jobs: list = []
        self.presenting = False
        self._typed = ""
        self._strip_w = _saved_side_width("quicklook/slidesFilmstripWidth", 176)
        self._strip_hint_w = 0
        self._thumb_w = self.THUMB_W
        self.sig = _Sig(); self.sig.done.connect(self._converted)
        self.pdf_sig = _PdfSig(); self.pdf_sig.done.connect(self._rendered)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        # ── floating pills in the empty spaces (4.0.0): tools top-left,
        # present top-right, slide nav bottom-centre.  No row, no slab. ──
        def pill():
            f = QFrame(); f.setObjectName("pdfbar")
            lay = QHBoxLayout(f)
            lay.setContentsMargins(6, 4, 6, 4); lay.setSpacing(2)
            return f, lay
        self.bar, h = pill()                       # top-left tools (compat name)
        self.b_strip = compact_btn("preview", "Filmstrip", checkable=True)
        self.b_strip.setChecked(True)
        self.b_strip.clicked.connect(lambda c: (self.strip.setVisible(c), self._place_floats()))
        h.addWidget(self.b_strip)
        self.b_sorter = compact_btn("view_icons", "Slide sorter", checkable=True)
        self.b_sorter.clicked.connect(lambda c: self.toggle_sorter(c))
        h.addWidget(self.b_sorter)
        self.b_notes = compact_btn("text_t", "Speaker notes (N)", checkable=True)
        self.b_notes.clicked.connect(lambda c: (self.notes_card.setVisible(c), self._place_floats()))
        h.addWidget(self.b_notes)
        self.b_search = compact_btn("search", "Find in slides (Ctrl+F)", checkable=True)
        self.b_search.clicked.connect(lambda c: self.toggle_search(c))
        h.addWidget(self.b_search)

        self.act_bar, ah = pill()                  # top-right
        self.honest = QLabel("Animations are not played")
        self.honest.setObjectName("tsub")
        ah.addWidget(self.honest)
        self.b_present = compact_btn("fullscreen", "Present (F5)", self.toggle_present, primary=True)
        ah.addWidget(self.b_present)

        self.nav_bar, nh = pill()                  # bottom-centre slide nav
        nh.addWidget(compact_btn("back", "Previous slide", lambda: self.goto(self.cur - 1)))
        self.counter = QLabel("– / –"); self.counter.setObjectName("tsub")
        self.counter.setMinimumWidth(56)
        self.counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        nh.addWidget(self.counter)
        nh.addWidget(compact_btn("forward", "Next slide", lambda: self.goto(self.cur + 1)))

        # ── search pill (same shape as the PDF find pill) ──
        self.sbar = QFrame(); self.sbar.setObjectName("pdfbar")
        sh = QHBoxLayout(self.sbar)
        sh.setContentsMargins(12, 4, 6, 4); sh.setSpacing(6)
        self.sedit = QLineEdit(); self.sedit.setPlaceholderText("Find in slides")
        self.sedit.setFixedHeight(34)
        self.sedit.setMinimumWidth(220)
        self.sedit.returnPressed.connect(lambda: self._find(1))
        self.scount = QLabel(""); self.scount.setObjectName("chip"); self.scount.hide()
        sh.addWidget(self.sedit, 1); sh.addWidget(self.scount)
        sh.addWidget(compact_btn("up", "Previous match", lambda: self._find(-1)))
        sh.addWidget(compact_btn("arrow_down", "Next match", lambda: self._find(1)))
        sh.addWidget(compact_btn("close", "Close (Esc)", lambda: self.toggle_search(False)))
        self.sbar.hide()      # floats over the slide (3.9.0), no layout row

        # ── frameless slide area fills the page; filmstrip + notes float over it ──
        self.strip = QFrame(); self.strip.setObjectName("pdfside")
        self.strip.resize(self._strip_w, 480)   # drag-resizable (4.2.0)
        sl = QVBoxLayout(self.strip)
        sl.setContentsMargins(8, 8, 8, 8); sl.setSpacing(6)
        self.film = QListWidget(); self.film.setObjectName("pdfthumbs")
        self.film.setFrameShape(QFrame.Shape.NoFrame)
        self.film.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.film.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.film.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.film.setViewMode(QListWidget.ViewMode.IconMode)
        self.film.setFlow(QListWidget.Flow.TopToBottom)
        self.film.setWrapping(False)          # one column: Y scroll only
        self.film.setMovement(QListWidget.Movement.Static)
        self.film.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.film.setWordWrap(True)
        self.film.setIconSize(QSize(144, 90)); self.film.setSpacing(6)
        self.film.itemClicked.connect(lambda it: self.goto(it.data(Qt.ItemDataRole.UserRole)))
        sl.addWidget(self.film, 1)
        self.view = QFrame(); self.view.setObjectName("pdfview")
        vl = QVBoxLayout(self.view); vl.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        self.canvas = _Canvas(self)
        self.sorter = QListWidget(); self.sorter.setObjectName("pdfthumbs")
        self.sorter.setViewMode(QListWidget.ViewMode.IconMode)
        self.sorter.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.sorter.setIconSize(QSize(220, 140)); self.sorter.setSpacing(10)
        self.sorter.setFrameShape(QFrame.Shape.NoFrame)
        self.sorter.itemClicked.connect(
            lambda it: (self.goto(it.data(Qt.ItemDataRole.UserRole)), self.toggle_sorter(False)))
        self.stack.addWidget(self.canvas)
        self.stack.addWidget(self.sorter)
        vl.addWidget(self.stack)
        # status overlay (converting / no LibreOffice / error), centred on
        # the page itself — geometry set in _place_floats, never stale
        self.status = QWidget(self)
        sv = QVBoxLayout(self.status)
        sv.setContentsMargins(40, 40, 40, 40); sv.setSpacing(10)
        self.cookie = LoadingCookie(self.status, 56)
        self.status_lbl = QLabel("Converting slides…")
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setFont(display_font(16, 600))
        self.status_sub = QLabel("")
        self.status_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_sub.setWordWrap(True)
        self.status_sub.setObjectName("tsub")
        sv.addStretch(1)
        sv.addWidget(self.cookie, 0, Qt.AlignmentFlag.AlignHCenter)
        sv.addWidget(self.status_lbl); sv.addWidget(self.status_sub)
        sv.addStretch(1)
        self.status.hide()

        self.notes_card = QFrame(); self.notes_card.setObjectName("notescard")
        nl = QVBoxLayout(self.notes_card)
        nl.setContentsMargins(16, 12, 10, 14); nl.setSpacing(4)
        nhead = QHBoxLayout(); nhead.setContentsMargins(0, 0, 0, 0); nhead.setSpacing(6)
        ntitle = QLabel("Speaker notes"); ntitle.setObjectName("sidelbl")
        nhead.addWidget(ntitle); nhead.addStretch(1)
        nhead.addWidget(compact_btn(
            "close", "Close notes",
            lambda: (self.notes_card.hide(), self.b_notes.setChecked(False))))
        nl.addLayout(nhead)
        self.notes_lbl = QLabel(""); self.notes_lbl.setWordWrap(True)
        nl.addWidget(self.notes_lbl)
        self.notes_card.hide()
        v.addWidget(self.view, 1)
        for _float in (self.bar, self.act_bar, self.nav_bar, self.sbar,
                       self.strip, self.notes_card):
            _float.setParent(self)
        self.strip_grip = _EdgeGrip(
            self, lambda: self.strip.width(),
            lambda w: self.set_strip_width(w, persist=False),
            lambda: _save_side_width("quicklook/slidesFilmstripWidth", self._strip_w),
            lambda: self.set_strip_width(176))
        theme.changed.connect(self._restyle)
        self._restyle()

    # ── look ──
    def _restyle(self):
        css = bar_css()
        for f in (self.bar, self.act_bar, self.nav_bar, self.sbar):
            f.setStyleSheet(css)
        c = theme.c
        self.strip.setStyleSheet(
            f"QFrame#pdfside{{background:{c.get('surface_container', c['panel'])}; border-radius:18px;}}"
            f"QLabel#sidelbl{{color:{c['fg']}; font-family:Fredoka, Outfit, sans-serif;"
            f" font-size:15px; font-weight:600; padding-left:4px;}}"
            f"QListWidget#pdfthumbs{{background:transparent; border:none; outline:none;}}"
            f"QListWidget#pdfthumbs::item{{color:{c['fg_dim']}; border-radius:14px; padding:6px;}}"
            f"QListWidget#pdfthumbs::item:hover{{background:{c['btn_hover']};}}"
            f"QListWidget#pdfthumbs::item:selected{{background:{c['primary_container']};"
            f" color:{c['on_primary_container']};}}")
        self.sorter.setStyleSheet(self.strip.styleSheet())
        # frameless (4.3.0): no stage background/radius around the slide
        self.view.setStyleSheet("QFrame#pdfview{background:transparent; border:none;}")
        self.notes_card.setStyleSheet(
            f"QFrame#notescard{{background:{c.get('surface_container_high', c['panel'])}; border-radius:18px;}}"
            f"QLabel#sidelbl{{color:{c['fg']}; font-family:Fredoka, Outfit, sans-serif;"
            f" font-size:13px; font-weight:600;}}"
            f"QLabel{{color:{c['fg']}; font-size:13px;}}")

    auto_hide_chrome = True

    def chrome_bars(self):
        return [self.bar, self.act_bar, self.nav_bar]

    def chrome_pinned(self):
        # presenting no longer pins: its top line hides/reveals like
        # any fullscreen page (4.7.0); open find still pins it
        return bool(self.sbar.isVisible())

    def fs_sync(self, on: bool):
        self.b_present.set_icon("fullscreen_exit" if self.presenting
                                else "fullscreen")
        if on:
            self.strip.hide()
            self.notes_card.hide()
        else:
            self.strip.setVisible(self.b_strip.isChecked())
            self.notes_card.setVisible(self.b_notes.isChecked())
        self._place_floats()

    def _refresh_chrome(self):
        """Overlay auto-hide hook: re-apply what search replaced."""
        self._place_floats()

    def _strip_max(self) -> int:
        return max(SIDE_MIN, min(SIDE_MAX, self.width() - 260))

    def set_strip_width(self, width: int, persist: bool = True):
        self._strip_w = max(SIDE_MIN, min(SIDE_MAX, int(width)))  # display clamps; stored width survives narrowing
        if persist:
            _save_side_width("quicklook/slidesFilmstripWidth", self._strip_w)
        self._place_floats()

    def _apply_film_width(self, strip_w: int):
        """Filmstrip thumbnails rescale with the panel; wider panels
        re-render sharper thumbs (quantised, only when the step grows)."""
        if abs(strip_w - self._strip_hint_w) < 4 and self._strip_hint_w:
            return
        self._strip_hint_w = strip_w
        item_w = max(96, strip_w - 20)
        icon_w = item_w - 12
        self.film.setIconSize(QSize(icon_w, round(icon_w * 0.625)))
        if self.film.count():
            self.film.setUpdatesEnabled(False)
            for i in range(self.film.count()):
                self.film.item(i).setSizeHint(QSize(item_w, int(item_w * 0.62) + 28))
            self.film.setUpdatesEnabled(True)
            self.film.doItemsLayout()
            self.film.viewport().update()
        want = max(self.THUMB_W, min(640, int(strip_w * 1.5) // 64 * 64))
        if want > self._thumb_w and self.renderer is not None and self.n:
            self._thumb_w = want
            for i in range(self.n):
                self.renderer.request(i, want, prio=0)

    def _place_floats(self):
        """One top control line (4.2.0), same geometry as the PDF page:
        tools left, slide nav centre, present right, prev/next/close
        reserved by the overlay.  Find replaces the nav pill in that line
        (the tools pill too when tight); the filmstrip hangs below the
        line at a fixed y and drag-resizes; notes anchor below their
        button.  Nothing reflows the slide."""
        W, H = self.width(), self.height()
        y0, inset, gap = QL_LINE_Y, QL_LINE_INSET, QL_LINE_GAP
        self.honest.setVisible(W >= 700 and not self.presenting)
        for bar in (self.bar, self.act_bar, self.nav_bar):
            bar.adjustSize()
            bar.resize(bar.width(), QL_LINE_H)
        reserve = self.ql.nav_reserve() if hasattr(self.ql, "nav_reserve") else 0
        self.act_bar.move(max(inset, W - reserve - self.act_bar.width() - inset), y0)
        self.bar.move(inset, y0)
        right = self.act_bar.x() - gap
        chrome_on = not self.act_bar.isHidden()   # placement runs pre-show too
        second_row = False
        if not self.sbar.isHidden() and chrome_on:
            self.nav_bar.hide()                 # find takes its place
            left = inset + self.bar.width() + gap
            for hide_tools, avail_left in ((False, left), (True, inset)):
                avail = right - avail_left
                if avail >= 320:
                    self.bar.setVisible(not hide_tools)
                    self.sedit.setMinimumWidth(220 if avail >= 520 else 110)
                    self.sbar.resize(min(560, avail), QL_LINE_H)
                    self.sbar.move(avail_left, y0)
                    break
            else:                               # truly narrow: attached row
                second_row = True
                self.bar.show()
                self.sedit.setMinimumWidth(110)
                self.sbar.resize(max(280, W - 2 * inset), QL_LINE_H)
                self.sbar.move(inset, y0 + QL_LINE_H + gap)
        elif chrome_on:
            self.bar.show()
            self.nav_bar.show()
            nx = (W - self.nav_bar.width()) // 2
            if nx < inset + self.bar.width() + gap or nx + self.nav_bar.width() > right:
                free_l, free_r = inset + self.bar.width() + gap, right
                if self.nav_bar.width() <= free_r - free_l:
                    self.nav_bar.move(free_l + (free_r - free_l - self.nav_bar.width()) // 2, y0)
                else:
                    second_row = True
                    self.nav_bar.move(inset, y0 + QL_LINE_H + gap)
            else:
                self.nav_bar.move(nx, y0)
        side_y = y0 + QL_LINE_H + gap + (QL_LINE_H + gap if second_row else 0)
        strip_w = max(SIDE_MIN, min(self._strip_w, self._strip_max()))
        if self.n <= 0:
            self.strip.hide()           # nothing to strip yet (D10)
            self.strip_grip.hide()
        if self.strip.isVisible() and not self.presenting:
            self.strip.setGeometry(inset, side_y, strip_w, max(160, H - side_y - inset))
            self._apply_film_width(strip_w)
        self.strip_grip.setVisible(self.strip.isVisible() and not self.presenting)
        if self.strip_grip.isVisible():
            self.strip_grip.setGeometry(inset + strip_w - 6, side_y + 24, 12,
                                        max(80, H - side_y - inset - 48))
        if self.notes_card.isVisible() and not self.presenting:
            # cleanly below the notes button (8px below its pill), width
            # fitted to the note and capped so it reads as a card, not a slab
            fm = self.notes_lbl.fontMetrics()
            text_w = max((fm.horizontalAdvance(ln)
                          for ln in self.notes_lbl.text().splitlines()), default=0)
            self.notes_card.setFixedWidth(
                max(280, min(420, W - 2 * inset, text_w + 48)))
            self.notes_card.setMaximumHeight(max(160, H - side_y - inset))
            anchor_below(self.notes_card, self.b_notes, self, gap=12, align="left")
            # anchored within the content width, never hanging past it (D10)
            self.notes_card.move(
                max(inset, min(self.notes_card.x(), W - inset - self.notes_card.width())),
                self.notes_card.y())
        if self.status.isVisible():
            self.status.setGeometry(0, 0, W, H)
            self.status.raise_()
        for w in (self.bar, self.act_bar, self.nav_bar, self.sbar,
                  self.strip, self.strip_grip, self.notes_card):
            if w.isVisible():
                w.raise_()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "sbar"):
            self._place_floats()

    # ── open / close ──
    def load(self, path: str) -> bool:
        self.unload()
        self.path = path
        self.cur = 0
        self.gen += 1
        # loading geometry (D10): no empty filmstrip column, no notes card,
        # no "-/-" counter while conversion runs
        self.strip.hide()
        self.strip_grip.hide()
        self.notes_card.hide()
        self.counter.setText("…")
        self._show_status("Converting slides…", "LibreOffice renders the deck once, then it is cached.", True)
        self._place_floats()
        job = _Job(self.gen, path, self.sig)
        self._jobs.append(job)
        QThreadPool.globalInstance().start(job)
        return True

    def _show_status(self, msg, sub="", loading=False):
        self.status_lbl.setText(msg)
        self.status_sub.setText(sub)
        self.cookie.setVisible(loading)
        self.status.setGeometry(0, 0, self.width(), self.height())
        self.status.show()
        self._place_floats()

    def _converted(self, gen, pdf, texts, notes):
        if gen != self.gen:
            return
        self.texts, self.notes = list(texts), list(notes)
        if pdf:
            src = PdfSource(pdf)
            if src.ok():
                self.src = src
                self.rid += 1
                self.renderer = PdfRenderer(pdf, src.sizes, src.backend, self.pdf_sig, self.rid)
                self.n = len(src.sizes)
                self.status.hide()
                self.strip.setVisible(self.b_strip.isChecked() and not self.presenting)
                self._build_lists()
                self.goto(0)
                self._place_floats()
                return
        # no LibreOffice / conversion failed: readable outline, said plainly
        self.n = max(len(self.texts), 1)
        self.strip.setVisible(self.b_strip.isChecked() and not self.presenting)
        self._build_lists()
        if self.texts:
            self._show_status("Slides as text",
                              "Install LibreOffice to see the slides rendered. "
                              "Text and notes are shown below.", False)
            self.b_notes.setChecked(True); self.notes_card.show()
            self.goto(0)
        else:
            self._show_status("This presentation could not be opened",
                              "Install LibreOffice (soffice) to render slides.", False)

    def _build_lists(self):
        self.film.clear(); self.sorter.clear()
        strip_w = max(SIDE_MIN, min(self._strip_w, self._strip_max()))
        self._strip_hint_w = strip_w
        for i in range(self.n):
            title = (self.texts[i].split("\n")[0][:40] if i < len(self.texts) and self.texts[i] else "")
            for lst, w in ((self.film, max(96, strip_w - 20)), (self.sorter, 232)):
                it = QListWidgetItem(f"{i + 1}" + (f"  {title}" if lst is self.sorter and title else ""))
                it.setData(Qt.ItemDataRole.UserRole, i)
                it.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
                it.setSizeHint(QSize(w, int(w * 0.62) + 28))
                lst.addItem(it)
            if self.renderer is not None:
                self.renderer.request(i, self._thumb_w, prio=0)

    def _rendered(self, rid, idx, wpx, img):
        if rid != self.rid:
            return
        if wpx == self._thumb_w:
            pm = QPixmap.fromImage(img)
            icon = QIcon(); icon.addPixmap(pm, QIcon.Mode.Normal); icon.addPixmap(pm, QIcon.Mode.Selected)
            if idx < self.film.count():
                self.film.item(idx).setIcon(icon)
            if idx < self.sorter.count():
                self.sorter.item(idx).setIcon(icon)
        if wpx == self.CANVAS_W and idx == self.cur:
            self.canvas.img = img
            self.canvas.update()

    def goto(self, i: int):
        if self.n <= 0:
            return
        self.cur = max(0, min(self.n - 1, i))
        self.counter.setText(f"{self.cur + 1} / {self.n}")
        for lst in (self.film, self.sorter):
            if lst.count():
                lst.setCurrentRow(self.cur)
                lst.scrollToItem(lst.currentItem(), QListWidget.ScrollHint.EnsureVisible)
        note = self.notes[self.cur] if self.cur < len(self.notes) else ""
        body = self.texts[self.cur] if self.cur < len(self.texts) else ""
        self.notes_lbl.setText(note or body or "No notes on this slide.")
        if self.notes_card.isVisible():
            self._place_floats()
        if self.renderer is not None:
            self.renderer.request(self.cur, self.CANVAS_W, prio=2)
        self.canvas.update()

    def unload(self):
        self.gen += 1
        for job in self._jobs:
            job.cancel()
        self._jobs.clear()
        if self.renderer is not None:
            self.renderer.close()
            self.renderer = None
        self.src = None
        self.n = 0
        self.canvas.img = None
        self.canvas.blank = ""
        if self.presenting:
            self.toggle_present(False)
        if hasattr(self, "status"):
            self.status.hide()

    # ── modes ──
    def toggle_sorter(self, on=None):
        if on is None:
            on = self.stack.currentWidget() is not self.sorter
        self.stack.setCurrentWidget(self.sorter if on else self.canvas)
        self.b_sorter.setChecked(bool(on))

    def toggle_search(self, on=None):
        if on is None:
            on = not self.sbar.isVisible()
        self.sbar.setVisible(bool(on))
        self.b_search.setChecked(bool(on))
        if on:
            getattr(self.ql, '_chrome_activity', lambda: None)()
            self._place_floats()
            self.sedit.setFocus(); self.sedit.selectAll()
        else:
            self.scount.setText(""); self.scount.hide()
            self._place_floats()           # nav pill returns to the line
            self.setFocus()

    def _find(self, d: int):
        q = self.sedit.text().strip().lower()
        if not q:
            return
        hits = [i for i, t in enumerate(self.texts)
                if q in t.lower() or (i < len(self.notes) and q in self.notes[i].lower())]
        if not hits:
            self.scount.setText("No matches"); self.scount.show()
            self._place_floats()
            return
        nxt = [i for i in hits if i > self.cur] if d > 0 else [i for i in hits if i < self.cur]
        target = (nxt[0] if nxt else hits[0]) if d > 0 else (nxt[-1] if nxt else hits[-1])
        self.goto(target)
        self.scount.setText(f"{hits.index(target) + 1} / {len(hits)}")
        self.scount.show()
        self._place_floats()

    def toggle_present(self, on=None):
        if on is None:
            on = not self.presenting
        self.presenting = bool(on)
        # strip/notes/find close for the presentation; the top line
        # itself is the overlay's: shown briefly, then auto-hidden,
        # revealed by the mouse at the top edge (4.7.0)
        for w in (self.sbar, self.strip, self.notes_card):
            w.setVisible(not self.presenting and (w is not self.sbar or self.b_search.isChecked())
                         and (w is not self.strip or self.b_strip.isChecked())
                         and (w is not self.notes_card or self.b_notes.isChecked()))
        self.ql.set_immersive(self.presenting)
        if not self.presenting:
            self.canvas.blank = ""
        self._restyle()
        self._place_floats()
        self.setFocus()

    def escape(self) -> bool:
        if self.sbar.isVisible():
            self.toggle_search(False); return True
        if self.presenting:
            self.toggle_present(False); return True
        if self.stack.currentWidget() is self.sorter:
            self.toggle_sorter(False); return True
        return False

    def nav_key(self, e) -> bool:
        k, txt = e.key(), e.text()
        if self.sedit.hasFocus():
            return False
        if k in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_PageDown, Qt.Key.Key_Space) and self.presenting:
            self.goto(self.cur + 1)
        elif k in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_PageDown):
            self.goto(self.cur + 1)
        elif k in (Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_PageUp):
            self.goto(self.cur - 1)
        elif k == Qt.Key.Key_Home:
            self.goto(0)
        elif k == Qt.Key.Key_End:
            self.goto(self.n - 1)
        elif k == Qt.Key.Key_F5:
            self.toggle_present(True)
        elif txt.lower() == "n" and not self.presenting:
            on = not self.notes_card.isVisible()
            self.notes_card.setVisible(on); self.b_notes.setChecked(on)
            self._place_floats()
        elif self.presenting and txt.lower() == "b":
            self.canvas.blank = "" if self.canvas.blank == "black" else "black"
            self.canvas.update()
        elif self.presenting and txt.lower() == "w":
            self.canvas.blank = "" if self.canvas.blank == "white" else "white"
            self.canvas.update()
        elif self.presenting and txt.isdigit():
            self._typed += txt
        elif self.presenting and k in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._typed:
            self.goto(int(self._typed) - 1); self._typed = ""
        else:
            return False
        return True

    def shortcut(self, sid: str) -> bool:
        if sid == "search":
            self.toggle_search(True)
            return True
        return False
