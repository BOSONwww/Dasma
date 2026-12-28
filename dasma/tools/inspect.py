"""Built-in tools: checksums, disk usage, duplicate finder, split & join.

Contains: Checksums, DiskUsage, DuplicateFinder, SplitJoin.
Send this file for: verifying files, finding what eats space / duplicates,
splitting a big file into parts and joining it back.
"""
from __future__ import annotations

import hashlib
import heapq
import json
import os
import re
from pathlib import Path

from dasma.core.fileops import move_to_trash
from dasma.core.formatting import human_size, natural_key
from dasma.tools.base import Tool, unique_dest, write_undo_manifest, read_undo_manifest
from dasma.tools.common import (
    CHUNK, capped, common_parent, expand_inputs, hash_file, plan_moves,
    two_phase_move, undo_pairs,
)
from dasma.widgets.controls import Check, Combo, edit

ALGOS = ["sha256", "sha512", "md5", "blake2b"]
_HASH_LEN = {32: "md5", 64: "sha256", 128: "sha512"}


def _parse_checksum_file(path: Path):
    """[(expected hash, relative name)] from a GNU or BSD checksum file."""
    entries = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([0-9a-fA-F]{32,128})\s+\*?(.+)$", line)
        if m:
            entries.append((m.group(1).lower(), m.group(2).strip()))
            continue
        m = re.match(r"^[A-Za-z0-9]+\s*\((.+)\)\s*=\s*([0-9a-fA-F]{32,128})$", line)
        if m:
            entries.append((m.group(2).lower(), m.group(1).strip()))
    return entries


