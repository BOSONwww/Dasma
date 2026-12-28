"""Terminal plumbing: raw mode, key decoding, and a cell screen that only writes what changed.

Contains: parse_keys(bytes) (escape sequences -> "up", "ctrl+a", ("mouse", …)), cell_width(), fit(), Style helpers,
Screen (a grid of cells; put() text with a style, flush() writes only the rows that changed), Term (raw mode,
alternate screen, mouse, resize).  Colours are 24-bit.
Send this file for: key handling, drawing glitches, wide characters, resize problems.
"""
from __future__ import annotations

import os
import select
import signal
import sys
import unicodedata

CSI = "\x1b["
Style = tuple  # (fg "#rrggbb" | None, bg "#rrggbb" | None, bold bool)
PLAIN: Style = (None, None, False)

_KEYS = {
    "A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end", "Z": "shift+tab",
}
_TILDE = {"1": "home", "2": "insert", "3": "delete", "4": "end", "5": "pageup", "6": "pagedown",
          "7": "home", "8": "end"}


def parse_keys(data: bytes) -> list:
    """Bytes read from the terminal -> a list of keys.  Plain characters are themselves ("a", "A", "é");
    others are names ("enter", "up", "ctrl+r", "esc"); a mouse event is ("mouse", button, col, row, pressed)."""
    s = data.decode("utf-8", "replace")
    out: list = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\x1b":
            if i + 1 < len(s) and s[i + 1] in "[O":
                j = i + 2
                if s[i + 1] == "[" and j < len(s) and s[j] == "<":           # SGR mouse: ESC [ < b ; x ; y M/m
                    k = j + 1
                    while k < len(s) and s[k] not in "Mm":
                        k += 1
                    try:
                        b, x, y = (int(v) for v in s[j + 1:k].split(";"))
                        out.append(("mouse", b, x - 1, y - 1, s[k] == "M"))
                    except ValueError:
                        pass
                    i = k + 1
                    continue
                while j < len(s) and (s[j].isdigit() or s[j] == ";"):
                    j += 1
                if j < len(s):
                    params, final = s[i + 2:j], s[j]
                    mod = ""
                    if ";" in params:
                        params, m = params.split(";", 1)
                        mod = {"2": "shift+", "3": "alt+", "5": "ctrl+"}.get(m, "")
                    if final == "~":
                        out.append(mod + _TILDE.get(params, "?"))
                    else:
                        out.append(mod + _KEYS.get(final, "?"))
                    i = j + 1
                    continue
                i = len(s)
                continue
            if i + 1 < len(s):                                              # ESC x = Alt + x
                out.append("alt+" + s[i + 1])
                i += 2
                continue
            out.append("esc")
            i += 1
            continue
        i += 1
        if c in "\r\n":
            out.append("enter")
        elif c == "\t":
            out.append("tab")
        elif c in "\x7f\x08":
            out.append("backspace")
        elif c == " ":
            out.append("space")
        elif ord(c) < 32:
            out.append("ctrl+" + chr(ord(c) + 96))
        else:
            out.append(c)
    return out


def cell_width(ch: str) -> int:
    if not ch or unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def text_width(s: str) -> int:
    return sum(cell_width(c) for c in s)


def fit(s: str, width: int, ellipsis: str = "…") -> str:
    """`s` cut to at most `width` cells (with an ellipsis when it had to be shortened)."""
    if width <= 0:
        return ""
    if text_width(s) <= width:
        return s
    out, w = [], 0
    for ch in s:
        cw = cell_width(ch)
        if w + cw > width - 1:
            break
        out.append(ch)
        w += cw
    return "".join(out) + ellipsis


def _rgb(h: str) -> str:
    return f"{int(h[1:3], 16)};{int(h[3:5], 16)};{int(h[5:7], 16)}"


def sgr(style: Style) -> str:
    fg, bg, bold = style
    parts = ["0"]
    if bold:
        parts.append("1")
    if fg:
        parts.append("38;2;" + _rgb(fg))
    if bg:
        parts.append("48;2;" + _rgb(bg))
    return f"{CSI}{';'.join(parts)}m"


