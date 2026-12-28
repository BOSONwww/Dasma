"""Folder / file-type icons: the SYSTEM icon theme, exactly like Dolphin.

Dasma does not draw its own folder or file-type icons.  At start-up it
detects the icon theme the desktop is configured with — Qt's own resolution
first (platform theme), then KDE's kdeglobals [Icons] Theme, then GTK
settings, then qt6ct/qt5ct — verifies the theme actually exists on disk
(a missing theme must never crash the app), and resolves every icon through
QIcon.fromTheme with proper freedesktop MIME icon names.  A watcher re-reads
the config files so a theme change is picked up live.  Only when the theme
has no icon for a type at all does a plain Material Symbol glyph stand in.
"""
from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import QFileSystemWatcher, QObject, QSize, QStandardPaths, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon

from dasma.files.filetypes import mime_db
from dasma.style.icons import mat, tinted
from dasma.style.theme import col, theme

_icon_cache: dict[str, QIcon] = {}
_detected: str = ""
_configured: str = ""        # first name the desktop config asks for
_configured_source: str = ""  # which config file asked for it
_missing: str = ""           # configured name that is not installed, if any
theme.changed.connect(_icon_cache.clear)


def clear_cache():
    _icon_cache.clear()


def detected_theme() -> str:
    return _detected or QIcon.themeName() or "hicolor"


def detected_theme_info() -> str:
    """Detected theme + where it came from, for Settings.  When the desktop
    config names a theme that is not installed (the user's log: KDE config
    pointing at a removed theme, kf.iconthemes complaining at start-up),
    say so plainly instead of silently showing the fallback."""
    name = detected_theme()
    if _missing and _missing != name:
        return f"{name} (configured '{_missing}' not installed)"
    if _configured_source:
        return f"{name} ({_configured_source})"
    return name


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def _icon_search_dirs() -> list[Path]:
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    dirs = [data_home / "icons", Path.home() / ".local/share/icons", Path.home() / ".icons"]
    for base in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":"):
        if base:
            dirs.append(Path(base) / "icons")
    dirs.append(Path("/usr/share/icons"))
    try:
        dirs += [Path(p) for p in QIcon.themeSearchPaths() if p]
    except Exception:
        pass
    out, seen = [], set()
    for d in dirs:
        if str(d) not in seen:
            seen.add(str(d))
            out.append(d)
    return out


def _theme_exists(name: str) -> bool:
    if not name or "/" in name or name in (".", ".."):
        return False
    return any((d / name / "index.theme").is_file() for d in _icon_search_dirs())


def _ini_value(path: Path, group: str, key: str) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return ""
    cur = ""
    for line in lines:
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            cur = line[1:-1]
        elif cur == group and line.startswith(key + "="):
            return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def _inherits(name: str) -> list[str]:
    """The Inherits= chain from a theme's index.theme, if it has one."""
    for d in _icon_search_dirs():
        index = d / name / "index.theme"
        if index.is_file():
            raw = _ini_value(index, "Icon Theme", "Inherits")
            return [p.strip() for p in raw.split(",") if p.strip()]
    return []


def _resolve_theme(name: str, _seen: set | None = None) -> str:
    """First installed theme for a configured name: the name itself, its
    Inherits chain, then the light/dark sibling (a config asking for
    'Foo-dark' when only 'Foo' is installed, or the reverse).  '' when
    nothing in the chain exists.  No theme name is ever guessed beyond
    what the user's own config asked for."""
    seen = _seen if _seen is not None else set()
    if not name or name in seen:
        return ""
    seen.add(name)
    if _theme_exists(name):
        return name
    for parent in _inherits(name):
        found = _resolve_theme(parent, seen)
        if found:
            return found
    for suffix in ("-dark", "-light"):
        if name.endswith(suffix):
            found = _resolve_theme(name[: -len(suffix)], seen)
            if found:
                return found
    return ""


