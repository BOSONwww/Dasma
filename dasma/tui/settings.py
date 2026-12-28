"""Saved choices of the terminal UI (~/.config/dasma/tui.json).

Contains: DEFAULTS, load(), Settings (a dict you read like attributes; save() writes it back).
Send this file for: what the terminal UI remembers (theme, hidden files, sort, group, bookmarks …).
"""
from __future__ import annotations

import json
import os

DEFAULTS = {
    "theme": "Purple", "mode": "dark",           # Material You seed name (or "System") and dark / light
    "hidden": False, "folders_first": True, "hidden_last": False,
    "sort": "name", "asc": True, "group": "",
    "preview": True, "images": True, "icons": True, "confirm_trash": False,
    "bookmarks": [], "recent": [],
}


def path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "dasma", "tui.json")


class Settings:
    def __init__(self, data: dict | None = None, file: str | None = None):
        self.file = file if file is not None else path()
        self.d = dict(DEFAULTS)
        if data:
            self.d.update({k: v for k, v in data.items() if k in DEFAULTS})

    def __getattr__(self, k):
        try:
            return self.__dict__["d"][k]
        except KeyError:
            raise AttributeError(k) from None

    def __setattr__(self, k, v):
        if k in ("d", "file"):
            object.__setattr__(self, k, v)
        else:
            self.d[k] = v

    def save(self):
        if not self.file:
            return
        try:
            os.makedirs(os.path.dirname(self.file), exist_ok=True)
            with open(self.file, "w", encoding="utf-8") as f:
                json.dump(self.d, f, indent=1)
        except OSError:
            pass

    def remember_dir(self, p: str):
        r = [x for x in self.recent if x != p]
        self.recent = ([p] + r)[:12]


def load(file: str | None = None) -> Settings:
    f = file if file is not None else path()
    try:
        with open(f, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            data = None
    except (OSError, ValueError):
        data = None
    return Settings(data, f)
