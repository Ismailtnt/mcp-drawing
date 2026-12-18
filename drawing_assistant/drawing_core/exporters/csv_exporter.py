"""CSV export: one row per element with flattened, spreadsheet-friendly columns."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from ..geometry.measurements import raw_measurements
from ..geometry.unified_model import DrawingDocument, DrawingElement, TextGeometry

COLUMNS = [
    "id",
    "source_format",
    "entity_type",
    "kind",
    "layer",
    "page",
    "layout",
    "handle",
    "coordinate_space",
    "units",
    "min_x",
    "min_y",
    "max_x",
    "max_y",
    "length",
    "perimeter",
    "area",
    "radius",
    "text",
    "approximated",
    "block_path",
    "geometry_json",
]

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe_cell(value: object) -> object:
    """Neutralise spreadsheet formula injection from drawing text (CWE-1236)."""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def element_row(el: DrawingElement, include_geometry: bool) -> dict[str, object]:
    q = {m.quantity: m.value for m in raw_measurements(el)}
    b = el.bbox
    row: dict[str, object] = {
        "id": el.id,
        "source_format": el.source_format.value,
        "entity_type": el.entity_type,
        "kind": el.kind,
        "layer": el.layer,
        "page": el.page,
        "layout": el.layout,
        "handle": el.handle,
        "coordinate_space": el.coordinate_space.value,
        "units": el.units.value,
        "min_x": b.min_x if b else None,
        "min_y": b.min_y if b else None,
        "max_x": b.max_x if b else None,
        "max_y": b.max_y if b else None,
        "length": q.get("length", q.get("distance")),
        "perimeter": q.get("perimeter", q.get("circumference")),
        "area": q.get("area"),
        "radius": q.get("radius"),
        "text": el.geometry.text if isinstance(el.geometry, TextGeometry) else None,
        "approximated": el.processing.approximated,
        "block_path": "/".join(el.processing.block_path or []) or None,
        "geometry_json": json.dumps(el.geometry.model_dump(mode="json"), separators=(",", ":"))
        if include_geometry
        else None,
    }
    return {k: _safe_cell(v) for k, v in row.items()}


def export_csv(doc: DrawingDocument, path: Path, include_geometry: bool = True) -> int:
    with path.open("w", encoding="utf-8", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=COLUMNS)
        writer.writeheader()
        n = 0
        for el in doc.elements:
            writer.writerow(element_row(el, include_geometry))
            n += 1
    return n
