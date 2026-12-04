"""SEC-02: no PySide6 import outside kerf.gui / kerf.qtbridge (plan §3, §5.5)."""

from pathlib import Path

import pytest

from tests.support.layering import ALLOWED_QT_PACKAGES, qt_import_violations

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "layering"


@pytest.mark.case("SEC-02")
def test_kerf_has_no_qt_imports_outside_gui() -> None:
    assert qt_import_violations(ROOT / "kerf", ALLOWED_QT_PACKAGES) == []


@pytest.mark.case("SEC-02")
def test_guard_fires_on_static_and_dynamic_imports() -> None:
    found = qt_import_violations(FIXTURES / "badpkg", {"gui", "qtbridge"})
    assert sorted(v.split(":")[0] for v in found) == ["core/mod.py", "core/sneaky.py"]


@pytest.mark.case("SEC-02")
def test_guard_allows_gui_packages() -> None:
    assert qt_import_violations(FIXTURES / "goodpkg", {"gui", "qtbridge"}) == []


@pytest.mark.case("SEC-02")
def test_guard_reports_unparseable_file(tmp_path: Path) -> None:
    (tmp_path / "broken.py").write_text("def (:\n")
    assert [v.split(":")[0] for v in qt_import_violations(tmp_path, set())] == ["broken.py"]
