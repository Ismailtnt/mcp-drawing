"""2D affine transformations (3x3 homogeneous matrices) used across the engine."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

import numpy as np

from .unified_model import Point2D


class Affine2D:
    """Immutable 2D affine transform. Points are row vectors: p' = M @ [x, y, 1]."""

    __slots__ = ("m",)

    def __init__(self, matrix: Sequence[Sequence[float]] | np.ndarray | None = None) -> None:
        m = np.identity(3) if matrix is None else np.asarray(matrix, dtype=float)
        if m.shape != (3, 3):
            raise ValueError("Affine2D requires a 3x3 matrix")
        self.m = m

    @staticmethod
    def identity() -> Affine2D:
        return Affine2D()

    @staticmethod
    def translation(tx: float, ty: float) -> Affine2D:
        return Affine2D([[1, 0, tx], [0, 1, ty], [0, 0, 1]])

    @staticmethod
    def scale(sx: float, sy: float | None = None) -> Affine2D:
        sy = sx if sy is None else sy
        return Affine2D([[sx, 0, 0], [0, sy, 0], [0, 0, 1]])

    @staticmethod
    def rotation(degrees: float) -> Affine2D:
        r = math.radians(degrees)
        c, s = math.cos(r), math.sin(r)
        return Affine2D([[c, -s, 0], [s, c, 0], [0, 0, 1]])

    def then(self, other: Affine2D) -> Affine2D:
        """Return the transform that applies ``self`` first, then ``other``."""
        return Affine2D(other.m @ self.m)

    def inverse(self) -> Affine2D:
        return Affine2D(np.linalg.inv(self.m))

    def apply(self, p: Point2D) -> Point2D:
        x, y = p
        r = self.m @ np.array([x, y, 1.0])
        return (float(r[0]), float(r[1]))

    def apply_many(self, pts: Iterable[Point2D]) -> list[Point2D]:
        arr = np.asarray(list(pts), dtype=float)
        if arr.size == 0:
            return []
        homo = np.hstack([arr, np.ones((arr.shape[0], 1))])
        out = homo @ self.m.T
        return [(float(x), float(y)) for x, y in out[:, :2]]

    @property
    def uniform_scale(self) -> float | None:
        """Scale factor if the transform is a similarity (uniform scale), else None."""
        a, b, c, d = self.m[0, 0], self.m[0, 1], self.m[1, 0], self.m[1, 1]
        sx = math.hypot(a, c)
        sy = math.hypot(b, d)
        if sx == 0 or not math.isclose(sx, sy, rel_tol=1e-9) or abs(a * b + c * d) > 1e-9 * sx * sy:
            return None
        return sx

    def to_list(self) -> list[list[float]]:
        return [[float(v) for v in row] for row in self.m]

    def __repr__(self) -> str:
        return f"Affine2D({self.to_list()})"


def pdf_to_pixel_transform(
    rotation_matrix: Sequence[float], dpi: float, clip_origin: Point2D = (0.0, 0.0)
) -> Affine2D:
    """Map unrotated PDF page coordinates to rendered pixel coordinates.

    ``rotation_matrix`` is PyMuPDF's ``page.rotation_matrix`` as (a, b, c, d, e, f),
    which maps unrotated page space to the rotated page (what a pixmap shows).
    PyMuPDF matrices transform row vectors: x' = a*x + c*y + e, y' = b*x + d*y + f.
    """
    a, b, c, d, e, f = (float(v) for v in rotation_matrix)
    rot = Affine2D([[a, c, e], [b, d, f], [0, 0, 1]])
    zoom = dpi / 72.0
    return rot.then(Affine2D.translation(-clip_origin[0], -clip_origin[1])).then(Affine2D.scale(zoom))
