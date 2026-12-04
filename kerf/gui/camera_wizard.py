"""Camera wizard: lens calibration (10+ chessboard views) and bed alignment per setup profile."""

from __future__ import annotations

from collections.abc import Callable

import cv2
import numpy as np
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QMouseEvent, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QLabel,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from kerf.app.camera_service import CameraService
from kerf.app.services import JobService
from kerf.core.errors import KerfError
from kerf.core.geometry import Pt
from kerf.gui.camera_dock import ndarray_to_qimage
from kerf.vision.align import WARN_RESIDUAL_MM
from kerf.vision.lens import MIN_FRAMES, find_board
from kerf.vision.targets import detect_crosses

MAX_LENS_VIEWS = 40
DISPLAY_MAX_W = 640


class ClickImage(QLabel):
    """Shows a frame scaled down; a left click reports the position in frame pixels."""

    clicked = Signal(QPointF)

    def __init__(self) -> None:
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._scale = 1.0

    def set_frame(self, img: np.ndarray) -> None:
        w = int(img.shape[1])
        self._scale = min(1.0, DISPLAY_MAX_W / w)
        pm = QPixmap.fromImage(ndarray_to_qimage(img))
        self.setPixmap(pm.scaledToWidth(round(w * self._scale)))

    def mousePressEvent(self, ev: QMouseEvent) -> None:  # noqa: N802
        if ev.button() == Qt.MouseButton.LeftButton and self.pixmap() is not None:
            p = ev.position()
            self.clicked.emit(QPointF(p.x() / self._scale, p.y() / self._scale))


