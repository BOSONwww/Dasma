"""External subtitle sidecars: discovery + parsing (.srt/.vtt/.ass/.ssa).

Contains: find_sidecars() (same-stem subtitle files next to a video,
including language-suffixed ones like movie.en.srt), parse_subtitles()
(cue list for SRT/WebVTT/ASS with tags and ASS override blocks stripped —
basic styling only, no positioning/animation), SubtitleTrack (bisect
lookup of the cue at a position).  Embedded tracks are Qt's job
(QMediaPlayer subtitleTracks + QVideoFrame.subtitleText); this module is
only for files next to the video.  Parsing is pure text work, bounded
(file size cap, cue cap), and never raises on garbage input.
Send this file for: external subtitles not found / parsed wrong.
"""
from __future__ import annotations

import bisect
import os
import re
from pathlib import Path

SUB_EXT = (".srt", ".vtt", ".ass", ".ssa")
_MAX_BYTES = 8 * 1024 * 1024          # a subtitle file bigger than this is not subtitles
_MAX_CUES = 20000

_TAG = re.compile(r"<[^>]+>")                       # <i>, <font …>, WebVTT <c.x>, timestamps
_ASS_OVERRIDE = re.compile(r"\{[^}]*\}")            # {\an8\pos(…)} etc.
_WS = re.compile(r"[ \t]+")


def _clean(text: str) -> str:
    text = _ASS_OVERRIDE.sub("", text)
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    text = _TAG.sub("", text)
    lines = [_WS.sub(" ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def _ts_srt(s: str) -> int | None:
    """'01:02:03,456' / '02:03.456' → ms."""
    s = s.strip().replace(",", ".")
    parts = s.split(":")
    try:
        sec = float(parts[-1])
        mins = int(parts[-2]) if len(parts) >= 2 else 0
        hrs = int(parts[-3]) if len(parts) >= 3 else 0
    except (ValueError, IndexError):
        return None
    return int(((hrs * 60 + mins) * 60 + sec) * 1000)


def _ts_ass(s: str) -> int | None:
    """'0:01:02.34' (centiseconds) → ms."""
    return _ts_srt(s)


def parse_subtitles(path: str) -> list[tuple[int, int, str]]:
    """[(start_ms, end_ms, text)] sorted by start; [] on any failure."""
    try:
        if os.path.getsize(path) > _MAX_BYTES:
            return []
        raw = Path(path).read_bytes()
    except OSError:
        return []
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return []
    ext = Path(path).suffix.lower()
    if ext in (".ass", ".ssa"):
        cues = _parse_ass(text)
    else:
        cues = _parse_srt_vtt(text)
    cues = [(a, b, t) for a, b, t in cues if t and b > a]
    cues.sort(key=lambda c: c[0])
    return cues[:_MAX_CUES]


def _parse_srt_vtt(text: str) -> list[tuple[int, int, str]]:
    cues = []
    # blocks separated by blank lines; a block may start with an index
    # (SRT), a cue id / NOTE / STYLE (VTT) — only the timing line matters
    for block in re.split(r"\r?\n\s*\r?\n", text):
        lines = [ln.rstrip("\r") for ln in block.splitlines() if ln.strip()]
        for i, ln in enumerate(lines):
            if "-->" not in ln:
                continue
            a, _, rest = ln.partition("-->")
            b = rest.strip().split()[0] if rest.strip() else ""
            start, end = _ts_srt(a), _ts_srt(b)
            if start is None or end is None:
                break
            body = _clean("\n".join(lines[i + 1:]))
            if body:
                cues.append((start, end, body))
            break
    return cues


def _parse_ass(text: str) -> list[tuple[int, int, str]]:
    cues = []
    fields = None
    in_events = False
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("["):
            in_events = s.lower() == "[events]"
            continue
        if not in_events:
            continue
        if s.lower().startswith("format:"):
            fields = [f.strip().lower() for f in s[7:].split(",")]
            continue
        if not s.lower().startswith("dialogue:"):
            continue
        parts = s[9:].split(",", (len(fields) - 1) if fields else 9)
        if fields and len(parts) == len(fields):
            row = dict(zip(fields, parts))
            start, end, body = _ts_ass(row.get("start", "")), _ts_ass(row.get("end", "")), row.get("text", "")
        elif len(parts) >= 10:                       # standard ASS order
            start, end, body = _ts_ass(parts[1]), _ts_ass(parts[2]), parts[9]
        else:
            continue
        if start is None or end is None:
            continue
        body = _clean(body)
        if body:
            cues.append((start, end, body))
    return cues


class SubtitleTrack:
    """Parsed external track with O(log n) cue lookup."""

    def __init__(self, path: str):
        self.path = path
        self.cues = parse_subtitles(path)
        self._starts = [c[0] for c in self.cues]

    def __bool__(self) -> bool:
        return bool(self.cues)

    def text_at(self, ms: int) -> str:
        i = bisect.bisect_right(self._starts, ms) - 1
        if i < 0:
            return ""
        # overlapping cues: the latest-started one that is still on wins
        for j in range(i, max(-1, i - 4), -1):
            a, b, t = self.cues[j]
            if a <= ms < b:
                return t
        return ""


def find_sidecars(video_path: str) -> list[str]:
    """Subtitle files belonging to `video_path`: exact stem first, then
    stem.<lang>.ext variants, sorted.  Directory listing only — the
    folder may be huge, so match by prefix on names, never stat all."""
    p = Path(video_path)
    stem, folder = p.stem, p.parent
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    exact, tagged = [], []
    low_stem = stem.lower()
    for n in names:
        ln = n.lower()
        if not ln.endswith(SUB_EXT):
            continue
        base = n[: -len(Path(n).suffix)]
        if base.lower() == low_stem:
            exact.append(n)
        elif base.lower().startswith(low_stem + "."):
            tagged.append(n)
    prio = {".srt": 0, ".vtt": 1, ".ass": 2, ".ssa": 3}
    key = lambda n: (prio.get(Path(n).suffix.lower(), 9), n.lower())  # noqa: E731
    return [str(folder / n) for n in sorted(exact, key=key) + sorted(tagged, key=key)]


def sidecar_label(path: str, video_path: str) -> str:
    """'movie.en.srt' → 'en · srt'; 'movie.srt' → 'srt'."""
    stem = Path(video_path).stem
    base = Path(path).stem
    tag = base[len(stem):].lstrip(".") if base.lower().startswith(stem.lower()) else base
    ext = Path(path).suffix.lstrip(".").lower()
    return f"{tag} · {ext}" if tag else ext
