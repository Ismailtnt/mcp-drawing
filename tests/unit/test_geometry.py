from __future__ import annotations

import math

import pytest

from drawing_assistant.drawing_core.geometry.adapters import (
    bulge_segment_length,
    bulge_segment_points,
    compute_bbox,
    to_shapely,
)
from drawing_assistant.drawing_core.geometry.calibration import (
    CalibrationError,
    calibrate_declared_units,
    calibrate_known_distance,
    calibrate_scale_ratio,
)
from drawing_assistant.drawing_core.geometry.measurements import (
    RawMeasurement,
    apply_calibration,
    distance,
    polygon_area,
    polyline_length,
    raw_measurements,
)
from drawing_assistant.drawing_core.geometry.spatial_analysis import (
    SpatialIndex,
    classify_relation,
    filter_by_bbox,
    point_in_polygon,
)
from drawing_assistant.drawing_core.geometry.transformations import Affine2D, pdf_to_pixel_transform
from drawing_assistant.drawing_core.geometry.unified_model import (
    ArcGeometry,
    BBox,
    CircleGeometry,
    CoordinateSpace,
    DrawingElement,
    LineGeometry,
    PolygonGeometry,
    PolylineGeometry,
    SourceFormat,
    Unit,
    convert_length,
)


def el(eid: str, geom, units: Unit = Unit.MM) -> DrawingElement:
    e = DrawingElement(
        id=eid,
        source_format=SourceFormat.DXF,
        source_file="t/x.dxf",
        entity_type="TEST",
        geometry=geom,
        coordinate_space=CoordinateSpace.DXF_WCS,
        units=units,
    )
    e.bbox = compute_bbox(e)
    return e


SQUARE = el("sq", PolygonGeometry(exterior=[(0, 0), (10, 0), (10, 10), (0, 10)]))
DIAG = el("diag", LineGeometry(start=(-5, -5), end=(15, 15)))
FAR = el("far", LineGeometry(start=(100, 100), end=(110, 100)))
CIRCLE = el("c", CircleGeometry(center=(5, 5), radius=2))


class TestPrimitives:
    def test_distance(self):
        assert distance((0, 0), (3, 4)) == 5

    def test_polyline_length_open_and_closed(self):
        pts = [(0, 0), (10, 0), (10, 10)]
        assert polyline_length(pts) == 20
        assert polyline_length(pts, closed=True) == pytest.approx(20 + math.sqrt(200))

    def test_polygon_area_orientation_independent(self):
        assert polygon_area([(0, 0), (4, 0), (4, 3), (0, 3)]) == 12
        assert polygon_area([(0, 0), (0, 3), (4, 3), (4, 0)]) == 12

    def test_bulge_semicircle_length_exact(self):
        assert bulge_segment_length((0, 0), (2, 0), 1.0) == pytest.approx(math.pi)
        assert bulge_segment_length((0, 0), (2, 0), 0.0) == 2

    def test_bulge_direction(self):
        ccw = bulge_segment_points((0, 0), (2, 0), 1.0)
        cw = bulge_segment_points((0, 0), (2, 0), -1.0)
        assert min(p[1] for p in ccw) == pytest.approx(-1.0, abs=1e-6)  # CCW travel bulges to the right
        assert max(p[1] for p in cw) == pytest.approx(1.0, abs=1e-6)

    def test_unit_conversion(self):
        assert convert_length(1000, Unit.MM, Unit.M) == pytest.approx(1)
        assert convert_length(72, Unit.PT, Unit.INCH) == pytest.approx(1)
        with pytest.raises(ValueError):
            convert_length(1, Unit.UNITLESS, Unit.M)


class TestElementMeasurements:
    def test_polygon_area_perimeter(self):
        q = {m.quantity: m for m in raw_measurements(SQUARE)}
        assert q["area"].value == 100 and q["area"].exact
        assert q["perimeter"].value == 40

    def test_circle(self):
        q = {m.quantity: m.value for m in raw_measurements(CIRCLE)}
        assert q["circumference"] == pytest.approx(4 * math.pi)
        assert q["area"] == pytest.approx(4 * math.pi)
        assert q["radius"] == 2

    def test_arc_length(self):
        a = el(
            "a",
            ArcGeometry(
                center=(0, 0), radius=2, start_angle=0, end_angle=90, start_point=(2, 0), end_point=(0, 2)
            ),
        )
        q = {m.quantity: m.value for m in raw_measurements(a)}
        assert q["length"] == pytest.approx(math.pi)

    def test_arc_wrapping_through_zero(self):
        a = el(
            "a",
            ArcGeometry(
                center=(0, 0), radius=1, start_angle=270, end_angle=90, start_point=(0, -1), end_point=(0, 1)
            ),
        )
        q = {m.quantity: m.value for m in raw_measurements(a)}
        assert q["length"] == pytest.approx(math.pi)

    def test_bulged_polyline_length(self):
        p = el("p", PolylineGeometry(vertices=[(0, 0), (2, 0)], bulges=[1.0, 0.0]))
        q = {m.quantity: m for m in raw_measurements(p)}
        assert q["length"].value == pytest.approx(math.pi)


