"""“Open with”: which installed programs can open a file, and starting one.

Contains: apps_for() (programs registered for a MIME type, default first), all_apps(), icon_for(), set_default(), launch() (start a program on files),
launch_command() (run a typed command on files).
Send this file for: the Open with submenu, how .desktop files are read.
"""
from __future__ import annotations

import configparser
import locale
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from dasma.core.system import find_terminal, spawn


@dataclass
class App:
    desktop_id: str          # e.g. "org.gnome.gedit.desktop"
    name: str
    exec: str
    icon: str
    path: str                # full path of the .desktop file
    generic: str = ""        # "Web Browser", "Text Editor" …
    keywords: str = ""       # extra words the search matches
    terminal: bool = False   # needs a terminal window


def _data_dirs() -> list[Path]:
    home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    dirs = [home] + [Path(d) for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d]
    dirs += [Path.home() / ".local/share/flatpak/exports/share", Path("/var/lib/flatpak/exports/share")]
    seen, out = set(), []
    for d in dirs:
        if str(d) not in seen:
            seen.add(str(d))
            out.append(d)
    return out


def _config_dirs() -> list[Path]:
    home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return [home] + [Path(d) for d in (os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":") if d]


def _read_ini(path: Path) -> configparser.ConfigParser | None:
    cp = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    cp.optionxform = str
    try:
        cp.read(path, encoding="utf-8")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return None
    return cp


def _ids_from_mimeinfo(mime: str) -> list[str]:
    out: list[str] = []
    for d in _data_dirs():
        cp = _read_ini(d / "applications" / "mimeinfo.cache")
        if cp and cp.has_option("MIME Cache", mime):
            out += [x for x in cp.get("MIME Cache", mime).split(";") if x]
    return out


def _ids_from_mimeapps(mime: str) -> tuple[list[str], list[str]]:
    """(default/added, removed) desktop ids from mimeapps.list files."""
    added, removed = [], []
    files = [d / "mimeapps.list" for d in _config_dirs()] + [d / "applications" / "mimeapps.list" for d in _data_dirs()]
    for f in files:
        cp = _read_ini(f)
        if not cp:
            continue
        for sec in ("Default Applications", "Added Associations"):
            if cp.has_option(sec, mime):
                added += [x for x in cp.get(sec, mime).split(";") if x]
        if cp.has_option("Removed Associations", mime):
            removed += [x for x in cp.get("Removed Associations", mime).split(";") if x]
    return added, removed


def _lang() -> str:
    try:
        return (locale.getlocale()[0] or os.environ.get("LANG", "") or "").split(".")[0]
    except (ValueError, TypeError):
        return ""


def _loc(e, key: str) -> str:
    lang = _lang()
    for k in ([f"{key}[{lang}]", f"{key}[{lang.split('_')[0]}]"] if lang else []) + [key]:
        if e.get(k):
            return e.get(k)
    return ""


def _from_file(f: Path, desktop_id: str) -> App | None:
    cp = _read_ini(f)
    if not cp or not cp.has_section("Desktop Entry"):
        return None
    e = cp["Desktop Entry"]
    if e.get("Type", "Application") != "Application" or e.get("NoDisplay", "false").lower() == "true" \
            or e.get("Hidden", "false").lower() == "true" or not e.get("Exec"):
        return None
    return App(desktop_id, _loc(e, "Name") or desktop_id[:-8], e["Exec"], e.get("Icon", ""), str(f),
               _loc(e, "GenericName"), (_loc(e, "Keywords") + " " + _loc(e, "Comment")).replace(";", " "),
               e.get("Terminal", "false").lower() == "true")


def _load(desktop_id: str) -> App | None:
    for d in _data_dirs():
        f = d / "applications" / desktop_id
        if not f.is_file() and "-" in desktop_id:                  # "kde-foo.desktop" ↔ "kde/foo.desktop"
            f = d / "applications" / desktop_id.replace("-", "/", 1)
        if f.is_file():
            app = _from_file(f, desktop_id)
            if app:
                return app
    return None


_all_cache: list[App] | None = None


def all_apps(refresh: bool = False) -> list[App]:
    """Every installed program that has a menu entry, sorted by name."""
    global _all_cache
    if _all_cache is not None and not refresh:
        return _all_cache
    seen: dict[str, App] = {}
    for d in _data_dirs():
        base = d / "applications"
        if not base.is_dir():
            continue
        for f in base.rglob("*.desktop"):
            did = str(f.relative_to(base)).replace("/", "-")
            if did in seen:
                continue
            app = _from_file(f, did)
            if app:
                seen[did] = app
    _all_cache = sorted(seen.values(), key=lambda a: a.name.lower())
    return _all_cache


