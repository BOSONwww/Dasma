"""Smooth scrolling.

Contains: SmoothScroll mixin (eased wheel scrolling for the file views, Ctrl + wheel emits zoom_requested) and
SmoothWheel (faster, accelerating mouse-wheel glide used by the PDF and text pages of Quick Look).
Both are driven by one shared engine, _Glide: a critically damped spring that is stepped once per display frame.
Send this file for: scroll feel / speed, Ctrl+wheel zoom trigger.
"""
from __future__ import annotations

import math
import os
import statistics
import sys
import time
from collections import deque

from PyQt6.QtCore import QEvent, QObject, QTimer, Qt
from PyQt6.QtWidgets import QAbstractItemView, QAbstractScrollArea

from dasma.files.thumbnails import ThumbPolicy, scroll_begin, scroll_end, set_fast

SETTLE_MS = 110    # the view counts as "at rest" this long after its last movement
FAST_ON = 1000.0   # px/s: faster than this the view "flies" - nobody reads thumbnails, so none are loaded
FAST_OFF = 600.0   # px/s: slower than this for UNFAST_MS the view stopped flying (thumbnails load again)
UNFAST_MS = 90
LOG = bool(os.environ.get("DASMA_SCROLL_LOG"))   # DASMA_SCROLL_LOG=1: print frame statistics after every scroll
VSYNC = True   # step the animation after each real repaint of the view (Qt paces those on the compositor's frame
               # callbacks); False = plain timer only.  NOT QWindow.requestUpdate(): on a widget window that repaints
               # the WHOLE window (sidebar, toolbar, every button) on every frame.

# Runtime multipliers controlled by the Settings window. `speed` scales wheel travel;
# `glide` inversely scales the spring stiffness (higher = longer, softer glide).
_SPEED_SCALE = 1.0
_GLIDE_SCALE = 1.0


def configure(speed: float = 1.0, glide: float = 1.0) -> None:
    """Set global smooth-scroll speed and glide multipliers.

    The main window stores these as percentages and passes them as factors, e.g.
    100% -> 1.0. Values are clamped defensively for callers outside the Settings UI.
    """
    global _SPEED_SCALE, _GLIDE_SCALE
    try:
        speed = float(speed)
    except (TypeError, ValueError):
        speed = 1.0
    try:
        glide = float(glide)
    except (TypeError, ValueError):
        glide = 1.0
    _SPEED_SCALE = min(5.0, max(0.1, speed))
    _GLIDE_SCALE = min(5.0, max(0.1, glide))