class TestCalibration:
    def test_known_distance_single(self):
        cal = calibrate_known_distance("f", [(100.0, 5.0, Unit.M, None)], Unit.UNITLESS, Unit.M)
        assert cal.scale == pytest.approx(0.05)
        assert cal.consistent and not cal.exact

    def test_known_distance_multiple_consistent(self):
        cal = calibrate_known_distance(
            "f",
            [(100.0, 5.0, Unit.M, "a"), (200.0, 10010.0, Unit.MM, "b")],
            Unit.UNITLESS,
            Unit.M,
            tolerance=0.01,
        )
        assert cal.consistent
        assert cal.max_relative_deviation < 0.01

    def test_known_distance_inconsistent_not_applied(self):
        cal = calibrate_known_distance(
            "f", [(100.0, 5.0, Unit.M, None), (100.0, 6.0, Unit.M, None)], Unit.UNITLESS, Unit.M
        )
        assert not cal.consistent
        m = apply_calibration(RawMeasurement(quantity="length", value=10, exact=True), Unit.UNITLESS, cal, [])
        assert m.status == "uncalibrated" and m.unit == "unitless"

    def test_scale_ratio_pdf(self):
        cal = calibrate_scale_ratio("f", 100, Unit.PT, Unit.M)
        # 72 pt = 1 inch on paper = 2.54 m at 1:100
        assert cal.to_real(72)[0] == pytest.approx(2.54)

    def test_scale_ratio_requires_physical_units(self):
        with pytest.raises(CalibrationError):
            calibrate_scale_ratio("f", 100, Unit.UNITLESS)

    def test_declared_units(self):
        cal = calibrate_declared_units("f", Unit.MM, Unit.M)
        assert cal.to_real(2500)[0] == pytest.approx(2.5)
        with pytest.raises(CalibrationError):
            calibrate_declared_units("f", Unit.UNITLESS)

    def test_invalid_reference(self):
        with pytest.raises(Exception):
            calibrate_known_distance("f", [(0.0, 1.0, Unit.M, None)], Unit.UNITLESS)

    def test_area_scales_quadratically(self):
        cal = calibrate_declared_units("f", Unit.MM, Unit.M)
        m = apply_calibration(RawMeasurement(quantity="area", value=1_000_000, exact=True), Unit.MM, cal, [])
        assert m.value == pytest.approx(1.0) and m.unit == "m^2" and m.status == "exact"

    def test_uncalibrated_reports_drawing_units(self):
        m = apply_calibration(RawMeasurement(quantity="length", value=3, exact=True), Unit.PT, None, ["x"])
        assert m.status == "uncalibrated" and m.unit == "pt" and m.value == 3


class TestSpatial:
    def test_intersection_detected_once(self):
        idx = SpatialIndex([SQUARE, DIAG, FAR])
        res = list(idx.intersections())
        assert len(res) == 1
        assert {res[0].element_a, res[0].element_b} == {"sq", "diag"}
        assert res[0].overlap_length == pytest.approx(math.sqrt(200))

    def test_intersections_with_candidates(self):
        idx = SpatialIndex([SQUARE, DIAG, FAR, CIRCLE])
        res = list(idx.intersections(["c"]))
        assert {frozenset((r.element_a, r.element_b)) for r in res} == {
            frozenset(("c", "sq")),
            frozenset(("c", "diag")),
        }

    def test_point_in_polygon(self):
        assert point_in_polygon((5, 5), SQUARE) is True
        assert point_in_polygon((50, 5), SQUARE) is False
        assert point_in_polygon((0, 5), SQUARE) is True  # boundary counts as covered
        assert point_in_polygon((1, 1), DIAG) is None

    def test_nearest(self):
        idx = SpatialIndex([SQUARE, DIAG, FAR])
        res = idx.nearest((100, 101), limit=2)
        assert res[0].element_id == "far" and res[0].distance == pytest.approx(1)

    def test_nearest_max_distance(self):
        idx = SpatialIndex([SQUARE, DIAG, FAR])
        assert [r.element_id for r in idx.nearest((50, 50), max_distance=5)] == []

    def test_relationship(self):
        idx = SpatialIndex([SQUARE, CIRCLE, FAR])
        assert idx.relationship("sq", "c").relation == "contains"
        r = idx.relationship("sq", "far")
        assert r.relation == "disjoint" and r.distance == pytest.approx(math.dist((10, 10), (100, 100)))
        assert r.exact is True  # line and polygon are exact in Shapely
        assert idx.relationship("sq", "c").exact is False  # circle is approximated in Shapely

    def test_classify(self):
        assert classify_relation(to_shapely(SQUARE), to_shapely(DIAG)) == "crosses"

    def test_bbox_filter_and_query(self):
        b = BBox(min_x=-1, min_y=-1, max_x=11, max_y=11)
        assert {e.id for e in filter_by_bbox([SQUARE, DIAG, FAR], b, "within")} == {"sq"}
        idx = SpatialIndex([SQUARE, DIAG, FAR])
        assert {e.id for e in idx.query_bbox(b)} == {"sq", "diag"}
        assert {e.id for e in idx.query_bbox(b, "within")} == {"sq"}


class TestTransforms:
    def test_compose_and_inverse(self):
        t = Affine2D.rotation(90).then(Affine2D.translation(10, 0))
        x, y = t.apply((1, 0))
        assert (x, y) == pytest.approx((10, 1))
        assert t.inverse().apply((x, y)) == pytest.approx((1, 0))
        assert Affine2D.scale(2).then(Affine2D.rotation(30)).uniform_scale == pytest.approx(2)
        assert Affine2D.scale(2, 3).uniform_scale is None

    def test_pdf_to_pixel_rotated(self):
        # PyMuPDF rotation_matrix for a 400x200 page rotated 90 deg
        t = pdf_to_pixel_transform((0.0, 1.0, -1.0, 0.0, 200.0, 0.0), dpi=144)
        assert t.apply((10, 20)) == pytest.approx((360, 20))
