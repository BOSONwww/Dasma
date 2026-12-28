"""Widgets of the music / video player.

Contains: SeekBar (with video preview thumbnails), ControlBar, VolBox, RoundPlay, CenterIcon, CoverArt,
AudioPanel (the music layout), VideoCanvas (+ fit_geometry), PlayerStage, ThumbWorker / ThumbPopup, ElideLabel.
Send this file for: how the player looks (layout, buttons, progress bar).
"""
from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QPointF, QRect, QRectF, QVariantAnimation, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor, QFont, QFontMetrics, QImage, QPainter, QPen, QPixmap,
)
from PyQt6.QtWidgets import (
    QAbstractButton, QHBoxLayout, QLabel, QSizePolicy, QSlider, QStackedWidget,
    QVBoxLayout, QWidget,
)

from dasma.files.thumbnails import run_pipe
from dasma.style import expressive as ex
from dasma.style.icons import mat
from dasma.quicklook.common import fast_img
from dasma.style.theme import col, display_font, solid, mono_font, theme, ui_font
from dasma.widgets.buttons import HoverButton
from dasma.widgets.controls import qbtn

if TYPE_CHECKING:  # only for readers / IDEs — never runs, so it cannot create import cycles
    from dasma.quicklook.media_page import MediaPage


# ── audio / video: one YouTube-style player for both ─────────────────────────
class SeekBar(QWidget):
    """Seek bar (5.2.0, user order): one slim STRAIGHT Apple-style track
    for music and video — no wavy bar.  Thickens on hover/drag, buffered
    stretch, knob only while hovering/dragging, A–B loop region tinted
    with end markers.  Click/drag to seek, hover reports the time."""
    seek = pyqtSignal(int)
    hover = pyqtSignal(int, float)         # time under the mouse (ms), x inside the bar
    left = pyqtSignal()
    released = pyqtSignal(int)             # drag finished at this ms: flush the final seek now

    def __init__(self, apple: bool = False):
        super().__init__()
        self.apple = apple
        self.ab = (None, None)             # A-B loop points (ms) for the region tint
        self.dur = 0
        self.pos = 0
        self.use_tip = True                # plain time tooltip (video uses the thumbnail popup instead)
        self.hx = -1.0
        self._h = 0.0
        self._drag = False
        self.buffered = 0.0            # 0..1 fraction already buffered
        self.playing = False
        self.setFixedHeight(24)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._a = QVariantAnimation(self, duration=120)
        self._a.valueChanged.connect(self._set_h)
        theme.changed.connect(self.update)

    def _set_h(self, v):
        self._h = float(v)
        self.update()

    def _grow(self, t: float):
        self._a.stop()
        self._a.setStartValue(self._h)
        self._a.setEndValue(t)
        self._a.start()

    def set_range(self, d: int):
        d = max(0, d)
        if d != self.dur:
            self.dur = d
            self.update()

    def set_pos(self, p: int):
        if self._drag:
            return
        # position ticks arrive ~25x/s; repaint only when the played
        # edge actually moves a pixel (5.5.0 smoothness)
        w = max(1, self.width() - 16)
        old_px = int(w * self.pos / self.dur) if self.dur else 0
        new_px = int(w * p / self.dur) if self.dur else 0
        self.pos = p
        if new_px != old_px:
            self.update()

    def set_buffered(self, frac: float):
        frac = max(0.0, min(1.0, float(frac)))
        if abs(frac - self.buffered) > 0.005:
            self.buffered = frac
            self.update()

    def set_ab(self, a, b):
        if (a, b) != self.ab:
            self.ab = (a, b)
            self.update()

    def set_playing(self, on: bool):
        self.playing = bool(on)
        self.update()                      # straight bar: zero idle cost

    def _ms(self, x: float) -> int:
        w = max(1, self.width() - 16)
        return int(self.dur * min(max((x - 8) / w, 0.0), 1.0))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, cy = self.width() - 16, self.height() / 2
        frac = self.pos / self.dur if self.dur else 0.0
        frac = max(0.0, min(1.0, frac))
        self._paint_apple(p, w, cy, frac)

    def _paint_apple(self, p, w, cy, frac):
        """Slim Apple track: 4px at rest, 7px hover/drag; played = accent,
        buffered = quiet wash, rest = faint; knob appears on hover/drag."""
        grow = max(self._h, 1.0 if self._drag else 0.0)
        th = 4.0 + 3.0 * grow
        x0 = 8.0
        def line(fa, fb, color, width=None):
            if fb <= fa:
                return
            p.setPen(QPen(color, width or th, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(x0 + w * fa, cy), QPointF(x0 + w * fb, cy))
        rest = col("fg"); rest.setAlpha(46)
        line(0.0, 1.0, rest)
        if self.buffered > frac:
            buf = col("fg"); buf.setAlpha(84)
            line(frac, min(1.0, self.buffered), buf)
        a, b = self.ab
        if self.dur and a is not None:
            fa = max(0.0, min(1.0, a / self.dur))
            fb = max(fa, min(1.0, (b if b is not None else self.pos) / self.dur))
            tint = col("tertiary"); tint.setAlpha(150)
            line(fa, fb, tint, th + 2.0)
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(col("tertiary"))
            for f in (fa, fb):
                p.drawEllipse(QPointF(x0 + w * f, cy), 3.2, 3.2)
        line(0.0, frac, col("accent"))
        if self.hx >= 0 and self.dur and not self._drag:
            hov = col("fg"); hov.setAlpha(110)
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(hov)
            p.drawEllipse(QPointF(max(x0, min(x0 + w, self.hx)), cy), 3.0, 3.0)
        if grow > 0.02 or self._drag:
            r = 5.5 * grow + (2.0 if self._drag else 0.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col("accent"))
            p.drawEllipse(QPointF(x0 + w * frac, cy), r, r)
            p.setBrush(col("on_accent"))
            p.drawEllipse(QPointF(x0 + w * frac, cy), r * 0.36, r * 0.36)

    def enterEvent(self, e):
        self._grow(1.0)

    def leaveEvent(self, e):
        self.hx = -1.0
        self.left.emit()
        if not self._drag:
            self._grow(0.0)
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.dur:
            self._drag = True
            self.pos = self._ms(e.position().x())
            self.seek.emit(self.pos)
            self.update()

    def mouseMoveEvent(self, e):
        self.hx = e.position().x()
        if self.dur:
            ms = self._ms(self.hx)
            self.hover.emit(ms, self.hx)   # time card is ThumbPopup; no tooltip bubble (3.5)
            if self._drag:
                self.pos = ms
                self.seek.emit(ms)
        self.update()

    def mouseReleaseEvent(self, e):
        was = self._drag
        self._drag = False
        if was:
            self.released.emit(self.pos)
        if not self.underMouse():
            self._grow(0.0)
        self.update()


def thumb_image(path: str, t: float, stale=None) -> QImage | None:
    """One small frame of the video at second `t` (fast seek, low priority).
    JPEG through a pipe (a fraction of PNG's size/decode cost at this size);
    killed as soon as the worker is closed."""
    out = run_pipe(["ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
                    "-noaccurate_seek", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
                    "-an", "-sn", "-vf", "scale=w=288:h=162:force_original_aspect_ratio=decrease",
                    "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "5", "-"],
                   25, stale=stale)
    img = QImage.fromData(out) if out else None
    return img if img is not None and not img.isNull() else None


class _ThumbSig(QObject):
    done = pyqtSignal(int, int, QImage)               # worker id, bucket, frame


class ThumbWorker:
    """Cuts the video into `n` buckets and grabs one frame of each: the one you hover first, the rest in the background
    — but the background part only while `allow_fill()` says so (the video is paused): on a slower computer a
    ffmpeg running all the time next to the player is what made playback and seeking stutter."""

    def __init__(self, path: str, dur_s: float, n: int, sig: _ThumbSig, wid: int, allow_fill=None):
        self.path, self.dur, self.n, self.sig, self.wid = path, dur_s, n, sig, wid
        self.allow_fill = allow_fill
        self.cv = threading.Condition()
        self.stack: list = []
        self.seen: set = set()
        self.alive = True
        bits = max(1, (n - 1).bit_length())
        # coarse → fine order, so the whole timeline gets a rough preview early
        self.order = sorted(range(n), key=lambda i: int(format(i, f"0{bits}b")[::-1], 2))
        self.at = 0
        threading.Thread(target=self._run, daemon=True).start()

    def request(self, b: int):
        with self.cv:
            if b in self.seen:
                return
            if b in self.stack:
                self.stack.remove(b)
            self.stack.append(b)
            self.cv.notify()

    def close(self):
        with self.cv:
            self.alive = False
            self.stack.clear()
            self.cv.notify()

    def _next(self):
        """(bucket, urgent): urgent = somebody hovers it right now; None when there is nothing left to do."""
        while self.stack:
            b = self.stack.pop()
            if b not in self.seen:
                return b, True
        while self.at < len(self.order):
            b = self.order[self.at]
            if b not in self.seen:
                return b, False
            self.at += 1
        return None

    def _run(self):
        while True:
            with self.cv:
                job = self._next() if self.alive else None
                while self.alive and (job is None or (not job[1] and self.allow_fill is not None and not self.allow_fill())):
                    self.cv.wait(None if job is None else 0.7)     # nothing to do / the player is busy: look again later
                    job = self._next()
                if not self.alive:
                    return
                b = job[0]
                self.seen.add(b)
            img = thumb_image(self.path, (b + 0.5) * self.dur / self.n,
                              stale=lambda: not self.alive)
            if img is None and self.alive:
                with self.cv:
                    self.seen.discard(b)      # a failed grab may be retried on hover
            if img is not None and self.alive:
                try:
                    self.sig.done.emit(self.wid, b, img)
                except RuntimeError:
                    pass


class ThumbPopup(QWidget):
    """The little preview card (frame + time) that follows the mouse over the progress bar."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.img: QImage | None = None
        self.text = ""
        self.hide()

    def show_at(self, img: QImage | None, text: str, video: bool = True):
        self.img, self.text = img, text
        self.compact = img is None and bool(text) and not video
        self.setFixedSize(*((74, 30) if self.compact else (240 + 12, 135 + 12 + 24)))   # fixed size: the card never jumps
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = col("surface_high")
        bg.setAlpha(250)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 16, 16)
        if self.compact:                                   # music: just the time
            p.setPen(col("fg"))
            p.setFont(mono_font(11, True))
            p.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, self.text)
            return
        iw = self.width() - 12
        ih = self.height() - 12 - 24
        r = QRectF(6, 6, iw, ih)
        p.save()
        from PyQt6.QtGui import QPainterPath as _PP
        _clip = _PP(); _clip.addRoundedRect(r, 12, 12)
        p.setClipPath(_clip)      # rounded frame inside the rounded card
        p.fillRect(r, QColor("#000"))
        if self.img is not None:
            k = min(iw / self.img.width(), ih / self.img.height())          # fit the frame inside the fixed box
            tw, th = self.img.width() * k, self.img.height() * k
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(QRectF(6 + (iw - tw) / 2, 6 + (ih - th) / 2, tw, th), self.img)
        p.restore()
        p.setPen(col("fg"))
        p.setFont(mono_font(11, True))
        p.drawText(QRectF(0, self.height() - 26, self.width(), 22), Qt.AlignmentFlag.AlignCenter, self.text)


class VolBox(QWidget):
    """Mute button + a volume slider that slides out when the mouse is over it."""

    def __init__(self, btn: QWidget, slider: QSlider, reach: int = 84):
        super().__init__()
        self.reach = reach
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        h.addWidget(btn)
        h.addWidget(slider)
        self.slider = slider
        slider.setFixedWidth(0)
        self._a = QVariantAnimation(self, duration=150)
        self._a.valueChanged.connect(lambda v: slider.setFixedWidth(int(v)))
        slider.sliderReleased.connect(
            lambda: None if self.underMouse() else self._go(0))

    def collapse(self):
        if self.slider.width() > 0 and not self.slider.isSliderDown():
            self._go(0)

    def _go(self, t: int):
        self._a.stop()
        self._a.setStartValue(self.slider.width())
        self._a.setEndValue(t)
        self._a.start()

    def enterEvent(self, e):
        self._go(self.reach)

    def leaveEvent(self, e):
        if not self.slider.isSliderDown():
            self._go(0)


class ControlBar(QWidget):
    """Floating translucent control pill (4.6.0, Apple HUD × Material You):
    one rounded surface_container_high pill at ~93% alpha floating over
    the picture — no full-width slab, no gradient, no border.  Radius is
    capped at half the height (Qt renders larger radii square)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        theme.changed.connect(self.update)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = col("surface_container_high")
        bg.setAlpha(238)
        r = min(26.0, self.height() / 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), r, r)
        p.end()


class CenterIcon(QWidget):
    """Centre glyph over the video: paused play/replay disc, a brief
    play/pause flash on toggle (iOS-style), or the buffering spinner.
    One soft glass circle; scale/alpha animate, never a frame."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(76, 76)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.name = "play"
        self.spinning = False
        self._scale = 1.0
        self._alpha = 1.0
        self._angle = 0.0
        self._spin_t = None
        self._anim = QVariantAnimation(self, duration=260)
        self._anim.valueChanged.connect(self._anim_tick)
        theme.changed.connect(self.update)

    def _anim_tick(self, v):
        t = float(v)
        self._scale = 0.82 + 0.18 * t
        self._alpha = t
        self.update()

    def pop(self):
        """Flash in: grow + fade to full (page fades it out / hides)."""
        self._anim.stop()
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()
        self.show()
        self.raise_()

    def set_spinning(self, on: bool):
        if on == self.spinning:
            return
        self.spinning = on
        if on:
            from PyQt6.QtCore import QTimer
            if self._spin_t is None:
                self._spin_t = QTimer(self, interval=33)
                self._spin_t.timeout.connect(self._spin_tick)
            self._alpha = self._scale = 1.0
            self._spin_t.start()
            self.show(); self.raise_()
        elif self._spin_t is not None:
            self._spin_t.stop()
        self.update()

    def _spin_tick(self):
        self._angle = (self._angle + 11.0) % 360.0
        if self.isVisible():
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(max(0.0, min(1.0, self._alpha)))
        c = self.rect().center()
        r = (self.width() / 2 - 4) * self._scale
        bg = col("surface_container_high")
        bg.setAlpha(225)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawEllipse(QPointF(c), r, r)
        if self.spinning:
            pen = QPen(col("accent"), 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            rr = r * 0.52
            p.drawArc(QRectF(c.x() - rr, c.y() - rr, rr * 2, rr * 2),
                      int(-self._angle * 16), int(250 * 16))
            return
        isz = int(38 * self._scale)
        dx = 2 if self.name == "play" else 0
        p.drawPixmap(QPointF(c.x() - isz / 2 + dx, c.y() - isz / 2),
                     mat(self.name, col("fg"), isz))


class ElideLabel(QWidget):
    """One centred line of text that is cut with … instead of growing the layout."""

    def __init__(self, font: QFont, color_key: str, height: int, align=Qt.AlignmentFlag.AlignCenter):
        super().__init__()
        self.f, self.ck, self.text, self.align = font, color_key, "", align
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self.update)

    def set_text(self, t: str):
        self.text = t
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setFont(self.f)
        p.setPen(col(self.ck))
        p.drawText(QRectF(self.rect()), self.align | Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(self.f).elidedText(self.text, Qt.TextElideMode.ElideRight, self.width()))


class RoundPlay(QAbstractButton):
    """The one big round button of the music player."""

    def __init__(self, size: int = 72):
        super().__init__()
        self.setFixedSize(size, size)
        self.name = "play"
        self._h = 0.0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._a = QVariantAnimation(self, duration=140)
        self._a.valueChanged.connect(self._set_h)
        theme.changed.connect(self.update)

    def _set_h(self, v):
        self._h = float(v)
        self.update()

    def set_name(self, n: str):
        if n != self.name:
            self.name = n
            self.update()

    def _go(self, t: float):
        self._a.stop()
        self._a.setStartValue(self._h)
        self._a.setEndValue(t)
        self._a.start()

    def enterEvent(self, e):
        self._go(1.0)

    def leaveEvent(self, e):
        self._go(0.0)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = self.width() * 0.83 + self.width() * 0.085 * self._h
        r = QRectF((self.width() - s) / 2, (self.height() - s) / 2, s, s)
        # M3E signature: a cookie when paused (inviting), a squircle while playing
        if self.name == "pause":
            ex.fill(p, ex.squircle_path(r), col("accent"))
        else:
            ex.fill(p, ex.cookie_path(r, lobes=9, depth=0.055), col("accent"))
        ic = max(14, int(self.width() * 0.39))
        dx = 2 if self.name == "play" else 0                 # the play triangle looks centred a bit to the right
        p.drawPixmap(QPointF(r.center().x() - ic / 2 + dx, r.center().y() - ic / 2), mat(self.name, col("on_accent"), ic))


# ── music: flat surfaces, cover-tinted background (5.2.0) ──────────────
# User order: NO gradients, NO shadows anywhere in the music UI.
# The only cover influence is a slight flat tint of the background.
def _role(key: str, fallback: str = "accent") -> QColor:
    """Theme role colour with a safe fallback (system palette lacks some)."""
    return QColor(theme.q[key]) if key in theme.q else col(fallback)


def _mixc(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(int(a.red() + (b.red() - a.red()) * t),
                  int(a.green() + (b.green() - a.green()) * t),
                  int(a.blue() + (b.blue() - a.blue()) * t),
                  int(a.alpha() + (b.alpha() - a.alpha()) * t))


def _shade(c: QColor, dl: float) -> QColor:
    h, s, l, a = c.hslHueF(), c.hslSaturationF(), c.lightnessF(), c.alphaF()
    out = QColor()
    out.setHslF(max(0.0, h), s, max(0.0, min(1.0, l + dl)), a)
    return out


def cover_palette(img: QImage | None) -> tuple:
    """(primary, secondary) colours sampled from the cover, or the theme's
    primary/tertiary when there is no cover.  Sampled once per cover on a
    28×28 shrink; vibrant pixels win, greys are ignored."""
    if img is None or img.isNull():
        return col("accent"), _role("tertiary", "accent")
    small = img.scaled(28, 28, Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.FastTransformation).convertToFormat(
        QImage.Format.Format_RGB32)
    buckets: dict = {}
    for y in range(small.height()):
        for x in range(small.width()):
            c = QColor(small.pixel(x, y))
            if c.saturationF() < 0.18 or not 0.12 < c.lightnessF() < 0.88:
                continue
            key = int(c.hslHueF() * 12) % 12
            score, sr, sg, sb, n = buckets.get(key, (0.0, 0, 0, 0, 0))
            buckets[key] = (score + c.saturationF(), sr + c.red(), sg + c.green(),
                            sb + c.blue(), n + 1)
    if not buckets:
        return col("accent"), _role("tertiary", "accent")
    ranked = sorted(buckets.items(), key=lambda kv: -kv[1][0])
    def avg(b):
        _s, r, g, bl, n = b
        return QColor(r // n, g // n, bl // n)
    primary = avg(ranked[0][1])
    secondary = _role("tertiary", "accent")
    for key, b in ranked[1:]:
        if min(abs(key - ranked[0][0]), 12 - abs(key - ranked[0][0])) >= 3:
            secondary = avg(b)
            break
    return primary, secondary


class TransportPill(QAbstractButton):
    """Chunky flat transport pill (Apple proportions, Material You
    colours): primary = flat accent, tonal = flat surface-container.
    Hover lightens flat, press squishes.  No gradient, no shadow."""

    def __init__(self, icon: str, w: int, h: int, primary: bool = False, icon_size: int = 28,
                 tone: str | None = None):
        super().__init__()
        self.setFixedSize(w, h)
        self.icon_name = icon
        self.primary = primary
        self.tone = tone   # tonal pill colour role (miniplayer card differs)
        self.isize = icon_size
        self._h = 0.0
        self._p = 0.0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._ah = QVariantAnimation(self, duration=160)
        self._ah.valueChanged.connect(lambda v: self._set("_h", v))
        self._ap = QVariantAnimation(self, duration=110)
        self._ap.valueChanged.connect(lambda v: self._set("_p", v))
        theme.changed.connect(self.update)

    def _set(self, name, v):
        setattr(self, name, float(v))
        self.update()

    def _go(self, anim, target):
        anim.stop()
        anim.setStartValue(getattr(self, "_h" if anim is self._ah else "_p"))
        anim.setEndValue(target)
        anim.start()

    def set_icon(self, name: str):
        if name != self.icon_name:
            self.icon_name = name
            self.update()

    def enterEvent(self, e):
        self._go(self._ah, 1.0)

    def leaveEvent(self, e):
        self._go(self._ah, 0.0)

    def mousePressEvent(self, e):
        self._go(self._ap, 1.0)
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._go(self._ap, 0.0)
        super().mouseReleaseEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        sq = 2.0 * self._p
        r = QRectF(1 + sq, 1 + sq, self.width() - 2 - 2 * sq,
                   self.height() - 2 - 2 * sq)
        radius = r.height() / 2
        if self.primary:
            bg = _shade(col("accent"), 0.05 * self._h - 0.03 * self._p)
            fg = col("on_accent")
        elif self.tone:
            bg = _shade(_role(self.tone, "btn"), 0.04 * self._h - 0.03 * self._p)
            fg = col("on_primary_container") if self.tone == "primary_container" else col("fg")
        else:
            bg = _mixc(_role("surface_high", "btn"),
                       _role("surface_highest", "btn_hover"), self._h)
            fg = col("fg")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, radius, radius)
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(col("accent"), 2.0))
            p.drawRoundedRect(r.adjusted(-2.5, -2.5, 2.5, 2.5),
                              radius + 2.5, radius + 2.5)
        ic = self.isize
        if self.icon_name == "pause":
            bw, bh, gap = ic * 0.30, ic * 0.92, ic * 0.22
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fg)
            for sx in (-1, 1):
                x = r.center().x() + sx * (gap / 2) + (0 if sx < 0 else 0)
                x = r.center().x() - bw - gap / 2 if sx < 0 else r.center().x() + gap / 2
                p.drawRoundedRect(QRectF(x, r.center().y() - bh / 2, bw, bh), bw / 2, bw / 2)
        else:
            dx = 2 if self.icon_name == "play" else 0
            p.drawPixmap(QPointF(r.center().x() - ic / 2 + dx, r.center().y() - ic / 2),
                         mat(self.icon_name, fg, ic))


class CoverArt(QWidget):
    """Big rounded album cover, flat (5.2.0): no shadow, no lit edge,
    no shade overlay.  Placeholder is a flat container tile."""
    clicked = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.cover: QPixmap | None = None
        self.palette = (col("accent"), _role("tertiary", "accent"))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.changed.connect(self.update)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()

    def set_cover(self, img: QImage | None):
        self.cover = QPixmap.fromImage(img) if img is not None and not img.isNull() else None
        self.palette = cover_palette(img)
        self._sc_key = None
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(self.rect())
        radius = min(28.0, r.width() * 0.085)
        from PyQt6.QtGui import QPainterPath
        clip = QPainterPath()
        clip.addRoundedRect(r, radius, radius)
        p.save()
        p.setClipPath(clip)
        if self.cover:
            key = (self.cover.cacheKey(), int(r.width()), int(r.height()))
            if getattr(self, "_sc_key", None) != key:
                self._sc = self.cover.scaled(int(r.width()), int(r.height()),
                                             Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                             Qt.TransformationMode.SmoothTransformation)
                self._sc_key = key
            sc = self._sc
            p.drawPixmap(QPointF(r.left() + (r.width() - sc.width()) / 2,
                                 r.top() + (r.height() - sc.height()) / 2), sc)
        else:
            p.fillRect(r, _role("container", "btn"))
            inner = QRectF(r.center().x() - r.width() * 0.27, r.center().y() - r.width() * 0.27,
                           r.width() * 0.54, r.width() * 0.54)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col("accent"))
            p.drawEllipse(inner)
            s = int(r.width() * 0.27)
            p.drawPixmap(QPointF(r.center().x() - s / 2, r.center().y() - s / 2),
                         mat("music", col("on_accent"), s))
        p.restore()


from PyQt6.QtWidgets import (  # noqa: E402
    QLineEdit, QListWidget, QListWidgetItem, QStyledItemDelegate,
)


class _QueueRowDelegate(QStyledItemDelegate):
    ROW_H = 66

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel

    def sizeHint(self, opt, idx):
        from PyQt6.QtCore import QSize
        return QSize(opt.rect.width(), self.ROW_H)

    def paint(self, p, opt, idx):
        panel = self.panel
        path = idx.data(Qt.ItemDataRole.UserRole)
        title = idx.data(Qt.ItemDataRole.UserRole + 1) or ""
        sub = idx.data(Qt.ItemDataRole.UserRole + 2) or ""
        current = path == panel.current
        hover = bool(opt.state & opt.state.__class__.State_MouseOver)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(opt.rect).adjusted(6, 3, -6, -3)
        if current:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_role("container", "btn"))
            p.drawRoundedRect(r, 20, 20)
            bar = QRectF(r.left() + 5, r.center().y() - 14, 4, 28)
            p.setBrush(col("accent"))
            p.drawRoundedRect(bar, 2, 2)
        elif hover:
            hov = col("fg")
            hov.setAlpha(20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(hov)
            p.drawRoundedRect(r, 20, 20)
        # cover thumb / tonal tile
        tr = QRectF(r.left() + 14, r.center().y() - 24, 48, 48)
        from PyQt6.QtGui import QPainterPath
        clip = QPainterPath()
        clip.addRoundedRect(tr, 14, 14)
        pm = panel.thumbs.get(path)
        p.save()
        p.setClipPath(clip)
        if pm is not None:
            # cache the 48px scale: it used to re-smooth-scale on
            # every row paint, incl. every EQ tick (5.5.0)
            cache = getattr(panel, "_thumb48", None)
            if cache is None:
                cache = panel._thumb48 = {}
            sc = cache.get(path)
            if sc is None or sc.cacheKey() == 0:
                if len(cache) > 120:
                    cache.clear()
                sc = cache[path] = pm.scaled(
                    48, 48, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(QPointF(tr.left() + (48 - sc.width()) / 2,
                                 tr.top() + (48 - sc.height()) / 2), sc)
        else:
            hue = (hash(path) % 60 - 30) / 360.0
            base = col("accent")
            c1 = QColor()
            c1.setHslF((base.hslHueF() + hue) % 1.0, max(0.25, base.hslSaturationF() * 0.7),
                       0.42 if col("panel").lightnessF() < 0.5 else 0.72)
            p.fillRect(tr, c1)
            glyph = QColor(255, 255, 255) if c1.lightnessF() < 0.55 else col("fg")
            glyph.setAlpha(215)
            p.drawPixmap(QPointF(tr.center().x() - 11, tr.center().y() - 11),
                         mat("music", glyph, 22))
        p.restore()
        # text
        tx = tr.right() + 13
        tw = max(40, r.right() - tx - 52)
        p.setFont(ui_font(13.5, 600 if current else 500))
        p.setPen(_role("on_container", "fg") if current else col("fg"))
        p.drawText(QRectF(tx, r.top() + 9, tw, 22),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(p.font()).elidedText(title, Qt.TextElideMode.ElideRight, int(tw)))
        p.setFont(ui_font(11.5, 300))
        dim = _role("on_container", "fg") if current else col("fg_dim")
        if current:
            dim.setAlpha(190)
        p.setPen(dim)
        p.drawText(QRectF(tx, r.top() + 31, tw, 20),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(p.font()).elidedText(sub, Qt.TextElideMode.ElideRight, int(tw)))
        # equalizer bars on the playing track
        if current:
            bx = r.right() - 34
            by = r.center().y() + 9
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col("accent"))
            for i in range(3):
                if panel.playing:
                    import math
                    h = 7 + 8 * abs(math.sin(panel.eq_phase + i * 1.15))
                else:
                    h = 5.0
                p.drawRoundedRect(QRectF(bx + i * 8, by - h, 4.5, h), 2.2, 2.2)
        p.restore()


class QueuePanel(QWidget):
    """Side list beside the fullscreen player: every song in the folder,
    current highlighted with live equalizer bars, click to play, search
    filter, drag-resizable left edge, collapsible.  5.2.0 (user order):
    NO header text above the list — no "Up next", no count chip, no tab
    labels.  Lyrics (only with a .lrc/.txt sidecar) is one quiet icon
    button beside the search field."""
    track_clicked = pyqtSignal(str)
    lyric_seek = pyqtSignal(int)
    width_changed = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current = ""
        self.playing = False
        self.eq_phase = 0.0
        self.paths: list = []
        self.thumbs: dict = {}
        self._thumb_failed: set = set()
        self._thumb_sig = None
        self._lyrics: list = []          # [(ms, text)]
        self._lyric_at = -1
        self.target_w = 360
        self.setFixedWidth(0)
        self.hide()
        self.setMouseTracking(True)
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 74, 14, 18)
        v.setSpacing(10)
        self._lyrics_mode = False
        srow = QHBoxLayout()
        srow.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search in folder")
        self.search.setFixedHeight(40)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        srow.addWidget(self.search, 1)
        self.lyrics_btn = HoverButton("lyrics", 19, 40, 40, 20, bg=None)
        self.lyrics_btn.setAccessibleName("Lyrics")
        self.lyrics_btn.hide()
        self.lyrics_btn.clicked.connect(
            lambda _=False: self._set_tab(not self._lyrics_mode))
        srow.addWidget(self.lyrics_btn)
        v.addLayout(srow)
        self.list = QListWidget()
        self.list.setItemDelegate(_QueueRowDelegate(self))
        self.list.setMouseTracking(True)
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setFrameShape(QListWidget.Shape.NoFrame)
        self.list.itemClicked.connect(
            lambda it: self.track_clicked.emit(it.data(Qt.ItemDataRole.UserRole)))
        self.list.verticalScrollBar().valueChanged.connect(lambda _v: self._want_visible_thumbs())
        v.addWidget(self.list, 1)
        self.lyric_list = QListWidget()
        self.lyric_list.setFrameShape(QListWidget.Shape.NoFrame)
        self.lyric_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.lyric_list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.lyric_list.hide()
        self.lyric_list.itemClicked.connect(
            lambda it: self.lyric_seek.emit(int(it.data(Qt.ItemDataRole.UserRole) or 0)))
        v.addWidget(self.lyric_list, 1)
        self._anim = QVariantAnimation(self, duration=260)
        from PyQt6.QtCore import QEasingCurve
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(lambda x: self.setFixedWidth(int(x)))
        self._anim.finished.connect(self._anim_done)
        self._want_open = False
        from PyQt6.QtCore import QTimer
        self._eq_t = QTimer(self, interval=90)
        self._eq_t.timeout.connect(self._eq_tick)
        theme.changed.connect(self._style)
        self._style()

    def _style(self):
        self.search.setStyleSheet(
            f"QLineEdit{{background:{theme.c['panel']}; color:{theme.c['fg']};"
            " border:none; border-radius:20px; padding:0 16px;}"
            f"QLineEdit:focus{{background:{theme.c.get('surface_highest', theme.c['btn_hover'])};}}")
        self.lyrics_btn.fgkey = "accent" if self._lyrics_mode else "fg"
        self.lyrics_btn.update()
        for lw in (self.list, self.lyric_list):
            lw.setStyleSheet(
                "QListWidget{background:transparent; border:none; outline:none;}"
                "QListWidget::item{background:transparent; border:none;}")
        self.update()

    def _set_tab(self, lyrics: bool):
        self._lyrics_mode = lyrics
        self.list.setVisible(not lyrics)
        self.search.setVisible(not lyrics)
        self.lyric_list.setVisible(lyrics)
        self._style()

    # ── data ──
    def set_queue(self, paths: list, current: str, titles: dict | None = None):
        titles = titles or {}
        if paths != self.paths:
            self.paths = list(paths)
            self.list.clear()
            import os
            from pathlib import Path as _P
            for pth in self.paths:
                it = QListWidgetItem()
                it.setData(Qt.ItemDataRole.UserRole, pth)
                it.setData(Qt.ItemDataRole.UserRole + 1,
                           titles.get(pth, _P(pth).stem))
                ext = _P(pth).suffix.lstrip(".").upper()
                try:
                    mb = os.path.getsize(pth) / 1048576
                    sub = f"{ext} · {mb:.1f} MB" if mb >= 0.1 else ext
                except OSError:
                    sub = ext
                it.setData(Qt.ItemDataRole.UserRole + 2, sub)
                from PyQt6.QtCore import QSize as _QS
                it.setSizeHint(_QS(10, _QueueRowDelegate.ROW_H))
                self.list.addItem(it)
            self._filter(self.search.text())
            self._want_visible_thumbs()
        self.set_current(current)

    def set_current(self, path: str, title: str = "", artist: str = ""):
        self.current = path
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == path:
                if title:
                    it.setData(Qt.ItemDataRole.UserRole + 1, title)
                if artist:
                    it.setData(Qt.ItemDataRole.UserRole + 2, artist)
                self.list.scrollToItem(it, QListWidget.ScrollHint.PositionAtCenter)
                break
        self.list.viewport().update()

    def set_playing(self, on: bool):
        self.playing = on
        if on and self.isVisible() and self.width() > 40:
            self._eq_t.start()
        else:
            self._eq_t.stop()
        self.list.viewport().update()

    def _eq_tick(self):
        self.eq_phase += 0.55
        if not self.isVisible():
            return
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == self.current and not it.isHidden():
                self.list.viewport().update(self.list.visualItemRect(it))
                return

    def _filter(self, text: str):
        q = text.strip().lower()
        shown = 0
        for i in range(self.list.count()):
            it = self.list.item(i)
            hay = (it.data(Qt.ItemDataRole.UserRole + 1) or "").lower()
            hide = bool(q) and q not in hay
            it.setHidden(hide)
            shown += 0 if hide else 1
        return shown

    # ── cover thumbs, bounded ──
    def _want_visible_thumbs(self):
        if self.width() < 40 or not self.paths:
            return
        from dasma.files.thumbnails import ThumbJob, ThumbSignals, submit
        if self._thumb_sig is None:
            self._thumb_sig = ThumbSignals()
            self._thumb_sig.done.connect(self._thumb_done)
        first = self.list.indexAt(self.list.viewport().rect().topLeft()).row()
        first = max(0, first - 2)
        for i in range(first, min(self.list.count(), first + 18)):
            pth = self.list.item(i).data(Qt.ItemDataRole.UserRole)
            if pth in self.thumbs or pth in self._thumb_failed:
                continue
            self._thumb_failed.add(pth)          # mark in-flight; cleared on success
            submit(ThumbJob(pth, "audio", self._thumb_sig,
                            alive=lambda: self.isVisible(), size=128))

    def _thumb_done(self, path: str, img):
        if img is None or img.isNull():
            return
        self._thumb_failed.discard(path)
        if len(self.thumbs) > 100:
            self.thumbs.pop(next(iter(self.thumbs)))
        self.thumbs[path] = QPixmap.fromImage(img)
        self.list.viewport().update()

    # ── lyrics ──
    def set_lyrics(self, lines: list):
        self._lyrics = lines
        self._lyric_at = -1
        self.lyric_list.clear()
        for ms, text in lines:
            it = QListWidgetItem(text or "♪")
            it.setData(Qt.ItemDataRole.UserRole, ms)
            from PyQt6.QtCore import QSize as _QS2
            it.setSizeHint(_QS2(10, 40))
            self.lyric_list.addItem(it)
        self.lyrics_btn.setVisible(bool(lines))
        if not lines and self._lyrics_mode:
            self._set_tab(False)
        self._style_lyrics()

    def _style_lyrics(self):
        for i in range(self.lyric_list.count()):
            it = self.lyric_list.item(i)
            on = i == self._lyric_at
            it.setFont(display_font(15, 600) if on else ui_font(13.5, 300))
            it.setForeground(col("accent") if on else col("fg_dim"))

    def set_pos_ms(self, pos: int):
        if not self._lyrics:
            return
        at = -1
        for i, (ms, _t) in enumerate(self._lyrics):
            if ms <= pos:
                at = i
            else:
                break
        if at != self._lyric_at:
            self._lyric_at = at
            self._style_lyrics()
            if at >= 0 and self._lyrics_mode:
                self.lyric_list.scrollToItem(self.lyric_list.item(at),
                                             QListWidget.ScrollHint.PositionAtCenter)

    # ── open / close / resize ──
    @property
    def is_open(self) -> bool:
        return self._want_open

    def _clamp_w(self, w: int) -> int:
        par = self.parentWidget()
        cap = 540
        if par is not None and par.width() > 40:
            cap = max(240, min(540, par.width() - 430))
        return max(240, min(cap, w))

    def set_open(self, on: bool, animate: bool = True):
        self._want_open = on
        self.target_w = self._clamp_w(self.target_w)
        if on:
            self.show()
            self._want_visible_thumbs()
            if self.playing:
                self._eq_t.start()
        self._anim.stop()
        self._anim.setStartValue(self.width())
        self._anim.setEndValue(self.target_w if on else 0)
        if animate:
            self._anim.start()
        else:
            self.setFixedWidth(self.target_w if on else 0)
            self._anim_done()

    def _anim_done(self):
        if not self._want_open:
            self.hide()
            self._eq_t.stop()
        else:
            self._want_visible_thumbs()
            if self.current:
                self.set_current(self.current)

    def mousePressEvent(self, e):
        if e.position().x() <= 7 and self._want_open:
            self._drag_x = e.globalPosition().x()
            self._drag_w = self.width()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if getattr(self, "_drag_x", None) is not None:
            w = int(self._drag_w - (e.globalPosition().x() - self._drag_x))
            w = self._clamp_w(w)
            self.target_w = w
            self.setFixedWidth(w)
            e.accept()
            return
        self.setCursor(Qt.CursorShape.SizeHorCursor if e.position().x() <= 7
                       else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if getattr(self, "_drag_x", None) is not None:
            self._drag_x = None
            self.width_changed.emit(self.target_w)
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # flat card (5.2.0): one solid surface tone, no gradient/shadow
        r = QRectF(10, 62, max(0, self.width() - 22), max(0, self.height() - 78))
        if r.width() > 30:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_role("surface_high", "btn"))
            p.drawRoundedRect(r, 28, 28)
            # resize grip
            grip = col("fg")
            grip.setAlpha(70)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grip)
            p.drawRoundedRect(QRectF(3, self.height() / 2 - 26, 4, 52), 2, 2)


class AudioPanel(QWidget):
    """Music player (5.2.0, Apple-researched, user-corrected): flat
    flat theme background (never recoloured by the cover), big rounded cover,
    left-aligned title/artist, slim STRAIGHT scrubber with times under
    its ends, transport with shuffle/repeat flanking prev/play/next
    (Apple Now Playing), one flat secondary pill (speed · volume ·
    queue · fullscreen), folder queue list beside it.  No gradients,
    no shadows, no format chip, no extra labels."""
    COLW = 560
    queue_toggled = pyqtSignal(bool)

    def __init__(self, page: "MediaPage"):
        super().__init__()
        self.page = page
        self.setMouseTracking(True)
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        centre = QWidget()
        centre.setMouseTracking(True)
        v = QVBoxLayout(centre)
        v.setContentsMargins(36, 56, 36, 30)
        v.setSpacing(0)
        v.addStretch(1)
        self.cover = CoverArt()
        v.addWidget(self.cover, 0, Qt.AlignmentFlag.AlignHCenter)
        from PyQt6.QtWidgets import QSpacerItem, QSizePolicy as _SP
        self._sp_cover = QSpacerItem(0, 26, _SP.Policy.Minimum, _SP.Policy.Fixed)
        v.addItem(self._sp_cover)
        colw = QWidget()
        colw.setMaximumWidth(self.COLW)
        colw.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        cv = QVBoxLayout(colw)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        self.title = ElideLabel(display_font(27, 600), "fg", 40,
                                Qt.AlignmentFlag.AlignLeft)
        cv.addWidget(self.title)
        self.artist = ElideLabel(ui_font(14.5, 300), "fg_dim", 26,
                                 Qt.AlignmentFlag.AlignLeft)
        cv.addWidget(self.artist)
        from PyQt6.QtWidgets import QSpacerItem as _SI, QSizePolicy as _SP2
        self._sp_seek = _SI(0, 20, _SP2.Policy.Minimum, _SP2.Policy.Fixed)
        cv.addItem(self._sp_seek)
        self.seek = SeekBar()
        self.seek.setFixedHeight(24)
        cv.addWidget(self.seek)
        trow_t = QHBoxLayout()
        trow_t.setContentsMargins(8, 0, 8, 0)
        self.cur = QLabel("0:00")
        self.tot = QLabel("0:00")
        for lb in (self.cur, self.tot):
            lb.setFont(mono_font(11.5, True))
            lb.setObjectName("tsub")
            lb.setStyleSheet("background:transparent;")
        self.cur.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.tot.setAlignment(Qt.AlignmentFlag.AlignRight)
        trow_t.addWidget(self.cur)
        trow_t.addStretch(1)
        trow_t.addWidget(self.tot)
        cv.addLayout(trow_t)
        from PyQt6.QtWidgets import QSpacerItem as _SI3, QSizePolicy as _SP3
        self._sp_trans = _SI3(0, 14, _SP3.Policy.Minimum, _SP3.Policy.Fixed)
        cv.addItem(self._sp_trans)
        # Apple transport: shuffle · prev · play · next · repeat, one line
        trow2 = QHBoxLayout()
        trow2.setSpacing(14)
        trow2.addStretch(1)
        self.shuffle = HoverButton("shuffle", 20, 46, 46, 23, bg=None)
        self.shuffle.setAccessibleName("Shuffle the folder  (S)")
        trow2.addWidget(self.shuffle, 0, Qt.AlignmentFlag.AlignVCenter)
        self.prev = TransportPill("skip_previous", 92, 72, icon_size=30)
        self.prev.setAccessibleName("Previous track  (Shift+P)")
        self.play = TransportPill("play", 128, 72, primary=True, icon_size=34)
        self.play.setAccessibleName("Play / pause  (Space)")
        self.next = TransportPill("skip_next", 92, 72, icon_size=30)
        self.next.setAccessibleName("Next track  (Shift+N)")
        for w in (self.prev, self.play, self.next):
            trow2.addWidget(w)
        self.loop = HoverButton("repeat", 20, 46, 46, 23, bg=None)
        self.loop.setAccessibleName("Loop this track")
        trow2.addWidget(self.loop, 0, Qt.AlignmentFlag.AlignVCenter)
        trow2.addStretch(1)
        cv.addLayout(trow2)
        from PyQt6.QtWidgets import QSpacerItem as _SI4, QSizePolicy as _SP4
        self._sp_sec = _SI4(0, 16, _SP4.Policy.Minimum, _SP4.Policy.Fixed)
        cv.addItem(self._sp_sec)
        # secondary tonal pill row
        self.secondary = _SecondaryBar(self)
        cv.addWidget(self.secondary, 0, Qt.AlignmentFlag.AlignHCenter)
        v.addWidget(self._centred(colw))
        v.addStretch(1)
        root.addWidget(centre, 1)
        self.queue = QueuePanel(self)
        root.addWidget(self.queue)
        # secondary controls (same names the page wires)
        self.speed = self.secondary.speed
        self.vbtn = self.secondary.vbtn
        self.vol = self.secondary.vol
        self.volbox = self.secondary.volbox
        self.queue_btn = self.secondary.queue_btn
        self.fs_btn = self.secondary.fs_btn
        self.queue_btn.clicked.connect(lambda _=False: self.toggle_queue())
        theme.changed.connect(self.update)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._centre_v = v
        self._colw = colw

    @staticmethod
    def _centred(w: QWidget) -> QWidget:
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addStretch(1)
        h.addWidget(w, 1000)
        h.addStretch(1)
        return row

    def toggle_queue(self, on: bool | None = None):
        want = (not self.queue.is_open) if on is None else on
        if want and self.width() < 760:
            want = self.width() >= 620
        self.queue.set_open(want)
        self.queue_btn.fgkey = "accent" if want else "fg"
        self.queue_btn.update()
        self.queue_toggled.emit(want)

    def set_fullscreen(self, on: bool):
        self.fs_btn.set_icon("fullscreen_exit" if on else "fullscreen")
        if on and self.width() >= 900:
            self.toggle_queue(True)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.queue.is_open:
            if self.width() < 700:
                self.toggle_queue(False)
            elif self.queue.target_w > self.queue._clamp_w(self.queue.target_w):
                self.queue.target_w = self.queue._clamp_w(self.queue.target_w)
                if self.queue.width() > self.queue.target_w:
                    self.queue.setFixedWidth(self.queue.target_w)
        avail_w = self.width() - (self.queue.width() if self.queue.is_open else 0)
        # compact short-height mode: margins/spacers/title shrink so
        # transport+secondary stay inside (5.5.0 audit: at 460x340
        # they were pushed off the bottom, overlapping each other)
        h = self.height()
        compact = h < 560
        if compact != getattr(self, "_compact", None):
            self._compact = compact
            self._centre_v.setContentsMargins(24, 60, 24, 12) if compact \
                else self._centre_v.setContentsMargins(36, 56, 36, 30)
            for sp, big, small in ((self._sp_cover, 26, 10), (self._sp_seek, 20, 8),
                                   (self._sp_trans, 14, 6), (self._sp_sec, 16, 8)):
                from PyQt6.QtWidgets import QSizePolicy as _SPx
                sp.changeSize(0, small if compact else big,
                              _SPx.Policy.Minimum, _SPx.Policy.Fixed)
            self.title.setFixedHeight(32 if compact else 40)
            self.artist.setVisible(not (h < 420))
            self.artist.setFixedHeight(20 if compact else 26)
            self.secondary.setFixedHeight(48 if compact else 54)
            self.title.f = display_font(21 if compact else 27, 600)
            self._centre_v.invalidate()
        self.artist.setVisible(not (h < 420))
        # transport scales down in narrow/short panels instead of
        # overlapping its neighbours
        s = max(0.52, min(1.0, (avail_w - 128) / 404, h / 640))
        # cover must leave room for title/seek/transport/secondary
        budget = h - (246 + 72 * s if compact else 400)
        side = int(max(64, min(430, h * 0.46, avail_w * 0.62, budget)))
        side = max(56, side // 8 * 8)      # quantize: no cover rescale per resize px
        if self.cover.width() != side:
            self.cover.setFixedSize(side, side)
        if abs(s - getattr(self, "_tscale", 1.0)) > 0.02:
            self._tscale = s
            self.play.setFixedSize(int(128 * s), int(72 * s))
            self.play.isize = int(34 * s)
            for b in (self.prev, self.next):
                b.setFixedSize(int(92 * s), int(72 * s))
                b.isize = int(30 * s)
            for b in (self.shuffle, self.loop):
                b.setFixedSize(int(46 * s), int(46 * s))

    def set_meta(self, title: str, artist: str = "", cover: QImage | None = None):
        self.title.set_text(title)
        self.artist.set_text(artist)
        self.cover.set_cover(cover)
        self.update()

    def set_playing(self, on: bool, ended: bool = False):
        self.play.set_icon("pause" if on else ("replay" if ended else "play"))
        self.queue.set_playing(on)

    def paintEvent(self, _):
        # Flat theme background (5.3.0): never recoloured by the cover.
        # The cover is distinct rounded artwork; in the miniplayer its
        # edge blends into this same flat background.
        p = QPainter(self)
        p.fillRect(self.rect(), col("panel"))


class _SecondaryBar(QWidget):
    """One flat tonal pill: speed · volume · queue · fullscreen.
    (Shuffle/repeat flank the transport, Apple-style.)"""

    def __init__(self, panel: AudioPanel):
        super().__init__()
        self.setFixedHeight(54)

        def hb(icon, tip, size=20, w=46):
            b = HoverButton(icon, size, w, 44, 22, bg=None)
            b.setAccessibleName(tip)
            return b
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 5, 12, 5)
        h.setSpacing(2)
        self.speed = qbtn("1×")
        self.speed.setMinimumWidth(54)
        self.speed.setFixedHeight(38)
        self.speed.setAccessibleName("Playback speed")
        self.speed.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # keyboard reachable (5.2.0)
        self.vbtn = hb("volume", "Mute  (M)", 21)
        self.vol = QSlider(Qt.Orientation.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(100)
        self.vol.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.vol.setAccessibleName("Volume")
        self.volbox = VolBox(self.vbtn, self.vol, reach=76)
        self.queue_btn = hb("queue", "Folder queue  (Q)")
        self.fs_btn = hb("fullscreen", "Full screen  (F)")
        for w in (self.speed, self.volbox, self.queue_btn, self.fs_btn):
            h.addWidget(w)
        self._style_speed()
        theme.changed.connect(self._style_speed)
        theme.changed.connect(self.update)

    def _style_speed(self):
        self.speed.setStyleSheet(
            f"QPushButton{{background:{theme.c.get('container', theme.c['btn'])}; color:{theme.c.get('on_container', theme.c['fg'])};"
            " border:none; border-radius:19px; padding:0 14px; font-weight:600;}"
            f"QPushButton:hover{{background:{theme.c['accent']}; color:{theme.c['on_accent']};}}")

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_role("surface_high", "btn"))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)



def fit_geometry(iw: int, ih: int, W: int, H: int):
    """Biggest iw×ih picture that fits W×H whole device pixels, and where to put it so it is centred.
    Returns (scale, target_w, target_h, x, y)."""
    s = min(W / iw, H / ih)
    tw = min(W, max(1, round(iw * s)))
    th = min(H, max(1, round(ih * s)))
    return s, tw, th, (W - tw) // 2, (H - th) // 2


class VideoCanvas(QWidget):
    """Paints the video itself.  A new frame is converted only when the previous one has been painted, so a
    4K / 60 fps file never builds up a backlog: late frames are simply skipped.

    Quality: the picture is placed on whole *device* pixels (no half-pixel blur, also on HiDPI screens).  When it
    is shown smaller than the file it is shrunk with an area-averaging filter (no aliasing / shimmering); when it
    is shown bigger it is smoothly interpolated.  Nearest-neighbour scaling is never used.  If shrinking a huge
    frame is too slow while playing, it temporarily falls back to the cheaper bilinear path (paused = always best)."""
    BUDGET = 0.030                           # seconds a playing frame may spend on the high-quality shrink

    def __init__(self, page: "MediaPage"):
        super().__init__()
        self.page = page
        self.img: QImage | None = None
        self.poster: QImage | None = None    # shown until the first real frame arrives (no black flash)
        self.ready = True                    # True = the last picture was painted, take the next frame
        self.sharp = True                    # True = paused (always the best filter); False = playing (time-limited)
        self._fit_key = None                 # cache of the shrunk picture: repaints (overlay, resize) cost nothing
        self._fit_img: QImage | None = None
        self._cost = 0.0                     # how long the last high-quality shrink took
        self.fill = False                    # Z: fill/crop the stage instead of letterbox-fit
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._resizing = False
        from PyQt6.QtCore import QTimer as _QT
        self._settle_t = _QT(self, singleShot=True, interval=140)
        self._settle_t.timeout.connect(self._settled)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._resizing = True
        self._settle_t.start()

    def _settled(self):
        self._resizing = False
        self._fit_key = None          # repaint once at full quality
        self.update()

    def set_image(self, img: QImage | None):
        self.img = fast_img(img) if img is not None and not img.isNull() else None
        if self.img is not None:
            self.poster = None
        self.update()

    def set_poster(self, img: QImage | None):
        if self.img is None and img is not None and not img.isNull():
            self.poster = fast_img(img)
            self.update()

    def clear(self):
        self.img = None
        self.poster = None
        self._fit_key = self._fit_img = None
        self._cost = 0.0
        self.ready = True
        self.update()

    def _shrunk(self, img: QImage, tw: int, th: int) -> QImage:
        # smooth only when paused AND settled; while playing or while
        # the window is being dragged, bilinear keeps frames flowing
        # (smooth shrink per resize step starved fades, 5.5.0 audit)
        smooth = self.sharp and not self._resizing
        key = (img.cacheKey(), tw, th, smooth)
        if key != self._fit_key:
            t0 = time.perf_counter()
            self._fit_img = img.scaled(
                tw, th, Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation if smooth
                else Qt.TransformationMode.FastTransformation)
            self._fit_key = key
            self._cost = time.perf_counter() - t0
        return self._fit_img

    def paintEvent(self, _):
        # frameless (4.3.0): black letterbox runs edge-to-edge, square —
        # no rounded rectangle framing the video
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#000"))
        img = self.img if self.img is not None else self.poster
        if img is not None and not img.isNull():
            dpr = self.devicePixelRatioF()
            W, H = max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr))
            if self.fill:
                s = max(W / img.width(), H / img.height())
                tw, th = max(W, round(img.width() * s)), max(H, round(img.height() * s))
                x, y = (W - tw) // 2, (H - th) // 2
            else:
                s, tw, th, x, y = fit_geometry(img.width(), img.height(), W, H)
            p.save()
            p.scale(1 / dpr, 1 / dpr)                          # from here on 1 unit = 1 real screen pixel
            if tw == img.width() and th == img.height():
                p.drawImage(x, y, img)                         # exact size: copied 1:1, nothing is resampled
            elif s < 1:
                if self.sharp or self._cost < self.BUDGET:
                    p.drawImage(x, y, self._shrunk(img, tw, th))
                else:
                    self._cost *= 0.98                         # too slow while playing: bilinear now, retry soon
                    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                    p.drawImage(QRect(x, y, tw, th), img)
            else:
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                p.drawImage(QRect(x, y, tw, th), img)
            p.restore()
        self.ready = True


class PlayerStage(QWidget):
    """Video / cover area with the floating control pill, centre glyph,
    subtitle overlay, feedback chip and error card laid over it.
    Frameless: the picture runs edge-to-edge; only pills float."""

    BAR_H = 96
    BAR_MAX_W = 1040               # sized to content, centred in the stage (D23)
    BAR_MARGIN = 18

    def __init__(self, page: "MediaPage"):
        super().__init__()
        self.page = page
        self.setMouseTracking(True)
        self.setMinimumHeight(220)
        self.stack = QStackedWidget(self)
        self.stack.setMouseTracking(True)
        self.bar = ControlBar(self)
        self.bar.setMouseTracking(True)
        self.center = CenterIcon(self)
        self.center.hide()
        self.subs = SubtitleOverlay(self)
        self.flash = FlashChip(self)
        self.error = ErrorCard(self)
        self.error.hide()
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def bar_geometry(self):
        w = max(200, min(self.BAR_MAX_W, self.width() - 2 * self.BAR_MARGIN,
                         max(200, self.width() - 16)))
        return ((self.width() - w) // 2,
                self.height() - self.BAR_H - self.BAR_MARGIN, w, self.BAR_H)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.relayout()

    def relayout(self):
        self.stack.setGeometry(self.rect())
        bx, by, bw, bh = self.bar_geometry()
        self.bar.setGeometry(bx, by, bw, bh)
        self.center.move((self.width() - self.center.width()) // 2,
                         (self.height() - self.center.height()) // 2 - 16)
        if self.subs.text:
            self.subs._fit()          # width follows the stage on shrink
        self.subs.place(self.width(), by if self.bar.isVisible() else self.height() - 24)
        self.flash.place(self.width(), by)
        self.error.place(self.width(), self.height())
        for w in (self.subs, self.bar, self.flash, self.center, self.error):
            w.raise_()
        if hasattr(self.page, "_stage_resized"):
            self.page._stage_resized(bw)

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(),
                   QColor("#000") if self.page.is_video else solid("panel"))


class SubtitleOverlay(QWidget):
    """Subtitle text over the video: centred lines on a soft dark pill,
    sitting just above the control pill.  Transparent to the mouse.
    Size steps S/M/L (persisted by the page)."""
    SIZES = (15, 18, 22)

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.text = ""
        self.size_i = 1
        self._bottom = 0
        self.hide()
        theme.changed.connect(self.update)

    def set_text(self, text: str):
        if text != self.text:
            self.text = text
            self.setVisible(bool(text))
            self._fit()
            self.update()

    def set_size(self, i: int):
        self.size_i = max(0, min(len(self.SIZES) - 1, i))
        self._fit()
        self.update()

    def _font(self):
        return ui_font(self.SIZES[self.size_i], 600)

    def _fit(self):
        if not self.text:
            return
        fm = QFontMetrics(self._font())
        lines = self.text.splitlines()[:3]
        w = max(fm.horizontalAdvance(ln) for ln in lines) + 28
        h = fm.height() * len(lines) + 14
        parent_w = self.parentWidget().width() if self.parentWidget() else w
        w = min(w, max(160, parent_w - 48))
        self.setFixedSize(w, h)
        self.place(parent_w, self._bottom)

    def place(self, stage_w: int, bottom_y: int):
        self._bottom = bottom_y
        self.move((stage_w - self.width()) // 2, max(8, bottom_y - self.height() - 12))

    def paintEvent(self, _):
        if not self.text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = QColor(0, 0, 0, 168)
        r = min(14.0, self.height() / 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), r, r)
        p.setFont(self._font())
        p.setPen(QColor("#ffffff"))
        p.drawText(QRectF(self.rect()).adjusted(10, 4, -10, -4),
                   Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.text)


class FlashChip(QWidget):
    """Small fading feedback pill (speed, volume, ±10s, resumed…) above
    the control pill.  Text only, compact, mouse-transparent."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.text = ""
        self._alpha = 0.0
        self._bottom = 0
        self._anim = QVariantAnimation(self, duration=180)
        self._anim.valueChanged.connect(lambda v: (setattr(self, "_alpha", float(v)), self.update()))
        self._hold = None
        self.hide()
        theme.changed.connect(self.update)

    def show_text(self, text: str, hold_ms: int = 900):
        from PyQt6.QtCore import QTimer
        self.text = text
        fm = QFontMetrics(ui_font(13, 600))
        self.setFixedSize(fm.horizontalAdvance(text) + 30, 34)
        if self.parentWidget() is not None:
            self.place(self.parentWidget().width(), self._bottom)
        self.show()
        self.raise_()
        self._anim.stop()
        self._anim.setStartValue(self._alpha)
        self._anim.setEndValue(1.0)
        self._anim.start()
        if self._hold is None:
            self._hold = QTimer(self, singleShot=True)
            self._hold.timeout.connect(self._fade_out)
        self._hold.start(hold_ms)

    def _fade_out(self):
        self._anim.stop()
        self._anim.setStartValue(self._alpha)
        self._anim.setEndValue(0.0)
        self._anim.start()
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(200, lambda: self.hide() if self._alpha <= 0.01 else None)

    def place(self, stage_w: int, bottom_y: int):
        self._bottom = bottom_y
        self.move((stage_w - self.width()) // 2, max(8, bottom_y - self.height() - 14))

    def paintEvent(self, _):
        if not self.text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(max(0.0, min(1.0, self._alpha)))
        bg = col("surface_container_high")
        bg.setAlpha(240)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        r = self.height() / 2
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), r, r)
        p.setFont(ui_font(13, 600))
        p.setPen(col("fg"))
        p.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, self.text)


