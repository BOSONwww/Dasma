"""Theme: colours, design numbers, fonts and the global stylesheet.

One design system only (3.0): Material 3 Expressive.  "Expressive" follows
the desktop (matugen / illogical-impulse palette when one exists, else the
built-in purple preset in the system light/dark mode); Expressive Dark /
Light / Brown / Coral are fixed colour presets of the same system.  Legacy
theme templates (Bozone, Art Nouveau, custom theme files, seed-theme zoo)
were deleted in 3.0.  Shape primitives live in style/expressive.py.
"""
from __future__ import annotations

import re
from functools import lru_cache

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor, QFont, QFontMetrics, QGuiApplication, QPalette, QTextLayout, QTextOption,
)

from dasma.style import m3theme as _m3
from dasma.style import syscolor


# ── Material 3 Expressive presets (one system, colour variants only) ────────
# Roles beyond the legacy keys: secondary/tertiary + their containers, error
# container, surface containers.  Widgets reference roles, never raw hex.
EXPRESSIVE_DARK = dict(
    frame="#1c1226", panel="#2b1d3f", ring="#4a3566", btn="#3d2a57", btn_hover="#4e3870",
    fg="#f4eaff", fg_dim="#cdb9e6", accent="#d3b8ff", on_accent="#3a1a63",
    popup="#34234c", popup_fg="#f4eaff", sep="#4a3566", side_hover="#4e3870", glyph="#cdb9e6",
    container="#5b3a8c", on_container="#efdcff", error="#ffb4ab", on_error="#690005",
    error_container="#93000a", on_error_container="#ffdad6",
    secondary="#c9c2dc", on_secondary="#332d41", secondary_container="#4a4458",
    on_secondary_container="#e8def8", tertiary="#ffb59d", on_tertiary="#5a1f0d",
    tertiary_container="#7a3a22", on_tertiary_container="#ffdbce",
    surface_high="#3d2a57", surface_highest="#4e3870")
EXPRESSIVE_LIGHT = dict(
    frame="#f3e8ff", panel="#fff8ff", ring="#d8c2f2", btn="#eedcff", btn_hover="#e0c6ff",
    fg="#2b173f", fg_dim="#6b5580", accent="#6d3bbf", on_accent="#ffffff",
    popup="#f3e8ff", popup_fg="#2b173f", sep="#d8c2f2", side_hover="#e0c6ff", glyph="#6b5580",
    container="#e6d2ff", on_container="#3a1a63", error="#ba1a1a", on_error="#ffffff",
    error_container="#ffdad6", on_error_container="#410002",
    secondary="#635b70", on_secondary="#ffffff", secondary_container="#e8def8",
    on_secondary_container="#1d192b", tertiary="#a03d1f", on_tertiary="#ffffff",
    tertiary_container="#ffdbce", on_tertiary_container="#3a0d00",
    surface_high="#eedcff", surface_highest="#e0c6ff")
# Reference image 1: deep brown / cream / sage.
EXPRESSIVE_BROWN = dict(
    frame="#1d130c", panel="#2e1f14", ring="#54402c", btn="#42301e", btn_hover="#554026",
    fg="#f7ead9", fg_dim="#d8c3a5", accent="#e8c39a", on_accent="#432b12",
    popup="#382716", popup_fg="#f7ead9", sep="#54402c", side_hover="#554026", glyph="#d8c3a5",
    container="#5f4630", on_container="#ffe3c2", error="#ffb4ab", on_error="#690005",
    error_container="#93000a", on_error_container="#ffdad6",
    secondary="#c9c2b4", on_secondary="#33302a", secondary_container="#4a463c",
    on_secondary_container="#e8e2d4", tertiary="#b7c99b", on_tertiary="#2c3a1c",
    tertiary_container="#425431", on_tertiary_container="#d7e8bd",
    surface_high="#42301e", surface_highest="#554026")
# Reference images 3-4: coral / peach on deep plum.
EXPRESSIVE_CORAL = dict(
    frame="#22101a", panel="#351a28", ring="#5c3049", btn="#4a2438", btn_hover="#5f2f49",
    fg="#ffe9f0", fg_dim="#e3b7c6", accent="#ffb59d", on_accent="#5a1f0d",
    popup="#40202f", popup_fg="#ffe9f0", sep="#5c3049", side_hover="#5f2f49", glyph="#e3b7c6",
    container="#7a3a22", on_container="#ffdbce", error="#ffb4ab", on_error="#690005",
    error_container="#93000a", on_error_container="#ffdad6",
    secondary="#e6c2cf", on_secondary="#442a35", secondary_container="#5c3d4a",
    on_secondary_container="#ffd9e4", tertiary="#cdb2ff", on_tertiary="#35165e",
    tertiary_container="#5b3a8c", on_tertiary_container="#efdcff",
    surface_high="#4a2438", surface_highest="#5f2f49")
THEMES = {"Expressive Dark": dict(EXPRESSIVE_DARK), "Expressive Light": dict(EXPRESSIVE_LIGHT),
          "Expressive Brown": dict(EXPRESSIVE_BROWN), "Expressive Coral": dict(EXPRESSIVE_CORAL)}
THEME_NAMES = ["Expressive", "Expressive Dark", "Expressive Light", "Expressive Brown", "Expressive Coral"]
DEFAULT_THEME = "Expressive"
FONT_MONO = ["JetBrains Mono", "JetBrainsMono Nerd Font", "Iosevka", "Fira Code",
             "IBM Plex Mono", "DejaVu Sans Mono", "monospace"]


