"""The right-click menus: which entries each one has, and how they group.

Contains: CONTEXT_MENUS (the four menus and their entries, for the Settings window), menu_key() (the key window.py
derives from an entry's label), group_keys(), classify() (the logical group / order / role of an entry, derived
from its label so window.py can keep adding entries in any order and the menu still comes out grouped — see
dasma/ui/context_menu.py), COLLAPSE (entries folded into a submenu when they are all present).
Send this file for: adding / renaming an entry of a right-click menu (it also needs the _add line in window.py,
and a row in _META below if it should not land in the generic "more" group).
"""
from __future__ import annotations

import re
from functools import lru_cache

# label prefixes whose text changes at run time ("Rename 3 items…", "Undo Move", "Show hidden files")
_DYNAMIC = (("Rename", "rename"), ("Undo", "undo"), ("Redo", "redo"),
            ("Hide hidden", "hidden"), ("Show hidden", "hidden"),
            ("Pin tab", "pin_tab"), ("Unpin tab", "pin_tab"))

# (group id, title in Settings, description, [(entry name, label shown in Settings), …])
CONTEXT_MENUS = [
    ("item", "Files & folders", "Right-click on a file or a folder.", [
        ("open", "Open"), ("open_as_folder", "Open as folder"), ("quick_look", "Quick Look"),
        ("open_with", "Open with (submenu)"), ("open_in_terminal", "Open in terminal"),
        ("add_to_places", "Add to Places"), ("open_in_other_pane", "Open in other pane"),
        ("restore", "Restore (Trash)"), ("cut", "Cut"), ("copy", "Copy"),
        ("paste_into_folder", "Paste into folder"), ("rename", "Rename"),
        ("open_in_new_tab", "Open in new tab"), ("extract_here", "Extract here"),
        ("extract_selected", "Extract selected"), ("extract_all", "Extract all"),
        ("extract_to", "Extract to…"), ("compress", "Compress…"), ("create_link", "Create link"),
        ("copy_path", "Copy path"), ("move_to_trash", "Move to Trash"),
        ("delete_permanently", "Delete permanently"), ("properties", "Properties"),
    ]),
    ("empty", "Empty space", "Right-click on the empty part of a folder. “Settings…” is always there.", [
        ("new_folder", "New Folder"), ("new_file", "New File"), ("paste", "Paste"), ("undo", "Undo"),
        ("extract_all", "Extract all"), ("extract_to", "Extract to…"),
        ("redo", "Redo"), ("select_all", "Select all"), ("select_by_pattern", "Select by pattern…"),
        ("invert_selection", "Invert selection"), ("search_in_file_contents", "Search in file contents…"),
        ("recent_files", "Recent files…"), ("new_tab", "New tab"), ("connect_to_server", "Connect to server…"),
        ("mount_drive", "Mount drive…"), ("open_terminal_here", "Open terminal here"),
        ("add_this_folder_to_places", "Add this folder to Places"), ("hidden", "Show / hide hidden files"),
        ("view", "Sort & view (submenu)"), ("empty_trash", "Empty Trash"), ("refresh", "Refresh"),
        ("properties", "Properties"),
    ]),
    ("search", "Search results", "Right-click on a search result.", [
        ("open", "Open"), ("open_with", "Open with (submenu)"), ("open_containing_folder", "Open containing folder"),
        ("open_in_terminal", "Open in terminal"), ("copy", "Copy"), ("cut", "Cut"), ("copy_path", "Copy path"),
        ("move_to_trash", "Move to Trash"), ("delete_permanently", "Delete permanently"),
        ("properties", "Properties"),
    ]),
    ("tabs", "Tabs", "Right-click on a tab.", [
        ("duplicate_tab", "Duplicate tab"), ("pin_tab", "Pin / unpin tab"),
        ("close_tab", "Close tab"), ("close_other_tabs", "Close other tabs"),
        ("close_tabs_to_the_right", "Close tabs to the right"),
        ("reopen_closed_tab", "Reopen closed tab"),
    ]),
    ("places", "Places", "Right-click on an entry in the left panel.", [
        ("open", "Open"), ("open_in_other_pane", "Open in other pane"), ("open_in_terminal", "Open in terminal"),
        ("new_tab_here", "New tab here"), ("mount_and_open", "Mount and open"), ("mount_only", "Mount only"),
        ("copy_path", "Copy path"), ("properties", "Properties"),
        ("remove_from_places", "Remove from Places"), ("unmount", "Unmount"),
        ("safely_remove_eject", "Safely remove (eject)"),
    ]),
]

