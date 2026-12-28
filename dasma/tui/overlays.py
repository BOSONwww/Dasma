"""Pop-up panels of the terminal UI: command menu / go-to menu, settings, properties, Quick Look, help.

Contains: Overlay (base), MenuOverlay, SettingsOverlay, TextOverlay (properties / help), QuickLook.
Each overlay handles its own keys (key() returns True when it should close) and draws itself on the Screen; the App
only decides which one is open.
Send this file for: the look or the keys of a pop-up (menus, settings, Quick Look).
"""
from __future__ import annotations

import os

from dasma.tui import preview, thumbs
from dasma.tui.term import fit, text_width


class Overlay:
    def key(self, app, k) -> bool:        # True = close me
        return k in ("esc", "q")

    def draw(self, app):
        pass


def box(app, w: int, h: int, title: str) -> tuple[int, int, int, int]:
    """Draw an empty rounded-looking panel in the middle of the screen; returns its (x, y, w, h)."""
    s, c = app.scr, app.c
    w, h = max(10, min(w, s.w - 2)), max(4, min(h, s.h - 2))
    x, y = (s.w - w) // 2, (s.h - h) // 2
    s.fill(x, y, w, h, (c["fg"], c["surface2"], False))
    s.put(x + 2, y + 1, fit(title, w - 4), (c["accent"], c["surface2"], True))
    return x, y, w, h


class MenuOverlay(Overlay):
    """A list you can narrow by typing: the command menu, go-to places, Open with."""

    def __init__(self, title: str, items: list[tuple[str, str, object]], filterable: bool = True):
        self.title, self.items, self.filterable = title, items, filterable
        self.text, self.cur, self.top = "", 0, 0

    def shown(self) -> list:
        t = self.text.lower()
        return [i for i in self.items if not t or t in i[0].lower()]

    def key(self, app, k) -> bool:
        items = self.shown()
        n = len(items)
        if k in ("esc", "ctrl+c"):
            return True
        if k in ("down", "ctrl+n", "tab") or (k == "j" and not self.filterable):
            self.cur = (self.cur + 1) % n if n else 0
        elif k in ("up", "ctrl+p", "shift+tab") or (k == "k" and not self.filterable):
            self.cur = (self.cur - 1) % n if n else 0
        elif k in ("pagedown",):
            self.cur = min(n - 1, self.cur + 8)
        elif k in ("pageup",):
            self.cur = max(0, self.cur - 8)
        elif k == "enter":
            if items:
                fn = items[self.cur][2]
                app.ov = None
                fn()
            return app.ov is None
        elif k == "backspace" and self.filterable:
            self.text = self.text[:-1]
            self.cur = 0
        elif self.filterable and isinstance(k, str) and len(k) == 1:
            self.text += k
            self.cur = 0
        elif self.filterable and k == "space":
            self.text += " "
            self.cur = 0
        elif not self.filterable and k == "q":
            return True
        return False

    def draw(self, app):
        s, c = app.scr, app.c
        items = self.shown()
        rows = min(len(items), max(3, s.h - 8), 16)
        x, y, w, h = box(app, 60, rows + 5, self.title)
        bg = c["surface2"]
        if self.filterable:
            s.put(x + 2, y + 2, fit("› " + self.text + "▏", w - 4), (c["fg"], bg, False))
        if self.cur < self.top:
            self.top = self.cur
        elif self.cur >= self.top + rows:
            self.top = self.cur - rows + 1
        for i in range(rows):
            j = self.top + i
            if j >= len(items):
                break
            label, hint, _ = items[j]
            on = j == self.cur
            st = (c["sel_fg"], c["sel"], on) if on else (c["fg"], bg, False)
            yy = y + 4 + i
            s.fill(x + 1, yy, w - 2, 1, st)
            s.put(x + 2, yy, fit(label, w - 6 - text_width(hint)), st)
            if hint:
                s.put(x + w - 2 - text_width(hint), yy, hint, (c["accent"] if not on else c["sel_fg"], st[1], False))
        if not items:
            s.put(x + 2, y + 4, "no match", (c["dim"], bg, False))


class SettingsOverlay(Overlay):
    def __init__(self, rows: list[tuple[str, object, object]]):
        """rows = (label, value_text(), change(delta))."""
        self.rows, self.cur = rows, 0

    def key(self, app, k) -> bool:
        n = len(self.rows)
        if k in ("esc", "q", ","):
            return True
        if k in ("j", "down"):
            self.cur = (self.cur + 1) % n
        elif k in ("k", "up"):
            self.cur = (self.cur - 1) % n
        elif k in ("l", "right", "enter", "space"):
            self.rows[self.cur][2](1)
        elif k in ("h", "left"):
            self.rows[self.cur][2](-1)
        return False

    def draw(self, app):
        s, c = app.scr, app.c
        x, y, w, h = box(app, 58, len(self.rows) + 5, "Settings   (↑↓ choose · ←→ change)")
        bg = c["surface2"]
        for i, (label, val, _) in enumerate(self.rows):
            on = i == self.cur
            st = (c["sel_fg"], c["sel"], True) if on else (c["fg"], bg, False)
            yy = y + 3 + i
            s.fill(x + 1, yy, w - 2, 1, st)
            s.put(x + 3, yy, label, st)
            v = val()
            s.put(x + w - 3 - text_width(v), yy, v, (c["accent"] if not on else c["sel_fg"], st[1], True))


