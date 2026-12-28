"""The side preview panel (menu -> Preview Panel).

Frameless hero (4.3.0: picture / poster edge-to-edge in its natural square
shape, no hero card/backdrop; system-theme icon in a cookie), metadata
chips and an oversized size readout.  Everything
decodes async at panel size × HiDPI with generation-based cancellation — arrow
-keying through a folder never queues stale work or blocks the UI — and decoded
previews live in the shared byte-capped cache, so re-selecting a file is
instant.  Video shows its poster frame first and only starts the player on
play; PDF shows a rendered first page (poppler/QtPdf), audio its cover art.
(The full-size preview opened with Space is in quicklook/.)
Send this file for: the side preview panel.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from PyQt6.QtCore import QFileInfo, QObject, QRectF, QRunnable, QSize, QThreadPool, QUrl, Qt, pyqtSignal
from PyQt6.QtGui import QFontMetrics, QImage, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QStackedWidget, QVBoxLayout, QWidget,
)

from dasma.core import multimedia as mm
from dasma.core.formatting import fmt_ms, human_size
from dasma.core.multimedia import _load_mm
from dasma.files.fileicons import system_icon
from dasma.files.filetypes import mime_db
from dasma.files.thumbnails import ThumbJob, ThumbSignals, run_pipe, submit
from dasma.quicklook.common import cache_image, cached_image, probe_image, read_image
from dasma.quicklook.media_widgets import RoundPlay, SeekBar
from dasma.style import expressive as ex
from dasma.style.theme import body_font, col, display_font, mono_font, theme
from dasma.widgets.expressive_widgets import LoadingCookie


class HeroCard(QWidget):
    """The preview hero, frameless (4.3.0): the image/poster square and
    edge-to-edge on transparent surroundings, or the system-theme icon
    inside a cookie, or the loading cookie.  No backdrop card."""

    def __init__(self):
        super().__init__()
        self.pm = QPixmap()
        self.icon_pm = QPixmap()
        self._scaled = QPixmap()
        self._scaled_key = None
        self.setMinimumHeight(180)
        self.cookie = LoadingCookie(self, 52)
        self.cookie.hide()
        theme.changed.connect(self.update)

    def sizeHint(self):  # noqa: N802 - hero hugs its content, no slab
        from PyQt6.QtCore import QSize
        w = max(200, self.width() or 252)
        if not self.pm.isNull() and self.pm.width():
            h = int(w * self.pm.height() / self.pm.width())
            return QSize(w, max(180, min(380, h)))
        return QSize(w, 260)

    def set_pixmap(self, pm):
        self.pm = pm or QPixmap()
        self._scaled_key = None
        self.cookie.hide()
        self.updateGeometry()
        self.update()

    def set_icon(self, pm):
        self.icon_pm = pm or QPixmap()
        self.pm = QPixmap()
        self.cookie.hide()
        self.update()

    def set_loading(self, on: bool):
        self.cookie.setVisible(on)
        if on:
            self.cookie.move((self.width() - 52) // 2, (self.height() - 52) // 2)
            self.cookie.raise_()
        self.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.cookie.move((self.width() - 52) // 2, (self.height() - 52) // 2)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        area = QRectF(self.rect())
        # one hero frame for every type (D4): equal insets come from the
        # panel margins, rounded corners + tonal backdrop here, content
        # centred inside — never flush to the window edge, never square.
        from PyQt6.QtGui import QPainterPath
        frame = QPainterPath()
        frame.addRoundedRect(area.adjusted(0.5, 0.5, -0.5, -0.5), 20, 20)
        p.fillPath(frame, col("surface_container"))
        if not self.pm.isNull():
            dpr = self.devicePixelRatioF()
            target = self.pm.size().scaled(int(area.width() * dpr), int(area.height() * dpr),
                                           Qt.AspectRatioMode.KeepAspectRatio)
            w, h = target.width() / dpr, target.height() / dpr
            r = QRectF(area.center().x() - w / 2, area.center().y() - h / 2, w, h)
            key = (self.pm.cacheKey(), target.width(), target.height())
            if key != self._scaled_key:
                self._scaled = self.pm.scaled(target, Qt.AspectRatioMode.KeepAspectRatio,
                                              Qt.TransformationMode.SmoothTransformation)
                self._scaled.setDevicePixelRatio(dpr)
                self._scaled_key = key
            p.save()
            clip = QPainterPath()
            clip.addRoundedRect(r, 14, 14)   # rounded even mid-frame (D4)
            p.setClipPath(frame.intersected(clip))
            p.drawPixmap(r, self._scaled, QRectF(self._scaled.rect()))
            p.restore()
        elif not self.icon_pm.isNull() and not self.cookie.isVisible():
            c = QRectF(area.center().x() - 62, area.center().y() - 62, 124, 124)
            ex.fill(p, ex.cookie_path(c, lobes=9, depth=0.06), col("container"))
            s = 72
            p.drawPixmap(QRectF(area.center().x() - s / 2, area.center().y() - s / 2, s, s),
                         self.icon_pm, QRectF(self.icon_pm.rect()))


# Backwards-compatible name (older code / tests may import it)
ScaledImage = HeroCard


class MetaChip(QWidget):
    """A small tonal metadata pill (type, size, dimensions…)."""

    def __init__(self, text: str, kind: str = "secondary"):
        super().__init__()
        self.text_label, self.kind = text, kind
        self.setFixedHeight(28)
        fm = QFontMetrics(body_font(12, 500))
        self.setFixedWidth(fm.horizontalAdvance(text) + 26)
        theme.changed.connect(self.update)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg, fg = ((col("primary_container"), col("on_primary_container")) if self.kind == "tertiary"
                  else (col("surface_container"), col("on_surface_variant")))
        ex.fill(p, ex.pill_path(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)), bg)
        p.setFont(body_font(12, 500))
        p.setPen(fg)
        p.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, self.text_label)


class VideoPage(QWidget):
    """Poster-first video preview: the frame is already there, the player only
    starts when play is pressed.  Wavy seek bar + cookie play button."""

    def __init__(self):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        self.hero = HeroCard()
        v.addWidget(self.hero, 1)
        row = QHBoxLayout()
        row.setContentsMargins(14, 0, 14, 0)
        row.setSpacing(8)
        self.btn = RoundPlay(44)
        self.btn.set_name("play")
        self.slider = SeekBar()
        self.time = QLabel("0:00")
        self.time.setFont(mono_font(11))
        row.addWidget(self.btn)
        row.addWidget(self.slider, 1)
        row.addWidget(self.time)
        v.addLayout(row)
        self.player = mm.QMediaPlayer(self)
        self.audio = mm.QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        try:
            if self.player.pitchCompensationAvailability().name != "Unavailable":
                self.player.setPitchCompensation(True)
        except Exception:  # noqa: BLE001
            pass
        self._last_frame = 0.0
        self._error = False
        self.player.errorOccurred.connect(self._on_error)
        from PyQt6.QtMultimedia import QVideoSink
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self._frame_ready = True
        self.sink.videoFrameChanged.connect(self._frame)
        self.path = ""
        self._seek_want = None
        from PyQt6.QtCore import QTimer
        self._seek_t = QTimer(self, singleShot=True, interval=90)
        self._seek_t.timeout.connect(self._seek_tick)
        self.btn.clicked.connect(self.toggle)
        self.big_btn = RoundPlay(58)
        self.big_btn.setParent(self.hero)
        self.big_btn.set_name("play")
        self.big_btn.clicked.connect(self.toggle)
        self.big_btn.raise_()
        self.player.playbackStateChanged.connect(self._state)
        self.player.durationChanged.connect(lambda d: self.slider.set_range(d))
        self.player.positionChanged.connect(self._pos)
        self.slider.seek.connect(self._seek)
        self.slider.released.connect(lambda ms: (setattr(self, "_seek_want", ms),
                                                 self._seek_t.stop(), self._seek_tick()))

    def _state(self, s):
        playing = s == mm.QMediaPlayer.PlaybackState.PlayingState
        self.btn.set_name("pause" if playing else "play")
        self.slider.set_playing(playing)
        self.big_btn.setVisible(not playing)
        self._place_big_btn()

    def _place_big_btn(self):
        self.big_btn.move((self.hero.width() - 58) // 2, (self.hero.height() - 58) // 2)
        self.big_btn.raise_()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_big_btn()

    def _on_error(self, _err, _msg=""):
        self._error = True
        self.btn.set_name("play")
        self.slider.set_playing(False)
        self.time.setText("—")          # poster stays; no black box, no spam

    def _frame(self, frame):
        import time as _t
        now = _t.monotonic()
        if not frame.isValid() or now - self._last_frame < 1 / 30:
            return                      # preview: 30fps conversion cap, late frames drop
        self._last_frame = now
        if not self._frame_ready:
            return
        self._frame_ready = False
        try:
            img = frame.toImage()
        except Exception:  # noqa: BLE001
            img = None
        if img is not None and not img.isNull():
            self.hero.set_pixmap(QPixmap.fromImage(img))
        self._frame_ready = True

    def _pos(self, pos):
        self.slider.set_pos(pos)
        self.time.setText(fmt_ms(pos))

    def _seek(self, ms):
        self._seek_want = ms
        self.slider.set_pos(ms)
        if not self._seek_t.isActive():
            self._seek_tick()

    def _seek_tick(self):
        if self._seek_want is not None:
            self.player.setPosition(self._seek_want)
            self._seek_want = None
            self._seek_t.start()

    def toggle(self):
        if self.player.playbackState() == mm.QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            if not self.player.source().isValid() and self.path:
                self.player.setSource(QUrl.fromLocalFile(self.path))
            self.player.play()

    def load(self, path, poster: QPixmap | None = None):
        self.stop()
        self.big_btn.show()
        self._place_big_btn()
        self._error = False
        self.path = path
        self.slider.set_range(0)
        self.slider.set_pos(0)
        self.time.setText("0:00")
        if poster is not None and not poster.isNull():
            self.hero.set_pixmap(poster)
        else:
            self.hero.set_loading(True)

    def set_poster(self, pm):
        if self.player.playbackState() != mm.QMediaPlayer.PlaybackState.PlayingState:
            self.hero.set_pixmap(pm)

    def stop(self):
        self.player.stop()
        self.player.setSource(QUrl())
        self.slider.set_playing(False)


class _PrevSig(QObject):
    done = pyqtSignal(int, str, object)


class _PrevJob(QRunnable):
    """Decode/read preview content off the GUI thread.
    kind: image|pdf|text|folder|multi.  Cancellable via the generation check
    on delivery plus an explicit cancel flag for subprocess work."""

    def __init__(self, gen, kind, paths, sig, side=768):
        super().__init__()
        self.setAutoDelete(True)
        self.gen, self.kind, self.paths, self.sig, self.side = gen, kind, paths, sig, side
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        result = None
        try:
            if self.kind == "image":
                path = self.paths[0]
                img = cached_image(path, self.side)
                if img is None:
                    img = read_image(path, self.side, cancel=lambda: self._cancelled)
                    if not img.isNull():
                        cache_image(path, self.side, img)
                iw, ih, _f = probe_image(path)
                result = (img, iw, ih)
            elif self.kind == "pdf":
                result = self._pdf_first_page(self.paths[0])
            elif self.kind == "slides":
                # first slide from the cached LibreOffice conversion; never
                # block the panel on a fresh conversion (Quick Look does that)
                from dasma.quicklook.slides import _cache_pdf, _slide_texts
                cached = _cache_pdf(self.paths[0])
                img, pages = (self._pdf_first_page(cached)
                              if os.path.isfile(cached) else (QImage(), 0))
                if not pages:
                    pages = len(_slide_texts(self.paths[0])[0])
                result = (img, pages)
            elif self.kind == "text":
                with open(self.paths[0], "rb") as f:
                    data = f.read(20000)
                result = None if b"\0" in data else data.decode("utf-8", errors="replace")
            elif self.kind == "folder":
                result = sum(1 for _ in os.scandir(self.paths[0]))
            else:
                total = 0
                for pth in self.paths[:2000]:
                    try:
                        if os.path.isfile(pth):
                            total += os.path.getsize(pth)
                    except OSError:
                        pass
                result = total
        except Exception:  # noqa: BLE001
            result = None
        if not self._cancelled:
            try:
                self.sig.done.emit(self.gen, self.kind, result)
            except RuntimeError:
                pass

    def _pdf_first_page(self, path):
        """First page at panel resolution: QtPdf in-process, else pdftoppm pipe."""
        if mm._load_pdf():
            try:
                d = mm.QPdfDocument(None)
                d.load(path)
                if d.status() == mm.QPdfDocument.Status.Ready and d.pageCount() > 0:
                    sz = d.pagePointSize(0)
                    w = self.side
                    h = max(1, round(w * sz.height() / max(1.0, sz.width())))
                    return d.render(0, QSize(w, h)), d.pageCount()
            except Exception:  # noqa: BLE001
                pass
        if shutil.which("pdftoppm"):
            out = run_pipe(["pdftoppm", "-singlefile",  # PPM pipe: PNG compression dominates render time
                            "-f", "1", "-l", "1",
                            "-scale-to-x", str(self.side), "-scale-to-y", "-1", path],
                           20, stale=lambda: self._cancelled)
            img = QImage.fromData(out) if out else QImage()
            pages = 0
            if shutil.which("pdfinfo"):
                info = run_pipe(["pdfinfo", path], 10).decode("utf-8", "replace")
                for line in info.splitlines():
                    if line.startswith("Pages:"):
                        pages = int(line.split()[1])
            return img, pages
        return QImage(), 0


class PreviewPanel(QFrame):
    TEXT_EXT = {".md", ".txt", ".json", ".xml", ".yml", ".yaml", ".toml", ".ini", ".conf", ".cfg",
                ".py", ".js", ".ts", ".sh", ".qml", ".css", ".html", ".c", ".cpp", ".h", ".rs",
                ".go", ".lua", ".log", ".csv", ".desktop", ".service"}

    def __init__(self):
        super().__init__()
        self.setObjectName("preview")
        self.setMinimumWidth(240)
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 14, 14, 14)   # equal insets around the hero (D4)
        v.setSpacing(10)
        self.stack = QStackedWidget()
        self.hero = HeroCard()
        self.image = self.hero                 # compat alias
        self.empty = self.hero
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.text.setFont(mono_font(11))
        self.text.setMinimumHeight(0)
        self._gen = 0
        self._path = ""
        self._jobs: list = []
        self._thumb_job: ThumbJob | None = None
        self._thumb_sig = ThumbSignals()
        self._thumb_sig.done.connect(self._thumb_done)
        self._sig = _PrevSig()
        self._sig.done.connect(self._async_done)
        self.video = None          # VideoPage is created on first use
        self.pdf_doc = self.pdf_view = None
        for w in (self.hero, self.text):
            self.stack.addWidget(w)
        self.stack.setMinimumHeight(180)
        # QStackedWidget hints at its tallest page (the text page), which
        # padded the hero into a slab — pin height to the current page
        self.stack.currentChanged.connect(self._fit_stack)
        v.addWidget(self.stack, 0)             # hero hugs content; slack below meta
        meta = QWidget()
        mv = QVBoxLayout(meta)
        mv.setContentsMargins(2, 2, 2, 2)
        mv.setSpacing(10)
        v.addWidget(meta, 0)
        self.name = QLabel()
        self.name.setFont(display_font(19, 600))
        self.name.setWordWrap(True)
        self.name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.name.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        mv.addWidget(self.name)
        self.big = QLabel()                    # oversized size / dimensions readout
        self.big.setFont(display_font(30, 600))
        self.big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mv.addWidget(self.big)
        self.chips_row = QHBoxLayout()
        self.chips_row.setSpacing(6)
        self.chips_row.setContentsMargins(0, 0, 0, 0)
        mv.addLayout(self.chips_row)
        self.info = QLabel()
        self.info.setFont(body_font(11))
        self.info.setWordWrap(True)
        self.info.setObjectName("tsub")
        self.info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mv.addWidget(self.info)
        v.addStretch(1)
        theme.changed.connect(self._restyle)
        self._restyle()

    def _fit_stack(self, _i=0):
        cur = self.stack.currentWidget()
        if cur is self.text:
            self.stack.setFixedHeight(340)
        elif cur is not None:
            self.stack.setFixedHeight(max(180, min(400, cur.sizeHint().height())))

    def _restyle(self):
        self.big.setStyleSheet(f"color:{theme.c['accent']};")
        # text sits in the same rounded hero card as every other type (D4)
        self.text.setStyleSheet(
            f"QPlainTextEdit{{background:{theme.c['surface_container']}; color:{theme.c['fg']};"
            f" border:none; border-radius:20px; padding:14px 16px;}}")

    def _side(self) -> int:
        dpr = self.devicePixelRatioF() if self.width() else 1.0
        return max(512, min(1024, int(max(self.width(), 320) * dpr)))

    def _set_chips(self, chips: list):
        while self.chips_row.count():
            item = self.chips_row.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self.chips_row.addStretch(1)
        for i, text in enumerate(chips[:3]):
            if text:
                self.chips_row.addWidget(MetaChip(text, "tertiary" if i == 0 else "secondary"))
        self.chips_row.addStretch(1)

    def _ensure_video(self) -> bool:
        if self.video is None:
            if not _load_mm():
                return False
            self.video = VideoPage()
            self.stack.addWidget(self.video)
        return True

    def clear(self, msg="Select a file to preview"):
        self._gen += 1
        for job in self._jobs:
            job.cancel()
        self._jobs.clear()
        if self._thumb_job is not None:
            self._thumb_job.cancel()
            self._thumb_job = None
        if self.video:
            self.video.stop()
        self._path = ""
        self.stack.setCurrentWidget(self.hero)
        self.hero.set_pixmap(QPixmap())
        self.hero.set_icon(QPixmap())
        self.name.setText(msg)
        self.big.setText("")
        self._set_chips([])
        self.info.setText("")

    def show_paths(self, paths: list[str]):
        if not paths:
            return self.clear()
        self._gen += 1
        gen = self._gen
        for job in self._jobs:
            job.cancel()
        self._jobs.clear()
        if self._thumb_job is not None:
            self._thumb_job.cancel()
            self._thumb_job = None
        if self.video:
            self.video.stop()
        if len(paths) > 1:
            self._path = ""
            self.stack.setCurrentWidget(self.hero)
            self.hero.set_pixmap(QPixmap())
            self.hero.set_icon(system_icon("inode/directory", True).pixmap(QSize(144, 144)))
            self.name.setText(f"{len(paths)} items selected")
            self.big.setText("")
            self._set_chips([])
            self.info.setText("")
            self._start_async("multi", paths)
            return
        path = paths[0]
        self._path = path
        fi = QFileInfo(path)
        mt = mime_db.mimeTypeForFile(fi)
        mime = mt.name()
        self.name.setText(fi.fileName())
        modified = fi.lastModified().toString("yyyy-MM-dd HH:mm")
        if fi.isDir():
            self.stack.setCurrentWidget(self.hero)
            self.hero.set_icon(system_icon(mime, True).pixmap(QSize(144, 144)))
            self.big.setText("")
            self._set_chips(["Folder"])
            self.info.setText(f"Modified {modified}")
            self._start_async("folder", [path])
            return
        self._size_label = human_size(fi.size())
        self.big.setText(self._size_label)
        self._set_chips([mt.comment() or mime])
        self.info.setText(f"Modified {modified}")
        ext = Path(path).suffix.lower()
        # system-theme icon immediately: the hero is never blank while decoding
        self.stack.setCurrentWidget(self.hero)
        self.hero.set_icon(system_icon(mime, False).pixmap(QSize(144, 144)))
        if mime.startswith("image/"):
            cached = cached_image(path, self._side())
            if cached is not None and not cached.isNull():
                self.hero.set_pixmap(QPixmap.fromImage(cached))
                iw, ih, _f = probe_image(path)
                if iw:
                    self.big.setText(f"{iw} × {ih}")
                    self._set_chips([mt.comment() or mime, self._size_label])
                return
            self.hero.set_loading(True)
            self._start_async("image", [path])
        elif mime.startswith("video/"):
            poster = self._cached_poster(path)
            if self._ensure_video():
                self.video.load(path, poster)
                self.stack.setCurrentWidget(self.video)
                if poster is None:
                    self._via_thumb(path, "video", gen)
            elif poster is not None:
                self.hero.set_pixmap(poster)
            else:
                self._via_thumb(path, "video", gen)
        elif mime.startswith("audio/"):
            poster = self._cached_poster(path)
            if poster is not None:
                self.hero.set_pixmap(poster)
            else:
                self.hero.set_loading(True)
                self._via_thumb(path, "audio", gen)
        elif mime == "application/pdf":
            self.hero.set_loading(True)
            self._start_async("pdf", [path])
        elif ext in {".ppt", ".pptx", ".odp", ".pps", ".ppsx"} or "presentation" in mime:
            self.hero.set_loading(True)
            self._start_async("slides", [path])
        elif mime.startswith("text/") or ext in self.TEXT_EXT or mime in (
                "application/json", "application/xml", "application/x-shellscript"):
            self._start_async("text", [path])
        # else: the system icon hero + chips are the preview

    def _start_async(self, kind, paths):
        job = _PrevJob(self._gen, kind, list(paths), self._sig, side=self._side())
        self._jobs.append(job)
        QThreadPool.globalInstance().start(job)

    def _async_done(self, gen, kind, result):
        if gen != self._gen:
            return
        if kind == "image" and result is not None:
            img, iw, ih = result
            self.hero.set_loading(False)
            if img is not None and not img.isNull():
                self.hero.set_pixmap(QPixmap.fromImage(img))
                if iw:
                    self._set_chips([self._type_label(), getattr(self, "_size_label", "")])
                    self.big.setText(f"{iw} × {ih}")
            # else keep the system-icon hero
        elif kind in ("pdf", "slides") and result is not None:
            img, pages = result
            self.hero.set_loading(False)
            if img is not None and not img.isNull():
                self.hero.set_pixmap(QPixmap.fromImage(img))
            if pages:
                self._set_chips([self._type_label(), getattr(self, "_size_label", "")])
                unit = "slides" if kind == "slides" else "pages"
                self.big.setText(f"{pages} {unit}" if pages != 1 else f"1 {unit[:-1]}")
        elif kind == "text" and result is not None:
            self.text.setPlainText(result)
            self.stack.setCurrentWidget(self.text)
        elif kind == "folder" and result is not None:
            self.big.setText(f"{result} items")
            self._set_chips(["Folder"])
        elif kind == "multi" and result is not None:
            self.big.setText(human_size(result))
            self._set_chips(["Selection"])
        self._fit_stack()

    def _type_label(self) -> str:
        if not self._path:
            return ""
        mt = mime_db.mimeTypeForFile(QFileInfo(self._path))
        return mt.comment() or mt.name()

    def _cached_poster(self, path):
        """The grid already made this thumbnail: reuse the freedesktop cache
        synchronously so the hero is never an empty spinner (D4)."""
        try:
            from dasma.files.thumbnails import freedesktop_thumb
            pm = freedesktop_thumb(path)
            return pm if pm is not None and not pm.isNull() else None
        except Exception:  # noqa: BLE001
            return None

    def _via_thumb(self, path, kind, gen):
        """Poster/cover via the thumbnail engine (priority pool, disk cache)."""
        job = ThumbJob(path, kind, self._thumb_sig, alive=lambda: gen == self._gen, size=640)
        job._gen = gen
        self._thumb_job = job
        submit(job)

    def _thumb_done(self, path, img):
        if path != self._path or img is None or img.isNull():
            if path == self._path:
                # no poster: fall back to the centred system-icon hero,
                # never a lone spinner on an empty panel (D4)
                self.hero.set_loading(False)
                mt = mime_db.mimeTypeForFile(QFileInfo(path))
                icon = system_icon(mt.name(), False).pixmap(QSize(144, 144))
                if self.video is not None and self.stack.currentWidget() is self.video:
                    self.video.hero.set_icon(icon)
                else:
                    self.hero.set_icon(icon)
            return
        pm = QPixmap.fromImage(img)
        if self.video is not None and self.stack.currentWidget() is self.video:
            self.video.set_poster(pm)
        else:
            self.hero.set_pixmap(pm)
