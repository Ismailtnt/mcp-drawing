"""Low-level drawing helpers (Pillow) for overlays: shapes, labels, legends."""

from __future__ import annotations

import colorsys
import hashlib

from PIL import ImageDraw, ImageFont

from ..geometry.adapters import element_points
from ..geometry.transformations import Affine2D
from ..geometry.unified_model import (
    CircleGeometry,
    DrawingElement,
    PointGeometry,
    PolygonGeometry,
    PolylineGeometry,
    TextGeometry,
)

RGB = tuple[int, int, int]
HIGHLIGHT: RGB = (255, 0, 160)
BBOX_COLOR: RGB = (0, 140, 255)
TEXT_BOX_COLOR: RGB = (255, 140, 0)

# Subset of the AutoCAD Color Index; other indices fall back to a hashed colour.
ACI_RGB: dict[int, RGB] = {
    1: (255, 0, 0),
    2: (200, 170, 0),
    3: (0, 170, 0),
    4: (0, 170, 170),
    5: (0, 0, 255),
    6: (200, 0, 200),
    7: (0, 0, 0),
    8: (128, 128, 128),
    9: (170, 170, 170),
}


def layer_color(layer: str | None, aci: int | None = None) -> RGB:
    if aci is not None and aci in ACI_RGB:
        return ACI_RGB[aci]
    h = int(hashlib.sha1((layer or "").encode(), usedforsecurity=False).hexdigest()[:6], 16)
    r, g, b = colorsys.hsv_to_rgb((h % 360) / 360.0, 0.75, 0.75)
    return (int(r * 255), int(g * 255), int(b * 255))


def _font(size: int = 12) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def draw_element(
    draw: ImageDraw.ImageDraw, el: DrawingElement, t: Affine2D, color: RGB, width: int = 1
) -> None:
    g = el.geometry
    if isinstance(g, CircleGeometry):
        cx, cy = t.apply(g.center)
        s = t.uniform_scale or 1.0
        r = g.radius * s
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=color, width=width)
        return
    if isinstance(g, PointGeometry):
        x, y = t.apply(g.position)
        draw.ellipse([x - 3, y - 3, x + 3, y + 3], fill=color)
        return
    if isinstance(g, TextGeometry):
        if g.bbox is not None:
            pts = t.apply_many(
                [
                    (g.bbox.min_x, g.bbox.min_y),
                    (g.bbox.max_x, g.bbox.min_y),
                    (g.bbox.max_x, g.bbox.max_y),
                    (g.bbox.min_x, g.bbox.max_y),
                ]
            )
            draw.polygon(pts, outline=color, width=width)
        else:
            x, y = t.apply(g.insert)
            draw.rectangle([x - 2, y - 2, x + 2, y + 2], outline=color)
        return
    pts = t.apply_many(element_points(el))
    if len(pts) < 2:
        return
    closed = (
        isinstance(g, PolygonGeometry)
        or (isinstance(g, PolylineGeometry) and g.closed)
        or getattr(g, "closed", False)
    )
    if closed:
        pts = [*pts, pts[0]]
    draw.line(pts, fill=color, width=width, joint="curve")


def draw_bbox(draw: ImageDraw.ImageDraw, el: DrawingElement, t: Affine2D, color: RGB = BBOX_COLOR) -> None:
    if el.bbox is None:
        return
    b = el.bbox
    pts = t.apply_many([(b.min_x, b.min_y), (b.max_x, b.min_y), (b.max_x, b.max_y), (b.min_x, b.max_y)])
    draw.polygon(pts, outline=color, width=1)


def draw_label(
    draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, color: RGB = HIGHLIGHT, size: int = 12
) -> None:
    font = _font(size)
    x, y = xy
    bbox = draw.textbbox((x, y), text, font=font)
    draw.rectangle(bbox, fill=(255, 255, 255))
    draw.text((x, y), text, fill=color, font=font)


def draw_legend(
    draw: ImageDraw.ImageDraw, entries: list[tuple[str, RGB]], origin: tuple[int, int] = (10, 10)
) -> None:
    font = _font(12)
    x, y = origin
    for label, color in entries[:30]:
        draw.rectangle([x, y + 2, x + 12, y + 14], fill=color)
        draw.text((x + 18, y), label[:40], fill=(0, 0, 0), font=font)
        y += 18
