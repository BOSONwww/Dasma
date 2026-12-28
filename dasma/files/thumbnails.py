"""Thumbnails for images, videos and PDFs.

Contains: ThumbJob (background worker), freedesktop_thumb() (reads ~/.cache/thumbnails), ThumbSignals.
Engine: scaled QImageReader decode for pictures (never full-res), ffmpeg pipe for video frames / audio
cover art, pdftoppm pipe for PDFs — no temp files except ffmpegthumbnailer's own output.  Three cache
layers, all size-capped: in-memory LRU (this module), on-disk cache (~/.cache/dasma/thumbs, pruned
to 300 MB), and the freedesktop thumbnail cache written by Dolphin & co. (validated against the file's
mtime, so a changed file never shows a stale thumbnail).  Jobs are cancellable and stale queued jobs
(folder changed / fast scroll) drop out before doing any work; running subprocesses are killed when
their job is cancelled.  Visible items win: submit() gives the newest request the highest priority.
Send this file for: thumbnail generation, quality, speed.
"""
from __future__ import annotations

import gc
import os
import struct
import shutil
import subprocess
import tempfile
import threading
import time
try:                                   # Python's own MD5: importing hashlib would load OpenSSL's libcrypto (~3 MB resident)
    from _md5 import md5
except ImportError:                    # not CPython
    from hashlib import md5
from pathlib import Path
from urllib.parse import quote

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, Qt, pyqtSignal
from PyQt6.QtGui import QImage, QImageReader, QPixmap


class ThumbPolicy:
    """Settings ▸ Files ▸ Thumbnails (shared by the folder view and the search results)."""
    enabled = True
    max_image_mb = 80
    folders = False              # Settings ▸ Files ▸ "Folder previews": a folder shows a picture from inside it
    fast_scroll = False          # True while the view is flying (faster than anyone reads): no thumbnail work at all
    moving = False               # True while the view moves at any speed: finished thumbnails are shown one at a time
    scroll_epoch = 0             # raised when the view starts to fly: jobs still queued from before it are skipped
    mem_px = 256                 # longest side of a thumbnail KEPT IN MEMORY: what the current tile size needs, not more


def set_mem_px(box: int, dpr: float) -> bool:
    """The tiles are `box` logical pixels wide: keep thumbnails just big enough for that (the disk cache keeps the full
    256 px, so a larger zoom / HiDPI screen later re-reads them from there).  Returns True when thumbnails must be re-made larger."""
    need = box * max(1.0, dpr)
    bucket = next((b for b in (64, 96, 128, 160, 192) if b >= need), 256)
    grew = bucket > ThumbPolicy.mem_px
    ThumbPolicy.mem_px = bucket
    return grew


def set_thumb_policy(enabled: bool, max_image_mb: int, folders: bool = False) -> bool:
    """Returns True when something changed (the views then drop their cached thumbnails)."""
    changed = ((ThumbPolicy.enabled, ThumbPolicy.max_image_mb, ThumbPolicy.folders)
               != (bool(enabled), int(max_image_mb), bool(folders)))
    ThumbPolicy.enabled, ThumbPolicy.max_image_mb = bool(enabled), int(max_image_mb)
    ThumbPolicy.folders = bool(folders)
    return changed


class ThumbSignals(QObject):
    done = pyqtSignal(str, QImage)
    skipped = pyqtSignal(str)          # a queued job was dropped because scrolling began: ask for it again later


_tools: dict = {}


def _which(name: str) -> str | None:
    """shutil.which, remembered: it stats every PATH entry, per thumbnail."""
    if name not in _tools:
        _tools[name] = shutil.which(name)
    return _tools[name]


# ── shared worker pools + persistent cache ───────────────────────────────────
_pools: dict[bool, QThreadPool] = {}


