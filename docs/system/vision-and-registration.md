# Vision and registration

!!! info "Status: partly implemented (research D7/D8, plan §4.5, §10 A4/A20/A21)"
    Done: the `fit_points` core (Task 8b, `kerf.registration.fit`), the points-file parser (`kerf.registration.points`), the Qt-free dialog logic (`kerf.app.registration_flow`) and the registration dialog (`kerf.gui.registration_dialog`, Task 22). Camera and lens work is Task 21.

## Lens calibration (D8)

`calibrate_lens(frames, board=(9,6), square_mm=25) -> LensCalibration` uses a chessboard and `cv2.calibrateCamera`, once per camera. It raises `CalibrationError` with fewer than 10 usable frames or `rms_px > 1.0`. Fixtures are synthetic chessboards generated deterministically by `scripts/gen_camera_fixtures.py` (V-01).

## Per-setup alignment (D8, A21)

An alignment is a homography from **undistorted image pixels** to bed mm, solved from burned target crosses with `cv2.findHomography` (RANSAC) and stored per setup profile: `flat`, `honeycomb` (+22 mm) and `rotary` (on columns). Material height changes the projection, so one homography cannot serve every setup.

`solve_alignment(img_pts, bed_pts, lens, setup) -> BedAlignment`:

- Points are undistorted with `cv2.undistortPoints(..., P=K)` (A21).
- A21 requires at least 6 pairs and reports a leave-one-out RMS residual. (§4.5 and D8 say 4 pairs; A21 is binding.)
- Raises `CalibrationError` if `residual_mm > 2.0`; warns above 1.0 mm. The HIL target is 1.0 mm or better.
- A lens resolution that differs from the frame resolution raises `CalibrationError`.
- The `rotary` overlay is labelled approximate and is not used for registration clicks.

Workflow: `alignment_targets(machine, margin_mm=30)` generates a document with 4-9 crosses at known coordinates; the user burns it, captures a frame, `detect_crosses` finds them (best effort; the GUI falls back to clicks), the solver runs, and the result is saved under the active setup profile. `warp_to_bed(frame, lens, align, px_per_mm, bed)` produces the overlay image whose size is bed x px_per_mm (V-04). Cameras implement `CameraSource` (`OpenCVCamera`, and `FileCamera` for tests and offline use).

## Registration fits (D7)

`fit_points(design, machine, mode=None) -> Fit(transform, residual_rms_mm, max_err_mm, mode)` with `mode in {translate, rigid, similarity}`.

- `None` selects automatically: 1 point gives translate, 2 give rigid, 3 or more give rigid; similarity only if requested (plan §4.5). research.md D7 says 3 or more points use "similarity or rigid"; §4.5 is the more specific contract.
- Rigid and similarity use Umeyama with `det = +1` (no reflection) (A20).
- Only coincident points (distance under 0.5 mm) are rejected; collinear points are valid (A20). Also `RegistrationError` on length mismatch or fewer than one point.
- The similarity scale bound is a parameter, default [0.9, 1.1]. For n = 2 the residual is reported.

## Frame conventions (A4)

- A registration fit maps **document coordinates to work coordinates, before the rotary scale**.
- If set, it replaces the anchor/origin shift; it is not stacked with it.
- Captured machine points are WPos. In rotary mode, Y is divided by `y_scale` before the fit.
- The capture records the WCO; the run refuses with block `REGISTRATION_STALE` if the WCO changed.
- The result is stored in `job.registration` (an `Affine`), so shapes are never mutated; the planner applies it and, through D4, so does the preview.
- CLI input: `--register points.json` holding `{design:[[x,y]...], machine:[[x,y]...], mode}`.

Points are captured either by jogging to the feature (fire pointer optional) and capturing the current position, or by clicking the feature in the camera overlay.
