"""Tooling: matrix ID extraction for scripts/matrix_coverage.py (plan §9)."""

from pathlib import Path

from scripts.matrix_coverage import covered_ids, matrix_ids

PLAN = """
| ID | Dim | Case |
|---|---|---|
| U-01 | happy | x |
| SEC-02 | security | y |
| UI-04 | gui | z |
not a row U-99
## 10. Review amendments (binding)
New tests: **C-12** (filter), **K-04**, **K-05**. Tests C-02 and B-01 assert (not new).
"""


def test_matrix_ids_from_table_rows_and_bold_amendments() -> None:
    assert matrix_ids(PLAN) == {"U-01", "SEC-02", "UI-04", "C-12", "K-04", "K-05"}


def test_bold_ids_before_amendments_are_ignored() -> None:
    assert matrix_ids("Intro **Z-01**\n| U-01 | a |\n") == {"U-01"}


def test_covered_ids_reads_case_markers(tmp_path: Path) -> None:
    (tmp_path / "test_a.py").write_text(
        '@pytest.mark.case("U-01")\ndef t(): ...\n'
        '@pytest.mark.case( "C-12" )\n@pytest.mark.unit\ndef u(): ...\n'
        "x = '@pytest.mark.case(\"Q-01\")'  # a string, not a decorator\n"
    )
    (tmp_path / "notes.txt").write_text('@pytest.mark.case("X-01")')
    assert covered_ids(tmp_path) == {"U-01", "C-12"}