def icon_for(app: App):
    """The program's icon from the icon theme (or its own file), or None."""
    from PyQt6.QtGui import QIcon
    if not app.icon:
        return None
    ic = QIcon(app.icon) if os.path.isabs(app.icon) else QIcon.fromTheme(app.icon)
    return None if ic.isNull() else ic


def set_default(mime: str, app: App) -> bool:
    """Make `app` the default program for `mime` (what plain “Open” uses in most file managers)."""
    if shutil.which("gio"):
        r = subprocess.run(["gio", "mime", mime, app.desktop_id], capture_output=True)
        if r.returncode == 0:
            return True
    f = _config_dirs()[0] / "mimeapps.list"
    cp = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    cp.optionxform = str
    try:
        if f.exists():
            cp.read(f, encoding="utf-8")
        if not cp.has_section("Default Applications"):
            cp.add_section("Default Applications")
        cp.set("Default Applications", mime, app.desktop_id + ";")
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "w", encoding="utf-8") as fh:
            cp.write(fh, space_around_delimiters=False)
        return True
    except (OSError, configparser.Error):
        return False


def apps_for(mime: str) -> list[App]:
    """Programs that can open `mime`: the default one first, then the others alphabetically."""
    added, removed = _ids_from_mimeapps(mime)
    ordered, seen = [], set()
    for i in added + sorted(_ids_from_mimeinfo(mime)):
        if i in seen or i in removed:
            continue
        seen.add(i)
        ordered.append(i)
    apps = [a for a in (_load(i) for i in ordered) if a]
    if not apps:
        return []
    default, rest = apps[0], sorted(apps[1:], key=lambda a: a.name.lower())
    return [default] + rest


def _single_file_only(exec_line: str) -> bool:
    """True for an Exec line that takes ONE file (%f / %u), so several files need one start each."""
    return ("%f" in exec_line or "%u" in exec_line) and "%F" not in exec_line and "%U" not in exec_line


def _expand(exec_line: str, paths: list[str], name: str = "", icon: str = "") -> list[str]:
    """Fill in the %f %F %u %U … codes of a desktop Exec line."""
    try:
        parts = shlex.split(exec_line.replace("%%", "\0"))
    except ValueError:
        parts = exec_line.split()
    out, used = [], False
    uris = [Path(p).as_uri() for p in paths]
    for a in parts:
        if a == "%F":
            out += paths
            used = True
        elif a == "%U":
            out += uris
            used = True
        elif a == "%f":
            out.append(paths[0])
            used = True
        elif a == "%u":
            out.append(uris[0])
            used = True
        elif a == "%c":
            out.append(name)
        elif a == "%i":
            out += ["--icon", icon] if icon else []
        elif a == "%k":
            continue
        else:
            # other codes are dropped FIRST, then the file name goes in (a name like "100%d.txt" stays intact)
            a = re.sub(r"%[FUdDnNvmick]", "", a)
            if "%f" in a or "%u" in a:
                a = a.replace("%f", paths[0]).replace("%u", uris[0])
                used = True
            out.append(a.replace("\0", "%"))
    if not used:
        out += paths if "%F" in exec_line or "%U" in exec_line else paths[:1]
    return out


def launch(app: App, paths: list[str]) -> bool:
    """Start `app` on `paths`; the program runs detached from the file manager."""
    if not paths:
        return False
    batches = [[p] for p in paths] if _single_file_only(app.exec) else [paths]     # one start per file
    ok = True
    for batch in batches:
        argv = _expand(app.exec, batch, app.name, app.icon)
        if app.terminal:
            term = find_terminal()
            if term:
                argv = shlex.split(term) + ["-e"] + argv
        ok = spawn(argv, cwd=str(Path(batch[0]).parent)) and ok
    return ok


def launch_command(command: str, paths: list[str]) -> bool:
    """Run a command the user typed (e.g. "gimp" or "vlc --fullscreen") on the files."""
    try:
        argv = shlex.split(command)
    except ValueError:
        return False
    if not argv or not paths:
        return False
    return spawn(argv + paths, cwd=str(Path(paths[0]).parent))