# Every entry's own icon (3.5.2: Settings showed one generic "menu" glyph
# for all of them).  window.py uses the same names in the real menu, so
# the Settings row and the menu row always match.
ENTRY_ICONS = {
    "open": "open", "open_as_folder": "archive", "quick_look": "eye",
    "open_with": "view_icons", "open_in_terminal": "terminal",
    "open_terminal_here": "terminal", "add_to_places": "bookmark",
    "add_this_folder_to_places": "bookmark", "open_in_other_pane": "preview",
    "restore": "restore", "cut": "cut", "copy": "copy", "paste": "paste",
    "paste_into_folder": "paste", "rename": "rename",
    "open_in_new_tab": "tab", "new_tab": "tab", "new_tab_here": "tab",
    "extract_here": "download", "extract_selected": "download", "extract_all": "download",
    "extract_to": "folder", "compress": "archive",
    "create_link": "link", "copy_path": "text_t", "move_to_trash": "trash",
    "delete_permanently": "delete_forever", "empty_trash": "delete_forever",
    "properties": "info", "new_folder": "new_folder", "new_file": "new_file",
    "undo": "undo", "redo": "redo", "select_all": "select_all",
    "select_by_pattern": "text_t", "invert_selection": "invert",
    "search_in_file_contents": "search", "recent_files": "restore",
    "connect_to_server": "link", "mount_drive": "drive",
    "mount_and_open": "open_in_full", "mount_only": "drive",
    "hidden": "eye", "view": "sort", "refresh": "refresh",
    "open_containing_folder": "folder", "remove_from_places": "close",
    "unmount": "drive", "safely_remove_eject": "eject",
    "duplicate_tab": "copy", "pin_tab": "bookmark", "close_tab": "close",
    "close_other_tabs": "view_icons", "close_tabs_to_the_right": "forward",
    "reopen_closed_tab": "restore", "customize_menu": "tune",
}


def entry_icon(name: str) -> str:
    return ENTRY_ICONS.get(name, "menu")


# Saved menu_off keys from before the Places list matched the real labels:
# "Safely remove (eject)" used to be listed in Settings as plain "Eject".
_KEY_ALIASES = {"places.safely_remove_eject": "places.eject"}


def menu_key(group: str, label: str) -> str | None:
    """Key of a menu entry, e.g. ("item", "Move to Trash") → "item.move_to_trash".  None = cannot be switched off."""
    if label.startswith("Settings"):
        return None                                    # the way back into this window stays
    for prefix, name in _DYNAMIC:
        if label.startswith(prefix):
            return f"{group}.{name}"
    key = f"{group}." + re.sub(r"[^a-z]+", "_", label.lower()).strip("_")
    return _KEY_ALIASES.get(key, key)


def group_keys(group: str) -> list[str]:
    for gid, _title, _desc, entries in CONTEXT_MENUS:
        if gid == group:
            return [f"{gid}.{name}" for name, _ in entries]
    return []


# ── grouping ─────────────────────────────────────────────────────────────────
# Every entry belongs to one logical group; groups are separated by space in
# the menu (no divider lines) and always appear in this order, whatever order
# window.py added them in.  Roles: "primary" = the one obvious action (tonal
# container pill), "destructive" = error colours, "caution" = sits with the
# destructive group but is not itself destructive (Unmount, Remove…).
GROUPS = ("recent", "open", "create", "edit", "transform", "go", "view", "danger", "info")
GROUP_RANK = {g: i for i, g in enumerate(GROUPS)}

