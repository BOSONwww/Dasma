"""The search itself (runs in a background thread).

Smart query: plain words match fuzzy (subsequence) as well as substring;
filters type:video|image|audio|pdf|doc|folder, ext:mkv, size:>100mb / <1gb,
date:today|week|month|year, hidden:yes|no.  Ranking: exact > prefix > word
start > substring > fuzzy, recent files boosted, deep paths penalised.
fd single-walk (subsequence regex covers substring + fuzzy) when fd is
installed, native Rust substring + a fuzzy-only sweep otherwise, scandir
walk as the last fallback.  First batch streams immediately; stale jobs
are cancelled.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

from PyQt6.QtCore import QObject, QRunnable, pyqtSignal

from dasma.core import native


SEARCH_MAX = 4000
PSEUDO_TOP = {"proc", "sys", "dev", "run", "snap"}

_TYPE_EXT = {
    "video": {".mkv", ".mp4", ".webm", ".avi", ".mov", ".m4v", ".ts", ".wmv", ".flv"},
    "image": {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".avif", ".svg", ".heic"},
    "audio": {".mp3", ".flac", ".opus", ".ogg", ".wav", ".m4a", ".aac"},
    "pdf": {".pdf"},
    "doc": {".pdf", ".txt", ".md", ".docx", ".odt", ".xlsx", ".pptx", ".csv"},
}


def parse_query(text: str):
    """(tokens, filters dict) — filters: type/ext/size/date/hidden."""
    tokens, filters = [], {}
    for raw in text.split():
        low = raw.lower()
        if ":" in low:
            k, _, v = low.partition(":")
            if k in ("type", "ext", "size", "date", "hidden") and v:
                filters[k] = v
                continue
        tokens.append(low)
    return tokens, filters


def _subseq(needle: str, hay: str) -> bool:
    pos = -1
    for c in needle:                       # str.find scans in C
        pos = hay.find(c, pos + 1)
        if pos < 0:
            return False
    return True


def score_name(tokens: list, low: str) -> float | None:
    """Lower is better; None = no match.  Fuzzy subsequence counts, worse."""
    if not tokens:
        return 50.0
    total = 0.0
    joined = " ".join(tokens)
    if low == joined:
        return 0.0
    for t in tokens:
        if low.startswith(t):
            total += 10
            continue
        idx = low.find(t)
        if idx >= 0:
            # word-start bonus; the regex only runs for substring hits
            # (the old order ran it for every file in the tree)
            total += 20 if re.search(r"(^|[\W_])" + re.escape(t), low) else 30 + idx * 0.1
        elif len(t) >= 3 and _subseq(t, low):
            total += 60
        else:
            return None
    return total + min(len(low), 80) * 0.05


def _size_ok(spec: str, size: int) -> bool:
    m = re.match(r"([<>]=?)?([0-9.]+)(kb|mb|gb|b)?$", spec)
    if not m:
        return True
    op, num, unit = m.group(1) or ">", float(m.group(2)), m.group(3) or "mb"
    limit = num * {"b": 1, "kb": 1024, "mb": 1024**2, "gb": 1024**3}[unit]
    return {">": size > limit, ">=": size >= limit, "<": size < limit, "<=": size <= limit}[op]


def _date_ok(spec: str, mtime: float) -> bool:
    span = {"today": 86400, "week": 7 * 86400, "month": 30 * 86400, "year": 365 * 86400}.get(spec)
    return True if span is None else (time.time() - mtime) <= span



class Cancel:
    stop = False


class SearchSignals(QObject):
    batch = pyqtSignal(int, list)
    done = pyqtSignal(int, bool)


def _fd_bin() -> str | None:
    return shutil.which("fd") or shutil.which("fdfind")


def all_roots() -> list[list[str]]:
    """'Everywhere': your home first, then the rest of the filesystem."""
    home = str(Path.home())
    rest: list[str] = []
    try:
        tops = sorted(os.listdir("/"))
    except OSError:
        tops = []
    for d in tops:
        p = "/" + d
        if d in PSEUDO_TOP or os.path.islink(p) or not os.path.isdir(p):
            continue
        if p == os.path.dirname(home):                    # /home → other users only
            try:
                for c in sorted(os.listdir(p)):
                    cp = os.path.join(p, c)
                    if cp != home and os.path.isdir(cp) and not os.path.islink(cp):
                        rest.append(cp)
            except OSError:
                pass
        else:
            rest.append(p)
    return [[home], rest]


class SearchJob(QRunnable):
    """Streams matches in batches; uses `fd` when installed, a scandir walk otherwise."""

    def __init__(self, gen, text, passes, hidden, signals, cancel):
        super().__init__()
        self.gen, self.passes, self.hidden = gen, passes, hidden
        self.signals, self.cancel = signals, cancel
        self.tokens, self.filters = parse_query(text)
        if self.filters.get("hidden") in ("yes", "true", "1"):
            self.hidden = True
        elif self.filters.get("hidden") in ("no", "false", "0"):
            self.hidden = False
        self.seen: set[str] = set()
        self.batch: list = []
        self.count = 0
        self.t_last = time.monotonic()
        self.truncated = False
        self._flushed = False               # first batch goes out at once, not after 80 items / 120 ms
        self._now = time.time()             # ranking "recent" boost: one clock read per job, not per hit

    def _rank(self, low: str, path: str = "", mtime: float = 0.0, sc: float | None = None) -> float:
        if sc is None:
            sc = score_name(self.tokens, low)
        if sc is None:
            sc = 90.0
        age_days = max(0.0, (self._now - mtime) / 86400) if mtime else 365.0
        sc -= max(0.0, 6.0 - age_days * 0.05)          # recent files float up
        sc += path.count("/") * 0.35                    # shallow beats deep
        return sc

    def _passes_filters(self, path: str, isdir: bool, size: int, mtime: float) -> bool:
        f = self.filters
        if not f:
            return True
        ext = os.path.splitext(path)[1].lower()
        if "type" in f:
            t = f["type"]
            if t == "folder":
                if not isdir:
                    return False
            elif isdir or ext not in _TYPE_EXT.get(t, set()):
                return False
        if "ext" in f and ext != "." + f["ext"].lstrip("."):
            return False
        if "size" in f and not isdir and not _size_ok(f["size"], size):
            return False
        if "date" in f and not _date_ok(f["date"], mtime):
            return False
        return True

    def _flush(self):
        if self.batch:
            try:
                self.signals.batch.emit(self.gen, self.batch)
            except RuntimeError:                      # its window was closed meanwhile
                pass
            self.batch = []
            self._flushed = True
        self.t_last = time.monotonic()

    def _maybe_flush(self):
        if self.batch and (not self._flushed or len(self.batch) >= 80
                           or time.monotonic() - self.t_last > 0.12):
            self._flush()

    def _emit(self, path: str, sc: float | None = None) -> bool:
        """False → stop the whole search."""
        if path in self.seen:
            return True
        name = os.path.basename(path)
        low = name.lower()
        if sc is None:
            sc = score_name(self.tokens, low)
            if sc is None:
                return True
        try:
            st = os.lstat(path)
        except OSError:
            return True
        isdir = stat.S_ISDIR(st.st_mode)
        if not self._passes_filters(path, isdir, st.st_size, st.st_mtime):
            return True
        self.seen.add(path)
        self.batch.append((path, name, isdir, st.st_size, st.st_mtime,
                           self._rank(low, path, st.st_mtime, sc)))
        self.count += 1
        self._maybe_flush()
        if self.count >= SEARCH_MAX:
            self.truncated = True
            return False
        return not self.cancel.stop

    def _run_native(self, roots: list[str]) -> bool:
        """The Rust core walks every folder in parallel and hands the matches back in batches."""
        job = native.search_names(roots, self.tokens, self.hidden, SEARCH_MAX + 1)
        if job is None:
            return self._walk(roots)
        try:
            while True:
                recs, done, cut = job.poll()
                for kind, path, size, mtime in recs:
                    if path in self.seen:
                        continue
                    name = os.path.basename(path)
                    if not self._passes_filters(path, kind == "d", int(size), float(mtime)):
                        continue
                    self.seen.add(path)
                    self.batch.append((path, name, kind == "d", int(size), float(mtime),
                                       self._rank(name.lower(), path, float(mtime))))
                    self.count += 1
                    if self.count >= SEARCH_MAX:
                        self.truncated = True
                        self._flush()
                        return False
                self._maybe_flush()
                if self.cancel.stop:
                    return False
                if done:
                    if cut:
                        self.truncated = True
                    return not cut
                time.sleep(0.003)
        finally:
            job.cancel()
            job.close()

    def _run_fd(self, fd: str, roots: list[str], fuzzy: bool = False) -> bool:
        cmd = [fd, "-i", "-I", "-a", "--color", "never"]
        if self.hidden:
            cmd.append("-H")
        # push ext/type filters into fd (extension match is case-insensitive);
        # _emit still checks every filter, so this only needs to be a superset
        f = self.filters
        if f.get("ext"):
            cmd += ["-e", f["ext"].lstrip(".")]
        elif f.get("type") == "folder":
            cmd += ["-t", "d"]
        elif f.get("type") in _TYPE_EXT:
            for ext in sorted(_TYPE_EXT[f["type"]]):
                cmd += ["-e", ext.lstrip(".")]
        if not self.tokens:
            cmd += ["--", "."] + roots          # stream everything, filter+rank here
        elif fuzzy:
            # One walk for substring AND fuzzy: a subsequence regex for the
            # longest token is a superset of both match kinds; _emit then
            # scores/ranks and checks the remaining tokens.  This replaces
            # the old native-substring + Python-fuzzy double scan.
            token = max(self.tokens, key=len)
            cmd += ["--", ".*".join(re.escape(c) for c in token)] + roots
        else:
            cmd += ["-F", "--", max(self.tokens, key=len)] + roots
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    text=True, errors="replace")
        except OSError:
            return self._walk(roots)
        go = True
        try:
            for line in proc.stdout:
                if self.cancel.stop:
                    go = False
                    break
                if not self._emit(line.rstrip("\n").rstrip("/") or "/"):
                    go = False
                    break
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdout.close()
        return go

    def _walk(self, roots: list[str]) -> bool:
        stack = list(reversed(roots))
        tokens, hidden = self.tokens, self.hidden
        while stack:
            if self.cancel.stop:
                return False
            try:
                it = os.scandir(stack.pop())
            except OSError:
                continue
            subs = []
            with it:
                for e in it:
                    if self.cancel.stop:
                        return False
                    name = e.name
                    if not hidden and name.startswith("."):
                        continue
                    sc = score_name(tokens, name.lower())
                    if sc is not None and not self._emit(e.path, sc):
                        return False
                    try:
                        if e.is_dir(follow_symlinks=False):
                            subs.append(e.path)
                    except OSError:
                        pass
            stack.extend(reversed(subs))
        return True

    def _fuzzy_sweep(self, roots: list[str]) -> bool:
        """Near-misses only, after the native substring search found < 25.
        The native pass already returned every all-substring match, so this
        sweep skips those without scoring/lstat-ing them and only checks
        whether a long token matches as a subsequence.  When every token is
        short (< 3) no fuzzy match can exist, so there is no sweep at all."""
        tokens = self.tokens
        if not any(len(t) >= 3 for t in tokens):
            return True
        hidden = self.hidden
        stack = list(reversed(roots))
        while stack:
            if self.cancel.stop:
                return False
            try:
                it = os.scandir(stack.pop())
            except OSError:
                continue
            subs = []
            with it:
                for e in it:
                    if self.cancel.stop:
                        return False
                    name = e.name
                    if not hidden and name.startswith("."):
                        continue
                    low = name.lower()
                    fuzzy = False
                    for t in tokens:
                        if t in low:
                            continue
                        if len(t) >= 3 and _subseq(t, low):
                            fuzzy = True
                        else:
                            fuzzy = False
                            break
                    if fuzzy and not self._emit(e.path):
                        return False
                    try:
                        if e.is_dir(follow_symlinks=False):
                            subs.append(e.path)
                    except OSError:
                        pass
            stack.extend(reversed(subs))
        return True

    def run(self):
        try:
            fd = _fd_bin()
            for roots in self.passes:
                roots = [r for r in roots if os.path.isdir(r)]
                if self.cancel.stop or not roots:
                    continue
                if self.filters:
                    # token pattern prefilters in fd; _emit applies the filters
                    ok = self._run_fd(fd, roots, fuzzy=any(len(t) >= 3 for t in self.tokens)) \
                        if fd else self._walk(roots)
                elif fd and self.tokens and any(len(t) >= 3 for t in self.tokens):
                    ok = self._run_fd(fd, roots, fuzzy=True)   # single walk: substring + fuzzy
                elif native.available() and self.tokens:
                    ok = self._run_native(roots)
                    if ok and self.count < 25 and not self.cancel.stop:
                        ok = self._fuzzy_sweep(roots)
                else:
                    ok = self._run_fd(fd, roots) if fd else self._walk(roots)
                if not ok:
                    break
        except Exception:
            pass
        self._flush()
        try:
            self.signals.done.emit(self.gen, self.truncated)
        except RuntimeError:                      # its window was closed meanwhile
            pass
