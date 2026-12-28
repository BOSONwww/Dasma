"""Quick Look: music and video — the player logic.

Contains: MediaPage (play/pause, seek/scrub with thumbnail preview,
volume, speed, loop + A–B loop, subtitle/audio tracks incl. external
sidecars, resume position, PiP/fullscreen, buffering + error recovery,
keyboard shortcuts).  Video UI (4.6.0): Apple-style floating
translucent control pill (scrubber + elapsed/remaining on top,
transport below) in Material You system colours; previous/next/close
stay in the overlay's top line.  Music is flat (5.2.0): straight
scrubber, cover-tinted background, no gradients/shadows/headers.
Send this file for: how the player behaves.
"""
from __future__ import annotations

import os
import random
import shutil
import time
from pathlib import Path

from PyQt6.QtCore import QEvent, QLocale, QPoint, QSettings, QTimer, QUrl, Qt, pyqtSignal
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QGraphicsOpacityEffect, QHBoxLayout, QLabel, QSlider, QVBoxLayout

from dasma.config import APP_ID, malloc_trim
from dasma.core import multimedia as mm
from dasma.core.formatting import fmt_ms, natural_key
from dasma.core.multimedia import ResumeStore, _load_mm, hw_decode_mode, probe_media
from dasma.files.filetypes import mime_db
from dasma.files.thumbnails import ThumbJob, ThumbSignals, submit
from dasma.quicklook.common import QL_AUDIO, QL_VIDEO, QlPage, slider_css
from dasma.quicklook.media_widgets import (
    AudioPanel, PlayerStage, SeekBar, ThumbPopup, ThumbWorker, VideoCanvas, VolBox, _ThumbSig,
)
from dasma.quicklook.subtitles import SubtitleTrack, find_sidecars, sidecar_label
from dasma.style.theme import mono_font, theme
from dasma.widgets.buttons import HoverButton
from dasma.widgets.controls import qbtn
from dasma.ui.context_menu import ExpressiveMenu


def _track_label(md, fallback: str) -> str:
    """'English · Commentary' / 'eng' / fallback from a track's metadata."""
    try:
        from PyQt6.QtMultimedia import QMediaMetaData as MD
        lang = md.value(MD.Key.Language)
        title = md.stringValue(MD.Key.Title)
        name = ""
        if lang is not None:
            code = lang.name() if hasattr(lang, "name") else str(lang)
            loc = QLocale(code)
            name = loc.nativeLanguageName() or QLocale.languageToString(loc.language()) or code
            if name.lower() in ("c", "default", "und", "unknown"):
                name = "" if code.lower() in ("und", "zxx") else code
        bits = [b for b in (name, title) if b]
        return " · ".join(bits) if bits else fallback
    except Exception:  # noqa: BLE001
        return fallback


