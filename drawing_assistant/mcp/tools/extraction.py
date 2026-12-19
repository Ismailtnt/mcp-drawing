"""Extraction tools for PDF text/geometry and DXF entities/layers/blocks/dimensions."""

from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from ...drawing_core.geometry.unified_model import BBox, DimensionGeometry, SourceFormat
from ...security.authorization import SCOPE_READ, Principal
from ...security.limits import clamp_limit
from ...services.drawing_service import DrawingService, ElementFilter, summarize_element
from ..context import AppContext
from ..schemas import (
    BBoxIn,
    BlockListResult,
    DimensionListResult,
    ElementListResult,
    FileId,
    KindName,
    LayerListResult,
    LayerName,
    Limit,
    Offset,
    PageNumber,
)
from .inspection import READ_ONLY

IncludeGeometry = Annotated[
    bool, Field(description="Return full coordinates/attributes for each element (larger payload)")
]


def _bbox(b: BBoxIn | None) -> BBox | None:
    if b is None:
        return None
    if b.min_x > b.max_x or b.min_y > b.max_y:
        from ...services.drawing_service import ServiceError

        raise ServiceError("bbox min values must not exceed max values")
    return BBox(min_x=b.min_x, min_y=b.min_y, max_x=b.max_x, max_y=b.max_y)


