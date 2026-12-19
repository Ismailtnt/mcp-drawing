"""Text span extraction from PDF pages (PyMuPDF)."""

from __future__ import annotations

import math

import pymupdf

from ..geometry.unified_model import (
    BBox,
    CoordinateSpace,
    DrawingElement,
    SourceFormat,
    Style,
    TextGeometry,
    Unit,
)


def _srgb_to_tuple(color: int) -> tuple[float, float, float]:
    return (((color >> 16) & 255) / 255.0, ((color >> 8) & 255) / 255.0, (color & 255) / 255.0)


def extract_text_spans(page: pymupdf.Page, file_id: str, page_number: int) -> list[DrawingElement]:
    """Extract text spans with bounding boxes, fonts and sizes.

    Coordinates are unrotated PDF page space (points, y down).  Text is treated as
    untrusted data: it is returned verbatim and never interpreted.
    """
    elements: list[DrawingElement] = []
    data = page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP)
    idx = 0
    for b_no, block in enumerate(data.get("blocks", [])):
        if block.get("type", 0) != 0:
            continue
        for l_no, line in enumerate(block.get("lines", [])):
            dx, dy = line.get("dir", (1.0, 0.0))
            rotation = math.degrees(math.atan2(-dy, dx))  # y down -> CCW positive
            for s_no, span in enumerate(line.get("spans", [])):
                text = span.get("text", "")
                if not text.strip():
                    continue
                x0, y0, x1, y1 = span["bbox"]
                ox, oy = span.get("origin", (x0, y1))
                elements.append(
                    DrawingElement(
                        id=f"p{page_number}-t{idx}",
                        source_format=SourceFormat.PDF,
                        source_file=file_id,
                        entity_type="text_span",
                        geometry=TextGeometry(
                            text=text,
                            insert=(ox, oy),
                            height=span.get("size"),
                            rotation=round(rotation, 6),
                            bbox=BBox(min_x=x0, min_y=y0, max_x=x1, max_y=y1),
                        ),
                        page=page_number,
                        coordinate_space=CoordinateSpace.PDF_PAGE,
                        units=Unit.PT,
                        bbox=BBox(min_x=x0, min_y=y0, max_x=x1, max_y=y1),
                        style=Style(
                            font=span.get("font"),
                            font_size=span.get("size"),
                            fill_color=_srgb_to_tuple(int(span.get("color", 0))),
                        ),
                        attributes={
                            "block": b_no,
                            "line": l_no,
                            "span": s_no,
                            "flags": span.get("flags"),
                            "bold": bool(span.get("flags", 0) & 16),
                            "italic": bool(span.get("flags", 0) & 2),
                        },
                    )
                )
                idx += 1
    return elements
