"""Spatial analysis on unified elements using Shapely STRtree indexing.

All operations are geometric only.  Nothing here infers that a shape is a wall,
door or room; relationships are reported with the exact predicate that holds.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Literal

from pydantic import BaseModel, Field
from shapely import STRtree
from shapely.geometry import Point, box
from shapely.geometry.base import BaseGeometry

from .adapters import is_exact_in_shapely, to_shapely
from .unified_model import BBox, DrawingElement, Point2D

Relation = Literal["equals", "contains", "within", "overlaps", "crosses", "touches", "intersects", "disjoint"]


class Intersection(BaseModel):
    element_a: str
    element_b: str
    relation: Relation
    intersection_type: str  # Point, MultiPoint, LineString, Polygon, ...
    points: list[Point2D] = Field(default_factory=list)  # up to a few representative points
    overlap_length: float | None = None
    overlap_area: float | None = None
    exact: bool


class NearbyElement(BaseModel):
    element_id: str
    distance: float
    exact: bool


class RelationshipResult(BaseModel):
    element_a: str
    element_b: str
    relation: Relation
    distance: float
    intersects: bool
    exact: bool


class SpatialIndex:
    """STRtree over the Shapely views of a set of elements (built once, queried many times)."""

    def __init__(self, elements: Iterable[DrawingElement]) -> None:
        self.elements: list[DrawingElement] = []
        self.geoms: list[BaseGeometry] = []
        self.skipped: int = 0
        for el in elements:
            g = to_shapely(el)
            if g is None or g.is_empty:
                self.skipped += 1
                continue
            self.elements.append(el)
            self.geoms.append(g)
        self.tree = STRtree(self.geoms) if self.geoms else None
        self._pos = {el.id: i for i, el in enumerate(self.elements)}

    def __len__(self) -> int:
        return len(self.elements)

    def geometry_of(self, element_id: str) -> BaseGeometry | None:
        i = self._pos.get(element_id)
        return self.geoms[i] if i is not None else None

    def element(self, element_id: str) -> DrawingElement | None:
        i = self._pos.get(element_id)
        return self.elements[i] if i is not None else None

    # ------------------------------------------------------------------ queries
    def query_bbox(
        self, b: BBox, mode: Literal["intersects", "within"] = "intersects"
    ) -> list[DrawingElement]:
        if self.tree is None:
            return []
        region = box(b.min_x, b.min_y, b.max_x, b.max_y)
        idx = self.tree.query(region, predicate="intersects" if mode == "intersects" else "contains")
        # predicate "contains" evaluates region.contains(geom) -> geom within region
        return [self.elements[i] for i in sorted(idx)]

    def nearest(
        self,
        point: Point2D,
        max_distance: float | None = None,
        limit: int = 10,
        exclude: set[str] | None = None,
    ) -> list[NearbyElement]:
        if self.tree is None:
            return []
        p = Point(point)
        exclude = exclude or set()
        if max_distance is not None:
            idx = self.tree.query(p.buffer(max_distance), predicate="intersects")
        else:
            # take the k nearest by STRtree, expanding until we have enough candidates
            idx = self.tree.query_nearest(p, all_matches=True)
            if len(idx) < limit + len(exclude):
                d = p.distance(self.geoms[int(idx[0])]) if len(idx) else 0.0
                radius = max(d * 2, 1e-9)
                while True:
                    idx = self.tree.query(p.buffer(radius), predicate="intersects")
                    if len(idx) >= limit + len(exclude) or len(idx) == len(self.geoms):
                        break
                    radius *= 2
        res = []
        for i in idx:
            el = self.elements[int(i)]
            if el.id in exclude:
                continue
            d = p.distance(self.geoms[int(i)])
            if max_distance is None or d <= max_distance:
                res.append(NearbyElement(element_id=el.id, distance=d, exact=is_exact_in_shapely(el)))
        res.sort(key=lambda r: (r.distance, r.element_id))
        return res[:limit]

    def intersections(
        self,
        candidates: list[str] | None = None,
        include_touching: bool = True,
    ) -> Iterator[Intersection]:
        """Yield pairwise intersections.  Each unordered pair is reported once."""
        if self.tree is None:
            return
        if candidates is None:
            positions: list[int] = list(range(len(self.elements)))
        else:
            positions = sorted({self._pos[c] for c in candidates if c in self._pos})
        seen: set[tuple[int, int]] = set()
        for pos in positions:
            hits = sorted(int(x) for x in self.tree.query(self.geoms[pos], predicate="intersects"))
            for other in hits:
                if other == pos:
                    continue
                pair = (min(pos, other), max(pos, other))
                if pair in seen:
                    continue
                seen.add(pair)
                i, j = pair
                gi, gj = self.geoms[i], self.geoms[j]
                rel = classify_relation(gi, gj)
                if rel == "disjoint" or (rel == "touches" and not include_touching):
                    continue
                yield _describe_intersection(self.elements[i], gi, self.elements[j], gj, rel)

    def relationship(self, a_id: str, b_id: str) -> RelationshipResult:
        ga, gb = self.geometry_of(a_id), self.geometry_of(b_id)
        if ga is None or gb is None:
            missing = a_id if ga is None else b_id
            raise KeyError(f"Element '{missing}' has no spatial representation")
        a, b = self.element(a_id), self.element(b_id)
        assert a is not None and b is not None
        rel = classify_relation(ga, gb)
        return RelationshipResult(
            element_a=a_id,
            element_b=b_id,
            relation=rel,
            distance=ga.distance(gb),
            intersects=rel != "disjoint",
            exact=is_exact_in_shapely(a) and is_exact_in_shapely(b),
        )


def classify_relation(a: BaseGeometry, b: BaseGeometry) -> Relation:
    if not a.intersects(b):
        return "disjoint"
    if a.equals(b):
        return "equals"
    if a.contains(b):
        return "contains"
    if a.within(b):
        return "within"
    if a.touches(b):
        return "touches"
    if a.overlaps(b):
        return "overlaps"
    if a.crosses(b):
        return "crosses"
    return "intersects"


def _sample_points(g: BaseGeometry, limit: int = 5) -> list[Point2D]:
    if g.is_empty:
        return []
    gt = g.geom_type
    if gt == "Point":
        return [(g.x, g.y)]
    if gt == "MultiPoint":
        return [(p.x, p.y) for p in list(g.geoms)[:limit]]
    rp = g.representative_point()
    return [(rp.x, rp.y)]


def _describe_intersection(
    ea: DrawingElement, ga: BaseGeometry, eb: DrawingElement, gb: BaseGeometry, rel: Relation
) -> Intersection:
    inter = ga.intersection(gb)
    overlap_len = None
    overlap_area = None
    if inter.geom_type in ("LineString", "MultiLineString") or (
        inter.geom_type == "GeometryCollection" and inter.length > 0
    ):
        overlap_len = inter.length
    if inter.area > 0:
        overlap_area = inter.area
    return Intersection(
        element_a=ea.id,
        element_b=eb.id,
        relation=rel,
        intersection_type=inter.geom_type,
        points=_sample_points(inter),
        overlap_length=overlap_len,
        overlap_area=overlap_area,
        exact=is_exact_in_shapely(ea) and is_exact_in_shapely(eb),
    )


def point_in_polygon(point: Point2D, element: DrawingElement) -> bool | None:
    """True/False if the element is areal; None when the element has no area."""
    g = to_shapely(element)
    if g is None or g.area == 0:
        return None
    return bool(g.covers(Point(point)))


def filter_by_bbox(
    elements: Iterable[DrawingElement], b: BBox, mode: Literal["intersects", "within"] = "intersects"
) -> list[DrawingElement]:
    out = []
    for el in elements:
        if el.bbox is None:
            continue
        if (mode == "intersects" and b.intersects(el.bbox)) or (
            mode == "within" and b.contains_bbox(el.bbox)
        ):
            out.append(el)
    return out
