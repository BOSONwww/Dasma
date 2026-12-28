"""The small players in the corner of the folder view.

Contains: MiniPlayer (music: queue, shuffle, previous / next / stop), MiniVideo (picture-in-picture: the video
keeps playing in the corner while you browse) and MiniBar (its controls).
Send this file for: anything about the corner players.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtCore import QPointF, QRectF, QSettings, Qt
from PyQt6.QtGui import (  # gradient: video scrim + cover-edge blend only
    QBrush, QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPixmap,
)
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from dasma.config import APP_ID
from dasma.core import multimedia as mm
from dasma.core.formatting import fmt_ms
from dasma.quicklook.media_widgets import (
    ElideLabel, RoundPlay, SeekBar, TransportPill, _role,
)
from dasma.style import expressive as ex
from dasma.style.theme import col, display_font, mono_font, theme, ui_font
from dasma.widgets.buttons import HoverButton
from dasma.widgets.cornerstack import ORDER_PLAYER, ORDER_VIDEO, corner_stack

if TYPE_CHECKING:  # only for readers / IDEs — never runs, so it cannot create import cycles
    from dasma.quicklook.media_page import MediaPage
    from dasma.ui.window import FileManager


# ── the overlay ─────────────────────────────────────────────────────────────
class _MiniTitle(QWidget):
    """Track title over up to two lines, second line elided — long
    titles wrap like the reference instead of truncating mid-word."""

    def __init__(self, font):
        super().__init__()
        self.f, self.text = font, ""
        self.setFixedHeight(40)
        theme.changed.connect(self.update)

    def set_text(self, t):
        self.text = t or ""
        self.update()

    def paintEvent(self, _):
        from PyQt6.QtGui import QFontMetrics, QTextLayout
        p = QPainter(self)
        p.setFont(self.f)
        p.setPen(col("on_surface"))
        fm = QFontMetrics(self.f)
        layout = QTextLayout(self.text, self.f)
        layout.beginLayout()
        y = 0.0
        for i in range(2):
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(self.width())
            if i == 1 and layout.createLine().isValid():
                rest = self.text[line.textStart():]
                p.drawText(0, int(y + fm.ascent()),
                           fm.elidedText(rest, Qt.TextElideMode.ElideRight, self.width()))
                break
            line.draw(p, QPointF(0, y))
            y += fm.lineSpacing()
        layout.endLayout()
        p.end()


SNAP = 18          # magnetic snap distance to panel edges
EDGE = 9           # resize grab zone on card edges


class _FreeCard:
    """Drag to move, drag an edge/corner to resize (5.4.0).

    The PiP/miniplayer used to be pinned to the corner stack.  Now a
    press on the card body (not a button/seek) drags it anywhere in
    the panel; edges/corners resize it.  Near a panel edge it snaps
    magnetically (16px margin, mirroring the corner stack).  Position
    and size persist per card; until the user first drags, the card
    lives in the corner stack exactly as before.  A drag past the
    threshold suppresses the click that would toggle playback."""

    pip_key = "pip"
    min_w, max_w = 260, 640
    min_h, max_h = 110, 260

    def _free_init(self):
        self._drag = None        # (mode, start_global, start_geom)
        self._dragged = False
        self.setMouseTracking(True)

    # geometry hooks subclasses override for aspect-locked resize
    def _apply_size(self, w, h):
        self.setFixedSize(int(w), int(h))

    def _size_for_drag(self, w, h, mode=None):
        panel = self.parentWidget()
        cap_w = self.max_w
        cap_h = self.max_h
        if panel is not None and panel.width() > 40:
            cap_w = min(cap_w, max(220, panel.width() - 16))
            cap_h = min(cap_h, max(96, panel.height() - 16))
        return (max(min(self.min_w, cap_w), min(cap_w, w)),
                max(min(self.min_h, cap_h), min(cap_h, h)))

    def _edge_at(self, pos):
        x, y, w, h = pos.x(), pos.y(), self.width(), self.height()
        ex = "l" if x <= EDGE else ("r" if x >= w - EDGE else "")
        ey = "t" if y <= EDGE else ("b" if y >= h - EDGE else "")
        return ey + ex

    _CURSORS = {"l": Qt.CursorShape.SizeHorCursor, "r": Qt.CursorShape.SizeHorCursor,
                "t": Qt.CursorShape.SizeVerCursor, "b": Qt.CursorShape.SizeVerCursor,
                "tl": Qt.CursorShape.SizeFDiagCursor, "br": Qt.CursorShape.SizeFDiagCursor,
                "tr": Qt.CursorShape.SizeBDiagCursor, "bl": Qt.CursorShape.SizeBDiagCursor}

    def _free_press(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return False
        edge = self._edge_at(e.position().toPoint())
        self._drag = (edge or "move", e.globalPosition().toPoint(),
                      self.geometry())
        self._dragged = False
        return True

    def _free_move(self, e):
        if self._drag is None:
            edge = self._edge_at(e.position().toPoint())
            self.setCursor(self._CURSORS.get(edge, Qt.CursorShape.OpenHandCursor))
            return False
        mode, start, geom = self._drag
        d = e.globalPosition().toPoint() - start
        if not self._dragged and d.manhattanLength() < 5:
            return True
        self._dragged = True
        self.setProperty("corner_free", True)
        panel = self.parentWidget()
        if mode == "move":
            x, y = geom.x() + d.x(), geom.y() + d.y()
            # magnetic snap to the panel edges (16px margin)
            for cand in (16, panel.width() - self.width() - 16):
                if abs(x - cand) <= SNAP:
                    x = cand
            for cand in (16, panel.height() - self.height() - 16):
                if abs(y - cand) <= SNAP:
                    y = cand
            x = max(8, min(x, panel.width() - self.width() - 8))
            y = max(8, min(y, panel.height() - self.height() - 8))
            self.move(x, y)
        else:
            x, y, w, h = geom.x(), geom.y(), geom.width(), geom.height()
            if "r" in mode:
                w += d.x()
            if "l" in mode:
                w -= d.x()
            if "b" in mode:
                h += d.y()
            if "t" in mode:
                h -= d.y()
            w, h = self._size_for_drag(w, h, mode)
            if "l" in mode:
                x = geom.right() - w + 1
            if "t" in mode:
                y = geom.bottom() - h + 1
            x = max(8, min(x, panel.width() - w - 8))
            y = max(8, min(y, panel.height() - h - 8))
            self._apply_size(w, h)
            self.move(x, y)
        self.raise_()
        return True

    def _free_release(self, e):
        if self._drag is None:
            return False
        was_drag = self._dragged
        self._drag = None
        self._dragged = False
        if was_drag:
            self._persist()
            corner_stack(self.parentWidget()).relayout(animate=False)
        return was_drag

    def _persist(self):
        st = QSettings(APP_ID, APP_ID)
        st.setValue(f"pip/{self.pip_key}_x", self.x())
        st.setValue(f"pip/{self.pip_key}_y", self.y())
        st.setValue(f"pip/{self.pip_key}_w", self.width())
        st.setValue(f"pip/{self.pip_key}_h", self.height())

    def _restore_free(self):
        """Re-apply the user's saved spot/size, if they ever dragged."""
        st = QSettings(APP_ID, APP_ID)
        w = st.value(f"pip/{self.pip_key}_w", None)
        if w is None:
            self.setProperty("corner_free", False)
            return False
        panel = self.parentWidget()
        self._apply_size(int(w), int(st.value(f"pip/{self.pip_key}_h", self.height())))
        x = max(8, min(int(st.value(f"pip/{self.pip_key}_x", 16)),
                       max(8, panel.width() - self.width() - 8)))
        y = max(8, min(int(st.value(f"pip/{self.pip_key}_y", 16)),
                       max(8, panel.height() - self.height() - 8)))
        self.setProperty("corner_free", True)
        self.move(x, y)
        return True