class Checksums(Tool):
    title = "Checksums"
    desc = "Hash files, or verify a checksum file"
    category = "Check & verify"
    icon = "fingerprint"
    dirs = True
    in_title = "Files, folders or checksum files"
    drop_hint = "Drop files to hash — or a .sha256 file to verify"
    run_label = "Run"
    out_text = "Save the checksum file next to the first item"

    def build(self, f):
        self.mode = f.row("Mode", Combo(["Create checksums", "Verify checksum file(s)"]))
        self.algo = f.row("Algorithm", Combo(ALGOS))
        self.sidecar = f.row("", Check("Write a checksum file (.sha256 etc.)", True))

    def options(self):
        return {"mode": self.mode.currentText(), "algo": self.algo.currentText(),
                "sidecar": self.sidecar.isChecked()}

    def preview(self, files, o):
        if o["mode"].startswith("Verify"):
            lines = []
            for f in files:
                try:
                    n = len(_parse_checksum_file(Path(f)))
                except OSError:
                    n = 0
                lines.append(f"{Path(f).name}: {n} entr{'y' if n == 1 else 'ies'} to verify")
            return lines
        items, skipped = expand_inputs(files)
        lines = capped([f"{p.name}  ({human_size(p.stat().st_size)})" if p.exists() else p.name
                        for p in items], 100)
        if skipped:
            lines.append(f"{skipped} item(s) will be skipped")
        return lines or ["Nothing to hash."]

    def process_all(self, ctx, files, outdir, o):
        if o["mode"].startswith("Verify"):
            self._verify(ctx, files)
        else:
            self._create(ctx, files, outdir, o)
        ctx.progress(1.0)

    def _create(self, ctx, files, outdir, o):
        items, skipped = expand_inputs(files)
        if skipped:
            ctx.log(f"Skipping {skipped} unreadable item(s)")
        if not items:
            raise RuntimeError("no files to hash")
        algo = o["algo"]
        total = sum(p.stat().st_size for p in items if p.exists()) or 1
        done = [0]

        def tick(n):
            done[0] += n
            ctx.progress(done[0] / total)

        results = []
        for p in items:
            ctx.check()
            try:
                digest = hash_file(ctx, p, algo, tick)
            except OSError as e:
                ctx.failed += 1
                ctx.last_err = f"{p.name}: {e.strerror or e}"
                ctx.log(f"✗ {p.name}: {e.strerror or e}")
                continue
            results.append((digest, p))
            ctx.log(f"{digest}  {p.name}")
        if not results:
            raise RuntimeError(ctx.last_err or "nothing could be hashed")
        if o["sidecar"]:
            folder = Path(outdir) if outdir else common_parent([p for _d, p in results])
            if not os.access(folder, os.W_OK):
                raise PermissionError(f"“{folder}” is not writable — choose another output folder")
            dest = unique_dest(folder, f"checksums.{algo}")
            ctx.partial.append(dest)
            lines = [f"{d}  {os.path.relpath(p, folder)}" for d, p in results]
            dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
            ctx.finish(dest)
            ctx.log(f"✓ {dest.name} ({len(results)} file(s))")
        else:
            ctx.log(f"Hashed {len(results)} file(s) with {algo}.")

    def _verify(self, ctx, files):
        ok = bad = missing = 0
        for cf in files:
            cf = Path(cf)
            entries = _parse_checksum_file(cf)
            if not entries:
                ctx.failed += 1
                ctx.last_err = f"{cf.name} has no checksum entries"
                ctx.log(f"✗ {cf.name}: no checksum entries found — is it a checksum file?")
                continue
            ctx.log(f"━━ {cf.name} ({len(entries)} entries)")
            for expected, rel in entries:
                ctx.check()
                target = (cf.parent / rel).resolve() if not os.path.isabs(rel) else Path(rel)
                if not target.is_file():
                    missing += 1
                    ctx.log(f"MISSING  {rel}")
                    continue
                algo = "blake2b" if cf.suffix.lower() == ".blake2b" else _HASH_LEN.get(len(expected))
                if algo is None:
                    bad += 1
                    ctx.log(f"FAIL     {rel} (unknown hash length {len(expected)})")
                    continue
                got = hash_file(ctx, target, algo)
                if got != expected and len(expected) == 128 and algo == "sha512":
                    got = hash_file(ctx, target, "blake2b")   # 128 hex chars is ambiguous
                if got == expected:
                    ok += 1
                    ctx.log(f"OK       {rel}")
                else:
                    bad += 1
                    ctx.log(f"FAIL     {rel}")
        ctx.log(f"Verified: {ok} OK, {bad} failed, {missing} missing.")
        if bad or missing:
            ctx.failed += bad + missing
            ctx.last_err = f"{bad} checksum(s) failed, {missing} file(s) missing"


