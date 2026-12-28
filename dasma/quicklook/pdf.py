"""Quick Look: PDF — pages, zoom, search, text selection, annotations.

Engine (3.0.0): the document is probed off the UI thread (opening a PDF never
blocks the window), pages are virtualised (a small pool of page widgets is
recycled over the scroll area, so a 2000-page document costs the same as a
5-page one), rendering runs on two worker threads with visible-page priority,
adjacent-page prefetch and a byte-capped LRU cache, and renders are requested
at device-pixel size (HiDPI-crisp) quantised so small zoom steps reuse cache.
Backends: QtPdf/PDFium when importable (python-pyqt6-pdf, optional), otherwise poppler
(pdftoppm/pdfinfo/pdftotext) as cancellable subprocesses streaming through
pipes — no temp files.  Search and text selection use the pdftotext word
boxes when poppler is present, QtPdf's text layer otherwise; both run async.
Annotations/deletion still save through qpdf (optdepend) as before.

Frameless (4.3.0): no dotted/rounded stage, pages keep their natural
square shape edge-to-edge, pills float over them.
Chrome (4.2.0): floating pills in one top line (pages/outline/mode · page
nav + zoom · search/annotate/night/more, prev/next/close reserved by the
overlay); find/annotate replace the nav pill in that line, info/shortcuts
anchor below More, the thumbnail sidebar drag-resizes (persisted); page modes
single/continuous/two-page spread, fit width/page/actual + zoom slider and
presets, view rotation, night (inverted) rendering, presentation mode,
thumbnail + outline sidebar, document info card, shortcuts card, page PNG
export, and highlight/underline/note/draw/text annotations with undo/redo.
Send this file for: the PDF viewer.
"""
from __future__ import annotations

import html as _html
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path

from PyQt6.QtCore import (
    QEvent, QMarginsF, QObject, QPoint, QPointF, QRectF, QRunnable, QSettings, QSize, QSizeF,
    QStandardPaths, QThreadPool, QTimer, Qt, QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QFont, QIcon, QImage, QIntValidator, QPageLayout, QPageSize, QPainter,
    QPdfWriter, QPen, QPixmap, QTransform,
)
from PyQt6.QtWidgets import (
    QApplication, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QScrollArea, QSlider, QStyledItemDelegate, QVBoxLayout, QWidget,
)

from dasma.core import multimedia as mm
from dasma.core.fileops import unique_dest
from dasma.core.formatting import human_size
from dasma.files.thumbnails import run_pipe
from dasma.quicklook.common import (
    QL_LINE_GAP, QL_LINE_H, QL_LINE_INSET, QL_LINE_Y, QlPage, Swatch, anchor_below, bar_css,
    compact_btn, replace_file, scroll_css, vsep,
)
from dasma.quicklook.image import draw_annot
from dasma.style.theme import col, display_font, theme, ui_font
from dasma.widgets.expressive_widgets import LoadingCookie
from dasma.widgets.scroll import SmoothWheel
from dasma.ui.context_menu import ExpressiveMenu


class PdfSource:
    """Page sizes + backend choice.  Constructed in a worker thread (probing a
    huge/odd PDF must never block the UI); rendering itself lives in PdfRenderer."""

    def __init__(self, path: str):
        self.path = path
        self.sizes: list = []
        self.backend = ""
        self.error = ""
        self.meta: dict = {}                 # title/author/… for the info card
        if mm._load_pdf():
            try:
                d = mm.QPdfDocument(None)
                d.load(path)
                if d.status() == mm.QPdfDocument.Status.Ready and d.pageCount() > 0:
                    self.sizes = [(d.pagePointSize(i).width(), d.pagePointSize(i).height())
                                  for i in range(d.pageCount())]
                    self.backend = "qtpdf"
                    try:
                        for key, field in (("Title", "Title"), ("Author", "Author"),
                                           ("Creator", "Creator"), ("Producer", "Producer"),
                                           ("Subject", "Subject"), ("Keywords", "Keywords")):
                            val = str(d.metaData(getattr(mm.QPdfDocument.MetaDataField, field)) or "").strip()
                            if val:
                                self.meta[key] = val
                    except Exception:  # noqa: BLE001 - metadata is decoration
                        pass
                    return
                self.error = "QtPdf could not open this document"
            except Exception as e:  # noqa: BLE001
                self.error = str(e)
        if shutil.which("pdfinfo"):
            out = run_pipe(["pdfinfo", "-f", "1", "-l", "100000", path], 30).decode("utf-8", "replace")
            for line in out.splitlines():
                k, sep, val = line.partition(":")
                if sep and k.strip() in ("Title", "Author", "Creator", "Producer", "Subject",
                                         "Keywords", "CreationDate", "ModDate", "PDF version",
                                         "Encrypted", "Page size", "File size") and val.strip():
                    self.meta[k.strip()] = val.strip()
            m = re.search(r"^Pages:\s+(\d+)", out, re.M)
            n = int(m.group(1)) if m else 0
            if re.search(r"^Encrypted:\s+yes", out, re.M):
                self.error = "This PDF is password-protected"
            sz = {int(a): (float(b), float(c)) for a, b, c in
                  re.findall(r"^Page\s+(\d+)\s+size:\s+([\d.]+) x ([\d.]+) pts", out, re.M)}
            rot = {int(a): int(b) for a, b in re.findall(r"^Page\s+(\d+)\s+rot:\s+(\d+)", out, re.M)}
            for i in range(1, n + 1):
                w, h = sz.get(i, (595.0, 842.0))
                self.sizes.append((h, w) if rot.get(i, 0) in (90, 270) else (w, h))
            if self.sizes:
                self.backend = "poppler"
                self.error = ""

    def ok(self) -> bool:
        return bool(self.sizes)


class _PdfSig(QObject):
    done = pyqtSignal(int, int, int, QImage)         # renderer id, page, width in px, image


class PdfRenderer:
    """Two render workers, newest-visible-first, byte-capped LRU cache,
    adjacent-page prefetch at low priority, real cancellation (closing kills
    a running pdftoppm instead of letting it finish into the void)."""

    CACHE_CAP = 160 * 1024 * 1024

    def __init__(self, path: str, sizes: list, backend: str, sig: _PdfSig, rid: int):
        self.path, self.sizes, self.backend, self.sig, self.rid = path, sizes, backend, sig, rid
        self.cv = threading.Condition()
        self.stack: list = []                # (priority, seq, idx, width); pop() takes the best
        self.seq = 0
        self.alive = True
        self.cache: "OrderedDict[tuple, QImage]" = OrderedDict()
        self.cache_bytes = 0
        self.threads = [threading.Thread(target=self._run, daemon=True) for _ in range(2)]
        for t in self.threads:
            t.start()

    def request(self, idx: int, w: int, prio: int = 1):
        if not (0 <= idx < len(self.sizes)):
            return
        with self.cv:
            hit = self.cache.get((idx, w))
            if hit is not None:
                self.cache.move_to_end((idx, w))
                img = hit
            else:
                img = None
                self.stack = [j for j in self.stack if j[2] != idx or j[3] != w or j[0] > prio]  # width matters: thumb != page render (3.7.0)
                if not any(j[2] == idx and j[3] == w for j in self.stack):
                    self.seq += 1
                    self.stack.append((prio, self.seq, idx, w))
                    self.stack.sort()
                self.cv.notify()
        if img is not None and self.alive:
            self._emit(idx, w, img)

    def close(self):
        with self.cv:
            self.alive = False
            self.stack.clear()
            self.cv.notify_all()

    def _emit(self, idx, w, img):
        try:
            self.sig.done.emit(self.rid, idx, w, img)
        except RuntimeError:
            pass

    def _backend_fn(self):
        sizes = self.sizes
        if self.backend == "qtpdf":
            try:
                d = mm.QPdfDocument(None)            # one document per worker thread
                d.load(self.path)
                if d.status() == mm.QPdfDocument.Status.Ready:
                    return lambda i, w: d.render(i, QSize(w, max(1, round(w * sizes[i][1] / sizes[i][0]))))
            except Exception:  # noqa: BLE001
                pass

        def poppler(i, w):
            out = run_pipe(["pdftoppm", "-singlefile",  # PPM pipe: PNG compression dominates render time
                            "-f", str(i + 1), "-l", str(i + 1),
                            "-scale-to-x", str(w), "-scale-to-y", "-1", self.path],
                           60, stale=lambda: not self.alive)
            return QImage.fromData(out) if out else QImage()
        return poppler

    def _run(self):
        render = self._backend_fn()
        while True:
            with self.cv:
                while self.alive and not self.stack:
                    self.cv.wait()
                if not self.alive:
                    return
                prio, _seq, idx, w = self.stack.pop()     # highest priority, newest first
            key = (idx, w)
            with self.cv:
                img = self.cache.get(key)
                if img is not None:
                    self.cache.move_to_end(key)
            if img is None:
                try:
                    img = render(idx, w)
                except Exception:  # noqa: BLE001
                    img = None
                if img is not None and not img.isNull() and self.alive:
                    with self.cv:
                        old = self.cache.pop(key, None)
                        if old is not None:
                            self.cache_bytes -= old.sizeInBytes()
                        self.cache[key] = img
                        self.cache_bytes += img.sizeInBytes()
                        while self.cache_bytes > self.CACHE_CAP and len(self.cache) > 1:
                            _, evicted = self.cache.popitem(last=False)
                            self.cache_bytes -= evicted.sizeInBytes()
            if img is not None and not img.isNull() and self.alive:
                self._emit(idx, w, img)
                if prio >= 1:                              # prefetch neighbours, low priority
                    for nb in (idx - 1, idx + 1):
                        if 0 <= nb < len(self.sizes):
                            with self.cv:
                                cached = (nb, w) in self.cache
                            if not cached:
                                self.request(nb, w, prio=0)


# ── text layer (search + selection) ──────────────────────────────────────────
_WORD_RE = re.compile(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>')


def pdftotext_words(path: str, first: int = 1, last: int = 0, stale=None) -> dict:
    """{page_index: [(x0, y0, x1, y1, text), …]} in PDF points, via poppler."""
    if not shutil.which("pdftotext"):
        return {}
    cmd = ["pdftotext", "-bbox-layout", "-f", str(first)]
    if last:
        cmd += ["-l", str(last)]
    cmd += [path, "-"]
    out = run_pipe(cmd, 90, stale=stale).decode("utf-8", "replace")
    pages: dict = {}
    page = first - 2
    for chunk in out.split("<page "):
        if "width=" not in chunk:
            continue
        page += 1
        words = [(float(a), float(b), float(c), float(d), _html.unescape(t))
                 for a, b, c, d, t in _WORD_RE.findall(chunk)]
        if words:
            pages[page] = words
    return pages


def qtpdf_words(path: str, page: int) -> list:
    """Word boxes from QtPdf's text layer (fallback when poppler is absent)."""
    if not mm._load_pdf():
        return []
    try:
        d = mm.QPdfDocument(None)
        d.load(path)
        if d.status() != mm.QPdfDocument.Status.Ready:
            return []
        sel = d.getAllText(page)
        text, bounds = sel.text(), sel.bounds()
        words = []
        tokens = text.split()
        for i, tok in enumerate(tokens):
            if i < len(bounds):
                r = bounds[i]
                words.append((r.x(), r.y(), r.x() + r.width(), r.y() + r.height(), tok))
        return words
    except Exception:  # noqa: BLE001
        return []


def find_hits(words_by_page: dict, query: str, cap: int = 3000) -> list:
    """[(page, [QRectF, …]), …] for a case-insensitive substring search over the
    word layer (matches may span several words)."""
    q = query.strip().lower()
    if not q:
        return []
    hits = []
    for page in sorted(words_by_page):
        words = words_by_page[page]
        text, spans, pos = [], [], 0
        for w in words:
            text.append(w[4])
            spans.append((pos, pos + len(w[4])))
            pos += len(w[4]) + 1
        joined = " ".join(text).lower()
        start = 0
        while True:
            i = joined.find(q, start)
            if i < 0:
                break
            j = i + len(q)
            rects = [QRectF(w[0], w[1], w[2] - w[0], w[3] - w[1])
                     for w, (a, b) in zip(words, spans) if a < j and b > i]
            if rects:
                hits.append((page, rects))
                if len(hits) >= cap:
                    return hits
            start = i + 1
    return hits


# ── outline (bookmarks) ──────────────────────────────────────────────────────
# pdfinfo does not expose the outline and there is no pypdf here, so: QtPdf's
# bookmark model when QtPdf is present, else a small direct parser for PDFs
# whose outline objects are stored plainly (many are; object-stream PDFs are
# not, and then the panel says so honestly instead of faking entries).

def _pdf_string(raw: bytes) -> str:
    raw = raw.strip()
    if raw.startswith(b"<") and raw.endswith(b">"):
        try:
            data = bytes.fromhex(re.sub(rb"\s+", b"", raw[1:-1]).decode("ascii"))
        except ValueError:
            return ""
    elif raw.startswith(b"(") and raw.endswith(b")"):
        data = raw[1:-1].replace(b"\\(", b"(").replace(b"\\)", b")").replace(b"\\\\", b"\\")
    else:
        return ""
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", "replace").strip()
    return data.decode("utf-8", "replace").strip() or data.decode("latin-1", "replace").strip()


def parse_outline(path: str) -> list:
    """[(level, title, page_index), …] from the PDF outline, [] when the
    document has none or stores it in object streams we cannot read."""
    if mm._load_pdf():
        try:
            d = mm.QPdfDocument(None)
            d.load(path)
            if d.status() == mm.QPdfDocument.Status.Ready:
                model = mm.QPdfBookmarkModel(None)
                model.setDocument(d)
                out = []

                def walk(parent, level):
                    for row in range(model.rowCount(parent)):
                        idx = model.index(row, 0, parent)
                        title = str(model.data(idx, mm.QPdfBookmarkModel.Role.Title) or "")
                        page = model.data(idx, mm.QPdfBookmarkModel.Role.Page)
                        if title:
                            out.append((level, title, int(page) if page is not None else 0))
                        walk(idx, level + 1)
                from PyQt6.QtCore import QModelIndex
                walk(QModelIndex(), 0)
                if out:
                    return out
        except Exception:  # noqa: BLE001 - fall through to the plain parser
            pass
    try:
        with open(path, "rb") as f:
            data = f.read(64 * 1024 * 1024)
    except OSError:
        return []
    objs = {}
    for m in re.finditer(rb"(\d+)\s+\d+\s+obj\b(.*?)\bendobj\b", data, re.S):
        body = m.group(2)
        stream = body.find(b"stream")
        objs[int(m.group(1))] = body[:stream] if stream >= 0 else body
    if not objs:
        return []

    def ref(body: bytes, key: bytes):
        m = re.search(rb"/" + key + rb"\s+(\d+)\s+\d+\s+R", body)
        return int(m.group(1)) if m else None

    # page order: walk the Pages tree
    pages: list = []

    def walk_pages(num, depth=0):
        body = objs.get(num, b"")
        if depth > 40 or not body:
            return
        if re.search(rb"/Type\s*/Page(?![a-zA-Z])", body):
            pages.append(num)
            return
        kids = re.search(rb"/Kids\s*\[(.*?)\]", body, re.S)
        if kids:
            for k in re.findall(rb"(\d+)\s+\d+\s+R", kids.group(1)):
                walk_pages(int(k), depth + 1)

    catalog = next((b for b in objs.values() if re.search(rb"/Type\s*/Catalog(?![a-zA-Z])", b)), b"")
    root_pages = ref(catalog, b"Pages")
    if root_pages:
        walk_pages(root_pages)
    page_index = {num: i for i, num in enumerate(pages)}
    outlines = ref(catalog, b"Outlines")
    if not outlines or outlines not in objs:
        return []
    out: list = []

    def dest_page(body: bytes):
        m = re.search(rb"/(?:Dest|D)\s*\[\s*(\d+)\s+\d+\s+R", body)
        if m:
            return page_index.get(int(m.group(1)))
        a = ref(body, b"A")
        if a and a in objs:
            return dest_page(objs[a])
        return None

    def walk_items(num, level, guard):
        while num and num in objs and guard[0] > 0:
            guard[0] -= 1
            body = objs[num]
            tm = re.search(rb"/Title\s*(\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]*>)", body, re.S)
            title = _pdf_string(tm.group(1)) if tm else ""
            page = dest_page(body)
            if title and page is not None:
                out.append((level, title, page))
            first = ref(body, b"First")
            if first:
                walk_items(first, level + 1, guard)
            num = ref(body, b"Next")

    first = ref(objs[outlines], b"First")
    if first:
        walk_items(first, 0, [5000])
    return out


# ── annotations drawn by this page (underline / note on top of image.py's) ──
def draw_pdf_annot(p: QPainter, a: dict, z: float):
    t = a.get("t")
    if t == "ul":                                   # underline: round-capped line
        x, y, w, h = a["r"]
        pen = QPen(QColor(a["c"]), max(1.2, 2.0 * z), Qt.PenStyle.SolidLine,
                   Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(x * z, (y + h) * z), QPointF((x + w) * z, (y + h) * z))
    elif t == "note":                               # sticky note: filled round chip
        cx, cy, r = a["x"] * z, a["y"] * z, max(9.0, 11.0 * z)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(a["c"]))
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.setPen(QPen(QColor("white"), max(1.2, 1.8 * z), Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap))
        for dy in (-0.32, 0.05, 0.42):              # three note lines
            p.drawLine(QPointF(cx - r * 0.45, cy + r * dy), QPointF(cx + r * 0.45, cy + r * dy))
    else:
        draw_annot(p, a, z)


