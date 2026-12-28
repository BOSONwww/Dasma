"""Quick Look: images — view, adjust, crop, annotate, export, slideshow.

Contains: ImagePage, ImageCanvas (zoom / pan / annotate), CropView,
draw_annot(), read_exif(), adjust_image(), MipJob (half-size copies so a
huge picture stays smooth when zoomed out).
Engine (3.0.0): opening a picture never blocks the UI and never decodes more
than the screen can show — a preview is decoded async at canvas size × HiDPI
(scaled QImageReader decode, EXIF orientation, sRGB conversion, shared
byte-capped cache), and the full-resolution frame is only decoded lazily when
the user zooms past the preview or starts editing.  Stale decodes are
cancelled when stepping to another file.
Look (3.8.0): no full-width slab bars.  Floating pill toolbars (radius 28,
surface_container_high) with 40 px circular buttons, frameless picture
edge-to-edge in its natural square shape (4.3.0: no stage, no rounded clip),
floating rounded-24 cards for adjust / details / export / shortcuts hanging
directly below their invoking button, and one top control line
(y=QL_LINE_Y, height QL_LINE_H): left pill · zoom pill · right pill ·
prev/next/close, with the edit/crop tools taking that same line (left and
zoom step aside, secondary buttons shed into the More menu when narrow,
colours/width/undo attach under the line only when one line is impossible).
Theme roles only.
Send this file for: the image viewer / editor.
"""
from __future__ import annotations

import html
import json
import math
import os
import shutil
import subprocess
from pathlib import Path

from PyQt6.QtCore import (
    QObject, QPointF, QRect, QRectF, QRunnable, QSize, QStandardPaths, QThreadPool, QTimer, Qt,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QFont, QFontMetrics, QImage, QImageWriter, QPainter, QPainterPath, QPen, QPixmap,
    QTransform,
)
from PyQt6.QtWidgets import (
    QAbstractButton, QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QStackedWidget, QVBoxLayout, QWidget,
)

from dasma.core.fileops import unique_dest
from dasma.core.formatting import human_size
from dasma.quicklook.common import (
    QL_LINE_GAP, QL_LINE_H, QL_LINE_INSET, QL_LINE_Y, ImgLoadJob, QlPage, _ImgSig, anchor_below,
    cache_image, cached_image, fast_img, probe_image, read_image, replace_file,
)
from dasma.style import expressive as ex
from dasma.style.icons import mat
from dasma.style.theme import body_font, display_font, theme, ui_font
from dasma.ui.context_menu import ExpressiveMenu

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".avif",
              ".heic", ".heif", ".svg", ".ico", ".ppm", ".pgm", ".pbm", ".xbm", ".xpm", ".jxl"}


def _c(role: str) -> QColor:
    """A solid theme-role colour (floating chrome must stay readable over a picture)."""
    return QColor(theme.c.get(role, theme.c.get("fg", "#000000")))


# ── local expressive controls (common.py is shared; these stay here) ─────────
class _RoundBtn(QAbstractButton):
    """40 px circular icon button (or labelled pill): transparent at rest,
    state-layer hover, checked = primary_container, primary = accent fill.
    No tooltip — the label is an accessible name only."""

    def __init__(self, icon: str = "", label: str = "", name: str = "", fn=None,
                 primary: bool = False, checkable: bool = False, glyph: str = ""):
        super().__init__()
        self.icon, self.glyph, self.primary = icon, glyph, primary
        self._label, self._hov, self._press = label, False, False
        self.setCheckable(checkable)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if name or label:
            self.setAccessibleName(name or label)
        self._resize()
        if fn is not None:
            self.clicked.connect(lambda _=False: fn())
        theme.changed.connect(self.update)

    def _resize(self):
        if self._label:
            w = 58 + QFontMetrics(display_font(13, 600)).horizontalAdvance(self._label)
            self.setFixedSize(max(68, w), 34)
        else:
            self.setFixedSize(34, 34)

    def set_label(self, label: str):
        self._label = label
        self._resize()
        self.update()

    def set_icon(self, name: str):
        self.icon = name
        self.update()

    def enterEvent(self, e):
        self._hov = True
        self.update()

    def leaveEvent(self, e):
        self._hov = self._press = False
        self.update()

    def mousePressEvent(self, e):
        self._press = True
        self.update()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._press = False
        self.update()
        super().mouseReleaseEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.35)
        if self.primary:
            bg, fg = _c("primary"), _c("on_primary")
        elif self.isChecked():
            bg, fg = _c("primary_container"), _c("on_primary_container")
        elif self._press:
            bg, fg = _c("surface_container_highest"), _c("on_surface")
        elif self._hov:
            bg = _c("surface_container_highest")
            bg.setAlpha(170)
            fg = _c("on_surface")
        else:
            bg, fg = QColor(0, 0, 0, 0), _c("on_surface_variant")
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self._press and self.isEnabled():
            r = r.adjusted(1.5, 1.5, -1.5, -1.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        isz = 19
        if self._label:
            ix = 16
            self._glyph(p, QRectF(ix, (self.height() - isz) / 2, isz, isz), fg)
            p.setPen(fg)
            p.setFont(display_font(13, 600))
            p.drawText(QRectF(ix + isz + 6, 0, self.width() - ix - isz - 12, self.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._label)
        else:
            self._glyph(p, QRectF((self.width() - isz) / 2, (self.height() - isz) / 2, isz, isz), fg)

    def _glyph(self, p: QPainter, r: QRectF, fg: QColor):
        if self.glyph in ("rect", "ellipse", "arrow"):
            pen = QPen(fg, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            inner = r.adjusted(2, 3, -2, -3)
            if self.glyph == "rect":
                p.drawRoundedRect(inner, 3, 3)
            elif self.glyph == "ellipse":
                p.drawEllipse(inner)
            else:
                a = QPointF(r.left() + 4, r.bottom() - 4)
                b = QPointF(r.right() - 4, r.top() + 4)
                p.drawLine(a, b)
                p.drawLine(b, QPointF(b.x() - 7, b.y() + 0.5))
                p.drawLine(b, QPointF(b.x() - 0.5, b.y() + 7))
        elif self.icon:
            p.drawPixmap(r.topLeft(), mat(self.icon, fg, int(r.width())))


class _Chip(QAbstractButton):
    """Pill chip: Fredoka label, tonal rest, primary_container when checked."""

    def __init__(self, text: str, fn=None, checkable: bool = True, primary: bool = False, h: int = 34):
        super().__init__()
        self._text, self.primary, self._hov = text, primary, False
        self.setCheckable(checkable)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName(text)
        self._h = h
        self._resize()
        if fn is not None:
            self.clicked.connect(lambda _=False: fn())
        theme.changed.connect(self.update)

    def _resize(self):
        w = QFontMetrics(display_font(12, 600)).horizontalAdvance(self._text) + 26
        self.setFixedSize(max(44, w), self._h)

    def set_text(self, text: str):
        self._text = text
        self._resize()
        self.update()

    def text(self) -> str:
        return self._text

    def enterEvent(self, e):
        self._hov = True
        self.update()

    def leaveEvent(self, e):
        self._hov = False
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.35)
        if self.primary:
            bg, fg = _c("primary"), _c("on_primary")
        elif self.isChecked():
            bg, fg = _c("primary_container"), _c("on_primary_container")
        elif self._hov:
            bg, fg = _c("secondary_container"), _c("on_secondary_container")
        else:
            bg, fg = _c("surface_container_highest"), _c("on_surface_variant")
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.setPen(fg)
        p.setFont(display_font(12, 600))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, self._text)


class _Pill(QFrame):
    """Floating pill toolbar: radius 28, surface_container_high, no border/shadow."""

    def __init__(self, role: str = "surface_container_high", radius: int = 28):
        super().__init__()
        self.role, self.radius = role, radius
        theme.changed.connect(self.update)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_c(self.role))
        r = QRectF(self.rect())
        rad = min(self.radius, r.height() / 2)
        p.drawRoundedRect(r, rad, rad)


class _Card(_Pill):
    """Floating card: radius 24."""

    def __init__(self):
        super().__init__("surface_container_high", 24)


class _Slider(QWidget):
    """Round M3 slider: thick tonal track, filled active part, narrow handle
    pill, centre tick when the range straddles zero.  Drag / click / wheel /
    arrows; `moved` fires live."""
    moved = pyqtSignal(int)
    released = pyqtSignal(int)

    def __init__(self, lo: int, hi: int, value: int = 0, width: int = 220):
        super().__init__()
        self.lo, self.hi = lo, hi
        self._value = max(lo, min(hi, value))
        self.setFixedSize(width, 34)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.changed.connect(self.update)

    def value(self) -> int:
        return self._value

    def set_value(self, v: int, emit: bool = False):
        v = max(self.lo, min(self.hi, int(v)))
        if v != self._value:
            self._value = v
            self.update()
            if emit:
                self.moved.emit(v)

    def _frac(self) -> float:
        return (self._value - self.lo) / max(1, self.hi - self.lo)

    def _from_x(self, x: float) -> int:
        frac = max(0.0, min(1.0, (x - 10) / max(1, self.width() - 20)))
        return round(self.lo + frac * (self.hi - self.lo))

    def _set_from_x(self, x: float):
        self.set_value(self._from_x(x), emit=True)

    def mousePressEvent(self, e):
        self.setFocus()
        self._set_from_x(e.position().x())

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.MouseButton.LeftButton:
            self._set_from_x(e.position().x())

    def mouseReleaseEvent(self, _e):
        self.released.emit(self._value)

    def wheelEvent(self, e):
        step = max(1, (self.hi - self.lo) // 50)
        self.set_value(self._value + (step if e.angleDelta().y() > 0 else -step), emit=True)
        self.released.emit(self._value)
        e.accept()

    def keyPressEvent(self, e):
        step = max(1, (self.hi - self.lo) // 50)
        if e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Down):
            self.set_value(self._value - step, emit=True)
        elif e.key() in (Qt.Key.Key_Right, Qt.Key.Key_Up):
            self.set_value(self._value + step, emit=True)
        else:
            return super().keyPressEvent(e)
        self.released.emit(self._value)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.35)
        cy = self.height() / 2
        track = QRectF(2, cy - 8, self.width() - 4, 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_c("surface_container_highest"))
        p.drawRoundedRect(track, 8, 8)
        hx = 10 + self._frac() * (self.width() - 20)
        if self.lo < 0 < self.hi:                       # bipolar: fill from the centre
            cx = 10 + (0 - self.lo) / (self.hi - self.lo) * (self.width() - 20)
            fill = QRectF(min(cx, hx), cy - 8, abs(hx - cx), 16)
            p.setBrush(_c("primary"))
            if fill.width() > 2:
                p.drawRoundedRect(fill, 8, 8)
            p.setBrush(_c("on_surface_variant"))
            p.drawEllipse(QRectF(cx - 2, cy - 2, 4, 4))
        else:
            fill = QRectF(2, cy - 8, max(0.0, hx - 2), 16)
            p.setBrush(_c("primary"))
            if fill.width() > 2:
                p.drawRoundedRect(fill, 8, 8)
        handle = QRectF(hx - 3, cy - 13, 6, 26)         # narrow expressive handle pill
        p.setBrush(_c("primary"))
        p.drawRoundedRect(handle, 3, 3)


