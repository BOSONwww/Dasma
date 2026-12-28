"""The page of one tool: file list, options, output folder, Start button, progress, log.

Contains: ToolForm. Tools may define preview(files, opts) -> [lines] for a
Preview button and undo_label + undo(...) for an "Undo last run" button.
Send this file for: anything inside a tool's page.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QThreadPool, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
    QVBoxLayout, QWidget,
)

from dasma.core.formatting import human_size, natural_key
from dasma.core.opener import open_path
from dasma.tools.base import ToolCtx, ToolJob, ToolSignals
from dasma.widgets.buttons import HoverButton
from dasma.widgets.controls import Check, Combo, edit

if TYPE_CHECKING:  # only for readers / IDEs — never runs, so it cannot create import cycles
    from dasma.tools.page import ToolsPage

LOG_BLOCKS = 800          # the log is bounded, however chatty a tool gets


class ToolForm(QWidget):
    """Page for one tool: input files, its options, output folder, run / cancel, log."""
    files_changed = pyqtSignal()
    back = pyqtSignal()

    def __init__(self, page: "ToolsPage", cls):
        super().__init__()
        self.page, self.win = page, page.win
        self.tool = cls()
        self.tool.form = self
        self.busy = False
        self._sig = None
        self._ctx = None
        self._outputs: list = []
        self.setAcceptDrops(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 4, 0)
        root.setSpacing(8)

        # one-line header: back · title · desc (elides) · category chip
        head = QHBoxLayout()
        head.setSpacing(10)
        bb = HoverButton("back", 16, 34, 34)
        bb.setAccessibleName("All tools")
        bb.clicked.connect(lambda _=False: self.back.emit())
        head.addWidget(bb)
        t = QLabel(cls.title)
        t.setObjectName("ttitle")
        head.addWidget(t)
        d = QLabel(cls.desc)
        d.setObjectName("tsub")
        d.setMinimumWidth(0)
        d.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        d.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        head.addWidget(d, 1)
        cat = QLabel(getattr(cls, "category", "Custom"))
        cat.setObjectName("tchip")
        head.addWidget(cat)
        root.addLayout(head)

        # missing dependencies: a proper warning card with a copyable line
        miss = cls.missing()
        self.warn = QFrame()
        self.warn.setObjectName("twarncard")
        wl = QHBoxLayout(self.warn)
        wl.setContentsMargins(14, 10, 10, 10)
        wl.setSpacing(10)
        self.warn_text = QLabel(
            f"Missing: {', '.join(miss)}.\nInstall with:  sudo pacman -S {cls.hint}" if miss else "")
        self.warn_text.setObjectName("twarntext")
        self.warn_text.setWordWrap(True)
        self.warn_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        wl.addWidget(self.warn_text, 1)
        self.b_copy_install = self._btn("Copy install command", self._copy_install)
        wl.addWidget(self.b_copy_install)
        self.warn.setVisible(bool(miss))
        root.addWidget(self.warn)

        sc = QScrollArea()
        sc.setObjectName("tscroll")
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sc.setStyleSheet("QScrollArea{background:transparent;border:none;}"
                         "QScrollArea>QWidget>QWidget{background:transparent;}")
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 8, 4)
        bl.setSpacing(10)
        bl.addWidget(self._input_card())
        self.opt_card, ov = self._card("Options")
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(8)
        self.grid.setColumnStretch(1, 1)
        self.grid.setColumnMinimumWidth(0, 180)   # one label column, aligned fields (D17)
        ov.addLayout(self.grid)
        self._orow = 0
        bl.addWidget(self.opt_card)
        self.tool.build(self)
        self.opt_card.setVisible(self._orow > 0)
        if not cls.inplace:
            bl.addWidget(self._output_card())
        bl.addStretch(1)
        sc.setWidget(body)
        root.addWidget(sc, 1)

        # action row: preview / undo · run / cancel · progress pill · %
        row = QHBoxLayout()
        row.setSpacing(8)
        self.b_preview = self._btn("Preview", self._preview)
        self.b_preview.setVisible(self.tool.has_preview)
        row.addWidget(self.b_preview)
        self.b_undo = self._btn(self.tool.undo_label or "Undo", self._undo)
        self.b_undo.setVisible(self.tool.has_undo_hook)
        row.addWidget(self.b_undo)
        self.b_run = QPushButton(cls.run_label)
        self.b_run.setObjectName("trun")
        self.b_run.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_run.clicked.connect(self._run)
        row.addWidget(self.b_run)
        self.b_cancel = QPushButton("Cancel")
        self.b_cancel.setObjectName("tbtn")
        self.b_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_cancel.clicked.connect(self._cancel)
        self.b_cancel.hide()
        row.addWidget(self.b_cancel)
        self.bar = QProgressBar()
        self.bar.setObjectName("tprog")
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.bar.setFixedHeight(10)
        self.bar.setMinimumWidth(60)
        self.bar.hide()                   # no stray progress track until running (D17)
        row.addWidget(self.bar, 1)
        self.pct = QLabel("")
        self.pct.setObjectName("tsub")
        self.pct.setFixedWidth(42)
        self.pct.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.pct.hide()
        row.addStretch(1)
        row.addWidget(self.pct)
        root.addLayout(row)

        srow = QHBoxLayout()
        srow.setSpacing(8)
        self.status = QLabel("")
        self.status.setObjectName("tsub")
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.b_show = self._btn("Show in folder", self._show_folder)
        self.b_show.hide()
        self.b_open = self._btn(
            "Open result", lambda: open_path(self._outputs[0]) if self._outputs else None)
        self.b_open.hide()
        srow.addWidget(self.status, 1)
        srow.addWidget(self.b_open)
        srow.addWidget(self.b_show)
        root.addLayout(srow)

        self.log = QPlainTextEdit()
        self.log.setObjectName("tlog")
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(LOG_BLOCKS)
        self.log.setMaximumHeight(170)
        self.log.hide()
        root.addWidget(self.log)
        self.refresh_undo()

    # ── building blocks ──
    def _card(self, title: str):
        fr = QFrame()
        fr.setObjectName("tcard")
        v = QVBoxLayout(fr)
        v.setContentsMargins(14, 12, 14, 14)
        v.setSpacing(8)
        lab = QLabel(title.upper())
        lab.setObjectName("tsec")
        v.addWidget(lab)
        return fr, v

    def _btn(self, text: str, fn):
        b = QPushButton(text)
        b.setObjectName("tbtn")
        b.setStyleSheet("QPushButton#tbtn{padding:0 16px;}")   # breathing room inside the pill (D17)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(lambda _=False: fn())
        return b

    def _input_card(self) -> QFrame:
        fr, v = self._card(self.tool.in_title)
        self.count = QLabel("")
        self.count.setObjectName("tsub")
        v.addWidget(self.count)
        self.list = QListWidget()
        self.list.setObjectName("tflist")
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.list.itemSelectionChanged.connect(self._sync_buttons)
        v.addWidget(self.list)
        row = QHBoxLayout()
        row.setSpacing(6)
        if self.tool.files:
            row.addWidget(self._btn("Add files…", self._pick_files))
        if self.tool.dirs:
            row.addWidget(self._btn("Add folder…", self._pick_dir))
        row.addWidget(self._btn("From selection", self._from_selection))
        row.addStretch(1)
        self.b_remove = self._btn("Remove", self._remove)
        self.b_clear = self._btn("Clear", self._clear)
        row.addWidget(self.b_remove)
        row.addWidget(self.b_clear)
        v.addLayout(row)
        self._after_change(emit=False)
        return fr

    def _output_card(self) -> QFrame:
        fr, v = self._card("Output")
        self.same = Check(self.tool.out_text, True)
        v.addWidget(self.same)
        self.out_row = QHBoxLayout()
        self.out_row.setSpacing(6)
        self.out_edit = edit("", "Output folder")
        self.b_out = self._btn("Browse…", self._pick_out)
        self.out_row.addWidget(self.out_edit, 1)
        self.out_row.addWidget(self.b_out)
        v.addLayout(self.out_row)
        self.out_edit.hide()          # no dead disabled field while "next to" is on
        self.b_out.hide()
        self.same.toggled.connect(self._same_toggled)
        return fr

    def _same_toggled(self, on: bool):
        self.out_edit.setVisible(not on)
        self.b_out.setVisible(not on)
        if not on and not self.out_edit.text():
            self.out_edit.setText(self.win.cwd or str(Path.home()))

    def _copy_install(self):
        QApplication.clipboard().setText(f"sudo pacman -S {self.tool.hint}")
        self.page.say("Install command copied")

    # ── API for tools ──
    def row(self, label: str, w: QWidget, hint: str = "") -> QWidget:
        r = self._orow
        self._orow += 1
        if label:
            lab = QLabel(label)
            lab.setObjectName("tlabel")
            lab.setWordWrap(True)
            self.grid.addWidget(lab, r, 0, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        cell = w
        if hint:                       # hint under the widget: narrow windows keep both
            cell = QWidget()
            cv = QVBoxLayout(cell)
            cv.setContentsMargins(0, 0, 0, 0)
            cv.setSpacing(2)
            cv.addWidget(w)
            h = QLabel(hint)
            h.setObjectName("thint")
            h.setWordWrap(True)
            cv.addWidget(h)
        if isinstance(w, Combo):
            w.setMinimumWidth(280)                # combos share the field column width
            w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.grid.addWidget(cell, r, 1)
        elif isinstance(w, Check) and not hint:
            self.grid.addWidget(cell, r, 1, Qt.AlignmentFlag.AlignLeft)
        else:
            self.grid.addWidget(cell, r, 1)
        return w

    def files(self) -> list:
        return [Path(self.list.item(i).data(Qt.ItemDataRole.UserRole))
                for i in range(self.list.count())]

    # ── the file list ──
    def add_paths(self, paths: list):
        t = self.tool
        have = {self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())}
        good = [str(p) for p in paths if t.accepts(str(p))]
        if len(good) < len(paths):
            self.page.say(f"Skipped {len(paths) - len(good)} unsupported item(s)")
        new = sorted((p for p in good if p not in have),
                     key=lambda s: natural_key(os.path.basename(s)))
        for p in new:
            it = QListWidgetItem(os.path.basename(p))
            it.setData(Qt.ItemDataRole.UserRole, p)
            self.list.addItem(it)
        if new:
            self._after_change()

    def _refresh_labels(self):
        names = [os.path.basename(self.list.item(i).data(Qt.ItemDataRole.UserRole))
                 for i in range(self.list.count())]
        dupes = {n for n in names if names.count(n) > 1}
        total = 0
        for i in range(self.list.count()):
            it = self.list.item(i)
            p = Path(it.data(Qt.ItemDataRole.UserRole))
            label = p.name + ("/" if p.is_dir() else "")
            if p.name in dupes:
                label += f"  ·  {p.parent.name}/"
            if p.is_file():
                try:
                    size = p.stat().st_size
                    total += size
                    label += f"  ·  {human_size(size)}"
                except OSError:
                    pass
            elif p.is_dir():
                label += "  ·  folder"
            it.setText(label)
        return total

    def _after_change(self, emit: bool = True):
        n = self.list.count()
        total = self._refresh_labels() if n else 0
        if n:
            text = f"{n} item(s)"
            if total:
                text += f" · {human_size(total)}"
            self.count.setText(text)
        else:
            self.count.setText(self.tool.drop_hint)
        self.list.setFixedHeight(max(54, min(150, 28 * n + 10)))
        self._sync_buttons()
        if emit:
            self.files_changed.emit()

    def _sync_buttons(self):
        if hasattr(self, "b_remove"):
            self.b_remove.setEnabled(bool(self.list.selectedItems()) and not self.busy)
            self.b_clear.setEnabled(self.list.count() > 0 and not self.busy)

    def _start_dir(self) -> str:
        return self.win.cwd or str(Path.home())

    def _pick_files(self):
        t = self.tool
        flt = ("Supported files (" + " ".join(f"*.{e}" for e in sorted(t.exts)) + ");;All files (*)"
               if t.exts else "All files (*)")
        paths, _ = QFileDialog.getOpenFileNames(self, "Add files", self._start_dir(), flt)
        self.add_paths(paths)

    def _pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Add folder", self._start_dir())
        if d:
            self.add_paths([d])

    def _from_selection(self):
        sel = self.win.active.selected_paths()
        if sel:
            self.add_paths(sel)
        else:
            self.page.say("Nothing is selected in the folder view")

    def _remove(self):
        for it in self.list.selectedItems():
            self.list.takeItem(self.list.row(it))
        self._after_change()

    def _clear(self):
        self.list.clear()
        self._after_change()

    def _pick_out(self):
        d = QFileDialog.getExistingDirectory(self, "Output folder",
                                             self.out_edit.text() or self._start_dir())
        if d:
            self.out_edit.setText(d)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.add_paths([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])
        e.acceptProposedAction()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            if self.busy:
                self._cancel()
            elif isinstance(self.focusWidget(), QLineEdit) and self.focusWidget().text():
                self.focusWidget().clearFocus()
            else:
                self.back.emit()
            e.accept()
            return
        if e.key() == Qt.Key.Key_Delete and self.list.hasFocus() and not self.busy:
            self._remove()
            e.accept()
            return
        super().keyPressEvent(e)

    # ── preview / undo ──
    def refresh_undo(self):
        if hasattr(self, "b_undo"):
            self.b_undo.setEnabled(not self.busy and self.tool.has_undo())

    def _preview(self):
        if self.busy:
            return
        files = self.files()
        if len(files) < self.tool.min_files:
            self.page.say("Add something first")
            return
        o = self.tool.options()
        err = self.tool.validate(files, o)
        if err:
            self.page.say(err)
            return
        try:
            lines = self.tool.preview(files, o)
        except Exception as e:  # noqa: BLE001
            lines = [f"Preview failed: {e}"]
        self.log.clear()
        self.log.show()
        self.log.appendPlainText("Preview — nothing has been changed yet:")
        for line in lines[:400]:
            self.log.appendPlainText(str(line))
        self.status.setText(f"Preview · {len(lines)} line(s)")

    def _undo(self):
        if self.busy or not self.tool.has_undo():
            return
        self._start_job([], None, {}, action="undo", status="Undoing …")

    # ── running ──
    def _run(self):
        if self.busy:
            return
        t = self.tool
        miss = t.missing()
        if miss:
            self.page.say("Missing: " + ", ".join(miss))
            return
        files = self.files()
        if len(files) < t.min_files:
            self.page.say("Add something first")
            return
        o = t.options()
        err = t.validate(files, o)
        if err:
            self.page.say(err)
            return
        outdir = None
        if not t.inplace and not self.same.isChecked():
            txt = self.out_edit.text().strip()
            if not txt:
                self.page.say("Choose an output folder")
                return
            outdir = Path(txt).expanduser()
            try:
                outdir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                self.page.say(str(e))
                return
        self._start_job(files, outdir, o, action="run", status="Working …")

    def _start_job(self, files, outdir, o, action, status):
        self._busy(True)
        self.log.clear()
        self.log.show()
        self.status.setText(status)
        self.pct.setText("")
        self.b_show.hide()
        self.b_open.hide()
        sig = ToolSignals()
        sig.log.connect(self._on_log)
        sig.progress.connect(self._on_progress)
        sig.finished.connect(self._done)
        self._sig, self._ctx = sig, ToolCtx(sig)
        QThreadPool.globalInstance().start(
            ToolJob(self.tool, self._ctx, files, outdir, o, action=action))

    def _cancel(self):
        if self._ctx is not None and self.busy:
            self._ctx.cancel()
            self.status.setText("Cancelling …")

    def _busy(self, on: bool):
        self.busy = on
        self.b_run.setEnabled(not on)
        self.b_preview.setEnabled(not on)
        self.b_cancel.setVisible(on)
        self.refresh_undo()
        self._sync_buttons()
        self.bar.setVisible(on)
        self.pct.setVisible(on)
        if on:
            self.bar.setRange(0, 0)

    def _on_log(self, s: str):
        self.log.appendPlainText(s)

    def _on_progress(self, v: float):
        if v < 0:
            self.bar.setRange(0, 0)
            self.pct.setText("")
        else:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(max(0.0, min(1.0, v)) * 1000))
            self.pct.setText(f"{round(max(0.0, min(1.0, v)) * 100)}%")

    def _prune_missing(self):
        gone = [self.list.item(i) for i in range(self.list.count())
                if not os.path.lexists(self.list.item(i).data(Qt.ItemDataRole.UserRole))]
        for it in gone:
            self.list.takeItem(self.list.row(it))
        if gone:
            self._after_change()

    def _done(self, outputs: list, err: str):
        self._busy(False)
        self.bar.setRange(0, 1000)
        failed = self._ctx.failed if self._ctx else 0
        self._outputs = outputs
        self._prune_missing()
        self.refresh_undo()
        if err == "cancelled":
            self.bar.setValue(0)
            self.pct.setText("")
            self.status.setText("Cancelled — partial results were removed")
            self.page.say("Cancelled")
            return
        if err:
            self.bar.setValue(0)
            self.pct.setText("")
            self.status.setText("Failed: " + err.splitlines()[-1][:160])
            self.page.say("Failed — see the log")
            return
        self.bar.setValue(1000)
        self.pct.setText("100%")
        msg = f"Done · {len(outputs)} result(s)" if outputs else "Done"
        if failed:
            msg += f" · {failed} failed (see the log)"
        self.status.setText(msg)
        self.page.say(msg)
        self.b_show.setVisible(bool(outputs))
        self.b_open.setVisible(bool(outputs))

    def _show_folder(self):
        if self._outputs:
            self.win.navigate(str(Path(self._outputs[0]).parent))
