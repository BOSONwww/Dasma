"""Lazy loading of QtMultimedia and QtPdf, plus optional external engines.

These modules are heavy, so they are only detected at start-up and loaded when a video / audio / PDF is
first needed. The names QMediaPlayer, QAudioOutput, QVideoWidget, HAVE_MM and HAVE_PDF change at run time,
so everywhere else they are used as `mm.QMediaPlayer`, `mm.HAVE_PDF` … (never imported by name).

Engine choices (3.0.0, see the preview-engine audit):
  * Video/audio: QtMultimedia with its FFmpeg backend (qt6-multimedia-ffmpeg on
    Arch).  libmpv would decode more exotic files, but python-mpv is not in the
    Arch repos and embedding mpv's render API in a Widgets app means an OpenGL
    widget + manual frame timing — packaging and HiDPI risk for a file-manager
    preview.  GStreamer needs gst-python (also not a clean Arch dependency for
    PyQt) and a playbin pipeline glued to a QWidget.  QtMultimedia/FFmpeg is
    the only engine that is a plain pacman dependency and shares the app's
    event loop, so it stays primary; the `ffmpeg` CLI (optdepend) covers
    poster frames, seek thumbnails and cover art.
  * PDF: QtPdf (PDFium, python-pyqt6-pdf bindings) when importable —
    in-process rendering, search and text selection.  Otherwise poppler's
    pdftoppm/pdfinfo/pdftotext as async subprocesses (optdepend: poppler).
    Both paths are fully supported; neither is allowed to crash the app.
  * Images: QImageReader scaled decode (qt6-imageformats for webp/tiff/avif…),
    ffmpeg CLI pipe as the fallback for formats Qt cannot read (HEIC…).

Arch packaging: depends python-pyqt6 qt6-multimedia qt6-multimedia-ffmpeg
qt6-imageformats; optdepends qt6-pdf (PDF search/selection, faster rendering),
poppler (PDF without QtPdf), ffmpeg (video posters/thumbnails, odd images).
Send this file for: "player / PDF support not detected", start-up speed of media features.
"""
from __future__ import annotations

import shutil
from importlib.util import find_spec


# QtMultimedia / QtPdf are heavy to import and to instantiate. They are only
# detected here (cheap) and loaded the first time a video / PDF is previewed.
HAVE_MM = (find_spec("PyQt6.QtMultimedia") is not None
           and find_spec("PyQt6.QtMultimediaWidgets") is not None)
HAVE_PDF = (find_spec("PyQt6.QtPdf") is not None
            and find_spec("PyQt6.QtPdfWidgets") is not None)
QAudioOutput = QMediaPlayer = QVideoWidget = None
QPdfDocument = QPdfSearchModel = None

# External CLI engines (optdepends).  shutil.which is a PATH scan; do it once.
HAVE_FFMPEG = shutil.which("ffmpeg") is not None
HAVE_POPPLER = all(shutil.which(t) is not None for t in ("pdftoppm", "pdfinfo"))
HAVE_PDFTOTEXT = shutil.which("pdftotext") is not None


def _load_mm() -> bool:
    global HAVE_MM, QAudioOutput, QMediaPlayer, QVideoWidget
    if not HAVE_MM:
        return False
    if QMediaPlayer is None:
        try:
            from PyQt6.QtMultimedia import QAudioOutput as _A, QMediaPlayer as _M
            from PyQt6.QtMultimediaWidgets import QVideoWidget as _V
            QAudioOutput, QMediaPlayer, QVideoWidget = _A, _M, _V
        except Exception:  # pragma: no cover - broken install: degrade, never crash
            HAVE_MM = False
            return False
    return True


def _load_pdf() -> bool:
    """Import QtPdf (PDFium) on first use.  False = use the poppler fallback."""
    global HAVE_PDF, QPdfDocument, QPdfSearchModel
    if not HAVE_PDF:
        return False
    if QPdfDocument is None:
        try:
            from PyQt6.QtPdf import QPdfDocument as _D, QPdfSearchModel as _S
            QPdfDocument, QPdfSearchModel = _D, _S
        except Exception:  # pragma: no cover
            HAVE_PDF = False
            return False
    return True


def pdf_engine() -> str:
    """'qtpdf' | 'poppler' | '' — which PDF backend will actually be used."""
    if _load_pdf():
        return "qtpdf"
    return "poppler" if HAVE_POPPLER else ""


def media_backend() -> str:
    """Human-readable name of the QtMultimedia backend (for diagnostics)."""
    if not _load_mm():
        return ""
    return "QtMultimedia (FFmpeg backend)"


# ── 4.6.0: probe, resume positions, decode-mode honesty ─────────────────────
import hashlib
import json
import os
import subprocess
import time
from collections import OrderedDict

_probe_cache: "OrderedDict[tuple, dict]" = OrderedDict()
_PROBE_CAP = 32


def hw_decode_mode() -> str:
    """What actually decodes video, for the info line / Settings.
    config.py empties QT_FFMPEG_DECODING_HW_DEVICE_TYPES by default
    (VAAPI crashed on older Intel); a user export opts back in."""
    v = os.environ.get("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", "")
    return f"hardware decode ({v})" if v.strip() else "software decode"


