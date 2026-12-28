"""Material 3 Expressive shape + motion primitives, painted with QPainter.

The reference look is not "rounded rectangles": it is a shape system —
cookies (scalloped discs), squircles, arches, pills with mixed corner radii,
connected button groups, wavy progress, and selection that morphs shape.
This module is the single place those shapes are defined so every screen
(main window, sidebar, tiles, menus, Quick Look, settings) speaks the same
language.  Everything here is pure geometry: no theme imports, no state.
"""
from __future__ import annotations

import math

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen

# ── shape / corner tokens (M3 Expressive corner scale, desktop-tuned) ───────
R_XS, R_S, R_M, R_L, R_XL, R_XXL = 6.0, 10.0, 14.0, 20.0, 28.0, 36.0
# motion: expressive spatial springs approximated with easing + durations
DUR_FAST, DUR_MED, DUR_SLOW = 150, 280, 450


def corner_path(rect: QRectF, tl: float, tr: float, br: float, bl: float) -> QPainterPath:
    """Rectangle with a separate radius per corner (connected groups, segmented lists)."""
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    tl, tr, br, bl = (max(0.0, min(float(v), h / 2, w / 2)) for v in (tl, tr, br, bl))
    path = QPainterPath()
    path.moveTo(x + tl, y)
    path.lineTo(x + w - tr, y)
    if tr:
        path.arcTo(x + w - 2 * tr, y, 2 * tr, 2 * tr, 90, -90)
    path.lineTo(x + w, y + h - br)
    if br:
        path.arcTo(x + w - 2 * br, y + h - 2 * br, 2 * br, 2 * br, 0, -90)
    path.lineTo(x + bl, y + h)
    if bl:
        path.arcTo(x, y + h - 2 * bl, 2 * bl, 2 * bl, 270, -90)
    path.lineTo(x, y + tl)
    if tl:
        path.arcTo(x, y, 2 * tl, 2 * tl, 180, -90)
    path.closeSubpath()
    return path


def squircle_path(rect: QRectF, power: float = 4.2) -> QPainterPath:
    """Superellipse — the M3 'squircle' used for FABs, icon containers, badges."""
    cx, cy = rect.center().x(), rect.center().y()
    a, b = rect.width() / 2, rect.height() / 2
    path = QPainterPath()
    steps = 48
    for i in range(steps + 1):
        t = 2 * math.pi * i / steps
        c, s = math.cos(t), math.sin(t)
        x = cx + a * math.copysign(abs(c) ** (2 / power), c)
        y = cy + b * math.copysign(abs(s) ** (2 / power), s)
        if i == 0:
            path.moveTo(x, y)
        else:
            path.lineTo(x, y)
    path.closeSubpath()
    return path


def cookie_path(rect: QRectF, lobes: int = 9, depth: float = 0.055, phase: float = 0.0) -> QPainterPath:
    """Scalloped 'cookie' disc — the signature M3 Expressive shape.

    Radius modulated by a cosine with `lobes` bumps; `phase` rotates it so a
    cookie can slowly turn (loading / breathing) without changing size.
    """
    cx, cy = rect.center().x(), rect.center().y()
    r = min(rect.width(), rect.height()) / 2
    path = QPainterPath()
    steps = lobes * 16
    for i in range(steps + 1):
        t = 2 * math.pi * i / steps
        rr = r * (1.0 - depth + depth * math.cos(lobes * (t + phase)))
        x, y = cx + rr * math.cos(t), cy + rr * math.sin(t)
        if i == 0:
            path.moveTo(x, y)
        else:
            path.lineTo(x, y)
    path.closeSubpath()
    return path


def arch_path(rect: QRectF) -> QPainterPath:
    """Arch: fully round top, soft bottom corners (preview / media cards)."""
    r = rect.width() / 2
    return corner_path(rect, r, r, R_L, R_L)


def pill_path(rect: QRectF) -> QPainterPath:
    r = min(rect.width(), rect.height()) / 2
    return corner_path(rect, r, r, r, r)


def fill(p: QPainter, path: QPainterPath, color: QColor) -> None:
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawPath(path)
    p.restore()


def wavy_path(x0: float, x1: float, cy: float, amp: float = 2.6, wavelength: float = 22.0,
              phase: float = 0.0) -> QPainterPath:
    """The M3 Expressive wavy progress line (active track)."""
    path = QPainterPath()
    if x1 <= x0:
        return path
    steps = max(8, int((x1 - x0) / 3))
    for i in range(steps + 1):
        x = x0 + (x1 - x0) * i / steps
        y = cy + amp * math.sin(2 * math.pi * (x - x0) / wavelength + phase)
        if i == 0:
            path.moveTo(x, y)
        else:
            path.lineTo(x, y)
    return path


def draw_wavy_progress(p: QPainter, rect: QRectF, frac: float, active: QColor,
                       track: QColor, phase: float = 0.0, width: float = 5.0) -> None:
    """Wavy active portion + straight remainder with a gap, stop dot at the end.

    Exactly the expressive progress indicator from the references: the part
    already done waves, the rest is a quiet straight track.
    """
    frac = max(0.0, min(1.0, float(frac)))
    cy = rect.center().y()
    x0, x1 = rect.left() + width / 2, rect.right() - width / 2
    split = x0 + (x1 - x0) * frac
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if frac < 1.0:                                   # remaining track
        p.setPen(QPen(track, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(min(split + 7, x1), cy), QPointF(x1, cy))
        p.setPen(Qt.PenStyle.NoPen)                  # stop indicator dot
        p.setBrush(track)
        p.drawEllipse(QPointF(x1, cy), width / 2, width / 2)
    if frac > 0.0:                                   # wavy active part
        amp = 2.6 if frac < 1.0 else 0.0             # settles flat when complete
        p.setPen(QPen(active, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        if amp:
            p.drawPath(wavy_path(x0, split, cy, amp=amp, phase=phase))
        else:
            p.drawLine(QPointF(x0, cy), QPointF(split, cy))
    p.restore()


def draw_cookie_badge(p: QPainter, rect: QRectF, bg: QColor, phase: float = 0.0) -> None:
    fill(p, cookie_path(rect, lobes=8, depth=0.07, phase=phase), bg)