class MediaPage(QlPage):
    auto_hide_chrome = True      # header floats away; stage bar has its own timer
    SPEEDS = [0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0]
    trackChanged = pyqtSignal()
    stateChanged = pyqtSignal()
    posChanged = pyqtSignal(int, int)

    def __init__(self, ql):
        super().__init__(ql)
        self.path = ""
        self.is_video = False
        self.audio_only = False        # audio track in a video container: music panel, video transport hidden
        self.ended = False
        self.loop = False
        self.shuffle = False
        self.playlist: list = []          # the audio files of the folder
        self._pl_dir = ""
        self._sfut: list = []             # shuffle: tracks still to come
        self._shist: list = []            # shuffle: tracks already played
        self.muted = False                # mute of this player only (M)
        self.tw: ThumbWorker | None = None
        self._playing = False
        self.twid = 0
        self.tcache: dict = {}
        self._hov = None
        self.tsig = _ThumbSig()
        self.tsig.done.connect(self._thumb)
        self.player = self.audio = self.video = None
        self._gen = 0                    # bumped on every load/unload: stale async work drops out
        self._error = ""
        self._retried = False
        self._poster_sig = ThumbSignals()
        self._poster_sig.done.connect(self._poster_done)
        self._poster_job: ThumbJob | None = None
        self.settings = QSettings(APP_ID, APP_ID)
        self.resume = ResumeStore(self.settings)
        self._resume_at: int | None = None
        self._last_save = 0.0
        self._fps = 30.0
        self._probe: dict = {}
        self._info_bits: list = []
        # subtitles: ("off"|"embedded"|"external", index-or-path)
        self._sub_mode: tuple = ("off", None)
        self._sub_track: SubtitleTrack | None = None
        self._sidecars: list = []
        self._embedded_sub_text = ""
        self._sub_size = int(self.settings.value("player/sub_size", 1) or 1)
        self._ab: list = [None, None]
        self._show_remaining = True
        self._buffering = False
        self._pos_second = -1
        self.stats = {"first_frame_ms": None, "frames": 0, "dropped": 0,
                      "seeks": 0, "load_t0": 0.0}
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        self.stage = PlayerStage(self)
        v.addWidget(self.stage, 1)
        self.aview = AudioPanel(self)
        self.stage.stack.addWidget(self.aview)
        self.stage.installEventFilter(self)
        self.stage.subs.set_size(self._sub_size)
        self.stage.error.retry.connect(self._retry)
        self.stage.error.open_external.connect(self._open_external)

        # ── floating control pill (5.4.0): mirror-symmetrical ──
        # Scrubber row (elapsed · seek · remaining, mirrored times) over
        # a transport row of three equal zones: left cluster anchored
        # left, transport dead centre, right cluster anchored right,
        # equal insets both sides.  Extra options (loop, A–B) deleted
        # from the pill — they live in the subtitles/audio menu.
        bl = QVBoxLayout(self.stage.bar)
        bl.setContentsMargins(18, 9, 18, 10)
        bl.setSpacing(2)
        srow = QHBoxLayout()
        srow.setContentsMargins(0, 0, 0, 0)
        srow.setSpacing(10)
        self.t_elapsed = QLabel("0:00")
        self.t_remain = QLabel("-0:00")
        for lb in (self.t_elapsed, self.t_remain):
            lb.setFont(mono_font(11.5))
            lb.setStyleSheet("background:transparent;")
            lb.setMinimumWidth(42)
        self.t_elapsed.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.t_remain.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.t_remain.setCursor(Qt.CursorShape.PointingHandCursor)
        self.t_remain.setAccessibleName("Remaining time (click for total)")
        self.t_remain.installEventFilter(self)
        self.seekbar = SeekBar(apple=True)
        self.seekbar.setFixedHeight(22)
        srow.addWidget(self.t_elapsed)
        srow.addWidget(self.seekbar, 1)
        srow.addWidget(self.t_remain)
        bl.addLayout(srow)
        self.popup = ThumbPopup(self.stage)
        def hb(icon, size=22, w=42, name=""):
            b = HoverButton(icon, size, w, 42, 21, bg=None)
            b.setAccessibleName(name)      # no tooltips in Quick Look
            return b
        # centre transport: back · play · forward, play a tonal disc
        self.b_play = HoverButton("play", 28, 52, 52, 26, bg="primary_container",
                                  fg="on_primary_container")
        self.b_play.setAccessibleName("Play / pause  (Space, K)")
        self.b_back10 = hb("replay_10", 24, 44, "Back 10 seconds  (J)")
        self.b_fwd10 = hb("forward_10", 24, 44, "Forward 10 seconds  (L)")
        # left cluster: volume · subtitles/audio/options
        self.b_vol = hb("volume", 22, 42, "Mute  (M)")
        self.vol = QSlider(Qt.Orientation.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(100)
        self.vol.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.vol.setAccessibleName("Volume")
        self.volbox = VolBox(self.b_vol, self.vol)
        self.b_subs = hb("subtitles", 21, 42,
                         "Subtitles, audio and playback options  (C)")
        # right cluster (mirror of left): speed · PiP · fullscreen
        self.b_speed = qbtn("1×")
        self.b_speed.setFixedSize(52, 42)
        self.b_speed.setAccessibleName("Playback speed")
        self.b_pip = hb("pip", 20, 42, "Picture in picture  (P)")
        self.b_fs = hb("fullscreen", 21, 42, "Full screen  (F)")
        self._chip_style()
        theme.changed.connect(self._chip_style)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        left = QHBoxLayout(); left.setSpacing(4)
        left.setContentsMargins(0, 0, 0, 0)
        left.addWidget(self.volbox, 0, Qt.AlignmentFlag.AlignVCenter)
        left.addWidget(self.b_subs, 0, Qt.AlignmentFlag.AlignVCenter)
        left.addStretch(1)
        centre = QHBoxLayout(); centre.setSpacing(6)
        centre.setContentsMargins(0, 0, 0, 0)
        centre.addStretch(1)
        for w in (self.b_back10, self.b_play, self.b_fwd10):
            centre.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)
        centre.addStretch(1)
        right = QHBoxLayout(); right.setSpacing(4)
        right.setContentsMargins(0, 0, 0, 0)
        right.addStretch(1)
        for w in (self.b_speed, self.b_pip, self.b_fs):
            right.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)
        # equal zone widths -> transport sits at the exact centre,
        # outer insets mirror each other
        row.addLayout(left, 1)
        row.addLayout(centre, 1)
        row.addLayout(right, 1)
        bl.addLayout(row)
        self.time = self.t_elapsed        # compat alias (older QA / miniplayer)

        # bar fade (Apple HUD): opacity effect only while fading —
        # permanent effect re-rendered the pill every video frame
        self._bar_fx = QGraphicsOpacityEffect(self.stage.bar)
        self._bar_fx.setOpacity(1.0)
        self._bar_opacity = 1.0
        from PyQt6.QtCore import QVariantAnimation
        self._bar_anim = QVariantAnimation(self, duration=220)
        self._bar_anim.valueChanged.connect(self._bar_fade_tick)
        self._bar_anim.finished.connect(self._bar_anim_done)
        self._bar_want = True

        self.hide_t = QTimer(self, singleShot=True, interval=2600)
        self.hide_t.timeout.connect(self._autohide)
        self._click_t = QTimer(self, singleShot=True, interval=230)
        self._click_t.timeout.connect(self.toggle)
        self._flash_t = QTimer(self, singleShot=True, interval=520)
        self._flash_t.timeout.connect(self._flash_done)
        self._buffer_t = QTimer(self, singleShot=True, interval=450)
        self._buffer_t.timeout.connect(self._buffer_show)
        self.b_play.clicked.connect(self.toggle)
        self.b_back10.clicked.connect(lambda _=False: self._seek_by(-10000, flash="−10s"))
        self.b_fwd10.clicked.connect(lambda _=False: self._seek_by(10000, flash="+10s"))
        self.b_vol.clicked.connect(self.toggle_mute)
        self.b_subs.clicked.connect(lambda _=False: self._tracks_menu())
        self.b_pip.clicked.connect(lambda _=False: self.ql.minimize())
        self.b_fs.clicked.connect(self.toggle_fullscreen)
        self.b_speed.clicked.connect(lambda _=False: self._speed_menu())
        self.vol.valueChanged.connect(self._vol_changed)
        self._seek_want: int | None = None
        self._seek_pos = 0
        self._seek_t = QTimer(self, singleShot=True, interval=90)
        self._seek_t.timeout.connect(self._seek_tick)
        self._seek_hold = QTimer(self, singleShot=True, interval=350)
        self.seekbar.seek.connect(self._seek_to)
        self.seekbar.released.connect(self._seek_flush)
        # the music panel has its own controls; they drive the same player
        a = self.aview
        a.seek.seek.connect(self._seek_to)
        a.seek.released.connect(self._seek_flush)
        a.cover.clicked.connect(self.toggle)
        a.play.clicked.connect(self.toggle)
        a.prev.clicked.connect(lambda _=False: self._skip(-1))
        a.next.clicked.connect(lambda _=False: self._skip(1))
        a.shuffle.clicked.connect(self.toggle_shuffle)
        a.loop.clicked.connect(lambda _=False: self.toggle_loop())
        a.speed.clicked.connect(lambda _=False: self._speed_menu(a.speed))
        a.vbtn.clicked.connect(self.toggle_mute)
        a.fs_btn.clicked.connect(self.toggle_fullscreen)
        a.queue.track_clicked.connect(self.play_track)
        a.queue.lyric_seek.connect(self._seek_to)
        a.queue.width_changed.connect(
            lambda w: self.settings.setValue("player/queue_width", w))
        a.queue_toggled.connect(
            lambda on: self.settings.setValue("player/queue_open", on))
        a.queue.target_w = max(260, min(540, int(
            self.settings.value("player/queue_width", 360) or 360)))
        a.vol.valueChanged.connect(self.vol.setValue)
        self.vol.valueChanged.connect(a.vol.setValue)
        self.seekbar.hover.connect(self._hover)
        self.seekbar.left.connect(self.popup.hide)
        a.seek.use_tip = False
        a.seek.hover.connect(self._hover_audio)
        a.seek.left.connect(self.popup.hide)

    def _chip_style(self):
        css = (f"QPushButton#tbtn{{background:{theme.c['container']}; color:{theme.c['on_container']}; border:none;"
               " border-radius:21px; padding:0 6px; font-weight:600; min-height:42px; max-height:42px;}"
               f"QPushButton#tbtn:hover{{background:{theme.c['accent']}; color:{theme.c['on_accent']};}}")
        self.b_speed.setStyleSheet(css)
        self.vol.setStyleSheet(slider_css())
        for lb in (self.t_elapsed, self.t_remain):
            lb.setStyleSheet(f"background:transparent; color:{theme.c['fg_dim']};")

    def _stage_resized(self, bar_w: int):
        """Shed secondary controls as the pill narrows; never clip."""
        size = (self.stage.width(), self.stage.height())
        changed = size != getattr(self, "_stage_size", None)
        self._stage_size = size
        if changed and self.is_video and not self.audio_only and self._playing \
                and not getattr(self, "_in_relayout", False):
            self._in_relayout = True
            try:
                self._wake()          # resizing wakes the HUD (Apple behaviour)
            finally:
                self._in_relayout = False
        # shed in mirror pairs so the pill stays symmetrical
        self.b_speed.setVisible(bar_w >= 560)
        self.b_subs.setVisible(bar_w >= 500)
        self.b_pip.setVisible(bar_w >= 500)
        self.volbox.reach = 84 if bar_w >= 680 else 0
        if self.volbox.reach == 0:
            self.volbox.collapse()
        self.t_elapsed.setVisible(bar_w >= 400)
        self.t_remain.setVisible(bar_w >= 400)

    # ── player ──
    def _ensure(self) -> bool:
        if self.player is not None:
            return True
        if not _load_mm():
            return False
        self.player = mm.QMediaPlayer(self)
        self.audio = mm.QAudioOutput(self)
        self.audio.setVolume(self._gain(self.vol.value()))
        self.player.setAudioOutput(self.audio)
        try:                                   # speed without chipmunk pitch
            if self.player.pitchCompensationAvailability().name != "Unavailable":
                self.player.setPitchCompensation(True)
        except Exception:  # noqa: BLE001 - older Qt
            pass
        from PyQt6.QtMultimedia import QVideoSink
        self.video = VideoCanvas(self)
        self.video.installEventFilter(self)
        self.stage.stack.addWidget(self.video)
        self.sink = QVideoSink(self)
        self.sink.videoFrameChanged.connect(self._frame)
        self.player.setVideoSink(self.sink)
        self.player.durationChanged.connect(self._dur)
        self.player.positionChanged.connect(self._pos)
        self.player.playbackStateChanged.connect(self._state)
        self.player.mediaStatusChanged.connect(self._status)
        self.player.metaDataChanged.connect(self._meta)
        self.player.errorOccurred.connect(self._on_error)
        for sig, fn in (("tracksChanged", self._tracks_changed),
                        ("hasVideoChanged", self._has_video),
                        ("hasAudioChanged", self._has_audio)):
            try:
                getattr(self.player, sig).connect(fn)
            except Exception:  # noqa: BLE001
                pass
        try:
            self.player.bufferProgressChanged.connect(self._buffer_progress)
        except Exception:  # noqa: BLE001
            pass
        return True

    def _pref(self, key: str, default: bool = True) -> bool:
        v = self.settings.value(f"player/{key}", None)
        return default if v is None else str(v).lower() not in ("false", "0", "no")

    def load(self, path: str) -> bool:
        if not self._ensure():
            return False
        self._save_resume()
        self._stop_thumbs()
        self._gen += 1
        self._error = ""
        self._retried = False
        self.path = path
        ext = Path(path).suffix.lower()
        self.is_video = ext in QL_VIDEO or (ext not in QL_AUDIO and mime_db.mimeTypeForFile(path).name().startswith("video/"))
        self.audio_only = False
        self.ended = False
        self._ab = [None, None]
        self.seekbar.set_ab(None, None)
        self._sub_mode = ("off", None)
        self._sub_track = None
        self._embedded_sub_text = ""
        self.stage.subs.set_text("")
        self.stage.error.hide()
        self.stage.center.set_spinning(False)
        self._sidecars = find_sidecars(path) if self.is_video else []
        self._probe = {}
        self._info_bits = []
        self.stats = {"first_frame_ms": None, "frames": 0, "dropped": 0,
                      "seeks": 0, "load_t0": time.perf_counter()}
        self._resume_at = None
        if self.is_video and self._pref("resume", True):
            got = self.resume.get(path)
            if got and got[1] > 60000:
                self._resume_at = got[0]
        for bar in (self.seekbar, self.aview.seek):
            bar.set_range(0)
            bar.set_pos(0)
            bar.set_buffered(0)
        self.aview.cur.setText("0:00")
        self.aview.tot.setText("0:00")
        self._show_times(0, 0)
        self.stage.bar.setVisible(self.is_video)
        self._bar_anim.stop()
        self._bar_opacity = 1.0
        try:
            if self.stage.bar.graphicsEffect() is self._bar_fx:
                self.stage.bar.setGraphicsEffect(None)
        except RuntimeError:
            pass
        self._bar_want = True
        self.aview.set_meta(Path(path).stem)
        self.video.clear()
        self.video.fill = False
        self._want_poster(path)
        self.stage.stack.setCurrentWidget(self.video if self.is_video else self.aview)
        self.stage.update()
        self.stage.relayout()
        if not os.path.isfile(path):
            self._show_error("File not found", path)
            return True
        self.player.setSource(QUrl.fromLocalFile(path))
        self.player.setLoops(-1 if self.loop else 1)
        self.player.play()
        self._wake()
        if self.ql.isVisible():
            self.setFocus()
        if not self.is_video:
            self._build_playlist()
            self._load_lyrics(path)
        self.trackChanged.emit()
        if self.is_video:
            self._probe_async(path, self._gen)
        return True

    def _probe_async(self, path: str, gen: int):
        import threading

        def work():
            info = probe_media(path)
            if gen == self._gen and info:
                QTimer.singleShot(0, lambda: self._probe_done(path, gen, info))
        threading.Thread(target=work, daemon=True).start()

    def _probe_done(self, path: str, gen: int, info: dict):
        if gen != self._gen or path != self.path:
            return
        self._probe = info
        if info.get("fps"):
            self._fps = float(info["fps"])
        self._refresh_info()

    def _refresh_info(self):
        bits = list(self._info_bits)
        pr = self._probe
        if pr.get("hdr"):
            bits.append("HDR")
        if pr.get("rotation"):
            bits.append(f"rotated {pr['rotation']}°")
        if pr.get("chapters"):
            bits.append(f"{pr['chapters']} chapters")
        if self.is_video:
            bits.append(hw_decode_mode())
            if self.player is not None and not self.player.hasAudio() and self.player.duration():
                bits.append("no audio track")
        if bits:
            self.ql.set_info("   ·   ".join(bits))

    def _want_poster(self, path: str):
        if self._poster_job is not None:
            self._poster_job.cancel()
        gen = self._gen
        job = ThumbJob(path, "video" if self.is_video else "audio", self._poster_sig,
                       alive=lambda: gen == self._gen, size=640)
        job._gen = gen
        self._poster_job = job
        submit(job)

    def _poster_done(self, path: str, img):
        if path != self.path or img is None or img.isNull():
            return
        if self.is_video and not self.audio_only:
            self.video.set_poster(img)
        elif self.aview.cover.cover is None:
            self.aview.set_meta(self.aview.title.text, self.aview.artist.text, img)
            self.trackChanged.emit()   # 5.3.0: miniplayer must see the late cover

    def _load_lyrics(self, path: str):
        """Sidecar lyrics (.lrc timed, or .txt plain) beside the track."""
        lines: list = []
        base = Path(path)
        for ext in (".lrc", ".txt"):
            cand = base.with_suffix(ext)
            if cand.is_file() and cand != base:
                try:
                    raw = cand.read_text(encoding="utf-8", errors="replace")[:262144]
                except OSError:
                    raw = ""
                if ext == ".lrc":
                    import re as _re
                    for ln in raw.splitlines():
                        stamps = _re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", ln)
                        text = _re.sub(r"\[[^\]]*\]", "", ln).strip()
                        for mm_, ss in stamps:
                            lines.append((int(mm_) * 60000 + int(float(ss) * 1000), text))
                    lines.sort()
                elif raw.strip():
                    lines = [(0, ln.strip()) for ln in raw.splitlines() if ln.strip()]
                if lines:
                    break
        self.aview.queue.set_lyrics(lines[:600])

    # ── playlist (the audio files next to the current one) ──
    def _build_playlist(self):
        d = os.path.dirname(self.path)
        if d == self._pl_dir and self.path in self.playlist:
            self.aview.queue.set_current(self.path)
            return
        try:
            names = [n for n in os.listdir(d) if Path(n).suffix.lower() in QL_AUDIO
                     and os.path.isfile(os.path.join(d, n)) and (self.ql.win.show_hidden or not n.startswith("."))]
        except OSError:
            names = []
        self.playlist = [os.path.join(d, n) for n in sorted(names, key=natural_key)]
        self._pl_dir = d
        self._sfut, self._shist = [], []
        self.aview.queue.set_queue(self.playlist, self.path)

    def _skip(self, d: int):
        if self.is_video:
            self.ql.step(d)
        else:
            self.next_track(d)

    def next_track(self, d: int, auto: bool = False):
        pl = self.playlist
        if not pl or self.path not in pl:
            return
        if d < 0 and not auto and self.player is not None and self.player.position() > 3000:
            self.player.setPosition(0)
            return
        if self.shuffle:
            if d > 0:
                if not self._sfut:
                    rest = [p for p in pl if p != self.path]
                    random.shuffle(rest)
                    self._sfut = rest or [self.path]
                self._shist.append(self.path)
                nxt = self._sfut.pop(0)
            elif self._shist:
                self._sfut.insert(0, self.path)
                nxt = self._shist.pop()
            else:
                self.player.setPosition(0)
                return
        else:
            i = pl.index(self.path) + d
            if not 0 <= i < len(pl):
                if auto:
                    return
                i %= len(pl)
            nxt = pl[i]
        self.play_track(nxt)

    def play_track(self, path: str):
        if self.ql.isVisible() and self.ql.page is self:
            self.ql.show_file(path)
        else:
            self.load(path)

    def toggle_shuffle(self):
        self.shuffle = not self.shuffle
        self._sfut, self._shist = [], []
        self.aview.shuffle.fgkey = "accent" if self.shuffle else "fg"
        self.aview.shuffle.update()
        self.stateChanged.emit()

    def _save_resume(self):
        if (self.is_video and self.player is not None and self.path
                and self._pref("resume", True)):
            self.resume.put(self.path, self.player.position(), self.player.duration())

    def unload(self):
        self._save_resume()
        self._gen += 1
        if self._poster_job is not None:
            self._poster_job.cancel()
            self._poster_job = None
        self._stop_thumbs()
        self.hide_t.stop()
        self._click_t.stop()
        self._buffer_t.stop()
        self.stage.center.set_spinning(False)
        self.stage.subs.set_text("")
        self.aview.set_playing(False)
        if self.player is not None:
            self.player.stop()
            self.player.setSource(QUrl())
            QTimer.singleShot(400, malloc_trim)

    def _frame(self, frame):
        if not self.is_video or not frame.isValid():
            return
        if self.stats["first_frame_ms"] is None and self.player is not None \
                and self.player.source().toLocalFile() == self.path \
                and self.player.duration() > 0:
            self.stats["first_frame_ms"] = (time.perf_counter() - self.stats["load_t0"]) * 1000
        try:
            txt = frame.subtitleText()
        except Exception:  # noqa: BLE001
            txt = ""
        if txt != self._embedded_sub_text:
            self._embedded_sub_text = txt
            if self._sub_mode[0] == "embedded":
                self.stage.subs.set_text(txt)
        mv = self.ql.win.mini_vid
        if self.video.isVisible():
            v = self.video
        elif mv is not None and mv.isVisible():
            v = mv
        else:
            return
        if not v.ready:
            self.stats["dropped"] += 1
            return
        v.ready = False
        try:
            img = frame.toImage()
        except Exception:  # noqa: BLE001
            img = None
        if img is not None and not img.isNull():
            self.stats["frames"] += 1
            # 4K on a smaller canvas: shrink once here so paint is a
            # 1:1 copy.  Bilinear while playing (smooth shrink of every
            # frame starved the GUI thread); smooth when paused.
            if v is self.video and not v.fill:
                dpr = v.devicePixelRatioF()
                cw, ch = max(1, round(v.width() * dpr)), max(1, round(v.height() * dpr))
                if img.width() > cw * 1.25 or img.height() > ch * 1.25:
                    img = img.scaled(
                        cw, ch, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation if not self._playing
                        else Qt.TransformationMode.FastTransformation)
            v.set_image(img)
        else:
            v.ready = True

    def _dur(self, d: int):
        self.seekbar.set_range(d)
        self.aview.seek.set_range(d)
        self.aview.tot.setText(fmt_ms(d))
        self._show_times(self.player.position() if self.player else 0, d)
        if d > 0:
            self._apply_resume()
        self._maybe_audio_only()
        self._start_thumbs(d)
        self._refresh_info()

    def _apply_resume(self):
        """Seek to the saved position once the media is actually loaded —
        setPosition before LoadedMedia is silently dropped by Qt."""
        if not self._resume_at or self.player is None:
            return
        MS = mm.QMediaPlayer.MediaStatus
        if self.player.mediaStatus() not in (MS.LoadedMedia, MS.BufferedMedia, MS.BufferingMedia):
            return
        d = self.player.duration()
        if not d:
            return
        at, self._resume_at = self._resume_at, None
        if 10000 < at < d - 15000:
            self._seek_to(at)
            self.stage.flash.show_text(f"Resumed {fmt_ms(at)}")

    def _has_video(self, has: bool):
        if self.is_video and not has:
            self._maybe_audio_only()

    def _has_audio(self, _has: bool):
        self._refresh_info()
        self._icons()

    def _maybe_audio_only(self):
        """Audio-only stream in a video container → music panel."""
        if self.audio_only or self.player is None or self.player.hasVideo():
            return
        if not self.player.hasAudio():
            return
        self.audio_only = True
        self.stage.stack.setCurrentWidget(self.aview)
        self.stage.bar.hide()
        self.stage.center.hide()
        self._build_playlist()

    def _tracks_changed(self):
        self._maybe_audio_only()
        # auto-enable subtitles: embedded default/first, else sidecar
        if (self.is_video and not self.audio_only and self._sub_mode[0] == "off"
                and self._pref("subtitles_auto", True) and not self._error):
            emb = self._embedded_subs()
            if emb:
                self._set_subtitle(("embedded", emb[0][0]))
            elif self._sidecars:
                self._set_subtitle(("external", self._sidecars[0]))
        self._icons()

    # ── subtitles / audio tracks ──
    def _embedded_subs(self) -> list:
        if self.player is None:
            return []
        try:
            return [(i, _track_label(md, f"Track {i + 1}"))
                    for i, md in enumerate(self.player.subtitleTracks())]
        except Exception:  # noqa: BLE001
            return []

    def _audio_tracks(self) -> list:
        if self.player is None:
            return []
        try:
            return [(i, _track_label(md, f"Audio {i + 1}"))
                    for i, md in enumerate(self.player.audioTracks())]
        except Exception:  # noqa: BLE001
            return []

    def _set_subtitle(self, mode: tuple):
        self._sub_mode = mode
        kind, val = mode
        self._sub_track = None
        if self.player is not None:
            try:
                self.player.setActiveSubtitleTrack(val if kind == "embedded" else -1)
            except Exception:  # noqa: BLE001
                pass
        if kind == "external":
            self._sub_track = SubtitleTrack(val)
            if not self._sub_track:
                self.stage.flash.show_text("No subtitles in that file")
                self._sub_mode = ("off", None)
            elif self.player is not None:
                self.stage.subs.set_text(self._sub_track.text_at(self.player.position()))
        elif kind == "embedded":
            self.stage.subs.set_text(self._embedded_sub_text)
        else:
            self.stage.subs.set_text("")
        self._icons()

    def _set_audio_track(self, i: int):
        if self.player is not None:
            try:
                self.player.setActiveAudioTrack(i)
            except Exception:  # noqa: BLE001
                pass

    def _tracks_menu(self):
        m = ExpressiveMenu(self, organize=False, compact=True)
        emb = self._embedded_subs()
        m.add_entry("Subtitles off", None, lambda: self._set_subtitle(("off", None)),
                    checked=self._sub_mode[0] == "off", group="view")
        for i, label in emb:
            m.add_entry(label, None, lambda i=i: self._set_subtitle(("embedded", i)),
                        checked=self._sub_mode == ("embedded", i), group="view")
        for path in self._sidecars:
            m.add_entry(sidecar_label(path, self.path), None,
                        lambda p=path: self._set_subtitle(("external", p)),
                        checked=self._sub_mode == ("external", path), group="view")
        m.addSeparator()
        for i, label in enumerate(("Small subtitles", "Medium subtitles", "Large subtitles")):
            m.add_entry(label, None, lambda i=i: self._set_sub_size(i),
                        checked=self._sub_size == i, group="view")
        m.addSeparator()
        m.add_entry("Loop", "repeat", lambda: self.toggle_loop(),
                    checked=self.loop, group="view")
        ab_label = ("A–B loop off" if self._ab[1] is not None else
                    "A–B loop · set end (B)" if self._ab[0] is not None else
                    "A–B loop · set start (A)")
        m.add_entry(ab_label, "repeat_one", lambda: self._ab_press(),
                    checked=self._ab[1] is not None, group="view")
        aud = self._audio_tracks()
        if len(aud) > 1:
            m.addSeparator()
            cur = self.player.activeAudioTrack() if self.player else -1
            for i, label in aud:
                m.add_entry(f"Audio · {label}", "audiotrack",
                            lambda i=i: self._set_audio_track(i),
                            checked=cur == i, group="view")
        m.exec_anchored(self.b_subs, above=True, align="center")

    def _set_sub_size(self, i: int):
        self._sub_size = i
        self.settings.setValue("player/sub_size", i)
        self.stage.subs.set_size(i)
        if self._sub_mode[0] == "off":
            self.stage.flash.show_text("Subtitle size saved")

    def toggle_subtitles(self):
        if self._sub_mode[0] != "off":
            self._set_subtitle(("off", None))
            self.stage.flash.show_text("Subtitles off")
            return
        emb = self._embedded_subs()
        if emb:
            self._set_subtitle(("embedded", emb[0][0]))
        elif self._sidecars:
            self._set_subtitle(("external", self._sidecars[0]))
        else:
            self.stage.flash.show_text("No subtitles")

    # ── preview thumbnails on the scrubber (video only; needs ffmpeg) ──
    def _fill_ok(self) -> bool:
        return not self._playing and not self.seekbar._drag

    def _stop_thumbs(self):
        if self.tw is not None:
            self.tw.close()
            self.tw = None
        self.tcache.clear()
        self.popup.hide()
        self.seekbar.use_tip = True

    def _start_thumbs(self, d: int):
        if self.tw is not None or not self.is_video or self.audio_only or d <= 0 or not shutil.which("ffmpeg"):
            return
        n = int(min(200, max(10, d / 1000 / 5)))
        self.twid += 1
        self.tw = ThumbWorker(self.path, d / 1000, n, self.tsig, self.twid, allow_fill=self._fill_ok)
        self.seekbar.use_tip = False

    def _nearest(self, b: int) -> QImage | None:
        if not self.tcache:
            return None
        k = min(self.tcache, key=lambda x: abs(x - b))
        return self.tcache[k]

    def _hover_audio(self, ms: int, x: float):
        if self.is_video and not self.audio_only:
            return
        self.popup.show_at(None, fmt_ms(ms), video=False)
        top = self.aview.seek.mapTo(self.stage, QPoint(int(x), 0))
        pw = self.popup.width()
        self.popup.move(max(8, min(self.stage.width() - pw - 8, top.x() - pw // 2)), top.y() - self.popup.height() - 8)
        self.popup.show()
        self.popup.raise_()

    def _hover(self, ms: int, x: float):
        if not self.is_video or self.audio_only:
            return
        self._hov = (ms, x)
        img = None
        if self.tw is not None:
            b = min(self.tw.n - 1, int(ms / (self.tw.dur * 1000 / self.tw.n)))
            if b not in self.tcache:
                self.tw.request(b)          # urgent even while dragging: one ffmpeg, queue-jumped
            img = self.tcache.get(b) or self._nearest(b)
        self.popup.show_at(img, fmt_ms(ms))
        top = self.seekbar.mapTo(self.stage, QPoint(int(x), 0))
        pw = self.popup.width()
        self.popup.move(max(8, min(self.stage.width() - pw - 8, top.x() - pw // 2)), top.y() - self.popup.height() - 10)
        self.popup.show()
        self.popup.raise_()

    def _thumb(self, wid: int, b: int, img: QImage):
        if wid != self.twid or self.tw is None:
            return
        self.tcache[b] = img
        while len(self.tcache) > 120:
            self.tcache.pop(next(iter(self.tcache)))
        if self._hov and self.popup.isVisible() and self.seekbar.hx >= 0:
            self._hover(*self._hov)

    # ── seeking ──
    def _seek_to(self, ms: int):
        if self.player is None:
            return
        ms = max(0, min(self.player.duration() or ms, int(ms)))
        self._seek_want = self._seek_pos = ms
        self._seek_hold.start()
        self.ended = False
        self._show_pos(ms)
        if not self._seek_t.isActive():
            self._seek_tick()

    def _seek_tick(self):
        if self._seek_want is None or self.player is None:
            return
        ms, self._seek_want = self._seek_want, None
        self.stats["seeks"] += 1
        self.player.setPosition(ms)
        self._seek_t.start()

    def _seek_flush(self, ms: int):
        """Drag released: the final position goes to the decoder now."""
        self._seek_want = int(ms)
        self._seek_t.stop()
        self._seek_tick()
        self.popup.hide()

    def _show_times(self, pos: int, dur: int):
        self.t_elapsed.setText(fmt_ms(pos))
        self.t_remain.setText(f"-{fmt_ms(max(0, dur - pos))}" if self._show_remaining else fmt_ms(dur))

    def _show_pos(self, pos: int):
        d = self.player.duration() if self.player is not None else 0
        self.seekbar.set_pos(pos)
        self.aview.seek.set_pos(pos)
        self.aview.cur.setText(fmt_ms(pos))
        self._show_times(pos, d)

    def _pos(self, pos: int):
        if self._seek_hold.isActive():
            return
        dur = self.player.duration()
        # A–B loop
        a, b = self._ab
        if a is not None and b is not None and pos >= b:
            self._seek_to(a)
            return
        self.posChanged.emit(pos, dur)
        self.seekbar.set_pos(pos)
        self.aview.seek.set_pos(pos)
        if self._sub_track is not None:
            self.stage.subs.set_text(self._sub_track.text_at(pos))
        if not self.is_video:
            self.aview.queue.set_pos_ms(pos)
        sec = pos // 1000
        if sec != self._pos_second:          # labels repaint 1×/s, not per position tick
            self._pos_second = sec
            self.aview.cur.setText(fmt_ms(pos))
            self._show_times(pos, dur)
            now = time.monotonic()
            if now - self._last_save > 5.0:
                self._last_save = now
                self._save_resume()

    def _state(self, s):
        playing = s == mm.QMediaPlayer.PlaybackState.PlayingState
        self._playing = playing
        if playing:
            self.ended = False
            self.stage.error.hide()
        self.b_play.set_icon("pause" if playing else ("replay" if self.ended else "play"))
        self.seekbar.set_playing(playing)
        self.aview.seek.set_playing(playing)
        self.aview.set_playing(playing, self.ended)
        if self.video is not None:
            self.video.sharp = not playing
            self.video.update()
        if not self.stage.center.spinning:
            self.stage.center.name = "replay" if self.ended else "play"
            self.stage.center.setVisible(self.is_video and not self.audio_only
                                         and not playing and bool(self.path) and not self._error)
            self.stage.center.update()
        self._wake()
        self.stateChanged.emit()

    def _status(self, st):
        self._maybe_audio_only()
        self._apply_resume()
        MS = mm.QMediaPlayer.MediaStatus
        if st in (MS.LoadingMedia, MS.BufferingMedia, MS.StalledMedia):
            if not self._buffer_t.isActive() and not self.stage.center.spinning:
                self._buffer_t.start()
        else:
            self._buffer_t.stop()
            if self.stage.center.spinning:
                self.stage.center.set_spinning(False)
                self._state(self.player.playbackState())
        if st == MS.EndOfMedia and not self.loop and self._ab[1] is None:
            self.ended = True
            if self.is_video:
                self.resume.clear(self.path)
            self.aview.set_playing(False, True)
            self.b_play.set_icon("replay")
            self.stage.center.name = "replay"
            self.stage.center.setVisible(self.is_video and not self.audio_only)
            self.stage.center.update()
            self._bar_show(True)
            self.stateChanged.emit()
            if not self.is_video or self.audio_only:
                self.next_track(1, auto=True)

    def _buffer_show(self):
        if self.is_video and not self.audio_only and not self._error:
            self.stage.center.set_spinning(True)

    def _buffer_progress(self, f: float):
        frac = float(f)
        try:
            dur = self.player.duration()
            rng = self.player.bufferedTimeRange()
            if dur and rng is not None and not rng.isEmpty():
                frac = max(frac, min(1.0, rng.end() / dur))
        except Exception:  # noqa: BLE001
            pass
        self.seekbar.set_buffered(frac)
        self.aview.seek.set_buffered(frac)

    def _meta(self):
        try:
            from PyQt6.QtMultimedia import QMediaMetaData as MD
            md = self.player.metaData()
            title = md.stringValue(MD.Key.Title) or Path(self.path).stem
            artist = md.stringValue(MD.Key.ContributingArtist) or md.stringValue(MD.Key.AlbumArtist)
            cover = md.value(MD.Key.CoverArtImage) or md.value(MD.Key.ThumbnailImage)
            if isinstance(cover, QImage) and not cover.isNull():
                self.aview.set_meta(title, artist or "", cover)
            elif self.aview.cover.cover is not None:
                self.aview.title.set_text(title)
                self.aview.artist.set_text(artist or "")
            else:
                self.aview.set_meta(title, artist or "", None)
            bits = []
            if self.is_video:
                res = md.value(MD.Key.Resolution)
                if res is not None and hasattr(res, "width") and res.width() > 0:
                    bits.append(f"{res.width()}×{res.height()}")
                vc = md.stringValue(MD.Key.VideoCodec)
                fr = md.value(MD.Key.VideoFrameRate)
                if vc:
                    bits.append(vc)
                if isinstance(fr, (int, float)) and fr > 0:
                    self._fps = float(fr)
                    bits.append(f"{fr:g} fps")
                if md.value(MD.Key.HasHdrContent):
                    bits.append("HDR")
            ac = md.stringValue(MD.Key.AudioCodec)
            br = md.value(MD.Key.AudioBitRate)
            if ac:
                bits.append(ac)
            if isinstance(br, int) and br > 0:
                bits.append(f"{br // 1000} kbps")
            if not self.is_video:
                self.aview.queue.set_current(self.path, title, artist or "")
            if bits:
                self._info_bits = bits
                self._refresh_info()
            self.trackChanged.emit()
        except Exception:  # noqa: BLE001
            pass

    # ── errors ──
    def _on_error(self, err, msg=""):
        if self.player is not None and self.path:
            src = self.player.source().toLocalFile()
            if src and src != self.path:
                return
        # one silent retry for transient resource errors (slow disk, race)
        name = getattr(err, "name", str(err))
        if name == "ResourceError" and not self._retried and os.path.isfile(self.path):
            self._retried = True
            QTimer.singleShot(600, self._retry)
            return
        detail = str(msg or "").strip()
        codec = (self._probe.get("video_codec") or self._probe.get("audio", [{}])[0].get("codec")
                 if self._probe.get("audio") else self._probe.get("video_codec"))
        if name == "FormatError" or "codec" in detail.lower() or "format" in detail.lower():
            title = "This format can't be played here"
            detail = (f"{codec} is not supported by the system FFmpeg" if codec
                      else detail or "Unsupported codec or container")
        elif not os.path.exists(self.path):
            title, detail = "File not found", self.path
        else:
            title = "Cannot play this file"
            detail = detail or "The file may be corrupt or incomplete"
        self._show_error(title, detail)

    def _show_error(self, title: str, detail: str):
        self._error = detail
        self.stage.center.set_spinning(False)
        self.stage.center.hide()
        if self.is_video and not self.audio_only:
            self._bar_show(True)
            self.stage.error.show_error(title, detail)
        else:
            self.ql.say(f"{title} — {detail}")
        self.stateChanged.emit()

    def _retry(self):
        if not self.path or self.player is None:
            return
        self._error = ""
        self.stage.error.hide()
        self.player.stop()
        self.player.setSource(QUrl.fromLocalFile(self.path))
        self.player.play()
        self._wake()

    def _open_external(self):
        from dasma.core.opener import open_path
        if self.path:
            open_path(self.path)

    # ── controls ──
    def toggle(self):
        if self.player is None:
            return
        if self._error and self.path:
            self._retried = True
            self._retry()
            return
        if self.player.playbackState() == mm.QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            self._save_resume()
            self._flash("pause")
        else:
            if self.ended:
                self.player.setPosition(0)
                self.ended = False
            self.player.play()
            self._flash("play")

    def _flash(self, name: str):
        if not self.is_video or self.audio_only or self._error:
            return
        c = self.stage.center
        c.set_spinning(False)
        c.name = name
        c.pop()
        self._flash_t.start()

    def _flash_done(self):
        if self._playing and not self.stage.center.spinning:
            self.stage.center.hide()
        elif not self._error:
            self.stage.center.name = "replay" if self.ended else "play"
            self.stage.center.setVisible(self.is_video and not self.audio_only and bool(self.path))
            self.stage.center.update()

    def _seek_by(self, ms: int, flash: str = ""):
        if self.player is not None:
            base = self._seek_pos if self._seek_hold.isActive() else self.player.position()
            self._seek_to(base + ms)
            if flash and self.is_video and not self.audio_only:
                self.stage.flash.show_text(flash)

    def _ab_press(self):
        if self.player is None:
            return
        pos = self.player.position()
        if self._ab[0] is None:
            self._ab = [pos, None]
            self.stage.flash.show_text(f"A · {fmt_ms(pos)}")
        elif self._ab[1] is None and pos > self._ab[0]:
            self._ab[1] = pos
            self.stage.flash.show_text(f"A–B loop · {fmt_ms(self._ab[0])}–{fmt_ms(pos)}")
        else:
            self._ab = [None, None]
            self.stage.flash.show_text("A–B loop off")
        self.seekbar.set_ab(self._ab[0], self._ab[1])

    def _ab_clear(self):
        self._ab = [None, None]
        self.seekbar.set_ab(None, None)

    LOUDNESS_TRIM = 0.42

    @staticmethod
    def _gain(x: int) -> float:
        try:
            from PyQt6.QtMultimedia import QAudio
            g = QAudio.convertVolume(x / 100, QAudio.VolumeScale.LogarithmicVolumeScale,
                                     QAudio.VolumeScale.LinearVolumeScale)
        except Exception:  # noqa: BLE001
            g = x / 100
        return g * MediaPage.LOUDNESS_TRIM

    def _icons(self):
        x = self.vol.value()
        no_audio = (self.player is not None and self.is_video and not self.audio_only
                    and self.player.duration() > 0 and not self.player.hasAudio())
        ic = "mute" if (self.muted or x == 0 or no_audio) else ("volume_low" if x < 45 else "volume")
        self.b_vol.set_icon(ic)
        self.aview.vbtn.set_icon(ic)
        self.volbox.setEnabled(not no_audio)
        self.b_subs.fgkey = "accent" if self._sub_mode[0] != "off" else "fg"
        self.b_subs.update()

    def _vol_changed(self, x: int):
        if self.audio is not None:
            self.audio.setVolume(self._gain(x))
            self.audio.setMuted(self.muted)
        self._icons()

    def toggle_mute(self):
        self.muted = not self.muted
        if self.audio is not None:
            self.audio.setMuted(self.muted)
        self._icons()
        if self.is_video and not self.audio_only:
            self.stage.flash.show_text("Muted" if self.muted else f"Volume {self.vol.value()}%")

    def toggle_loop(self):
        self.loop = not self.loop
        self.aview.loop.fgkey = "accent" if self.loop else "fg"
        self.aview.loop.update()
        if self.player is not None:
            self.player.setLoops(-1 if self.loop else 1)
        if self.is_video and not self.audio_only:
            self.stage.flash.show_text("Loop on" if self.loop else "Loop off")

    def _speed_menu(self, anchor=None):
        anchor = anchor or self.b_speed
        m = ExpressiveMenu(self, organize=False, compact=True, plain=True)
        cur = self.player.playbackRate() if self.player else 1.0
        for r in self.SPEEDS:
            m.add_entry(f"{r:g}×", None,
                        lambda r=r: self._set_speed(r),
                        checked=abs(r - cur) < 0.01, group="view")
        m.exec_anchored(anchor, above=True, align="center")

    def _set_speed(self, r: float):
        if self.player is not None:
            self.player.setPlaybackRate(r)
        self.b_speed.setText(f"{r:g}×")
        self.aview.speed.setText(f"{r:g}×")
        if self.is_video and not self.audio_only:
            self.stage.flash.show_text(f"{r:g}×")

    def _step_speed(self, d: int):
        cur = self.player.playbackRate() if self.player else 1.0
        i = min(range(len(self.SPEEDS)), key=lambda k: abs(self.SPEEDS[k] - cur))
        self._set_speed(self.SPEEDS[max(0, min(len(self.SPEEDS) - 1, i + d))])

    def fs_sync(self, on: bool):
        # no top pill of its own: the overlay dock is the top line;
        # the bottom transport pill keeps its own auto-hide
        self.b_fs.set_icon("fullscreen_exit" if on else "fullscreen")
        if not self.is_video or self.audio_only:
            self.aview.set_fullscreen(on)

    def toggle_fullscreen(self):
        self.ql.set_immersive(not self.ql.immersive)
        self.b_fs.set_icon("fullscreen_exit" if self.ql.immersive else "fullscreen")
        self.stage.update()
        self._wake()
        self.setFocus()

    def escape(self) -> bool:
        if self.ql.immersive:
            self.toggle_fullscreen()
            return True
        return False

    # ── auto-hiding pill (video only, smooth fade) ──
    def _bar_fade_tick(self, x):
        self._bar_opacity = float(x)
        try:
            self._bar_fx.setOpacity(self._bar_opacity)
        except RuntimeError:
            pass

    def _bar_show(self, on: bool):
        if not self.is_video or self.audio_only:
            return
        self._bar_want = on
        bar = self.stage.bar
        if on:
            bar.show()
            self.stage.relayout()
        try:
            attached = bar.graphicsEffect() is self._bar_fx
        except RuntimeError:
            attached = False
        if not attached:
            from PyQt6.QtWidgets import QGraphicsOpacityEffect as _Fx
            self._bar_fx = _Fx(bar)
            self._bar_fx.setOpacity(self._bar_opacity)
            bar.setGraphicsEffect(self._bar_fx)
        self._bar_anim.stop()
        self._bar_anim.setStartValue(self._bar_opacity)
        self._bar_anim.setEndValue(1.0 if on else 0.0)
        self._bar_anim.start()

    def _bar_anim_done(self):
        if not self._bar_want:
            self.stage.bar.hide()
            self.popup.hide()
        else:
            try:
                if self.stage.bar.graphicsEffect() is self._bar_fx:
                    self.stage.bar.setGraphicsEffect(None)   # native at rest
            except RuntimeError:
                pass
        self.stage.relayout()      # subtitles settle above/below the pill

    def _wake(self):
        if self.is_video and not self.audio_only and not self.stage.bar.isVisible():
            self._bar_show(True)
        elif self.is_video and not self.audio_only and self._bar_opacity < 1.0:
            self._bar_show(True)
        self.stage.unsetCursor()
        self.stage.stack.unsetCursor()
        if self.is_video and self.player is not None \
                and self.player.playbackState() == mm.QMediaPlayer.PlaybackState.PlayingState:
            self.hide_t.start()

    def _autohide(self):
        if not self.is_video or self.audio_only or self.stage.bar.underMouse() or self.player is None:
            return
        if self.player.playbackState() == mm.QMediaPlayer.PlaybackState.PlayingState and not self._error:
            self._bar_show(False)
            if self.ql.immersive:
                self.stage.setCursor(Qt.CursorShape.BlankCursor)
                self.stage.stack.setCursor(Qt.CursorShape.BlankCursor)

    def eventFilter(self, obj, e):
        t = e.type()
        if obj is self.t_remain and t == QEvent.Type.MouseButtonRelease:
            self._show_remaining = not self._show_remaining
            if self.player is not None:
                self._show_times(self.player.position(), self.player.duration())
            return True
        if obj in (self.stage, self.video):
            if t == QEvent.Type.MouseMove:
                self._wake()
            elif t == QEvent.Type.Wheel and self.is_video and not self.audio_only:
                steps = e.angleDelta().y() / 120.0
                if e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self._seek_by(int(steps * 5000), flash="+5s" if steps > 0 else "−5s")
                else:
                    self.vol.setValue(max(0, min(100, self.vol.value() + int(steps * 5))))
                    self.stage.flash.show_text(f"Volume {self.vol.value()}%")
                self._wake()
                return True
            elif t == QEvent.Type.MouseButtonRelease and e.button() == Qt.MouseButton.LeftButton \
                    and obj is not self.stage:
                # delay single-click so double-click fullscreen never pause-flashes
                if self.is_video and not self.audio_only:
                    self._click_t.start()
                else:
                    self.toggle()
            elif t == QEvent.Type.MouseButtonDblClick and self.is_video and not self.audio_only:
                self._click_t.stop()
                self.toggle_fullscreen()
        return super().eventFilter(obj, e)

    def keyPressEvent(self, e):
        k, txt, sh = e.key(), e.text(), bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self._wake()
        if k == Qt.Key.Key_Space or txt == "k":
            self.toggle()
        elif k == Qt.Key.Key_Left:
            self._seek_by(-5000)
        elif k == Qt.Key.Key_Right:
            self._seek_by(5000)
        elif txt == "j":
            self._seek_by(-10000, flash="−10s")
        elif txt == "l":
            self._seek_by(10000, flash="+10s")
        elif k == Qt.Key.Key_Up:
            self.vol.setValue(self.vol.value() + 5)
        elif k == Qt.Key.Key_Down:
            self.vol.setValue(self.vol.value() - 5)
        elif txt == "m":
            self.toggle_mute()
        elif txt == "f":
            self.toggle_fullscreen()
        elif txt == "," and not self._playing:
            self._seek_by(-max(1, int(1000 / max(1.0, self._fps))))
        elif txt == "." and not self._playing:
            self._seek_by(max(1, int(1000 / max(1.0, self._fps))))
        elif txt == "c" and self.is_video:
            self.toggle_subtitles()
        elif txt == "a" and self.is_video and not sh:
            self._ab_press()
        elif txt == "b" and self.is_video:
            self._ab_press()
        elif txt == "A" and sh:
            self._ab_clear()
            self.stage.flash.show_text("A–B loop off")
        elif txt == "p" and self.is_video:
            self.ql.minimize()
        elif txt == "z" and self.is_video and self.video is not None:
            self.video.fill = not self.video.fill
            self.video.update()
            self.stage.flash.show_text("Fill" if self.video.fill else "Fit")
        elif txt in "0123456789" and txt and self.player is not None and self.player.duration():
            self._seek_to(self.player.duration() * int(txt) // 10)
        elif k == Qt.Key.Key_Home and self.player is not None:
            self._seek_to(0)
        elif k == Qt.Key.Key_End and self.player is not None:
            self._seek_to(max(0, self.player.duration() - 500))
        elif txt == ">":
            self._step_speed(1)
        elif txt == "<":
            self._step_speed(-1)
        elif txt == "N" and sh:
            self._skip(1)
        elif txt == "P" and sh:
            self._skip(-1)
        elif txt == "s" and not self.is_video:
            self.toggle_shuffle()
        elif txt == "q" and not self.is_video:
            self.aview.toggle_queue()
        else:
            super().keyPressEvent(e)
