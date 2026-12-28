"""Group By (like Dolphin): which group a file belongs to, and the title of that group.

Contains: GROUP_KEYS (what the Group By menu offers), bucket(key, ...) -> (rank, title), HEADER_H (height of the group
title band in both views).  The proxy sorts by the rank first, so the members of a group stay together; the views
draw the title band above the first row of each group (files/delegates.py).
Send this file for: what the groups are called, how files are put into groups (size ranges, date ranges, letters).
"""
from __future__ import annotations

import time
from datetime import date, datetime

HEADER_H = 40

GROUP_KEYS = [("", "None"), ("name", "Name"), ("size", "Size"), ("modified", "Date Modified"),
              ("created", "Date Created"), ("type", "Type"), ("permissions", "Permissions"),
              ("owner", "Owner"), ("group", "Group")]

_KIB = 1024
_SIZES = [(16 * _KIB, "Tiny  (under 16 KiB)"), (_KIB * _KIB, "Small  (under 1 MiB)"),
          (16 * _KIB * _KIB, "Medium  (under 16 MiB)"), (128 * _KIB * _KIB, "Large  (under 128 MiB)")]
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]


_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _perm_text(value: int) -> str:
    out = ""
    for shift in (12, 8, 4, 0):                  # QFile.Permission: owner 0x4000.., user 0x0400.., group 0x40.., other 0x4..
        if shift == 8:
            continue                              # "user" duplicates "owner" for display
        r, w, x = (value >> shift) & 4, (value >> shift) & 2, (value >> shift) & 1
        out += ("r" if r else "-") + ("w" if w else "-") + ("x" if x else "-")
    return out


def _date_bucket(ms: int) -> tuple[int, str]:
    """Dolphin's date groups: Today, Yesterday (Month, Year), Friday (Month, Year) for the last week, then
    One / Two / Three Weeks Ago, Earlier this Month, Last Month (…), and "Month, Year" for anything older.
    The rank is a day number: the newer the group, the larger."""
    d = datetime.fromtimestamp(ms / 1000.0).date() if ms > 0 else date(1970, 1, 1)
    today = date.fromtimestamp(time.time())
    t = today.toordinal()
    days = t - d.toordinal()
    tail = f"{_MONTHS[d.month - 1]}, {d.year}"
    if days <= 0:
        return t, "Today"
    if days == 1:
        return t - 1, f"Yesterday ({tail})"
    if days <= 7:
        return d.toordinal(), f"{_WEEKDAYS[d.weekday()]} ({tail})"
    for limit, label in ((14, "One Week Ago"), (21, "Two Weeks Ago"), (28, "Three Weeks Ago")):
        if days <= limit:
            return t - limit, f"{label} ({tail})"
    months = (today.year - d.year) * 12 + today.month - d.month
    if months == 0:
        return date(d.year, d.month, 1).toordinal(), "Earlier this Month"
    if months == 1:
        return date(d.year, d.month, 1).toordinal(), f"Last Month ({tail})"
    return date(d.year, d.month, 1).toordinal(), tail


def bucket(key: str, name: str, is_dir: bool, size: int, info, type_text) -> tuple[int, str]:
    """(rank, title) of one file.  `info` is its QFileInfo, `type_text` a callable giving the Type column text
    (only called for key == "type")."""
    if key == "name":
        s = name.lstrip(".")[:1] or "."
        if s.isdigit():
            return 0, "0–9"
        if s.isalpha():
            return 1, s.upper()
        return 2, "#"
    if key == "size":
        if is_dir:
            return 0, "Folders"
        for i, (limit, title) in enumerate(_SIZES, 1):
            if size < limit:
                return i, title
        return len(_SIZES) + 1, "Huge  (128 MiB and more)"
    if key == "type":
        return (0, "Folder") if is_dir else (1, type_text())
    if key == "modified":
        return _date_bucket(info.lastModified().toMSecsSinceEpoch())
    if key == "created":
        t = info.birthTime()
        return _date_bucket((t if t.isValid() else info.lastModified()).toMSecsSinceEpoch())
    if key == "permissions":
        return 0, _perm_text(int(info.permissions().value))
    if key == "owner":
        return 0, info.owner() or "Unknown"
    if key == "group":
        return 0, info.group() or "Unknown"
    return 0, ""