def fade_in(widget: QWidget, ms: int = 160):
    """Fast smooth fade for floating bars/cards appearing."""
    eff = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(eff)
    anim = QVariantAnimation(widget, duration=ms)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.valueChanged.connect(lambda v: eff.setOpacity(float(v)))
    anim.finished.connect(lambda: widget.setGraphicsEffect(None))
    widget._fade_anim = anim                        # keep alive
    anim.start()


# ── resizable side panels (4.2.0): drag the right edge, width persists ──────
SIDE_MIN, SIDE_MAX = 140, 420


def _saved_side_width(key: str, default: int) -> int:
    try:
        return max(SIDE_MIN, min(SIDE_MAX, int(QSettings("dasma", "dasma").value(key, default))))
    except (TypeError, ValueError):
        return default


def _save_side_width(key: str, width: int) -> None:
    s = QSettings("dasma", "dasma")
    s.setValue(key, int(width))
    s.sync()


class _EdgeGrip(QWidget):
    """Drag handle straddling a floating panel's right edge: a quiet pill
    that brightens on hover/drag, SizeHor cursor, double-click resets.
    Callbacks: on_press() -> current width, on_drag(new_width), on_done(),
    on_reset().  Shared by the PDF sidebar and the slides filmstrip."""

    def __init__(self, parent, on_press, on_drag, on_done, on_reset):
        super().__init__(parent)
        self._on_press, self._on_drag = on_press, on_drag
        self._on_done, self._on_reset = on_done, on_reset
        self._hover = self._dragging = False
        self._start_x = self._start_w = 0
        self.setFixedWidth(12)
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setAccessibleName("Resize panel — drag, or double-click to reset")
        self.hide()
        theme.changed.connect(self.update)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = col("accent") if self._dragging else col("fg_dim")
        c.setAlpha(255 if self._dragging else 170 if self._hover else 80)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        h = 56 if (self._hover or self._dragging) else 40
        p.drawRoundedRect(QRectF(4, (self.height() - h) / 2, 4, h), 2, 2)

    def enterEvent(self, e):
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._start_x = round(e.globalPosition().x())
            self._start_w = self._on_press()
            # No explicit grabMouse(): Qt already gives the pressed widget
            # an implicit grab for the drag on every platform, and on
            # Wayland an explicit grab from a non-popup window is refused
            # with "This plugin supports grabbing the mouse only for popup
            # windows" in the user's terminal (4.3.0 log, twice).
            self.update()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._dragging:
            self._on_drag(self._start_w + round(e.globalPosition().x()) - self._start_x)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._dragging and e.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._on_done()
            self.update()
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._on_reset()
        super().mouseDoubleClickEvent(e)


class _JobSig(QObject):
    done = pyqtSignal(int, object)


class _FnJob(QRunnable):
    """Run fn() in the thread pool, deliver (gen, result) on the UI thread."""

    def __init__(self, gen: int, fn, sig: _JobSig):
        super().__init__()
        self.gen, self.fn, self.sig = gen, fn, sig
        self._cancelled = threading.Event()

    def cancel(self):
        self._cancelled.set()

    @property
    def cancelled(self):
        return self._cancelled.is_set()

    def run(self):
        if self.cancelled:
            return
        try:
            result = self.fn()
        except Exception as e:  # noqa: BLE001
            result = e
        if not self.cancelled:
            try:
                self.sig.done.emit(self.gen, result)
            except RuntimeError:
                pass


_cb, _vsep = compact_btn, vsep


class PdfPageWidget(QWidget):
    """One pooled page view.  Recycled across page indices by PdfPage; paints
    the rendered image (or an expressive skeleton) in the page's natural
    square shape (frameless, 4.3.0), search hits, the text selection and
    annotations, and hosts the annotation tools.  View rotation is a
    paint/mouse transform, so overlay coordinates stay in PDF points."""

    def __init__(self, ui: "PdfPage"):
        super().__init__(ui.box)
        self.ui = ui
        self.idx = -1
        self.img: QImage | None = None
        self.img_w = 0
        self._night_img: QImage | None = None
        self.cur = None                    # stroke / rectangle being drawn
        self.editor: QLineEdit | None = None
        self._sel_anchor = None            # word index where a selection drag began
        self.setMouseTracking(True)
        self.hide()

    def assign(self, idx: int, x: int, y: int, w: int, h: int):
        if self.idx != idx:
            self.cancel_editor()
            self.cur = None
            self._sel_anchor = None
            self.idx = idx
            self.img, self.img_w = self.ui.cached_img(idx, self.want_px_for(max(w, h)))
            self._night_img = None
        if self.img is None:
            cached, cw = self.ui.cached_img(idx, self.want_px_for(max(w, h)))
            if cached is not None:
                self.img, self.img_w = cached, cw
        self.setGeometry(x, y, w, h)
        self.show()
        self.raise_()
        self.update()
        if self.img is None or self.img_w != self.want_px():
            self.ui.want(self.idx, self.want_px())

    @staticmethod
    def want_px_for(widget_w: int, dpr: float = 1.0) -> int:
        # device pixels, quantised to 64px steps so small zoom changes reuse
        # the cache; capped so a 400% zoom on HiDPI stays sane
        px = round(widget_w * dpr / 64) * 64
        return max(128, min(4096, px))

    def want_px(self) -> int:
        return self.want_px_for(max(self.width(), self.height()), self.devicePixelRatioF())

    def set_img(self, w: int, img: QImage):
        self.img, self.img_w = img, w
        self._night_img = None
        self.update()

    def _display_img(self):
        if self.img is None or not self.ui.night:
            return self.img
        if self._night_img is None:
            inv = self.img.copy()
            inv.invertPixels()
            self._night_img = inv
        return self._night_img

    def _page_rect(self) -> QRectF:
        """Unrotated page rect in widget coords after the rotation transform."""
        if self.ui.rotation % 180 == 0:
            return QRectF(0, 0, self.width(), self.height())
        return QRectF(0, 0, self.height(), self.width())

    def _apply_rotation(self, p: QPainter):
        rot = self.ui.rotation
        if rot == 90:
            p.translate(self.width(), 0)
            p.rotate(90)
        elif rot == 180:
            p.translate(self.width(), self.height())
            p.rotate(180)
        elif rot == 270:
            p.translate(0, self.height())
            p.rotate(270)

    def paintEvent(self, _):
        if self.idx < 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._apply_rotation(p)          # square page, no rounded clip
        r = self._page_rect()
        night = self.ui.night
        p.fillRect(r, QColor(16, 16, 18) if night else QColor("white"))
        img = self._display_img()
        if img is not None:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform,
                            img.width() != round(r.width()))
            p.drawImage(r, img)
        else:
            # skeleton while rendering: quiet bars + page number, no spinner churn
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col("secondary_container"))
            bw = r.width() * 0.72
            for i in range(6):
                y = r.height() * 0.16 + i * r.height() * 0.055
                p.setOpacity(0.35 - i * 0.03)
                p.drawRoundedRect(QRectF(r.width() * 0.14, y, bw * (1 - 0.12 * (i % 3)), 10), 5, 5)
            p.setOpacity(1.0)
            p.setPen(col("fg_dim"))
            p.setFont(display_font(28, 600))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, str(self.idx + 1))
        z = self.ui.zoom
        sel = self.ui.selection_rects(self.idx)
        if sel:
            c = col("accent")
            c.setAlpha(90)
            p.setBrush(c)
            p.setPen(Qt.PenStyle.NoPen)
            for rect in sel:
                p.drawRoundedRect(QRectF(rect.x() * z, rect.y() * z, rect.width() * z, rect.height() * z), 3, 3)
        hits = self.ui.hit_map.get(self.idx)
        if hits:                                               # search: yellow, current orange
            if not night:
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
            for hi, rects in hits:
                c = QColor(255, 150, 40) if hi == self.ui.hit_i else QColor(255, 226, 60)
                if night:
                    c.setAlpha(110 if hi == self.ui.hit_i else 70)
                for rect in rects:
                    p.fillRect(QRectF(rect.x() * z, rect.y() * z, rect.width() * z, rect.height() * z), c)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        for a in self.ui.annots.get(self.idx, []):
            draw_pdf_annot(p, a, z)
        if self.cur:
            draw_pdf_annot(p, self.cur, z)
        if self.idx in self.ui.deleted:
            p.fillRect(r, QColor(0, 0, 0, 150))
            p.setPen(QColor("white"))
            p.setFont(display_font(18, 600))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, "Page will be deleted")

    # ── tools ──
    def _pt(self, pos: QPointF) -> tuple:
        """Widget position -> PDF points (undoes view rotation + zoom)."""
        x, y = pos.x(), pos.y()
        rot = self.ui.rotation
        if rot == 90:
            x, y = y, self.width() - x
        elif rot == 180:
            x, y = self.width() - x, self.height() - y
        elif rot == 270:
            x, y = self.height() - y, x
        z = self.ui.zoom
        return (x / z, y / z)

    def _widget_pt(self, x: float, y: float) -> QPointF:
        """PDF points -> widget position (for the inline editors)."""
        z = self.ui.zoom
        x, y = x * z, y * z
        rot = self.ui.rotation
        if rot == 90:
            return QPointF(self.width() - y, x)
        if rot == 180:
            return QPointF(self.width() - x, self.height() - y)
        if rot == 270:
            return QPointF(y, self.height() - x)
        return QPointF(x, y)

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or self.idx < 0:
            return
        self.ui.set_current(self.idx)
        tool = self.ui.tool
        x, y = self._pt(e.position())
        if self.editor is not None:
            self._commit()
        if tool == "hand":
            note = self.ui.note_at(self.idx, x, y)
            if note is not None:
                self.ui.show_note(self.idx, note)
                return
            self._sel_anchor = self.ui.word_at(self.idx, x, y)
            if self._sel_anchor is not None:
                self.ui.set_selection(self.idx, self._sel_anchor, self._sel_anchor)
            else:
                self.ui.clear_selection()
                self.ui.want_text(self.idx)          # fetch the text layer for next time
        elif tool == "text":
            self._edit_at(x, y, note=False)
        elif tool == "note":
            self._edit_at(x, y, note=True)
        elif tool == "pen":
            self.cur = {"t": "pen", "pts": [(x, y)], "w": self.ui.pen_w, "c": self.ui.color}
        elif tool in ("hl", "ul"):
            self.cur = {"t": tool, "r": (x, y, 0, 0), "c": self.ui.color, "_o": (x, y)}
        elif tool == "erase":
            self.ui.erase_at(self.idx, x, y)

    def mouseMoveEvent(self, e):
        x, y = self._pt(e.position())
        if self._sel_anchor is not None and self.ui.tool == "hand":
            w = self.ui.word_at(self.idx, x, y)
            if w is not None:
                self.ui.set_selection(self.idx, self._sel_anchor, w)
        elif self.cur and self.cur["t"] == "pen":
            self.cur["pts"].append((x, y))
            self.update()
        elif self.cur and self.cur["t"] in ("hl", "ul"):
            ox, oy = self.cur["_o"]
            self.cur["r"] = (min(ox, x), min(oy, y), abs(x - ox), abs(y - oy))
            self.update()
        else:
            self.setCursor({"text": Qt.CursorShape.IBeamCursor, "pen": Qt.CursorShape.CrossCursor,
                            "hl": Qt.CursorShape.CrossCursor, "ul": Qt.CursorShape.CrossCursor,
                            "note": Qt.CursorShape.PointingHandCursor,
                            "erase": Qt.CursorShape.PointingHandCursor,
                            "hand": Qt.CursorShape.IBeamCursor,
                            }.get(self.ui.tool, Qt.CursorShape.ArrowCursor))

    def mouseReleaseEvent(self, e):
        self._sel_anchor = None
        a, self.cur = self.cur, None
        if a:
            a.pop("_o", None)
            if a["t"] not in ("hl", "ul") or (a["r"][2] > 2 and a["r"][3] > 1):
                self.ui.add_annot(self.idx, a)
        self.update()

    def mouseDoubleClickEvent(self, e):
        if self.ui.tool == "hand" and self.idx >= 0:
            x, y = self._pt(e.position())
            w = self.ui.word_at(self.idx, x, y)
            if w is not None:
                self.ui.set_selection(self.idx, w, w)
                self.ui.copy_selection()

    def _edit_at(self, x: float, y: float, note: bool):
        z, s = self.ui.zoom, self.ui.tsize
        ed = QLineEdit(self)
        ed.setPlaceholderText("Note…" if note else "Text…")
        f = QFont(ui_font(12).family())
        f.setPixelSize(max(11, round(s * z)) if not note else 13)
        ed.setFont(f)
        c = theme.c
        ed.setStyleSheet(
            f"QLineEdit{{background:{c.get('surface_container_high', c['panel'])}; color:{c['fg']};"
            f" border:2px solid {c['accent']}; border-radius:16px; padding:2px 12px;}}")
        ed.setFixedHeight(max(32, round(s * z * 1.6) + 6) if not note else 36)
        ed.setMinimumWidth(180 if note else 140)
        pos = self._widget_pt(x, y)
        ed.move(max(4, min(round(pos.x()) - 6, self.width() - 190)),
                max(4, min(round(pos.y()) - 4, self.height() - 44)))
        ed.returnPressed.connect(self._commit)
        ed.show()
        ed.setFocus()
        self.editor = ed
        self._ed_pos = (x, y)
        self._ed_note = note

    def _commit(self):
        ed, self.editor = self.editor, None
        if ed is None:
            return
        txt = ed.text()
        ed.hide()
        ed.deleteLater()
        if txt.strip():
            x, y = self._ed_pos
            if getattr(self, "_ed_note", False):
                self.ui.add_annot(self.idx, {"t": "note", "x": x, "y": y, "v": txt,
                                             "c": self.ui.color})
            else:
                self.ui.add_annot(self.idx, {"t": "text", "x": x, "y": y, "v": txt,
                                             "s": self.ui.tsize, "c": self.ui.color})

    def cancel_editor(self) -> bool:
        if self.editor is None:
            return False
        ed, self.editor = self.editor, None
        ed.hide()
        ed.deleteLater()
        return True


