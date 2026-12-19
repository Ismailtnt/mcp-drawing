"""Deterministic measurements on unified drawing elements.

Raw measurements are always in drawing units.  ``apply_calibration`` turns a raw
value into a reported ``Measurement`` that states unit, calibration basis and
whether the value is exact, approximate or uncalibrated.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, Field

from .adapters import arc_sweep_deg, bulge_segment_length, cubic_bezier_points, to_shapely
from .calibration import Calibration
from .unified_model import (
    ArcGeometry,
    BBox,
    BezierGeometry,
    CircleGeometry,
    CurveGeometry,
    DimensionGeometry,
    DrawingElement,
    LineGeometry,
    Point2D,
    PointGeometry,
    PolygonGeometry,
    PolylineGeometry,
    TextGeometry,
    Unit,
)

Quantity = Literal[
    "distance", "length", "area", "perimeter", "circumference", "radius", "diameter", "width", "height"
]
Status = Literal["exact", "approximate", "uncalibrated"]


class RawMeasurement(BaseModel):
    quantity: Quantity
    value: float  # drawing units (or drawing units squared for area)
    exact: bool
    note: str | None = None


class Measurement(BaseModel):
    quantity: Quantity
    value: float
    unit: str  # e.g. "m", "m^2", "pt", "unitless"
    drawing_value: float
    drawing_unit: str
    status: Status
    calibration: dict[str, object] | None = None
    source_elements: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- primitives
def distance(p1: Point2D, p2: Point2D) -> float:
    return math.dist(p1, p2)


def polyline_length(points: list[Point2D], closed: bool = False) -> float:
    if len(points) < 2:
        return 0.0
    total = sum(math.dist(points[i], points[i + 1]) for i in range(len(points) - 1))
    if closed:
        total += math.dist(points[-1], points[0])
    return total


def polygon_area(points: list[Point2D]) -> float:
    """Shoelace formula; absolute area."""
    n = len(points)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def bbox_dimensions(b: BBox) -> tuple[float, float]:
    return b.width, b.height


# --------------------------------------------------------------------------- per element
def raw_measurements(el: DrawingElement) -> list[RawMeasurement]:
    """All meaningful measurements of an element, in drawing units."""
    g = el.geometry
    out: list[RawMeasurement] = []
    approx_note = el.processing.approximation_note if el.processing.approximated else None
    base_exact = not el.processing.approximated
    match g:
        case LineGeometry():
            out.append(RawMeasurement(quantity="length", value=distance(g.start, g.end), exact=base_exact))
        case PolylineGeometry():
            if g.bulges and any(abs(b) > 1e-12 for b in g.bulges):
                n = len(g.vertices)
                segs = n if g.closed else n - 1
                length = sum(
                    bulge_segment_length(g.vertices[i], g.vertices[(i + 1) % n], g.bulges[i])
                    for i in range(segs)
                )
                out.append(
                    RawMeasurement(
                        quantity="length" if not g.closed else "perimeter", value=length, exact=base_exact
                    )
                )
                if g.closed:
                    shp = to_shapely(el)
                    if shp is not None:
                        out.append(
                            RawMeasurement(
                                quantity="area",
                                value=shp.area,
                                exact=False,
                                note="Arc segments flattened for area",
                            )
                        )
            else:
                length = polyline_length(g.vertices, g.closed)
                out.append(
                    RawMeasurement(
                        quantity="perimeter" if g.closed else "length", value=length, exact=base_exact
                    )
                )
                if g.closed:
                    out.append(
                        RawMeasurement(quantity="area", value=polygon_area(g.vertices), exact=base_exact)
                    )
        case PolygonGeometry():
            out.append(
                RawMeasurement(
                    quantity="perimeter", value=polyline_length(g.exterior, True), exact=base_exact
                )
            )
            out.append(RawMeasurement(quantity="area", value=polygon_area(g.exterior), exact=base_exact))
        case CircleGeometry():
            out.append(RawMeasurement(quantity="radius", value=g.radius, exact=base_exact))
            out.append(RawMeasurement(quantity="diameter", value=2 * g.radius, exact=base_exact))
            out.append(
                RawMeasurement(quantity="circumference", value=2 * math.pi * g.radius, exact=base_exact)
            )
            out.append(RawMeasurement(quantity="area", value=math.pi * g.radius**2, exact=base_exact))
        case ArcGeometry():
            sweep = arc_sweep_deg(g.start_angle, g.end_angle)
            out.append(RawMeasurement(quantity="radius", value=g.radius, exact=base_exact))
            out.append(
                RawMeasurement(quantity="length", value=math.radians(sweep) * g.radius, exact=base_exact)
            )
        case BezierGeometry():
            fine = cubic_bezier_points(g.control_points, 256)
            out.append(
                RawMeasurement(
                    quantity="length",
                    value=polyline_length(fine),
                    exact=False,
                    note="Bézier length by subdivision",
                )
            )
        case CurveGeometry():
            out.append(
                RawMeasurement(
                    quantity="perimeter" if g.closed else "length",
                    value=polyline_length(g.approximation, g.closed),
                    exact=False,
                    note=f"{g.curve_type} length from flattened approximation",
                )
            )
            if g.closed:
                out.append(RawMeasurement(quantity="area", value=polygon_area(g.approximation), exact=False))
        case DimensionGeometry():
            if g.measurement is not None and g.measurement_kind == "length":
                out.append(
                    RawMeasurement(
                        quantity="distance",
                        value=g.measurement,
                        exact=base_exact,
                        note="Geometric measurement stored in the dimension entity (not its display text)",
                    )
                )
        case TextGeometry() | PointGeometry():
            pass
    if el.bbox is not None and not isinstance(g, PointGeometry):
        out.append(
            RawMeasurement(
                quantity="width", value=el.bbox.width, exact=False, note="Axis-aligned bounding box"
            )
        )
        out.append(
            RawMeasurement(
                quantity="height", value=el.bbox.height, exact=False, note="Axis-aligned bounding box"
            )
        )
    if approx_note:
        for m in out:
            m.note = f"{m.note}; {approx_note}" if m.note else approx_note
    return out


def apply_calibration(
    raw: RawMeasurement,
    drawing_unit: Unit,
    calibration: Calibration | None,
    source_elements: list[str],
    target_unit: Unit | None = None,
) -> Measurement:
    """Convert a raw measurement into a reported measurement.

    Without a valid (consistent) calibration the value is returned in drawing
    units with status ``uncalibrated``.
    """
    is_area = raw.quantity == "area"
    du = drawing_unit.value + ("^2" if is_area else "")
    notes = [raw.note] if raw.note else []
    if calibration is None or not calibration.consistent:
        if calibration is not None and not calibration.consistent:
            notes.append("Calibration is inconsistent and was not applied.")
        else:
            notes.append("No calibration: value is in drawing units, not real-world units.")
        return Measurement(
            quantity=raw.quantity,
            value=raw.value,
            unit=du,
            drawing_value=raw.value,
            drawing_unit=du,
            status="uncalibrated",
            source_elements=source_elements,
            notes=notes,
        )
    if is_area:
        value, unit = calibration.to_real_area(raw.value, target_unit)
        unit_s = unit.value + "^2"
    else:
        value, unit = calibration.to_real(raw.value, target_unit)
        unit_s = unit.value
    exact = raw.exact and calibration.exact
    if not calibration.exact:
        notes.append("Scale derived from reference measurement(s); accuracy depends on them.")
    return Measurement(
        quantity=raw.quantity,
        value=value,
        unit=unit_s,
        drawing_value=raw.value,
        drawing_unit=du,
        status="exact" if exact else "approximate",
        calibration=calibration.summary(),
        source_elements=source_elements,
        notes=notes,
    )