# The "design" of the system: shape, spacing and type numbers.
DESIGN_DEFAULT = {"radius": 1.25, "gap": 10, "pad": 14, "sidebar_w": 236, "sidebar_side": "left",
                  "row_h": 44, "tool_h": 44, "font_scale": 1.0, "font_display": "Fredoka",
                  "font_body": "Outfit", "font_mono": "", "panel_border": 0,
                  "scroll_w": 10, "alpha": 1.0, "soft_sel": 1, "sel_bar": 0, "up_btn": 1, "pill": 1, "morph": 1, "seg_side": 1,
                  "depth": 0.0}
DESIGN_LIMITS = {"radius": (0.0, 2.5), "gap": (0, 24), "pad": (0, 24), "sidebar_w": (72, 480),
                 "row_h": (28, 60), "tool_h": (30, 56), "font_scale": (0.8, 1.35), "panel_border": (0, 3),
                 "scroll_w": (4, 16), "alpha": (0.3, 1.0), "soft_sel": (0, 1), "sel_bar": (0, 1),
                 "up_btn": (0, 1), "pill": (0, 1), "morph": (0, 1), "seg_side": (0, 1), "depth": (0.0, 1.5)}
BUILTIN_EXTRA = {}


def _expressive_extra(pal: dict) -> dict:
    """Extra QSS for the expressive presets, in the shape m3theme.qss() takes."""
    s = dict(surface=pal["panel"], high=pal["btn"], highest=pal["btn_hover"], pri=pal["accent"],
             onpri=pal["on_accent"], pc=pal["container"], onpc=pal["on_container"],
             sc=pal.get("secondary_container", pal["container"]),
             onsc=pal.get("on_secondary_container", pal["on_container"]),
             ter=pal["tertiary"], onter=pal.get("on_tertiary", pal["on_accent"]),
             tc=pal.get("tertiary_container", pal["container"]),
             ontc=pal.get("on_tertiary_container", pal["on_container"]),
             ovar=pal["sep"], outline=pal.get("outline", pal["fg_dim"]), onv=pal["fg_dim"], low=pal["panel"],
             inv=pal.get("inverse_surface", pal["fg"]), oninv=pal.get("inverse_on_surface", pal["frame"]))
    return {"design": dict(_m3.DESIGN), "qss": _m3.qss(s)}


for _n in list(THEMES):
    BUILTIN_EXTRA[_n] = _expressive_extra(THEMES[_n])
THEME_EXTRA: dict = dict(BUILTIN_EXTRA)          # theme name -> {"design": {...}, "qss": "..."}


