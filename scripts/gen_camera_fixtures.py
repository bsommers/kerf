"""Build the synthetic camera fixtures from code (seeded, deterministic).

Usage: uv run python scripts/gen_camera_fixtures.py [--dir DIR]
Writes ``board_NN.png`` (chessboard views with a known K and distortion), ``targets.png`` (a bed
with burned crosses seen through a known homography) and ``truth.json`` (the ground truth).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import cv2
import numpy as np

SEED = 20240521
IMAGE_SIZE = (480, 360)
K_TRUE = np.array([[450.0, 0.0, 241.0], [0.0, 448.0, 178.0], [0.0, 0.0, 1.0]])
DIST_TRUE = np.array([-0.18, 0.06, 0.0005, -0.0004, 0.0])
BOARD = (9, 6)  # inner corners
SQUARE_MM = 25.0
N_VIEWS = 12
TEX_PPM = 4.0  # texture pixels per mm
SUPERSAMPLE = 2
MARGIN_MM = 25.0

TARGETS_SIZE = (640, 480)
TARGETS_PPM = 6.0  # bed raster pixels per mm for drawing
BED_MM = (400.0, 410.0)  # the bundled machine profile's bed
# Bed mm -> image px for the targets view (a mild perspective).
H_BED_TO_PX = np.array([[1.45, 0.06, 28.0], [0.03, -1.15, 470.0], [0.00004, 0.00006, 1.0]])


def _texture() -> np.ndarray:
    cols, rows = BOARD[0] + 1, BOARD[1] + 1
    w = round((cols * SQUARE_MM + 2 * MARGIN_MM) * TEX_PPM)
    h = round((rows * SQUARE_MM + 2 * MARGIN_MM) * TEX_PPM)
    tex = np.full((h, w), 255, np.uint8)
    sq = round(SQUARE_MM * TEX_PPM)
    off = round(MARGIN_MM * TEX_PPM)
    for r in range(rows):
        for c in range(cols):
            if (r + c) % 2 == 0:
                tex[off + r * sq : off + (r + 1) * sq, off + c * sq : off + (c + 1) * sq] = 20
    return tex


def render_board(rvec: np.ndarray, tvec: np.ndarray, noise_seed: int) -> np.ndarray:
    """One grayscale view of the chessboard under the known intrinsics and distortion."""
    w, h = IMAGE_SIZE
    ss = SUPERSAMPLE
    uu, vv = np.meshgrid((np.arange(w * ss) + 0.5) / ss - 0.5, (np.arange(h * ss) + 0.5) / ss - 0.5)
    px = np.stack([uu.ravel(), vv.ravel()], axis=1).reshape(-1, 1, 2)
    norm = cv2.undistortPoints(px, K_TRUE, DIST_TRUE).reshape(-1, 2)
    rot, _ = cv2.Rodrigues(rvec)
    d_cam = np.concatenate([norm, np.ones((len(norm), 1))], axis=1)
    origin_b = rot.T @ (-tvec.reshape(3))
    dir_b = d_cam @ rot  # rows: R^T d
    s = -origin_b[2] / dir_b[:, 2]
    pts = origin_b[None, :] + s[:, None] * dir_b
    cols, rows = BOARD[0] + 1, BOARD[1] + 1
    cx, cy = cols * SQUARE_MM / 2, rows * SQUARE_MM / 2
    map_x = ((pts[:, 0] + cx + MARGIN_MM) * TEX_PPM).reshape(h * ss, w * ss).astype(np.float32)
    map_y = ((pts[:, 1] + cy + MARGIN_MM) * TEX_PPM).reshape(h * ss, w * ss).astype(np.float32)
    big = cv2.remap(
        _texture(),
        map_x,
        map_y,
        cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=255,
    )
    small = cv2.resize(big, (w, h), interpolation=cv2.INTER_AREA)
    rng = np.random.default_rng(noise_seed)
    noisy = small.astype(np.float64) + rng.normal(0.0, 0.6, small.shape)
    return np.asarray(np.clip(np.rint(noisy), 0, 255), dtype=np.uint8)


def board_poses() -> list[tuple[np.ndarray, np.ndarray]]:
    rng = np.random.default_rng(SEED)
    poses = []
    for _ in range(N_VIEWS):
        rvec = np.array(
            [rng.uniform(-0.5, 0.5), rng.uniform(-0.5, 0.5), rng.uniform(-0.4, 0.4)], np.float64
        )
        # Board centre on the optical axis with some lateral shift; the board's own offset in the
        # camera frame is the pose translation because rendering uses the centre as origin.
        tvec = np.array([rng.uniform(-30, 30), rng.uniform(-20, 20), rng.uniform(340, 460)])
        poses.append((rvec, tvec))
    return poses


def render_targets(points_mm: list[tuple[float, float]]) -> tuple[np.ndarray, list[list[float]]]:
    """A bed image with dark crosses at ``points_mm`` seen through ``H_BED_TO_PX``."""
    bw, bh = round(BED_MM[0] * TARGETS_PPM), round(BED_MM[1] * TARGETS_PPM)
    rng = np.random.default_rng(SEED + 1)
    bed = np.full((bh, bw), 190, np.uint8)
    grain = rng.normal(0.0, 2.5, (bh // 8 + 1, bw // 8 + 1))
    grain = cv2.resize(grain, (bw, bh), interpolation=cv2.INTER_CUBIC)
    bed = np.asarray(np.clip(bed + grain, 0, 255), dtype=np.uint8)
    arm = round(5.0 * TARGETS_PPM)
    thick = max(1, round(0.8 * TARGETS_PPM))
    for x, y in points_mm:
        cxp, cyp = round(x * TARGETS_PPM), round((BED_MM[1] - y) * TARGETS_PPM)
        cv2.line(bed, (cxp - arm, cyp), (cxp + arm, cyp), 30, thick, cv2.LINE_AA)
        cv2.line(bed, (cxp, cyp - arm), (cxp, cyp + arm), 30, thick, cv2.LINE_AA)
    # bed raster px -> bed mm (Y up) -> image px
    to_mm = np.array([[1 / TARGETS_PPM, 0, 0], [0, -1 / TARGETS_PPM, BED_MM[1]], [0, 0, 1]])
    img = cv2.warpPerspective(
        bed,
        H_BED_TO_PX @ to_mm,
        TARGETS_SIZE,
        flags=cv2.INTER_AREA,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=60,
    )
    truth = []
    for x, y in points_mm:
        p = H_BED_TO_PX @ np.array([x, y, 1.0])
        truth.append([float(p[0] / p[2]), float(p[1] / p[2])])
    return np.asarray(img, dtype=np.uint8), truth


def build(out: Path) -> None:
    from kerf.core.machine import MachineProfile
    from kerf.vision.targets import target_points

    out.mkdir(parents=True, exist_ok=True)
    for i, (rvec, tvec) in enumerate(board_poses()):
        img = render_board(rvec, tvec, SEED + 100 + i)
        cv2.imwrite(str(out / f"board_{i:02d}.png"), img, [cv2.IMWRITE_PNG_COMPRESSION, 9])
    machine = MachineProfile(
        id="fixture", name="f", vendor="v", model="m", bed_w_mm=BED_MM[0], bed_h_mm=BED_MM[1]
    )
    pts = [(p.x, p.y) for p in target_points(machine)]
    img, px_truth = render_targets(pts)
    cv2.imwrite(str(out / "targets.png"), img, [cv2.IMWRITE_PNG_COMPRESSION, 9])
    truth: dict[str, Any] = {
        "image_size": list(IMAGE_SIZE),
        "K": K_TRUE.tolist(),
        "dist": DIST_TRUE.tolist(),
        "board": list(BOARD),
        "square_mm": SQUARE_MM,
        "views": N_VIEWS,
        "bed_mm": list(BED_MM),
        "targets_size": list(TARGETS_SIZE),
        "target_mm": [list(p) for p in pts],
        "target_px": px_truth,
        "h_bed_to_px": H_BED_TO_PX.tolist(),
    }
    (out / "truth.json").write_text(json.dumps(truth, indent=1) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--dir", type=Path, default=Path(__file__).resolve().parents[1] / "tests/fixtures/camera"
    )
    args = ap.parse_args(argv)
    build(args.dir)
    print(f"wrote camera fixtures to {args.dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