class ErrorCard(QWidget):
    """Compact centred card when a file cannot play: what happened, and
    the two useful exits (retry, open with the default app).  Replaces
    the old toast-over-black.  Buttons are wired by the page."""
    retry = pyqtSignal()
    open_external = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        self.title = ElideLabel(display_font(17, 600), "fg", 26)
        self.detail = ElideLabel(ui_font(12.5), "fg_dim", 20)
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 18, 22, 18)
        v.setSpacing(4)
        v.addWidget(self.title)
        v.addWidget(self.detail)
        v.addSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        self.b_retry = qbtn("Retry")
        self.b_open = qbtn("Open with default app")
        for b in (self.b_retry, self.b_open):
            b.setFixedHeight(36)
            b.setAccessibleName(b.text())
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        self.b_retry.clicked.connect(lambda _=False: self.retry.emit())
        self.b_open.clicked.connect(lambda _=False: self.open_external.emit())
        self.setFixedSize(420, 148)
        theme.changed.connect(self._style)
        self._style()

    def _style(self):
        for b, primary in ((self.b_retry, True), (self.b_open, False)):
            bg = theme.c["accent"] if primary else theme.c["container"]
            fg = theme.c["on_accent"] if primary else theme.c["on_container"]
            b.setStyleSheet(
                f"QPushButton{{background:{bg}; color:{fg}; border:none;"
                " border-radius:18px; padding:0 16px; font-weight:600;}"
                f"QPushButton:hover{{background:{theme.c['btn_hover']}; color:{theme.c['fg']};}}")
        self.update()

    def show_error(self, title: str, detail: str):
        self.title.set_text(title)
        self.detail.set_text(detail)
        self.show()
        self.raise_()
        if self.parentWidget() is not None:
            self.place(self.parentWidget().width(), self.parentWidget().height())

    def place(self, stage_w: int, stage_h: int):
        w = min(420, max(280, stage_w - 48))
        if w != self.width():
            self.setFixedSize(w, 148)
        self.move((stage_w - self.width()) // 2, (stage_h - self.height()) // 2 - 16)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = col("surface_container_high")
        bg.setAlpha(246)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 24, 24)
