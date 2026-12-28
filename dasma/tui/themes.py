"""Colours of the terminal UI — the same Material You colour roles as the GUI themes (style/m3theme.py).

Contains: SEEDS, theme_names(), palette(settings) -> dict of colours, icon_for() (Nerd Font icon of a file).
DASMA_TUI_THEME="Blue light" overrides the saved theme, DASMA_TUI_ASCII=1 turns the icons off.
Send this file for: colours, icons.
"""
from __future__ import annotations

import os

from dasma.style import m3theme, syscolor

SEEDS = {"Purple": "#6750a4", "Brown": "#7a5c3e", "Coral": "#e4572e"}
SYSTEM = "System"


def theme_names() -> list[str]:
    return [f"{s} {m}" for s in list(SEEDS) + [SYSTEM] for m in ("dark", "light")]


def _seed(name: str) -> str:
    if name == SYSTEM:
        return syscolor.accent_color() or SEEDS["Purple"]
    return SEEDS.get(name, SEEDS["Purple"])


def scheme(name: str, mode: str) -> dict:
    light = mode == "light"
    r = m3theme.roles(_seed(name), light)
    return dict(bg=r["surface"], surface=r["cont"], surface2=r["high"], fg=r["on"], dim=r["onv"],
                accent=r["pri"], on_accent=r["onpri"], sel=r["sc"], sel_fg=r["onsc"], dir=r["pri"],
                pill=r["pc"], on_pill=r["onpc"], line=r["ovar"], tert=r["ter"],
                warn="#B3261E" if light else "#F2B8B5", ok="#2E7D32" if light else "#B5E6A8")


def palette(settings) -> dict:
    env = os.environ.get("DASMA_TUI_THEME", "")
    if env:
        parts = env.rsplit(" ", 1)
        if len(parts) == 2 and parts[1] in ("dark", "light"):
            return scheme(parts[0], parts[1])
        return scheme(env, settings.mode)
    return scheme(settings.theme, settings.mode)


_IMG = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "avif", "tiff", "ico"}
_VID = {"mp4", "mkv", "webm", "avi", "mov", "flv", "m4v"}
_AUD = {"mp3", "flac", "ogg", "wav", "m4a", "opus", "aac"}
_ARC = {"zip", "tar", "gz", "xz", "bz2", "zst", "7z", "rar", "tgz", "iso"}
_CODE = {"py", "rs", "c", "cpp", "h", "js", "ts", "go", "java", "sh", "lua", "css", "html", "json", "toml", "yaml", "yml"}
_ICONS = {"dir": "\U000F024B", "link": "\U000F0339", "img": "\U000F021F", "vid": "\U000F0567", "aud": "\U000F0386",
          "arc": "\U000F0187", "pdf": "\U000F0226", "code": "\U000F0174", "file": "\U000F0214"}


def icons_on(settings=None) -> bool:
    if os.environ.get("DASMA_TUI_ASCII"):
        return False
    return True if settings is None else bool(settings.icons)


def icon_for(name: str, is_dir: bool, link: bool = False, on: bool = True) -> str:
    if not on:
        return "/" if is_dir else " "
    if is_dir:
        return _ICONS["link" if link else "dir"]
    ext = name.rpartition(".")[2].lower() if "." in name.lstrip(".") else ""
    for group, key in ((_IMG, "img"), (_VID, "vid"), (_AUD, "aud"), (_ARC, "arc"), (_CODE, "code")):
        if ext in group:
            return _ICONS[key]
    return _ICONS["pdf"] if ext == "pdf" else _ICONS["file"]