class CameraWizard(QDialog):
    def __init__(
        self,
        service: CameraService,
        job_service: Callable[[], JobService | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Camera calibration")
        self.service = service
        self.job_service = job_service
        self.lens_views: list[np.ndarray] = []
        self.align_frame: np.ndarray | None = None
        self.clicks: list[Pt] = []
        self.detected: list[Pt] = []

        tabs = QTabWidget()
        tabs.addTab(self._lens_page(), "1. Lens")
        tabs.addTab(self._align_page(), "2. Alignment")
        self.tabs = tabs
        lay = QVBoxLayout(self)
        lay.addWidget(tabs)

    # ------------------------------------------------------------------ lens page
    def _lens_page(self) -> QWidget:
        page = QWidget()
        self.lens_info = QLabel(
            "Hold a printed 9x6 chessboard (25 mm squares) in view from different angles and "
            f"capture at least {MIN_FRAMES} views."
        )
        self.lens_info.setWordWrap(True)
        self.lens_count = QLabel("")
        self.lens_count.setObjectName("wizard_lens_count")
        self.lens_result = QLabel("")
        self.lens_result.setObjectName("wizard_lens_result")
        self.lens_capture = QPushButton("Capture view")
        self.lens_capture.setObjectName("wizard_lens_capture")
        self.lens_run = QPushButton("Calibrate lens")
        self.lens_run.setObjectName("wizard_lens_run")
        lay = QVBoxLayout(page)
        for w in (
            self.lens_info,
            self.lens_count,
            self.lens_capture,
            self.lens_run,
            self.lens_result,
        ):
            lay.addWidget(w)
        self.lens_capture.clicked.connect(self.capture_lens_view)
        self.lens_run.clicked.connect(self.run_calibration)
        self._update_lens_count()
        return page

    def _update_lens_count(self) -> None:
        n = len(self.lens_views)
        self.lens_count.setText(f"Captured {n} of {MIN_FRAMES} views")
        self.lens_run.setEnabled(n >= MIN_FRAMES)

    def capture_lens_view(self) -> bool:
        frame = self.service.latest_frame()
        if frame is None:
            self.lens_result.setText("No camera frame yet; start the camera first.")
            return False
        if len(self.lens_views) >= MAX_LENS_VIEWS:
            self.lens_result.setText("Enough views captured; calibrate now.")
            return False
        if find_board(frame) is None:
            self.lens_result.setText("Chessboard not found in this view; adjust and retry.")
            return False
        self.lens_views.append(frame)
        self.lens_result.setText("View accepted.")
        self._update_lens_count()
        return True

    def run_calibration(self) -> bool:
        try:
            lens = self.service.calibrate_lens(self.lens_views)
        except KerfError as exc:
            self.lens_result.setText(str(exc))
            return False
        self.lens_result.setText(f"Lens calibrated, rms {lens.rms_px:.2f} px. Alignments reset.")
        return True

    # ------------------------------------------------------------------ alignment page
    def _align_page(self) -> QWidget:
        page = QWidget()
        self.align_info = QLabel("")
        self.align_info.setWordWrap(True)
        self.ack = QCheckBox("The work area is clear and I am present (safety acknowledgement)")
        self.ack.setObjectName("wizard_ack")
        self.burn_button = QPushButton("Burn alignment targets")
        self.burn_button.setObjectName("wizard_burn")
        self.capture_button = QPushButton("Capture and detect")
        self.capture_button.setObjectName("wizard_capture")
        self.image = ClickImage()
        self.image.setObjectName("wizard_image")
        self.solve_button = QPushButton("Solve and save")
        self.solve_button.setObjectName("wizard_solve")
        self.align_result = QLabel("")
        self.align_result.setObjectName("wizard_align_result")
        self.align_result.setWordWrap(True)
        lay = QVBoxLayout(page)
        for w in (
            self.align_info,
            self.ack,
            self.burn_button,
            self.capture_button,
            self.image,
            self.solve_button,
            self.align_result,
        ):
            lay.addWidget(w)
        self.burn_button.clicked.connect(self.burn_targets)
        self.capture_button.clicked.connect(self.capture_alignment)
        self.image.clicked.connect(lambda p: self.add_click(Pt(p.x(), p.y())))
        self.solve_button.clicked.connect(self.solve)
        self.solve_button.setEnabled(False)
        self.align_info.setText(
            f"Alignment is saved for setup '{self.service.setup_name}'. Burn the targets on the "
            "material at the working height, then capture. If detection fails, click each "
            "cross in order (back row left to right, then the next rows)."
        )
        return page

    def burn_targets(self) -> bool:
        jobs = self.job_service()
        if jobs is None:
            self.align_result.setText("Connect to the machine first.")
            return False
        try:
            self.service.burn_targets(jobs, confirm_safety=self.ack.isChecked())
        except KerfError as exc:
            self.align_result.setText(str(exc))
            return False
        self.align_result.setText("Burning the targets; capture when the job finishes.")
        return True

    def capture_alignment(self) -> bool:
        frame = self.service.latest_frame()
        if frame is None:
            self.align_result.setText("No camera frame yet; start the camera first.")
            return False
        self.align_frame = frame
        expected = self.service.expected_targets()
        self.clicks = []
        self.detected = detect_crosses(frame, len(expected))
        if self.detected:
            self.align_result.setText(f"Detected {len(self.detected)} targets. Check, then solve.")
        else:
            self.align_result.setText(
                f"Detection failed: click all {len(expected)} crosses in order."
            )
        self._redraw()
        self.solve_button.setEnabled(bool(self.detected))
        return bool(self.detected)

    def add_click(self, pt: Pt) -> None:
        """Manual fallback: record the next target position (frame pixels)."""
        n = len(self.service.expected_targets())
        if self.align_frame is None or self.detected or len(self.clicks) >= n:
            return
        self.clicks.append(pt)
        self.align_result.setText(f"Clicked {len(self.clicks)} of {n}.")
        self._redraw()
        self.solve_button.setEnabled(len(self.clicks) >= 4)

    def _redraw(self) -> None:
        if self.align_frame is None:
            return
        img = self.align_frame
        vis = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) if img.ndim == 2 else img.copy()
        for i, p in enumerate(self.detected or self.clicks, start=1):
            c = (round(p.x), round(p.y))
            cv2.circle(vis, c, 8, (0, 200, 0), 1)
            cv2.putText(
                vis, str(i), (c[0] + 9, c[1] - 9), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 200, 0), 1
            )
        self.image.set_frame(vis)

    def solve(self) -> bool:
        if self.align_frame is None:
            return False
        img_pts = self.detected or self.clicks
        bed_pts = self.service.expected_targets()[: len(img_pts)]
        h, w = self.align_frame.shape[:2]
        try:
            al = self.service.solve_and_save(img_pts, bed_pts, frame_size=(w, h))
        except KerfError as exc:
            self.align_result.setText(str(exc))
            return False
        warn = (
            " (above 1 mm: consider burning the targets again)"
            if al.residual_mm > WARN_RESIDUAL_MM
            else ""
        )
        self.align_result.setText(
            f"Saved alignment for '{al.setup_profile}', residual {al.residual_mm:.2f} mm{warn}."
        )
        return True
