"""Application service layer: the single entry point the MCP tools (or any other UI) use.

Responsibilities:
* resolve and validate files for a principal (path confinement + authorization);
* load documents through a bounded LRU cache keyed by file identity (path, mtime, size);
* filtering, pagination and compact summaries of elements;
* calibrations stored per principal and file (isolated between users);
* measurement and spatial analysis orchestration.

All methods are synchronous and CPU-bound; callers run them through
``security.limits.JobLimiter`` to enforce timeouts and concurrency.
"""

from __future__ import annotations

import threading
from collections import Counter, OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, Field

from ..config import Settings
from ..drawing_core.dxf import block_extractor
from ..drawing_core.dxf.processor import extract_dxf, inspect_dxf, load_dxf
from ..drawing_core.geometry.calibration import (
    Calibration,
    CalibrationError,
    calibrate_declared_units,
    calibrate_known_distance,
    calibrate_scale_ratio,
)
from ..drawing_core.geometry.measurements import (
    Measurement,
    RawMeasurement,
    apply_calibration,
    raw_measurements,
)
from ..drawing_core.geometry.measurements import distance as point_distance
from ..drawing_core.geometry.spatial_analysis import SpatialIndex
from ..drawing_core.geometry.unified_model import (
    BBox,
    DrawingDocument,
    DrawingElement,
    Point2D,
    SourceFormat,
    TextGeometry,
    Unit,
)
from ..drawing_core.pdf.processor import extract_pdf, inspect_pdf
from ..security.authorization import Principal
from ..security.file_validator import validate_input_file
from ..security.path_manager import PathManager, ResolvedFile

T = TypeVar("T")


class ServiceError(ValueError):
    """Client-safe error raised by the service layer."""


class ElementFilter(BaseModel):
    kinds: list[str] | None = (
        None  # line, polyline, polygon, circle, arc, bezier, curve, text, dimension, point
    )
    entity_types: list[str] | None = None  # LINE, LWPOLYLINE, re, c, text_span, ...
    layers: list[str] | None = None
    pages: list[int] | None = None
    bbox: BBox | None = None
    bbox_mode: Literal["intersects", "within"] = "intersects"
    text_contains: str | None = None
    include_block_contents: bool = True


class ElementPage(BaseModel):
    total_matching: int
    offset: int
    returned: int
    has_more: bool
    next_offset: int | None
    elements: list[dict[str, Any]]


@dataclass
class _CacheKey:
    path: str
    mtime_ns: int
    size: int
    variant: Hashable

    def as_tuple(self) -> tuple[Any, ...]:
        return (self.path, self.mtime_ns, self.size, self.variant)


class _LRU:
    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        self._data: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
        self._lock = threading.Lock()

    def get_or_create(self, key: tuple[Any, ...], factory: Callable[[], T]) -> T:
        if self.capacity <= 0:
            return factory()
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
                return self._data[key]  # type: ignore[no-any-return]
        value = factory()  # compute outside the lock
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self.capacity:
                self._data.popitem(last=False)
        return value


def _r(v: float, nd: int = 4) -> float:
    return round(float(v), nd)


def summarize_element(
    el: DrawingElement, include_geometry: bool = False, text_limit: int = 200
) -> dict[str, Any]:
    """Compact representation for AI consumption."""
    out: dict[str, Any] = {
        "id": el.id,
        "entity_type": el.entity_type,
        "kind": el.kind,
    }
    if el.layer is not None:
        out["layer"] = el.layer
    if el.page is not None:
        out["page"] = el.page
    if el.handle:
        out["handle"] = el.handle
    if el.bbox is not None:
        b = el.bbox
        out["bbox"] = [_r(b.min_x), _r(b.min_y), _r(b.max_x), _r(b.max_y)]
    g = el.geometry
    if isinstance(g, TextGeometry):
        out["text"] = g.text if len(g.text) <= text_limit else g.text[:text_limit] + "…"
        if g.height:
            out["text_height"] = _r(g.height)
    else:
        for m in raw_measurements(el):
            if m.quantity in ("length", "perimeter", "area", "radius", "distance"):
                out[m.quantity] = _r(m.value)
    if el.processing.block_path:
        out["block_path"] = el.processing.block_path
    if el.processing.approximated:
        out["approximated"] = True
    if include_geometry:
        out["geometry"] = g.model_dump(mode="json")
        out["coordinate_space"] = el.coordinate_space.value
        out["units"] = el.units.value
        if el.attributes:
            out["attributes"] = el.attributes
    return out


