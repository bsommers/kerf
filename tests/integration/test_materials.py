"""Material database: seeding, constraints, import/export, migration (M-05..M-07, M-09, M-10)."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

import pytest

from kerf.core.document import CutSettings
from kerf.core.errors import KerfError
from kerf.materials.db import MaterialDB, MaterialDBError, MaterialRow, RecipeRow

PROFILE = "atomstack-a5"


def _st(**kw: float) -> CutSettings:
    base: dict[str, float] = {"speed_mm_min": 500, "power_max_pct": 50}
    base.update(kw)
    return CutSettings.model_validate(base)


@pytest.fixture
def db(tmp_path: Path) -> MaterialDB:
    d = MaterialDB(tmp_path / "m.sqlite")
    yield d  # type: ignore[misc]
    d.close()


def _empty(tmp_path: Path, name: str) -> MaterialDB:
    d = MaterialDB(tmp_path / name)
    for m in d.search():
        d.delete_material(m.id)
    return d


@pytest.mark.case("M-05")
def test_first_open_seeds_unverified(db: MaterialDB) -> None:
    rows = db.search()
    assert len(rows) >= 10
    assert all(isinstance(r, MaterialRow) for r in rows)
    names = " ".join(r.name.lower() for r in rows)
    for word in ("basswood", "birch", "mdf", "cardboard", "kraft", "leather", "acrylic", "slate"):
        assert word in names
    n = 0
    for m in rows:
        for r in db.recipes(m.id, PROFILE):
            n += 1
            assert isinstance(r, RecipeRow)
            assert r.verified is False
            assert r.source == "seed: starting point — run a test grid"
            assert r.settings.passes >= 1
    assert n >= 10


@pytest.mark.case("M-05")
def test_acrylic_is_engrave_only_with_note(db: MaterialDB) -> None:
    (m,) = db.search("acrylic")
    assert "clear" in m.notes.lower()
    assert {r.operation for r in db.recipes(m.id, PROFILE)} <= {"fill", "image", "score"}


@pytest.mark.case("M-05")
def test_search_text_category_laser(db: MaterialDB) -> None:
    assert [m.name for m in db.search("BASSWOOD")]
    assert all("basswood" in m.name.lower() for m in db.search("basswood"))
    cat = db.search()[0].category
    assert all(m.category == cat for m in db.search(category=cat))
    assert db.search(laser_profile="nonexistent") == []
    assert len(db.search(laser_profile=PROFILE)) == len(db.search())


@pytest.mark.case("M-05")
def test_upsert_and_filter_by_profile(db: MaterialDB) -> None:
    mid = db.add_material("Test ply", "wood", 4.0, "n")
    rid = db.upsert_recipe(mid, "other-laser", "cut", _st(), True, "mine")
    rid2 = db.upsert_recipe(mid, "other-laser", "cut", _st(speed_mm_min=300), True, "again")
    assert rid == rid2
    got = db.get_recipe(rid)
    assert got.settings.speed_mm_min == 300
    assert got.verified
    assert got.notes == "again"
    assert got.source == "user"
    assert db.recipes(mid, PROFILE) == []
    assert [r.id for r in db.recipes(mid, "other-laser")] == [rid]
    assert [m.id for m in db.search(laser_profile="other-laser")] == [mid]


@pytest.mark.case("M-06")
def test_constraints(db: MaterialDB) -> None:
    mid = db.add_material("X", "wood", 3.0)
    with pytest.raises(MaterialDBError):
        db.add_material("X", "wood", 3.0)
    with pytest.raises(MaterialDBError):
        db.add_material("neg", "wood", -1.0)
    with pytest.raises(MaterialDBError):
        db.upsert_recipe(mid, PROFILE, "bogus", _st(), False, "")
    with pytest.raises(MaterialDBError):
        db.upsert_recipe(9999, PROFILE, "cut", _st(), False, "")
    assert issubclass(MaterialDBError, KerfError)


@pytest.mark.case("M-06")
def test_invalid_settings_json_rejected_on_read(db: MaterialDB, tmp_path: Path) -> None:
    mid = db.add_material("Y", "wood", 3.0)
    rid = db.upsert_recipe(mid, PROFILE, "cut", _st(), False, "")
    db.close()
    raw = sqlite3.connect(tmp_path / "m.sqlite")
    raw.execute("UPDATE recipe SET settings_json=? WHERE id=?", ('{"speed_mm_min": -5}', rid))
    raw.commit()
    raw.close()
    with MaterialDB(tmp_path / "m.sqlite") as d2, pytest.raises(MaterialDBError):
        d2.get_recipe(rid)


@pytest.mark.case("M-06")
def test_cascade_delete(db: MaterialDB) -> None:
    mid = db.add_material("Z", "wood", 3.0)
    rid = db.upsert_recipe(mid, PROFILE, "cut", _st(), False, "")
    db.delete_material(mid)
    assert db.recipes(mid, PROFILE) == []
    with pytest.raises(MaterialDBError):
        db.get_recipe(rid)


@pytest.mark.case("M-05")
def test_sql_metacharacters_harmless(db: MaterialDB) -> None:
    before = len(db.search())
    assert db.search("'; DROP TABLE material; --") == []
    assert db.search(category="x' OR '1'='1") == []
    assert db.search("%") == []
    assert len(db.search()) == before
    mid = db.add_material("o'brien; DROP TABLE recipe;--", "wood", 1.0)
    assert db.search("DROP TABLE recipe")[0].id == mid


@pytest.mark.case("M-07")
def test_export_import_round_trip(db: MaterialDB, tmp_path: Path) -> None:
    out = tmp_path / "e.json"
    db.export_json(out)
    data = json.loads(out.read_text())
    assert data["schema_version"] == 1
    assert data["materials"]
    other = _empty(tmp_path, "o.sqlite")
    rep = other.import_json(out)
    assert rep.added == len(data["materials"])
    assert rep.errors == []
    assert rep.skipped == 0
    out2 = tmp_path / "e2.json"
    other.export_json(out2)
    assert json.loads(out2.read_text()) == data
    other.close()


@pytest.mark.case("M-07")
def test_import_conflict_keep_or_overwrite(db: MaterialDB, tmp_path: Path) -> None:
    mid = db.add_material("Conf", "wood", 3.0)
    db.upsert_recipe(mid, PROFILE, "cut", _st(speed_mm_min=111), True, "orig")
    out = tmp_path / "e.json"
    db.export_json(out)
    data = json.loads(out.read_text())
    for m in data["materials"]:
        if m["name"] == "Conf":
            m["recipes"][0]["settings"]["speed_mm_min"] = 222
    out.write_text(json.dumps(data))
    rep = db.import_json(out)
    assert rep.updated == 0
    assert rep.skipped >= 1
    assert rep.errors == []
    assert db.recipes(mid, PROFILE)[0].settings.speed_mm_min == 111
    rep = db.import_json(out, overwrite=True)
    assert rep.updated >= 1
    assert rep.errors == []
    assert db.recipes(mid, PROFILE)[0].settings.speed_mm_min == 222


@pytest.mark.case("M-07")
def test_import_bad_entries_reported(db: MaterialDB, tmp_path: Path) -> None:
    p = tmp_path / "bad.json"
    bad = {
        "schema_version": 1,
        "materials": [
            {"name": "Good", "category": "wood", "thickness_mm": 1, "recipes": []},
            {"name": "Bad", "category": "wood", "thickness_mm": -3, "recipes": []},
            {"nonsense": True},
        ],
    }
    p.write_text(json.dumps(bad))
    rep = db.import_json(p)
    assert rep.added == 1
    assert len(rep.errors) == 2
    p.write_text("not json")
    with pytest.raises(MaterialDBError):
        db.import_json(p)


@pytest.mark.case("M-09")
def test_migration_v0_to_v1(tmp_path: Path) -> None:
    p = tmp_path / "v0.sqlite"
    sqlite3.connect(p).close()
    with MaterialDB(p) as d:
        assert d.search()
    c = sqlite3.connect(p)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 1
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    c.close()


@pytest.mark.case("M-09")
def test_future_version_refused_unmodified(tmp_path: Path) -> None:
    p = tmp_path / "future.sqlite"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE t(x)")
    c.execute("PRAGMA user_version = 7")
    c.commit()
    c.close()
    before = p.read_bytes()
    with pytest.raises(MaterialDBError):
        MaterialDB(p)
    assert p.read_bytes() == before


@pytest.mark.case("M-10")
def test_csv_export(db: MaterialDB, tmp_path: Path) -> None:
    out = tmp_path / "m.csv"
    db.export_csv(out)
    rows = list(csv.reader(out.read_text(encoding="utf-8").splitlines()))
    header, body = rows[0], rows[1:]
    for col in (
        "material",
        "category",
        "thickness_mm",
        "laser_profile",
        "operation",
        "speed_mm_min",
    ):
        assert col in header
    n = sum(len(db.recipes(m.id, PROFILE)) for m in db.search())
    assert len(body) == n
    assert n > 0
