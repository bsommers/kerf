# Designing

!!! info "Status: importers, canvas and drawing tools done (Tasks 16, 17, 19); not yet tested on hardware"
    SVG, DXF and image import exist in the core library (SVG is flipped to Y-up; each colour becomes a layer). The canvas and tools are not implemented. This page describes the design. Exact menu labels and tool names may change.

## Canvas

The canvas shows the bed at true size, with rulers and a grid in mm or inches, panning and zooming (zoom is to the cursor), and the honeycomb outline when that setup is active. The canvas uses machine X and Y directions; the view flips Y for display only. Changing the display unit changes rulers, fields and jog steps but never your design.

## Primitives

| Shape | Notes |
|---|---|
| Rectangle | Optional corner radius |
| Ellipse | |
| Polygon or star | 3 to 64 sides; stars take an inner-radius ratio |
| Line or polyline | |
| Bezier path | Stored as SVG path data in mm |
| Text | Converted to an outline |
| Image | Placed with a width and height in mm |

Editing operations: select, move, scale, rotate, mirror, align, distribute, group, lock, undo and redo. Numeric fields accept unit strings such as `1.5in`.

### Text

When you edit text, Kerf saves the font request **and** the resolved outline. The planner uses only the outline, so a project burns identically on a computer without that font. It also means you do not need fonts installed to generate G-code from the command line.

## Importing

| Format | Notes |
|---|---|
| SVG | Units (px, mm, in, viewBox), transforms and groups are applied. Stroke and fill colours map to layers, created if missing |
| DXF | Lines, polylines, circles, arcs, splines and blocks. The DXF unit setting is honoured. When a file has no units, Kerf asks, with mm as the default |
| PNG, JPG, BMP | Grayscale; transparency is treated as white; EXIF rotation and the DPI metadata are honoured |

Safety limits apply to every import: SVG parsing does not follow external references, project files accept only the expected members, images over 100 megapixels are rejected, and a whole project is capped at 512 MiB uncompressed. A file that breaks a limit is rejected with an error.

**Export:** G-code (`.nc`) and a preview PNG.

## Layers

Layers are colour-keyed. Each has a name, colour, mode (`line`, `fill`, `image`), an output switch and a settings block. The planner emits layers in list order and, within a line layer, can order cuts to reduce travel (`optimize_order`) and cut inner shapes before the outer ones that contain them (`inner_first`). Both are on by default.

A layer remembers which material recipe it came from, for reference only. The layer's own settings are what gets burned.

## Layer settings

| Field | Range / values | Applies to | Notes |
|---|---|---|---|
| Speed | 1 to 60000 mm/min | all | |
| Power max | 0 to 100 % | all | Emitted as the `S` value |
| Power min | 0 to power max | image | Used for grayscale mapping. Disabled outside image mode |
| Passes | 1 to 100 | all | |
| Air assist | on or off | all | Whether the layer runs with air |
| Laser mode | `M4` (default) or `M3` | all | `M3` is constant power and adds a warning, see [Safety](safety.md) |
| Kerf offset | -5 to 5 mm | line | Positive grows the shape outward. A shape that collapses is skipped with a warning |
| Line interval | 0.01 to 5 mm (default 0.1) | fill, image | Spacing between scanlines |
| Angle | 0 up to but not including 180 degrees | fill | |
| Bidirectional | on (default) or off | fill, image | Burn on both scan directions |
| Overscan | 0 to 50 mm (default 2.5) | fill, image | Extra run-in at each end of a scanline so the head is at speed when the beam is on |
| Dither | `threshold`, `floyd_steinberg` (default), `jarvis`, `grayscale` | image | |
| Threshold | 0 to 255 (default 128) | image | Cut-off for the `threshold` dither |
| Negative | on or off | image | Inverts the image |

There is **no DPI field**. The line interval is the single source of truth. The app shows the equivalent resolution as 25.4 divided by the line interval in mm (an interval of 0.1 mm shows as 254 DPI).

In grayscale mode, white pixels (255) are skipped and darker pixels get power between power min and power max.

### Planner warnings

| Code | Meaning |
|---|---|
| `OPEN_PATH_FILL` | An open path is on a fill layer; it is ignored |
| `EMPTY_LAYER` | The layer produces nothing to burn (for example an all-white image) |
| `TINY_SEGMENT` | A very short segment was found |

## Fill details

Scanlines sit on a grid anchored to the global origin, so adjacent shapes and repeated passes line up. Overlapping shapes on the same fill layer are merged before scanning. A hole appears only where a single shape or group has an inner contour, such as a ring.

## Files

Projects are saved as `.kerf` files. Kerf autosaves unsaved work to its data folder (a few seconds after a change and on a timer, every 120 seconds by default) and, at start-up, offers to restore it when the autosave is newer than the saved file. A normal save or close removes the autosave; closing with unsaved edits asks you to Save, Discard or Cancel; Discard also removes the autosave, and Cancel or a cancelled Save keeps the window open. If a job is running, Kerf first asks whether to close anyway, because closing stops it. Saves are atomic, so a crash while saving does not corrupt your file. File, Open Recent lists the last ten projects you opened or saved, newest first; files that no longer exist are left out, and Clear List empties it.