def _configured_theme() -> str:
    """Resolve the desktop-configured icon theme to one that is installed.

    A config naming a removed theme must not leave Qt/KF pointing at it:
    that is what printed 'kf.iconthemes: Icon theme ... not found' and
    risks blank icons.  Walk every config source in order, resolve each
    name through its fallback chain, and remember the first missing name
    so Settings can report it."""
    global _configured, _configured_source, _missing
    cfg = _config_home()
    candidates = [
        (_ini_value(cfg / "kdeglobals", "Icons", "Theme"), "kdeglobals"),
        (_ini_value(cfg / "kdedefaults/kdeglobals", "Icons", "Theme"), "kdedefaults"),
        (_ini_value(cfg / "gtk-4.0/settings.ini", "Settings", "gtk-icon-theme-name"), "GTK 4 settings"),
        (_ini_value(cfg / "gtk-3.0/settings.ini", "Settings", "gtk-icon-theme-name"), "GTK 3 settings"),
        (_ini_value(cfg / "qt6ct/qt6ct.conf", "Appearance", "icon_theme"), "qt6ct"),
        (_ini_value(cfg / "qt5ct/qt5ct.conf", "Appearance", "icon_theme"), "qt5ct"),
    ]
    _configured = _configured_source = _missing = ""
    for name, source in candidates:
        if not name:
            continue
        if not _configured:
            _configured, _configured_source = name, source
        found = _resolve_theme(name)
        if found:
            if found != name and not _missing:
                _missing = name
            return found
        if not _missing:
            _missing = name
    return ""


def adopt_system_icon_theme() -> str:
    """Point Qt at the configured system icon theme.  Safe with no theme at all."""
    global _detected
    try:
        for d in _icon_search_dirs():
            if d.is_dir() and str(d) not in QIcon.themeSearchPaths():
                QIcon.setThemeSearchPaths(QIcon.themeSearchPaths() + [str(d)])
        if _theme_exists("hicolor"):
            # freedesktop spec fallback for any icon the theme lacks
            QIcon.setFallbackThemeName("hicolor")
        current = QIcon.themeName()
        configured = _configured_theme()
        if configured:
            if current != configured:
                QIcon.setThemeName(configured)
            _detected = configured
        elif current and current != "hicolor" and _theme_exists(current):
            _detected = current
        elif _theme_exists("hicolor"):
            # The config (or the platform theme) names a theme that is not
            # installed: point Qt at the spec fallback instead of leaving
            # it on the missing name, which is what made KF log
            # 'Icon theme ... not found' and can blank icons.  Never guess
            # a named theme the user did not configure (their correction).
            QIcon.setThemeName("hicolor")
            _detected = "hicolor"
        else:
            _detected = current or "hicolor"
    except Exception:
        _detected = QIcon.themeName() or "hicolor"
    clear_cache()
    return _detected


adopt_gtk_icon_theme = adopt_system_icon_theme


class _ThemeWatcher(QObject):
    changed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        cfg = _config_home()
        self._files = [cfg / "kdeglobals", cfg / "gtk-4.0/settings.ini",
                       cfg / "gtk-3.0/settings.ini", cfg / "qt6ct/qt6ct.conf"]
        self._watcher = QFileSystemWatcher(self)
        self._timer = QTimer(self, singleShot=True, interval=400)
        self._timer.timeout.connect(self._recheck)
        self._watcher.fileChanged.connect(lambda _p: self._timer.start())
        self._watcher.directoryChanged.connect(lambda _p: self._timer.start())
        self._arm()

    def _arm(self):
        paths = [str(p) for p in self._files if p.is_file()]
        paths += [str(p.parent) for p in self._files if p.parent.is_dir()]
        have = set(self._watcher.files()) | set(self._watcher.directories())
        new = [p for p in paths if p not in have]
        if new:
            self._watcher.addPaths(new)

    def _recheck(self):
        self._arm()
        before = detected_theme()
        after = adopt_system_icon_theme()
        if after != before:
            self.changed.emit(after)


_watcher = None


def install_theme_watcher(parent=None):
    global _watcher
    if _watcher is None:
        _watcher = _ThemeWatcher(parent)
    return _watcher


_ICON_PX = 256

_MIME_ICONS = {
    "application/pdf": ["application-pdf"],
    "text/x-python": ["text-x-python", "application-x-python"],
    "application/x-python": ["text-x-python"],
    "text/x-shellscript": ["text-x-shellscript", "application-x-shellscript"],
    "application/x-shellscript": ["text-x-shellscript"],
    "application/zip": ["application-zip", "package-x-generic"],
    "application/x-tar": ["application-x-tar", "package-x-generic"],
    "application/gzip": ["application-x-gzip", "package-x-generic"],
    "application/x-xz": ["application-x-xz", "package-x-generic"],
    "application/x-7z-compressed": ["application-x-7z-compressed", "package-x-generic"],
    "application/x-rar": ["application-x-rar", "package-x-generic"],
    "inode/directory": ["folder", "inode-directory"],
    "inode/symlink": ["emblem-symbolic-link", "inode-symlink"],
    "text/markdown": ["text-markdown", "text-x-markdown"],
    "application/json": ["application-json"],
    "image/svg+xml": ["image-svg+xml"],
    "application/x-executable": ["application-x-executable"],
    "application/x-sharedlib": ["application-x-sharedlib"],
    "application/octet-stream": ["application-octet-stream", "unknown"],
}


