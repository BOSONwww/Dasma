"""File operations on disk (no UI).

Contains: unique_dest(), trash_dir(), move_to_trash(), restore_from_trash(), delete_permanently(),
copy_into(), move_into(), move_to_path(), dir_size().
Send this file for: trash behaviour, copy / move / delete logic, "name (copy)" naming.
"""
from __future__ import annotations

import errno
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote, unquote

from dasma.core import native

# Destination names claimed by in-flight operations (4.8 BUG-4): picking a
# free name and creating the file are two steps, so two concurrent batches
# could pick the same "(copy)" name and overwrite each other.  reserve_dest
# claims the name atomically; unique_dest also avoids claimed names.
_dest_lock = threading.Lock()
_reserved_dests: set[str] = set()


def _dest_taken(dest: Path) -> bool:
    return os.path.lexists(dest) or str(dest) in _reserved_dests


def unique_dest(folder: Path, name: str) -> Path:
    dest = folder / name
    if not _dest_taken(dest):
        return dest
    p = Path(name)
    stem, suf = (p.name[:-len("".join(p.suffixes))], "".join(p.suffixes)) if p.suffixes and not p.name.startswith(".") else (p.name, "")
    if len(suf) > 12:  # not a real multi-extension
        stem, suf = p.stem, p.suffix
    n = 1
    while True:
        tag = " (copy)" if n == 1 else f" (copy {n})"
        dest = folder / f"{stem}{tag}{suf}"
        if not _dest_taken(dest):
            return dest
        n += 1


def reserve_dest(folder: Path, name: str) -> Path:
    """Atomically claim a free destination name until release_dest()."""
    with _dest_lock:
        dest = unique_dest(folder, name)
        _reserved_dests.add(str(dest))
        return dest


def release_dest(dest: Path):
    with _dest_lock:
        _reserved_dests.discard(str(dest))


def trash_dir() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return base / "Trash"


def _device_trash_dirs(path: str) -> list[Path]:
    """Trash directories on the same device as `path` (for files on external / removable disks).
    Follows the freedesktop spec: $topdir/.Trash-$uid (created by the user) or $topdir/.Trash/$uid (admin-made)."""
    out: list[Path] = []
    try:
        st = os.stat(path)
    except OSError:
        return out
    mounts: list[tuple[int, str]] = []
    try:
        with open("/proc/mounts") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 2:
                    continue
                mp = parts[1].replace('\\040',' ').replace('\\011','\t').replace('\\012','\n').replace('\\134','\\')
                try:
                    mst = os.stat(mp)
                except OSError:
                    continue
                if mst.st_dev == st.st_dev:
                    mounts.append((len(mp), mp))
    except OSError:
        return out
    # the mount point containing `path` is the longest matching prefix
    mounts.sort(reverse=True)
    want = os.path.abspath(path)
    mp = None
    for _, m in mounts:
        if want == m or want.startswith(m.rstrip("/") + "/"):
            mp = m
            break
    if not mp:
        return out
    uid = os.getuid()
    for cand in (Path(mp) / f".Trash-{uid}", Path(mp) / ".Trash" / str(uid)):
        if (cand / "files").is_dir() and (cand / "info").is_dir():
            out.append(cand)
    return out


def find_trashed(orig: str) -> Path | None:
    """The item in any Trash that was deleted from `orig` (the newest one), or None.
    Looks in the home Trash and the Trash on the same device (for files on removable disks),
    so Undo also works for items `gio trash` sent to a topdir Trash."""
    want = os.path.abspath(orig)
    best, best_date = None, ""
    trash_dirs = [trash_dir()] + _device_trash_dirs(orig)
    seen = set()
    for t in trash_dirs:
        if t in seen:
            continue
        seen.add(t)
        info_dir = t / "info"
        if not info_dir.is_dir():
            continue
        for f in info_dir.glob("*.trashinfo"):
            try:
                txt = f.read_text()
            except OSError:
                continue
            m = re.search(r"^Path=(.*)$", txt, re.M)
            if not m:
                continue
            raw = unquote(m.group(1))
            if not os.path.isabs(raw):  # topdir trash stores Path relative to the mount point
                top = t.parent.parent if t.name.startswith(".Trash-") else t.parent.parent.parent
                raw = os.path.join(str(top), raw)
            if os.path.abspath(raw) != want:
                continue
            d = re.search(r"^DeletionDate=(.*)$", txt, re.M)
            date = d.group(1) if d else ""
            cand = t / "files" / f.name[:-len(".trashinfo")]
            if os.path.lexists(cand) and date >= best_date:
                best, best_date = cand, date
    return best


