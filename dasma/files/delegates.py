"""How one item is painted in the icon view.

Contains: NameEditDelegate (rename editor: selects the name without its extension), IconDelegate (icon + wrapped
name + selection; the wrapping helper wrap_elide() is in theme.py; name_rect() = where the name text really is),
ICON_BOX / ICON_MIN / ICON_MAX / ICON_STEP (icon sizes for Ctrl + wheel zoom).
Send this file for: the look of icons in the grid, name wrapping, zoom limits, the rename box.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from PyQt6.QtCore import QPersistentModelIndex, QRectF, QRect, QSize, QTimer, Qt
from PyQt6.QtGui import QColor, QFontMetrics, QFontMetricsF, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QAbstractItemDelegate, QApplication, QLineEdit, QStyle, QStyledItemDelegate, QStyleOptionViewItem

from dasma.core import profile
from dasma.files.bytecache import ByteCache
from dasma.files.nameeditor import NameEditor
from dasma.style import depth
from dasma.files.grouping import HEADER_H
from dasma.files.info import info_lines
from dasma.files.roles import GROUP_ROLE, IS_THUMB, PATH_ROLE
from dasma.style import expressive as ex
from dasma.style.icons import mat
from dasma.style.theme import (body_font, col, display_font, elide_keep_ext, line_height, mix, mono_font, sel_fill, sel_text, soft_sel,
                                 theme, wrap_elide)


INFO_PX = 11                  # font size of the extra lines under a name
ICON_BOX = 64                 # default icon size in the icon view
ICON_MIN, ICON_MAX, ICON_STEP = 32, 160, 8


def selection_border() -> QColor:
    """The thin line around selected items: the accent, lightened towards the text colour so it shows on the fill."""
    if soft_sel():                                                # Explorer: a thin, clearly blue outline
        return mix(theme.q["panel"], theme.q["accent"], 0.55)
    return mix(theme.q["accent"], theme.q["fg"], 0.55)


def paint_group_header(p: QPainter, band: QRectF, title: str, line_from: float, line_to: float, first: bool):
    """Group band: a tonal pill chip with the group title (no divider lines)."""
    if not title:
        return
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = display_font(15, 600)
    p.setFont(font)
    tw = QFontMetricsF(font).horizontalAdvance(title)
    chip = QRectF(band.left() + 8, band.top() + 7, tw + 30, min(30.0, band.height() - 10))
    ex.fill(p, ex.pill_path(chip), col("primary_container"))
    p.setPen(col("on_primary_container"))
    p.drawText(chip, Qt.AlignmentFlag.AlignCenter, title)
    p.restore()


class NameEditDelegate(QStyledItemDelegate):
    """Base for both file views: when renaming, select the file name without its extension.
    In the details view a selected row also gets a thin outline (top / bottom on every cell, the ends on the first and last)."""

    _base_cache: dict = {}             # (column, font, icon size) -> the style's size hint; the same for every row

    def __init__(self, parent=None):
        super().__init__(parent)
        self.query_tokens: list = []          # search match highlighting
        self._editing: QPersistentModelIndex | None = None     # the file whose name is being edited right now
        self.closeEditor.connect(self._editor_closed)

    # --- renaming: the editor sits where the name is drawn, with the same look; no box, no pop-up -------------------
    def _is_editing(self, index) -> bool:
        e = self._editing
        return e is not None and e.isValid() and e.row() == index.row() and e.column() == index.column()

    def _editor_closed(self, _editor, _hint):
        self._editing = None
        v = self.parent()
        if v is not None:
            v.viewport().update()

    @staticmethod
    def _edit_colors() -> tuple[QColor, QColor, QColor]:
        """(text, highlight of the selected part, text inside the highlight): the file is selected while it is renamed,
        so the text has the selected-file colour and the highlight is that colour turned around."""
        return sel_text(), sel_text(), QColor(sel_fill())

    def createEditor(self, parent, option, index):
        if index.column() != 0:
            return super().createEditor(parent, option, index)
        self._editing = QPersistentModelIndex(index)
        return self._new_editor(parent)

    def _new_editor(self, parent):
        """Details view: the usual one-line editor, but flat and transparent so it looks like the text it replaces."""
        fg, hl, hl_fg = self._edit_colors()
        e = QLineEdit(parent)
        e.setFrame(False)
        e.setStyleSheet(f"QLineEdit {{ background: transparent; border: none; padding: 0; margin: 0; color: {fg.name()};"
                        f" selection-background-color: {hl.name()}; selection-color: {hl_fg.name()}; }}")
        return e

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        from PyQt6.QtGui import QBrush, QPalette
        option.backgroundBrush = QBrush(Qt.GlobalColor.transparent)
        pal = QPalette(option.palette)
        pal.setColor(QPalette.ColorRole.Highlight, Qt.GlobalColor.transparent)
        pal.setColor(QPalette.ColorRole.HighlightedText, sel_text())
        option.palette = pal
        if depth.strength() > 0 and option.state & QStyle.StateFlag.State_Selected:
            option.state &= ~QStyle.StateFlag.State_HasFocus      # the raised pill already marks the row: no focus frame on it
        if soft_sel():                                   # a tinted row keeps normal (dark / light) glyphs, not "on-accent" ones
            option.state &= ~QStyle.StateFlag.State_Selected
        if index.column() != 0 or not option.text:
            return
        if self._editing is not None and self._is_editing(index):
            option.text = ""                                         # the editor draws the name now
            return
        # the extension stays visible however long the name is ("long long na….jpg", never "long long name_of_a_fi…")
        widget = option.widget
        style = widget.style() if widget is not None else QApplication.style()
        avail = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, option, widget).width() \
            - 2 * (style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, option, widget) + 1) - 2
        option.text = elide_keep_ext(option.text, QFontMetrics(option.font), avail)

    def sizeHint(self, option, index):
        """Qt measures EVERY row of a view with non-uniform heights (the grouped details view) on each layout, and
        asking the style for one row costs about ten model lookups.  Nothing here depends on the file, so the style is
        asked once per column / font and the answer reused.  (Nothing sizes a column to its content.)"""
        key = (index.column(), option.font.key(), option.decorationSize.width())
        s = self._base_cache.get(key)
        if s is None:
            s = self._base_cache[key] = super().sizeHint(option, index)
        s = QSize(s)
        if index.column():                           # the row is as tall as its tallest cell: the name column carries
            return s                                 # the title band, so the other columns skip the group lookup
        info = index.data(GROUP_ROLE)
        if info and info[1] == 0:                    # first row of a group: room for the title band
            s.setHeight(s.height() + HEADER_H)
        return s

    def paint(self, p, option, index):
        info = index.data(GROUP_ROLE)
        if info and info[1] == 0:
            r = option.rect
            paint_group_header(p, QRectF(r.left(), r.top(), r.width(), HEADER_H),
                               info[0] if index.column() == 0 else "", r.left() + (6 if index.column() == 0 else 0),
                               r.right() + 1, index.row() == 0)
            option = QStyleOptionViewItem(option)
            option.rect = QRect(r.left(), r.top() + HEADER_H, r.width(), r.height() - HEADER_H)
        option = QStyleOptionViewItem(option)
        option.state &= ~(QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_HasFocus)  # drawRow pill is the selection
        super().paint(p, option, index)
        if self.query_tokens and index.column() == 0:
            self._paint_match(p, option, index)

    def _paint_match(self, p, option, index):
        """Tertiary-container pill behind each matched substring of the name."""
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        text_rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, widget)
        # Qt draws text inset by the focus-frame margin inside text_rect
        inset = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, opt, widget) + 1
        text_rect.adjust(inset, 0, -inset, 0)
        fm = QFontMetrics(opt.font)
        shown = opt.text or ""
        low = shown.lower()
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for tok in self.query_tokens:
            start = 0
            while True:
                i = low.find(tok, start)
                if i < 0:
                    break
                x = text_rect.left() + fm.horizontalAdvance(shown[:i])
                w = fm.horizontalAdvance(shown[i:i + len(tok)])
                pill = QRectF(x - 2, text_rect.center().y() - 10, w + 4, 20)
                path = QPainterPath()
                path.addRoundedRect(pill, 7, 7)
                bg = QColor(col("tertiary_container"))
                bg.setAlpha(210)
                p.fillPath(path, bg)
                p.setFont(opt.font)
                p.setPen(col("on_tertiary_container"))
                p.drawText(QRectF(x, text_rect.top(), w + 2, text_rect.height()),
                           Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                           shown[i:i + len(tok)])
                start = i + len(tok)
        p.restore()

    def setModelData(self, editor, model, index):
        """A new name that is already taken opens the Replace / New name window instead of failing silently."""
        if isinstance(editor, (QLineEdit, NameEditor)):
            old = index.data(PATH_ROLE)
            new = editor.text().strip() if isinstance(editor, QLineEdit) else editor.name()
            if old and new and "/" not in new and new != os.path.basename(old):
                target = os.path.join(os.path.dirname(old), new)
                try:
                    clash = os.path.lexists(target) and not os.path.samefile(old, target)     # same file = only the case changed
                except OSError:
                    clash = True
                win = editor.window()
                if clash and hasattr(win, "rename_clash"):
                    QTimer.singleShot(0, lambda: win.rename_clash(old, new))
                    return
            if new:
                model.setData(index, new, Qt.ItemDataRole.EditRole)
            return
        super().setModelData(editor, model, index)

    def setEditorData(self, editor, index):
        if isinstance(editor, NameEditor):
            name = index.data(Qt.ItemDataRole.EditRole) or ""
            path = index.data(PATH_ROLE) or ""
            editor.set_context(str(Path(path).parent) if path else None, name)
            editor.set_name(name)
            return
        super().setEditorData(editor, index)
        if isinstance(editor, QLineEdit):
            name = editor.text()
            stem = Path(name).stem if "." in name.lstrip(".") else name
            editor.setSelection(0, len(stem))
            QTimer.singleShot(0, lambda: self._select(editor, len(stem)))   # Qt select-alls right after this call

    @staticmethod
    def _select(editor, n: int):
        try:
            editor.setSelection(0, n)
        except RuntimeError:                         # the editor was already closed
            pass


theme.changed.connect(NameEditDelegate._base_cache.clear)


class IconDelegate(NameEditDelegate):
    PAD_X, PAD_Y = 4, 4           # gutter around a tile
    TOP, GAP = 8, 7               # media distance from tile top / media → file-name distance

    def __init__(self, parent=None):
        super().__init__(parent)
        self.box = ICON_BOX
        self.extra = 0                # extra space between files (px, Ctrl+Shift+wheel): cells grow, tiles keep their size
        self.info: list = []          # "Additional Information": keys of the extra lines under each name
        self.cols = 0                 # grouped view: columns per row (0 = not grouped; the view sets these two)
        self.cell_w = 0               # grouped view: width of one cell
        theme.changed.connect(IconDelegate._pm_cache.clear)
        theme.changed.connect(IconDelegate._txt_cache.clear)

    def media_size(self) -> tuple[int, int]:
        """The media slot every item shares: wide enough for a real 16:9
        thumbnail, tall enough for a folder icon.  One slot for thumbs and
        icons alike, so a row has one optical rhythm."""
        return self.box + 52, self.box + 8

    def base_width(self) -> int:
        """Width of a cell at its narrowest (= the space one file needs, gutters included)."""
        return self.media_size()[0] + 24

    def tile(self, cell) -> QRectF:
        """The visible tile (highlight + content) inside a grid cell.

        The tile has a FIXED size.  When the view makes the cell wider (window resize, see
        FileListView._settle_grid) the extra width becomes empty space on both sides of the tile,
        so the files stay as they are and only the gaps between them grow."""
        c = QRectF(cell)
        if self.cols:                                # grouped: the first row of a group has the title band on top,
            if c.height() > self.cell().height() + 1:        # and the last file of a group is padded to fill its row
                c.setTop(c.top() + HEADER_H)
            if c.width() > self.cell_w:
                c.setWidth(float(self.cell_w))
        tw = float(self.base_width() - 2 * self.PAD_X)                 # the tile itself never changes size …
        th = float(self.cell().height() - self.extra - 2 * self.PAD_Y)
        w, h = min(c.width(), tw), min(c.height(), th)
        x = c.left() + round((c.width() - w) / 2)                      # … it sits in the middle of its (wider) cell
        y = c.top() + round((c.height() - h) / 2)
        return QRectF(x, y, w, h)

    def cell(self, width: int | None = None) -> QSize:
        # Compact cell: just big enough for the icon and a two-line file name.
        # The view may widen it (see FileListView._settle_grid); the tile inside keeps its size.
        w = self.base_width() + self.extra
        h = (self.media_size()[1] + 2 * line_height(13) + self.TOP + self.GAP
             + 2 * self.PAD_Y + 6 + self.extra + len(self.info) * line_height(INFO_PX))
        return QSize(max(w, int(width or 0)), h)

    def sizeHint(self, option, index):
        base = self.cell()
        if not self.cols:
            return base
        info = index.data(GROUP_ROLE)
        if not info:
            return QSize(self.cell_w, base.height())
        _, pos, size = info
        w = self.cell_w * (self.cols - pos % self.cols) if pos == size - 1 else self.cell_w
        return QSize(w, base.height() + (HEADER_H if pos < self.cols else 0))

    _pm_cache = ByteCache(20 * 1024 * 1024)     # (icon, mode, size, dpr, radius) -> ready-to-blit pixmap (corners baked in)
    _txt_cache = ByteCache(6 * 1024 * 1024)     # (name, width, colour, dpr, font scale) -> (pixmap of the name, its height)

    @staticmethod
    def _bake_text(name: str, width: float, color, dpr: float):
        lines = wrap_elide(name, 13, int(width) - 14, 2)
        fh = line_height(13)
        n = max(1, len(lines))
        pm = QPixmap(max(1, int(width * dpr + 0.5)), max(1, int(fh * n * dpr + 0.5)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        q = QPainter(pm)
        q.setFont(body_font(13, 500))
        q.setPen(color)
        y = 0.0
        for ln in lines:
            q.drawText(QRectF(0, y, width, fh), Qt.AlignmentFlag.AlignHCenter, ln)
            y += fh
        q.end()
        return pm, fh * len(lines)

    def _media_pixmap(self, icon: QIcon, mode, mw: int, mh: int, dpr: float,
                      kind: str) -> QPixmap:
        """The item's media at exactly the slot size, corners baked in.

        Thumbnails fit WHOLE inside the slot (user, 3.3.0: crop-fill cut
        content off and rectangularized pictures) on a quiet tonal backdrop
        with a small fixed radius.  Plain icons keep their own aspect,
        bottom-aligned on a shared baseline."""
        key = (icon.cacheKey(), mode, mw, mh, dpr, kind)
        pm = self._pm_cache.get(key)
        if pm is not None:
            return pm
        src = icon.pixmap(QSize(max(mw, mh) * 2, max(mw, mh) * 2), dpr, mode)
        out = QPixmap(int(mw * dpr + 0.5), int(mh * dpr + 0.5))
        out.setDevicePixelRatio(dpr)
        out.fill(Qt.GlobalColor.transparent)
        if not src.isNull():
            q = QPainter(out)
            q.setRenderHint(QPainter.RenderHint.Antialiasing)
            q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            if kind in ("cover", "page"):
                # centre the actual content: thumbnail icons can carry
                # transparent padding on one side (portrait PDF sat
                # left-of-centre in its cell, D28)
                mask = src.mask()
                if mask is not None and not mask.isNull():
                    bounds = mask.boundingRect()
                    if bounds.isValid() and bounds != src.rect():
                        src = src.copy(bounds)
            sw, sh = src.width() / src.devicePixelRatio(), src.height() / src.devicePixelRatio()
            if kind in ("cover", "page"):
                # Fit whole, never crop/distort. Backdrop only when the
                # image does not fill the slot (portrait/panorama/page).
                scale = min(mw / sw, mh / sh)
                dw, dh = sw * scale, sh * scale
                rect = QRectF((mw - dw) / 2, (mh - dh) / 2, dw, dh)
                # 3.4.0 (user): ONLY the image itself — no backdrop/frame
                # behind thumbnails, whatever the aspect ratio.
                clip = QPainterPath()
                clip.addRoundedRect(rect, 10, 10)
                q.setClipPath(clip)
                q.drawPixmap(rect, src, QRectF(0, 0, sw, sh))
            else:  # icon: consistent optical box, shared baseline
                box = min(mh - 8, mw * 0.56)
                scale = min(box / sw, box / sh)
                dw, dh = sw * scale, sh * scale
                q.drawPixmap(QRectF((mw - dw) / 2, mh - dh - 2, dw, dh), src, QRectF(0, 0, sw, sh))
            q.end()
        self._pm_cache.put(key, out, out.width() * out.height() * 4)
        return out

    def paint(self, p: QPainter, option, index):
        p.save()
        if self.cols:
            info = index.data(GROUP_ROLE)
            if info and info[1] < self.cols:
                cr = option.rect
                paint_group_header(p, QRectF(cr.left(), cr.top(), cr.width(), HEADER_H),
                                   info[0] if info[1] == 0 else "", cr.left() + (6 if info[1] == 0 else 0),
                                   cr.right() + 1 - (6 if info[1] == self.cols - 1 or info[1] == info[2] - 1 else 0),
                                   index.row() == info[1])
        sel = bool(option.state & QStyle.StateFlag.State_Selected)
        rect = self.tile(option.rect)
        dpr = p.device().devicePixelRatioF() if hasattr(p.device(), "devicePixelRatioF") else 1.0
        # No resting card, no hover frame: the media and name sit directly on
        # the surface.  Hover is only a gentle tonal lift at the same shape;
        # selection is a primary-container fill only (3.5: the check
        # tick badge on top of the file is deleted at the user's order).
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if sel:
            ex.fill(p, ex.corner_path(rect, 22, 22, 22, 22), sel_fill())
        # 3.7.0 (user): hover is back as a very soft, fast, faint tonal
        # wash (animated alpha from the view) — still no frame/outline.
        view = getattr(option, "widget", None)
        ha = view.hover_alpha(index.row()) if view is not None and hasattr(view, "hover_alpha") else 0.0
        if ha > 0:
            wash = col("fg"); wash.setAlphaF((0.045 if sel else 0.06) * ha)
            ex.fill(p, ex.corner_path(rect.adjusted(3, 3, -3, -3), 19, 19, 19, 19), wash)
        # Keyboard cursor (4.8 BUG-5): soft Material ring on the current
        # tile while the view has focus — Ctrl+arrows must not move an
        # invisible cursor.  Not a hover frame: keyboard only.
        _cur = view.currentIndex() if view is not None and hasattr(view, "currentIndex") else None
        if (option.state & QStyle.StateFlag.State_HasFocus) or (
                _cur is not None and _cur.isValid() and view.hasFocus()
                and _cur.row() == index.row() and _cur.parent() == index.parent()):
            ring_rect = rect.adjusted(1.5, 1.5, -1.5, -1.5)
            if not sel:
                wash = col("primary"); wash.setAlphaF(0.08)
                ex.fill(p, ex.corner_path(ring_rect, 21, 21, 21, 21), wash)
            ring = col("on_primary_container" if sel else "primary")
            ring.setAlphaF(0.85 if sel else 0.75)
            p.setPen(QPen(ring, 2.0)); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(ring_rect, 21, 21)
        p.restore()
        icon: QIcon = index.data(Qt.ItemDataRole.DecorationRole)
        mw, mh = self.media_size()
        box = QRectF(rect.center().x() - mw / 2, rect.top() + self.TOP, mw, mh)
        if icon is not None and not icon.isNull():
            mode = QIcon.Mode.Selected if (sel and not soft_sel()) else QIcon.Mode.Normal
            path = index.data(PATH_ROLE) or ""
            ext = os.path.splitext(path)[1].lower()
            if index.data(IS_THUMB):
                kind = "page" if ext in (".pdf", ".epub", ".cbz", ".cbr") else "cover"
            else:
                kind = "icon"
            pm = self._media_pixmap(icon, mode, mw, mh, dpr, kind)
            p.drawPixmap(int(box.left()), int(box.top()), pm)
            if kind == "cover" and ext in (".mkv", ".mp4", ".webm", ".avi", ".mov", ".m4v", ".ts"):
                badge = QRectF(box.right() - 30, box.bottom() - 26, 24, 20)
                scrim = col("scrim"); scrim.setAlpha(140)
                ex.fill(p, ex.pill_path(badge), scrim)  # scrim role over media content
                play = mat("play", col("inverse_on_surface"), 13)
                p.drawPixmap(int(badge.center().x() - 6.5), int(badge.center().y() - 6.5), play)
        name = index.data(Qt.ItemDataRole.DisplayRole) or ""
        if sel:
            color = sel_text()
        elif name.startswith("."):                                   # hidden items: same text colour, but faded
            fgb = index.data(Qt.ItemDataRole.ForegroundRole)
            color = fgb.color() if hasattr(fgb, "color") else col("fg")
        else:
            color = col("fg")
        # The name is drawn once into a small pixmap and then only blitted: building two fonts, eliding / wrapping and
        # two drawText calls per tile on every frame was most of a tile's cost.
        tkey = (name, int(rect.width()), color.rgba(), round(dpr * 100), theme.d["font_scale"])
        blk = self._txt_cache.get(tkey)
        if blk is None:
            blk = self._bake_text(name, rect.width(), color, dpr)
            self._txt_cache.put(tkey, blk, blk[0].width() * blk[0].height() * 4)
        tpm, th = blk
        y = box.bottom() + self.GAP
        if self._editing is None or not self._is_editing(index):          # while renaming, the editor draws the name
            p.drawPixmap(int(rect.left()), int(round(y)), tpm)
        y += max(th, 2 * line_height(13))
        if self.info:
            path = index.data(PATH_ROLE)
            ih = line_height(INFO_PX)
            p.setFont(mono_font(INFO_PX))
            c = QColor(sel_text() if sel else col("fg_dim"))
            p.setPen(c)
            fm = QFontMetricsF(mono_font(INFO_PX))
            for txt in (info_lines(path, self.info) if path else []):
                txt = fm.elidedText(txt, Qt.TextElideMode.ElideRight, rect.width() - 6)
                p.drawText(QRectF(rect.left(), y, rect.width(), ih), Qt.AlignmentFlag.AlignHCenter, txt)
                y += ih
        p.restore()

    def name_rect(self, cell, text: str) -> QRectF:
        """Where the file name is actually drawn (tight around the text, in the same coordinates as `cell`).
        Used to tell a double-click on the NAME (rename) from one on the icon or the empty part of the tile."""
        t = self.tile(cell)
        lines = wrap_elide(text or "", 13, int(t.width()) - 14, 2) or [""]
        fm = QFontMetricsF(body_font(13, 500))
        w = max(28.0, max(fm.horizontalAdvance(ln) for ln in lines) + 10)
        top = t.top() + self.TOP + self.media_size()[1] + self.GAP
        return QRectF(t.center().x() - w / 2, top - 2, w, line_height(13) * len(lines) + 4)

    def _new_editor(self, parent):
        """Icon view: the name itself, editable - same font, colour, width and centring as the name under the icon."""
        fg, hl, hl_fg = self._edit_colors()
        ed = NameEditor(parent, body_font(13, 500), fg, hl, hl_fg, QColor(sel_fill()))
        ed.committed.connect(lambda e=ed: self._finish(e, True))
        ed.cancelled.connect(lambda e=ed: self._finish(e, False))
        return ed

    def _finish(self, ed, commit: bool):
        if commit:
            self.commitData.emit(ed)
        self.closeEditor.emit(ed, QAbstractItemDelegate.EndEditHint.NoHint if commit
                              else QAbstractItemDelegate.EndEditHint.RevertModelCache)

    def updateEditorGeometry(self, editor, option, index):
        t = self.tile(option.rect)          # exactly where the name is drawn (the tile, not the wide cell)
        if isinstance(editor, NameEditor):
            editor.place(int(t.left()) + 2, int(round(t.top() + self.TOP + self.media_size()[1] + self.GAP)), int(t.width()) - 4)
        else:
            editor.setGeometry(int(t.left()) + 2, int(t.top() + self.TOP + self.media_size()[1] + self.GAP), int(t.width()) - 4, 28)


if profile.enabled:                       # DASMA_PROFILE=1: time every paint (see core/profile.py)
    def _timed(cls):
        orig = cls.paint

        def paint(self, p, option, index, _o=orig, _n=cls.__name__):
            t = time.perf_counter()
            _o(self, p, option, index)
            profile.add_stat(_n + ".paint", time.perf_counter() - t)
        cls.paint = paint
    _timed(NameEditDelegate)
    _timed(IconDelegate)