class DiskUsage(Tool):
    title = "Disk usage"
    desc = "What is eating the space in a folder"
    category = "Check & verify"
    icon = "pie"
    dirs = True
    in_title = "Folders to scan"
    drop_hint = "Drop folders here to see their biggest contents"
    run_label = "Scan"
    out_text = "Save the report next to the scanned folder"

    def build(self, f):
        self.top = f.row("Show biggest", edit("20"), "entries per list")
        self.save = f.row("", Check("Save the report as a text file", True))
        self.hidden = f.row("", Check("Include hidden files", True))

    def options(self):
        return {"top": self.top.text().strip(), "save": self.save.isChecked(),
                "hidden": self.hidden.isChecked()}

    def validate(self, files, o):
        try:
            if not 1 <= int(o["top"] or 20) <= 200:
                raise ValueError
        except ValueError:
            return "“Show biggest” must be a number from 1 to 200"
        return ""

    def preview(self, files, o):
        return [f"Scan {Path(f).name or f}" for f in files]

    def _scan(self, ctx, root: Path, top: int, hidden: bool):
        """Bounded scan: totals per immediate child, heaps capped at `top`
        for biggest folders/files, one stack frame per depth level — never
        a list of every path."""
        child_totals = {}
        big_files, big_dirs = [], []          # (size, path) min-heaps, capped

        def push(heap, size, path):
            if len(heap) < top:
                heapq.heappush(heap, (size, str(path)))
            elif size > heap[0][0]:
                heapq.heapreplace(heap, (size, str(path)))

        # frame: [path, immediate-child name, scandir iterator, accumulated size]
        try:
            root_it = os.scandir(root)
        except OSError:
            return {"total": 0, "files": 0, "dirs": 0, "errors": 1, "children": [],
                    "big_files": [], "big_dirs": []}
        stack = [[root, None, root_it, 0]]
        try:
            return self._scan_loop(ctx, root, hidden, stack, push,
                                   child_totals, big_files, big_dirs)
        finally:
            for frame in stack:
                try:
                    frame[2].close()
                except Exception:  # noqa: BLE001
                    pass

    def _scan_loop(self, ctx, root, hidden, stack, push, child_totals, big_files, big_dirs):
        total = files_n = errors = 0
        dirs_n = 1
        seen = 0
        while stack:
            frame = stack[-1]
            path, child, it, _acc = frame
            try:
                entry = next(it)
            except StopIteration:
                it.close()
                stack.pop()
                if path != root:
                    push(big_dirs, frame[3], path)
                if stack:
                    stack[-1][3] += frame[3]
                continue
            except OSError:
                errors += 1
                it.close()
                stack.pop()
                continue
            seen += 1
            if seen % 512 == 0:
                ctx.check()
                ctx.progress(-1)
            if not hidden and entry.name.startswith("."):
                continue
            name = entry.name if path == root else child
            try:
                if entry.is_dir(follow_symlinks=False):
                    dirs_n += 1
                    if name:
                        child_totals.setdefault(name, 0)
                    stack.append([Path(entry.path), name, os.scandir(entry.path), 0])
                    continue
                size = entry.stat(follow_symlinks=False).st_size
            except OSError:
                errors += 1
                continue
            files_n += 1
            total += size
            frame[3] += size
            if name:
                child_totals[name] = child_totals.get(name, 0) + size
            push(big_files, size, entry.path)
        return {"total": total, "files": files_n, "dirs": dirs_n, "errors": errors,
                "children": sorted(child_totals.items(), key=lambda kv: -kv[1]),
                "big_files": sorted(big_files, reverse=True),
                "big_dirs": sorted(big_dirs, reverse=True)}

    def process_all(self, ctx, files, outdir, o):
        top = int(o["top"] or 20)
        report = []
        for i, root in enumerate(files):
            root = Path(root)
            ctx.stage(i, len(files))
            ctx.log(f"Scanning {root} …")
            if root.is_file():
                size = root.stat().st_size
                report += [f"{root} — {human_size(size)} (single file)", ""]
                ctx.log(report[-2])
                continue
            r = self._scan(ctx, root, top, o["hidden"])
            lines = [f"{root} — {human_size(r['total'])} in {r['files']} file(s), "
                     f"{r['dirs']} folder(s)" + (f", {r['errors']} unreadable" if r['errors'] else ""),
                     "", "Biggest items directly inside:"]
            lines += [f"  {human_size(s):>10}  {n}" for n, s in r["children"][:top]]
            lines += ["", "Biggest folders anywhere inside:"]
            lines += [f"  {human_size(s):>10}  {p}" for s, p in r["big_dirs"]]
            lines += ["", "Biggest files:"]
            lines += [f"  {human_size(s):>10}  {p}" for s, p in r["big_files"]]
            lines.append("")
            report += lines
            for line in lines:
                ctx.log(line)
        ctx.stage(0, 1)
        if o["save"]:
            folder = Path(outdir) if outdir else Path(files[0]).parent
            if not os.access(folder, os.W_OK):
                raise PermissionError(f"“{folder}” is not writable — choose another output folder")
            stem = Path(files[0]).name or "disk"
            dest = unique_dest(folder, f"{stem}_disk_usage.txt")
            ctx.partial.append(dest)
            dest.write_text("\n".join(report), encoding="utf-8")
            ctx.finish(dest)
            ctx.log(f"✓ Report saved as {dest.name}")
        ctx.progress(1.0)


