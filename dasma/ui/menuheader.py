"""The header at the top of the right-click menu: what you right-clicked.

Contains: MenuNameHeader - a tonal card with the system-theme icon (or the
cached freedesktop thumbnail for a picture / video / PDF) in an M3 cookie,
the name in Fredoka and a quiet subtitle (type · size for a file, "Folder ·
Modified …", "3 files · 2 folders · 18 MiB" for a multi-selection, whose
icons stack with a count badge).  A single item's name is editable in place
(click it: the same text, a caret, the part before the extension selected;
Enter renames, Escape goes back) unless editable=False (Trash, search
results, Places, the current-folder header of the empty-space menu).
Back-compatible: MenuNameHeader(path, parent) and the `renamed` signal are
what window.py already uses; `path` may now also be a list of paths.
Send this file for: the header card of the context menu.
"""
from __future__ import annotations

import os
import time

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QFontMetrics, QPainter, QPixmap
from PyQt6.QtWidgets import QMenu, QWidget, QWidgetAction

from dasma.core.formatting import human_size
from dasma.files.fileicons import dir_icon, system_icon
from dasma.files.filetypes import mime_comment, mime_name_for
from dasma.files.nameeditor import NameEditor
from dasma.style.expressive import cookie_path, squircle_path
from dasma.style.icons import mat
from dasma.style.theme import body_font, col, display_font, elide_keep_ext, mix, theme

WIDTH = 288          # the menu is at least this wide when the header is shown
HEIGHT = 52
ICON_BOX = 44        # cookie / thumbnail box
TEXT_X = 66          # where the name starts
_STAT_CAP = 500      # multi-select: stat at most this many paths for the subtitle
_THUMB_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif",
               ".mp4", ".mkv", ".webm", ".mov", ".pdf"}
_thumb_cache: dict = {}


def _cached_thumb(path: str) -> QPixmap | None:
    """The freedesktop thumbnail cache only (two exists() + a small PNG decode,
    cached by path+mtime) — never generates one, so opening the menu stays fast."""
    if os.path.splitext(path)[1].lower() not in _THUMB_EXTS:
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, int(st.st_mtime), st.st_size)
    if key in _thumb_cache:
        return _thumb_cache[key]
    pm = None
    try:
        from dasma.files.thumbnails import freedesktop_thumb
        pm = freedesktop_thumb(path)
    except Exception:                                        # noqa: BLE001 - a header must never break the menu
        pm = None
    if len(_thumb_cache) > 32:
        _thumb_cache.clear()
    _thumb_cache[key] = pm
    return pm


_icon_cache: dict = {}
theme.changed.connect(_icon_cache.clear)


def _icon_pixmap(path: str, px: int) -> QPixmap:
    """System-theme icon for a path at `px` logical pixels (HiDPI aware, cached)."""
    key = (path if os.path.isdir(path) else mime_name_for(os.path.basename(path)), px)
    if key in _icon_cache:
        return _icon_cache[key]
    if os.path.isdir(path):
        icon = dir_icon(path)
    else:
        icon = system_icon(mime_name_for(os.path.basename(path)), False)
    dpr = 1.0
    from PyQt6.QtGui import QGuiApplication
    scr = QGuiApplication.primaryScreen()
    if scr is not None:
        dpr = float(scr.devicePixelRatio()) or 1.0
    pm = icon.pixmap(QSize(int(px * dpr), int(px * dpr)))
    if not pm.isNull():
        pm.setDevicePixelRatio(dpr)
    if len(_icon_cache) > 128:
        _icon_cache.clear()
    _icon_cache[key] = pm
    return pm


def _short_path(path: str) -> str:
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + "/") else path


