"""The text given to an AI when you ask it to write a tool.

Contains: PROMPT_HEAD (the instructions) and build_prompt().
Send this file for: improving the "write a tool with AI" prompt.
"""
from __future__ import annotations

from dasma.style.icons import ICONS
from dasma.style.theme import col, theme


PROMPT_HEAD = """You are writing ONE plugin ("tool") for "Dasma", a PyQt6 file manager for Arch Linux (Hyprland).
Reply with a single ```python code block that contains ONLY the tool class (plus tiny helpers if really needed).
No explanations before or after the code block. UI text must be in English.

HOW A TOOL WORKS
- A tool is a class that inherits from `Tool`. The app builds a page for it: a file list (the user adds files),
  an "Options" card (made from your build()), an output-folder card, a Start button, a progress bar and a log.
- build() / options() / validate() run in the GUI thread. process() runs in a BACKGROUND thread:
  never touch widgets there, never use QPixmap (use QImage), never call QApplication.

CLASS ATTRIBUTES (all optional except title)
  title = "Short name"            # shown on the tile
  desc = "One short line"         # shown under the title (keep it under ~45 characters)
  category = "Custom"             # home-page section: "Organize", "Convert", "Check & verify",
                                  # or your own; "Custom" lands in "Your tools"
  icon = "tools"                  # one of: {ICONS}
  exts = {{"png", "jpg"}}           # accepted file extensions, lowercase, no dot; None = any file
  multi = True                    # False = a single input file
  min_files = 1
  files = True                    # accepts plain files (set False for a tool that only works on folders)
  dirs = False                    # True = the user may add FOLDERS too; then `src` can be a directory (Path)
  min_files = 1                   # 0 = the tool needs no input at all (then override process_all, see below)
  inplace = False                 # True = no output-folder card (rename-style tools)
  in_title = "Files"              # heading of the input card, e.g. "Folders to scan"
  drop_hint = "Drop files here, or use the buttons below"   # text shown while the list is empty
  run_label = "Start"             # text of the big button, e.g. "Analyze", "Convert"
  out_text = "Save the result next to the original file"   # label of the output-folder checkbox
  needs = (("ffmpeg",),)          # executables required; inner tuple = alternatives, e.g. ("pandoc", "soffice")
  hint = "ffmpeg"                 # Arch package name(s) shown when something is missing

METHODS
  def build(self, f):             # create option widgets, add them with f.row(label, widget, hint="")  -> returns widget
  def options(self) -> dict:      # read the widgets, return a plain dict (this dict is passed to process)
  def validate(self, files, o) -> str:        # return an error message, or "" when fine
  def preview(self, files, o) -> list:        # OPTIONAL: defining this adds a Preview button.
                                  # Return lines describing what a run WOULD do (GUI thread:
                                  # keep it fast, cap the lines, change nothing on disk)
  undo_label = "Undo last run"    # OPTIONAL, with undo() below: adds an undo button that is
                                  # enabled while a recorded previous run can be undone
  def undo(self, ctx, files, outdir, o):      # OPTIONAL: undo the last run (background thread).
                                  # Record moves with write_undo_manifest(self.title, [(new, old), ...])
                                  # in process, read them back with read_undo_manifest(self.title),
                                  # move things back, then clear_undo_manifest(self.title) and
                                  # ctx.finish(*restored)
  def process(self, ctx, src, outdir, o) -> list:   # work for ONE input file (src is a pathlib.Path)
                                  # outdir is a Path or None (= next to the source); return the list of created paths
  def process_all(self, ctx, files, outdir, o):     # OPTIONAL: override instead of process() when all files are
                                  # combined into one result (merge, archive ...). Call ctx.finish(dest) at the end.
  Inside methods: self.folder(src, outdir) -> the Path to write into (use it!), f.files() -> list[Path] (GUI thread only)

ctx (inside process):
  ctx.log("text")                 # append a line to the log
  ctx.progress(0.5)               # 0..1, or -1 for "unknown"
  ctx.run([cmd, arg, ...], cwd=None, env=None, quiet=False) -> str   # runs a program, streams output to the log,
                                  # raises RuntimeError with the error text if it fails
  ctx.check()                     # raises if the user pressed Cancel (call it inside long loops)
  ctx.partial.append(path)        # files/folders that are deleted automatically if the job fails or is cancelled
A tool that makes a report (html, txt, csv ...) just returns the report path: the page then shows "Open result" and
  "Show in folder" buttons. A tool that needs NO input (min_files = 0, files = False) must override process_all(); use
  self.folder(Path.home(), outdir) as the place to write. For long scans call ctx.check() often and ctx.progress(-1).
  When the user adds a folder, `src` is that folder; `outdir` None means "next to it" (self.folder() handles it).
RULES: never overwrite existing files — create results with unique_dest(folder, "name.ext") or make_dir(folder, "name").
  Never use hover tooltips anywhere — the app has none; put the information on the page itself.
  Raise an exception with a clear message on failure. Prefer ctx.run() with external programs; use stdlib otherwise.

ALREADY AVAILABLE (do not import these): Path, os, re, shutil, subprocess, tempfile, shlex, signal, Qt, QColor, QImage,
  QImageReader, QPixmap, QPainter, QRect, QRectF, QPointF, QWidget, QLabel, QHBoxLayout, QVBoxLayout, QPlainTextEdit,
  col(name), mono_font(size, bold=False), ui_font(size), human_size(bytes), unique_dest(folder, name), make_dir(folder, name),
  write_undo_manifest(title, pairs), read_undo_manifest(title), clear_undo_manifest(title),
  bin_of(*names) -> path or None, natural_key(s)
  Widgets for build():  edit(text="", placeholder="") -> QLineEdit ·  Combo(["a", "b"], current=None) -> QComboBox
  (.currentText() / .currentIndex()) ·  Check("label", checked=False) -> checkbox (.isChecked())
  Other stdlib modules (json, math, zipfile ...) may be imported at the top of your code.

THEME — the app is themed, so do NOT hard-code colors, fonts or stylesheets. The built-in widgets above already match.
  If you must paint something yourself, only use col("fg"), col("fg_dim"), col("panel"), col("frame"), col("btn"),
  col("btn_hover"), col("accent"), col("on_accent").  Current theme "{THEME}":
{COLORS}
  Fonts: mono_font(12) for text, ui_font(11) for small captions.

EXAMPLE OF A COMPLETE TOOL
```python
class MuteVideo(Tool):
    title = "Mute video"
    desc = "Remove the sound track"
    category = "Convert"
    icon = "tools"
    exts = {{"mp4", "mkv", "webm", "mov"}}
    needs = (("ffmpeg",),)
    hint = "ffmpeg"

    def build(self, f):
        self.suffix = f.row("File name ends with", edit("_muted"))

    def options(self):
        return {{"suffix": self.suffix.text().strip() or "_muted"}}

    def preview(self, files, o):
        return [f"{{f.name}}  →  {{f.stem}}{{o['suffix']}}{{f.suffix}}" for f in files]

    def process(self, ctx, src, outdir, o):
        dest = unique_dest(self.folder(src, outdir), f"{{src.stem}}{{o['suffix']}}{{src.suffix}}")
        ctx.partial.append(dest)
        ctx.run([bin_of("ffmpeg"), "-nostdin", "-v", "error", "-y", "-i", str(src), "-c:v", "copy", "-an", str(dest)])
        return [dest]
```

EXAMPLE 2 — works on folders and writes a report
```python
class FolderSizes(Tool):
    title = "Folder sizes"
    desc = "Which sub-folders are the biggest"
    files = False
    dirs = True
    in_title = "Folders to scan"
    drop_hint = "Add the folders you want to scan"
    run_label = "Scan"
    out_text = "Save the report next to the folder"

    def process(self, ctx, src, outdir, o):
        sizes = {{}}
        for sub in sorted(p for p in src.iterdir() if p.is_dir()):
            ctx.check()
            sizes[sub.name] = sum(f.stat().st_size for f in sub.rglob("*") if f.is_file())
        dest = unique_dest(self.folder(src, outdir), f"{{src.name}}_sizes.txt")
        dest.write_text("\\n".join(f"{{human_size(s):>10}}  {{n}}" for n, s in sorted(sizes.items(), key=lambda x: -x[1])))
        return [dest]
```

THE TOOL I WANT:
{REQUEST}
"""


def build_prompt(request: str) -> str:
    colors = "\n".join(f"    {k:<10} {col(k).name()}" for k in
                       ("fg", "fg_dim", "frame", "panel", "btn", "btn_hover", "accent", "on_accent"))
    return PROMPT_HEAD.format(ICONS=", ".join(sorted(ICONS)), THEME=theme.name, COLORS=colors,
                              REQUEST=request.strip() or "(describe the tool here)")
