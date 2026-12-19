"""DXF entity conversion into unified elements, including block reference expansion.

Coordinates are WCS x/y.  Entities whose OCS is not parallel to the WCS XY plane
are projected onto XY and flagged as approximated.  Block references (INSERT /
MINSERT) are expanded with ezdxf's ``virtual_entities`` which applies
translation, rotation, scaling and extrusion; nesting depth is bounded and
cyclic references are detected.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

import ezdxf.path
from ezdxf.entities import DXFGraphic
from ezdxf.math import Vec3

from ..geometry.adapters import compute_bbox, flatten_bulged_polyline
from ..geometry.unified_model import (
    ArcGeometry,
    BBox,
    CircleGeometry,
    CoordinateSpace,
    CurveGeometry,
    Diagnostics,
    DrawingElement,
    LineGeometry,
    PointGeometry,
    PolylineGeometry,
    ProcessingInfo,
    SourceFormat,
    Style,
    TextGeometry,
    Unit,
)
from .dimension_extractor import convert_dimension

Z_AXIS = Vec3(0, 0, 1)
TEXT_WIDTH_FACTOR = 0.6  # rough average glyph width / height for estimated text boxes


class ElementLimitReached(Exception):
    pass


@dataclass
class ExtractionContext:
    file_id: str
    units: Unit
    diagnostics: Diagnostics
    flatten_distance: float = 0.01
    max_depth: int = 16
    max_elements: int | None = None
    expand_blocks: bool = True
    layout: str = "Model"
    elements: list[DrawingElement] = field(default_factory=list)

    def add(self, el: DrawingElement) -> None:
        if self.max_elements is not None and len(self.elements) >= self.max_elements:
            raise ElementLimitReached
        self.elements.append(el)


@dataclass
class BlockScope:
    path: list[str]
    insert_handle: str
    insert_layer: str
    transform: list[list[float]] | None


def _xy(v: Any) -> tuple[float, float]:
    return (float(v[0]), float(v[1]))


def _is_z_parallel(extrusion: Any) -> int:
    """+1 if extrusion == +Z, -1 if == -Z, 0 otherwise."""
    ex = Vec3(extrusion).normalize()
    if ex.isclose(Z_AXIS, abs_tol=1e-9):
        return 1
    if ex.isclose(-Z_AXIS, abs_tol=1e-9):
        return -1
    return 0


def _style(e: DXFGraphic) -> Style:
    color = e.dxf.get("color", 256)
    return Style(
        aci_color=color,
        linetype=e.dxf.get("linetype", "BYLAYER"),
        line_width=(e.dxf.get("lineweight", -1) / 100.0) if e.dxf.get("lineweight", -1) >= 0 else None,
    )


def _flatten_distance(ctx: ExtractionContext, entity_size: float) -> float:
    """Max sagitta for flattening: the global tolerance, tightened for small entities."""
    if entity_size <= 0:
        return ctx.flatten_distance
    return min(ctx.flatten_distance, max(entity_size * 1e-4, 1e-9))


def _projected_curve(
    e: DXFGraphic, ctx: ExtractionContext, curve_type: str, note: str
) -> CurveGeometry | None:
    try:
        p = ezdxf.path.make_path(e)
    except (TypeError, ValueError):
        return None
    pts = [_xy(v) for v in p.flattening(ctx.flatten_distance)]
    if len(pts) < 2:
        return None
    return CurveGeometry(curve_type=curve_type, approximation=pts, closed=p.is_closed)


def _base_element(
    e: DXFGraphic, ctx: ExtractionContext, geom: Any, element_id: str, scope: BlockScope | None
) -> DrawingElement:
    layer = e.dxf.get("layer", "0")
    attrs: dict[str, Any] = {}
    if scope is not None and layer == "0":
        attrs["inherited_layer_from_insert"] = True
        layer = scope.insert_layer
    processing = ProcessingInfo()
    if scope is not None:
        processing.transformed = True
        processing.block_path = list(scope.path)
        processing.insert_handle = scope.insert_handle
        processing.transform = scope.transform
    el = DrawingElement(
        id=element_id,
        source_format=SourceFormat.DXF,
        source_file=ctx.file_id,
        entity_type=e.dxftype(),
        geometry=geom,
        layer=layer,
        layout=ctx.layout,
        handle=None if scope is not None else e.dxf.get("handle"),
        coordinate_space=CoordinateSpace.DXF_WCS if ctx.layout == "Model" else CoordinateSpace.DXF_PAPER,
        units=ctx.units,
        style=_style(e),
        attributes=attrs,
        processing=processing,
    )
    return el


def _finish(el: DrawingElement, ctx: ExtractionContext) -> None:
    if el.bbox is None:
        el.bbox = compute_bbox(el)
    ctx.add(el)


def _approx(el: DrawingElement, note: str) -> None:
    el.processing.approximated = True
    el.processing.approximation_note = note


def convert_entity(
    e: DXFGraphic, ctx: ExtractionContext, element_id: str, scope: BlockScope | None = None
) -> None:
    """Convert one entity (recursing into block references)."""
    t = e.dxftype()
    try:
        if t == "INSERT":
            _convert_insert(e, ctx, element_id, scope)
            return
        if t == "LINE":
            s, en = e.dxf.start, e.dxf.end
            el = _base_element(e, ctx, LineGeometry(start=_xy(s), end=_xy(en)), element_id, scope)
            if abs(s.z) > 1e-12 or abs(en.z) > 1e-12:
                el.attributes["z"] = [float(s.z), float(en.z)]
                if not math.isclose(s.z, en.z, abs_tol=1e-9):
                    _approx(el, "3D line projected onto the WCS XY plane")
            _finish(el, ctx)
        elif t == "POINT":
            el = _base_element(e, ctx, PointGeometry(position=_xy(e.dxf.location)), element_id, scope)
            _finish(el, ctx)
        elif t in ("CIRCLE", "ARC"):
            _convert_circle_arc(e, ctx, element_id, scope)
        elif t == "LWPOLYLINE":
            _convert_lwpolyline(e, ctx, element_id, scope)
        elif t == "POLYLINE":
            _convert_polyline(e, ctx, element_id, scope)
        elif t in ("TEXT", "ATTRIB", "ATTDEF"):
            _convert_text(e, ctx, element_id, scope)
        elif t == "MTEXT":
            _convert_mtext(e, ctx, element_id, scope)
        elif t in ("ELLIPSE", "SPLINE"):
            if t == "ELLIPSE":
                size = 2 * Vec3(e.dxf.major_axis).magnitude
            else:
                cps = list(e.control_points) or list(e.fit_points)
                size = max((Vec3(a).distance(Vec3(b)) for a in cps[:1] for b in cps), default=0.0)
            dist = _flatten_distance(ctx, size)
            pts = [_xy(v) for v in e.flattening(dist)]
            closed = t == "ELLIPSE" and math.isclose(
                (e.dxf.end_param - e.dxf.start_param) % (2 * math.pi), 0.0, abs_tol=1e-9
            )
            if t == "SPLINE":
                closed = bool(e.closed)
            geom = CurveGeometry(curve_type=t.lower(), approximation=pts, closed=closed)
            el = _base_element(e, ctx, geom, element_id, scope)
            _approx(el, f"{t} flattened (max deviation {dist:g} drawing units)")
            _finish(el, ctx)
        elif t == "HATCH":
            _convert_hatch(e, ctx, element_id, scope)
        elif t == "DIMENSION":
            geom = convert_dimension(e)
            el = _base_element(e, ctx, geom, element_id, scope)
            el.attributes["dimstyle"] = e.dxf.get("dimstyle")
            el.attributes["geometry_block"] = e.dxf.get("geometry")
            _finish(el, ctx)
        elif t in ("SOLID", "TRACE", "3DFACE"):
            pts = [_xy(e.dxf.get(f"vtx{i}")) for i in range(4) if e.dxf.hasattr(f"vtx{i}")]
            # SOLID/TRACE vertex order is 0,1,3,2
            if t in ("SOLID", "TRACE") and len(pts) == 4:
                pts = [pts[0], pts[1], pts[3], pts[2]]
            geom = PolylineGeometry(vertices=pts, closed=True)
            _finish(_base_element(e, ctx, geom, element_id, scope), ctx)
        else:
            ctx.diagnostics.add_unsupported(t)
    except ElementLimitReached:
        raise
    except Exception as exc:  # one bad entity must not abort the whole drawing
        ctx.diagnostics.add_unsupported(f"{t}:conversion_error")
        if len(ctx.diagnostics.warnings) < 50:
            ctx.diagnostics.warnings.append(f"Could not convert {t} {element_id}: {type(exc).__name__}")


def _convert_circle_arc(
    e: DXFGraphic, ctx: ExtractionContext, element_id: str, scope: BlockScope | None
) -> None:
    t = e.dxftype()
    orient = _is_z_parallel(e.dxf.get("extrusion", Z_AXIS))
    if orient == 0:
        geom = _projected_curve(e, ctx, t.lower(), "")
        if geom is None:
            ctx.diagnostics.add_unsupported(f"{t}:degenerate")
            return
        el = _base_element(e, ctx, geom, element_id, scope)
        _approx(el, f"{t} in a tilted OCS projected onto the WCS XY plane")
        _finish(el, ctx)
        return
    center = _xy(e.ocs().to_wcs(e.dxf.center))
    r = float(e.dxf.radius)
    if t == "CIRCLE":
        el = _base_element(e, ctx, CircleGeometry(center=center, radius=r), element_id, scope)
    else:
        sp, ep = _xy(e.start_point), _xy(e.end_point)
        if orient == -1:  # mirrored OCS: CCW in OCS is CW in WCS -> swap to keep CCW convention
            sp, ep = ep, sp
        sa = math.degrees(math.atan2(sp[1] - center[1], sp[0] - center[0])) % 360
        ea = math.degrees(math.atan2(ep[1] - center[1], ep[0] - center[0])) % 360
        el = _base_element(
            e,
            ctx,
            ArcGeometry(center=center, radius=r, start_angle=sa, end_angle=ea, start_point=sp, end_point=ep),
            element_id,
            scope,
        )
    if orient == -1:
        el.attributes["ocs_extrusion"] = [0.0, 0.0, -1.0]
    _finish(el, ctx)


def _polyline_geom(
    vertices: list[tuple[float, float]], bulges: list[float], closed: bool, mirrored: bool
) -> PolylineGeometry:
    if mirrored:
        bulges = [-b for b in bulges]
    has_bulge = any(abs(b) > 1e-12 for b in bulges)
    return PolylineGeometry(
        vertices=vertices,
        closed=closed,
        bulges=bulges if has_bulge else None,
        approximation=flatten_bulged_polyline(vertices, bulges, closed) if has_bulge else None,
    )


def _convert_lwpolyline(
    e: DXFGraphic, ctx: ExtractionContext, element_id: str, scope: BlockScope | None
) -> None:
    orient = _is_z_parallel(e.dxf.get("extrusion", Z_AXIS))
    if orient == 0:
        geom = _projected_curve(e, ctx, "lwpolyline", "")
        if geom is None:
            ctx.diagnostics.add_unsupported("LWPOLYLINE:degenerate")
            return
        el = _base_element(e, ctx, geom, element_id, scope)
        _approx(el, "LWPOLYLINE in a tilted OCS projected onto the WCS XY plane")
        _finish(el, ctx)
        return
    vertices = [_xy(v) for v in e.vertices_in_wcs()]
    bulges = [float(b) for *_, b in e.get_points("xyb")]
    geom = _polyline_geom(vertices, bulges, bool(e.closed), orient == -1)
    el = _base_element(e, ctx, geom, element_id, scope)
    if e.dxf.get("elevation", 0):
        el.attributes["elevation"] = float(e.dxf.elevation)
    if e.dxf.hasattr("const_width"):
        el.attributes["const_width"] = float(e.dxf.const_width)
    _finish(el, ctx)


def _convert_polyline(
    e: DXFGraphic, ctx: ExtractionContext, element_id: str, scope: BlockScope | None
) -> None:
    if e.is_poly_face_mesh or e.is_polygon_mesh:
        ctx.diagnostics.add_unsupported("POLYLINE:mesh")
        return
    if e.is_2d_polyline:
        orient = _is_z_parallel(e.dxf.get("extrusion", Z_AXIS))
        if orient == 0:
            geom = _projected_curve(e, ctx, "polyline2d", "")
            if geom is None:
                return
            el = _base_element(e, ctx, geom, element_id, scope)
            _approx(el, "2D POLYLINE in a tilted OCS projected onto the WCS XY plane")
            _finish(el, ctx)
            return
        ocs = e.ocs()
        vertices = [_xy(ocs.to_wcs(v.dxf.location)) for v in e.vertices]
        bulges = [float(v.dxf.get("bulge", 0.0)) for v in e.vertices]
        el = _base_element(
            e, ctx, _polyline_geom(vertices, bulges, bool(e.is_closed), orient == -1), element_id, scope
        )
        if any(v.dxf.flags & 1 for v in e.vertices):
            _approx(el, "Curve-fit vertices present; fitted vertices used as-is")
        _finish(el, ctx)
    else:  # 3D polyline, WCS vertices
        locs = [v.dxf.location for v in e.vertices]
        vertices = [_xy(p) for p in locs]
        el = _base_element(
            e, ctx, PolylineGeometry(vertices=vertices, closed=bool(e.is_closed)), element_id, scope
        )
        zs = [float(p.z) for p in locs]
        if zs and (max(zs) - min(zs)) > 1e-9:
            el.attributes["z_range"] = [min(zs), max(zs)]
            _approx(el, "3D polyline projected onto the WCS XY plane (lengths are planimetric)")
        _finish(el, ctx)


def _text_bbox(
    insert: tuple[float, float], text: str, height: float, rotation_deg: float, lines: int = 1
) -> BBox:
    """Estimated box (no font metrics); flagged as estimated in attributes."""
    longest = max((len(s) for s in text.split("\n")), default=0)
    w, h = longest * height * TEXT_WIDTH_FACTOR, height * max(1, lines) * 1.25
    r = math.radians(rotation_deg)
    c, s = math.cos(r), math.sin(r)
    corners = [(0, 0), (w, 0), (w, h), (0, h)]
    pts = [(insert[0] + x * c - y * s, insert[1] + x * s + y * c) for x, y in corners]
    return BBox.from_points(pts)


def _convert_text(e: DXFGraphic, ctx: ExtractionContext, element_id: str, scope: BlockScope | None) -> None:
    t = e.dxftype()
    text = e.plain_text() if hasattr(e, "plain_text") else e.dxf.get("text", "")
    insert = _xy(e.ocs().to_wcs(e.dxf.get("insert", Vec3())))
    height = float(e.dxf.get("height", 1.0))
    rotation = float(e.dxf.get("rotation", 0.0))
    geom = TextGeometry(text=text, insert=insert, height=height, rotation=rotation)
    geom.bbox = _text_bbox(insert, text, height, rotation)
    el = _base_element(e, ctx, geom, element_id, scope)
    el.style.font_size = height
    el.style.font = e.dxf.get("style")
    el.bbox = geom.bbox
    el.attributes["bbox_estimated"] = True
    if t in ("ATTRIB", "ATTDEF"):
        el.attributes["tag"] = e.dxf.get("tag")
    _finish(el, ctx)


def _convert_mtext(e: DXFGraphic, ctx: ExtractionContext, element_id: str, scope: BlockScope | None) -> None:
    text = e.plain_text()
    insert = _xy(e.dxf.get("insert", Vec3()))
    height = float(e.dxf.get("char_height", 1.0))
    rotation = float(e.get_rotation())
    geom = TextGeometry(text=text, insert=insert, height=height, rotation=rotation)
    lines = text.count("\n") + 1
    # MTEXT insert is the attachment point (default top-left); estimate box downward from top-left.
    bb = _text_bbox(insert, text, height, rotation, lines)
    geom.bbox = BBox(min_x=bb.min_x, min_y=bb.min_y - bb.height, max_x=bb.max_x, max_y=bb.max_y - bb.height)
    el = _base_element(e, ctx, geom, element_id, scope)
    el.style.font_size = height
    el.style.font = e.dxf.get("style")
    el.bbox = geom.bbox
    el.attributes.update({"bbox_estimated": True, "attachment_point": e.dxf.get("attachment_point")})
    _finish(el, ctx)


def _convert_hatch(e: DXFGraphic, ctx: ExtractionContext, element_id: str, scope: BlockScope | None) -> None:
    paths = list(ezdxf.path.from_hatch(e))
    if not paths:
        ctx.diagnostics.add_unsupported("HATCH:empty")
        return
    for i, p in enumerate(paths):
        pts = [_xy(v) for v in p.flattening(ctx.flatten_distance)]
        if len(pts) < 3:
            continue
        geom = CurveGeometry(curve_type="hatch_boundary", approximation=pts, closed=True)
        el = _base_element(e, ctx, geom, f"{element_id}.b{i}", scope)
        el.attributes.update(
            {
                "pattern": e.dxf.get("pattern_name"),
                "solid_fill": bool(e.dxf.get("solid_fill", 0)),
                "boundary_index": i,
            }
        )
        if p.has_curves:
            _approx(el, "Curved hatch boundary flattened")
        _finish(el, ctx)


def _convert_insert(e: DXFGraphic, ctx: ExtractionContext, element_id: str, scope: BlockScope | None) -> None:
    name = e.dxf.name
    parent_path = scope.path if scope else []
    if name in parent_path:
        ctx.diagnostics.warnings.append(
            f"Cyclic block reference detected: {' > '.join([*parent_path, name])}"
        )
        ctx.diagnostics.add_unsupported("INSERT:cyclic")
        return
    if len(parent_path) >= ctx.max_depth:
        ctx.diagnostics.add_unsupported("INSERT:max_depth_exceeded")
        return
    # Attributes attached to the INSERT are already in WCS.
    for ai, attrib in enumerate(getattr(e, "attribs", [])):
        convert_entity(attrib, ctx, f"{element_id}.a{ai}", scope)
    if not ctx.expand_blocks:
        return
    if e.doc is not None and name not in e.doc.blocks:
        ctx.diagnostics.warnings.append(f"INSERT references missing block '{name}'")
        return
    top_handle = scope.insert_handle if scope else e.dxf.get("handle", element_id)
    inserts: Iterable[DXFGraphic] = e.multi_insert() if e.mcount > 1 else [e]
    for mi, ins in enumerate(inserts):
        m = ins.matrix44()
        transform = [[m[0, 0], m[1, 0], m[3, 0]], [m[0, 1], m[1, 1], m[3, 1]], [0.0, 0.0, 1.0]]
        child_scope = BlockScope(
            path=[*parent_path, name],
            insert_handle=top_handle,
            insert_layer=_effective_insert_layer(ins.dxf.get("layer", "0"), scope),
            transform=[[float(v) for v in row] for row in transform],
        )
        prefix = f"{element_id}.m{mi}" if e.mcount > 1 else element_id
        for ci, child in enumerate(_safe_virtual_entities(ins, ctx)):
            convert_entity(child, ctx, f"{prefix}/{ci}", child_scope)


def _effective_insert_layer(layer: str, scope: BlockScope | None) -> str:
    """Layer-0 entities inside a block take the layer of the (effective) INSERT that places them."""
    if scope is not None and layer == "0":
        return scope.insert_layer
    return layer


def _safe_virtual_entities(ins: DXFGraphic, ctx: ExtractionContext) -> Iterator[DXFGraphic]:
    try:
        yield from ins.virtual_entities()
    except Exception as exc:  # ezdxf raises on non-uniform scaling of some entity types etc.
        ctx.diagnostics.add_unsupported("INSERT:expansion_error")
        if len(ctx.diagnostics.warnings) < 50:
            ctx.diagnostics.warnings.append(f"Could not expand block '{ins.dxf.name}': {type(exc).__name__}")
