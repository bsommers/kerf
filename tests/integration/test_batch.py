"""BatchRunner: copies, atomic state, resume guard, abort, path containment (B-01..B-06)."""

# ruff: noqa: PT018

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kerf.app import commands
from kerf.app.batch import BETWEEN_COPIES, BatchEvent, BatchRunner, load_batch
from kerf.app.services import JobService, MachineFault, MachineSession
from kerf.core.errors import BatchError, SafetyAckRequired
from tests.support.appkit import FakeFarm, make_ctx, run_cli, simple_doc, write_project
from tests.support.timebox import timebox  # noqa: F401  (autouse fixture)

GOOD = ["G21", "G90", "M5 S0", "G1 X1 Y1 F1000 S0", "M5 S0"]
BAD = ["G21", "G90", "M5 S0", "G99", "M5 S0"]


class Emitter:
    """Stub emit: counts runs; ``fail_on`` lists 1-based run numbers that emit a bad line."""

    def __init__(self, fail_on: tuple[int, ...] = ()) -> None:
        self.runs = 0
        self.fail_on = fail_on

    def __call__(self, plan: Any, s_max: int, air: str) -> Iterator[str]:
        self.runs += 1
        return iter(BAD if self.runs in self.fail_on else GOOD)


def _clean(*_a: Any) -> list[Any]:
    return []


def _batch_dir(tmp_path: Path, jobs: list[tuple[str, int, str]] | None = None) -> Path:
    d = tmp_path / "batch"
    d.mkdir()
    jobs = jobs or [("a.kerf", 2, ""), ("b.kerf", 2, "")]
    parts = ['schema_version = 1\nmachine = "atomstack-a5"\nport = "fake://"\n']
    for name, copies, extra in jobs:
        if (d / name).parent == d:
            write_project(d / name, simple_doc(name=name))
        parts.append(f'[[job]]\nproject = "{name}"\ncopies = {copies}\n{extra}\n')
    p = d / "x.kerfbatch.toml"
    p.write_text("\n".join(parts))
    return p


class Rig:
    def __init__(self, tmp_path: Path, emitter: Emitter | None = None) -> None:
        self.farm = FakeFarm()
        self.ctx = make_ctx(tmp_path, self.farm)
        self.emitter = emitter or Emitter()
        self.session = MachineSession(
            self.ctx, "fake://", self.ctx.config.get_machine("atomstack-a5")
        )
        self.session.__enter__()
        self.js = JobService(
            self.ctx,
            self.session,
            preflight_fn=_clean,
            emit_fn=self.emitter,
        )

    def runner(
        self, path: Path, prompt: Any = None, confirm: bool = True, on_event: Any = None
    ) -> BatchRunner:
        return BatchRunner(
            path, self.js, prompt or (lambda _m: True), confirm_safety=confirm, on_event=on_event
        )

    def close(self) -> None:
        self.session.__exit__(None, None, None)


@pytest.fixture
def rig_factory(tmp_path: Path) -> Iterator[Any]:
    rigs: list[Rig] = []

    def make(emitter: Emitter | None = None) -> Rig:
        r = Rig(tmp_path, emitter)
        rigs.append(r)
        return r

    yield make
    for r in rigs:
        r.close()


def _state(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.with_suffix(".state.json").read_text())
    return data


@pytest.mark.case("B-01")
def test_two_jobs_two_copies_run_four_times_with_prompts(tmp_path: Path, rig_factory: Any) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 2, 'prompt = "Load blank"'), ("b.kerf", 2, "")])
    r = rig_factory()
    prompts: list[str] = []
    report = r.runner(path, lambda m: prompts.append(m) or True).run()
    assert r.emitter.runs == 4 and not report.aborted
    # The file's prompt on a.kerf, and an operator pause before every copy after the first.
    pause = BETWEEN_COPIES
    assert prompts == [
        "Job 1, copy 1 of 2.\nLoad blank",
        f"Job 1, copy 2 of 2.\nLoad blank\n{pause}",
        f"Job 2, copy 1 of 2.\n{pause}",
        f"Job 2, copy 2 of 2.\n{pause}",
    ]
    assert _state(path)["completed"] == [[0, 0], [0, 1], [1, 0], [1, 1]]
    assert r.farm.sent() == GOOD * 4  # each copy fully finished before the next began
    assert _state(path)["batch_sha256"]


@pytest.mark.case("B-01")
def test_batch_requires_confirm_safety_and_moves_nothing(tmp_path: Path, rig_factory: Any) -> None:
    path = _batch_dir(tmp_path)
    r = rig_factory()
    with pytest.raises(SafetyAckRequired):
        r.runner(path, confirm=False).run()
    assert r.farm.sent() == [] and not path.with_suffix(".state.json").exists()