def move_to_trash(path: str) -> Path | None:
    """Trash `path`.  Returns where it now is inside the Trash when that is known (used by Undo)."""
    if shutil.which("gio"):
        r = subprocess.run(["gio", "trash", "--", path], capture_output=True, timeout=30)
        if r.returncode == 0:
            return find_trashed(path)
    # Use the device Trash when the file is on a removable / external disk (matches gio's behaviour),
    # otherwise the home Trash.  Falls back to the home Trash when the device has none yet (and creates it).
    target_trash = trash_dir()
    for t in _device_trash_dirs(path):
        if (t / "files").is_dir():
            target_trash = t
            break
    (target_trash / "files").mkdir(parents=True, exist_ok=True)
    (target_trash / "info").mkdir(parents=True, exist_ok=True)
    name = Path(path).name
    dest = target_trash / "files" / name
    n = 1
    while os.path.lexists(dest) or os.path.lexists(target_trash / "info" / f"{dest.name}.trashinfo"):
        n += 1
        dest = target_trash / "files" / f"{name}.{n}"
    info = ("[Trash Info]\nPath=%s\nDeletionDate=%s\n"
            % (quote(os.path.abspath(path)), time.strftime("%Y-%m-%dT%H:%M:%S")))
    try:
        (target_trash / "info" / f"{dest.name}.trashinfo").write_text(info)
    except OSError:
        (target_trash / "info" / f"{dest.name}.trashinfo").unlink(missing_ok=True)
        raise
    try:
        shutil.move(path, dest)
    except OSError:
        # the move failed — remove the orphaned .trashinfo so the Trash does not show a phantom entry
        (target_trash / "info" / f"{dest.name}.trashinfo").unlink(missing_ok=True)
        raise
    return dest


def _trash_info_for(p: Path) -> Path:
    if p.parent.name == "files":
        cand = p.parent.parent / "info" / f"{p.name}.trashinfo"
        if cand.exists():
            return cand
    return trash_dir() / "info" / f"{p.name}.trashinfo"


def restore_from_trash(path: str) -> Path:
    p = Path(path)
    info = _trash_info_for(p)
    if not info.exists():
        raise RuntimeError("No restore info for this item")
    m = re.search(r"^Path=(.*)$", info.read_text(), re.M)
    if not m:
        raise RuntimeError("Broken .trashinfo")
    raw = unquote(m.group(1))
    if not os.path.isabs(raw):
        t = info.parent.parent
        top = t.parent if t.name.startswith(".Trash-") else t.parent.parent
        raw = os.path.join(str(top), raw)
    target = Path(raw)
    target.parent.mkdir(parents=True, exist_ok=True)
    final = unique_dest(target.parent, target.name)
    shutil.move(str(p), str(final))
    info.unlink(missing_ok=True)
    return final


def _rmtree_force(p: Path):
    """rmtree that also removes folders without write permission (common inside the Trash)."""
    root = os.path.abspath(p)
    def onerror(func, fpath, _exc):
        try:
            parent = os.path.dirname(os.path.abspath(fpath))
            if parent == root or parent.startswith(root + os.sep):
                os.chmod(parent, 0o700)
            os.chmod(fpath, 0o700)
        except OSError:
            pass
        func(fpath)
    if sys.version_info >= (3, 12):
        shutil.rmtree(p, onexc=lambda f, fp, e: onerror(f, fp, e))
    else:
        shutil.rmtree(p, onerror=onerror)


def delete_permanently(path: str):
    p = Path(path)
    if not os.path.lexists(p):
        if p.parent.name == "info" and p.name.endswith(".trashinfo"):
            return
        raise FileNotFoundError(f"{p.name} is no longer there")
    if p.is_dir() and not p.is_symlink():
        _rmtree_force(p)
    else:
        p.unlink()
    if p.parent.name == "files":
        (p.parent.parent / "info" / f"{p.name}.trashinfo").unlink(missing_ok=True)


class Cancelled(Exception):
    """Raised inside a long operation when the user pressed Cancel."""