class MiniPlayer(_FreeCard, QWidget):
    """Small music player in the corner (5.3.0).

    Flat theme card — the background is NEVER recoloured by the cover
    (5.2.0 tinted the whole card and the colour jumped buggily between
    tracks).  Instead the cover sits on the right at full card height
    and its left edge fades softly into the background, the blend the
    user pointed at.  The faded cover is rendered once per cover/size/
    theme and cached; paintEvent never samples colours.
    Title/artist left, one transport line (play pill · prev · next),
    straight seek with times, quiet chips over the cover for
    shuffle / expand / close."""
    W, H = 400, 156
    pip_key = "music"
    min_w, max_w = 300, 560
    min_h, max_h = 118, 220

    @property
    def COVER_W(self):       # cover zone: right ~49% at any size
        return int(self.width() * 0.49)

    @property
    def FADE_W(self):        # soft blend between background and cover
        return int(self.COVER_W * 0.51)

    def __init__(self, win: "FileManager"):
        super().__init__(win.panel)
        self.win = win
        self.page: MediaPage | None = None
        self._linked = False
        self._free_init()
        self._cover_pm = None          # source cover pixmap (or None)
        self._blend = None             # cached faded-cover pixmap
        self._blend_key = None
        self.setFixedSize(self.W, self.H)
        corner_stack(win.panel).register(self, ORDER_PLAYER)   # 3.5: shared corner stack
        theme.changed.connect(self._theme_changed)
        self.hide()
        # left column: title, artist, transport, seek — all clear of the
        # cover's opaque part, over flat background only
        v = QVBoxLayout(self)
        self._vbox = v
        v.setContentsMargins(18, 13, self.COVER_W - 30, 11)
        v.setSpacing(0)
        self.title = _MiniTitle(display_font(15.5, 600))
        self.artist = ElideLabel(ui_font(12), "on_surface_variant", 18,
                                 Qt.AlignmentFlag.AlignLeft)
        v.addWidget(self.title)
        v.addWidget(self.artist)
        v.addSpacing(8)

        def chip(icon, tip, size=16):
            b = HoverButton(icon, size, 30, 30, 15, bg="surface_high")
            b.setAccessibleName(tip)
            return b
        self.b_shuf = chip("shuffle", "Shuffle", 15)
        self.b_shuf.setCheckable(True)
        self.b_open = chip("open_in_full", "Open the player", 15)
        self.b_close = chip("close", "Stop and close", 13)
        self._chips = (self.b_shuf, self.b_open, self.b_close)
        for b in self._chips:
            b.setParent(self)
            b.raise_()
        row = QHBoxLayout()
        row.setSpacing(10)
        self.b_play = TransportPill("play", 88, 48, primary=True, icon_size=24)
        self.b_play.setAccessibleName("Play / pause")
        self.b_prev = TransportPill("skip_previous", 48, 48, icon_size=22, tone="primary_container")
        self.b_prev.setAccessibleName("Previous track")
        self.b_next = TransportPill("skip_next", 48, 48, icon_size=22, tone="primary_container")
        self.b_next.setAccessibleName("Next track")
        for w in (self.b_play, self.b_prev, self.b_next):
            row.addWidget(w)
        row.addStretch(1)
        v.addLayout(row)
        v.addSpacing(6)
        seek_row = QHBoxLayout()
        seek_row.setSpacing(8)
        self.t_pos = QLabel("0:00")
        self.t_dur = QLabel("0:00")
        for lab in (self.t_pos, self.t_dur):
            lab.setFont(mono_font(10.5))
            lab.setStyleSheet("background: transparent;")
        self.seek = SeekBar()
        self.seek.setFixedHeight(18)
        seek_row.addWidget(self.t_pos)
        seek_row.addWidget(self.seek, 1)
        seek_row.addWidget(self.t_dur)
        v.addLayout(seek_row)
        self.b_shuf.clicked.connect(lambda _=False: self.page and self.page.toggle_shuffle())
        self.b_prev.clicked.connect(lambda _=False: self.page and self.page.next_track(-1))
        self.b_next.clicked.connect(lambda _=False: self.page and self.page.next_track(1))
        self.b_play.clicked.connect(lambda _=False: self.page and self.page.toggle())
        self.b_open.clicked.connect(self.expand)
        self.b_close.clicked.connect(self.stop)
        self.seek.seek.connect(lambda ms: self.page and self.page._seek_to(ms))
        self._apply_size(self.W, self.H)

    # ── cover blend ─────────────────────────────────────────────────────
    def _theme_changed(self):
        self._blend_key = None
        self.update()

    def _set_cover(self, pm):
        key = pm.cacheKey() if pm is not None else None
        if key != (self._cover_pm.cacheKey() if self._cover_pm is not None else None):
            self._cover_pm = pm
            self._blend_key = None
            self.update()

    def _blended_cover(self):
        """Cover cropped to the right zone with its left edge faded to
        transparent, so it melts into the flat background.  Cached;
        rebuilt only when cover, size or theme changes."""
        pm = self._cover_pm
        dpr = self.devicePixelRatioF() or 1.0
        key = (pm.cacheKey() if pm is not None and not pm.isNull() else None,
               self.width(), self.height(), round(dpr, 2), col("surface_high").name(),
               _role("primary_container", "btn").name())
        if self._blend_key == key and self._blend is not None:
            return self._blend
        w, h = int(self.COVER_W * dpr), int(self.height() * dpr)
        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if pm is not None and not pm.isNull():
            sc = pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                           Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(int((w - sc.width()) / 2), int((h - sc.height()) / 2), sc)
        else:
            p.fillRect(img.rect(), _role("primary_container", "btn"))
            from dasma.style.icons import mat
            glyph = mat("audiotrack", col("on_primary_container"), int(52 * dpr))
            p.drawPixmap(int(w * 0.68 - glyph.width() / 2),
                         int(h / 2 - glyph.height() / 2), glyph)
        # fade the left edge into the background (the requested blend)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        g = QLinearGradient(0, 0, self.FADE_W * dpr, 0)
        g.setColorAt(0.0, QColor(0, 0, 0, 0))
        g.setColorAt(0.55, QColor(0, 0, 0, 90))
        g.setColorAt(1.0, QColor(0, 0, 0, 255))
        p.fillRect(img.rect(), QBrush(g))
        p.end()
        out = QPixmap.fromImage(img)
        out.setDevicePixelRatio(dpr)
        self._blend, self._blend_key = out, key
        return out

    def _apply_size(self, w, h):
        """Scale the whole card: cover zone, transport, type, chips.
        Small mode sheds the shuffle chip; nothing clips or overlaps."""
        w, h = self._size_for_drag(w, h)
        self.setFixedSize(int(w), int(h))
        # scale by BOTH axes: a tall-narrow card must not grow the
        # transport past the left column (it overlapped prev/next)
        s = max(0.62, min(1.28, h / 156, w / 400))
        avail = w - (self.COVER_W - 30) - 18 * s
        while s > 0.5 and 204 * s + 20 > avail:
            s -= 0.04
        self._vbox.setContentsMargins(int(18 * s), int(13 * s),
                                      self.COVER_W - 30, int(11 * s))
        self.title.f = display_font(15.5 * s, 600)
        self.title.setFixedHeight(int(40 * s))
        self.artist.setFixedHeight(int(18 * s))
        self.b_play.setFixedSize(int(88 * s), int(48 * s))
        self.b_play.isize = int(24 * s)
        for b in (self.b_prev, self.b_next):
            b.setFixedSize(int(48 * s), int(48 * s))
            b.isize = int(22 * s)
        small = w < 340
        self.b_shuf.setVisible(not small)
        chips = [b for b in self._chips if b.isVisible() or b is not self.b_shuf]
        for i, b in enumerate(chips):
            b.move(self.width() - 12 - (len(chips) - i) * 36, 10)
            b.raise_()
        self._blend_key = None
        self.update()

    def corner_fit(self):
        panel = self.parentWidget()
        if panel is None or panel.width() < 40:
            return
        if self.width() > panel.width() - 16 or self.height() > panel.height() - 16:
            self._apply_size(panel.width() - 16, panel.height() - 16)

    def mousePressEvent(self, e):
        self._free_press(e)

    def mouseMoveEvent(self, e):
        self._free_move(e)

    def mouseReleaseEvent(self, e):
        self._free_release(e)

    def mouseDoubleClickEvent(self, e):
        if not self._edge_at(e.position().toPoint()):
            self.expand()

    def start(self, page: "MediaPage"):
        self.page = page
        if not self._linked:
            self._linked = True
            page.trackChanged.connect(self.refresh)
            page.stateChanged.connect(self.refresh)
            page.posChanged.connect(self._pos)
        self.refresh()
        if not self._restore_free():
            self.place()
        self.show()
        self.raise_()

    def place(self):
        corner_stack(self.parentWidget()).relayout()

    def showEvent(self, e):                                # noqa: N802 - Qt name
        super().showEvent(e)
        self.place()

    def hideEvent(self, e):                                # noqa: N802 - Qt name
        super().hideEvent(e)
        corner_stack(self.parentWidget()).relayout()

    def refresh(self):
        pg = self.page
        if pg is None:
            return
        a = pg.aview
        self.title.set_text(a.title.text)
        self.artist.set_text(a.artist.text)
        self._set_cover(a.cover.cover)
        playing = bool(pg.player) and pg.player.playbackState() == mm.QMediaPlayer.PlaybackState.PlayingState
        self.b_play.set_icon("pause" if playing else ("replay" if pg.ended else "play"))
        self.seek.set_playing(playing)
        self.b_shuf.setChecked(bool(pg.shuffle))
        if pg.player is not None:
            self.seek.set_range(pg.player.duration())
            self.t_dur.setText(fmt_ms(pg.player.duration()))
            self.t_pos.setText(fmt_ms(pg.player.position()))

    def _pos(self, pos: int, dur: int):
        self.seek.set_range(dur)
        self.seek.set_pos(pos)
        sec = pos // 1000
        if sec != getattr(self, "_pos_sec", None):
            self._pos_sec = sec
            self.t_pos.setText(fmt_ms(pos))
            self.t_dur.setText(fmt_ms(dur))

    def expand(self):
        self.hide()
        self.win.ql.restore_media()

    def stop(self):
        self.hide()
        if self.page is not None:
            self.page.unload()

    def paintEvent(self, _):
        # Flat theme card (5.3.0): background never recoloured.  The
        # cover blends in from the right; no cover = flat card with a
        # quiet tonal tile fading the same way.
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        clip = QPainterPath()
        clip.addRoundedRect(r, 28, 28)
        p.save()
        p.setClipPath(clip)
        p.fillRect(r, _role("surface_high", "btn"))
        blend = self._blended_cover()
        p.drawPixmap(self.width() - self.COVER_W, 0, blend)
        p.restore()
        p.end()


