"""Unified drawing data model shared by the PDF and DXF processors.

Design rules:

* Every element keeps its *source* coordinates in its own coordinate space
  (``CoordinateSpace``).  PDF page coordinates and DXF world coordinates are
  never mixed without an explicit transformation.
* Units are explicit.  ``Unit.UNKNOWN`` / ``Unit.UNITLESS`` are first-class
  values; real-world measurements require a calibration (see calibration.py).
* Format specific details live in ``attributes``; nothing is thrown away to
  make the shapes fit a common schema.
* Approximations (flattened curves, projected 3D entities) are flagged.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Point2D = tuple[float, float]


class SourceFormat(StrEnum):
    PDF = "pdf"
    DXF = "dxf"


class CoordinateSpace(StrEnum):
    PDF_PAGE = "pdf_page"  # PDF points, unrotated page space, origin top-left, y down (PyMuPDF convention)
    DXF_WCS = "dxf_wcs"  # DXF world coordinate system (x/y; z kept in attributes when non-zero)
    DXF_PAPER = "dxf_paper"  # DXF paper-space layout coordinates
    IMAGE_PIXELS = "image_pixels"
    REAL_WORLD = "real_world"


class Unit(StrEnum):
    PT = "pt"  # PDF point = 1/72 inch on the printed sheet
    MM = "mm"
    CM = "cm"
    M = "m"
    KM = "km"
    INCH = "in"
    FT = "ft"
    YD = "yd"
    MI = "mi"
    UM = "um"
    UNITLESS = "unitless"  # DXF $INSUNITS = 0 or absent
    UNKNOWN = "unknown"  # declared value not recognised / not trustworthy


# Metres per unit for physical units.
METRES_PER_UNIT: dict[Unit, float] = {
    Unit.PT: 0.0254 / 72.0,
    Unit.MM: 0.001,
    Unit.CM: 0.01,
    Unit.M: 1.0,
    Unit.KM: 1000.0,
    Unit.INCH: 0.0254,
    Unit.FT: 0.3048,
    Unit.YD: 0.9144,
    Unit.MI: 1609.344,
    Unit.UM: 1e-6,
}


def is_physical(unit: Unit) -> bool:
    return unit in METRES_PER_UNIT


def convert_length(value: float, from_unit: Unit, to_unit: Unit) -> float:
    if not (is_physical(from_unit) and is_physical(to_unit)):
        raise ValueError(f"Cannot convert between {from_unit} and {to_unit}")
    return value * METRES_PER_UNIT[from_unit] / METRES_PER_UNIT[to_unit]


class BBox(BaseModel):
    model_config = ConfigDict(frozen=True)
    min_x: float
    min_y: float
    max_x: float
    max_y: float

    @property
    def width(self) -> float:
        return self.max_x - self.min_x

    @property
    def height(self) -> float:
        return self.max_y - self.min_y

    def intersects(self, other: BBox) -> bool:
        return not (
            other.min_x > self.max_x
            or other.max_x < self.min_x
            or other.min_y > self.max_y
            or other.max_y < self.min_y
        )

    def contains_bbox(self, other: BBox) -> bool:
        return (
            self.min_x <= other.min_x
            and self.min_y <= other.min_y
            and self.max_x >= other.max_x
            and self.max_y >= other.max_y
        )

    @staticmethod
    def from_points(points: list[Point2D]) -> BBox:
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        return BBox(min_x=min(xs), min_y=min(ys), max_x=max(xs), max_y=max(ys))

    @staticmethod
    def union(boxes: list[BBox]) -> BBox | None:
        if not boxes:
            return None
        return BBox(
            min_x=min(b.min_x for b in boxes),
            min_y=min(b.min_y for b in boxes),
            max_x=max(b.max_x for b in boxes),
            max_y=max(b.max_y for b in boxes),
        )


# --------------------------------------------------------------------------- geometry
class PointGeometry(BaseModel):
    kind: Literal["point"] = "point"
    position: Point2D


class LineGeometry(BaseModel):
    kind: Literal["line"] = "line"
    start: Point2D
    end: Point2D


class PolylineGeometry(BaseModel):
    """Open or closed polyline.

    ``bulges`` (DXF) holds one bulge value per vertex when arc segments exist;
    ``vertices`` are then the segment end points and ``approximation`` holds a
    flattened version of the curved segments for spatial operations.
    """

    kind: Literal["polyline"] = "polyline"
    vertices: list[Point2D]
    closed: bool = False
    bulges: list[float] | None = None
    approximation: list[Point2D] | None = None


class PolygonGeometry(BaseModel):
    """Closed region given by an exterior ring (e.g. PDF rectangles / quads, filled paths)."""

    kind: Literal["polygon"] = "polygon"
    exterior: list[Point2D]


class CircleGeometry(BaseModel):
    kind: Literal["circle"] = "circle"
    center: Point2D
    radius: float


class ArcGeometry(BaseModel):
    """Circular arc; angles in degrees, counter-clockwise in the element's coordinate space."""

    kind: Literal["arc"] = "arc"
    center: Point2D
    radius: float
    start_angle: float
    end_angle: float
    start_point: Point2D
    end_point: Point2D


