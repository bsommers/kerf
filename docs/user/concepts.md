# Concepts

!!! info "Status: partly implemented (Tasks 3, 5-8 done; Task 9 planned)"
    Units, the planners and the job transforms exist in the core library. The G-code emitter (Task 9) is planned, and nothing here is reachable from a GUI or CLI yet.

## Units

Kerf stores and computes everything in **millimetres**. The G-code it writes always uses `G21` (millimetres) and never `G20`. Inches exist only at the edges: what you see on screen and what you type.

- You can display the grid, rulers, position readout and jog steps in mm or inches. Switching the display unit does not change your design.
- Length fields will accept unit strings such as `10`, `1.5in`, `3/8 in` and `25.4 mm`. A bare number uses the current display unit. Input that cannot be parsed is rejected with an error that names it.
- A machine bed size can be entered in inches and is stored in mm (for example 15.75 in is stored as 400.05 mm).

## Bed and origin corner

The canvas shows the bed at true size. The canvas point (0, 0) is the bed corner named by the machine profile's **origin** setting: `front_left`, `rear_left`, `front_right` or `rear_right`. The A5 profile uses `front_left` as an unverified default. You confirm it by jogging +X and +Y and watching the head (see the [HIL checklist](../specs/001-kerf-laser-app/checklists/hil.md)). The view mirrors the canvas for display only.

## Work origin

GRBL keeps a **work coordinate system** on top of machine position. When you press **Set origin** while the head is over a chosen point, Kerf sends `G10 L20 P1 X0 Y0`. This writes the G54 offset into the controller's persistent memory, so it happens only when you ask for it.

The A5 is assumed to have no homing switches. Without homing, the machine's own coordinates are arbitrary, so "absolute" means "relative to the work origin you set". The start-job wizard asks you to confirm that the head was at the bed corner when you set it. If you did not confirm, preflight adds the warning `BOUNDS_UNVERIFIED`.

## Job origin modes

The job origin mode decides where your design lands on the material.

| Mode | Meaning |
|---|---|
| `absolute` (default) | Design coordinates are work coordinates. The design lands where it sits on the canvas, relative to the work origin |
| `user_origin` | The chosen anchor point of the design's bounds is placed at the work origin (0, 0) |
| `current_position` | The anchor point is placed where the head is now. Preflight blocks the job if the position is unknown (`CURRENT_POS_UNKNOWN`) |

The **9-point anchor** picks which point of the design's bounding box is used by `user_origin` and `current_position`:

| | left | center | right |
|---|---|---|---|
| top | `tl` | `tc` | `tr` |
| middle | `ml` | `mc` | `mr` |
| bottom | `bl` (default) | `bc` | `br` |

If a [registration](camera-and-registration.md#registration) is set, it replaces the anchor shift. The two are not combined.

## Layers and modes

Every shape belongs to a **layer**. A layer has a colour, an output on/off switch, a mode and settings. Layers are output in list order.

| Mode | Use it for | How it burns |
|---|---|---|
| `line` | Cutting and scoring outlines | Follows the path. Optional kerf offset |
| `fill` | Engraving areas | Scanlines across the shape at a line interval and angle, with overscan |
| `image` | Engraving photos and bitmaps | Raster rows, dithered or grayscale |

See [Designing](designing.md#layer-settings) for each setting.

## Passes

A layer's **passes** value repeats its toolpath that many times (1 to 100). Passes are expanded when the job is planned, so the preview shows every pass.

## Power model: M4 dynamic

GRBL's laser mode (`$32=1`) is required. In this mode `M4` scales power with actual speed and gives **zero power when motion stops**. A stalled stream, a feed hold or a USB drop therefore does not leave a stationary beam burning. Kerf uses `M4` by default. `M3` (constant power) is an explicit per-layer opt-in, which adds a warning and a per-job confirmation. See [Safety](safety.md).

Every program starts and ends with `M5 S0`. Power is written as an `S` value: `S = round(power × S-max)`.

## Preview is the emitted G-code

Kerf builds the preview by parsing the G-code it will send. The preview and the output cannot disagree. The same planner and emitter serve the desktop app and the command line, and the same project gives byte-identical G-code on every operating system.

Text is stored as resolved outlines, so a project burns the same on a computer that lacks the font.
