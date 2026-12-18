"""PDF page rendering to PNG with DPI and pixel limits."""

from __future__ import annotations

from dataclasses import dataclass

import pymupdf

from ..geometry.transformations import Affine2D, pdf_to_pixel_transform


class RenderLimitError(ValueError):
    pass


@dataclass
class RenderedPage:
    png: bytes
    width: int
    height: int
    dpi: float
    page: int
    transform: Affine2D  # unrotated page coordinates -> pixel coordinates


def render_page(
    page: pymupdf.Page,
    page_number: int,
    dpi: float,
    max_dpi: int,
    max_pixels: int,
    clip: tuple[float, float, float, float] | None = None,
) -> RenderedPage:
    """Render a page (optionally clipped, in rotated-page coordinates) to PNG bytes."""
    if dpi <= 0 or dpi > max_dpi:
        raise RenderLimitError(f"DPI must be between 1 and {max_dpi}")
    rect = pymupdf.Rect(clip) if clip else page.rect
    if clip is not None:
        rect = rect & page.rect
        if rect.is_empty:
            raise RenderLimitError("Clip region does not overlap the page")
    zoom = dpi / 72.0
    est = (rect.width * zoom) * (rect.height * zoom)
    if est > max_pixels:
        raise RenderLimitError(
            f"Rendering would produce ~{int(est):,} pixels (limit {max_pixels:,}); lower the DPI or use a clip"
        )
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=rect if clip else None, alpha=False)
    transform = pdf_to_pixel_transform(tuple(page.rotation_matrix), dpi, (rect.x0, rect.y0))
    return RenderedPage(
        png=pix.tobytes("png"),
        width=pix.width,
        height=pix.height,
        dpi=dpi,
        page=page_number,
        transform=transform,
    )
