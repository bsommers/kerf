"""Document model validation and schema migration (D-03, D-04)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from kerf.core.document import CutSettings, Document, JobSettings, RotarySettings
from kerf.core.errors import ProjectLoadError, SchemaVersionError
from kerf.core.machine import MachineProfile
from kerf.core.project import migrate, parse_document
from tests.support.projects import make_doc

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "projects" / "v0_basic.json"


def raw_doc() -> dict[str, Any]:
    return json.loads(make_doc().model_dump_json())


@pytest.mark.case("D-03")
def test_valid_doc_parses() -> None:
    assert parse_document(raw_doc()) == make_doc()


@pytest.mark.case("D-03")
def test_unknown_kind() -> None:
    raw = raw_doc()
    raw["shapes"][3]["kind"] = "blob"
    with pytest.raises(ProjectLoadError) as ei:
        parse_document(raw)
    assert ei.value.where is not None
    assert ei.value.where.startswith("shapes[3]")


@pytest.mark.case("D-03")
def test_missing_field() -> None:
    raw = raw_doc()
    del raw["shapes"][0]["w"]
    with pytest.raises(ProjectLoadError) as ei:
        parse_document(raw)
    assert ei.value.where == "shapes[0].w"


@pytest.mark.case("D-03")
def test_dangling_layer() -> None:
    raw = raw_doc()
    raw["shapes"][2]["layer_id"] = "nope"
    with pytest.raises(ProjectLoadError, match=r"shapes\[2\]\.layer_id"):
        parse_document(raw)


@pytest.mark.case("D-03")
def test_power_min_gt_max() -> None:
    raw = raw_doc()
    raw["layers"][0]["settings"].update(power_min_pct=60, power_max_pct=50)
    with pytest.raises(ProjectLoadError, match=r"layers\[0\]\.settings"):
        parse_document(raw)
    with pytest.raises(ValidationError):
        CutSettings(speed_mm_min=10, power_min_pct=60, power_max_pct=50)


@pytest.mark.case("D-03")
def test_duplicate_ids() -> None:
    raw = raw_doc()
    raw["shapes"][1]["id"] = raw["shapes"][0]["id"]
    with pytest.raises(ProjectLoadError, match=r"shapes\[1\]\.id"):
        parse_document(raw)
    raw = raw_doc()
    raw["layers"].append(dict(raw["layers"][0]))
    with pytest.raises(ProjectLoadError, match=r"layers\[1\]\.id"):
        parse_document(raw)


@pytest.mark.case("D-03")
@pytest.mark.parametrize(("idx", "key"), [(3, "d"), (4, "outline_d")])
def test_bad_path_data(idx: int, key: str) -> None:
    raw = raw_doc()
    raw["shapes"][idx][key] = "M 0 0 L bogus"
    with pytest.raises(ProjectLoadError, match=rf"shapes\[{idx}\]\.{key}"):
        parse_document(raw)
    with pytest.raises(ValidationError, match=rf"shapes\[{idx}\]\.{key}"):
        Document.model_validate(raw)


@pytest.mark.case("D-03")
def test_extra_keys_forbidden() -> None:
    raw = raw_doc()
    raw["surprise"] = 1
    with pytest.raises(ProjectLoadError, match="surprise"):
        parse_document(raw)


@pytest.mark.case("D-03")
def test_non_object_and_bad_version() -> None:
    with pytest.raises(ProjectLoadError):
        parse_document([1])
    for bad in (None, "1", 1.5, True):
        raw = raw_doc()
        raw["schema_version"] = bad
        with pytest.raises(ProjectLoadError):
            parse_document(raw)
    raw = raw_doc()
    del raw["schema_version"]
    with pytest.raises(ProjectLoadError):
        parse_document(raw)


@pytest.mark.case("D-04")
def test_v0_migrates() -> None:
    raw = json.loads(FIXTURE.read_text())
    doc = parse_document(raw)
    assert doc.schema_version == 1
    assert doc.job == JobSettings()
    assert doc.layers[0].settings.line_interval_mm == pytest.approx(0.1)
    assert "dpi" not in doc.layers[0].settings.model_dump()
    assert raw["schema_version"] == 0  # input not mutated


@pytest.mark.case("D-04")
def test_future_version() -> None:
    with pytest.raises(SchemaVersionError):
        migrate({"schema_version": 2})
    with pytest.raises(ProjectLoadError):
        migrate({})


@pytest.mark.case("D-04")
def test_v1_rejects_dpi() -> None:
    raw = raw_doc()
    raw["layers"][0]["settings"]["dpi"] = 254
    with pytest.raises(ProjectLoadError, match="dpi"):
        parse_document(raw)


@pytest.mark.case("D-03")
def test_defaults() -> None:
    cs = CutSettings(speed_mm_min=100, power_max_pct=10)
    assert (cs.laser_on, cs.line_interval_mm, cs.overscan_mm, cs.dither) == (
        "M4",
        0.1,
        2.5,
        "floyd_steinberg",
    )
    assert cs.bidirectional
    assert cs.passes == 1
    assert not cs.negative
    js = JobSettings()
    assert (js.origin_mode, js.anchor, js.registration, js.registration_wco) == (
        "absolute",
        "bl",
        None,
        None,
    )
    r = RotarySettings(
        enabled=True, steps_per_rev=200, roller_diameter_mm=10, object_diameter_mm=50, y_scale=1
    )
    assert r.y_invert is False
    assert r.axis == "Y"
    d = make_doc()
    assert d.rotary is None
    assert d.shapes[0].transform == (1, 0, 0, 1, 0, 0)


@pytest.mark.case("D-03")
def test_machine_profile_models() -> None:
    m = MachineProfile.model_validate(
        {
            "id": "a5",
            "name": "A5",
            "vendor": "v",
            "model": "m",
            "bed_w_mm": 400,
            "bed_h_mm": 410,
            "fixtures": [
                {
                    "id": "h",
                    "name": "H",
                    "w_mm": 380,
                    "h_mm": 284,
                    "x_mm": 10,
                    "y_mm": 5,
                    "height_mm": 22,
                }
            ],
            "rotaries": [
                {
                    "id": "r3",
                    "name": "R3",
                    "kind": "roller",
                    "steps_per_rev": 1600,
                    "roller_diameter_mm": 8,
                    "needs_columns": False,
                }
            ],
            "setup_profiles": {
                "flat": {"fixture_id": None, "camera_alignment": "flat"},
                "honeycomb": {"fixture_id": "h", "camera_alignment": "honeycomb"},
            },
            "probed": {"110": "8000"},
        }
    )
    assert m.origin == "front_left"
    assert m.s_max == 1000
    assert m.probed == {110: "8000"}
    assert MachineProfile.model_validate_json(m.model_dump_json()) == m
    with pytest.raises(ValidationError):
        MachineProfile.model_validate({**m.model_dump(), "fire_max_pct": 9})
