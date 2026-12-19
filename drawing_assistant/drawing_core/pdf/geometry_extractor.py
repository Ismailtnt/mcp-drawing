"""Vector path extraction from PDF pages (PyMuPDF ``page.get_drawings``).

Each drawing operator inside a path becomes one element:

* ``l``  -> line
* ``re`` -> polygon (rectangle)
* ``qu`` -> polygon (quadrilateral)
* ``c``  -> cubic Bézier (with flattened approximation)

Unknown operators are counted in diagnostics, never silently dropped.  A path is
just a path: nothing here claims that a rectangle is a wall or a room.
"""

from __future__ import annotations

from typing import Any

import pymupdf

from ..geometry.adapters import compute_bbox, cubic_bezier_points
from ..geometry.unified_model import (
    BezierGeometry,
    CoordinateSpace,
    Diagnostics,
    DrawingElement,
    LineGeometry,
    PolygonGeometry,
    SourceFormat,
    Style,
    Unit,
)


def _pt(p: Any) -> tuple[float, float]:
    return (float(p.x), float(p.y))


def _color(c: Any) -> tuple[float, float, float] | None:
    if c is None:
        return None
    vals = tuple(float(v) for v in c)
    if len(vals) == 1:
        return (vals[0], vals[0], vals[0])
    if len(vals) == 4:  # CMYK -> RGB approximation
        c_, m, y, k = vals
        return ((1 - c_) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k))
    return vals[:3]  # type: ignore[return-value]


def extract_vector_paths(
    page: pymupdf.Page,
    file_id: str,
    page_number: int,
    diagnostics: Diagnostics,
    max_elements: int | None = None,
) -> tuple[list[DrawingElement], int]:
    """Return (elements, path_count).  Stops at ``max_elements`` and flags truncation."""
    elements: list[DrawingElement] = []
    paths = page.get_drawings()
    for path_no, path in enumerate(paths):
        style = Style(
            stroke_color=_color(path.get("color")),
            fill_color=_color(path.get("fill")),
            line_width=path.get("width"),
        )
        common_attrs = {
            "path_index": path_no,
            "path_type": path.get("type"),  # 'f' fill, 's' stroke, 'fs' both
            "close_path": path.get("closePath"),
            "even_odd": path.get("even_odd"),
            "dashes": path.get("dashes"),
            "seqno": path.get("seqno"),
            "stroke_opacity": path.get("stroke_opacity"),
            "fill_opacity": path.get("fill_opacity"),
            "optional_content_layer": path.get("layer") or None,
        }
        for item_no, item in enumerate(path.get("items", [])):
            if max_elements is not None and len(elements) >= max_elements:
                diagnostics.truncated = True
                diagnostics.truncation_note = (
                    f"Page {page_number}: vector extraction stopped at {max_elements} elements"
                )
                return elements, len(paths)
            op = item[0]
            geom: Any
            if op == "l":
                geom = LineGeometry(start=_pt(item[1]), end=_pt(item[2]))
            elif op == "re":
                r = item[1]
                geom = PolygonGeometry(exterior=[(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)])
            elif op == "qu":
                q = item[1]
                geom = PolygonGeometry(exterior=[_pt(q.ul), _pt(q.ur), _pt(q.lr), _pt(q.ll)])
            elif op == "c":
                cps = [_pt(item[1]), _pt(item[2]), _pt(item[3]), _pt(item[4])]
                geom = BezierGeometry(control_points=cps, approximation=cubic_bezier_points(cps))
            else:
                diagnostics.add_unsupported(f"pdf_path_op:{op}")
                continue
            el = DrawingElement(
                id=f"p{page_number}-g{path_no}-{item_no}",
                source_format=SourceFormat.PDF,
                source_file=file_id,
                entity_type=op,
                geometry=geom,
                page=page_number,
                layer=path.get("layer") or None,
                coordinate_space=CoordinateSpace.PDF_PAGE,
                units=Unit.PT,
                style=style,
                attributes=common_attrs,
            )
            el.bbox = compute_bbox(el)
            if op == "c":
                el.processing.approximation_note = "Bézier flattened to 24 segments for spatial operations"
            elements.append(el)
    return elements, len(paths)