class _Swatch(QAbstractButton):
    """Round colour chip for annotation (28 px, ring when chosen)."""

    def __init__(self, color: str):
        super().__init__()
        self.color, self._hov = color, False
        self.setCheckable(True)
        self.setFixedSize(26, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName(f"Colour {color}")
        theme.changed.connect(self.update)

    def enterEvent(self, e):
        self._hov = True
        self.update()

    def leaveEvent(self, e):
        self._hov = False
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QColor(self.color)
        if self.isChecked():
            p.setPen(QPen(_c("primary"), 2.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(1.5, 1.5, 23, 23))
            p.setPen(QPen(_c("outline_variant"), 1))
            p.setBrush(c)
            p.drawEllipse(QRectF(5, 5, 16, 16))
        else:
            d = 20 if self._hov else 18
            off = (26 - d) / 2
            p.setPen(QPen(_c("outline_variant"), 1))
            p.setBrush(c)
            p.drawEllipse(QRectF(off, off, d, d))


class _WidthDot(QAbstractButton):
    """Pen-width choice: a circle showing the stroke size it picks."""

    def __init__(self, mult: float, dot: float, name: str):
        super().__init__()
        self.mult, self.dot = mult, dot
        self.setCheckable(True)
        self.setFixedSize(30, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName(name)
        theme.changed.connect(self.update)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.isChecked():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_c("primary_container"))
            p.drawEllipse(QRectF(1, 1, 28, 28))
            fg = _c("on_primary_container")
        else:
            fg = _c("on_surface_variant")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fg)
        d = self.dot
        p.drawEllipse(QRectF((30 - d) / 2, (30 - d) / 2, d, d))


def adjust_image(img: QImage, bright: int, contrast: int, saturation: int) -> QImage:
    """Brightness / contrast / saturation, each −100…100 (0 = unchanged).
    Pillow when present (it also backs EXIF); otherwise a per-channel LUT
    for brightness+contrast and a grey-mix for saturation."""
    if img.isNull() or not (bright or contrast or saturation):
        return img
    src = img.convertToFormat(QImage.Format.Format_ARGB32)
    try:
        from PIL import Image, ImageEnhance
        w, h = src.width(), src.height()
        pil = Image.frombytes("RGBA", (w, h), bytes(src.bits().asarray(src.sizeInBytes())),
                              "raw", "BGRA", src.bytesPerLine())
        if saturation:
            pil = ImageEnhance.Color(pil).enhance(max(0.0, 1 + saturation / 100))
        if contrast:
            pil = ImageEnhance.Contrast(pil).enhance(max(0.0, 1 + contrast / 100))
        if bright:
            pil = ImageEnhance.Brightness(pil).enhance(max(0.0, 1 + bright / 100))
        out = QImage(pil.tobytes("raw", "BGRA"), w, h, QImage.Format.Format_ARGB32)
        return out.copy()
    except Exception:  # noqa: BLE001 - fall through to the LUT path
        pass
    lut = bytes(max(0, min(255, round(((i / 255 - 0.5) * (1 + contrast / 100) + 0.5
                                        + bright / 200) * 255))) for i in range(256))
    raw = bytearray(src.bits().asarray(src.sizeInBytes()))
    bpl = src.bytesPerLine()
    sat = 1 + saturation / 100
    for y in range(src.height()):
        row = y * bpl
        for x in range(src.width()):
            i = row + x * 4
            b, g, r = lut[raw[i]], lut[raw[i + 1]], lut[raw[i + 2]]
            if saturation:
                grey = 0.299 * r + 0.587 * g + 0.114 * b
                r = max(0, min(255, round(grey + (r - grey) * sat)))
                g = max(0, min(255, round(grey + (g - grey) * sat)))
                b = max(0, min(255, round(grey + (b - grey) * sat)))
            raw[i], raw[i + 1], raw[i + 2] = b, g, r
    out = QImage(bytes(raw), src.width(), src.height(), bpl, QImage.Format.Format_ARGB32)
    return out.copy()


def wallpaper_commands(path: str, which=shutil.which, monitors: list | None = None) -> list | None:
    """Commands that set `path` as wallpaper on Hyprland, or None when no
    supported tool (swww / hyprpaper) is installed.  Pure — testable."""
    if which("swww"):
        return [["swww", "img", "--transition-type", "fade", path]]
    if which("hyprctl"):
        names = monitors or [""]
        cmds = [["hyprctl", "hyprpaper", "preload", path]]
        cmds += [["hyprctl", "hyprpaper", "wallpaper", f"{name},{path}"] for name in names]
        return cmds
    return None


class _MipSig(QObject):
    done = pyqtSignal(int, object)                    # generation, [QImage, …] biggest first


class MipJob(QRunnable):
    """Builds half-size copies (a mip pyramid) so a huge picture stays smooth when it is zoomed out."""

    def __init__(self, img: QImage, gen: int, sig: _MipSig):
        super().__init__()
        self.img, self.gen, self.sig = img, gen, sig
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        levels = [self.img]
        cur = self.img
        try:
            while max(cur.width(), cur.height()) > 900 and not self._cancelled:
                cur = fast_img(cur.scaled(max(1, cur.width() // 2), max(1, cur.height() // 2),
                                          Qt.AspectRatioMode.IgnoreAspectRatio,
                                          Qt.TransformationMode.SmoothTransformation))
                levels.append(cur)
        except Exception:  # noqa: BLE001
            pass
        if not self._cancelled:
            try:
                self.sig.done.emit(self.gen, levels)
            except RuntimeError:
                pass


class _PrevSig(QObject):
    done = pyqtSignal(str, int, QImage, int, int)     # path, gen, preview, true w, true h


class _PreviewJob(QRunnable):
    """Probe + scaled-decode a preview off the UI thread (cancellable)."""

    def __init__(self, path, gen, sig, max_side):
        super().__init__()
        self.path, self.gen, self.sig, self.max_side = path, gen, sig, max_side
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        iw = ih = 0
        img = QImage()
        try:
            iw, ih, _fmt = probe_image(self.path)
            img = cached_image(self.path, self.max_side)
            if img is None:
                img = read_image(self.path, self.max_side, cancel=lambda: self._cancelled)
                if not img.isNull():
                    img = fast_img(img)
                    cache_image(self.path, self.max_side, img)
            if not iw and not img.isNull():
                iw, ih = img.width(), img.height()
            elif iw and not img.isNull() and (img.width() >= img.height()) != (iw >= ih):
                iw, ih = ih, iw
        except Exception:  # noqa: BLE001
            img = QImage()
        if not self._cancelled:
            try:
                self.sig.done.emit(self.path, self.gen, img, iw, ih)
            except RuntimeError:
                pass



class ImageCanvas(QWidget):
    """Picture viewer for any size: only the visible part is drawn, from the best mip level, so a 200 MP
    photo zooms as smoothly as a thumbnail.  Wheel = zoom at the cursor, drag = pan,
    double click = fit / 100 %.  Frameless (4.3.0): the picture keeps its
    natural square shape, no rounded clip; transparency gets a checkerboard."""
    zoomed = pyqtSignal(float)                        # current scale, 1.0 = 100 %
    annotated = pyqtSignal()                          # something was drawn / erased / undone
    TOOLS = ("hand", "pen", "rect", "ellipse", "arrow", "text", "hl", "erase")

    def __init__(self):
        super().__init__()
        self.levels: list = []                        # biggest first
        self.iw = self.ih = 0
        self.fit = True
        self.z = 1.0
        self.off = QPointF(0, 0)
        self._drag = None
        self.tool = "hand"
        self.color = "#d32f2f"
        self.mult = 1.2                               # pen / text size factor
        self.annots: list = []                        # drawn on the picture, in picture pixels; baked in when saving
        self.hist: list = []
        self.cur = None
        self.editor: QLineEdit | None = None
        self.hide_annots = False                      # hold-to-compare original
        self.placeholder = ""                         # "Loading…" / error text while there is no picture yet
        self.setMouseTracking(True)
        self.setMinimumHeight(180)
        theme.changed.connect(self.update)

    def set_levels(self, levels: list, iw: int, ih: int, keep_view: bool = False):
        self.levels, self.iw, self.ih = levels, iw, ih
        if not keep_view:
            self.fit, self.off = True, QPointF(0, 0)
        self.update()
        self.zoomed.emit(self._scale())

    def has_image(self) -> bool:
        return bool(self.levels)

    def _fit_scale(self) -> float:
        if not self.iw:
            return 1.0
        return min(self.width() / self.iw, self.height() / self.ih, 2.0)

    def _scale(self) -> float:
        return self._fit_scale() if self.fit else self.z

    def _target(self) -> QRectF:
        s = self._scale()
        w, h = self.iw * s, self.ih * s
        c = QPointF(self.width() / 2, self.height() / 2) + (QPointF(0, 0) if self.fit else self.off)
        return QRectF(c.x() - w / 2, c.y() - h / 2, w, h)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.fit:
            self.zoomed.emit(self._scale())

    def paintEvent(self, _):
        p = QPainter(self)
        if not self.levels or not self.iw:
            if self.placeholder:
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                c = QRectF(self.width() / 2 - 38, self.height() / 2 - 64, 76, 76)
                ex.fill(p, ex.cookie_path(c, lobes=9, depth=0.06), _c("primary_container"))
                p.drawPixmap(QPointF(c.center().x() - 15, c.center().y() - 15),
                             mat("pictures", _c("on_primary_container"), 30))
                p.setPen(_c("on_surface_variant"))
                p.setFont(display_font(15, 600))
                p.drawText(QRectF(0, self.height() / 2 + 24, self.width(), 26),
                           Qt.AlignmentFlag.AlignCenter, self.placeholder)
            return
        r = self._target()
        vis = r.intersected(QRectF(self.rect()))
        if vis.isEmpty():
            return
        need = self._scale() * self.devicePixelRatioF()           # screen pixels per picture pixel
        lvl = self.levels[0]
        for im in self.levels:                                    # smallest level that is still sharp enough
            if im.width() / self.iw >= need * 0.999:
                lvl = im
        k = lvl.width() / r.width()                               # level pixels per widget pixel
        src = QRectF((vis.left() - r.left()) * k, (vis.top() - r.top()) * k, vis.width() * k, vis.height() * k)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setClipRect(vis)                                        # square, natural shape
        if lvl.hasAlphaChannel():                                 # subtle tonal checkerboard
            cell = 14
            p.fillRect(vis, _c("surface_container_highest"))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_c("surface_container_low"))
            x0, y0 = int(vis.left()), int(vis.top())
            for yy in range(y0 - y0 % cell, int(vis.bottom()), cell):
                for xx in range(x0 - x0 % cell, int(vis.right()), cell):
                    if ((xx // cell) + (yy // cell)) % 2:
                        p.drawRect(xx, yy, cell, cell)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, k >= 0.25)    # zoomed in past 400 %: show real pixels
        p.drawImage(vis, lvl, src)
        if not self.hide_annots and (self.annots or self.cur):
            p.translate(r.topLeft())
            for a in self.annots + ([self.cur] if self.cur else []):
                draw_annot(p, a, self._scale())
        p.setClipping(False)

    # ── drawing tools ──
    def base(self) -> float:
        return max(2.0, min(self.iw, self.ih) / 250) * self.mult

    def _pt(self, pos: QPointF) -> tuple:
        r, s = self._target(), self._scale()
        return ((pos.x() - r.left()) / s, (pos.y() - r.top()) / s)

    def clear_annots(self):
        self.cancel_editor()
        self.annots, self.hist, self.cur = [], [], None
        self.update()

    def add_annot(self, a: dict):
        self.annots.append(a)
        self.hist.append(a)
        self.update()
        self.annotated.emit()

    def undo_annot(self) -> bool:
        while self.hist:
            a = self.hist.pop()
            if a in self.annots:
                self.annots.remove(a)
                self.update()
                self.annotated.emit()
                return True
        return False

    def _erase_at(self, x: float, y: float):
        tol = 10 / max(0.01, self._scale())
        for a in reversed(self.annots):
            if a["t"] == "text":
                hit = a["x"] - tol <= x <= a["x"] + len(a["v"]) * a["s"] * 0.6 + tol and a["y"] - tol <= y <= a["y"] + a["s"] * 1.5
            elif a["t"] in ("hl", "rect", "ellipse"):
                rx, ry, rw, rh = a["r"]
                hit = rx - tol <= x <= rx + rw + tol and ry - tol <= y <= ry + rh + tol
            elif a["t"] == "arrow":
                (x1, y1), (x2, y2) = a["pts"]
                hit = _seg_dist(x, y, x1, y1, x2, y2) < tol + a["w"]
            else:
                hit = any((px - x) ** 2 + (py - y) ** 2 < (tol + a["w"]) ** 2 for px, py in a["pts"])
            if hit:
                self.annots.remove(a)
                self.update()
                self.annotated.emit()
                return

    def _edit_at(self, pos: QPointF):
        x, y = self._pt(pos)
        s = max(12.0, min(self.iw, self.ih) / 32) * self.mult
        ed = QLineEdit(self)
        f = QFont(ui_font(12).family())
        f.setPixelSize(max(9, round(s * self._scale())))
        ed.setFont(f)
        ed.setStyleSheet(
            f"QLineEdit{{background:{theme.c['surface_container_high']}; color:{self.color};"
            f" border:2px solid {theme.c['primary']}; border-radius:14px; padding:2px 10px;}}")
        ed.setMinimumWidth(160)
        ed.setFixedHeight(max(34, round(s * self._scale() * 1.6) + 8))
        ed.move(max(0, round(pos.x()) - 6), max(0, round(pos.y()) - 6))
        ed.returnPressed.connect(self._commit)
        ed.show()
        ed.setFocus()
        self.editor, self._ed = ed, (x, y, s, self.color)

    def _commit(self):
        ed, self.editor = self.editor, None
        if ed is None:
            return
        txt = ed.text()
        ed.hide()
        ed.deleteLater()
        if txt.strip():
            x, y, s, c = self._ed
            self.add_annot({"t": "text", "x": x, "y": y, "v": txt, "s": s, "c": c})

    def cancel_editor(self) -> bool:
        if self.editor is None:
            return False
        ed, self.editor = self.editor, None
        ed.hide()
        ed.deleteLater()
        return True

    def set_tool(self, tool: str):
        self.tool = tool
        self.cancel_editor()
        self._cursor()

    def _cursor(self):
        if self.tool == "text":
            cur = Qt.CursorShape.IBeamCursor
        elif self.tool == "hand":
            cur = Qt.CursorShape.OpenHandCursor if (self.levels and not self.fit) else Qt.CursorShape.ArrowCursor
        else:
            cur = Qt.CursorShape.CrossCursor
        self.setCursor(cur)

    # ── zooming ──
    def set_zoom(self, z: float, anchor: QPointF | None = None):
        old = self._scale()
        z = min(256.0, max(0.005, z))
        c = QPointF(self.width() / 2, self.height() / 2)
        a = (anchor if anchor is not None else c) - c
        off = QPointF(0, 0) if self.fit else self.off
        self.off = a - (a - off) * (z / old)
        self.z, self.fit = z, False
        self.update()
        self._cursor()
        self.zoomed.emit(z)

    def zoom_fit(self):
        self.fit, self.off = True, QPointF(0, 0)
        self.update()
        self._cursor()
        self.zoomed.emit(self._scale())

    def wheelEvent(self, e):
        if self.levels:
            self.set_zoom(self._scale() * (1.0015 ** e.angleDelta().y()), e.position())
            e.accept()

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self.tool != "hand" and self.levels:
            if self.editor is not None:
                self._commit()
            x, y = self._pt(e.position())
            if self.tool == "pen":
                self.cur = {"t": "pen", "pts": [(x, y)], "w": self.base(), "c": self.color}
            elif self.tool in ("hl", "rect", "ellipse"):
                self.cur = {"t": self.tool, "r": (x, y, 0, 0), "w": self.base(), "c": self.color, "_o": (x, y)}
            elif self.tool == "arrow":
                self.cur = {"t": "arrow", "pts": [(x, y), (x, y)], "w": self.base(), "c": self.color}
            elif self.tool == "text":
                self._edit_at(e.position())
            elif self.tool == "erase":
                self._erase_at(x, y)
            return
        self._drag = (e.position(), QPointF(self.off))
        if not self.fit:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        if self.cur:
            x, y = self._pt(e.position())
            if self.cur["t"] == "pen":
                self.cur["pts"].append((x, y))
            elif self.cur["t"] == "arrow":
                self.cur["pts"][1] = (x, y)
            else:
                ox, oy = self.cur["_o"]
                self.cur["r"] = (min(ox, x), min(oy, y), abs(x - ox), abs(y - oy))
            self.update()
        elif self._drag and not self.fit:
            self.off = self._drag[1] + (e.position() - self._drag[0])
            self.update()

    def mouseReleaseEvent(self, e):
        a, self.cur = self.cur, None
        if a:
            a.pop("_o", None)
            keep = True
            if a["t"] in ("hl", "rect", "ellipse"):
                keep = a["r"][2] > 2 and a["r"][3] > 2
            elif a["t"] == "arrow":
                (x1, y1), (x2, y2) = a["pts"]
                keep = math.hypot(x2 - x1, y2 - y1) > 4
            if keep:
                self.add_annot(a)
            self.update()
        self._drag = None
        self._cursor()

    def mouseDoubleClickEvent(self, e):
        if self.tool != "hand":
            return
        if self.fit:
            self.set_zoom(1.0, e.position())
        else:
            self.zoom_fit()


def _seg_dist(px, py, x1, y1, x2, y2) -> float:
    dx, dy = x2 - x1, y2 - y1
    if not dx and not dy:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


class CropView(QWidget):
    """Picture with a draggable crop rectangle (selection kept in image pixels).
    Frameless square picture and selection (4.3.0), circular handles."""
    changed = pyqtSignal()
    HIT = 13

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(180)
        self.setMouseTracking(True)
        self.pm: QPixmap | None = None
        self.iw = self.ih = 0
        self.sel = QRect()
        self.ratio: float | None = None
        self._drag = None
        theme.changed.connect(self.update)

    def set_image(self, pm: QPixmap | None, iw: int = 0, ih: int = 0):
        self.pm, self.iw, self.ih = pm, iw, ih
        self.sel = QRect(0, 0, iw, ih) if pm is not None else QRect()
        self.update()
        self.changed.emit()

    def set_ratio(self, k: float | None):
        self.ratio = k
        if k and self.pm:
            s = self.sel
            w = s.width()
            h = w / k
            if h > s.height():
                h = s.height()
                w = h * k
            cx, cy = s.x() + s.width() / 2, s.y() + s.height() / 2
            self.sel = QRect(round(cx - w / 2), round(cy - h / 2), max(1, round(w)), max(1, round(h)))
        self.update()
        self.changed.emit()

    def _fit(self) -> QRectF:
        if not self.pm or not self.iw:
            return QRectF()
        s = min(self.width() / self.iw, self.height() / self.ih)
        w, h = self.iw * s, self.ih * s
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def _scale(self) -> float:
        return self._fit().width() / self.iw if self.iw else 1.0

    def _to_w(self, r: QRect) -> QRectF:
        f, s = self._fit(), self._scale()
        return QRectF(f.left() + r.x() * s, f.top() + r.y() * s, r.width() * s, r.height() * s)

    def _to_i(self, pt: QPointF) -> QPointF:
        f, s = self._fit(), self._scale()
        return QPointF((pt.x() - f.left()) / s, (pt.y() - f.top()) / s)

    def _handles(self) -> dict:
        r = self._to_w(self.sel)
        cx, cy = r.center().x(), r.center().y()
        return {"nw": QPointF(r.left(), r.top()), "n": QPointF(cx, r.top()), "ne": QPointF(r.right(), r.top()),
                "e": QPointF(r.right(), cy), "se": QPointF(r.right(), r.bottom()),
                "s": QPointF(cx, r.bottom()), "sw": QPointF(r.left(), r.bottom()), "w": QPointF(r.left(), cy)}

    def _hit(self, pos: QPointF) -> str:
        if not self.pm:
            return ""
        for name, pt in self._handles().items():
            if abs(pt.x() - pos.x()) <= self.HIT and abs(pt.y() - pos.y()) <= self.HIT:
                return name
        if self._to_w(self.sel).contains(pos):
            return "move"
        return "new" if self._fit().contains(pos) else ""

    @staticmethod
    def _cursor(mode: str):
        C = Qt.CursorShape
        return {"nw": C.SizeFDiagCursor, "se": C.SizeFDiagCursor, "ne": C.SizeBDiagCursor,
                "sw": C.SizeBDiagCursor, "n": C.SizeVerCursor, "s": C.SizeVerCursor,
                "e": C.SizeHorCursor, "w": C.SizeHorCursor, "move": C.SizeAllCursor,
                "new": C.CrossCursor}.get(mode, C.ArrowCursor)

    def paintEvent(self, _):
        if not self.pm:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        f = self._fit()
        p.setClipRect(f)
        p.drawPixmap(f, self.pm, QRectF(self.pm.rect()))
        c = self._to_w(self.sel)
        dim = QPainterPath()
        dim.addRect(f)
        dim.addRect(c)
        scrim = _c("scrim")
        scrim.setAlpha(165)
        p.fillPath(dim, scrim)
        p.setBrush(Qt.BrushStyle.NoBrush)
        grid = QColor(255, 255, 255, 80)
        p.setPen(QPen(grid, 1))
        p.setClipRect(c)
        for i in (1, 2):
            x, y = c.left() + c.width() * i / 3, c.top() + c.height() * i / 3
            p.drawLine(QPointF(x, c.top()), QPointF(x, c.bottom()))
            p.drawLine(QPointF(c.left(), y), QPointF(c.right(), y))
        p.setClipRect(f)
        p.setPen(QPen(_c("primary"), 2.5))
        p.drawRect(c)
        p.setClipping(False)
        for pt in self._handles().values():              # circular handles
            p.setPen(QPen(_c("surface_container_high"), 2))
            p.setBrush(_c("primary"))
            p.drawEllipse(QRectF(pt.x() - 7, pt.y() - 7, 14, 14))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_c("on_primary"))
            p.drawEllipse(QRectF(pt.x() - 2.5, pt.y() - 2.5, 5, 5))

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or not self.pm:
            return
        mode = self._hit(e.position())
        if not mode:
            return
        pt = self._to_i(e.position())
        if mode == "new":
            pt = QPointF(min(max(pt.x(), 0), self.iw), min(max(pt.y(), 0), self.ih))
        self._drag = (mode, pt, QRect(self.sel))

    def mouseReleaseEvent(self, e):
        self._drag = None

    def _apply_ratio(self, l, t, r, b, h):
        k = self.ratio
        if "e" in h or "w" in h:
            hh = (r - l) / k
            if "n" in h:
                t = b - hh
            elif "s" in h:
                b = t + hh
            else:
                cy = (t + b) / 2
                t, b = cy - hh / 2, cy + hh / 2
        else:
            w = (b - t) * k
            cx = (l + r) / 2
            l, r = cx - w / 2, cx + w / 2
        if l < -0.5 or t < -0.5 or r > self.iw + 0.5 or b > self.ih + 0.5:
            return None
        return l, t, r, b

    def mouseMoveEvent(self, e):
        if self._drag is None:
            self.setCursor(self._cursor(self._hit(e.position())))
            return
        mode, p0, r0 = self._drag
        pt = self._to_i(e.position())
        dx, dy = pt.x() - p0.x(), pt.y() - p0.y()
        iw, ih, MIN = self.iw, self.ih, 8
        if mode == "move":
            x = min(max(r0.x() + dx, 0), iw - r0.width())
            y = min(max(r0.y() + dy, 0), ih - r0.height())
            new = QRect(round(x), round(y), r0.width(), r0.height())
        else:
            if mode == "new":
                x1, y1 = min(max(pt.x(), 0), iw), min(max(pt.y(), 0), ih)
                l, r = sorted((p0.x(), x1))
                t, b = sorted((p0.y(), y1))
                handle = ("s" if y1 >= p0.y() else "n") + ("e" if x1 >= p0.x() else "w")
            else:
                l, t = r0.x(), r0.y()
                r, b = l + r0.width(), t + r0.height()
                if "w" in mode:
                    l = min(max(l + dx, 0), r - MIN)
                if "e" in mode:
                    r = max(min(r + dx, iw), l + MIN)
                if "n" in mode:
                    t = min(max(t + dy, 0), b - MIN)
                if "s" in mode:
                    b = max(min(b + dy, ih), t + MIN)
                handle = mode
            if self.ratio:
                res = self._apply_ratio(l, t, r, b, handle)
                if res is None:
                    return
                l, t, r, b = res
            new = QRect(round(l), round(t), max(1, round(r - l)), max(1, round(b - t)))
        if new != self.sel:
            self.sel = new
            self.update()
            self.changed.emit()


def draw_annot(p: QPainter, a: dict, z: float):
    c = QColor(a["c"])
    t = a["t"]
    if t == "text":
        f = QFont(ui_font(12).family())
        f.setPixelSize(max(4, round(a["s"] * z)))
        p.setFont(f)
        p.setPen(c)
        p.drawText(QRectF(a["x"] * z, a["y"] * z, 6000, a["s"] * z * 1.6),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, a["v"])
    elif t == "pen":
        pen = QPen(c, max(1.0, a["w"] * z), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        pts = a["pts"]
        if len(pts) == 1:
            p.drawPoint(QPointF(pts[0][0] * z, pts[0][1] * z))
        else:
            path = QPainterPath(QPointF(pts[0][0] * z, pts[0][1] * z))
            for x, y in pts[1:]:
                path.lineTo(x * z, y * z)
            p.drawPath(path)
    elif t == "hl":
        c.setAlpha(95)
        x, y, w, h = a["r"]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(x * z, y * z, w * z, h * z), 6 * z, 6 * z)
    elif t in ("rect", "ellipse"):
        x, y, w, h = a["r"]
        pen = QPen(c, max(1.0, a["w"] * z), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        r = QRectF(x * z, y * z, w * z, h * z)
        if t == "rect":
            p.drawRoundedRect(r, min(10 * z, r.width() / 4, r.height() / 4),
                              min(10 * z, r.width() / 4, r.height() / 4))
        else:
            p.drawEllipse(r)
    elif t == "arrow":
        (x1, y1), (x2, y2) = a["pts"]
        wdt = max(1.0, a["w"] * z)
        pen = QPen(c, wdt, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        a_pt, b_pt = QPointF(x1 * z, y1 * z), QPointF(x2 * z, y2 * z)
        p.drawLine(a_pt, b_pt)
        ang = math.atan2(b_pt.y() - a_pt.y(), b_pt.x() - a_pt.x())
        head = max(10.0, wdt * 3.2)
        for da in (2.65, -2.65):
            p.drawLine(b_pt, QPointF(b_pt.x() + head * math.cos(ang + da),
                                     b_pt.y() + head * math.sin(ang + da)))


def _fmt_num(v) -> str:
    return f"{float(v):g}"


def read_exif(path: str) -> list:
    """[(label, value)] from the picture's EXIF block (needs Pillow; an empty list when there is nothing to show)."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            exif = im.getexif()
            sub = exif.get_ifd(0x8769)
            gps = exif.get_ifd(0x8825)
            fmt, mode = im.format, im.mode
    except Exception:  # noqa: BLE001
        return []
    rows = []

    def add(label, v):
        if v not in (None, ""):
            rows.append((label, str(v).strip().strip("\x00")))
    mk, md = exif.get(0x010F), exif.get(0x0110)
    add("Camera", " ".join(x for x in (str(mk or "").strip(), str(md or "").strip())
                           if x) if not (mk and md and str(md).startswith(str(mk))) else str(md).strip())
    add("Lens", sub.get(0xA434))
    add("Taken", sub.get(0x9003) or exif.get(0x0132))
    try:
        t = float(sub[0x829A])
        add("Exposure", f"1/{round(1 / t)} s" if 0 < t < 1 else f"{t:g} s")
    except Exception:  # noqa: BLE001
        pass
    try:
        add("Aperture", f"ƒ/{float(sub[0x829D]):.1f}")
    except Exception:  # noqa: BLE001
        pass
    add("ISO", sub.get(0x8827))
    try:
        fl = f"{_fmt_num(sub[0x920A])} mm"
        if sub.get(0xA405):
            fl += f"  ({sub[0xA405]} mm equiv.)"
        add("Focal length", fl)
    except Exception:  # noqa: BLE001
        pass
    add("Software", exif.get(0x0131))
    try:
        def deg(t, ref):
            d = float(t[0]) + float(t[1]) / 60 + float(t[2]) / 3600
            return -d if ref in ("S", "W") else d
        add("Location", f"{deg(gps[2], gps[1]):.5f}, {deg(gps[4], gps[3]):.5f}")
    except Exception:  # noqa: BLE001
        pass
    add("Format", f"{fmt} · {mode}" if fmt else mode)
    return rows



def _lab(text: str, font: QFont, role: str = "on_surface") -> QLabel:
    lb = QLabel(text)
    lb.setFont(font)
    lb.setStyleSheet(f"color:{theme.c.get(role, theme.c['fg'])}; background:transparent;")
    theme.changed.connect(lambda lb=lb, role=role: lb.setStyleSheet(
        f"color:{theme.c.get(role, theme.c['fg'])}; background:transparent;"))
    return lb


def _pill_of(widgets: list, pad: int = 8, spacing: int = 6) -> _Pill:
    pill = _Pill()
    h = QHBoxLayout(pill)
    h.setContentsMargins(pad, 4, pad, 4)
    h.setSpacing(spacing)
    for w in widgets:
        if isinstance(w, int):
            h.addSpacing(w)
        else:
            h.addWidget(w)
    return pill


class ImagePage(QlPage):
    RATIOS = [("Free", None), ("1:1", 1.0), ("4:3", 4 / 3), ("3:2", 3 / 2), ("16:9", 16 / 9),
              ("3:4", 3 / 4), ("2:3", 2 / 3), ("9:16", 9 / 16)]
    INTERVALS = (2, 3, 5, 10)

    def __init__(self, ql):
        super().__init__(ql)
        self.path = ""
        self.img: QImage | None = None
        self.undo: list[QImage] = []
        self.redo: list[QImage] = []
        self._dirty = False
        self.gen = 0
        self._sig = _ImgSig()
        self._sig.done.connect(self._full_loaded)
        self._prevsig = _PrevSig()
        self._prevsig.done.connect(self._preview_done)
        self._jobs: list = []
        self._preview_w = 0              # width of the decoded preview (full loads lazily past it)
        self._full_want = False
        self._mipsig = _MipSig()
        self._mipsig.done.connect(self._mips_done)
        self.mgen = 0
        self.exif_cache: dict = {}
        # display state: base levels (unadjusted) + original for compare
        self._base_levels: list = []
        self._base_dims = (0, 0)
        self._orig_levels: list = []
        self._orig_dims = (0, 0)
        self.adjust = {"bright": 0, "contrast": 0, "saturation": 0}
        self._adj_base: QImage | None = None
        self._comparing = False
        self._card_open = ""
        self._card_anchor = None        # button the open card hangs below
        self._card_align = "left"
        # slideshow
        self._slide_on = False
        self._slide_interval = 3
        self._slide_timer = QTimer(self)
        self._slide_timer.timeout.connect(lambda: self._slide_step(1))
        self._adj_timer = QTimer(self)
        self._adj_timer.setSingleShot(True)
        self._adj_timer.setInterval(50)
        self._adj_timer.timeout.connect(self._apply_display)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        # ── floating pill toolbars (never a full-width slab) ──
        self.b_info = _RoundBtn("info", name="Picture details (I)", checkable=True)
        self.b_info.clicked.connect(lambda c: self.toggle_info(c))
        self.b_play = _RoundBtn("play", name="Slideshow (P)", checkable=True)
        self.b_play.clicked.connect(lambda c: self.toggle_slideshow(c))
        self.b_compare = _RoundBtn("eye", name="Hold to see the original")
        self.b_compare.setEnabled(False)
        self.b_compare.pressed.connect(lambda: self._compare(True))
        self.b_compare.released.connect(lambda: self._compare(False))
        self.b_keys = _RoundBtn("keyboard", name="Keyboard shortcuts (?)", checkable=True)
        self.b_keys.clicked.connect(lambda c: self.toggle_shortcuts(c))
        self.left_pill = _pill_of([self.b_info, self.b_play, self.b_compare, self.b_keys])

        self.view_btns = [
            _RoundBtn("rot_left", name="Rotate left (L)",
                      fn=lambda: self._op(lambda i: i.transformed(QTransform().rotate(270)))),
            _RoundBtn("rot_right", name="Rotate right (R)",
                      fn=lambda: self._op(lambda i: i.transformed(QTransform().rotate(90)))),
        ]
        self.b_crop = _RoundBtn("crop", name="Crop (C)", checkable=True)
        self.b_crop.clicked.connect(lambda c: self._crop_on() if c else self._crop_off())
        self.b_adjust = _RoundBtn("tune", name="Adjust (A)", checkable=True)
        self.b_adjust.clicked.connect(lambda c: self.toggle_adjust(c))
        self.b_edit = _RoundBtn("pen", label="Edit", name="Annotate (E)", checkable=True)
        self.b_edit.clicked.connect(lambda c: self.toggle_edit(c))
        self.b_export = _RoundBtn("download", name="Export a copy (X)", checkable=True)
        self.b_export.clicked.connect(lambda c: self.toggle_export(c))
        self.b_fs = _RoundBtn("fullscreen", name="Full screen (F)", fn=self.toggle_full)
        self.b_more = _RoundBtn("menu", name="More options", fn=self._more_menu)
        self.right_pill = _pill_of(self.view_btns + [self.b_crop, self.b_adjust, self.b_edit,
                                                     self.b_export, self.b_fs, self.b_more])
        # left/right pills float in the top corners over the picture
        # (4.0.0): no layout row, no slab behind them

        # ── floating edit pill (annotate), hidden until Edit ──
        self.tool_btns = {}
        tool_widgets = []
        for key, icon, glyph, label in (
                ("hand", "hand", "", "Move the picture"), ("pen", "pen", "", "Draw with the pen"),
                ("rect", "", "rect", "Draw a rectangle"), ("ellipse", "", "ellipse", "Draw an ellipse"),
                ("arrow", "", "arrow", "Draw an arrow"), ("text", "text_t", "", "Write text"),
                ("hl", "highlighter", "", "Highlight"), ("erase", "eraser", "", "Erase a mark")):
            b = _RoundBtn(icon, name=label, checkable=True, glyph=glyph)
            b.clicked.connect(lambda _=False, k=key: self.set_tool(k))
            self.tool_btns[key] = b
            tool_widgets.append(b)
        self.tool_btns["hand"].setChecked(True)
        self.swatches = []
        for col_ in ("#d32f2f", "#1976d2", "#2e7d32", "#f9d71c", "#111111", "#ffffff"):
            sw = _Swatch(col_)
            sw.clicked.connect(lambda _=False, c=col_: self.set_color(c))
            self.swatches.append(sw)
        self.swatches[0].setChecked(True)
        self.width_btns = []
        for mult, dot, name in ((0.6, 6, "Thin pen"), (1.2, 10, "Medium pen"), (2.6, 15, "Thick pen")):
            wb = _WidthDot(mult, dot, name)
            wb.clicked.connect(lambda _=False, m=mult: self._set_width(m))
            self.width_btns.append(wb)
        self.width_btns[1].setChecked(True)
        self.b_undo = _RoundBtn("undo", name="Undo (Ctrl+Z)", fn=self._undo)
        self.b_redo = _RoundBtn("redo", name="Redo (Ctrl+Shift+Z)", fn=self._redo)
        self.b_done = _RoundBtn("check", label="Done", name="Done editing (Esc)",
                                fn=lambda: self.toggle_edit(False), primary=True)
        self._tool_widgets = tool_widgets
        self._edit_side = self.swatches + self.width_btns + [self.b_undo, self.b_redo, 8, self.b_done]
        self.edit_pill = _pill_of(tool_widgets, spacing=4)
        self.edit_pill2 = _pill_of(self._edit_side, spacing=4)
        self.edit_pill2.hide()
        self._edit_split = None
        self.edit_bar = QWidget()                       # compat name
        er = QVBoxLayout(self.edit_bar)
        er.setContentsMargins(0, 0, 0, 0)
        er.setSpacing(QL_LINE_GAP)
        for pill in (self.edit_pill, self.edit_pill2):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(pill)         # left-aligned: in the top line, never centred
            row.addStretch(1)
            er.addLayout(row)
        self._layout_edit(False)
        self.edit_bar.hide()      # floats over the picture (3.9.0), no layout row

        # ── floating crop pill: aspect chips + size + cancel/apply ──
        self.ratio_chips = []
        for name, k in self.RATIOS:
            chip = _Chip(name)
            chip.clicked.connect(lambda _=False, kk=k, ch=chip: self._set_ratio(kk, ch))
            self.ratio_chips.append(chip)
        self.ratio_chips[0].setChecked(True)
        self.crop_dims = _lab("", display_font(13, 600), "on_surface_variant")
        self.crop_dims.setMinimumWidth(96)
        self.crop_dims.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.b_cancel = _RoundBtn("close", name="Cancel the crop (Esc)", fn=self._crop_off)
        self.b_apply = _RoundBtn("check", name="Apply the crop", fn=self._crop_apply, primary=True)
        self.crop_pill = _pill_of(self.ratio_chips + [6, self.crop_dims, 2, self.b_cancel, self.b_apply],
                                  spacing=4)
        self.crop_bar = QWidget()
        cr = QHBoxLayout(self.crop_bar)
        cr.setContentsMargins(0, 0, 0, 0)
        cr.addWidget(self.crop_pill)    # left-aligned in the top line
        cr.addStretch(1)
        self.crop_bar.hide()      # floats over the picture (3.9.0), no layout row
        self.crop_btns = self.ratio_chips + [self.b_apply, self.b_cancel]

        # ── frameless view (4.3.0): no stage card, no inset — the picture
        # runs edge-to-edge; cards and pills float over it ──
        self.view = QWidget()
        g = QGridLayout(self.view)
        g.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        self.canvas = ImageCanvas()
        self.canvas.zoomed.connect(self._zoomed)
        self.canvas.annotated.connect(self._annotated)
        self.crop = CropView()
        self.crop.changed.connect(self._crop_dims)
        self.stack.addWidget(self.canvas)
        self.stack.addWidget(self.crop)
        g.addWidget(self.stack, 0, 0)
        v.addWidget(self.view, 1)
        for _float in (self.left_pill, self.right_pill, self.edit_bar, self.crop_bar):
            _float.setParent(self)

        # bottom-centre zoom pill: fit · − · slider · % · + · 100%
        self.chip_fit = _Chip("Fit", fn=lambda: self.canvas.zoom_fit(), checkable=False)
        self.b_zoom_out = _RoundBtn("zoom_out", name="Zoom out (-)",
                                    fn=lambda: self.canvas.set_zoom(self.canvas._scale() / 1.25))
        self.zoom_slider = _Slider(0, 1000, 500, width=170)
        self.zoom_slider.setAccessibleName("Zoom")
        self.zoom_slider.moved.connect(self._slider_zoom)
        self.zoom_btn = _Chip("100%", fn=self._zoom_menu, checkable=False)
        self.zoom_btn.setMinimumWidth(64)
        self.b_zoom_in = _RoundBtn("zoom_in", name="Zoom in (+)",
                                   fn=lambda: self.canvas.set_zoom(self.canvas._scale() * 1.25))
        self.chip_100 = _Chip("100%", fn=lambda: self.canvas.set_zoom(1.0), checkable=False)
        self.zoom_pill = _pill_of([self.chip_fit, self.b_zoom_out, self.zoom_slider, self.zoom_btn,
                                   self.b_zoom_in, self.chip_100], pad=10)
        self.zoom_pill.setParent(self.view)

        # bottom-centre slideshow pill (replaces the zoom pill while playing)
        self.b_slide_prev = _RoundBtn("skip_previous", name="Previous picture",
                                      fn=lambda: self._slide_step(-1))
        self.b_slide_pause = _RoundBtn("pause", name="Pause slideshow",
                                       fn=lambda: self.toggle_slideshow(False))
        self.b_slide_next = _RoundBtn("skip_next", name="Next picture",
                                      fn=lambda: self._slide_step(1))
        self.chip_interval = _Chip("3 s", fn=self._cycle_interval, checkable=False)
        self.b_slide_stop = _RoundBtn("close", name="Stop slideshow",
                                      fn=lambda: self.toggle_slideshow(False))
        self.slide_pill = _pill_of([self.b_slide_prev, self.b_slide_pause, self.b_slide_next,
                                    self.chip_interval, self.b_slide_stop], pad=10)
        self.slide_pill.setParent(self.view)
        self.slide_pill.hide()

        # bottom-left status pill + bottom-right save pill (only when edited)
        self.status_lab = _lab("", display_font(12, 600), "on_surface_variant")
        self.status_pill = _pill_of([self.status_lab], pad=14)
        self.status_pill.setFixedHeight(QL_LINE_H)
        self.status_pill.setParent(self.view)
        self.status_pill.hide()
        self.save_lab = _lab("Edited", display_font(12, 600), "on_surface")
        self.chip_save_copy = _Chip("Save copy", fn=lambda: self.save(True), checkable=False)
        self.chip_save = _Chip("Save", fn=lambda: self.save(False), checkable=False, primary=True)
        self.save_pill = _pill_of([self.save_lab, self.chip_save_copy, self.chip_save], pad=12)
        self.save_pill.setParent(self.view)
        self.save_pill.hide()

        # floating cards
        self.card = self._build_info_card()             # compat name: details card
        self.adjust_card = self._build_adjust_card()
        self.export_card = self._build_export_card()
        self.keys_card = self._build_keys_card()
        for cd in (self.card, self.adjust_card, self.export_card, self.keys_card):
            cd.setParent(self)          # page-level float: fits even a short stage
            cd.hide()

        theme.changed.connect(self._restyle)
        self._restyle()

    auto_hide_chrome = True

    def chrome_bars(self):
        return [self.left_pill, self.right_pill, self.zoom_pill]

    def chrome_pinned(self):
        # slideshow pins only windowed; fullscreen top line still hides
        return bool(self.edit_bar.isVisible() or self.crop_bar.isVisible()
                    or self._card_open
                    or (self._slide_on and not self.ql.immersive))

    def fs_sync(self, on: bool):
        self.b_fs.set_icon("fullscreen_exit" if on else "fullscreen")
        self._refresh_chrome()

    # ── card builders ──
    def _card_head(self, title: str, close_fn) -> QHBoxLayout:
        h = QHBoxLayout()
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        h.addWidget(_lab(title, display_font(17, 600)))
        h.addStretch(1)
        h.addWidget(_RoundBtn("close", name="Close", fn=close_fn))
        return h

    def _build_info_card(self) -> _Card:
        card = _Card()
        card.setFixedWidth(316)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 14, 20, 18)
        lay.setSpacing(10)
        lay.addLayout(self._card_head("Details", lambda: self.toggle_info(False)))
        self.info_body = QLabel()
        self.info_body.setTextFormat(Qt.TextFormat.RichText)
        self.info_body.setWordWrap(True)
        self.info_body.setFont(body_font(12, 300))
        lay.addWidget(self.info_body)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(_Chip("Copy path", fn=self._copy_path, checkable=False))
        row.addWidget(_Chip("Copy picture", fn=self._copy_picture, checkable=False))
        row.addStretch(1)
        lay.addLayout(row)
        return card

    def _build_adjust_card(self) -> _Card:
        card = _Card()
        card.setFixedWidth(324)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 14, 20, 18)
        lay.setSpacing(8)
        lay.addLayout(self._card_head("Adjust", lambda: self.toggle_adjust(False)))
        self.adj_sliders, self.adj_values = {}, {}
        for key, label in (("bright", "Brightness"), ("contrast", "Contrast"), ("saturation", "Saturation")):
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(_lab(label, body_font(13, 400)))
            row.addStretch(1)
            val = _lab("0", display_font(13, 600), "on_surface_variant")
            val.setMinimumWidth(36)
            val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(val)
            lay.addLayout(row)
            slider = _Slider(-100, 100, 0, width=284)
            slider.setAccessibleName(label)
            slider.moved.connect(lambda v, k=key: self._adjust_changed(k, v))
            lay.addWidget(slider)
            self.adj_sliders[key], self.adj_values[key] = slider, val
        chips = QHBoxLayout()
        chips.setSpacing(8)
        self.edit_btns = [
            _Chip("B & W", fn=lambda: self._op(self._gray), checkable=False),
            _Chip("Invert", fn=lambda: self._op(self._invert), checkable=False),
            _Chip("Flip ↔", fn=lambda: self._op(lambda i: i.mirrored(True, False)), checkable=False),
            _Chip("Flip ↕", fn=lambda: self._op(lambda i: i.mirrored(False, True)), checkable=False),
        ]
        for b in self.edit_btns:
            chips.addWidget(b)
        chips.addStretch(1)
        lay.addLayout(chips)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(_Chip("Reset", fn=self._adjust_reset, checkable=False))
        row.addStretch(1)
        row.addWidget(_Chip("Apply", fn=self._adjust_apply, checkable=False, primary=True))
        lay.addLayout(row)
        return card

    def _build_export_card(self) -> _Card:
        card = _Card()
        card.setFixedWidth(324)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 14, 20, 18)
        lay.setSpacing(10)
        lay.addLayout(self._card_head("Export a copy", lambda: self.toggle_export(False)))
        lay.addWidget(_lab("Size", body_font(13, 400), "on_surface_variant"))
        self.export_scale = 100
        self.scale_chips = []
        row = QHBoxLayout()
        row.setSpacing(8)
        for pct in (25, 50, 75, 100):
            chip = _Chip(f"{pct}%")
            chip.clicked.connect(lambda _=False, p=pct, ch=chip: self._set_export_scale(p, ch))
            self.scale_chips.append(chip)
            row.addWidget(chip)
        row.addStretch(1)
        lay.addLayout(row)
        self.scale_chips[-1].setChecked(True)
        wrow = QHBoxLayout()
        wrow.setSpacing(8)
        wrow.addWidget(_lab("or width", body_font(13, 400), "on_surface_variant"))
        self.export_width = QLineEdit()
        self.export_width.setPlaceholderText("pixels")
        self.export_width.setFixedSize(104, 36)
        self.export_width.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.export_width.setFont(display_font(13, 600))
        wrow.addWidget(self.export_width)
        wrow.addWidget(_lab("px", body_font(13, 400), "on_surface_variant"))
        wrow.addStretch(1)
        lay.addLayout(wrow)
        lay.addWidget(_lab("Format", body_font(13, 400), "on_surface_variant"))
        self.export_fmt = "png"
        self.fmt_chips = []
        row = QHBoxLayout()
        row.setSpacing(8)
        for fmt in ("png", "jpg"):
            chip = _Chip(fmt.upper())
            chip.clicked.connect(lambda _=False, f=fmt, ch=chip: self._set_export_fmt(f, ch))
            self.fmt_chips.append(chip)
            row.addWidget(chip)
        row.addStretch(1)
        lay.addLayout(row)
        self.fmt_chips[0].setChecked(True)
        self.export_dest = _lab("", body_font(12, 300), "on_surface_variant")
        self.export_dest.setWordWrap(True)
        lay.addWidget(self.export_dest)
        btn = _Chip("Export", fn=self._export_clicked, checkable=False, primary=True, h=42)
        btn.setFixedWidth(284)
        lay.addWidget(btn)
        lay.addWidget(_lab("Includes annotations and adjustments.",
                           body_font(12, 300), "on_surface_variant"))
        return card

    def _build_keys_card(self) -> _Card:
        card = _Card()
        card.setFixedWidth(404)     # last row must not elide (D22)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 12, 20, 14)
        lay.setSpacing(4)
        lay.addLayout(self._card_head("Shortcuts", lambda: self.toggle_shortcuts(False)))
        rows = [("+  /  −", "Zoom in / out"), ("0  ·  1", "Fit to window · actual size"),
                ("←  →", "Previous / next file"), ("L  ·  R", "Rotate left / right"),
                ("E  ·  A  ·  C", "Annotate · adjust · crop"), ("I  ·  X  ·  P", "Details · export · slideshow"),
                ("F  ·  ?", "Full screen · this card"),
                ("Ctrl+S/Z/C", "Save · undo · copy picture"),
                ("Esc", "Close card / crop / edit / full screen")]
        for key, what in rows:
            row = QHBoxLayout()
            row.setSpacing(12)
            k = _lab(key, display_font(12, 600), "on_primary_container")
            k.setMinimumWidth(104)
            k.setAlignment(Qt.AlignmentFlag.AlignCenter)
            k.setStyleSheet(f"background:{theme.c['primary_container']}; border-radius:10px; padding:4px 8px;"
                            f" color:{theme.c['on_primary_container']};")
            theme.changed.connect(lambda k=k: k.setStyleSheet(
                f"background:{theme.c['primary_container']}; border-radius:10px; padding:4px 8px;"
                f" color:{theme.c['on_primary_container']};"))
            row.addWidget(k)
            row.addWidget(_lab(what, body_font(13, 300)))
            row.addStretch(1)
            lay.addLayout(row)
        return card


    # ── look / layout ──
    def minimumSizeHint(self):
        # The edit pill splits into two rows when narrow (resizeEvent), so the
        # page must be allowed to shrink past the wide pill's natural width.
        return QSize(420, 320)

    @staticmethod
    def _fill_pill(pill: _Pill, widgets: list):
        lay = pill.layout()
        while lay.count():
            lay.takeAt(0)
        for w in widgets:
            if isinstance(w, int):
                lay.addSpacing(w)
            else:
                lay.addWidget(w)
                w.show()                # reparenting hides it until layout activation
        lay.invalidate()                # sizeHint is stale until invalidated
        pill.updateGeometry()

    @staticmethod
    def _pill_width(pill: _Pill) -> int:
        """Exact pill width from its visible items.  A pill's sizeHint is
        stale right after widgets move between pills (it reported half
        the edit pill, squeezing every tool), so never trust it here."""
        lay = pill.layout()
        m = lay.contentsMargins()
        widths, spacers, count = 0, 0, 0
        for i in range(lay.count()):
            item = lay.itemAt(i)
            if item.spacerItem() is not None:
                spacers += item.spacerItem().sizeHint().width()
            elif item.widget() is not None and not item.widget().isHidden():
                wdg = item.widget()
                widths += max(wdg.sizeHint().width(), wdg.minimumWidth())
                count += 1
        return (m.left() + m.right() + widths + spacers
                + lay.spacing() * max(0, count - 1))

    @staticmethod
    def _widgets_width(widgets: list) -> int:
        """Width of an edit pill holding `widgets` (ints are spacers),
        computed without refilling the pill to measure it."""
        widths = sum(max(w.sizeHint().width(), w.minimumWidth())
                     for w in widgets if not isinstance(w, int))
        spacers = sum(w for w in widgets if isinstance(w, int))
        count = sum(1 for w in widgets if not isinstance(w, int))
        return 16 + widths + spacers + 4 * max(0, count - 1)

    @classmethod
    def _fit_bar(cls, bar: QWidget) -> int:
        """Size an edit/crop bar exactly to its pill(s): adjustSize()
        neither shrinks the stretch-row container nor sees a fresh
        sizeHint after a refill, leaving dead click-blocking space."""
        pills = [p for p in bar.findChildren(_Pill) if not p.isHidden()]
        for pill in pills:
            pill.resize(cls._pill_width(pill), QL_LINE_H)
        width = max((pill.width() for pill in pills), default=0)
        height = len(pills) * QL_LINE_H + max(0, len(pills) - 1) * QL_LINE_GAP
        bar.resize(width, height)
        return width

    def _layout_edit(self, split: bool):
        tiny = split and self.width() < 580
        if getattr(self, "_edit_tiny", None) != tiny:
            self._edit_tiny = tiny
            self._edit_split = None      # force refill below
        """One wide edit pill in the top line; only when that cannot fit
        even after shedding secondary buttons, two stacked pills attached
        under the line (tools on the line, colours/width/undo below it)."""
        if self._edit_split == split:
            return
        self._edit_split = split
        if split:
            self._fill_pill(self.edit_pill, self._tool_widgets)
            if getattr(self, "_edit_tiny", False):
                side = self.swatches[:4] + [6, self.width_btns[1], 6,
                                            self.b_undo, 8, self.b_done]
            else:
                side = self.swatches + [6] + self.width_btns + [6, self.b_undo, self.b_redo, 8, self.b_done]
            self._fill_pill(self.edit_pill2, side)
            self.edit_pill2.show()
        else:
            self._fill_pill(self.edit_pill, self._tool_widgets + [8] + self.swatches
                            + [8] + self.width_btns + [8, self.b_undo, self.b_redo, 8, self.b_done])
            self.edit_pill2.hide()

    def _restyle(self):
        self.export_width.setStyleSheet(
            f"QLineEdit{{background:{theme.c['surface_container_highest']}; color:{theme.c['on_surface']};"
            f" border:none; border-radius:18px; padding:0 12px;}}"
            f"QLineEdit:focus{{background:{theme.c['surface_container_highest']};}}")
        self._place_overlays()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_overlays()

    # ── one top line: every pill y=QL_LINE_Y, height QL_LINE_H ──
    def _base_chrome_vis(self):
        """Width-based defaults, re-applied on every placement so shedding
        for edit/crop/zoom never sticks after the mode ends."""
        w = self.width()
        compact, tiny = w < 880, w < 720
        self.b_keys.setVisible(not compact)
        self.b_play.setVisible(not tiny)
        for b in self.view_btns + [self.b_crop, self.b_adjust, self.b_edit, self.b_more]:
            b.setVisible(True)
        self.b_fs.setVisible(not compact)
        self.b_export.setVisible(not compact)
        label = "" if tiny else "Edit"
        if self.b_edit._label != label:
            self.b_edit.set_label(label)
        for i, chip in enumerate(self.ratio_chips):
            chip.setVisible(not tiny or i < 5)
        for wdg in (self.chip_fit, self.b_zoom_out, self.b_zoom_in, self.chip_100):
            wdg.setVisible(True)

    def _right_x(self, reserve: int) -> int:
        self.right_pill.adjustSize()
        return max(8, self.width() - reserve - self.right_pill.width() - QL_LINE_INSET)

    def _line_avail(self, reserve: int, right_hidden: bool = False) -> int:
        """Width a left-anchored top-line bar may take before the right
        pill (or, if that is shed entirely, before the nav dock)."""
        if right_hidden:
            return self.width() - reserve - QL_LINE_GAP - QL_LINE_INSET
        return self._right_x(reserve) - QL_LINE_GAP - QL_LINE_INSET

    def _shed(self, step):
        """One shedding step: a widget/tuple to hide, or "label" for the
        Edit text.  Everything shed stays reachable in the More menu."""
        if step == "label":
            if self.b_edit._label:
                self.b_edit.set_label("")
        elif isinstance(step, tuple):
            for wdg in step:
                wdg.hide()
        else:
            step.hide()

    def _place_overlays(self):
        if not hasattr(self, "view") or not hasattr(self, "zoom_pill"):
            return
        reserve = self.ql.nav_reserve() if hasattr(self.ql, "nav_reserve") else 0
        chrome = bool(getattr(self.ql, "chrome_shown", True))
        editing = not self.edit_bar.isHidden()
        cropping = not self.crop_bar.isHidden()
        self._base_chrome_vis()
        self.left_pill.adjustSize()
        self.left_pill.move(QL_LINE_INSET, QL_LINE_Y)
        right_hidden = False
        zoom_fits, zoom_x = True, QL_LINE_INSET

        if editing or cropping:
            # Edit/crop tools take the line itself: the left pill and the
            # centre zoom pill step aside, the right pill (with the Edit /
            # Crop toggle and the nav reserve) stays exactly where it was.
            bar = self.edit_bar if editing else self.crop_bar
            if editing:
                shed = [self.b_export, self.b_fs, tuple(self.view_btns),
                        self.b_adjust, self.b_crop, "label"]
                # main groups hide while editing (D22): the right pill
                # steps aside entirely; Done in the edit pill exits
                right_hidden = True
                single = self._widgets_width(
                    self._tool_widgets + [8] + self.swatches + [8]
                    + self.width_btns + [8, self.b_undo, self.b_redo, 8, self.b_done])
                if single <= self._line_avail(reserve, right_hidden):
                    self._layout_edit(False)
                else:
                    # one line is impossible: restore the right pill, split
                    # the tools, colours/width/undo attach under the line
                    self._base_chrome_vis()
                    self._layout_edit(True)
                    tools = self._widgets_width(self._tool_widgets)
                    for step in shed + [self.b_more, "right"]:
                        if tools <= self._line_avail(reserve, right_hidden):
                            break
                        if step == "right":
                            right_hidden = True
                        else:
                            self._shed(step)
            else:
                shed = [self.b_export, self.b_fs, tuple(self.view_btns),
                        self.b_adjust, self.b_edit,
                        *reversed(self.ratio_chips[2:]), self.b_more, "right"]
                for step in shed:
                    if self._pill_width(self.crop_pill) <= self._line_avail(reserve, right_hidden):
                        break
                    if step == "right":
                        right_hidden = True
                    else:
                        self._shed(step)
            self._fit_bar(bar)
            bar.move(QL_LINE_INSET, QL_LINE_Y)
        else:
            # Zoom stays in the line at every width: shrink the slider,
            # shed redundant zoom extras, then secondary right-pill
            # buttons (all still in the More menu) — never a second row.
            free_l = QL_LINE_INSET + self.left_pill.width() + QL_LINE_GAP
            steps = [self.chip_100, (self.b_zoom_out, self.b_zoom_in),
                     self.b_export, self.b_fs, tuple(self.view_btns),
                     self.chip_fit, self.b_adjust, self.b_crop]
            while True:
                free = self._right_x(reserve) - QL_LINE_GAP - free_l
                self.zoom_slider.setFixedWidth(170)
                self.zoom_pill.adjustSize()
                fixed = self.zoom_pill.width() - 170
                if fixed + 72 <= free:
                    self.zoom_slider.setFixedWidth(max(72, min(170, free - fixed)))
                    self.zoom_pill.adjustSize()
                    break
                if not steps:
                    zoom_fits = False
                    break
                self._shed(steps.pop(0))
            if zoom_fits:
                free_r = self._right_x(reserve) - QL_LINE_GAP
                centred = (self.width() - self.zoom_pill.width()) // 2
                if free_l <= centred and centred + self.zoom_pill.width() <= free_r:
                    zoom_x = centred    # window-centred when it fits cleanly
                else:                   # else centred in the free space, equal gaps
                    zoom_x = free_l + max(0, (free_r - free_l - self.zoom_pill.width()) // 2)

        self.right_pill.move(self._right_x(reserve), QL_LINE_Y)
        self.right_pill.setVisible(chrome and not right_hidden)
        self.left_pill.setVisible(chrome and not editing and not cropping)
        if editing or cropping:
            # bar first: its transparent container must never sit over the
            # right pill's buttons when a split second row is wider
            (self.edit_bar if editing else self.crop_bar).raise_()
        self.left_pill.raise_()
        self.right_pill.raise_()
        self.zoom_pill.setVisible(chrome and not editing and not cropping
                                  and not self._slide_on and zoom_fits)
        if self.zoom_pill.isVisible() or zoom_fits:
            self.zoom_pill.move(zoom_x, QL_LINE_Y)
            self.zoom_pill.raise_()

        vw, vh = self.view.width(), self.view.height()
        if vw >= 50 and vh >= 50:
            # bottom pills share one baseline line, inset like the top
            self.slide_pill.adjustSize()
            self.slide_pill.move(max(8, (vw - self.slide_pill.width()) // 2),
                                 vh - self.slide_pill.height() - QL_LINE_INSET)
            self.slide_pill.raise_()
            self.status_pill.adjustSize()
            self.status_pill.move(QL_LINE_INSET, vh - self.status_pill.height() - QL_LINE_INSET)
            self.status_pill.raise_()
            self.save_pill.adjustSize()
            self.save_pill.move(max(8, vw - self.save_pill.width() - QL_LINE_INSET),
                                vh - self.save_pill.height() - QL_LINE_INSET)
            self.save_pill.raise_()
        self._place_card(editing, cropping)

    def _place_card(self, editing: bool = False, cropping: bool = False):
        """The open card hangs directly below its invoking button, edge
        aligned, QL_LINE_GAP under it — never on the opposite side."""
        if not self._card_open:
            return
        card = {"info": self.card, "adjust": self.adjust_card,
                "export": self.export_card, "keys": self.keys_card}[self._card_open]
        anchor = self._card_anchor
        if (anchor is not None and not anchor.isHidden()
                and not anchor.parentWidget().isHidden()):
            anchor_below(card, anchor, self, gap=QL_LINE_GAP, align=self._card_align)
        else:
            # invoking button shed/hidden (narrow, editing): same side,
            # cleanly under the top line (below a split edit bar on the left)
            card.adjustSize()
            x = (QL_LINE_INSET if self._card_align == "left"
                 else max(8, self.width() - card.width() - QL_LINE_INSET))
            y = QL_LINE_Y + QL_LINE_H + QL_LINE_GAP
            if self._card_align == "left" and (editing or cropping):
                bar = self.edit_bar if editing else self.crop_bar
                y = QL_LINE_Y + bar.height() + QL_LINE_GAP
            card.move(x, min(y, max(8, self.height() - card.height() - 8)))
        card.raise_()

    def _fade_in(self, widget):
        try:
            from PyQt6.QtCore import QPropertyAnimation
            from PyQt6.QtWidgets import QGraphicsOpacityEffect
            eff = QGraphicsOpacityEffect(widget)
            widget.setGraphicsEffect(eff)
            anim = QPropertyAnimation(eff, b"opacity", widget)
            anim.setDuration(170)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.finished.connect(lambda: widget.setGraphicsEffect(None))
            anim.start()
            self._fade_anim = anim
        except Exception:  # noqa: BLE001 - motion is decoration, never a blocker
            pass

    def _show_card(self, name: str, anchor=None, align: str | None = None):
        self._card_open = name
        defaults = {"info": (self.b_info, "left"), "adjust": (self.b_adjust, "right"),
                    "export": (self.b_export, "right"), "keys": (self.b_keys, "left")}
        if name:
            d_anchor, d_align = defaults[name]
            self._card_anchor = anchor or d_anchor
            # opened from the More menu: hang below that button, right-aligned
            self._card_align = align or ("right" if anchor is not None else d_align)
        else:
            self._card_anchor = None
        cards = {"info": self.card, "adjust": self.adjust_card,
                 "export": self.export_card, "keys": self.keys_card}
        for key, card in cards.items():
            card.setVisible(key == name)
        self.b_info.setChecked(name == "info")
        self.b_adjust.setChecked(name == "adjust")
        self.b_export.setChecked(name == "export")
        self.b_keys.setChecked(name == "keys")
        if name:
            self._place_overlays()
            self._fade_in(cards[name])

    def _refresh_chrome(self):
        dirty = self.dirty()
        self.b_compare.setEnabled(bool(dirty or self.canvas.annots))
        in_crop = self.stack.currentWidget() is self.crop
        self.save_pill.setVisible(bool(dirty and not self.ql.immersive and not in_crop))
        self.zoom_pill.setVisible(not self._slide_on and not in_crop
                                  and self.edit_bar.isHidden()
                                  and getattr(self.ql, "chrome_shown", True))
        self.slide_pill.setVisible(self._slide_on and not self.ql.immersive and not in_crop)
        c = self.canvas
        if c.iw:
            ext = Path(self.path).suffix.lstrip(".").upper() or "IMG"
            self.status_lab.setText(f"{c.iw} × {c.ih}  ·  {ext}")
        self._place_overlays()

    def _annotated(self):
        self._refresh_chrome()
        self._zoomed(self.canvas._scale())

    # ── menus / tools ──
    def _zoom_menu(self):
        c = self.canvas
        m = ExpressiveMenu(self, organize=False, compact=True, plain=True)
        m.addAction("Fit to window", c.zoom_fit)
        m.addAction("Actual size (100%)", lambda: c.set_zoom(1.0))
        m.addSeparator()
        for pct in (12, 25, 50, 200, 400, 800):
            m.addAction(f"{pct}%", lambda p=pct: c.set_zoom(p / 100))
        # zoom pill lives in the top line: the menu opens below its button
        m.exec_anchored(self.zoom_btn, above=False, align="center")

    def _more_menu(self):
        m = ExpressiveMenu(self, organize=False)
        m.add_entry("Fit to window", "fit", self.canvas.zoom_fit, shortcut="0")
        m.add_entry("Actual size (100%)", "zoom_in", lambda: self.canvas.set_zoom(1.0), shortcut="1")
        m.addSeparator()
        m.add_entry("Rotate left", "rot_left", lambda: self.view_btns[0].click(), shortcut="L")
        m.add_entry("Rotate right", "rot_right", lambda: self.view_btns[1].click(), shortcut="R")
        m.add_entry("Flip horizontally", "flip_h", lambda: self._op(lambda i: i.mirrored(True, False)))
        m.add_entry("Flip vertically", "flip_v", lambda: self._op(lambda i: i.mirrored(False, True)))
        m.add_entry("Crop", "crop", self._crop_on, shortcut="C")
        m.add_entry("Adjust…", "tune", lambda: self.toggle_adjust(True, anchor=self.b_more), shortcut="A")
        m.add_entry("Annotate", "pen", lambda: self.toggle_edit(True), shortcut="E")
        m.addSeparator()
        m.add_entry("Export a copy…", "download", lambda: self.toggle_export(True, anchor=self.b_more), shortcut="X")
        m.add_entry("Copy picture", "copy", self._copy_picture, shortcut="Ctrl+C")
        m.add_entry("Set as wallpaper", "pictures", self.set_wallpaper)
        sub = m.add_submenu("Slideshow", "play")
        sub.add_entry("Stop" if self._slide_on else "Play", "pause" if self._slide_on else "play",
                      lambda: self.toggle_slideshow(not self._slide_on), shortcut="P")
        for secs in self.INTERVALS:
            sub.add_entry(f"Every {secs} s", None, lambda s=secs: self._set_interval(s),
                          checked=(secs == self._slide_interval))
        m.addSeparator()
        m.add_entry("Undo", "undo", self._undo, shortcut="Ctrl+Z")
        m.add_entry("Redo", "redo", self._redo, shortcut="Ctrl+Shift+Z")
        m.add_entry("Save", "save", lambda: self.save(False), shortcut="Ctrl+S")
        m.add_entry("Save a copy", "copy", lambda: self.save(True))
        m.addSeparator()
        m.add_entry("Details", "info", lambda: self.toggle_info(True, anchor=self.b_more), shortcut="I")
        m.add_entry("Keyboard shortcuts", "keyboard", lambda: self.toggle_shortcuts(True, anchor=self.b_more), shortcut="?")
        m.add_entry("Full screen", "fullscreen", self.toggle_full, shortcut="F")
        m.exec_anchored(self.b_more, above=False, align="right")

    def set_tool(self, key: str):
        for k, b in self.tool_btns.items():
            b.setChecked(k == key)
        self.canvas.set_tool(key)
        if key == "hl" and self.canvas.color in ("#111111", "#ffffff"):
            self.set_color("#f9d71c", switch=False)   # auto-colour must not bounce to pen

    def set_color(self, c: str, switch: bool = True):
        self.canvas.color = c
        for sw in self.swatches:
            sw.setChecked(sw.color == c)
        if switch:
            self.set_tool("pen")        # picking a colour means: draw with it

    def _set_width(self, mult: float):
        self.canvas.mult = mult
        for wb in self.width_btns:
            wb.setChecked(wb.mult == mult)
        if self.canvas.tool in ("hand", "erase"):
            self.set_tool("pen")

    # ── cards ──
    def toggle_info(self, on=None, anchor=None):
        if on is None:
            on = self._card_open != "info"
        if on:
            self._fill_card()
        self._show_card("info" if on else "", anchor=anchor)

    def _fill_card(self):
        rows = self.exif_cache.get(self.path)
        if rows is None:
            rows = read_exif(self.path)
            self.exif_cache = {self.path: rows}
        c = self.canvas
        try:
            size = human_size(os.stat(self.path).st_size)
        except OSError:
            size = "—"
        head = [("Name", os.path.basename(self.path)),
                ("Dimensions", f"{c.iw} × {c.ih} px"),
                ("File size", size)]
        body = [(k, v) for k, v in rows if k != "Format"] + \
               [(k, v) for k, v in rows if k == "Format"]
        trs = "".join(
            f"<tr><td style='color:{theme.c['on_surface_variant']}; padding:2px 14px 2px 0'>{k}</td>"
            f"<td style='color:{theme.c['on_surface']}'>{html.escape(str(v))}</td></tr>"
            for k, v in head + body)
        note = "" if rows else (
            f"<tr><td colspan=2 style='color:{theme.c['on_surface_variant']}; padding-top:6px'>"
            f"No camera data in this picture</td></tr>")
        folder = html.escape(os.path.dirname(self.path))
        self.info_body.setText(
            f"<table cellspacing=2>{trs}{note}</table>"
            f"<div style='color:{theme.c['on_surface_variant']}; margin-top:8px'>{folder}</div>")

    def toggle_adjust(self, on=None, anchor=None):
        if on is None:
            on = self._card_open != "adjust"
        self._show_card("adjust" if on else "", anchor=anchor)

    def toggle_export(self, on=None, anchor=None):
        if on is None:
            on = self._card_open != "export"
        if on:
            dest = self._export_dir()
            self.export_dest.setText(f"Saves to {dest}")
        self._show_card("export" if on else "", anchor=anchor)

    def toggle_shortcuts(self, on=None, anchor=None):
        if on is None:
            on = self._card_open != "keys"
        self._show_card("keys" if on else "", anchor=anchor)

    def _copy_path(self):
        QApplication.clipboard().setText(self.path)
        self.ql.say("Path copied")

    def _copy_picture(self):
        if not self.canvas.has_image():
            return
        try:
            QApplication.clipboard().setImage(self._composed())
            self.ql.say("Picture copied")
        except Exception as e:  # noqa: BLE001
            self.ql.say(str(e))

    def toggle_edit(self, on=None):
        if on is None:
            on = self.edit_bar.isHidden()
        on = bool(on)
        if on and self.stack.currentWidget() is self.crop:
            self._crop_off()
        if on:
            self._show_card("")         # tools take the line; no card over them
        self.edit_bar.setVisible(on)
        self.b_edit.setChecked(on)
        if on:
            getattr(self.ql, '_chrome_activity', lambda: None)()
            self._place_overlays()
            self._fade_in(self.edit_bar)
        self._place_overlays()

    # ── full screen: only the picture ──
    def toggle_full(self):
        on = not self.ql.immersive
        self.ql.set_immersive(on)      # overlay shows, then auto-hides, the line
        self.edit_bar.setVisible(False if on else self.b_edit.isChecked())
        self.crop_bar.setVisible(False if on else self.stack.currentWidget() is self.crop)
        if on:
            self._show_card("")
        self._refresh_chrome()
        self._place_overlays()
        if on:
            self.ql.say("Full screen — mouse to the top for controls, F or Esc to leave")

    def _reset_chrome(self):
        self.left_pill.setVisible(True)
        self.right_pill.setVisible(True)
        self.toggle_edit(False)
        self._show_card("")
        self.b_fs.set_icon("fullscreen")

    def shortcut(self, sid: str) -> bool:
        if sid == "undo":
            self._undo()
        elif sid == "redo":
            self._redo()
        elif sid == "copy" and self.canvas.has_image() and self.stack.currentWidget() is self.canvas:
            self._copy_picture()
        elif sid == "view_icons":
            self.canvas.set_zoom(1.0)
        else:
            return False
        return True

    def nav_key(self, e) -> bool:
        k, m = e.key(), e.modifiers()
        if m & ~Qt.KeyboardModifier.ShiftModifier:
            return False
        if k in (Qt.Key.Key_F11, Qt.Key.Key_F):
            self.toggle_full()
        elif k == Qt.Key.Key_I:
            self.toggle_info()
        elif k == Qt.Key.Key_R:
            self.view_btns[1].click()
        elif k == Qt.Key.Key_L:
            self.view_btns[0].click()
        elif k == Qt.Key.Key_E:
            self.toggle_edit()
        elif k == Qt.Key.Key_A:
            self.toggle_adjust()
        elif k == Qt.Key.Key_C:
            self._crop_off() if self.stack.currentWidget() is self.crop else self._crop_on()
        elif k == Qt.Key.Key_X:
            self.toggle_export()
        elif k == Qt.Key.Key_P:
            self.toggle_slideshow(not self._slide_on)
        elif k == Qt.Key.Key_Question:
            self.toggle_shortcuts()
        else:
            return False
        return True

    # ── loading: async preview at screen size; full resolution only when needed ──
    def _target_side(self) -> int:
        dpr = self.devicePixelRatioF() if self.width() else 1.0
        side = int(max(self.width(), self.height(), 900) * dpr)
        return max(1024, min(2560, side))

    def load(self, path: str) -> bool:
        self._reset_chrome()
        self.canvas.clear_annots()
        self.set_tool("hand")
        self._crop_off()
        self._comparing = False
        self.canvas.hide_annots = False
        self._clear_adjust_ui()
        self.path = path
        self.gen += 1
        self.img = None
        self.undo, self.redo = [], []
        self._dirty = False
        self._preview_w = 0
        self._full_want = False
        self._base_levels, self._base_dims = [], (0, 0)
        self._orig_levels, self._orig_dims = [], (0, 0)
        for job in self._jobs:
            job.cancel()
        self._jobs.clear()
        side = self._target_side()
        cached = cached_image(path, side)
        if cached is not None and not cached.isNull():
            iw, ih, _f = probe_image(path)
            self._preview_done(path, self.gen, cached, iw or cached.width(), ih or cached.height())
            return True
        self.canvas.levels, self.canvas.iw, self.canvas.ih = [], 0, 0
        self.canvas.placeholder = "Loading…"
        self.canvas.update()
        job = _PreviewJob(path, self.gen, self._prevsig, side)
        self._jobs.append(job)
        QThreadPool.globalInstance().start(job)
        return True

    def unload(self):
        self.gen += 1
        self.mgen += 1
        self.toggle_slideshow(False)
        for job in self._jobs:
            job.cancel()
        self._jobs.clear()
        self.canvas.placeholder = ""

    def _preview_done(self, path: str, gen: int, img: QImage, iw: int, ih: int):
        if gen != self.gen or path != self.path:
            return
        if img.isNull():
            self.canvas.placeholder = "Could not open this picture"
            self.canvas.update()
            self.ql.say("Could not open this picture")
            return
        self.canvas.placeholder = ""
        self._preview_w = img.width()
        self._orig_levels, self._orig_dims = [img], (iw, ih)
        if (iw, ih) == (img.width(), img.height()):
            self._set_full(img, keep_view=True)          # preview IS the full picture
        else:
            self._set_display([img], (iw, ih))
        self._refresh_chrome()

    def _want_full(self):
        """Zoomed past what the preview can show crisply: decode full-res async."""
        if self.img is not None or self._full_want or not self.path:
            return
        self._full_want = True
        job = ImgLoadJob(self.path, self.gen, self._sig, max_side=0, use_cache=False)
        self._jobs.append(job)
        QThreadPool.globalInstance().start(job)

    def _set_full(self, img: QImage, keep_view: bool):
        """The real, full-resolution picture: draw from it at once, build the smooth zoom-out levels in the background."""
        self.img = img
        if not self._orig_levels:
            self._orig_levels, self._orig_dims = [img], (img.width(), img.height())
        self._set_display([img], (img.width(), img.height()), keep_view)
        if max(img.width(), img.height()) > 1400:
            self.mgen += 1
            job = MipJob(img, self.mgen, self._mipsig)
            self._jobs.append(job)
            QThreadPool.globalInstance().start(job)

    def _mips_done(self, gen: int, levels: list):
        if gen == self.mgen and self.img is not None and levels and levels[0] is self.img:
            self._set_display(levels, (self.img.width(), self.img.height()), keep_view=True)

    def _full_loaded(self, path: str, gen: int, img: QImage):
        self._full_want = False
        if gen == self.gen and self.img is None and not img.isNull():
            self._set_full(img, keep_view=True)

    def _full(self) -> QImage:
        if self.img is None:
            img = read_image(self.path)
            if img.isNull():
                raise RuntimeError("cannot read the image")
            self._set_full(fast_img(img), keep_view=True)
        return self.img

    def _refresh(self):
        self._set_full(fast_img(self.img), keep_view=False)

    # ── display: base / adjusted preview / original-compare ──
    def _set_display(self, levels: list, dims: tuple, keep_view: bool = False):
        self._base_levels, self._base_dims = levels, dims
        self._adj_base = None
        self._apply_display(keep_view)

    def _apply_display(self, keep_view: bool = True):
        if not self._base_levels:
            return
        self.canvas.hide_annots = self._comparing
        if self._comparing:
            if any(self.adjust.values()) and not self._dirty and not self.canvas.annots:
                levels, dims = self._base_levels, self._base_dims
            else:
                levels, dims = (self._orig_levels or self._base_levels), \
                               (self._orig_dims if self._orig_levels else self._base_dims)
            self.canvas.set_levels(levels, dims[0], dims[1], keep_view=True)
        elif any(self.adjust.values()):
            if self._adj_base is None:
                base = self._base_levels[0]
                if max(base.width(), base.height()) > 1600:
                    base = base.scaled(1600, 1600, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)
                self._adj_base = base
            adj = adjust_image(self._adj_base, self.adjust["bright"],
                               self.adjust["contrast"], self.adjust["saturation"])
            self.canvas.set_levels([fast_img(adj)], self._base_dims[0], self._base_dims[1],
                                   keep_view=True)
        else:
            self.canvas.set_levels(self._base_levels, self._base_dims[0], self._base_dims[1],
                                   keep_view=keep_view)

    def _compare(self, on: bool):
        if on and not self.b_compare.isEnabled():
            return
        self._comparing = bool(on)
        self.b_compare.setChecked(bool(on))
        self._apply_display()
        if on:
            self.ql.say("Original")

    # ── zoom ──
    def _zoomed(self, z: float):
        c = self.canvas
        if c.iw:
            self.zoom_btn.set_text(f"{round(z * 100)}%")
            frac = (math.log(max(0.05, min(8.0, z))) - math.log(0.05)) / (math.log(8.0) - math.log(0.05))
            self.zoom_slider.set_value(round(frac * 1000))
            self.ql.set_info(f"{c.iw} × {c.ih}" + ("   ·   edited" if self.dirty() else ""))
            if self.img is None and self._preview_w and z * self.devicePixelRatioF() > self._preview_w / c.iw * 1.02:
                self._want_full()

    def _slider_zoom(self, v: int):
        z = math.exp(math.log(0.05) + (v / 1000) * (math.log(8.0) - math.log(0.05)))
        self.canvas.set_zoom(z)

    def zoom_key(self, k) -> bool:
        c = self.canvas
        if not c.has_image() or self.stack.currentWidget() is not c:
            return False
        if k in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            c.set_zoom(c._scale() * 1.25)
        elif k == Qt.Key.Key_Minus:
            c.set_zoom(c._scale() / 1.25)
        elif k == Qt.Key.Key_0:
            c.zoom_fit()
        elif k == Qt.Key.Key_1:
            c.set_zoom(1.0)
        else:
            return False
        return True

    # ── adjust ──
    def _adjust_changed(self, key: str, v: int):
        self.adjust[key] = v
        self.adj_values[key].setText(f"{v:+d}" if v else "0")
        self._adj_timer.start()
        self._refresh_chrome()

    def _clear_adjust_ui(self):
        self.adjust = {"bright": 0, "contrast": 0, "saturation": 0}
        if hasattr(self, "adj_sliders"):
            for key, slider in self.adj_sliders.items():
                slider.set_value(0)
                self.adj_values[key].setText("0")

    def _adjust_reset(self):
        self._clear_adjust_ui()
        self._apply_display()
        self._refresh_chrome()

    def _bake_adjust(self):
        if not any(self.adjust.values()):
            return
        img = self._full()
        self.undo.append(img)
        del self.undo[:-8]
        self.redo = []
        self.img = adjust_image(img, self.adjust["bright"], self.adjust["contrast"],
                                self.adjust["saturation"])
        self._dirty = True
        self._clear_adjust_ui()

    def _adjust_apply(self):
        if not any(self.adjust.values()):
            self.ql.say("Nothing to apply")
            return
        try:
            self._bake_adjust()
        except Exception as e:  # noqa: BLE001
            self.ql.say(str(e))
            return
        self._refresh()
        self._refresh_chrome()
        self.ql.say("Adjustment applied — Save to keep it")

    # ── edits ──
    @staticmethod
    def _gray(i: QImage) -> QImage:
        return i.convertToFormat(QImage.Format.Format_Grayscale8).convertToFormat(QImage.Format.Format_RGB32)

    @staticmethod
    def _invert(i: QImage) -> QImage:
        j = i.convertToFormat(QImage.Format.Format_ARGB32)
        j.invertPixels(QImage.InvertMode.InvertRgb)
        return j

    def _bake(self):
        """Burn the annotation marks into the picture (before a transform, a crop or saving)."""
        c = self.canvas
        if not c.annots:
            return
        img = self._full()
        self.undo.append(img)
        del self.undo[:-8]
        self.redo = []
        out = img.convertToFormat(QImage.Format.Format_ARGB32 if img.hasAlphaChannel() else QImage.Format.Format_RGB32)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for a in c.annots:
            draw_annot(p, a, 1.0)
        p.end()
        c.annots, c.hist = [], []
        self.img = out
        self._dirty = True

    def _bake_all(self):
        self._bake()
        self._bake_adjust()

    def _composed(self) -> QImage:
        """Full picture with pending annotations + adjustment, without mutating state."""
        img = self._full().copy()
        if self.canvas.annots:
            out = img.convertToFormat(QImage.Format.Format_ARGB32 if img.hasAlphaChannel()
                                      else QImage.Format.Format_RGB32)
            p = QPainter(out)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            for a in self.canvas.annots:
                draw_annot(p, a, 1.0)
            p.end()
            img = out
        if any(self.adjust.values()):
            img = adjust_image(img, self.adjust["bright"], self.adjust["contrast"],
                               self.adjust["saturation"])
        return img

    def _op(self, fn):
        try:
            self._bake_all()
            img = self._full()
        except Exception as e:  # noqa: BLE001
            self.ql.say(str(e))
            return
        self.undo.append(img)
        del self.undo[:-8]
        self.redo = []
        self.img = fn(img)
        self._dirty = True
        self._refresh()
        self._refresh_chrome()

    def _undo(self):
        if self.canvas.undo_annot():
            self._refresh_chrome()
            return
        if any(self.adjust.values()):
            self._adjust_reset()
            return
        if self.undo:
            self.redo.append(self.img)
            self.img = self.undo.pop()
            self._dirty = bool(self.undo)
            self._refresh()
            self._refresh_chrome()

    def _redo(self):
        if self.redo:
            self.undo.append(self.img)
            self.img = self.redo.pop()
            self._dirty = True
            self._refresh()
            self._refresh_chrome()

    def _resize(self):
        self.toggle_export(True)

    # ── export ──
    def _export_dir(self) -> Path:
        pics = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        if pics and os.path.isdir(pics):
            return Path(pics)
        return Path(os.path.dirname(self.path) or os.path.expanduser("~"))

    def _set_export_scale(self, pct: int, chip):
        self.export_scale = pct
        self.export_width.clear()
        for ch in self.scale_chips:
            ch.setChecked(ch is chip)

    def _set_export_fmt(self, fmt: str, chip):
        self.export_fmt = fmt
        for ch in self.fmt_chips:
            ch.setChecked(ch is chip)

    def export_copy(self, scale: int | None = None, width: int | None = None,
                    fmt: str = "png", dest_dir=None) -> Path | None:
        """Write an exported copy (annotations + adjustment included).  Returns the file."""
        try:
            img = self._composed()
            if width:
                w = max(1, int(width))
                h = max(1, round(img.height() * w / img.width()))
            elif scale and scale != 100:
                w = max(1, round(img.width() * scale / 100))
                h = max(1, round(img.height() * scale / 100))
            else:
                w, h = img.width(), img.height()
            if (w, h) != (img.width(), img.height()):
                img = img.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
            fmt = "jpg" if fmt.lower() in ("jpg", "jpeg") else "png"
            if fmt == "jpg" and img.hasAlphaChannel():
                flat = QImage(img.size(), QImage.Format.Format_RGB32)
                flat.fill(QColor(255, 255, 255))
                p = QPainter(flat)
                p.drawImage(0, 0, img)
                p.end()
                img = flat
            folder = Path(dest_dir) if dest_dir else self._export_dir()
            folder.mkdir(parents=True, exist_ok=True)
            dest = unique_dest(folder, f"{Path(self.path).stem}_export.{fmt}")
            if not img.save(str(dest), "jpeg" if fmt == "jpg" else "png", 95):
                raise RuntimeError("could not write the exported image")
        except Exception as e:  # noqa: BLE001
            self.ql.say(f"Export failed: {e}")
            return None
        self.ql.say(f"Exported {dest.name} to {dest.parent}")
        return dest

    def _export_clicked(self):
        txt = self.export_width.text().strip()
        width = int(txt) if txt.isdigit() and int(txt) > 0 else None
        if self.export_copy(scale=None if width else self.export_scale,
                            width=width, fmt=self.export_fmt):
            self.toggle_export(False)

    # ── wallpaper (Hyprland: swww / hyprpaper, honest failure) ──
    def set_wallpaper(self) -> bool:
        path = os.path.abspath(self.path)
        monitors = None
        if not shutil.which("swww") and shutil.which("hyprctl"):
            try:
                out = subprocess.run(["hyprctl", "monitors", "-j"], capture_output=True,
                                     text=True, timeout=5)
                monitors = [m["name"] for m in json.loads(out.stdout)] or None
            except Exception:  # noqa: BLE001
                monitors = None
        cmds = wallpaper_commands(path, monitors=monitors)
        if not cmds:
            self.ql.say("No wallpaper tool found — install swww or hyprpaper")
            return False
        try:
            for cmd in cmds:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
                if r.returncode != 0 and cmd[0] == "swww" and shutil.which("swww-daemon"):
                    subprocess.Popen(["swww-daemon"], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
                    QTimer.singleShot(600, lambda: subprocess.run(cmd, capture_output=True, timeout=10))
                    self.ql.say("Wallpaper set with swww")
                    return True
                if r.returncode != 0:
                    self.ql.say(f"Wallpaper failed: {(r.stderr or r.stdout).strip()[:90]}")
                    return False
        except Exception as e:  # noqa: BLE001
            self.ql.say(f"Wallpaper failed: {e}")
            return False
        self.ql.say("Wallpaper set")
        return True

    # ── slideshow (image siblings in the folder, wrapping) ──
    def _image_siblings(self) -> list:
        sibs = []
        fn = getattr(self.ql, "_siblings", None)
        if callable(fn):
            try:
                sibs = fn()
            except Exception:  # noqa: BLE001
                sibs = []
        if not sibs:
            folder = os.path.dirname(self.path)
            try:
                sibs = [os.path.join(folder, n) for n in sorted(os.listdir(folder))]
            except OSError:
                sibs = []
        return [p for p in sibs if Path(p).suffix.lower() in IMAGE_EXTS and os.path.isfile(p)]

    def toggle_slideshow(self, on=None):
        if on is None:
            on = not self._slide_on
        on = bool(on)
        if on and len(self._image_siblings()) < 2:
            self.ql.say("No other pictures in this folder")
            on = False
        self._slide_on = on
        self.b_play.setChecked(on)
        self.b_play.set_icon("pause" if on else "play")
        self.slide_pill.setVisible(on and not self.ql.immersive)
        self.zoom_pill.setVisible(not on
                                  and getattr(self.ql, "chrome_shown", True))
        if on:
            self._slide_timer.start(self._slide_interval * 1000)
            self.ql.say(f"Slideshow — every {self._slide_interval} s")
        else:
            self._slide_timer.stop()
        self._place_overlays()

    def _set_interval(self, secs: int):
        self._slide_interval = secs
        self.chip_interval.set_text(f"{secs} s")
        if self._slide_on:
            self._slide_timer.start(secs * 1000)

    def _cycle_interval(self):
        i = self.INTERVALS.index(self._slide_interval)
        self._set_interval(self.INTERVALS[(i + 1) % len(self.INTERVALS)])

    def _slide_step(self, d: int):
        if self.dirty():
            self.toggle_slideshow(False)
            self.ql.say("Slideshow stopped — unsaved changes")
            return
        sibs = self._image_siblings()
        if len(sibs) < 2:
            self.toggle_slideshow(False)
            return
        i = sibs.index(self.path) if self.path in sibs else 0
        nxt = sibs[(i + d) % len(sibs)]
        show = getattr(self.ql, "show_file", None)
        if callable(show):
            show(nxt)
        else:
            self.load(nxt)
        if self._slide_on:
            self._slide_timer.start(self._slide_interval * 1000)

    # ── crop ──
    def _set_ratio(self, k, chip):
        for ch in self.ratio_chips:
            ch.setChecked(ch is chip)
        self.crop.set_ratio(k)

    def _crop_dims(self):
        s = self.crop.sel
        self.crop_dims.setText(f"{s.width()} × {s.height()}" if s.width() else "")

    def _crop_on(self):
        try:
            self._bake_all()
            img = self._full()
        except Exception as e:  # noqa: BLE001
            self.ql.say(str(e))
            return
        self._show_card("")
        disp = img if max(img.width(), img.height()) <= 2400 else img.scaled(
            2400, 2400, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.crop.ratio = None
        for i, chip in enumerate(self.ratio_chips):
            chip.setChecked(i == 0)
        self.crop.set_image(QPixmap.fromImage(disp), img.width(), img.height())
        self.stack.setCurrentWidget(self.crop)
        self.edit_bar.hide()
        self.crop_bar.show()
        self.b_crop.setChecked(True)
        self._fade_in(self.crop_bar)
        self._refresh_chrome()
        self._place_overlays()

    def _crop_off(self):
        if self.stack.currentWidget() is self.crop:
            self.stack.setCurrentWidget(self.canvas)
        if hasattr(self, "crop_bar"):
            self.crop_bar.hide()
            self.edit_bar.setVisible(self.b_edit.isChecked())
            self.b_crop.setChecked(False)
            self._refresh_chrome()
            self._place_overlays()

    def _crop_apply(self):
        r = QRect(self.crop.sel)
        self._crop_off()
        self._op(lambda i: i.copy(r.intersected(i.rect())))

    def escape(self) -> bool:
        if self.canvas.cancel_editor():
            return True
        if self.stack.currentWidget() is self.crop:
            self._crop_off()
            return True
        if self._card_open:
            self._show_card("")
            return True
        if not self.edit_bar.isHidden():
            self.toggle_edit(False)
            return True
        if self._slide_on:
            self.toggle_slideshow(False)
            return True
        if self.ql.immersive:
            self.toggle_full()
            return True
        return False

    # ── saving ──
    def dirty(self) -> bool:
        return self._dirty or bool(self.canvas.annots) or any(self.adjust.values())

    def save(self, copy: bool = False) -> bool:
        if not self.dirty() and not copy:
            self.ql.say("Nothing changed")
            return True
        try:
            self._bake_all()
            img = self._full()
            p = Path(os.path.realpath(self.path))        # saving through a symlink keeps the link
            ext = p.suffix.lower().lstrip(".")
            can = {bytes(b).decode().lower() for b in QImageWriter.supportedImageFormats()}
            fmt = {"jpg": "jpeg", "tif": "tiff"}.get(ext, ext)
            if fmt not in can or ext == "svg":
                fmt, copy = "png", True                       # cannot write this format back → save a PNG copy
            if copy:
                dest = unique_dest(p.parent, f"{p.stem}_edited.{'png' if fmt == 'png' else ext}")
                ok = img.save(str(dest), fmt, 95)
            else:
                dest = p
                tmp = str(p.parent / f".{p.name}.dasma-tmp.{ext}")
                ok = img.save(tmp, fmt, 95)
                if ok:
                    replace_file(tmp, str(p))
                elif os.path.exists(tmp):
                    os.remove(tmp)
            if not ok:
                raise RuntimeError("could not write the image")
        except Exception as e:  # noqa: BLE001
            self.ql.say(f"Save failed: {e}")
            return False
        if not copy:
            self._dirty = False
            self.undo, self.redo = [], []
            self._orig_levels, self._orig_dims = [img], (img.width(), img.height())
        self._refresh()
        self._refresh_chrome()
        self.ql.say(f"Saved {dest.name}")
        return True
