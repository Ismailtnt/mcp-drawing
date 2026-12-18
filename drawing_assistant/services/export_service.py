"""Export / visualization service: writes artefacts only into the per-principal output directory."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from ..drawing_core.exporters.csv_exporter import export_csv
from ..drawing_core.exporters.json_exporter import export_json
from ..drawing_core.geometry.unified_model import BBox, DrawingDocument, DrawingElement, SourceFormat
from ..drawing_core.pdf.processor import open_pdf
from ..drawing_core.pdf.renderer import RenderedPage, RenderLimitError, render_page
from ..drawing_core.visualization.overlays import (
    OverlayImage,
    OverlayOptions,
    overlay_on_png,
    render_world_view,
)
from ..security.authorization import Principal
from ..security.path_manager import ResolvedFile
from .drawing_service import ArtifactInfo, DrawingService, ServiceError, ensure_inside


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class ExportService:
    def __init__(self, drawings: DrawingService) -> None:
        self.drawings = drawings
        self.settings = drawings.settings
        self.paths = drawings.paths

    def _write(self, principal: Principal, suffix: str, data: bytes) -> tuple[str, Path]:
        artifact_id, path = self.paths.new_artifact_path(principal.key, suffix)
        ensure_inside(path, self.paths.output_dir)
        path.write_bytes(data)
        return artifact_id, path

    # ------------------------------------------------------------------ PDF rendering
    def render_pdf(
        self, rf: ResolvedFile, page: int, dpi: float, clip: tuple[float, float, float, float] | None
    ) -> RenderedPage:
        with open_pdf(rf.path, self.settings.max_pdf_pages) as doc:
            if not 1 <= page <= doc.page_count:
                raise ServiceError(f"Page {page} out of range 1..{doc.page_count}")
            try:
                return render_page(
                    doc[page - 1],
                    page,
                    dpi,
                    self.settings.max_render_dpi,
                    self.settings.max_render_pixels,
                    clip,
                )
            except RenderLimitError as exc:
                raise ServiceError(str(exc)) from None
            except RuntimeError as exc:  # pragma: no cover - MuPDF render failure on a damaged page
                raise ServiceError("The page could not be rendered") from exc

    def save_png(self, principal: Principal, png: bytes) -> tuple[str, int, str]:
        artifact_id, _ = self._write(principal, ".png", png)
        return artifact_id, len(png), hashlib.sha256(png).hexdigest()

    # ------------------------------------------------------------------ overlays
    def overlay(
        self,
        rf: ResolvedFile,
        elements: list[DrawingElement],
        page: int | None,
        dpi: float,
        width_px: int,
        opts: OverlayOptions,
        highlight_ids: set[str],
        region: BBox | None = None,
    ) -> OverlayImage:
        doc = self.drawings.document(rf)
        if doc.source_format == SourceFormat.PDF:
            if page is None:
                raise ServiceError("'page' is required for PDF overlays")
            rendered = self.render_pdf(rf, page, dpi, None)
            return overlay_on_png(
                rendered.png, [e for e in elements if e.page == page], rendered.transform, opts, highlight_ids
            )
        extents = region or doc.extents
        if extents is None:
            raise ServiceError("Drawing has no extents to render")
        if region is not None:
            elements = [e for e in elements if e.bbox is not None and region.intersects(e.bbox)]
        return render_world_view(
            elements, extents, width_px, self.settings.max_render_pixels, opts, highlight_ids
        )

    # ------------------------------------------------------------------ data exports
    def export_json(self, principal: Principal, doc: DrawingDocument, include_elements: bool) -> ArtifactInfo:
        artifact_id, path = self.paths.new_artifact_path(principal.key, ".json")
        ensure_inside(path, self.paths.output_dir)
        n = export_json(doc, path, include_elements)
        return ArtifactInfo(
            artifact_id=artifact_id,
            format="json",
            size_bytes=path.stat().st_size,
            sha256=_sha256(path),
            source_file=doc.file_id,
            element_count=n,
            details={"schema_version": "1.0", "truncated_source": doc.diagnostics.truncated},
        )

    def export_csv(self, principal: Principal, doc: DrawingDocument, include_geometry: bool) -> ArtifactInfo:
        artifact_id, path = self.paths.new_artifact_path(principal.key, ".csv")
        ensure_inside(path, self.paths.output_dir)
        n = export_csv(doc, path, include_geometry)
        return ArtifactInfo(
            artifact_id=artifact_id,
            format="csv",
            size_bytes=path.stat().st_size,
            sha256=_sha256(path),
            source_file=doc.file_id,
            element_count=n,
            details={"truncated_source": doc.diagnostics.truncated},
        )

    def read_artifact(self, principal: Principal, artifact_id: str, max_bytes: int) -> tuple[bytes, str]:
        path = self.paths.resolve_artifact(principal.key, artifact_id)
        size = path.stat().st_size
        if size > max_bytes:
            raise ServiceError(
                f"Artifact is {size:,} bytes; too large to return inline (limit {max_bytes:,})"
            )
        mime = {"png": "image/png", "json": "application/json", "csv": "text/csv"}[
            artifact_id.rsplit(".", 1)[1]
        ]
        return path.read_bytes(), mime

    def filtered_document(self, doc: DrawingDocument, elements: list[DrawingElement]) -> DrawingDocument:
        return doc.model_copy(update={"elements": elements})

    @staticmethod
    def describe_overlay(img: OverlayImage, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        d = {
            "width": img.width,
            "height": img.height,
            "drawn_elements": img.drawn_elements,
            "highlighted": img.highlighted,
        }
        if extra:
            d.update(extra)
        return d
