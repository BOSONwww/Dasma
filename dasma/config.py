"""App-wide constants and the Qt environment variables.

Contains: APP_ID (name used for settings, config folder and the desktop file), APP_ROOT (the folder that holds
dasma) and the os.environ settings that
must be in place before Qt starts (QT_IMAGEIO_MAXALLOC lets 200+ megapixel photos open,
QT_DISABLE_HW_TEXTURES_CONVERSION hands decoded video frames over in system memory, QT_FFMPEG_DECODING_HW_DEVICE_TYPES
turns off graphics-chip video decoding). dasma/__init__.py imports
this file first, so they are always set before anything else runs.
Send this file for: renaming the app / its config folder, Qt environment variables.
"""
from __future__ import annotations

import os
from pathlib import Path


os.environ.setdefault("QT_IMAGEIO_MAXALLOC", "8192")      # MB; lets 200+ megapixel photos open
os.environ.setdefault("QT_DISABLE_HW_TEXTURES_CONVERSION", "1")   # decoded frames are handed over in system memory (we paint them ourselves)
# Qt's FFmpeg backend decodes video on the graphics chip by default; on some older Intel chips (Haswell, Vulkan
# warnings in the log) that crashes the app when a video opens.  Software decoding is safe everywhere, so it is the
# default; export QT_FFMPEG_DECODING_HW_DEVICE_TYPES=vaapi (or cuda …) to opt back in.
os.environ.setdefault("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", "")
# Quiet the libraries, keep real errors.  Without this, normal playback
# floods stderr: the FFmpeg backend dumps every stream/codec parameter of
# every file opened (pages per movie in the user's 3.5.0 log), the codec
# probe warns about the missing HW decoder we deliberately disabled above,
# and KF complains when the desktop config names an icon theme that is no
# longer installed (we resolve that fallback ourselves in
# files/fileicons.py and report it in Settings).  info/debug off for
# qt.multimedia, warnings off only for those two noisy sub-categories;
# warning/critical/fatal everywhere else still surface.  A user who sets
# QT_LOGGING_RULES themselves (debugging) wins over this default.
os.environ.setdefault(
    "QT_LOGGING_RULES",
    "qt.multimedia.*.debug=false;"
    "qt.multimedia.*.info=false;"
    "qt.multimedia.symbolsresolver=false;"
    "qt.multimedia.playbackengine.codec=false;"
    "kf.iconthemes=false")


def _quiet_ffmpeg_log() -> None:
    """Cap libavformat/libavcodec's own stderr at AV_LOG_ERROR.

    QT_LOGGING_RULES above only governs Qt's logging categories; FFmpeg's
    av_log writes straight to stderr and bypasses them.  A Matroska file
    with dozens of attachment streams (embedded fonts) makes the demuxer
    warn once per attachment — "Could not find codec parameters for
    stream N (Attachment: none): unknown codec / Consider increasing
    analyzeduration…" — pages of it in the user's 4.3.0 terminal, for a
    file that plays perfectly.  Those are warning-level (32); real
    failures are error-level (16) and still print, and playback errors
    also reach the UI through QMediaPlayer.errorString.  The level is a
    process-global in libavutil, so setting it here (before Qt loads its
    FFmpeg backend, which links the same library) sticks.  Best effort:
    no libavutil (no qt6-multimedia-ffmpeg) means nothing to quiet.
    QT_FFMPEG_DEBUG opts back into full FFmpeg logging for debugging."""
    if os.environ.get("QT_FFMPEG_DEBUG"):
        return
    try:
        import ctypes
        import glob

        # sonames directly: ctypes.util.find_library shells out to ldconfig
        candidates = [f"libavutil.so.{v}" for v in (61, 60, 59, 58, 57, 56)]
        candidates += sorted(glob.glob("/usr/lib/libavutil.so.*"), reverse=True)
        for name in candidates:
            try:
                lib = ctypes.CDLL(name)
            except OSError:
                continue
            if lib.av_log_get_level() > 16:        # AV_LOG_ERROR
                lib.av_log_set_level(16)
            return
    except Exception:
        pass                                        # never block startup on log cosmetics


_quiet_ffmpeg_log()

_libc = None


def malloc_trim() -> None:
    """Return freed heap arenas to the OS after a huge listing payload or
    media unload, so RSS falls back instead of ratcheting up per big
    folder/movie (4.4.0 stress).  Best effort, glibc only."""
    global _libc
    if _libc is False:
        return
    try:
        if _libc is None:
            import ctypes
            _libc = ctypes.CDLL("libc.so.6")
        _libc.malloc_trim(0)
    except Exception:
        _libc = False


APP_ID = "dasma"
APP_ROOT = Path(os.path.abspath(__file__)).parent.parent   # folder that holds the dasma package


def _migrate_old_config() -> None:
    """Dasma was previously called Impasto Files. On first run, copy the old
    settings (~/.config/impasto-fm) to the new folder (~/.config/dasma) so
    nothing is lost. The old folder is left untouched."""
    try:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        old, new = base / "impasto-fm", base / APP_ID
        if not old.is_dir() or (new / f"{APP_ID}.conf").exists():
            return
        import shutil

        new.mkdir(parents=True, exist_ok=True)
        for item in old.iterdir():
            target = new / (f"{APP_ID}.conf" if item.name == "impasto-fm.conf" else item.name)
            if target.exists():
                continue
            if item.is_dir():
                shutil.copytree(item, target)
            else:
                shutil.copy2(item, target)
    except Exception:
        pass                                        # migration must never block startup


# Old environment variables keep working (IMPASTO_* -> DASMA_*).
for _key in list(os.environ):
    if _key.startswith("IMPASTO_"):
        os.environ.setdefault("DASMA_" + _key[len("IMPASTO_"):], os.environ[_key])

_migrate_old_config()
