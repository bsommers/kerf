# Camera and registration

!!! info "Status: camera calibration, alignment and overlay done (Task 21, tested on synthetic images only); registration dialog done (Task 22, simulator-tested only)"
    Nothing on this page is implemented. It describes the design. Camera setup and the rotary overlay both need hardware checks that have not been done.

Two features help you place a design on real material:

- The **camera** shows the bed under your design.
- **Registration** maps the design onto reference points you capture on the workpiece.

## Camera

### Choose a camera

You pick a USB camera in the Camera dock (Tools, Camera). Device names differ between operating systems, so Kerf asks you to confirm the camera the first time.

### Lens calibration

You calibrate the lens once per camera using a printed chessboard (a 9 x 6 board with 25 mm squares by default). You capture at least 10 usable views. Kerf refuses the result if the error is above 1 px.

### Bed alignment

Alignment ties the camera image to bed coordinates:

1. Kerf generates a document of target crosses at known positions, inside a margin from the bed edge.
2. You burn the targets on scrap material.
3. You capture the image, then Kerf tries to detect the crosses. If detection fails, you click them.
4. Kerf solves the alignment and reports a residual. At least 6 target pairs are needed. The aim is a residual of 1.0 mm or less. Kerf warns above 1.0 mm and refuses above 2.0 mm.
5. The alignment is saved under the current setup profile.

### Setup profiles

The material height changes how the camera sees the bed, so alignment is stored separately for each setup:

| Setup | Notes |
|---|---|
| `flat` | Material on the bed |
| `honeycomb` | Honeycomb table, +22 mm |
| `rotary` | R3 on columns. The overlay is labelled approximate and is not used for registration clicks |

The active setup profile is shown on the overlay. If you change fixture, Kerf warns that the alignment may be stale. Re-align when you change the physical setup.

### Overlay

The overlay is a background under your design with an opacity control, in live or snapshot mode. Frames are throttled to 10 per second at most so the interface stays responsive. If the camera is unplugged, Kerf keeps the last frame.

## Registration

Registration fits your design to 2 or more reference points on a workpiece. Typical use: engraving on a coaster placed at an angle.

### Capture points

1. Choose a point on your design for each reference (it snaps to shape vertices).
2. For each point, either jog to the matching feature on the workpiece (the fire pointer is optional) and press capture, or click the feature in the camera overlay.
3. Kerf computes the fit and shows its **residual**, the leftover error.
4. Apply it. The result is stored on the job and your shapes are not changed.

### Fit types

| Points | Fit |
|---|---|
| 1 | Translate |
| 2 | Rigid (rotation and translation) |
| 3 or more | Rigid, or similarity (also scales) if you ask for it. Scale must stay between 0.9 and 1.1 |

Points closer than 0.5 mm to each other are rejected. For 2 points the residual is reported but cannot show an error, so check it with the preview and framing.

Captured points are work coordinates. Kerf records the work offset at capture time. If you change the work origin afterwards, the run is blocked (`REGISTRATION_STALE`); capture again.

Registration replaces the origin anchor. The preview shows the design where it will burn.

### From the command line

Open the dialog from **Machine > Registration**. Jog pad and "Hold to fire pointer" (which asks for the safety acknowledgement) are inside it; "Capture current position" uses the live work position, and clicking the camera picture uses the stored lens and bed alignment. The residual is shown before you apply, and applying is one undo step.

`kerf gcode ... --register points.json` takes a points file: `{"design": [[x, y], ...], "machine": [[x, y], ...], "mode": "rigid"}` (`mode` is optional: `translate`, `rigid` or `similarity`). The file must be at most 256 KiB with at most 64 point pairs, numbers only (no NaN or Infinity); anything else is a one-line error. The file name is your choice. `kerf registration` is not a separate command; `--register` is the surface. See [Command line](cli.md).
