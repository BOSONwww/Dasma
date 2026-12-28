"""KDE/Dolphin service menus, read the way Dolphin reads them.

Contains: service_actions(paths, mimes) -> the custom right-click entries
from ``kio/servicemenus/*.desktop`` (and the legacy ``kservices5/ServiceMenus``)
under the XDG data dirs, filtered by MimeType; run_service(action, paths)
executes one on activation (never during menu construction — a slow or
broken service must not stall or break the menu opening, the Dolphin lesson).
Send this file for: custom context-menu commands, Dolphin compatibility.
"""
from __future__ import annotations

import configparser
import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote


@dataclass(frozen=True)
class ServiceAction:
    name: str
    icon: str            # freedesktop icon-theme name, may be ""
    exec_cmd: str
    submenu: str         # X-KDE-Submenu, may be ""
    mimetypes: tuple     # patterns: "image/*", "inode/directory", "all/allfiles"…
    source: str          # .desktop file name, for Settings/diagnostics


def _dirs() -> list[Path]:
    out = []
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    for base in [data_home, *data_dirs]:
        if not base:
            continue
        out.append(Path(base) / "kio/servicemenus")
        out.append(Path(base) / "kservices5/ServiceMenus")
    return out


_cache: tuple | None = None        # (signature, [ServiceAction])


def _signature(dirs: list[Path]) -> tuple:
    sig = []
    for d in dirs:
        try:
            sig.append((str(d), d.stat().st_mtime_ns))
        except OSError:
            sig.append((str(d), 0))
    return tuple(sig)


def _parse(path: Path) -> list[ServiceAction]:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(path, encoding="utf-8")
    except (OSError, configparser.Error, UnicodeDecodeError):
        return []
    if not parser.has_section("Desktop Entry"):
        return []
    entry = parser["Desktop Entry"]
    if entry.get("Type", "Service").strip() not in ("Service", ""):
        return []
    if entry.get("NoDisplay", "").strip().lower() == "true":
        return []
    mimes = tuple(m.strip() for m in entry.get("MimeType", "all/all").split(";") if m.strip())
    submenu = entry.get("X-KDE-Submenu", "").strip()
    actions = []
    for aid in (a.strip() for a in entry.get("Actions", "").split(";") if a.strip()):
        section = f"Desktop Action {aid}"
        if not parser.has_section(section):
            continue
        act = parser[section]
        name, cmd = act.get("Name", "").strip(), act.get("Exec", "").strip()
        if name and cmd:
            actions.append(ServiceAction(name, act.get("Icon", "").strip(), cmd,
                                         submenu, mimes, path.name))
    return actions


def all_service_actions() -> list[ServiceAction]:
    """Every installed service action, cached until a servicemenus dir changes."""
    global _cache
    dirs = _dirs()
    sig = _signature(dirs)
    if _cache is not None and _cache[0] == sig:
        return _cache[1]
    seen, out = set(), []
    for d in dirs:
        try:
            files = sorted(d.glob("*.desktop"))
        except OSError:
            continue
        for f in files:
            if f.name in seen:              # user dir shadows the system one
                continue
            seen.add(f.name)
            out.extend(_parse(f))
    _cache = (sig, out)
    return out


def _matches(pattern: str, mime: str, is_dir: bool) -> bool:
    if pattern in ("all/all", "*/*"):
        return True
    if pattern == "all/allfiles":
        return not is_dir
    if pattern.endswith("/*"):
        return mime.startswith(pattern[:-1])
    return pattern == mime


def service_actions(paths: list[str], mimes: list[str]) -> list[ServiceAction]:
    """Actions whose MimeType matches every selected path (Dolphin semantics:
    one action for the whole selection, not per file)."""
    if not paths:
        return []
    kinds = [(m, os.path.isdir(p)) for p, m in zip(paths, mimes)]
    return [a for a in all_service_actions()
            if all(any(_matches(pat, mime, is_dir) for pat in a.mimetypes)
                   for mime, is_dir in kinds)]


def _url(path: str) -> str:
    return "file://" + quote(os.path.abspath(path))


def run_service(action: ServiceAction, paths: list[str]) -> bool:
    """Run one service action detached.  Placeholders follow the desktop-entry
    spec: %f first file, %F all files, %u/%U URLs, %d first folder, %% literal.
    No shell: the Exec line is split, never interpreted."""
    if not paths:
        return False
    argv: list[str] = []
    for token in shlex.split(action.exec_cmd):
        if token == "%F":
            argv.extend(paths)
        elif token == "%U":
            argv.extend(_url(p) for p in paths)
        else:
            token = (token.replace("%f", paths[0]).replace("%u", _url(paths[0]))
                     .replace("%d", os.path.dirname(paths[0]) or "/")
                     .replace("%%", "%"))
            argv.append(token)
    if not argv:
        return False
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return True
    except OSError:
        return False
