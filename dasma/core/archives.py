"""Compress, extract and browse archives (no UI).

Contains: FORMATS, is_archive(), compress(), extract(), default_archive_name(),
plus the folder-like browsing engine (4.3.0): list_archive() -> ArchiveInfo
(entries + a children map, cached by path+mtime+size), virtual paths
("/…/file.zip/inner/dir" — split_virtual()/virtual_path()), extract_entries()
(selected items out), extract_entry_to_cache() (Quick Look / open / preview),
read_entry_bytes() (thumbnails).  ZIP-family and TAR-family are read with the
standard library; 7z / RAR / tar.zst / ISO use an external tool when one is
installed (7z/7zz/7za, bsdtar, unrar) and otherwise raise an honest
ArchiveError saying what to install.  Every extraction refuses names or links
that would escape the destination (zip-slip), caps entry counts and streamed
bytes, and never writes through a symlink.
Send this file for: which archive types work, how extraction keeps files inside the target folder.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from dasma.core.fileops import Cancelled, Progress, unique_dest

# label → (extension, kind)
FORMATS = {
    "ZIP (.zip)": (".zip", "zip"),
    "TAR.GZ (.tar.gz)": (".tar.gz", "tar:gz"),
    "TAR.XZ (.tar.xz)": (".tar.xz", "tar:xz"),
    "TAR.BZ2 (.tar.bz2)": (".tar.bz2", "tar:bz2"),
    "TAR (.tar)": (".tar", "tar:"),
    "7-Zip (.7z)": (".7z", "7z"),
}
EXTS = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2", ".tbz",
        ".tar.zst", ".tzst", ".7z", ".rar", ".gz", ".xz", ".bz2", ".zst", ".iso", ".jar",
        ".apk", ".cbz")
ZIP_EXTS = (".zip", ".jar", ".apk", ".cbz")
TAR_EXTS = (".tar", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2", ".tbz")
SINGLE_EXTS = (".gz", ".xz", ".bz2", ".zst")          # one compressed file, not a container


def _seven() -> str | None:
    return shutil.which("7z") or shutil.which("7zz") or shutil.which("7za")


def available_formats() -> dict[str, tuple[str, str]]:
    return {k: v for k, v in FORMATS.items() if v[1] != "7z" or _seven()}


def is_archive(path: str) -> bool:
    return path.lower().endswith(EXTS) and os.path.isfile(path)


def default_archive_name(paths: list[str], ext: str) -> str:
    base = Path(paths[0]).name if len(paths) == 1 else Path(paths[0]).parent.name or "archive"
    if len(paths) == 1 and Path(paths[0]).is_file() and "." in base.lstrip("."):
        base = base.rsplit(".", 1)[0]
    return base + ext


def _run(cmd: list, prog: "Progress | None", cwd=None):
    """Run an external tool; with `prog` it stays cancellable and the bar shows "busy" (the tool reports no progress)."""
    if prog is None:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    prog.indeterminate = True
    try:
        while True:
            try:
                out, err = proc.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if prog.cancelled:
                    proc.kill()
                    proc.communicate()
                    raise Cancelled() from None
    finally:
        prog.indeterminate = False
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def compress(paths: list[str], target: str, kind: str, prog: "Progress | None" = None) -> Path:
    """Pack `paths` into the new archive `target` (a free name is chosen if it exists).  Returns its path."""
    import tarfile
    import zipfile                   # loaded only when an archive is touched (with bz2 / lzma behind them)
    t = unique_dest(Path(target).parent, Path(target).name)
    parent = Path(os.path.commonpath([os.path.abspath(p) for p in paths]))
    if len(paths) == 1:
        parent = parent.parent
    names = [os.path.relpath(p, parent) for p in paths]
    try:
        if kind == "zip":
            with zipfile.ZipFile(t, "w", zipfile.ZIP_DEFLATED) as z:
                for p, n in zip(paths, names):
                    if os.path.isdir(p) and not os.path.islink(p):
                        z.write(p, n)
                        for root, dirs, files in os.walk(p):
                            for x in dirs + files:
                                fp = os.path.join(root, x)
                                arc = os.path.relpath(fp, parent)
                                if os.path.islink(fp):
                                    zi = zipfile.ZipInfo(arc)
                                    zi.create_system = 3
                                    zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                                    z.writestr(zi, os.readlink(fp))
                                else:
                                    z.write(fp, arc)
                                if prog:
                                    prog.current = x
                                    prog.add_bytes(os.path.getsize(fp) if os.path.isfile(fp) else 0)
                                    prog.files_done += 1 if os.path.isfile(fp) else 0
                                    prog.check()
                    elif os.path.islink(p):
                        zi = zipfile.ZipInfo(n)
                        zi.create_system = 3
                        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                        z.writestr(zi, os.readlink(p))
                    else:
                        z.write(p, n)
                        if prog:
                            prog.current = n
                            prog.add_bytes(os.path.getsize(p))
                            prog.files_done += 1
                            prog.check()
        elif kind.startswith("tar:"):
            mode = "w:" + kind[4:] if kind[4:] else "w"
            with tarfile.open(t, mode) as tf:
                def _seen(ti):
                    if prog:
                        prog.check()
                        prog.current = os.path.basename(ti.name)
                        prog.add_bytes(ti.size)
                        prog.files_done += 1 if ti.isfile() else 0
                    return ti
                for p, n in zip(paths, names):
                    tf.add(p, arcname=n, filter=_seen)
        elif kind == "7z":
            exe = _seven()
            if not exe:
                raise RuntimeError("7z is not installed")
            r = _run([exe, "a", "-y", str(t), "--"] + names, prog, cwd=parent)
            if r.returncode != 0:
                raise RuntimeError(r.stderr.strip() or "7z failed")
        else:
            raise RuntimeError(f"Unknown archive type {kind}")
    except Exception:
        t.unlink(missing_ok=True)
        raise
    return t


def _inside(base: Path, name: str) -> bool:
    dest = (base / name).resolve()
    return dest == base.resolve() or str(dest).startswith(str(base.resolve()) + os.sep)


def _stem(path: str) -> str:
    n = Path(path).name
    for e in sorted(EXTS, key=len, reverse=True):
        if n.lower().endswith(e) and len(n) > len(e):
            return n[:-len(e)]
    return n


def extract(archive: str, dest_dir: str, into_subfolder: bool = True, prog: "Progress | None" = None) -> Path:
    """Unpack the whole archive into `dest_dir` (inside a new folder named like the archive when asked).
    Returns the folder that now holds the files — for a single-file archive (.gz/.xz/.bz2) the file itself.
    Names or links that would escape the folder (../ or absolute) are refused, as are password-protected
    and decompression-bomb archives; see extract_entries() for the safety rules."""
    info = list_archive(archive)
    base = Path(dest_dir)
    base.mkdir(parents=True, exist_ok=True)
    if info.engine == "single":
        return extract_entries(archive, [info.entries[0].path], str(base), prog)[0]
    out = unique_dest(base, _stem(archive)) if into_subfolder else base
    if into_subfolder:
        out.mkdir(parents=True)
    try:
        extract_entries(archive, [""], str(out), prog)
    except BaseException:
        if into_subfolder:
            shutil.rmtree(out, ignore_errors=True)
        raise
    return out


# ── browsing an archive like a folder (4.3.0) ───────────────────────────────
# A location inside an archive is written as the archive's own path plus the
# inner path: "/home/u/photos.zip/2026/beach.jpg".  History, tabs, the
# breadcrumb pills and Up/Back then work with no special cases, and
# split_virtual() is the one place that tells a real path from a virtual one.

MAX_ENTRIES = 500_000                 # listing cap: a hostile header list must not OOM the app
MAX_EXTRACT_TOTAL = 1 << 40           # 1 TiB streamed cap for one extract/copy-out batch
QL_MAX_BYTES = 2 << 30                # Quick Look / open-in-app extracts at most this much
THUMB_MAX_BYTES = 32 << 20            # thumbnails read at most this much of one entry


class ArchiveError(RuntimeError):
    """A clean, user-readable archive failure.  `kind` is one of: corrupt,
    password, missing_engine, unsupported, too_large, unsafe, not_found."""

    def __init__(self, message: str, kind: str = "corrupt"):
        super().__init__(message)
        self.kind = kind


@dataclass
class Entry:
    path: str                       # inner path, "/" separated, no leading/trailing slash ("" never occurs)
    raw: str = ""                   # the name exactly as stored in the archive
    is_dir: bool = False
    size: int = -1                  # uncompressed bytes, -1 = unknown
    compressed: int = -1
    mtime: float = 0.0
    mode: int = 0
    kind: str = "file"              # file | dir | symlink | hardlink | other
    linkname: str = ""
    encrypted: bool = False
    unsafe: bool = False            # stored name would escape the destination: shown, never extracted
    implicit: bool = False          # folder that exists only as a parent of other entries
    index: int = -1                 # occurrence order inside the archive (duplicates: last wins)

    @property
    def name(self) -> str:
        return self.path.rpartition("/")[2]

    @property
    def parent(self) -> str:
        return self.path.rpartition("/")[0]


@dataclass
class ArchiveInfo:
    path: str
    format: str                     # "ZIP", "TAR.GZ", "7-Zip", …
    engine: str                     # zip | tar | single | external
    entries: list = field(default_factory=list)          # list[Entry], implicit folders included
    by_path: dict = field(default_factory=dict)          # inner path -> Entry
    children: dict = field(default_factory=dict)         # inner dir ("" = root) -> list[Entry]
    archive_size: int = 0
    total_size: int = 0             # sum of known uncompressed sizes
    total_compressed: int = 0
    file_count: int = 0
    dir_count: int = 0
    encrypted: bool = False
    warnings: list = field(default_factory=list)
    tool: str = ""                  # external engine binary, when engine == "external"

    @property
    def ratio(self) -> float:
        return self.total_size / self.archive_size if self.archive_size else 0.0

    def child_entries(self, inner: str) -> list:
        return self.children.get(inner.strip("/"), [])

    def entry(self, inner: str) -> "Entry | None":
        return self.by_path.get(inner.strip("/"))

    def is_dir(self, inner: str) -> bool:
        inner = inner.strip("/")
        if not inner:
            return True
        e = self.by_path.get(inner)
        return bool(e and e.is_dir)


def archive_ext(path: str) -> bool:
    return path.lower().endswith(EXTS)


def split_virtual(path: str) -> "tuple[str, str] | None":
    """(archive path, inner path) when `path` is an archive file or a place
    inside one, else None.  The first path prefix that is a real archive file
    wins, so a folder merely named "x.zip" stays a folder."""
    if not path:
        return None
    p = os.path.normpath(os.path.expanduser(path))
    parts = p.split(os.sep)
    cur = ""
    for i, part in enumerate(parts):
        cur = part if i == 0 else cur + os.sep + part
        if cur and archive_ext(cur) and os.path.isfile(cur):
            inner = "/".join(parts[i + 1:])
            return cur, inner
    return None


def virtual_path(archive: str, inner: str = "") -> str:
    inner = inner.strip("/")
    return archive + ("/" + inner if inner else "")


def _norm_inner(raw: str) -> "tuple[str, bool]":
    """Stored name -> (safe inner path, unsafe?).  Absolute names, drive
    letters and ".." that climbs out of the archive are unsafe; the returned
    path is the sanitised remainder so the entry can still be shown."""
    name = raw.replace("\\", "/")
    unsafe = name.startswith("/") or bool(re.match(r"^[A-Za-z]:", name))
    out: list[str] = []
    for part in name.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            unsafe = True
            if out:
                out.pop()
            continue
        if "\x00" in part:
            unsafe = True
            part = part.replace("\x00", "_")
        out.append(part)
    return "/".join(out), unsafe


def _format_label(path: str) -> str:
    low = path.lower()
    for ext, label in ((".tar.gz", "TAR.GZ"), (".tgz", "TAR.GZ"), (".tar.xz", "TAR.XZ"),
                       (".txz", "TAR.XZ"), (".tar.bz2", "TAR.BZ2"), (".tbz2", "TAR.BZ2"),
                       (".tbz", "TAR.BZ2"), (".tar.zst", "TAR.ZST"), (".tzst", "TAR.ZST"),
                       (".tar", "TAR"), (".zip", "ZIP"), (".jar", "JAR"), (".apk", "APK"),
                       (".cbz", "CBZ"), (".7z", "7-Zip"), (".rar", "RAR"), (".iso", "ISO"),
                       (".gz", "GZIP"), (".xz", "XZ"), (".bz2", "BZIP2"), (".zst", "ZSTD")):
        if low.endswith(ext):
            return label
    return "Archive"


def _missing_engine(path: str) -> ArchiveError:
    low = path.lower()
    if low.endswith(".7z"):
        msg = "Browsing .7z archives needs 7zip — install it (sudo pacman -S 7zip), then reopen."
    elif low.endswith(".rar"):
        msg = "Browsing .rar archives needs unrar or 7zip — install one (sudo pacman -S unrar), then reopen."
    elif low.endswith((".tar.zst", ".tzst", ".zst")):
        msg = "Browsing zstd archives needs 7zip or bsdtar — install one (sudo pacman -S 7zip), then reopen."
    elif low.endswith(".iso"):
        msg = ("ISO images can't be browsed here without 7zip — install it (sudo pacman -S 7zip) "
               "to browse/extract, or mount the image.")
    else:
        msg = "No tool found for this archive type (install 7zip or bsdtar)."
    return ArchiveError(msg, "missing_engine")


def _build_tree(info: ArchiveInfo, raw_entries: list) -> ArchiveInfo:
    """Deduplicate (last occurrence wins), synthesise implicit folders and
    build the children map so opening any inner folder is O(its children)."""
    by_path: dict[str, Entry] = {}
    for e in raw_entries:
        if not e.path:
            continue
        prev = by_path.get(e.path)
        if prev is not None and prev.implicit and not e.implicit:
            by_path[e.path] = e
        elif prev is None or not e.implicit:
            by_path[e.path] = e
        # implicit parents
        parent = e.parent
        while parent:
            if parent not in by_path:
                by_path[parent] = Entry(parent, parent, is_dir=True, size=0, kind="dir",
                                        implicit=True, mtime=e.mtime)
            parent = parent.rpartition("/")[0]
    children: dict[str, list] = {}
    for e in by_path.values():
        children.setdefault(e.parent, []).append(e)
    # entries whose parent chain crosses a file: mark the file as a folder
    for parent in children:
        pe = by_path.get(parent)
        if pe is not None and not pe.is_dir:
            pe.is_dir, pe.kind = True, "dir"
    info.entries = sorted(by_path.values(), key=lambda e: e.path)
    info.by_path = by_path
    info.children = children
    info.file_count = sum(1 for e in info.entries if not e.is_dir)
    info.dir_count = sum(1 for e in info.entries if e.is_dir)
    info.total_size = sum(e.size for e in info.entries if not e.is_dir and e.size > 0)
    info.total_compressed = sum(e.compressed for e in info.entries if e.compressed > 0)
    info.encrypted = any(e.encrypted for e in info.entries)
    unsafe = [e for e in info.entries if e.unsafe]
    if unsafe:
        info.warnings.append(f"{len(unsafe)} entr{'y' if len(unsafe) == 1 else 'ies'} with unsafe "
                             "paths (shown, but never extracted)")
    if info.ratio > 1000 and info.total_size > (1 << 30):
        info.warnings.append(f"expands {info.ratio:,.0f}× — check before extracting")
    return info


def _check_count(n: int):
    if n > MAX_ENTRIES:
        raise ArchiveError(f"Too many entries in this archive ({n:,}); refusing to open it.",
                           "too_large")


def _list_zip(path: str) -> ArchiveInfo:
    import zipfile
    info = ArchiveInfo(path, _format_label(path), "zip", archive_size=os.path.getsize(path))
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            _check_count(len(infos))
            raw = []
            mtimes: dict = {}
            for i, zi in enumerate(infos):
                inner, unsafe = _norm_inner(zi.filename)
                mode = zi.external_attr >> 16 if zi.create_system == 3 else 0
                is_dir = zi.is_dir() or stat.S_ISDIR(mode)
                kind = "dir" if is_dir else "symlink" if stat.S_ISLNK(mode) else "file"
                mtime = mtimes.get(zi.date_time)
                if mtime is None:
                    try:
                        mtime = time.mktime(tuple(zi.date_time) + (0, 0, -1))
                    except (ValueError, OverflowError):
                        mtime = 0.0
                    mtimes[zi.date_time] = mtime
                raw.append(Entry(inner, zi.filename, is_dir, 0 if is_dir else zi.file_size,
                                 zi.compress_size, mtime, mode, kind,
                                 encrypted=bool(zi.flag_bits & 0x1), unsafe=unsafe, index=i))
    except ArchiveError:
        raise
    except Exception as e:  # noqa: BLE001 - BadZipFile, OSError, LargeZipFile…
        raise ArchiveError(f"This archive is damaged or not really a {_format_label(path)} file.",
                           "corrupt") from e
    return _build_tree(info, raw)


def _list_tar(path: str) -> ArchiveInfo:
    import tarfile
    info = ArchiveInfo(path, _format_label(path), "tar", archive_size=os.path.getsize(path))
    raw = []
    try:
        with tarfile.open(path, "r:*") as tf:
            i = 0
            while True:
                m = tf.next()
                if m is None:
                    break
                _check_count(i + 1)
                inner, unsafe = _norm_inner(m.name)
                if m.isdir():
                    kind, is_dir = "dir", True
                elif m.issym():
                    kind, is_dir = "symlink", False
                elif m.islnk():
                    kind, is_dir = "hardlink", False
                elif m.isfile():
                    kind, is_dir = "file", False
                else:                       # device, fifo, …: shown, never extracted
                    kind, is_dir = "other", False
                raw.append(Entry(inner, m.name, is_dir, 0 if is_dir else m.size, -1,
                                 float(m.mtime or 0), m.mode or 0, kind,
                                 linkname=m.linkname or "", unsafe=unsafe, index=i))
                i += 1
    except ArchiveError:
        raise
    except Exception as e:  # noqa: BLE001 - ReadError, EOFError, lzma/bz2 errors…
        raise ArchiveError(f"This archive is damaged or not really a {_format_label(path)} file.",
                           "corrupt") from e
    return _build_tree(info, raw)


def _single_name(path: str) -> str:
    name = Path(path).name
    for ext in SINGLE_EXTS:
        if name.lower().endswith(ext) and len(name) > len(ext):
            return name[:-len(ext)]
    return name or "file"


def _open_single(path: str):
    low = path.lower()
    if low.endswith(".gz"):
        import gzip
        return gzip.open(path, "rb")
    if low.endswith(".bz2"):
        import bz2
        return bz2.open(path, "rb")
    if low.endswith(".xz"):
        import lzma
        return lzma.open(path, "rb")
    raise _missing_engine(path)             # .zst without an external tool


def _list_single(path: str) -> ArchiveInfo:
    info = ArchiveInfo(path, _format_label(path), "single", archive_size=os.path.getsize(path))
    size = -1
    if path.lower().endswith(".gz"):
        try:
            with open(path, "rb") as f:
                f.seek(-4, os.SEEK_END)
                size = int.from_bytes(f.read(4), "little")     # ISIZE (mod 4 GiB)
        except OSError:
            size = -1
    try:
        with _open_single(path) as f:
            f.read(1)                       # prove the stream really decompresses
    except ArchiveError:
        raise
    except Exception as e:  # noqa: BLE001
        raise ArchiveError(f"This file is damaged or not really a {_format_label(path)} file.",
                           "corrupt") from e
    name = _single_name(path)
    inner, unsafe = _norm_inner(name)
    e = Entry(inner or "file", name, False, size, info.archive_size,
              os.path.getmtime(path), 0o644, "file", unsafe=unsafe, index=0)
    return _build_tree(info, [e])


def _external_tool(path: str) -> "str | None":
    low = path.lower()
    seven, bsd, unrar = _seven(), shutil.which("bsdtar"), shutil.which("unrar")
    if low.endswith(".rar"):
        return seven or bsd or unrar
    return seven or bsd


def _list_external(path: str) -> ArchiveInfo:
    tool = _external_tool(path)
    if not tool:
        raise _missing_engine(path)
    info = ArchiveInfo(path, _format_label(path), "external",
                       archive_size=os.path.getsize(path), tool=tool)
    base = os.path.basename(tool)
    raw: list[Entry] = []
    try:
        if "7z" in base:
            r = subprocess.run([tool, "l", "-slt", "-p-", "--", path],
                               capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                if "password" in (r.stderr + r.stdout).lower():
                    raise ArchiveError("This archive is password-protected.", "password")
                raise ArchiveError("This archive is damaged or could not be read.", "corrupt")
            block: dict[str, str] = {}
            blocks = []
            for line in r.stdout.splitlines():
                if not line.strip():
                    if block:
                        blocks.append(block)
                        block = {}
                elif " = " in line:
                    k, _, v = line.partition(" = ")
                    block[k.strip()] = v.strip()
            if block:
                blocks.append(block)
            for i, b in enumerate(blocks):
                name = b.get("Path", "")
                if not name or name == path or "Type" in b and "Size" not in b:
                    continue
                _check_count(len(raw) + 1)
                inner, unsafe = _norm_inner(name)
                attrs = b.get("Attributes", "")
                is_dir = b.get("Folder", "-") == "+" or attrs.startswith("D") or name.endswith("/")
                mtime = 0.0
                try:
                    mtime = time.mktime(time.strptime(b.get("Modified", "")[:19], "%Y-%m-%d %H:%M:%S"))
                except (ValueError, OverflowError):
                    pass
                raw.append(Entry(inner, name, is_dir,
                                 0 if is_dir else int(b.get("Size") or -1),
                                 int(b.get("Packed Size") or -1), mtime, 0,
                                 "dir" if is_dir else "file",
                                 encrypted=b.get("Encrypted", "-") == "+",
                                 unsafe=unsafe, index=i))
        elif base == "bsdtar":
            r = subprocess.run([tool, "-tvf", path], capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                if "password" in (r.stderr + r.stdout).lower() or "passphrase" in r.stderr.lower():
                    raise ArchiveError("This archive is password-protected.", "password")
                raise ArchiveError("This archive is damaged or could not be read.", "corrupt")
            for i, line in enumerate(r.stdout.splitlines()):
                # mode links owner group size Mon DD YYYY|HH:MM name[ -> target]
                m = re.match(r"^(\S+)\s+\d+\s+\S+\s+\S+\s+(\d+)\s+(\S+ \S+ \S+)\s+(.*)$", line)
                if not m:
                    continue
                _check_count(len(raw) + 1)
                mode_s, size, _when, name = m.groups()
                linkname = ""
                if " -> " in name:
                    name, linkname = name.split(" -> ", 1)
                inner, unsafe = _norm_inner(name)
                is_dir = mode_s.startswith("d") or name.endswith("/")
                kind = "dir" if is_dir else "symlink" if mode_s.startswith("l") else "file"
                raw.append(Entry(inner, name, is_dir, 0 if is_dir else int(size), -1, 0.0, 0,
                                 kind, linkname=linkname, unsafe=unsafe, index=i))
        else:                               # unrar: names only
            r = subprocess.run([tool, "lb", "-p-", "--", path],
                               capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                raise ArchiveError("This archive is password-protected or damaged.", "password")
            for i, name in enumerate(r.stdout.splitlines()):
                if not name.strip():
                    continue
                _check_count(len(raw) + 1)
                inner, unsafe = _norm_inner(name)
                is_dir = name.endswith(("/", "\\"))
                raw.append(Entry(inner, name, is_dir, 0 if is_dir else -1, -1, 0.0, 0,
                                 "dir" if is_dir else "file", unsafe=unsafe, index=i))
    except ArchiveError:
        raise
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ArchiveError(f"Could not read this archive with {base}: {e}", "corrupt") from e
    return _build_tree(info, raw)


_cache: "OrderedDict[tuple, ArchiveInfo]" = OrderedDict()
_cache_lock = threading.Lock()


def _cache_key(path: str) -> tuple:
    st = os.stat(path)
    return (os.path.abspath(path), st.st_mtime_ns, st.st_size)


def cached_info(path: str) -> "ArchiveInfo | None":
    """The listing if it is already in memory (never reads the disk)."""
    try:
        key = _cache_key(path)
    except OSError:
        return None
    with _cache_lock:
        info = _cache.get(key)
        if info is not None:
            _cache.move_to_end(key)
        return info


def list_archive(path: str) -> ArchiveInfo:
    """Read (or recall) the archive's entry list.  Raises ArchiveError with a
    clean message for corrupt / password / missing-engine archives.  This can
    take a while for a big .tar.gz — call it off the UI thread."""
    if not os.path.isfile(path):
        raise ArchiveError("This archive no longer exists.", "not_found")
    hit = cached_info(path)
    if hit is not None:
        return hit
    low = path.lower()
    if low.endswith(ZIP_EXTS):
        info = _list_zip(path)
    elif low.endswith(TAR_EXTS) or low.endswith((".tar.zst", ".tzst")) and _external_tool(path):
        info = _list_tar(path) if low.endswith(TAR_EXTS) else _list_external(path)
    elif low.endswith(SINGLE_EXTS):
        # a .gz/.xz/.bz2 may really be a tarball with a short name
        import tarfile
        if not low.endswith(".zst") and tarfile.is_tarfile(path):
            info = _list_tar(path)
        elif low.endswith(".zst"):
            info = _list_external(path)
        else:
            info = _list_single(path)
    else:
        info = _list_external(path)
    try:
        key = _cache_key(path)
    except OSError:
        return info
    with _cache_lock:
        _cache[key] = info
        _cache.move_to_end(key)
        while len(_cache) > 8:
            _cache.popitem(last=False)
    return info


def forget(path: str):
    """Drop the cached listing for `path` (Refresh inside an archive)."""
    with _cache_lock:
        for key in [k for k in _cache if k[0] == os.path.abspath(path)]:
            del _cache[key]


def search_entries(info: ArchiveInfo, query: str, under: str = "", limit: int = 4000) -> list:
    """Recursive name search inside the archive (all query words must match
    the inner path).  `under` limits it to one inner folder."""
    words = [w.lower() for w in query.split() if w]
    if not words:
        return []
    prefix = under.strip("/")
    out = []
    for e in info.entries:
        if prefix and not (e.path == prefix or e.path.startswith(prefix + "/")):
            continue
        hay = e.path.lower()
        if all(w in hay for w in words):
            out.append(e)
            if len(out) >= limit:
                break
    return out


# ── taking things out of an archive ─────────────────────────────────────────

def _expand_selection(info: ArchiveInfo, inners: list) -> "list[tuple[Entry, str]]":
    """Selected inner paths -> [(entry, path relative to the destination)].
    Selecting "docs" gives "docs/…", selecting "docs/a.txt" gives "a.txt",
    selecting "" (the root) gives every top-level item.  Overlaps collapse."""
    out: list[tuple[Entry, str]] = []
    seen: set[str] = set()
    for inner in inners:
        inner = inner.strip("/")
        if not inner:
            for e in info.entries:
                if e.path not in seen:
                    seen.add(e.path)
                    out.append((e, e.path))
            continue
        e = info.entry(inner)
        if e is None:
            raise ArchiveError(f"“{inner}” is not in this archive.", "not_found")
        base = e.parent
        group = [e] + [x for x in info.entries if x.path.startswith(inner + "/")] if e.is_dir else [e]
        for x in group:
            if x.path in seen:
                continue
            seen.add(x.path)
            out.append((x, x.path[len(base) + 1:] if base else x.path))
    return out


def _guard_entries(pairs: list, max_total: int):
    total = 0
    for e, _rel in pairs:
        if e.unsafe:
            raise ArchiveError(f"Unsafe path in archive: {e.raw} — refusing to extract it.", "unsafe")
        if e.kind == "other":
            raise ArchiveError(f"“{e.name}” is a device/special file — refusing to extract it.", "unsafe")
        if e.encrypted:
            raise ArchiveError("This archive is password-protected.", "password")
        if not e.is_dir and e.size > 0:
            total += e.size
    if total > max_total:
        raise ArchiveError(f"This would expand to more than {max_total // (1 << 30)} GiB — "
                           "refusing (possible decompression bomb).", "too_large")
    return total


def _write_stream(src, dest: Path, entry: Entry, prog, cap: int) -> int:
    """Stream one entry to `dest`, never writing more than its declared size
    (plus slack) or `cap` bytes — a lying header cannot fill the disk."""
    limit = cap
    if entry.size >= 0:
        limit = min(limit, entry.size + (1 << 20))
    written = 0
    import contextlib
    ctx = open(dest, "wb") if isinstance(dest, (str, Path)) else contextlib.nullcontext(dest)
    with ctx as f:
        while True:
            if prog:
                prog.check()
            buf = src.read(1024 * 1024)
            if not buf:
                break
            written += len(buf)
            if written > limit:
                raise ArchiveError(f"“{entry.name}” expands beyond its declared size — "
                                   "refusing (possible decompression bomb).", "too_large")
            f.write(buf)
            if prog:
                prog.add_bytes(len(buf))
    return written


class _Extractor:
    """Writes expanded (entry, rel) pairs under a destination, safely:
    destinations are resolved inside the root, symlinks are only created
    when their target stays inside, modes are masked, and a failure removes
    everything this batch created."""

    def __init__(self, dest_dir: str, prog=None, max_total: int = MAX_EXTRACT_TOTAL):
        self.root = Path(dest_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.prog = prog
        self.max_total = max_total
        self.created: list[Path] = []        # top-level outputs (for undo / cleanup)
        self._made: list[Path] = []          # everything created (cleanup)
        self._dir_modes: list[tuple[Path, int]] = []
        self._renamed: dict[str, Path] = {}  # rel top component -> actual output path

    def _target(self, rel: str) -> Path:
        top, _, rest = rel.partition("/")
        if top not in self._renamed:
            out = unique_dest(self.root, top)
            self._renamed[top] = out
            self.created.append(out)
        target = self._renamed[top] / rest if rest else self._renamed[top]
        # never write through a symlink an earlier entry planted
        cur = self.root
        for part in target.relative_to(self.root).parts[:-1]:
            cur = cur / part
            if cur.is_symlink():
                raise ArchiveError("Unsafe link in archive — refusing to extract through it.", "unsafe")
        if not _inside(self.root, str(target.relative_to(self.root))):
            raise ArchiveError(f"Unsafe path in archive: {rel}", "unsafe")
        return target

    def make_dir(self, entry: Entry, rel: str):
        target = self._target(rel)
        if target.is_symlink():
            raise ArchiveError("Unsafe link in archive — refusing to extract through it.", "unsafe")
        if not target.exists():
            target.mkdir(parents=True)
            self._made.append(target)
        if entry.mode:
            self._dir_modes.append((target, (stat.S_IMODE(entry.mode) & 0o777) | 0o700))
        if entry.mtime:
            try:
                os.utime(target, (entry.mtime, entry.mtime))
            except OSError:
                pass

    def make_symlink(self, entry: Entry, rel: str):
        link = entry.linkname
        if not link or os.path.isabs(link):
            raise ArchiveError(f"Unsafe link in archive: {entry.raw}", "unsafe")
        dest_rel = os.path.normpath(os.path.join(os.path.dirname(rel), link))
        if dest_rel.startswith(".." + os.sep) or dest_rel == "..":
            raise ArchiveError(f"Unsafe link in archive: {entry.raw}", "unsafe")
        target = self._target(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(target):
            target = unique_dest(target.parent, target.name)
            if target.parent == self.root and target not in self.created:
                self.created.append(target)
        os.symlink(link, target)
        self._made.append(target)

    def write_file(self, entry: Entry, rel: str, src):
        target = self._target(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(target) and not target.is_dir():
            target = unique_dest(target.parent, target.name)
            if target.parent == self.root and target not in self.created:
                self.created.append(target)
        if self.prog:
            self.prog.current = entry.name
        _write_stream(src, target, entry, self.prog, self.max_total)
        self._made.append(target)
        if entry.mode and stat.S_ISREG(entry.mode):
            try:
                os.chmod(target, (stat.S_IMODE(entry.mode) & 0o777) | 0o600)
            except OSError:
                pass
        if entry.mtime:
            try:
                os.utime(target, (entry.mtime, entry.mtime))
            except OSError:
                pass
        if self.prog:
            self.prog.files_done += 1

    def finish(self):
        for target, mode in reversed(self._dir_modes):
            try:
                os.chmod(target, mode)
            except OSError:
                pass

    def cleanup(self):
        for p in reversed(self._made):
            try:
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
            except OSError:
                pass
        for p in self.created:
            try:
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
            except OSError:
                pass


def _extract_stdlib(info: ArchiveInfo, pairs: list, ex: _Extractor):
    """One pass over the archive writing the wanted entries (zip: random
    access by index; tar: sequential, so a .tar.gz is decompressed once)."""
    wanted = {e.path: (e, rel) for e, rel in pairs}
    # folders first so parents exist with their modes; files in archive order
    for e, rel in pairs:
        if e.is_dir:
            ex.make_dir(e, rel)
    if info.engine == "zip":
        import zipfile
        try:
            with zipfile.ZipFile(info.path) as z:
                infos = z.infolist()
                for e, rel in pairs:
                    if e.is_dir:
                        continue
                    zi = infos[e.index] if 0 <= e.index < len(infos) else None
                    if zi is None:
                        raise ArchiveError(f"“{e.name}” is not in this archive.", "not_found")
                    if e.kind == "symlink":
                        with z.open(zi) as f:
                            e.linkname = f.read(4096).decode(errors="replace")
                        ex.make_symlink(e, rel)
                    else:
                        with z.open(zi) as f:
                            ex.write_file(e, rel, f)
        except ArchiveError:
            raise
        except RuntimeError as err:         # "password required" / bad CRC
            if "password" in str(err).lower():
                raise ArchiveError("This archive is password-protected.", "password") from err
            raise ArchiveError(f"This archive is damaged: {err}", "corrupt") from err
        except Exception as err:  # noqa: BLE001
            raise ArchiveError(f"This archive is damaged: {err}", "corrupt") from err
    elif info.engine == "tar":
        import tarfile
        done = set()
        try:
            with tarfile.open(info.path, "r:*") as tf:
                i = 0
                while True:
                    m = tf.next()
                    if m is None:
                        break
                    inner, _unsafe = _norm_inner(m.name)
                    pair = wanted.get(inner)
                    # duplicates: only the last occurrence (the listed one) is written
                    if pair is not None and pair[0].index == i and not pair[0].is_dir:
                        e, rel = pair
                        if e.kind == "symlink":
                            ex.make_symlink(e, rel)
                        else:
                            src = tf.extractfile(m)
                            if src is None:
                                raise ArchiveError(f"Could not read “{e.name}” from this archive.",
                                                   "corrupt")
                            with src:
                                ex.write_file(e, rel, src)
                        done.add(inner)
                    i += 1
        except ArchiveError:
            raise
        except Exception as err:  # noqa: BLE001
            raise ArchiveError(f"This archive is damaged: {err}", "corrupt") from err
        missing = [e.name for e, _r in pairs if not e.is_dir and e.path not in done]
        if missing:
            raise ArchiveError(f"Could not read “{missing[0]}” from this archive.", "corrupt")
    elif info.engine == "single":
        for e, rel in pairs:
            if not e.is_dir:
                with _open_single(info.path) as f:
                    ex.write_file(e, rel, f)


def _extract_external(info: ArchiveInfo, pairs: list, ex: _Extractor, prog):
    """External tools extract into a staging folder first; only entries that
    stay inside it (no escaping symlinks) are moved to the destination."""
    import tempfile
    tool, base = info.tool, os.path.basename(info.tool)
    names = []
    for e, _rel in pairs:
        if not e.is_dir:
            names.append(e.raw)
    if not names and not any(e.is_dir for e, _r in pairs):
        return
    stage = Path(tempfile.mkdtemp(prefix=".dasma-extract-", dir=ex.root))
    try:
        if "7z" in base:
            cmd = [tool, "x", "-y", "-p-", f"-o{stage}", "--", info.path] + names
        elif base == "bsdtar":
            cmd = [tool, "-xf", info.path, "-C", str(stage), "--"] + names
        else:                               # unrar
            cmd = [tool, "x", "-o+", "-p-", "--", info.path] + names + [str(stage) + "/"]
        r = _run(cmd, prog)
        if r.returncode != 0:
            text = (r.stderr or r.stdout or "").strip()
            if "password" in text.lower():
                raise ArchiveError("This archive is password-protected.", "password")
            raise ArchiveError(text[:200] or "extraction failed", "corrupt")
        # verify nothing in staging escapes through a symlink
        for root, dirs, files in os.walk(stage):
            for n in dirs + files:
                p = Path(root) / n
                if p.is_symlink():
                    target = os.readlink(p)
                    if os.path.isabs(target) or not _inside(
                            stage, os.path.relpath(os.path.join(root, target), stage)):
                        raise ArchiveError(f"Unsafe link in archive: {n}", "unsafe")
        for e, rel in pairs:
            src = stage / e.path
            if e.is_dir:
                ex.make_dir(e, rel)
            elif e.kind == "symlink" and src.is_symlink():
                e.linkname = os.readlink(src)
                ex.make_symlink(e, rel)
            elif src.is_file():
                with open(src, "rb") as f:
                    ex.write_file(e, rel, f)
            elif not e.is_dir:
                raise ArchiveError(f"Could not read “{e.name}” from this archive.", "corrupt")
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def extract_entries(archive: str, inners: list, dest_dir: str,
                    prog: "Progress | None" = None,
                    max_total: int = MAX_EXTRACT_TOTAL) -> list:
    """Extract the selected inner items into `dest_dir` (copy-out / Extract
    selected).  Returns the top-level paths created.  Unsafe, encrypted or
    bomb entries refuse the whole batch before anything is written."""
    info = list_archive(archive)
    pairs = _expand_selection(info, inners)
    total = _guard_entries(pairs, max_total)
    if prog:
        prog.set_op_weight(max(total, 1), sum(1 for e, _r in pairs if not e.is_dir))
    ex = _Extractor(dest_dir, prog, max_total)
    try:
        if info.engine == "external":
            _extract_external(info, pairs, ex, prog)
        else:
            _extract_stdlib(info, pairs, ex)
        ex.finish()
    except BaseException:
        ex.cleanup()
        raise
    return ex.created


def read_entry_bytes(archive: str, inner: str, max_bytes: int = THUMB_MAX_BYTES) -> bytes:
    """One entry's bytes (thumbnails), capped.  Raises ArchiveError."""
    info = list_archive(archive)
    e = info.entry(inner)
    if e is None or e.is_dir:
        raise ArchiveError(f"“{inner}” is not a file in this archive.", "not_found")
    if e.unsafe or e.kind not in ("file", "hardlink"):
        raise ArchiveError(f"“{e.name}” cannot be read from this archive.", "unsafe")
    if e.size > max_bytes:
        raise ArchiveError(f"“{e.name}” is too large to preview.", "too_large")
    if info.engine == "external":
        p = extract_entry_to_cache(archive, inner, max_bytes)
        return p.read_bytes()
    import io
    buf = io.BytesIO()
    pairs = [(e, e.name)]
    _guard_entries(pairs, max_bytes)
    # reuse the stdlib writer into memory via a tiny shim
    class _MemExtractor(_Extractor):
        def __init__(self):
            self.prog, self.max_total = None, max_bytes
            self.created, self._made, self._dir_modes, self._renamed = [], [], [], {}
            self.root = Path("/nonexistent")

        def make_dir(self, entry, rel):
            pass

        def make_symlink(self, entry, rel):
            raise ArchiveError("Links cannot be previewed.", "unsafe")

        def write_file(self, entry, rel, src):
            _write_stream(src, buf, entry, None, max_bytes)

    _extract_stdlib(info, pairs, _MemExtractor())
    return buf.getvalue()