class MiniBar(QWidget):
    """Controls of the corner video: a gradient that follows the rounded corners of the card."""

    def __init__(self, parent):
        super().__init__(parent)
        self.clip = QPainterPath()
        theme.changed.connect(self.update)

    # presses on the bar background fall through to MiniVideo so the
    # card can be dragged by its control area too; buttons/seek are
    # children and consume their own events first.

    def paintEvent(self, _):
        p = QPainter(self)
        p.setClipPath(self.clip)
        g = QLinearGradient(0, 0, 0, self.height())
        c0, c1, c2 = col("panel"), col("panel"), col("panel")   # theme colour, so icons and text stay readable
        c0.setAlpha(0)
        c1.setAlpha(70)
        c2.setAlpha(120)
        g.setColorAt(0.0, c0)
        g.setColorAt(0.55, c1)
        g.setColorAt(1.0, c2)
        p.fillRect(self.rect(), QBrush(g))


class MiniVideo(_FreeCard, QWidget):
    """Picture-in-picture: the video keeps playing while you browse.
    Drag anywhere, drag an edge to resize (aspect locked), snaps to
    panel edges, spot/size persist (5.4.0)."""
    W = 408
    pip_key = "video"
    min_w, max_w = 240, 760
    min_h, max_h = 120, 560

    @property
    def COVER_W(self):       # cover zone: right ~49% at any size
        return int(self.width() * 0.49)

    @property
    def FADE_W(self):        # soft blend between background and cover
        return int(self.COVER_W * 0.51)

    def __init__(self, win: "FileManager"):
        super().__init__(win.panel)
        self.win = win
        self.page: MediaPage | None = None
        self._linked = False
        self._free_init()
        self.img: QImage | None = None
        self.ready = True
        self.hover = False
        self.aspect = 16 / 9
        self._free_init()
        corner_stack(win.panel).register(self, ORDER_VIDEO)    # 3.5: shared corner stack
        theme.changed.connect(self.update)
        self.hide()
        self.bar = MiniBar(self)
        v = QVBoxLayout(self.bar)
        v.setContentsMargins(12, 18, 10, 8)
        v.setSpacing(0)
        self.seek = SeekBar()
        v.addWidget(self.seek)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.b_play = RoundPlay(38)
        self.b_back = HoverButton("replay_10", 19, 32, 32, 16, bg=None)
        self.b_fwd = HoverButton("forward_10", 19, 32, 32, 16, bg=None)
        self.b_back.setAccessibleName("Back 10 seconds")
        self.b_fwd.setAccessibleName("Forward 10 seconds")
        self.time = QLabel("0:00 / -0:00")
        self.time.setFont(mono_font(11))
        self.b_open = HoverButton("open_in_full", 18, 32, 32, 16, bg=None)
        self.b_close = HoverButton("close", 14, 28, 32, 14, bg=None)
        row.addWidget(self.b_play)
        row.addWidget(self.b_back)
        row.addWidget(self.b_fwd)
        row.addWidget(self.time)
        row.addStretch(1)
        row.addWidget(self.b_open)
        row.addWidget(self.b_close)
        v.addLayout(row)
        self.b_play.clicked.connect(lambda _=False: self.page and self.page.toggle())
        self.b_back.clicked.connect(lambda _=False: self.page and self.page._seek_by(-10000))
        self.b_fwd.clicked.connect(lambda _=False: self.page and self.page._seek_by(10000))
        self.b_open.clicked.connect(self.expand)
        self.b_close.clicked.connect(self.stop)
        self.seek.seek.connect(lambda ms: self.page and self.page._seek_to(ms))
        self.seek.released.connect(lambda ms: self.page and self.page._seek_flush(ms))
        self._resize_for(self.aspect)

    # ── size follows the picture's shape ──
    def _size_for_drag(self, w, h, mode=None):
        """Aspect-locked.  Horizontal drag: width drives.  Vertical
        edge/corner drag: height drives (5.5.0 — top/bottom edges
        used to be a no-op because height was ignored)."""
        panel = self.parentWidget()
        cap_w = max(200, panel.width() - 16) if panel is not None and panel.width() > 40 else self.max_w
        cap_h = max(96, panel.height() - 16) if panel is not None and panel.height() > 40 else self.max_h
        if mode in ("t", "b") or (mode in ("tl", "tr", "bl", "br")
                                  and abs(h - self.height()) > abs(w - self.width())):
            h = max(96, min(self.max_h, cap_h, h))
            w = int((h - 12) * self.aspect) + 12
        w = max(min(self.min_w, cap_w), min(self.max_w, cap_w, w))
        h = int((w - 12) / self.aspect) + 12
        if h > min(self.max_h, cap_h):      # portrait in a short panel
            h = min(self.max_h, cap_h)
            w = int((h - 12) * self.aspect) + 12
            w = max(160, min(cap_w, w))
            h = int((w - 12) / self.aspect) + 12
        return int(w), int(max(80, h))

    def _apply_size(self, w, h):
        w, h = self._size_for_drag(w, h)
        self.setFixedSize(w, h)
        inner_w, inner_h = w - 12, h - 12
        bh = min(88, inner_h)
        self.bar.setGeometry(6, 6 + inner_h - bh, inner_w, bh)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, -(inner_h - bh), inner_w, inner_h), 14, 14)
        self.bar.clip = clip
        # small PiP sheds ±10s + time, keeps play/expand/close centred-ish
        small = w < 320
        self.b_back.setVisible(not small)
        self.b_fwd.setVisible(not small)
        self.time.setVisible(not small)
        self.update()

    def _resize_for(self, aspect: float):
        self.aspect = aspect
        if self.property("corner_free"):
            self._apply_size(self.width(), self.height())
        else:
            panel = self.parentWidget()
            cap = max(240, panel.width() - 32) if panel is not None else self.W
            self._apply_size(min(self.W, cap), 0)
        self.place()

    def corner_fit(self):
        panel = self.parentWidget()
        if panel is None:
            return
        if self.property("corner_free"):
            if self.width() > panel.width() - 16 or self.height() > panel.height() - 16:
                self._apply_size(panel.width() - 16, panel.height() - 16)
            return
        if self.width() != min(self.W, max(240, panel.width() - 32)):
            self._resize_for(self.aspect)                   # narrow window: shrink, never overflow

    def place(self):
        corner_stack(self.parentWidget()).relayout()

    def showEvent(self, e):                                # noqa: N802 - Qt name
        super().showEvent(e)
        self.place()

    def hideEvent(self, e):                                # noqa: N802 - Qt name
        super().hideEvent(e)
        corner_stack(self.parentWidget()).relayout()

    # ── frames from the player ──
    def set_image(self, img: QImage | None):
        self.img = img
        if img is not None and not img.isNull():
            a = img.width() / img.height()
            if abs(a - self.aspect) > 0.02:
                self._resize_for(a)
        self.update()
        self.ready = False if img is not None else True

    def start(self, page: "MediaPage"):
        self.page = page
        if not self._linked:
            self._linked = True
            page.trackChanged.connect(self.refresh)
            page.stateChanged.connect(self.refresh)
            page.posChanged.connect(self._pos)
        self.img = None
        self.ready = True
        self.refresh()
        if not self._restore_free():
            self.place()
        self.show()
        self.raise_()

    def refresh(self):
        pg = self.page
        if pg is None or pg.player is None:
            return
        playing = pg.player.playbackState() == mm.QMediaPlayer.PlaybackState.PlayingState
        self.b_play.set_name("pause" if playing else ("replay" if pg.ended else "play"))
        self.seek.set_playing(playing)
        self.bar.setVisible(self.hover or not playing)
        self.seek.set_range(pg.player.duration())
        self.update()

    def _pos(self, pos: int, dur: int):
        self.seek.set_range(dur)
        self.seek.set_pos(pos)
        sec = pos // 1000
        if sec != getattr(self, "_pos_sec", None):
            self._pos_sec = sec
            self.time.setText(f"{fmt_ms(pos)} / -{fmt_ms(max(0, dur - pos))}")

    def enterEvent(self, e):
        self.hover = True
        self.refresh()

    def leaveEvent(self, e):
        self.hover = False
        self.refresh()

    def mousePressEvent(self, e):
        self._free_press(e)

    def mouseMoveEvent(self, e):
        self._free_move(e)

    def mouseReleaseEvent(self, e):
        if self._free_release(e):
            return                                          # it was a drag, not a click
        if e.button() == Qt.MouseButton.LeftButton and self.page is not None:
            self.page.toggle()                              # click the picture = play / pause

    def mouseDoubleClickEvent(self, e):
        if not self._edge_at(e.position().toPoint()):
            self.expand()

    def expand(self):
        self.hide()
        self.win.ql.restore_media()

    def stop(self):
        self.hide()
        if self.page is not None:
            self.page.unload()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        r = QRectF(self.rect()).adjusted(6, 6, -6, -6)   # flat, no shadow
        clip = ex.corner_path(r, 20, 20, 20, 20)
        p.save()
        p.setClipPath(clip)
        p.fillRect(r, QColor("#000"))
        img = self.img
        if img is not None and not img.isNull():
            s = min(r.width() / img.width(), r.height() / img.height())
            w, h = img.width() * s, img.height() * s
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, s > 0.66 or not (
                self.page and self.page.player and
                self.page.player.playbackState() == mm.QMediaPlayer.PlaybackState.PlayingState))
            p.drawImage(QRectF(r.left() + (r.width() - w) / 2, r.top() + (r.height() - h) / 2, w, h), img)
        p.restore()
        self.ready = True