class DrawingService:
    def __init__(self, settings: Settings, paths: PathManager) -> None:
        self.settings = settings
        self.paths = paths
        self._docs = _LRU(settings.document_cache_size)
        self._indexes = _LRU(settings.document_cache_size * 2)
        self._calibrations: dict[str, OrderedDict[str, Calibration]] = {}
        self._cal_lock = threading.Lock()
        self.max_calibrations_per_principal = 200

    # ------------------------------------------------------------------ files
    def resolve(
        self, principal: Principal, file_id: str, expected: SourceFormat | None = None
    ) -> ResolvedFile:
        rf = self.paths.resolve_input(file_id, set(principal.roots) if principal.roots is not None else None)
        fmt = validate_input_file(rf.path, self.settings.max_file_size_bytes)
        if expected is not None and fmt != expected.value:
            raise ServiceError(f"Expected a {expected.value.upper()} file but got a {fmt.upper()} file")
        return rf

    def list_files(
        self, principal: Principal, fmt: str | None, limit: int
    ) -> tuple[list[dict[str, Any]], bool]:
        exts = {f".{fmt}"} if fmt else None
        files, truncated = self.paths.list_files(
            set(principal.roots) if principal.roots is not None else None, exts, limit
        )
        return [
            {"file_id": fid, "format": fid.rsplit(".", 1)[-1].lower(), "size_bytes": size}
            for fid, size, _ in files
        ], truncated

    def _key(self, rf: ResolvedFile, variant: Hashable) -> tuple[Any, ...]:
        st = rf.path.stat()
        return _CacheKey(str(rf.path), st.st_mtime_ns, st.st_size, variant).as_tuple()

    # ------------------------------------------------------------------ loading
    def inspect(self, rf: ResolvedFile) -> DrawingDocument:
        if rf.path.suffix.lower() == ".pdf":
            return self._docs.get_or_create(
                self._key(rf, "inspect"),
                lambda: inspect_pdf(rf.path, rf.file_id, self.settings.max_pdf_pages),
            )
        return self._docs.get_or_create(self._key(rf, "inspect"), lambda: inspect_dxf(rf.path, rf.file_id))

    def document(self, rf: ResolvedFile, include_paperspace: bool = False) -> DrawingDocument:
        """Full extraction (all pages / model space with expanded blocks), cached."""
        cap = self.settings.max_elements_per_document
        if rf.path.suffix.lower() == ".pdf":
            return self._docs.get_or_create(
                self._key(rf, "full"),
                lambda: extract_pdf(rf.path, rf.file_id, self.settings.max_pdf_pages, max_elements=cap),
            )
        return self._docs.get_or_create(
            self._key(rf, ("full", include_paperspace)),
            lambda: extract_dxf(
                rf.path,
                rf.file_id,
                include_paperspace=include_paperspace,
                max_elements=cap,
                max_block_depth=self.settings.max_block_nesting_depth,
            ),
        )

    def spatial_index(self, rf: ResolvedFile, page: int | None) -> SpatialIndex:
        doc = self.document(rf)
        if doc.source_format == SourceFormat.PDF and page is None:
            raise ServiceError(
                "A page number is required for spatial analysis of PDFs (each page is its own space)"
            )

        def build() -> SpatialIndex:
            if doc.source_format == SourceFormat.PDF:
                return SpatialIndex(e for e in doc.elements if e.page == page)
            return SpatialIndex(e for e in doc.elements if e.layout in (None, "Model"))

        return self._indexes.get_or_create(self._key(rf, ("index", page)), build)

    def dxf_blocks(
        self, rf: ResolvedFile
    ) -> tuple[list[block_extractor.BlockInfo], list[block_extractor.BlockReference]]:
        def build() -> tuple[list[block_extractor.BlockInfo], list[block_extractor.BlockReference]]:
            doc, _ = load_dxf(rf.path)
            return block_extractor.extract_block_definitions(doc), block_extractor.extract_block_references(
                doc
            )

        return self._docs.get_or_create(self._key(rf, "blocks"), build)

    # ------------------------------------------------------------------ queries
    @staticmethod
    def filter_elements(doc: DrawingDocument, f: ElementFilter) -> list[DrawingElement]:
        kinds = {k.lower() for k in f.kinds} if f.kinds else None
        etypes = {t.upper() for t in f.entity_types} if f.entity_types else None
        layers = set(f.layers) if f.layers else None
        pages = set(f.pages) if f.pages else None
        needle = f.text_contains.casefold() if f.text_contains else None
        out = []
        for el in doc.elements:
            if kinds and el.kind not in kinds:
                continue
            if etypes and el.entity_type.upper() not in etypes:
                continue
            if layers and el.layer not in layers:
                continue
            if pages and el.page not in pages:
                continue
            if not f.include_block_contents and el.processing.block_path:
                continue
            if needle is not None and (
                not isinstance(el.geometry, TextGeometry) or needle not in el.geometry.text.casefold()
            ):
                continue
            if f.bbox is not None:
                if el.bbox is None:
                    continue
                if f.bbox_mode == "intersects" and not f.bbox.intersects(el.bbox):
                    continue
                if f.bbox_mode == "within" and not f.bbox.contains_bbox(el.bbox):
                    continue
            out.append(el)
        return out

    def page_elements(
        self, elements: list[DrawingElement], offset: int, limit: int, include_geometry: bool
    ) -> ElementPage:
        total = len(elements)
        offset = max(0, offset)
        chunk = elements[offset : offset + limit]
        nxt = offset + len(chunk)
        return ElementPage(
            total_matching=total,
            offset=offset,
            returned=len(chunk),
            has_more=nxt < total,
            next_offset=nxt if nxt < total else None,
            elements=[summarize_element(e, include_geometry) for e in chunk],
        )

    def get_element(self, doc: DrawingDocument, element_id: str) -> DrawingElement:
        for el in doc.elements:
            if el.id == element_id:
                return el
        raise ServiceError(f"Element '{element_id}' not found in {doc.file_id}")

    def summary(self, rf: ResolvedFile, principal: Principal, text_samples: int = 20) -> dict[str, Any]:
        doc = self.document(rf)
        kinds = Counter(e.kind for e in doc.elements)
        etypes = Counter(e.entity_type for e in doc.elements)
        texts = [e.geometry.text for e in doc.elements if isinstance(e.geometry, TextGeometry)]
        dims = [e for e in doc.elements if e.kind == "dimension"]
        overrides = sum(1 for d in dims if getattr(d.geometry, "text_override", False))
        cals = [c.summary() for c in self.calibrations_for(principal, rf.file_id)]
        out: dict[str, Any] = {
            "file_id": doc.file_id,
            "format": doc.source_format.value,
            "units": doc.units.value,
            "units_declared": doc.units_declared,
            "coordinate_space": doc.coordinate_space.value,
            "element_count": len(doc.elements),
            "counts_by_kind": dict(kinds),
            "counts_by_entity_type": dict(etypes.most_common(30)),
            "text_count": len(texts),
            "text_samples": [t[:120] for t in texts[:text_samples]],
            "dimension_count": len(dims),
            "dimension_text_overrides": overrides,
            "extents": doc.extents.model_dump() if doc.extents else None,
            "calibrations": cals,
            "real_world_measurements_available": any(c["consistent"] for c in cals),
            "warnings": doc.diagnostics.warnings[:20],
            "unsupported_entities": doc.diagnostics.unsupported,
            "truncated": doc.diagnostics.truncated,
        }
        if doc.source_format == SourceFormat.PDF:
            out["pages"] = [p.model_dump() for p in doc.pages]
        else:
            out["layers"] = [
                {"name": lyr.name, "entities": lyr.entity_count, "on": lyr.is_on, "frozen": lyr.is_frozen}
                for lyr in doc.layers
            ]
            out["metadata"] = {
                k: doc.metadata.get(k) for k in ("dxf_version", "acad_release", "insunits", "layouts")
            }
        return out

    # ------------------------------------------------------------------ calibration
    def _store(self, principal: Principal, cal: Calibration) -> None:
        with self._cal_lock:
            store = self._calibrations.setdefault(principal.key, OrderedDict())
            store[cal.id] = cal
            while len(store) > self.max_calibrations_per_principal:
                store.popitem(last=False)

    def calibrations_for(self, principal: Principal, file_id: str) -> list[Calibration]:
        with self._cal_lock:
            return [c for c in self._calibrations.get(principal.key, {}).values() if c.file_id == file_id]

    def get_calibration(self, principal: Principal, calibration_id: str) -> Calibration:
        with self._cal_lock:
            cal = self._calibrations.get(principal.key, {}).get(calibration_id)
        if cal is None:
            raise ServiceError(f"Calibration '{calibration_id}' not found for this user")
        return cal

    def calibrate(
        self,
        principal: Principal,
        rf: ResolvedFile,
        method: str,
        target_unit: Unit,
        page: int | None = None,
        references: list[tuple[float, float, Unit, str | None]] | None = None,
        scale_ratio: float | None = None,
        tolerance: float = 0.01,
    ) -> Calibration:
        doc = self.inspect(rf)
        is_pdf = doc.source_format == SourceFormat.PDF
        if is_pdf and page is None:
            raise ServiceError("PDF calibrations are per page: provide 'page'")
        if is_pdf and page is not None and not (1 <= page <= len(doc.pages)):
            raise ServiceError(f"Page {page} out of range 1..{len(doc.pages)}")
        try:
            if method == "known_distance":
                if not references:
                    raise ServiceError("known_distance calibration requires at least one reference")
                cal = calibrate_known_distance(
                    rf.file_id, references, doc.units, target_unit, page, tolerance
                )
            elif method == "scale_ratio":
                if scale_ratio is None:
                    raise ServiceError("scale_ratio calibration requires 'scale_ratio' (e.g. 100 for 1:100)")
                cal = calibrate_scale_ratio(rf.file_id, scale_ratio, doc.units, target_unit, page)
            elif method == "declared_units":
                if is_pdf:
                    raise ServiceError(
                        "PDFs have no declared real-world units; use scale_ratio or known_distance"
                    )
                cal = calibrate_declared_units(rf.file_id, doc.units, target_unit)
            else:
                raise ServiceError(f"Unknown calibration method '{method}'")
        except CalibrationError as exc:
            raise ServiceError(str(exc)) from None
        self._store(principal, cal)
        return cal

    def resolve_calibration(
        self, principal: Principal, file_id: str, calibration_id: str | None, page: int | None
    ) -> Calibration | None:
        if calibration_id:
            cal = self.get_calibration(principal, calibration_id)
            if cal.file_id != file_id:
                raise ServiceError("Calibration belongs to a different file")
            if cal.page is not None and page is not None and cal.page != page:
                raise ServiceError(f"Calibration is for page {cal.page}, not page {page}")
            return cal
        # most recent consistent calibration for this file/page
        candidates = [
            c
            for c in self.calibrations_for(principal, file_id)
            if c.consistent and (c.page is None or c.page == page)
        ]
        return candidates[-1] if candidates else None

    # ------------------------------------------------------------------ measurement
    def measure_points(
        self, doc: DrawingDocument, p1: Point2D, p2: Point2D, cal: Calibration | None, target: Unit | None
    ) -> Measurement:
        raw = RawMeasurement(quantity="distance", value=point_distance(p1, p2), exact=True)
        return apply_calibration(raw, doc.units, cal, [], target)

    def measure_between_elements(
        self,
        rf: ResolvedFile,
        doc: DrawingDocument,
        a: str,
        b: str,
        page: int | None,
        cal: Calibration | None,
        target: Unit | None,
    ) -> Measurement:
        idx = self.spatial_index(rf, page)
        try:
            rel = idx.relationship(a, b)
        except KeyError as exc:
            raise ServiceError(str(exc).strip("'\"")) from None
        raw = RawMeasurement(
            quantity="distance",
            value=rel.distance,
            exact=rel.exact,
            note="Minimum distance between the two elements' geometries",
        )
        return apply_calibration(raw, doc.units, cal, [a, b], target)

    def measure_element(
        self, doc: DrawingDocument, element_id: str, cal: Calibration | None, target: Unit | None
    ) -> list[Measurement]:
        el = self.get_element(doc, element_id)
        return [apply_calibration(m, doc.units, cal, [el.id], target) for m in raw_measurements(el)]


class ArtifactInfo(BaseModel):
    artifact_id: str
    format: Literal["png", "json", "csv"]
    size_bytes: int
    sha256: str
    source_file: str
    element_count: int | None = None
    details: dict[str, Any] = Field(default_factory=dict)


def ensure_inside(path: Path, root: Path) -> None:
    if not path.resolve().is_relative_to(root.resolve()):
        raise ServiceError("Refusing to write outside the output directory")
