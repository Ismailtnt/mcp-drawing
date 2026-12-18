from __future__ import annotations

import math
from collections import Counter

import ezdxf
import pytest

from drawing_assistant.drawing_core.dxf import block_extractor
from drawing_assistant.drawing_core.dxf.dimension_extractor import parse_override_number
from drawing_assistant.drawing_core.dxf.processor import (
    DxfProcessingError,
    extract_dxf,
    inspect_dxf,
    load_dxf,
)
from drawing_assistant.drawing_core.geometry.measurements import raw_measurements
from drawing_assistant.drawing_core.geometry.unified_model import Unit


@pytest.fixture(scope="module")
def plan(sample_dir):
    return extract_dxf(sample_dir / "floor_plan.dxf", "s/floor_plan.dxf")


def test_metadata_and_units(sample_dir):
    doc = inspect_dxf(sample_dir / "floor_plan.dxf", "s/floor_plan.dxf")
    assert doc.metadata["dxf_version"] == "AC1032"
    assert doc.metadata["acad_release"] == "R2018"
    assert doc.units == Unit.MM and doc.units_declared == "$INSUNITS=4"
    assert any("not always correct" in w for w in doc.diagnostics.warnings)
    assert doc.metadata["modelspace_entity_counts"]["LINE"] == 3


@pytest.mark.parametrize("name,expected", [("unitless.dxf", Unit.UNITLESS), ("no_units.dxf", Unit.UNITLESS)])
def test_unknown_units(sample_dir, name, expected):
    doc = inspect_dxf(sample_dir / name, f"s/{name}")
    assert doc.units == expected
    assert any("calibration" in w for w in doc.diagnostics.warnings)


def test_lines_and_circles(plan):
    line = next(e for e in plan.elements if e.entity_type == "LINE" and e.layer == "WALLS")
    assert line.geometry.start == (5000, 0) and line.geometry.end == (5000, 8000)
    assert line.handle is not None and line.units == Unit.MM
    col = next(e for e in plan.elements if e.entity_type == "CIRCLE" and e.layer == "COLUMNS")
    assert col.geometry.center == (2000, 2000) and col.geometry.radius == 300
    arc = next(e for e in plan.elements if e.entity_type == "ARC")
    q = {m.quantity: m.value for m in raw_measurements(arc)}
    assert q["length"] == pytest.approx(math.pi / 2 * 500)


def test_polylines(plan):
    walls = next(
        e for e in plan.elements if e.entity_type == "LWPOLYLINE" and e.layer == "WALLS" and e.geometry.closed
    )
    q = {m.quantity: m.value for m in raw_measurements(walls)}
    assert q["perimeter"] == 36000 and q["area"] == 80_000_000
    bulged = next(e for e in plan.elements if e.entity_type == "LWPOLYLINE" and e.geometry.bulges)
    q = {m.quantity: m.value for m in raw_measurements(bulged)}
    assert q["length"] == pytest.approx(math.pi * 1000)


def test_layers(plan):
    layers = {lyr.name: lyr for lyr in plan.layers}
    assert not layers["HIDDEN"].is_on and layers["FROZEN"].is_frozen
    assert layers["WALLS"].entity_count == 3
    assert layers["WALLS"].entity_types == {"LWPOLYLINE": 2, "LINE": 1}
    assert layers["FURNITURE"].entity_types == {"INSERT": 2}


def test_block_expansion_with_transform(plan):
    furniture = [e for e in plan.elements if e.processing.block_path]
    assert Counter(e.entity_type for e in furniture) == {"LWPOLYLINE": 2, "CIRCLE": 2}
    rotated = [e for e in furniture if e.entity_type == "CIRCLE" and e.geometry.radius == 400]
    assert len(rotated) == 1, "2x scaled nested CHAIR circle"
    c = rotated[0]
    assert c.geometry.center == pytest.approx((7600, 2000))
    assert c.processing.block_path == ["TABLE", "CHAIR"]
    assert c.layer == "FURNITURE"  # layer-0 entity inherits the INSERT layer
    assert c.attributes.get("inherited_layer_from_insert") is True
    assert c.handle is None and c.processing.insert_handle is not None
    table = next(
        e
        for e in furniture
        if e.entity_type == "LWPOLYLINE" and e.processing.insert_handle == c.processing.insert_handle
    )
    q = {m.quantity: m.value for m in raw_measurements(table)}
    assert q["area"] == pytest.approx(1000 * 500 * 4)


