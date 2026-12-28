"""Talks to the folder engine (core/fscore/fs_helper: C++17, with a pure-Python twin as fallback).

Contains: base_cmd() (which engine runs), run() (one command, waits for the answer), ListJob (one folder listing on a
background thread that can be cancelled), Watcher (one inotify watch process per pane), shutdown().
The engine is a small program that answers one command with one JSON line (`list`, `search`, `trash`, `du` …) and, for
`watch`, keeps running and prints a line whenever the folder changes.  Nothing stays running while no folder is open.
Send this file for: how the engine is found / started, cancelling a listing, how changes are noticed.
"""
from __future__ import annotations

import atexit
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from PyQt6.QtCore import QObject, QProcess, QTimer, pyqtSignal

from dasma.config import APP_ROOT, malloc_trim

_BIN = APP_ROOT / "dasma" / "_lib" / "fs_helper"
_PY = APP_ROOT / "dasma" / "core" / "fscore" / "fs_helper.py"
_base: list[str] | None = None
_lock = threading.Lock()
_children: set = set()                     # running engine processes, so none outlives the app


def _alive(cmd: list[str]) -> bool:
    try:
        r = subprocess.run(cmd + ["ping"], capture_output=True, timeout=5)
        return r.returncode == 0 and b'"ok":true' in r.stdout.replace(b" ", b"")
    except (OSError, subprocess.SubprocessError):
        return False


def base_cmd() -> list[str]:
    """The command that starts the engine: the C++ binary when it answers, else the Python twin (decided once).
    DASMA_NO_NATIVE_FS=1 forces the Python twin."""
    global _base
    with _lock:
        if _base is None:
            native = [str(_BIN)]
            if not os.environ.get("DASMA_NO_NATIVE_FS") and _BIN.is_file() and os.access(_BIN, os.X_OK) and _alive(native):
                _base = native
            else:
                _base = [sys.executable, str(_PY)]
        return list(_base)


def is_native() -> bool:
    return base_cmd()[0] == str(_BIN)


def _demote() -> None:
    """Called when the native engine failed once: use the Python twin from now on."""
    global _base
    with _lock:
        _base = [sys.executable, str(_PY)]


def run(args: list[str], timeout: float = 30.0) -> dict:
    """Run one engine command and return its JSON answer ({"ok": false, "error": …} when it could not be run)."""
    for attempt in (0, 1):
        cmd = base_cmd()
        try:
            r = subprocess.run(cmd + [str(a) for a in args], capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "The folder engine took too long"}
        except OSError as e:
            if attempt == 0 and cmd[0] == str(_BIN):
                _demote()
                continue
            return {"ok": False, "error": str(e)}
        try:
            return json.loads(r.stdout.decode("utf-8", "replace").strip() or "null") or {"ok": False, "error": "no answer"}
        except ValueError:
            if attempt == 0 and cmd[0] == str(_BIN):         # the native engine printed nonsense: retry with Python
                _demote()
                continue
            return {"ok": False, "error": f"The folder engine failed (code {r.returncode})"}
    return {"ok": False, "error": "The folder engine is not available"}


class ListJob(QObject):
    """One folder listing on its own thread.  `done(token, payload)` arrives on the GUI thread; `cancel()` kills the
    engine process, so a folder you already left costs nothing more.  `build(payload)` (optional) runs on the worker
    thread, so turning 100 000 JSON rows into model rows never blocks the window."""
    done = pyqtSignal(int, object)

    def __init__(self, token: int, path: str, hidden: bool = True, peek: bool = False, build=None, parent=None):
        super().__init__(parent)
        self.token, self.path, self.hidden, self.peek, self.build = token, path, hidden, peek, build
        self._proc: subprocess.Popen | None = None
        self._cancelled = False

    def start(self) -> "ListJob":
        """Begin reading.  Connect `done` first: a small folder can be finished before this call returns."""
        threading.Thread(target=self._run, daemon=True, name="dasma-list").start()
        return self

    def cancel(self) -> None:
        self._cancelled = True
        p = self._proc
        if p is not None:
            try:
                p.kill()
            except OSError:
                pass

    def _once(self, cmd: list[str]):
        if self._cancelled:
            return None
        args = cmd + ["list", "--path", self.path, "--hidden", "1" if self.hidden else "0", "--peek", "1" if self.peek else "0", "--min", "1"]
        p = self._proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        _children.add(p)
        if self._cancelled:
            p.kill()
        try:
            out, _ = p.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill(); p.communicate()
            raise TimeoutError("The folder engine took too long") from None
        finally:
            _children.discard(p)
            self._proc = None               # release Popen + its pipe buffers now
        if self._cancelled:
            return None
        data = json.loads(out.decode("utf-8", "replace"))
        if len(out) > 4 * 1024 * 1024:
            malloc_trim()       # give the multi-MB JSON buffers' arenas back (4.4.0 stress)
        return data

    def _run(self) -> None:
        payload: dict = {"ok": False, "error": "The folder engine is not available"}
        try:
            for attempt in (0, 1):
                cmd = base_cmd()
                try:
                    data = self._once(cmd)
                except (OSError, ValueError):
                    if attempt == 0 and cmd[0] == str(_BIN) and not self._cancelled:
                        _demote()
                        continue
                    data = {"ok": False, "error": "The folder engine failed"}
                if data is None:
                    return                                          # cancelled: nobody is waiting for it
                payload = data
                break
            if payload.get("ok") and self.build is not None:
                payload["rows"] = self.build(payload)
        except Exception as e:                                       # never let a worker thread die silently
            payload = {"ok": False, "error": str(e)}
        if not self._cancelled:
            try:
                self.done.emit(self.token, payload)
            except RuntimeError:                                     # the pane closed meanwhile
                pass


