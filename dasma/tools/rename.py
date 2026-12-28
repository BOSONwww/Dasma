"""Built-in tool: batch rename with pattern tokens, preview and undo.

Contains: BatchRename.
Send this file for: renaming many files/folders at once.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from dasma.tools.base import Tool, read_undo_manifest, write_undo_manifest
from dasma.tools.common import capped, plan_moves, two_phase_move, undo_pairs
from dasma.widgets.controls import Check, Combo, edit

CASES = ["Keep case", "lowercase", "UPPERCASE", "Title Case", "Sentence case"]


def _split_name(path: Path):
    """(stem, ext-with-dot). Folders and dotfiles keep their whole name."""
    if path.is_dir() or path.name.startswith("."):
        return path.name, ""
    return path.stem, path.suffix


def _apply_case(text: str, case: str) -> str:
    if case == "lowercase":
        return text.lower()
    if case == "UPPERCASE":
        return text.upper()
    if case == "Title Case":
        return re.sub(r"[^\W\d_]+", lambda m: m.group(0).capitalize(), text, flags=re.UNICODE)
    if case == "Sentence case":
        low = text.lower()
        return low[:1].upper() + low[1:]
    return text


def _clean(name: str) -> str:
    name = name.replace("/", "-").replace("\0", "").strip().rstrip(". ")
    return name


class BatchRename(Tool):
    title = "Batch rename"
    desc = "Rename many files with a pattern"
    category = "Organize"
    icon = "rename"
    dirs = True
    inplace = True
    in_title = "Files & folders"
    drop_hint = "Drop files or folders here, or use the buttons below"
    run_label = "Rename"
    undo_label = "Undo last rename"

    def build(self, f):
        self.pattern = f.row("Pattern", edit("{name}"),
                             "{name} {orig} {n} {ext} {date} {parent}")
        self.find = f.row("Find", edit("", "text to replace in the name"))
        self.replace = f.row("Replace with", edit("", "replacement"))
        self.regex = f.row("", Check("Find is a regular expression", False))
        self.case = f.row("Case", Combo(CASES))
        self.prefix = f.row("Prefix", edit("", "added before the name"))
        self.suffix = f.row("Suffix", edit("", "added after the name"))
        self.start = f.row("Numbering starts at", edit("1"))
        self.pad = f.row("Number padding", Combo(["1", "2", "3", "4"], current="2"),
                          "digits in {n}")

    def options(self):
        return {"pattern": self.pattern.text().strip() or "{name}",
                "find": self.find.text(), "replace": self.replace.text(),
                "regex": self.regex.isChecked(), "case": self.case.currentText(),
                "prefix": self.prefix.text(), "suffix": self.suffix.text(),
                "start": self.start.text().strip(), "pad": self.pad.currentText()}

    def validate(self, files, o):
        if "/" in o["pattern"]:
            return "The pattern cannot contain “/” — files stay in their folder"
        try:
            start = int(o["start"] or "1")
            if start < 0:
                raise ValueError
        except ValueError:
            return "Numbering must start at a whole number, 0 or more"
        if o["regex"] and o["find"]:
            try:
                re.compile(o["find"])
            except re.error as e:
                return f"Bad regular expression: {e}"
        return ""

    # ── planning (shared by preview and the run) ──
    def _plan(self, files, o):
        start = int(o.get("start") or 1)
        pad = int(o.get("pad") or 2)
        pattern = o.get("pattern") or "{name}"
        pairs, notes = [], []
        for i, src in enumerate(files):
            src = Path(src)
            stem, ext = _split_name(src)
            name = stem
            if o.get("find"):
                if o.get("regex"):
                    name = re.sub(o["find"], o.get("replace", ""), name)
                else:
                    name = name.replace(o["find"], o.get("replace", ""))
            name = _apply_case(name, o.get("case", "Keep case"))
            name = f"{o.get('prefix', '')}{name}{o.get('suffix', '')}"
            try:
                date = datetime.fromtimestamp(src.stat().st_mtime).strftime("%Y-%m-%d")
            except OSError:
                date = datetime.now().strftime("%Y-%m-%d")
            tokens = {"name": name, "orig": stem, "n": str(start + i).zfill(pad),
                      "ext": ext.lstrip("."), "date": date, "parent": src.parent.name}
            new = pattern
            for key, value in tokens.items():
                new = new.replace("{" + key + "}", value)
            new = _clean(new)
            if "{ext}" not in pattern and ext and not new.lower().endswith(ext.lower()):
                new += ext
            if not new or new in (".", ".."):
                notes.append(f"✗ {src.name}: the pattern makes an empty name — skipped")
                continue
            pairs.append((src, src.parent / new))
        return plan_moves(pairs), notes

    def preview(self, files, o):
        plan, notes = self._plan(files, o)
        changed = {str(s) for s, _ in plan}
        lines = [f"{s.name}  →  {d.name}" for s, d in plan]
        lines += [f"{Path(f).name}  (unchanged)" for f in files if str(f) not in changed
                  and not any(Path(f).name in n for n in notes)]
        lines += notes
        if not plan and not notes:
            lines.append("Nothing would change with these options.")
        return capped(lines)

    def process_all(self, ctx, files, outdir, o):
        plan, notes = self._plan(files, o)
        for note in notes:
            ctx.log(note)
            ctx.failed += 1
            ctx.last_err = note
        if not plan:
            ctx.log("Nothing to rename — every name already matches.")
            ctx.progress(1.0)
            return
        for line in capped([f"{s.name}  →  {d.name}" for s, d in plan], 100):
            ctx.log(line)
        done = two_phase_move(ctx, plan)
        try:
            write_undo_manifest(self.title, done)
        except OSError as e:
            ctx.log(f"Renamed, but the undo record could not be saved: {e}")
        ctx.finish(*[d for d, _ in done])
        ctx.log(f"Renamed {len(done)} item(s). “{self.undo_label}” puts them back.")
        ctx.progress(1.0)

    def undo(self, ctx, files, outdir, o):
        undo_pairs(ctx, read_undo_manifest(self.title), self.title)
