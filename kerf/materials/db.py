"""SQLite material database. Recipes are starting points, validated as CutSettings."""

from __future__ import annotations

import csv
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any

from pydantic import ValidationError

from kerf.core.document import CutSettings
from kerf.core.errors import KerfError
from kerf.materials.seed import load_seed

SCHEMA_VERSION = 1
_BUSY_TIMEOUT_S = 0.5
OPERATIONS = ("cut", "score", "fill", "image")
_RECIPE_KEY_SQL = (
    "SELECT id FROM recipe WHERE material_id = ? AND laser_profile = ? AND operation = ?"
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS material (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
  thickness_mm REAL NOT NULL CHECK (thickness_mm >= 0), notes TEXT DEFAULT '',
  UNIQUE (name, thickness_mm));
CREATE TABLE IF NOT EXISTS recipe (
  id INTEGER PRIMARY KEY, material_id INTEGER NOT NULL REFERENCES material(id) ON DELETE CASCADE,
  laser_profile TEXT NOT NULL,
  operation TEXT NOT NULL CHECK (operation IN ('cut','score','fill','image')),
  settings_json TEXT NOT NULL,
  verified INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL DEFAULT 'user', notes TEXT DEFAULT '',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE (material_id, laser_profile, operation));
"""


class MaterialDBError(KerfError):
    """Material DB corrupt, locked, unwritable, too new, or a write was invalid."""


@dataclass(frozen=True)
class MaterialRow:
    id: int
    name: str
    category: str
    thickness_mm: float
    notes: str


@dataclass(frozen=True)
class RecipeRow:
    id: int
    material_id: int
    laser_profile: str
    operation: str
    settings_json: str
    verified: bool
    source: str
    notes: str
    created_at: str
    updated_at: str

    @property
    def settings(self) -> CutSettings:
        return _parse_settings(self.settings_json)


@dataclass
class ImportReport:
    added: int = 0
    updated: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)


def _parse_settings(text: str) -> CutSettings:
    try:
        return CutSettings.model_validate_json(text)
    except ValidationError as e:
        raise MaterialDBError(f"invalid recipe settings: {e.error_count()} error(s)") from e


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _like(text: str) -> str:
    esc = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{esc}%"


class MaterialDB:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._conn: sqlite3.Connection | None = None
        self._check_version_readonly()
        try:
            conn = sqlite3.connect(self._path, timeout=_BUSY_TIMEOUT_S, isolation_level=None)
        except sqlite3.Error as e:
            raise MaterialDBError(f"cannot open material database: {e}") from e
        self._conn = conn
        try:
            self._init()
        except sqlite3.Error as e:
            self.close()
            raise MaterialDBError(f"cannot initialise material database: {e}") from e
        except MaterialDBError:
            self.close()
            raise

    def _check_version_readonly(self) -> None:
        if not self._path.exists():
            return
        try:
            ro = sqlite3.connect(
                f"{self._path.resolve().as_uri()}?mode=ro", uri=True, timeout=_BUSY_TIMEOUT_S
            )
            try:
                ver = int(ro.execute("PRAGMA user_version").fetchone()[0])
            finally:
                ro.close()
        except sqlite3.Error as e:
            raise MaterialDBError(f"cannot read material database: {e}") from e
        if ver > SCHEMA_VERSION:
            raise MaterialDBError(
                f"material database version {ver} is newer than supported {SCHEMA_VERSION}"
            )

    def _init(self) -> None:
        c = self._c
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("PRAGMA journal_mode = WAL")
        ver = int(c.execute("PRAGMA user_version").fetchone()[0])
        if ver < SCHEMA_VERSION:
            c.execute("BEGIN IMMEDIATE")
            try:
                for stmt in _SCHEMA.split(";"):
                    if stmt.strip():
                        c.execute(stmt)
                c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        if c.execute("SELECT COUNT(*) FROM material").fetchone()[0] == 0:
            self._import_materials(load_seed(), overwrite=False, report=ImportReport())

    @property
    def _c(self) -> sqlite3.Connection:
        if self._conn is None:
            raise MaterialDBError("material database is closed")
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> MaterialDB:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # ---- queries -------------------------------------------------------

    def _run(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        try:
            cur = self._c.execute(sql, params)
            cur.row_factory = sqlite3.Row
            return cur.fetchall()
        except sqlite3.IntegrityError as e:
            raise MaterialDBError(f"constraint violated: {e}") from e
        except sqlite3.Error as e:
            raise MaterialDBError(f"material database error: {e}") from e

    @staticmethod
    def _material(r: sqlite3.Row) -> MaterialRow:
        return MaterialRow(r["id"], r["name"], r["category"], r["thickness_mm"], r["notes"] or "")

    @staticmethod
    def _recipe(r: sqlite3.Row) -> RecipeRow:
        _parse_settings(r["settings_json"])  # validate on read
        return RecipeRow(
            r["id"],
            r["material_id"],
            r["laser_profile"],
            r["operation"],
            r["settings_json"],
            bool(r["verified"]),
            r["source"],
            r["notes"] or "",
            r["created_at"],
            r["updated_at"],
        )

    def search(
        self, text: str = "", category: str | None = None, laser_profile: str | None = None
    ) -> list[MaterialRow]:
        sql = "SELECT m.* FROM material m WHERE 1=1"
        params: list[Any] = []
        if text:
            sql += " AND (m.name LIKE ? ESCAPE '\\' OR m.notes LIKE ? ESCAPE '\\')"
            params += [_like(text), _like(text)]
        if category is not None:
            sql += " AND m.category = ?"
            params.append(category)
        if laser_profile is not None:
            sql += (
                " AND EXISTS (SELECT 1 FROM recipe r"
                " WHERE r.material_id = m.id AND r.laser_profile = ?)"
            )
            params.append(laser_profile)
        sql += " ORDER BY m.category, m.name, m.thickness_mm"
        return [self._material(r) for r in self._run(sql, tuple(params))]

    def recipes(self, material_id: int, laser_profile: str) -> list[RecipeRow]:
        rows = self._run(
            "SELECT * FROM recipe WHERE material_id = ? AND laser_profile = ? ORDER BY id",
            (material_id, laser_profile),
        )
        return [self._recipe(r) for r in rows]

    def get_recipe(self, recipe_id: int) -> RecipeRow:
        rows = self._run("SELECT * FROM recipe WHERE id = ?", (recipe_id,))
        if not rows:
            raise MaterialDBError(f"no recipe with id {recipe_id}")
        return self._recipe(rows[0])

    # ---- writes --------------------------------------------------------

    def add_material(self, name: str, category: str, thickness_mm: float, notes: str = "") -> int:
        self._run(
            "INSERT INTO material (name, category, thickness_mm, notes) VALUES (?, ?, ?, ?)",
            (name, category, thickness_mm, notes),
        )
        return int(self._run("SELECT last_insert_rowid() AS i")[0]["i"])

    def delete_material(self, material_id: int) -> None:
        self._run("DELETE FROM material WHERE id = ?", (material_id,))

    def upsert_recipe(
        self,
        material_id: int,
        laser_profile: str,
        op: str,
        st: CutSettings,
        verified: bool,
        notes: str,
        source: str = "user",
    ) -> int:
        _parse_settings(st.model_dump_json())
        now = _now()
        self._run(
            "INSERT INTO recipe (material_id, laser_profile, operation, settings_json, verified, "
            "source, notes, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (material_id, laser_profile, operation) DO UPDATE SET "
            "settings_json = excluded.settings_json, verified = excluded.verified, "
            "source = excluded.source, notes = excluded.notes, updated_at = excluded.updated_at",
            (
                material_id,
                laser_profile,
                op,
                st.model_dump_json(),
                int(verified),
                source,
                notes,
                now,
                now,
            ),
        )
        rows = self._run(
            _RECIPE_KEY_SQL,
            (material_id, laser_profile, op),
        )
        return int(rows[0]["id"])

    # ---- export / import -----------------------------------------------

    def _dump(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in self.search():
            recs = []
            for r in self._run("SELECT * FROM recipe WHERE material_id = ? ORDER BY id", (m.id,)):
                rr = self._recipe(r)
                recs.append(
                    {
                        "laser_profile": rr.laser_profile,
                        "operation": rr.operation,
                        "settings": json.loads(rr.settings_json),
                        "verified": rr.verified,
                        "source": rr.source,
                        "notes": rr.notes,
                    }
                )
            out.append(
                {
                    "name": m.name,
                    "category": m.category,
                    "thickness_mm": m.thickness_mm,
                    "notes": m.notes,
                    "recipes": recs,
                }
            )
        return out

    def export_json(self, path: Path) -> None:
        doc = {"schema_version": SCHEMA_VERSION, "materials": self._dump()}
        try:
            Path(path).write_text(
                json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
        except OSError as e:
            raise MaterialDBError(f"cannot write {path}: {e}") from e

    def export_csv(self, path: Path) -> None:
        cols = [
            "material", "category", "thickness_mm", "material_notes", "laser_profile", "operation",
            "speed_mm_min", "power_max_pct", "power_min_pct", "passes", "air_assist",
            "line_interval_mm", "verified", "source", "notes",
        ]  # fmt: skip
        try:
            with Path(path).open("w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                for m in self._dump():
                    for r in m["recipes"]:
                        s = r["settings"]
                        w.writerow(
                            [
                                m["name"], m["category"], m["thickness_mm"], m["notes"],
                                r["laser_profile"], r["operation"], s["speed_mm_min"],
                                s["power_max_pct"], s.get("power_min_pct", 0), s.get("passes", 1),
                                int(s.get("air_assist", False)), s.get("line_interval_mm", 0.1),
                                int(r["verified"]), r["source"], r["notes"],
                            ]
                        )  # fmt: skip
        except OSError as e:
            raise MaterialDBError(f"cannot write {path}: {e}") from e

    def import_json(self, path: Path, overwrite: bool = False) -> ImportReport:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            mats = data["materials"]
            if data.get("schema_version") != SCHEMA_VERSION or not isinstance(mats, list):
                raise ValueError("unsupported schema")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise MaterialDBError(f"cannot read material file {path}: {e}") from e
        report = ImportReport()
        self._import_materials(mats, overwrite, report)
        return report

    def _import_materials(self, mats: list[Any], overwrite: bool, report: ImportReport) -> None:
        for i, m in enumerate(mats):
            try:
                self._import_one(m, overwrite, report)
            except (MaterialDBError, KeyError, TypeError, ValueError, ValidationError) as e:
                report.errors.append(f"material #{i}: {e}")

    def _import_one(self, m: dict[str, Any], overwrite: bool, report: ImportReport) -> None:
        name, cat, thick = m["name"], m["category"], float(m["thickness_mm"])
        recs = m.get("recipes", [])
        parsed = [
            (r["laser_profile"], r["operation"], CutSettings.model_validate(r["settings"]), r)
            for r in recs
        ]
        found = self._run(
            "SELECT id FROM material WHERE name = ? AND thickness_mm = ?", (name, thick)
        )
        if found:
            mid = int(found[0]["id"])
            if overwrite:
                self._run(
                    "UPDATE material SET category = ?, notes = ? WHERE id = ?",
                    (cat, m.get("notes", ""), mid),
                )
        else:
            mid = self.add_material(name, cat, thick, m.get("notes", ""))
            report.added += 1
        for profile, op, st, r in parsed:
            exists = self._run(
                _RECIPE_KEY_SQL,
                (mid, profile, op),
            )
            if exists and not overwrite:
                report.skipped += 1
                continue
            self.upsert_recipe(
                mid, profile, op, st, bool(r.get("verified", False)),
                r.get("notes", ""), r.get("source", "user"),
            )  # fmt: skip
            if exists:
                report.updated += 1
        if found and not parsed:
            report.skipped += 1
