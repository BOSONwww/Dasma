"""The terminal file manager: tabs, split view, keys, drawing and the main loop.

Contains: Action (one command with its keys), ACTIONS, Tab, App (`App.key()` handles one key, `App.draw()` paints the
Screen, `App.run()` is the loop), main().  Layout: tab strip, path bar, Places sidebar, one or two panes, a preview
pane (with a picture where the terminal can show one), and a status / prompt line.
Everything slow — reading folders, copy / move / trash, archives, search, thumbnails — runs on worker threads, so the
screen never waits for the disk.
Send this file for: key bindings, the look of the terminal UI, what the actions do.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from dasma.core import archives, fileops, openwith, undo
from dasma.core.formatting import human_size
from dasma.tui import model, overlays, preview, settings, themes, thumbs
from dasma.tui.pane import Header, Pane
from dasma.tui.term import Screen, Term, fit, text_width


@dataclass
class Action:
    id: str
    label: str
    keys: tuple
    group: str = ""
    when: str = ""            # name of a predicate on App ("" = always)


ACTIONS = [
    Action("down", "Move down", ("j", "down"), "Move"), Action("up_", "Move up", ("k", "up"), "Move"),
    Action("page_down", "Page down", ("ctrl+d", "pagedown"), "Move"), Action("page_up", "Page up", ("ctrl+u", "pageup"), "Move"),
    Action("top", "Go to the top", ("g", "home"), "Move"), Action("bottom", "Go to the bottom", ("G", "end"), "Move"),
    Action("parent", "Parent folder", ("h", "left", "backspace"), "Go"), Action("open", "Open", ("l", "right", "enter"), "Go"),
    Action("back", "Back", ("H",), "Go"), Action("forward", "Forward", ("L",), "Go"),
    Action("home", "Home folder", ("~",), "Go"), Action("goto", "Go to… (places, devices, bookmarks, recent)", ("b",), "Go"),
    Action("path", "Type a path…", ("ctrl+l",), "Go"), Action("bookmark", "Bookmark this folder (again = remove)", ("B",), "Go"),
    Action("quick", "Quick Look", ("space",), "View"), Action("mark", "Mark / unmark", ("m",), "Select"),
    Action("mark_all", "Mark all", ("v",), "Select"), Action("mark_none", "Clear marks", ("V",), "Select"),
    Action("copy", "Copy", ("y",), "Files"), Action("cut", "Cut", ("x",), "Files"), Action("paste", "Paste", ("p",), "Files"),
    Action("copy_other", "Copy to the other pane", ("Y",), "Files", "split"),
    Action("move_other", "Move to the other pane", ("X",), "Files", "split"),
    Action("trash", "Move to Trash", ("d",), "Files"), Action("delete", "Delete forever", ("D",), "Files"),
    Action("rename", "Rename (bulk when files are marked)", ("r",), "Files"),
    Action("new_file", "New file", ("n",), "Files"), Action("new_folder", "New folder", ("N",), "Files"),
    Action("undo", "Undo", ("u",), "Files", "can_undo"), Action("redo", "Redo", ("ctrl+r",), "Files", "can_redo"),
    Action("extract", "Extract archive here", ("E",), "Files", "on_archive"), Action("compress", "Compress…", ("Z",), "Files"),
    Action("restore", "Restore from Trash", ("U",), "Files", "in_trash"), Action("empty_trash", "Empty Trash", (), "Files", "in_trash"),
    Action("props", "Properties", ("i",), "Files"), Action("open_with", "Open with…", ("O",), "Files"),
    Action("open_default", "Open with the default app", ("o",), "Files"), Action("edit", "Edit in $EDITOR", ("e",), "Files"),
    Action("copy_path", "Copy the path", ("c",), "Files"), Action("shell", "Shell here", ("!",), "Files"),
    Action("find", "Find file names here", ("f",), "Search"), Action("grep", "Find text inside files here", ("F",), "Search"),
    Action("filter", "Filter this list by name", ("/",), "Search"), Action("escape", "Clear filter / search / marks", ("esc",), "Search"),
    Action("hidden", "Show hidden files", (".",), "View"), Action("sort", "Sort by (next key)", ("s",), "View"),
    Action("reverse", "Reverse the order", ("S",), "View"), Action("group", "Group by (next)", ("z",), "View"),
    Action("preview", "Preview pane on / off", ("P",), "View"), Action("theme", "Next theme", ("T",), "View"),
    Action("settings", "Settings", (",",), "View"), Action("reload", "Reload", ("R",), "View"),
    Action("tab_new", "New tab", ("t",), "Tabs"), Action("tab_close", "Close tab", ("w",), "Tabs"),
    Action("tab_next", "Next tab", ("]",), "Tabs"), Action("tab_prev", "Previous tab", ("[",), "Tabs"),
    Action("split", "Split view on / off", ("\\",), "Tabs"), Action("switch", "Other pane", ("tab",), "Tabs", "split"),
    Action("menu", "Command menu", (":", "ctrl+p"), "Help"), Action("help", "All keys", ("?",), "Help"),
    Action("quit", "Quit", ("q", "ctrl+c", "eof"), "Help"),
]
KEYMAP = {k: a.id for a in ACTIONS for k in a.keys}
SIDEBAR_W = 20


class Tab:
    def __init__(self, pane: Pane):
        self.panes = [pane]
        self.active = 0
        self.split = False

    @property
    def pane(self) -> Pane:
        return self.panes[self.active]


class App:
    def __init__(self, start: str | None = None, sync: bool = False, st: settings.Settings | None = None):
        self.st = st if st is not None else settings.load()
        self.c = themes.palette(self.st)
        self.sync = sync
        self.term: Term | None = None
        self.scr = Screen(80, 24)
        self.undo = undo.UndoStack()
        self.clip: tuple[str, list[str]] = ("", [])
        self.msg, self.msg_until, self.msg_bad = "", 0.0, False
        self.prompt: dict | None = None
        self.ov: overlays.Overlay | None = None
        self.busy = ""
        self.prog: fileops.Progress | None = None
        self.quit = False
        self.thumbs = thumbs.Thumbs(self.wake)
        self.want_img: tuple | None = None
        self._img_shown: tuple | None = None
        self._suspend: list[str] | None = None
        self._last_click = (0.0, -1, -1)
        self._pcache: dict = {}
        self._mimes: dict = {}
        self.geo = dict(sw=0, panes=[], prev=None, body=(2, 20))
        first = os.path.abspath(start or os.getcwd())
        if not os.path.isdir(first):
            first = os.path.expanduser("~")
        self.tabs = [Tab(Pane(first, self.st, self.wake, sync))]
        self.cur_tab = 0
        self.st.remember_dir(first)

    # ── small helpers ──────────────────────────────────────────────────────
    @property
    def tab(self) -> Tab:
        return self.tabs[self.cur_tab]

    @property
    def pane(self) -> Pane:
        return self.tab.pane

    def wake(self):
        if self.term:
            self.term.wake()

    def say(self, text: str, bad: bool = False, secs: float = 4.0):
        self.msg, self.msg_bad, self.msg_until = text, bad, time.monotonic() + secs

    def images_ok(self) -> bool:
        return bool(self.st.images) and thumbs.supported()

    def icons(self) -> bool:
        return themes.icons_on(self.st)

    def poll(self):
        for t in self.tabs:
            for p in t.panes:
                p.poll()
        n = self.pane.notice
        if n:
            self.pane.notice = ""
            self.say(n, bad=True)

    def reload_all(self):
        for p in self.tab.panes:
            p.reload()

    # predicates for Action.when
    def split(self) -> bool:
        return self.tab.split

    def can_undo(self) -> bool:
        return bool(self.undo.undos)

    def can_redo(self) -> bool:
        return bool(self.undo.redos)

    def on_archive(self) -> bool:
        e = self.pane.current()
        return bool(e and archives.is_archive(e.path))

    def in_trash(self) -> bool:
        return self.pane.cwd.startswith(model.trash_files())

    # ── keys ───────────────────────────────────────────────────────────────
    def key(self, k):
        if isinstance(k, tuple):
            return self._mouse(k)
        if self.prompt is not None:
            return self._prompt_key(k)
        if self.ov is not None:
            if self.ov.key(self, k):
                self.ov = None
            return
        if isinstance(k, str) and k.isdigit() and k != "0" and len(self.tabs) >= int(k):
            self.cur_tab = int(k) - 1
            return
        if k == "esc" and self.busy and self.prog:
            self.prog.cancelled = True
            self.say("Cancelling…")
            return
        aid = KEYMAP.get(k)
        if aid:
            self.run_action(aid)

    def run_action(self, aid: str):
        a = next((x for x in ACTIONS if x.id == aid), None)
        if a is None:
            return
        if a.when and not getattr(self, a.when)():
            self.say("Not available here")
            return
        getattr(self, "a_" + aid)()
        self.pane.clamp()

    # navigation
    def a_down(self): self.pane.move(1)
    def a_up_(self): self.pane.move(-1)
    def a_page_down(self): self.pane.move(max(1, self.pane.rows // 2))
    def a_page_up(self): self.pane.move(-max(1, self.pane.rows // 2))
    def a_top(self): self.pane.set_cursor(0)
    def a_bottom(self): self.pane.set_cursor(len(self.pane.view) - 1)
    def a_parent(self):
        if self.pane.search_mode:
            self.pane.end_search()
        else:
            self.pane.up()

    def a_open(self):
        p = self.pane
        e = p.current()
        if e is None:
            return
        if e.is_dir:
            p.end_search(reload=False) if p.search_mode else None
            p.goto(e.path)
        elif p.search_mode:
            p.end_search(reload=False)
            p.goto(os.path.dirname(e.path), focus=os.path.basename(e.path))
        else:
            self.open_external(e.path)

    def a_back(self): self.pane.go_back()
    def a_forward(self): self.pane.go_forward()
    def a_home(self): self.pane.goto(os.path.expanduser("~"))

    def a_goto(self):
        items = [(f"{n}", home_hint(p), (lambda p=p: self.pane.goto(p))) for n, p in model.places()]
        items += [(f"⏏ {n}", home_hint(p), (lambda p=p: self.pane.goto(p))) for n, p in model.devices()]
        items += [(f"★ {os.path.basename(p) or p}", home_hint(p), (lambda p=p: self.pane.goto(p)))
                  for p in self.st.bookmarks if os.path.isdir(p)]
        seen = {p for _, _, _ in items for p in ()}
        items += [(f"↺ {os.path.basename(p) or p}", home_hint(p), (lambda p=p: self.pane.goto(p)))
                  for p in self.st.recent if os.path.isdir(p) and p != self.pane.cwd and p not in seen]
        self.ov = overlays.MenuOverlay("Go to", items)

    def a_path(self):
        self.ask("Go to", self.pane.cwd + "/", lambda s: self._go_typed(s), kind="path")

    def _go_typed(self, s: str):
        s = os.path.expanduser(s.strip())
        if s:
            if os.path.isfile(s):
                self.pane.goto(os.path.dirname(os.path.abspath(s)), focus=os.path.basename(s))
            else:
                self.pane.goto(s)

    def a_bookmark(self):
        p = self.pane.cwd
        if p in self.st.bookmarks:
            self.st.bookmarks = [b for b in self.st.bookmarks if b != p]
            self.say("Bookmark removed")
        else:
            self.st.bookmarks = self.st.bookmarks + [p]
            self.say("Bookmarked")
        self.st.save()

    # selection
    def a_mark(self):
        e = self.pane.current()
        if e:
            self.pane.marks ^= {e.path}
            self.pane.move(1)

    def a_mark_all(self): self.pane.marks = {e.path for e in self.pane.view}
    def a_mark_none(self): self.pane.marks.clear()

    def a_quick(self):
        p = self.pane
        if p.view:
            self.ov = overlays.QuickLook(list(p.view), p.cur)

    # files
    def a_copy(self): self._clip("copy")
    def a_cut(self): self._clip("cut")

    def _clip(self, mode: str):
        t = self.pane.targets()
        if t:
            self.clip = (mode, t)
            self.pane.marks.clear()
            self.say(f"{len(t)} item(s) {'copied' if mode == 'copy' else 'cut'} — press p in the target folder")

    def a_paste(self):
        mode, paths = self.clip
        if not paths:
            self.say("Nothing to paste")
            return
        self.transfer(paths, self.pane.cwd, mode)
        if mode == "cut":
            self.clip = ("", [])

    def a_copy_other(self): self._other("copy")
    def a_move_other(self): self._other("cut")

    def _other(self, mode: str):
        t = self.tab
        paths = t.pane.targets()
        dest = t.panes[1 - t.active].cwd
        if paths:
            t.pane.marks.clear()
            self.transfer(paths, dest, mode)

    def a_trash(self):
        t = self.pane.targets()
        if not t:
            return
        if self.in_trash():
            return self.a_delete()
        what = os.path.basename(t[0]) if len(t) == 1 else f"{len(t)} items"
        if self.st.confirm_trash:
            self.ask(f"Move to Trash: {what}?  (y/n)", "", lambda _s: self.trash(t), kind="confirm")
        else:
            self.trash(t)

    def a_delete(self):
        t = self.pane.targets()
        if t:
            what = os.path.basename(t[0]) if len(t) == 1 else f"{len(t)} items"
            self.ask(f"Delete forever: {what}?  (y/n)", "", lambda _s: self.delete(t), kind="confirm")

    def a_rename(self):
        p = self.pane
        if len(p.marks) > 1:
            names = [os.path.basename(x) for x in p.targets()]
            self.ask(f"Rename {len(names)} files:  s/old/new/  or  name-{{n:02}}{{ext}}", "",
                     lambda s, paths=p.targets(): self._bulk(paths, s))
            return
        e = p.current()
        if e:
            self.ask("Rename", e.name, lambda s, e=e: self._rename(e, s))

    def a_new_file(self): self.ask("New file", "", lambda s: self._create(s, False))
    def a_new_folder(self): self.ask("New folder", "", lambda s: self._create(s, True))

    def a_undo(self):
        try:
            self.say("Undone: " + self.undo.undo())
        except Exception as e:                       # noqa: BLE001 — shown to the user
            self.say(str(e), bad=True)
        self.reload_all()

    def a_redo(self):
        try:
            self.say("Redone: " + self.undo.redo())
        except Exception as e:                       # noqa: BLE001
            self.say(str(e), bad=True)
        self.reload_all()

    def a_extract(self):
        e = self.pane.current()
        dest = self.pane.cwd

        def run(prog):
            size = max(os.path.getsize(e.path), 1)
            prog.setup([float(size)], size)
            prog.begin(0, e.name, 1)
            archives.extract(e.path, dest, True, prog)
        self.task("Extracting " + e.name, run, "Extracted")

    def a_compress(self):
        paths = self.pane.targets()
        if not paths:
            return
        name = archives.default_archive_name(paths, ".zip")
        self.ask("Archive name (.zip .tar.gz .tar.xz .tar.bz2 .tar .7z)", name,
                 lambda s, paths=paths: self._compress(paths, s))

    def _compress(self, paths: list[str], name: str):
        name = name.strip()
        if not name or "/" in name:
            return
        kind = None
        for _label, (ext, k) in archives.FORMATS.items():
            if name.lower().endswith(ext):
                kind = k
        if kind is None:
            name, kind = name + ".zip", "zip"
        target = os.path.join(self.pane.cwd, name)

        def run(prog):
            sizes = [fileops.tree_stats(p, prog) for p in paths]
            total = sum(b for b, _ in sizes)
            prog.setup([float(max(total, 1))], total)
            prog.begin(0, name, sum(f for _, f in sizes))
            archives.compress(paths, target, kind, prog)
        self.pane.marks.clear()
        self.task("Compressing " + name, run, "Archive created")

    def a_restore(self):
        t = self.pane.targets()

        def run(prog):
            for p in t:
                fileops.restore_from_trash(p)
        self.pane.marks.clear()
        self.task("Restoring", run, f"{len(t)} item(s) restored")

    def a_empty_trash(self):
        t = [e.path for e in self.pane.all]
        self.ask(f"Empty the Trash ({len(t)} items)?  (y/n)", "", lambda _s: self.delete(t), kind="confirm")

    def a_props(self):
        e = self.pane.current()
        if e is None:
            return
        lines: list[tuple[str, str]] = [("General", "")]
        st = e.stat()
        lines += [("Name", e.name), ("Location", os.path.dirname(e.path))]
        if e.is_link:
            lines.append(("Link to", os.readlink(e.path) if os.path.islink(e.path) else ""))
        lines.append(("Type", "Folder" if e.is_dir else (self.mime(e.path) or "File")))
        size_row = len(lines)
        lines.append(("Size", "…" if e.is_dir else f"{human_size(e.size)}  ({e.size:,} bytes)"))
        if st:
            lines += [("", ""), ("Details", ""),
                      ("Modified", f"{datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M:%S}"),
                      ("Accessed", f"{datetime.fromtimestamp(st.st_atime):%Y-%m-%d %H:%M:%S}"),
                      ("Permissions", f"{model._Perm(st.st_mode).value and ''}{oct(st.st_mode & 0o7777)[2:]}  "
                                      f"{_perm_text(st.st_mode)}"),
                      ("Owner", f"{model._owner(st.st_uid)}:{model._owner(st.st_gid, True)}")]
        try:
            du = shutil.disk_usage(e.path)
            lines += [("", ""), ("Disk", ""), ("Free", f"{human_size(du.free)} of {human_size(du.total)}")]
        except OSError:
            pass
        ov = overlays.TextOverlay("Properties   (x = toggle executable · esc close)", lines)

        def toggle_x():
            try:
                os.chmod(e.path, (os.stat(e.path).st_mode ^ 0o111) & 0o7777)
                self.say("Executable bit changed")
                self.ov = None
            except OSError as err:
                self.say(str(err), bad=True)
        ov.on_x = toggle_x
        self.ov = ov
        if e.is_dir:
            def count():
                from dasma.core import native
                r = native.tree_stats(e.path, None, 8.0) if native.available() else None
                if r is None:
                    r = (*fileops.tree_stats(e.path), True)
                b, n, complete = r
                lines[size_row] = ("Size", f"{human_size(b)}  ·  {n:,} files" + ("" if complete else "  (partial)"))
                self.wake()
            if self.sync:
                count()
            else:
                threading.Thread(target=count, daemon=True, name="dasma-tui-size").start()

    def mime(self, path: str) -> str:
        if path not in self._mimes:
            m = ""
            if shutil.which("xdg-mime"):
                try:
                    m = subprocess.run(["xdg-mime", "query", "filetype", path], capture_output=True, text=True,
                                       timeout=2).stdout.strip()
                except (OSError, subprocess.SubprocessError):
                    m = ""
            if not m:
                import mimetypes
                m = mimetypes.guess_type(path)[0] or ""
            self._mimes[path] = m
        return self._mimes[path]

    def a_open_with(self):
        t = self.pane.targets()
        if not t:
            return
        mime = self.mime(t[0])
        items = [(a.name, "", (lambda a=a: self._launch(a, t))) for a in openwith.apps_for(mime)] if mime else []
        items.append(("Other command…", "", lambda: self.ask("Command to run on the file(s)", "",
                                                             lambda s: self._cmd(s, t))))
        self.ov = overlays.MenuOverlay("Open with", items, filterable=False)

    def _launch(self, app, paths):
        self.say("Started " + app.name if openwith.launch(app, paths) else "Could not start " + app.name,
                 bad=False)

    def _cmd(self, s, paths):
        if not openwith.launch_command(s, paths):
            self.say("Could not run: " + s, bad=True)

    def a_open_default(self):
        e = self.pane.current()
        if e:
            self.open_external(e.path)

    def a_edit(self):
        e = self.pane.current()
        if e and not e.is_dir:
            self.edit(e)

    def edit(self, e):
        self._suspend = [os.environ.get("EDITOR") or os.environ.get("VISUAL") or "nano", e.path]

    def a_copy_path(self):
        e = self.pane.current()
        if e:
            self._copy_text(e.path)

    def a_shell(self):
        self._suspend = [os.environ.get("SHELL") or "/bin/sh"]

    # search / filter
    def a_find(self): self.ask("Find file names (every word must match)", "", lambda s: self.pane.search("name", s))
    def a_grep(self): self.ask("Find text inside files", "", lambda s: self.pane.search("text", s))
    def a_filter(self): self.ask("Filter", self.pane.filter, self._set_filter)

    def _set_filter(self, s: str):
        self.pane.filter = s.strip()
        self.pane.rebuild()

    def a_escape(self):
        p = self.pane
        if p.search_mode:
            p.end_search()
        else:
            p.filter = ""
            p.marks.clear()
            p.rebuild()

    # view
    def _view_changed(self):
        self.st.save()
        for p in self.tab.panes:
            p.show_hidden = bool(self.st.hidden)
            p.sort_key, p.asc, p.group = self.st.sort, bool(self.st.asc), self.st.group
            p.resort()

    def a_hidden(self):
        self.st.hidden = not self.st.hidden
        self._view_changed()

    def a_sort(self):
        keys = model.SORT_KEYS
        self.st.sort = keys[(keys.index(self.st.sort) + 1) % len(keys)]
        self.say(f"sorted by {self.st.sort} {'↑' if self.st.asc else '↓'}")
        self._view_changed()

    def a_reverse(self):
        self.st.asc = not self.st.asc
        self._view_changed()

    def a_group(self):
        keys = model.GROUP_KEYS
        self.st.group = keys[(keys.index(self.st.group) + 1) % len(keys)] if self.st.group in keys else ""
        self.say("grouped by " + (self.st.group or "nothing"))
        self._view_changed()

    def a_preview(self):
        self.st.preview = not self.st.preview
        self.st.save()

    def a_theme(self):
        names = themes.theme_names()
        cur = f"{self.st.theme} {self.st.mode}"
        nxt = names[(names.index(cur) + 1) % len(names)] if cur in names else names[0]
        self.st.theme, self.st.mode = nxt.rsplit(" ", 1)
        self.c = themes.palette(self.st)
        self._pcache.clear()
        self.say("Theme: " + nxt)
        self.st.save()

    def a_settings(self):
        st = self.st

        def cycle(attr, values, labels=None):
            def go(d):
                i = values.index(getattr(st, attr)) if getattr(st, attr) in values else 0
                setattr(st, attr, values[(i + d) % len(values)])
                self._after_setting()
            return go

        def flip(attr):
            def go(_d):
                setattr(st, attr, not getattr(st, attr))
                self._after_setting()
            return go

        def theme_go(d):
            names = themes.theme_names()
            cur = f"{st.theme} {st.mode}"
            i = names.index(cur) if cur in names else 0
            st.theme, st.mode = names[(i + d) % len(names)].rsplit(" ", 1)
            self._after_setting()
        onoff = lambda a: (lambda: "on" if getattr(st, a) else "off")           # noqa: E731
        rows = [("Theme", lambda: f"{st.theme} {st.mode}", theme_go),
                ("Show hidden files", onoff("hidden"), flip("hidden")),
                ("Folders first", onoff("folders_first"), flip("folders_first")),
                ("Hidden files last", onoff("hidden_last"), flip("hidden_last")),
                ("Sort by", lambda: st.sort, cycle("sort", list(model.SORT_KEYS))),
                ("Ascending", onoff("asc"), flip("asc")),
                ("Group by", lambda: st.group or "none", cycle("group", model.GROUP_KEYS)),
                ("Preview pane", onoff("preview"), flip("preview")),
                ("Pictures in the preview", lambda: "on" if st.images and thumbs.supported() else
                 ("off" if not st.images else "off (terminal can't)"), flip("images")),
                ("Icons (Nerd Font)", onoff("icons"), flip("icons")),
                ("Ask before moving to Trash", onoff("confirm_trash"), flip("confirm_trash"))]
        self.ov = overlays.SettingsOverlay(rows)

    def _after_setting(self):
        self.c = themes.palette(self.st)
        self._pcache.clear()
        self._view_changed()

    def a_reload(self): self.reload_all()

    # tabs and panes
    def a_tab_new(self):
        self.tabs.append(Tab(Pane(self.pane.cwd, self.st, self.wake, self.sync)))
        self.cur_tab = len(self.tabs) - 1

    def a_tab_close(self):
        if len(self.tabs) == 1:
            self.quit = True
            return
        for p in self.tab.panes:
            p.end_search(reload=False)
        del self.tabs[self.cur_tab]
        self.cur_tab = min(self.cur_tab, len(self.tabs) - 1)

    def a_tab_next(self): self.cur_tab = (self.cur_tab + 1) % len(self.tabs)
    def a_tab_prev(self): self.cur_tab = (self.cur_tab - 1) % len(self.tabs)

    def a_split(self):
        t = self.tab
        if t.split:
            t.split = False
            t.active = 0
            del t.panes[1:]
        else:
            t.split = True
            t.panes.append(Pane(t.pane.cwd, self.st, self.wake, self.sync))
            t.active = 1

    def a_switch(self): self.tab.active = 1 - self.tab.active

    # help
    def a_menu(self):
        items = []
        for a in ACTIONS:
            if a.when and not getattr(self, a.when)():
                continue
            hint = a.keys[0] if a.keys else ""
            items.append((f"{a.group}: {a.label}", {"space": "␣", "ctrl+p": "^p", "backspace": "⌫"}.get(hint, hint),
                          (lambda i=a.id: self.run_action(i))))
        self.ov = overlays.MenuOverlay("Commands (type to narrow)", items)

    def a_help(self):
        lines, group = [], None
        for a in ACTIONS:
            if a.group != group:
                group = a.group
                lines.append((group, ""))
            keys = "  ".join(k.replace("space", "␣").replace("backspace", "⌫") for k in a.keys[:3]) or "—"
            lines.append((keys, a.label))
        self.ov = overlays.TextOverlay("Dasma (terminal) — keys", lines, 74)

    def a_quit(self):
        self.quit = True

    # ── prompt ─────────────────────────────────────────────────────────────
    def ask(self, label: str, text: str, cb, kind: str = "text"):
        self.prompt = dict(label=label, text=text, cb=cb, kind=kind)

    def _prompt_key(self, k):
        p = self.prompt
        kind = p["kind"]
        if k in ("esc", "ctrl+c"):
            self.prompt = None
        elif kind == "confirm":
            if k in ("y", "enter"):
                self.prompt = None
                p["cb"]("")
            elif k in ("n", "q"):
                self.prompt = None
        elif k == "enter":
            self.prompt = None
            p["cb"](p["text"])
        elif k == "backspace":
            p["text"] = p["text"][:-1]
        elif k in ("ctrl+u",):
            p["text"] = ""
        elif k == "ctrl+w":
            p["text"] = p["text"].rstrip("/ ").rpartition("/")[0] + "/" if kind == "path" else p["text"].rstrip().rpartition(" ")[0]
        elif k == "tab" and kind == "path":
            p["text"] = complete_path(p["text"])
        elif k == "space":
            p["text"] += " "
        elif isinstance(k, str) and len(k) == 1:
            p["text"] += k
        if self.prompt is p and p["label"] == "Filter":          # the filter narrows the list while you type
            self.pane.filter = p["text"].strip()
            self.pane.rebuild()

    # ── mouse ──────────────────────────────────────────────────────────────
    def _mouse(self, ev):
        _, b, x, y, pressed = ev
        if self.ov is not None or self.prompt is not None:
            return
        g = self.geo
        if b in (64, 65) and pressed:
            for i, (px, pw, py, ph) in enumerate(g["panes"]):
                if px <= x < px + pw and py <= y < py + ph:
                    self.tab.active = i
            self.pane.move(-3 if b == 64 else 3)
            return
        if b != 0 or not pressed:
            return
        if y == 0:                                                   # tab strip
            xx = 1
            for i, t in enumerate(self.tabs):
                label = f" {os.path.basename(t.pane.cwd) or '/'} "
                w = text_width(label) + 2
                if xx <= x < xx + w:
                    self.cur_tab = i
                    return
                xx += w + 1
            return
        if x < g["sw"]:
            items = self._side_items()
            i = y - 2
            if 0 <= i < len(items) and items[i][1]:
                self.pane.goto(items[i][1])
            return
        for i, (px, pw, py, ph) in enumerate(g["panes"]):
            if px <= x < px + pw and py <= y < py + ph:
                self.tab.active = i
                p = self.pane
                v = p.row_to_view(y - py)
                if v is not None:
                    now = time.monotonic()
                    last_t, last_v, last_p = self._last_click
                    p.set_cursor(v)
                    if last_v == v and last_p == i and now - last_t < 0.45:
                        self.a_open()
                    self._last_click = (now, v, i)
                return

    # ── actions that touch the disk ────────────────────────────────────────
    @staticmethod
    def open_external(path: str):
        try:
            subprocess.Popen(["xdg-open", path], start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def task(self, label: str, fn, done: str = ""):
        """Run fn(progress) off the screen's thread; push its undo entry; reload the folders afterwards."""
        prog = fileops.Progress()

        def work():
            try:
                entry = fn(prog)
                if entry is not None:
                    self.undo.push(entry)
                msg, bad = done or label + " — done", False
            except fileops.Cancelled:
                msg, bad = "Cancelled", True
            except Exception as e:                     # noqa: BLE001 — shown in the status line, never kills the UI
                msg, bad = f"{label}: {e}", True
            self.busy, self.prog = "", None
            self.say(msg, bad)
            self.reload_all()
            self.wake()
        self.busy, self.prog = label, prog
        if self.sync:
            work()
        else:
            threading.Thread(target=work, daemon=True, name="dasma-tui-task").start()

    def transfer(self, paths: list[str], folder: str, mode: str):
        def run(prog):
            stats = [fileops.tree_stats(p, prog) for p in paths]
            prog.setup([float(max(b, 1)) for b, _ in stats], sum(b for b, _ in stats))
            pairs = []
            for i, src in enumerate(paths):
                prog.check()
                prog.begin(i, os.path.basename(src), stats[i][1])
                if mode == "cut":
                    dest = fileops.move_into(src, Path(folder), prog)
                else:
                    dest = fileops.copy_into(src, Path(folder), prog)
                pairs.append((src, str(dest)))
            return undo.move_entry(pairs) if mode == "cut" else undo.copy_entry(pairs)
        self.task(("Moving " if mode == "cut" else "Copying ") + str(len(paths)), run,
                  f"{len(paths)} item(s) {'moved' if mode == 'cut' else 'copied'}")

    def trash(self, paths: list[str]):
        def run(prog):
            pairs = []
            for p in paths:
                pairs.append((p, str(fileops.move_to_trash(p) or "") or None))
            return undo.trash_entry(pairs)
        self.pane.marks.clear()
        self.task("Moving to Trash", run, f"{len(paths)} item(s) moved to Trash")

    def delete(self, paths: list[str]):
        def run(prog):
            for p in paths:
                fileops.delete_permanently(p)
        self.pane.marks.clear()
        self.task("Deleting", run, f"{len(paths)} item(s) deleted")

    def _rename(self, e, new: str):
        new = new.strip()
        if not new or new == e.name or "/" in new:
            return
        target = os.path.join(os.path.dirname(e.path), new)
        if os.path.lexists(target):
            self.say(f"“{new}” already exists", bad=True)
            return
        try:
            os.rename(e.path, target)
        except OSError as err:
            self.say(str(err), bad=True)
            return
        self.undo.push(undo.rename_entry(e.path, target))
        self.say("Renamed")
        self.pane.load(self.pane.cwd, focus=new)

    def _bulk(self, paths: list[str], spec: str):
        try:
            names = model.bulk_names([os.path.basename(p) for p in paths], spec)
        except ValueError as err:
            self.say(f"Bulk rename: {err}", bad=True)
            return
        pairs = []
        for p, n in zip(paths, names):
            t = os.path.join(os.path.dirname(p), n)
            if t != p and os.path.lexists(t) and t not in paths:
                self.say(f"“{n}” already exists", bad=True)
                return
            pairs.append((p, t))
        tmp = []
        try:                                                    # two steps, so names may swap
            for i, (p, t) in enumerate(pairs):
                if p != t:
                    mid = f"{p}.dasma-{i}"
                    os.rename(p, mid)
                    tmp.append((mid, t))
            for mid, t in tmp:
                os.rename(mid, t)
        except OSError as err:
            self.say(str(err), bad=True)
            return
        self.undo.push(undo.move_entry(pairs))
        self.pane.marks.clear()
        self.say(f"{len(tmp)} file(s) renamed")
        self.reload_all()

    def _create(self, name: str, folder: bool):
        name = name.strip()
        if not name or "/" in name:
            return
        target = os.path.join(self.pane.cwd, name)
        try:
            if folder:
                os.mkdir(target)
            else:
                Path(target).touch(exist_ok=False)
        except OSError as err:
            self.say(str(err), bad=True)
            return
        self.undo.push(undo.create_entry(target, folder))
        self.pane.load(self.pane.cwd, focus=name)

    def _copy_text(self, text: str):
        for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"]):
            if shutil.which(cmd[0]):
                try:
                    subprocess.run(cmd, input=text.encode(), timeout=2, check=True)
                    self.say("Path copied")
                    return
                except (OSError, subprocess.SubprocessError):
                    pass
        if self.term:                                           # OSC 52: most terminals accept it
            import base64
            self.term.write("\x1b]52;c;" + base64.b64encode(text.encode()).decode() + "\x07")
            self.say("Path copied")
        else:
            self.say("No clipboard tool (install wl-clipboard)", bad=True)

    # ── drawing ────────────────────────────────────────────────────────────
    def _side_items(self) -> list[tuple[str, str]]:
        items: list[tuple[str, str]] = [("PLACES", "")]
        items += model.places()
        dev = model.devices()
        if dev:
            items += [("DEVICES", "")] + dev
        bm = [(os.path.basename(p) or p, p) for p in self.st.bookmarks if os.path.isdir(p)]
        if bm:
            items += [("BOOKMARKS", "")] + bm
        return items

    def draw(self):
        s, c = self.scr, self.c
        w, h = s.w, s.h
        s.clear((c["fg"], c["bg"], False))
        self.want_img = None
        sw = SIDEBAR_W if w >= 70 else 0
        t = self.tab
        body_y, body_h = 2, max(1, h - 3)
        show_prev = bool(self.st.preview) and not t.split and w >= 110
        pw_prev = (w - sw) * 2 // 5 if show_prev else 0
        area_x, area_w = sw, w - sw - pw_prev
        rects = []
        if t.split:
            half = area_w // 2
            rects = [(area_x, half, body_y, body_h), (area_x + half, area_w - half, body_y, body_h)]
        else:
            rects = [(area_x, area_w, body_y, body_h)]
        self.geo = dict(sw=sw, panes=rects, prev=(w - pw_prev, pw_prev) if show_prev else None, body=(body_y, body_h))
        self._draw_tabs(w)
        self._draw_pathbar(w)
        if sw:
            self._draw_sidebar(sw, h)
        for i, (px, pw, py, ph) in enumerate(rects):
            self._draw_pane(t.panes[i], px, py, pw, ph, i == t.active, t.split)
        if show_prev:
            self._draw_preview(w - pw_prev, pw_prev, body_y, body_h)
        self._draw_status(w, h)
        if self.ov is not None:
            self.want_img = None if not isinstance(self.ov, overlays.QuickLook) else self.want_img
            self.ov.draw(self)

    def _draw_tabs(self, w):
        s, c = self.scr, self.c
        s.fill(0, 0, w, 1, (c["fg"], c["surface"], False))
        x = 1
        for i, t in enumerate(self.tabs):
            on = i == self.cur_tab
            name = os.path.basename(t.pane.cwd) or "/"
            label = f" {name}{' ⫼' if t.split else ''} "
            lw = text_width(label) + 2
            if x + lw > w - 2:
                break
            st = (c["on_pill"], c["pill"], True) if on else (c["dim"], c["surface"], False)
            s.put(x, 0, fit(f"({label})", lw) if False else f" {label} ", st)
            x += lw + 1
        s.put(w - 9, 0, "? keys", (c["dim"], c["surface"], False))

    def _draw_pathbar(self, w):
        s, c = self.scr, self.c
        p = self.pane
        s.fill(0, 1, w, 1, (c["fg"], c["surface2"], False))
        if p.search_mode:
            what = "names" if p.search_mode == "name" else "text"
            left = f"🔎 {what}: {p.search_query}   ({len(p.view)} found{'+' if p.search_truncated else ''})"
            s.put(2, 1, fit(left, w - 4), (c["accent"], c["surface2"], True))
            return
        parts = [x for x in overlays.home_rel(p.cwd).split("/") if x] or ["/"]
        flags = f"{p.sort_key} {'↑' if p.asc else '↓'}"
        if p.group:
            flags += f"  ▤ {p.group}"
        if p.show_hidden:
            flags += "  hidden"
        room = w - text_width(flags) - 5
        text = "  ›  ".join(parts)
        if text_width(text) > room:
            text = "…" + text[-(room - 1):] if room > 1 else ""
        s.put(2, 1, text, (c["accent"], c["surface2"], True), room)
        s.put(w - text_width(flags) - 2, 1, flags, (c["dim"], c["surface2"], False))

    def _draw_sidebar(self, sw, h):
        s, c = self.scr, self.c
        s.fill(0, 2, sw, h - 3, (c["fg"], c["surface"], False))
        cwd = self.pane.cwd
        best, blen = -1, -1
        items = self._side_items()
        for i, (name, path) in enumerate(items):
            if path and (cwd == path or cwd.startswith(path.rstrip("/") + "/")) and len(path) > blen:
                best, blen = i, len(path)
        for i, (name, path) in enumerate(items):
            y = 2 + i
            if y >= h - 1:
                break
            if not path:
                s.put(2, y, name, (c["dim"], c["surface"], True))
                continue
            on = i == best
            st = (c["on_pill"], c["pill"], True) if on else (c["fg"], c["surface"], False)
            if on:
                s.fill(1, y, sw - 2, 1, st)
            s.put(2, y, fit(f"{themes.icon_for(name, True, on=self.icons())} {name}", sw - 4), st)

    def _draw_pane(self, p: Pane, x, y, w, h, active, split):
        s, c = self.scr, self.c
        top = y
        if split:
            st = (c["on_pill"], c["pill"], True) if active else (c["dim"], c["surface"], False)
            s.fill(x, y, w, 1, st)
            s.put(x + 1, y, fit(overlays.home_rel(p.cwd), w - 2), st)
            top, h = y + 1, h - 1
        p.rows = max(1, h)
        p.ensure_visible()
        if p.loading and not p.view:
            s.put(x + 2, top + 1, "Searching…" if p.search_mode else "Reading folder…", (c["dim"], c["bg"], False))
            return
        if not p.view:
            msg = "No match" if (p.filter or p.search_mode) else "Empty folder"
            s.put(x + 2, top + 1, msg, (c["dim"], c["bg"], False))
            return
        wide = w >= 56
        cut_set = set(self.clip[1]) if self.clip[0] == "cut" else set()
        for r in range(p.rows):
            d = p.top + r
            if d >= len(p.disp):
                break
            item = p.disp[d]
            yy = top + r
            if isinstance(item, Header):
                s.put(x + 1, yy, "▎", (c["accent"], c["bg"], True))
                label = f"{item.title}  ({item.count})"
                used = s.put(x + 3, yy, fit(label, w - 5), (c["accent"], c["bg"], True))
                for k in range(x + 5 + used, x + w - 1):
                    s.put(k, yy, "─", (c["line"], c["bg"], False))
                continue
            e = item
            on = p.vpos[p.cur] == d
            marked = e.path in p.marks
            fg = (c["sel_fg"] if on else (c["dir"] if e.is_dir else c["fg"]))
            if e.hidden or e.path in cut_set:
                fg = c["dim"]
            bg = (c["sel"] if active else c["surface2"]) if on else c["bg"]
            st = (fg, bg, e.is_dir or on)
            if on:
                s.fill(x, yy, w, 1, (fg, bg, False))
            s.put(x, yy, "▌" if marked else " ", (c["accent"], bg, False))
            tail = ""
            if wide and not p.search_mode:
                size = "" if e.is_dir else human_size(e.size)
                date = datetime.fromtimestamp(e.mtime).strftime("%y-%m-%d") if e.mtime else ""
                tail = f"{size:>9}  {date:<8}"
            elif p.search_mode == "name" and wide:
                tail = f"{'' if e.is_dir else human_size(e.size):>9}"
            name_w = w - 2 - len(tail) - (1 if tail else 0)
            s.put(x + 1, yy, fit(f"{themes.icon_for(e.name, e.is_dir, e.is_link, self.icons())} {e.name}", name_w), st, name_w)
            if tail:
                s.put(x + w - len(tail) - 1, yy, tail, (c["dim"] if not on else fg, bg, False))
        if len(p.disp) > p.rows:                                          # a thin scroll thumb on the right edge
            th = max(1, p.rows * p.rows // len(p.disp))
            ty = int((p.rows - th) * p.top / max(1, len(p.disp) - p.rows))
            for r in range(th):
                s.put(x + w - 1, top + ty + r, "┃", (c["accent"], c["bg"], False))

    def _draw_preview(self, px, pw, y, h):
        s, c = self.scr, self.c
        s.fill(px, y, pw, h, (c["fg"], c["surface"], False))
        e = self.pane.current()
        if e is None:
            return
        bg = c["surface"]
        s.put(px + 2, y, fit(e.name, pw - 4), (c["accent"], bg, True))
        if thumbs.kind_of(e.path) and self.images_ok() and not e.is_dir:
            s.put(px + 2, y + 1, fit(preview.file_facts(e), pw - 4), (c["dim"], bg, False))
            png = self.thumbs.png_for(e.path, 720)
            if png:
                self.want_img = (png, px + 2, y + 3, pw - 4, h - 4)
            else:
                s.put(px + 2, y + 3, "preparing picture…", (c["dim"], bg, False))
            return
        key = (e.path, e.mtime, pw, h, self.st.theme, self.st.mode)
        rows = self._pcache.get(key)
        if rows is None:
            rows = preview.preview_lines(e, pw - 4, h - 3, c, self.icons())
            if len(self._pcache) > 48:
                self._pcache.clear()
            self._pcache[key] = rows
        for i, pieces in enumerate(rows[: h - 2]):
            xx = px + 2
            for text, col in pieces:
                xx += s.put(xx, y + 2 + i, text, (col, bg, False), px + pw - 1 - xx)
                if xx >= px + pw - 1:
                    break

    def _draw_status(self, w, h):
        s, c = self.scr, self.c
        y = h - 1
        if self.prompt is not None:
            p = self.prompt
            st = (c["on_accent"], c["accent"], True)
            s.fill(0, y, w, 1, st)
            text = f" {p['label']} " if p["kind"] == "confirm" else f" {p['label']}: {p['text']}▏"
            s.put(0, y, fit(text, w), st)
            return
        s.fill(0, y, w, 1, (c["fg"], c["surface"], False))
        if self.busy:
            frac = self.prog.fraction if self.prog else -1
            bar = ""
            if frac >= 0:
                n = int(frac * 12)
                bar = "█" * n + "░" * (12 - n) + f" {int(frac * 100)}%"
            cur = f"  {self.prog.current}" if self.prog and self.prog.current else ""
            s.put(1, y, fit(f"⟳ {self.busy}  {bar}{cur}   (esc cancels)", w - 2), (c["accent"], c["surface"], True))
            return
        if self.msg and time.monotonic() < self.msg_until:
            s.put(1, y, fit(self.msg, w - 2), (c["warn"] if self.msg_bad else c["ok"], c["surface"], True))
            return
        p = self.pane
        n = len(p.view)
        left = f"{p.cur + 1 if n else 0}/{n}"
        if p.marks:
            left += f"  ●{len(p.marks)} marked"
        if self.clip[1]:
            left += f"  {self.clip[0]}: {len(self.clip[1])}"
        if p.filter:
            left += f"  filter: {p.filter}"
        if p.loading:
            left += "  ⟳ " + ("searching…" if p.search_mode else "reading…")
        if self.undo.undos:
            left += f"  u: undo {self.undo.undo_label()}"
        s.put(1, y, fit(left, w - 12), (c["fg"], c["surface"], False))
        s.put(w - 10, y, ": menu", (c["dim"], c["surface"], False))

    # ── main loop ──────────────────────────────────────────────────────────
    def _flush_image(self):
        want = self.want_img if (self.ov is None or isinstance(self.ov, overlays.QuickLook)) else None
        if want == self._img_shown:
            return
        out = thumbs.delete_cmd() if self._img_shown else ""
        if want:
            out += thumbs.place_cmd(*want)
        self._img_shown = want
        if out and self.term:
            self.term.write(out)

    def run(self):
        with Term() as t:
            self.term = t
            self.scr.resize(*t.size())
            self.poll()
            while not self.quit:
                self.draw()
                t.write(self.scr.flush())
                self._flush_image()
                busy = (any(p.loading for p in self.tab.panes) or bool(self.busy)
                        or (self.msg and time.monotonic() < self.msg_until))
                keys, woken = t.wait(0.2 if busy else None)
                if woken:
                    size = t.size()
                    if size != (self.scr.w, self.scr.h):
                        self.scr.resize(*size)
                        self._img_shown = None
                keys_seen = bool(keys)
                for k in keys:
                    self.key(k)
                if self._suspend:
                    cmd, self._suspend = self._suspend, None
                    if self._img_shown:
                        t.write(thumbs.delete_cmd())
                        self._img_shown = None
                    t.__exit__(None, None, None)
                    try:
                        subprocess.run(cmd, cwd=self.pane.cwd)
                    except OSError as e:
                        self.say(str(e), bad=True)
                    t.__enter__()
                    self.scr.resize(*t.size())
                    self.reload_all()
                self.poll()
                del keys_seen
        self.st.save()


def home_hint(p: str) -> str:
    return overlays.home_rel(p)


def _perm_text(mode: int) -> str:
    return "".join(("r" if mode & b else "-") + ("w" if mode & (b >> 1) else "-") + ("x" if mode & (b >> 2) else "-")
                   for b in (0o400, 0o040, 0o004))


def complete_path(text: str) -> str:
    """Tab completion of a folder path: finish the name when one folder matches, else the common start."""
    text = os.path.expanduser(text)
    base, _, part = text.rpartition("/")
    folder = base or "/"
    try:
        names = sorted(n for n in os.listdir(folder) if n.startswith(part) and os.path.isdir(os.path.join(folder, n)))
    except OSError:
        return text
    if not names:
        return text
    common = os.path.commonprefix(names)
    done = (base + "/" if base else "/") + common
    return done + "/" if len(names) == 1 else done


def main(argv: list[str] | None = None):
    argv = list(sys.argv[1:] if argv is None else argv)
    argv = [a for a in argv if a != "--tui"]
    start = argv[0] if argv else None
    if start and os.path.isfile(start):
        start = os.path.dirname(os.path.abspath(start))
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.exit("dasma --tui needs a terminal")
    App(start).run()


if __name__ == "__main__":
    main()