class DuplicateFinder(Tool):
    title = "Duplicate finder"
    desc = "Find identical files, reclaim space"
    category = "Organize"
    icon = "duplicate"
    dirs = True
    inplace = True
    in_title = "Files & folders"
    drop_hint = "Drop folders to search for duplicates inside"
    run_label = "Find duplicates"
    undo_label = "Undo last move"

    def build(self, f):
        self.action = f.row("Duplicates", Combo(
            ["Report only", "Move duplicates to a folder", "Move duplicates to trash"]))
        self.dest = f.row("Move to folder", edit("", "automatic: a “duplicates” folder"))
        self.min_kib = f.row("Ignore files under", edit("1"), "KiB")

    def options(self):
        return {"action": self.action.currentText(), "dest": self.dest.text().strip(),
                "min_kib": self.min_kib.text().strip()}

    def validate(self, files, o):
        try:
            if float(o["min_kib"] or 0) < 0:
                raise ValueError
        except ValueError:
            return "Minimum size must be a number of KiB, 0 or more"
        return ""

    def preview(self, files, o):
        return [f"Scan {Path(f).name or f} for identical content" for f in files] + [
            f"Action: {o['action'].lower()} (the first copy always stays)"]

    @staticmethod
    def _partial_hash(path: Path) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            h.update(fh.read(65536))
            fh.seek(0, os.SEEK_END)
            if fh.tell() > 65536:
                fh.seek(-65536, os.SEEK_END)
                h.update(fh.read(65536))
        return h.hexdigest()

    def _groups(self, ctx, files, min_bytes):
        items, skipped = expand_inputs(files)
        by_size = {}
        for p in items:
            try:
                size = p.stat().st_size
            except OSError:
                skipped += 1
                continue
            if size >= max(1, min_bytes):
                by_size.setdefault(size, []).append(p)
        candidates = [group for group in by_size.values() if len(group) > 1]
        ctx.log(f"{len(items)} file(s), {sum(len(g) for g in candidates)} share a size with another file")
        groups = []
        total_c = sum(len(g) for g in candidates) or 1
        done = 0
        for group in candidates:
            by_partial = {}
            for p in group:
                ctx.check()
                done += 1
                ctx.progress(done / total_c * 0.5)
                try:
                    by_partial.setdefault(self._partial_hash(p), []).append(p)
                except OSError:
                    pass
            for same in by_partial.values():
                if len(same) < 2:
                    continue
                by_full = {}
                for p in same:
                    ctx.check()
                    try:
                        by_full.setdefault(hash_file(ctx, p, "sha256"), []).append(p)
                    except OSError:
                        pass
                for dupes in by_full.values():
                    if len(dupes) > 1:
                        dupes.sort(key=lambda p: natural_key(str(p)))
                        groups.append((dupes[0].stat().st_size, dupes))
        groups.sort(key=lambda g: -g[0] * (len(g[1]) - 1))
        return groups

    def process_all(self, ctx, files, outdir, o):
        min_bytes = int(float(o["min_kib"] or 0) * 1024)
        groups = self._groups(ctx, files, min_bytes)
        wasted = sum(size * (len(g) - 1) for size, g in groups)
        if not groups:
            ctx.log("No duplicates found.")
            ctx.progress(1.0)
            return
        ctx.log(f"{len(groups)} duplicate group(s), {human_size(wasted)} wasted:")
        for size, group in groups[:100]:
            ctx.log(f"━━ {len(group)} × {human_size(size)}")
            ctx.log(f"  keep  {group[0]}")
            for p in group[1:]:
                ctx.log(f"  dupe  {p}")
        if len(groups) > 100:
            ctx.log(f"… and {len(groups) - 100} more group(s)")
        if o["action"] == "Report only":
            ctx.progress(1.0)
            return
        extras = [p for _size, group in groups for p in group[1:]]
        if o["action"].endswith("to trash"):
            moved = []
            for i, p in enumerate(extras):
                ctx.check()
                trashed = move_to_trash(str(p))
                if trashed is not None:
                    moved.append((Path(trashed), p))
                ctx.progress(0.5 + (i + 1) / len(extras) * 0.5)
            ctx.log(f"Moved {len(moved)} duplicate(s) to trash, reclaiming {human_size(wasted)}.")
        else:
            folder = Path(o["dest"]).expanduser() if o["dest"] else \
                common_parent(files) / "duplicates"
            folder.mkdir(parents=True, exist_ok=True)
            plan = plan_moves([(p, folder / p.name) for p in extras])
            moved = two_phase_move(ctx, plan)
            ctx.log(f"Moved {len(moved)} duplicate(s) to {folder}, reclaiming {human_size(wasted)}.")
        if moved:
            try:
                write_undo_manifest(self.title, moved)
            except OSError as e:
                ctx.log(f"Moved, but the undo record could not be saved: {e}")
            ctx.finish(*[d for d, _ in moved])
        ctx.progress(1.0)

    def undo(self, ctx, files, outdir, o):
        undo_pairs(ctx, read_undo_manifest(self.title), self.title)


