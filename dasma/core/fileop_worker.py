"""Copy / move / trash / delete in a background thread with progress.

Contains: FileOpWorker (runs a list of operations, can be cancelled at any moment), FileOpSignals; `worker.progress` is the
live Progress (bytes, current name, fraction) that the progress card polls.
Send this file for: progress or cancel behaviour of long file operations.
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QObject, QRunnable, pyqtSignal

import os

from dasma.core import archives
from dasma.core.fileops import (
    Cancelled, Progress, copy_into, make_symlink, delete_permanently, move_into, move_to_path, move_to_trash,
    prune_empty, restore_from_trash, tree_stats,
)


class FileOpSignals(QObject):
    finished = pyqtSignal(int, list, bool)


class FileOpWorker(QRunnable):
    """Run file operations off the UI thread.  Copy / move / compress / extract report bytes while they work and stop
    within a fraction of a second when cancelled (a half-written copy is removed again)."""
    def __init__(self, operations):
        super().__init__()
        self.operations = list(operations)
        self.cancel_requested = False
        self.signals = FileOpSignals()
        self.progress = Progress()
        self.results: list[tuple[str, str, object]] = []   # (kind, src, where it ended up) of every item that succeeded

    def cancel(self):
        self.cancel_requested = True
        self.progress.cancelled = True

    def _weigh(self, kind, src, dest) -> tuple[float, bool, int]:
        """(weight, measured in bytes, files) of one operation: its size when that is what takes time, else 1."""
        prog = self.progress
        try:
            if kind in ("copy", "copy_named", "replace_copy"):
                b, n = tree_stats(src, prog)
                return max(b, 1), True, n
            if kind in ("move", "move_named", "replace_move"):
                dest = dest.partition("\0")[0]
                if os.stat(src).st_dev == os.stat(dest).st_dev:
                    return 1, False, 1
                b, n = tree_stats(src, prog)
                return max(b, 1), True, n
            if kind == "compress":
                b = n = 0
                for p in (src if isinstance(src,(list,tuple)) else src.split("\n")):
                    pb, pn = tree_stats(p, prog)
                    b, n = b + pb, n + pn
                return max(b, 1), True, n
            if kind == "extract":
                return max(os.path.getsize(src), 1), True, 1       # replaced by the real numbers once it is opened
        except Cancelled:
            raise
        except OSError:
            pass
        return 1, False, 1

    def _replace(self, kind, src, dest):
        """Replace as ONE operation: existing item to Trash, incoming in its
        place.  If the incoming copy/move fails or is cancelled, the original
        is restored from the Trash — the user is never left with neither
        (the old two-step trash-then-copy lost the original on cancel)."""
        target = Path(dest) if kind == "replace_as" else Path(dest) / Path(src).name
        trashed = move_to_trash(str(target)) if os.path.lexists(target) else None
        try:
            if kind == "replace_copy":
                final = copy_into(src, Path(dest), self.progress)
            elif kind == "replace_move":
                final = move_into(src, Path(dest), self.progress)
            else:
                final = move_to_path(src, dest)
        except BaseException:
            if trashed is not None and not os.path.lexists(target):
                try:
                    restore_from_trash(str(trashed))
                except Exception:  # noqa: BLE001 - original stays in Trash, Undo can still reach it
                    pass
            raise
        return (str(final), str(trashed) if trashed is not None else "")

    def run(self):
        done, errors = 0, []
        prog = self.progress
        try:
            weights, total_bytes, self._counted, self._nfiles = [], 0, [], []
            for kind, src, dest in self.operations:
                w, is_bytes, files = self._weigh(kind, src, dest)
                weights.append(float(w))
                total_bytes += int(w) if is_bytes else 0
                self._counted.append(is_bytes)
                self._nfiles.append(files)
                prog.files_total += files
            prog.setup(weights, total_bytes)
        except Cancelled:
            self.signals.finished.emit(0, [], True)
            return
        except Exception as e:  # noqa: BLE001 — a bad operation must never leave the UI waiting forever
            self.signals.finished.emit(0, [str(e)], False)
            return
        failed_trash: set[str] = set()
        for i, (kind, src, dest) in enumerate(self.operations):
            if self.cancel_requested:
                break
            if kind in ("copy", "move", "copy_named", "move_named", "move_as"):
                folder, _, nm = dest.partition("\0")
                intended = folder if kind == "move_as" else str(Path(folder) / (nm or Path(src).name))
                if os.path.abspath(intended) in failed_trash:
                    errors.append(f"{Path(src).name}: skipped — the item it replaces could not be moved to Trash")
                    continue
            prog.begin(i, Path((src[0] if isinstance(src,(list,tuple)) else src.split("\n")[0])).name, self._nfiles[i])
            try:
                result = None
                if kind == "copy":
                    result = copy_into(src, Path(dest), prog)
                elif kind == "move":
                    result = move_into(src, Path(dest), prog)
                elif kind in ("copy_named", "move_named"):   # dest = "<folder>\0<new name>" (the Rename choice)
                    folder, _, nm = dest.partition("\0")
                    result = (copy_into if kind == "copy_named" else move_into)(src, Path(folder), prog, nm)
                elif kind in ("replace_copy", "replace_move", "replace_as"):
                    result = self._replace(kind, src, dest)
                elif kind == "prune":                    # a merged folder that was moved: remove what is left of it
                    prune_empty(src)
                elif kind == "trash":
                    result = move_to_trash(src)
                elif kind == "restore":                  # Undo of a trash: src = the item inside the Trash
                    result = restore_from_trash(src)
                elif kind == "move_as":                  # Undo / Redo of a move or rename: dest = exact target path
                    result = move_to_path(src, dest)
                elif kind == "link":                     # src = target, dest = folder for the new symlink
                    result = make_symlink(src, Path(dest))
                elif kind == "compress":                 # src = paths joined by newlines, dest = "<kind>|<archive path>"
                    ak, _, target = dest.partition("|")
                    result = archives.compress(list(src) if isinstance(src,(list,tuple)) else src.split("\n"), target, ak, prog)
                elif kind == "extract":                  # src = archive, dest = folder to extract into
                    result = archives.extract(src, dest, True, prog)
                elif kind == "delete":
                    delete_permanently(src)
                elif kind == "noop_skip":
                    continue
                else:
                    raise RuntimeError(f"Unknown operation: {kind}")
                self.results.append((kind, src, result))
                done += 1
                if not self._counted[i]:
                    prog.files_done += 1                   # instant operations count as one item each
            except Cancelled:
                break
            except Exception as e:
                first = src[0] if isinstance(src,(list,tuple)) else src.split(chr(10))[0]
                errors.append(f"{Path(first).name}: {e}")
                if kind == "trash":
                    failed_trash.add(os.path.abspath(src))
                # dependent steps (prune after merge, copy after trash-replace) must not run on failure
                if kind in ("trash", "move", "move_named", "copy", "copy_named"):
                    # skip a following prune for the same source tree
                    for j in range(i + 1, len(self.operations)):
                        if self.operations[j][0] == "prune":
                            self.operations[j] = ("noop_skip", self.operations[j][1], self.operations[j][2])
                            break
        self.signals.finished.emit(done, errors, self.cancel_requested)
