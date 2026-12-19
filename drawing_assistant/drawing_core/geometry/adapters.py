"""Conversions between unified geometry and Shapely, plus curve helpers.

Shapely geometries are *derived* views used for spatial operations; the
unified model stays the source of truth.  Curves are flattened for Shapely and
any measurement based on a flattened shape is reported as approximate.
"""

from __future__ import annotations

import math

from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry

from .unified_model import (
    ArcGeometry,
    BBox,
    BezierGeometry,
    CircleGeometry,
    CurveGeometry,
    DimensionGeometry,
    DrawingElement,
    LineGeometry,
    Point2D,
    PointGeometry,
    PolygonGeometry,
    PolylineGeometry,
    TextGeometry,
)

ARC_SEGMENTS_PER_CIRCLE = 72


def arc_points(center: Point2D, radius: float, start_deg: float, end_deg: float) -> list[Point2D]:
    """Flatten a CCW arc from start_deg to end_deg."""
    sweep = (end_deg - start_deg) % 360.0
    if math.isclose(sweep, 0.0, abs_tol=1e-12):
        sweep = 360.0
    n = max(2, math.ceil(ARC_SEGMENTS_PER_CIRCLE * sweep / 360.0))
    cx, cy = center
    pts = []
    for i in range(n + 1):
        a = math.radians(start_deg + sweep * i / n)
        pts.append((cx + radius * math.cos(a), cy + radius * math.sin(a)))
    return pts


def arc_sweep_deg(start_deg: float, end_deg: float) -> float:
    sweep = (end_deg - start_deg) % 360.0
    return 360.0 if math.isclose(sweep, 0.0, abs_tol=1e-12) else sweep


def bulge_segment_length(p1: Point2D, p2: Point2D, bulge: float) -> float:
    """Exact length of a DXF polyline segment with the given bulge."""
    chord = math.dist(p1, p2)
    if abs(bulge) < 1e-12 or chord == 0:
        return chord
    theta = 4.0 * math.atan(abs(bulge))  # included angle
    radius = chord / (2.0 * math.sin(theta / 2.0))
    return radius * theta


def bulge_segment_points(p1: Point2D, p2: Point2D, bulge: float) -> list[Point2D]:
    """Flatten a bulged segment, returning points from p1 to p2 inclusive.

    bulge = tan(theta/4); positive bulge = counter-clockwise arc.
    """
    chord = math.dist(p1, p2)
    if abs(bulge) < 1e-12 or chord == 0:
        return [p1, p2]
    theta = 4.0 * math.atan(bulge)  # signed included angle
    radius = chord / (2.0 * math.sin(theta / 2.0))  # signed
    phi = math.atan2(p2[1] - p1[1], p2[0] - p1[0]) + (math.pi / 2.0 - theta / 2.0)
    cx, cy = p1[0] + radius * math.cos(phi), p1[1] + radius * math.sin(phi)
    r = abs(radius)
    a1 = math.atan2(p1[1] - cy, p1[0] - cx)
    n = max(2, math.ceil(ARC_SEGMENTS_PER_CIRCLE * abs(theta) / (2 * math.pi)))
    pts = [
        (cx + r * math.cos(a1 + theta * i / n), cy + r * math.sin(a1 + theta * i / n)) for i in range(n + 1)
    ]
    pts[0], pts[-1] = p1, p2
    return pts


def flatten_bulged_polyline(vertices: list[Point2D], bulges: list[float], closed: bool) -> list[Point2D]:
    out: list[Point2D] = []
    n = len(vertices)
    seg_count = n if closed else n - 1
    for i in range(seg_count):
        p1, p2 = vertices[i], vertices[(i + 1) % n]
        seg = bulge_segment_points(p1, p2, bulges[i] if i < len(bulges) else 0.0)
        out.extend(seg if not out else seg[1:])
    return out


def cubic_bezier_points(p: list[Point2D], segments: int = 24) -> list[Point2D]:
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = p
    pts = []
    for i in range(segments + 1):
        t = i / segments
        mt = 1 - t
        a, b, c, d = mt**3, 3 * mt * mt * t, 3 * mt * t * t, t**3
        pts.append((a * x0 + b * x1 + c * x2 + d * x3, a * y0 + b * y1 + c * y2 + d * y3))
    return pts


def element_points(el: DrawingElement) -> list[Point2D]:
    """Representative points of an element (used for bounding boxes)."""
    g = el.geometry
    match g:
        case PointGeometry():
            return [g.position]
        case LineGeometry():
            return [g.start, g.end]
        case PolylineGeometry():
            return g.approximation or g.vertices
        case PolygonGeometry():
            return g.exterior
        case CircleGeometry():
            cx, cy = g.center
            r = g.radius
            return [(cx - r, cy - r), (cx + r, cy + r)]
        case ArcGeometry():
            return arc_points(g.center, g.radius, g.start_angle, g.end_angle)
        case BezierGeometry():
            return g.approximation
        case CurveGeometry():
            return g.approximation
        case TextGeometry():
            if g.bbox:
                return [(g.bbox.min_x, g.bbox.min_y), (g.bbox.max_x, g.bbox.max_y)]
            return [g.insert]
        case DimensionGeometry():
            pts = list(g.defpoints)
            if g.text_position:
                pts.append(g.text_position)
            return pts
    return []


def compute_bbox(el: DrawingElement) -> BBox | None:
    pts = element_points(el)
    return BBox.from_points(pts) if pts else None


def to_shapely(el: DrawingElement) -> BaseGeometry | None:
    """Convert to Shapely.  Returns (geometry) or None for empty/degenerate elements."""
    g = el.geometry
    try:
        match g:
            case PointGeometry():
                return Point(g.position)
            case LineGeometry():
                return LineString([g.start, g.end]) if g.start != g.end else Point(g.start)
            case PolylineGeometry():
                pts = g.approximation or g.vertices
                if len(pts) < 2:
                    return Point(pts[0]) if pts else None
                if g.closed and len(pts) >= 3:
                    return Polygon(pts)
                return LineString(pts)
            case PolygonGeometry():
                return Polygon(g.exterior) if len(g.exterior) >= 3 else None
            case CircleGeometry():
                return Point(g.center).buffer(g.radius, quad_segs=ARC_SEGMENTS_PER_CIRCLE // 4)
            case ArcGeometry():
                return LineString(arc_points(g.center, g.radius, g.start_angle, g.end_angle))
            case BezierGeometry():
                return LineString(g.approximation)
            case CurveGeometry():
                if g.closed and len(g.approximation) >= 3:
                    return Polygon(g.approximation)
                return LineString(g.approximation) if len(g.approximation) >= 2 else None
            case TextGeometry():
                if g.bbox and g.bbox.width > 0 and g.bbox.height > 0:
                    b = g.bbox
                    return Polygon(
                        [(b.min_x, b.min_y), (b.max_x, b.min_y), (b.max_x, b.max_y), (b.min_x, b.max_y)]
                    )
                return Point(g.insert)
            case DimensionGeometry():
                return LineString(g.defpoints[:2]) if len(g.defpoints) >= 2 else None
    except (ValueError, TypeError):
        return None
    return None


def is_exact_in_shapely(el: DrawingElement) -> bool:
    """True when the Shapely representation is not a curve approximation."""
    g = el.geometry
    if isinstance(g, CircleGeometry | ArcGeometry | BezierGeometry | CurveGeometry):
        return False
    if isinstance(g, PolylineGeometry) and g.bulges and any(abs(b) > 1e-12 for b in g.bulges):
        return False
    return not el.processing.approximated
