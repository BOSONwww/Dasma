"""Base classes of the Tools tab.

Contains: Tool (inherit from it to write a tool), ToolCtx (log / progress / run / check),
ToolJob, ToolSignals, ToolCancelled, helpers bin_of(), make_dir(), unique_dest(),
terminal_cmd(), and the one-slot undo manifest (write_undo_manifest / read_undo_manifest).
Send this file for: how tools run, the API tools can use.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QRunnable, pyqtSignal

from dasma.core.system import find_terminal

if TYPE_CHECKING:  # only for readers / IDEs — never runs, so it cannot create import cycles
    from dasma.tools.form import ToolForm


def bin_of(*names: str) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def make_dir(folder: Path, name: str) -> Path:
    d, n = folder / name, 2
    while os.path.lexists(d):
        d = folder / f"{name} {n}"
        n += 1
    return d


def unique_dest(folder: Path, name: str, taken=()) -> Path:
    """folder/name, or "name (copy).ext" / "name (copy 2).ext" … — never an existing path.

    `taken` holds extra paths to treat as occupied (names a plan is about to create)."""
    folder = Path(folder)
    busy = {str(p) for p in taken}
    dest = folder / name
    if not os.path.lexists(dest) and str(dest) not in busy:
        return dest
    p = Path(name)
    suffixes = "".join(p.suffixes)
    if suffixes and not p.name.startswith(".") and len(suffixes) <= 12:
        stem, suf = p.name[:-len(suffixes)], suffixes
    else:
        stem, suf = p.stem, p.suffix
    n = 1
    while True:
        dest = folder / f"{stem} {'(copy)' if n == 1 else f'(copy {n})'}{suf}"
        if not os.path.lexists(dest) and str(dest) not in busy:
            return dest
        n += 1


# ── one-slot undo manifest ───────────────────────────────────────────────────
# A tool that moves/renames things records [(current, original), …] here; the
# form then offers "Undo last run". One manifest per tool name, replaced by
# the next run, deleted by a successful undo — bounded by construction.
UNDO_CAP = 50_000


def undo_manifest_path(name: str) -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "tool"
    return Path(base) / "dasma" / "tool-undo" / f"{slug}.json"


def write_undo_manifest(name: str, pairs) -> Path:
    pairs = [[str(a), str(b)] for a, b in list(pairs)[:UNDO_CAP]]
    path = undo_manifest_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"tool": name, "pairs": pairs}), encoding="utf-8")
    os.replace(tmp, path)
    return path


def read_undo_manifest(name: str) -> list:
    try:
        data = json.loads(undo_manifest_path(name).read_text(encoding="utf-8"))
        return [(Path(a), Path(b)) for a, b in data.get("pairs", [])][:UNDO_CAP]
    except (OSError, ValueError, TypeError):
        return []


def clear_undo_manifest(name: str):
    try:
        undo_manifest_path(name).unlink()
    except OSError:
        pass


def terminal_cmd(script: str) -> list | None:
    """Command line that runs `script` inside whatever terminal emulator is installed."""
    term = find_terminal()
    if not term:
        return None
    parts = term.split()
    name = os.path.basename(parts[0])
    sh = ["sh", "-c", script]
    if name in ("kitty", "foot", "footclient"):
        return parts + sh
    if name == "wezterm":
        return parts + ["start", "--"] + sh
    if name in ("gnome-terminal", "kgx", "ptyxis"):
        return parts + ["--"] + sh
    return parts + ["-e"] + sh


class ToolCancelled(Exception):
    pass


class ToolSignals(QObject):
    log = pyqtSignal(str)
    progress = pyqtSignal(float)          # 0..1, negative = unknown
    finished = pyqtSignal(list, str)      # output paths, error ("" = fine)


class ToolCtx:
    """Handed to a running tool: logging, progress, cancel and a subprocess runner."""

    def __init__(self, sig: ToolSignals):
        self.sig = sig
        self.cancelled = False
        self.proc = None
        self.outputs: list[str] = []
        self.partial: list = []           # files / folders to delete if the task fails
        self.failed = 0
        self.last_err = ""
        self.base, self.span = 0.0, 1.0

    def log(self, msg):
        self.sig.log.emit(str(msg))

    def progress(self, v: float):
        self.sig.progress.emit(-1.0 if v < 0 else self.base + min(1.0, float(v)) * self.span)

    def stage(self, i: int, n: int):
        self.base, self.span = i / n, 1.0 / n

    def check(self):
        if self.cancelled:
            raise ToolCancelled()

    def cancel(self):
        self.cancelled = True
        p = self.proc
        if p is not None and p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except OSError:
                pass

    def finish(self, *paths):
        self.outputs += [str(p) for p in paths]
        self.partial.clear()

    def cleanup(self):
        for p in self.partial:
            try:
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p, ignore_errors=True)
                elif os.path.lexists(p):
                    os.remove(p)
            except OSError:
                pass
        self.partial.clear()

    def run(self, cmd: list, cwd: str | None = None, env: dict | None = None, quiet: bool = False) -> str:
        """Run a command, stream its output to the log, raise RuntimeError on failure."""
        self.check()
        cmd = [str(c) for c in cmd]
        self.log("$ " + " ".join(shlex.quote(c) for c in cmd))
        try:
            p = subprocess.Popen(cmd, cwd=cwd, env={**os.environ, **(env or {})}, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 errors="replace", bufsize=1, start_new_session=True)
        except FileNotFoundError:
            raise RuntimeError(f"“{Path(cmd[0]).name}” is not installed") from None
        self.proc = p
        tail: list[str] = []
        for line in p.stdout:
            line = line.rstrip()
            if line:
                tail = (tail + [line])[-60:]
                if not quiet:
                    self.log("  " + line)
        rc = p.wait()
        self.proc = None
        self.check()
        if rc != 0:
            raise RuntimeError("\n".join(tail[-6:]) or f"{Path(cmd[0]).name} exited with code {rc}")
        return "\n".join(tail)


class ToolJob(QRunnable):
    def __init__(self, tool, ctx: ToolCtx, files: list, outdir, opts: dict, action: str = "run"):
        super().__init__()
        self.tool, self.ctx, self.files, self.outdir, self.opts = tool, ctx, files, outdir, opts
        self.action = action

    def run(self):
        err = ""
        try:
            if self.action == "undo":
                self.tool.undo(self.ctx, self.files, self.outdir, self.opts)
            else:
                self.tool.process_all(self.ctx, self.files, self.outdir, self.opts)
            if self.ctx.failed and not self.ctx.outputs:
                err = self.ctx.last_err or "failed"
        except ToolCancelled:
            self.ctx.cleanup()
            err = "cancelled"
        except Exception as e:  # noqa: BLE001
            self.ctx.cleanup()
            err = str(e).strip() or e.__class__.__name__
            self.ctx.log("✗ " + err)
        self.ctx.sig.finished.emit(list(self.ctx.outputs), err)


class Tool:
    """One tool: what it accepts, its option widgets (build/options) and the work (process)."""
    title = ""
    desc = ""
    category = "Custom"            # section on the Tools home page
    icon = "tools"
    exts: set | None = None
    files = True                   # accepts plain files
    dirs = False                   # accepts folders
    multi = True
    min_files = 1                  # 0 = the tool needs no input at all
    inplace = False
    in_title = "Files"
    drop_hint = "Drop files here, or use the buttons below"
    run_label = "Start"
    out_text = "Save the result next to the original file"
    needs: tuple = ()              # tuples of alternative executables
    hint = ""                      # Arch package(s) that provide `needs`
    undo_label = ""                # set (e.g. "Undo last run") + override undo() to get the button
    form = None

    @classmethod
    def accepts(cls, path: str) -> bool:
        if os.path.isdir(path):
            return cls.dirs
        return cls.files and (cls.exts is None or Path(path).suffix.lower().lstrip(".") in cls.exts)

    @classmethod
    def missing(cls) -> list:
        return ["/".join(alts) for alts in cls.needs if not bin_of(*alts)]

    def build(self, f: "ToolForm"):
        pass

    def options(self) -> dict:
        return {}

    def validate(self, files: list, o: dict) -> str:
        return ""

    def preview(self, files: list, o: dict) -> list:
        """Optional: lines describing what a run would do. Defining this adds
        a Preview button; it runs in the GUI thread, so keep it fast and cap
        the lines. Return [] for "nothing to show"."""
        return []

    @property
    def has_preview(self) -> bool:
        return type(self).preview is not Tool.preview

    def has_undo(self) -> bool:
        """Whether "Undo last run" currently has something to undo."""
        return bool(self.undo_label) and bool(read_undo_manifest(self.title))

    def undo(self, ctx: ToolCtx, files: list, outdir, o: dict):
        """Optional: undo the last run (background thread, like process_all).
        Call ctx.finish(*restored) and clear_undo_manifest(self.title)."""
        raise NotImplementedError

    @property
    def has_undo_hook(self) -> bool:
        return bool(self.undo_label) and type(self).undo is not Tool.undo

    def folder(self, src, outdir) -> Path:
        d = Path(outdir) if outdir else Path(src).parent
        if not os.access(d, os.W_OK):
            raise PermissionError(f"“{d}” is not writable — choose another output folder")
        return d

    def process(self, ctx: ToolCtx, src: Path, outdir, o: dict) -> list:
        raise NotImplementedError

    def process_all(self, ctx: ToolCtx, files: list, outdir, o: dict):
        n = max(1, len(files))
        for i, f in enumerate(files):
            ctx.check()
            ctx.stage(i, n)
            ctx.log(f"━━ {f.name}")
            try:
                res = self.process(ctx, f, outdir, o)
            except ToolCancelled:
                raise
            except Exception as e:  # noqa: BLE001
                ctx.cleanup()
                ctx.failed += 1
                ctx.last_err = str(e).strip() or e.__class__.__name__
                ctx.log(f"✗ {f.name}: {ctx.last_err}")
            else:
                ctx.finish(*res)
                ctx.log("✓ " + ", ".join(Path(x).name for x in res))
        ctx.stage(0, 1)
        ctx.progress(1.0)
