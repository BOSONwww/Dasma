"""Finds out WHY the window freezes: DASMA_STALL_LOG=1 dasma

Contains: start() - a watchdog thread that notices when the window thread has not answered for 250 ms and records what
that thread was doing (the Python call chain), then prints one line when the freeze ends and appends it to
~/.cache/dasma/stalls.log.  Off unless the environment variable is set (it costs a thread that wakes 10x a second).
Send this file for: "it hangs when it starts / when I open X" - run with the variable set, send stalls.log.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import traceback

from PyQt6.QtCore import QTimer

LIMIT = 0.25          # s without an answer from the window thread that counts as a freeze


def _where(frame) -> str:
    keep = [f for f in traceback.extract_stack(frame) if "dasma" in f.filename or "subprocess" in f.filename
            or "socket" in f.filename or "time" in f.name]
    tail = keep[-4:] or traceback.extract_stack(frame)[-3:]
    return " <- ".join(f"{os.path.basename(f.filename)}:{f.lineno}({f.name})" for f in reversed(tail))


def start() -> None:
    main_id = threading.get_ident()
    beat = [time.perf_counter()]
    timer = QTimer()
    timer.setInterval(40)
    timer.timeout.connect(lambda: beat.__setitem__(0, time.perf_counter()))
    timer.start()
    log_path = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "dasma", "stalls.log")

    def watch():
        stalled_since = None
        seen: list[str] = []
        while True:
            time.sleep(0.05)
            late = time.perf_counter() - beat[0]
            if late > LIMIT:
                if stalled_since is None:
                    stalled_since, seen = beat[0], []
                fr = sys._current_frames().get(main_id)
                if fr is not None:
                    w = _where(fr)
                    if w not in seen:
                        seen.append(w)
            elif stalled_since is not None:
                dur = time.perf_counter() - stalled_since
                line = f"[stall] window frozen for {dur * 1000:.0f} ms, it was in: " + "  |  ".join(seen[:3])
                sys.stderr.write(line + "\n")
                try:
                    os.makedirs(os.path.dirname(log_path), exist_ok=True)
                    with open(log_path, "a", encoding="utf-8") as f:
                        f.write(time.strftime("%H:%M:%S ") + line + "\n")
                except OSError:
                    pass
                stalled_since = None

    threading.Thread(target=watch, daemon=True, name="dasma-stallwatch").start()
    start.timer = timer          # keep the timer alive
