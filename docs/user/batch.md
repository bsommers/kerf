# Batch

!!! info "Status: command line (Task 15) and Batch window (Task 23) available"
    `kerf batch` and the Batch window run, save state after each copy and resume, tested against the simulator only. Kerf always pauses before every copy after the first, so without a terminal `kerf batch` stops after the first copy.

A batch runs several projects in sequence, with a number of copies each. Kerf always pauses for you before every copy after the first. The same runner serves the Batch window (Tools, Batch) and `kerf batch`.

## Batch file

A batch file is plain TOML. Name it `something.kerfbatch.toml`.

```toml
schema_version = 1
machine = "atomstack-a5"       # profile id
port = "auto"                  # or an explicit port
[[job]]
project = "coasters.kerf"      # relative to the batch file's directory
copies = 4
origin_mode = "user_origin"    # optional override
prompt = "Load blank coaster, then press Continue"
```

| Key | Meaning |
|---|---|
| `schema_version` | Currently `1` |
| `machine` | Machine profile id |
| `port` | `auto` or a specific port |
| `[[job]]` | One table per job, run in order |
| `project` | Path to a `.kerf` file. It must stay inside the batch file's directory (no `..`, no absolute paths) |
| `copies` | How many times to run the job. Must be at least 1 |
| `origin_mode` | Optional override of the project's origin mode |
| `prompt` | Optional extra message shown before each copy of this job (also before its first copy). Leaving it out does not remove the pause between copies |

Batch files larger than 256 KiB or with more than 500 jobs are refused. Kerf checks the whole file before any motion starts. A project path that escapes the directory, a missing project, an unknown schema version or `copies = 0` is rejected.

## Running

```bash
kerf batch jobs.kerfbatch.toml --confirm-safety
```

The batch fires the laser, so `--confirm-safety` is required. Without it the command exits with status 2 and sends nothing.

Before every copy after the first, Kerf always stops and asks you to check that the material is placed, the work area is clear, air assist is on and you are watching the laser. A batch file cannot turn this pause off. A job's `prompt` is shown in the same question, and also before that job's first copy. In the GUI this is a modal dialog; on the command line, press Enter to continue or type `q` to stop. Without a terminal, the command stops at the first pause (exit 1, resumable with `--resume`). Stopping leaves the batch at that copy boundary.

A copy counts as done when the machine reports idle after the last line, not when the last line is sent.

## Batch window

Tools, Batch opens the queue editor. Add projects (they must sit in or below the folder of the batch file), edit copies, origin and prompt in the table, reorder, then Save or Open a `.kerfbatch.toml`. A bad file shows an error and leaves the list as it was.

Run batch saves the file, checks every project, asks the laser safety questions **once**, then runs through the same runner as `kerf batch`. Each copy still goes through the normal job start (preflight, safety acknowledgement, G-code), and the acknowledgement is renewed for every copy because the controller uses it up with each job. Before every copy after the first a modal question asks you to confirm the material, the work area, air assist and that you are watching (a job's prompt is included); answering No stops the batch at that boundary. Tick "Resume the previous run" to continue a stopped or failed batch. Stop halts the running copy and the batch. The Machine dock shows a line while a batch runs, such as "Batch: job 2 of 3 (coasters.kerf), copy 3 of 4" (or "Batch: waiting for you before copy 3 of 4" at the pause); it disappears when the batch ends or the machine disconnects. You connect the machine in the Machine dock first.

## Current-position mode

If a job uses `current_position`, Kerf records the head position once at the start of that job. Before each copy after the first, it moves the head back to that spot and waits for idle. Place your next piece in the same position.

## State and resume

After each copy, Kerf writes `<batch>.state.json`, recording completed copies, any failures and a fingerprint (SHA-256) of the batch file.

If a copy fails or you stop it, fix the cause and resume:

```bash
kerf batch jobs.kerfbatch.toml --confirm-safety --resume
```

- Resume runs only the remaining copies.
- It **always restarts at a copy boundary, never in the middle of a burn.** A copy that was interrupted is run again from the beginning, so remove or replace that workpiece.
- If you edited the batch file after the partial run, the fingerprint no longer matches and Kerf refuses to resume.

A job error during a batch stops the batch; Kerf never skips ahead.