@pytest.mark.case("B-02")
def test_failure_then_resume_runs_only_the_remaining_copies(
    tmp_path: Path, rig_factory: Any
) -> None:
    path = _batch_dir(tmp_path)
    r1 = rig_factory(Emitter(fail_on=(3,)))  # job 2, copy 1
    with pytest.raises(MachineFault):
        r1.runner(path).run()
    st = _state(path)
    assert st["completed"] == [[0, 0], [0, 1]]
    assert list(st["failed"]) == ["1:0"]
    r2 = rig_factory()
    report = r2.runner(path).run(resume=True)
    assert r2.emitter.runs == 2 and not report.aborted
    assert _state(path)["completed"] == [[0, 0], [0, 1], [1, 0], [1, 1]]
    assert _state(path)["failed"] == {}


@pytest.mark.case("B-02")
def test_resume_without_state_is_refused(tmp_path: Path, rig_factory: Any) -> None:
    path = _batch_dir(tmp_path)
    r = rig_factory()
    with pytest.raises(BatchError):
        r.runner(path).run(resume=True)
    assert r.farm.sent() == []


@pytest.mark.case("B-03")
@pytest.mark.parametrize(
    "case",
    ["escape", "absolute", "missing", "schema2", "copies0", "copies_neg", "no_jobs", "unknown_key"],
)
def test_bad_batch_is_rejected_before_any_motion(
    tmp_path: Path, rig_factory: Any, case: str
) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 1, "")])
    outside = write_project(tmp_path / "x.kerf")
    text = path.read_text()
    edits = {
        "escape": text.replace('"a.kerf"', '"../x.kerf"'),
        "absolute": text.replace('"a.kerf"', json.dumps(str(outside))),
        "missing": text.replace('"a.kerf"', '"gone.kerf"'),
        "schema2": text.replace("schema_version = 1", "schema_version = 2"),
        "copies0": text.replace("copies = 1", "copies = 0"),
        "copies_neg": text.replace("copies = 1", "copies = -3"),
        "no_jobs": "schema_version = 1\n",
        "unknown_key": text + "\nsurprise = true\n",
    }
    path.write_text(edits[case])
    with pytest.raises(BatchError):
        load_batch(path)
    r = rig_factory()
    with pytest.raises(BatchError):
        r.runner(path).run()
    assert r.farm.sent() == [] and r.emitter.runs == 0


@pytest.mark.case("B-03")
@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_symlink_escaping_the_batch_dir_is_rejected(tmp_path: Path) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 1, "")])
    outside = write_project(tmp_path / "outside.kerf")
    link = path.parent / "link.kerf"
    link.symlink_to(outside)
    path.write_text(path.read_text().replace('"a.kerf"', '"link.kerf"'))
    with pytest.raises(BatchError):
        load_batch(path)


@pytest.mark.case("B-04")
def test_editing_the_batch_after_a_partial_run_blocks_resume(
    tmp_path: Path, rig_factory: Any
) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 3, 'prompt = "next"')])
    r = rig_factory()
    answers = iter([True, False])
    report = r.runner(path, lambda _m: next(answers)).run()
    assert report.aborted and _state(path)["completed"] == [[0, 0]]
    path.write_text(path.read_text() + "\n# edited\n")
    r2 = rig_factory()
    with pytest.raises(BatchError, match="changed"):
        r2.runner(path).run(resume=True)
    assert r2.emitter.runs == 0


@pytest.mark.case("B-05")
def test_prompt_false_stops_at_the_copy_boundary_and_persists(
    tmp_path: Path, rig_factory: Any
) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 3, 'prompt = "swap"')])
    r = rig_factory()
    answers = iter([True, True, False])
    report = r.runner(path, lambda _m: next(answers)).run()
    assert report.aborted and r.emitter.runs == 2
    assert _state(path)["completed"] == [[0, 0], [0, 1]]
    r2 = rig_factory()
    report2 = r2.runner(path).run(resume=True)  # no prompt answers needed: auto-continue
    assert r2.emitter.runs == 1 and not report2.aborted
    assert _state(path)["completed"] == [[0, 0], [0, 1], [0, 2]]


@pytest.mark.case("B-06")
def test_current_position_copies_jog_back_to_the_snapshot(tmp_path: Path, rig_factory: Any) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 3, 'origin_mode = "current_position"')])
    r = rig_factory()
    r.session.controller.go_to(10, 20, 3000).result(5)
    r.runner(path).run()
    log = [x for x in r.farm.fakes[-1].log if not x.startswith("RT:")]
    jogs = [
        i for i, x in enumerate(log) if re.fullmatch(r"\$J=G90 G21 X10(\.0+)? Y20(\.0+)? F\d+.*", x)
    ]
    assert len(jogs) == 1 + 2  # the test's own go_to, then one per copy after the first
    first_job_line = log.index("G1 X1 Y1 F1000 S0")
    assert jogs[1] > first_job_line and jogs[2] > jogs[1]
    assert r.emitter.runs == 3


