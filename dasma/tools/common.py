"""Helpers shared by the built-in tools.

Contains: expand_inputs() (files + folders → a bounded file list),
hash_file(), two_phase_move() (collision-safe batch rename/move with
rollback), common_parent(), capped() for preview/log lines.
Send this file for: behaviour several built-in tools share.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from pathlib import Path

from dasma.core.formatting import natural_key
from dasma.tools.base import ToolCancelled, unique_dest

MAX_FILES = 200_000
CHUNK = 1024 * 1024


def expand_inputs(files, exts=None, include_hidden=True, cap=MAX_FILES):
    """Input paths → (file paths, skipped count). Folders are walked
    recursively (sorted, symlinked folders not followed); plain files pass
    through. The list is capped so a huge tree cannot eat unbounded RAM."""
    out, skipped = [], 0
    for f in files:
        f = Path(f)
        if f.is_dir() and not f.is_symlink():
            for root, dirs, names in os.walk(f):
                dirs.sort(key=natural_key)
                if not include_hidden:
                    dirs[:] = [d for d in dirs if not d.startswith(".")]
                for name in sorted(names, key=natural_key):
                    if not include_hidden and name.startswith("."):
                        continue
                    if exts is not None and Path(name).suffix.lower().lstrip(".") not in exts:
                        skipped += 1
                        continue
                    out.append(Path(root) / name)
                    if len(out) >= cap:
                        return out, skipped
        elif f.is_file() or f.is_symlink():
            if exts is not None and f.suffix.lower().lstrip(".") not in exts:
                skipped += 1
            else:
                out.append(f)
        else:
            skipped += 1
    # de-duplicate, keep order
    seen, uniq = set(), []
    for p in out:
        if str(p) not in seen:
            seen.add(str(p))
            uniq.append(p)
    return uniq, skipped


def hash_file(ctx, path: Path, algo: str, on_bytes=None) -> str:
    """Stream-hash one file; ctx.check() per chunk keeps Cancel responsive."""
    h = hashlib.new(algo)
    with open(path, "rb") as fh:
        while True:
            ctx.check()
            block = fh.read(CHUNK)
            if not block:
                break
            h.update(block)
            if on_bytes:
                on_bytes(len(block))
    return h.hexdigest()


def common_parent(files) -> Path:
    parents = [str(Path(f).parent) for f in files] or [str(Path.home())]
    return Path(os.path.commonpath(parents))


def capped(lines, cap=200):
    lines = list(lines)
    if len(lines) > cap:
        return lines[:cap] + [f"… and {len(lines) - cap} more"]
    return lines


def plan_moves(pairs):
    """[(src, dst)] → collision-free [(src, dst)]: unchanged dropped,
    duplicate/occupied destinations get a " (copy)" suffix instead of
    overwriting. A destination that is itself a source is fine — the
    two-phase move vacates it first."""
    srcs = {str(s) for s, _ in pairs}
    taken, plan = set(), []
    for src, dst in pairs:
        src, dst = Path(src), Path(dst)
        if str(src) == str(dst):
            continue
        if str(dst) in taken or (os.path.lexists(dst) and str(dst) not in srcs):
            dst = unique_dest(dst.parent, dst.name, taken=taken | srcs)
        taken.add(str(dst))
        plan.append((src, dst))
    return plan


def two_phase_move(ctx, plan):
    """Move every (src, dst) via a temp name in the destination folder, so
    swaps and chains cannot clobber each other. On cancel/failure, moves
    already done are rolled back best-effort. Returns [(dst, src)] done."""
    tag = uuid.uuid4().hex[:10]
    temps = []          # (temp, src, dst)
    done = []           # (dst, src)
    try:
        for i, (src, dst) in enumerate(plan):
            ctx.check()
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = unique_dest(dst.parent, f".dasma-move-{tag}-{i}")
            shutil.move(str(src), str(tmp))
            temps.append((tmp, src, dst))
            ctx.progress((i + 1) / max(1, len(plan)) * 0.5)
        for i, (tmp, src, dst) in enumerate(temps):
            ctx.check()
            shutil.move(str(tmp), str(dst))
            done.append((dst, src))
            ctx.progress(0.5 + (i + 1) / max(1, len(temps)) * 0.5)
    except BaseException:
        moved = {str(d) for d, _ in done}
        for tmp, src, dst in reversed(temps):
            try:
                if str(dst) in moved and os.path.lexists(dst):
                    shutil.move(str(dst), str(unique_dest(src.parent, src.name))
                                if os.path.lexists(src) else str(src))
                elif os.path.lexists(tmp):
                    shutil.move(str(tmp), str(unique_dest(src.parent, src.name))
                                if os.path.lexists(src) else str(src))
            except OSError:
                pass
        raise
    return done


def undo_pairs(ctx, pairs, title):
    """Shared "Undo last run": move current paths back to their originals."""
    from dasma.tools.base import clear_undo_manifest

    if not pairs:
        raise RuntimeError("nothing to undo — no previous run is recorded")
    live = [(cur, orig) for cur, orig in pairs if os.path.lexists(cur)]
    missing = len(pairs) - len(live)
    if missing:
        ctx.log(f"{missing} item(s) from the last run are gone — skipping them")
    if not live:
        clear_undo_manifest(title)
        raise RuntimeError("nothing left to undo — the moved items are gone")
    plan = plan_moves(live)
    done = two_phase_move(ctx, plan)
    for dst, src in done:
        ctx.log(f"↩ {dst}")
        # a trashed file leaves a .trashinfo behind; drop it when we can tell
        if src.parent.name == "files" and src.parent.parent.name == "Trash":
            info = src.parent.parent / "info" / f"{src.name}.trashinfo"
            try:
                info.unlink()
            except OSError:
                pass
    clear_undo_manifest(title)
    ctx.finish(*[d for d, _ in done])
    ctx.progress(1.0)
    return done


__all__ = ["MAX_FILES", "CHUNK", "expand_inputs", "hash_file", "common_parent",
           "capped", "plan_moves", "two_phase_move", "undo_pairs", "ToolCancelled"]