_PART_RE = re.compile(r"^(?P<base>.+)\.part(?P<n>\d{3,})$")


class SplitJoin(Tool):
    title = "Split & join"
    desc = "Split a big file, join the parts back"
    category = "Convert"
    icon = "split"
    dirs = False
    in_title = "File, or its parts"
    drop_hint = "Drop a file to split — or any .part001 to join"
    run_label = "Run"
    out_text = "Save the result next to the original file"

    def build(self, f):
        self.mode = f.row("Mode", Combo(["Split into parts", "Join parts back"]))
        self.size = f.row("Part size", edit("100"), "MiB per part")
        self.verify = f.row("", Check("Verify the checksum when joining", True))

    def options(self):
        return {"mode": self.mode.currentText(), "size": self.size.text().strip(),
                "verify": self.verify.isChecked()}

    def validate(self, files, o):
        if o["mode"].startswith("Split"):
            try:
                if float(o["size"]) <= 0:
                    raise ValueError
            except (ValueError, TypeError):
                return "Part size must be a positive number of MiB"
            if any(_PART_RE.match(Path(f).name) for f in files):
                return "Those already look like parts — switch Mode to “Join parts back”"
        else:
            if not any(_PART_RE.match(Path(f).name) or Path(f).name.endswith(".parts.json")
                       for f in files):
                return "Add a .part001 file (or its .parts.json) to join"
        return ""

    def preview(self, files, o):
        lines = []
        if o["mode"].startswith("Split"):
            part = max(1, int(float(o["size"] or 100) * 1024 * 1024))
            for f in files:
                p = Path(f)
                n = -(-p.stat().st_size // part) if p.exists() else 0
                lines.append(f"{p.name}  →  {n} part(s) of {o['size']} MiB")
        else:
            for base, parts, _manifest in self._join_sets(files):
                lines.append(f"{base}: {len(parts)} part(s) found")
        return lines

    # ── split ──
    def _split(self, ctx, src: Path, outdir, o):
        part_size = max(1, int(float(o["size"]) * 1024 * 1024))
        folder = self.folder(src, outdir)
        first = unique_dest(folder, f"{src.name}.part001")
        base = first.name[:-len(".part001")]
        total = src.stat().st_size
        n_parts = max(1, -(-total // part_size))
        width = max(3, len(str(n_parts)))
        h = hashlib.sha256()
        made, written = [], 0
        with open(src, "rb") as fh:
            for i in range(1, n_parts + 1):
                ctx.check()
                dest = folder / f"{base}.part{str(i).zfill(width)}"
                if os.path.lexists(dest):
                    dest = unique_dest(folder, dest.name)
                ctx.partial.append(dest)
                remaining = part_size
                with open(dest, "wb") as out:
                    while remaining > 0:
                        ctx.check()
                        block = fh.read(min(CHUNK, remaining))
                        if not block:
                            break
                        out.write(block)
                        h.update(block)
                        remaining -= len(block)
                        written += len(block)
                        ctx.progress(written / total if total else 1.0)
                made.append(dest)
                ctx.log(f"  {dest.name} ({human_size(dest.stat().st_size)})")
        manifest = unique_dest(folder, f"{base}.parts.json")
        ctx.partial.append(manifest)
        manifest.write_text(json.dumps(
            {"original": src.name, "size": total, "sha256": h.hexdigest(),
             "parts": [p.name for p in made]}, indent=1), encoding="utf-8")
        ctx.log(f"Split into {len(made)} part(s); sha256 {h.hexdigest()[:16]}… recorded in {manifest.name}")
        return made + [manifest]

    # ── join ──
    def _join_sets(self, files):
        """[(base name, [part paths], manifest dict or None)]"""
        sets, seen = [], set()
        for f in files:
            p = Path(f)
            manifest = None
            if p.name.endswith(".parts.json"):
                base = p.name[:-len(".parts.json")]
                try:
                    manifest = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    manifest = None
            else:
                m = _PART_RE.match(p.name)
                if not m:
                    continue
                base = m.group("base")
            key = str(p.parent / base)
            if key in seen:
                continue
            seen.add(key)
            parts = []
            for sibling in p.parent.iterdir():
                m = _PART_RE.match(sibling.name)
                if m and m.group("base") == base:
                    parts.append((int(m.group("n")), sibling))
            parts.sort()
            if manifest is None:
                mp = p.parent / f"{base}.parts.json"
                if mp.exists():
                    try:
                        manifest = json.loads(mp.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        manifest = None
            sets.append((base, [p for _n, p in parts], manifest))
        return sets

    def _join(self, ctx, files, outdir, o):
        for base, parts, manifest in self._join_sets(files):
            ctx.check()
            if not parts:
                raise RuntimeError(f"no parts found for “{base}”")
            numbers = [int(_PART_RE.match(p.name).group("n")) for p in parts]
            if numbers != list(range(1, len(parts) + 1)):
                raise RuntimeError(f"parts for “{base}” are incomplete (found {numbers})")
            if manifest and len(manifest.get("parts", [])) != len(parts):
                raise RuntimeError(f"expected {len(manifest['parts'])} parts for “{base}”, "
                                   f"found {len(parts)}")
            folder = Path(outdir) if outdir else parts[0].parent
            if not os.access(folder, os.W_OK):
                raise PermissionError(f"“{folder}” is not writable — choose another output folder")
            original = (manifest or {}).get("original") or base
            dest = unique_dest(folder, Path(original).name)
            ctx.partial.append(dest)
            total = sum(p.stat().st_size for p in parts) or 1
            h, written = hashlib.sha256(), 0
            with open(dest, "wb") as out:
                for part in parts:
                    with open(part, "rb") as fh:
                        while True:
                            ctx.check()
                            block = fh.read(CHUNK)
                            if not block:
                                break
                            out.write(block)
                            h.update(block)
                            written += len(block)
                            ctx.progress(written / total)
            if manifest:
                if written != manifest.get("size"):
                    raise RuntimeError(f"joined size {written} ≠ original {manifest.get('size')}")
                if o["verify"] and h.hexdigest() != manifest.get("sha256"):
                    raise RuntimeError("checksum mismatch — a part is damaged; the joined "
                                       "file was removed")
                ctx.log(f"Checksum verified ✓ ({h.hexdigest()[:16]}…)")
            ctx.finish(dest)
            ctx.log(f"✓ Joined {len(parts)} part(s) into {dest.name} ({human_size(written)})")

    def process_all(self, ctx, files, outdir, o):
        if o["mode"].startswith("Join"):
            self._join(ctx, files, outdir, o)
            ctx.progress(1.0)
        else:
            super().process_all(ctx, files, outdir, o)

    def process(self, ctx, src, outdir, o):
        return self._split(ctx, src, outdir, o)


__all__ = ["Checksums", "DiskUsage", "DuplicateFinder", "SplitJoin"]
