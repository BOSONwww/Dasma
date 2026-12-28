"""Material 3 Expressive colour maths + extra style sheet.

Contains: palette maths (tone = CIE L*, chroma reduced until the colour fits
sRGB), tonal roles mapped onto this app's colour keys, the expressive design
numbers and qss().  The seed-theme zoo was deleted in 3.0: one expressive
system, colours from matugen or the built-in presets in theme.py.
"""
from __future__ import annotations

import math


DESIGN = {
    "radius": 1.25, "gap": 10, "pad": 14, "sidebar_w": 236, "sidebar_side": "left", "row_h": 44, "tool_h": 44,
    "font_scale": 1.0, "font_display": "Fredoka", "font_body": "Outfit", "font_mono": "",
    "panel_border": 0, "scroll_w": 10, "alpha": 1.0,
    "soft_sel": 1, "sel_bar": 0, "up_btn": 1, "pill": 1, "morph": 1, "seg_side": 1,
    "depth": 0.0,                       # flat tonal surfaces, no borders (M3 Expressive)
}


def _lab_to_rgb(L: float, C: float, h: float) -> list:
    a, b = C * math.cos(math.radians(h)), C * math.sin(math.radians(h))
    fy = (L + 16) / 116
    fx, fz = fy + a / 500, fy - b / 200
    f = lambda t: t ** 3 if t ** 3 > 216 / 24389 else (116 * t - 16) / (24389 / 27)       # noqa: E731
    X, Y, Z = 0.95047 * f(fx), (L / (24389 / 27) if L <= 8 else fy ** 3), 1.08883 * f(fz)
    return [3.2404542 * X - 1.5371385 * Y - 0.4985314 * Z,
            -0.9692660 * X + 1.8760108 * Y + 0.0415560 * Z,
            0.0556434 * X - 0.2040259 * Y + 1.0572252 * Z]


def _enc(v: float) -> float:
    return 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def tone(T: float, C: float, h: float) -> str:
    """Hex colour of tone T (0-100, CIE L*) with hue h and (at most) chroma C."""
    if T >= 100:
        return "#ffffff"
    if T <= 0:
        return "#000000"
    c = C
    while c > 0:
        if all(-0.0005 <= v <= 1.0005 for v in _lab_to_rgb(T, c, h)):
            break
        c -= 0.5
    rgb = _lab_to_rgb(T, max(c, 0.0), h)
    return "#%02x%02x%02x" % tuple(round(max(0.0, min(1.0, _enc(max(v, 0.0)))) * 255) for v in rgb)


