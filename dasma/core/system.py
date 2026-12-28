"""Talking to the desktop: launching programs, opening files, finding a terminal.

Contains: spawn() (start a program detached), find_terminal(), restart_app() (start the app again).
Send this file for: which terminal opens, restarting the app. (Opening a *file* is open_path() in core/opener.py.)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys


def restart_app():
    """Start the app again (finishes font changes of a freshly applied design)."""
    try:
        os.execv(sys.executable, [sys.executable] + sys.argv)
    except OSError:
        pass


def spawn(cmd: list[str], cwd: str | None = None):
    try:
        subprocess.Popen(cmd, cwd=cwd, start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


def terminal_in(folder: str) -> list[str] | None:
    """Command line that opens the user's terminal in `folder` (None = no terminal installed).
    Terminals that run through a server (gnome-terminal, konsole …) ignore the working directory of the
    process that starts them, so they get it as an option."""
    term = find_terminal()
    if not term:
        return None
    parts = term.split()
    name = os.path.basename(parts[0])
    if name in ("gnome-terminal", "kgx", "ptyxis", "ghostty"):
        return parts + [f"--working-directory={folder}"]
    if name == "xfce4-terminal":
        return parts + [f"--working-directory={folder}"]
    if name == "konsole":
        return parts + ["--workdir", folder]
    if name == "wezterm":
        return parts + ["start", "--cwd", folder]
    if name == "kitty":
        return parts + ["--directory", folder]
    return parts                                    # foot, alacritty, xterm … start in the process' folder


_terminal_override = ""


def set_terminal(cmd: str):
    """Terminal command chosen in Settings (empty = detect automatically)."""
    global _terminal_override
    _terminal_override = (cmd or "").strip()


def find_terminal() -> str | None:
    env = os.environ.get("TERMINAL")
    cands = ([_terminal_override] if _terminal_override else []) + ([env] if env else []) + ["kitty", "foot", "alacritty", "wezterm", "ghostty",
                                      "konsole", "gnome-terminal", "xfce4-terminal", "xterm"]
    for c in cands:
        if c and shutil.which(c.split()[0]):
            return c
    return None