class Progress:
    """Live state of one batch of file operations, written by the worker thread and read by the UI (a timer polls it,
    so there is no signal flood).  Every operation has a weight (its size in bytes, or 1 for instant ones); the bar is
    finished weight + progress inside the running operation, divided by the total weight."""

    def __init__(self):
        self.cancelled = False
        self.indeterminate = True          # size not known yet (or an external tool is working)
        self.phase = "Preparing…"
        self.current = ""                  # name of the item being processed
        self.weights: list[float] = []
        self.total_w = 1.0
        self.finished_w = 0.0              # weight of the operations already done
        self.op_i = 0                      # running operation
        self.op_done = 0.0                 # bytes done inside the running operation
        self.op_files = 0                  # files the running operation was counted as
        self.bytes_total = 0               # only operations measured in bytes
        self.bytes_done = 0
        self.items = 0
        self.files_total = 0               # files / items the whole batch will touch
        self.files_done = 0

    # worker side
    def setup(self, weights: list[float], byte_total: int):
        self.weights = weights
        self.total_w = max(sum(weights), 1.0)
        self.bytes_total = byte_total
        self.items = len(weights)
        self.indeterminate = False

    def begin(self, i: int, name: str, files: int = 0):
        if i > 0:
            self.finished_w += self.weights[i - 1]
        self.op_i, self.op_done, self.current, self.op_files = i, 0.0, name, files

    def set_op_weight(self, w: float, files: int | None = None):
        """The real size of the running operation became known (an archive's content): replace the estimate."""
        w = max(float(w), 1.0)
        if self.op_i < len(self.weights):
            self.total_w += w - self.weights[self.op_i]
            self.bytes_total += int(w - self.weights[self.op_i])
            self.weights[self.op_i] = w
        if files is not None:
            self.files_total += files - self.op_files
            self.op_files = files

    def add_bytes(self, n: int):
        self.op_done += n
        self.bytes_done += n

    def check(self):
        if self.cancelled:
            raise Cancelled()

    # UI side
    @property
    def fraction(self) -> float:
        if self.indeterminate:
            return -1.0
        w = self.weights[self.op_i] if self.op_i < len(self.weights) else 0.0
        return min(1.0, (self.finished_w + min(self.op_done, w)) / self.total_w)


CHUNK = 4 * 1024 * 1024


