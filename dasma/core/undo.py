"""Undo / Redo for file operations (no UI, no Qt).

Contains: UndoStack, plus the entry builders rename_entry(), create_entry(), move_entry(), copy_entry(), trash_entry().
Send this file for: what can be undone, how undo behaves when the files changed in the meantime.
Not undoable on purpose: permanent delete, emptying the Trash.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Callable

from dasma.core.fileops import copy_into, find_trashed, move_to_trash, restore_from_trash

LIMIT = 100


class Entry:
    def __init__(self, label: str, undo: Callable[[], None], redo: Callable[[], None]):
        self.label, self.undo, self.redo = label, undo, redo


class UndoStack:
    def __init__(self):
        self.undos: list[Entry] = []
        self.redos: list[Entry] = []

    def push(self, e: Entry | None):
        if e is None:
            return
        self.undos.append(e)
        del self.undos[:-LIMIT]
        self.redos.clear()

    def undo_label(self) -> str | None:
        return self.undos[-1].label if self.undos else None

    def redo_label(self) -> str | None:
        return self.redos[-1].label if self.redos else None

    def undo(self) -> str:
        if not self.undos:
            raise RuntimeError("Nothing to undo")
        e = self.undos[-1]
        e.undo()                       # on failure the entry stays where it is
        self.undos.pop()
        self.redos.append(e)
        return e.label

    def redo(self) -> str:
        if not self.redos:
            raise RuntimeError("Nothing to redo")
        e = self.redos[-1]
        e.redo()
        self.redos.pop()
        self.undos.append(e)
        return e.label


# ── helpers ─────────────────────────────────────────────────────────────────
def move_exact(a: str, b: str):
    """Move a → b exactly; never overwrite, never invent another name."""
    if not os.path.lexists(a):
        raise RuntimeError(f"{Path(a).name} is no longer there")
    if os.path.lexists(b):
        raise RuntimeError(f"{Path(b).name} already exists")
    Path(b).parent.mkdir(parents=True, exist_ok=True)
    shutil.move(a, b)


def _names(paths) -> str:
    paths = list(paths)
    return Path(paths[0]).name if len(paths) == 1 else f"{len(paths)} items"


# ── entry builders ──────────────────────────────────────────────────────────
def rename_entry(old: str, new: str) -> Entry | None:
    if old == new:
        return None
    return Entry(f"rename {Path(old).name}", lambda: move_exact(new, old), lambda: move_exact(old, new))


def create_entry(path: str, folder: bool) -> Entry:
    state = {"trashed": None}

    def undo():
        if not os.path.lexists(path):
            raise RuntimeError(f"{Path(path).name} is no longer there")
        state["trashed"] = move_to_trash(path)

    def redo():
        if os.path.lexists(path):
            raise RuntimeError(f"{Path(path).name} already exists")
        if state["trashed"] and os.path.lexists(state["trashed"]):
            restore_from_trash(str(state["trashed"]))
        elif folder:
            os.mkdir(path)
        else:
            Path(path).touch()
    return Entry(f"new {'folder' if folder else 'file'} {Path(path).name}", undo, redo)


def move_entry(pairs: list[tuple[str, str]]) -> Entry | None:
    """pairs = (original path, path after the move)."""
    pairs = [(a, b) for a, b in pairs if a != b]
    if not pairs:
        return None

    done_undo: set[int] = set()
    done_redo: set[int] = set()
    def undo():
        for i in range(len(pairs) - 1, -1, -1):
            if i in done_undo:
                continue
            a, b = pairs[i]
            move_exact(b, a)
            done_undo.add(i); done_redo.discard(i)
    def redo():
        for i, (a, b) in enumerate(pairs):
            if i in done_redo:
                continue
            move_exact(a, b)
            done_redo.add(i); done_undo.discard(i)
    return Entry(f"move {_names(a for a, _ in pairs)}", undo, redo)


def copy_entry(pairs: list[tuple[str, str]]) -> Entry | None:
    """pairs = (source, the copy that was made).  Undo sends the copies to the Trash."""
    pairs = list(pairs)
    if not pairs:
        return None
    trashed: dict[str, object] = {}

    def undo():
        for _src, c in pairs:
            if c not in trashed and not os.path.lexists(c):
                raise RuntimeError(f"{Path(c).name} is no longer there")
        for _src, c in pairs:
            if c not in trashed:
                trashed[c] = move_to_trash(c)
    def redo():
        for i, (src, c) in enumerate(pairs):
            if os.path.lexists(c):
                trashed.pop(c, None); continue
            t = trashed.get(c)
            if t and os.path.lexists(str(t)):
                restore_from_trash(str(t))
            else:
                pairs[i] = (src, str(copy_into(src, Path(c).parent)))
            trashed.pop(c, None)
    return Entry(f"copy {_names(s for s, _ in pairs)}", undo, redo)


def trash_entry(pairs: list[tuple[str, str | None]]) -> Entry | None:
    """pairs = (original path, where it is in the Trash).  Items whose Trash location is unknown can't be undone."""
    pairs = [(o, t) for o, t in pairs if t]
    if not pairs:
        return None
    pairs = [(o, str(t)) for o, t in pairs]

    restored: set[int] = set()
    def undo():
        for i, (o, t) in enumerate(pairs):
            if i in restored:
                continue
            if not os.path.lexists(t):
                raise RuntimeError(f"{Path(o).name} is no longer in the Trash")
            pairs[i] = (str(restore_from_trash(t)), t)
            restored.add(i)
    def redo():
        for i, (o, _t) in enumerate(pairs):
            if i not in restored and _t:
                continue
            if not os.path.lexists(o):
                raise RuntimeError(f"{Path(o).name} is no longer there")
            new_t = move_to_trash(o) or find_trashed(o)
            pairs[i] = (o, str(new_t) if new_t else "")
            restored.discard(i)
    return Entry(f"trash {_names(o for o, _ in pairs)}", undo, redo)