class _Glide(QObject):
    """Shared scrolling engine for one scroll area (vertical scrollbar).

    Instead of an exponential ease (which jumps to full speed on the very first frame and stops abruptly) the view
    follows its target with a critically damped spring: speed ramps up and down smoothly, and a new wheel notch
    arriving mid-glide simply moves the target without any kink in the motion.  The spring is integrated
    analytically with the real time between frames, so it looks the same at 60, 144 or 240 Hz and survives stalls.

    A step is taken right after the view has really repainted (Qt delays that repaint until the compositor wants a new
    frame), so the position is sampled once per displayed frame and only the list is repainted; a plain timer runs
    alongside as a watchdog / fallback and when VSYNC is off."""

    def __init__(self, area: QAbstractScrollArea, omega: float):
        super().__init__(area)
        self.area = area
        self.sb = area.verticalScrollBar()
        self.omega = omega                           # spring stiffness (1/s): higher = snappier
        self.pos = self.target = float(self.sb.value())
        self.vel = 0.0
        self.active = False
        self.busy = False                            # True while we move the scrollbar ourselves
        self._last = 0.0
        self._interval = 1.0 / 60.0
        self._hooked = False
        self._tick_pending = False
        self._gaps: deque = deque(maxlen=8)          # recent real gaps between steps (steady cadence -> even steps)
        self._paint_t0 = 0.0
        self._paint_ema = 0.004                      # how long a repaint of this view takes (s)
        self._target = 1.0 / 60.0                    # wanted time between steps: a whole number of display frames
        self._stat: list = []                        # (gap, paint) per step, only with DASMA_SCROLL_LOG
        self._unfast = QTimer(self)
        self._unfast.setSingleShot(True)
        self._unfast.setInterval(UNFAST_MS)
        self._unfast.timeout.connect(self._unfast_now)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._on_timer)
        self._backup = QTimer(self)                  # "if no repaint followed the last step within one frame, step anyway"
        self._backup.setSingleShot(True)             # (a step that moves the view < 1 px repaints nothing, and a
        self._backup.setTimerType(Qt.TimerType.PreciseTimer)   # repaint-paced loop would stall there)
        self._backup.timeout.connect(self._step_if_active)
        self.sb.valueChanged.connect(self._external)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(SETTLE_MS)
        self._settle.timeout.connect(self._settled)

    # -- public ---------------------------------------------------------------------------------------------
    def scroll_by(self, delta: float, omega: float):
        """Move the glide target by `delta` px (relative to where the glide is heading)."""
        self.omega = omega
        self.glide_to((self.target if self.active else float(self.sb.value())) + delta)

    def glide_to(self, v: float):
        if not self.active:
            self.pos, self.vel = float(self.sb.value()), 0.0
        self.target = self._clamp(v)
        self._start()

    def jump(self, v: float):
        self._stop()
        self.pos = self.target = float(v)
        self.vel = 0.0
        self._motion()
        self._set(self.pos)

    # -- internals ------------------------------------------------------------------------------------------
    def _clamp(self, v: float) -> float:
        return min(max(v, self.sb.minimum()), self.sb.maximum())

    def _set(self, v: float):
        self.busy = True
        self.sb.setValue(int(math.floor(v + 0.5)))
        self.busy = False

    def _external(self, v):
        """Scrollbar moved by something else (slider drag, keyboard, code): follow it, drop the glide."""
        if self.busy:
            return
        self._motion()                               # slider drag, keyboard, code: also counts as scrolling
        self._stop()
        self.pos = self.target = float(v)
        self.vel = 0.0

    def _start(self):
        if self.active:
            return
        self.active = True
        scr = self.area.screen()
        hz = (scr.refreshRate() if scr else 60.0) or 60.0
        self._interval = 1.0 / hz
        self._gaps.clear()
        self._target = self._interval
        self._last = time.perf_counter() - self._interval          # the first step covers one whole frame, right now:
        self._timer.setInterval(max(4, round(1000.0 * self._interval)))
        self._timer.start()
        if VSYNC and not self._hooked:
            self.area.viewport().installEventFilter(self)       # watch the view's repaints: they pace the animation
            self._hooked = True
        QTimer.singleShot(0, self._step_if_active)               # first step NOW: nothing is waiting to be repainted yet,
                                                                 # so without this the glide started ~40-60 ms late

    def _motion(self):
        """Any movement: no thumbnail work / garbage collection until the view has been still for SETTLE_MS."""
        scroll_begin()
        self._settle.start()

    def _settled(self):
        scroll_end()                                 # at rest: load what is on screen now
        self._unfast.stop()
        self.area.viewport().update()
        if LOG and self._stat:
            self._report()

    def _unfast_now(self):
        set_fast(False)                              # slowed down: thumbnails of what is on screen load again
        self.area.viewport().update()

    def _report(self):
        gaps = sorted(g * 1000 for g, _p in self._stat)
        paints = sorted(p * 1000 for _g, p in self._stat if p)
        n = len(gaps)
        pc = lambda xs, q: xs[min(len(xs) - 1, int(len(xs) * q))] if xs else 0.0   # noqa: E731
        sys.stderr.write(
            f"[scroll] {n} steps | display {1000 * self._interval:.1f} ms, step target {1000 * self._target:.1f} ms | "
            f"gap ms: median {pc(gaps, .5):.1f} p95 {pc(gaps, .95):.1f} max {gaps[-1]:.1f} | "
            f"repaint ms: median {pc(paints, .5):.1f} p95 {pc(paints, .95):.1f} max {paints[-1] if paints else 0:.1f} | "
            f"steps >1.5x target: {sum(1 for g in gaps if g > 1.5 * 1000 * self._target)}\n")
        self._stat.clear()

    def _stop(self):
        self.active = False
        self._timer.stop()
        self._backup.stop()
        if self._hooked:
            self.area.viewport().removeEventFilter(self)
            self._hooked = False

    def eventFilter(self, obj, e):
        if self.active and e.type() == QEvent.Type.Paint and not self._tick_pending:
            self._paint_t0 = time.perf_counter()
            self._tick_pending = True                            # step once this paint has been handled
            QTimer.singleShot(0, self._paint_tick)
        return False                                             # never swallow it

    def _paint_tick(self):
        self._tick_pending = False
        if not self.active:
            return
        now = time.perf_counter()
        pd = now - self._paint_t0                                # how long the repaint took
        self._paint_ema = 0.8 * self._paint_ema + 0.2 * pd
        # Steps go at a whole number of display frames: if a repaint takes longer than one frame, stepping on every
        # other (third ...) frame gives an even, slightly slower rhythm instead of an irregular fast one.
        k = max(1, math.ceil(1.2 * self._paint_ema / self._interval))
        self._target = k * self._interval
        gap = now - self._last
        if gap < 0.85 * self._target:                            # painted sooner than that: wait out the rest
            QTimer.singleShot(max(1, int(1000.0 * (0.95 * self._target - gap))), self._step_if_active)
            return
        if LOG:
            self._pending_paint = pd
        self._frame()

    def _step_if_active(self):
        if self.active:
            self._frame()

    def _on_timer(self):
        if self._hooked and time.perf_counter() - self._last < 1.5 * self._target:
            return                                               # repaint-paced steps are arriving; this is the watchdog
        self._frame()

    def _frame(self):
        now = time.perf_counter()
        gap = now - self._last
        self._last = now
        if gap <= 0.0:
            return
        self._gaps.append(gap)
        if len(self._gaps) >= 4 and max(self._gaps) < 0.05:
            dt = statistics.median(self._gaps)       # steady rhythm: every step moves the same amount, whatever tiny
        else:                                        # timing noise the event loop added (judder-free at a steady rate)
            dt = min(gap, 0.05)                      # irregular (stall, start): real time, so nothing is lost
        if LOG:
            self._stat.append((gap, getattr(self, "_pending_paint", 0.0)))
            self._pending_paint = 0.0
        lo, hi = self.sb.minimum(), self.sb.maximum()
        self.target = min(max(self.target, lo), hi)
        w = self.omega
        d = self.pos - self.target
        c2 = self.vel + w * d
        e = math.exp(-w * dt)                        # exact critically damped spring step
        d = (d + c2 * dt) * e
        self.vel = (self.vel - w * c2 * dt) * e
        self.pos = self.target + d
        if self.pos < lo or self.pos > hi:           # ran into an edge: stop dead there
            self.pos = min(max(self.pos, lo), hi)
            self.vel = 0.0
        if abs(self.pos - self.target) < 0.5 and abs(self.vel) < 10.0:
            self.pos, self.vel = self.target, 0.0
            self._set(self.pos)
            self._stop()
            return
        sp = abs(self.vel)
        if sp > FAST_ON:
            self._unfast.stop()
            set_fast(True)                           # flying: no thumbnail work until it slows down
        elif sp < FAST_OFF and ThumbPolicy.fast_scroll and not self._unfast.isActive():
            self._unfast.start()
        self._motion()
        self._set(self.pos)
        self._backup.start(max(4, int(1000.0 * self._target)))