def probe_media(path: str, timeout: float = 4.0) -> dict:
    """ffprobe facts Qt metadata does not carry: HDR transfer, rotation,
    channels, stream codecs/languages.  {} when ffprobe is absent or the
    file is unreadable.  Bounded LRU keyed by path+size+mtime; call from
    a worker thread (it shells out)."""
    try:
        st = os.stat(path)
        key = (path, st.st_size, st.st_mtime_ns)
    except OSError:
        return {}
    hit = _probe_cache.get(key)
    if hit is not None:
        _probe_cache.move_to_end(key)
        return hit
    out: dict = {}
    if shutil.which("ffprobe"):
        try:
            r = subprocess.run(
                ["ffprobe", "-v", "error", "-print_format", "json",
                 "-show_streams", "-show_format", "-show_chapters", path],
                capture_output=True, timeout=timeout)
            data = json.loads(r.stdout or b"{}")
        except Exception:  # noqa: BLE001 - probe is enrichment, never fatal
            data = {}
        streams = data.get("streams") or []
        vid = next((s for s in streams if s.get("codec_type") == "video"), {})
        aud = [s for s in streams if s.get("codec_type") == "audio"]
        subs = [s for s in streams if s.get("codec_type") == "subtitle"]
        transfer = str(vid.get("color_transfer") or "")
        rotation = 0
        for side in vid.get("side_data_list") or []:
            if "rotation" in side:
                try:
                    rotation = int(side["rotation"])
                except (TypeError, ValueError):
                    pass
        if not rotation:
            try:
                rotation = int((vid.get("tags") or {}).get("rotate") or 0)
            except (TypeError, ValueError):
                rotation = 0
        fps = 0.0
        for k in ("avg_frame_rate", "r_frame_rate"):
            v = str(vid.get(k) or "")
            if "/" in v:
                num, _, den = v.partition("/")
                try:
                    if float(den):
                        fps = float(num) / float(den)
                        break
                except ValueError:
                    pass
        out = {
            "video_codec": vid.get("codec_name") or "",
            "width": int(vid.get("width") or 0), "height": int(vid.get("height") or 0),
            "fps": fps, "pix_fmt": vid.get("pix_fmt") or "",
            "hdr": transfer in ("smpte2084", "arib-std-b67") or "10" in str(vid.get("pix_fmt") or "") and transfer not in ("", "bt709"),
            "transfer": transfer, "rotation": rotation,
            "audio": [{"codec": s.get("codec_name") or "",
                       "channels": int(s.get("channels") or 0),
                       "lang": (s.get("tags") or {}).get("language") or "",
                       "title": (s.get("tags") or {}).get("title") or ""} for s in aud],
            "subs": [{"codec": s.get("codec_name") or "",
                      "lang": (s.get("tags") or {}).get("language") or "",
                      "title": (s.get("tags") or {}).get("title") or ""} for s in subs],
            "chapters": len(data.get("chapters") or []),
            "duration": float((data.get("format") or {}).get("duration") or 0),
        }
    _probe_cache[key] = out
    while len(_probe_cache) > _PROBE_CAP:
        _probe_cache.popitem(last=False)
    return out


class ResumeStore:
    """Per-file resume positions in QSettings, capped and pruned.

    Key = sha1(path|size|mtime) so a replaced file does not resume into
    the wrong place.  At most CAP entries; oldest pruned on write.
    Values are 'pos_ms,dur_ms,unix_ts'.  All access is cheap and
    synchronous (QSettings is a small ini file here)."""

    CAP = 200

    def __init__(self, settings):
        self.s = settings

    @staticmethod
    def _key(path: str) -> str | None:
        try:
            st = os.stat(path)
        except OSError:
            return None
        h = hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()
        return f"resume/{h}"

    def get(self, path: str) -> tuple[int, int] | None:
        k = self._key(path)
        if not k:
            return None
        try:
            pos, dur, _ts = (int(x) for x in str(self.s.value(k, "")).split(","))
        except (ValueError, AttributeError):
            return None
        return (pos, dur) if pos > 0 and dur > 0 else None

    def put(self, path: str, pos: int, dur: int):
        k = self._key(path)
        if not k or dur <= 0:
            return
        if pos < 10000 or pos > dur - 15000:      # near start/end: nothing to resume
            self.s.remove(k)
            return
        self.s.setValue(k, f"{int(pos)},{int(dur)},{int(time.time())}")
        self._prune()

    def clear(self, path: str):
        k = self._key(path)
        if k:
            self.s.remove(k)

    def _prune(self):
        self.s.beginGroup("resume")
        keys = self.s.childKeys()
        if len(keys) > self.CAP:
            def ts(k):
                try:
                    return int(str(self.s.value(k, "0,0,0")).split(",")[2])
                except (ValueError, IndexError):
                    return 0
            for k in sorted(keys, key=ts)[: len(keys) - self.CAP]:
                self.s.remove(k)
        self.s.endGroup()
