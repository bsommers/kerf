"""Preview window: the job as the machine will run it, drawn from parsed G-code (D4).

The G-code is parsed on a worker thread (``parse_gcode``); the widget then draws segments up to
a time position chosen with the scrubber. Rapids are pale blue, burns red (darker = stronger).
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterable, Sequence

import numpy as np
from PySide6.QtCore import QLineF, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPaintEvent, QPen, QResizeEvent
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from kerf.core.geometry import Rect
from kerf.gcode.parse import parse_gcode
from kerf.gui.controller_bridge import BackgroundCalls
from kerf.plan.ir import Move

DEFAULT_RAPID_MM_MIN = 6000.0
SLIDER_STEPS = 1000
PLAY_SPEEDS: tuple[int, ...] = (1, 2, 5, 10, 25, 50, 100)
DEFAULT_PLAY_SPEED = 10
PLAY_TICK_MS = 33  # about 30 frames a second


class PreviewModel:
    """Segments between consecutive moves with their cumulative run time (Qt-free logic)."""

    def __init__(self, moves: Iterable[Move], rapid_mm_min: float = DEFAULT_RAPID_MM_MIN) -> None:
        ms = list(moves)
        n = max(len(ms) - 1, 0)
        self.x0 = np.zeros(n)
        self.y0 = np.zeros(n)
        self.x1 = np.zeros(n)
        self.y1 = np.zeros(n)
        self.power = np.zeros(n)
        dt = np.zeros(n)
        for i in range(n):
            a, b = ms[i], ms[i + 1]
            self.x0[i], self.y0[i], self.x1[i], self.y1[i] = a.x, a.y, b.x, b.y
            self.power[i] = b.power
            feed = b.feed if b.feed else rapid_mm_min
            dt[i] = math.hypot(b.x - a.x, b.y - a.y) / feed * 60.0
        self.times = np.cumsum(dt)  # seconds at the end of each segment
        self.total_s = float(self.times[-1]) if n else 0.0

    @property
    def count(self) -> int:
        return int(self.times.shape[0])

    def index_at(self, t_s: float) -> int:
        """Number of segments completed at time ``t_s``."""
        return int(np.searchsorted(self.times, t_s, side="right"))


class PlaybackClock:
    """Job-time playhead for the Play button (Qt-free): advances by wall time x speed."""

    def __init__(self) -> None:
        self.t_s = 0.0
        self.total_s = 0.0
        self.playing = False

    def start(self, total_s: float, at_s: float) -> bool:
        """Play from ``at_s``; from the end, start over at 0. Returns whether it plays."""
        self.total_s = max(total_s, 0.0)
        self.t_s = 0.0 if at_s >= self.total_s else max(at_s, 0.0)
        self.playing = self.total_s > 0
        return self.playing

    def pause(self) -> None:
        self.playing = False

    def seek(self, t_s: float) -> None:
        self.t_s = min(max(t_s, 0.0), self.total_s)

    def advance(self, wall_dt_s: float, speed: float) -> float:
        """Move on by ``wall_dt_s`` seconds of wall time; stop at the end of the job."""
        if self.playing:
            self.t_s = min(self.t_s + max(wall_dt_s, 0.0) * speed, self.total_s)
            if self.t_s >= self.total_s:
                self.playing = False
        return self.t_s


class PreviewCanvas(QWidget):
    def __init__(self, bed: Rect) -> None:
        super().__init__()
        self.bed = bed
        self.model = PreviewModel([])
        self.upto = 0
        self._cache: QImage | None = None
        self._cached_upto = 0
        self.setMinimumSize(320, 240)

    def set_model(self, model: PreviewModel) -> None:
        self.model = model
        self.upto = 0
        self._cache = None
        self.update()

    def set_upto(self, n: int) -> None:
        self.upto = min(max(n, 0), self.model.count)
        self.update()

    def resizeEvent(self, ev: QResizeEvent) -> None:  # noqa: N802
        self._cache = None
        super().resizeEvent(ev)

    def _scale(self) -> tuple[float, float, float]:
        w, h = max(self.width(), 1), max(self.height(), 1)
        s = min(w / max(self.bed.width, 1e-6), h / max(self.bed.height, 1e-6))
        return s, (w - self.bed.width * s) / 2, (h - self.bed.height * s) / 2

    def _pt(self, x: float, y: float) -> QPointF:
        s, ox, oy = self._scale()
        return QPointF(ox + (x - self.bed.x0) * s, oy + (self.bed.y1 - y) * s)

    def _draw_segments(self, img: QImage, lo: int, hi: int) -> None:
        m = self.model
        p = QPainter(img)
        rapid: list[QLineF] = []
        burns: dict[int, list[QLineF]] = {}
        for i in range(lo, hi):
            line = QLineF(self._pt(m.x0[i], m.y0[i]), self._pt(m.x1[i], m.y1[i]))
            if m.power[i] > 0:
                burns.setdefault(min(int(m.power[i] * 8), 7), []).append(line)
            else:
                rapid.append(line)
        p.setPen(QPen(QColor(170, 200, 255), 1))
        p.drawLines(rapid)
        for bucket in sorted(burns):
            v = 200 - bucket * 25
            p.setPen(QPen(QColor(v, 0, 0), 1))
            p.drawLines(burns[bucket])
        p.end()

    def paintEvent(self, _ev: QPaintEvent) -> None:  # noqa: N802
        size = self.size()
        if self._cache is None or self._cache.size() != size or self.upto < self._cached_upto:
            self._cache = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
            self._cache.fill(QColor("white"))
            self._cached_upto = 0
        if self.upto > self._cached_upto:
            self._draw_segments(self._cache, self._cached_upto, self.upto)
            self._cached_upto = self.upto
        p = QPainter(self)
        p.drawImage(0, 0, self._cache)
        p.setPen(QPen(QColor(150, 150, 150), 1))
        a, b = self._pt(self.bed.x0, self.bed.y1), self._pt(self.bed.x1, self.bed.y0)
        p.drawRect(QRectF(a, b))
        if 0 < self.upto <= self.model.count:
            i = self.upto - 1
            p.setPen(QPen(QColor(0, 140, 0), 2))
            p.drawEllipse(self._pt(self.model.x1[i], self.model.y1[i]), 4, 4)
        p.end()


class PreviewWindow(QWidget):
    def __init__(
        self, bed: Rect, bg: BackgroundCalls | None = None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Preview")
        self.bg = bg or BackgroundCalls(self)
        self.canvas = PreviewCanvas(bed)
        self.canvas.setObjectName("preview_canvas")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setObjectName("preview_scrubber")
        self.slider.setRange(0, SLIDER_STEPS)
        self.time_label = QLabel("Loading...")
        self.time_label.setObjectName("preview_time")
        self.model = PreviewModel([])
        self.playback = PlaybackClock()
        self.play_button = QPushButton("Play")
        self.play_button.setObjectName("preview_play")
        self.play_button.clicked.connect(self.toggle_play)
        self.speed_box = QComboBox()
        self.speed_box.setObjectName("preview_speed")
        for sp in PLAY_SPEEDS:
            self.speed_box.addItem(f"{sp}x", sp)
        self.speed_box.setCurrentIndex(PLAY_SPEEDS.index(DEFAULT_PLAY_SPEED))
        self.play_timer = QTimer(self)
        self.play_timer.setInterval(PLAY_TICK_MS)
        self.play_timer.timeout.connect(self._on_timer)
        self._last_tick = 0.0
        row = QHBoxLayout()
        row.addWidget(self.play_button)
        row.addWidget(self.speed_box)
        row.addWidget(self.slider, 1)
        row.addWidget(self.time_label)
        lay = QVBoxLayout(self)
        lay.addWidget(self.canvas, 1)
        lay.addLayout(row)
        self.slider.valueChanged.connect(self._on_slider)
        self.resize(720, 560)

    def load_lines(
        self,
        lines: Sequence[str],
        *,
        y_scale: float = 1.0,
        s_max: int = 1000,
        rapid_mm_min: float = DEFAULT_RAPID_MM_MIN,
    ) -> None:
        """Parse off the GUI thread, then show the whole job (scrubber at the end)."""
        self.time_label.setText("Parsing...")

        def work() -> PreviewModel:
            return PreviewModel(parse_gcode(lines, y_scale, s_max), rapid_mm_min)

        self.bg.submit(
            work, self.set_model, lambda exc: self.time_label.setText(f"Cannot preview: {exc}")
        )

    def set_model(self, model: PreviewModel) -> None:
        self._stop_playing()
        self.model = model
        self.canvas.set_model(model)
        self.slider.setValue(SLIDER_STEPS)
        self._on_slider(SLIDER_STEPS)

    def seconds_at_slider(self) -> float:
        return self.model.total_s * self.slider.value() / SLIDER_STEPS

    def _on_slider(self, _v: int) -> None:
        t = self.seconds_at_slider()
        self.playback.seek(t)  # dragging while playing moves the playhead
        self._show_time(t)

    def _show_time(self, t: float) -> None:
        self.canvas.set_upto(self.model.index_at(t))
        self.time_label.setText(f"{t:.1f} s of {self.model.total_s:.1f} s")

    # ------------------------------------------------------------------ playback
    def speed(self) -> int:
        return int(self.speed_box.currentData() or DEFAULT_PLAY_SPEED)

    def toggle_play(self) -> None:
        if self.playback.playing:
            self._stop_playing()
            return
        if not self.playback.start(self.model.total_s, self.seconds_at_slider()):
            return
        self._show_playhead()
        self.play_button.setText("Pause")
        self._last_tick = time.monotonic()
        self.play_timer.start()

    def _stop_playing(self) -> None:
        self.playback.pause()
        self.play_timer.stop()
        self.play_button.setText("Play")

    def _on_timer(self) -> None:
        now = time.monotonic()
        dt, self._last_tick = now - self._last_tick, now
        self.tick(dt)

    def tick(self, wall_dt_s: float) -> None:
        """Advance playback by ``wall_dt_s`` seconds of wall time (the timer calls this)."""
        if not self.playback.playing:
            return
        t = self.playback.advance(wall_dt_s, self.speed())
        self._show_playhead()
        if t >= self.model.total_s:
            self._stop_playing()

    def _show_playhead(self) -> None:
        t = self.playback.t_s
        total = self.model.total_s
        self.slider.blockSignals(True)  # the slider follows; it must not seek back
        self.slider.setValue(round(SLIDER_STEPS * t / total) if total > 0 else SLIDER_STEPS)
        self.slider.blockSignals(False)
        self._show_time(t)