class _ThumbDelegate(QStyledItemDelegate):
    """Sidebar page thumbnails: the page in its natural square shape, a
    Fredoka number chip in its corner, a primary ring on the current page."""

    def __init__(self, ui: "PdfPage"):
        super().__init__(ui.thumbs)
        self.ui = ui

    def sizeHint(self, option, index):
        return index.data(Qt.ItemDataRole.SizeHintRole) or QSize(156, 210)

    def paint(self, p: QPainter, option, index):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(option.rect).adjusted(3, 3, -3, -3)
        current = index.row() == self.ui.cur
        if option.state & option.state.__class__.State_MouseOver and not current:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col("surface_container_highest"))
            p.drawRoundedRect(rect, 18, 18)
        page = rect.adjusted(7, 7, -7, -7)
        p.save()
        p.setClipRect(page)
        p.fillRect(page, QColor(16, 16, 18) if self.ui.night else QColor("white"))
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if icon is not None and not icon.isNull():
            pm = icon.pixmap(max(160, min(900, round(page.width() * 2))),
                             max(160, min(1200, round(page.height() * 2))))
            if self.ui.night:
                img = pm.toImage()
                img.invertPixels()
                pm = QPixmap.fromImage(img)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.drawPixmap(page, pm, QRectF(pm.rect()))
        p.restore()
        if current:
            p.setPen(QPen(col("accent"), 2.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(page)
        # number chip
        label = str(index.row() + 1)
        p.setFont(display_font(12, 600))
        tw = p.fontMetrics().horizontalAdvance(label) + 16
        chip = QRectF(page.right() - tw - 6, page.bottom() - 28, tw, 22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col("primary_container") if current
                   else col("surface_container_highest"))
        p.drawRoundedRect(chip, 11, 11)
        p.setPen(col("on_primary_container") if current else col("fg"))
        p.drawText(chip, Qt.AlignmentFlag.AlignCenter, label)
        p.restore()



class _Stage(QFrame):
    """Frameless content area (4.3.0): transparent — the overlay's flat
    surface shows through, no rounded/dotted stage rectangle around the
    pages.  Plain black only in immersive/presentation."""

    def __init__(self):
        super().__init__()
        self.setObjectName("pdfview")
        self.immersive = False
        theme.changed.connect(self.update)

    def paintEvent(self, _):
        if self.immersive:
            p = QPainter(self)
            p.fillRect(self.rect(), QColor("#000000"))


class PdfPage(QlPage):
    COLORS = ["#111111", "#d32f2f", "#1976d2", "#2e7d32", "#f9d71c", "#7b1fa2"]
    GAP = 16
    MARGIN = 0          # frameless: pages run edge-to-edge (4.3.0)
    TOP_INSET = QL_LINE_Y + QL_LINE_H + 10   # chrome line reserved: pill never sits on the page title (D5)
    MODES = ("single", "continuous", "spread")

    def __init__(self, ql):
        super().__init__(ql)
        self.path = ""
        self.src: PdfSource | None = None
        self.annots: dict = {}
        self.hist: list = []
        self.redo_stack: list = []
        self.deleted: set = set()
        self.pool: list = []                 # recycled PdfPageWidgets (virtualised pages)
        self._offsets: list = []             # y of each page's row in the scroll content
        self._heights: list = []
        self._pos: dict = {}                 # idx -> (x, y, w, h) display rect
        self._rows: list = []                # (y, h, [idx, …]) per layout row
        self._content_h = 0
        self._img_cache: "OrderedDict[tuple, QImage]" = OrderedDict()
        self._img_bytes = 0
        self.zoom = 1.0
        self.mode = "continuous"             # single | continuous | spread
        self.rotation = 0                    # view rotation, degrees clockwise
        self.night = False                   # inverted page rendering
        self.presenting = False
        self._present_was = None
        self.rid = 0
        self.renderer: PdfRenderer | None = None
        self.sig = _PdfSig()
        self.sig.done.connect(self._rendered)
        self._gen = 0
        self._jobs: list = []
        self._probe_sig = _JobSig(); self._probe_sig.done.connect(self._probe_done)
        self._search_sig = _JobSig(); self._search_sig.done.connect(self._search_done)
        self._text_sig = _JobSig(); self._text_sig.done.connect(self._text_done)
        self._outline_sig = _JobSig(); self._outline_sig.done.connect(self._outline_done)
        self._words: dict = {}               # page -> word boxes (text layer cache)
        self._words_want: set = set()
        self._sel = None                     # (page, first_word, last_word)
        self.outline: list = []              # [(level, title, page)]
        self._outline_state = "idle"         # idle | loading | done
        self.sidebar_tab = "pages"           # pages | outline
        self._side_tab_shown = None
        self._side_w = _saved_side_width("quicklook/pdfSidebarWidth", 192)
        self._side_hint_w = 0                # width thumb hints were built for
        self._thumb_w = self.THUMB_W         # grows when the sidebar is widened
        self._edit_shed = 0                  # annotate tools shed into overflow
        self._note_anchor = None             # view-local point of the open note
        self.fit_t = QTimer(self, singleShot=True, interval=90)
        self.fit_t.timeout.connect(lambda: self.src and self.fitmode and self.set_zoom(self._fit_zoom(), keep_fit=True))
        self.pool_t = QTimer(self, singleShot=True, interval=0)
        self.pool_t.timeout.connect(self._refresh_pool)
        self.fitmode = True
        self.fit_kind = "page"
        self.tool = "hand"
        self.color = self.COLORS[0]
        self.tsize = 14
        self.pen_w = 2.2
        self.cur = 0
        self.hits: list = []                                   # [(page, [QRectF in points])]
        self.hit_map: dict = {}
        self.hit_i = -1
        self._search_gen = 0
        self._stimer = QTimer(self, singleShot=True, interval=320)
        self._stimer.timeout.connect(self._run_search)
        self._chrome_was = (False, False)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        # ── floating pills in the empty spaces (4.0.0): document top-left,
        # actions top-right, page+zoom bottom-centre.  No layout row, no
        # slab behind them — the page shows all around each pill. ──
        def pill():
            f = QFrame()
            f.setObjectName("pdfbar")
            lay = QHBoxLayout(f)
            lay.setContentsMargins(6, 4, 6, 4)
            lay.setSpacing(2)
            return f, lay

        self.bar, lh = pill()                                  # top-left: panels + page mode
        self.b_side = _cb("preview", "Page thumbnails  (T)", lambda: self.toggle_sidebar(tab="pages"),
                          checkable=True)
        self.b_outline = _cb("bookmark", "Outline / bookmarks", lambda: self.toggle_sidebar(tab="outline"),
                             checkable=True)
        self.b_mode = _cb("view_details", "Page mode: single, continuous, two-page spread",
                          self._mode_menu)
        for b in (self.b_side, self.b_outline, self.b_mode):
            lh.addWidget(b)

        self.page_lbl = QLabel("")                             # "2 to delete" notice chip
        self.page_lbl.setObjectName("chip")
        self.page_lbl.hide()

        self.nav_bar, nh = pill()                              # bottom-centre: page nav + zoom
        self.b_prev = _cb("back", "Previous page  (Page Up)", lambda: self.step_page(-1))
        self.page_ed = QLineEdit()
        self.page_ed.setFixedSize(48, 34)
        self.page_ed.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_ed.setValidator(QIntValidator(1, 999999, self))
        self.page_ed.setAccessibleName("Go to page  (Ctrl+G)")
        self.page_ed.returnPressed.connect(self._goto_typed)
        self.page_tot = QLabel("/ 1")
        self.page_tot.setObjectName("tsub")
        self.page_tot.setFont(display_font(13, 500))
        self.b_next = _cb("forward", "Next page  (Page Down)", lambda: self.step_page(1))
        nh.addWidget(self.b_prev)
        nh.addWidget(self.page_ed)
        nh.addSpacing(5)
        nh.addWidget(self.page_tot)
        nh.addSpacing(3)
        nh.addWidget(self.b_next)
        nh.addWidget(_vsep())
        self.b_zout = _cb("zoom_out", "Zoom out  (Ctrl + wheel)",
                          lambda: self.set_zoom(self.zoom / 1.2))
        self.zoom_btn = QPushButton("100%")
        self.zoom_btn.setAccessibleName("Zoom: fit width, fit page, actual size, presets")
        self.zoom_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.zoom_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.zoom_btn.setFixedSize(64, 34)
        self.zoom_btn.clicked.connect(self._zoom_menu)
        self.zoom_lbl = self.zoom_btn
        self.b_zin = _cb("zoom_in", "Zoom in  (Ctrl + wheel)",
                         lambda: self.set_zoom(self.zoom * 1.2))
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(0, 1000)                     # log scale 25%…400%
        self.zoom_slider.setFixedWidth(116)
        self.zoom_slider.setAccessibleName("Zoom")
        self.zoom_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.zoom_slider.valueChanged.connect(self._slider_zoom)
        for w in (self.b_zout, self.zoom_btn, self.b_zin, self.zoom_slider):
            nh.addWidget(w)

        self.act_bar, ah = pill()                              # top-right: find/annotate/night/more
        self.b_search = _cb("search", "Find in the document  (Ctrl+F)", self.toggle_search,
                            checkable=True)
        self.b_annot = _cb("pen", "Annotate", self.toggle_annotate, checkable=True)
        self.b_night = _cb("invert", "Night mode: invert the pages  (N)", self.toggle_night,
                           checkable=True)
        self.b_fs = _cb("fullscreen", "Full screen: only the pages  (F11)", self.toggle_full)
        self.b_more = _cb("menu", "More: presentation, export, info, shortcuts…", self._more_menu)
        for b in (self.b_search, self.b_annot, self.b_night, self.b_fs, self.b_more):
            ah.addWidget(b)

        # ── find pill (Ctrl+F), floating centred ──
        self.sbar, sh = pill()
        sh.setContentsMargins(12, 4, 6, 4)
        sh.setSpacing(6)
        self.sedit = QLineEdit()
        self.sedit.setPlaceholderText("Find in document")
        self.sedit.setFixedHeight(34)
        self.sedit.setMinimumWidth(220)
        self.sedit.textChanged.connect(lambda _t: self._stimer.start())
        self.sedit.returnPressed.connect(lambda: self.next_hit(1))
        self.scount = QLabel("")
        self.scount.setObjectName("chip")
        self.scount.hide()
        sh.addWidget(self.sedit, 1)
        sh.addWidget(self.scount)
        sh.addWidget(_cb("up", "Previous match  (Shift+F3)", lambda: self.next_hit(-1)))
        self.b_snext = _cb("arrow_down", "Next match  (F3 / Enter)", lambda: self.next_hit(1))
        sh.addWidget(self.b_snext)
        sh.addWidget(_cb("close", "Close  (Esc)", lambda: self.toggle_search(False)))
        self.sbar.setMaximumWidth(640)
        self.sbar.hide()          # floats over the pages (3.9.0), no layout row

        # ── annotation pill, floating centred, hidden until Annotate ──
        self.edit_bar, r1 = pill()
        self.tool_btns = {}
        for key, icon, label in (("hand", "hand", "Select text / scroll"),
                                 ("text", "text_t", "Add text"),
                                 ("pen", "pen", "Draw"),
                                 ("hl", "highlighter", "Highlight"),
                                 ("ul", "wrap", "Underline"),
                                 ("note", "new_file", "Sticky note"),
                                 ("erase", "eraser", "Erase")):
            b = _cb(icon, label, checkable=True)
            b.clicked.connect(lambda _=False, k=key: self.set_tool(k))
            self.tool_btns[key] = b
            r1.addWidget(b)
        self.tool_btns["hand"].setChecked(True)
        self._edit_seps = [_vsep()]
        r1.addWidget(self._edit_seps[-1])
        self.swatches = []
        for c in self.COLORS:
            sw = Swatch(c)
            sw.clicked.connect(lambda _=False, c=c: self.set_color(c))
            self.swatches.append(sw)
            r1.addWidget(sw)
        self.swatches[0].setChecked(True)
        self._edit_seps.append(_vsep())
        r1.addWidget(self._edit_seps[-1])
        self.size_btn = QPushButton("14pt")
        self.size_btn.setAccessibleName("Text size")
        self.size_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.size_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.size_btn.setFixedSize(54, 34)
        self.size_btn.clicked.connect(self._size_menu)
        r1.addWidget(self.size_btn)
        self.width_btns = {}
        for label, wdt in (("S", 1.4), ("M", 2.2), ("L", 3.6)):
            b = QPushButton(label)
            b.setAccessibleName(f"Pen width {label}")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setFixedSize(34, 34)
            b.clicked.connect(lambda _=False, w=wdt: self.set_pen_width(w))
            self.width_btns[wdt] = b
            r1.addWidget(b)
        self.width_btns[self.pen_w].setChecked(True)
        self._edit_seps.append(_vsep())
        r1.addWidget(self._edit_seps[-1])
        self.b_undo = _cb("undo", "Undo  (Ctrl+Z)", self.undo)
        self.b_redo = _cb("redo", "Redo  (Ctrl+Shift+Z)", self.redo)
        self.b_del = _cb("delete_forever", "Delete this page when saving", self.toggle_delete)
        self.b_savecopy = _cb("copy", "Save a copy (name_edited.pdf)", lambda: self.save(True))
        self.b_save = _cb("save", "Save  ·  Ctrl+S", lambda: self.save(False), primary=True)
        for b in (self.b_undo, self.b_redo, self.b_del, self.b_savecopy, self.b_save):
            r1.addWidget(b)
        # narrow windows shed tools into this overflow (4.2.0) — every
        # option stays reachable, the pill stays in the one top line
        self.b_edit_more = _cb("menu", "More annotation options", self._edit_overflow_menu)
        self.b_edit_more.hide()
        r1.addWidget(self.b_edit_more)
        self.edit_bar.hide()      # floats in the top line (4.2.0), no layout row

        # ── body: floating sidebar card over the frameless page area ──
        self.scroll = QScrollArea()
        self.scroll.setObjectName("qlscroll")
        self.scroll.setWidgetResizable(False)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.box = QWidget()
        self.scroll.setWidget(self.box)
        self.scroll.verticalScrollBar().valueChanged.connect(self._scrolled)
        self.scroll.horizontalScrollBar().valueChanged.connect(lambda _v: self.pool_t.start())
        self.wheel = SmoothWheel(self.scroll, 300)
        self.scroll.viewport().installEventFilter(self)       # Ctrl + wheel = zoom
        self.view = _Stage()                                  # the stage
        vl = QVBoxLayout(self.view)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(self.scroll)
        self.sidebar = QFrame()
        self.sidebar.setObjectName("pdfside")
        self.sidebar.resize(self._side_w, 480)   # drag-resizable (4.2.0)
        sl = QVBoxLayout(self.sidebar)
        sl.setContentsMargins(8, 8, 8, 8)
        sl.setSpacing(6)
        seg = QHBoxLayout()                                   # Pages | Outline chips + close, one line (no duplicate title)
        seg.setContentsMargins(0, 0, 0, 0)
        seg.setSpacing(6)
        self.tab_btns = {}
        for key, label in (("pages", "Pages"), ("outline", "Outline")):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setFixedHeight(32)
            b.clicked.connect(lambda _=False, k=key: self.set_sidebar_tab(k))
            self.tab_btns[key] = b
            seg.addWidget(b, 1)
        seg.addWidget(_cb("close", "Close panel", lambda: self.toggle_sidebar(False)))
        self.tab_btns["pages"].setChecked(True)
        sl.addLayout(seg)
        self.thumbs = QListWidget()
        self.thumbs.setObjectName("pdfthumbs")
        self.thumbs.setFrameShape(QFrame.Shape.NoFrame)
        self.thumbs.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.thumbs.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.thumbs.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.thumbs.setViewMode(QListWidget.ViewMode.IconMode)
        self.thumbs.setFlow(QListWidget.Flow.TopToBottom)
        self.thumbs.setWrapping(False)          # one column: scrolls in Y, never X (4.1.0)
        self.thumbs.setMovement(QListWidget.Movement.Static)
        self.thumbs.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.thumbs.setSpacing(8)
        self.thumbs.setItemDelegate(_ThumbDelegate(self))
        self.thumbs.itemClicked.connect(lambda it: self.goto(it.data(Qt.ItemDataRole.UserRole)))
        sl.addWidget(self.thumbs, 1)
        self.outline_list = QListWidget()
        self.outline_list.setObjectName("pdfoutline")
        self.outline_list.setFrameShape(QFrame.Shape.NoFrame)
        self.outline_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.outline_list.setWordWrap(True)
        self.outline_list.itemClicked.connect(
            lambda it: self.goto(it.data(Qt.ItemDataRole.UserRole)))
        self.outline_list.hide()
        sl.addWidget(self.outline_list, 1)
        self.outline_empty = QLabel("This document has no outline.")
        self.outline_empty.setObjectName("tsub")
        self.outline_empty.setWordWrap(True)
        self.outline_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.outline_empty.hide()
        sl.addWidget(self.outline_empty, 1)
        self.sidebar.hide()
        v.addWidget(self.view, 1)
        for _float in (self.bar, self.nav_bar, self.act_bar, self.page_lbl,
                       self.sbar, self.edit_bar, self.sidebar):
            _float.setParent(self)
        self.side_grip = _EdgeGrip(
            self, lambda: self.sidebar.width(),
            lambda w: self.set_sidebar_width(w, persist=False),
            lambda: _save_side_width("quicklook/pdfSidebarWidth", self._side_w),
            lambda: self.set_sidebar_width(192))

        # loading / error card, centred over the pages
        self.status = QFrame(self.view)
        self.status.setObjectName("pdfbar")
        sv = QVBoxLayout(self.status)
        sv.setContentsMargins(28, 20, 28, 20)
        sv.setSpacing(10)
        self.cookie = LoadingCookie(self.status, 52)
        self.status_lbl = QLabel("Opening…")
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_lbl.setFont(display_font(16, 600))
        sv.addWidget(self.cookie, 0, Qt.AlignmentFlag.AlignHCenter)
        sv.addWidget(self.status_lbl)
        self.status.hide()

        # floating cards over the pages: info / shortcuts / note
        self.info_card = self._make_card()
        self.keys_card = self._make_card()
        self._build_keys_card()
        self.note_card = self._make_card()
        self._note_ref = None

        theme.changed.connect(self._restyle)
        self._restyle()
        self._sync_slider()

    def _make_card(self) -> QFrame:
        card = QFrame(self)     # page coords: anchor_below maps buttons here
        card.setObjectName("pdfcard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 16, 20, 18)
        lay.setSpacing(8)
        card.hide()
        return card

    def _card_head(self, card: QFrame, title: str):
        lay = card.layout()
        while lay.count():
            item = lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                sub = item.layout()
                while sub.count():
                    w = sub.takeAt(0).widget()
                    if w:
                        w.deleteLater()
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        lbl = QLabel(title)
        lbl.setObjectName("cardtitle")
        head.addWidget(lbl)
        head.addStretch(1)
        head.addWidget(_cb("close", "Close", lambda: card.hide()))
        lay.addLayout(head)
        return lay


    auto_hide_chrome = True

    def chrome_bars(self):
        return [self.bar, self.nav_bar, self.act_bar]

    def chrome_pinned(self):
        # presenting no longer pins: its top line hides/reveals like
        # any fullscreen page (4.7.0); open tools still pin it
        return bool(self.edit_bar.isVisible() or self.sbar.isVisible())

    def fs_sync(self, on: bool):
        self.b_fs.set_icon("fullscreen_exit" if on else "fullscreen")
        if getattr(self, "view", None) is not None:
            self.view.immersive = on
            self.view.update()
        self._place_floats()

    # ── chrome toggles + view options (3.8.0) ──
    def toggle_annotate(self, on=None):
        if on is None:
            on = not self.edit_bar.isVisible()
        if on and self.sbar.isVisible():
            self.toggle_search(False)      # one tool owns the top line (4.2.0)
        self.edit_bar.setVisible(bool(on))
        self.b_annot.setChecked(bool(on))
        if on:
            getattr(self.ql, '_chrome_activity', lambda: None)()
            self._place_floats()
            fade_in(self.edit_bar)
        else:
            if self.tool != "hand":
                self.set_tool("hand")
            self._place_floats()           # nav pill returns to the line

    def toggle_sidebar(self, on=None, tab: str | None = None):
        if tab is not None:
            self.set_sidebar_tab(tab)
            if on is None:
                on = not (self.sidebar.isVisible() and self._side_tab_shown == tab)
        if on is None:
            on = not self.sidebar.isVisible()
        self.sidebar.setVisible(bool(on))
        self._side_tab_shown = self.sidebar_tab if on else None
        self.b_side.setChecked(bool(on) and self.sidebar_tab == "pages")
        self.b_outline.setChecked(bool(on) and self.sidebar_tab == "outline")
        if on:
            getattr(self.ql, '_chrome_activity', lambda: None)()
            self._place_floats()
            fade_in(self.sidebar)
            if self.sidebar_tab == "pages":
                self._sync_thumbs()
            else:
                self._want_outline()
        else:
            self._place_floats()           # grip follows the panel away
        if self.src and self.fitmode:
            self.fit_t.start()

    # ── sidebar width: drag-resizable, persisted (4.2.0) ──
    def _side_max(self) -> int:
        return max(SIDE_MIN, min(SIDE_MAX, self.width() - 260))

    def set_sidebar_width(self, width: int, persist: bool = True):
        # store the user's width (absolute clamp); display clamps to
        # the panel in _place_floats, so narrowing never eats it
        self._side_w = max(SIDE_MIN, min(SIDE_MAX, int(width)))
        if persist:
            _save_side_width("quicklook/pdfSidebarWidth", self._side_w)
        self._place_floats()

    def _apply_thumb_width(self, side_w: int):
        """Thumbnails rescale with the sidebar; wider panels re-render
        sharper thumbs (quantised, only when the step actually grows)."""
        if abs(side_w - self._side_hint_w) < 4 and self._side_hint_w:
            return
        self._side_hint_w = side_w
        if self.src and self.thumbs.count():
            item_w = max(96, side_w - 32)
            self.thumbs.setUpdatesEnabled(False)
            for i, (wpt, hpt) in enumerate(self.src.sizes):
                if i < self.thumbs.count():
                    self.thumbs.item(i).setSizeHint(
                        QSize(item_w, int((item_w - 16) * hpt / max(1.0, wpt)) + 24))
            self.thumbs.setUpdatesEnabled(True)
            self.thumbs.doItemsLayout()    # hints alone don't relayout IconMode
            self.thumbs.viewport().update()
            want = max(self.THUMB_W, min(576, int(side_w * 1.35) // 64 * 64))
            if want > self._thumb_w and self.renderer is not None:
                self._thumb_w = want
                for i in range(len(self.src.sizes)):
                    self.renderer.request(i, want, prio=0)

    def set_sidebar_tab(self, tab: str):
        self.sidebar_tab = tab
        for k, b in self.tab_btns.items():
            b.setChecked(k == tab)
        self.thumbs.setVisible(tab == "pages")
        show_outline = tab == "outline" and bool(self.outline)
        self.outline_list.setVisible(show_outline)
        self.outline_empty.setVisible(tab == "outline" and not self.outline)
        if self.sidebar.isVisible():
            self._side_tab_shown = tab
            self.b_side.setChecked(tab == "pages")
            self.b_outline.setChecked(tab == "outline")
            if tab == "outline":
                self._want_outline()
            else:
                self._sync_thumbs()

    def _want_outline(self):
        if self._outline_state != "idle" or not self.src:
            return
        self._outline_state = "loading"
        self.outline_empty.setText("Reading outline…")
        gen, path = self._gen, self.path
        job = _FnJob(gen, lambda: parse_outline(path), self._outline_sig)
        self._jobs.append(job)
        QThreadPool.globalInstance().start(job)

    def _outline_done(self, gen: int, result):
        if gen != self._gen:
            return
        self._outline_state = "done"
        self.outline = result if isinstance(result, list) else []
        self.outline_list.clear()
        for level, title, page in self.outline:
            it = QListWidgetItem(f"{'    ' * level}{title}   ·   {page + 1}")
            it.setData(Qt.ItemDataRole.UserRole, page)
            self.outline_list.addItem(it)
        self.outline_empty.setText(
            "This document has no outline." if not self.outline else "")
        self.set_sidebar_tab(self.sidebar_tab)

    def set_mode(self, mode: str):
        if mode not in self.MODES or mode == self.mode:
            return
        self.mode = mode
        self.b_mode.set_icon({"single": "file", "continuous": "view_details",
                              "spread": "tab"}[mode])
        if self.src:
            if self.fitmode:
                self.set_zoom(self._fit_zoom(), keep_fit=True, restore=False)
            self._layout_pages()
            self.goto(self.cur)

    def _mode_menu(self):
        m = ExpressiveMenu(self, organize=False, compact=True, plain=True)
        for mode, label, icon in (("single", "Single page", "file"),
                                  ("continuous", "Continuous scroll", "view_details"),
                                  ("spread", "Two-page spread", "tab")):
            m.add_entry(label, icon, lambda md=mode: self.set_mode(md),
                        checked=self.mode == mode, group="mode")
        m.popup_anchored(self.b_mode, above=False, align="left")

    def rotate_view(self, delta: int = 90):
        self.rotation = (self.rotation + delta) % 360
        if self.src:
            if self.fitmode:
                self.set_zoom(self._fit_zoom(), keep_fit=True, restore=False)
            self._layout_pages()
            self.goto(self.cur)
        self.ql.say(f"Rotated {self.rotation}°")

    def toggle_night(self, on=None):
        self.night = (not self.night) if on is None else bool(on)
        self.b_night.setChecked(self.night)
        for w in self.pool:
            w._night_img = None
            w.update()
        self.thumbs.viewport().update()

    def _size_menu(self):
        m = ExpressiveMenu(self, organize=False, compact=True, plain=True)
        for pt in (10, 12, 14, 18, 24, 32, 48):
            m.add_entry(f"{pt}pt", None, lambda p=pt: self.set_tsize(p),
                        checked=self.tsize == pt, group="size")
        m.popup_anchored(self.size_btn, above=False, align="center")

    def set_tsize(self, pt: int):
        self.tsize = pt
        self.size_btn.setText(f"{pt}pt")

    def set_pen_width(self, w: float):
        self.pen_w = w
        for k, b in self.width_btns.items():
            b.setChecked(k == w)

    # annotate pill shedding (4.2.0): keep the pill in the one top line by
    # moving whole groups into the overflow menu, least-used first
    _COLOR_NAMES = ("Black", "Red", "Blue", "Green", "Yellow", "Purple")

    def _shed_edit(self, level: int):
        # shed order: text size/pen width, save-copy/delete, undo/redo,
        # then colours (core to annotating) — tools + Save always stay
        self._edit_shed = level
        self.size_btn.setVisible(level < 1)
        for b in self.width_btns.values():
            b.setVisible(level < 1)
        self.b_savecopy.setVisible(level < 2)
        self.b_del.setVisible(level < 2)
        self.b_undo.setVisible(level < 3)
        self.b_redo.setVisible(level < 3)
        for i, sw in enumerate(self.swatches):
            sw.setVisible(level < 4 or (level == 4 and i < 4))
        for i, sep in enumerate(self._edit_seps):
            sep.setVisible(level < (5, 1, 3)[i])
        self.b_edit_more.setVisible(level > 0)

    def _edit_overflow_menu(self):
        level = self._edit_shed
        m = ExpressiveMenu(self, organize=False, compact=True, plain=True)
        if level >= 3:
            m.add_entry("Undo", "undo", self.undo, shortcut="Ctrl+Z")
            m.add_entry("Redo", "redo", self.redo, shortcut="Ctrl+Shift+Z")
            m.addSeparator()
        if level >= 2:
            m.add_entry("Delete this page when saving", "delete_forever", self.toggle_delete)
            m.add_entry("Save a copy (name_edited.pdf)", "copy", lambda: self.save(True))
            m.addSeparator()
        if level >= 4:
            shown = 4 if level == 4 else 0
            for name, c in zip(self._COLOR_NAMES[shown:], self.COLORS[shown:]):
                m.add_entry(f"Colour: {name}", "pen", lambda c=c: self.set_color(c),
                            checked=self.color == c, group="colour")
            m.addSeparator()
        if level >= 1:
            for pt in (10, 12, 14, 18, 24, 32, 48):
                m.add_entry(f"Text size {pt}pt", None, lambda p=pt: self.set_tsize(p),
                            checked=self.tsize == pt, group="size")
            m.addSeparator()
            for label, wdt in (("S", 1.4), ("M", 2.2), ("L", 3.6)):
                m.add_entry(f"Pen width {label}", None, lambda w=wdt: self.set_pen_width(w),
                            checked=self.pen_w == wdt, group="penwidth")
        m.popup_anchored(self.b_edit_more, above=False, align="right")

    def _more_menu(self):
        m = ExpressiveMenu(self, organize=False, compact=True, plain=True)
        m.add_entry("Presentation", "play", lambda: self.toggle_present(True),
                    shortcut="P")
        m.add_entry("Full screen", "fullscreen", self.toggle_full, shortcut="F11")
        m.addSeparator()
        for mode, label, icon in (("single", "Single page", "file"),
                                  ("continuous", "Continuous scroll", "view_details"),
                                  ("spread", "Two-page spread", "tab")):
            m.add_entry(label, icon, lambda md=mode: self.set_mode(md),
                        checked=self.mode == mode, group="mode")
        m.addSeparator()
        m.add_entry("Rotate right", "rot_right", lambda: self.rotate_view(90), shortcut="R")
        m.add_entry("Rotate left", "rot_left", lambda: self.rotate_view(-90))
        m.add_entry("Night mode", "invert", lambda: self.toggle_night(),
                    checked=self.night, group="night", shortcut="N")
        m.addSeparator()
        m.add_entry("Export page as PNG", "download", lambda: self.export_page_png())
        m.add_entry("Copy page image", "copy", self.copy_page_image)
        m.add_entry("Document info", "info", lambda: self.toggle_info(), shortcut="I")
        m.add_entry("Keyboard shortcuts", "keyboard", lambda: self.toggle_keys(), shortcut="?")
        m.popup_anchored(self.b_more, above=False, align="right")

    # ── info / shortcuts / note cards ──
    def toggle_info(self, on=None):
        show = (not self.info_card.isVisible()) if on is None else bool(on)
        if show:
            self._build_info_card()
            self.info_card.show()
            self._place_cards()
            self.info_card.raise_()
            fade_in(self.info_card)
        else:
            self.info_card.hide()

    def _build_info_card(self):
        lay = self._card_head(self.info_card, "Document info")
        meta = self.src.meta if self.src else {}
        rows = []
        if meta.get("Title"):
            rows.append(("Title", meta["Title"]))
        if self.src:
            rows.append(("Pages", str(len(self.src.sizes))))
            w, h = self.src.sizes[min(self.cur, len(self.src.sizes) - 1)]
            rows.append(("Page size", f"{w * 25.4 / 72:.0f} × {h * 25.4 / 72:.0f} mm"
                         + (f"  ·  {meta['Page size']}" if meta.get("Page size") else "")))
        try:
            rows.append(("File size", human_size(os.path.getsize(self.path))))
        except OSError:
            pass
        for key, label in (("Author", "Author"), ("Subject", "Subject"),
                           ("Keywords", "Keywords"), ("Creator", "Creator"),
                           ("Producer", "Producer"), ("CreationDate", "Created"),
                           ("ModDate", "Modified"), ("PDF version", "PDF version"),
                           ("Encrypted", "Encrypted")):
            if meta.get(key):
                rows.append((label, meta[key]))
        if self.src:
            rows.append(("Engine", "QtPdf" if self.src.backend == "qtpdf" else "poppler"))
        if not rows:
            rows = [("Info", "No metadata in this document.")]
        for key, val in rows:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(14)
            k = QLabel(key)
            k.setObjectName("tsub")
            k.setFixedWidth(92)
            val_lbl = QLabel(val)
            val_lbl.setWordWrap(True)
            val_lbl.setMaximumWidth(300)
            row.addWidget(k)
            row.addWidget(val_lbl, 1)
            lay.addLayout(row)
        self.info_card.setMinimumWidth(340)   # dates on one line, not squeezed
        self.info_card.adjustSize()

    def toggle_keys(self, on=None):
        show = (not self.keys_card.isVisible()) if on is None else bool(on)
        if show:
            self.keys_card.show()
            self._place_cards()
            self.keys_card.raise_()
            fade_in(self.keys_card)
        else:
            self.keys_card.hide()

    def _build_keys_card(self):
        lay = self._card_head(self.keys_card, "Keyboard shortcuts")
        pairs = [("← →  PgUp PgDn", "Previous / next page"), ("Space", "Next page"),
                 ("Home / End", "First / last page"), ("Ctrl+G", "Go to page"),
                 ("Ctrl+F  ·  F3", "Find  ·  next match"), ("+  −", "Zoom in / out"),
                 ("0  1  2", "Fit width · actual · fit page"), ("Ctrl+wheel", "Zoom"),
                 ("R", "Rotate view"), ("N", "Night mode"), ("T", "Thumbnails"),
                 ("P", "Presentation"), ("F11  ·  F", "Full screen"),
                 ("Ctrl+A  ·  Ctrl+C", "Select page text · copy"),
                 ("Ctrl+Z  ·  Ctrl+Shift+Z", "Undo · redo annotation"),
                 ("Ctrl+S", "Save annotations"), ("I  ·  ?", "Info · this card"),
                 ("Esc", "Close panel / leave full screen")]
        from PyQt6.QtWidgets import QGridLayout
        grid = QGridLayout()
        grid.setContentsMargins(0, 4, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        half = (len(pairs) + 1) // 2
        for i, (keys, desc) in enumerate(pairs):
            col_i, row_i = divmod(i, half)
            chip = QLabel(keys)
            chip.setObjectName("chip")
            chip.setFixedHeight(26)
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            d = QLabel(desc)
            d.setObjectName("tsub")
            grid.addWidget(chip, row_i, col_i * 2)
            grid.addWidget(d, row_i, col_i * 2 + 1)
        lay.addLayout(grid)
        self.keys_card.adjustSize()

    def show_note(self, idx: int, annot: dict):
        self._note_ref = (idx, annot)
        # anchor the card to the note marker itself (4.2.0), in view coords
        self._note_anchor = None
        w = self._widget_for(idx)
        if w is not None:
            pt = w._widget_pt(annot.get("x", 0), annot.get("y", 0))
            self._note_anchor = w.mapTo(self, QPoint(round(pt.x()), round(pt.y())))
        lay = self._card_head(self.note_card, "Note")
        txt = QLabel(annot.get("v", ""))
        txt.setWordWrap(True)
        txt.setMaximumWidth(300)
        lay.addWidget(txt)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(_cb("delete_forever", "Delete note", self._delete_note))
        lay.addLayout(row)
        self.note_card.adjustSize()
        self.note_card.show()
        self._place_cards()
        self.note_card.raise_()
        fade_in(self.note_card)

    def _delete_note(self):
        if self._note_ref:
            idx, annot = self._note_ref
            if annot in self.annots.get(idx, []):
                self.annots[idx].remove(annot)
                self._touch(idx)
            self._note_ref = None
        self.note_card.hide()

    def note_at(self, idx: int, x: float, y: float):
        for a in reversed(self.annots.get(idx, [])):
            if a.get("t") == "note" and (a["x"] - x) ** 2 + (a["y"] - y) ** 2 < 144:
                return a
        return None

    def _place_cards(self):
        """Cards open cleanly below the button that invoked them (4.2.0):
        info/shortcuts right-aligned under More (8px below the pill),
        the note card under its marker; flip/clamp only at the edges."""
        vw, vh = self.width(), self.height()
        if self.status.isVisible():
            self.status.adjustSize()
            self.status.move(max(8, (vw - self.status.width()) // 2),
                             max(8, (vh - self.status.height()) // 2))
        # button sits 4px inside its 42px pill: gap 12 = 8px below the pill
        if self.info_card.isVisible():
            anchor_below(self.info_card, self.b_more, self, gap=12, align="right")
        if self.keys_card.isVisible():
            anchor_below(self.keys_card, self.b_more, self, gap=12, align="right")
        if self.note_card.isVisible():
            self.note_card.adjustSize()
            a = self._note_anchor
            if a is None:
                anchor_below(self.note_card, self.b_more, self, gap=12, align="right")
            else:
                x = max(8, min(a.x() - 24, max(8, vw - self.note_card.width() - 8)))
                y = a.y() + 18
                if y + self.note_card.height() > vh - 8:
                    y = max(8, a.y() - 18 - self.note_card.height())
                self.note_card.move(x, y)

    # ── presentation ──
    def toggle_present(self, on=None):
        on = (not self.presenting) if on is None else bool(on)
        if on == self.presenting or not self.src:
            return
        if on:
            self._present_was = (self.mode, self.fit_kind, self.fitmode,
                                 self.sidebar.isVisible(), self.sbar.isVisible(),
                                 self.edit_bar.isVisible())
            self.presenting = True
            self.mode = "single"
            self.fit_kind = "page"
            self.fitmode = True
            self._hide_tools()
            self.ql.set_immersive(True)   # line shows briefly, then hides
            self._restyle()
            QTimer.singleShot(160, lambda: self.src and self.fit("page"))
            self.ql.say("Presentation — arrows to move, mouse to the top for controls, Esc to leave")
        else:
            self.presenting = False
            self.ql.set_immersive(False)
            if self._present_was:
                mode, fit_kind, fitmode, side, search, edit = self._present_was
                self.mode = mode
                self.b_mode.set_icon({"single": "file", "continuous": "view_details",
                                      "spread": "tab"}[mode])
                self.fit_kind, self.fitmode = fit_kind, fitmode
                self.sidebar.setVisible(side)
                self.sbar.setVisible(search)
                self.edit_bar.setVisible(edit)
            self._restyle()
            self._place_floats()
            QTimer.singleShot(160, lambda: self.src and self._layout_pages()
                              or self.goto(self.cur))

    def _hide_tools(self):
        """Everything except the top line: find/annotate replace it,
        the sidebar and cards hang below it — all closed on entering
        fullscreen/presentation, where the line itself auto-hides."""
        self.sbar.hide()
        self.edit_bar.hide()
        self.sidebar.hide()
        self.side_grip.hide()
        self.info_card.hide()
        self.keys_card.hide()
        self.note_card.hide()

    def _set_chrome_visible(self, on: bool):
        for w in (self.bar, self.nav_bar, self.act_bar):
            w.setVisible(on)
        if not on:
            self._hide_tools()

    # ── export / copy page image ──
    def _page_image_sync(self, idx: int, width: int = 1654) -> QImage:
        """Render one page to an image (worker-safe), honouring night/rotation."""
        img = QImage()
        if self.src and self.src.backend == "qtpdf" and mm._load_pdf():
            try:
                d = mm.QPdfDocument(None)
                d.load(self.path)
                if d.status() == mm.QPdfDocument.Status.Ready:
                    wpt, hpt = self.src.sizes[idx]
                    img = d.render(idx, QSize(width, max(1, round(width * hpt / wpt))))
            except Exception:  # noqa: BLE001
                img = QImage()
        if img.isNull() and shutil.which("pdftoppm"):
            out = run_pipe(["pdftoppm", "-png", "-singlefile", "-r", "200",
                            "-f", str(idx + 1), "-l", str(idx + 1), self.path], 60)
            img = QImage.fromData(out) if out else QImage()
        if img.isNull():
            cached, _w = self.cached_img(idx, width)
            img = cached.copy() if cached is not None else QImage()
        if not img.isNull():
            if self.night:
                img = img.copy()
                img.invertPixels()
            if self.rotation:
                img = img.transformed(QTransform().rotate(self.rotation),
                                      Qt.TransformationMode.SmoothTransformation)
        return img

    def export_page_png(self, dest: str | None = None, sync: bool = False) -> str:
        """Export the current page as PNG (Pictures folder unless dest given).
        Returns the path, or '' on failure (the toast says why)."""
        if not self.src:
            return ""
        if dest is None:
            pics = QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.PicturesLocation) or os.path.expanduser("~/Pictures")
            os.makedirs(pics, exist_ok=True)
            stem = Path(self.path).stem
            dest = str(unique_dest(Path(pics), f"{stem}-page-{self.cur + 1}.png"))
        idx = self.cur
        gen = self._gen

        def work():
            img = self._page_image_sync(idx)
            return dest if (not img.isNull() and img.save(dest, "PNG")) else ""
        if sync:
            result = work()
            self.ql.say(f"Saved {Path(result).name}" if result else "Export failed")
            return result
        sig = _JobSig()

        def done(g, result):
            if g == gen:
                self.ql.say(f"Saved {Path(result).name} to Pictures" if result
                            else "Export failed")
        sig.done.connect(done)
        job = _FnJob(gen, work, sig)
        self._jobs.append(job)
        QThreadPool.globalInstance().start(job)
        return dest

    def copy_page_image(self):
        if not self.src:
            return
        img = self._page_image_sync(self.cur, width=1240)
        if not img.isNull():
            QApplication.clipboard().setImage(img)
            self.ql.say("Page image copied")

    THUMB_W = 264

    def _build_thumbs(self):
        self.thumbs.clear()
        if not self.src:
            return
        side_w = max(SIDE_MIN, min(self._side_w, self._side_max()))
        item_w = max(96, side_w - 32)      # fits the rail at any width: no X overflow
        self._side_hint_w = side_w
        for i, (wpt, hpt) in enumerate(self.src.sizes):
            it = QListWidgetItem()
            it.setData(Qt.ItemDataRole.UserRole, i)
            it.setSizeHint(QSize(item_w, int((item_w - 16) * hpt / max(1.0, wpt)) + 24))
            self.thumbs.addItem(it)
            if self.renderer is not None:
                self.renderer.request(i, self._thumb_w, prio=0)
        self._sync_thumbs()

    def _sync_thumbs(self):
        if self.thumbs.count():
            self.thumbs.setCurrentRow(min(self.cur, self.thumbs.count() - 1))
            it = self.thumbs.currentItem()
            if it is not None:
                self.thumbs.scrollToItem(it, QListWidget.ScrollHint.EnsureVisible)
            self.thumbs.viewport().update()


    # ── open / close ──
    def load(self, path: str) -> bool:
        if not mm.pdf_engine():
            return False                       # no QtPdf and no poppler: overlay shows the info page
        self.unload()
        self._reset_chrome()
        self.path = path
        self.annots, self.hist, self.redo_stack, self.deleted = {}, [], [], set()
        self.fitmode = True
        self.fit_kind = "page"
        self.cur = 0
        self.outline = []
        self._outline_state = "idle"
        self.outline_list.clear()
        self._gen += 1
        gen = self._gen
        self._show_status("Opening…", loading=True)
        job = _FnJob(gen, lambda: PdfSource(path), self._probe_sig)
        self._jobs.append(job)
        QThreadPool.globalInstance().start(job)
        return True

    def _probe_done(self, gen: int, result):
        if gen != self._gen:
            return
        if isinstance(result, Exception) or not getattr(result, "ok", lambda: False)():
            msg = getattr(result, "error", "") or "This PDF could not be opened"
            self._show_status(msg, loading=False)
            self.ql.say(msg)
            return
        self.src = result
        self.rid += 1
        self.renderer = PdfRenderer(self.path, self.src.sizes, self.src.backend, self.sig, self.rid)
        self.status.hide()
        self._build_thumbs()
        if len(self.src.sizes) >= 8 and self.width() >= 1100:
            self.toggle_sidebar(True, tab="pages")
        self._layout_pages()
        QTimer.singleShot(0, lambda: self.fit(self.fit_kind))
        self._lbl()
        self.want_text(0)                      # first page text layer, for instant selection

    def unload(self):
        self._gen += 1
        self._search_gen += 1
        for job in self._jobs:
            job.cancel()
        self._jobs.clear()
        self.hits, self.hit_map, self.hit_i = [], {}, -1
        self._words.clear()
        self._words_want.clear()
        self._sel = None
        if self.renderer is not None:
            self.renderer.close()
            self.renderer = None
        for w in self.pool:
            w.hide()
            w.idx = -1
            w.img, w.img_w = None, 0
        self._img_cache.clear()
        self._img_bytes = 0
        self._offsets, self._heights, self._pos, self._rows = [], [], {}, []
        self.src = None
        if hasattr(self, "status"):
            self.status.hide()

    def _show_status(self, msg: str, loading: bool):
        self.status_lbl.setText(msg)
        self.cookie.setVisible(loading)
        self.status.show()
        self.status.raise_()
        self._place_cards()

    def _refresh_chrome(self):
        """Overlay auto-hide hook: it toggles the chrome bars, then we
        re-apply which of them the active tool has replaced."""
        self._place_floats()

    def _place_floats(self):
        """One top control line (4.2.0): every pill at y=QL_LINE_Y, height
        QL_LINE_H, inset QL_LINE_INSET, QL_LINE_GAP apart — document left,
        page+zoom centre, actions right, prev/next/close reserved by the
        overlay.  Find/annotate REPLACE the centre nav pill in that same
        line (and the document pill too when space is tight, shedding
        groups into overflow before ever wrapping); only a truly narrow
        window drops the tool pill to an attached second row.  The sidebar
        hangs below the line at a fixed y, so nothing jumps."""
        if not hasattr(self, "view"):
            return
        W, H = self.width(), self.height()
        y0, inset, gap = QL_LINE_Y, QL_LINE_INSET, QL_LINE_GAP
        # isHidden, not isVisible: placement also runs while the page is
        # still hidden in the stack, and the nav pill must land on the line
        chrome_on = not self.act_bar.isHidden()
        tool = self.edit_bar if not self.edit_bar.isHidden() else \
            self.sbar if not self.sbar.isHidden() else None
        for bar in (self.bar, self.act_bar, self.nav_bar):
            bar.adjustSize()
            bar.resize(bar.width(), QL_LINE_H)
        reserve = self.ql.nav_reserve() if hasattr(self.ql, "nav_reserve") else 0
        self.act_bar.move(max(inset, W - reserve - self.act_bar.width() - inset), y0)
        self.bar.move(inset, y0)
        right = self.act_bar.x() - gap          # free line ends here
        second_row = False
        if tool is not None and chrome_on:
            self.nav_bar.hide()                 # the tool takes its place
            left = inset + self.bar.width() + gap
            if tool is self.edit_bar:
                # try: beside the document pill, then replacing it, shedding
                # groups into overflow at each step before giving up the line
                placed = False
                # least shedding wins; keeping the document pill breaks ties
                for level in range(6):
                    self._shed_edit(level)
                    self.edit_bar.adjustSize()
                    for hide_doc, avail_left in ((False, left), (True, inset)):
                        if self.edit_bar.width() <= right - avail_left:
                            self.bar.setVisible(not hide_doc)
                            self.edit_bar.resize(self.edit_bar.width(), QL_LINE_H)
                            self.edit_bar.move(avail_left, y0)
                            placed = True
                            break
                    if placed:
                        break
                if not placed:                  # truly narrow: attached row
                    second_row = True
                    self.bar.show()
                    self._shed_edit(5)
                    self.edit_bar.adjustSize()
                    w = min(self.edit_bar.width(), max(280, W - 2 * inset))
                    self.edit_bar.resize(w, QL_LINE_H)
                    self.edit_bar.move(inset, y0 + QL_LINE_H + gap)
            else:                               # find: field shrinks to fit
                for hide_doc, avail_left in ((False, left), (True, inset)):
                    avail = right - avail_left
                    if avail >= 320:
                        self.bar.setVisible(not hide_doc)
                        self.sedit.setMinimumWidth(220 if avail >= 520 else 110)
                        self.sbar.resize(min(560, avail), QL_LINE_H)
                        self.sbar.move(avail_left, y0)
                        break
                else:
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
                # centre in the free space if it fits there, else second row
                free_l, free_r = inset + self.bar.width() + gap, right
                if self.nav_bar.width() <= free_r - free_l:
                    self.nav_bar.move(free_l + (free_r - free_l - self.nav_bar.width()) // 2, y0)
                else:
                    second_row = True
                    self.nav_bar.move(inset, y0 + QL_LINE_H + gap)
            else:
                self.nav_bar.move(nx, y0)
        if self.page_lbl.isVisible():
            self.page_lbl.adjustSize()
            self.page_lbl.move(max(8, (W - self.page_lbl.width()) // 2),
                               y0 + QL_LINE_H + gap)
        side_y = y0 + QL_LINE_H + gap + (QL_LINE_H + gap if second_row else 0)
        side_w = max(SIDE_MIN, min(self._side_w, self._side_max()))
        if self.sidebar.isVisible():
            self.sidebar.setGeometry(inset, side_y, side_w, max(160, H - side_y - inset))
            self._apply_thumb_width(side_w)
        self.side_grip.setVisible(self.sidebar.isVisible())
        if self.sidebar.isVisible():
            self.side_grip.setGeometry(inset + side_w - 6, side_y + 24, 12,
                                       max(80, H - side_y - inset - 48))
        for bar in (self.bar, self.act_bar, self.nav_bar, self.sbar, self.edit_bar):
            if bar.isVisible() and bar.width() <= W - 2 * inset:
                bar.move(max(inset, min(bar.x(), W - inset - bar.width())), bar.y())
        for w in (self.bar, self.act_bar, self.nav_bar, self.page_lbl,
                  self.sbar, self.edit_bar, self.sidebar, self.side_grip):
            if w.isVisible():
                w.raise_()
        if self.info_card.isVisible() or self.keys_card.isVisible() \
                or self.note_card.isVisible():
            self._place_cards()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "view"):
            self._responsive()
            self._place_floats()
            self._place_cards()
        if self.src and self.fitmode:
            self.fit_t.start()                 # wait until resizing stops
        elif self.src:
            self._layout_pages(keep_scroll=True)

    def _responsive(self):
        """Narrow windows shed optional pill buttons into the More menu.
        (Annotate tools shed by line fit in _place_floats, not by width.)"""
        w = self.width()
        self.zoom_slider.setVisible(w >= 1180)
        self.b_outline.setVisible(w >= 840)
        self.b_mode.setVisible(w >= 840)
        self.b_night.setVisible(w >= 760)
        self.b_fs.setVisible(w >= 760)
        # truly narrow: shed zoom steppers + page total so nav stays on the
        # one chrome line instead of dropping to a second row (D5)
        self.b_zout.setVisible(w >= 760)
        self.b_zin.setVisible(w >= 760)
        self.page_tot.setVisible(w >= 680)

    # ── layout / virtualisation ──
    def _disp_size(self, idx: int) -> tuple:
        """Display (w, h) of a page at the current zoom + view rotation."""
        wpt, hpt = self.src.sizes[idx]
        w, h = max(1, round(wpt * self.zoom)), max(1, round(hpt * self.zoom))
        return (h, w) if self.rotation % 180 else (w, h)

    def _row_groups(self) -> list:
        n = len(self.src.sizes)
        if self.mode == "single":
            return [[self.cur]]
        if self.mode == "spread":              # cover alone, then facing pairs
            groups = [[0]]
            i = 1
            while i < n:
                groups.append([i] + ([i + 1] if i + 1 < n else []))
                i += 2
            return groups
        return [[i] for i in range(n)]

    def _layout_pages(self, keep_scroll: bool = False):
        if not self.src:
            return
        bar = self.scroll.verticalScrollBar()
        old = bar.value()
        n = len(self.src.sizes)
        self._offsets = [self.TOP_INSET] * n
        self._heights = [self._disp_size(i)[1] for i in range(n)]
        self._pos, self._rows = {}, []
        y = self.TOP_INSET
        max_w = 0
        for group in self._row_groups():
            sizes = [self._disp_size(i) for i in group]
            row_w = sum(s[0] for s in sizes) + self.GAP * (len(group) - 1)
            row_h = max(s[1] for s in sizes)
            self._rows.append((y, row_h, group))
            max_w = max(max_w, row_w)
            x = 0                                  # centred once box width is known
            for idx, (pw, ph) in zip(group, sizes):
                self._pos[idx] = [x, y + (row_h - ph) // 2, pw, ph]
                self._offsets[idx] = y
                x += pw + self.GAP
            y += row_h + self.GAP
        self._content_h = y - self.GAP + 12
        vw = self.scroll.viewport().width()
        box_w = max(vw, max_w + 2 * self.MARGIN)
        for group in self._row_groups():
            row_w = sum(self._pos[i][2] for i in group) + self.GAP * (len(group) - 1)
            x0 = max(self.MARGIN, (box_w - row_w) // 2)
            for idx in group:
                self._pos[idx][0] += x0
        self._pos = {i: tuple(v) for i, v in self._pos.items()}
        self.box.resize(box_w, self._content_h)
        if keep_scroll:
            bar.setValue(old)
        self._refresh_pool()

    def _visible_range(self) -> list:
        if not self._rows:
            return []
        top = self.scroll.verticalScrollBar().value() - 500
        bottom = top + self.scroll.viewport().height() + 1000
        need = []
        for y, h, group in self._rows:
            if y + h >= top and y <= bottom:
                need.extend(group)
        return need

    def _refresh_pool(self):
        if not self.src or not self._pos:
            return
        need = self._visible_range()
        by_idx = {w.idx: w for w in self.pool if w.idx in need}
        free = [w for w in self.pool if w.idx not in need]
        for idx in need:
            w = by_idx.get(idx)
            if w is None:
                if free:
                    w = free.pop()
                elif len(self.pool) < 12:
                    w = PdfPageWidget(self)
                    self.pool.append(w)
                else:
                    continue
            x, y, pw, ph = self._pos[idx]
            w.assign(idx, x, y, pw, ph)
        for w in free:
            w.hide()
            w.idx = -1

    def _widget_for(self, idx: int):
        for w in self.pool:
            if w.idx == idx:
                return w
        return None

    def _touch(self, idx: int):
        w = self._widget_for(idx)
        if w is not None:
            w.update()

    # ── rendering ──
    def cached_img(self, idx: int, wpx: int):
        img = self._img_cache.get((idx, wpx))
        if img is not None:
            self._img_cache.move_to_end((idx, wpx))
            return img, wpx
        # any other width is a fine placeholder while the right one renders
        for (i, w), img in reversed(list(self._img_cache.items())):
            if i == idx:
                return img, w
        return None, 0

    def want(self, idx: int, wpx: int):
        if self.renderer is not None:
            self.renderer.request(idx, wpx, prio=2)

    def _rendered(self, rid: int, idx: int, wpx: int, img: QImage):
        if rid != self.rid or not self.src or idx >= len(self.src.sizes):
            return
        key = (idx, wpx)
        old = self._img_cache.pop(key, None)
        if old is not None:
            self._img_bytes -= old.sizeInBytes()
        self._img_cache[key] = img
        self._img_bytes += img.sizeInBytes()
        while self._img_bytes > 128 * 1024 * 1024 and len(self._img_cache) > 1:
            _, evicted = self._img_cache.popitem(last=False)
            self._img_bytes -= evicted.sizeInBytes()
        if wpx == self._thumb_w and idx < self.thumbs.count():
            pm = QPixmap.fromImage(img)
            icon = QIcon(); icon.addPixmap(pm, QIcon.Mode.Normal); icon.addPixmap(pm, QIcon.Mode.Selected)
            self.thumbs.item(idx).setIcon(icon)
            self.thumbs.viewport().update()
        w = self._widget_for(idx)
        if w is not None and (w.img is None or wpx > w.img_w or wpx >= w.want_px() - 64):
            # any real render beats the skeleton (resize used to strand it:
            # the arriving width no longer matched the new want_px, D5)
            w.set_img(wpx, img)
            if wpx != w.want_px():
                self.want(idx, w.want_px())

    # ── view ──
    def _fit_zoom(self) -> float:
        vw = self.scroll.viewport().width() - 2 * self.MARGIN
        vh = self.scroll.viewport().height() - self.TOP_INSET - 12
        wpt, hpt = self.src.sizes[min(self.cur, len(self.src.sizes) - 1)]
        if self.rotation % 180:
            wpt, hpt = hpt, wpt
        cols = 2 if self.mode == "spread" else 1
        need_w = cols * wpt + (self.GAP if cols == 2 else 0)
        if self.fit_kind == "page":
            z = min(vw / need_w, vh / hpt)
            if not self.presenting and self.mode != "spread":
                z = max(z, min(vw / need_w, 0.75))   # small window: stay readable
            return max(0.1, z)
        return max(0.1, vw / need_w)

    def fit(self, kind: str = "page"):
        if self.src:
            self.fit_kind = kind if kind in ("width", "page") else "page"
            self.fitmode = True
            self.set_zoom(self._fit_zoom(), keep_fit=True, restore=False)
            if self._offsets:
                self.scroll.verticalScrollBar().setValue(
                    max(0, self._offsets[self.cur] - self.TOP_INSET))
                self._refresh_pool()

    def _zoom_menu(self):
        m = ExpressiveMenu(self, organize=False, compact=True, plain=True)
        m.add_entry("Fit width", "fit", lambda: self.fit("width"),
                    checked=self.fitmode and self.fit_kind == "width", group="fit")
        m.add_entry("Fit page", "file", lambda: self.fit("page"),
                    checked=self.fitmode and self.fit_kind == "page", group="fit")
        m.add_entry("Actual size", "resize", lambda: self.set_zoom(1.0),
                    checked=not self.fitmode and abs(self.zoom - 1.0) < 0.01, group="fit")
        m.addSeparator()
        for pct in (50, 75, 100, 125, 150, 200, 300, 400):
            m.add_entry(f"{pct}%", None, lambda p=pct: self.set_zoom(p / 100),
                        checked=not self.fitmode and abs(self.zoom * 100 - pct) < 1,
                        group="pct")
        m.popup_anchored(self.zoom_btn, above=False, align="center")

    def _slider_zoom(self, value: int):
        z = 0.25 * (16.0 ** (value / 1000.0))          # 25% … 400%, log scale
        if abs(z - self.zoom) > 0.005:
            self.set_zoom(z)

    def _sync_slider(self):
        import math
        value = round(1000 * math.log(max(0.25, min(4.0, self.zoom)) / 0.25) / math.log(16.0))
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(value)
        self.zoom_slider.blockSignals(False)

    def set_zoom(self, z: float, keep_fit: bool = False, restore: bool = True):
        if not self.src:
            return
        if not keep_fit:
            self.fitmode = False
        z = min(8.0, max(0.1, z))
        if abs(z - self.zoom) < 1e-4:
            self._layout_pages(keep_scroll=True)
            return
        bar = self.scroll.verticalScrollBar()
        mid = bar.value() + self.scroll.viewport().height() / 2
        anchor = self.cur
        frac = 0.0
        for y, h, group in self._rows:
            if y <= mid <= y + h:
                anchor, frac = group[0], (mid - y) / max(1, h)
                break
        self.zoom = z
        self.zoom_btn.setText(f"{round(self.zoom * 100)}%")
        self._sync_slider()
        self._layout_pages()
        if restore and self._offsets:
            target = self._offsets[anchor] + frac * self._heights[anchor] \
                - self.scroll.viewport().height() / 2
            QTimer.singleShot(0, lambda: bar.setValue(max(0, round(target))))

    def _restyle(self):
        css = bar_css()
        for f in (self.bar, self.nav_bar, self.act_bar, self.sbar, self.edit_bar, self.status):
            f.setStyleSheet(css)
        c = theme.c
        if getattr(self, "sidebar", None) is not None:
            self.sidebar.setStyleSheet(
                f"QFrame#pdfside{{background:{c.get('surface_container', c['panel'])}; border-radius:24px;}}"
                f"QLabel#sidelbl{{color:{c['fg']}; font-family:Fredoka, Outfit, sans-serif;"
                f" font-size:16px; font-weight:600;}}"
                f"QLabel#tsub{{color:{c['fg_dim']}; font-size:12.5px;}}"
                f"QPushButton{{background:{c.get('surface_container_low', c['panel'])}; color:{c['fg']};"
                f" border:none; border-radius:16px; padding:0 14px;"
                f" font-family:Fredoka, Outfit, sans-serif; font-size:13px; font-weight:500;}}"
                f"QPushButton:hover{{background:{c['btn_hover']};}}"
                f"QPushButton:checked{{background:{c['primary_container']};"
                f" color:{c['on_primary_container']};}}"
                f"QListWidget{{background:transparent; border:none; outline:none;}}"
                f"QListWidget#pdfoutline::item{{color:{c['fg']}; border-radius:14px;"
                f" padding:8px 10px; font-size:13px;}}"
                f"QListWidget#pdfoutline::item:hover{{background:{c['btn_hover']};}}"
                f"QListWidget#pdfoutline::item:selected{{background:{c['primary_container']};"
                f" color:{c['on_primary_container']};}}"
                + scroll_css())
        if getattr(self, "view", None) is not None:
            self.view.immersive = self.ql.immersive
            self.view.update()
            self.scroll.setStyleSheet(
                "QScrollArea#qlscroll, QScrollArea#qlscroll > QWidget > QWidget"
                " { background: transparent; border: none; }" + scroll_css())
        for card in (getattr(self, "info_card", None), getattr(self, "keys_card", None),
                     getattr(self, "note_card", None)):
            if card is not None:
                card.setStyleSheet(
                    f"QFrame#pdfcard{{background:{c.get('surface_container_high', c['panel'])};"
                    f" border-radius:24px;}}"
                    f"QLabel{{color:{c['fg']}; background:transparent; font-size:13px;}}"
                    f"QLabel#cardtitle{{font-family:Fredoka, Outfit, sans-serif; font-size:17px;"
                    f" font-weight:600;}}"
                    f"QLabel#tsub{{color:{c['fg_dim']}; font-size:12.5px;}}"
                    f"QLabel#chip{{background:{c.get('surface_container_low', c['panel'])};"
                    f" color:{c['fg']}; border-radius:11px; padding:3px 9px;"
                    f" font-family:Fredoka, Outfit, sans-serif; font-size:11.5px; font-weight:600;}}")

    # ── pages ──
    def goto(self, i: int):
        if not self.src:
            return
        i = max(0, min(len(self.src.sizes) - 1, i))
        self.cur = i
        if self.mode == "single":
            self._layout_pages()
            self.scroll.verticalScrollBar().setValue(0)
            self.scroll.horizontalScrollBar().setValue(0)
        else:
            self.scroll.verticalScrollBar().setValue(
                max(0, self._offsets[i] - self.TOP_INSET))
        self._lbl()
        self._refresh_pool()

    def step_page(self, d: int):
        if not self.src:
            return
        if self.mode == "spread":
            # cover alone, then pairs: 0 -> 1 -> 3 -> 5 …
            if d > 0:
                nxt = 1 if self.cur == 0 else self.cur + 2
            else:
                nxt = 0 if self.cur <= 2 else self.cur - 2
            self.goto(nxt)
        else:
            self.goto(self.cur + d)

    def _goto_typed(self):
        try:
            self.goto(int(self.page_ed.text()) - 1)
        except ValueError:
            pass
        self.page_ed.clearFocus()
        self.ql.setFocus()

    def toggle_full(self):
        if self.presenting:
            self.toggle_present(False)
            return
        on = not self.ql.immersive
        if on:
            self._chrome_was = (self.sbar.isVisible(), self.sidebar.isVisible())
            self._hide_tools()
        self.ql.set_immersive(on)      # overlay shows, then auto-hides, the line
        if not on:
            self.edit_bar.setVisible(self.b_annot.isChecked())
            self.sidebar.setVisible(self._side_tab_shown is not None)
            self.sbar.setVisible(self._chrome_was[0] or self.sbar.isVisible())
        self._restyle()
        self._place_floats()
        if on:
            self.ql.say("Full screen — mouse to the top for controls, F11 or Esc to leave")
        QTimer.singleShot(150, lambda: self.src and self.fitmode
                          and self.set_zoom(self._fit_zoom(), keep_fit=True))

    def _reset_chrome(self):
        """Every panel closed on open (4.2.0) — nothing remembered reopens."""
        self.presenting = False
        self._set_chrome_visible(True)
        self.sbar.setVisible(False)
        self.b_search.setChecked(False)
        self.toggle_annotate(False)
        self.sidebar.setVisible(False)
        self.side_grip.hide()
        self._side_tab_shown = None
        self.sidebar_tab = "pages"
        self.set_sidebar_tab("pages")
        self.b_side.setChecked(False)
        self.b_outline.setChecked(False)
        self.info_card.hide()
        self.keys_card.hide()
        self.note_card.hide()
        self.b_fs.set_icon("fullscreen")
        self._chrome_was = (False, False)
        self._place_floats()

    def _scrolled(self, *_):
        if not self.src or not self._rows or self.mode == "single":
            self.pool_t.start()
            return
        mid = self.scroll.verticalScrollBar().value() + self.scroll.viewport().height() // 2
        idx = self.cur
        for y, h, group in self._rows:
            if y <= mid:
                idx = group[0]
            if y + h >= mid:
                break
        if idx != self.cur:
            self.cur = idx
            self._lbl()
        self.pool_t.start()

    def set_current(self, i: int):
        self.cur = i
        self._lbl()

    def _lbl(self):
        self._sync_thumbs()
        if self.src:
            n = len(self.src.sizes)
            if not self.page_ed.hasFocus():
                self.page_ed.setText(str(self.cur + 1))
            self.page_tot.setText(f"/ {n}")
            self.b_prev.setEnabled(self.cur > 0)
            self.b_next.setEnabled(self.cur < n - 1)
            self.page_lbl.setText(f"{len(self.deleted)} to delete" if self.deleted else "")
            self.page_lbl.setVisible(bool(self.deleted))
            gone = self.cur in self.deleted
            self.b_del.set_icon("refresh" if gone else "delete_forever")
            self.b_del.setAccessibleName("Keep this page" if gone
                                         else "Delete this page when saving")


    # ── text layer / selection ──
    def want_text(self, idx: int):
        if idx in self._words or idx in self._words_want or not self.src:
            return
        self._words_want.add(idx)
        path, gen = self.path, self._gen

        def fetch():
            words = pdftotext_words(path, idx + 1, idx + 1)
            if words.get(idx):
                return idx, words[idx]
            return idx, qtpdf_words(path, idx)
        job = _FnJob(gen, fetch, self._text_sig)
        self._jobs.append(job)
        QThreadPool.globalInstance().start(job)

    def _text_done(self, gen: int, result):
        if gen != self._gen or isinstance(result, Exception):
            return
        idx, words = result
        self._words_want.discard(idx)
        self._words[idx] = words
        if len(self._words) > 40:
            self._words.pop(next(iter(self._words)))

    def word_at(self, idx: int, x: float, y: float):
        words = self._words.get(idx)
        if not words:
            self.want_text(idx)
            return None
        best, best_d = None, 1e18
        for i, (x0, y0, x1, y1, _t) in enumerate(words):
            if x0 - 2 <= x <= x1 + 2 and y0 - 2 <= y <= y1 + 2:
                return i
            d = (max(x0 - x, 0, x - x1) ** 2 + max(y0 - y, 0, y - y1) ** 2)
            if d < best_d:
                best, best_d = i, d
        return best if best_d < 900 else None

    def set_selection(self, page: int, a: int, b: int):
        self._sel = (page, min(a, b), max(a, b))
        self._touch(page)

    def clear_selection(self):
        if self._sel:
            page = self._sel[0]
            self._sel = None
            self._touch(page)

    def selection_rects(self, idx: int) -> list:
        if not self._sel or self._sel[0] != idx:
            return []
        words = self._words.get(idx, [])
        _p, a, b = self._sel
        return [QRectF(w[0], w[1], w[2] - w[0], w[3] - w[1]) for w in words[a:b + 1]]

    def selection_text(self) -> str:
        if not self._sel:
            return ""
        page, a, b = self._sel
        return " ".join(w[4] for w in self._words.get(page, [])[a:b + 1])

    def copy_selection(self) -> bool:
        text = self.selection_text()
        if text:
            QApplication.clipboard().setText(text)
            self.ql.say("Text copied")
            return True
        return False

    # ── find (async) ──
    def toggle_search(self, on=None):
        if on is None:
            on = not self.sbar.isVisible()
        if on and not self._search_ok():
            self.ql.say("Searching needs poppler or Qt's PDF module (sudo pacman -S poppler)")
            on = False
        if on and self.edit_bar.isVisible():
            self.toggle_annotate(False)    # one tool owns the top line (4.2.0)
        self.sbar.setVisible(on)
        self.b_search.setChecked(on)
        if on:
            getattr(self.ql, '_chrome_activity', lambda: None)()
            self._place_floats()
            fade_in(self.sbar)
            self.sedit.setFocus()
            self.sedit.selectAll()
        else:
            self._clear_hits()
            self._place_floats()           # nav pill returns to the line
            self.ql.setFocus()

    def _search_ok(self) -> bool:
        return bool(self.src) and (mm.HAVE_PDFTOTEXT or mm.HAVE_PDF)

    def _clear_hits(self):
        self._search_gen += 1
        self.hits, self.hit_map, self.hit_i = [], {}, -1
        self.scount.setText("")
        self.scount.hide()
        for w in self.pool:
            w.update()

    def _run_search(self):
        text = self.sedit.text().strip()
        if not text or not self._search_ok():
            self._clear_hits()
            return
        self._search_gen += 1
        gen, path = self._search_gen, self.path
        self.scount.setText("…")
        self.scount.show()

        def search():
            words = pdftotext_words(path)
            if words:
                return find_hits(words, text)
            # QtPdf fallback: search model on this worker thread
            if mm._load_pdf():
                d = mm.QPdfDocument(None)
                d.load(path)
                if d.status() == mm.QPdfDocument.Status.Ready:
                    m = mm.QPdfSearchModel(None)
                    m.setDocument(d)
                    m.setSearchString(text)
                    hits = []
                    for pg in range(d.pageCount()):
                        for link in m.resultsOnPage(pg):
                            rects = [QRectF(r) for r in link.rectangles()]
                            if rects:
                                hits.append((pg, rects))
                    return hits
            return []
        job = _FnJob(gen, search, self._search_sig)
        self._jobs.append(job)
        QThreadPool.globalInstance().start(job)

    def _search_done(self, gen: int, result):
        if gen != self._search_gen:
            return
        if isinstance(result, Exception):
            self.scount.setText("search failed")
            return
        self.hits = result
        self.hit_map = {}
        for i, (pg, rects) in enumerate(self.hits):
            self.hit_map.setdefault(pg, []).append((i, rects))
        self.hit_i = 0 if self.hits else -1
        self.scount.setText(f"1 / {len(self.hits)}" if self.hits else "no match")
        self.scount.show()
        if self.hits:
            self._show_hit()
        for w in self.pool:
            w.update()

    def next_hit(self, d: int):
        if not self.hits:
            self._stimer.stop()
            self._run_search()
            return
        self.hit_i = (self.hit_i + d) % len(self.hits)
        self.scount.setText(f"{self.hit_i + 1} / {len(self.hits)}")
        self._show_hit()
        for w in self.pool:
            w.update()

    def _show_hit(self):
        pg, rects = self.hits[self.hit_i]
        if self.mode == "single" and pg != self.cur:
            self.goto(pg)
            return
        bar = self.scroll.verticalScrollBar()
        y = self._offsets[pg] + round(rects[0].y() * self.zoom)
        if not (bar.value() + 30 < y < bar.value() + self.scroll.viewport().height() - 60):
            bar.setValue(max(0, y - self.scroll.viewport().height() // 3))
        self.cur = pg
        self._lbl()
        self._refresh_pool()

    # ── keys ──
    def shortcut(self, sid: str) -> bool:
        if sid == "undo":
            self.undo()
        elif sid == "search":
            self.toggle_search(True)
        elif sid == "groups":
            self.page_ed.setFocus()
            self.page_ed.selectAll()
        elif sid == "view_icons":
            self.set_zoom(1.0)
        elif sid == "view_details":
            self.fit("page")
        elif sid == "copy":
            return self.copy_selection()
        else:
            return False
        return True

    def nav_key(self, e) -> bool:
        k, m = e.key(), e.modifiers()
        ctrl, shift = bool(m & Qt.KeyboardModifier.ControlModifier), bool(m & Qt.KeyboardModifier.ShiftModifier)
        if ctrl and k == Qt.Key.Key_F:
            self.toggle_search(True)
        elif ctrl and k == Qt.Key.Key_G:
            self.page_ed.setFocus()
            self.page_ed.selectAll()
        elif ctrl and k == Qt.Key.Key_Z:
            self.redo() if shift else self.undo()
        elif ctrl and k == Qt.Key.Key_Y:
            self.redo()
        elif ctrl and k == Qt.Key.Key_C:
            return self.copy_selection()
        elif ctrl and k == Qt.Key.Key_A:
            words = self._words.get(self.cur)
            if words:
                self.set_selection(self.cur, 0, len(words) - 1)
            else:
                self.want_text(self.cur)
        elif k == Qt.Key.Key_F11:
            self.toggle_full()
        elif k == Qt.Key.Key_F3:
            self.next_hit(-1 if shift else 1)
        elif m & ~Qt.KeyboardModifier.ShiftModifier:
            return False
        elif k == Qt.Key.Key_PageDown or k == Qt.Key.Key_Right:
            self.step_page(1)
        elif k == Qt.Key.Key_PageUp or k == Qt.Key.Key_Left:
            self.step_page(-1)
        elif k == Qt.Key.Key_Space:
            self.step_page(-1 if shift else 1)
        elif k == Qt.Key.Key_Home:
            self.goto(0)
        elif k == Qt.Key.Key_End:
            self.goto(len(self.src.sizes) - 1 if self.src else 0)
        elif k in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            if self.mode == "single" or self.presenting:
                self.step_page(1 if k == Qt.Key.Key_Down else -1)
            else:
                bar = self.scroll.verticalScrollBar()
                bar.setValue(bar.value() + (80 if k == Qt.Key.Key_Down else -80))
        elif k == Qt.Key.Key_F:
            self.toggle_full()
        elif k == Qt.Key.Key_P:
            self.toggle_present()
        elif k == Qt.Key.Key_R:
            self.rotate_view(-90 if shift else 90)
        elif k == Qt.Key.Key_N:
            self.toggle_night()
        elif k == Qt.Key.Key_T:
            self.toggle_sidebar(tab="pages")
        elif k == Qt.Key.Key_I:
            self.toggle_info()
        elif k == Qt.Key.Key_Question:
            self.toggle_keys()
        elif k in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.set_zoom(self.zoom * 1.2)
        elif k == Qt.Key.Key_Minus:
            self.set_zoom(self.zoom / 1.2)
        elif k == Qt.Key.Key_0:
            self.fit("width")
        elif k == Qt.Key.Key_1:
            self.set_zoom(1.0)
        elif k == Qt.Key.Key_2:
            self.fit("page")
        else:
            return False
        return True

    def eventFilter(self, obj, e):
        if (obj is self.scroll.viewport() and e.type() == QEvent.Type.Wheel
                and e.modifiers() & Qt.KeyboardModifier.ControlModifier):
            steps = e.angleDelta().y() / 120
            if steps and self.src:
                self.set_zoom(self.zoom * (1.12 ** steps))
            return True
        return super().eventFilter(obj, e)

    def zoom_key(self, k) -> bool:
        if k in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.set_zoom(self.zoom * 1.2)
        elif k == Qt.Key.Key_Minus:
            self.set_zoom(self.zoom / 1.2)
        elif k == Qt.Key.Key_0:
            self.fit("width")
        elif k == Qt.Key.Key_1:
            self.set_zoom(1.0)
        elif k == Qt.Key.Key_2:
            self.fit("page")
        else:
            return False
        return True

    # ── annotation tools ──
    def set_tool(self, key: str):
        self.tool = key
        for k, b in self.tool_btns.items():
            b.setChecked(k == key)
        if key == "hl" and self.color == self.COLORS[0]:
            self.set_color(self.COLORS[4], to_pen=False)   # highlight defaults to yellow
        if key == "note" and self.color == self.COLORS[0]:
            self.set_color(self.COLORS[4], to_pen=False)   # sticky notes too

    def set_color(self, c: str, to_pen: bool = True):
        """Picking a colour means drawing with it (4.2.0): auto-switch to
        the pen, unless this is a tool's own default-colour adjustment."""
        self.color = c
        for s in self.swatches:
            s.setChecked(s.color == c)
        if to_pen and self.tool != "pen":
            self.set_tool("pen")

    def add_annot(self, idx: int, a: dict):
        self.annots.setdefault(idx, []).append(a)
        self.hist.append((idx, a))
        self.redo_stack.clear()
        self._touch(idx)

    def undo(self):
        while self.hist:
            idx, a = self.hist.pop()
            if a in self.annots.get(idx, []):
                self.annots[idx].remove(a)
                self.redo_stack.append((idx, a))
                self._touch(idx)
                return

    def redo(self):
        while self.redo_stack:
            idx, a = self.redo_stack.pop()
            if a not in self.annots.get(idx, []):
                self.annots.setdefault(idx, []).append(a)
                self.hist.append((idx, a))
                self._touch(idx)
                return

    def erase_at(self, idx: int, x: float, y: float):
        for a in reversed(self.annots.get(idx, [])):
            hit = False
            if a["t"] == "text":
                hit = a["x"] - 2 <= x <= a["x"] + len(a["v"]) * a["s"] * 0.6 + 2 and a["y"] - 2 <= y <= a["y"] + a["s"] * 1.5
            elif a["t"] in ("hl", "ul"):
                rx, ry, rw, rh = a["r"]
                hit = rx <= x <= rx + rw and ry - 3 <= y <= ry + rh + 3
            elif a["t"] == "note":
                hit = (a["x"] - x) ** 2 + (a["y"] - y) ** 2 < 144
            else:
                hit = any((px - x) ** 2 + (py - y) ** 2 < 49 for px, py in a["pts"])
            if hit:
                self.annots[idx].remove(a)
                self._touch(idx)
                return

    def toggle_delete(self):
        if not self.src:
            return
        if self.cur in self.deleted:
            self.deleted.discard(self.cur)
        else:
            if len(self.deleted) + 1 >= len(self.src.sizes):
                self.ql.say("A PDF needs at least one page")
                return
            self.deleted.add(self.cur)
        self._touch(self.cur)
        self._lbl()

    def escape(self) -> bool:
        if any(w.cancel_editor() for w in self.pool):
            return True
        for card in (self.keys_card, self.info_card, self.note_card):
            if card.isVisible():
                card.hide()
                return True
        if self._sel:
            self.clear_selection()
            return True
        if self.sbar.isVisible():
            self.toggle_search(False)
            return True
        if self.presenting:
            self.toggle_present(False)
            return True
        if self.ql.immersive:
            self.toggle_full()
            return True
        if self.edit_bar.isVisible():
            self.toggle_annotate(False)
            return True
        return False

    # ── saving: annotations are drawn as vector graphics and laid over the pages with qpdf ──
    def dirty(self) -> bool:
        return bool(self.deleted) or any(self.annots.values())

    def _overlay(self, out: str) -> bool:
        last = max((i for i, a in self.annots.items() if a), default=-1)
        if last < 0:
            return False
        w = QPdfWriter(out)
        w.setResolution(72)
        w.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Point)
        p = None
        for i in range(last + 1):
            wp, hp = self.src.sizes[i]
            w.setPageSize(QPageSize(QSizeF(wp, hp), QPageSize.Unit.Point))
            if p is None:
                p = QPainter(w)
            else:
                w.newPage()
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            for a in self.annots.get(i, []):
                draw_pdf_annot(p, a, 1.0)
        p.end()
        return True

    def save(self, copy: bool = False) -> bool:
        if not self.dirty():
            self.ql.say("Nothing changed")
            return True
        qpdf = shutil.which("qpdf")
        if not qpdf:
            self.ql.say("Saving a PDF needs qpdf:  sudo pacman -S qpdf")
            return False
        p = Path(os.path.realpath(self.path))            # saving through a symlink keeps the link
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            with tempfile.TemporaryDirectory(prefix="dasma-") as td:
                cur = self.path
                ov = os.path.join(td, "overlay.pdf")
                if self._overlay(ov):
                    mid = os.path.join(td, "mid.pdf")
                    r = subprocess.run([qpdf, cur, "--overlay", ov, "--", mid], capture_output=True, text=True)
                    if r.returncode not in (0, 3):
                        raise RuntimeError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "qpdf failed")
                    cur = mid
                if self.deleted and len(self.deleted) >= len(self.src.sizes):
                    raise RuntimeError("a PDF needs at least one page")
                if self.deleted:
                    keep = ",".join(str(i + 1) for i in range(len(self.src.sizes)) if i not in self.deleted)
                    fin = os.path.join(td, "fin.pdf")
                    r = subprocess.run([qpdf, cur, "--pages", ".", keep, "--", fin], capture_output=True, text=True)
                    if r.returncode not in (0, 3):
                        raise RuntimeError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "qpdf failed")
                    cur = fin
                if copy:
                    dest = unique_dest(p.parent, f"{p.stem}_edited.pdf")
                    shutil.copyfile(cur, dest)
                else:
                    dest = p
                    tmp = str(p.parent / f".{p.name}.dasma-tmp")
                    shutil.copyfile(cur, tmp)
                    replace_file(tmp, str(p))
        except Exception as e:  # noqa: BLE001
            QApplication.restoreOverrideCursor()
            self.ql.say(f"Save failed: {e}")
            return False
        QApplication.restoreOverrideCursor()
        self.ql.say(f"Saved {dest.name}")
        if not copy:
            self.load(self.path)               # show the saved file
        return True