def cache_root() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "dasma" / "archive-cache"


def _cache_dir(archive: str) -> Path:
    try:
        st = os.stat(archive)
        seed = f"{os.path.abspath(archive)}\0{st.st_mtime_ns}\0{st.st_size}"
    except OSError:
        seed = os.path.abspath(archive)
    return cache_root() / hashlib.sha256(seed.encode()).hexdigest()[:20]


def cache_path_for(archive: str, inner: str) -> Path:
    """Where an entry would be extracted for preview (may not exist yet).
    The inner folder structure is preserved, so Quick Look's prev/next sees
    the entry's real siblings once they are extracted too."""
    inner = inner.strip("/")
    return _cache_dir(archive) / inner if inner else _cache_dir(archive)


def _prune_cache(keep: Path, budget: int = 2 << 30):
    root = cache_root()
    try:
        dirs = [d for d in root.iterdir() if d.is_dir()]
    except OSError:
        return
    sized = []
    total = 0
    for d in dirs:
        try:
            n = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            sized.append((d.stat().st_mtime, n, d))
            total += n
        except OSError:
            continue
    for _mtime, n, d in sorted(sized):
        if total <= budget:
            break
        if d == keep:
            continue
        shutil.rmtree(d, ignore_errors=True)
        total -= n


def extract_entry_to_cache(archive: str, inner: str, max_bytes: int = QL_MAX_BYTES,
                           prog: "Progress | None" = None) -> Path:
    """Extract one file entry to the preview cache (atomic, reused while the
    archive is unchanged).  Capped: a huge entry refuses instead of filling
    the disk.  Call off the UI thread."""
    info = list_archive(archive)
    e = info.entry(inner)
    if e is None:
        raise ArchiveError(f"“{inner}” is not in this archive.", "not_found")
    if e.is_dir:
        raise ArchiveError(f"“{e.name}” is a folder inside the archive.", "not_found")
    if e.kind == "symlink":
        target, unsafe = _norm_inner(os.path.join(e.parent, e.linkname))
        if unsafe or not target or target == e.path:
            raise ArchiveError(f"Unsafe link in archive: {e.raw}", "unsafe")
        return extract_entry_to_cache(archive, target, max_bytes, prog)
    _guard_entries([(e, e.name)], max_bytes)
    dest = cache_path_for(archive, e.path)
    if dest.is_file() and (e.size < 0 or dest.stat().st_size == e.size):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = dest.parent / f".part-{os.getpid()}-{threading.get_ident()}"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True)
    try:
        # extract under the entry's own name, then rename into place
        made = extract_entries(archive, [e.path], str(tmp_dir), prog, max_bytes)
        src = made[0] if made else tmp_dir / e.name
        if dest.exists() or dest.is_symlink():
            dest.unlink()
        os.replace(src, dest)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    _prune_cache(_cache_dir(archive))
    return dest


def extract_siblings_to_cache(archive: str, inner: str, max_each: int = 256 << 20,
                              max_total: int = 1 << 30) -> list:
    """Best-effort: also extract the entry's folder-mates (bounded), so Quick
    Look prev/next can step through them.  Returns the paths extracted."""
    info = list_archive(archive)
    e = info.entry(inner)
    if e is None:
        return []
    out, total = [], 0
    for sib in info.child_entries(e.parent):
        if sib.is_dir or sib.unsafe or sib.encrypted or sib.kind not in ("file", "hardlink"):
            continue
        if sib.size > max_each or total + max(sib.size, 0) > max_total:
            continue
        try:
            out.append(extract_entry_to_cache(archive, sib.path, max_each))
            total += max(sib.size, 0)
        except Exception:  # noqa: BLE001 - siblings are a nicety, never an error
            continue
    return out