def _theme_pixmap(name: str, px: int = _ICON_PX):
    if not name:
        return None
    try:
        if not QIcon.hasThemeIcon(name):
            return None
        pm = QIcon.fromTheme(name).pixmap(QSize(px, px))
    except Exception:
        return None
    return None if pm.isNull() else pm


# Render the theme icon at the sizes the UI actually uses (details 20px,
# tiles 48-128px, preview 256px) so small sizes stay crisp instead of
# downscaling one 256px bitmap (icon audit, 3.3.0).
_ICON_SIZES = (16, 20, 24, 32, 48, 64, 96, 128, 256)


def _fallback_glyph(mime_name: str, is_dir: bool) -> str:
    if is_dir:
        return "folder"
    if mime_name.startswith("image/"):
        return "pictures"
    if mime_name.startswith("video/"):
        return "videos"
    if mime_name.startswith("audio/"):
        return "music"
    if mime_name == "application/pdf":
        return "pdf"
    if mime_name.startswith("text/") or mime_name in ("application/json", "application/xml"):
        return "documents"
    return "file"


def _build_icon(names, fallback: str) -> QIcon:
    icon = QIcon()
    for name in names:
        if _theme_pixmap(name, 48) is not None:
            for px in _ICON_SIZES:
                pm = _theme_pixmap(name, px)
                if pm is not None:
                    icon.addPixmap(pm, QIcon.Mode.Normal)
                    icon.addPixmap(pm, QIcon.Mode.Selected)
            return icon
    for name in names:
        if _theme_pixmap(name + "-symbolic", 48) is not None:
            for px in _ICON_SIZES:
                pm = _theme_pixmap(name + "-symbolic", px)
                if pm is not None:
                    icon.addPixmap(tinted(pm, col("on_surface")), QIcon.Mode.Normal)
                    icon.addPixmap(tinted(pm, col("on_container")), QIcon.Mode.Selected)
            return icon
    glyph = mat(fallback, col("on_surface_variant"), int(_ICON_PX * 0.75))
    icon.addPixmap(glyph, QIcon.Mode.Normal)
    icon.addPixmap(glyph, QIcon.Mode.Selected)
    return icon


_special_dirs = None


def _special_dir_names() -> dict:
    global _special_dirs
    if _special_dirs is None:
        L = QStandardPaths.StandardLocation
        pairs = [(L.DesktopLocation, "user-desktop"), (L.DownloadLocation, "folder-download"),
                 (L.DocumentsLocation, "folder-documents"), (L.PicturesLocation, "folder-pictures"),
                 (L.MusicLocation, "folder-music"), (L.MoviesLocation, "folder-videos"),
                 (L.TemplatesLocation, "folder-templates"), (L.PublicShareLocation, "folder-publicshare"),
                 (L.HomeLocation, "user-home")]
        home = str(Path.home())
        _special_dirs = {}
        for loc, name in pairs:
            p = QStandardPaths.writableLocation(loc)
            if p and (p != home or name == "user-home"):
                _special_dirs[p] = name
    return _special_dirs


def dir_icon(path: str) -> QIcon:
    special = _special_dir_names().get(path, "")
    key = "dir:" + special
    if key not in _icon_cache:
        names = ([special] if special else []) + ["folder", "inode-directory"]
        _icon_cache[key] = _build_icon(names, "folder")
    return _icon_cache[key]


def system_icon(mime_name: str, is_dir: bool) -> QIcon:
    if is_dir:
        return dir_icon("")
    if mime_name in _icon_cache:
        return _icon_cache[mime_name]
    names = list(_MIME_ICONS.get(mime_name, []))
    try:
        mt = mime_db.mimeTypeForName(mime_name)
        chain = [mt] + [mime_db.mimeTypeForName(a) for a in mt.allAncestors()]
        for t in chain:
            for n in (t.iconName(), t.genericIconName()):
                if n and n not in names:
                    names.append(n)
    except Exception:
        pass
    if mime_name.startswith("text/"):
        names.append("text-x-generic")
    elif mime_name.startswith("image/"):
        names.append("image-x-generic")
    elif mime_name.startswith("video/"):
        names.append("video-x-generic")
    elif mime_name.startswith("audio/"):
        names.append("audio-x-generic")
    names += ["application-octet-stream", "unknown"]
    icon = _icon_cache[mime_name] = _build_icon(names, _fallback_glyph(mime_name, False))
    return icon


def icon_style() -> str:
    return "system"
