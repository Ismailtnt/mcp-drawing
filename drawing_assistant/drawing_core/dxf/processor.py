"""DXF processing entry points: loading, inspection and extraction into the unified model."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import ezdxf
from ezdxf import recover

from ..geometry.unified_model import (
    BBox,
    CoordinateSpace,
    Diagnostics,
    DrawingDocument,
    SourceFormat,
    Unit,
)
from .entity_extractor import ElementLimitReached, ExtractionContext, convert_entity
from .layer_extractor import extract_layers

# $INSUNITS codes (AutoCAD). Anything not listed maps to UNKNOWN with the raw code kept.
INSUNITS: dict[int, Unit] = {
    0: Unit.UNITLESS,
    1: Unit.INCH,
    2: Unit.FT,
    3: Unit.MI,
    4: Unit.MM,
    5: Unit.CM,
    6: Unit.M,
    7: Unit.KM,
    10: Unit.YD,
    13: Unit.UM,
}


class DxfProcessingError(ValueError):
    """User-facing DXF error."""


def load_dxf(path: Path) -> tuple[Any, list[str]]:
    """Load with ezdxf's recover module (tolerant of minor structural errors)."""
    try:
        doc, auditor = recover.readfile(str(path))
    except ezdxf.DXFStructureError as exc:
        raise DxfProcessingError("The file is not a valid DXF (structure error)") from exc
    except OSError as exc:
        raise DxfProcessingError("The DXF file could not be read") from exc
    except Exception as exc:
        raise DxfProcessingError("The DXF file could not be parsed") from exc
    issues = []
    if auditor.has_errors:
        issues.append(f"DXF auditor reported {len(auditor.errors)} unrecoverable error(s)")
    if auditor.fixes:
        issues.append(f"DXF auditor applied {len(auditor.fixes)} automatic fix(es) while loading")
    return doc, issues


def declared_units(doc: Any) -> tuple[Unit, str]:
    code = doc.header.get("$INSUNITS", None)
    if code is None:
        return Unit.UNITLESS, "$INSUNITS not set"
    unit = INSUNITS.get(int(code), Unit.UNKNOWN)
    return unit, f"$INSUNITS={int(code)}"


def _header_extents(doc: Any) -> BBox | None:
    try:
        mn, mx = doc.header.get("$EXTMIN"), doc.header.get("$EXTMAX")
        if mn is None or mx is None:
            return None
        if mn[0] > mx[0] or mn[1] > mx[1] or abs(mn[0]) > 1e19 or abs(mx[0]) > 1e19:
            return None  # unset extents are written as +/-1e20
        return BBox(min_x=float(mn[0]), min_y=float(mn[1]), max_x=float(mx[0]), max_y=float(mx[1]))
    except (TypeError, IndexError):
        return None


def _metadata(doc: Any, path: Path) -> dict[str, Any]:
    hdr = doc.header
    unit, raw = declared_units(doc)
    meta: dict[str, Any] = {
        "dxf_version": doc.dxfversion,
        "acad_release": doc.acad_release,
        "encoding": doc.encoding,
        "insunits": raw,
        "declared_units": unit.value,
        "measurement_system": {0: "imperial", 1: "metric"}.get(hdr.get("$MEASUREMENT", -1), "unspecified"),
        "layouts": list(doc.layout_names()),
        "layer_count": len(doc.layers),
        "block_definition_count": sum(
            1 for b in doc.blocks if not b.name.upper().startswith(("*MODEL", "*PAPER"))
        ),
        "ucs_origin": list(hdr.get("$UCSORG", (0, 0, 0))),
        "file_size_bytes": path.stat().st_size,
    }
    for key in ("$LUNITS", "$LUPREC", "$DIMSCALE", "$LTSCALE"):
        if key in hdr:
            meta[key.lstrip("$").lower()] = hdr.get(key)
    return meta


def inspect_dxf(path: Path, file_id: str) -> DrawingDocument:
    doc, issues = load_dxf(path)
    unit, raw = declared_units(doc)
    msp = doc.modelspace()
    counts = Counter(e.dxftype() for e in msp)
    meta = _metadata(doc, path)
    meta["modelspace_entity_counts"] = dict(counts)
    meta["modelspace_entity_total"] = sum(counts.values())
    diags = Diagnostics(warnings=issues)
    _unit_warnings(unit, diags)
    return DrawingDocument(
        file_id=file_id,
        source_format=SourceFormat.DXF,
        metadata=meta,
        units=unit,
        units_declared=raw,
        coordinate_space=CoordinateSpace.DXF_WCS,
        layers=extract_layers(doc),
        extents=_header_extents(doc),
        diagnostics=diags,
    )


def _unit_warnings(unit: Unit, diags: Diagnostics) -> None:
    if unit in (Unit.UNITLESS, Unit.UNKNOWN):
        diags.warnings.append(
            "Drawing units are not declared or not recognised; real-world measurements require calibration."
        )
    else:
        diags.warnings.append(
            f"Header declares '{unit.value}'. Header units are not always correct; verify before relying on them."
        )


def extract_dxf(
    path: Path,
    file_id: str,
    include_paperspace: bool = False,
    expand_blocks: bool = True,
    max_elements: int | None = None,
    max_block_depth: int = 16,
) -> DrawingDocument:
    doc, issues = load_dxf(path)
    unit, raw = declared_units(doc)
    diags = Diagnostics(warnings=issues)
    _unit_warnings(unit, diags)
    hdr_ext = _header_extents(doc)
    size = max(hdr_ext.width, hdr_ext.height) if hdr_ext else 0.0
    flatten = max(size * 1e-5, 1e-6) if size > 0 else 0.01
    ctx = ExtractionContext(
        file_id=file_id,
        units=unit,
        diagnostics=diags,
        flatten_distance=flatten,
        max_depth=max_block_depth,
        max_elements=max_elements,
        expand_blocks=expand_blocks,
    )
    layouts = [doc.modelspace()]
    if include_paperspace:
        layouts += [doc.paperspace(n) for n in doc.layout_names() if n != "Model"]
    try:
        for layout in layouts:
            ctx.layout = layout.name
            for e in layout:
                convert_entity(e, ctx, f"h{e.dxf.handle}")
    except ElementLimitReached:
        diags.truncated = True
        diags.truncation_note = f"Extraction stopped after {max_elements} elements"
        diags.warnings.append(diags.truncation_note)
    model_boxes = [el.bbox for el in ctx.elements if el.bbox is not None and el.layout == "Model"]
    return DrawingDocument(
        file_id=file_id,
        source_format=SourceFormat.DXF,
        metadata=_metadata(doc, path),
        units=unit,
        units_declared=raw,
        coordinate_space=CoordinateSpace.DXF_WCS,
        layers=extract_layers(doc, include_paperspace),
        elements=ctx.elements,
        extents=BBox.union(model_boxes) or hdr_ext,
        diagnostics=diags,
    )
