"""Analysis tools: summary, distances, calibration, measurement and spatial analysis."""

from __future__ import annotations

from itertools import combinations
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from ...drawing_core.geometry.measurements import distance as point_distance
from ...drawing_core.geometry.spatial_analysis import SpatialIndex, point_in_polygon
from ...drawing_core.geometry.unified_model import SourceFormat, Unit
from ...security.authorization import SCOPE_READ, Principal
from ...security.limits import clamp_limit
from ...security.path_manager import ResolvedFile
from ...services.drawing_service import DrawingService, ElementFilter, ServiceError, summarize_element
from ..context import AppContext
from ..schemas import (
    CalibrationReferenceIn,
    CalibrationResult,
    DistanceResult,
    ElementId,
    FileId,
    IntersectionResult,
    KindName,
    LayerName,
    Limit,
    MeasureElementResult,
    MeasurementOut,
    NearbyResult,
    PageNumber,
    PointIn,
    RelationshipsResult,
    SummaryResult,
    UnitName,
    unit_of,
)
from .inspection import READ_ONLY

MAX_SPATIAL_ELEMENTS = 200_000
CalibrationId = Annotated[
    str | None,
    Field(
        default=None,
        pattern=r"^cal_[0-9a-f]{12}$",
        description="From calibrate_drawing_scale; "
        "if omitted the latest consistent calibration for this file/page is used, if any",
    ),
]


def _page_for(doc_format: SourceFormat, page: int | None) -> int | None:
    if doc_format == SourceFormat.PDF:
        if page is None:
            raise ServiceError("'page' is required for PDF files")
        return page
    return None