class Watcher(QObject):
    """inotify watch on ONE folder (the engine's `watch` command).  `changed(path)` fires once per burst of changes.
    Changing the folder restarts the process after a short pause, so quick navigation never starts a process for
    every folder it passes."""
    changed = pyqtSignal(str)
    ready = pyqtSignal(str)          # the watch is really in place (a change before this moment produced no event)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._proc: QProcess | None = None
        self._path = ""
        self._buf = b""
        self._timer = QTimer(self, singleShot=True, interval=180)
        self._timer.timeout.connect(self._start)

    def watch(self, path: str) -> None:
        if path == self._path and (self._proc is not None or self._timer.isActive()):
            return
        self._stop_proc()
        self._path = path
        if path:
            self._timer.start()
        else:
            self._timer.stop()

    def stop(self) -> None:
        try:
            self._timer.stop()
        except RuntimeError:
            pass
        self._path = ""
        self._stop_proc(wait=True)

    def _start(self) -> None:
        if not self._path or self._proc is not None:
            return
        proc = QProcess(self)
        cmd = base_cmd()
        proc.setProgram(cmd[0])
        proc.setArguments(cmd[1:] + ["watch", "--path", self._path])
        proc.readyReadStandardOutput.connect(lambda p=proc: self._read(p))
        proc.finished.connect(lambda *_a, p=proc: self._gone(p))
        self._buf = b""
        self._proc = proc
        if is_native():                    # inotify is in place a moment after exec; the Python twin says "ready"
            proc.started.connect(lambda p=proc, path=self._path: QTimer.singleShot(
                60, lambda: self.ready.emit(path) if p is self._proc else None))
        proc.start()

    def _read(self, proc: QProcess) -> None:
        if proc is not self._proc:
            return
        try:
            chunk = bytes(proc.readAllStandardOutput())
        except RuntimeError:
            return          # C++ side already deleted (queued signal after _kill)
        self._buf += chunk
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            if b'"changed"' in line:
                self.changed.emit(self._path)
            elif b'"ready"' in line:
                self.ready.emit(self._path)

    def _gone(self, proc: QProcess) -> None:
        if proc is self._proc:
            self._proc = None
            if self._path:
                try:
                    self._timer.start()
                except RuntimeError:
                    pass

    def _stop_proc(self, wait: bool = False) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.readyReadStandardOutput.disconnect()
            proc.write(b"stop\n")                       # the engine quits on "stop" or when its stdin closes
            proc.closeWriteChannel()
        except (RuntimeError, TypeError):
            pass
        def _kill(p=proc):
            try:
                if p.state() != QProcess.ProcessState.NotRunning:
                    p.kill(); p.waitForFinished(500)
                p.deleteLater()
            except RuntimeError:
                pass
        if wait:
            _kill()
        else:
            QTimer.singleShot(400, _kill)


def shutdown() -> None:
    """Stop every engine process that is still running (called when the app quits)."""
    for p in list(_children):
        try:
            p.kill()
        except OSError:
            pass


atexit.register(shutdown)


def engine_info() -> dict:
    """For Settings: which engine runs and where it lives."""
    return {"native": is_native(), "command": base_cmd(), "binary_present": Path(_BIN).is_file()}
