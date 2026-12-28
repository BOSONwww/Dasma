"""Built-in tools: image convert & resize, create archive.

Contains: ImageConvert, CreateArchive.
Send this file for: converting images, packing files/folders into an archive.
"""
from __future__ import annotations

import importlib.util
import os
import tarfile
import zipfile
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QImage, QImageReader, QImageWriter, QPainter

from dasma.core.formatting import human_size
from dasma.tools.base import Tool, unique_dest
from dasma.tools.common import capped, common_parent, expand_inputs
from dasma.widgets.controls import Check, Combo, edit

IMAGE_EXTS = {"png", "jpg", "jpeg", "webp", "bmp", "gif", "tif", "tiff", "avif", "heic", "heif"}
FORMATS = {"PNG": "png", "JPEG": "jpg", "WebP": "webp", "BMP": "bmp"}


class ImageConvert(Tool):
    title = "Image convert & resize"
    desc = "Convert format, resize, strip metadata"
    category = "Convert"
    icon = "pictures"
    exts = IMAGE_EXTS
    dirs = True
    in_title = "Images & folders"
    drop_hint = "Drop images or folders of images here"
    run_label = "Convert"
    out_text = "Save converted images next to the originals"

    def build(self, f):
        self.fmt = f.row("Format", Combo(list(FORMATS)))
        self.mode = f.row("Resize", Combo(["Keep size", "Percent", "Max dimension"]))
        self.value = f.row("Resize value", edit("50"), "% or longest side in px")
        self.quality = f.row("Quality", edit("90"), "JPEG / WebP, 1–100")
        self.suffix = f.row("Name ends with", edit("_converted"))

    def options(self):
        return {"format": self.fmt.currentText(), "mode": self.mode.currentText(),
                "value": self.value.text().strip(), "quality": self.quality.text().strip(),
                "suffix": self.suffix.text().strip()}

    def validate(self, files, o):
        try:
            q = int(o["quality"] or 90)
            if not 1 <= q <= 100:
                raise ValueError
        except ValueError:
            return "Quality must be a whole number from 1 to 100"
        if o["mode"] != "Keep size":
            try:
                v = float(o["value"])
                if v <= 0 or (o["mode"] == "Percent" and v > 1000):
                    raise ValueError
            except ValueError:
                return "Resize value must be a positive number"
        if "/" in o["suffix"]:
            return "The name suffix cannot contain “/”"
        return ""

    def _dest_name(self, src: Path, o) -> str:
        return f"{src.stem}{o['suffix']}.{FORMATS[o['format']]}"

    def preview(self, files, o):
        imgs, skipped = expand_inputs(files, exts=IMAGE_EXTS)
        lines = []
        for src in imgs[:200]:
            reader = QImageReader(str(src))
            size = reader.size()
            dims = f"{size.width()}×{size.height()}" if size.isValid() else "?"
            lines.append(f"{src.name} ({dims})  →  {self._dest_name(src, o)}")
        if len(imgs) > 200:
            lines.append(f"… and {len(imgs) - 200} more")
        if skipped:
            lines.append(f"{skipped} non-image item(s) will be skipped")
        return lines or ["No images in the list."]

    def process_all(self, ctx, files, outdir, o):
        imgs, skipped = expand_inputs(files, exts=IMAGE_EXTS)
        if skipped:
            ctx.log(f"Skipping {skipped} non-image item(s)")
        if not imgs:
            raise RuntimeError("no images found in the selected files/folders")
        super().process_all(ctx, imgs, outdir, o)

    def process(self, ctx, src, outdir, o):
        ctx.check()
        reader = QImageReader(str(src))
        reader.setAutoTransform(True)          # honour EXIF orientation, then drop the EXIF
        img = reader.read()
        if img.isNull():
            raise RuntimeError(f"cannot read this image ({reader.errorString() or 'unsupported'})")
        for key in list(img.textKeys()):       # metadata does not survive the trip
            img.setText(key, "")
        if o["mode"] == "Percent":
            scale = float(o["value"]) / 100.0
            w, h = max(1, round(img.width() * scale)), max(1, round(img.height() * scale))
            img = img.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        elif o["mode"] == "Max dimension":
            limit = int(float(o["value"]))
            if max(img.width(), img.height()) > limit:
                img = img.scaled(limit, limit, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        ctx.check()
        fmt = FORMATS[o["format"]]
        if fmt in ("jpg", "bmp") and img.hasAlphaChannel():
            flat = QImage(img.size(), QImage.Format.Format_RGB32)
            flat.fill(QColor("white"))
            painter = QPainter(flat)
            painter.drawImage(0, 0, img)
            painter.end()
            img = flat
        dest = unique_dest(self.folder(src, outdir), self._dest_name(src, o))
        ctx.partial.append(dest)
        writer = QImageWriter(str(dest), fmt.encode())
        if fmt in ("jpg", "webp"):
            writer.setQuality(int(o["quality"] or 90))
        if not writer.write(img):
            raise RuntimeError(f"could not write {fmt.upper()} ({writer.errorString()})")
        ctx.log(f"{img.width()}×{img.height()} · {human_size(dest.stat().st_size)}")
        return [dest]


def _zst_available() -> bool:
    try:
        return importlib.util.find_spec("compression.zstd") is not None
    except (ImportError, ValueError):
        return False


class CreateArchive(Tool):
    title = "Create archive"
    desc = "Pack files & folders into one archive"
    category = "Convert"
    icon = "archive"
    dirs = True
    in_title = "Files & folders"
    drop_hint = "Drop what should go into the archive"
    run_label = "Create archive"
    out_text = "Save the archive next to the first item"

    def build(self, f):
        formats = ["zip", "tar.gz", "tar.xz"] + (["tar.zst"] if _zst_available() else [])
        self.fmt = f.row("Format", Combo(formats))
        self.level = f.row("Compression", Combo(["Default", "Fast", "Maximum", "None"]))
        self.name = f.row("Archive name", edit("", "automatic"), "without extension")
        self.hidden = f.row("", Check("Include hidden files", True))

    def options(self):
        return {"format": self.fmt.currentText(), "level": self.level.currentText(),
                "name": self.name.text().strip(), "hidden": self.hidden.isChecked()}

    def validate(self, files, o):
        if "/" in o["name"]:
            return "The archive name cannot contain “/”"
        return ""

    def _entries(self, files, hidden):
        """[(disk path, archive name)] — folders recursively, duplicate
        top-level names disambiguated, symlinked folders not followed."""
        entries, used = [], set()
        for item in files:
            item = Path(item)
            top = item.name or "archive"
            if top in used:
                top = f"{item.parent.name}-{top}"
            n = 2
            base = top
            while top in used:
                top = f"{base} ({n})"
                n += 1
            used.add(top)
            if item.is_dir() and not item.is_symlink():
                entries.append((item, top))
                for root, dirs, names in os.walk(item):
                    dirs.sort()
                    if not hidden:
                        dirs[:] = [d for d in dirs if not d.startswith(".")]
                    for d in dirs:
                        p = Path(root) / d
                        entries.append((p, f"{top}/{p.relative_to(item)}"))
                    for name in sorted(names):
                        if not hidden and name.startswith("."):
                            continue
                        p = Path(root) / name
                        entries.append((p, f"{top}/{p.relative_to(item)}"))
            else:
                entries.append((item, top))
            if len(entries) > 200_000:
                raise RuntimeError("too many files for one archive (over 200,000)")
        return entries

    def _archive_name(self, files, o) -> str:
        if o["name"]:
            stem = o["name"]
        elif len(files) == 1:
            stem = Path(files[0]).stem if Path(files[0]).is_file() else Path(files[0]).name
        else:
            stem = common_parent(files).name or "archive"
        return f"{stem}.{o['format']}"

    def preview(self, files, o):
        entries = self._entries(files, o["hidden"])
        total = 0
        for path, _arc in entries:
            try:
                if path.is_file() and not path.is_symlink():
                    total += path.stat().st_size
            except OSError:
                pass
        lines = [f"{self._archive_name(files, o)} — {len(entries)} item(s), "
                 f"{human_size(total)} before compression"]
        lines += capped([arc for _p, arc in entries], 100)
        return lines

    def process_all(self, ctx, files, outdir, o):
        entries = self._entries(files, o["hidden"])
        folder = Path(outdir) if outdir else Path(files[0]).parent
        if not os.access(folder, os.W_OK):
            raise PermissionError(f"“{folder}” is not writable — choose another output folder")
        dest = unique_dest(folder, self._archive_name(files, o))
        ctx.partial.append(dest)
        level = o["level"]
        ctx.log(f"Packing {len(entries)} item(s) into {dest.name} …")
        if o["format"] == "zip":
            comp = zipfile.ZIP_STORED if level == "None" else zipfile.ZIP_DEFLATED
            zlevel = {"Fast": 1, "Default": 6, "Maximum": 9}.get(level)
            with zipfile.ZipFile(dest, "w", comp, compresslevel=zlevel) as zf:
                for i, (path, arc) in enumerate(entries):
                    ctx.check()
                    if path.is_dir() and not path.is_symlink():
                        zf.writestr(arc.rstrip("/") + "/", "")
                    elif os.path.lexists(path):
                        zf.write(path, arc)
                    ctx.progress((i + 1) / len(entries))
        else:
            mode = {"tar.gz": "w:gz", "tar.xz": "w:xz", "tar.zst": "w:zst"}[o["format"]]
            kwargs = {}
            if o["format"] == "tar.gz":
                kwargs["compresslevel"] = {"None": 0, "Fast": 1, "Default": 6, "Maximum": 9}[level]
            elif o["format"] == "tar.xz":
                kwargs["preset"] = {"None": 0, "Fast": 1, "Default": 6, "Maximum": 9}[level]
            with tarfile.open(dest, mode, **kwargs) as tf:
                for i, (path, arc) in enumerate(entries):
                    ctx.check()
                    if os.path.lexists(path):
                        tf.add(path, arcname=arc, recursive=False)
                    ctx.progress((i + 1) / len(entries))
        ctx.finish(dest)
        ctx.log(f"✓ {dest.name} ({human_size(dest.stat().st_size)})")
        ctx.progress(1.0)
