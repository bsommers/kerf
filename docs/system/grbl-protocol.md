# GRBL protocol, streamer and controller

!!! info "Status: partly implemented (plan §4.4, §5.4, §10 A1/A5/A6/A8/A22/A23)"
    Done: Task 10 (message parser, `kerf.grbl.protocol`) and Task 11 (serial transport, port ranking, `FakeGrbl` simulator) and Task 12 (character-counting streamer and `Controller` with the A5 safe-stop sequence and console filter). Task 2 (read-only hardware probe): `scripts/probe_machine.py` is built and tested against a scripted board; the run on the real A5 is not done.

Target firmware: GRBL 1.1 over USB serial (research D1, D9). Package `kerf.grbl`.

## Protocol parser (Task 10)

`parse_line(line) -> GrblMsg` **never raises**; it tolerates CR, whitespace, MPos- or WPos-only reports and returns `Unknown(raw)` for garbage (Q-03, hypothesis fuzz). Message variants: `Ok`, `Error(code)`, `Alarm(code)`, `Status(StatusReport)`, `Welcome(version)`, `Setting(n, value)`, `Feedback(text)`, `Bracket(kind, body)`, `Unknown(raw)`. `ERROR_TEXT` and `ALARM_TEXT` are the GRBL 1.1 tables. `StatusReport` fields: state, substate, mpos, wpos, wco, feed, spindle, planner_free, rx_free, ov, pins; `wpos` is derived from `mpos - wco` when only MPos is reported (Q-02).

## Realtime bytes

| Name | Byte | Use |
|---|---|---|
| `STATUS` | `?` | status poll (5 Hz default) |
| `HOLD` | `!` | feed hold |
| `RESUME` | `~` | cycle start/resume |
| `RESET` | `0x18` | soft reset |
| `JOG_CANCEL` | `0x85` | cancel jog |
| `FEED_*`, `SPINDLE_*` | `0x90-0x92`, `0x99-0x9b` | overrides |
| spindle stop | `0x9E` | sent on HOLD while an M3 layer is active (A6) |

Realtime bytes bypass the character count (D9) and use a write path that never waits on the line-write lock (A23).

## Character-counting streamer

`Streamer(rx_buffer, mode in {char_count, ping_pong})` is "pure-ish": no threads; the `Controller` drives it. API: `can_send(line)`, `on_sent(line)`, `on_ack(msg) -> acked line` (raises `StreamerDesync` if nothing is pending), `in_flight`.

**Accounting (A22):** byte cost of a line is `len(line) + 1` (the newline); usable space is `rx_buffer - 1` (default 127 of 128, configurable per machine profile). A line longer than the buffer raises `ValueError` before sending (S-02). Comments and blank lines are stripped before streaming, and a `sent_index -> source_line` map makes `GrblErrorEvent.line_index` refer to the G-code file line. Acks are matched FIFO. `ping_pong` keeps one line in flight and is the fallback setting.

**Error policy.** On `error:N` during a job: stop (hold + reset) and emit `JobFinished(ok=False)`. Errors are never skipped. `StreamerDesync` also stops the job (T-02).

## Controller state machine

```mermaid
stateDiagram-v2
    [*] --> DISCONNECTED
    DISCONNECTED --> CONNECTING: connect()
    CONNECTING --> READY: welcome banner, $$ and $I read
    CONNECTING --> DISCONNECTED: failure / no banner (A23)
    READY --> RUNNING: run_job()
    RUNNING --> PAUSED: pause() sends !
    PAUSED --> RUNNING: resume() sends ~
    RUNNING --> READY: all lines acked and status Idle (A8)
    RUNNING --> ALARM: ALARM:n
    READY --> ALARM: ALARM:n
    ALARM --> READY: unlock()
    RUNNING --> READY: stop() (safe-stop, A5)
    PAUSED --> READY: stop()
    RUNNING --> ERROR: error:N / StreamerDesync
    ERROR --> READY: recovered after safe-stop
    READY --> DISCONNECTED: disconnect()
    RUNNING --> DISCONNECTED: transport lost
```

States are `DISCONNECTED CONNECTING READY RUNNING PAUSED ALARM ERROR`. The transitions out of `ERROR` and the failure path from `CONNECTING` are inferred from the test matrix (C-04, C-05, T-01, C-18); the plan lists the states and events but not an explicit transition table. Events: `StateChanged`, `StatusUpdated`, `LineAcked(index)`, `GrblErrorEvent(line_index, code, text)`, `AlarmEvent`, `JobFinished(ok, reason)`, `ConsoleLine`, `Disconnected(reason)`.

## Completion = Idle (A8)

`JobFinished(ok=True)` fires only when every line is acked **and** the status reports `Idle` (timeout = estimated remaining + 30 s, then a warning). The `go_to`, `frame` and `home` futures resolve on Idle. `BatchRunner` waits for `JobFinished`.

## Safe-stop sequence (A5)

1. Send `!`.
2. Poll `?` until `Hold:0` or `Idle`; timeout 2 s (on timeout, send `^X` anyway and expect `ALARM:3`).
3. Send `^X`; discard the in-flight count.
4. Accept no writes until the welcome banner arrives (timeout 3 s gives `Disconnected`).
5. If already Idle and not streaming: send `M5 S0` instead of resetting.

`stop()` never blocks the caller. `disconnect()`, app exit and an unhandled controller-thread exception use the same sequence (C-03, C-14, C-15, C-16). On HOLD with an M3 layer active, the controller also sends spindle stop `0x9E` (A6, C-17).

## Console filter (A1)

`send_command` passes through `console_filter(line, state, ack) -> Allowed | Blocked(reason)`:

- Always blocked: `$RST`, `$N`, `$n=` writes (those go through `MachineService.write_setting()`, after a `$$` backup).
- Blocked unless the safety ack is set and state is READY: lines containing `M3`, `M4`, `S<n>` with n>0, `G0` or `G1`.
- `fire()` and `frame()` raise `SafetyAckRequired` without the ack (C-12, C-13).
- `send_command` raises `BusyError` while RUNNING or PAUSED (C-10).

## Transports

`Transport` protocol: `open`, `close`, `write`, `readline(timeout_s) -> str | None` (None on timeout; `TransportClosed` on disconnect), `is_open`. `SerialTransport(port, baud)` uses `write_timeout=1 s` and, if no banner arrives within 2.5 s of opening, sends `\r\n` then `$I` (A23). `list_ports()` ranks CH340/CP210x first. A `fake://?homing=0&rx=128&time_scale=0` URL is accepted wherever a port is (Task 11).

## FakeGrbl and fault injection

`FakeGrbl(settings, rx_buffer=128, faults=FakeFaults())` simulates welcome on open/reset, ok/error per line, `$$`, `$I`, `$G`, `$H` (error:5 when `$22=0`), `$X`, `$J=`, `?`, `!`, `~`, `^X`, RX-buffer overflow detection (asserts), motion time at feed (scaled by `time_scale`; 0 makes it instant), and alarms on soft limit. `FakeFaults(drop_after_lines, error_on_line, alarm_after_s, garble_rate, stall_s)` drives the torture tier (T-01 to T-06). The shipped `kerf.grbl.fake` is re-exported for tests via `tests/fakes/fake_grbl.py` (§5.11).

## See also

[Safety model](safety-model.md), [Job pipeline](job-pipeline.md), [Testing](testing.md).