def hue_of(hexc: str) -> float:
    r, g, b = [int(hexc[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = lambda v: v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4       # noqa: E731
    r, g, b = lin(r), lin(g), lin(b)
    X, Y, Z = .4124564 * r + .3575761 * g + .1804375 * b, .2126729 * r + .7151522 * g + .0721750 * b, \
        .0193339 * r + .1191920 * g + .9503041 * b
    f = lambda t: t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116     # noqa: E731
    fx, fy, fz = f(X / .95047), f(Y), f(Z / 1.08883)
    return math.degrees(math.atan2(200 * (fy - fz), 500 * (fx - fy))) % 360


def roles(seed: str, light: bool) -> dict:
    """The Material 3 colour roles for a seed colour (tonal palettes: primary 52, secondary 16, tertiary 28, neutrals 5/8)."""
    h = hue_of(seed)
    P = lambda t: tone(t, 52, h)                    # noqa: E731
    S = lambda t: tone(t, 16, h)                    # noqa: E731
    T = lambda t: tone(t, 28, (h + 60) % 360)       # noqa: E731
    N = lambda t: tone(t, 5, h)                     # noqa: E731
    V = lambda t: tone(t, 8, h)                     # noqa: E731
    L = light
    return dict(
        surface=N(98 if L else 6), cont=N(94 if L else 12), low=N(96 if L else 10), high=N(92 if L else 17),
        highest=N(90 if L else 22), on=N(10 if L else 90), onv=V(30 if L else 80), outline=V(50 if L else 60),
        ovar=V(80 if L else 30), pri=P(40 if L else 80), onpri=P(100 if L else 20), pc=P(90 if L else 30),
        onpc=P(10 if L else 90), sc=S(90 if L else 30), onsc=S(10 if L else 90), ter=T(40 if L else 80),
        onter=T(100 if L else 20), tc=T(90 if L else 30), ontc=T(10 if L else 90))


def colors(s: dict) -> dict:
    return {"frame": s["surface"], "panel": s["low"], "ring": s["outline"], "btn": s["cont"], "btn_hover": s["high"],
            "fg": s["on"], "fg_dim": s["onv"], "accent": s["pri"], "on_accent": s["onpri"], "popup": s["cont"],
            "popup_fg": s["on"], "sep": s["ovar"], "side_hover": s["high"], "glyph": s["onv"],
            "container": s["pc"], "on_container": s["onpc"],
            "secondary": s["sc"], "on_secondary": s["onsc"],
            "secondary_container": s["sc"], "on_secondary_container": s["onsc"],
            "tertiary": s["ter"], "on_tertiary": s["onter"],
            "tertiary_container": s["tc"], "on_tertiary_container": s["ontc"],
            "surface_high": s["high"], "surface_highest": s["highest"]}


def qss(s: dict) -> str:
    """Expressive extras: big tonal containers, full-round controls, chunky
    menus with pill items, connected radii.  @PILL@/@GROUP@/@FIELD@/@PANEL@/
    @CARD@ are substituted with size-aware radii in theme.build_qss()."""
    return f"""
QFrame#panel {{ background: {s['surface']}; border: none; border-radius: @PANEL@; }}
QFrame#group {{ background: {s['high']}; border-radius: @GROUP@; }}
QLineEdit#path {{ background: {s['high']}; border: none; border-radius: @PILL@; padding: 0 16px; }}
QLineEdit#path:focus, QLineEdit#path[searching="true"] {{ background: {s['highest']}; border: none; }}
QLineEdit {{ background: {s['high']}; border: none; border-radius: @FIELD@; padding: 1px 14px; }}
QLineEdit:focus {{ background: {s['highest']}; border: none; }}
QMenu {{ background: {s['high']}; border: none; border-radius: 24px; padding: 6px; font-size: 13px; }}
QMenu::item {{ padding: 7px 16px 7px 10px; border-radius: 14px; margin: 1px 0; min-height: 22px; }}
QMenu::item:selected {{ background: {s['pc']}; color: {s['onpc']}; }}
QMenu::separator {{ height: 7px; background: transparent; margin: 2px 12px; }}
QTreeView::item {{ padding: 6px 6px; border-radius: 10px; margin: 1px 6px; }}
QTreeView::item:hover {{ background: {s['high']}; border-radius: 14px; }}
QTreeView::item:selected {{ border-radius: 16px; }}
QHeaderView::section {{ background: transparent; color: {s['onv']}; border: none; padding: 6px 10px; font-weight: 500; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{ background: {s['ovar']}; border-radius: 5px; }}
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {{ background: {s['pri']}; }}
QSlider::groove:horizontal {{ background: {s['sc']}; height: 8px; border-radius: 4px; }}
QSlider::sub-page:horizontal {{ background: {s['pri']}; border-radius: 4px; }}
QSlider::handle:horizontal {{ background: {s['pri']}; width: 6px; height: 24px; margin: -8px 0; border-radius: 3px; }}
QProgressBar#tprog {{ background: {s['sc']}; border: none; border-radius: 8px; }}
QProgressBar#tprog::chunk {{ background: {s['pri']}; border-radius: 8px; }}
QFrame#tcard {{ background: {s['low']}; border: none; border-radius: @CARD@; }}
QPushButton#tbtn {{ background: {s['sc']}; color: {s['onsc']}; border: none; border-radius: 17px; padding: 0 16px; min-height: 36px; font-weight: 500; }}
QPushButton#tbtn:hover {{ background: {s['pc']}; color: {s['onpc']}; border-radius: 12px; }}
QPushButton#trun {{ background: {s['pri']}; color: {s['onpri']}; border: none; border-radius: 19px; padding: 0 22px; min-height: 40px; font-weight: 600; }}
QPushButton#trun:hover {{ border-radius: 12px; }}
QLabel#tsec {{ letter-spacing: 0px; font-weight: 600; }}
"""
