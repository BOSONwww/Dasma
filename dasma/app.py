"""Entry point: creates the QApplication, applies theme and icon theme, opens the window.

Send this file for: start-up (style, theme at launch, which folder opens first).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from PyQt6.QtCore import QObject, QSettings, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtNetwork import QLocalServer
from PyQt6.QtWidgets import QApplication

from dasma.widgets.tooltip import TooltipBlocker
from dasma.core import ipc, profile
from dasma.config import APP_ID
from dasma.files.fileicons import adopt_system_icon_theme, install_theme_watcher
from dasma.style.theme import build_qss, theme
from dasma.style.designprefs import apply_saved_design
from dasma.ui.window import FileManager


SPARE_AFTER_START = 1500       # ms after start-up: build the first spare window
SPARE_AFTER_REQUEST = 350      # ms after the last launch request (restarted by every request)


class InstanceServer(QObject):
    """Listens for later launches (see ipc.py): they ask this window to show itself / open a folder."""
    request = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.srv = QLocalServer(self)
        self.srv.newConnection.connect(self._accept)
        path = ipc.socket_path()
        self.ok = False
        if ipc.owns_lock():                                   # another live instance (it holds the lock) keeps its socket
            QLocalServer.removeServer(path)                   # a stale socket from a crashed run
            self.ok = self.srv.listen(path)
        if self.ok:
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass

    def _accept(self):
        while self.srv.hasPendingConnections():
            sock = self.srv.nextPendingConnection()
            sock.setParent(self)
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(sock.deleteLater)
            if sock.bytesAvailable():
                self._read(sock)

    def _read(self, sock):
        if not sock.canReadLine():                           # the rest of the line is still on its way
            return
        line = bytes(sock.readLine()).decode("utf-8", "surrogateescape").strip()
        if not line:
            return
        sock.write(b"ok")
        sock.flush()
        sock.disconnectFromServer()
        self.request.emit(line)


def _install_message_handler():
    """Drop the handful of known-benign Qt/KF log lines that flooded the
    user's terminal in 3.5.0, forward everything else untouched.

    The big sources are fixed at the root (menu fade no longer calls
    setWindowOpacity, icon-theme fallback is resolved in fileicons.py,
    FFmpeg chatter is quieted by QT_LOGGING_RULES in config.py); this is
    the safety net for the lines that bypass logging categories, like
    QtMultimedia's internal 'QObject::disconnect: wildcard call ...'
    warnings when a player is torn down.  Real warnings/errors still
    print, with their category."""
    from PyQt6.QtCore import qInstallMessageHandler

    muted = (
        "This plugin does not support setting window opacity",
        "QObject::disconnect: wildcard call disconnects from destroyed signal of QFFmpeg::",
    )

    def handler(kind, context, message):
        if any(message.startswith(prefix) for prefix in muted):
            return
        if context.category == "kf.iconthemes" and "not found" in message:
            return                      # resolved + reported in Settings
        category = f"{context.category}: " if context.category else ""
        sys.stderr.write(f"{category}{message}\n")

    qInstallMessageHandler(handler)


def _install_excepthook():
    """A bug inside a button / shortcut must not kill the whole file manager (PyQt aborts on unhandled exceptions):
    print it and keep a copy in ~/.cache/dasma/errors.log so it can be reported."""
    import time
    import traceback
    log = Path.home() / ".cache" / "dasma" / "errors.log"

    def hook(kind, value, tb):
        text = "".join(traceback.format_exception(kind, value, tb))
        sys.stderr.write(text)
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            with open(log, "a", encoding="utf-8") as f:
                f.write(f"--- {time.ctime()}\n{text}\n")
        except OSError:
            pass
    sys.excepthook = hook


def _profiled_app():
    """QApplication that logs every event handled slower than DASMA_PROFILE_MS (see core/profile.py)."""
    import time

    class ProfApp(QApplication):
        def notify(self, obj, ev):
            etype = str(ev.type())
            t = time.perf_counter()
            try:
                return super().notify(obj, ev)
            finally:
                profile.slow_event(type(obj).__name__, etype, time.perf_counter() - t)
    return ProfApp


def _tune_gc():
    """Everything built at start-up lives for the whole session: take it out of the garbage collector's sight, and
    collect far less often, so a folder with 200 000 Python-visible objects does not cause GC pauses (stutters)."""
    import gc
    gc.freeze()                       # (no gc.collect() first: it cost 80 ms here and ~350 ms on a slow machine, at start-up,
    gc.set_threshold(60000, 20, 100)  # to free a handful of objects - they simply stay)


def _load_fonts(app) -> None:
    """Register the bundled fonts (Fredoka / Outfit / Material Symbols
    Rounded) so the look does not depend on system fonts.  Missing files are
    fine: Qt falls back to the family stacks in style/theme.py, and icons
    fall back to drawn SVG paths.  install.sh downloads the fonts."""
    from PyQt6.QtGui import QFont, QFontDatabase
    fonts = Path(__file__).resolve().parent / "fonts"
    if fonts.is_dir():
        for path in sorted(fonts.iterdir()):
            # Skip the variable Fredoka/Outfit from old installs: Qt
            # registers only their default Thin/Light instance and
            # ignores the weight axis, so they shadow the static
            # weights and make all text hairline-thin.
            if path.name in ("Fredoka.ttf", "Outfit.ttf"):
                continue
            if path.suffix.lower() in (".ttf", ".otf"):
                QFontDatabase.addApplicationFont(str(path))
    body = QFont()
    body.setFamilies(["Outfit", "Inter", "Noto Sans", "DejaVu Sans", "sans-serif"])
    body.setPixelSize(13)
    body.setWeight(QFont.Weight.Normal)
    app.setFont(body)


def main():
    _install_message_handler()        # before QApplication: KF logs at platform-theme init
    _install_excepthook()
    ipc.acquire_lock()                                  # (already done by the launcher; harmless twice)
    pos, opts = ipc.parse_args(sys.argv[1:])
    QGuiApplication.setDesktopFileName(APP_ID)
    app = (_profiled_app() if profile.enabled else QApplication)(sys.argv[:1])
    app._tip_styler = TooltipBlocker(app)               # 3.5 user order: no hover popups at all
    app.installEventFilter(app._tip_styler)
    app.setApplicationName(APP_ID)
    if os.environ.get("DASMA_STALL_LOG"):             # DASMA_STALL_LOG=1: log what the window thread was doing in a freeze
        from dasma.core import stallwatch
        stallwatch.start()
    from PyQt6.QtGui import QPixmapCache
    QPixmapCache.setCacheLimit(4096)                    # Qt's own icon / pixmap cache: 4 MB instead of 10 MB
    from dasma.files.filetypes import prewarm
    prewarm()                                           # MIME database loads while the window is being built
    app.setStyle("Fusion")
    _load_fonts(app)
    adopt_system_icon_theme()          # folder/file icons = the system icon theme, like Dolphin
    settings = QSettings(APP_ID, APP_ID)
    if settings.value("ui_v3", "") != "1":
        # 3.0 expressive redesign: legacy theme templates are gone; move any
        # old theme choice to the one expressive system and drop stale design
        # overrides that would fight the new look forever.
        if str(settings.value("theme", "")) not in ("Expressive", "Expressive Dark",
                                                    "Expressive Light", "Expressive Brown",
                                                    "Expressive Coral"):
            settings.setValue("theme", "Expressive")
        for key in list(settings.allKeys()):
            if key.startswith("appearance/"):
                settings.remove(key)
        settings.setValue("ui_v3", "1")
        settings.setValue("ui_v2", "1")
    theme.init(str(settings.value("theme", "Expressive")))
    try:
        theme.opacity = max(0.3, min(1.0, int(str(settings.value("ui_opacity", 100))) / 100))
    except (TypeError, ValueError):
        theme.opacity = 1.0
    theme._see_through()
    apply_saved_design(settings)
    app.setStyleSheet(build_qss())
    _icon_watcher = install_theme_watcher(app)   # icon theme changed on the desktop -> repaint with it
    _icon_watcher.changed.connect(lambda _n: theme.changed.emit())

    explicit_folder = None
    if pos:
        arg = os.path.abspath(os.path.expanduser(pos[0]))
        if os.path.isdir(arg):
            explicit_folder = arg
        elif os.path.isfile(arg):                       # a file: open the folder it is in
            explicit_folder = os.path.dirname(arg)
    restore_tabs = settings.value("restore_tabs", "false") == "true" and explicit_folder is None
    saved_tabs = []
    if restore_tabs:
        try:
            saved_tabs = [str(p) for p in json.loads(str(settings.value("saved_tabs", "[]")))
                          if isinstance(p, str) and os.path.isdir(p)]
        except (TypeError, ValueError):
            saved_tabs = []
    if explicit_folder:
        start = explicit_folder
        restore_tabs = False            # opening a folder from the desktop/file manager takes precedence
    elif restore_tabs and saved_tabs:
        start = saved_tabs[0]
    elif settings.value("startup_location", "home") == "last":
        last = str(settings.value("last_directory", str(Path.home())))
        start = last if os.path.isdir(last) else str(Path.home())
    else:
        start = str(Path.home())
    daemon = "daemon" in opts
    keep: set = set()

    def make_window(folder: str, first: bool = False) -> FileManager:
        win = FileManager(folder, restore_saved_tabs=restore_tabs and first)
        win.daemon = daemon
        win.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        win.apply_prefs()
        keep.add(win)
        win.destroyed.connect(lambda _=None, x=win: keep.discard(x))
        return win

    def handle_request(msg: str):
        paths = []
        try:
            data = json.loads(msg)
            cmd = str(data.get("cmd", ""))
            paths = [str(p) for p in data.get("paths", [])]
            arg = paths[0] if paths else ""
        except (ValueError, AttributeError):
            cmd, _, arg = msg.partition(" ")
            paths = [arg] if arg else []
        wins = [x for x in FileManager.all_windows()]
        if cmd == "QUIT":
            if wins:
                wins[0].quit_app()
            return
        if cmd not in ("SHOW", "OPEN"):
            return
        folder = arg if os.path.isdir(arg) else os.path.dirname(arg) if os.path.isfile(arg) else ""
        # Skip windows already in the middle of closing (their _quitting flag is set) so we never
        # try to navigate a window that is about to be destroyed.
        live = [x for x in wins if not getattr(x, "_quitting", False)]
        hidden = [x for x in live if not x.isVisible()]
        shown = [x for x in live if x.isVisible()]
        if hidden:                                           # a ready (hidden) window goes first: no build time at all
            win = hidden[0]
            if folder:
                win.navigate(folder)
        else:                                                # none ready: build one (this is the slow path)
            win = make_window(folder or default_start)
        if shown:                                            # cascade new windows so they do not hide each other
            k = 32 * (len(shown) % 6)
            win.move(shown[0].x() + k, shown[0].y() + k)
        win.bring_to_front()
        for extra in paths[1:]:  # every forwarded path gets its own window/tab target
            folder2 = extra if os.path.isdir(extra) else os.path.dirname(extra) if os.path.isfile(extra) else ""
            if folder2:
                w2 = make_window(folder2)
                w2.bring_to_front()
        spare_timer.start(SPARE_AFTER_REQUEST)               # a burst of launches: build the next spare when it calms down

    def build_spare():
        """Keep ONE finished, hidden window waiting.  Building a window takes a while (hundreds of ms); with a spare
        ready the next launch only has to show it — that is what makes opening several windows quickly feel instant."""
        live = [x for x in FileManager.all_windows() if not getattr(x, "_quitting", False)]
        if not live or not any(x.keep_running for x in live) or any(not x.isVisible() for x in live):
            return
        spare = make_window(default_start)
        spare._status_poll.stop()                            # a hidden window needs no status refresh (bring_to_front restarts it)

    spare_timer = QTimer(app)
    spare_timer.setSingleShot(True)
    spare_timer.timeout.connect(build_spare)

    default_start = start if not explicit_folder and not restore_tabs else str(Path.home())
    w = make_window(start, first=True)
    server = InstanceServer()
    server.request.connect(handle_request)
    app.setQuitOnLastWindowClosed(False)
    if server.ok:
        app.aboutToQuit.connect(lambda: QLocalServer.removeServer(ipc.socket_path()))
    if not daemon:
        w.show()
    spare_timer.start(SPARE_AFTER_START)
    _tune_gc()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
