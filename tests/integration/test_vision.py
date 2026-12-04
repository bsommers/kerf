"""Vision contracts: lens calibration, alignment, target detection, overlay warp (V-01..V-04)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np
import pytest

from kerf.app.camera_service import CameraService
from kerf.app.services import JobService, MachineSession
from kerf.core.camera import BedAlignment, LensCalibration
from kerf.core.errors import SafetyAckRequired
from kerf.core.geometry import Pt, Rect
from kerf.core.machine import MachineProfile
from kerf.vision.align import apply_h, solve_alignment
from kerf.vision.lens import CalibrationError, calibrate_lens, undistort_points
from kerf.vision.overlay import warp_to_bed
from kerf.vision.source import CameraError, FileCamera, check_frame
from kerf.vision.targets import alignment_targets, detect_crosses, target_points
from scripts.gen_camera_fixtures import build
from tests.support.appkit import FakeFarm, make_ctx
from tests.support.fakecam import FIXTURES, board_frames

TRUTH = json.loads((FIXTURES / "truth.json").read_text())


def _machine() -> MachineProfile:
    return MachineProfile(id="t", name="t", vendor="v", model="m", bed_w_mm=400.0, bed_h_mm=410.0)


def _alignment(h: np.ndarray) -> BedAlignment:
    return BedAlignment(
        setup_profile="flat", H=h.tolist(), residual_mm=0.0, created_at=datetime.now(UTC)
    )


@pytest.mark.case("V-01")
def test_lens_calibration_recovers_synthetic_camera() -> None:
    lens = calibrate_lens(board_frames())
    assert lens.rms_px < 0.5
    k = np.array(lens.K)
    assert abs(k[0, 0] - TRUTH["K"][0][0]) < 6
    assert abs(k[1, 1] - TRUTH["K"][1][1]) < 6
    assert abs(k[0, 2] - TRUTH["K"][0][2]) < 4
    assert (lens.image_w, lens.image_h) == tuple(TRUTH["image_size"])


@pytest.mark.case("V-01")
def test_lens_calibration_needs_ten_usable_frames() -> None:
    frames = board_frames()
    with pytest.raises(CalibrationError, match="at least 10"):
        calibrate_lens(frames[:9])
    blank = [np.full((360, 480), 200, np.uint8)] * 5
    with pytest.raises(CalibrationError):
        calibrate_lens(frames[:6] + blank)


@pytest.mark.case("V-01")
def test_lens_calibration_rejects_hostile_frames() -> None:
    with pytest.raises(CalibrationError):
        calibrate_lens([np.zeros((3, 3, 4), np.uint8)] * 12)
    with pytest.raises(CameraError):
        check_frame(np.zeros((20000, 4), np.uint8))
    with pytest.raises(CameraError):
        check_frame(np.zeros((8, 8), np.float32))


@pytest.mark.case("V-01")
def test_fixtures_are_deterministic(tmp_path: Path) -> None:
    build(tmp_path)
    for name in ("board_00.png", "board_07.png", "targets.png"):
        a = cv2.imread(str(FIXTURES / name), cv2.IMREAD_UNCHANGED)
        b = cv2.imread(str(tmp_path / name), cv2.IMREAD_UNCHANGED)
        assert np.abs(a.astype(int) - b.astype(int)).max() <= 2


def _synthetic_pairs(n: int = 7) -> tuple[list[Pt], list[Pt], np.ndarray]:
    h_true = np.array([[0.31, 0.02, -40.0], [-0.01, -0.29, 300.0], [1e-5, 2e-5, 1.0]])
    rng = np.random.default_rng(5)
    px = rng.uniform([20, 20], [600, 440], (n, 2))
    mm = apply_h(h_true, px)
    return [Pt(*p) for p in px], [Pt(*m) for m in mm], h_true


@pytest.mark.case("V-02")
def test_ransac_recovers_with_one_outlier() -> None:
    img, bed, h_true = _synthetic_pairs(7)
    bed[3] = Pt(bed[3].x + 55.0, bed[3].y - 40.0)  # one gross outlier
    al = solve_alignment(img, bed, None, "flat")
    assert al.residual_mm < 0.1
    h = np.array(al.H)
    probe = np.array([[100.0, 100.0], [500.0, 300.0]])
    assert np.abs(apply_h(h, probe) - apply_h(h_true, probe)).max() < 0.1


@pytest.mark.case("V-02")
def test_alignment_rejects_too_few_and_bad_points() -> None:
    img, bed, _ = _synthetic_pairs(7)
    with pytest.raises(CalibrationError):
        solve_alignment(img[:3], bed[:3], None, "flat")
    with pytest.raises(CalibrationError):
        solve_alignment(img, bed[:-1], None, "flat")
    rng = np.random.default_rng(1)
    junk = [Pt(*p) for p in rng.uniform(0, 400, (6, 2))]
    with pytest.raises(CalibrationError):
        solve_alignment(img[:6], junk, None, "flat")
    lens = calibrate_lens(board_frames())
    with pytest.raises(CalibrationError, match="recalibrate"):
        solve_alignment(img, bed, lens, "flat", frame_size=(640, 480))


def _distorted_pairs(lens: LensCalibration) -> tuple[list[Pt], list[Pt], np.ndarray]:
    """Raw (distorted) pixels and bed mm for a known undistorted-pixel homography."""
    k = np.array(lens.K)
    h_true = np.array([[0.5, 0.0, -100.0], [0.0, -0.5, 250.0], [0.0, 0.0, 1.0]])
    und = np.array([[60.0, 50], [420, 60], [430, 300], [50, 310], [240, 180], [150, 100]])
    bed = apply_h(h_true, und)
    xn = (und - k[:2, 2]) / np.array([k[0, 0], k[1, 1]])
    obj = np.concatenate([xn, np.ones((len(xn), 1))], axis=1)
    proj, _ = cv2.projectPoints(obj, np.zeros(3), np.zeros(3), k, np.array(lens.dist))
    raw = proj.reshape(-1, 2)
    return [Pt(*p) for p in raw], [Pt(*m) for m in bed], und


@pytest.mark.case("V-02")
def test_alignment_with_distorted_pixels_uses_the_lens() -> None:
    lens = calibrate_lens(board_frames())
    raw, bed, und = _distorted_pairs(lens)
    pts = np.array([[p.x, p.y] for p in raw])
    assert np.abs(undistort_points(pts, lens) - und).max() < 0.05
    assert solve_alignment(raw, bed, lens, "flat").residual_mm < 0.2


@pytest.mark.case("V-03")
def test_detect_crosses_within_one_pixel() -> None:
    img = cv2.imread(str(FIXTURES / "targets.png"), cv2.IMREAD_GRAYSCALE)
    found = detect_crosses(img, 9)
    truth = TRUTH["target_px"]
    assert len(found) == 9
    for f, t in zip(found, truth, strict=True):
        assert np.hypot(f.x - t[0], f.y - t[1]) < 1.0
    assert len(detect_crosses(cv2.cvtColor(img, cv2.COLOR_GRAY2BGR), 9)) == 9


@pytest.mark.case("V-03")
def test_detect_crosses_blank_or_wrong_count_is_empty() -> None:
    assert detect_crosses(np.full((300, 400), 180, np.uint8), 9) == []
    assert detect_crosses(np.zeros((300, 400), np.uint8), 9) == []
    img = cv2.imread(str(FIXTURES / "targets.png"), cv2.IMREAD_GRAYSCALE)
    assert detect_crosses(img, 8) == []
    noise = np.random.default_rng(3).integers(0, 255, (200, 200), dtype=np.uint8)
    assert detect_crosses(noise, 9) == []


@pytest.mark.case("V-03")
def test_targets_document_matches_target_points() -> None:
    m = _machine()
    doc = alignment_targets(m)
    pts = target_points(m)
    assert len(doc.shapes) == len(pts) == 9
    assert doc.shapes == alignment_targets(m).shapes  # deterministic ids
    assert pts[0].y > pts[-1].y
    assert pts[0].x < pts[2].x
    with pytest.raises(ValueError, match="margin"):
        target_points(m, margin_mm=500)


@pytest.mark.case("V-04")
def test_warp_to_bed_size_and_known_point() -> None:
    img = cv2.imread(str(FIXTURES / "targets.png"), cv2.IMREAD_GRAYSCALE)
    al = _alignment(np.linalg.inv(np.array(TRUTH["h_bed_to_px"])))
    out = warp_to_bed(img, None, al, 1.0, Rect(0.0, 0.0, 400.0, 410.0))
    assert out.shape[:2] == (410, 400)
    # The centre target (200, 205 mm) lands within 1 px of its expected output position.
    ys, xs = np.nonzero(out[195:216, 190:211] < 80)
    assert len(xs) > 0
    assert abs(xs.mean() + 190 - 200.0) <= 1.0
    assert abs(ys.mean() + 195 - (410.0 - 205.0)) <= 1.0
    big = warp_to_bed(img, None, al, 0.5, Rect(0.0, 0.0, 400.0, 410.0))
    assert big.shape[:2] == (205, 200)


@pytest.mark.case("V-04")
def test_warp_rejects_huge_or_invalid_output() -> None:
    img = np.zeros((10, 10), np.uint8)
    al = _alignment(np.eye(3))
    with pytest.raises(CalibrationError):
        warp_to_bed(img, None, al, 1000.0, Rect(0, 0, 400, 400))
    with pytest.raises(CalibrationError):
        warp_to_bed(img, None, al, 0.0, Rect(0, 0, 400, 400))
    with pytest.raises(CalibrationError):
        warp_to_bed(img, None, _alignment(np.zeros((3, 3))), 1.0, Rect(0, 0, 40, 40))


def test_file_camera_plays_and_ends() -> None:
    cam = FileCamera(sorted(FIXTURES.glob("board_0[01].png")))
    cam.open()
    assert cam.read() is not None
    assert cam.read() is not None
    assert cam.read() is None
    cam.close()
    assert cam.read() is None


def test_service_persists_lens_and_alignment_per_setup(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    svc = CameraService(ctx)
    assert svc.calibration().lens is None
    assert svc.alignment() is None
    lens = svc.calibrate_lens(board_frames())
    assert svc.calibration().lens == lens
    img, bed, _ = _distorted_pairs(lens)
    al = svc.solve_and_save(img, bed, frame_size=(lens.image_w, lens.image_h), setup="flat")
    svc.solve_and_save(img, bed, setup="honeycomb")
    cal = svc.calibration()
    assert set(cal.alignments) == {"flat", "honeycomb"}
    assert cal.alignments["flat"].residual_mm == al.residual_mm
    assert svc.setup_name == "flat"
    svc.save_lens(lens)  # a new lens invalidates the alignments
    assert svc.calibration().alignments == {}
    files = list((ctx.config.root / "cameras").glob("*.json"))
    assert len(files) == 1
    assert ":" not in files[0].name


def test_burn_targets_goes_through_job_service(tmp_path: Path) -> None:
    farm = FakeFarm()
    ctx = make_ctx(tmp_path, farm)
    with MachineSession(ctx, "fake://", ctx.machine_profile()) as ms:
        jobs = JobService(ctx, ms)
        svc = CameraService(ctx)
        with pytest.raises(SafetyAckRequired):
            svc.burn_targets(jobs)  # no ack: nothing is sent
        assert farm.sent() == []
        run = svc.burn_targets(jobs, confirm_safety=True)
        assert run.handle.wait(30)
        assert any(line.startswith("G1") for line in farm.sent())