class Screen:
    """A w×h grid of cells.  Draw with put(); flush() returns/writes the escape codes for the rows that changed."""

    def __init__(self, w: int, h: int):
        self.resize(w, h)

    def resize(self, w: int, h: int):
        self.w, self.h = max(1, w), max(1, h)
        self.chars = [[" "] * self.w for _ in range(self.h)]
        self.styles = [[PLAIN] * self.w for _ in range(self.h)]
        self._shown: list = [None] * self.h                 # what the terminal shows now, row by row

    def clear(self, style: Style = PLAIN):
        for y in range(self.h):
            self.chars[y] = [" "] * self.w
            self.styles[y] = [style] * self.w

    def fill(self, x: int, y: int, w: int, h: int, style: Style):
        for yy in range(max(0, y), min(self.h, y + h)):
            for xx in range(max(0, x), min(self.w, x + w)):
                self.chars[yy][xx] = " "
                self.styles[yy][xx] = style

    def put(self, x: int, y: int, text: str, style: Style, width: int | None = None) -> int:
        """Write `text` at (x, y), cut to `width` cells; returns the cells used."""
        if not 0 <= y < self.h:
            return 0
        limit = min(self.w, x + width) if width is not None else self.w
        row, srow = self.chars[y], self.styles[y]
        used = 0
        for ch in text:
            cw = cell_width(ch)
            if cw == 0:
                if x + used > 0 and x + used - 1 < limit:
                    row[x + used - 1] += ch                  # combining mark joins the previous cell
                continue
            if x + used + cw > limit:
                break
            if x + used >= 0:
                row[x + used] = ch
                srow[x + used] = style
                if cw == 2:
                    row[x + used + 1] = ""
                    srow[x + used + 1] = style
            used += cw
        return used

    def _row_codes(self, y: int) -> str:
        out, cur = [f"{CSI}{y + 1};1H"], None
        for ch, st in zip(self.chars[y], self.styles[y]):
            if st != cur:
                out.append(sgr(st))
                cur = st
            out.append(ch)
        out.append(CSI + "0m")
        return "".join(out)

    def flush(self) -> str:
        parts = []
        for y in range(self.h):
            key = (tuple(self.chars[y]), tuple(self.styles[y]))
            if key != self._shown[y]:
                self._shown[y] = key
                parts.append(self._row_codes(y))
        return "".join(parts)

    def lines(self) -> list[str]:
        """The plain text of every row (for tests)."""
        return ["".join(r) for r in self.chars]


class Term:
    """Raw mode + alternate screen + mouse reporting for the lifetime of a `with` block."""

    def __init__(self):
        self.fd = sys.stdin.fileno()
        self._old = None
        self.wake_r, self.wake_w = os.pipe()                 # other threads / SIGWINCH write here to wake the loop
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)

    def __enter__(self):
        import termios
        import tty
        self._old = termios.tcgetattr(self.fd)
        tty.setraw(self.fd)
        self.write(f"{CSI}?1049h{CSI}?25l{CSI}?1000h{CSI}?1006h{CSI}2J")
        signal.signal(signal.SIGWINCH, lambda *_: self.wake())
        return self

    def __exit__(self, *exc):
        import termios
        self.write(f"{CSI}?1006l{CSI}?1000l{CSI}?25h{CSI}?1049l{CSI}0m")
        if self._old is not None:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self._old)
        signal.signal(signal.SIGWINCH, signal.SIG_DFL)

    @staticmethod
    def write(s: str):
        os.write(sys.stdout.fileno(), s.encode("utf-8", "replace"))

    def wake(self):
        try:
            os.write(self.wake_w, b"x")
        except OSError:
            pass

    def size(self) -> tuple[int, int]:
        try:
            c, r = os.get_terminal_size(sys.stdout.fileno())
            return (c, r) if c > 0 and r > 0 else (80, 24)
        except OSError:
            return 80, 24

    def wait(self, timeout: float | None = None) -> tuple[list, bool]:
        """Wait for input or a wake-up.  Returns (keys, woken)."""
        r, _, _ = select.select([self.fd, self.wake_r], [], [], timeout)
        keys, woken = [], False
        if self.wake_r in r:
            try:
                os.read(self.wake_r, 4096)
            except OSError:
                pass
            woken = True
        if self.fd in r:
            data = os.read(self.fd, 65536)
            if not data:
                return ["eof"], woken
            keys = parse_keys(data)
        return keys, woken
