from __future__ import annotations

import csv
import io
import json

from PIL import Image

from drawing_assistant.drawing_core.dxf.processor import extract_dxf
from drawing_assistant.drawing_core.exporters.csv_exporter import export_csv
from drawing_assistant.drawing_core.exporters.json_exporter import export_json
from drawing_assistant.drawing_core.geometry.unified_model import (
    CoordinateSpace,
    DrawingDocument,
    DrawingElement,
    SourceFormat,
    TextGeometry,
    Unit,
)
from drawing_assistant.drawing_core.visualization.overlays import OverlayOptions, render_world_view


def test_json_roundtrip(sample_dir, tmp_path):
    doc = extract_dxf(sample_dir / "floor_plan.dxf", "s/f.dxf")
    out = tmp_path / "x.json"
    n = export_json(doc, out)
    data = json.loads(out.read_text())
    assert n == len(doc.elements) == len(data["elements"])
    assert data["schema_version"] == "1.0" and data["units"] == "mm"
    back = DrawingDocument.model_validate({k: v for k, v in data.items() if k != "schema_version"})
    assert back.elements[0].geometry == doc.elements[0].geometry


def test_json_without_elements(sample_dir, tmp_path):
    doc = extract_dxf(sample_dir / "floor_plan.dxf", "s/f.dxf")
    out = tmp_path / "y.json"
    assert export_json(doc, out, include_elements=False) == 0
    assert "elements" not in json.loads(out.read_text())


def test_csv_rows_and_formula_escaping(tmp_path):
    evil = DrawingElement(
        id="t1",
        source_format=SourceFormat.DXF,
        source_file="s/x.dxf",
        entity_type="TEXT",
        geometry=TextGeometry(text='=HYPERLINK("http://evil","x")', insert=(0, 0)),
        coordinate_space=CoordinateSpace.DXF_WCS,
        units=Unit.MM,
    )
    doc = DrawingDocument(
        file_id="s/x.dxf",
        source_format=SourceFormat.DXF,
        units=Unit.MM,
        coordinate_space=CoordinateSpace.DXF_WCS,
        elements=[evil],
    )
    out = tmp_path / "x.csv"
    assert export_csv(doc, out) == 1
    rows = list(csv.DictReader(out.open()))
    assert rows[0]["text"].startswith("'=")


def test_csv_measurements(sample_dir, tmp_path):
    doc = extract_dxf(sample_dir / "floor_plan.dxf", "s/f.dxf")
    out = tmp_path / "p.csv"
    export_csv(doc, out, include_geometry=False)
    rows = list(csv.DictReader(out.open()))
    walls = [r for r in rows if r["layer"] == "WALLS" and r["entity_type"] == "LWPOLYLINE" and r["area"]]
    assert float(walls[0]["area"]) == 80_000_000
    assert all(r["geometry_json"] == "" for r in rows)


def test_dxf_world_view_png(sample_dir):
    doc = extract_dxf(sample_dir / "floor_plan.dxf", "s/f.dxf")
    hl = {doc.elements[0].id}
    img = render_world_view(doc.elements, doc.extents, 800, 10_000_000, OverlayOptions(), hl)
    im = Image.open(io.BytesIO(img.png))
    assert im.width == 800 and img.highlighted == 1 and img.drawn_elements == len(doc.elements)


def test_world_view_respects_pixel_budget(sample_dir):
    doc = extract_dxf(sample_dir / "floor_plan.dxf", "s/f.dxf")
    img = render_world_view(doc.elements, doc.extents, 4000, 200_000)
    assert img.width * img.height <= 210_000