class ThemeState(QObject):
    changed = pyqtSignal()
    opacity_changed = pyqtSignal()      # only the see-through amount moved (Settings ▸ Window opacity): a cheap repaint is enough

    def __init__(self):
        super().__init__()
        self.name = DEFAULT_THEME
        self.d = dict(DESIGN_DEFAULT)
        self.extra_qss = ""
        self.opacity = 1.0                      # Settings ▸ Window opacity: the see-through surfaces (text stays solid)
        self._apply(dict(EXPRESSIVE_DARK), _expressive_extra(EXPRESSIVE_DARK))

    def _apply(self, c: dict, extra: dict | None = None):
        c = dict(c)
        # optional Material roles: older / custom themes only carry the 14 base
        # keys, so derive the rest instead of crashing or painting black.
        # Standard Material 3 role distribution (3.3.0).  Legacy keys are
        # aliases of roles, never invented colours:
        #   frame=surface, panel=surfaceContainerLow, btn=surfaceContainer,
        #   btn_hover/side_hover=surfaceContainerHigh, popup=surfaceContainer,
        #   accent=primary, container=primaryContainer, fg=onSurface,
        #   fg_dim/glyph=onSurfaceVariant, sep=outlineVariant, ring=outline.
        # Selected navigation/chips use secondaryContainer; selected files
        # primaryContainer; filled buttons primary/onPrimary; tonal buttons
        # secondaryContainer/onSecondaryContainer; error only for errors.
        c.setdefault("container", c.get("accent", c.get("fg", "#000000")))
        c.setdefault("on_container", c.get("on_accent", c.get("fg", "#000000")))
        c.setdefault("error", c.get("accent", c.get("fg", "#000000")))
        c.setdefault("tertiary", c.get("accent", c.get("fg", "#000000")))
        c.setdefault("surface_high", c.get("btn_hover", c.get("btn", c.get("panel", "#000000"))))
        c.setdefault("surface_highest", c.get("btn_hover", c.get("btn", c.get("panel", "#000000"))))
        c.setdefault("secondary", c.get("fg_dim", c.get("fg", "#000000")))
        c.setdefault("on_secondary", c.get("on_accent", c.get("fg", "#000000")))
        c.setdefault("secondary_container", c.get("container", "#000000"))
        c.setdefault("on_secondary_container", c.get("on_container", "#000000"))
        c.setdefault("on_tertiary", c.get("on_accent", c.get("fg", "#000000")))
        c.setdefault("tertiary_container", c.get("container", "#000000"))
        c.setdefault("on_tertiary_container", c.get("on_container", "#000000"))
        c.setdefault("on_error", c.get("on_accent", c.get("fg", "#000000")))
        c.setdefault("error_container", c.get("container", "#000000"))
        c.setdefault("on_error_container", c.get("on_container", "#000000"))
        # Explicit M3 role names for new/updated widgets (exact system
        # values when matugen supplied them, role aliases otherwise).
        for role, legacy in (
                ("primary", "accent"), ("on_primary", "on_accent"),
                ("primary_container", "container"), ("on_primary_container", "on_container"),
                ("background", "frame"), ("on_background", "fg"),
                ("surface", "frame"), ("on_surface", "fg"),
                ("surface_variant", "btn"), ("on_surface_variant", "fg_dim"),
                ("surface_dim", "frame"), ("surface_bright", "surface_highest"),
                ("surface_tint", "accent"),
                ("surface_lowest", "frame"), ("surface_low", "panel"),
                ("surface_container", "btn"),
                ("surface_container_low", "panel"),
                ("surface_container_high", "surface_high"),
                ("surface_container_highest", "surface_highest"),
                ("inverse_surface", "fg"), ("inverse_on_surface", "frame"),
                ("inverse_primary", "container"),
                ("outline", "ring"), ("outline_variant", "sep"),
                ("shadow", "frame"), ("scrim", "frame")):
            c.setdefault(role, c.get(legacy, "#000000"))
        self.c = c
        self.q = {k: QColor(v) for k, v in c.items()}
        extra = extra or {}
        d = {**DESIGN_DEFAULT, **extra.get("design", {})}
        fonts_changed = ((d["font_scale"], d.get("font_display"), d.get("font_body"), d["font_mono"])
                         != (self.d["font_scale"], self.d.get("font_display"),
                             self.d.get("font_body"), self.d["font_mono"]))
        self.d = d
        self.extra_qss = extra.get("qss", "")
        if fonts_changed:
            for fn in (mono_font, ui_font, body_font, display_font, code_font, line_height, wrap_elide):
                getattr(fn, "cache_clear", lambda: None)()  # mono_font is uncached
        self._see_through()

    SURFACES = ("frame", "panel", "btn", "btn_hover", "popup", "surface", "background",
                "surface_dim", "surface_bright", "surface_lowest", "surface_low",
                "surface_container", "surface_container_low", "surface_container_high",
                "surface_container_highest", "surface_high", "surface_highest", "surface_variant")

    def _see_through(self):
        """`ca` / `qa`: the palette with the big background surfaces made see-through by `opacity` (the main
        window's stylesheet and painting use these; dialogs and menus keep the solid `c` / `q`)."""
        self.ca = dict(self.c)
        self.qa = dict(self.q)
        if self.opacity < 0.999:
            for k in self.SURFACES:
                q = QColor(self.q[k])
                q.setAlphaF(self.opacity)
                self.qa[k] = q
                self.ca[k] = f"rgba({q.red()},{q.green()},{q.blue()},{q.alpha()})"

    def set_opacity(self, v: float):
        v = max(0.3, min(1.0, float(v)))
        if abs(v - self.opacity) > 1e-6:
            self.opacity = v
            self._see_through()
            self.opacity_changed.emit()          # NOT `changed`: that one makes every view re-measure and every cache rebuild

    def _colors(self, name: str) -> dict:
        if name == "Expressive":
            return expressive_colors()[0]
        return dict(THEMES.get(name, EXPRESSIVE_DARK))

    def _extra(self, name: str) -> dict:
        if name == "Expressive":
            return expressive_colors(fresh=False)[1]
        return THEME_EXTRA.get(name, {})

    def follows_system(self) -> bool:
        """Does the current theme take its colours from the desktop (so a palette change must re-read them)?"""
        return self.name == "Expressive"

    def init(self, name: str):
        """Pick the start-up theme (call once QApplication exists)."""
        self.name = name if name in THEME_NAMES else DEFAULT_THEME
        self._apply(self._colors(self.name), self._extra(self.name))
        if self.name == "Expressive":
            self._watch_accent()

    def _watch_accent(self):
        """The accent colour comes from the desktop portal, which can be slow: use the remembered one now, ask again in
        the background, and repaint when the answer differs."""
        if not hasattr(self, "_accent_bridge"):
            from PyQt6.QtCore import QObject, pyqtSignal

            class _Bridge(QObject):
                changed = pyqtSignal()
            self._accent_bridge = _Bridge()
            self._accent_bridge.changed.connect(self._accent_changed)       # queued onto the GUI thread
            syscolor.on_change(self._accent_bridge.changed.emit)
        syscolor.refresh_async()

    def _accent_changed(self):
        if self.name == "Expressive":
            new, extra = expressive_colors()
            if new != self.c or extra.get("qss") != self.extra_qss:
                self._apply(new, extra)
                self.changed.emit()

    def set(self, name: str):
        if name in THEME_NAMES and name != self.name:
            self.name = name
            self._apply(self._colors(name), self._extra(name))
            self.changed.emit()
            if name == "Expressive":
                self._watch_accent()

    def refresh_system(self):
        """Re-read the desktop palette (matugen changed while we run)."""
        if self.name == "Expressive":
            new, extra = expressive_colors()
            if new != self.c or extra.get("qss") != self.extra_qss:
                self._apply(new, extra)
                self.changed.emit()
            self._watch_accent()                     # and ask the desktop again in the background


theme = ThemeState()


def dsn(key: str):
    return theme.d[key]


def R(n: float) -> float:
    """A corner radius, scaled by the theme's roundness."""
    return n * theme.d["radius"]


def mono_families() -> list:
    fams = [f.strip() for f in str(theme.d["font_mono"]).split(",") if f.strip()]   # a theme may list several faces
    return fams + FONT_MONO


