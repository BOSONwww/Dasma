"""Optional profiler: `DASMA_PROFILE=1 dasma` writes what was slow to ~/.cache/dasma/profile.log.

Contains: enabled, log(msg), timed(name) (context manager), Watchdog helpers (slow_event), open_started(path) /
open_finished(path) (how long a folder took to show), paint_stats.  Everything is a no-op unless the variable is set,
so it costs nothing in normal use.
Send this file for: finding out what makes the app feel slow (send profile.log).
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path

enabled = bool(os.environ.get("DASMA_PROFILE"))
SLOW_MS = float(os.environ.get("DASMA_PROFILE_MS", "24"))      # an event slower than this is a dropped frame
_log = Path.home() / ".cache" / "dasma" / "profile.log"
_opens: dict[str, float] = {}
paint_stats: dict[str, list] = {}                                # name -> [calls, total seconds, worst seconds]
_last_flush = 0.0


def log(msg: str) -> None:
    if not enabled:
        return
    try:
        _log.parent.mkdir(parents=True, exist_ok=True)
        with open(_log, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except OSError:
        pass


@contextmanager
def timed(name: str):
    if not enabled:
        yield
        return
    t = time.perf_counter()
    try:
        yield
    finally:
        add_stat(name, time.perf_counter() - t)


def add_stat(name: str, dt: float) -> None:
    """Collect call counts; every ~3 s the totals are written (so paint cost per item is visible)."""
    global _last_flush
    s = paint_stats.setdefault(name, [0, 0.0, 0.0])
    s[0] += 1
    s[1] += dt
    s[2] = max(s[2], dt)
    now = time.monotonic()
    if now - _last_flush > 3.0:
        _last_flush = now
        for k, (n, tot, worst) in sorted(paint_stats.items()):
            log(f"stat {k}: {n} calls, avg {tot / n * 1000:.3f} ms, worst {worst * 1000:.1f} ms")
        paint_stats.clear()


def slow_event(receiver: str, etype: str, dt: float) -> None:
    if enabled and dt * 1000.0 >= SLOW_MS:
        log(f"SLOW EVENT {dt * 1000:.0f} ms  {etype} -> {receiver}")


def open_started(path: str) -> None:
    if enabled:
        _opens[path] = time.perf_counter()


def open_finished(path: str) -> None:
    if enabled and path in _opens:
        log(f"folder shown after {(time.perf_counter() - _opens.pop(path)) * 1000:.0f} ms: {path}")