def register(server: MCPServer, app: AppContext) -> None:
    s = app.settings

    async def _list(
        p: Principal,
        file_id: str,
        fmt: SourceFormat,
        flt: ElementFilter,
        offset: int,
        limit: int | None,
        include_geometry: bool,
    ) -> ElementListResult:
        rf = app.drawings.resolve(p, file_id, fmt)
        doc = await app.run(app.drawings.document, rf)
        n = clamp_limit(limit, s.default_result_limit, s.max_result_limit)
        if fmt == SourceFormat.PDF and flt.pages:
            bad = [pg for pg in flt.pages if pg > len(doc.pages) and not doc.diagnostics.truncated]
            if bad:
                from ...services.drawing_service import ServiceError

                raise ServiceError(f"Page(s) {bad} out of range 1..{len(doc.pages)}")
        matches = DrawingService.filter_elements(doc, flt)
        page = app.drawings.page_elements(matches, offset, n, include_geometry)
        return ElementListResult(
            file_id=rf.file_id,
            coordinate_space=doc.coordinate_space.value,
            units=doc.units.value,
            unsupported_entities=doc.diagnostics.unsupported,
            source_truncated=doc.diagnostics.truncated,
            warnings=doc.diagnostics.warnings[:10],
            **page.model_dump(),
        )

    @server.tool(
        name="extract_pdf_text",
        title="Extract PDF text",
        description=(
            "Extract text spans from a PDF with bounding boxes (PDF points, origin top-left, y down, unrotated "
            "page space), font name and size. Supports page selection, substring search and pagination. "
            "Results state total_matching / has_more; nothing is silently omitted."
        ),
        annotations=READ_ONLY,
    )
    async def extract_pdf_text(
        file_id: FileId,
        pages: Annotated[list[PageNumber] | None, Field(max_length=500)] = None,
        text_contains: Annotated[
            str | None, Field(max_length=200, description="Case-insensitive filter")
        ] = None,
        bbox: BBoxIn | None = None,
        offset: Offset = 0,
        limit: Limit = None,
        include_geometry: IncludeGeometry = False,
    ) -> ElementListResult:
        async def body(p: Principal) -> ElementListResult:
            flt = ElementFilter(kinds=["text"], pages=pages, text_contains=text_contains, bbox=_bbox(bbox))
            return await _list(p, file_id, SourceFormat.PDF, flt, offset, limit, include_geometry)

        return await app.guard("extract_pdf_text", SCOPE_READ, body)

    @server.tool(
        name="extract_pdf_geometry",
        title="Extract PDF vector geometry",
        description=(
            "Extract vector drawing operations from a PDF: lines ('l'), rectangles ('re'), quads ('qu') and cubic "
            "Bézier curves ('c') with stroke/fill colour and line width. Coordinates are PDF points in unrotated "
            "page space. A path is only a path: no semantic meaning (walls, doors) is implied."
        ),
        annotations=READ_ONLY,
    )
    async def extract_pdf_geometry(
        file_id: FileId,
        pages: Annotated[list[PageNumber] | None, Field(max_length=500)] = None,
        kinds: Annotated[list[KindName] | None, Field(description="e.g. ['line','polygon','bezier']")] = None,
        bbox: BBoxIn | None = None,
        offset: Offset = 0,
        limit: Limit = None,
        include_geometry: IncludeGeometry = False,
    ) -> ElementListResult:
        async def body(p: Principal) -> ElementListResult:
            ks = [k for k in (kinds or ["line", "polygon", "bezier"]) if k != "text"]
            flt = ElementFilter(kinds=ks, pages=pages, bbox=_bbox(bbox))
            return await _list(p, file_id, SourceFormat.PDF, flt, offset, limit, include_geometry)

        return await app.guard("extract_pdf_geometry", SCOPE_READ, body)

    @server.tool(
        name="extract_dxf_entities",
        title="Extract DXF entities",
        description=(
            "Extract model-space DXF entities as unified elements in WCS coordinates: LINE, CIRCLE, ARC, "
            "LWPOLYLINE, POLYLINE, TEXT, MTEXT, ELLIPSE/SPLINE (flattened, marked approximated), HATCH boundaries, "
            "DIMENSION, POINT, SOLID/3DFACE. Block references are expanded with their transforms "
            "(block_path shows nesting). Filter by entity type, layer, kind or bbox; paginated."
        ),
        annotations=READ_ONLY,
    )
    async def extract_dxf_entities(
        file_id: FileId,
        entity_types: Annotated[
            list[Annotated[str, Field(max_length=32)]] | None, Field(max_length=50)
        ] = None,
        layers: Annotated[list[LayerName] | None, Field(max_length=200)] = None,
        kinds: list[KindName] | None = None,
        bbox: BBoxIn | None = None,
        include_block_contents: Annotated[
            bool, Field(description="Include geometry expanded from block references")
        ] = True,
        text_contains: Annotated[str | None, Field(max_length=200)] = None,
        offset: Offset = 0,
        limit: Limit = None,
        include_geometry: IncludeGeometry = False,
    ) -> ElementListResult:
        async def body(p: Principal) -> ElementListResult:
            flt = ElementFilter(
                kinds=list(kinds) if kinds else None,
                entity_types=entity_types,
                layers=layers,
                bbox=_bbox(bbox),
                include_block_contents=include_block_contents,
                text_contains=text_contains,
            )
            return await _list(p, file_id, SourceFormat.DXF, flt, offset, limit, include_geometry)

        return await app.guard("extract_dxf_entities", SCOPE_READ, body)

    @server.tool(
        name="extract_dxf_layers",
        title="Extract DXF layers",
        description=(
            "List DXF layers with colour, linetype, visibility (on/off), frozen, locked and plot flags, and the "
            "number of model-space entities per layer broken down by entity type."
        ),
        annotations=READ_ONLY,
    )
    async def extract_dxf_layers(file_id: FileId) -> LayerListResult:
        async def body(p: Principal) -> LayerListResult:
            rf = app.drawings.resolve(p, file_id, SourceFormat.DXF)
            doc = await app.run(app.drawings.inspect, rf)
            return LayerListResult(
                file_id=rf.file_id,
                layer_count=len(doc.layers),
                layers=[lyr.model_dump() for lyr in doc.layers],
            )

        return await app.guard("extract_dxf_layers", SCOPE_READ, body)

    @server.tool(
        name="extract_dxf_blocks",
        title="Extract DXF blocks",
        description=(
            "List DXF block definitions (entity counts, nested blocks, attribute tags, reference counts) and "
            "model-space block references (INSERT) with insertion point, rotation, scale and attribute values. "
            "References are paginated. Blocks are not assumed to be any particular symbol."
        ),
        annotations=READ_ONLY,
    )
    async def extract_dxf_blocks(
        file_id: FileId,
        block_name: Annotated[str | None, Field(max_length=255, description="Only this block")] = None,
        include_anonymous: Annotated[bool, Field(description="Include anonymous (*...) blocks")] = False,
        offset: Offset = 0,
        limit: Limit = None,
    ) -> BlockListResult:
        async def body(p: Principal) -> BlockListResult:
            rf = app.drawings.resolve(p, file_id, SourceFormat.DXF)
            defs, refs = await app.run(app.drawings.dxf_blocks, rf)
            defs = [d for d in defs if (include_anonymous or not d.is_anonymous)]
            if block_name:
                defs = [d for d in defs if d.name == block_name]
                refs = [r for r in refs if r.block_name == block_name]
            n = clamp_limit(limit, s.default_result_limit, s.max_result_limit)
            chunk = refs[offset : offset + n]
            nxt = offset + len(chunk)
            return BlockListResult(
                file_id=rf.file_id,
                definitions=[d.model_dump() for d in defs],
                references=[r.model_dump() for r in chunk],
                total_references=len(refs),
                total_matching=len(refs),
                returned=len(chunk),
                offset=offset,
                has_more=nxt < len(refs),
                next_offset=nxt if nxt < len(refs) else None,
            )

        return await app.guard("extract_dxf_blocks", SCOPE_READ, body)

    @server.tool(
        name="extract_dxf_dimensions",
        title="Extract DXF dimensions",
        description=(
            "List DXF DIMENSION entities, separating the geometric measurement (from definition points, in "
            "drawing units) from the displayed text. Flags text overrides and numeric overrides that disagree "
            "with the measured value."
        ),
        annotations=READ_ONLY,
    )
    async def extract_dxf_dimensions(
        file_id: FileId,
        layers: Annotated[list[LayerName] | None, Field(max_length=200)] = None,
        only_overrides: bool = False,
        offset: Offset = 0,
        limit: Limit = None,
    ) -> DimensionListResult:
        async def body(p: Principal) -> DimensionListResult:
            rf = app.drawings.resolve(p, file_id, SourceFormat.DXF)
            doc = await app.run(app.drawings.document, rf)
            dims = DrawingService.filter_elements(doc, ElementFilter(kinds=["dimension"], layers=layers))
            if only_overrides:
                dims = [
                    d for d in dims if isinstance(d.geometry, DimensionGeometry) and d.geometry.text_override
                ]
            n = clamp_limit(limit, s.default_result_limit, s.max_result_limit)
            chunk = dims[offset : offset + n]
            out = []
            for d in chunk:
                g = d.geometry
                assert isinstance(g, DimensionGeometry)
                item = summarize_element(d)
                item.update(
                    {
                        "dimension_type": g.dimension_type,
                        "measurement": g.measurement,
                        "measurement_kind": g.measurement_kind,
                        "display_text": g.display_text,
                        "text_override": g.text_override,
                        "override_value": g.override_value,
                        "override_mismatch": g.override_mismatch,
                        "defpoints": [list(pt) for pt in g.defpoints],
                    }
                )
                out.append(item)
            geoms = [d.geometry for d in dims if isinstance(d.geometry, DimensionGeometry)]
            nxt = offset + len(chunk)
            return DimensionListResult(
                file_id=rf.file_id,
                units=doc.units.value,
                dimensions=out,
                overrides=sum(1 for g in geoms if g.text_override),
                mismatches=sum(1 for g in geoms if g.override_mismatch),
                total_matching=len(dims),
                returned=len(chunk),
                offset=offset,
                has_more=nxt < len(dims),
                next_offset=nxt if nxt < len(dims) else None,
            )

        return await app.guard("extract_dxf_dimensions", SCOPE_READ, body)