def submit(job: "ThumbJob") -> None:
    """Queue a job.  Pictures run on several threads; video / audio / PDF (external programs) get their own
    pool, so a slow movie never blocks the pictures.  The newest request runs first (it is what is on
    screen now — requests only come from visible tiles' paint); requests made within the same 50 ms keep
    their order.  Slow pool is 3-4 wide (4.8.0, was 2): each ffmpeg is single-threaded now, so parallel
    subprocesses are where the throughput is."""
    slow = job.kind not in ("image", "folder")
    pool = _pools.get(slow)
    if pool is None:
        pool = _pools[slow] = QThreadPool()
        # pictures: leave one core to the window thread, so decoding never competes with scrolling
        pool.setMaxThreadCount(max(2, min(4, (os.cpu_count() or 4) - 1)) if slow
                               else max(1, min(4, (os.cpu_count() or 4) - 1)))
        # Let idle worker threads expire so a burst of thumbnails does not keep CPU threads around
        # for the rest of the session (a new job starts a fresh thread when needed).
        pool.setExpiryTimeout(15000)
    pool.start(job, int(time.monotonic() * 20) & 0x3FFFFFFF)


_scrolling = False


def scroll_begin() -> None:
    """The view started to move (any speed).  Python's garbage collector waits: a full pass takes ~12 ms with 50 000
    files listed, almost a whole frame."""
    global _scrolling
    if _scrolling:
        return
    _scrolling = True
    ThumbPolicy.moving = True
    gc.disable()


def set_fast(on: bool) -> None:
    """The view flies (fast) or slowed down again.  Flying: no new thumbnail jobs, and jobs still queued from before
    are skipped when their turn comes.  Slow movement still loads thumbnails."""
    if on == ThumbPolicy.fast_scroll:
        return
    ThumbPolicy.fast_scroll = on
    if on:
        ThumbPolicy.scroll_epoch += 1


def scroll_end() -> None:
    """The view has been still for a moment."""
    global _scrolling
    set_fast(False)
    if not _scrolling:
        return
    _scrolling = False
    ThumbPolicy.moving = False
    gc.enable()


def _cache_root() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "dasma" / "thumbs"


_CACHE_MAX_MB = 300
_pruned = False
_prune_lock = threading.Lock()


def _prune_cache() -> None:
    """Once per run: keep the cache below _CACHE_MAX_MB by deleting the least recently used files."""
    global _pruned
    with _prune_lock:
        if _pruned:
            return
        _pruned = True
    try:
        files = []
        total = 0
        for d in _cache_root().glob("*"):
            for f in d.glob("*.t"):
                st = f.stat()
                files.append((st.st_mtime, st.st_size, f))
                total += st.st_size
        if total <= _CACHE_MAX_MB * 1024 * 1024:
            return
        files.sort()
        for _, size, f in files:
            f.unlink(missing_ok=True)
            total -= size
            if total <= _CACHE_MAX_MB * 0.75 * 1024 * 1024:
                break
    except OSError:
        pass


def _cache_file(path: str, st: os.stat_result, size: int) -> Path:
    key = md5(f"v2\0{path}\0{st.st_mtime_ns}\0{st.st_size}\0{size}".encode("utf-8", "surrogateescape")).hexdigest()
    return _cache_root() / key[:2] / (key + ".t")


# In-memory LRU in front of the disk cache: revisiting a folder (or the preview
# panel asking for the same poster) must not re-read/re-decode anything.
from collections import OrderedDict as _OD
_mem: "_OD[tuple, QImage]" = _OD()
_mem_bytes = 0
_MEM_CAP = 24 * 1024 * 1024   # 4.4.0: was 48 MB; the view keeps another 12 MB of thumb icons, disk cache covers revisits
_mem_lock = threading.Lock()
_failed: dict = {}          # key -> monotonic time; failures are not retried for a minute (no ffmpeg storms)
_FAILED_TTL = 60.0


def _mem_key(path: str, kind: str, st: os.stat_result, size: int = 256):
    return (path, kind, st.st_mtime_ns, st.st_size, size)


def _mem_get(key) -> QImage | None:
    with _mem_lock:
        img = _mem.get(key)
        if img is not None:
            _mem.move_to_end(key)
        return img


def _mem_put(key, img: QImage) -> None:
    global _mem_bytes
    if img.isNull():
        with _mem_lock:
            _failed[key] = time.monotonic()
            if len(_failed) > 2000:
                _failed.clear()
        return
    nb = img.sizeInBytes()
    with _mem_lock:
        old = _mem.pop(key, None)
        if old is not None:
            _mem_bytes -= old.sizeInBytes()
        _mem[key] = img
        _mem_bytes += nb
        while _mem_bytes > _MEM_CAP and len(_mem) > 1:
            _, evicted = _mem.popitem(last=False)
            _mem_bytes -= evicted.sizeInBytes()


