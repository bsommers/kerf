# Safety

!!! info "Status: guidance now; software protections in the core and CLI, not yet hardware-tested"
    The advice in the first half applies to any laser today. The software protections in the second half exist in the core library and the command line (safe stop, console filter, fire limits, `--confirm-safety`, preflight). The GUI parts (hold-to-fire, start-job wizard) exist and are tested on the simulator only; nothing has been tested on a real A5 yet. None of this replaces your laser's own manual.

A 5.5 W diode laser can blind you, ignite materials and start a fire. Kerf can reduce some risks. It cannot remove them.

## Eye protection

Diode lasers like the A5 emit at roughly 445 to 455 nm (blue). Wear eye protection that is **rated (optical density, OD) for the laser's wavelength** and fits you. Check the markings on the glasses against the wavelength in your laser's documentation.

!!! warning
    Kerf **does not certify any eyewear** and cannot check what you are wearing. The safety acknowledgement in the wizard is a reminder, not a test. Glasses sold for other purposes, or for other wavelengths, may not protect you. Everyone in the room needs protection while the laser can fire, including when you use the pointer or frame with laser power.

## Never leave the laser unattended

Stay in the room and watch the whole job, every time. Keep a fire extinguisher and a way to cut power within reach. If a flame appears, press stop and cut power.

## Fire risk

- Use scrap material for new settings.
- Remove clutter and flammable items from around the machine.
- Some materials give off toxic fumes or burn easily. Do not burn a material unless you know it is safe to laser.
- Ventilate the room or extract the fumes.

## Air assist

Air assist blows smoke and flame away from the cut and helps prevent flare-ups, which is especially important when cutting. Kerf can only remind you (manual mode) or switch the pump (`M8`) if it is wired to the controller. If you use manual air, turn the pump on before you start and confirm that it runs.

## What the software is designed to do

These are design goals from the specification, with the amount of testing still ahead:

- **M4 dynamic power.** The beam goes to zero power when the head stops, so a stall, hold or USB drop does not leave a stationary beam. `M3` constant power is opt-in per layer, with a warning and a confirmation. On a feed hold with an `M3` layer, Kerf sends spindle stop.
- **Programs start and end with `M5 S0`.**
- **Preflight blocks.** No laser-firing command is sent while preflight has blocking issues or the session safety acknowledgement is missing. The acknowledgement covers one job: it switches off when the job ends (finished, stopped or failed) and when the laser disconnects, so the next burn, test fire or laser command in the console asks again. Framing before a job does not use it up. See [Running jobs](running-jobs.md#preflight).
- **Console filter.** The console refuses commands that could fire the laser unless safety is acknowledged and the machine is ready, and it refuses settings writes.
- **Pointer limits.** Fire pointer is hold-to-fire, capped at about 1 % power and 10 s by default, with an automatic off.
- **Safe stop.** Stop, disconnect, app exit and an internal error all lead to the laser being turned off. Stop does not wait on the interface.
- **Errors stop jobs.** A GRBL error or alarm stops the job; errors are never skipped.
- **No automatic settings changes.** GRBL `$` settings are written only on your explicit action, after a backup.

## What the software does NOT protect against

- **Anything already in the controller's buffer.** GRBL executes buffered moves even if the computer crashes or the cable is pulled. Whether the A5 resets when USB is unplugged is not yet known; testing it is on the hardware checklist.
- **Wrong eyewear, no eyewear, or people entering the room.**
- **Fire.** Software cannot detect a flame or smoke.
- **Wrong or unsafe material**, or wrong focus, or a seeded recipe that is too strong for your material.
- **Wrong machine settings that Kerf cannot see.** Kerf checks laser mode and S-max, not the wiring, the housing, or the lens.
- **A faulty or modified laser module or controller.**
- **Bugs.** The project is at an early stage and has not been verified on hardware. Verify behaviour at low power with scrap and keep your hand near the stop or power switch.

If a job looks wrong, stop it and cut power.
