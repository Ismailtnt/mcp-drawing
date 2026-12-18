"""Annotated previews: PDF page renders with overlays, and rasterised DXF views."""

from __future__ import annotations

import io
from collections.abc import Iterable
from dataclasses import dataclass

from PIL import Image, ImageDraw

from ..geometry.transformations import Affine2D
from ..geometry.unified_model import BBox, DrawingElement
from .annotations import (
    HIGHLIGHT,
    TEXT_BOX_COLOR,
    draw_bbox,
    draw_element,
    draw_label,
    draw_legend,
    layer_color,
)


@dataclass
class OverlayOptions:
    show_geometry: bool = True
    show_text_boxes: bool = True
    show_bboxes: bool = False
    color_by_layer: bool = True
    label_highlights: bool = True
    legend: bool = True
    line_width: int = 1


@dataclass
class OverlayImage:
    png: bytes
    width: int
    height: int
    drawn_elements: int
    highlighted: int


def _to_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _paint(
    img: Image.Image,
    elements: Iterable[DrawingElement],
    t: Affine2D,
    opts: OverlayOptions,
    highlight_ids: set[str],
    base_color: tuple[int, int, int] | None,
) -> tuple[int, int, list[tuple[str, tuple[int, int, int]]]]:
    draw = ImageDraw.Draw(img)
    drawn = highlighted = 0
    legend: dict[str, tuple[int, int, int]] = {}
    hl: list[DrawingElement] = []
    for el in elements:
        if el.id in highlight_ids:
            hl.append(el)
            continue
        is_text = el.kind == "text"
        if is_text and not opts.show_text_boxes:
            continue
        if not is_text and not opts.show_geometry:
            continue
        if is_text:
            color = TEXT_BOX_COLOR
        elif opts.color_by_layer and el.layer is not None:
            color = layer_color(
                el.layer, el.style.aci_color if el.style.aci_color not in (None, 256, 0) else None
            )
            legend.setdefault(el.layer, color)
        else:
            color = base_color or (0, 120, 255)
        draw_element(draw, el, t, color, opts.line_width)
        if opts.show_bboxes:
            draw_bbox(draw, el, t)
        drawn += 1
    for el in hl:  # highlights on top
        draw_element(draw, el, t, HIGHLIGHT, max(3, opts.line_width + 2))
        draw_bbox(draw, el, t, HIGHLIGHT)
        if opts.label_highlights and el.bbox is not None:
            x, y = t.apply((el.bbox.min_x, el.bbox.max_y))
            draw_label(draw, (x, y), el.id)
        highlighted += 1
        drawn += 1
    return drawn, highlighted, sorted(legend.items())


def overlay_on_png(
    base_png: bytes,
    elements: Iterable[DrawingElement],
    transform: Affine2D,
    opts: OverlayOptions | None = None,
    highlight_ids: set[str] | None = None,
) -> OverlayImage:
    """Draw elements (in PDF page coordinates) onto a rendered page image."""
    opts = opts or OverlayOptions()
    img = Image.open(io.BytesIO(base_png)).convert("RGB")
    drawn, hl, legend = _paint(img, elements, transform, opts, highlight_ids or set(), (0, 120, 255))
    if opts.legend and legend and opts.color_by_layer:
        draw_legend(ImageDraw.Draw(img), legend)
    return OverlayImage(
        png=_to_png(img), width=img.width, height=img.height, drawn_elements=drawn, highlighted=hl
    )


def world_to_image_transform(extents: BBox, width_px: int, margin_px: int = 20) -> tuple[Affine2D, int, int]:
    """Fit world extents (y up) into an image of the given width (y down)."""
    w = max(extents.width, 1e-9)
    h = max(extents.height, 1e-9)
    scale = (width_px - 2 * margin_px) / w
    height_px = max(int(h * scale + 2 * margin_px), 2 * margin_px + 1)
    t = (
        Affine2D.translation(-extents.min_x, -extents.max_y)
        .then(Affine2D.scale(scale, -scale))
        .then(Affine2D.translation(margin_px, margin_px))
    )
    return t, width_px, height_px


def render_world_view(
    elements: list[DrawingElement],
    extents: BBox,
    width_px: int,
    max_pixels: int,
    opts: OverlayOptions | None = None,
    highlight_ids: set[str] | None = None,
) -> OverlayImage:
    """Rasterise DXF (or any y-up world-coordinate) elements, colour-coded by layer."""
    opts = opts or OverlayOptions()
    t, w, h = world_to_image_transform(extents, width_px)
    if w * h > max_pixels:
        scale_down = (max_pixels / (w * h)) ** 0.5
        t, w, h = world_to_image_transform(extents, max(64, int(width_px * scale_down)))
    img = Image.new("RGB", (w, h), (255, 255, 255))
    drawn, hl, legend = _paint(img, elements, t, opts, highlight_ids or set(), None)
    if opts.legend and legend:
        draw_legend(ImageDraw.Draw(img), legend)
    return OverlayImage(png=_to_png(img), width=w, height=h, drawn_elements=drawn, highlighted=hl)
