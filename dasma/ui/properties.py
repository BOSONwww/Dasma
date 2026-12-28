"""The Properties windows — one Material card language for every variant.

Contains:
  PropertiesDialog(parent, paths, actions=None) — file / folder / several
    items / symlink / Trash item / the Trash itself.  Pages: General
    (rename, type, path, async size + contents + on-disk, owner, dates,
    the volume it lives on with a usage bar), Details (image / media /
    PDF / text / archive facts, only when they exist), Permissions
    (rwx toggle pills + presets + octal, apply to this item or inside it)
    and Checksum (MD5 / SHA-1 / SHA-256 on demand, cancellable, verify).
  DrivePropertiesDialog(parent, spec, label="", actions=None, facts=None)
    — a drive / device: label, capacity, used / free / available with a
    usage bar, file system, device node, model, connection, UUID, mount
    point; Open / Mount / Unmount / Eject when the caller wires them.
    `spec` is a mount path, "unmounted:/dev/sdb1" or "gvfsvol:mtp://…".
  ArchivePropertiesDialog(parent, archive, inner="", actions=None) — an
    archive or one entry inside it: format, items, stored vs uncompressed
    sizes, ratio, encryption, entry facts.  Read-only.

All three are frameless rounded cards in the exact language of
widgets/prompt.py (icon tile + Fredoka title, tonal cards on the popup
surface, pill buttons, system colours in standard Material roles).
Everything slow (counting a tree, ffprobe, hashing, chmod -R, lsblk /
findmnt probing, listing an archive) runs in bounded worker threads and
can be cancelled; the window itself never blocks and never scans a whole
drive — a mount root is a drive, not a folder to count.

`actions` lets the main window wire real operations (restore from Trash,
empty Trash, mount / unmount, extract) without this module importing it.
Send this file for: anything in any Properties window.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import unquote

from PyQt6.QtCore import QFileInfo, QObject, QPoint, QRectF, QRunnable, QSize, QStorageInfo, QThreadPool, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QGuiApplication, QIcon, QImageReader, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import (
    QButtonGroup, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QSizeGrip, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from dasma.core.formatting import human_size
from dasma.files.fileicons import system_icon
from dasma.files.filetypes import mime_db
from dasma.style.icons import mat, mat_icon
from dasma.style.theme import R, body_font, code_font, display_font, mix, solid
from dasma.widgets.prompt import centre_on_parent, pill_button

DATE_FMT = "%a %d %b %Y, %H:%M"
PAD = 20


# ═══════════════════════════ small pure helpers ════════════════════════════
def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def _fmt_bytes(n: int) -> str:
    return human_size(n) + (f"  ({n:,} bytes)" if n >= 1024 else "")


def _date_str(ts: float) -> str:
    if not ts:
        return ""
    lt = time.localtime(ts)
    base = time.strftime(DATE_FMT, lt)
    delta = time.time() - ts
    if delta < 0:
        rel = "in the future"
    elif delta < 90:
        rel = "just now"
    elif delta < 5400:
        rel = f"{max(1, round(delta / 60))} min ago"
    elif delta < 129600:
        rel = f"{max(1, round(delta / 3600))} h ago"
    elif delta < 86400 * 60:
        rel = f"{max(1, round(delta / 86400))} days ago"
    else:
        rel = ""
    return f"{base}  ·  {rel}" if rel else base


def is_mount_root(path: str) -> bool:
    """True when `path` itself is a mount point (a drive root), so Properties
    must show the drive, not count every file on it."""
    try:
        return bool(path) and not os.path.islink(path) and os.path.ismount(path)
    except OSError:
        return False


def is_trash_root(path: str) -> bool:
    p = Path(path)
    if p.name != "files":
        return False
    parent = p.parent
    if not (parent / "info").is_dir():
        return False
    return parent.name == "Trash" or parent.name.startswith(".Trash-") or parent.parent.name == ".Trash"


def trash_info_for(path: str) -> dict | None:
    """{'original': …, 'deleted': epoch} for an item inside a Trash, else None."""
    p = Path(path)
    if p.parent.name != "files":
        return None
    info = p.parent.parent / "info" / f"{p.name}.trashinfo"
    if not info.is_file():
        return None
    original, deleted = "", 0.0
    try:
        for line in info.read_text(errors="replace").splitlines():
            if line.startswith("Path="):
                original = unquote(line[5:].strip())
            elif line.startswith("DeletionDate="):
                try:
                    deleted = time.mktime(time.strptime(line[13:].strip(), "%Y-%m-%dT%H:%M:%S"))
                except ValueError:
                    deleted = 0.0
    except OSError:
        return None
    if original and not os.path.isabs(original):            # topdir trash: relative to the mount point
        t = info.parent.parent
        top = t.parent if t.name.startswith(".Trash-") else t.parent.parent
        original = os.path.join(str(top), original)
    return {"original": original, "deleted": deleted}


def usage_numbers(total: int, free: int, available: int) -> dict:
    """Used / free / available done right: `used` is total − free (blocks the
    file system itself holds), `available` is what an unprivileged user can
    still write; the difference is the root reserve.  The old device box
    called total − available "used", inflating it by the reserve."""
    total = max(0, int(total))
    free = min(max(0, int(free)), total) if total else max(0, int(free))
    available = min(max(0, int(available)), free) if total else max(0, int(available))
    used = total - free
    return {"total": total, "free": free, "available": available, "used": used,
            "reserved": max(0, free - available),
            "pct": (used * 100.0 / total) if total else 0.0}


def _clean_source(src: str) -> str:
    """findmnt SOURCE for btrfs etc. is "/dev/sda2[/@home]" — the device is
    the part before the bracket."""
    return (src or "").split("[", 1)[0].strip()


def parse_lsblk(text: str, dev: str) -> dict:
    """The lsblk -J row for `dev` (searching children), normalised.  JSON, not
    the old raw text columns, so labels / models with spaces (or empty
    fields) can never shift every later value into the wrong row."""
    try:
        rows = json.loads(text or "{}").get("blockdevices", [])
    except ValueError:
        return {}

    def walk(items):
        for it in items or []:
            if it.get("path") == dev or f"/dev/{it.get('name', '')}" == dev:
                return it
            hit = walk(it.get("children"))
            if hit:
                return hit
        return None

    row = walk(rows)
    if not row:
        return {}
    out = {}
    for src, dst in (("label", "label"), ("model", "model"), ("vendor", "vendor"),
                     ("fstype", "fstype"), ("tran", "tran"), ("serial", "serial"),
                     ("uuid", "uuid"), ("type", "devtype")):
        v = row.get(src)
        if v not in (None, ""):
            out[dst] = str(v).strip()
    if isinstance(row.get("size"), (int, float)):
        out["partition_size"] = int(row["size"])
    mnt = row.get("mountpoint") or (row.get("mountpoints") or [None])[0]
    if mnt:
        out["mountpoint"] = mnt
    out["removable"] = bool(row.get("rm") or row.get("hotplug"))
    if row.get("rota") is not None:
        out["rotational"] = bool(row["rota"])
    return out


def _run_json(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def probe_drive(spec: str) -> dict:
    """All facts about a drive / device.  Blocking (lsblk + findmnt child
    processes) — always call from a worker thread."""
    facts: dict = {"spec": spec}
    if spec.startswith("gvfsvol:"):
        facts.update(state="phone", uri=spec[len("gvfsvol:"):])
        return facts
    if spec.startswith("unmounted:") or spec.startswith("/dev/"):
        dev = spec[len("unmounted:"):] if spec.startswith("unmounted:") else spec
        facts.update(state="unmounted", device=dev)
        if shutil.which("lsblk"):
            facts.update(parse_lsblk(_run_json(
                ["lsblk", "-Jb", "-o",
                 "NAME,PATH,LABEL,MODEL,VENDOR,FSTYPE,SIZE,TRAN,SERIAL,UUID,MOUNTPOINT,TYPE,RM,HOTPLUG,ROTA",
                 dev]), dev))
        if facts.get("mountpoint"):                          # mounted in the meantime
            facts["state"] = "mounted"
            spec = facts["mountpoint"]
        else:
            return facts
    # mounted at `spec`
    facts.update(state="mounted", mountpoint=spec)
    try:
        v = os.statvfs(spec)
        facts.update(usage_numbers(v.f_blocks * v.f_frsize, v.f_bfree * v.f_frsize,
                                   v.f_bavail * v.f_frsize))
    except OSError:
        pass
    dev = ""
    if shutil.which("findmnt"):
        out = _run_json(["findmnt", "-J", "-o", "SOURCE,TARGET,FSTYPE,OPTIONS,LABEL,UUID",
                         "--target", spec])
        try:
            fs = (json.loads(out or "{}").get("filesystems") or [{}])[0]
        except ValueError:
            fs = {}
        dev = _clean_source(fs.get("source", ""))
        if dev:
            facts["device"] = dev
        for src, dst in (("fstype", "fstype"), ("options", "options"),
                         ("label", "label"), ("uuid", "uuid")):
            if fs.get(src):
                facts.setdefault(dst, str(fs[src]).strip())
        if fs.get("target"):
            facts["mountpoint"] = fs["target"]
    if dev.startswith("/dev/") and shutil.which("lsblk"):
        for k, val in parse_lsblk(_run_json(
                ["lsblk", "-Jb", "-o",
                 "NAME,PATH,LABEL,MODEL,VENDOR,FSTYPE,SIZE,TRAN,SERIAL,UUID,MOUNTPOINT,TYPE,RM,HOTPLUG,ROTA",
                 dev]), dev).items():
            facts.setdefault(k, val) if k != "mountpoint" else None
    return facts


def _short_options(options: str) -> str:
    keep = [o for o in options.split(",")
            if o in ("ro", "rw", "noexec", "nosuid", "nodev", "sync", "relatime",
                     "noatime", "discard", "compress", "subvol") or o.startswith("subvol=")]
    return ", ".join(keep[:6]) if keep else options.split(",")[0]


def _owner_names(st) -> tuple[str, str]:
    try:
        import pwd
        owner = pwd.getpwuid(st.st_uid).pw_name
    except (ImportError, KeyError, OverflowError):
        owner = ""
    try:
        import grp
        group = grp.getgrgid(st.st_gid).gr_name
    except (ImportError, KeyError, OverflowError):
        group = ""
    return (f"{owner}  ({st.st_uid})" if owner else str(st.st_uid),
            f"{group}  ({st.st_gid})" if group else str(st.st_gid))


# ═══════════════════════════ background jobs ═══════════════════════════════
_POOL: QThreadPool | None = None
_LIVE: set = set()            # signal objects of running jobs (a closed window must not free them)


def _pool() -> QThreadPool:
    global _POOL
    if _POOL is None:
        _POOL = QThreadPool()
        _POOL.setMaxThreadCount(3)
    return _POOL


class _Sig(QObject):
    progress = pyqtSignal(object)
    done = pyqtSignal(object)


class _Scan(QRunnable):
    """Counts files, folders and bytes (apparent + on disk) without following
    symlinks.  Bounded memory: only a stack of directory paths is kept, and
    the hard-link de-dup set is capped.  Cancellable; partial totals are
    reported as such instead of pretending to be final."""

    def __init__(self, paths: list[str], sig: _Sig, cancel: threading.Event):
        super().__init__()
        self.paths, self.sig, self.cancel = paths, sig, cancel

    def run(self):
        files = dirs = size = disk = errors = 0
        per_root: dict[str, int] = {}
        largest = ("", 0)
        seen: set = set()
        t0 = time.monotonic()

        def snap(done=False, cancelled=False):
            return {"files": files, "dirs": dirs, "size": size, "disk": disk,
                    "errors": errors, "done": done, "cancelled": cancelled,
                    "per_root": dict(per_root), "largest": largest}

        for root in self.paths:
            root_size = 0
            stack = [root]
            while stack:
                if self.cancel.is_set():
                    per_root[root] = root_size
                    self.sig.done.emit(snap(True, cancelled=True))
                    return
                p = stack.pop()
                try:
                    st = os.lstat(p)
                except OSError:
                    errors += 1
                    continue
                if stat.S_ISDIR(st.st_mode):
                    if p != root:
                        dirs += 1
                    disk += getattr(st, "st_blocks", 0) * 512
                    try:
                        with os.scandir(p) as it:
                            for e in it:
                                stack.append(e.path)
                    except OSError:
                        errors += 1
                else:
                    if st.st_nlink > 1 and len(seen) < 200_000:   # hard link counted once
                        key = (st.st_dev, st.st_ino)
                        if key in seen:
                            continue
                        seen.add(key)
                    files += 1
                    size += st.st_size
                    root_size += st.st_size
                    disk += getattr(st, "st_blocks", 0) * 512
                    if st.st_size > largest[1]:
                        largest = (p, st.st_size)
                if time.monotonic() - t0 > 0.12:
                    t0 = time.monotonic()
                    per_root[root] = root_size
                    self.sig.progress.emit(snap())
            per_root[root] = root_size
        self.sig.done.emit(snap(True))


class _Media(QRunnable):
    """Facts from ffprobe (audio / video) or pdfinfo, as (label, value) rows."""

    def __init__(self, path: str, mime: str, sig: _Sig):
        super().__init__()
        self.path, self.mime, self.sig = path, mime, sig

    def run(self):
        rows: list[tuple[str, str]] = []
        try:
            if self.mime == "application/pdf" and shutil.which("pdfinfo"):
                out = subprocess.run(["pdfinfo", self.path], capture_output=True,
                                     text=True, timeout=8).stdout
                keep = {"Title": "Title", "Author": "Author", "Pages": "Pages",
                        "Page size": "Page size", "Producer": "Created with",
                        "PDF version": "PDF version", "Encrypted": "Encrypted"}
                for line in out.splitlines():
                    k, _, v = line.partition(":")
                    if k in keep and v.strip() and not (k == "Encrypted" and v.strip().startswith("no")):
                        rows.append((keep[k], v.strip()))
            elif self.mime.startswith(("audio/", "video/")) and shutil.which("ffprobe"):
                out = subprocess.run(
                    ["ffprobe", "-v", "quiet", "-print_format", "json",
                     "-show_format", "-show_streams", self.path],
                    capture_output=True, text=True, timeout=12).stdout
                data = json.loads(out or "{}")
                fmt = data.get("format", {})
                if fmt.get("duration"):
                    s = int(float(fmt["duration"]))
                    rows.append(("Duration", f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
                                 if s >= 3600 else f"{s // 60}:{s % 60:02d}"))
                for st in data.get("streams", []):
                    kind = st.get("codec_type")
                    if kind == "video" and not any(r[0] == "Video" for r in rows):
                        fps = st.get("avg_frame_rate", "0/1")
                        try:
                            a, b = fps.split("/")
                            fps = f"{float(a) / float(b):.2f} fps" if float(b) else ""
                        except (ValueError, ZeroDivisionError):
                            fps = ""
                        rows.append(("Video", "  ".join(x for x in (
                            st.get("codec_name", "?"),
                            f"{st.get('width', '?')}×{st.get('height', '?')}", fps) if x)))
                    elif kind == "audio" and not any(r[0] == "Audio" for r in rows):
                        bits = [st.get("codec_name", "?")]
                        if st.get("sample_rate"):
                            bits.append(f"{int(st['sample_rate']) / 1000:g} kHz")
                        if st.get("channels"):
                            bits.append(f"{st['channels']} ch")
                        rows.append(("Audio", "  ".join(bits)))
                if fmt.get("bit_rate"):
                    rows.append(("Bit rate", f"{int(fmt['bit_rate']) // 1000} kbit/s"))
                tags = {k.lower(): x for k, x in fmt.get("tags", {}).items()}
                for key, label in (("title", "Title"), ("artist", "Artist"),
                                   ("album", "Album"), ("date", "Year")):
                    if tags.get(key):
                        rows.append((label, str(tags[key])))
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        self.sig.done.emit({"rows": rows})


class _TextStats(QRunnable):
    """Lines / words for a text file, bounded read, never the whole of a huge log."""

    LIMIT = 8 * 1024 * 1024

    def __init__(self, path: str, sig: _Sig):
        super().__init__()
        self.path, self.sig = path, sig

    def run(self):
        rows = []
        try:
            with open(self.path, "rb") as f:
                data = f.read(self.LIMIT + 1)
            truncated = len(data) > self.LIMIT
            data = data[:self.LIMIT]
            try:
                text = data.decode("utf-8")
                enc = "UTF-8"
            except UnicodeDecodeError:
                text = data.decode("utf-8", errors="replace")
                enc = "Not valid UTF-8"
            suffix = "  (first 8 MiB)" if truncated else ""
            rows = [("Lines", f"{text.count(chr(10)) + (1 if text and not text.endswith(chr(10)) else 0):,}{suffix}"),
                    ("Words", f"{len(text.split()):,}{suffix}"),
                    ("Encoding", enc)]
        except OSError:
            pass
        self.sig.done.emit({"rows": rows})


class _Hash(QRunnable):
    def __init__(self, path: str, sig: _Sig, cancel: threading.Event):
        super().__init__()
        self.path, self.sig, self.cancel = path, sig, cancel

    def run(self):
        import hashlib                      # loaded only now: it pulls in OpenSSL
        hs = {"MD5": hashlib.md5(), "SHA-1": hashlib.sha1(), "SHA-256": hashlib.sha256()}
        try:
            total = max(1, os.path.getsize(self.path))
            read, t0 = 0, time.monotonic()
            with open(self.path, "rb") as f:
                while chunk := f.read(1 << 20):
                    if self.cancel.is_set():
                        self.sig.done.emit({"cancelled": True})
                        return
                    for h in hs.values():
                        h.update(chunk)
                    read += len(chunk)
                    if time.monotonic() - t0 > 0.1:
                        t0 = time.monotonic()
                        self.sig.progress.emit({"pct": int(read * 100 / total)})
            self.sig.done.emit({"hashes": {k: h.hexdigest() for k, h in hs.items()}})
        except OSError as e:
            self.sig.done.emit({"error": str(e)})


class _Chmod(QRunnable):
    """chmod, optionally through a whole tree.  Symlinks are never followed.
    Progress + cancel: a huge tree must not look frozen or be unstoppable."""

    def __init__(self, targets: list[str], mode: int, scope: str, sig: _Sig,
                 cancel: threading.Event):
        super().__init__()
        self.targets, self.mode, self.scope, self.sig, self.cancel = targets, mode, scope, sig, cancel

    def _set(self, p: str, mode: int, keep_special: bool) -> bool:
        try:
            if os.path.islink(p):
                return True
            cur = stat.S_IMODE(os.lstat(p).st_mode)
            os.chmod(p, mode | (cur & 0o7000 if keep_special else 0))
            return True
        except OSError:
            return False

    def run(self):
        ok = bad = 0
        t0 = time.monotonic()
        for top in self.targets:
            isdir = os.path.isdir(top) and not os.path.islink(top)
            if (self.scope == "files" and isdir) or (self.scope == "dirs" and not isdir):
                pass                                              # the item itself is not of the chosen kind
            elif self._set(top, self.mode, keep_special=False):
                ok += 1
            else:
                bad += 1
            if isdir and self.scope != "self":
                for root, dirs, files in os.walk(top, followlinks=False):
                    if self.cancel.is_set():
                        self.sig.done.emit({"ok": ok, "bad": bad, "cancelled": True})
                        return
                    names = []
                    if self.scope in ("all", "dirs"):
                        names += [os.path.join(root, d) for d in dirs]
                    if self.scope in ("all", "files"):
                        names += [os.path.join(root, f) for f in files]
                    for p in names:
                        if self._set(p, self.mode, keep_special=True):
                            ok += 1
                        else:
                            bad += 1
                    if time.monotonic() - t0 > 0.15:
                        t0 = time.monotonic()
                        self.sig.progress.emit({"ok": ok, "bad": bad})
        self.sig.done.emit({"ok": ok, "bad": bad})


class _Job(QRunnable):
    """Run `fn()` in the pool, deliver its result (or error) once."""

    def __init__(self, fn, sig: _Sig):
        super().__init__()
        self.fn, self.sig = fn, sig

    def run(self):
        try:
            self.sig.done.emit({"result": self.fn()})
        except Exception as e:                                    # noqa: BLE001 - shown in the window
            self.sig.done.emit({"error": str(e)})


# ═══════════════════════════ shared card chrome ════════════════════════════
def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


class _UsageBar(QWidget):
    """Rounded usage track: accent fill, error colour when nearly full."""

    def __init__(self, fraction: float = 0.0, height: int = 10):
        super().__init__()
        self._frac = min(1.0, max(0.0, fraction))
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_fraction(self, fraction: float):
        self._frac = min(1.0, max(0.0, fraction))
        self.update()

    def fraction(self) -> float:
        return self._frac

    def paintEvent(self, _e):                                     # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.height() / 2
        track = QPainterPath()
        track.addRoundedRect(QRectF(self.rect()), r, r)
        p.fillPath(track, solid("btn_hover"))
        if self._frac > 0:
            w = max(self.height(), self.width() * self._frac)
            fill = QPainterPath()
            fill.addRoundedRect(QRectF(0, 0, min(w, self.width()), self.height()), r, r)
            p.save()
            p.setClipPath(track)
            p.fillPath(fill, solid("error") if self._frac >= 0.92 else solid("accent"))
            p.restore()
        p.end()


class _Tile(QWidget):
    """The 64px header tile: tonal container with a glyph / system icon, or a
    picture thumbnail clipped to the same rounded shape."""

    def __init__(self, pixmap: QPixmap | None = None, glyph: str = "info"):
        super().__init__()
        self.setFixedSize(64, 64)
        self._pix = pixmap
        self._glyph = glyph

    def set_pixmap(self, pixmap: QPixmap):
        self._pix = pixmap
        self.update()

    def paintEvent(self, _e):                                     # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 20, 20)
        p.fillPath(path, solid("container"))
        if self._pix is not None and not self._pix.isNull():
            p.save()
            p.setClipPath(path)
            scaled = self._pix.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                      Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap((self.width() - scaled.width()) // 2,
                         (self.height() - scaled.height()) // 2, scaled)
            p.restore()
        else:
            pm = mat(self._glyph, solid("on_container"), 32)
            p.drawPixmap((self.width() - pm.width() // max(1, round(pm.devicePixelRatio()))) // 2,
                         (self.height() - pm.height() // max(1, round(pm.devicePixelRatio()))) // 2, pm)
        p.end()


class _Card(QDialog):
    """Frameless rounded Material card — the prompt component's language,
    sized for Properties: header tile + Fredoka title, optional segmented
    tabs, scrolling tonal cards, message + pill footer.  Drag by empty
    areas, Esc closes, a corner grip resizes."""

    def __init__(self, parent, title: str):
        super().__init__(parent)
        self.win = parent
        self.setWindowTitle(title)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._drag: QPoint | None = None
        self._centred = False
        self._sigs: list[_Sig] = []
        self._pool = _pool()
        self.tab_buttons: dict[str, QPushButton] = {}
        self._row_values: dict[str, QLabel] = {}
        self._apply_style()
        root = QVBoxLayout(self)
        root.setContentsMargins(PAD, PAD - 2, PAD, PAD - 4)
        root.setSpacing(10)
        self._root = root
        grip = QSizeGrip(self)
        grip.setFixedSize(18, 18)
        self._grip = grip

    # ── style ──
    def _apply_style(self):
        s = {k: solid(k).name() for k in (
            "fg", "fg_dim", "accent", "on_accent", "container", "on_container",
            "frame", "panel", "btn", "btn_hover", "error", "error_container",
            "on_error_container", "tertiary_container", "on_tertiary_container",
            "secondary_container", "on_secondary_container")}
        self._c = s
        self.setStyleSheet(f"""
        QDialog {{ background: transparent; }}
        QWidget {{ background: transparent; }}
        QLabel {{ background: transparent; color: {s['fg']}; }}
        QLabel#propKey {{ color: {s['fg_dim']}; }}
        QLabel#propSub {{ color: {s['fg_dim']}; }}
        QLabel#propCap {{ color: {s['fg_dim']}; letter-spacing: 1.4px; }}
        QFrame#propCard {{ background: {s['panel']}; border: none; border-radius: 20px; }}
        QFrame#propBanner {{ background: {s['tertiary_container']}; border: none; border-radius: 20px; }}
        QFrame#propBanner QLabel {{ color: {s['on_tertiary_container']}; }}
        QFrame#segTrack {{ background: {s['frame']}; border: none; border-radius: 23px; }}
        QPushButton#segTab {{ background: transparent; color: {s['fg_dim']}; border: 2px solid transparent;
            border-radius: 19px; min-height: 38px; padding: 0 10px; }}
        QPushButton#segTab:hover {{ color: {s['fg']}; }}
        QPushButton#segTab:checked {{ background: {s['container']}; color: {s['on_container']}; }}
        QPushButton#segTab:focus {{ border: 2px solid {s['accent']}; }}
        QPushButton#propBtn {{ background: {s['secondary_container']}; color: {s['on_secondary_container']};
            border: 2px solid transparent; border-radius: 18px; min-height: 36px; padding: 0 16px; }}
        QPushButton#propBtn:hover {{ background: {mix(solid('secondary_container'), solid('fg'), 0.10).name()}; }}
        QPushButton#propBtn:focus {{ border: 2px solid {s['accent']}; }}
        QPushButton#propBtn:disabled {{ background: {s['frame']}; color: {s['fg_dim']}; }}
        QPushButton#propIconBtn {{ background: transparent; border: none; border-radius: 17px; }}
        QPushButton#propIconBtn:hover {{ background: {s['btn_hover']}; }}
        QPushButton#propChip {{ background: {s['btn']}; color: {s['fg']}; border: 2px solid transparent;
            border-radius: 16px; min-height: 32px; padding: 0 14px; }}
        QPushButton#propChip:hover {{ background: {s['btn_hover']}; }}
        QPushButton#propChip:checked {{ background: {s['container']}; color: {s['on_container']}; }}
        QPushButton#propChip:focus {{ border: 2px solid {s['accent']}; }}
        QPushButton#permToggle {{ background: {s['btn']}; color: {s['fg_dim']};
            border: 2px solid transparent; border-radius: 17px; }}
        QPushButton#permToggle[on="true"] {{ background: {s['accent']}; color: {s['on_accent']}; }}
        QPushButton#permToggle[mixed="true"] {{ background: {s['container']}; color: {s['on_container']}; }}
        QPushButton#permToggle:focus {{ border: 2px solid {s['fg']}; }}
        QPushButton#permToggle:disabled {{ background: {s['frame']}; }}
        QLineEdit#propEdit {{ background: {s['btn']}; color: {s['fg']}; border: 2px solid transparent;
            border-radius: 21px; min-height: 42px; padding: 0 16px;
            selection-background-color: {s['accent']}; selection-color: {s['on_accent']}; }}
        QLineEdit#propEdit:focus {{ border: 2px solid {s['accent']}; }}
        QLineEdit#propEdit[bad="true"] {{ border: 2px solid {s['error']}; }}
        QLineEdit#propEdit:disabled {{ color: {s['fg_dim']}; }}
        QComboBox#propCombo {{ background: {s['btn']}; color: {s['fg']}; border: 2px solid transparent;
            border-radius: 21px; min-height: 42px; padding: 0 16px; }}
        QComboBox#propCombo:focus {{ border: 2px solid {s['accent']}; }}
        QComboBox#propCombo::drop-down {{ border: none; width: 26px; }}
        QComboBox#propCombo QAbstractItemView {{ background: {s['panel']}; color: {s['fg']};
            border: none; outline: 0; padding: 6px; border-radius: 20px;
            selection-background-color: {s['container']};
            selection-color: {s['on_container']}; }}
        QScrollArea {{ background: transparent; border: none; }}
        QScrollArea > QWidget > QWidget {{ background: transparent; }}
        QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 0 2px 2px; }}
        QScrollBar::handle:vertical {{ background: {s['btn_hover']}; border-radius: 4px; min-height: 32px; }}
        QScrollBar::handle:vertical:hover {{ background: {s['accent']}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        """)

    # ── building blocks ──
    def _header(self, tile: _Tile, title: str, subtitle: str,
                stat_value: str = "", stat_caption: str = "") -> QWidget:
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(14)
        h.addWidget(tile, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = QLabel(title)
        self.title.setFont(display_font(21, 600))
        self.title.setWordWrap(True)
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.subtitle = QLabel(subtitle)
        self.subtitle.setObjectName("propSub")
        self.subtitle.setFont(body_font(12, 400))
        self.subtitle.setWordWrap(True)
        col.addWidget(self.title)
        col.addWidget(self.subtitle)
        col.addStretch(1)
        h.addLayout(col, 1)
        right = QVBoxLayout()
        right.setSpacing(0)
        x = QPushButton()
        x.setObjectName("propIconBtn")
        x.setFixedSize(34, 34)
        x.setCursor(Qt.CursorShape.PointingHandCursor)
        x.setAutoDefault(False)
        x.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        x.setAccessibleName("Close")
        x.setIcon(mat_icon("close", solid("fg_dim"), 16))
        x.clicked.connect(self.close)
        self.close_btn = x
        right.addWidget(x, 0, Qt.AlignmentFlag.AlignRight)
        self.total = QLabel(stat_value)
        self.total.setFont(display_font(20, 600))
        self.total.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.total_cap = QLabel(stat_caption)
        self.total_cap.setObjectName("propSub")
        self.total_cap.setFont(body_font(11, 400))
        self.total_cap.setAlignment(Qt.AlignmentFlag.AlignRight)
        right.addStretch(1)
        right.addWidget(self.total)
        right.addWidget(self.total_cap)
        h.addLayout(right)
        return box

    def _tabs(self, pages: list[tuple[str, QWidget]]) -> QWidget:
        """Segmented control, equal segments, over a stacked page area."""
        host = QWidget()
        v = QVBoxLayout(host)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        track = QFrame()
        track.setObjectName("segTrack")
        bar = QHBoxLayout(track)
        bar.setContentsMargins(4, 4, 4, 4)
        bar.setSpacing(4)
        self.stack = QStackedWidget()
        # Pages scroll internally; the stack must never squeeze the footer.
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Ignored)
        grp = QButtonGroup(self)
        grp.setExclusive(True)
        for i, (name, page) in enumerate(pages):
            b = QPushButton(name)
            b.setObjectName("segTab")
            b.setFont(body_font(13, 500))
            b.setCheckable(True)
            b.setAutoDefault(False)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setChecked(i == 0)
            b.clicked.connect(lambda _=False, i=i: self.stack.setCurrentIndex(i))
            grp.addButton(b)
            bar.addWidget(b, 1)
            self.tab_buttons[name] = b
            self.stack.addWidget(page)
        if len(pages) > 1:
            v.addWidget(track)
        v.addWidget(self.stack, 1)
        return host

    def _page(self, *widgets: QWidget) -> QWidget:
        sc = QScrollArea()
        sc.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        sc.setMinimumHeight(0)
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sc.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 6, 24)   # last card clears the footer/Close (D9)
        v.setSpacing(12)
        for w in widgets:
            v.addWidget(w)
        v.addStretch(1)
        sc.setWidget(body)
        return sc

    def _card(self, caption: str | None = None, banner: bool = False) -> tuple[QVBoxLayout, QWidget]:
        host = QWidget()
        hv = QVBoxLayout(host)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.setSpacing(6)
        if caption:
            cap = QLabel(caption.upper())
            cap.setObjectName("propCap")
            cap.setFont(body_font(11, 600))
            cap.setContentsMargins(6, 0, 0, 0)
            hv.addWidget(cap)
        card = QFrame()
        card.setObjectName("propBanner" if banner else "propCard")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(16, 10, 16, 10)
        cv.setSpacing(2)
        hv.addWidget(card)
        return cv, host

    def _kv(self, layout: QVBoxLayout, key: str, value, *, mono: bool = False,
            copy_text: str | None = None) -> QLabel:
        row = QHBoxLayout()
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(14)
        k = QLabel(key)
        k.setObjectName("propKey")
        k.setFont(body_font(12, 500))
        k.setFixedWidth(116)
        k.setAlignment(Qt.AlignmentFlag.AlignTop)
        row.addWidget(k)
        w = value if isinstance(value, QLabel) else QLabel(str(value))
        w.setFont(code_font(12) if mono else body_font(13, 400))
        w.setWordWrap(True)
        w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(w, 1)
        if copy_text is not None:
            b = QPushButton()
            b.setObjectName("propIconBtn")
            b.setFixedSize(32, 32)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setAutoDefault(False)
            b.setAccessibleName(f"Copy {key.lower()}")
            b.setIcon(mat_icon("copy", solid("fg_dim"), 15))
            b.clicked.connect(lambda _=False, t=copy_text: self._copy(t, f"{key} copied."))
            row.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)
        holder = QWidget()
        holder.setLayout(row)
        layout.addWidget(holder)
        if key:
            self._row_values[key] = w
        return w

    def _stat_row(self, stats: list[tuple[str, str]]) -> tuple[QWidget, dict[str, QLabel]]:
        """Equal symmetrical stat cells: Fredoka value over a quiet caption."""
        host = QWidget()
        h = QHBoxLayout(host)
        h.setContentsMargins(0, 2, 0, 2)
        h.setSpacing(8)
        labels = {}
        for caption, value in stats:
            cell = QVBoxLayout()
            cell.setSpacing(0)
            v = QLabel(value)
            v.setFont(display_font(17, 600))
            v.setAlignment(Qt.AlignmentFlag.AlignCenter)
            c = QLabel(caption)
            c.setObjectName("propSub")
            c.setFont(body_font(11, 400))
            c.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cell.addWidget(v)
            cell.addWidget(c)
            h.addLayout(cell, 1)
            labels[caption] = v
        return host, labels

    def _button(self, text: str, fn, icon: str = "", enabled: bool = True) -> QPushButton:
        b = QPushButton(text)
        b.setObjectName("propBtn")
        b.setFont(body_font(13, 500))
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setAutoDefault(False)
        b.setEnabled(enabled)
        if icon:
            b.setIcon(mat_icon(icon, solid("on_secondary_container"), 16))
            b.setIconSize(QSize(16, 16))
        b.clicked.connect(lambda _=False: fn())
        return b

    def _action_grid(self, buttons: list[QPushButton], cols: int = 3) -> QWidget:
        host = QWidget()
        grid = QGridLayout(host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        for i, b in enumerate(buttons):
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            grid.addWidget(b, i // cols, i % cols)
        for c in range(cols):
            grid.setColumnStretch(c, 1)
        return host

    def _footer(self) -> QHBoxLayout:
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.msg = QLabel("")
        self.msg.setObjectName("propSub")
        self.msg.setFont(body_font(12, 400))
        self.msg.setWordWrap(True)
        foot.addWidget(self.msg, 1)
        close = pill_button("Close", "primary")
        close.setFixedHeight(40)
        close.clicked.connect(self.close)
        self.done_btn = close
        foot.addWidget(close)
        return foot

    def _copy(self, text: str, note: str = "Copied."):
        QGuiApplication.clipboard().setText(text)
        if hasattr(self, "msg"):
            self.msg.setText(note)

    def _new_sig(self) -> _Sig:
        sig = _Sig()
        _LIVE.add(sig)
        self._sigs.append(sig)
        sig.done.connect(lambda _d, s=sig: _LIVE.discard(s))
        return sig

    # ── behaviour ──
    def paintEvent(self, _e):                                     # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(0.5, 0.5, self.width() - 1, self.height() - 1, R(28), R(28))
        p.fillPath(path, solid("popup"))

    def resizeEvent(self, e):                                     # noqa: N802
        super().resizeEvent(e)
        self._grip.move(self.width() - 20, self.height() - 20)
        self._grip.raise_()

    def showEvent(self, e):                                       # noqa: N802
        super().showEvent(e)
        if not self._centred:
            self._centred = True
            centre_on_parent(self)

    def mousePressEvent(self, e):                                 # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):                                  # noqa: N802
        if self._drag is not None and e.buttons() & Qt.MouseButton.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):                               # noqa: N802
        self._drag = None
        super().mouseReleaseEvent(e)


# ═══════════════════════════ file / folder / multi / trash ═════════════════
class PropertiesDialog(_Card):
    def __init__(self, parent, paths: list[str] | str, actions: dict | None = None):
        super().__init__(parent, "Properties")
        if isinstance(paths, str):
            paths = [paths]
        self.actions = actions or {}
        self.paths = [p for p in paths if os.path.lexists(p)]
        self.single = len(self.paths) == 1
        self.setMinimumSize(460, 480)
        self.resize(540, 760)
        self._scan_cancel = threading.Event()
        self._hash_cancel = threading.Event()
        self._chmod_cancel = threading.Event()
        self._totals: dict = {}
        self._mime = ""
        self._hashes: dict = {}
        if not self.paths:
            self._root.addWidget(self._header(_Tile(glyph="info"), "Properties",
                                              "The item no longer exists."))
            self._root.addStretch(1)
            self._root.addLayout(self._footer())
            return
        p0 = self.paths[0]
        self._st = None
        try:
            self._st = os.lstat(p0)
        except OSError:
            pass
        self.is_link = self.single and os.path.islink(p0)
        self.is_dir = self.single and os.path.isdir(p0) and not self.is_link
        self.trash_root = self.single and is_trash_root(p0)
        self.trash_info = trash_info_for(p0) if self.single and not self.trash_root else None
        if self.single and not self.is_dir:
            fi = QFileInfo(p0)
            self._mime = mime_db.mimeTypeForFile(fi).name() if not self.is_link else "inode/symlink"

        self._root.addWidget(self._build_header())
        pages = [("General", self._page_general())]
        det = self._page_details()
        if det is not None:
            pages.append(("Details", det))
        if not self.trash_root:
            pages.append(("Permissions", self._page_permissions()))
        if self.single and os.path.isfile(p0) and not self.is_link:
            pages.append(("Checksum", self._page_checksum()))
        self._root.addWidget(self._tabs(pages), 1)
        self._root.addLayout(self._footer())
        self._start_scan()

    # ── header ──
    def _build_header(self) -> QWidget:
        if not self.single:
            tile = _Tile(glyph="package")
            title, sub = f"{len(self.paths)} items", "Multiple items"
        elif self.trash_root:
            tile = _Tile(glyph="trash")
            title, sub = "Trash", "Deleted items"
        else:
            p = self.paths[0]
            tile = _Tile(pixmap=self._thumb(p))
            title = os.path.basename(p.rstrip("/")) or p
            sub = self._kind_text()
            if self.trash_info:
                sub += "  ·  in Trash"
        head = self._header(tile, title, sub, "Calculating…", "total size")
        self.icon = tile
        # stop-counting chip, only while a big tree is being counted
        self.stop_scan_btn = QPushButton("Stop")
        self.stop_scan_btn.setObjectName("propChip")
        self.stop_scan_btn.setFont(body_font(12, 500))
        self.stop_scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_scan_btn.setAutoDefault(False)
        self.stop_scan_btn.hide()
        self.stop_scan_btn.clicked.connect(self._stop_scan)
        # park it under the size, right-aligned like the size block
        lay = head.layout()
        right = lay.itemAt(2).layout()
        right.addWidget(self.stop_scan_btn, 0, Qt.AlignmentFlag.AlignRight)
        if self.single and self._st is not None and not self.is_dir:
            self.total.setText(human_size(self._st.st_size))
        return head

    def _kind_text(self) -> str:
        p = self.paths[0]
        if self.is_link:
            target = os.readlink(p)
            return f"Symbolic link → {target}" + ("" if os.path.exists(p) else "  ·  broken")
        if self.is_dir:
            return "Folder"
        mt = mime_db.mimeTypeForFile(QFileInfo(p))
        return mt.comment() or mt.name()

    def _thumb(self, path: str) -> QPixmap | None:
        if self.is_dir:
            return system_icon("inode/directory", True).pixmap(QSize(44, 44))
        if self._mime.startswith("image/") and os.path.isfile(path) \
                and os.path.getsize(path) < 60 * 1024 * 1024:
            r = QImageReader(path)
            r.setAutoTransform(True)
            sz = r.size()
            if sz.isValid():
                r.setScaledSize(sz.scaled(160, 160, Qt.AspectRatioMode.KeepAspectRatio))
                img = r.read()
                if not img.isNull():
                    return QPixmap.fromImage(img)
        pm = system_icon(self._mime or "application/octet-stream", False).pixmap(QSize(44, 44))
        return pm if not pm.isNull() else None

    # ── General ──
    def _page_general(self) -> QWidget:
        widgets: list[QWidget] = []
        if self.trash_info:
            widgets.append(self._trash_banner())
        cv, info = self._card("Information")
        if self.single and not self.trash_root:
            self._rename_row(cv)
            self._kv(cv, "Type", self._kind_text()
                     + (f"\n{self._mime}" if self._mime and not self.is_dir and not self.is_link else ""))
            self.location_label = self._kv(cv, "Location", os.path.dirname(self.paths[0]) or "/",
                                           copy_text=self.paths[0])
            if self.is_link:
                target = os.readlink(self.paths[0])
                resolved = os.path.realpath(self.paths[0])
                self._kv(cv, "Target", resolved if os.path.exists(self.paths[0])
                         else f"{target}  (does not exist)", copy_text=resolved)
            self.size_label = self._kv(cv, "Link size" if self.is_link else "Size", "Calculating…")
            self.content_label = self._kv(cv, "Contents", "Calculating…") if self.is_dir else None
            self.largest_label = self._kv(cv, "Largest file", "Calculating…") if self.is_dir else None
            self.disk_label = self._kv(cv, "On disk", "Calculating…")
            if self._st is not None:
                owner, group = _owner_names(self._st)
                self._kv(cv, "Owner", f"{owner}  ·  group {group}")
        elif self.trash_root:
            self.content_label = self._kv(cv, "Items", "Calculating…")
            self.size_label = self._kv(cv, "Total size", "Calculating…")
            self.largest_label = None
            self.disk_label = self._kv(cv, "On disk", "Calculating…")
            self._kv(cv, "Location", self.paths[0], copy_text=self.paths[0])
        else:
            parents = {os.path.dirname(p) for p in self.paths}
            kinds = self._multi_kinds()
            self._kv(cv, "Items", f"{len(self.paths)} selected  ·  {kinds}")
            self._kv(cv, "Location", next(iter(parents)) if len(parents) == 1 else "Several folders",
                     copy_text="\n".join(self.paths))
            self.size_label = self._kv(cv, "Total size", "Calculating…")
            self.content_label = self._kv(cv, "Contents", "Calculating…")
            self.largest_label = self._kv(cv, "Largest file", "Calculating…")
            self.disk_label = self._kv(cv, "On disk", "Calculating…")
        widgets.append(info)
        widgets.append(self._actions_row())
        if not self.single:
            widgets.append(self._multi_breakdown())
        if self.single and not self.trash_root:
            widgets.append(self._dates_card())
        storage = self._storage_card()
        if storage is not None:
            widgets.append(storage)
        return self._page(*widgets)

    def _multi_kinds(self) -> str:
        folders = sum(1 for p in self.paths if os.path.isdir(p) and not os.path.islink(p))
        links = sum(1 for p in self.paths if os.path.islink(p))
        files = len(self.paths) - folders - links
        parts = []
        if files:
            parts.append(f"{files} file" + ("s" if files != 1 else ""))
        if folders:
            parts.append(f"{folders} folder" + ("s" if folders != 1 else ""))
        if links:
            parts.append(f"{links} link" + ("s" if links != 1 else ""))
        return ", ".join(parts)

    def _rename_row(self, cv: QVBoxLayout):
        p = self.paths[0]
        row = QHBoxLayout()
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(14)
        k = QLabel("Name")
        k.setObjectName("propKey")
        k.setFont(body_font(12, 500))
        k.setFixedWidth(116)
        row.addWidget(k)
        self.name_edit = QLineEdit(os.path.basename(p.rstrip("/")))
        self.name_edit.setObjectName("propEdit")
        self.name_edit.setFont(body_font(13, 400))
        can = os.access(os.path.dirname(p) or "/", os.W_OK) and p != "/" and not self.trash_info
        self.name_edit.setReadOnly(not can)
        self.name_edit.textChanged.connect(self._name_changed)
        self.name_edit.returnPressed.connect(self._rename)
        row.addWidget(self.name_edit, 1)
        self.rename_btn = self._button("Rename", self._rename, "rename", enabled=False)
        row.addWidget(self.rename_btn)
        holder = QWidget()
        holder.setLayout(row)
        cv.addWidget(holder)

    def _trash_banner(self) -> QWidget:
        cv, banner = self._card(None, banner=True)
        info = self.trash_info or {}
        when = _date_str(info.get("deleted", 0))
        head = QLabel("In the Trash" + (f"  ·  deleted {when}" if when else ""))
        head.setFont(display_font(15, 600))
        cv.addWidget(head)
        if info.get("original"):
            orig = QLabel(f"Originally  {info['original']}")
            orig.setFont(body_font(12, 400))
            orig.setWordWrap(True)
            orig.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            cv.addWidget(orig)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self._button("Restore", self._restore, "restore"))
        row.addStretch(1)
        cv.addLayout(row)
        return banner

    def _multi_breakdown(self) -> QWidget:
        cv, card = self._card("Selected items")
        self._item_size_labels: dict[str, QLabel] = {}
        shown = self.paths[:30]
        for p in shown:
            row = QHBoxLayout()
            row.setContentsMargins(0, 3, 0, 3)
            row.setSpacing(10)
            isdir = os.path.isdir(p) and not os.path.islink(p)
            icon = QLabel()
            icon.setFixedSize(22, 22)
            icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if isdir:
                icon.setPixmap(mat("folder", solid("fg_dim"), 20))
            elif os.path.islink(p):
                icon.setPixmap(mat("link", solid("fg_dim"), 20))
            else:
                mime = mime_db.mimeTypeForFile(QFileInfo(p)).name()
                icon.setPixmap(system_icon(mime, False).pixmap(QSize(20, 20)))
            row.addWidget(icon)
            name = QLabel(os.path.basename(p.rstrip("/")) or p)
            name.setFont(body_font(13, 400))
            name.setWordWrap(True)
            row.addWidget(name, 1)
            size = QLabel("…")
            size.setObjectName("propSub")
            size.setFont(body_font(12, 400))
            size.setAlignment(Qt.AlignmentFlag.AlignRight)
            row.addWidget(size)
            self._item_size_labels[p] = size
            holder = QWidget()
            holder.setLayout(row)
            cv.addWidget(holder)
        if len(self.paths) > len(shown):
            more = QLabel(f"…and {len(self.paths) - len(shown)} more")
            more.setObjectName("propSub")
            more.setFont(body_font(12, 400))
            cv.addWidget(more)
        return card

    def _dates_card(self) -> QWidget:
        cv, card = self._card("Dates")
        st = self._st
        if st is not None:
            self._kv(cv, "Modified", _date_str(st.st_mtime))
            birth = QFileInfo(self.paths[0]).birthTime()
            if birth.isValid() and not self.is_link:
                self._kv(cv, "Created", _date_str(birth.toSecsSinceEpoch()))
            self._kv(cv, "Accessed", _date_str(st.st_atime))
        return card

    def _storage_card(self) -> QWidget | None:
        target = self.paths[0] if self.single else os.path.dirname(self.paths[0])
        if self.is_link or not os.path.isdir(target):
            target = os.path.dirname(os.path.abspath(target)) or "/"
        si = QStorageInfo(target)
        if not si.isValid() or si.bytesTotal() <= 0:
            return None
        root = si.rootPath()
        label = (si.name() or "").strip() or ("System" if root == "/" else os.path.basename(root.rstrip("/")) or root)
        fstype = bytes(si.fileSystemType()).decode(errors="replace")
        device = bytes(si.device()).decode(errors="replace")
        nums = usage_numbers(si.bytesTotal(), si.bytesFree(), si.bytesAvailable())
        cv, card = self._card("Storage")
        head = QHBoxLayout()
        head.setSpacing(10)
        icon = QLabel()
        icon.setFixedSize(36, 36)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setPixmap(mat("drive", solid("on_container"), 20))
        icon.setStyleSheet(f"background:{solid('container').name()}; border-radius:18px;")
        head.addWidget(icon)
        col = QVBoxLayout()
        col.setSpacing(0)
        name = QLabel(label)
        name.setFont(display_font(15, 600))
        sub = QLabel("  ·  ".join(x for x in (fstype, device, f"mounted at {root}") if x))
        sub.setObjectName("propSub")
        sub.setFont(body_font(11, 400))
        sub.setWordWrap(True)
        col.addWidget(name)
        col.addWidget(sub)
        head.addLayout(col, 1)
        head.addWidget(self._button("Drive", lambda: self._open_drive(root)))
        cv.addLayout(head)
        bar = _UsageBar(nums["pct"] / 100)
        cv.addWidget(bar)
        cap = QLabel(f"{human_size(nums['available'])} free of {human_size(nums['total'])}"
                     f"  ·  {nums['pct']:.0f}% used")
        cap.setObjectName("propSub")
        cap.setFont(body_font(12, 400))
        cv.addWidget(cap)
        self.storage_bar = bar
        return card

    def _open_drive(self, root: str):
        dlg = DrivePropertiesDialog(self.win, root, actions=self.actions)
        dlg.show()
        dlg.raise_()
        self._drive_dlg = dlg

    def _actions_row(self) -> QWidget:
        acts = QHBoxLayout()
        acts.setSpacing(8)
        acts.addWidget(self._button("Copy path", self._copy_path, "copy"))
        if self.single and not self.trash_root:
            acts.addWidget(self._button("Show in folder", self._show_in_folder, "folder"))
            if self.is_dir:
                acts.addWidget(self._button("Open terminal", self._terminal, "terminal"))
            elif not self.is_link and not self.trash_info:
                acts.addWidget(self._button("Open", self._open, "open"))
            elif self.is_link and os.path.exists(self.paths[0]):
                acts.addWidget(self._button("Open target", self._open_target, "open"))
        if self.trash_root:
            acts.addWidget(self._button("Open Trash", self._show_in_folder, "trash"))
            empty = self.actions.get("empty_trash")
            if empty is not None:
                btn = pill_button("Empty Trash", "danger")
                btn.clicked.connect(lambda _=False: (empty(), self.close()))
                self.empty_trash_btn = btn
                acts.addWidget(btn)
        acts.addStretch(1)
        host = QWidget()
        acts.setContentsMargins(0, 0, 0, 0)
        host.setLayout(acts)
        return host

    # ── Details ──
    def _page_details(self) -> QWidget | None:
        if not self.single or self.is_link or not os.path.isfile(self.paths[0]):
            return None
        p, mime = self.paths[0], self._mime
        from dasma.core import archives
        is_arch = archives.archive_ext(p)
        if not (mime.startswith(("image/", "audio/", "video/", "text/"))
                or mime == "application/pdf" or is_arch):
            return None
        cv, card = self._card("Details")
        self._det_cv = cv
        self.det_wait = QLabel("Reading…")
        self.det_wait.setObjectName("propSub")
        self.det_wait.setFont(body_font(12, 400))
        if mime.startswith("image/"):
            self._image_details(cv, p, mime)
            self.det_wait.hide()
        cv.addWidget(self.det_wait)
        if mime == "application/pdf" or mime.startswith(("audio/", "video/")):
            sig = self._new_sig()
            sig.done.connect(self._media_done)
            self._pool.start(_Media(p, mime, sig))
        elif mime.startswith("text/"):
            sig = self._new_sig()
            sig.done.connect(self._media_done)
            self._pool.start(_TextStats(p, sig))
        elif is_arch:
            sig = self._new_sig()
            sig.done.connect(self._archive_details_done)
            self._pool.start(_Job(lambda: archives.list_archive(p), sig))
        else:
            self.det_wait.hide()
        return self._page(card)

    def _image_details(self, cv: QVBoxLayout, p: str, mime: str):
        r = QImageReader(p)
        sz = r.size()
        if sz.isValid():
            self._kv(cv, "Dimensions", f"{sz.width()} × {sz.height()} px")
            self._kv(cv, "Megapixels", f"{sz.width() * sz.height() / 1e6:.1f} MP")
            if sz.height():
                self._kv(cv, "Aspect", f"{sz.width() / sz.height():.2f} : 1")
        self._kv(cv, "Format", bytes(r.format()).decode(errors="replace").upper() or mime)
        shown = 0
        for key in r.textKeys()[:24]:                       # EXIF-ish text chunks, bounded
            if shown >= 8:
                break
            val = (r.text(key) or "").strip()
            if val and len(val) < 200 and key.lower() not in ("xml:com.adobe.xmp",):
                self._kv(cv, key[:28], val)
                shown += 1

    def _media_done(self, d):
        rows = d.get("rows", [])
        self.det_wait.setText("" if rows else "No further details available.")
        self.det_wait.setVisible(not rows)
        for k, v in rows:
            self._kv(self._det_cv, k, v)

    def _archive_details_done(self, d):
        if "error" in d:
            self.det_wait.setText(f"Could not read the archive: {d['error']}")
            return
        info = d["result"]
        self.det_wait.hide()
        self._kv(self._det_cv, "Format", info.format)
        self._kv(self._det_cv, "Items", f"{_plural(info.file_count, 'file')}, {_plural(info.dir_count, 'folder')}")
        self._kv(self._det_cv, "Uncompressed", _fmt_bytes(info.total_size))
        if info.ratio:
            self._kv(self._det_cv, "Compression", f"{info.ratio:.1f}× expansion")
        if info.encrypted:
            self._kv(self._det_cv, "Password", "Password-protected")

    # ── Permissions ──
    def _page_permissions(self) -> QWidget:
        modes = []
        for p in self.paths:
            try:
                modes.append(stat.S_IMODE(os.lstat(p).st_mode))
            except OSError:
                pass
        self._mode = modes[0] if modes else 0
        self._mixed_bits = 0
        for m in modes[1:]:
            self._mixed_bits |= m ^ self._mode
        self._initial_mode, self._initial_mixed = self._mode, self._mixed_bits
        self._can_chmod = bool(modes) and not self.is_link and all(
            os.lstat(p).st_uid == os.getuid() or os.getuid() == 0
            for p in self.paths if os.path.lexists(p))
        has_dir = any(os.path.isdir(p) and not os.path.islink(p) for p in self.paths)

        cv, owner = self._card("Ownership")
        if self.single and self._st is not None:
            o, g = _owner_names(self._st)
            self._kv(cv, "Owner", f"{o}  ·  group {g}")
        else:
            owners = set()
            for p in self.paths:
                try:
                    owners.add(os.lstat(p).st_uid)
                except OSError:
                    pass
            self._kv(cv, "Owner", "One owner for all items" if len(owners) <= 1
                     else f"{len(owners)} different owners")
        if self._mixed_bits:
            note = QLabel("The selected items have different permissions — a half-filled "
                          "toggle means “mixed”. Clicking it sets that permission for all.")
            note.setObjectName("propSub")
            note.setFont(body_font(12, 400))
            note.setWordWrap(True)
            cv.addWidget(note)

        cv2, perm = self._card("Access")
        pg = QGridLayout()
        pg.setHorizontalSpacing(10)
        pg.setVerticalSpacing(8)
        pg.setColumnStretch(0, 1)
        for c, head in enumerate(("Read", "Write", "Execute"), 1):
            h = QLabel(head)
            h.setObjectName("propKey")
            h.setFont(body_font(12, 500))
            h.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pg.addWidget(h, 0, c)
        self._perm_toggles: dict[int, QPushButton] = {}
        for r, (who, shift) in enumerate((("Owner", 6), ("Group", 3), ("Others", 0)), 1):
            w = QLabel(who)
            w.setFont(body_font(13, 500))
            pg.addWidget(w, r, 0)
            for c, bit in enumerate((4, 2, 1), 1):
                full = bit << shift
                t = QPushButton()
                t.setObjectName("permToggle")
                t.setFixedSize(52, 34)
                t.setCheckable(False)
                t.setCursor(Qt.CursorShape.PointingHandCursor)
                t.setAutoDefault(False)
                t.setEnabled(self._can_chmod)
                t.setAccessibleName(f"{who} {'read' if bit == 4 else 'write' if bit == 2 else 'execute'}")
                t.clicked.connect(lambda _=False, b=full: self._toggle_bit(b))
                pg.addWidget(t, r, c, Qt.AlignmentFlag.AlignCenter)
                self._perm_toggles[full] = t
        cv2.addLayout(pg)
        sp = QHBoxLayout()
        sp.setSpacing(8)
        self._special_toggles: dict[int, QPushButton] = {}
        for bit, label in ((0o4000, "Set user ID"), (0o2000, "Set group ID"), (0o1000, "Sticky")):
            chip = QPushButton(label)
            chip.setObjectName("propChip")
            chip.setFont(body_font(12, 500))
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setAutoDefault(False)
            chip.setEnabled(self._can_chmod)
            chip.toggled.connect(lambda on, b=bit: self._set_bit(b, on))
            sp.addWidget(chip)
            self._special_toggles[bit] = chip
        sp.addStretch(1)
        cv2.addLayout(sp)
        row = QHBoxLayout()
        row.setSpacing(10)
        lab = QLabel("Octal")
        lab.setObjectName("propKey")
        lab.setFont(body_font(12, 500))
        row.addWidget(lab)
        self.octal = QLineEdit()
        self.octal.setObjectName("propEdit")
        self.octal.setFont(code_font(13))
        self.octal.setMaximumWidth(108)
        self.octal.setMaxLength(4)
        self.octal.setEnabled(self._can_chmod)
        self.octal.textEdited.connect(self._perm_from_octal)
        row.addWidget(self.octal)
        self.symbolic = QLabel("")
        self.symbolic.setFont(code_font(13))
        row.addWidget(self.symbolic)
        row.addStretch(1)
        for preset in ("755", "644", "700", "600"):
            chip = QPushButton(preset)
            chip.setObjectName("propChip")
            chip.setFont(code_font(12))
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setAutoDefault(False)
            chip.setEnabled(self._can_chmod)
            chip.clicked.connect(lambda _=False, v=preset: self._perm_from_octal(v, force=True))
            row.addWidget(chip)
        cv2.addLayout(row)
        if not self._can_chmod:
            why = ("Symbolic links have no permissions of their own — the target's "
                   "permissions apply." if self.is_link
                   else "Only the owner (or root) can change permissions.")
            note = QLabel(why)
            note.setObjectName("propSub")
            note.setFont(body_font(12, 400))
            note.setWordWrap(True)
            cv2.addWidget(note)

        cv3, apply_card = self._card("Apply")
        ar = QHBoxLayout()
        ar.setSpacing(8)
        self.scope = QComboBox()
        self.scope.setObjectName("propCombo")
        self.scope.setFont(body_font(13, 400))
        self.scope.addItem("This item only" if self.single else "These items only", "self")
        if has_dir:
            self.scope.addItem("Everything inside", "all")
            self.scope.addItem("Only folders inside", "dirs")
            self.scope.addItem("Only files inside", "files")
        self.scope.setEnabled(self._can_chmod)
        ar.addWidget(self.scope, 1)
        self.perm_cancel_btn = self._button("Cancel", self._cancel_chmod)
        self.perm_cancel_btn.hide()
        ar.addWidget(self.perm_cancel_btn)
        self.apply_btn = pill_button("Apply", "primary")
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._apply_perms)
        ar.addWidget(self.apply_btn)
        cv3.addLayout(ar)
        self.perm_progress = QLabel("")
        self.perm_progress.setObjectName("propSub")
        self.perm_progress.setFont(body_font(12, 400))
        self.perm_progress.setWordWrap(True)
        cv3.addWidget(self.perm_progress)
        if has_dir:
            tip = QLabel("Tip: “Only files inside” with 644 and “Only folders inside” "
                          "with 755 tidies a tree without breaking access to folders.")
            tip.setObjectName("propSub")
            tip.setFont(body_font(12, 400))
            tip.setWordWrap(True)
            cv3.addWidget(tip)
        self._refresh_perm_ui()
        return self._page(owner, perm, apply_card)

    def _refresh_perm_ui(self, source=None):
        for bit, t in self._perm_toggles.items():
            mixed = bool(self._mixed_bits & bit)
            on = bool(self._mode & bit) and not mixed
            t.setProperty("on", "true" if on else "false")
            t.setProperty("mixed", "true" if mixed else "false")
            t.setIcon(mat_icon("check", solid("on_accent"), 16) if on else QIcon())
            t.setText("–" if mixed else "")
            t.setFont(body_font(15, 600))
            t.style().unpolish(t)
            t.style().polish(t)
        for bit, chip in self._special_toggles.items():
            chip.blockSignals(True)
            chip.setChecked(bool(self._mode & bit) and not (self._mixed_bits & bit))
            chip.blockSignals(False)
        if source is not self.octal:
            self.octal.setText("" if self._mixed_bits else f"{self._mode & 0o7777:o}".zfill(3))
            self.octal.setPlaceholderText("mixed" if self._mixed_bits else "")
        self.symbolic.setText(stat.filemode(stat.S_IFREG | self._mode)[1:]
                              + ("  (mixed)" if self._mixed_bits else ""))
        dirty = (self._mode != self._initial_mode or self._mixed_bits != self._initial_mixed)
        self.apply_btn.setEnabled(self._can_chmod and dirty)

    def _toggle_bit(self, bit: int):
        if self._mixed_bits & bit:
            self._mixed_bits &= ~bit
            self._mode |= bit
        elif self._mode & bit:
            self._mode &= ~bit
        else:
            self._mode |= bit
        self._refresh_perm_ui()

    def _set_bit(self, bit: int, on: bool):
        self._mixed_bits &= ~bit
        self._mode = (self._mode | bit) if on else (self._mode & ~bit)
        self._refresh_perm_ui()

    def _perm_from_octal(self, text: str, force: bool = False):
        text = text.strip()
        try:
            mode = int(text, 8) if text else 0
            bad = mode > 0o7777 or any(c not in "01234567" for c in text)
        except ValueError:
            bad, mode = True, self._mode
        self.octal.setProperty("bad", "true" if bad else "false")
        self.octal.style().unpolish(self.octal)
        self.octal.style().polish(self.octal)
        if bad:
            return
        self._mode, self._mixed_bits = mode, 0
        if force:
            self.octal.setText(text)
        self._refresh_perm_ui(source=self.octal)

    def _apply_perms(self):
        mode = self._mode & 0o7777
        scope = self.scope.currentData()
        if scope != "self":
            from dasma.widgets import prompt
            if not prompt.ask_confirm(
                    self, "Change permissions?",
                    f"Set permissions {mode:03o} on {self.scope.currentText().lower()}. "
                    "Every item in that scope changes at once, and this cannot be undone.",
                    ok="Change permissions", icon="tools", default_ok=False):
                return
        self._chmod_cancel = threading.Event()
        self.apply_btn.setEnabled(False)
        self.perm_cancel_btn.show()
        self.perm_progress.setText("Working…")
        sig = self._new_sig()
        sig.progress.connect(self._perm_progress_update)
        sig.done.connect(self._perm_done)
        self._pool.start(_Chmod(self.paths, mode, scope, sig, self._chmod_cancel))

    def _perm_progress_update(self, d):
        self.perm_progress.setText(f"Working… {d['ok'] + d['bad']:,} items")

    def _cancel_chmod(self):
        self._chmod_cancel.set()

    def _perm_done(self, d):
        self.perm_cancel_btn.hide()
        verb = "Stopped" if d.get("cancelled") else "Done"
        txt = f"{verb} — {d['ok']:,} item(s) changed"
        if d.get("bad"):
            txt += f", {d['bad']:,} could not be changed"
        self.perm_progress.setText(txt + ".")
        self.msg.setText(txt + ".")
        if not d.get("cancelled") and self.scope.currentData() in ("self", "all"):
            self._initial_mode, self._initial_mixed = self._mode, 0
            self._mixed_bits = 0
        self._refresh_perm_ui()

    # ── Checksum ──
    def _page_checksum(self) -> QWidget:
        cv, card = self._card("Checksums")
        self.hash_rows: dict[str, QLabel] = {}
        for name in ("MD5", "SHA-1", "SHA-256"):
            lab = QLabel("—")
            self.hash_rows[name] = self._kv(cv, name, lab, mono=True)
        self.hash_bar = _UsageBar(0.0, height=8)
        self.hash_bar.hide()
        cv.addWidget(self.hash_bar)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.hash_btn = self._button("Calculate", self._start_hash, "fingerprint")
        row.addWidget(self.hash_btn)
        self.hash_cancel_btn = self._button("Cancel", lambda: self._hash_cancel.set())
        self.hash_cancel_btn.hide()
        row.addWidget(self.hash_cancel_btn)
        row.addStretch(1)
        cv.addLayout(row)

        cv2, cmp_card = self._card("Verify")
        self.compare = QLineEdit()
        self.compare.setObjectName("propEdit")
        self.compare.setFont(code_font(12))
        self.compare.setPlaceholderText("Paste the expected checksum here")
        self.compare.textChanged.connect(self._compare)
        cv2.addWidget(self.compare)
        self.compare_msg = QLabel("")
        self.compare_msg.setObjectName("propSub")
        self.compare_msg.setFont(body_font(12, 500))
        self.compare_msg.setWordWrap(True)
        cv2.addWidget(self.compare_msg)
        return self._page(card, cmp_card)

    def _start_hash(self):
        self._hash_cancel = threading.Event()
        self.hash_btn.setEnabled(False)
        self.hash_cancel_btn.show()
        self.hash_bar.set_fraction(0)
        self.hash_bar.show()
        sig = self._new_sig()
        sig.progress.connect(self._hash_progress)
        sig.done.connect(self._hash_done)
        self._pool.start(_Hash(self.paths[0], sig, self._hash_cancel))

    def _hash_progress(self, d):
        self.hash_bar.set_fraction(d.get("pct", 0) / 100)

    def _hash_done(self, d):
        self.hash_bar.hide()
        self.hash_cancel_btn.hide()
        self.hash_btn.setEnabled(True)
        if d.get("cancelled"):
            self.msg.setText("Checksum calculation stopped.")
            return
        if "error" in d:
            self.msg.setText(d["error"])
            return
        self._hashes = d["hashes"]
        for k, v in self._hashes.items():
            self.hash_rows[k].setText(v)
        self.msg.setText("Checksums calculated — click one to select it.")
        self._compare()

    def _compare(self):
        raw = self.compare.text().strip().lower()
        want = raw.split()[0].removeprefix("sha256:").removeprefix("sha1:").removeprefix("md5:") if raw else ""
        if not want:
            self.compare_msg.setText("")
            return
        if not self._hashes:
            self.compare_msg.setText("Calculate first, then the pasted checksum is checked.")
            return
        hit = next((k for k, v in self._hashes.items() if v == want), None)
        self.compare_msg.setStyleSheet(
            f"color:{solid('accent').name() if hit else solid('error').name()}; background:transparent;")
        self.compare_msg.setText(f"✔ Matches the {hit} checksum." if hit
                                 else "✘ Does not match any checksum of this file.")

    # ── scan ──
    def _start_scan(self):
        sig = self._new_sig()
        sig.progress.connect(self._scan_update)
        sig.done.connect(self._scan_update)
        self._pool.start(_Scan(self.paths, sig, self._scan_cancel))
        # only offer Stop once it is clear this is not instant; the timer is
        # a child of the dialog, so it can never fire into a deleted window
        from PyQt6.QtCore import QTimer
        self._stop_timer = QTimer(self)
        self._stop_timer.setSingleShot(True)
        self._stop_timer.timeout.connect(self._maybe_show_stop)
        self._stop_timer.start(700)

    def _maybe_show_stop(self):
        if not self._totals.get("done"):
            self.stop_scan_btn.show()

    def _stop_scan(self):
        self._scan_cancel.set()
        self.stop_scan_btn.setEnabled(False)

    def _scan_update(self, d):
        self._totals = d
        more = "" if d["done"] else "  …"
        self.size_label.setText(_fmt_bytes(d["size"]) + more)
        self.disk_label.setText(human_size(d["disk"]) + more)
        if self.content_label is not None:
            if self.trash_root:
                n = d["files"] + d["dirs"]
                # top-level entries only would need a second count; files+folders
                # inside is the honest total, labelled as contents
                self.content_label.setText(f"{n:,} item" + ("" if n == 1 else "s") + " inside" + more)
            else:
                parts = []
                if d["files"] or not d["dirs"]:
                    parts.append(f"{d['files']:,} file" + ("" if d["files"] == 1 else "s"))
                if d["dirs"]:
                    parts.append(f"{d['dirs']:,} folder" + ("" if d["dirs"] == 1 else "s"))
                self.content_label.setText(", ".join(parts) + more)
        if self.largest_label is not None:
            name, size = d.get("largest", ("", 0))
            self.largest_label.setText(f"{os.path.basename(name)}  ·  {human_size(size)}" if name else "—")
        for p, lab in getattr(self, "_item_size_labels", {}).items():
            if p in d.get("per_root", {}):
                lab.setText(human_size(d["per_root"][p]))
        self.total.setText(human_size(d["size"]) + more)
        if d["done"]:
            self.stop_scan_btn.hide()
            if d.get("cancelled"):
                self.msg.setText("Counting stopped — the total shown is partial.")
                self.total_cap.setText("partial total")
            elif d["errors"]:
                self.msg.setText(f"{d['errors']} item(s) could not be read; the total may be incomplete.")
            if self.trash_root:
                n = d["files"] + d["dirs"]
                self.subtitle.setText(f"{n:,} item" + ("" if n == 1 else "s") + " inside")
            elif self.is_dir:
                self.subtitle.setText(f"Folder  ·  {d['files'] + d['dirs']:,} items inside")
            elif not self.single:
                parts = [_plural(d["files"], "file")]
                if d["dirs"]:
                    parts.append(_plural(d["dirs"], "folder"))
                self.subtitle.setText(", ".join(parts) + " in total")

    # ── actions ──
    def _name_changed(self, text: str):
        cur = os.path.basename(self.paths[0].rstrip("/"))
        self.rename_btn.setEnabled(bool(text.strip()) and text != cur
                                   and "/" not in text and text not in (".", "..")
                                   and not self.name_edit.isReadOnly())

    def _rename(self):
        if not self.rename_btn.isEnabled():
            return
        old = self.paths[0]
        new_name = self.name_edit.text()
        new = os.path.join(os.path.dirname(old), new_name)
        if os.path.lexists(new):
            self.msg.setText(f"“{new_name}” already exists here.")
            return
        ok = False
        try:                                              # through the model, so Undo knows
            fs = self.win.active.fs
            idx = fs.index(old)
            ok = bool(idx.isValid() and fs.setData(idx, new_name, Qt.ItemDataRole.EditRole))
        except AttributeError:
            ok = False
        if not ok:
            try:
                os.rename(old, new)
                ok = True
            except OSError as e:
                self.msg.setText(f"Could not rename: {e}")
                return
        self.paths[0] = new
        self.title.setText(new_name)
        self.rename_btn.setEnabled(False)
        self.msg.setText("Renamed.")

    def _copy_path(self):
        self._copy("\n".join(self.paths), "Path copied." if self.single else "Paths copied.")

    def _show_in_folder(self):
        target = self.paths[0] if self.trash_root else (os.path.dirname(self.paths[0]) or "/")
        try:
            self.win.navigate(target)
            self.close()
        except AttributeError:
            QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def _terminal(self):
        try:
            self.win.open_terminal(self.paths[0])
        except AttributeError:
            self.msg.setText("No terminal available.")

    def _open(self):
        try:
            from dasma.core.opener import open_path
            open_path(self.paths[0])
        except Exception:                                 # noqa: BLE001
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.paths[0]))

    def _open_target(self):
        target = os.path.realpath(self.paths[0])
        if os.path.isdir(target):
            try:
                self.win.navigate(target)
                self.close()
                return
            except AttributeError:
                pass
        try:
            from dasma.core.opener import open_path
            open_path(target)
        except Exception:                                 # noqa: BLE001
            QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def _restore(self):
        fn = self.actions.get("restore")
        if fn is not None:
            fn(list(self.paths))
            self.close()
            return
        try:
            from dasma.core.fileops import restore_from_trash
            dest = restore_from_trash(self.paths[0])
            self.msg.setText(f"Restored to {dest}")
            self.close()
        except Exception as e:                            # noqa: BLE001 - shown to the user
            self.msg.setText(f"Could not restore: {e}")

    def done(self, r):
        self._scan_cancel.set()
        self._hash_cancel.set()
        self._chmod_cancel.set()
        super().done(r)


# ═══════════════════════════ drive / device ════════════════════════════════
class DrivePropertiesDialog(_Card):
    """Properties of a drive or plugged-in device.

    spec: mount path ("/run/media/u/USB", "/"), "unmounted:/dev/sdb1", or
    "gvfsvol:mtp://host/" for a phone.  actions may carry open(path),
    mount(spec, go), unmount(path, eject) and folder_properties(path) —
    wired by the main window to its real mount machinery.  `facts` injects
    a complete probe result (tests / previews); otherwise the drive is
    probed off-thread and the window fills in when lsblk/findmnt answer,
    with capacity shown instantly from statvfs for a mounted drive."""

    def __init__(self, parent, spec: str, label: str = "", actions: dict | None = None,
                 facts: dict | None = None):
        super().__init__(parent, "Drive properties")
        self.spec = spec
        self.actions = actions or {}
        self._label = label
        self.setMinimumSize(500, 480)
        self.resize(540, 680)
        self.facts: dict = dict(facts) if facts else self._instant_facts()
        tile = _Tile(glyph="phone" if spec.startswith("gvfsvol:") else "drive")
        self.icon = tile
        self._root.addWidget(self._header(tile, self._title_text(), self._subtitle_text(),
                                          "", ""))
        self._body_host = QWidget()
        self._body = QVBoxLayout(self._body_host)
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(0)
        page = self._page(self._body_host)
        self._root.addWidget(page, 1)
        self._root.addLayout(self._footer())
        self._render()
        if not facts:
            self._probe()

    def _instant_facts(self) -> dict:
        if self.spec.startswith("gvfsvol:"):
            return {"state": "phone", "uri": self.spec[len("gvfsvol:"):]}
        if self.spec.startswith("unmounted:") or self.spec.startswith("/dev/"):
            dev = self.spec[len("unmounted:"):] if self.spec.startswith("unmounted:") else self.spec
            return {"state": "unmounted", "device": dev}
        facts = {"state": "mounted", "mountpoint": self.spec}
        try:
            v = os.statvfs(self.spec)
            facts.update(usage_numbers(v.f_blocks * v.f_frsize, v.f_bfree * v.f_frsize,
                                       v.f_bavail * v.f_frsize))
        except OSError:
            pass
        si = QStorageInfo(self.spec)
        if si.isValid():
            if si.name().strip():
                facts["label"] = si.name().strip()
            fstype = bytes(si.fileSystemType()).decode(errors="replace")
            if fstype:
                facts["fstype"] = fstype
            device = bytes(si.device()).decode(errors="replace")
            if device:
                facts["device"] = _clean_source(device)
            if si.rootPath():
                facts["mountpoint"] = si.rootPath()
        return facts

    def _probe(self):
        self.msg.setText("Reading drive…")
        sig = self._new_sig()
        sig.done.connect(self._probe_done)
        spec = self.spec
        self._pool.start(_Job(lambda: probe_drive(spec), sig))

    def _probe_done(self, d):
        if "error" in d:
            self.msg.setText(f"Could not read the drive: {d['error']}")
            return
        merged = dict(self.facts)
        merged.update({k: v for k, v in d["result"].items() if v not in (None, "")})
        self.facts = merged
        self.msg.setText("")
        self._render()

    def refresh(self):
        self._probe()

    def _title_text(self) -> str:
        f = self.facts
        if f.get("label"):
            return f["label"]
        if self._label:
            return self._label
        mnt = f.get("mountpoint", "")
        if mnt == "/":
            return "System"
        if mnt:
            return os.path.basename(mnt.rstrip("/")) or mnt
        if f.get("device"):
            return os.path.basename(f["device"])
        return "Device"

    def _subtitle_text(self) -> str:
        f = self.facts
        state = {"mounted": "Mounted", "unmounted": "Plugged in, not mounted",
                 "phone": "Phone / camera"}.get(f.get("state", ""), "")
        bits = [state, f.get("fstype", ""), f.get("device", "")]
        return "  ·  ".join(b for b in bits if b)

    def _render(self):
        _clear_layout(self._body)
        self._row_values = {}
        f = self.facts
        self.title.setText(self._title_text())
        self.subtitle.setText(self._subtitle_text())
        widgets: list[QWidget] = []
        total = f.get("total") or f.get("partition_size") or 0
        if f.get("total"):
            self.total.setText(human_size(f["total"]))
            self.total_cap.setText("capacity")
            widgets.append(self._usage_card())
        elif total:
            self.total.setText(human_size(total))
            self.total_cap.setText("capacity")
            cv, card = self._card("Storage")
            note = QLabel("Mount the drive to see how much space is used and free.")
            note.setObjectName("propSub")
            note.setFont(body_font(12, 400))
            note.setWordWrap(True)
            cv.addWidget(note)
            widgets.append(card)
        else:
            self.total.setText("")
            self.total_cap.setText("")
        widgets.append(self._facts_card())
        widgets.append(self._drive_actions())
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        for w in widgets:
            v.addWidget(w)
        self._body.addWidget(inner)

    def _usage_card(self) -> QWidget:
        f = self.facts
        nums = usage_numbers(f.get("total", 0), f.get("free", 0), f.get("available", 0))
        cv, card = self._card("Storage")
        head = QHBoxLayout()
        pct = QLabel(f"{nums['pct']:.0f}%")
        pct.setFont(display_font(30, 600))
        head.addWidget(pct)
        cap = QLabel("used")
        cap.setObjectName("propSub")
        cap.setFont(body_font(12, 400))
        head.addWidget(cap, 0, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        free = QLabel(f"{human_size(nums['available'])} free")
        free.setFont(display_font(16, 600))
        head.addWidget(free, 0, Qt.AlignmentFlag.AlignBottom)
        cv.addLayout(head)
        self.usage_bar = _UsageBar(nums["pct"] / 100, height=12)
        cv.addWidget(self.usage_bar)
        stats, labels = self._stat_row([
            ("Used", human_size(nums["used"])),
            ("Free", human_size(nums["available"])),
            ("Capacity", human_size(nums["total"])),
        ])
        self._stat_labels = labels
        cv.addWidget(stats)
        if nums["reserved"] > max(1, nums["total"] // 200):
            note = QLabel(f"{human_size(nums['reserved'])} is reserved for the system "
                          "and cannot be used by your files.")
            note.setObjectName("propSub")
            note.setFont(body_font(11, 400))
            note.setWordWrap(True)
            cv.addWidget(note)
        return card

    def _facts_card(self) -> QWidget:
        f = self.facts
        cv, card = self._card("Drive")
        rows: list[tuple[str, str, str | None]] = []
        if f.get("label"):
            rows.append(("Label", f["label"], None))
        if f.get("fstype"):
            rows.append(("File system", f["fstype"], None))
        if f.get("device"):
            rows.append(("Device", f["device"], f["device"]))
        model = " ".join(x for x in (f.get("vendor", ""), f.get("model", "")) if x).strip()
        if model:
            rows.append(("Model", model, None))
        conn = []
        if f.get("tran"):
            conn.append({"usb": "USB", "sata": "SATA", "nvme": "NVMe", "ata": "ATA"}.get(
                f["tran"].lower(), f["tran"].upper()))
        if f.get("removable"):
            conn.append("removable")
        if f.get("rotational") is not None:
            conn.append("hard disk" if f["rotational"] else "SSD")
        if conn:
            rows.append(("Connection", "  ·  ".join(conn), None))
        if f.get("partition_size") and f.get("total") \
                and abs(f["partition_size"] - f["total"]) > f["total"] // 50:
            rows.append(("Partition", _fmt_bytes(f["partition_size"]), None))
        if f.get("uuid"):
            rows.append(("UUID", f["uuid"], f["uuid"]))
        if f.get("serial"):
            rows.append(("Serial", f["serial"], None))
        if f.get("mountpoint"):
            rows.append(("Mounted at", f["mountpoint"], f["mountpoint"]))
        if f.get("uri"):
            rows.append(("Address", f["uri"], f["uri"]))
        if f.get("state") == "unmounted":
            rows.append(("State", "Plugged in, not mounted", None))
        if f.get("options"):
            rows.append(("Mount options", _short_options(f["options"]), f["options"]))
        if not rows:
            rows.append(("State", "No details reported for this device.", None))
        for key, value, copy_text in rows:
            self._kv(cv, key, value, mono=key in ("UUID", "Device"), copy_text=copy_text)
        return card

    def _drive_actions(self) -> QWidget:
        f = self.facts
        buttons: list[QPushButton] = []
        mounted = f.get("state") == "mounted" and f.get("mountpoint")
        if mounted:
            mnt = f["mountpoint"]
            buttons.append(self._button("Open", lambda: self._act("open", mnt), "open"))
            buttons.append(self._button("Copy path",
                                        lambda: self._copy(mnt, "Mount path copied."), "copy"))
            buttons.append(self._button("Folder properties",
                                        lambda: self._act("folder_properties", mnt), "folder"))
        elif f.get("state") in ("unmounted", "phone"):
            buttons.append(self._button("Mount and open",
                                        lambda: self._act("mount", self.spec, True), "drive"))
            buttons.append(self._button("Mount only",
                                        lambda: self._act("mount", self.spec, False), "drive"))
        buttons.append(self._button("Refresh", self.refresh, "refresh"))
        if mounted and f["mountpoint"] != "/":
            self.unmount_btn = self._button(
                "Unmount", lambda: self._act("unmount", f["mountpoint"], False), "eject")
            buttons.append(self.unmount_btn)
            self.eject_btn = pill_button("Eject", "danger_text")
            self.eject_btn.clicked.connect(
                lambda _=False: self._act("unmount", f["mountpoint"], True))
            buttons.append(self.eject_btn)
        return self._action_grid(buttons, cols=3)

    def _act(self, name: str, *args):
        fn = self.actions.get(name)
        if fn is not None:
            fn(*args)
            if name in ("open", "mount", "unmount", "folder_properties"):
                self.close()
            return
        # sensible fallbacks when no window wired the action
        if name == "open":
            try:
                self.win.navigate(args[0])
            except AttributeError:
                QDesktopServices.openUrl(QUrl.fromLocalFile(args[0]))
            self.close()
        elif name == "folder_properties":
            dlg = PropertiesDialog(self.win, [args[0]], actions=self.actions)
            dlg.show()
            dlg.raise_()
            self._folder_dlg = dlg
            self.close()
        else:
            self.msg.setText("Mounting is handled from the Places sidebar.")


# ═══════════════════════════ archive ═══════════════════════════════════════
class ArchivePropertiesDialog(_Card):
    """Archive / archive-entry properties: format, entries, sizes, ratio.
    The listing is read off the UI thread when it is not already cached."""

    def __init__(self, parent, archive: str, inner: str = "", actions: dict | None = None):
        super().__init__(parent, "Properties")
        self.archive, self.inner = archive, inner
        self.actions = actions or {}
        self.setMinimumSize(480, 420)
        self.resize(540, 640)
        from dasma.core import archives
        title = Path(inner).name if inner else Path(archive).name
        self.icon = _Tile(glyph="archive")
        self._root.addWidget(self._header(self.icon, title, "Archive  ·  read-only", "", ""))
        self._body_host = QWidget()
        self._body = QVBoxLayout(self._body_host)
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(0)
        self._root.addWidget(self._page(self._body_host), 1)
        self._root.addLayout(self._footer())
        self._render_loading()
        info = archives.cached_info(archive)
        if info is not None:
            self._fill(info)
        else:
            sig = self._new_sig()
            sig.done.connect(self._listed)
            self._pool.start(_Job(lambda: archives.list_archive(archive), sig))

    def _set_body(self, widgets: list[QWidget]):
        _clear_layout(self._body)
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        for w in widgets:
            v.addWidget(w)
        self._body.addWidget(inner)

    def _render_loading(self):
        from dasma.core import archives
        cv, card = self._card("Archive")
        self._kv(cv, "Location", archives.virtual_path(self.archive, self.inner),
                 copy_text=archives.virtual_path(self.archive, self.inner))
        wait = QLabel("Reading archive…")
        wait.setObjectName("propSub")
        wait.setFont(body_font(12, 400))
        cv.addWidget(wait)
        self._set_body([card])

    def _listed(self, d):
        if "error" in d:
            self.subtitle.setText("Archive — can't open")
            cv, card = self._card("Archive")
            self._kv(cv, "Location", self.archive, copy_text=self.archive)
            self._kv(cv, "Problem", d["error"])
            self._set_body([card, self._archive_actions()])
        else:
            self._fill(d["result"])

    def _fill(self, info):
        from dasma.core import archives
        self._info = info
        widgets: list[QWidget] = []
        entry = info.entry(self.inner) if self.inner else None
        if self.inner:
            kind = "Folder" if (entry and entry.is_dir) else "File"
            self.subtitle.setText(f"{kind} inside {Path(self.archive).name}  ·  read-only")
            if entry is not None and entry.size >= 0:
                self.total.setText(human_size(entry.size))
                self.total_cap.setText("entry size")
        else:
            self.subtitle.setText(f"{info.format} archive  ·  read-only")
            self.total.setText(human_size(info.total_size) if info.total_size else human_size(info.archive_size))
            self.total_cap.setText("uncompressed" if info.total_size else "archive size")
        # hero stats + stored-vs-uncompressed bar
        cv, hero = self._card(None)
        stats, _labels = self._stat_row([
            ("Items", f"{info.file_count + info.dir_count:,}"),
            ("Archive", human_size(info.archive_size)),
            ("Uncompressed", human_size(info.total_size) if info.total_size else "—"),
        ])
        cv.addWidget(stats)
        if info.total_size:
            frac = min(1.0, info.archive_size / info.total_size) if info.total_size else 0
            self.ratio_bar = _UsageBar(frac, height=10)
            cv.addWidget(self.ratio_bar)
            cap = QLabel(f"Stored at {frac * 100:.0f}% of the original size"
                         + (f"  ·  {info.ratio:.1f}× expansion" if info.ratio else ""))
            cap.setObjectName("propSub")
            cap.setFont(body_font(12, 400))
            cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cv.addWidget(cap)
        widgets.append(hero)
        cv2, card = self._card("Archive")
        self._kv(cv2, "Location", archives.virtual_path(self.archive, self.inner),
                 copy_text=archives.virtual_path(self.archive, self.inner))
        self._kv(cv2, "Format", info.format)
        self._kv(cv2, "Contents", f"{_plural(info.file_count, 'file')}, {_plural(info.dir_count, 'folder')}")
        self._kv(cv2, "Archive size", _fmt_bytes(info.archive_size))
        if info.total_size:
            self._kv(cv2, "Uncompressed", _fmt_bytes(info.total_size))
        if info.encrypted:
            self._kv(cv2, "Password", "Password-protected")
        for w in info.warnings:
            self._kv(cv2, "Note", w)
        widgets.append(card)
        if self.inner and entry is not None:
            cv3, ecard = self._card("Entry")
            self._kv(cv3, "Kind", {"file": "File", "dir": "Folder", "symlink": "Symbolic link",
                                   "hardlink": "Hard link"}.get(entry.kind, entry.kind))
            if entry.size >= 0:
                self._kv(cv3, "Entry size", _fmt_bytes(entry.size))
            if entry.compressed >= 0:
                self._kv(cv3, "Stored size", _fmt_bytes(entry.compressed))
            if entry.mtime:
                self._kv(cv3, "Modified", _date_str(entry.mtime))
            if entry.mode:
                self._kv(cv3, "Permissions",
                         f"{stat.filemode(stat.S_IFREG | entry.mode)[1:]}  ({entry.mode & 0o7777:03o})",
                         mono=True)
            if entry.linkname:
                self._kv(cv3, "Points to", entry.linkname)
            if entry.unsafe:
                self._kv(cv3, "Safety", "Unsafe path — will never be extracted")
            widgets.append(ecard)
        widgets.append(self._archive_actions())
        self._set_body(widgets)

    def _archive_actions(self) -> QWidget:
        from dasma.core import archives
        vpath = archives.virtual_path(self.archive, self.inner)
        buttons = [
            self._button("Copy path", lambda: self._copy(vpath, "Path copied."), "copy"),
            self._button("Show in folder", self._show_in_folder, "folder"),
            self._button("Open archive", self._open_archive, "archive"),
        ]
        if not self.inner and self.actions.get("extract") is not None:
            buttons.append(self._button("Extract here", self._extract, "download"))
        return self._action_grid(buttons, cols=2 if len(buttons) == 4 else 3)

    def _show_in_folder(self):
        target = os.path.dirname(self.archive) or "/"
        try:
            self.win.navigate(target)
            self.close()
        except AttributeError:
            QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def _open_archive(self):
        from dasma.core import archives
        target = archives.virtual_path(self.archive, self.inner if self.inner else "")
        # opening an entry means opening its folder inside the archive
        if self.inner and not (getattr(self, "_info", None) and self._info.is_dir(self.inner)):
            target = archives.virtual_path(self.archive, os.path.dirname(self.inner))
        try:
            self.win.navigate(target)
            self.close()
        except AttributeError:
            self.msg.setText("Open the archive from the main window.")

    def _extract(self):
        fn = self.actions.get("extract")
        if fn is not None:
            fn(self.archive)
            self.close()