def _recently_failed(key) -> bool:
    t = _failed.get(key)
    return t is not None and time.monotonic() - t < _FAILED_TTL


def run_pipe(cmd: list, timeout: float, stale=None) -> bytes:
    """Run a decoder subprocess, return stdout.  Kills it on timeout or when
    stale() turns true (job cancelled / folder changed) — a queued-then-abandoned
    ffmpeg must not keep burning CPU behind the user's back."""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return b""
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                out, _ = proc.communicate(timeout=0.25)
                return out or b""
            except subprocess.TimeoutExpired:
                if time.monotonic() > deadline or (stale is not None and stale()):
                    proc.kill()
                    proc.communicate()
                    return b""
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except OSError:
            pass
        return b""


class ThumbJob(QRunnable):
    SIZE = 256          # disk-cache size: crisp on HiDPI tiles, still tiny on disk

    def __init__(self, path: str, kind: str, signals: ThumbSignals, alive=None, size: int = 0):
        super().__init__()
        self.path, self.kind, self.signals, self.alive = path, kind, signals, alive
        if size:
            self.SIZE = size          # poster/cover requests want more than a tile thumbnail
        self.epoch = ThumbPolicy.scroll_epoch
        self._cancelled = threading.Event()

    def cancel(self):
        """Drop this job: queued it never runs, running its subprocess is killed."""
        self._cancelled.set()

    def _stale(self) -> bool:
        return (self._cancelled.is_set()
                or self.epoch != ThumbPolicy.scroll_epoch
                or (self.alive is not None and not self.alive()))

    def _emit(self, img: QImage):
        """Hand the result over; when its window was closed meanwhile the signal object is gone — drop the result."""
        px = max(ThumbPolicy.mem_px, self.SIZE) if self.SIZE > 256 else ThumbPolicy.mem_px
        if not img.isNull() and max(img.width(), img.height()) > px:      # smaller picture = less memory (4x at 96 px)
            img = img.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        try:
            if self._cancelled.is_set():
                self.signals.skipped.emit(self.path)
            else:
                self.signals.done.emit(self.path, img)
        except RuntimeError:
            pass

    def run(self):
        if self._cancelled.is_set():
            try:
                self.signals.skipped.emit(self.path)
            except RuntimeError:
                pass
            return
        if self.alive is not None and not self.alive():
            return  # the folder changed while this job was queued — skip the work
        if self.epoch != ThumbPolicy.scroll_epoch:      # the view started scrolling while this waited in the queue
            try:
                self.signals.skipped.emit(self.path)
            except RuntimeError:
                pass
            return
        img = QImage()
        cache = None
        if self.kind == "folder":
            self._emit(self._folder_preview())
            return
        key = None
        try:
            st = os.stat(self.path)
            key = _mem_key(self.path, self.kind, st, self.SIZE)
            hit = _mem_get(key)
            if hit is not None:
                self._emit(hit)
                return
            if _recently_failed(key):
                self._emit(QImage())
                return
            # tiny pictures decode faster than a cache read; everything else is cached on disk, validated by
            # modification time + size, so a revisit (or the next session) needs no decoding / ffmpeg at all
            if self.kind != "image" or st.st_size > 120 * 1024:
                cache = _cache_file(self.path, st, self.SIZE)
                cached = QImage(str(cache)) if cache.exists() else QImage()
                if not cached.isNull():
                    try:
                        os.utime(cache)                  # "recently used" for the pruning above
                    except OSError:
                        pass
                    self._emit(cached)
                    return
                if self.kind != "video" and (self.kind != "image" or st.st_size > 600 * 1024):  # desktop thumbs; video: own (no filmstrip)
                    fd = freedesktop_image(self.path)                   # read here, not in the GUI thread
                    if not fd.isNull():
                        self._emit(fd)
                        return
        except OSError:
            cache = None
        try:
            if self.kind == "image":
                r = QImageReader(self.path)
                r.setAutoTransform(True)
                sz = r.size()
                if sz.isValid():
                    r.setScaledSize(sz.scaled(self.SIZE, self.SIZE, Qt.AspectRatioMode.KeepAspectRatio))
                img = r.read()
            elif self.kind == "video":
                img = self._video_thumb()
            elif self.kind == "audio":
                img = self._audio_thumb()
            elif self.kind == "pdf" and _which("pdftoppm"):
                out = run_pipe(["pdftoppm", "-singlefile",  # PPM pipe: PNG compression dominates render time
                            "-f", "1", "-l", "1",
                                "-scale-to", str(self.SIZE), self.path], 15, stale=self._stale)
                img = QImage.fromData(out) if out else QImage()
        except Exception:
            pass
        if cache is not None and not img.isNull():
            self._save_cache(cache, img)
        if key is not None and not self._stale():
            _mem_put(key, img)
        self._emit(img)

    def _folder_preview(self) -> QImage:
        """First picture found directly inside the folder (by name), scaled down; null when there is none."""
        exts = {bytes(f).decode().lower() for f in QImageReader.supportedImageFormats()} - {"pdf", "svgz"}
        best = None
        try:
            with os.scandir(self.path) as it:
                for n, e in enumerate(it):
                    if n > 400:
                        break
                    if "." not in e.name or e.name.startswith(".") or e.name.rsplit(".", 1)[1].lower() not in exts:
                        continue
                    try:
                        if not e.is_file() or e.stat().st_size > ThumbPolicy.max_image_mb * 1024 * 1024:
                            continue
                    except OSError:
                        continue
                    if best is None or e.name.lower() < best.name.lower():
                        best = e
        except OSError:
            return QImage()
        if best is None:
            return QImage()
        r = QImageReader(best.path)
        r.setAutoTransform(True)
        sz = r.size()
        if sz.isValid():
            r.setScaledSize(sz.scaled(self.SIZE, self.SIZE, Qt.AspectRatioMode.KeepAspectRatio))
        return r.read()

    @staticmethod
    def _save_cache(cache: Path, img: QImage):
        try:
            _prune_cache()
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_name(f"{cache.name}.{os.getpid()}.{threading.get_ident()}")
            fmt, quality = ("PNG", 20) if img.hasAlphaChannel() else ("JPEG", 88)
            if img.save(str(tmp), fmt, quality):
                os.replace(tmp, cache)
            else:
                tmp.unlink(missing_ok=True)
        except OSError:
            pass

    def _ffmpeg_png(self, args: list, timeout: int) -> QImage:
        """One picture out of ffmpeg, scaled to fit the thumbnail size (PNG through a pipe —
        measured faster than ppm/bmp pipes at 256 px, and it keeps alpha for cover art).
        Single-threaded: the pool runs several of these at once, and decoder threads
        only add synchronisation for one frame."""
        out = run_pipe(["ffmpeg", "-nostdin", "-v", "error", "-threads", "1"] + args + [
            "-frames:v", "1", "-an", "-sn",
            "-vf", f"scale={self.SIZE}:{self.SIZE}:force_original_aspect_ratio=decrease",
            "-f", "image2pipe", "-vcodec", "png", "-"], timeout, stale=self._stale)
        return QImage.fromData(out) if out else QImage()

    def _video_thumb(self) -> QImage:
        img = QImage()
        if _which("ffmpegthumbnailer"):
            try:
                with tempfile.TemporaryDirectory() as td:
                    out = os.path.join(td, "t.png")
                    run_pipe(["ffmpegthumbnailer", "-i", self.path, "-o", out, "-s", str(self.SIZE)],  # no -f flag: no filmstrip dots
                             25, stale=self._stale)
                    img = QImage(out)
            except Exception:
                img = QImage()
        if img.isNull() and _which("ffmpeg"):          # 10-bit HEVC, odd containers … plain ffmpeg copes
            # no ffprobe round-trip: input-seek straight to ~3 s.  Accurate seek
            # measured faster than -noaccurate_seek (which lands mid-GOP and
            # decodes/conceals its way out); a clip shorter than that falls
            # back to its first frame
            for t in (3.0, 0.0):
                try:
                    img = self._ffmpeg_png(["-ss", f"{t:.1f}", "-i", self.path], 45)
                except Exception:
                    img = QImage()
                if not img.isNull():
                    break
        return img

    def _audio_thumb(self) -> QImage:
        img = QImage()
        if _which("ffmpeg"):                           # the cover embedded in the tags
            try:
                img = self._ffmpeg_png(["-i", self.path, "-an"], 15)
            except Exception:
                img = QImage()
        if img.isNull():                                     # cover.jpg / folder.jpg … next to the song
            try:
                d = os.path.dirname(self.path)
                names = {n.lower(): n for n in os.listdir(d)}
                for base in ("cover", "folder", "front", "album", "albumart", "artwork"):
                    for ext in (".jpg", ".jpeg", ".png", ".webp"):
                        real = names.get(base + ext)
                        if real:
                            r = QImageReader(os.path.join(d, real))
                            r.setAutoTransform(True)
                            sz = r.size()
                            if sz.isValid():
                                r.setScaledSize(sz.scaled(self.SIZE, self.SIZE, Qt.AspectRatioMode.KeepAspectRatio))
                            img = r.read()
                            if not img.isNull():
                                return img
            except Exception:
                pass
        return img


