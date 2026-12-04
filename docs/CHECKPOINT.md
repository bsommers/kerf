# Checkpoint — 2026-12-03

**State:** Tasks 1 and 3 done (verify: 99 passed, matrix 14/148). Public repo https://github.com/bsommers/kerf; docs site (MkDocs Material, Actions → Pages) at https://bsommers.github.io/kerf/ with user + system docs; every page carries a status box that must be updated as tasks land.
**Decided:** Python 3.12 + PySide6; Linux/Windows/macOS; internal units mm; M4 by default; preview drawn from emitted G-code; rotary handled by scaling Y in the emitter (never rewriting `$101`).
**Docs:** `docs/specs/001-kerf-laser-app/{spec,plan,research,data-model,quickstart}.md`, `checklists/hil.md`.
**Review:** adversarial review done; findings folded into plan.md §10 (A1–A26, binding).
**As-built notes (Task 1):** Python 3.12.11 via `.python-version`; PySide6 6.12.1; tests are tier-marked by directory (`tests/<tier>/`, enforced in conftest); `@pytest.mark.case("ID")` links tests to matrix IDs; `scripts/matrix_coverage.py` reports coverage (add `--strict` to verify.sh after Task 24). The network guard raises `NetworkBlockedError` (not an `OSError`, so code that catches `OSError` cannot swallow it). Ruff excludes `docs/`.
**Next:** Task 2 (read-only A5 probe, needs hardware) or Task 4 (document model + project file) / Task 10 (GRBL protocol parser), which can run in parallel.
