"""Export tools (JSON / CSV) and the per-user artifact resource."""

from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError
from pydantic import Field

from ...security.authorization import SCOPE_EXPORT, AuthorizationError, Principal
from ...security.path_manager import PathSecurityError
from ...services.drawing_service import DrawingService, ElementFilter, ServiceError
from ..context import AppContext
from ..schemas import ExportResult, FileId, KindName, LayerName, PageNumber
from .visualization import WRITES_OUTPUT

MAX_RESOURCE_BYTES = 5 * 1024 * 1024


def register(server: MCPServer, app: AppContext) -> None:
    def _filter(layers: list[str] | None, kinds: list[str] | None, pages: list[int] | None) -> ElementFilter:
        return ElementFilter(layers=layers, kinds=kinds, pages=pages)

    @server.tool(
        name="export_drawing_json",
        title="Export drawing to JSON",
        description=(
            "Export the extracted unified drawing model (metadata, pages/layers, diagnostics and optionally all "
            "elements with full geometry and source metadata) to a JSON artifact in the approved output "
            "directory. Returns an artifact id, never a filesystem path."
        ),
        annotations=WRITES_OUTPUT,
    )
    async def export_drawing_json(
        file_id: FileId,
        layers: Annotated[list[LayerName] | None, Field(max_length=200)] = None,
        kinds: list[KindName] | None = None,
        pages: Annotated[list[PageNumber] | None, Field(max_length=500)] = None,
        include_elements: bool = True,
    ) -> ExportResult:
        async def body(p: Principal) -> ExportResult:
            rf = app.drawings.resolve(p, file_id)
            doc = await app.run(app.drawings.document, rf)
            flt = _filter(layers, list(kinds) if kinds else None, pages)
            sub = app.exports.filtered_document(doc, DrawingService.filter_elements(doc, flt))
            info = await app.run(app.exports.export_json, p, sub, include_elements)
            return ExportResult(
                **info.model_dump(exclude={"source_file"}),
                file_id=rf.file_id,
                filters_applied=flt.model_dump(exclude_none=True, exclude_defaults=True),
            )

        return await app.guard("export_drawing_json", SCOPE_EXPORT, body)

    @server.tool(
        name="export_drawing_csv",
        title="Export drawing to CSV",
        description=(
            "Export extracted elements to a CSV artifact (one row per element: id, type, layer/page, bbox, "
            "length/perimeter/area/radius in drawing units, text, optional geometry JSON). Cells that could be "
            "interpreted as spreadsheet formulas are escaped."
        ),
        annotations=WRITES_OUTPUT,
    )
    async def export_drawing_csv(
        file_id: FileId,
        layers: Annotated[list[LayerName] | None, Field(max_length=200)] = None,
        kinds: list[KindName] | None = None,
        pages: Annotated[list[PageNumber] | None, Field(max_length=500)] = None,
        include_geometry: bool = True,
    ) -> ExportResult:
        async def body(p: Principal) -> ExportResult:
            rf = app.drawings.resolve(p, file_id)
            doc = await app.run(app.drawings.document, rf)
            flt = _filter(layers, list(kinds) if kinds else None, pages)
            sub = app.exports.filtered_document(doc, DrawingService.filter_elements(doc, flt))
            info = await app.run(app.exports.export_csv, p, sub, include_geometry)
            return ExportResult(
                **info.model_dump(exclude={"source_file"}),
                file_id=rf.file_id,
                filters_applied=flt.model_dump(exclude_none=True, exclude_defaults=True),
            )

        return await app.guard("export_drawing_csv", SCOPE_EXPORT, body)

    @server.resource(
        "artifact://{artifact_id}",
        name="artifact",
        title="Generated artifact",
        description="Content of a PNG/JSON/CSV artifact created by this user (max 5 MB).",
    )
    def read_artifact(artifact_id: str) -> bytes:
        try:
            p = app.current_principal()
            if SCOPE_EXPORT not in p.scopes:
                raise AuthorizationError(f"Missing required scope '{SCOPE_EXPORT}'")
            data, _mime = app.exports.read_artifact(p, artifact_id, MAX_RESOURCE_BYTES)
            return data
        except (PathSecurityError, ServiceError, AuthorizationError) as exc:
            raise ResourceError(str(exc)) from None