def register(server: MCPServer, app: AppContext) -> None:
    s = app.settings

    @server.tool(
        name="get_drawing_summary",
        title="Summarise drawing",
        description=(
            "Structured summary of a PDF or DXF drawing computed by the engine: element counts by kind/type, "
            "layers or pages, units (declared vs calibrated), extents, text samples, dimension statistics, "
            "unsupported entities and warnings. Use this as the factual basis for describing a drawing."
        ),
        annotations=READ_ONLY,
    )
    async def get_drawing_summary(
        file_id: FileId,
        text_samples: Annotated[int, Field(ge=0, le=200)] = 20,
    ) -> SummaryResult:
        async def body(p: Principal) -> SummaryResult:
            rf = app.drawings.resolve(p, file_id)
            summary = await app.run(app.drawings.summary, rf, p, text_samples)
            return SummaryResult(summary=summary)

        return await app.guard("get_drawing_summary", SCOPE_READ, body)

    @server.tool(
        name="calibrate_drawing_scale",
        title="Calibrate drawing scale",
        description=(
            "Establish how drawing coordinates map to real-world lengths. Methods: "
            "'known_distance' (one or more references: two points or a drawing distance, plus the true real "
            "distance; several references are cross-checked and an inconsistent set is rejected for "
            "measurement), 'scale_ratio' (printed scale 1:N, for PDFs or paper units), or 'declared_units' "
            "(explicitly accept the DXF header units). PDF calibrations are per page. Returns a calibration_id."
        ),
        annotations=READ_ONLY,
    )
    async def calibrate_drawing_scale(
        file_id: FileId,
        method: Literal["known_distance", "scale_ratio", "declared_units"],
        page: PageNumber | None = None,
        references: Annotated[list[CalibrationReferenceIn] | None, Field(max_length=20)] = None,
        scale_ratio: Annotated[
            float | None, Field(gt=0, le=1_000_000, description="N for a 1:N scale")
        ] = None,
        target_unit: UnitName = "m",
        tolerance: Annotated[float, Field(gt=0, le=0.5, description="Max relative disagreement")] = 0.01,
    ) -> CalibrationResult:
        async def body(p: Principal) -> CalibrationResult:
            rf = app.drawings.resolve(p, file_id)
            refs = None
            if references:
                refs = []
                for r in references:
                    if r.point_a is not None and r.point_b is not None:
                        d = point_distance(r.point_a, r.point_b)
                    elif r.drawing_distance is not None:
                        d = r.drawing_distance
                    else:
                        raise ServiceError("Each reference needs point_a and point_b, or drawing_distance")
                    if d <= 0:
                        raise ServiceError("Reference points must be distinct")
                    refs.append((d, r.real_distance, Unit(r.real_unit), r.label))
            cal = await app.run(
                lambda: app.drawings.calibrate(
                    p, rf, method, Unit(target_unit), page, refs, scale_ratio, tolerance
                )
            )
            return CalibrationResult(
                calibration_id=cal.id,
                file_id=cal.file_id,
                page=cal.page,
                method=cal.method,
                scale=cal.scale,
                drawing_unit=cal.drawing_unit.value,
                target_unit=cal.target_unit.value,
                consistent=cal.consistent,
                usable_for_measurements=cal.consistent,
                max_relative_deviation=cal.max_relative_deviation,
                references=[r.model_dump(mode="json") for r in cal.references],
                notes=cal.notes,
            )

        return await app.guard("calibrate_drawing_scale", SCOPE_READ, body)

    @server.tool(
        name="calculate_distance",
        title="Calculate distance",
        description=(
            "Distance between two points (drawing coordinates) or the minimum distance between two elements. "
            "Returns the drawing-unit value and, only if a consistent calibration exists, the real-world value. "
            "status is 'exact', 'approximate' or 'uncalibrated'. Never guess real-world values when uncalibrated."
        ),
        annotations=READ_ONLY,
    )
    async def calculate_distance(
        file_id: FileId,
        point_a: PointIn | None = None,
        point_b: PointIn | None = None,
        element_a: ElementId | None = None,
        element_b: ElementId | None = None,
        page: PageNumber | None = None,
        calibration_id: CalibrationId = None,
        unit: UnitName | None = None,
    ) -> DistanceResult:
        async def body(p: Principal) -> DistanceResult:
            rf = app.drawings.resolve(p, file_id)
            doc = await app.run(app.drawings.document, rf)
            pg = _page_for(doc.source_format, page)
            cal = app.drawings.resolve_calibration(p, rf.file_id, calibration_id, pg)
            if point_a is not None and point_b is not None:
                m = app.drawings.measure_points(doc, point_a, point_b, cal, unit_of(unit))
                mode: Literal["points", "elements"] = "points"
            elif element_a and element_b:
                m = await app.run(
                    app.drawings.measure_between_elements,
                    rf,
                    doc,
                    element_a,
                    element_b,
                    pg,
                    cal,
                    unit_of(unit),
                )
                mode = "elements"
            else:
                raise ServiceError("Provide point_a and point_b, or element_a and element_b")
            return DistanceResult(
                file_id=rf.file_id, page=pg, mode=mode, measurement=MeasurementOut(**m.model_dump())
            )

        return await app.guard("calculate_distance", SCOPE_READ, body)

    @server.tool(
        name="measure_element",
        title="Measure element",
        description=(
            "All measurements of one element (length, perimeter, area, radius, circumference, bbox width/height) "
            "in drawing units and, when calibrated, real-world units. Arc/bulge lengths are exact; flattened "
            "curves are marked approximate."
        ),
        annotations=READ_ONLY,
    )
    async def measure_element(
        file_id: FileId,
        element_id: ElementId,
        calibration_id: CalibrationId = None,
        unit: UnitName | None = None,
    ) -> MeasureElementResult:
        async def body(p: Principal) -> MeasureElementResult:
            rf = app.drawings.resolve(p, file_id)
            doc = await app.run(app.drawings.document, rf)
            el = app.drawings.get_element(doc, element_id)
            cal = app.drawings.resolve_calibration(p, rf.file_id, calibration_id, el.page)
            ms = app.drawings.measure_element(doc, element_id, cal, unit_of(unit))
            return MeasureElementResult(
                file_id=rf.file_id,
                element=summarize_element(el),
                measurements=[MeasurementOut(**m.model_dump()) for m in ms],
            )

        return await app.guard("measure_element", SCOPE_READ, body)

    async def _index(
        p: Principal, rf: ResolvedFile, page: int | None, layers: list[str] | None, kinds: list[str] | None
    ) -> tuple[SpatialIndex, str]:
        doc = await app.run(app.drawings.document, rf)
        pg = _page_for(doc.source_format, page)
        if not layers and not kinds:
            idx = await app.run(app.drawings.spatial_index, rf, pg)
        else:
            flt = ElementFilter(
                layers=layers, kinds=list(kinds) if kinds else None, pages=[pg] if pg else None
            )
            els = [e for e in DrawingService.filter_elements(doc, flt) if e.layout in (None, "Model")]
            idx = await app.run(SpatialIndex, els)
        if len(idx) > MAX_SPATIAL_ELEMENTS:
            raise ServiceError(
                f"{len(idx):,} elements selected; narrow the selection with layers/kinds (limit {MAX_SPATIAL_ELEMENTS:,})"
            )
        return idx, doc.units.value

    @server.tool(
        name="find_intersections",
        title="Find intersections",
        description=(
            "Find geometric intersections/overlaps between elements (optionally only those involving the given "
            "element_ids, or within given layers/kinds). Reports the relation (crosses, overlaps, touches, "
            "contains...), intersection points and overlap length/area in drawing units. Results are capped; "
            "has_more indicates more exist. PDF requires a page."
        ),
        annotations=READ_ONLY,
    )
    async def find_intersections(
        file_id: FileId,
        page: PageNumber | None = None,
        element_ids: Annotated[list[ElementId] | None, Field(max_length=500)] = None,
        layers: Annotated[list[LayerName] | None, Field(max_length=200)] = None,
        kinds: list[KindName] | None = None,
        include_touching: bool = False,
        include_text: Annotated[bool, Field(description="Include text boxes in the analysis")] = False,
        limit: Limit = None,
    ) -> IntersectionResult:
        async def body(p: Principal) -> IntersectionResult:
            rf = app.drawings.resolve(p, file_id)
            ks = kinds
            if not include_text and not ks:
                ks = ["point", "line", "polyline", "polygon", "circle", "arc", "bezier", "curve"]
            idx, _ = await _index(p, rf, page, layers, ks)
            missing = [e for e in (element_ids or []) if idx.element(e) is None]
            if missing:
                raise ServiceError(
                    f"Element(s) not found or without geometry in this selection: {missing[:10]}"
                )
            n = clamp_limit(limit, s.default_result_limit, s.max_result_limit)

            def collect() -> tuple[list[dict[str, object]], bool]:
                out = []
                for inter in idx.intersections(element_ids, include_touching):
                    if len(out) >= n:
                        return out, True
                    out.append(inter.model_dump())
                return out, False

            found, more = await app.run(collect)
            return IntersectionResult(
                file_id=rf.file_id,
                page=page,
                elements_considered=len(idx),
                elements_without_geometry=idx.skipped,
                intersections=found,
                total_matching=len(found) + (1 if more else 0),
                returned=len(found),
                has_more=more,
                next_offset=None,
            )

        return await app.guard("find_intersections", SCOPE_READ, body)

    @server.tool(
        name="find_nearby_elements",
        title="Find nearby elements",
        description=(
            "Nearest elements to a point or to an element, optionally within max_distance (drawing units), "
            "sorted by distance. Uses a spatial index. PDF requires a page."
        ),
        annotations=READ_ONLY,
    )
    async def find_nearby_elements(
        file_id: FileId,
        point: PointIn | None = None,
        element_id: ElementId | None = None,
        page: PageNumber | None = None,
        max_distance: Annotated[float | None, Field(gt=0, allow_inf_nan=False)] = None,
        layers: Annotated[list[LayerName] | None, Field(max_length=200)] = None,
        kinds: list[KindName] | None = None,
        limit: Annotated[int, Field(ge=1, le=500)] = 10,
    ) -> NearbyResult:
        async def body(p: Principal) -> NearbyResult:
            rf = app.drawings.resolve(p, file_id)
            idx, units = await _index(p, rf, page, layers, kinds)
            exclude: set[str] = set()
            if point is not None:
                origin = point
            elif element_id:
                g = idx.geometry_of(element_id)
                if g is None:
                    raise ServiceError(
                        f"Element '{element_id}' not found or has no geometry in this selection"
                    )
                c = g.centroid
                origin = (c.x, c.y)
                exclude = {element_id}
            else:
                raise ServiceError("Provide 'point' or 'element_id'")
            res = idx.nearest(origin, max_distance, limit, exclude)
            if element_id:  # distance to the element geometry, not its centroid
                ref = idx.geometry_of(element_id)
                assert ref is not None
                for r in res:
                    other = idx.geometry_of(r.element_id)
                    if other is not None:
                        r.distance = ref.distance(other)
                res.sort(key=lambda r: r.distance)
            results = []
            for r in res:
                el = idx.element(r.element_id)
                d = summarize_element(el) if el else {"id": r.element_id}
                d["distance"] = round(r.distance, 6)
                d["exact"] = r.exact
                results.append(d)
            return NearbyResult(
                file_id=rf.file_id, page=page, origin=[origin[0], origin[1]], results=results, units=units
            )

        return await app.guard("find_nearby_elements", SCOPE_READ, body)

    @server.tool(
        name="analyze_spatial_relationships",
        title="Analyze spatial relationships",
        description=(
            "Pairwise spatial relationships (equals, contains, within, overlaps, crosses, touches, intersects, "
            "disjoint) and minimum distances between 2–20 elements, plus optional point-in-polygon tests of "
            "points against areal elements. Purely geometric; no semantic interpretation."
        ),
        annotations=READ_ONLY,
    )
    async def analyze_spatial_relationships(
        file_id: FileId,
        element_ids: Annotated[list[ElementId], Field(min_length=1, max_length=20)],
        page: PageNumber | None = None,
        points: Annotated[list[PointIn] | None, Field(max_length=50)] = None,
    ) -> RelationshipsResult:
        async def body(p: Principal) -> RelationshipsResult:
            rf = app.drawings.resolve(p, file_id)
            idx, units = await _index(p, rf, page, None, None)
            missing = [e for e in element_ids if idx.element(e) is None]
            if missing:
                raise ServiceError(f"Element(s) not found or without geometry: {missing[:10]}")
            if len(element_ids) < 2 and not points:
                raise ServiceError("Provide at least two element_ids, or points to test")
            pairs = [
                idx.relationship(a, b).model_dump() for a, b in combinations(dict.fromkeys(element_ids), 2)
            ]
            tests = []
            for pt in points or []:
                for eid in element_ids:
                    el = idx.element(eid)
                    assert el is not None
                    inside = point_in_polygon(pt, el)
                    tests.append(
                        {
                            "point": list(pt),
                            "element_id": eid,
                            "inside": inside,
                            "note": None if inside is not None else "element has no area",
                        }
                    )
            return RelationshipsResult(
                file_id=rf.file_id, page=page, pairs=pairs, point_tests=tests, units=units
            )

        return await app.guard("analyze_spatial_relationships", SCOPE_READ, body)
