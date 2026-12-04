"""The Camera dock: start/stop, live or snapshot overlay, opacity, and the calibration wizard.

The camera runs on its own thread (``CameraService``). Its callbacks only emit Qt signals on a
bridge object; those queue to the GUI thread, where the frame is warped onto the bed and shown
as a background item of the canvas scene.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QImage, QPixmap, QTransform
from PySide6.QtWidgets import (
    QComboBox,
    QGraphicsPixmapItem,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from kerf.app.camera_service import CameraEvent, CameraLost, CameraOpened, CameraService
from kerf.app.context import AppContext
from kerf.app.services import JobService
from kerf.core.camera import CameraCalibration
from kerf.core.errors import KerfError
from kerf.core.geometry import Rect
from kerf.gui.canvas import CanvasScene
from kerf.vision.overlay import warp_to_bed

OVERLAY_PX_PER_MM = 2.0
OVERLAY_Z = -100.0


def ndarray_to_qimage(img: np.ndarray) -> QImage:
    """A gray or BGR uint8 array as an independent ``QImage``."""
    arr = np.ascontiguousarray(img)
    h, w = int(arr.shape[0]), int(arr.shape[1])
    fmt = QImage.Format.Format_Grayscale8 if arr.ndim == 2 else QImage.Format.Format_BGR888
    return QImage(arr.data, w, h, int(arr.strides[0]), fmt).copy()


class CameraBridge(QObject):
    """Carries camera-thread callbacks to the GUI thread (queued signals)."""

    frame = Signal(object)
    camera_event = Signal(object)


class CameraOverlayItem(QGraphicsPixmapItem):
    """The bed-aligned camera picture; local pixel (u, v) is bed point (x0 + u/ppm, y1 - v/ppm)."""

    def __init__(self) -> None:
        super().__init__()
        self.setZValue(OVERLAY_Z)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def show_image(self, img: np.ndarray, bed: Rect, px_per_mm: float) -> None:
        self.setPixmap(QPixmap.fromImage(ndarray_to_qimage(img)))
        self.setTransform(QTransform(1 / px_per_mm, 0.0, 0.0, -1 / px_per_mm, bed.x0, bed.y1))


class CameraDock(QWidget):
    def __init__(
        self,
        ctx: AppContext,
        scene: CanvasScene,
        job_service: Callable[[], JobService | None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.scene = scene
        self.job_service = job_service or (lambda: None)
        self.bridge = CameraBridge(self)
        self.service = CameraService(
            ctx, on_frame=self.bridge.frame.emit, on_event=self.bridge.camera_event.emit
        )
        self.item = CameraOverlayItem()
        self.item.setOpacity(self.service.overlay.opacity)
        self.item.setVisible(False)
        scene.set_background_item(self.item)
        self._cal: CameraCalibration | None = None

        self.start_button = QPushButton("Start camera")
        self.start_button.setObjectName("camera_start")
        self.mode_box = QComboBox()
        self.mode_box.setObjectName("camera_mode")
        self.mode_box.addItems(["Live", "Snapshot"])
        self.snapshot_button = QPushButton("Take snapshot")
        self.snapshot_button.setObjectName("camera_snapshot")
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setObjectName("camera_opacity")
        self.opacity.setRange(0, 100)
        self.opacity.setValue(round(self.service.overlay.opacity * 100))
        self.calibrate_button = QPushButton("Calibrate...")
        self.calibrate_button.setObjectName("camera_calibrate")
        self.status = QLabel("Camera off.")
        self.status.setObjectName("camera_status")
        self.status.setWordWrap(True)
        self.setup_label = QLabel("")
        self.setup_label.setObjectName("camera_setup")

        row = QHBoxLayout()
        row.addWidget(self.start_button)
        row.addWidget(self.calibrate_button)
        mode_row = QHBoxLayout()
        mode_row.addWidget(self.mode_box)
        mode_row.addWidget(self.snapshot_button)
        lay = QVBoxLayout(self)
        lay.addLayout(row)
        lay.addLayout(mode_row)
        lay.addWidget(QLabel("Overlay opacity"))
        lay.addWidget(self.opacity)
        lay.addWidget(self.setup_label)
        lay.addWidget(self.status)
        lay.addStretch(1)

        self.start_button.clicked.connect(self.toggle_camera)
        self.mode_box.currentIndexChanged.connect(self._on_mode)
        self.snapshot_button.clicked.connect(self.take_snapshot)
        self.opacity.valueChanged.connect(self.set_opacity)
        self.calibrate_button.clicked.connect(self.open_wizard)
        self.bridge.frame.connect(self._on_frame)
        self.bridge.camera_event.connect(self._on_event)
        self.destroyed.connect(self.service.stop)
        self.refresh_calibration()

    # ------------------------------------------------------------------ calibration state
    def refresh_calibration(self) -> None:
        try:
            self._cal = self.service.calibration()
        except KerfError as exc:
            self._cal = None
            self.status.setText(str(exc))
        self._update_setup_label()
        self.refresh_overlay()

    def _update_setup_label(self) -> None:
        name = self.service.setup_name
        al = self._cal.alignments.get(name) if self._cal is not None else None
        note = " (approximate)" if name == "rotary" else ""
        if al is None:
            self.setup_label.setText(f"Setup '{name}': not aligned")
        else:
            self.setup_label.setText(
                f"Setup '{name}'{note}: aligned, residual {al.residual_mm:.2f} mm"
            )

    # ------------------------------------------------------------------ controls
    def toggle_camera(self) -> None:
        if self.service.running:
            self.service.stop()
            self.start_button.setText("Start camera")
            self.status.setText("Camera off.")
        else:
            self.status.setText("Opening camera...")
            self.start_button.setText("Stop camera")
            self.service.start()

    def set_opacity(self, percent: int) -> None:
        value = min(100, max(0, int(percent))) / 100.0
        self.service.overlay.opacity = value
        self.item.setOpacity(value)

    def _on_mode(self, index: int) -> None:
        self.service.overlay.mode = "snapshot" if index == 1 else "live"
        self.refresh_overlay()

    def take_snapshot(self) -> None:
        if self.service.overlay.snapshot():
            self.mode_box.setCurrentIndex(1)
            self.refresh_overlay()
        else:
            self.status.setText("No frame yet to snapshot.")

    def open_wizard(self) -> None:
        from kerf.gui.camera_wizard import CameraWizard

        wiz = CameraWizard(self.service, self.job_service, self)
        wiz.exec()
        self.refresh_calibration()

    # ------------------------------------------------------------------ frames and events
    def _on_event(self, event: CameraEvent) -> None:
        if isinstance(event, CameraOpened):
            self.status.setText("Camera running.")
        elif isinstance(event, CameraLost):
            self.start_button.setText("Start camera")
            self.status.setText(f"Camera lost ({event.reason}); showing the last frame.")

    def _on_frame(self, _frame: object) -> None:
        if self.service.overlay.mode == "live":
            self.refresh_overlay()

    def refresh_overlay(self) -> None:
        """Warp the frame for the current mode onto the bed; hide the overlay if it cannot be."""
        frame = self.service.overlay.frame()
        al = self._cal.alignments.get(self.service.setup_name) if self._cal is not None else None
        if frame is None or al is None:
            self.item.setVisible(False)
            return
        m = self.scene.machine
        bed = Rect(0.0, 0.0, m.bed_w_mm, m.bed_h_mm)
        try:
            img = warp_to_bed(
                frame, self._cal.lens if self._cal else None, al, OVERLAY_PX_PER_MM, bed
            )
        except KerfError as exc:
            self.item.setVisible(False)
            self.status.setText(str(exc))
            return
        self.item.show_image(img, bed, OVERLAY_PX_PER_MM)
        self.item.setVisible(True)
