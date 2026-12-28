"""Pictures in the terminal (the kitty graphics protocol: kitty, WezTerm, Ghostty, Konsole …).

Contains: supported(), Thumbs (makes small PNGs in the background and remembers them), place_cmd(), delete_cmd().
A picture is not text: it is sent as a short escape code that names a file; the terminal draws it.  Nothing is drawn
when the terminal can't (DASMA_TUI_IMAGES=0 turns it off, =1 forces it on).
Send this file for: pictures / thumbnails in the terminal UI.
"""
from __future__ import annotations

import base64
import hashlib
import os
import shutil
import subprocess
import threading

IMAGES = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "tiff", "avif", "ico", "svg"}
VIDEOS = {"mp4", "mkv", "webm", "avi", "mov", "m4v", "flv"}


def supported() -> bool:
    v = os.environ.get("DASMA_TUI_IMAGES")
    if v == "0":
        return False
    if v == "1":
        return True
    term = os.environ.get("TERM", "")
    return bool(os.environ.get("KITTY_WINDOW_ID") or "kitty" in term or os.environ.get("GHOSTTY_RESOURCES_DIR")
                or os.environ.get("TERM_PROGRAM") in ("WezTerm", "ghostty") or os.environ.get("KONSOLE_VERSION"))


def kind_of(path: str) -> str:
    ext = path.rpartition(".")[2].lower()
    if ext in IMAGES:
        return "image"
    if ext in VIDEOS:
        return "video"
    return "pdf" if ext == "pdf" else ""


def cache_dir() -> str:
    return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "dasma", "tui-thumbs")


def _run(cmd: list[str]) -> bool:
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=25).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def make_png(path: str, out: str, px: int) -> bool:
    kind = kind_of(path)
    if kind == "image":
        if shutil.which("ffmpeg") and _run(["ffmpeg", "-v", "error", "-y", "-i", path, "-frames:v", "1",
                                            "-vf", f"scale='min({px},iw)':-2", out]):
            return True
        for tool in ("magick", "convert"):
            if shutil.which(tool) and _run([tool, path + "[0]", "-thumbnail", f"{px}x{px}", out]):
                return True
    elif kind == "video":
        if shutil.which("ffmpegthumbnailer") and _run(["ffmpegthumbnailer", "-i", path, "-o", out, "-s", str(px)]):
            return True
        if shutil.which("ffmpeg") and _run(["ffmpeg", "-v", "error", "-y", "-ss", "3", "-i", path, "-frames:v", "1",
                                            "-vf", f"scale='min({px},iw)':-2", out]):
            return True
    elif kind == "pdf" and shutil.which("pdftoppm"):
        base = out[:-4]
        return _run(["pdftoppm", "-png", "-singlefile", "-f", "1", "-l", "1", "-scale-to", str(px), path, base])
    return False


class Thumbs:
    """png_for(path) returns a PNG now or None while one is being made (then `wake()` is called)."""

    def __init__(self, wake=lambda: None):
        self.wake = wake
        self._done: dict[str, str | None] = {}
        self._busy: set[str] = set()
        self._lock = threading.Lock()

    def png_for(self, path: str, px: int = 640) -> str | None:
        key = f"{path}|{px}"
        with self._lock:
            if key in self._done:
                return self._done[key]
            if key in self._busy:
                return None
            self._busy.add(key)
        threading.Thread(target=self._work, args=(path, px, key), daemon=True, name="dasma-tui-thumb").start()
        return None

    def _work(self, path: str, px: int, key: str):
        result = None
        try:
            st = os.stat(path)
            if path.lower().endswith(".png") and st.st_size < 3 * 1024 * 1024:
                result = path                                     # a small PNG needs no conversion
            else:
                os.makedirs(cache_dir(), exist_ok=True)
                name = hashlib.sha1(f"{path}|{st.st_mtime_ns}|{px}".encode()).hexdigest() + ".png"
                out = os.path.join(cache_dir(), name)
                if os.path.exists(out) or make_png(path, out, px):
                    result = out
        except OSError:
            result = None
        with self._lock:
            self._done[key] = result
            self._busy.discard(key)
            if len(self._done) > 300:
                self._done.clear()
        self.wake()


def place_cmd(png: str, col: int, row: int, cols: int, rows: int) -> str:
    """Draw `png` in the cell rectangle starting at (col, row) (0-based), `cols` × `rows` cells."""
    data = base64.standard_b64encode(os.fsencode(png)).decode()
    return f"\x1b[{row + 1};{col + 1}H\x1b_Ga=T,f=100,t=f,c={cols},r={rows},C=1,q=2;{data}\x1b\\"


def delete_cmd() -> str:
    return "\x1b_Ga=d,d=A,q=2\x1b\\"