class SmoothScroll:
    """Mixin for scroll areas: pixel-exact scrolling with a spring glide.

    Mouse-wheel notches add up into a target the view glides towards at the monitor's frame rate (so fast spinning
    stays continuous instead of stepping row by row).  Touchpad pixel deltas go through the same spring with a much
    stiffer setting, which irons out their uneven event timing.  Keyboard navigation and scrollTo() (arrow keys,
    PageUp/PageDown, Home/End, revealing an item) glide too instead of snapping."""
    SS_STEP = 720       # px per wheel notch (about 20 rows)
    SS_OMEGA = 26.0     # spring stiffness for the wheel: lower = longer, softer glide, higher = snappier
    SS_PAD_OMEGA = 45.0  # same for touchpads (they need to feel direct)
    SS_PAD_GAIN = 5.0   # touchpad pixels -> scrolled pixels
    SS_ACCEL = 1.6      # extra speed for every quick notch in a row
    SS_MAX = 32.0       # top speed multiplier
    SS_GAP = 0.28       # notches closer than this (s) count as one continuous spin
    SS_JUMP = 6         # scrollTo() further away than this many viewport heights jumps instead of gliding

    def _smooth_init(self):
        per_pixel = QAbstractItemView.ScrollMode.ScrollPerPixel
        self.setVerticalScrollMode(per_pixel)
        self.setHorizontalScrollMode(per_pixel)
        self.verticalScrollBar().setSingleStep(28)
        self._ss = _Glide(self, self.SS_OMEGA)
        self._ss_last, self._ss_streak, self._ss_dir = 0.0, 0.0, 0
        self._ss_zoom = 0
        self._ss_gap = 0

    def scrollTo(self, index, hint=QAbstractItemView.ScrollHint.EnsureVisible):
        """Let Qt work out where the item should end up, then glide there instead of snapping."""
        g = getattr(self, "_ss", None)
        if g is None:
            return super().scrollTo(index, hint)
        sb = self.verticalScrollBar()
        shown = sb.value()
        g.busy = True
        try:
            if g.active:                             # judge visibility against where the glide is heading
                sb.setValue(int(round(g.target)))
            super().scrollTo(index, hint)
            dest = sb.value()
            sb.setValue(shown)                       # put the view back; it is painted only after we return
        finally:
            g.busy = False
        if dest == shown and not g.active:
            return
        if abs(dest - shown) > self.viewport().height() * self.SS_JUMP:
            g.jump(dest)
        else:
            g.glide_to(dest)

    def wheelEvent(self, e):
        sb = self.verticalScrollBar()
        pd, ad = e.pixelDelta(), e.angleDelta()
        mods = e.modifiers()
        both = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
        if (mods & both) == both and hasattr(self, "spacing_requested"):
            self._ss_gap += ad.y() or ad.x()                          # Ctrl + Shift + wheel = space between the files
            steps = int(self._ss_gap / 120)                           # (Shift may turn the wheel sideways: x)
            if steps:
                self._ss_gap -= steps * 120
                self.spacing_requested.emit(steps)
            e.accept()
            return
        if (mods & Qt.KeyboardModifier.ControlModifier) and hasattr(self, "zoom_requested"):
            self._ss_zoom += ad.y()                                   # Ctrl + wheel = zoom
            steps = int(self._ss_zoom / 120)
            if steps:
                self._ss_zoom -= steps * 120
                self.zoom_requested.emit(steps)
            e.accept()
            return
        if ((mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier))
                or sb.maximum() <= sb.minimum() or (pd.isNull() and ad.y() == 0)):
            return super().wheelEvent(e)
        g = self._ss
        if not pd.isNull():                      # touchpad
            g.scroll_by(-pd.y() * self.SS_PAD_GAIN * _SPEED_SCALE, self.SS_PAD_OMEGA / _GLIDE_SCALE)
            self._ss_streak = 0.0
            e.accept()
            return
        now = time.monotonic()
        d = 1 if ad.y() > 0 else -1
        notches = abs(ad.y()) / 120.0                                 # high-resolution wheels send fractions
        if now - self._ss_last < self.SS_GAP and d == self._ss_dir:
            self._ss_streak += notches
        else:
            self._ss_streak = 0.0
        self._ss_last, self._ss_dir = now, d
        mult = min(self.SS_MAX, 1.0 + self.SS_ACCEL * self._ss_streak)   # spinning fast = going faster
        g.scroll_by(-ad.y() / 120.0 * self.SS_STEP * _SPEED_SCALE * mult, self.SS_OMEGA / _GLIDE_SCALE)
        e.accept()