def solid(key: str) -> QColor:
    """A palette colour that never becomes see-through (Quick Look, dialogs)."""
    return QColor(theme.q[key])


def col(key: str) -> QColor:
    return QColor(theme.qa[key])                 # the see-through version (Settings ▸ Window opacity) for big surfaces


def soft_sel() -> bool:
    """Explorer-style selection: a pale tint of the accent with the normal text colour, instead of a solid accent fill."""
    return theme.d["soft_sel"] >= 1


def sel_fill(bg: QColor | None = None) -> QColor:
    """Fill of a selected file / row. Solid accent normally; with `soft_sel` a light tint of it over `bg` (default: file area)."""
    if not soft_sel():
        return col("accent")
    cont = theme.q.get("container")
    if cont is not None:
        return QColor(cont)
    return mix(bg if bg is not None else theme.q["panel"], theme.q["accent"], 0.2)


def sel_text() -> QColor:
    if soft_sel() and "on_container" in theme.q:
        return col("on_container")
    return col("fg") if soft_sel() else col("on_accent")


def hover_fill() -> QColor:
    """Hover fill of a file tile: a faint accent tint with `soft_sel`, otherwise the button hover colour."""
    return mix(theme.q["panel"], theme.q["fg"], 0.08) if soft_sel() else col("btn_hover")  # M3 hover state layer: onSurface 8%


