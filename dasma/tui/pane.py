"""One browsing pane: a folder (or search results), its sorted / grouped / filtered rows, the cursor and the history.

Contains: Header (a group title row), Pane.  No drawing and no terminal here, so it is easy to test.
Reading a folder, sorting it and searching all run on worker threads; poll() (called by the main loop) takes the
results over, so the screen never waits for the disk.
Send this file for: how a folder is read / sorted / grouped / searched in the terminal UI, cursor and history rules.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass

from dasma.core import native
from dasma.tui import model

SEARCH_MAX = 4000


@dataclass
class Header:
    title: str
    count: int = 0


class Pane:
    def __init__(self, path: str, st, wake=lambda: None, sync: bool = False):
        self.st, self.wake, self.sync = st, wake, sync
        self.cwd = os.path.abspath(path)
        self.all: list[model.Entry] = []
        self._sorted: list[model.Entry] | None = None
        self.view: list[model.Entry] = []
        self.disp: list = []                  # view entries plus group Headers
        self.vpos: list[int] = []             # view index -> index in disp
        self.cur = self.top = 0
        self.rows = 20
        self.marks: set[str] = set()
        self.filter = ""
        self.show_hidden = bool(st.hidden)
        self.sort_key, self.asc, self.group = st.sort, bool(st.asc), st.group
        self.back: list[str] = []
        self.fwd: list[str] = []
        self.loading = False
        self.notice = ""                      # the last error, for the status line (taken by the app)
        self.search_mode = ""                 # "", "name" or "text"
        self.search_query = ""
        self.search_truncated = False
        self._job = None
        self._cancel = False
        self._found: list = []
        self._search_done = True
        self._gen = 0
        self._result: tuple | None = None
        self._lock = threading.Lock()
        self._focus = ""
        self._last_rebuild = 0.0
        self.load(self.cwd)

    # ── loading ────────────────────────────────────────────────────────────
    def load(self, path: str, focus: str = "", keep_cursor: bool = False):
        self.end_search(reload=False)
        self.cwd = path
        self._gen += 1
        gen = self._gen
        self.loading = True
        self._focus = focus
        if not keep_cursor:
            self.cur = self.top = 0
        self.all, self._sorted, self.view, self.disp, self.vpos = [], None, [], [], []
        key, asc, grp = self.sort_key, self.asc, self.group
        ff, hl = bool(self.st.folders_first), bool(self.st.hidden_last)

        def work():
            try:
                ents = model.read_dir(path, cancelled=lambda: gen != self._gen)
                ents = model.sort_entries(ents, key, asc, ff, hl, grp)
                res = (gen, path, ents, None)
            except OSError as e:
                res = (gen, path, [], e)
            with self._lock:
                self._result = res
            self.wake()
        if self.sync:
            work()
            self.poll()
        else:
            threading.Thread(target=work, daemon=True, name="dasma-tui-load").start()

    def poll(self) -> bool:
        """Take over finished work.  Returns True when something changed."""
        changed = False
        with self._lock:
            res, self._result = self._result, None
        if res is not None:
            gen, path, ents, err = res
            if gen == self._gen:
                changed = True
                self.loading = False
                if err is not None:
                    self.notice = f"{path}: {err.strerror or err}"
                    if self.back and not self.all:
                        self.load(self.back.pop())
                else:
                    self.all, self._sorted = ents, ents
                    self.rebuild()
                    if self._focus:
                        for i, e in enumerate(self.view):
                            if e.name == self._focus:
                                self.cur = i
                                break
                    self.ensure_visible()
        if self.search_mode:
            changed |= self._poll_search()
        return changed

    def resort(self):
        """The sort / group / hidden settings changed: sort what is here again (folder reload when grouping needs it)."""
        if self.search_mode:
            self._sorted = None
            self.rebuild()
        else:
            self.load(self.cwd, focus=self.current().name if self.current() else "", keep_cursor=True)

    def rebuild(self):
        if self._sorted is None:
            self._sorted = model.sort_entries(self.all, self.sort_key, self.asc, bool(self.st.folders_first),
                                              bool(self.st.hidden_last), self.group)
        f = self.filter.lower()
        self.view = [e for e in self._sorted if (self.show_hidden or not e.hidden) and (not f or f in e.name.lower())]
        self.disp, self.vpos = [], []
        last = None
        counts: dict = {}
        if self.group and not self.search_mode:
            for e in self.view:
                counts[e._g] = counts.get(e._g, 0) + 1
        for e in self.view:
            if self.group and not self.search_mode and e._g != last:
                self.disp.append(Header(e._g[1], counts[e._g]))
                last = e._g
            self.vpos.append(len(self.disp))
            self.disp.append(e)
        self._last_rebuild = time.monotonic()
        self.clamp()

    # ── cursor ─────────────────────────────────────────────────────────────
    def clamp(self):
        n = len(self.view)
        self.cur = max(0, min(self.cur, n - 1)) if n else 0
        self.ensure_visible()

    def ensure_visible(self):
        rows = max(1, self.rows)
        if not self.view:
            self.top = 0
            return
        d = self.vpos[self.cur]
        need = d - 1 if d > 0 and isinstance(self.disp[d - 1], Header) else d
        if need < self.top:
            self.top = need
        elif d >= self.top + rows:
            self.top = d - rows + 1
        self.top = max(0, min(self.top, max(0, len(self.disp) - rows)))

    def move(self, delta: int):
        self.cur += delta
        self.clamp()

    def set_cursor(self, i: int):
        self.cur = i
        self.clamp()

    def current(self) -> model.Entry | None:
        return self.view[self.cur] if self.view else None

    def targets(self) -> list[str]:
        """The marked files, or the one under the cursor."""
        if self.marks:
            return [e.path for e in self.all if e.path in self.marks]
        e = self.current()
        return [e.path] if e else []

    def row_to_view(self, y: int) -> int | None:
        """View index of the screen row y (0 = first list row), None for a header or an empty row."""
        d = self.top + y
        if 0 <= d < len(self.disp) and isinstance(self.disp[d], model.Entry):
            return self._view_index(d)
        return None

    def _view_index(self, d: int) -> int:
        lo, hi = 0, len(self.vpos) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if self.vpos[mid] < d:
                lo = mid + 1
            else:
                hi = mid
        return lo

    # ── navigation ─────────────────────────────────────────────────────────
    def goto(self, path: str, push: bool = True, focus: str = "") -> bool:
        path = os.path.abspath(path)
        if not os.path.isdir(path):
            self.notice = "Not a folder: " + path
            return False
        if not os.access(path, os.R_OK | os.X_OK):
            self.notice = "Permission denied"
            return False
        if push and path != self.cwd:
            self.back.append(self.cwd)
            self.fwd.clear()
        self.marks.clear()
        self.filter = ""
        self.st.remember_dir(path)
        self.load(path, focus=focus)
        return True

    def up(self):
        parent = os.path.dirname(self.cwd)
        if parent != self.cwd:
            self.goto(parent, focus=os.path.basename(self.cwd))

    def go_back(self):
        if self.back:
            self.fwd.append(self.cwd)
            self.goto(self.back.pop(), push=False)

    def go_forward(self):
        if self.fwd:
            self.back.append(self.cwd)
            self.goto(self.fwd.pop(), push=False)

    def reload(self):
        e = self.current()
        self.load(self.cwd, focus=e.name if e else "", keep_cursor=True)

    # ── search ─────────────────────────────────────────────────────────────
    def search(self, mode: str, query: str):
        """Find file names (mode "name") or text inside files ("text") below this folder."""
        query = query.strip()
        if not query:
            return
        self.end_search(reload=False)
        self._gen += 1
        self.search_mode, self.search_query, self.search_truncated = mode, query, False
        self.all, self._sorted, self.view, self.disp, self.vpos = [], None, [], [], []
        self.cur = self.top = 0
        self.marks.clear()
        self.loading = True
        self._cancel = False
        self._search_done = False
        self._found = []
        root, hidden = self.cwd, self.show_hidden
        tokens = query.lower().split()
        if mode == "name":
            job = native.search_names([root], tokens, hidden, SEARCH_MAX + 1)
        else:
            job = native.grep(root, query, False, hidden, SEARCH_MAX + 1)
        self._job = job
        if job is None:
            threading.Thread(target=self._fallback, args=(mode, root, tokens, query, hidden), daemon=True,
                             name="dasma-tui-search").start()
        elif self.sync:
            while not self._search_done:
                self._poll_search()
                time.sleep(0.005)

    def end_search(self, reload: bool = True):
        if not self.search_mode:
            return
        self._cancel = True
        if self._job is not None:
            self._job.cancel()
            self._job.close()
            self._job = None
        self.search_mode = ""
        self.loading = False
        if reload:
            self.load(self.cwd, keep_cursor=False)

    def _poll_search(self) -> bool:
        recs: list = []
        if self._job is not None:
            r, done, cut = self._job.poll()
            recs += r
            if done:
                self._search_done = True
                self.search_truncated = cut
        with self._lock:
            if self._found:
                recs += self._found
                self._found = []
        if self._search_done and self._job is not None:
            self._job.close()
            self._job = None
        added = False
        for rec in recs:
            if len(self.all) >= SEARCH_MAX:
                self.search_truncated = True
                self._search_done = True
                break
            self.all.append(self._entry(rec))
            added = True
        if self._search_done and self.loading:
            self.loading = False
            added = True
            self._sorted = None
        if added and (self._search_done or time.monotonic() - self._last_rebuild > 0.15):
            if not self._search_done and self._sorted is None:
                self._sorted = self.all
            self.rebuild()
            return True
        return False

    def _entry(self, rec) -> model.Entry:
        root = self.cwd
        if self.search_mode == "text":
            path, line, text = rec[0], int(rec[1] or 0), rec[2]
            rel = os.path.relpath(path, root)
            e = model.Entry(f"{rel}:{line}  {text.strip()[:120]}", path, False)
            e.line = line
            return e
        kind, path, size, mtime = rec[0], rec[1], rec[2], rec[3]
        return model.Entry(os.path.relpath(path, root), path, kind == "d", False, None, int(size), float(mtime))

    def _fallback(self, mode, root, tokens, query, hidden):
        """No native core: walk the folders in Python (names) or let grep look inside the files (text)."""
        out: list = []

        def flush(force=False):
            if out and (force or len(out) >= 50):
                with self._lock:
                    self._found += out
                out.clear()
                self.wake()
        try:
            if mode == "name":
                n = 0
                for base, dirs, files in os.walk(root):
                    if self._cancel or n >= SEARCH_MAX:
                        break
                    if not hidden:
                        dirs[:] = [d for d in dirs if not d.startswith(".")]
                    for name, is_dir in [(d, True) for d in dirs] + [(f, False) for f in files]:
                        if not hidden and name.startswith("."):
                            continue
                        low = name.lower()
                        if all(t in low for t in tokens):
                            p = os.path.join(base, name)
                            try:
                                st = os.lstat(p)
                                out.append(["d" if is_dir else "f", p, st.st_size, st.st_mtime])
                            except OSError:
                                continue
                            n += 1
                            flush()
            else:
                tool = shutil.which("rg") or shutil.which("grep")
                if tool:
                    cmd = ([tool, "-n", "-i", "-F", "--no-heading", "--color", "never", "-I"] +
                           ([] if hidden else []) + ["--", query, root]) if tool.endswith("rg") else \
                          [tool, "-rIn", "-i", "-F", "--", query, root]
                    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                         errors="replace")
                    n = 0
                    for line in p.stdout:
                        if self._cancel or n >= SEARCH_MAX:
                            p.kill()
                            break
                        parts = line.rstrip("\n").split(":", 2)
                        if len(parts) == 3 and parts[1].isdigit():
                            out.append(parts)
                            n += 1
                            flush()
                    p.wait()
        finally:
            flush(True)
            self._search_done = True
            self.wake()
