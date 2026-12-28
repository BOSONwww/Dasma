"""Single running instance: a second launch hands its folder to the first one and exits at once.

Pure standard library on purpose — the "client" side runs before PyQt6 is imported, so forwarding a launch to a
background instance costs only a few milliseconds.  Protocol: one UTF-8 line on a unix socket:
    "OPEN <folder>"  show the window (and go to the folder)      "SHOW"  show the window
    "QUIT"           quit the background instance                "PING"  do nothing (used by --daemon)
Two launches at the same moment (autostart + a click, two files opened at once) must not become two separate
instances: the one that gets the lock file starts the app, the other waits for its socket and hands its launch over.
Contains: socket_path(), lock_path(), parse_args(), forward() (client), acquire_lock(), owns_lock(), handoff()
(what a launcher calls first).  The Qt server that listens on the socket is InstanceServer in app.py.
Send this file for: starting from autostart, "open instantly", one-instance behaviour, two launches at once.
"""
from __future__ import annotations

import fcntl
import json
import os
import socket
import time

WAIT_FOR_STARTING_INSTANCE = 10.0           # seconds a second launch waits for the first one to start listening
_lock_fd: int | None = None


def socket_path() -> str:
    base = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return os.path.join(base, f"dasma-{os.getuid()}.sock")


def lock_path() -> str:
    return socket_path()[:-len(".sock")] + ".lock"


_lock_error = False
def _try_lock(path: str) -> int | None:
    global _lock_error
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        _lock_error = True
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def acquire_lock() -> bool:
    """True when this process is THE instance (it may own the socket)."""
    global _lock_fd
    if _lock_fd is None:
        _lock_fd = _try_lock(lock_path())
    return _lock_fd is not None


def owns_lock() -> bool:
    return _lock_fd is not None


def handoff(argv: list[str]) -> bool:
    """Call first thing in a launcher.  True: a running instance took this launch over (just exit).
    False: this process is the instance — start the app."""
    if forward(argv):
        return True
    if acquire_lock() or _lock_error:
        return False
    end = time.monotonic() + WAIT_FOR_STARTING_INSTANCE       # somebody else is starting right now: wait for it
    while time.monotonic() < end:
        time.sleep(0.05)
        if forward(argv):
            return True
        if acquire_lock():                                    # it died before it was ready
            return False
    return False                                              # it never answered: open our own window, no socket


def parse_args(argv: list[str]) -> tuple[list[str], set[str]]:
    """(positional arguments, option names without dashes) — e.g. ["--daemon", "/tmp"] → (["/tmp"], {"daemon"}).
    Empty positional arguments are dropped so a bare launch (or one with a stray "") opens the window instead of
    sending an "OPEN " message with an empty folder that the running instance would treat as no-op."""
    pos, opts = [], set()
    for a in argv:
        if a.startswith("--") and len(a) > 2:
            name = a[2:].lower()
            opts.add("daemon" if name == "background" else name)
        elif a:
            pos.append(a)
    return pos, opts


def _message(pos: list[str], opts: set[str]) -> str:
    if "quit" in opts:
        return json.dumps({"cmd": "QUIT", "paths": []})
    if "daemon" in opts:
        return json.dumps({"cmd": "PING", "paths": []})
    if pos:
        paths = [os.path.abspath(os.path.expanduser(p)) for p in pos]
        return json.dumps({"cmd": "OPEN", "paths": paths})
    return json.dumps({"cmd": "SHOW", "paths": []})


def forward(argv: list[str]) -> bool:
    """True when a running instance took over this launch (the caller then simply exits).

    The message is written and the socket closed *without waiting for the reply*: a unix-socket
    send is reliably buffered by the kernel and delivered even after the client exits, so the
    launch returns in ~1 ms instead of blocking until the busy instance's main thread answers.
    That is what makes opening several windows at once feel instant."""
    pos, opts = parse_args(argv)
    msg = _message(pos, opts)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1.0)
    try:
        s.connect(socket_path())
    except OSError:
        s.close()
        return msg == "QUIT"                        # nothing is running: nothing to quit either
    try:
        s.sendall((msg + "\n").encode("utf-8", "surrogateescape"))
        s.shutdown(socket.SHUT_WR)                   # half-close: the server sees the end of the message
    except OSError:
        s.close()
        return False
    finally:
        s.close()
    return True