class MenuNameHeader(QWidget):
    renamed = pyqtSignal(str)                                # the new name, after Enter

    def __init__(self, path, parent: QMenu | None = None, *, editable: bool | None = None,
                 title: str | None = None, subtitle: str | None = None, kind: str | None = None):
        super().__init__(parent)
        self.paths = [path] if isinstance(path, (str, os.PathLike)) else [str(p) for p in path]
        self.paths = [str(p) for p in self.paths]
        self.single = len(self.paths) == 1
        first = self.paths[0] if self.paths else ""
        self.is_dir = bool(first) and os.path.isdir(first)
        self.kind = kind or ("multi" if not self.single else "folder" if self.is_dir else "file")
        self.name = os.path.basename(first.rstrip("/")) or first
        self.title = title or (self.name if self.single else f"{len(self.paths)} items")
        self.subtitle = subtitle if subtitle is not None else self._subtitle()
        self.editable = bool(self.single and self.kind not in ("trash", "place")) if editable is None else editable
        self._ed: NameEditor | None = None
        self._hover = False
        self._thumb = _cached_thumb(first) if self.single and not self.is_dir else None
        self._icons = [self._thumb] if self._thumb is not None else \
            [_icon_pixmap(p, 36 if self.single else 26) for p in self.paths[:3]]
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.IBeamCursor if self.editable else Qt.CursorShape.ArrowCursor)
        if self.editable:
            self.setAccessibleName("Click to rename")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(HEIGHT)

    # --- what the subtitle says (cheap: at most a handful of stats) -------------------------------------------------
    def _subtitle(self) -> str:
        if not self.single:
            if len(self.paths) > _STAT_CAP:
                return "Selected items"
            files = folders = 0
            total = 0
            for p in self.paths:
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if os.path.isdir(p):
                    folders += 1
                else:
                    files += 1
                    total += st.st_size
            bits = []
            if files:
                bits.append(f"{files} file{'s' if files != 1 else ''}")
            if folders:
                bits.append(f"{folders} folder{'s' if folders != 1 else ''}")
            if files:
                bits.append(human_size(total) + (" + folders" if folders else ""))
            return " · ".join(bits) or "Selected items"
        path = self.paths[0]
        if self.kind == "place":
            return _short_path(path)
        if os.path.islink(path):
            try:
                return f"Link to {os.path.basename(os.readlink(path).rstrip('/')) or os.readlink(path)}"
            except OSError:
                return "Symbolic link"
        if self.is_dir:
            try:
                when = time.strftime("%d %b %Y", time.localtime(os.stat(path).st_mtime))
                return f"Folder · Modified {when}"
            except OSError:
                return "Folder"
        label = mime_comment(mime_name_for(os.path.basename(path)))
        try:
            return f"{label} · {human_size(os.path.getsize(path))}"
        except OSError:
            return label

    def sizeHint(self) -> QSize:
        if self._ed is not None:
            return QSize(WIDTH, max(HEIGHT, self._ed.height() + 30))
        return QSize(WIDTH, HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    # --- painting ---------------------------------------------------------------------------------------------------
    def _chip_colors(self):
        return {
            "folder": (col("primary_container"), col("on_primary_container")),
            "multi": (col("primary_container"), col("on_primary_container")),
            "trash": (col("primary_container"), col("on_primary_container")),
        }.get(self.kind, (col("container"), col("on_container")))

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        card = QRectF(self.rect())
        base = col("container")          # trash header is a normal container; red is for Delete (D7)
        fill = mix(col("popup"), base, 0.55 if (self._hover and self.editable) else 0.38)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawRoundedRect(card, 18, 18)

        chip_bg, chip_fg = self._chip_colors()
        box = QRectF(10, (HEIGHT - ICON_BOX) / 2, ICON_BOX, ICON_BOX)
        if self.single:
            if self._thumb is not None and not self._thumb.isNull():
                p.save()
                p.setClipPath(squircle_path(box))
                dpr = self._thumb.devicePixelRatio() or 1.0
                pm = self._thumb.scaled(int(ICON_BOX * dpr), int(ICON_BOX * dpr),
                                         Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                         Qt.TransformationMode.SmoothTransformation)
                src = QRectF((pm.width() - ICON_BOX * dpr) / 2, (pm.height() - ICON_BOX * dpr) / 2,
                             ICON_BOX * dpr, ICON_BOX * dpr)     # centre crop; the squircle clips it
                p.drawPixmap(box, pm, src)
                p.restore()
                badge = QRectF(box.right() - 17, box.bottom() - 17, 19, 19)
                p.setBrush(col("container"))
                p.drawPath(cookie_path(badge, lobes=8, depth=0.08))
                glyph = "pdf" if self.name.lower().endswith(".pdf") else \
                    "videos" if os.path.splitext(self.name)[1].lower() in (".mp4", ".mkv", ".webm", ".mov") \
                    else "pictures"
                p.drawPixmap(badge.topLeft() + QPointF(3.5, 3.5),
                             mat(glyph, col("on_container"), 12))
            else:
                p.setBrush(chip_bg)
                p.drawPath(cookie_path(box, lobes=9, depth=0.055))
                pm = self._icons[0] if self._icons else QPixmap()
                if not pm.isNull():
                    dpr = pm.devicePixelRatio() or 1.0
                    w, h = pm.width() / dpr, pm.height() / dpr
                    p.drawPixmap(QRectF(box.center().x() - w / 2, box.center().y() - h / 2, w, h), pm,
                                 QRectF(pm.rect()))
        else:
            # stacked mini-chips, back one tilted, count badge on the corner
            for i, pm in enumerate(reversed(self._icons[:2])):
                off = (1 - i) * 10
                chip = QRectF(6 + off, (HEIGHT - 38) / 2 + (7 if i == 0 else 0), 38, 38)
                p.save()
                if i == 0 and len(self._icons) > 1:
                    p.translate(chip.center())
                    p.rotate(-7)
                    p.translate(-chip.center())
                    p.setBrush(mix(chip_bg, col("popup"), 0.45))
                else:
                    p.setBrush(chip_bg)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawPath(squircle_path(chip))
                if not pm.isNull():
                    dpr = pm.devicePixelRatio() or 1.0
                    w, h = pm.width() / dpr, pm.height() / dpr
                    p.drawPixmap(QRectF(chip.center().x() - w / 2, chip.center().y() - h / 2, w, h), pm,
                                 QRectF(pm.rect()))
                p.restore()
            # no count badge: the title already says "N items" and the badge
            # crowded the icon stack / text column (D11)

        if self._ed is not None:
            return
        right = self.width() - (32 if self.editable else 14)   # pencil badge space is always reserved: no jump on hover
        title_font = display_font(15, 600)
        p.setFont(title_font)
        p.setPen(col("popup_fg"))
        title = elide_keep_ext(self.title, QFontMetrics(title_font), max(40, right - TEXT_X))
        p.drawText(QRectF(TEXT_X, 6, right - TEXT_X, 22),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        sub_font = body_font(12, 400)
        p.setFont(sub_font)
        p.setPen(mix(col("popup_fg"), col("popup"), 0.38))
        sub = QFontMetrics(sub_font).elidedText(self.subtitle, Qt.TextElideMode.ElideRight,
                                                max(40, right - TEXT_X))
        p.drawText(QRectF(TEXT_X, 27, right - TEXT_X, 19),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, sub)
        if self._hover and self.editable:
            chip = QRectF(self.width() - 27, (HEIGHT - 22) / 2, 22, 22)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col("accent"))
            p.drawPath(cookie_path(chip, lobes=8, depth=0.08))
            p.drawPixmap(chip.topLeft() + QPointF(4.5, 4.5),
                         mat("rename", col("on_accent"), 13))

    def enterEvent(self, _e) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, _e) -> None:
        self._hover = False
        self.update()

    def mousePressEvent(self, e) -> None:
        e.accept()                                           # a click here must not "trigger" the menu entry (it would close)

    def mouseReleaseEvent(self, e) -> None:
        e.accept()
        if e.button() == Qt.MouseButton.LeftButton and self.editable and self._ed is None:
            self.start_edit()

    # --- editing ----------------------------------------------------------------------------------------------------
    def start_edit(self) -> None:
        if self._ed is not None or not self.editable:
            return
        screen = self.screen().availableGeometry().height() if self.screen() else 800
        ed = NameEditor(self, display_font(15, 600), col("popup_fg"), col("accent"), col("on_accent"),
                        col("surface_highest"),
                        max_height=max(3 * 22, screen // 3))
        ed.setStyleSheet(
            f"QTextEdit {{ background: {col('surface_highest').name()}; border: none; border-radius: 12px;"
            f" padding: 0; color: {col('popup_fg').name()};"
            f" selection-background-color: {col('accent').name()};"
            f" selection-color: {col('on_accent').name()}; }}")
        ed.document().setDocumentMargin(5)
        self._ed = ed
        ed.committed.connect(self._commit)
        ed.cancelled.connect(self._cancel)
        ed.resized.connect(self._grow)
        avail = max(80, self.width() - TEXT_X - 8)
        text_w = QFontMetrics(display_font(15, 600)).horizontalAdvance(self.name) + 18
        ed.place(TEXT_X - 8, 8, min(avail, max(90, text_w)))   # pill hugs the name, like the title it replaces
        ed.set_name(self.name)
        ed.fit()
        ed.show()
        ed.setFocus(Qt.FocusReason.PopupFocusReason)
        self._grow()
        self.update()

    def _grow(self) -> None:
        """The editor got taller / shorter: make the header, then the menu around it, follow."""
        if self._ed is None:
            return
        self.setFixedHeight(max(HEIGHT, self._ed.height() + 24))
        self.updateGeometry()
        self._relayout_menu()

    def _relayout_menu(self) -> None:
        """QMenu measures its entries once and ignores a widget that changes size afterwards.  A change of the action
        (hide + show) makes it measure again and resize itself - the entries below the name move down."""
        menu = self.parentWidget()
        while menu is not None and not isinstance(menu, QMenu):
            menu = menu.parentWidget()
        if menu is None:
            return
        for act in menu.actions():
            if isinstance(act, QWidgetAction) and act.defaultWidget() is self:
                act.setVisible(False)
                act.setVisible(True)
                break
        scr = menu.screen().availableGeometry() if menu.screen() else None
        if scr is not None and menu.geometry().bottom() > scr.bottom():      # it grew past the bottom of the screen: lift it
            menu.move(menu.x(), max(scr.top(), scr.bottom() - menu.height()))

    def _end_edit(self) -> None:
        ed, self._ed = self._ed, None
        if ed is not None:
            ed.hide()
            ed.deleteLater()
        self.setFixedHeight(HEIGHT)
        self.updateGeometry()
        self._relayout_menu()
        self.update()

    def _commit(self) -> None:
        new = self._ed.name() if self._ed is not None else ""
        self._end_edit()
        if new and new != self.name and "/" not in new and new not in (".", ".."):
            self.renamed.emit(new)

    def _cancel(self) -> None:
        self._end_edit()
