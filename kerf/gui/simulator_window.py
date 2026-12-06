"""Virtual A5: watch the laser head move and burn marks appear while a job streams to FakeGrbl.

A dry run with no hardware. A ~30 Hz timer pulls the fake's trace incrementally (bounded per
tick) into a burn-layer QImage; the head marker and labels follow ``head()``. Y is up, like the
canvas. Rapids are pale blue, burns red (darker = stronger), as in the preview window.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QColor, QImage, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from kerf.app.simulator import (
    SPEEDS,
    SimFrame,
    SimSource,
    TracePuller,
    status_texts,
    time_scale_for,
)
from kerf.core.geometry import Rect
from kerf.core.machine import MachineProfile

PX_PER_MM = 2.0
TICK_MS = 33


def work_area_of(machine: MachineProfile) -> Rect | None:
    """The honeycomb working area from the profile's fixtures, if it has one."""
    for fx in machine.fixtures:
        if "honeycomb" in fx.id.lower() or "honeycomb" in fx.name.lower():
            return Rect(fx.x_mm, fx.y_mm, fx.x_mm + fx.w_mm, fx.y_mm + fx.h_mm)
    return None


class BedView(QWidget):
    def __init__(self, bed_w: float, bed_h: float, area: Rect | None) -> None:
        super().__init__()
        self.bed_w, self.bed_h, self.area = bed_w, bed_h, area
        self.head: tuple[float, float] | None = None
        self.glow = False
        self.layer = QImage(
            round(bed_w * PX_PER_MM),
            round(bed_h * PX_PER_MM),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        self.clear()
        self.setMinimumSize(360, 340)

    def clear(self) -> None:
        self.layer.fill(Qt.GlobalColor.transparent)
        self.update()

    def _ipt(self, x: float, y: float) -> QPointF:
        return QPointF(x * PX_PER_MM, (self.bed_h - y) * PX_PER_MM)

    def draw(self, frame: SimFrame) -> None:
        p = QPainter(self.layer)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        for s in frame.segs:
            if s.power > 0:
                v = 235 - int(min(s.power, 1.0) * 200)
                pen = QPen(QColor(v, 0, 0), 2)
            else:
                pen = QPen(QColor(170, 200, 255), 1)
            p.setPen(pen)
            p.drawLine(self._ipt(s.x0, s.y0), self._ipt(s.x1, s.y1))
        p.end()
        self.head = (frame.x, frame.y)
        self.glow = frame.power > 0
        self.update()

    def _target(self) -> tuple[float, QPointF]:
        s = min(self.width() / self.bed_w, self.height() / self.bed_h)
        return s, QPointF((self.width() - self.bed_w * s) / 2, (self.height() - self.bed_h * s) / 2)

    def paintEvent(self, _ev: QPaintEvent) -> None:  # noqa: N802
        s, o = self._target()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        bed = QRectF(o.x(), o.y(), self.bed_w * s, self.bed_h * s)
        p.fillRect(bed, QColor(250, 250, 245))
        if self.area is not None:
            a = self.area
            p.setPen(QPen(QColor(190, 170, 120), 1, Qt.PenStyle.DashLine))
            p.drawRect(
                QRectF(o.x() + a.x0 * s, o.y() + (self.bed_h - a.y1) * s, a.width * s, a.height * s)
            )
        p.drawImage(bed, self.layer)
        p.setPen(QPen(QColor(120, 120, 120), 1))
        p.drawRect(bed)
        if self.head is not None:
            c = QPointF(o.x() + self.head[0] * s, o.y() + (self.bed_h - self.head[1]) * s)
            if self.glow:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 80, 0, 90))
                p.drawEllipse(c, 12, 12)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(0, 140, 0), 2))
            p.drawEllipse(c, 5, 5)
            p.drawLine(QPointF(c.x() - 9, c.y()), QPointF(c.x() + 9, c.y()))
            p.drawLine(QPointF(c.x(), c.y() - 9), QPointF(c.x(), c.y() + 9))
        p.end()


class SimulatorWindow(QWidget):
    def __init__(self, machine: MachineProfile, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Virtual A5 (dry run, no hardware)")
        self.view = BedView(machine.bed_w_mm, machine.bed_h_mm, work_area_of(machine))
        self.view.setObjectName("sim_view")
        self.speed_box = QComboBox()
        self.speed_box.setObjectName("sim_speed")
        for n in SPEEDS:
            self.speed_box.addItem(f"{n}x", n)
        self.clear_button = QPushButton("Clear trail")
        self.clear_button.setObjectName("sim_clear")
        self.pos_label = QLabel()
        self.pos_label.setObjectName("sim_position")
        self.state_label = QLabel()
        self.state_label.setObjectName("sim_state")
        self.power_label = QLabel()
        self.power_label.setObjectName("sim_power")
        top = QHBoxLayout()
        top.addWidget(QLabel("Speed"))
        top.addWidget(self.speed_box)
        top.addWidget(self.clear_button)
        top.addStretch(1)
        row = QHBoxLayout()
        for lab in (self.pos_label, self.state_label, self.power_label):
            row.addWidget(lab)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.view, 1)
        lay.addLayout(row)
        self._fake: SimSource | None = None
        self._puller: TracePuller | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self.tick)
        self.speed_box.currentIndexChanged.connect(self._apply_speed)
        self.clear_button.clicked.connect(self.clear_trail)
        self._show_frame(None)
        self.resize(640, 640)

    @property
    def attached(self) -> bool:
        return self._fake is not None

    @property
    def speed(self) -> int:
        return int(self.speed_box.currentData())

    def attach(self, fake: SimSource) -> None:
        self.detach()
        self._fake = fake
        self._puller = TracePuller(fake)
        self.view.clear()
        self._apply_speed()
        self._timer.start()
        self.tick()

    def detach(self) -> None:
        self._timer.stop()
        self._fake = None
        self._puller = None
        self.view.head = None
        self.view.glow = False
        self.view.update()
        self._show_frame(None)

    def tick(self) -> None:
        if self._puller is None:
            return
        frame = self._puller.pull()
        self.view.draw(frame)
        self._show_frame(frame)

    def clear_trail(self) -> None:
        self.view.clear()
        if self._puller is not None:
            self._puller.skip_to_now()

    def _apply_speed(self, _i: int = 0) -> None:
        if self._fake is not None:
            self._fake.set_time_scale(time_scale_for(self.speed))

    def _show_frame(self, frame: SimFrame | None) -> None:
        pos, state, power = status_texts(frame)
        self.pos_label.setText(pos)
        self.state_label.setText(state)
        self.power_label.setText(power)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self.detach()
        super().closeEvent(event)