def test_block_definitions_and_references(sample_dir):
    doc, _ = load_dxf(sample_dir / "floor_plan.dxf")
    defs = {d.name: d for d in block_extractor.extract_block_definitions(doc)}
    assert defs["TABLE"].nested_blocks == ["CHAIR"] and defs["CHAIR"].reference_count == 1
    refs = block_extractor.extract_block_references(doc)
    tables = [r for r in refs if r.block_name == "TABLE"]
    assert len(tables) == 2 and {r.rotation for r in tables} == {0.0, 90.0}


def test_cyclic_blocks_do_not_recurse(sample_dir):
    doc = extract_dxf(sample_dir / "cyclic.dxf", "s/cyclic.dxf")
    assert (
        doc.diagnostics.unsupported.get("INSERT:cyclic", 0) >= 1
        or doc.diagnostics.unsupported.get("INSERT:expansion_error", 0) >= 1
    )
    assert len(doc.elements) < 50


def test_max_depth(sample_dir):
    doc = extract_dxf(sample_dir / "floor_plan.dxf", "s/f.dxf", max_block_depth=1)
    assert doc.diagnostics.unsupported.get("INSERT:max_depth_exceeded") == 2


def test_dimensions(plan):
    dims = [e.geometry for e in plan.elements if e.kind == "dimension"]
    assert len(dims) == 2
    measured = next(d for d in dims if not d.text_override)
    assert measured.measurement == pytest.approx(10000) and measured.display_text == "<>"
    over = next(d for d in dims if d.text_override)
    assert over.display_text == "9.5 m" and over.measurement == pytest.approx(8000)
    assert over.override_value == 9.5 and over.override_mismatch is True


def test_override_parsing():
    assert parse_override_number("\\A1;{\\C1;12.5}") == 12.5
    assert parse_override_number("3,25 m") == 3.25
    assert parse_override_number("TYP.") is None


def test_unsupported_entities_reported(plan):
    assert plan.diagnostics.unsupported == {"RAY": 1}


def test_texts(plan):
    texts = {e.geometry.text: e for e in plan.elements if e.kind == "text"}
    assert set(texts) == {"LIVING ROOM", "KITCHEN\nAREA 40 m2"}
    assert texts["LIVING ROOM"].geometry.insert == (1500, 6500)
    assert texts["LIVING ROOM"].attributes["bbox_estimated"] is True


def test_mirrored_ocs(sample_dir):
    doc = extract_dxf(sample_dir / "mirrored.dxf", "s/m.dxf")
    circle = next(e for e in doc.elements if e.entity_type == "CIRCLE")
    assert circle.geometry.center == pytest.approx((-10, 0))  # OCS x is mirrored when extrusion is -Z
    arc = next(e for e in doc.elements if e.entity_type == "ARC")
    assert arc.geometry.center == pytest.approx((-10, 0))
    # OCS arc 0..90 deg maps to WCS 90..180 deg (counter-clockwise convention kept)
    assert arc.geometry.start_angle == pytest.approx(90) and arc.geometry.end_angle == pytest.approx(180)
    q = {m.quantity: m.value for m in raw_measurements(arc)}
    assert q["length"] == pytest.approx(math.pi / 2 * 5)


def test_malformed_dxf(sample_dir):
    with pytest.raises(DxfProcessingError):
        load_dxf(sample_dir / "malformed.dxf")


def test_corrupt_dxf_reports_auditor_errors(sample_dir):
    doc = inspect_dxf(sample_dir / "corrupt.dxf", "s/c.dxf")
    assert any("auditor" in w for w in doc.diagnostics.warnings)


def test_recoverable_dxf_does_not_crash(sample_dir):
    # ezdxf's recover mode drops the unparsable entity instead of failing the whole file
    doc = extract_dxf(sample_dir / "recoverable.dxf", "s/r.dxf")
    assert doc.elements == []


def test_element_limit(sample_dir):
    doc = extract_dxf(sample_dir / "floor_plan.dxf", "s/f.dxf", max_elements=3)
    assert len(doc.elements) == 3 and doc.diagnostics.truncated


def test_spline_and_ellipse_approximated(tmp_path):
    d = ezdxf.new()
    msp = d.modelspace()
    msp.add_ellipse((0, 0), (10, 0), 0.5)
    msp.add_spline([(0, 0), (1, 1), (2, 0), (3, 1)])
    p = tmp_path / "curves.dxf"
    d.saveas(p)
    doc = extract_dxf(p, "s/c.dxf")
    assert {e.entity_type for e in doc.elements} == {"ELLIPSE", "SPLINE"}
    assert all(e.processing.approximated for e in doc.elements)
    ell = next(e for e in doc.elements if e.entity_type == "ELLIPSE")
    assert ell.geometry.closed
    area = next(m for m in raw_measurements(ell) if m.quantity == "area")
    assert area.value == pytest.approx(math.pi * 10 * 5, rel=1e-3) and not area.exact
