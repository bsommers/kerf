# Job server

!!! info "Status: implemented (Task 26), tested against the simulator only"
    `kerf server` runs, queues, checks, confirms and safe-stops jobs against the built-in simulator (`--port fake://`). It has **not been tested on a real A5** (Task 25). The confirm rule needs a Unix socket with peer credentials, so it works on Linux; elsewhere the server refuses every confirm. The design is plan amendment [A28](../specs/001-kerf-laser-app/plan.md#10-review-amendments-binding).

`kerf server run` is a long-running process on the computer wired to the laser. Other programs, and other computers through an SSH tunnel, can send it projects, check them, look at a preview or the G-code, and see the queue. They **cannot start a burn**. A burn starts only when someone at the machine confirms that job.

## What it does

- Keeps a job queue on disk. Jobs survive a restart.
- Checks each job with the same preflight as `kerf check`, and again with live machine facts just before it starts.
- Runs one job at a time, in the order jobs were confirmed. It never starts the next job on its own: every job needs its own confirm.
- Accepts `stop` and `hold` from any client that is allowed in. Stopping always uses the safe-stop sequence (feed hold, wait for the hold, soft reset, laser off).

## The confirm rule

A job starts only after `kerf server confirm JOB` on the machine itself:

1. The command asks three questions on the terminal: are you wearing laser safety eyewear rated for this laser's wavelength, is air assist on, and will you stay at the machine and watch for fire until the job ends. Only the answer `yes` counts. There is no `--yes` option, and without a terminal the command refuses (exit 3).
2. The answers go over the server's Unix socket. The server accepts `confirm` only there, and only from a process running as the same user as the server (checked with the kernel's peer credentials). A `confirm` over TCP is always refused, even with the right token.
3. The server also refuses a `confirm` typed in a remote session, so "at the machine" means in front of it. It looks at the confirming process: an SSH environment (`SSH_CONNECTION`, `SSH_CLIENT` or `SSH_TTY`), or a parent process that is an SSH server (`sshd`, `dropbear`, `mosh-server`) or a terminal multiplexer (`tmux`, `screen`, whose sessions can be attached from another computer), means refused. If it cannot inspect the process, it refuses too. Open a terminal on the laser computer's own screen and confirm there.
4. The server runs preflight with live machine facts. Any `block` issue refuses the job (exit 3) and nothing moves.

These checks stop a confirm from a remote login by mistake. They cannot stop someone who already has your account and deliberately starts the confirm from a detached process, so keep the account to yourself and treat every confirm as "I am watching the laser now".

If the machine is busy, a confirmed job waits. The confirmation expires after 120 seconds, and an alarm, a disconnect, a `stop` or a server restart clears it. A job that was running when the server stopped is marked `interrupted` and is never resumed automatically.

## Start the server

```bash
kerf --port /dev/ttyUSB0 server run
```

Global options come before `server` as usual: `--port` is the laser's serial port (or `auto`, or `fake://?homing=0` for the simulator) and `--machine` picks the profile. The server logs to stderr (the journal under systemd): each request's method and job id, never project contents or the token.

| Option | Meaning |
|---|---|
| `--bind ADDR` | Loopback address for TCP: `127.0.0.1` (default) or `::1`. Anything else is refused (exit 2). |
| `--tcp-port N` | TCP port, default 47823. `0` turns TCP off and leaves only the Unix socket. Clients use the same option to pick the port to connect to. |

`--tcp-port` stands in for the `--port` named in A28, because `--port` is already the global serial-port option.

SIGTERM or Ctrl-C stops the server: it refuses new requests, safe-stops a running job, closes the serial port, and removes its socket and token.

## Use it

```bash
kerf server submit --name coaster coaster.kerf     # prints the job id
kerf server queue                                  # every job and its state
kerf server check JOB                              # preflight; exit 3 if blocked
kerf server status                                 # machine state, running job, progress
kerf server confirm JOB                            # on the machine: three questions, then the burn
kerf server stop                                   # safe-stop the running job
kerf server cancel JOB                             # drop a waiting job (or stop it if running)
```

Add `--json` before `server` for machine-readable output. `submit` also takes `--origin` and `--anchor`.

## Files

| What | Where |
|---|---|
| Socket | `$XDG_RUNTIME_DIR/kerf/server.sock`, mode 0600, in a 0700 directory |
| Token | `$XDG_RUNTIME_DIR/kerf/server.token`, mode 0600, 32 random bytes in hex, new on every start |
| Queue | `<data dir>/server/queue/<job id>/` with `project.kerf` and `job.json` |

Without `XDG_RUNTIME_DIR` the socket and token go to `<data dir>/run/`. `KERF_RUNTIME_DIR` replaces `XDG_RUNTIME_DIR` (the `kerf/` folder is still added), and `KERF_DATA_DIR` moves the data dir, as for every other command.

## From another computer

The server never listens on a network interface. Reach it through an SSH tunnel to the laser computer (replace `laser-host` with its name):

```bash
ssh -L 47823:localhost:47823 laser-host
```

TCP clients must send `auth` with the token first. Copy the token file over the same SSH connection, then point the client at it:

```bash
kerf server --tcp --token-file laser.token status
kerf server --tcp --token-file laser.token submit job.kerf
```

The `KERF_SERVER_TOKEN` environment variable works too. The token changes every time the server starts. Remote clients can submit, check, preview, queue, hold and stop, but the burn still needs `kerf server confirm` at the machine.

## Protocol

One JSON object per line, UTF-8, at most 16 MiB per line. Request: `{"id": 1, "method": "status", "params": {}}`. Reply: `{"id": 1, "ok": true, "result": {...}}` or `{"id": 1, "ok": false, "error": {"code": "safety", "message": "..."}}`. The error codes match the command line's exit codes: `usage` (2), `runtime` (1), `safety` (3) and `machine` (4).

| Method | Params | Notes |
|---|---|---|
| `auth` | `token` | TCP only, and it must be the first request |
| `status`, `queue` | none | |
| `submit` | `project_b64`, `name`, `options` (`origin`, `anchor`) | The project is validated like any opened file |
| `check`, `gcode` | `job` | |
| `preview` | `job`, `px_per_mm` (up to 10) | PNG as base64 |
| `cancel` | `job` | |
| `hold`, `stop` | none | Allowed for every authenticated client |
| `confirm` | `job`, `safety` (`eyewear`, `air_assist`, `fire_watch`, all `true`) | Unix socket, same user, not from an SSH session or tmux/screen |

Limits: 32 waiting jobs, 64 MiB per stored job, 16 clients at once, 8 clients that have not yet authenticated, and a 30-second idle timeout per connection.