@pytest.mark.case("B-01")
def test_state_write_is_atomic_and_shaped(tmp_path: Path, rig_factory: Any) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 1, "")])
    r = rig_factory()
    r.runner(path).run()
    st = _state(path)
    assert st["schema_version"] == 1 and st["completed"] == [[0, 0]]
    assert not list(path.parent.glob(".*.tmp"))


@pytest.mark.case("B-01")
def test_batch_via_cli_with_real_gcode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr(commands, "_tty_prompt", lambda m: asked.append(m) or True)
    pytest.importorskip("kerf.gcode.emit")
    pytest.importorskip("kerf.gcode.preflight")
    path = _batch_dir(tmp_path, [("a.kerf", 2, "")])
    farm = FakeFarm()
    ctx = make_ctx(tmp_path, farm)
    code, _, err = run_cli(ctx, "--port", "fake://", "batch", "--confirm-safety", str(path))
    assert code == 0, err
    assert _state(path)["completed"] == [[0, 0], [0, 1]]
    assert len(asked) == 1 and BETWEEN_COPIES in asked[0]  # the pause before copy 2
    # unattended resume of a finished batch changes nothing and exits 0
    code, _, err = run_cli(
        ctx, "--port", "fake://", "batch", "--confirm-safety", "--resume", str(path)
    )
    assert code == 0, err


@pytest.mark.case("B-01")
def test_batch_always_pauses_between_copies_even_without_prompts(
    tmp_path: Path, rig_factory: Any
) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 3, "")])
    r = rig_factory()
    prompts: list[str] = []
    report = r.runner(path, lambda m: prompts.append(m) or True).run()
    assert r.emitter.runs == 3 and not report.aborted
    assert len(prompts) == 2 and all(BETWEEN_COPIES in m for m in prompts)


@pytest.mark.case("B-01")
def test_declining_the_pause_stops_before_the_next_copy(tmp_path: Path, rig_factory: Any) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 3, "")])
    r = rig_factory()
    report = r.runner(path, lambda _m: False).run()
    assert report.aborted and r.emitter.runs == 1
    assert _state(path)["completed"] == [[0, 0]]


@pytest.mark.case("B-01")
def test_unattended_cli_batch_stops_after_the_first_copy(tmp_path: Path) -> None:
    pytest.importorskip("kerf.gcode.emit")
    pytest.importorskip("kerf.gcode.preflight")
    path = _batch_dir(tmp_path, [("a.kerf", 2, "")])
    ctx = make_ctx(tmp_path, FakeFarm())
    code, out, err = run_cli(ctx, "--port", "fake://", "batch", "--confirm-safety", str(path))
    assert code == 1 and "copy boundary" in out + err  # pytest stdin is not a terminal
    assert _state(path)["completed"] == [[0, 0]]


@pytest.mark.case("B-07")
def test_events_report_waiting_and_copy_in_order_across_two_jobs(
    tmp_path: Path, rig_factory: Any
) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 2, ""), ("b.kerf", 1, "")])
    r = rig_factory()
    log: list[Any] = []

    def note(e: BatchEvent) -> None:
        log.append((e.kind, e.job_index, e.jobs, e.project, e.copy_index, e.copies))

    report = r.runner(path, lambda _m: log.append("prompt") or True, on_event=note).run()
    assert not report.aborted
    # No pause before the very first copy; a "waiting" event precedes every later question.
    assert log == [
        ("copy", 0, 2, "a.kerf", 0, 2),
        ("waiting", 0, 2, "a.kerf", 1, 2),
        "prompt",
        ("copy", 0, 2, "a.kerf", 1, 2),
        ("waiting", 1, 2, "b.kerf", 0, 1),
        "prompt",
        ("copy", 1, 2, "b.kerf", 0, 1),
    ]


@pytest.mark.case("B-07")
def test_declined_pause_has_no_copy_event_and_names_carry_no_directory(
    tmp_path: Path, rig_factory: Any
) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 2, "")])
    r = rig_factory()
    events: list[BatchEvent] = []
    report = r.runner(path, lambda _m: False, on_event=events.append).run()
    assert report.aborted and report.executed == 1
    assert [e.kind for e in events] == ["copy", "waiting"]
    assert all(e.project == "a.kerf" for e in events)


@pytest.mark.case("B-07")
def test_a_raising_event_callback_does_not_break_the_batch(
    tmp_path: Path, rig_factory: Any
) -> None:
    path = _batch_dir(tmp_path, [("a.kerf", 2, "")])
    r = rig_factory()

    def boom(_e: BatchEvent) -> None:
        raise RuntimeError("observer bug")

    report = r.runner(path, on_event=boom).run()
    assert r.emitter.runs == 2 and report.executed == 2 and not report.aborted