def _png_text(data: bytes) -> dict:
    """tEXt chunks of a PNG (freedesktop thumbnails carry Thumb::URI / Thumb::MTime)."""
    out = {}
    try:
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            return out
        i = 8
        while i + 8 <= len(data):
            (length,) = struct.unpack(">I", data[i:i + 4])
            ctype = data[i + 4:i + 8]
            if ctype == b"tEXt":
                chunk = data[i + 8:i + 8 + length]
                k, _, v = chunk.partition(b"\0")
                out[k.decode("latin-1")] = v.decode("latin-1")
            if ctype == b"IDAT":
                break
            i += 12 + length
    except Exception:  # noqa: BLE001
        pass
    return out


def freedesktop_image(path: str) -> QImage:
    """Same lookup as freedesktop_thumb() but as a QImage (safe to use in a worker thread).
    Validated: the thumbnail's Thumb::MTime must match the file, else it is stale
    (the picture was edited since Dolphin thumbnailed it) and is ignored."""
    name = md5(("file://" + quote(path)).encode()).hexdigest() + ".png"
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "thumbnails"
    try:
        mtime = int(os.stat(path).st_mtime)
    except OSError:
        return QImage()
    for sub in ("x-large", "large", "normal"):
        f = base / sub / name
        try:
            if not f.exists():
                continue
            with open(f, "rb") as fh:
                meta = _png_text(fh.read(65536))
            stamp = meta.get("Thumb::MTime", "")
            if stamp and abs(int(float(stamp)) - mtime) > 1:
                continue                      # stale: the file changed after thumbnailing
            img = QImage(str(f))
            if not img.isNull():
                return img
        except (OSError, ValueError):
            continue
    return QImage()


