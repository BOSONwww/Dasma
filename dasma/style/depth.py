"""Depth: soft shadows, a lit top edge and a gentle gradient for the things you point at and select.

Contains: plate() - a ready-to-draw picture of a raised rounded shape (shadow + gradient body + 1 px lit edge) in one of
the kinds "sel" (selected), "hov" (pointed at), "card" (a panel: shadow only), "thumb" (a picture: small shadow only), "row" / "rowhov" (a list row); strength() - the theme's `depth` number.
How it works: the picture is made ONCE per size / colour / strength and kept (ByteCache); drawing it costs the same as
drawing a pixmap, so depth adds nothing noticeable to scrolling.  Strength 0 = flat (the old look); it comes from the
theme's design (`depth`, Settings > Appearance > Depth), so every theme can have its own.
Send this file for: how the shadows / highlights are drawn.
"""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

from dasma.files.bytecache import ByteCache
from dasma.style.theme import theme

_cache = ByteCache(6 * 1024 * 1024)
theme.changed.connect(_cache.clear)


def strength() -> float:
    return float(theme.d.get("depth", 0.0))


def _shade(c: QColor, dl: float) -> QColor:
    """`c` made lighter (dl > 0) or darker (dl < 0) by dl of lightness - works for any colour, light or dark."""
    h, s, l, a = c.hslHueF(), c.hslSaturationF(), c.lightnessF(), c.alphaF()
    out = QColor()
    out.setHslF(max(0.0, h), s, max(0.0, min(1.0, l + dl)), a)
    return out


def margin(kind: str, d: float) -> int:
    """Room the shadow needs around the shape (the caller draws the plate this far up and left)."""
    return int(round({"sel": 7, "hov": 5, "card": 10, "thumb": 6, "row": 5, "rowhov": 4}.get(kind, 6) * (0.6 + 0.4 * d)))


def plate(kind: str, w: float, h: float, dpr: float, radius: float, fill: QColor, border: QColor, d: float):
    """(pixmap, margin): the raised shape fills the middle w x h, the shadow reaches `margin` px around it."""
    m = margin(kind, d)
    key = (kind, round(w, 1), round(h, 1), round(dpr, 2), round(radius, 1), fill.rgba(), border.rgba(), round(d, 2))
    hit = _cache.get(key)
    if hit is not None:
        return hit, m
    img = QImage(max(1, int((w + 2 * m) * dpr + 0.5)), max(1, int((h + 2 * m) * dpr + 0.5)),
                 QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    body = QRectF(m, m, w, h)
    soft = kind in ("hov", "rowhov")
    dy = (1.0 if soft else 2.2) * d                                  # the light comes from above: the shadow falls down
    shadow_only = kind in ("card", "thumb")
    layers = 7 if kind == "card" else 5
    peak = (0.10 if soft else 0.30 if kind == "card" else 0.24 if kind == "thumb" else 0.26) * min(d, 1.5)
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(layers):                                          # concentric rounded rects ~ a blurred shadow
        grow = (layers - 1 - i) * (0.9 if kind == "card" else 0.6 if kind == "thumb" else 0.75) * (0.6 + 0.4 * d)
        a = peak * (i + 1) / (layers * layers) * 2.1
        sh = QColor(theme.q.get("shadow", theme.q["frame"])); sh.setAlpha(max(0, min(255, int(a * 255)))); p.setBrush(sh)
        r = body.adjusted(-grow, -grow + dy, grow, grow + dy)
        p.drawRoundedRect(r, radius + grow, radius + grow)
    if not shadow_only:
        top = _shade(fill, 0.055 * d + (0.02 if soft else 0))
        bot = _shade(fill, -0.045 * d)
        g = QLinearGradient(body.topLeft(), body.bottomLeft())
        g.setColorAt(0.0, top)
        g.setColorAt(1.0, bot)
        edge = QLinearGradient(body.topLeft(), body.bottomLeft())
        edge.setColorAt(0.0, _shade(border, 0.10 * d))               # lit from above: bright top edge, dark bottom edge
        edge.setColorAt(1.0, _shade(border, -0.06 * d))
        p.setPen(QPen(edge, 1.0))
        p.setBrush(g)
        p.drawRoundedRect(body.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        if not soft and h > 12:                                      # a faint inner highlight along the top edge
            hl = QColor(theme.q["fg"]); hl.setAlpha(int(70 * min(d, 1.5)))
            path = QPainterPath()
            path.addRoundedRect(body.adjusted(1.5, 1.5, -1.5, -1.5), max(0.0, radius - 1.5), max(0.0, radius - 1.5))
            p.setClipPath(path)
            lg = QLinearGradient(body.topLeft(), QPointF(body.left(), body.top() + min(10.0, h * 0.4)))
            lg.setColorAt(0.0, hl)
            clear = QColor(theme.q["fg"]); clear.setAlpha(0); lg.setColorAt(1.0, clear)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(lg)
            p.drawRect(QRectF(body.left(), body.top(), w, min(10.0, h * 0.4) + 1.5))
    else:                                                            # a card (panel): the body itself is drawn by the widget;
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)   # cut the middle out so only the shadow stays
        p.setBrush(Qt.GlobalColor.black)
        p.drawRoundedRect(body, radius, radius)
    p.end()
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(dpr)
    _cache.put(key, pm, pm.width() * pm.height() * 4)
    return pm, m
