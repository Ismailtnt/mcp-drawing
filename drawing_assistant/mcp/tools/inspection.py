"""Document inspection tools: list_drawing_files, inspect_pdf, inspect_dxf."""

from __future__ import annotations

from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations
from pydantic import Field

from ...drawing_core.geometry.unified_model import SourceFormat
from ...security.authorization import SCOPE_READ, Principal
from ...security.limits import clamp_limit
from ..context import AppContext
from ..schemas import DxfInspectionResult, FileEntry, FileId, FileListResult, Limit, PdfInspectionResult

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
_PDF_META_KEYS = (
    "title",
    "author",
    "subject",
    "keywords",
    "creator",
    "producer",
    "creationDate",
    "modDate",
    "format",
    "page_count",
    "is_encrypted",
    "has_optional_content_layers",
)


def register(server: MCPServer, app: AppContext) -> None:
    @server.tool(
        name="list_drawing_files",
        title="List drawing files",
        description=(
            "List the PDF and DXF drawings this user is allowed to access, as file identifiers "
            "('<root>/<relative path>'). Call this first to discover valid file_id values. "
            "Only files inside approved directories are listed."
        ),
        annotations=READ_ONLY,
    )
    async def list_drawing_files(
        format: Annotated[Literal["pdf", "dxf"] | None, Field(description="Only list this format")] = None,
        limit: Limit = None,
    ) -> FileListResult:
        async def body(p: Principal) -> FileListResult:
            n = clamp_limit(limit, app.settings.default_result_limit * 5, app.settings.max_result_limit * 5)
            files, truncated = await app.run(app.drawings.list_files, p, format, n)
            roots = (
                sorted(app.paths.roots) if p.roots is None else sorted(set(app.paths.roots) & set(p.roots))
            )
            return FileListResult(files=[FileEntry(**f) for f in files], truncated=truncated, roots=roots)

        return await app.guard("list_drawing_files", SCOPE_READ, body)

    @server.tool(
        name="inspect_pdf",
        title="Inspect PDF drawing",
        description=(
            "Inspect a PDF drawing: metadata, page count, page sizes (PDF points, 1/72 inch), rotation, "
            "and per-page counts of text spans, vector paths and raster images. Flags pages that look "
            "scanned (image-only) and would need OCR. Does not return the content itself."
        ),
        annotations=READ_ONLY,
    )
    async def inspect_pdf(
        file_id: FileId,
        max_pages: Annotated[int, Field(ge=1, le=1000, description="Max per-page entries to return")] = 50,
    ) -> PdfInspectionResult:
        async def body(p: Principal) -> PdfInspectionResult:
            rf = app.drawings.resolve(p, file_id, SourceFormat.PDF)
            doc = await app.run(app.drawings.inspect, rf)
            meta = {k: doc.metadata[k] for k in _PDF_META_KEYS if k in doc.metadata}
            pages = [pg.model_dump() for pg in doc.pages[:max_pages]]
            return PdfInspectionResult(
                file_id=rf.file_id,
                page_count=len(doc.pages),
                metadata=meta,
                pages=pages,
                pages_returned=len(pages),
                ocr_required_pages=[pg.number for pg in doc.pages if pg.ocr_required],
                warnings=doc.diagnostics.warnings,
            )

        return await app.guard("inspect_pdf", SCOPE_READ, body)

    @server.tool(
        name="inspect_dxf",
        title="Inspect DXF drawing",
        description=(
            "Inspect a DXF drawing: DXF version, declared units ($INSUNITS — reported but NOT trusted for "
            "real-world measurements until calibrated), layouts, layer and block counts, model-space entity "
            "counts by type and drawing extents."
        ),
        annotations=READ_ONLY,
    )
    async def inspect_dxf(file_id: FileId) -> DxfInspectionResult:
        async def body(p: Principal) -> DxfInspectionResult:
            rf = app.drawings.resolve(p, file_id, SourceFormat.DXF)
            doc = await app.run(app.drawings.inspect, rf)
            m = doc.metadata
            return DxfInspectionResult(
                file_id=rf.file_id,
                dxf_version=m["dxf_version"],
                acad_release=m.get("acad_release"),
                declared_units=doc.units.value,
                units_raw=doc.units_declared,
                measurement_system=m.get("measurement_system"),
                layouts=m.get("layouts", []),
                layer_count=m.get("layer_count", 0),
                block_definition_count=m.get("block_definition_count", 0),
                modelspace_entity_total=m.get("modelspace_entity_total", 0),
                modelspace_entity_counts=m.get("modelspace_entity_counts", {}),
                extents=doc.extents.model_dump() if doc.extents else None,
                warnings=doc.diagnostics.warnings,
            )

        return await app.guard("inspect_dxf", SCOPE_READ, body)
