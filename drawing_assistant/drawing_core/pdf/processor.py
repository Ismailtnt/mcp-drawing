"""PDF processing entry points: inspection and full extraction into the unified model."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pymupdf

from ..geometry.unified_model import (
    BBox,
    CoordinateSpace,
    Diagnostics,
    DrawingDocument,
    PageInfo,
    SourceFormat,
    Unit,
)
from .geometry_extractor import extract_vector_paths
from .text_extractor import extract_text_spans

# A page is "likely scanned" when raster images cover most of it and there is
# (almost) no extractable text.  OCR is out of scope; we report the need for it.
SCANNED_IMAGE_COVERAGE = 0.6
SCANNED_MAX_TEXT_SPANS = 2


class PdfProcessingError(ValueError):
    """User-facing PDF error (malformed, encrypted, too many pages...)."""


@contextmanager
def open_pdf(path: Path, max_pages: int) -> Iterator[pymupdf.Document]:
    try:
        doc = pymupdf.open(path, filetype="pdf")
    except Exception as exc:  # PyMuPDF raises several exception types for corrupt files
        raise PdfProcessingError("The file could not be opened as a PDF (corrupt or not a PDF)") from exc
    try:
        if doc.needs_pass:
            raise PdfProcessingError("The PDF is password protected; encrypted PDFs are not processed")
        if doc.page_count == 0:
            raise PdfProcessingError("The PDF contains no pages")
        if doc.page_count > max_pages:
            raise PdfProcessingError(f"The PDF has {doc.page_count} pages; the limit is {max_pages}")
        yield doc
    finally:
        doc.close()


def _image_coverage(page: pymupdf.Page) -> tuple[int, float]:
    infos = page.get_image_info()
    page_area = abs(page.rect.width * page.rect.height) or 1.0
    # union area approximated by summing clipped areas, capped at 1.0
    area = 0.0
    for info in infos:
        r = pymupdf.Rect(info["bbox"]) & page.rect
        if not r.is_empty:
            area += r.width * r.height
    return len(infos), min(1.0, area / page_area)


def page_info(
    page: pymupdf.Page, number: int, text_spans: int | None = None, paths: int | None = None
) -> PageInfo:
    if text_spans is None:
        text_spans = sum(
            1
            for b in page.get_text("dict").get("blocks", [])
            if b.get("type", 0) == 0
            for line in b.get("lines", [])
            for s in line.get("spans", [])
            if s.get("text", "").strip()
        )
    if paths is None:
        paths = len(page.get_drawings())
    n_img, coverage = _image_coverage(page)
    scanned = coverage >= SCANNED_IMAGE_COVERAGE and text_spans <= SCANNED_MAX_TEXT_SPANS
    return PageInfo(
        number=number,
        width=float(page.mediabox.width),
        height=float(page.mediabox.height),
        rotation=int(page.rotation),
        text_span_count=text_spans,
        vector_path_count=paths,
        image_count=n_img,
        image_coverage=round(coverage, 4),
        likely_scanned=scanned,
        ocr_required=scanned or (text_spans == 0 and paths == 0 and n_img > 0),
    )


def _select_pages(doc: pymupdf.Document, pages: list[int] | None) -> list[int]:
    if not pages:
        return list(range(1, doc.page_count + 1))
    bad = [p for p in pages if p < 1 or p > doc.page_count]
    if bad:
        raise PdfProcessingError(f"Page(s) {bad} out of range 1..{doc.page_count}")
    return sorted(set(pages))


def inspect_pdf(path: Path, file_id: str, max_pages: int) -> DrawingDocument:
    """Metadata and per-page statistics without materialising element lists."""
    with open_pdf(path, max_pages) as doc:
        meta = {k: v for k, v in (doc.metadata or {}).items() if v}
        meta.update(
            {
                "page_count": doc.page_count,
                "pdf_version": (doc.metadata or {}).get("format"),
                "is_encrypted": doc.is_encrypted,
                "has_optional_content_layers": bool(doc.layer_ui_configs()),
            }
        )
        pages = [page_info(doc[i - 1], i) for i in range(1, doc.page_count + 1)]
    diags = Diagnostics()
    ocr_pages = [p.number for p in pages if p.ocr_required]
    if ocr_pages:
        diags.warnings.append(
            f"Page(s) {ocr_pages} appear to be scanned/image-only; OCR would be required to read them "
            "(OCR is not performed)."
        )
    return DrawingDocument(
        file_id=file_id,
        source_format=SourceFormat.PDF,
        metadata=meta,
        units=Unit.PT,
        units_declared="PDF user space (1/72 inch)",
        coordinate_space=CoordinateSpace.PDF_PAGE,
        pages=pages,
        diagnostics=diags,
    )


def extract_pdf(
    path: Path,
    file_id: str,
    max_pages: int,
    pages: list[int] | None = None,
    include_text: bool = True,
    include_geometry: bool = True,
    max_elements: int | None = None,
) -> DrawingDocument:
    """Extract text spans and vector paths from selected pages into a DrawingDocument."""
    diags = Diagnostics()
    elements = []
    page_infos: list[PageInfo] = []
    with open_pdf(path, max_pages) as doc:
        meta = {k: v for k, v in (doc.metadata or {}).items() if v}
        meta["page_count"] = doc.page_count
        for number in _select_pages(doc, pages):
            page = doc[number - 1]
            remaining = None if max_elements is None else max(0, max_elements - len(elements))
            texts = extract_text_spans(page, file_id, number) if include_text else []
            if remaining is not None and len(texts) > remaining:
                texts = texts[:remaining]
                diags.truncated = True
                diags.truncation_note = f"Element limit {max_elements} reached on page {number}"
            elements.extend(texts)
            n_paths = None
            if include_geometry:
                remaining = None if max_elements is None else max(0, max_elements - len(elements))
                geo, n_paths = extract_vector_paths(page, file_id, number, diags, remaining)
                elements.extend(geo)
            page_infos.append(page_info(page, number, len(texts) if include_text else None, n_paths))
            if diags.truncated:
                diags.warnings.append(diags.truncation_note or "Element limit reached")
                break
    ocr_pages = [p.number for p in page_infos if p.ocr_required]
    if ocr_pages:
        diags.warnings.append(f"Page(s) {ocr_pages} appear to be scanned/image-only; OCR would be required.")
    return DrawingDocument(
        file_id=file_id,
        source_format=SourceFormat.PDF,
        metadata=meta,
        units=Unit.PT,
        units_declared="PDF user space (1/72 inch)",
        coordinate_space=CoordinateSpace.PDF_PAGE,
        pages=page_infos,
        elements=elements,
        # Each page is its own coordinate space: only report extents for a single page.
        extents=BBox.union([e.bbox for e in elements if e.bbox is not None])
        if len(page_infos) == 1
        else None,
        diagnostics=diags,
    )