class TextOverlay(Overlay):
    """Scrollable text lines [(left, right)] — properties and help."""

    def __init__(self, title: str, lines: list[tuple[str, str]], width: int = 64):
        self.title, self.lines, self.width, self.top = title, lines, width, 0

    def key(self, app, k) -> bool:
        if k in ("esc", "q", "i", "?", "enter"):
            return True
        if k in ("j", "down"):
            self.top += 1
        elif k in ("k", "up"):
            self.top -= 1
        elif k in ("pagedown", "ctrl+d"):
            self.top += 10
        elif k in ("pageup", "ctrl+u"):
            self.top -= 10
        elif k == "x" and hasattr(self, "on_x"):
            self.on_x()
        return False

    def draw(self, app):
        s, c = app.scr, app.c
        rows = min(len(self.lines), max(3, s.h - 6))
        x, y, w, h = box(app, self.width, rows + 4, self.title)
        self.top = max(0, min(self.top, max(0, len(self.lines) - rows)))
        bg = c["surface2"]
        for i in range(rows):
            if self.top + i >= len(self.lines):
                break
            left, right = self.lines[self.top + i]
            if not right:
                s.put(x + 2, y + 3 + i, fit(left, w - 4), (c["accent"], bg, True))
                continue
            s.put(x + 2, y + 3 + i, fit(left, 16), (c["dim"], bg, False))
            s.put(x + 19, y + 3 + i, fit(right, w - 21), (c["fg"], bg, False))


class QuickLook(Overlay):
    """Space: a big look at the file under the cursor; ← → move to the next / previous file."""

    def __init__(self, entries, index: int):
        self.entries, self.i, self.top = entries, index, 0
        self._cache: tuple = ()

    def key(self, app, k) -> bool:
        if k in ("esc", "q", "space"):
            return True
        if k in ("j", "down"):
            self.top += 1
        elif k in ("k", "up"):
            self.top = max(0, self.top - 1)
        elif k in ("pagedown", "ctrl+d"):
            self.top += max(1, app.scr.h - 6)
        elif k in ("pageup", "ctrl+u"):
            self.top = max(0, self.top - max(1, app.scr.h - 6))
        elif k in ("g", "home"):
            self.top = 0
        elif k in ("G", "end"):
            self.top = 10 ** 9
        elif k in ("l", "right", "n") and self.i + 1 < len(self.entries):
            self.i += 1
            self.top = 0
        elif k in ("h", "left", "p") and self.i > 0:
            self.i -= 1
            self.top = 0
        elif k == "enter":
            app.open_external(self.entries[self.i].path)
        elif k == "e":
            app.edit(self.entries[self.i])
            return True
        return False

    def draw(self, app):
        s, c = app.scr, app.c
        e = self.entries[self.i]
        x, y, w, h = 1, 1, s.w - 2, s.h - 2
        bg = c["bg"]
        s.fill(x, y, w, h, (c["fg"], bg, False))
        s.fill(x, y, w, 1, (c["on_pill"], c["pill"], True))
        s.put(x + 1, y, fit(f" {e.name}", w - 20), (c["on_pill"], c["pill"], True))
        pos = f"{self.i + 1}/{len(self.entries)}  ←→ file · esc close "
        s.put(x + w - text_width(pos) - 1, y, pos, (c["on_pill"], c["pill"], False))
        bx, by, bw, bh = x + 2, y + 2, w - 4, h - 3
        if thumbs.kind_of(e.path) and app.images_ok():
            png = app.thumbs.png_for(e.path, 1400)
            s.put(bx, by, fit(preview.file_facts(e), bw), (c["dim"], bg, False))
            if png:
                app.want_img = (png, bx, by + 2, bw, bh - 2)
            else:
                s.put(bx, by + 2, "preparing picture…", (c["dim"], bg, False))
            return
        if e.is_dir:
            lines = preview.preview_lines(e, bw, 200, c, bool(app.st.icons))
        else:
            text, err = preview.read_text(e.path, 262144)
            if text is None:
                lines = preview.preview_lines(e, bw, 200, c, bool(app.st.icons))
            else:
                lines = [[(preview.file_facts(e), c["dim"])], []]
                from dasma.tui import highlight
                lang = highlight.language_for(e.path)
                role = {"fg": c["fg"], "comment": c["dim"], "string": c["tert"], "number": c["tert"],
                        "keyword": c["accent"]}
                for ln in text.splitlines()[:5000]:
                    ln = "".join(ch for ch in ln if ch >= " ")
                    lines.append([(t, role[r]) for t, r in highlight.colour_line(ln, lang)])
        self.top = max(0, min(self.top, max(0, len(lines) - bh)))
        for r in range(bh):
            if self.top + r >= len(lines):
                break
            xx = bx
            for text, col in lines[self.top + r]:
                xx += s.put(xx, by + r, text, (col, bg, False), bx + bw - xx)
                if xx >= bx + bw:
                    break
        if len(lines) > bh:
            th = max(1, bh * bh // len(lines))
            ty = int((bh - th) * self.top / max(1, len(lines) - bh))
            for r in range(th):
                s.put(x + w - 2, by + ty + r, "┃", (c["accent"], bg, False))


def home_rel(p: str) -> str:
    h = os.path.expanduser("~")
    return "~" + p[len(h):] if p == h or p.startswith(h + "/") else p
