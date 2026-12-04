# Machine setup

!!! info "Status: partly implemented (Task 13 done; Task 2 planned)"
    Machine profiles and the bundled A5 profile exist in the core library, with no GUI or CLI for them yet. The probe script (Task 2) needs the hardware and is not done.

## Machine profiles

A machine profile describes one laser. Kerf will ship read-only profiles with the app and let you save your own. A saved profile with the same id overrides the bundled one. You can have several.

| Field | Meaning | Default (A5) |
|---|---|---|
| Bed width and height | Working area, entered in mm or inches | 400 x 410 mm |
| Origin corner | Which bed corner is canvas (0, 0) | `front_left` |
| S-max | The controller's `$30` value | 1000 |
| Baud rate | Serial speed | 115200 |
| RX buffer | GRBL receive buffer size in bytes | 128 |
| Streaming | `char_count` or `ping_pong` fallback | `char_count` |
| Homing | Whether the machine has homing switches | absent |
| Optical power | Laser module optical output | 5.5 W |
| Pointer caps | Maximum fire power and time | 1 % and 10 s |
| Frame power | Power while framing; 0 means laser off | 0 % |
| Air assist | `manual`, `M7` or `M8` | `manual` |
| Fixtures and rotaries | Accessories (below) | honeycomb, R3 |

Bed size can be typed in inches. The value is converted and stored in mm, and shown back in inches.

## The bundled ATOMSTACK A5 profile

The A5 is marketed as "40W" but its optical output is **5.5 W**. The profile uses the optical figure. It is fixed focus (there is no Z axis or autofocus), has a 400 x 410 mm bed, and talks GRBL 1.1 over USB serial.

!!! warning "Unverified values"
    Several A5 profile values are defaults that have not been measured on a real machine. They are marked `unverified` until the probe and the hardware checks confirm them. In particular:

    - **Homing switches**: assumed **absent** (the A5 is commonly sold without limit switches). With no homing, the Home button is disabled.
    - **Origin corner**: `front_left` is a default. Check it by jogging.
    - **S-max**: 1000 is a default. Preflight blocks a job if the controller's `$30` differs (`S_MAX_MISMATCH`).
    - **Air assist control**: `manual` until you confirm how the pump is wired.
    - **R3 steps per revolution and roller diameter**: placeholders (3200 and 20 mm).

    Do not treat any of these as facts about your machine.

## Accessories

### Honeycomb table

The ATOMSTACK honeycomb is 380 x 284 x 22 mm. Kerf will draw its outline on the canvas and use two things from it:

- **Usable area.** A job that falls outside the honeycomb gets the warning `FIXTURE_OUTSIDE`.
- **Height.** The table raises the work surface by 22 mm. The A5 is fixed focus, so you must refocus by raising or lowering the head or using the gauge. The start-job wizard reminds you. The camera also needs its own alignment for this setup (see [Camera](camera-and-registration.md#setup-profiles)).

### Air assist

The profile's air setting is one of:

| Setting | Behaviour |
|---|---|
| `manual` | Kerf prompts you to switch the pump on and off yourself. The warning `AIR_MANUAL_REMINDER` appears in preflight |
| `M8` | Kerf switches the pump with `M8` before air-assisted layers and `M9` after and at the end of the job |
| `M7` | Listed in the profile schema as an option. The spec describes `M8` behaviour in detail and does not say more about `M7` |

Check whether the pump is wired to the controller's air header. If it is, `M8` can work. If it is not, leave the profile on `manual`. Each layer has an air-assist flag.

### R3 rotary

The R3 is a roller rotary on the Y axis with four heightening columns. The profile stores its steps per revolution and roller diameter (placeholders until measured). Using it is covered in [Rotary](rotary.md).

## Reading your machine: the probe

Task 2 plans a **read-only** script:

```bash
uv run python scripts/probe_machine.py --port /dev/ttyUSB0 -o docs/hardware/a5-probe.json
```

It sends only `$I`, `$$`, `$G` and `?`, with no soft reset, no motion and no `$n=` writes. It records the start-up banner and writes a JSON file with values such as `$30`, `$32`, `$22`, `$100` and `$101`. The A5 must be powered; the laser can stay idle. The command line will also get `kerf machine probe --port P -o file.json` (see [Command line](cli.md)).

Kerf reads the controller's settings when it connects. It never changes GRBL `$` settings by itself. A setting is written only on your explicit action, after Kerf saves a backup of all settings.

## Saving and switching profiles

Planned: Settings, Machines in the app, and `kerf machine list|show|export|import` on the command line. Profiles are stored as JSON files in your per-user configuration directory.
