"""Shared pieces of Quick Look + the shared image decode engine.

Contains: QlPage (base class every page inherits), QL_AUDIO / QL_VIDEO / QL_TEXT_MIMES (what counts as
media / text), read_image() / probe_image() (scaled decode at the size actually shown, EXIF orientation,
sRGB conversion, ffmpeg-pipe fallback — never a temp file, never full-res for a preview), the byte-capped
preview image cache, fast_img(), replace_file(), ImgLoadJob (cancellable).
Send this file for: which file types open in which Quick Look page, the page base class, image decoding.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
from collections import OrderedDict
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QPoint, QPointF, QRectF, QRunnable, Qt, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QColorSpace, QImage, QImageReader, QPainter, QPen
from PyQt6.QtWidgets import QAbstractButton, QFrame, QWidget

from dasma.style.icons import mat
from dasma.style.theme import col, theme

if TYPE_CHECKING:  # only for readers / IDEs — never runs, so it cannot create import cycles
    from dasma.quicklook.overlay import QuickLook


QL_AUDIO = {".mp3", ".flac", ".wav", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".wma", ".aiff", ".ape"}
QL_VIDEO = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv", ".wmv", ".m4v", ".mpg", ".mpeg", ".3gp", ".ogv"}
QL_TEXT_MIMES = ("application/json", "application/xml", "application/x-shellscript", "application/javascript",
                 "application/x-yaml", "application/toml", "application/x-desktop", "application/sql")


def replace_file(tmp: str, dest: str):
    """Atomically put `tmp` in place of `dest`, keeping the permissions of the old file."""
    try:
        shutil.copymode(dest, tmp)
    except OSError:
        pass
    os.replace(tmp, dest)


# ── image engine ─────────────────────────────────────────────────────────────
# Rules: decode at (or near) the size that will be shown — a 6000×4000 photo
# previewed at 1600 px must not allocate the 96 MB full frame; EXIF orientation
# is applied by the reader; embedded colour profiles are converted to sRGB so
# Display-P3 / AdobeRGB photos do not look washed out next to sRGB ones; the
# ffmpeg fallback streams through a pipe already scaled, with a hard timeout
# and cancellation, instead of writing a full-res PNG to a temp dir.

def probe_image(path: str) -> tuple[int, int, str]:
    """(width, height, format) after EXIF orientation, without decoding pixels.
    (0, 0, '') when Qt cannot read the header (caller may still try ffmpeg)."""
    rd = QImageReader(path)
    rd.setAutoTransform(True)
    sz = rd.size()
    if not sz.isValid():
        return 0, 0, ""
    w, h = sz.width(), sz.height()
    tr = rd.transformation()
    # QImageIOHandler.Transformation: rotate-90/270 (with or without flips) swap the axes
    if tr.value & 0x4:                       # TransformationRotate90 bit family
        w, h = h, w
    return w, h, bytes(rd.format()).decode("ascii", "ignore")


def _to_srgb(img: QImage) -> QImage:
    try:
        cs = img.colorSpace()
        if cs.isValid() and cs != QColorSpace(QColorSpace.NamedColorSpace.SRgb):
            img.convertToColorSpace(QColorSpace(QColorSpace.NamedColorSpace.SRgb))
    except Exception:  # noqa: BLE001 - colour management must never break a preview
        pass
    return img


def _ffmpeg_image(path: str, max_side: int, cancel=None) -> QImage:
    """One frame/picture out of ffmpeg, scaled in the filter graph, PNG via pipe."""
    if not shutil.which("ffmpeg"):
        return QImage()
    vf = []
    if max_side:
        vf = ["-vf", f"scale='min({max_side},iw)':'min({max_side},ih)':force_original_aspect_ratio=decrease"]
    try:
        proc = subprocess.Popen(
            ["ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-i", path,
             "-frames:v", "1", "-an", "-sn"] + vf + ["-f", "image2pipe", "-vcodec", "png", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return QImage()
    try:
        out, _ = proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return QImage()
    if cancel is not None and cancel():
        return QImage()
    img = QImage.fromData(out) if out else QImage()
    return img


def read_image(path: str, max_side: int = 0, cancel=None) -> QImage:
    """Decode `path`, longest side ≤ max_side when given (0 = full resolution,
    only for editing/saving).  Safe to call from a worker thread."""
    rd = QImageReader(path)
    rd.setAutoTransform(True)                       # EXIF orientation
    if max_side:
        # (QImageReader's allocation limit is process-global, so it is left at
        # Qt's default — a corrupt header still cannot force unbounded RAM.)
        sz = rd.size()
        if sz.isValid() and max(sz.width(), sz.height()) > max_side:
            rd.setScaledSize(sz.scaled(max_side, max_side, Qt.AspectRatioMode.KeepAspectRatio))
    img = rd.read()
    if cancel is not None and cancel():
        return QImage()
    if img.isNull():                                # avif / heic / odd formats Qt lacks
        img = _ffmpeg_image(path, max_side, cancel)
    if not img.isNull() and max_side and max(img.width(), img.height()) > max_side:
        # some decoders ignore setScaledSize: shrink once, here, off the UI thread
        img = img.scaled(max_side, max_side, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    if not img.isNull():
        img = _to_srgb(img)
    return img


def decode_fit(path: str, box_w: int, box_h: int, cancel=None) -> QImage:
    """Decode to fit a box_w×box_h device-pixel box (preview panel / hero)."""
    return read_image(path, max(64, max(box_w, box_h)), cancel)


# Byte-capped LRU of decoded previews, shared by Quick Look and the preview
# panel: stepping back to a picture (or re-selecting it) is instant, and the
# cap means a folder of 100 MP photos cannot grow RAM without bound.
_IMG_CACHE: "OrderedDict[tuple, QImage]" = OrderedDict()
_IMG_CACHE_BYTES = 0
_IMG_CACHE_CAP = 96 * 1024 * 1024
_IMG_CACHE_LOCK = threading.Lock()


def _cache_key(path: str, max_side: int):
    try:
        st = os.stat(path)
        return (path, st.st_mtime_ns, st.st_size, max_side)
    except OSError:
        return None


def cached_image(path: str, max_side: int) -> QImage | None:
    key = _cache_key(path, max_side)
    if key is None:
        return None
    with _IMG_CACHE_LOCK:
        img = _IMG_CACHE.get(key)
        if img is not None:
            _IMG_CACHE.move_to_end(key)
        return img


def cache_image(path: str, max_side: int, img: QImage) -> None:
    global _IMG_CACHE_BYTES
    if img is None or img.isNull():
        return
    key = _cache_key(path, max_side)
    if key is None:
        return
    nb = img.sizeInBytes()
    if nb > _IMG_CACHE_CAP // 2:
        return
    with _IMG_CACHE_LOCK:
        old = _IMG_CACHE.pop(key, None)
        if old is not None:
            _IMG_CACHE_BYTES -= old.sizeInBytes()
        _IMG_CACHE[key] = img
        _IMG_CACHE_BYTES += nb
        while _IMG_CACHE_BYTES > _IMG_CACHE_CAP and len(_IMG_CACHE) > 1:
            _, evicted = _IMG_CACHE.popitem(last=False)
            _IMG_CACHE_BYTES -= evicted.sizeInBytes()


class _ImgSig(QObject):
    done = pyqtSignal(str, int, QImage)


class ImgLoadJob(QRunnable):
    """Decode one picture off the UI thread.  Cancellable: cancel() before or
    during the decode drops the result (the generation check on the receiving
    side remains as the second line of defence)."""

    def __init__(self, path: str, gen: int, sig: _ImgSig, max_side: int = 0, use_cache: bool = True):
        super().__init__()
        self.path, self.gen, self.sig = path, gen, sig
        self.max_side, self.use_cache = max_side, use_cache
        self._cancelled = threading.Event()

    def cancel(self):
        self._cancelled.set()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def run(self):
        if self.cancelled:
            return
        try:
            img = cached_image(self.path, self.max_side) if self.use_cache else None
            if img is None:
                img = read_image(self.path, self.max_side, cancel=lambda: self.cancelled)
                if not img.isNull():
                    img = fast_img(img)              # converted here, off the UI thread
                    if self.use_cache:
                        cache_image(self.path, self.max_side, img)
        except Exception:  # noqa: BLE001
            img = QImage()
        if not self.cancelled:
            try:
                self.sig.done.emit(self.path, self.gen, img)
            except RuntimeError:
                pass


class QlPage(QWidget):
    """Base of every Quick Look page."""

    def __init__(self, ql: "QuickLook"):
        super().__init__()
        self.ql = ql

    def load(self, path: str) -> bool:
        return False

    def unload(self):
        pass

    def dirty(self) -> bool:
        return False

    def save(self, copy: bool = False) -> bool:
        return True

    auto_hide_chrome = False      # visual pages: chrome floats away when idle (3.9.0)

    def chrome_bars(self) -> list:
        """Top-line pills the overlay auto-hides: windowed on visual
        pages, in fullscreen on every page (4.7.0)."""
        return []

    def chrome_pinned(self) -> bool:
        """True while editing/searching/a card is open: chrome stays."""
        return False

    def fs_sync(self, on: bool):
        """Fullscreen entered/left (or stepped to while fullscreen):
        sync icons/margins.  The overlay owns top-line visibility."""
        pass

    def escape(self) -> bool:
        """Return True when Esc was used up by a temporary mode (crop, inline editor …)."""
        return False

    def shortcut(self, sid: str) -> bool:
        """A window shortcut (id from shortcuts.py) pressed while Quick Look is open; return True when this page used it."""
        return False


# One control line (4.2.0): every viewer's top pills share this exact
# geometry — same y, same height, same vertical centre, symmetrical
# insets.  Frameless (4.3.0): the page fills the overlay edge-to-edge,
# so page pills and the overlay's prev/next/close dock both sit at
# QL_LINE_Y / QL_LINE_INSET in the same coordinates.
QL_LINE_Y = 10
QL_LINE_H = 42
QL_LINE_INSET = 14
QL_LINE_GAP = 8


def anchor_below(card: QWidget, anchor: QWidget, host: QWidget, gap: int = QL_LINE_GAP,
                 align: str = "left") -> None:
    """Place `card` cleanly directly below its invoking `anchor` button.

    The card's edge aligns with the anchor's edge (left by default, or
    right/center), `gap` px under it; it flips/clamps only when it would
    leave the host.  Coordinates are host-local; anchor may be nested
    inside pills, so its position is mapped through the host."""
    card.adjustSize()
    top_left = anchor.mapTo(host, QPoint(0, 0))
    if align == "right":
        x = top_left.x() + anchor.width() - card.width()
    elif align == "center":
        x = top_left.x() + (anchor.width() - card.width()) // 2
    else:
        x = top_left.x()
    y = top_left.y() + anchor.height() + gap
    x = max(8, min(x, max(8, host.width() - card.width() - 8)))
    if y + card.height() > host.height() - 8:      # flip above only at the edge
        y = max(8, top_left.y() - gap - card.height())
    card.move(x, y)


# ── shared viewer chrome (3.8.0): floating pills, round everything ──────────
# One design language for every Quick Look page: no full-width slabs, no
# always-on chip backgrounds, no square corners anywhere (scrollbars too).
# Floating pill bars (radius 28, surface_container_high) hold 40px circle
# buttons — transparent at rest, a state-layer wash on hover, a
# primary_container fill when checked, a soft squish on press.  Groups are
# separated by spacing, never by divider lines.  Labels/numbers are Fredoka,
# body text thin Outfit.  Colours come from theme roles only.

class RoundBtn(QAbstractButton):
    """34 × 34 circle icon button for viewer pills (see the note above)."""

    def __init__(self, icon: str, tip: str = "", primary: bool = False, checkable: bool = False):
        super().__init__()
        self.icon, self.primary, self.isz = icon, primary, 18
        self.setCheckable(checkable)
        if tip:
            self.setAccessibleName(tip)          # no tooltips app-wide
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(34, 34)
        self._h = 0.0                            # hover wash 0..1
        self._p = 0.0                            # press squish 0..1
        self._ah = QVariantAnimation(self, duration=150)
        self._ah.valueChanged.connect(lambda v: self._set("_h", v))
        self._ap = QVariantAnimation(self, duration=110)
        self._ap.valueChanged.connect(lambda v: self._set("_p", v))
        theme.changed.connect(self.update)

    def _set(self, name, v):
        setattr(self, name, float(v))
        self.update()

    def _go(self, anim, target, cur):
        anim.stop()
        anim.setStartValue(cur)
        anim.setEndValue(target)
        anim.start()

    def set_icon(self, name: str):
        self.icon = name
        self.update()

    def enterEvent(self, e):
        self._go(self._ah, 1.0, self._h)

    def leaveEvent(self, e):
        self._go(self._ah, 0.0, self._h)

    def mousePressEvent(self, e):
        self._go(self._ap, 1.0, self._p)
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._go(self._ap, 0.0, self._p)
        super().mouseReleaseEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.35)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        inset = 2.5 * self._p                    # squish: the circle breathes in
        r = r.adjusted(inset, inset, -inset, -inset)
        if self.primary:
            bg, fg = col("accent"), col("on_accent")
        elif self.isChecked():
            bg, fg = col("primary_container"), col("on_primary_container")
        else:
            bg, fg = None, col("fg")
            if self._h > 0:                      # state-layer wash, fades in/out
                bg = col("surface_container_highest")
                bg.setAlpha(round(255 * self._h))
        if bg is not None:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawEllipse(r)
        isz = max(8, round(self.isz * (1 - 0.08 * self._p)))
        p.drawPixmap(QPointF((self.width() - isz) / 2, (self.height() - isz) / 2),
                     mat(self.icon, fg, isz))


def compact_btn(icon: str, tip: str = "", fn=None, primary: bool = False, checkable: bool = False):
    """Viewer pill icon button: a 34px circle (RoundBtn).  `tip` is kept
    only as an accessible name — no tooltips are shown app-wide."""
    b = RoundBtn(icon, tip, primary, checkable)
    if fn is not None:
        b.clicked.connect(lambda _=False: fn())
    return b


def vsep() -> QFrame:
    """Group separator inside a pill: breathing room, not a line (3.8.0)."""
    f = QFrame()
    f.setFixedSize(10, 10)
    f.setStyleSheet("background:transparent; border:none;")
    return f


def bar_css() -> str:
    """Style of a floating viewer pill (`QFrame#pdfbar`): radius 28,
    surface_container_high, with pill fields, pill text buttons, round
    sliders and Fredoka numbers inside it.  Apply to the pill frame; the
    descendant rules style everything it holds."""
    c = theme.c
    bg = c.get("surface_container_high", c["btn_hover"])
    fg = c["fg"]
    return (
        f"QFrame#pdfbar{{background:{bg}; border-radius:20px;}}"
        f"QLineEdit{{background:{c.get('surface_container_low', c['panel'])}; color:{fg};"
        f" border:2px solid transparent; border-radius:17px; padding:0 10px;"
        f" font-family:Fredoka, Outfit, sans-serif; font-size:13px; font-weight:500;"
        f" selection-background-color:{c['primary_container']};"
        f" selection-color:{c['on_primary_container']};}}"
        f"QLineEdit:focus{{border:2px solid {c['accent']};}}"
        f"QPushButton{{background:transparent; color:{fg}; border:none; border-radius:17px;"
        f" padding:0 10px; font-family:Fredoka, Outfit, sans-serif; font-size:13px; font-weight:500;}}"
        f"QPushButton:hover{{background:{c['btn_hover']};}}"
        f"QPushButton:pressed{{background:{c['primary_container']}; color:{c['on_primary_container']};}}"
        f"QPushButton:checked{{background:{c['primary_container']}; color:{c['on_primary_container']};}}"
        f"QPushButton:disabled{{color:{c['fg_dim']};}}"
        f"QLabel{{color:{fg}; background:transparent;}}"
        f"QLabel#tsub{{color:{c['fg_dim']}; font-size:12.5px;}}"
        f"QLabel#chip{{background:{c['primary_container']}; color:{c['on_primary_container']};"
        f" border-radius:11px; padding:3px 10px;"
        f" font-family:Fredoka, Outfit, sans-serif; font-size:12px; font-weight:600;}}"
        + slider_css())


def slider_css() -> str:
    """Round M3 slider: pill track, round thumb with a container halo."""
    c = theme.c
    return (
        f"QSlider::groove:horizontal{{height:6px; border-radius:3px;"
        f" background:{c.get('surface_container_highest', c['btn_hover'])};}}"
        f"QSlider::sub-page:horizontal{{height:6px; border-radius:3px; background:{c['accent']};}}"
        f"QSlider::handle:horizontal{{width:16px; height:16px; margin:-5px 0; border-radius:8px;"
        f" background:{c['accent']}; border:3px solid {c.get('surface_container_high', c['panel'])};}}"
        f"QSlider::handle:horizontal:hover{{background:{c['on_primary_container']};}}")


def scroll_css() -> str:
    """Round, quiet scrollbars for viewer stages: thin pill handles on a
    transparent track, no arrows, no square corners."""
    c = theme.c
    handle = c.get("surface_container_highest", c["btn_hover"])
    return (
        "QScrollBar:vertical{background:transparent; width:12px; margin:14px 2px 14px 0; border:none;}"
        "QScrollBar:horizontal{background:transparent; height:12px; margin:0 14px 2px 14px; border:none;}"
        f"QScrollBar::handle:vertical{{background:{handle}; border-radius:5px; min-height:44px;}}"
        f"QScrollBar::handle:horizontal{{background:{handle}; border-radius:5px; min-width:44px;}}"
        f"QScrollBar::handle:hover{{background:{c['primary_container']};}}"
        "QScrollBar::add-line, QScrollBar::sub-line{width:0; height:0; background:transparent; border:none;}"
        "QScrollBar::add-page, QScrollBar::sub-page{background:transparent;}")


# ── images ──────────────────────────────────────────────────────────────────
def fast_img(img: QImage) -> QImage:
    """A format Qt can paint without converting on every repaint."""
    F = QImage.Format
    if img.format() in (F.Format_RGB32, F.Format_ARGB32_Premultiplied):
        return img
    return img.convertToFormat(F.Format_ARGB32_Premultiplied if img.hasAlphaChannel() else F.Format_RGB32)


class Swatch(QAbstractButton):
    """A round colour chip of the annotation tools (PDF and image pages):
    a filled circle, a quiet outline at rest, an accent ring with a gap
    when chosen."""
    COLORS = ["#111111", "#d32f2f", "#1976d2", "#2e7d32", "#f9d71c", "#ffffff"]

    def __init__(self, color: str):
        super().__init__()
        self.color = color
        self.setCheckable(True)
        self.setFixedSize(26, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        theme.changed.connect(self.update)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.isChecked():
            p.setPen(QPen(col("accent"), 2.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(1.5, 1.5, 23, 23))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self.color))
            p.drawEllipse(QRectF(5, 5, 16, 16))
        else:
            ring = col("fg_dim")
            ring.setAlpha(140)
            p.setPen(QPen(ring, 1))
            p.setBrush(QColor(self.color))
            p.drawEllipse(QRectF(3, 3, 20, 20))
