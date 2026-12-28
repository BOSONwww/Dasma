"""Where the desktop keeps its accent colour (for the "Material You System" theme).  No Qt here, so it is testable.

Contains: accent_color() (first answer wins: the freedesktop portal "accent-color" setting that GNOME / KDE / Hyprland
portals publish, then KDE's ~/.config/kdeglobals AccentColor) → "#rrggbb" or None; the two parsers.
Send this file for: "the system theme picks a wrong / no accent colour".
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

PORTAL_CMD = ["gdbus", "call", "--session", "--timeout", "1", "--dest", "org.freedesktop.portal.Desktop",
              "--object-path", "/org/freedesktop/portal/desktop", "--method", "org.freedesktop.portal.Settings.Read",
              "org.freedesktop.appearance", "accent-color"]


def _hex(r: float, g: float, b: float) -> str:
    return "#%02x%02x%02x" % tuple(round(max(0.0, min(1.0, v)) * 255) for v in (r, g, b))


def parse_portal(text: str) -> str | None:
    """gdbus prints e.g. `(<<(0.2078, 0.5176, 0.8941)>>,)`; a value outside 0..1 means "no accent set"."""
    m = re.search(r"\(\s*(-?[\d.]+(?:e-?\d+)?)\s*,\s*(-?[\d.]+(?:e-?\d+)?)\s*,\s*(-?[\d.]+(?:e-?\d+)?)\s*\)", text or "")
    if not m:
        return None
    r, g, b = (float(x) for x in m.groups())
    if not all(0.0 <= v <= 1.0 for v in (r, g, b)):
        return None
    return _hex(r, g, b)


def parse_kde(text: str) -> str | None:
    """The `AccentColor=61,174,233` line of the [General] group of kdeglobals."""
    group = ""
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("["):
            group = line
        elif group == "[General]" and line.startswith("AccentColor="):
            parts = [p.strip() for p in line.split("=", 1)[1].split(",")]
            try:
                r, g, b = (int(p) for p in parts[:3])
            except ValueError:
                return None
            if all(0 <= v <= 255 for v in (r, g, b)) and len(parts) >= 3:
                return "#%02x%02x%02x" % (r, g, b)
    return None


def portal_accent() -> str | None:
    if not shutil.which("gdbus"):
        return None
    try:
        out = subprocess.run(PORTAL_CMD, capture_output=True, text=True, timeout=1.5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_portal(out)


def kde_accent() -> str | None:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    try:
        with open(os.path.join(base, "kdeglobals"), encoding="utf-8", errors="replace") as f:
            return parse_kde(f.read())
    except OSError:
        return None


def accent_color() -> str | None:
    """The desktop's accent colour, asked NOW (runs gdbus: up to 1.5 s).  Never call this on the window thread - use
    cached_accent() there and refresh_async() to bring the cache up to date."""
    return portal_accent() or kde_accent()


# ── the window thread never waits for the desktop ───────────────────────────
# The portal can take seconds to answer (not running yet at login, slow machine, no portal at all), and the theme asked
# for the colour at start-up and on every palette change: the window used to freeze for that long.  Now the last answer
# is remembered (in memory and in ~/.cache) and used at once; a background thread asks again and, when the colour
# turned out different, tells the theme to repaint.
_known: str | None = None
_loaded = False
_asking = False
_listeners: list = []


def _cache_file() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "dasma", "accent")


def cached_accent() -> str | None:
    """The last known accent colour; instant (a small file read the first time)."""
    global _known, _loaded
    if not _loaded:
        _loaded = True
        try:
            with open(_cache_file(), encoding="utf-8") as f:
                v = f.read().strip()
            _known = v if len(v) == 7 and v.startswith("#") else None
        except OSError:
            _known = None
        if _known is None:
            _known = kde_accent()                  # a plain file read, also instant
    return _known


def on_change(callback) -> None:
    """`callback()` is called (from a background thread: post to the GUI thread) when the accent colour changed."""
    _listeners.append(callback)


def refresh_async() -> None:
    """Ask the desktop on a background thread; store the answer; call the listeners if it differs from what we had."""
    global _asking
    if _asking:
        return
    _asking = True

    def work():
        global _known, _asking
        try:
            new = accent_color()
            old = cached_accent()
            try:
                os.makedirs(os.path.dirname(_cache_file()), exist_ok=True)
                with open(_cache_file(), "w", encoding="utf-8") as f:
                    f.write(new or "none")
            except OSError:
                pass
            if new != old:
                _known = new
                for cb in list(_listeners):
                    cb()
        finally:
            _asking = False
    import threading
    threading.Thread(target=work, daemon=True, name="dasma-accent").start()


# ── matugen / illogical-impulse palette (the same files Flux reads) ─────────
# The full Material 3 colour-role set (3.3.0): every role matugen can emit
# is read, so the theme never has to invent a colour the system already has.
_PALETTE_KEYS = ("primary", "onPrimary", "primaryContainer", "onPrimaryContainer",
                 "primaryFixed", "primaryFixedDim", "onPrimaryFixed", "onPrimaryFixedVariant",
                 "secondary", "onSecondary", "secondaryContainer", "onSecondaryContainer",
                 "secondaryFixed", "secondaryFixedDim", "onSecondaryFixed", "onSecondaryFixedVariant",
                 "tertiary", "onTertiary", "tertiaryContainer", "onTertiaryContainer",
                 "tertiaryFixed", "tertiaryFixedDim", "onTertiaryFixed", "onTertiaryFixedVariant",
                 "background", "onBackground", "surface", "onSurface", "surfaceVariant",
                 "onSurfaceVariant", "surfaceDim", "surfaceBright", "surfaceTint",
                 "surfaceContainerLowest", "surfaceContainerLow", "surfaceContainer",
                 "surfaceContainerHigh", "surfaceContainerHighest",
                 "inverseSurface", "inverseOnSurface", "inversePrimary",
                 "outline", "outlineVariant", "shadow", "scrim",
                 "error", "onError", "errorContainer", "onErrorContainer")
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _snake_to_camel(name: str) -> str:
    head, *tail = name.split("_")
    return head + "".join(part.title() for part in tail)


def _palette_from_json(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    out = {}
    # Flat ii/Flux shape, plus matugen's own nested shapes:
    # {"colors": {"primary": {"dark": "#..", "light": "#..", "default": "#.."}}}
    # and {"schemes": {"dark": {...roles...}}} (dark preferred, then light).
    sources = [raw]
    if isinstance(raw.get("colors"), dict):
        sources.append(raw["colors"])
    if isinstance(raw.get("schemes"), dict):
        for mode in ("dark", "light"):
            if isinstance(raw["schemes"].get(mode), dict):
                sources.append(raw["schemes"][mode])
                break
    dark_hint = raw.get("darkmode")
    for src in sources:
        for k, v in src.items():
            key = k if k in _PALETTE_KEYS else _snake_to_camel(k)
            if key not in _PALETTE_KEYS or key in out:
                continue
            if isinstance(v, dict):            # matugen per-mode role object
                v = v.get("dark" if dark_hint is not False else "light") or v.get("default") or v.get("dark") or v.get("light")
            if isinstance(v, str) and _HEX.match(v.strip()):
                out[key] = v.strip().lower()
    if "primary" not in out and "surface" not in out:
        return None
    dark = raw.get("darkmode")
    out["_dark"] = dark if isinstance(dark, bool) else None
    return out


def flux_palette():
    """The matugen palette Flux uses, if one exists: dasma's own colors.json,
    then Flux's, then the illogical-impulse generated palette.  Instant file
    reads only; None when there is no palette (built-in Flux colours apply)."""
    cfg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    for path in (os.path.join(cfg, "dasma", "colors.json"),
                 os.path.join(cfg, "material-download-manager", "colors.json"),
                 os.path.join(state, "quickshell", "user", "generated", "colors.json")):
        pal = _palette_from_json(path)
        if pal:
            return pal
    return None
