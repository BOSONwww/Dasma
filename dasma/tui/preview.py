"""What the preview pane and Quick Look show for a file: folder listing, text (coloured), or file facts.

Contains: preview_lines(entry, w, h, colors, icons_on) -> [[(text, colour)]], file_facts(entry), read_text().
Everything is bounded (first 16 KB / 400 names) so moving the cursor over huge things stays instant.
Send this file for: what the preview pane shows.
"""
from __future__ import annotations

import itertools
import os
from datetime import datetime

from dasma.core.formatting import human_size
from dasma.tui import highlight
from dasma.tui.model import Entry
from dasma.tui.themes import icon_for


def read_text(path: str, limit: int = 16384) -> tuple[str | None, str]:
    """(text, error).  text is None for binary files."""
    try:
        with open(path, "rb") as f:
            data = f.read(limit)
    except OSError as e:
        return None, e.strerror or str(e)
    if b"\0" in data:
        return None, ""
    return data.decode("utf-8", "replace").replace("\t", "    ").replace("\r", ""), ""


def file_facts(e: Entry) -> str:
    return f"{human_size(e.size)}  ·  {datetime.fromtimestamp(e.mtime):%Y-%m-%d %H:%M}"


def preview_lines(e: Entry, w: int, h: int, c: dict, icons: bool = True) -> list[list[tuple[str, str]]]:
    """Rows of (text, colour) pieces."""
    dim, fg, warn = c["dim"], c["fg"], c["warn"]
    out: list[list[tuple[str, str]]] = []
    if e.is_dir:
        try:
            with os.scandir(e.path) as it:
                ents = list(itertools.islice(it, 400))
            ents.sort(key=lambda d: (not d.is_dir(), d.name.lower()))
            for d in ents[:h]:
                isd = d.is_dir()
                out.append([(f"{icon_for(d.name, isd, on=icons)} {d.name}", c["dir"] if isd else fg)])
            if not ents:
                out.append([("empty folder", dim)])
        except OSError as err:
            out.append([(err.strerror or str(err), warn)])
        return out
    out.append([(file_facts(e), dim)])
    out.append([("", fg)])
    text, err = read_text(e.path)
    if err:
        out.append([(err, warn)])
    elif text is None:
        out.append([(f"{(e.ext or 'binary').upper()} file — no text preview", dim)])
    else:
        lang = highlight.language_for(e.path)
        role = {"fg": fg, "comment": dim, "string": c["tert"], "number": c["tert"], "keyword": c["accent"]}
        for ln in text.splitlines()[: max(0, h - 2)]:
            ln = "".join(ch for ch in ln if ch >= " ")
            out.append([(t, role[r]) for t, r in highlight.colour_line(ln, lang)])
    return out
