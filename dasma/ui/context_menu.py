"""The right-click menu itself: a Material 3 Expressive QMenu.

Contains: ExpressiveMenu (drop-in for the plain QMenu window.py builds: same
addAction / addMenu / addSeparator / exec calls, but painted as a flat
20-radius tonal panel, circle icon chips, a container pill for the primary
action, error colours for destructive entries, shortcut pills and chevrons;
entries are re-grouped into logical sections separated by space — see
core/contextmenus.classify — and New / Select / Open in / Go fold into
submenus), make_menu(), and build_view_submenu().

3.5.0 deep pass (user: "the context menu must be the best"): hover is a
quiet M3 state layer (not a loud container block), keyboard focus gets the
same fill plus an inset focus ring so mouse and keyboard never look alike,
hovering a separator / header / disabled row or leaving the menu clears the
highlight instead of leaving it stuck, type-ahead jumps by label, Home/End/
PageUp/PageDown work, opening position is clamped/flipped inside the
screen, and row spacing follows Settings > Right-click menu > Menu spacing.
Send this file for: how the context menu looks, focuses and opens.

3.6.0 deep round (see CONTEXT_MENU_RESEARCH.md): keyboard invocation with
first-entry focus, stationary pointer never steals keyboard highlight,
auto-assigned mnemonics (underlined in keyboard modality; letter keys jump
or activate per Settings), submenu delay + safe-triangle steering tuned via
a QProxyStyle over Qt's sloppy-submenu machinery, type-to-filter, optional
frequent-actions copies (split-menu research: copy, never move), and a
performance pass (cached classification/meta/palette/metrics, fade pixmap,
height arithmetic instead of sizeHint).  All behaviour is driven by
Settings > Right-click menu > Behaviour (ctx_* keys, read once per menu).
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass

from PyQt6.QtCore import (QEasingCurve, QPoint, QPointF, QRectF, QSettings, QSize, Qt, QTimer,
                          QVariantAnimation)
from PyQt6.QtGui import (QAction, QColor, QCursor, QFontMetrics, QIcon, QKeySequence, QPainter, QPainterPath, QPen, QPixmap)
from PyQt6.QtWidgets import (QApplication, QGraphicsOpacityEffect, QLabel, QMenu,
                             QProxyStyle, QStyle, QWidgetAction)

from dasma.config import APP_ID
from dasma.core.contextmenus import COLLAPSE, GROUP_RANK, classify, normalize
from dasma.style.icons import mat, mat_icon, tinted
from dasma.style.theme import body_font, col, display_font, mix, theme
from dasma.ui.menuheader import MenuNameHeader

SHADOW = 6           # transparent margin (flat, no shadow — design bar)
PAD = 6              # panel edge -> row pill
RADIUS = 20          # panel corner (M3 menu, matches toolbar popups)
CHIP = 24            # icon chip
TEXT_X = 40          # row left -> label (PAD + chip + gap, from the row rect)


def menu_spacing() -> int:
    """Settings > Right-click menu > Menu spacing: extra vertical padding
    per row, 0 (compact) .. 12 (roomy), default 3 = the old 30px row."""
    try:
        return max(0, min(12, int(str(QSettings(APP_ID, APP_ID).value("ctx_spacing", 3)))))
    except (TypeError, ValueError):
        return 3

@dataclass(frozen=True)
class CtxPrefs:
    """Settings > Right-click menu > Behaviour, read once when a menu is built
    (menus are single-use, so a change applies to the next right-click)."""
    spacing: int = 3
    animation_ms: int = 110
    submenu_delay: int = 150
    safe_triangle: bool = True
    icons: bool = True
    shortcuts: bool = True
    grouping: bool = True
    fold: bool = True
    filter_typing: bool = False
    letter_activate: bool = False
    frequent: bool = False
    opacity: int = 100
    font_px: int = 13
    width: str = "standard"
    highlight_first: bool = False


def ctx_prefs() -> CtxPrefs:
    st = QSettings(APP_ID, APP_ID)

    def _int(key, default, lo, hi):
        try:
            return max(lo, min(hi, int(str(st.value(key, default)))))
        except (TypeError, ValueError):
            return default

    def _bool(key, default):
        return str(st.value(key, "true" if default else "false")).lower() == "true"

    width = str(st.value("ctx_width", "standard"))
    return CtxPrefs(
        spacing=_int("ctx_spacing", 3, 0, 12),
        animation_ms=_int("ctx_animation_ms", 110, 0, 300),
        submenu_delay=_int("ctx_submenu_delay", 150, 0, 600),
        safe_triangle=_bool("ctx_safe_triangle", True),
        icons=_bool("ctx_icons", True),
        shortcuts=_bool("ctx_shortcuts", True),
        grouping=_bool("ctx_grouping", True),
        fold=_bool("ctx_fold", True),
        filter_typing=_bool("ctx_filter_typing", False),
        letter_activate=_bool("ctx_letter_activate", False),
        frequent=_bool("ctx_frequent", False),
        opacity=_int("ctx_opacity", 100, 60, 100),
        font_px=_int("ctx_font_px", 13, 12, 16),
        width=width if width in ("compact", "standard", "wide") else "standard",
        highlight_first=_bool("ctx_highlight_first", False),
    )


class _MenuStyle(QProxyStyle):
    """Tune Qt's own submenu machinery instead of reimplementing it: the
    popup delay and the sloppy (safe-triangle) steering are style hints.
    Defaults in Fusion were 225 ms / sloppy on / 1000 ms close timeout;
    research says ~80-150 ms intent + triangle feels instant (see
    CONTEXT_MENU_RESEARCH.md §2.2)."""

    def __init__(self, delay: int, sloppy: bool):
        super().__init__()
        self._delay = delay
        self._sloppy = sloppy

    def styleHint(self, hint, option=None, widget=None, returnData=None):  # noqa: N802 - Qt name
        if hint == QStyle.StyleHint.SH_Menu_SubMenuPopupDelay:
            return self._delay
        if hint == QStyle.StyleHint.SH_Menu_SloppySubMenus:
            return 1 if self._sloppy else 0
        if hint == QStyle.StyleHint.SH_Menu_SubMenuSloppyCloseTimeout:
            return 1000 if self._sloppy else 0
        return super().styleHint(hint, option, widget, returnData)


_pix_cache: dict = {}
_bg_cache: dict = {}
_dominant_cache: dict = {}
_pal_cache: dict | None = None
_pal_key = None
_metrics_cache: dict = {}
_elide_cache: dict = {}
_label_w_cache: dict = {}


def _pal() -> dict:
    """Palette snapshot: col() was ~98 calls per paint; one dict per theme."""
    global _pal_cache, _pal_key
    key = (theme.name, col("popup").name(), col("accent").name())
    if _pal_cache is None or key != _pal_key:
        _pal_key = key
        _bg_cache.clear()
        _pal_cache = {name: col(name) for name in (
            "popup", "popup_fg", "container", "on_container", "accent", "on_accent",
            "error", "on_error", "error_container", "on_error_container",
            "primary_container", "on_primary_container", "surface_high",
            "surface_highest", "on_surface_variant")}
    return _pal_cache


def _metrics(font) -> QFontMetrics:
    key = (font.family(), font.pixelSize(), font.weight())
    fm = _metrics_cache.get(key)
    if fm is None:
        fm = _metrics_cache[key] = QFontMetrics(font)
    return fm


def _elided(font, label: str, width: int) -> str:
    key = (font.family(), font.pixelSize(), font.weight(), label, width)
    out = _elide_cache.get(key)
    if out is None:
        if len(_elide_cache) > 1024:
            _elide_cache.clear()
        out = _elide_cache[key] = _metrics(font).elidedText(
            label, Qt.TextElideMode.ElideRight, width)
    return out


def _dpr(widget=None) -> float:
    scr = widget.screen() if widget is not None else None
    if scr is None:
        app = QApplication.instance()
        scr = app.primaryScreen() if app is not None else None
    return float(scr.devicePixelRatio()) if scr is not None else 1.0


def _dominant(pm: QPixmap) -> QColor | None:
    """Average opaque colour of a pixmap — tells a one-colour Material glyph
    (safe to re-tint) from a user-chosen per-entry colour in Settings."""
    key = pm.cacheKey()
    if key in _dominant_cache:
        return _dominant_cache[key]
    img = pm.toImage()
    r = g = b = n = 0
    step = max(1, img.width() // 16)
    for y in range(0, img.height(), step):
        for x in range(0, img.width(), step):
            c = img.pixelColor(x, y)
            if c.alpha() > 180:
                r += c.red(); g += c.green(); b += c.blue(); n += 1
    out = QColor(r // n, g // n, b // n) if n else None
    if len(_dominant_cache) > 256:
        _dominant_cache.clear()
    _dominant_cache[key] = out
    return out


def _icon_pixmap(action: QAction, px: int, tint: QColor | None, dpr: float) -> QPixmap:
    icon = action.icon()
    if icon.isNull():
        return QPixmap()
    pm = icon.pixmap(QSize(int(px * dpr), int(px * dpr)))
    if pm.isNull() or tint is None:
        if not pm.isNull():
            pm.setDevicePixelRatio(dpr)
        return pm
    key = (pm.cacheKey(), tint.name())
    out = _pix_cache.get(key)
    if out is None:
        pm.setDevicePixelRatio(dpr)
        dom = _dominant(pm)
        base = col("popup_fg")
        # re-tint only the plain theme-coloured glyph; a colour the
        # user picked for this entry in Settings stays theirs
        if dom is not None and (abs(dom.red() - base.red()) + abs(dom.green() - base.green())
                                + abs(dom.blue() - base.blue())) < 90:
            out = tinted(pm, tint)
        else:
            out = pm
        if len(_pix_cache) > 512:
            _pix_cache.clear()
        _pix_cache[key] = out
    return out


def _meta(action: QAction) -> tuple[str, int, str, dict]:
    data = action.data()
    data = data if isinstance(data, dict) else {}
    meta = data.get("_meta")
    if meta is None:
        group, rank, role = classify(action.text())
        meta = (data.get("group", group), data.get("rank", rank), data.get("role", role))
        data["_meta"] = meta
        action.setData(data)
    return meta[0], meta[1], meta[2], data


def _set_role(action: QAction, role: str) -> None:
    data = action.data()
    data = dict(data) if isinstance(data, dict) else {}
    data["role"] = role
    data.pop("_meta", None)
    action.setData(data)


class ExpressiveMenu(QMenu):
    """QMenu, painted expressive.  Construct via make_menu() or directly.

    organize=True (root menus): entries are grouped / folded on open, from
    their labels, so callers may add them in any order.  Submenus keep the
    order they were built in.  icon_kind="system" keeps entry icons in their
    own colours (Open with app icons); "material" re-tints glyphs to the chip.
    """

    def __init__(self, parent=None, *, organize: bool = True, icon_kind: str = "material",
                 root: bool = True, compact: bool = False, prefs=None, plain: bool = False):
        super().__init__(parent)
        self._organize_enabled = organize
        self._organized = False
        self._building = False
        self.icon_kind = icon_kind
        self._root = root
        # Fade-in is painted alpha (paintEvent), never windowOpacity: Wayland
        # does not support setting window opacity and Qt logs a warning for
        # every animation frame (143 lines in the user's 3.5.0 log).  The
        # animation is created once, parented to the menu and never
        # DeleteWhenStopped — the old code deleted it when it finished and
        # hideEvent then called stop() on the dangling wrapper (18
        # tracebacks in the same log).
        self._prefs = prefs if prefs is not None else ctx_prefs()  # submenus inherit
        self._fade_t = 1.0
        self._fade_effects: list[QGraphicsOpacityEffect] = []
        self._fade_pixmap = None
        self._fade_active = None
        self._fade = QVariantAnimation(self, duration=max(1, self._prefs.animation_ms))
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.valueChanged.connect(self._fade_tick)
        self._fade.finished.connect(self._fade_done)
        self._keyboard = False          # last input modality: ring only for keys
        self._alt_down = False
        self._keyboard_open = False     # opened via Menu/Shift+F10: focus first row
        self._last_mouse_pos = None     # stationary pointer must not steal focus
        self._type_buf = ""
        self._type_at = 0.0
        self._filter_buf = ""
        self._filter_action = None
        # compact menus (playback speed, zoom, language: a handful of short
        # labels) size to their content instead of the context menu's wide
        # floor, and cap the spacing setting so they stay tight (3.5.2:
        # the speed menu was a 256px panel for "0.25x".."2x")
        self._compact = compact
        self._plain = plain      # coefficient menus: label only, no icon/dot/check chip (3.7.0)
        self._spacing = min(self._prefs.spacing, 1) if compact else self._prefs.spacing
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setTearOffEnabled(False)
        self.setMouseTracking(True)
        self.setFont(body_font(self._prefs.font_px, 500))
        self.setStyle(_MenuStyle(self._prefs.submenu_delay, self._prefs.safe_triangle))
        floor, cap = self._width_bounds()
        self.setMinimumWidth(0 if compact else floor + 2 * (SHADOW + PAD))
        self.setMaximumWidth((248 if compact else cap + 2 * (SHADOW + PAD)))
        self._apply_qss()
        theme.changed.connect(self._theme_changed)

    # The app stylesheet would otherwise size the rows; this local sheet only
    # fixes the metrics (all painting is ours).  Padding 20 = shadow + panel pad;
    # item padding-left 20 + the icon reserve Qt adds = TEXT_X.
    def _width_bounds(self) -> tuple[int, int]:
        """(content floor, content cap) for the width setting; compact menus
        (speed/zoom) always size to content."""
        if self._compact:
            return 0, 216
        base = {"compact": (196, 264), "standard": (232, 304), "wide": (280, 360)}[self._prefs.width]
        return base if self._root else (max(160, base[0] - 36), base[1] - 24)

    @property
    def text_x(self) -> int:
        if self._plain:
            return 14
        return TEXT_X if (self._prefs.icons or self._compact) else 16

    @property
    def row_h(self) -> int:
        if self._compact:      # speed/zoom/language menus stay tight (3.5.2)
            return 24 + 2 * self._spacing
        return max(24 + 2 * self._spacing, self._prefs.font_px + 17)

    @property
    def row_r(self) -> float:
        return min(15.0, self.row_h / 2)

    @property
    def group_gap(self) -> int:
        return 3 + self._spacing

    def _apply_qss(self) -> None:
        fs = float(theme.d.get("font_scale", 1.0))
        fam = str(theme.d.get("font_body") or "Outfit").split(",")[0].strip().strip("\"'")
        self.setStyleSheet(
            f"QMenu {{ background: transparent; border: none; border-radius: 0;"
            f" padding: {SHADOW + PAD}px; margin: 0;"
            f" font-family: '{fam}', Outfit, sans-serif;"
            f" font-size: {max(10, round(self._prefs.font_px * fs))}px;"
            f" font-weight: 500; }}"
            f"QMenu::item {{ background: transparent; border: none; margin: 0;"
            f" padding: {self._spacing}px 24px {self._spacing}px 16px;"
            f" min-height: {max(16, self.row_h - 2 * self._spacing)}px; }}"
            f"QMenu::separator {{ height: {self.group_gap}px; background: transparent;"
            f" margin: 0; padding: 0; }}"
            f"QMenu::icon {{ padding: 0; }}")

    def _theme_changed(self) -> None:
        global _pal_cache
        _pal_cache = None
        _bg_cache.clear()
        self._apply_qss()
        self.update()

    # ── building (QMenu-compatible, plus a typed builder) ────────────────────
    def addAction(self, *args):                              # noqa: N802 - Qt name
        act = super().addAction(*args)
        if not self._building:
            self._organized = False
        return act

    def addSeparator(self):                                  # noqa: N802 - Qt name
        act = super().addSeparator()
        if not self._building:
            self._organized = False
        return act

    def addMenu(self, *args):                                # noqa: N802 - Qt name
        if len(args) == 1 and isinstance(args[0], QMenu):
            act = super().addMenu(args[0])
            if not self._building:
                self._organized = False
            return act
        icon, title = (None, args[0]) if len(args) == 1 else args
        sub = ExpressiveMenu(self, organize=False, root=False,
                             icon_kind="system" if normalize(str(title)) == "open with" else "material")
        sub.setTitle(str(title))
        if icon is not None:
            sub.setIcon(icon)
        super().addMenu(sub)
        if not self._building:
            self._organized = False
        return sub

    def add_entry(self, label: str, icon: str | None, fn, *, shortcut=None, enabled: bool = True,
                  checked: bool | None = None, group: str | None = None, role: str | None = None,
                  tint=None) -> QAction:
        """One entry, typed: Material icon name, callback, visible shortcut,
        optional checked state and group/role overrides (else from the label)."""
        act = QAction(mat_icon(icon, tint or col("popup_fg"), 20) if icon else QIcon(), label, self)
        data = {"icon_name": icon}
        if group:
            data["group"] = group
        if role:
            data["role"] = role
        act.setData(data)
        act.setEnabled(enabled)
        if checked is not None:
            act.setCheckable(True)
            act.setChecked(bool(checked))
        if shortcut:
            act.setShortcut(shortcut)
            act.setShortcutVisibleInContextMenu(True)
        if fn is not None:
            act.triggered.connect(lambda _=False, fn=fn: fn())
        super().addAction(act)
        if not self._building:
            self._organized = False
        return act

    def add_submenu(self, label: str, icon: str | None, *, group: str | None = None,
                    role: str | None = None, icon_kind: str = "material") -> "ExpressiveMenu":
        sub = ExpressiveMenu(self, organize=False, root=False, icon_kind=icon_kind,
                             prefs=self._prefs)
        sub.setTitle(label)
        if icon:
            sub.setIcon(mat_icon(icon, col("popup_fg"), 20))
        data = {"icon_name": icon}
        if group:
            data["group"] = group
        if role:
            data["role"] = role
        sub.menuAction().setData(data)
        super().addMenu(sub)
        if not self._building:
            self._organized = False
        return sub

    def add_header(self, paths, *, editable: bool | None = None, title: str | None = None,
                   subtitle: str | None = None, kind: str | None = None, on_rename=None) -> MenuNameHeader:
        """The header card for a selection / folder / place, pinned to the top."""
        header = MenuNameHeader(paths, self, editable=editable, title=title,
                                subtitle=subtitle, kind=kind)
        act = QWidgetAction(self)
        act.setDefaultWidget(header)
        first = self.actions()[0] if self.actions() else None
        if first is not None:
            self.insertAction(first, act)
        else:
            super().addAction(act)
        if on_rename is not None:
            header.renamed.connect(
                lambda new: (self.close(), QTimer.singleShot(0, lambda: on_rename(new))))
        if not self._building:
            self._organized = False
        return header

    # ── grouping ─────────────────────────────────────────────────────────────
    def _organize(self) -> None:
        if not self._organize_enabled or self._organized:
            return
        self._organized = True
        acts = list(self.actions())
        headers = [a for a in acts if isinstance(a, QWidgetAction)]
        items = [a for a in acts if not a.isSeparator() and a not in headers]
        if self._prefs.fold:
            for title, icon, members, minimum in COLLAPSE:
                found = [a for a in items if normalize(a.text()) in members]
                if len(found) < minimum:
                    continue
                sub = ExpressiveMenu(self, organize=False, root=False)
                sub.setTitle(title)
                sub.setIcon(mat_icon(icon, col("popup_fg"), 20))
                found.sort(key=lambda a: classify(a.text())[1])
                for a in found:                              # QAction may live in two menus; rebuild drops it here
                    items.remove(a)
                    sub.addAction(a)
                holder = sub.menuAction()
                holder.setData({"icon_name": icon})
                items.append(holder)
        if any(normalize(a.text()) == "restore" for a in items):
            for a in items:                                  # in Trash, Restore is the primary action, not Open
                if normalize(a.text()) == "open":
                    _set_role(a, "normal")
        if self._prefs.grouping:
            order = {id(a): i for i, a in enumerate(items)}
            items.sort(key=lambda a: (GROUP_RANK.get(_meta(a)[0], 99), _meta(a)[1], order[id(a)]))
        if self._prefs.frequent and self._root:
            items = self._frequent_copies(items) + items
        seen_primary = False
        for a in items:                                      # one emphasised pill per menu
            if _meta(a)[2] == "primary":
                if seen_primary:
                    _set_role(a, "normal")
                seen_primary = True
        self._assign_mnemonics(items)
        self._building = True
        try:
            for a in list(self.actions()):
                self.removeAction(a)
            for h in headers:
                super().addAction(h)
            prev = None
            for a in items:
                group = _meta(a)[0]
                if self._prefs.grouping and prev is not None and group != prev:
                    super().addSeparator()
                elif prev is None and headers:
                    super().addSeparator()                   # breathing room under the header card
                super().addAction(a)
                prev = group
        finally:
            self._building = False

    def _frequent_copies(self, items) -> list:
        """Split-menu research: duplicate up to 3 recently used entries at the
        top; the core menu never moves or reorders (adaptive menus failed
        exactly because they did).  Off by default."""
        try:
            recent = [str(k) for k in json.loads(
                str(QSettings(APP_ID, APP_ID).value("ctx_recent_keys", "[]")))]
        except (TypeError, ValueError):
            return []
        by_key = {}
        for a in items:
            data = a.data() if isinstance(a.data(), dict) else {}
            if data.get("key") and a.menu() is None and a.isEnabled():
                by_key.setdefault(data["key"], a)
        copies = []
        for key in recent:
            src = by_key.get(key)
            if src is None or len(copies) >= 3:
                continue
            clone = QAction(src.icon(), src.text(), self)
            data = dict(src.data()) if isinstance(src.data(), dict) else {}
            data.update({"group": "recent", "rank": len(copies)})
            data.pop("_meta", None)
            clone.setData(data)
            clone.setShortcut(src.shortcut())
            clone.setShortcutVisibleInContextMenu(src.isShortcutVisibleInContextMenu())
            clone.triggered.connect(lambda _=False, src=src: src.trigger())
            copies.append(clone)
        return copies

    def _assign_mnemonics(self, items) -> None:
        """Unique access letter per entry (GNOME/KDE tradition): first unused
        letter of the label, stored as (letter, index) for painting/keys."""
        used = set()
        for a in items:
            label = a.text().replace("&&", "\0").replace("&", "").replace("\0", "&")
            pick = None
            for i, ch in enumerate(label):
                if ch.isalpha() and ch.lower() not in used:
                    pick = (ch.lower(), i)
                    break
            if pick:
                used.add(pick[0])
            data = a.data() if isinstance(a.data(), dict) else {}
            if data.get("mnemonic") != pick:
                data["mnemonic"] = pick
                a.setData(data)

    def _prepare(self) -> None:
        """Fix this menu's width from its contents; recurse into submenus
        (QMenu shows those itself, bypassing our popup())."""
        label_font = body_font(self._prefs.font_px, 500)
        shortcut_font = body_font(11, 500)
        item_w, cap = self._width_bounds()
        for action in self.actions():
            if isinstance(action, QWidgetAction):
                widget = action.defaultWidget()
                if widget is not None:
                    item_w = max(item_w, widget.sizeHint().width())
                continue
            if action.isSeparator() or not action.isVisible():
                continue
            data = action.data()
            data = dict(data) if isinstance(data, dict) else {}
            if "shortcut_shown" not in data:
                data["shortcut_shown"] = (action.isShortcutVisibleInContextMenu()
                                          and self._prefs.shortcuts)
                action.setData(data)
            if action.isShortcutVisibleInContextMenu():
                action.setShortcutVisibleInContextMenu(False)
            label = action.text().replace("&&", "&").replace("&", "")
            lw_key = (label, self._prefs.font_px)
            label_w = _label_w_cache.get(lw_key)
            if label_w is None:
                if len(_label_w_cache) > 1024:
                    _label_w_cache.clear()
                label_w = _label_w_cache[lw_key] = _metrics(label_font).horizontalAdvance(label)
            need = self.text_x + label_w + 12
            if data["shortcut_shown"] and not action.shortcut().isEmpty():
                pill = _metrics(shortcut_font).horizontalAdvance(
                    action.shortcut().toString(QKeySequence.SequenceFormat.NativeText)) + 16
                need += pill + 18
            if action.menu() is not None:
                need += 22
                sub = action.menu()
                if isinstance(sub, ExpressiveMenu):
                    sub._prepare()
            if need > cap:
                # QMenu sizes rows from the full label; elide it here or the
                # row would paint past the panel's right edge
                room = cap - (need - label_w)
                elided = _elided(label_font, label, max(60, room))
                action.setText(elided.replace("&", "&&"))   # no hover popup (3.5)
                need = cap
            item_w = max(item_w, need)
        self.setFixedWidth(min(item_w, cap) + 2 * (SHADOW + PAD))

    def menu_height(self) -> int:
        """Own height arithmetic (QMenu.sizeHint was a profile hotspot and
        overstates width after _prepare fixed it)."""
        h = 2 * (SHADOW + PAD)
        for a in self.actions():
            if not a.isVisible():
                continue
            if a.isSeparator():
                h += self.group_gap
            elif isinstance(a, QWidgetAction):
                w = a.defaultWidget()
                h += w.sizeHint().height() if w is not None else 0
            else:
                h += self.row_h
        return h

    def _clamped(self, pos: QPoint) -> QPoint:
        """Keep the whole panel on screen: flip to the other side of the
        cursor near the right/bottom edge, then clamp (QMenu's own flip
        does not know about our transparent margin)."""
        w = self.width()
        h = self.menu_height()
        scr = QApplication.screenAt(pos) or QApplication.primaryScreen()
        if scr is None:
            return pos
        area = scr.availableGeometry()
        x, y = pos.x(), pos.y()
        if x + w > area.right() + 1:
            x = pos.x() - w
        if y + h > area.bottom() + 1:
            y = pos.y() - h
        x = max(area.left(), min(x, area.right() - w + 1))
        y = max(area.top(), min(y, area.bottom() - h + 1))
        return QPoint(x, y)

    def open_keyboard(self) -> None:
        """Opened via Menu/Shift+F10: keyboard modality, first entry focused
        (ARIA pattern).  Call before exec/popup."""
        self._keyboard = True
        self._keyboard_open = True

    def _maybe_highlight_first(self) -> None:
        if self._root and (self._keyboard_open or self._prefs.highlight_first):
            real = self._real_actions()
            if real:
                self.setActiveAction(real[0])

    def exec(self, pos=None, at=None):                       # noqa: A003 - Qt name
        self._organize()
        self._prepare()
        if pos is None:
            pos = QCursor.pos()
        if at is None:
            pos = self._clamped(pos)
        self._maybe_highlight_first()
        return super().exec(pos, at) if at is not None else super().exec(pos)

    def popup(self, pos, at=None):
        self._organize()
        self._prepare()
        if at is None:
            pos = self._clamped(pos)
        self._maybe_highlight_first()
        return super().popup(pos, at) if at is not None else super().popup(pos)

    def _anchored_pos(self, anchor, above: bool, align: str) -> QPoint:
        """Panel edge aligned with the button's edge, 6px gap, flipping
        below/above and clamping to the screen instead of floating
        wherever the cursor maths landed (3.5.2)."""
        self._organize()
        self._prepare()
        w, h = self.width(), self.menu_height()
        tl = anchor.mapToGlobal(QPoint(0, 0))
        # panel is inset SHADOW inside the window; align the panel, not
        # the transparent margin
        if align == "center":     # panel centre exactly over the button centre (3.7.0)
            x = tl.x() + anchor.width() // 2 - w // 2
        elif align == "right":
            x = tl.x() + anchor.width() - w + SHADOW
        else:
            x = tl.x() - SHADOW
        y = tl.y() - 6 - h + SHADOW if above else tl.y() + anchor.height() + 6 - SHADOW
        scr = QApplication.screenAt(tl) or QApplication.primaryScreen()
        if scr is not None:
            area = scr.availableGeometry()
            if above and y < area.top():
                y = tl.y() + anchor.height() + 6 - SHADOW      # no room: drop below
            elif not above and y + h > area.bottom() + 1:
                y = tl.y() - 6 - h + SHADOW                    # no room: rise above
            x = max(area.left(), min(x, area.right() - w + 1))
            y = max(area.top(), min(y, area.bottom() - h + 1))
        return QPoint(x, y)

    def exec_anchored(self, anchor, *, above: bool = False, align: str = "right"):
        return super().exec(self._anchored_pos(anchor, above, align))

    def popup_anchored(self, anchor, *, above: bool = False, align: str = "right"):
        return super().popup(self._anchored_pos(anchor, above, align))

    # ── focus: mouse hover and keyboard focus are different states ────────
    def _real_actions(self):
        return [a for a in self.actions()
                if not a.isSeparator() and not isinstance(a, QWidgetAction)
                and a.isVisible() and a.isEnabled()]

    def mouseMoveEvent(self, e):                             # noqa: N802 - Qt name
        pos = e.position().toPoint()
        if pos == self._last_mouse_pos:
            return                       # stationary pointer never steals keyboard focus
        self._last_mouse_pos = pos
        self._keyboard = False
        super().mouseMoveEvent(e)
        act = self.actionAt(e.position().toPoint())
        if act is None or act.isSeparator() or isinstance(act, QWidgetAction) \
                or not act.isEnabled():
            # over the header, a group gap or a disabled row: no stuck pill
            if self.activeAction() is not None:
                self.setActiveAction(None)
                self.update()

    def leaveEvent(self, e):                                 # noqa: N802 - Qt name
        super().leaveEvent(e)
        if not self._keyboard and self.activeAction() is not None \
                and (self.activeAction().menu() is None
                     or not self.activeAction().menu().isVisible()):
            self.setActiveAction(None)
            self.update()

    def keyReleaseEvent(self, e):                            # noqa: N802 - Qt name
        if e.key() == Qt.Key.Key_Alt:
            self._alt_down = False
            self.update()
        super().keyReleaseEvent(e)

    def _apply_filter(self) -> None:
        q = self._filter_buf.lower()
        first = None
        for a in self.actions():
            if isinstance(a, QWidgetAction) or a.isSeparator():
                a.setVisible(not q or a is self._filter_action)
                continue
            show = not q or q in normalize(a.text())
            a.setVisible(show)
            if show and first is None and a.isEnabled():
                first = a
        if self._filter_action is not None:
            self._filter_action.setVisible(bool(q))
            label = self._filter_action.defaultWidget()
            if label is not None:
                label.setText(f"Filter: {self._filter_buf}")
        self.setActiveAction(first)
        self.adjustSize()
        self.update()

    def _ensure_filter_row(self) -> None:
        if self._filter_action is not None:
            return
        label = QLabel("", self)
        pal = _pal()
        label.setStyleSheet(
            f"background:{pal['primary_container'].name()};"
            f"color:{pal['on_primary_container'].name()};border-radius:12px;"
            f"padding:4px 12px;font-size:12px;")
        act = QWidgetAction(self)
        act.setDefaultWidget(label)
        act.setVisible(False)
        first = self.actions()[0] if self.actions() else None
        if first is not None:
            self.insertAction(first, act)
        else:
            super().addAction(act)
        self._filter_action = act

    def keyPressEvent(self, e):                              # noqa: N802 - Qt name
        key = e.key()
        if key == Qt.Key.Key_Alt:
            self._alt_down = True
            self.update()
            return
        # type-to-filter: "/" or Ctrl+F always; plain typing when the
        # Settings option is on.  Esc clears the filter before closing.
        if self._root and not self._compact and (
                e.text() == "/" or (key == Qt.Key.Key_F and
                                    e.modifiers() & Qt.KeyboardModifier.ControlModifier)):
            self._ensure_filter_row()
            self._keyboard = True
            e.accept()
            return
        if self._filter_buf or (self._prefs.filter_typing and self._root
                                and not self._compact):
            if key == Qt.Key.Key_Escape and self._filter_buf:
                self._filter_buf = ""
                self._apply_filter()
                e.accept()
                return
            if key == Qt.Key.Key_Backspace and self._filter_buf:
                self._filter_buf = self._filter_buf[:-1]
                self._ensure_filter_row()
                self._apply_filter()
                e.accept()
                return
            text = e.text()
            if text and text.isprintable() and not e.modifiers() & (
                    Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier) \
                    and key not in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                self._filter_buf += text
                self._ensure_filter_row()
                self._keyboard = True
                self._apply_filter()
                e.accept()
                return
        if key == Qt.Key.Key_Tab:
            self.close()                 # ARIA: Tab closes, focus moves on
            e.accept()
            return
        real = self._real_actions()
        if key in (Qt.Key.Key_Home, Qt.Key.Key_End, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown) and real:
            self._keyboard = True
            cur = real.index(self.activeAction()) if self.activeAction() in real else -1
            if key == Qt.Key.Key_Home:
                nxt = 0
            elif key == Qt.Key.Key_End:
                nxt = len(real) - 1
            elif key == Qt.Key.Key_PageDown:
                nxt = min(len(real) - 1, (cur if cur >= 0 else -1) + 5)
            else:
                nxt = max(0, (cur if cur >= 0 else len(real)) - 5)
            self.setActiveAction(real[nxt])
            self.update()
            e.accept()
            return
        if key in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_Left, Qt.Key.Key_Right,
                   Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape):
            self._keyboard = True
            super().keyPressEvent(e)
            active = self.activeAction()
            if isinstance(active, QWidgetAction) and real:
                # Qt landed on the header card: step to the first/last row
                self.setActiveAction(real[0] if key == Qt.Key.Key_Down
                                     else real[-1])
            self.update()
            return
        text = e.text()
        if text and text.isprintable() and not e.modifiers() & (
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier):
            # mnemonic activation (KDE/Windows style) when Settings asks for
            # it, or always with Alt held: unique letter runs the entry
            if self._prefs.letter_activate or self._alt_down:
                hits = [a for a in real
                        if (a.data() or {}).get("mnemonic", (None,))[0] == text.lower()] \
                    if all(isinstance(a.data(), dict) for a in real) else []
                if len(hits) == 1:
                    act = hits[0]
                    if act.menu() is not None:
                        self.setActiveAction(act)
                        act.menu().popup(self.mapToGlobal(
                            self.actionGeometry(act).topRight()))
                    else:
                        self.close()
                        act.trigger()
                    e.accept()
                    return
            # type-ahead: jump to the next row whose label starts with the
            # typed prefix; repeating one letter cycles through its matches
            self._keyboard = True
            now = time.monotonic()
            if now - self._type_at > 0.9 or (len(self._type_buf) == 1 and text.lower() == self._type_buf):
                self._type_buf = text.lower() if now - self._type_at > 0.9 else self._type_buf
                cycle = now - self._type_at <= 0.9
            else:
                self._type_buf += text.lower()
                cycle = False
            self._type_at = now
            labels = [(a, normalize(a.text())) for a in real]
            start = (real.index(self.activeAction()) + 1) if cycle and self.activeAction() in real else 0
            ordered = labels[start:] + labels[:start]
            for act, label in ordered:
                if label.startswith(self._type_buf):
                    self.setActiveAction(act)
                    self.update()
                    break
            e.accept()
            return
        super().keyPressEvent(e)

    def _fade_tick(self, value) -> None:
        self._fade_t = float(value)
        for effect in self._fade_effects:
            effect.setOpacity(self._fade_t)
        self.update()

    def _fade_done(self) -> None:
        self._fade_t = 1.0
        self._clear_fade_effects()
        self.update()

    def _clear_fade_effects(self) -> None:
        for effect in self._fade_effects:
            widget = effect.parent()
            if widget is not None and widget.graphicsEffect() is effect:
                widget.setGraphicsEffect(None)
        self._fade_effects = []

    def showEvent(self, e):                                  # noqa: N802 - Qt name
        super().showEvent(e)
        if self._root and self._prefs.animation_ms > 0:
            self._fade.stop()
            self._clear_fade_effects()
            self._fade_pixmap = None
            self._fade_active = self.activeAction()
            # the header card is a child widget Qt paints itself, so it
            # needs its own opacity effect to fade with the panel
            for action in self.actions():
                if isinstance(action, QWidgetAction):
                    header = action.defaultWidget()
                    if header is not None:
                        effect = QGraphicsOpacityEffect(header)
                        effect.setOpacity(0.0)
                        header.setGraphicsEffect(effect)
                        self._fade_effects.append(effect)
            self._fade_t = 0.0
            self._fade.start()
        elif self._root:
            self._fade_t = 1.0

    def hideEvent(self, e):                                  # noqa: N802 - Qt name
        # _fade is parented to the menu and never auto-deleted, so stop()
        # is always safe here, however often the menu opens and closes.
        self._fade.stop()
        self._fade_t = 1.0
        self._fade_pixmap = None
        self._filter_buf = ""
        self._clear_fade_effects()
        super().hideEvent(e)
        if self._root:
            # context menus are single-use; without this every right-click
            # leaves a menu (and a theme.changed connection) parented to the
            # window for the rest of the session
            try:
                theme.changed.disconnect(self._theme_changed)
            except (TypeError, RuntimeError):
                pass
            QTimer.singleShot(0, self.deleteLater)

    # ── painting ─────────────────────────────────────────────────────────────
    def _chip_colors(self, group: str, role: str, active: bool, fill=None, fg=None):
        pal = _pal()
        if role == "primary":
            return (pal["container"], pal["on_container"]) if active else (pal["accent"], pal["on_accent"])
        if role == "destructive":
            return (pal["error"], pal["on_error"]) if active else (pal["error_container"], pal["error"])
        if role == "caution":
            return mix(pal["popup"], pal["error_container"], 0.55), pal["on_error_container"]
        if active and fill is not None:
            # chip sits ON the hover fill: derive from it, never a muddy
            # surface tone dropped on top of a container colour (3.5)
            return mix(fill, fg, 0.16), fg
        # one quiet theme tone for every chip (per-group rainbow chips
        # clashed with the matugen palette); primary/destructive keep theirs.
        return pal["surface_high"], pal["on_surface_variant"]

    def paintEvent(self, _e):                                # noqa: N802 - Qt name
        p = QPainter(self)
        if self._fade_t < 1.0:
            p.setOpacity(self._fade_t)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        panel = QRectF(self.rect()).adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)
        p.drawPixmap(0, 0, self._background())

        dpr = _dpr(self)
        pal = _pal()
        active = self.activeAction()
        clipped_top = clipped_bottom = False
        for action in self.actions():
            if action.isSeparator() or isinstance(action, QWidgetAction) or not action.isVisible():
                continue
            rect = QRectF(self.actionGeometry(action))
            if self._plain:      # QMenu row geometry overshoots the narrow panel
                rect.setLeft(SHADOW + PAD)
                rect.setRight(self.width() - SHADOW - PAD)
            if rect.bottom() < panel.top() + 4:
                clipped_top = True
                continue
            if rect.top() > panel.bottom() - 4:
                clipped_bottom = True
                continue
            self._paint_row(p, action, rect, action is active, dpr)
        p.setPen(QPen(mix(pal["popup_fg"], pal["popup"], 0.3), 2.0,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        for clipped, y, dy in ((clipped_top, panel.top() + 13, -4), (clipped_bottom, panel.bottom() - 13, 4)):
            if clipped:
                cx = panel.center().x()
                path = QPainterPath()
                path.moveTo(cx - 6, y - dy)
                path.lineTo(cx, y + dy)
                path.lineTo(cx + 6, y - dy)
                p.drawPath(path)
        p.end()

    def _background(self) -> QPixmap:
        """Shadow + tonal panel, cached: hover repaints then only redraw rows."""
        pal = _pal()
        dpr = _dpr(self)
        key = (self.width(), self.height(), round(dpr, 2),
               pal["popup"].name(), pal["container"].name(), self._prefs.opacity)
        bg = _bg_cache.get(key)
        if bg is not None:
            return bg
        bg = QPixmap(int(self.width() * dpr), int(self.height() * dpr))
        bg.setDevicePixelRatio(dpr)
        bg.fill(Qt.GlobalColor.transparent)
        p = QPainter(bg)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        panel = QRectF(0, 0, self.width(), self.height()).adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)
        p.setPen(Qt.PenStyle.NoPen)
        panel_bg = QColor(pal["popup"])
        panel_bg.setAlphaF(self._prefs.opacity / 100.0)   # panel only; text stays opaque
        p.setBrush(panel_bg)
        p.drawRoundedRect(panel, RADIUS, RADIUS)
        p.end()
        if len(_bg_cache) > 24:
            _bg_cache.clear()
        _bg_cache[key] = bg
        return bg

    def _paint_right(self, p, action, rect, data, fill, fg, enabled) -> float:
        """Shortcut pill + submenu chevron; returns the label's right edge."""
        pal = _pal()
        # shortcut pill / submenu chevron reserve the right side
        right = rect.right() - 10
        shortcut = ""
        if data.get("shortcut_shown", action.isShortcutVisibleInContextMenu()) \
                and not action.shortcut().isEmpty():
            shortcut = action.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
        if shortcut:
            sfont = body_font(11, 500)
            sw = _metrics(sfont).horizontalAdvance(shortcut) + 16
            pill = QRectF(right - sw, rect.center().y() - 10.5, sw, 21)
            pill_bg = mix(fill, fg, 0.14) if fill is not None else mix(pal["popup"], pal["surface_highest"], 0.75)
            if not enabled:
                pill_bg = mix(pill_bg, pal["popup"], 0.5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(pill_bg)
            p.drawRoundedRect(pill, 10.5, 10.5)
            p.setPen(mix(fg, fill if fill is not None else pal["popup"], 0.22))
            p.setFont(sfont)
            p.drawText(pill, Qt.AlignmentFlag.AlignCenter, shortcut)
            right = pill.left() - 10
        if action.menu() is not None:
            cx, cy = rect.right() - 17, rect.center().y()
            p.setPen(QPen(mix(fg, fill if fill is not None else pal["popup"], 0.15), 2.0,
                          Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            path = QPainterPath()
            path.moveTo(cx - 2.5, cy - 5)
            path.lineTo(cx + 2.5, cy)
            path.lineTo(cx - 2.5, cy + 5)
            p.drawPath(path)
            right = min(right, rect.right() - 30)
        return right

    def _paint_row(self, p: QPainter, action: QAction, rect: QRectF, active: bool, dpr: float) -> None:
        pal = _pal()
        group, _rank, role, data = _meta(action)
        enabled = action.isEnabled()
        checked = action.isCheckable() and action.isChecked()
        fill = None
        fg = pal["popup_fg"]
        if role == "primary":
            fill, fg = pal["container"], pal["on_container"]
        if checked and not active and role != "primary":
            fill = pal["primary_container"] if self._plain else mix(pal["popup"], pal["primary_container"], 0.42)
            if self._plain:
                fg = pal["on_primary_container"]
        if role == "destructive":
            fg = pal["error"]
        if active and enabled:
            if role == "primary":
                fill, fg = pal["accent"], pal["on_accent"]
            elif role == "destructive":
                fill, fg = pal["error_container"], pal["on_error_container"]
            elif checked:
                fill, fg = pal["primary_container"], pal["on_primary_container"]
            else:
                # M3 hover state layer: a quiet 9% on-surface wash over the
                # panel, not a loud container block (3.5: hover was ugly)
                fill = mix(pal["popup"], pal["popup_fg"], 0.09)
                fg = pal["popup_fg"]
        if not enabled:
            fg = mix(fg, pal["popup"], 0.58)
            if fill is not None:
                fill = mix(fill, pal["popup"], 0.55)
        p.setPen(Qt.PenStyle.NoPen)
        if fill is not None:
            p.setBrush(fill)
            p.drawRoundedRect(rect, self.row_r, self.row_r)
        if active and enabled and self._keyboard:
            # keyboard focus ring, inset so it never clips the panel;
            # mouse hover never draws it (modality is tracked)
            ring = rect.adjusted(1.5, 1.5, -1.5, -1.5)
            p.setPen(QPen(fg if role == "primary" else mix(pal["accent"], fg, 0.25), 2.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(ring, max(4.0, self.row_r - 1.5), max(4.0, self.row_r - 1.5))

        # icon chip (Settings can turn entry icons off; checked fill remains)
        if self._plain or (not self._prefs.icons and not self._compact):
            right = self._paint_right(p, action, rect, data, fill, fg, enabled)
            font = body_font(self._prefs.font_px, 500 if (active or checked) else 400)
            p.setFont(font)
            p.setPen(fg)
            text_rect = QRectF(rect.x() + self.text_x, rect.y(),
                               max(20.0, right - rect.x() - self.text_x), rect.height())
            label0 = action.text().replace("&&", "\0").replace("&", "").replace("\0", "&")
            align = (Qt.AlignmentFlag.AlignHCenter if self._plain
                     else Qt.AlignmentFlag.AlignLeft) | Qt.AlignmentFlag.AlignVCenter
            if self._plain:
                text_rect = QRectF(rect.x() + 6, rect.y(), rect.width() - 12, rect.height())
            p.drawText(text_rect, align, _elided(font, label0, int(text_rect.width())))
            return
        chip_bg, chip_fg = self._chip_colors(group, role, active and enabled, fill, fg)
        if not enabled:
            chip_bg, chip_fg = mix(chip_bg, pal["popup"], 0.5), mix(chip_fg, pal["popup"], 0.5)
        label = action.text().replace("&&", "\0").replace("&", "").replace("\0", "&")
        archive = re.match(r"^(.+?)\s*\(\.([^)]+)\)$", label)
        chip_w = 36 if archive and action.icon().isNull() and not data.get("icon_name") else CHIP
        chip = QRectF(rect.x() + 7 - (chip_w - CHIP) / 2, rect.center().y() - CHIP / 2, chip_w, CHIP)
        p.setBrush(chip_bg)
        p.drawEllipse(chip)   # circle chip, harmonious with pill rows (3.3.0)
        if checked:
            pm = mat("check", chip_fg, 18)
            p.drawPixmap(chip.center() - QPointF(9, 9), pm)
        elif data.get("icon_name"):
            pm = mat(data["icon_name"], chip_fg, 17)
            p.drawPixmap(chip.center() - QPointF(8.5, 8.5), pm)
        elif not action.icon().isNull():
            system = self.icon_kind == "system"
            px = 20 if system else 17
            pm = _icon_pixmap(action, px, None if system else chip_fg, dpr)
            if not pm.isNull():
                w, h = pm.width() / (pm.devicePixelRatio() or 1.0), pm.height() / (pm.devicePixelRatio() or 1.0)
                if not enabled:
                    p.setOpacity(0.45)
                p.drawPixmap(QRectF(chip.center().x() - w / 2, chip.center().y() - h / 2, w, h),
                             pm, QRectF(pm.rect()))
                p.setOpacity(1.0)
        elif archive:
            p.setPen(chip_fg)
            p.setFont(display_font(8, 600))
            p.drawText(chip, Qt.AlignmentFlag.AlignCenter, archive.group(2).upper())
        else:                                                # icon-less entry (sort keys…): a quiet dot
            dot = QColor(chip_fg)
            dot.setAlphaF(0.55)
            p.setBrush(dot)
            p.drawEllipse(chip.center(), 3, 3)

        right = self._paint_right(p, action, rect, data, fill, fg, enabled)

        font = body_font(self._prefs.font_px, 500 if (role == "primary" or active or checked) else 400)
        p.setFont(font)
        p.setPen(fg)
        text_rect = QRectF(rect.x() + self.text_x, rect.y(),
                           max(20.0, right - rect.x() - self.text_x), rect.height())
        text = _elided(font, label, int(text_rect.width()))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        mnemonic = data.get("mnemonic")
        if mnemonic and (self._keyboard or self._alt_down) and text == label:
            # access-key underline, keyboard modality only (GNOME/KDE tradition)
            fm = _metrics(font)
            x0 = text_rect.x() + fm.horizontalAdvance(label[:mnemonic[1]])
            w = fm.horizontalAdvance(label[mnemonic[1]])
            y = rect.center().y() + fm.ascent() / 2 + 2.5
            p.setPen(QPen(fg, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(x0, y), QPointF(x0 + w, y))


def make_menu(parent=None, **kwargs) -> ExpressiveMenu:
    """A root context menu.  Drop-in for window.py's _menu()."""
    return ExpressiveMenu(parent, **kwargs)


# Sort keys, mirroring widgets/toolbar_popups.ViewPopup.KEYS
SORT_KEYS = [("name", "Name"), ("size", "Size"), ("modified", "Date Modified"),
             ("created", "Date Created"), ("type", "Type"), ("permissions", "Permissions"),
             ("owner", "Owner"), ("group", "Group")]


def build_view_submenu(menu: ExpressiveMenu, *, mode: str, sort_key: str, ascending: bool,
                       folders_first: bool, hidden_last: bool, grouped: bool,
                       set_mode, set_sort, set_folders_first, set_hidden_last, set_grouped,
                       shortcuts: dict | None = None) -> ExpressiveMenu:
    """Add the "Sort & view" submenu (empty-space menu) and return it.

    State is read once, when the menu opens; callbacks are window.py's own
    set_mode / set_sort / set_folders_first / set_hidden_last and the pane's
    set_group.  `shortcuts` maps shortcut ids to QKeySequence/str for display.
    """
    shortcuts = shortcuts or {}
    sub = menu.add_submenu("Sort && view", "sort", group="view")
    sub.add_entry("Icons view", "view_icons", lambda: set_mode("icons"),
                  checked=mode == "icons", shortcut=shortcuts.get("view_icons"), group="view")
    sub.add_entry("Details view", "view_details", lambda: set_mode("details"),
                  checked=mode == "details", shortcut=shortcuts.get("view_details"), group="view")
    sub.addSeparator()
    sort_sub = sub.add_submenu("Sort by", "sort", group="view")
    for key, label in SORT_KEYS:
        sort_sub.add_entry(label, None, lambda k=key: set_sort(k, ascending),
                           checked=sort_key == key, group="view")
    sort_sub.addSeparator()
    sort_sub.add_entry("Ascending", "up", lambda: set_sort(sort_key, True),
                       checked=ascending, group="view")
    sort_sub.add_entry("Descending", "arrow_down", lambda: set_sort(sort_key, False),
                       checked=not ascending, group="view")
    sub.addSeparator()
    sub.add_entry("Folders first", None, lambda: set_folders_first(not folders_first),
                  checked=folders_first, group="view")
    sub.add_entry("Hidden files last", None, lambda: set_hidden_last(not hidden_last),
                  checked=hidden_last, group="view")
    sub.add_entry("Show in groups", "view_details", lambda: set_grouped(not grouped),
                  checked=grouped, shortcut=shortcuts.get("groups"), group="view")
    return sub
