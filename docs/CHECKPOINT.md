# Checkpoint — 2026-12-03

**State:** Tasks 1, 3, 4 and 10 are done. The gate passes on the Linux build host: 201 tests, matrix 23/148. Repo https://github.com/bsommers/kerf is public, GPL-3.0-or-later. Docs: Zensical → GitHub Pages (https://bsommers.github.io/kerf/). Every docs page has a status box, which must be updated when a task lands (roadmap rows, index "Implemented today").
**Owner decisions:** Python 3.12 + PySide6 for now; a future Rust UI uses Iced (research D10); CLI grammar `kerf [global options] <command> [command options] [arg ...]` (plan A27); commits use the bsommers no-reply email (history rewritten); no secrets, hostnames, IPs, local paths or personal emails in the repo (enforced by `scripts/check_hygiene.py` + `tests/security/test_repo_hygiene.py`).
**Process:** tasks run as parallel subagents, test-first. Afterwards: mutation-check the security tests, run the full gate on the Linux build host, commit one task per commit, then push.
**Gotcha:** a force-push did not trigger the path-filtered docs workflow; dispatch it manually (`gh workflow run docs`).
**Next:** Task 5 (shapes → polylines, line planner), Task 11 (transports + FakeGrbl), Task 13 (config/profiles/presets), Task 14 (material DB) and Task 8b (registration fit). These can run in parallel. Task 2 needs the A5 hardware.