class SmoothWheel(QObject):
    """Faster, accelerating mouse-wheel scrolling with a glide, for the preview's scroll areas.

    One notch moves `step`; spinning the wheel quickly builds up speed (up to ~6×) and releasing it lets the view
    coast to a stop.  Touchpads (pixel deltas) go through the same spring, just much stiffer."""
    OMEGA = 26.0         # spring stiffness: lower = softer, longer glide
    PAD_OMEGA = 45.0
    PAD_GAIN = 5.0
    ACCEL = 1.4          # extra speed per quick notch in a row
    MAXMULT = 26.0
    GAP = 0.22           # seconds between notches that still count as "one spin"

    def __init__(self, area: QAbstractScrollArea, step: float = 300.0):
        super().__init__(area)
        self.area, self.step = area, step
        self.glide = _Glide(area, self.OMEGA)
        self.last_t, self.streak, self.dir = 0.0, 0.0, 0
        area.viewport().installEventFilter(self)

    def eventFilter(self, obj, e):
        try:
            if obj is not self.area.viewport() or e.type() != QEvent.Type.Wheel:
                return False
        except RuntimeError:                        # the scroll area was deleted while an event was in flight
            return False
        if e.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return False                            # zoom / horizontal scrolling are handled elsewhere
        sb = self.area.verticalScrollBar()
        if sb.maximum() <= sb.minimum():
            return False
        pd, ad = e.pixelDelta(), e.angleDelta().y()
        if not pd.isNull():                         # touchpad
            self.glide.scroll_by(-pd.y() * self.PAD_GAIN * _SPEED_SCALE, self.PAD_OMEGA / _GLIDE_SCALE)
            self.streak = 0.0
            e.accept()
            return True
        if ad == 0:
            return False
        now = time.monotonic()
        d = 1 if ad > 0 else -1
        notches = abs(ad) / 120.0
        if now - self.last_t < self.GAP and d == self.dir:
            self.streak += notches
        else:
            self.streak = 0.0
        self.last_t, self.dir = now, d
        mult = min(self.MAXMULT, 1.0 + self.ACCEL * self.streak)
        self.glide.scroll_by(-ad / 120.0 * self.step * _SPEED_SCALE * mult, self.OMEGA / _GLIDE_SCALE)
        e.accept()
        return True
