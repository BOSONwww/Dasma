"""A very small syntax colouring for the text preview and Quick Look (no outside library).

Contains: language_for(path), colour_line(line, lang) -> [(text, role)] with role in fg / comment / string / number /
keyword.  It colours one line at a time, so it is cheap enough for a whole screen.
Send this file for: a language coloured wrongly, new keywords.
"""
from __future__ import annotations

import re

_HASH = {"py", "sh", "bash", "zsh", "fish", "toml", "yaml", "yml", "conf", "ini", "rb", "pl", "mk", "cfg", "desktop", "service"}
_SLASH = {"c", "h", "cpp", "hpp", "cc", "js", "ts", "tsx", "jsx", "rs", "go", "java", "kt", "cs", "swift", "css", "scss", "qml", "php"}
_DASH = {"lua", "sql", "hs"}
_KW = set("""def class return if else elif for while import from as with try except finally raise lambda yield pass break
continue in is not and or None True False self fn let mut pub use mod impl struct enum trait match loop const static
function var new this null true false undefined async await void int char bool float double long unsigned static
public private protected package interface extends implements switch case default do then fi esac echo local export
select insert update delete create table where""".split())
_TOKEN = re.compile(r"""("(?:[^"\\]|\\.)*"?|'(?:[^'\\]|\\.)*'?)|(\b\d[\d_]*(?:\.\d+)?\b)|([A-Za-z_][A-Za-z_0-9]*)""")


def language_for(path: str) -> str:
    n = path.rsplit("/", 1)[-1]
    ext = n.rpartition(".")[2].lower() if "." in n.lstrip(".") else n.lower()
    if ext in _HASH or n in ("Makefile", "PKGBUILD", "Dockerfile"):
        return "#"
    if ext in _SLASH:
        return "//"
    if ext in _DASH:
        return "--"
    return ""


def colour_line(line: str, lang: str) -> list[tuple[str, str]]:
    if not lang or len(line) > 400:
        return [(line, "fg")]
    cut = len(line)
    out_comment = ""
    marker = lang
    i = _find_comment(line, marker)
    if i >= 0:
        cut, out_comment = i, line[i:]
    code = line[:cut]
    out: list[tuple[str, str]] = []
    pos = 0
    for m in _TOKEN.finditer(code):
        if m.start() > pos:
            out.append((code[pos:m.start()], "fg"))
        if m.group(1):
            out.append((m.group(1), "string"))
        elif m.group(2):
            out.append((m.group(2), "number"))
        else:
            out.append((m.group(3), "keyword" if m.group(3) in _KW else "fg"))
        pos = m.end()
    if pos < len(code):
        out.append((code[pos:], "fg"))
    if out_comment:
        out.append((out_comment, "comment"))
    return out or [("", "fg")]


def _find_comment(line: str, marker: str) -> int:
    """Index of a comment start that is not inside a string."""
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif line.startswith(marker, i):
            return i
        i += 1
    return -1
