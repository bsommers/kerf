# Rotary (R3)

!!! info "Status: implemented (Task 20), simulator-tested only"
    Tools, Rotary setup, the wrap band on the canvas, the calibration wizard, the uncalibrated warning and the "rotate" jog label all work against the simulator. Nothing has run on a real R3 yet, and the R3 numbers in the profile are placeholders until measured on hardware.

The ATOMSTACK R3 is a roller rotary. It replaces the Y motor's job: instead of moving the bed, it turns the object so the laser engraves around its surface.

## Setup

1. Put the R3 on its columns so the object's surface sits at the right focus height. Check focus manually; the A5 is fixed focus.
2. **Turn homing off** in the controller. A rotary job with homing enabled is blocked (`ROTARY_HOMING_ENABLED`).
3. In Kerf, open Tools, Rotary setup and enable rotary for the document.
4. Choose the R3 hardware. Steps per revolution and roller diameter are pre-filled with placeholder values (3200 and 20 mm).
5. Enter the **object diameter**. Kerf shows the circumference. The canvas shows a band the height of the wrap.
6. Switch the camera setup to `rotary` if you use it.

!!! warning
    A design taller than the object's circumference would wrap onto itself. Preflight warns (`OVER_CIRCUMFERENCE`). Keep the design height at or below the circumference.

The document shows a rotary badge in the status bar. Y jog is labelled "rotate".

## What y-scale is

On a roller rotary the object's surface moves exactly as far as the roller surface does, provided it does not slip. So the distance the surface travels depends only on the roller, not on the object.

GRBL thinks it is moving a belt axis, using its steps-per-mm setting for Y (`$101`). Kerf corrects for that by **scaling the Y values in the G-code**. The scale (y-scale) is:

```
y_scale = steps_per_rev / (π × roller_diameter × $101)
```

You read this as: "a commanded Y distance is multiplied by this number so that the surface moves the intended distance." Kerf does not change `$101` in the controller, so there is nothing to restore afterwards.

The same correction is applied to the feed rate on each move so that the surface speed stays what you set. If the corrected feed would exceed the controller's limit, it is clamped and Kerf warns (`FEED_CLAMPED`). If your object turns the wrong way, set **y invert**; the scale stays positive.

## Calibration wizard

The placeholder values will be a little wrong. The wizard fixes this:

1. Kerf burns a test line commanded as 100 mm.
2. You measure the burned length.
3. You enter it. Kerf updates the scale: `y_scale = y_scale × 100 ÷ measured`.
4. The document stores the new scale and marks the rotary calibrated.

In the dialog: press "Burn test line..." (it opens the normal start-job wizard, so the safety questions and preflight apply), measure the line along the surface, type the length under "Measured length" and press "Store calibration".

Kerf rejects a measured length of zero or less, and a correction ratio outside 0.5 to 2, as a likely mistake. Starting a rotary job with an uncalibrated document lists the warning `ROTARY_UNCALIBRATED` in the wizard preflight, and the status bar badge reads "Rotary (uncalibrated)". The target after one calibration pass is within 0.5 mm over 100 mm on a can (to be checked on hardware).

## Preview

The preview shows surface coordinates, not the stretched machine Y. The wrap band is drawn on the canvas.

## Limits

Only roller rotaries are in scope. Chuck-type rotaries are out of scope for version 1.