def tree_stats(path: str, prog: "Progress | None" = None) -> tuple[int, int]:
    """(bytes, number of files) in a file or a whole folder (links count as nothing).  Stops early when `prog`
    is cancelled."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0, 0
    if not stat.S_ISDIR(st.st_mode):
        return (st.st_size, 1) if stat.S_ISREG(st.st_mode) else (0, 0)
    fast = native.tree_stats(path, prog.check if prog is not None else None)      # Rust, all cores
    if fast is not None:
        return fast[0], fast[1]
    total, files, stack = 0, 0, [path]
    while stack:
        if prog is not None:
            prog.check()
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        pass
        except OSError:
            pass
    return total, files


def tree_size(path: str, prog: "Progress | None" = None) -> int:
    return tree_stats(path, prog)[0]


# Kernel fast-copy (4.8.0): FICLONE reflink first (instant on btrfs/xfs,
# preserves holes), then copy_file_range in slices (in-kernel copy on
# ext4/tmpfs/cross-device where supported), then the old chunked loop.
# Progress + Cancel are honoured between slices; a failed fast path falls
# back to chunked copying from the offset already reached, so no byte is
# ever copied twice or skipped.  Filesystems that refuse a fast path are
# remembered per device pair, so a 2 000-file tree on ext4 does not pay a
# doomed ioctl per file.
_FICLONE = 0x40049409
_FAST_SLICE = 16 * 1024 * 1024
_no_clone: set = set()          # (src_dev, dst_dev) pairs without reflink
_no_cfr: set = set()            # (src_dev, dst_dev) pairs without copy_file_range
_FAST_REFUSED = frozenset((errno.ENOSYS, errno.EINVAL, errno.EXDEV,
                           getattr(errno, "EOPNOTSUPP", errno.EINVAL), errno.EPERM))


def _copy_file(src, dst, prog: "Progress | None"):
    """Copy a regular file, reporting bytes and honouring Cancel. Special files are refused:
    opening a FIFO would block forever and ignore Cancel."""
    st = os.lstat(src)
    if not stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode):
        raise RuntimeError(f"{Path(src).name} is a special file and cannot be copied")
    if prog is not None:
        prog.check()
    if stat.S_ISLNK(st.st_mode):                  # follow the link, as before
        if prog is None:
            return shutil.copy2(src, dst)
        with open(src, "rb") as f, open(dst, "wb") as g:
            while True:
                buf = f.read(CHUNK)
                if not buf:
                    break
                g.write(buf)
                prog.add_bytes(len(buf))
                prog.check()
        prog.files_done += 1
        shutil.copystat(src, dst)
        return dst
    size = st.st_size
    done = 0
    with open(src, "rb") as f, open(dst, "wb") as g:
        pair = (st.st_dev, os.fstat(g.fileno()).st_dev)
        cloned = False
        if size and pair not in _no_clone:
            try:
                import fcntl
                fcntl.ioctl(g.fileno(), _FICLONE, f.fileno())
                cloned = True
            except (OSError, ImportError) as e:
                if isinstance(e, ImportError) or e.errno in _FAST_REFUSED:
                    _no_clone.add(pair)
                g.truncate(0)                     # a refused clone leaves dst untouched; be sure
                g.seek(0)
        if cloned:
            done = size
            if prog is not None:
                prog.add_bytes(size)
        else:
            if pair not in _no_cfr and hasattr(os, "copy_file_range"):
                try:
                    while done < size:
                        n = os.copy_file_range(f.fileno(), g.fileno(),
                                               min(_FAST_SLICE, size - done))
                        if n <= 0:                # source shrank under us: chunked loop sees EOF
                            break
                        done += n
                        if prog is not None:
                            prog.add_bytes(n)
                            prog.check()
                except OSError as e:
                    if e.errno in _FAST_REFUSED:
                        _no_cfr.add(pair)
                    elif done == 0:
                        raise                     # a real I/O error, not a refusal
                    # refused mid-copy: finish chunked from `done` below
            if done < size:                       # chunked fallback / remainder
                f.seek(done)
                g.seek(done)
                while True:
                    buf = f.read(CHUNK)
                    if not buf:
                        break
                    g.write(buf)
                    done += len(buf)
                    if prog is not None:
                        prog.add_bytes(len(buf))
                        prog.check()
    if prog is not None:
        prog.check()
        prog.files_done += 1
    shutil.copystat(src, dst)
    return dst


def copy_into(src: str, folder: Path, prog: "Progress | None" = None, name: str | None = None) -> Path:
    s = Path(src)
    dest = reserve_dest(folder, name or s.name)
    try:
        if s.is_dir() and not s.is_symlink():
            if str(dest.resolve()).startswith(str(s.resolve()) + os.sep):
                raise RuntimeError("Can't copy a folder into itself")
            shutil.copytree(s, dest, symlinks=True, copy_function=lambda a, b: _copy_file(a, b, prog))
        elif s.is_symlink():
            shutil.copy2(s, dest, follow_symlinks=False)
        else:
            _copy_file(s, dest, prog)
    except BaseException:
        if dest.is_dir() and not dest.is_symlink():
            shutil.rmtree(dest, ignore_errors=True)
        else:
            dest.unlink(missing_ok=True)
        raise
    finally:
        release_dest(dest)
    return dest


def move_into(src: str, folder: Path, prog: "Progress | None" = None, name: str | None = None) -> Path:
    s = Path(src)
    if name is None and s.parent.resolve() == folder.resolve():
        return s
    if s.is_dir() and not s.is_symlink() and (
            str(folder.resolve()) == str(s.resolve())
            or str(folder.resolve()).startswith(str(s.resolve()) + os.sep)):
        raise RuntimeError("Can't move a folder into itself")
    dest = reserve_dest(folder, name or s.name)
    try:
        os.rename(s, dest)                     # same filesystem: instant
        return dest
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    finally:
        release_dest(dest)
    done = copy_into(src, folder, prog, name)  # another disk: copy (with progress), then remove the original
    delete_permanently(src)
    return done


def prune_empty(path: str):
    """After a folder was merged away: remove it (and its sub-folders) when nothing but empty folders is left."""
    p = Path(path)
    if not p.is_dir() or p.is_symlink():
        return
    for root, dirs, files in os.walk(p, topdown=False):
        if not files:
            for d in dirs:
                try:
                    os.rmdir(os.path.join(root, d))
                except OSError:
                    pass
    try:
        os.rmdir(p)
    except OSError:
        pass                                   # something that was skipped is still inside: leave it


def move_to_path(src: str, target: str) -> Path:
    """Move `src` so that it ends up exactly at `target` (used by Undo / Redo and rename undo).
    If something already sits at `target`, the item gets a free "(copy)" name next to it instead."""
    t = Path(target)
    t.parent.mkdir(parents=True, exist_ok=True)
    final = reserve_dest(t.parent, t.name)
    try:
        shutil.move(str(src), str(final))
    finally:
        release_dest(final)
    return final


def make_symlink(target: str, folder: Path) -> Path:
    """Create a symbolic link to `target` inside `folder` (named "link to <name>")."""
    link = reserve_dest(folder, f"link to {Path(target).name}")
    try:
        os.symlink(target, link)
    finally:
        release_dest(link)
    return link


def dir_size(path: str, budget: float = 1.5) -> tuple[int, bool]:
    fast = native.tree_stats(path, None, budget)
    if fast is not None:
        return fast[0], fast[2]
    total, t0, complete = 0, time.time(), True
    stack = [path]
    while stack:
        if time.time() - t0 > budget:
            return total, False
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total, complete
