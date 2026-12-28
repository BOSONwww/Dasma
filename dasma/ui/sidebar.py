"""The left panel: Places, devices, Trash, Tools entry.

Contains: Sidebar (list + drag & drop + user-added places; layout follows the theme: width, side, row height),
SidebarDelegate (how a row is painted), PLACE_MIME (drag type for re-ordering places),
scan_devices() (the computer's drives + plugged-in USB drives / phones, in a background thread).
Send this file for: anything in the left panel.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import unquote

from PyQt6.QtCore import (
    QMimeData, QObject, QPoint, QPointF, QRectF, QRunnable, QSettings, QSize, QStandardPaths,
    QStorageInfo, QThreadPool, QTimer, Qt, pyqtSignal,
)
from PyQt6.QtGui import QColor, QCursor, QDrag, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QListWidget, QListWidgetItem, QStyle,
    QStyledItemDelegate,
)

from dasma.core.fileops import trash_dir
from dasma.files.archive_model import archive_mime_paths
from dasma.style.icons import mat
from dasma.style import expressive as ex
from dasma.style.theme import body_font, col, display_font, theme, ui_font
from dasma.widgets.scroll import SmoothScroll


SEP = "__sep__"
SECTION = "__section__"
TOOLS_PATH = "__tools__"
PLACE_MIME = "application/x-dasma-place"
CUSTOM_ROLE = Qt.ItemDataRole.UserRole + 3
USAGE_ROLE = Qt.ItemDataRole.UserRole + 4        # drives: fraction of the disk that is full (0..1)
# (3.2: no logo header — deleted at the user's request; drive warning colours
# come from theme roles, never hardcoded hex, so they match any matugen palette.)


def _corner_path(rect: QRectF, tl: float, tr: float, br: float, bl: float) -> QPainterPath:
    """A rectangle with a separate radius per corner (Material 3 Expressive segmented containers)."""
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    tl, tr, br, bl = (max(0.0, min(v, h / 2, w / 2)) for v in (tl, tr, br, bl))
    path = QPainterPath()
    path.moveTo(x + tl, y)
    path.lineTo(x + w - tr, y)
    path.arcTo(x + w - 2 * tr, y, 2 * tr, 2 * tr, 90, -90)
    path.lineTo(x + w, y + h - br)
    path.arcTo(x + w - 2 * br, y + h - 2 * br, 2 * br, 2 * br, 0, -90)
    path.lineTo(x + bl, y + h)
    path.arcTo(x, y + h - 2 * bl, 2 * bl, 2 * bl, 270, -90)
    path.lineTo(x, y + tl)
    path.arcTo(x, y, 2 * tl, 2 * tl, 180, -90)
    path.closeSubpath()
    return path


class SidebarDelegate(QStyledItemDelegate):
    """Expressive places (3.3.0): selected = full pill in primaryContainer
    with a CIRCLE icon chip — chip shape and selection shape finally agree
    (the square chip inside a round selection was the user's complaint).
    Drives are tonal cards with wavy usage + %."""
    ROW = 44

    def sizeHint(self, option, index):
        if index.data(Qt.ItemDataRole.UserRole) == SEP:
            return QSize(option.rect.width(), 10)
        if index.data(Qt.ItemDataRole.UserRole) == SECTION:
            return QSize(option.rect.width(), 32)
        h = theme.d["row_h"]
        if index.data(USAGE_ROLE) is not None:
            h = max(h, 56)
        return QSize(option.rect.width(), h)

    def paint(self, p, option, index):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = index.data(Qt.ItemDataRole.UserRole)
        r = QRectF(option.rect)
        if path and path == getattr(option.widget, "drag_src", None):
            p.setOpacity(0.3)
        if path == SEP:
            p.restore()
            return
        if path == SECTION:
            if r.width() < 92:      # icon rail: no clipped "PLACE" (D8)
                p.restore()
                return
            p.setFont(body_font(11, 500))
            p.setPen(col("fg_dim"))
            p.drawText(QRectF(r.left() + 16, r.top() + 6, r.width() - 24, 20),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       (index.data(Qt.ItemDataRole.DisplayRole) or "").upper())
            p.restore()
            return
        if option.widget is not None:
            r.setWidth(min(r.width(), option.widget.viewport().width()))
        sel = bool(option.state & QStyle.StateFlag.State_Selected)
        hov = bool(option.state & QStyle.StateFlag.State_MouseOver)
        drop = getattr(option.widget, "drop_row", -1) == index.row()
        used = index.data(USAGE_ROLE)
        rr = r.adjusted(8, 2, -8, -2)
        narrow = (option.widget.viewport().width() if option.widget is not None else rr.width()) < 92
        if used is not None:                       # drive card
            ex.fill(p, ex.corner_path(rr, 20, 20, 20, 20),
                    col("primary_container") if sel else col("surface_container"))
            fg = col("on_primary_container") if sel else col("on_surface")
        elif sel or drop:
            # Full pill selection (primaryContainer, like Flux)
            ex.fill(p, ex.pill_path(rr),
                    col("primary") if drop else col("primary_container"))
            fg = col("on_primary") if drop else col("on_primary_container")
        elif hov:
            ex.fill(p, ex.pill_path(rr), col("surface_container"))
            fg = col("on_surface")
        else:
            fg = col("fg")
        if option.state & QStyle.StateFlag.State_HasFocus:
            # keyboard cursor in Places: soft Material ring on the pill
            ring = col("primary"); ring.setAlphaF(0.8)
            p.setPen(QPen(ring, 2.0)); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rr.adjusted(1, 1, -1, -1),
                              rr.height() / 2, rr.height() / 2)
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if narrow:
            chip = QRectF(rr.center().x() - 17, rr.center().y() - 17, 34, 34)
            if sel:
                ex.fill(p, ex.pill_path(chip), col("primary"))   # circle, like the pill
                p.drawPixmap(QPointF(chip.center().x() - 10, chip.center().y() - 10),
                             mat(icon, col("on_primary"), 20))
            else:
                p.drawPixmap(QPointF(rr.center().x() - 10, rr.center().y() - 10), mat(icon, fg, 20))
            p.restore()
            return
        # Icon chip: a CIRCLE concentric with the pill selection (3.3.0 fix
        # for "square icon, round selection = ugly").  Selected chip is
        # primary/onPrimary; quiet chip surfaceContainerHigh.  Trash keeps
        # only an error-tinted glyph, never a red block.
        chip_y = rr.top() + (10 if used is not None else (rr.height() - 32) / 2)
        chip = QRectF(rr.left() + 5, chip_y, 32, 32)
        if sel:
            ex.fill(p, ex.pill_path(chip), col("primary"))
            glyph = col("on_primary")
        else:
            ex.fill(p, ex.pill_path(chip), col("surface_high"))
            glyph = col("error") if str(icon) == "trash" else col("on_surface_variant")
        p.drawPixmap(QPointF(chip.center().x() - 10, chip.center().y() - 10), mat(icon, glyph, 20))
        tx = chip.right() + 10
        name = index.data(Qt.ItemDataRole.DisplayRole) or ""
        if used is not None and name.islower():
            name = name.title()          # mount names read as places, not paths (D27)
        if used is not None:
            font = body_font(13, 500)
            p.setFont(font)
            p.setPen(fg)
            pct = f"{used * 100:.0f}%"
            p.drawText(QRectF(tx, rr.top() + 7, rr.right() - tx - 52, 20),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       QFontMetrics(font).elidedText(name, Qt.TextElideMode.ElideRight,
                                                     int(rr.right() - tx - 56)))
            p.setFont(display_font(16, 600))
            # toned error (error mixed into its container), not saturated red (D27)
            from dasma.style.theme import mix as _mix
            p.setPen(_mix(col("error"), col("error_container"), 0.45) if used >= 0.9 else fg)
            p.drawText(QRectF(rr.right() - 52, rr.top() + 5, 42, 22),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, pct)
            bar = QRectF(tx, rr.bottom() - 14, rr.right() - tx - 12, 10)
            # theme roles only: accent normally, tertiary when filling up,
            # error when nearly full — all from the user's palette.
            from dasma.style.theme import mix as _mix
            fill = (_mix(col("error"), col("error_container"), 0.45) if used >= 0.9
                    else col("tertiary") if used >= 0.75 else col("accent"))
            ex.draw_wavy_progress(p, bar, float(used), fill,
                                  col("surface_highest"), width=4.0)
        else:
            font = body_font(14, 500 if sel else 400)
            p.setFont(font)
            p.setPen(fg)
            text = QFontMetrics(font).elidedText(name, Qt.TextElideMode.ElideRight,
                                                 int(rr.right() - tx - 10))
            p.drawText(QRectF(tx, rr.top(), rr.right() - tx, rr.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        p.restore()


UNMOUNTED = "unmounted:"        # a plugged-in drive that is not mounted yet: "unmounted:/dev/sdb1"
GVFS_VOLUME = "gvfsvol:"        # a phone / camera that is plugged in but not opened yet: "gvfsvol:mtp://host/"
_SKIP_FS = {"swap", "crypto_LUKS", "LVM2_member", "linux_raid_member", "zfs_member", "isw_raid_member"}
_GIO_TTL = 20.0                 # seconds a `gio mount -li` result is reused (that call is slow, ~0.5 s)
_gio_cache: tuple[float, list] | None = None


def _removable_drives() -> list[tuple[str, str, str]] | None:
    """Plugged-in USB sticks / SD cards / external disks that are NOT mounted yet.  None = lsblk missing."""
    if not shutil.which("lsblk"):
        return None
    try:
        r = subprocess.run(["lsblk", "-rnbo", "PATH,TYPE,RM,HOTPLUG,TRAN,MOUNTPOINT,LABEL,SIZE,FSTYPE,PKNAME"],
                           capture_output=True, text=True, timeout=4)
    except Exception:  # noqa: BLE001
        return None
    rows = []
    for line in r.stdout.splitlines():
        f = [c.replace("\\x20", " ") for c in line.split(" ")]
        if len(f) == 10:
            rows.append(f)
    ext = {}                                                      # disk name -> is it a removable / USB / hot-plug disk?
    for f in rows:
        if f[1] == "disk":
            ext[os.path.basename(f[0])] = f[2] == "1" or f[3] == "1" or f[4] == "usb"
    out = []
    for path, typ, _rm, _hp, _tran, mnt, label, size, fs, pk in rows:
        if typ not in ("part", "disk") or not fs or fs in _SKIP_FS or not size.isdigit() or int(size) < 2**23:
            continue
        if not ext.get(pk if typ == "part" else os.path.basename(path), False):
            continue
        if not mnt:                                               # mounted ones come from the mount table (scan_devices)
            out.append((label.strip() or f"{int(size) / 2**30:.1f} GiB", UNMOUNTED + path, "drive"))
    return out


def _invalidate_gio_cache():
    """Force the next scan to run `gio mount -li` again (a device was plugged in / mounted)."""
    global _gio_cache
    _gio_cache = None


def _gio_phones_raw() -> list[tuple[str, str]]:
    """(name, activation_root uri) of every gvfs volume (mtp / gphoto2), cached for a short while.

    `gio mount -li` takes ~0.5 s because it probes every volume (network, MTP, …); the sidebar rescans
    every 4 s, so calling it every time spawned two processes and ~0.5 s of work four times a minute for
    nothing.  The result is cached for _GIO_TTL seconds, so it runs at most once every 15 s."""
    global _gio_cache
    now = time.monotonic()
    if _gio_cache is not None and now - _gio_cache[0] < _GIO_TTL:
        return _gio_cache[1]
    if not shutil.which("gio"):
        _gio_cache = (now, [])
        return []
    try:
        r = subprocess.run(["gio", "mount", "-li"], capture_output=True, text=True, timeout=4)
    except Exception:  # noqa: BLE001
        return _gio_cache[1] if _gio_cache else []
    out, name = [], ""
    for line in r.stdout.splitlines():
        m = re.match(r"\s*Volume\(\d+\):\s*(.*)", line)
        if m:
            name = m.group(1).strip()
        m = re.search(r"activation_root=((?:mtp|gphoto2)://[^\s/]+/?)", line)
        if m:
            out.append((name, m.group(1)))
    _gio_cache = (now, out)
    return out


def _gio_phones(mounted_hosts: set[str]) -> list[tuple[str, str, str]]:
    """Phones / cameras that are plugged in but not opened yet (gvfs offers them as volumes, e.g. mtp://host/)."""
    out = []
    for name, uri in _gio_phones_raw():
        host = unquote(uri.split("://", 1)[1]).strip("/")
        if host not in mounted_hosts:
            out.append((name or host.replace("_", " "), GVFS_VOLUME + uri, "phone"))
    return out


def scan_devices() -> list[tuple[str, str, str]]:
    """The computer's own drives (mounted), plus what is plugged in right now: USB sticks / SD cards / external disks
    that are not mounted yet, and phones (gvfs).  Anything not connected is not listed.  Can block on dead mounts →
    run off the GUI thread."""
    seen = {}
    for v in QStorageInfo.mountedVolumes():
        if not (v.isValid() and v.isReady()) or v.bytesTotal() < 2**28:
            continue
        dev = bytes(v.device()).decode(errors="ignore")
        root = v.rootPath()
        if not dev.startswith("/dev/") or dev.startswith("/dev/loop") or dev.startswith("/dev/zram"):
            continue
        if root.startswith(("/boot", "/efi", "/var/lib", "/snap", "/run/host")):
            continue
        if dev in seen and len(root) >= len(seen[dev][1]):
            continue
        label = v.name().strip() if hasattr(v, "name") else ""
        seen[dev] = (label or ("System" if root == "/" else Path(root).name or root), root, "drive")
    out = list(seen.values())
    out.extend(_removable_drives() or [])
    hosts = set()
    gv = Path(f"/run/user/{os.getuid()}/gvfs")
    if gv.is_dir():
        for d in sorted(gv.iterdir()):
            m = re.search(r"host=([^,]+)", d.name)
            if not m:
                continue
            raw = unquote(m.group(1))
            hosts.add(raw)
            name = re.sub(r"_[0-9A-Za-z]{8,}$", "", raw).replace("_", " ")
            out.append((name, str(d), "phone"))
    out.extend(_gio_phones(hosts))
    return out


class _ScanSignals(QObject):
    done = pyqtSignal(object)


def scan_usage(devs) -> dict[str, tuple[int, int]]:
    """{drive root: (bytes total, bytes free)} for the drives in `devs` (blocking, so it runs in the scan thread)."""
    out = {}
    for _name, root, kind in devs:
        if kind != "drive":
            continue
        v = QStorageInfo(root)
        if v.isValid() and v.bytesTotal() > 0:
            out[root] = (v.bytesTotal(), v.bytesAvailable())
    return out


_FULL_SCAN_EVERY = 20.0        # s: a full device scan (lsblk + gio, 2-4 child processes) at least this often


def _device_signature() -> tuple:
    """Cheap fingerprint of 'what is plugged in / mounted' (a few stat calls and one read, no child process).  It
    changes when a drive or phone is plugged, unplugged, mounted or unmounted; only then is the expensive scan run
    (before: every 4 seconds, for ever)."""
    parts: list = []
    try:
        with open("/proc/self/mountinfo", "rb") as f:
            parts.append(hash(f.read()))
    except OSError:
        parts.append(0)
    dirs = ["/dev/disk/by-id", "/dev/disk/by-uuid", "/dev/disk/by-label", "/dev/disk/by-path",
            f"/run/user/{os.getuid()}/gvfs", "/run/media", "/media", "/dev/bus/usb"]
    try:
        dirs += ["/dev/bus/usb/" + d for d in os.listdir("/dev/bus/usb")[:16]]
    except OSError:
        pass
    for d in dirs:
        try:
            parts.append((d, os.stat(d).st_mtime_ns))
        except OSError:
            parts.append((d, 0))
    return tuple(parts)


class _ScanJob(QRunnable):
    def __init__(self, custom: list[str], signals: _ScanSignals):
        super().__init__()
        self.custom, self.signals = custom, signals

    def run(self):
        try:
            sig = _device_signature()
            cache = getattr(self.signals, "cache", None)               # (signature, devices, when) of the last full scan
            if cache and cache[0] == sig and time.monotonic() - cache[2] < _FULL_SCAN_EVERY:
                devs = cache[1]                                         # nothing was plugged / mounted: no lsblk / gio
            else:
                devs = scan_devices()
                self.signals.cache = (sig, devs, time.monotonic())
            res = (devs, [p for p in self.custom if os.path.isdir(p)], scan_usage(devs))
        except Exception:
            res = None
        try:
            self.signals.done.emit(res)
        except RuntimeError:                      # the window closed while the scan was running
            pass


class Sidebar(SmoothScroll, QListWidget):
    navigate = pyqtSignal(str)
    context_requested = pyqtSignal(str, bool, QPoint)   # path, user-added?, global pos
    files_dropped = pyqtSignal(list, str, bool)         # paths, destination folder, copy?
    message = pyqtSignal(str)
    tools_requested = pyqtSignal()
    new_tab_requested = pyqtSignal(str)                 # middle click on a place
    zoom_requested = pyqtSignal(int)                    # Ctrl + wheel over Places: row height
    mount_requested = pyqtSignal(str)                   # a plugged-in drive / phone that still has to be mounted

    def __init__(self, settings: QSettings):
        super().__init__()
        self.settings = settings
        self.custom: list[str] = self._load_custom()
        self.devs: list[tuple[str, str, str]] = []
        self.usage: dict[str, tuple[int, int]] = {}
        self._exist: set[str] | None = None     # None until the first background scan
        self._sig = None
        self._scanning = False
        self.current: str | None = None
        self.show_devices = True                # Settings ▸ Appearance ▸ Sidebar
        self.drop_row = -1
        self.order: list[str] = self._load_order()      # saved order of all places (built-in + added)
        self.drag_src: str | None = None
        self._press = None
        self._trash_path: str | None = None
        self._hint = None            # (kind, text, ok, cursor pos) while dragging over us
        self._known: set[str] = set()
        self._drag_dirs: list[str] = []
        self.setItemDelegate(SidebarDelegate(self))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet("background:transparent;")
        self.setMouseTracking(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        # TabFocus only (4.8 BUG-6): Places is reachable by keyboard
        # (Tab in, arrows move, Enter/Space opens), while a mouse click
        # never steals focus from the file view.
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._ctx)
        self.itemClicked.connect(self._clicked)
        self.itemActivated.connect(self._clicked)
        theme.changed.connect(self.viewport().update)
        self._smooth_init()
        self._scan_sig = _ScanSignals()
        self._scan_sig.done.connect(self._scan_done)
        self._populate()      # instant: standard places + pinned folders
        # Defer the first scan until the event loop runs (i.e. after the window is shown), so startup
        # is not slowed down by the device probe. Parented to self so it dies with the sidebar.
        self._first_scan = QTimer(self)
        self._first_scan.setSingleShot(True)
        self._first_scan.timeout.connect(self.scan)
        self._first_scan.start(0)
        t = QTimer(self)
        t.timeout.connect(self.scan)
        t.start(4000)

    # ── data ────────────────────────────────────────────────────────────────
    def _load_custom(self) -> list[str]:
        try:
            v = json.loads(self.settings.value("places", "[]"))
            return [p for p in v if isinstance(p, str)]
        except Exception:
            return []

    def _save_custom(self):
        self.settings.setValue("places", json.dumps(self.custom))

    def _load_order(self) -> list[str]:
        try:
            v = json.loads(self.settings.value("places_order", "[]"))
            return [p for p in v if isinstance(p, str)]
        except Exception:
            return []

    def _save_order(self):
        self.settings.setValue("places_order", json.dumps(self.order))

    def _main_rows(self) -> list[int]:
        """Rows of the places that can be re-ordered (not Tools, separators or drives)."""
        dev = {p for _, p, _ in self.devs}
        out = []
        for i in range(self.count()):
            p = self.item(i).data(Qt.ItemDataRole.UserRole)
            if p and p not in (SEP, SECTION, TOOLS_PATH) and p not in dev:
                out.append(i)
        return out

    def _current_order(self) -> list[str]:
        return [self.item(r).data(Qt.ItemDataRole.UserRole) for r in self._main_rows()]

    def _name_of(self, path: str) -> str:
        for i in range(self.count()):
            if self.item(i).data(Qt.ItemDataRole.UserRole) == path:
                return self.item(i).text()
        return Path(path).name or path

    def _places(self):
        sp = QStandardPaths
        home = str(Path.home())

        names = {sp.StandardLocation.DownloadLocation: "Downloads", sp.StandardLocation.PicturesLocation: "Pictures",
                 sp.StandardLocation.MoviesLocation: "Videos", sp.StandardLocation.DocumentsLocation: "Documents",
                 sp.StandardLocation.MusicLocation: "Music"}

        def loc(l):
            p = sp.writableLocation(l)
            if not p or os.path.abspath(p) == home:        # unset, or "disabled" (= $HOME) in user-dirs.dirs
                p = os.path.join(home, names.get(l, ""))
            return p
        return [
            ("Home", "home", home),
            ("Download", "download", loc(sp.StandardLocation.DownloadLocation)),
            ("Pictures", "pictures", loc(sp.StandardLocation.PicturesLocation)),
            ("Videos", "videos", loc(sp.StandardLocation.MoviesLocation)),
            ("Documents", "documents", loc(sp.StandardLocation.DocumentsLocation)),
            ("Music", "music", loc(sp.StandardLocation.MusicLocation)),
        ]

    def _trash(self):
        t = trash_dir() / "files"
        t.mkdir(parents=True, exist_ok=True)
        return ("Trash", "trash", str(t))

    # ── user-added places ───────────────────────────────────────────────────
    def add_place(self, path: str, index: int | None = None) -> str:
        """Pin a folder.  `index` = position among the places (None = just above Trash)."""
        path = os.path.abspath(path)
        if not os.path.isdir(path):
            return "Only folders can be added to Places"
        builtin = {p for _, _, p in self._places()} | {self._trash()[2]}
        if path in self.custom or path in builtin:
            return "Already in Places"
        self.custom.append(path)
        self._save_custom()
        if self._exist is not None:
            self._exist.add(path)
        order = self._current_order()
        if index is None:
            index = order.index(self._trash_path) if self._trash_path in order else len(order)
        order.insert(max(0, min(index, len(order))), path)
        self.order = order
        self._save_order()
        self._sig = None
        self._populate()
        return f"Added “{Path(path).name or path}” to Places"

    def remove_place(self, path: str):
        if path in self.custom:
            self.custom.remove(path)
            self._save_custom()
            if path in self.order:
                self.order.remove(path)
                self._save_order()
            self._populate()

    # ── building the list ───────────────────────────────────────────────────
    def rebuild(self, force=False):
        if force:
            self._sig = None
            _invalidate_gio_cache()          # a just-mounted device must show up at once, not after the cache TTL
        self._populate()
        self.scan()

    def _populate(self):
        base, trash = self._places(), self._trash()
        custom = [(Path(p).name or p, "folder", p) for p in self.custom
                  if self._exist is None or p in self._exist]
        main = ([(n, i, p, False) for n, i, p in base] + [(n, i, p, True) for n, i, p in custom]
                + [(*trash, False)])
        rank = {p: k for k, p in enumerate(self.order)}                    # the saved order wins
        main = [m for _, m in sorted(enumerate(main), key=lambda t: (rank.get(t[1][2], 10 ** 6), t[0]))]
        devs = self.devs if self.show_devices else []
        sig = (tuple(main), tuple(devs))
        if sig == self._sig:
            return
        self._sig = sig
        self._trash_path = trash[2]
        cur = self.current
        self.clear()
        sec = QListWidgetItem("Places")
        sec.setData(Qt.ItemDataRole.UserRole, SECTION)
        sec.setFlags(Qt.ItemFlag.NoItemFlags)
        self.addItem(sec)
        for name, icon, path, is_custom in main:
            it = self._add(name, icon, path)
            if is_custom:
                it.setData(CUSTOM_ROLE, True)
        tsep = QListWidgetItem("")
        tsep.setData(Qt.ItemDataRole.UserRole, SEP)
        tsep.setFlags(Qt.ItemFlag.NoItemFlags)
        self.addItem(tsep)
        self._add("Tools", "tools", TOOLS_PATH)
        if devs:
            sec = QListWidgetItem("Drives")
            sec.setData(Qt.ItemDataRole.UserRole, SECTION)
            sec.setFlags(Qt.ItemFlag.NoItemFlags)
            self.addItem(sec)
            for name, path, icon in devs:
                it = self._add(name, icon, path)
        if cur:
            self.select_path(cur)
        self._apply_usage()
        self._fit_height()

    def _fit_height(self):
        """Short windows: shed the whole Drives section cleanly instead of
        half-clipping its label/cards at the bottom edge (D8).  If Places
        alone still overflow, the list scrolls (scrollbar as needed)."""
        if not hasattr(self, "_sig"):
            return
        rows = [(i, self.item(i)) for i in range(self.count())]
        drives_at = next((i for i, it in rows
                          if it.data(Qt.ItemDataRole.UserRole) == SECTION
                          and (it.text() or "").lower() == "drives"), None)
        if drives_at is None:
            return
        delegate = self.itemDelegate()
        def height(upto):
            total = 0
            from PyQt6.QtWidgets import QStyleOptionViewItem
            opt = QStyleOptionViewItem()
            opt.rect.setWidth(self.viewport().width())
            for i, it in rows[:upto]:
                total += delegate.sizeHint(opt, self.indexFromItem(it)).height()
            return total
        avail = self.viewport().height()
        shed = avail > 0 and height(len(rows)) > avail and height(drives_at) <= avail
        for i, it in rows:
            if i >= drives_at:
                it.setHidden(shed)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_height()

    def _apply_usage(self):
        """Give every drive row its fill level (done in place, so the 4-second rescan never rebuilds the list)."""
        changed = False
        for i in range(self.count()):
            it = self.item(i)
            u = self.usage.get(it.data(Qt.ItemDataRole.UserRole))
            if u is None:
                continue
            total, free = u
            frac = max(0.0, min(1.0, (total - free) / total))
            if it.data(USAGE_ROLE) != frac:
                it.setData(USAGE_ROLE, frac)
                changed = True
        if changed:
            self.viewport().update()

    def set_show_devices(self, on: bool):
        if on != self.show_devices:
            self.show_devices = on
            self._sig = None
            self._populate()

    def _add(self, name, icon, path):
        it = QListWidgetItem(name)
        it.setData(Qt.ItemDataRole.DecorationRole, icon)
        it.setData(Qt.ItemDataRole.UserRole, path)
        self.addItem(it)
        return it

    def scan(self):
        if self._scanning or not self.isVisible():
            return
        self._scanning = True
        QThreadPool.globalInstance().start(_ScanJob(list(self.custom), self._scan_sig))

    def showEvent(self, e):
        # the window (and so the sidebar) just became visible: refresh the device list at once instead of
        # waiting up to 4 s for the next timer tick (matters when the app was hidden in the background)
        super().showEvent(e)
        self.scan()

    def _scan_done(self, res):
        self._scanning = False
        if res is None:
            return
        self.devs, exist, self.usage = res
        self._exist = set(exist)
        self._populate()
        self._apply_usage()

    # ── interaction ─────────────────────────────────────────────────────────
    def focusInEvent(self, e):
        super().focusInEvent(e)
        # land the keyboard cursor on the current place (or the first one),
        # never on a section/separator row
        cur = self.currentItem()
        if cur is None or cur.data(Qt.ItemDataRole.UserRole) in (None, SEP, SECTION):
            target = None
            for i in range(self.count()):
                it = self.item(i)
                if it.isSelected():
                    target = it
                    break
                if target is None and it.data(Qt.ItemDataRole.UserRole) not in (None, SEP, SECTION):
                    target = it
            if target is not None:
                self.setCurrentItem(target)
        self.viewport().update()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.viewport().update()

    def _clicked(self, it):
        p = it.data(Qt.ItemDataRole.UserRole)
        if p == TOOLS_PATH:
            self.tools_requested.emit()
        elif p and p != SEP and p.startswith((UNMOUNTED, GVFS_VOLUME)):
            self.mount_requested.emit(p)                        # plugged in but not opened yet: mount, then go in
        elif p and p not in (SEP, SECTION):
            if not os.path.isdir(p) and p in {x[2] for x in self._places()}:
                try:
                    os.makedirs(p, exist_ok=True)               # e.g. ~/Music that does not exist yet
                except OSError as e:
                    self.message.emit(f"Cannot create {p}: {e}")
                    return
            self.navigate.emit(p)

    def _ctx(self, pos):
        it = self.itemAt(pos)
        p = it.data(Qt.ItemDataRole.UserRole) if it else None
        if p and p not in (SEP, SECTION, TOOLS_PATH):
            self.context_requested.emit(p, bool(it.data(CUSTOM_ROLE)),
                                        self.viewport().mapToGlobal(pos))

    def select_path(self, path: str):
        # One rule (D24): only an exact place is highlighted; any other
        # folder clears the selection (and the current row, which the
        # delegate would otherwise keep painting as selected).
        self.current = path
        self.blockSignals(True)
        self.clearSelection()
        self.setCurrentRow(-1)
        for i in range(self.count()):
            it = self.item(i)
            p = it.data(Qt.ItemDataRole.UserRole)
            if p and p not in (SEP, SECTION, TOOLS_PATH) and (
                    os.path.normpath(os.path.expanduser(str(p))) == os.path.normpath(os.path.expanduser(str(path)))
                    or os.path.realpath(os.path.expanduser(str(p))) == os.path.realpath(os.path.expanduser(str(path)))):
                it.setSelected(True)
                break
        self.blockSignals(False)
        self.viewport().update()

    # ── drag & drop ─────────────────────────────────────────────────────────
    #  • drag a place with the mouse            → re-order the places
    #  • drag a folder between two places       → "Add here": it is pinned exactly at that spot
    #  • drag files / a folder onto a place     → move / copy into it (Ctrl = copy)
    def mousePressEvent(self, e):
        self._press = None
        if e.button() == Qt.MouseButton.MiddleButton:
            it = self.itemAt(e.position().toPoint())
            path = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if path and path not in (SEP, TOOLS_PATH) and os.path.isdir(path):
                self.new_tab_requested.emit(path)
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton:
            it = self.itemAt(e.position().toPoint())
            if it is not None and self.row(it) in self._main_rows():
                self._press = (e.position().toPoint(), it.data(Qt.ItemDataRole.UserRole))
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if (self._press and e.buttons() & Qt.MouseButton.LeftButton
                and (e.position().toPoint() - self._press[0]).manhattanLength() >= QApplication.startDragDistance()):
            path, self._press = self._press[1], None
            self._start_drag(path)
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        self._press = None
        super().mouseReleaseEvent(e)

    def _start_drag(self, path: str):
        it = next((self.item(i) for i in range(self.count())
                   if self.item(i).data(Qt.ItemDataRole.UserRole) == path), None)
        if it is None:
            return
        rect = self.visualItemRect(it)
        pm = self.viewport().grab(rect)
        ghost = QPixmap(pm.size())
        ghost.setDevicePixelRatio(pm.devicePixelRatio())
        ghost.fill(Qt.GlobalColor.transparent)
        gp = QPainter(ghost)
        gp.setOpacity(0.9)
        gp.drawPixmap(0, 0, pm)
        gp.end()
        md = QMimeData()
        md.setData(PLACE_MIME, path.encode())
        drag = QDrag(self)
        drag.setMimeData(md)
        drag.setPixmap(ghost)
        drag.setHotSpot(self.viewport().mapFromGlobal(QCursor.pos()) - rect.topLeft())
        self.drag_src = path
        self.viewport().update()
        drag.exec(Qt.DropAction.MoveAction)
        self.drag_src = None
        self._end_drag()

    def _target(self, pos, internal: bool) -> tuple[str, int]:
        """('item', row) = drop INTO that place · ('gap', n) = a new / moved place at position n."""
        rows = self._main_rows()
        it = self.itemAt(pos)
        if it is not None and it.data(Qt.ItemDataRole.UserRole) not in (None, SEP, TOOLS_PATH):
            r = self.row(it)
            if r in rows:
                rect = self.visualItemRect(it)
                f = (pos.y() - rect.top()) / max(1, rect.height())
                if not internal and not self._drag_dirs:
                    return "item", r                   # plain files: always "move into"
                if not internal and 0.3 <= f <= 0.7:
                    return "item", r                   # middle of a row: into the folder
                return "gap", rows.index(r) + (0 if f < 0.5 else 1)
            return ("gap", len(rows)) if internal else ("item", r)       # a drive / phone
        if rows and pos.y() < self.visualItemRect(self.item(rows[0])).top():
            return "gap", 0
        return "gap", len(rows)

    def _gap_y(self, n: int) -> int | None:
        rows = self._main_rows()
        if not rows:
            return None
        if n < len(rows):
            return self.visualItemRect(self.item(rows[n])).top()
        return self.visualItemRect(self.item(rows[-1])).bottom() + 1

    def _update_hint(self, e):
        pos = e.position().toPoint()
        internal = e.mimeData().hasFormat(PLACE_MIME)
        kind0, val = self._target(pos, internal)
        copy = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
        y, row = None, -1
        if internal:
            kind, ok = "reorder", True
            text = f"Move “{self._name_of(self.drag_src or '')}” here"
            y = self._gap_y(val)
        elif kind0 == "item":
            kind, ok, row = "move", True, val
            text = f"{'Copy' if copy else 'Move'} to {self.item(val).text()}"
        else:
            kind, y = "add", self._gap_y(val)
            new = [d for d in self._drag_dirs if os.path.abspath(d) not in self._known]
            if not self._drag_dirs:
                text, ok = "Only folders can be added to Places", False
            elif not new:
                text, ok = "Already in Places", False
            elif len(new) == 1:
                text, ok = f"Add “{Path(new[0]).name or new[0]}” here", True
            else:
                text, ok = f"Add {len(new)} folders here", True
        h = (kind, text, ok, pos, y, row)
        if h != self._hint or row != self.drop_row:
            self.drop_row = row
            self._hint = h
            self.viewport().update()

    def _end_drag(self):
        self.drop_row = -1
        self._hint = None
        self.viewport().update()

    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasFormat(PLACE_MIME):
            self._drag_dirs = []
        elif archive_mime_paths(md) or (
                md.hasUrls() and any(u.isLocalFile() for u in md.urls())):
            # local files (or archive entries) only: a dragged web link is
            # refused, never hinted
            paths = archive_mime_paths(md) or [
                u.toLocalFile() for u in md.urls() if u.isLocalFile()]
            self._drag_dirs = [p for p in paths if os.path.isdir(p)]
            self._known = ({os.path.abspath(p) for _, _, p in self._places()}
                           | {self._trash()[2]} | set(self.custom))
        else:
            e.ignore()
            return
        e.acceptProposedAction()
        self._update_hint(e)

    def dragMoveEvent(self, e):
        md = e.mimeData()
        if not (md.hasFormat(PLACE_MIME) or archive_mime_paths(md)
                or (md.hasUrls() and any(u.isLocalFile() for u in md.urls()))):
            e.ignore()
            return
        self._update_hint(e)
        e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self._end_drag()
        super().dragLeaveEvent(e)

    def _reorder(self, path: str, n: int):
        before = self._current_order()
        cur = list(before)
        if path not in cur:
            return
        old = cur.index(path)
        cur.remove(path)
        if old < n:
            n -= 1
        cur.insert(max(0, min(n, len(cur))), path)
        if cur == before:
            return
        self.order = cur
        self._save_order()
        self._sig = None
        self._populate()

    def dropEvent(self, e):
        pos = e.position().toPoint()
        md = e.mimeData()
        if md.hasFormat(PLACE_MIME):
            path = bytes(md.data(PLACE_MIME)).decode()
            _, n = self._target(pos, True)
            self._end_drag()
            e.acceptProposedAction()
            self._reorder(path, n)
            return
        kind, val = self._target(pos, False)
        self._end_drag()
        paths = archive_mime_paths(md) or [
            u.toLocalFile() for u in md.urls() if u.isLocalFile()]
        if not paths:
            e.ignore()
            return
        e.acceptProposedAction()
        if kind == "item":
            dest = self.item(val).data(Qt.ItemDataRole.UserRole)
            copy = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
            self.files_dropped.emit(paths, dest, copy)
            return
        dirs = [p for p in paths if os.path.isdir(p)]
        if not dirs:
            self.message.emit("Only folders can be added to Places")
            return
        msgs, at = [], val
        for d in dirs:
            m = self.add_place(d, at)
            msgs.append(m)
            if m.startswith("Added"):
                at += 1
        self.message.emit(msgs[0] if len(msgs) == 1 else f"Added {sum(m.startswith('Added') for m in msgs)} folders to Places")

    def paintEvent(self, e):
        # tonal colour-block behind Places (expressive chrome, calm content)
        p0 = QPainter(self.viewport())
        p0.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = col("surface_low")   # sidebar = surfaceContainerLow, standard M3
        path = QPainterPath()
        r0 = QRectF(self.viewport().rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path.addRoundedRect(r0, 20, 20)
        p0.fillPath(path, bg)
        p0.end()
        super().paintEvent(e)
        if self._hint is None:
            return
        kind, text, ok, pos, y, row = self._hint
        vp = self.viewport()
        p = QPainter(vp)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = col("accent")
        if kind in ("add", "reorder") and ok and y is not None:
            glow = QColor(accent)
            glow.setAlpha(46)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)                                             # soft band around the gap
            p.drawRoundedRect(QRectF(6, y - 11, vp.width() - 12, 22), 11, 11)
            p.setBrush(accent)
            p.drawRoundedRect(QRectF(16, y - 2, vp.width() - 26, 4), 2, 2)  # the insertion line
            if kind == "add":                                            # a round "+" badge: this is NEW
                p.drawEllipse(QPointF(18, y), 11, 11)
                p.drawPixmap(QPointF(18 - 7, y - 7), mat("add", col("on_accent"), 14))
            else:
                p.drawEllipse(QPointF(18, y), 6, 6)
        font = ui_font(12)
        if kind == "add" and ok:
            font.setWeight(QFont.Weight.Medium)
        fm = QFontMetrics(font)
        text = fm.elidedText(text, Qt.TextElideMode.ElideRight, vp.width() - 32)
        tw, th = fm.horizontalAdvance(text) + 24, 28
        x = min(max(4, pos.x() + 14), vp.width() - tw - 4)
        by = min(pos.y() + 20, vp.height() - th - 4)
        filled = kind == "add" and ok
        p.setBrush(accent if filled else col("panel"))
        p.setPen(QPen(accent if ok else col("fg_dim"), 1.5))
        p.drawRoundedRect(QRectF(x, by, tw, th), 14, 14)
        p.setFont(font)
        p.setPen(col("on_accent") if filled else (col("fg") if ok else col("fg_dim")))
        p.drawText(QRectF(x, by, tw, th), Qt.AlignmentFlag.AlignCenter, text)
        p.end()