def mix(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
        int(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


def _lum(c: QColor) -> float:
    def f(v):
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(c.red()) + 0.7152 * f(c.green()) + 0.0722 * f(c.blue())


def _contrast(a: QColor, b: QColor) -> float:
    la, lb = _lum(a), _lum(b)
    if la < lb:
        la, lb = lb, la
    return (la + 0.05) / (lb + 0.05)


def _readable(fg: QColor, bg: QColor, minimum: float = 4.0) -> QColor:
    """`fg` if it is legible on `bg`, otherwise black/white (whichever reads better)."""
    if _contrast(fg, bg) >= minimum:
        return QColor(fg)
    black, white = QColor(0, 0, 0), QColor(255, 255, 255)
    return black if _contrast(black, bg) >= _contrast(white, bg) else white


def system_colors() -> dict:
    """Build the whole UI palette from the current Qt (= system) palette."""
    pal = QGuiApplication.palette()
    A, R = QPalette.ColorGroup.Active, QPalette.ColorRole
    win, base = pal.color(A, R.Window), pal.color(A, R.Base)
    accent = pal.color(A, R.Highlight)
    if hasattr(R, "Accent"):          # Qt >= 6.6 may carry a dedicated accent colour
        alt = pal.color(A, R.Accent)
        if accent.saturation() < 40 and alt.saturation() > accent.saturation():
            accent = alt
    dark = win.lightness() < 128
    panel = base
    if abs(panel.lightness() - win.lightness()) < 10:   # keep the file area distinct
        panel = mix(win, QColor(0, 0, 0) if dark else QColor(255, 255, 255), 0.3)
    fg = _readable(pal.color(A, R.WindowText), win)
    fg = _readable(fg, panel)
    on_accent = _readable(pal.color(A, R.HighlightedText), accent)
    return dict(
        frame=win.name(),
        panel=panel.name(),
        ring=mix(panel, accent, 0.6).name(),
        btn=panel.name(),
        btn_hover=mix(panel, fg, 0.14).name(),
        fg=fg.name(),
        fg_dim=mix(fg, win, 0.4).name(),
        accent=accent.name(),
        on_accent=on_accent.name(),
        popup=mix(win, fg, 0.07).name(),
        popup_fg=fg.name(),
        sep=mix(win, fg, 0.3).name(),
        side_hover=mix(win, fg, 0.1).name(),
        glyph=fg.name(),
    )


_expressive_cache: tuple | None = None


def expressive_colors(fresh: bool = True) -> tuple:
    """(colours, extra) of the dynamic "Expressive" theme: the matugen / ii
    palette when one exists (roles mapped 1:1), else the built-in purple
    expressive preset in the desktop's light/dark mode."""
    global _expressive_cache
    if fresh or _expressive_cache is None:
        pal = syscolor.flux_palette()
        if pal:
            dark = pal.get("_dark")
            if dark is None:
                dark = QGuiApplication.palette().color(
                    QPalette.ColorGroup.Active, QPalette.ColorRole.Window).lightness() < 128
            base = dict(EXPRESSIVE_DARK if dark else EXPRESSIVE_LIGHT)
            g = lambda k, fb: pal.get(k, fb)          # noqa: E731
            base.update(
                frame=g("surface", g("background", base["frame"])), panel=g("surfaceContainerLow", g("surfaceContainer", base["panel"])),
                ring=g("outline", g("outlineVariant", base["ring"])), btn=g("surfaceContainer", base["btn"]),
                btn_hover=g("surfaceContainerHigh", g("surfaceContainerHighest", base["btn_hover"])),
                fg=g("onSurface", base["fg"]), fg_dim=g("onSurfaceVariant", base["fg_dim"]),
                accent=g("primary", base["accent"]), on_accent=g("onPrimary", base["on_accent"]),
                popup=g("surfaceContainer", base["popup"]),
                popup_fg=g("onSurface", base["popup_fg"]), sep=g("outlineVariant", base["sep"]),
                side_hover=g("surfaceContainerHigh", base["side_hover"]),
                glyph=g("onSurfaceVariant", base["glyph"]),
                container=g("primaryContainer", base["container"]),
                on_container=g("onPrimaryContainer", base["on_container"]),
                error=g("error", base["error"]), on_error=g("onError", base["on_error"]),
                error_container=g("errorContainer", base["error_container"]),
                on_error_container=g("onErrorContainer", base["on_error_container"]),
                secondary=g("secondary", base["secondary"]),
                on_secondary=g("onSecondary", base["on_secondary"]),
                secondary_container=g("secondaryContainer", base["secondary_container"]),
                on_secondary_container=g("onSecondaryContainer", base["on_secondary_container"]),
                tertiary=g("tertiary", base["tertiary"]),
                on_tertiary=g("onTertiary", base["on_tertiary"]),
                tertiary_container=g("tertiaryContainer", base["tertiary_container"]),
                on_tertiary_container=g("onTertiaryContainer", base["on_tertiary_container"]),
                surface_high=g("surfaceContainerHigh", base["surface_high"]),
                surface_highest=g("surfaceContainerHighest", base["surface_highest"]))
            # No colour mixing (3.3.0): system roles are distributed
            # exactly as Material specifies.  Carry every role matugen
            # supplied through under its snake_case name so widgets can
            # ask for e.g. col("surface_container") / col("on_error").
            for camel, value in pal.items():
                if camel.startswith("_"):
                    continue
                snake = re.sub(r"(?<!^)(?=[A-Z])", "_", camel).lower()
                base[snake] = value
            base["surface_lowest"] = g("surfaceContainerLowest", base["frame"])
            base["surface_low"] = g("surfaceContainerLow", base["panel"])
            base["surface_container"] = g("surfaceContainer", base["btn"])
            _expressive_cache = (base, _expressive_extra(base))
        else:
            light = QGuiApplication.palette().color(
                QPalette.ColorGroup.Active, QPalette.ColorRole.Window).lightness() >= 128
            base = dict(EXPRESSIVE_LIGHT if light else EXPRESSIVE_DARK)
            _expressive_cache = (base, _expressive_extra(base))
    return _expressive_cache


# ── user themes: written by an AI from a prompt this app builds ─────────────
THEME_KEYS = ("frame", "panel", "ring", "btn", "btn_hover", "fg", "fg_dim", "accent", "on_accent",
              "popup", "popup_fg", "sep", "side_hover", "glyph")
BUILTIN_THEME_NAMES = list(THEME_NAMES)


def _families(key: str, fallback: list) -> list:
    fams = [f.strip() for f in str(theme.d.get(key, "")).split(",") if f.strip()]
    return fams + [f for f in fallback if f not in fams]


@lru_cache(maxsize=128)
def body_font(px: int, weight: int = 300) -> QFont:
    """Body text: Outfit (bundled), like Flux.  A theme may override the family."""
    f = QFont()
    f.setFamilies(_families("font_body", ["Outfit", "Inter", "Noto Sans", "DejaVu Sans", "sans-serif"]))
    f.setPixelSize(max(7, round(px * theme.d["font_scale"])))
    f.setWeight(QFont.Weight(weight))
    return f


@lru_cache(maxsize=128)
def display_font(px: int, weight: int = 600) -> QFont:
    """Headings: Fredoka DemiBold (bundled), like Flux."""
    f = QFont()
    f.setFamilies(_families("font_display", ["Fredoka", "Outfit", "sans-serif"]))
    f.setPixelSize(max(7, round(px * theme.d["font_scale"])))
    f.setWeight(QFont.Weight(weight))
    return f


@lru_cache(maxsize=64)
def code_font(px: int, bold=False) -> QFont:
    """Real monospace, for code / terminal-ish text only."""
    f = QFont()
    f.setFamilies(mono_families())
    f.setStyleHint(QFont.StyleHint.Monospace)
    f.setPixelSize(max(7, round(px * theme.d["font_scale"])))
    f.setBold(bold)
    return f


def mono_font(px: int, bold=False) -> QFont:
    """Legacy name: this used to be (ab)used as the main UI font.  It is the
    body font now; code that truly wants monospace uses code_font()."""
    return body_font(px, 500 if bold else 300)


@lru_cache(maxsize=128)
def ui_font(px: int, weight: int = 300) -> QFont:
    return body_font(px, weight)


@lru_cache(maxsize=64)
def line_height(px: int) -> int:
    return QFontMetrics(body_font(px)).height()


def build_qss() -> str:
    c = theme.ca
    fam = [f for f in mono_families() if f != "monospace"]
    mono = ", ".join(f'"{f}"' for f in fam) + ", monospace"
    body = ", ".join(f'"{f}"' for f in _families("font_body", ["Outfit", "Inter", "Noto Sans", "sans-serif"]))
    disp = ", ".join(f'"{f}"' for f in _families("font_display", ["Fredoka", "Outfit", "sans-serif"]))
    r = lambda n: max(0, round(n * theme.d["radius"]))          # noqa: E731
    fs = lambda n: max(7, round(n * theme.d["font_scale"]))     # noqa: E731
    sw = theme.d["scroll_w"]
    pb = theme.d["panel_border"]
    pb_css = f"{pb}px solid {c['ring']}" if pb else "none"
    base = f"""
    QMainWindow, QDialog {{ background:{c['frame']}; }}
    QLabel {{ color:{c['fg']}; background:transparent; font-family:{body}; }}
    QPushButton {{ font-family:{body}; }}
    QDialog QPushButton {{ background:{c['btn_hover']}; color:{c['fg']}; border:none;
        border-radius:{r(14)}px; padding:6px 18px; min-height:28px; font-weight:500; }}
    QDialog QPushButton:hover {{ background:{c['accent']}; color:{c['on_accent']}; }}
    QMenu {{ font-family:{body}; }}
    QFrame#panel {{ background:{c['panel']}; border:{pb_css}; border-radius:{r(28)}px; }}
    QFrame#group {{ background:{c['btn']}; border:none; border-radius:{r(24)}px; }}
    QLineEdit#path {{ background:{c['btn']}; color:{c['fg']}; border:none; border-radius:{r(22)}px;
                     padding:0 16px; font-family:{body}; font-size:{fs(13)}px;
                     selection-background-color:{c['accent']}; selection-color:{c['on_accent']}; }}
    QLineEdit {{ background:{c['btn']}; color:{c['fg']}; border:none;
                border-radius:{r(16)}px; padding:2px 14px; selection-background-color:{c['accent']};
                selection-color:{c['on_accent']}; }}
    QLineEdit:focus {{ background:{c['btn_hover']}; }}
    QListView, QTreeView {{ background:transparent; border:none; outline:0;
                           font-family:{body}; font-size:{fs(13)}px; color:{c['fg']}; }}
    QTreeView::item {{ padding:6px 6px; color:{c['fg']}; }}
    QTreeView::item:hover {{ background:transparent; }}
    QTreeView::item:selected {{ background:transparent; color:{c['on_container']}; }}
    QHeaderView {{ background:transparent; }}
    QHeaderView::section {{ background:transparent; color:{c['fg_dim']}; border:none;
                           padding:6px 10px; font-family:{body}; font-size:{fs(12)}px; font-weight:500; }}
    QScrollBar:vertical {{ background:transparent; width:{sw}px; margin:2px 1px; }}
    QScrollBar::handle:vertical {{ background:{c['sep']}; border-radius:{r(3)}px; min-height:28px; }}
    QScrollBar::handle:vertical:hover, QScrollBar::handle:vertical:pressed {{ background:{c['accent']}; }}
    QScrollBar:horizontal {{ background:transparent; height:{sw}px; margin:1px 2px; }}
    QScrollBar::handle:horizontal {{ background:{c['sep']}; border-radius:{r(3)}px; min-width:28px; }}
    QScrollBar::handle:horizontal:hover, QScrollBar::handle:horizontal:pressed {{ background:{c['accent']}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width:0; height:0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background:transparent; }}
    QMenu {{ background:{c['popup']}; color:{c['popup_fg']}; border:none; border-radius:{r(24)}px; padding:6px; }}
    QMenu::item {{ padding:7px 16px 7px 10px; border-radius:{r(14)}px; margin:1px 0; min-height:22px; }}
    QMenu::item:selected {{ background:{c['primary_container']}; color:{c['on_primary_container']}; }}
    QMenu::item:disabled {{ color:{c['fg_dim']}; }}
    QMenu::separator {{ height:7px; background:transparent; margin:2px 12px; }}
    QMenu::icon {{ padding-left:5px; }}
    QPlainTextEdit {{ background:{c['btn']}; color:{c['fg']}; border:none; border-radius:{r(16)}px;
                     font-family:{mono}; font-size:{fs(11)}px; padding:5px; }}
    QSlider::groove:horizontal {{ height:8px; background:{c['frame']}; border-radius:{r(4)}px; }}
    QSlider::sub-page:horizontal {{ background:{c['accent']}; border-radius:{r(4)}px; }}
    QSlider::handle:horizontal {{ background:{c['accent']}; width:6px; height:24px;
                                  margin:-8px 0; border-radius:{r(3)}px; }}
    QLineEdit#path[searching="true"] {{ background:{c['btn_hover']}; }}
    QLineEdit#path[inactive="true"] {{ color:{c['fg_dim']}; }}
    QLineEdit#path[crumbs="true"] {{ color:transparent; selection-color:transparent; selection-background-color:transparent; }}
    QListView#suggest {{ background:transparent; border:none; outline:0; }}
    QLabel#status {{ color:{c['fg_dim']}; font-family:{body}; font-size:{fs(11)}px; padding:0 6px; }}
    QLabel#thead {{ font-family:{disp}; font-size:{fs(30)}px; font-weight:600; }}
    QLabel#ttitle {{ font-family:{disp}; font-size:{fs(23)}px; font-weight:600; }}
    QLabel#tcat {{ font-family:{disp}; font-size:{fs(17)}px; font-weight:600; padding-top:6px; }}
    QLabel#tchip {{ background:{c['secondary_container']}; color:{c['on_secondary_container']};
        border:none; border-radius:10px; padding:2px 10px; font-size:{fs(11)}px; font-weight:500; }}
    QLabel#tsub {{ color:{c['fg_dim']}; font-size:{fs(12)}px; }}
    QLabel#thint {{ color:{c['fg_dim']}; font-size:{fs(11)}px; }}
    QLabel#tsec {{ color:{c['fg_dim']}; font-family:{body}; font-size:{fs(11)}px; font-weight:500; letter-spacing:1px; }}
    QLabel#tlabel {{ font-family:{body}; font-size:{fs(12)}px; }}
    QLabel#twarn {{ background:{c['btn']}; border:none; border-radius:{r(10)}px; padding:8px 12px; }}
    QFrame#twarncard {{ background:{mix(col('error_container'), col('panel'), 0.68).name()}; border:none; border-radius:{r(20)}px; }}
    QLabel#twarntext {{ color:{c['on_error_container']}; font-size:{fs(12)}px; }}
    QLineEdit#tsearch {{ background:{c['btn']}; color:{c['fg']}; border:none;
        border-radius:16px; padding:0 14px; min-height:34px;
        selection-background-color:{c['accent']}; selection-color:{c['on_accent']}; }}
    QLineEdit#tsearch:focus {{ background:{c['btn_hover']}; }}
    QLabel#tthumb {{ background:{c['btn_hover']}; border-radius:{r(12)}px; }}
    QFrame#tcard {{ background:{c['panel']}; border:none; border-radius:{r(24)}px; }}
    QLineEdit#tf, QComboBox#tf {{ background:{c['btn_hover']}; color:{c['fg']}; border:none;
        border-radius:13px; padding:0 12px; min-height:28px; selection-background-color:{c['accent']};
        selection-color:{c['on_accent']}; }}
    QLineEdit#tf:disabled {{ color:{c['fg_dim']}; }}
    QComboBox#tf::drop-down {{ border:none; width:24px; }}
    QComboBox#tf QAbstractItemView {{ background:{c['popup']}; color:{c['popup_fg']}; border:none; outline:0;
        padding:4px; selection-background-color:{c['accent']}; selection-color:{c['on_accent']}; }}
    QListWidget#tflist {{ background:{c['btn_hover']}; color:{c['fg']}; border:none; border-radius:{r(14)}px;
        padding:4px; outline:0; font-family:{mono}; font-size:{fs(12)}px; }}
    QListWidget#tflist::item {{ padding:4px 8px; border-radius:{r(10)}px; }}
    QListWidget#tflist::item:selected {{ background:{c['primary_container']}; color:{c['on_primary_container']}; }}
    QPlainTextEdit#tlog {{ background:{c['panel']}; border:none; border-radius:{r(18)}px; padding:8px 10px; }}
    QProgressBar#tprog {{ background:{c['btn']}; border:none; border-radius:{r(5)}px; }}
    QProgressBar#tprog::chunk {{ background:{c['accent']}; border-radius:{r(5)}px; }}
    QPushButton#tbtn:checked {{ background:{c['accent']}; color:{c['on_accent']}; }}
    QLabel#qlname {{ font-family:{disp}; font-size:{fs(20)}px; font-weight:600; }}
    QScrollArea#qlscroll {{ background:{theme.c['panel']}; border:none; border-radius:20px; }}
    QScrollArea#qlscroll > QWidget > QWidget {{ background:{theme.c['panel']}; }}
    QPlainTextEdit#qltext {{ background:{c.get('surface_low', theme.c['btn_hover'])}; color:{c['fg']}; border:none; border-radius:{r(16)}px; padding:10px 14px; selection-background-color:{c['primary_container']}; selection-color:{c['on_primary_container']}; }}
    QPlainTextEdit#tedit {{ background:{c['btn_hover']}; color:{c['fg']}; border:none; border-radius:{r(14)}px; padding:8px; }}
    QPushButton#trun {{ background:{c['accent']}; color:{c['on_accent']}; border:none; border-radius:17px;
        padding:0 24px; min-height:36px; font-weight:500; }}
    QPushButton#trun:hover {{ background:{c['primary_container']}; color:{c['on_primary_container']}; }}
    QPushButton#trun:focus, QPushButton#tbtn:focus {{ border:2px solid {c['accent']}; }}
    QPushButton#trun:disabled {{ background:{c['btn_hover']}; color:{c['fg_dim']}; }}
    QPushButton#tbtn {{ background:{c['secondary_container']}; color:{c['on_secondary_container']};
        border:none; border-radius:15px; padding:0 14px; min-height:32px; }}
    QPushButton#tbtn:hover {{ background:{c['surface_highest']}; color:{c['fg']}; }}
    QPushButton#tbtn:disabled {{ color:{c['fg_dim']}; }}
    QScrollArea#tscroll QScrollBar::handle:vertical {{ background:{c['btn_hover']}; }}
    QScrollArea#tscroll QScrollBar::handle:vertical:hover {{ background:{c['accent']}; }}
    """
    base += "\n    QMainWindow { background:transparent; }      /* the window paints its own background (FileManager.paintEvent) */\n"
    base += f"\n    QDialog {{ background:{c['frame']}; }}\n"          # dialogs follow window opacity (Flux: wallpaper shows through)
    if theme.d["alpha"] < 0.999:                       # a see-through ("glass") theme: big surfaces get alpha
        a = theme.d["alpha"] * theme.opacity

        def rgba(key, alpha):
            q = theme.q[key]
            return f"rgba({q.red()},{q.green()},{q.blue()},{round(max(0.0, min(1.0, alpha)) * 255)})"
        # like macOS: the window and the sidebar are glass, the file area is (almost) solid so text stays readable
        base += f"""
    QFrame#panel {{ background:{rgba('panel', 1 - (1 - a) * 0.25)}; }}
    QFrame#group {{ background:{rgba('frame', a)}; }}
    """
    extra = theme.extra_qss
    if extra:                                       # size-aware radii: a pill stays a pill when the toolbar is made smaller
        th = theme.d["tool_h"]
        extra = (extra.replace("@PILL@", f"{th // 2}px").replace("@GROUP@", f"{(th + 8) // 2}px")
                 .replace("@FIELD@", f"{max(4, th // 2 - 2)}px")
                 .replace("@PANEL@", f"{round(28 * theme.d['radius'])}px")
                 .replace("@CARD@", f"{round(24 * theme.d['radius'])}px"))
    out = base + ("\n" + extra + "\n" if extra else "")
    if True:
        # Selected / pointed-at rows are drawn as one rounded pill BEHIND the items (FileTreeView.drawRow), so
        # the items themselves must not paint a background - not even the ones a theme's own rules ask for (these come last).
        out += (f"\nQTreeView::item:hover {{ background: transparent; }}\n"
                f"QTreeView::item:selected {{ background: transparent; color: {sel_text().name()}; }}\n")
    return out


_TAR_EXT = (".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst", ".tar.lz", ".tar.lzma", ".tar.z")


def split_ext(name: str) -> tuple[str, str]:
    """"report.final.pdf" -> ("report.final", ".pdf"); "a.tar.gz" -> ("a", ".tar.gz"); ".bashrc" / "Makefile" -> (name, "")."""
    low = name.lower()
    for t in _TAR_EXT:
        if low.endswith(t) and len(name) > len(t):
            return name[:-len(t)], name[-len(t):]
    dot = name.rfind(".")
    if dot <= 0 or dot == len(name) - 1 or len(name) - dot > 12:
        return name, ""
    return name[:dot], name[dot:]


def elide_keep_ext(text: str, fm, width: float) -> str:
    """Shorten `text` to `width` pixels WITHOUT ever cutting the extension: the end of the NAME becomes "…" and the
    ".jpg" after it stays, however long the name is.  `fm` is a QFontMetrics / QFontMetricsF."""
    if fm.horizontalAdvance(text) <= width:
        return text
    stem, ext = split_ext(text)
    if not ext:
        return fm.elidedText(text, Qt.TextElideMode.ElideRight, width)
    ew = fm.horizontalAdvance(ext)
    if ew >= width * 0.7:                                    # the extension alone nearly fills the line
        return fm.elidedText(text, Qt.TextElideMode.ElideMiddle, width)
    return fm.elidedText(stem, Qt.TextElideMode.ElideRight, width - ew) + ext


def _wrap_spans(text: str, font: QFont, width: int) -> list:
    lay = QTextLayout(text, font)
    opt = QTextOption()
    opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    opt.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    lay.setTextOption(opt)
    lay.beginLayout()
    spans = []
    while True:
        line = lay.createLine()
        if not line.isValid():
            break
        line.setLineWidth(width)
        spans.append((line.textStart(), line.textLength()))
    lay.endLayout()
    return spans


@lru_cache(maxsize=4096)
def wrap_elide(text: str, px: int, width: int, max_lines: int) -> tuple:
    """Wrap a file name into at most `max_lines` lines for a grid tile.

    Long release-style names keep their distinguishing parts: the title and
    the episode token (S01E04 / E03) survive, the middle (quality/source/
    subtitle tags) is elided, and the extension always stays:
    "Chainsaw.Man.S01E04" / "720p….mkv".  RTL names wrap as logical text;
    the painter centres each line, so Persian names stay readable."""
    font = body_font(px, 500)  # file names: thin Outfit, never chunky (ii-tools type)
    fm = QFontMetrics(font)
    spans = _wrap_spans(text, font, width)
    lines = [text[a:a + n].strip() for a, n in spans]
    import re as _re0
    _long_ep = len(text) > 24 and _re0.search(r"(?i)(S\d{1,2}E\d{1,3}|E\d{1,3})(?=[._\- ]|$)", text)
    if not _long_ep and len(lines) <= max_lines and all(fm.horizontalAdvance(x) <= width for x in lines):
        return tuple(lines)
    stem, ext = split_ext(text)
    if max_lines >= 2:
        import re as _re
        ep = _re.search(r"(?i)(S\d{1,2}E\d{1,3}|E\d{1,3})(?=[._\- ]|$)", stem)
        if ep:
            head = stem[:ep.end()].strip("._- ")
            rest = stem[ep.end():].strip("._- ")
            quality = _re.search(r"(?i)\b(2160p|1080p|720p|480p|4K)\b", rest)
            tail = ((quality.group(1) + "…") if quality else "…") + ext
            if fm.horizontalAdvance(head) > width:
                # keep the episode token whole; elide the title before it
                ep_tok = ep.group(1)
                title = stem[:ep.start()].strip("._- ")
                room = width - fm.horizontalAdvance(ep_tok) - fm.horizontalAdvance(".")
                title = fm.elidedText(title, Qt.TextElideMode.ElideRight, max(10, room))
                head = title + "." + ep_tok if title else ep_tok
            if head and fm.horizontalAdvance(head) <= width and fm.horizontalAdvance(tail) <= width:
                return (head, tail)
        # generic: line 1 = start, line 2 = "…" + end of stem + ext
        first = fm.elidedText(stem, Qt.TextElideMode.ElideRight, width)
        # take as much of the start as fits one line (no ellipsis on line 1)
        lo = 0
        for i in range(1, len(stem) + 1):
            if fm.horizontalAdvance(stem[:i]) <= width:
                lo = i
            else:
                break
        first = stem[:lo].rstrip("._- ")
        tail_src = stem[lo:]
        second = "…" + fm.elidedText(tail_src, Qt.TextElideMode.ElideLeft,
                                     max(10, width - fm.horizontalAdvance("…" + ext))) + ext \
            if tail_src else ext
        if first and fm.horizontalAdvance(second) <= width + 2:
            return (first, second)
    out = lines[:max_lines]
    if out:
        out[-1] = elide_keep_ext(text[spans[max_lines - 1][0]:], fm, width)
    return tuple(out)