# normalised label -> (group, rank inside the group, role)
_META = {
    # open / navigate to the thing itself
    "open": ("open", 0, "normal"),
    "open as folder": ("open", 0, "normal"),
    "quick look": ("open", 1, "normal"),
    "mount and open": ("open", 0, "normal"),
    "restore": ("open", -1, "normal"),
    "open with": ("open", 1, "normal"),
    "open in": ("open", 2, "normal"),
    "mount only": ("open", 1, "normal"),
    "open containing folder": ("open", 3, "normal"),
    "open in new tab": ("open", 4, "normal"),
    "open in other pane": ("open", 5, "normal"),
    "new tab here": ("open", 6, "normal"),
    "open in terminal": ("open", 7, "normal"),
    # create something here (empty space)
    "new": ("create", 0, "normal"),
    "new folder": ("create", 0, "normal"),
    "new file": ("create", 1, "normal"),
    "paste": ("create", 2, "normal"),
    # clipboard / edit the selection
    "cut": ("edit", 0, "normal"),
    "copy": ("edit", 1, "normal"),
    "paste into folder": ("edit", 2, "normal"),
    "rename": ("edit", 3, "normal"),
    "undo": ("edit", 4, "normal"),
    "redo": ("edit", 5, "normal"),
    "select": ("edit", 6, "normal"),
    "select all": ("edit", 6, "normal"),
    "select by pattern": ("edit", 7, "normal"),
    "invert selection": ("edit", 8, "normal"),
    # transform / share / bookmark the selection
    "extract here": ("transform", 0, "normal"),
    "extract selected": ("transform", 0, "normal"),
    "extract all": ("transform", 1, "normal"),
    "extract to": ("transform", 2, "normal"),
    "compress": ("transform", 2, "normal"),
    "create link": ("transform", 3, "normal"),
    "copy path": ("transform", 4, "normal"),
    "add to places": ("view", 0, "normal"),
    "add this folder to places": ("view", 0, "normal"),
    # go somewhere else (empty space)
    "go": ("go", 0, "normal"),
    "search in file contents": ("go", 0, "normal"),
    "recent files": ("go", 1, "normal"),
    "new tab": ("go", 2, "normal"),
    "connect to server": ("go", 3, "normal"),
    "mount drive": ("go", 4, "normal"),
    "open terminal here": ("go", 5, "normal"),
    # how this folder looks
    "sort & view": ("view", 1, "normal"),
    "sort by": ("view", 1, "normal"),
    "view": ("view", 1, "normal"),
    "show hidden files": ("view", 2, "normal"),
    "hide hidden files": ("view", 2, "normal"),
    "refresh": ("view", 3, "normal"),
    "settings": ("view", 4, "normal"),
    # destructive / device removal — always last but one, never next to Open
    "move to trash": ("danger", 0, "destructive"),
    "empty trash": ("danger", 0, "destructive"),
    "delete permanently": ("danger", 1, "destructive"),
    "remove from places": ("danger", 2, "caution"),
    "unmount": ("danger", 3, "caution"),
    "safely remove (eject)": ("danger", 4, "caution"),
    # about the thing
    "properties": ("info", 0, "normal"),
    "customize menu": ("info", 1, "normal"),
    # tabs
    "duplicate tab": ("open", 0, "normal"),
    "pin tab": ("open", 1, "normal"),
    "unpin tab": ("open", 1, "normal"),
    "reopen closed tab": ("open", 2, "normal"),
    "close tab": ("danger", 0, "caution"),
    "close other tabs": ("danger", 1, "caution"),
    "close tabs to the right": ("danger", 2, "caution"),
}

# No "primary" emphasis rows (3.5.2: user — Open had a different colour
# and he doesn't want that; every row looks like the others, only the
# destructive/caution danger language keeps its colour).
# Entries folded into one submenu when at least `min` of them are present
# (after the user's Settings switches have removed the ones they turned off).
# (submenu title, icon name, member labels, minimum members to fold)
COLLAPSE = (
    ("New", "add", ("new folder", "new file"), 2),
    ("Select", "select_all", ("select all", "select by pattern", "invert selection"), 2),
    # a folder's three other ways to open it; a lone "Open in terminal"
    # (search results) stays flat because of the minimum
    ("Open in", "open", ("open in new tab", "open in other pane", "open in terminal"), 2),
    # empty space: the "go somewhere else" entries, so the menu itself stays
    # about this folder (New / Paste / Undo / Select / Sort & view / …)
    ("Go", "open", ("search in file contents", "recent files", "new tab",
                    "connect to server", "mount drive", "open terminal here"), 3),
    # 3.2 compact menu: secondary entries fold away; essentials (Open, Cut,
    # Copy, Rename, Compress, Trash, Properties on items) stay visible.
    ("More", "tune", ("create link", "copy path", "add to places",
                      "add this folder to places", "refresh"), 2),
)

_PAREN = re.compile(r"\s*\([^)]*\)\s*$")


@lru_cache(maxsize=1024)
def normalize(label: str) -> str:
    """The stable form of a label for classification: "Paste (3 items, cut)" → "paste",
    "Rename 3 items…" → "rename", "Undo Move" → "undo", "Compress…" → "compress"."""
    text = " ".join(str(label).replace("&&", "\0").replace("&", "").replace("\0", "&").split())
    text = text.strip().rstrip("…").strip()
    low = text.lower()
    for prefix, name in (("rename", "rename"), ("undo", "undo"), ("redo", "redo")):
        if low == prefix or low.startswith(prefix + " "):
            return name
    if low.startswith("paste into folder"):
        return "paste into folder"
    if low.startswith("paste"):
        return "paste"
    # keep the parenthetical that is part of the name ("Safely remove (eject)")
    if low not in _META:
        low = _PAREN.sub("", low).strip()
    return low


@lru_cache(maxsize=1024)
def classify(label: str) -> tuple[str, int, str]:
    """(group, rank, role) of a menu entry.  Unknown entries land in "transform"
    (middle of the menu, original relative order kept) rather than vanishing."""
    return _META.get(normalize(label), ("transform", 50, "normal"))
