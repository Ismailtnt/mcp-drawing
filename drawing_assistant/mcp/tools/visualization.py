"""Visualization tools: render_pdf_page, create_geometry_overlay, highlight_elements."""

from __future__ import annotations

import base64
import json
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import Field

from ...drawing_core.geometry.unified_model import BBox, SourceFormat
from ...drawing_core.visualization.overlays import OverlayOptions
from ...security.authorization import SCOPE_EXPORT, Principal
from ...services.drawing_service import DrawingService, ElementFilter, ServiceError
from ..context import AppContext
from ..schemas import BBoxIn, ElementId, FileId, ImageResult, KindName, LayerName, PageNumber

WRITES_OUTPUT = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
Dpi = Annotated[float, Field(ge=18, le=1200, description="Render resolution (server maximum applies)")]
WidthPx = Annotated[int, Field(ge=128, le=8000, description="Image width for DXF views")]


def register(server: MCPServer, app: AppContext) -> None:
    s = app.settings

    def _result(
        p: Principal, file_id: str, page: int | None, png: bytes, w: int, h: int, details: dict
    ) -> CallToolResult:
        artifact_id, size, digest = app.exports.save_png(p, png)
        inline = size <= s.max_inline_image_bytes
        meta = ImageResult(
            artifact_id=artifact_id,
            file_id=file_id,
            page=page,
            width=w,
            height=h,
            size_bytes=size,
            sha256=digest,
            inline_image=inline,
            details=details,
        )
        if not inline:
            meta.details["inline_omitted"] = (
                f"PNG is {size:,} bytes (> {s.max_inline_image_bytes:,}); lower DPI/width"
            )
        content: list = []
        if inline:
            content.append(
                ImageContent(type="image", data=base64.b64encode(png).decode("ascii"), mime_type="image/png")
            )
        content.append(TextContent(type="text", text=json.dumps(meta.model_dump(mode="json"))))
        return CallToolResult(content=content, structured_content=meta.model_dump(mode="json"))

    @server.tool(
        name="render_pdf_page",
        title="Render PDF page",
        description=(
            "Render a PDF page (optionally a clipped region, in rotated-page coordinates) to PNG. The image is "
            "returned inline when small enough and always saved as an artifact in the output directory."
        ),
        annotations=WRITES_OUTPUT,
    )
    async def render_pdf_page(
        file_id: FileId,
        page: PageNumber = 1,
        dpi: Dpi = 100,
        clip: BBoxIn | None = None,
    ) -> Annotated[CallToolResult, ImageResult]:
        async def body(p: Principal) -> CallToolResult:
            rf = app.drawings.resolve(p, file_id, SourceFormat.PDF)
            c = (clip.min_x, clip.min_y, clip.max_x, clip.max_y) if clip else None
            r = await app.run(app.exports.render_pdf, rf, page, dpi, c)
            return _result(p, rf.file_id, page, r.png, r.width, r.height, {"dpi": dpi, "clip": c})

        return await app.guard("render_pdf_page", SCOPE_EXPORT, body)

    @server.tool(
        name="create_geometry_overlay",
        title="Create geometry overlay",
        description=(
            "Annotated preview: for PDFs, extracted vector geometry and text boxes drawn over the rendered page "
            "(verifies extraction alignment); for DXFs, a rasterised model-space view colour-coded by layer with a "
            "legend. Filter by layers/kinds; optional bounding boxes; optional region (drawing coordinates)."
        ),
        annotations=WRITES_OUTPUT,
    )
    async def create_geometry_overlay(
        file_id: FileId,
        page: PageNumber | None = None,
        layers: Annotated[list[LayerName] | None, Field(max_length=200)] = None,
        kinds: list[KindName] | None = None,
        show_text_boxes: bool = True,
        show_bboxes: bool = False,
        region: BBoxIn | None = None,
        dpi: Dpi = 100,
        width_px: WidthPx = 1600,
    ) -> Annotated[CallToolResult, ImageResult]:
        async def body(p: Principal) -> CallToolResult:
            rf = app.drawings.resolve(p, file_id)
            doc = await app.run(app.drawings.document, rf)
            is_pdf = doc.source_format == SourceFormat.PDF
            if is_pdf and page is None:
                raise ServiceError("'page' is required for PDF overlays")
            flt = ElementFilter(
                layers=layers, kinds=list(kinds) if kinds else None, pages=[page] if is_pdf else None
            )
            els = [e for e in DrawingService.filter_elements(doc, flt) if e.layout in (None, "Model")]
            reg = BBox(**region.model_dump()) if region else None
            opts = OverlayOptions(
                show_text_boxes=show_text_boxes,
                show_bboxes=show_bboxes,
                color_by_layer=not is_pdf or bool(layers),
            )
            img = await app.run(app.exports.overlay, rf, els, page, dpi, width_px, opts, set(), reg)
            details = app.exports.describe_overlay(
                img, {"selected_elements": len(els), "format": doc.source_format.value}
            )
            return _result(p, rf.file_id, page, img.png, img.width, img.height, details)

        return await app.guard("create_geometry_overlay", SCOPE_EXPORT, body)

    @server.tool(
        name="highlight_elements",
        title="Highlight elements",
        description=(
            "Render a preview with specific element ids highlighted and labelled (e.g. results of "
            "find_intersections or measure_element) on top of the drawing for visual verification."
        ),
        annotations=WRITES_OUTPUT,
    )
    async def highlight_elements(
        file_id: FileId,
        element_ids: Annotated[list[ElementId], Field(min_length=1, max_length=500)],
        page: PageNumber | None = None,
        show_context: Annotated[bool, Field(description="Also draw the other elements")] = True,
        zoom_to_selection: Annotated[
            bool, Field(description="DXF: crop the view to the highlighted elements")
        ] = False,
        dpi: Dpi = 100,
        width_px: WidthPx = 1600,
    ) -> Annotated[CallToolResult, ImageResult]:
        async def body(p: Principal) -> CallToolResult:
            rf = app.drawings.resolve(p, file_id)
            doc = await app.run(app.drawings.document, rf)
            idx = doc.element_index()
            missing = [e for e in element_ids if e not in idx]
            if missing:
                raise ServiceError(f"Unknown element id(s): {missing[:10]}")
            pg = page
            if doc.source_format == SourceFormat.PDF:
                pages = {idx[e].page for e in element_ids}
                if pg is None:
                    if len(pages) != 1:
                        raise ServiceError("Highlighted elements are on several pages; specify 'page'")
                    pg = pages.pop()
            ids = set(element_ids)
            els = (
                [e for e in doc.elements if e.layout in (None, "Model")]
                if show_context
                else [idx[e] for e in element_ids]
            )
            region = None
            if zoom_to_selection and doc.source_format == SourceFormat.DXF:
                region = BBox.union([idx[e].bbox for e in element_ids if idx[e].bbox is not None])
                if region is not None:
                    pad = max(region.width, region.height, 1e-6) * 0.1
                    region = BBox(
                        min_x=region.min_x - pad,
                        min_y=region.min_y - pad,
                        max_x=region.max_x + pad,
                        max_y=region.max_y + pad,
                    )
            opts = OverlayOptions(color_by_layer=doc.source_format == SourceFormat.DXF, legend=False)
            img = await app.run(app.exports.overlay, rf, els, pg, dpi, width_px, opts, ids, region)
            details = app.exports.describe_overlay(img, {"highlight_ids": element_ids[:50]})
            return _result(p, rf.file_id, pg, img.png, img.width, img.height, details)

        return await app.guard("highlight_elements", SCOPE_EXPORT, body)