class BezierGeometry(BaseModel):
    """Cubic Bézier curve (PDF 'c' operator); ``approximation`` is a flattened polyline."""

    kind: Literal["bezier"] = "bezier"
    control_points: list[Point2D]  # p0, c1, c2, p3
    approximation: list[Point2D]


class CurveGeometry(BaseModel):
    """Generic curve (ellipse, spline) represented by a flattened approximation."""

    kind: Literal["curve"] = "curve"
    curve_type: str
    approximation: list[Point2D]
    closed: bool = False


class TextGeometry(BaseModel):
    kind: Literal["text"] = "text"
    text: str
    insert: Point2D
    height: float | None = None
    rotation: float = 0.0
    bbox: BBox | None = None


class DimensionGeometry(BaseModel):
    """DXF dimension. ``measurement`` is computed from geometry; ``display_text`` is what is shown."""

    kind: Literal["dimension"] = "dimension"
    dimension_type: str
    defpoints: list[Point2D]
    measurement: float | None
    measurement_kind: Literal["length", "angle_deg"] = "length"
    display_text: str | None
    text_override: bool
    override_value: float | None = None
    override_mismatch: bool | None = None
    text_position: Point2D | None = None


Geometry = Annotated[
    PointGeometry
    | LineGeometry
    | PolylineGeometry
    | PolygonGeometry
    | CircleGeometry
    | ArcGeometry
    | BezierGeometry
    | CurveGeometry
    | TextGeometry
    | DimensionGeometry,
    Field(discriminator="kind"),
]


class Style(BaseModel):
    stroke_color: tuple[float, float, float] | None = None  # RGB 0..1
    fill_color: tuple[float, float, float] | None = None
    line_width: float | None = None
    aci_color: int | None = None  # DXF AutoCAD Color Index
    linetype: str | None = None
    font: str | None = None
    font_size: float | None = None


class ProcessingInfo(BaseModel):
    approximated: bool = False
    approximation_note: str | None = None
    transformed: bool = False  # True when geometry is a transformed copy (e.g. a block reference)
    block_path: list[str] | None = None  # names of INSERTs from the top level down
    insert_handle: str | None = None  # handle of the top-level INSERT
    transform: list[list[float]] | None = None  # 3x3 affine (2D) applied to source geometry


class DrawingElement(BaseModel):
    id: str
    source_format: SourceFormat
    source_file: str  # file identifier ("root/relative/path"), never an absolute path
    entity_type: str  # original type: "LINE", "re", "c", "TEXT", "span", ...
    geometry: Geometry
    layer: str | None = None
    page: int | None = None  # 1-based PDF page / None for DXF
    layout: str | None = None  # DXF layout name
    handle: str | None = None
    coordinate_space: CoordinateSpace
    units: Unit
    bbox: BBox | None = None
    style: Style = Field(default_factory=Style)
    attributes: dict[str, Any] = Field(default_factory=dict)
    processing: ProcessingInfo = Field(default_factory=ProcessingInfo)

    @property
    def kind(self) -> str:
        return self.geometry.kind


class LayerInfo(BaseModel):
    name: str
    color: int | None = None
    linetype: str | None = None
    is_on: bool = True
    is_frozen: bool = False
    is_locked: bool = False
    plot: bool = True
    entity_count: int = 0
    entity_types: dict[str, int] = Field(default_factory=dict)


class PageInfo(BaseModel):
    number: int  # 1-based
    width: float
    height: float
    rotation: int = 0
    text_span_count: int = 0
    vector_path_count: int = 0
    image_count: int = 0
    image_coverage: float = 0.0  # fraction of page area covered by raster images
    likely_scanned: bool = False
    ocr_required: bool = False


class Diagnostics(BaseModel):
    warnings: list[str] = Field(default_factory=list)
    unsupported: dict[str, int] = Field(default_factory=dict)  # type -> count, never silently dropped
    truncated: bool = False
    truncation_note: str | None = None

    def add_unsupported(self, name: str, n: int = 1) -> None:
        self.unsupported[name] = self.unsupported.get(name, 0) + n


class DrawingDocument(BaseModel):
    file_id: str
    source_format: SourceFormat
    metadata: dict[str, Any] = Field(default_factory=dict)
    units: Unit
    units_declared: str | None = None  # raw declared units (e.g. "$INSUNITS=4")
    coordinate_space: CoordinateSpace
    pages: list[PageInfo] = Field(default_factory=list)
    layers: list[LayerInfo] = Field(default_factory=list)
    elements: list[DrawingElement] = Field(default_factory=list)
    extents: BBox | None = None
    diagnostics: Diagnostics = Field(default_factory=Diagnostics)

    def element_index(self) -> dict[str, DrawingElement]:
        return {e.id: e for e in self.elements}