def freedesktop_thumb(path: str) -> QPixmap | None:
    uri = "file://" + quote(path)
    name = md5(uri.encode()).hexdigest() + ".png"
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "thumbnails"
    for sub in ("large", "normal"):
        f = base / sub / name
        if f.exists():
            pm = QPixmap(str(f))
            if not pm.isNull():
                return pm
    return None


def compose_folder(base: QPixmap, preview: QImage) -> QPixmap:
    """The folder icon with a small framed picture sitting on its front (like Dolphin's folder previews)."""
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
    out = QPixmap(base)
    if out.isNull() or preview.isNull():
        return out
    w, h = out.width(), out.height()
    box = QRectF(w * 0.22, h * 0.36, w * 0.56, h * 0.44)
    pv = QPixmap.fromImage(preview).scaled(box.size().toSize(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                           Qt.TransformationMode.SmoothTransformation)
    p = QPainter(out)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    r = max(2.0, w * 0.03)
    p.setPen(Qt.PenStyle.NoPen)
    from dasma.style.theme import theme as _theme
    _sh = QColor(_theme.q.get("shadow", _theme.q["frame"])); _sh.setAlpha(70)
    p.setBrush(_sh)
    p.drawRoundedRect(box.translated(0, h * 0.015), r, r)           # soft shadow
    path = QPainterPath()
    path.addRoundedRect(box, r, r)
    p.setClipPath(path)
    p.drawPixmap(int(box.x() + (box.width() - pv.width()) / 2), int(box.y() + (box.height() - pv.height()) / 2), pv)
    p.setClipping(False)
    _edge = QColor(_theme.q["fg"]); _edge.setAlpha(200)
    p.setPen(QPen(_edge, max(1.0, w * 0.012)))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(box, r, r)
    p.end()
    return out
