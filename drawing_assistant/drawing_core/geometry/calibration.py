"""Scale calibration: mapping drawing-coordinate distances to real-world lengths.

A calibration is a single uniform factor ``scale`` = real-world units per
drawing unit, valid for one file (and one PDF page).  It may be derived from:

* ``known_distance`` – one or more user-supplied reference measurements;
* ``scale_ratio``    – a printed drawing scale such as 1:100 (PDF / paper space);
* ``declared_units`` – the file's own unit declaration (DXF $INSUNITS), only when the
  caller explicitly accepts it.

Multiple references are cross-checked; an inconsistent set is reported and not
silently averaged into a misleading result.
"""

from __future__ import annotations

import math
import statistics
import uuid
from typing import Literal

from pydantic import BaseModel, Field

from .unified_model import METRES_PER_UNIT, Unit, convert_length, is_physical

CalibrationMethod = Literal["known_distance", "scale_ratio", "declared_units"]


class CalibrationError(ValueError):
    """Raised when a calibration cannot be established safely."""


class CalibrationReference(BaseModel):
    drawing_distance: float = Field(gt=0)
    real_distance: float = Field(gt=0)
    real_unit: Unit
    implied_scale: float  # target units per drawing unit
    deviation: float = 0.0  # relative deviation from the adopted scale
    label: str | None = None


class Calibration(BaseModel):
    id: str
    file_id: str
    page: int | None = None
    method: CalibrationMethod
    drawing_unit: Unit  # unit of the source coordinates (pt, unitless, declared mm, ...)
    target_unit: Unit
    scale: float = Field(gt=0)  # target units per drawing unit
    references: list[CalibrationReference] = Field(default_factory=list)
    max_relative_deviation: float = 0.0
    tolerance: float = 0.01
    consistent: bool = True
    exact: bool  # declared/ratio based = exact factor; known-distance = depends on user measurement
    notes: list[str] = Field(default_factory=list)

    def to_real(self, drawing_length: float, target_unit: Unit | None = None) -> tuple[float, Unit]:
        value = drawing_length * self.scale
        if target_unit and target_unit != self.target_unit:
            value = convert_length(value, self.target_unit, target_unit)
            return value, target_unit
        return value, self.target_unit

    def to_real_area(self, drawing_area: float, target_unit: Unit | None = None) -> tuple[float, Unit]:
        value = drawing_area * self.scale**2
        unit = self.target_unit
        if target_unit and target_unit != self.target_unit:
            f = METRES_PER_UNIT[self.target_unit] / METRES_PER_UNIT[target_unit]
            value *= f * f
            unit = target_unit
        return value, unit

    def summary(self) -> dict[str, object]:
        return {
            "calibration_id": self.id,
            "method": self.method,
            "scale": self.scale,
            "drawing_unit": self.drawing_unit.value,
            "target_unit": self.target_unit.value,
            "page": self.page,
            "consistent": self.consistent,
            "reference_count": len(self.references),
        }


def _new_id() -> str:
    return "cal_" + uuid.uuid4().hex[:12]


def calibrate_known_distance(
    file_id: str,
    references: list[tuple[float, float, Unit, str | None]],
    drawing_unit: Unit,
    target_unit: Unit = Unit.M,
    page: int | None = None,
    tolerance: float = 0.01,
) -> Calibration:
    """Calibrate from (drawing_distance, real_distance, real_unit, label) tuples.

    The adopted scale is the median implied scale.  If any reference deviates by
    more than ``tolerance`` (relative) the calibration is flagged inconsistent;
    callers must not use an inconsistent calibration for measurements.
    """
    if not references:
        raise CalibrationError("At least one reference distance is required")
    if not is_physical(target_unit):
        raise CalibrationError(f"Target unit must be a physical unit, got {target_unit}")
    refs: list[CalibrationReference] = []
    for d_draw, d_real, unit, label in references:
        if not (math.isfinite(d_draw) and d_draw > 0):
            raise CalibrationError("Reference drawing distance must be a positive finite number")
        if not (math.isfinite(d_real) and d_real > 0):
            raise CalibrationError("Reference real distance must be a positive finite number")
        if not is_physical(unit):
            raise CalibrationError(f"Reference unit must be physical, got {unit}")
        real_in_target = convert_length(d_real, unit, target_unit)
        refs.append(
            CalibrationReference(
                drawing_distance=d_draw,
                real_distance=d_real,
                real_unit=unit,
                implied_scale=real_in_target / d_draw,
                label=label,
            )
        )
    scale = statistics.median(r.implied_scale for r in refs)
    max_dev = 0.0
    for r in refs:
        r.deviation = abs(r.implied_scale - scale) / scale
        max_dev = max(max_dev, r.deviation)
    consistent = max_dev <= tolerance
    notes = []
    if not consistent:
        notes.append(
            f"Reference measurements disagree by up to {max_dev:.2%} (tolerance {tolerance:.2%}). "
            "Check the reference points or whether the drawing is not to scale."
        )
    if len(refs) == 1:
        notes.append("Single reference: accuracy depends entirely on that reference measurement.")
    return Calibration(
        id=_new_id(),
        file_id=file_id,
        page=page,
        method="known_distance",
        drawing_unit=drawing_unit,
        target_unit=target_unit,
        scale=scale,
        references=refs,
        max_relative_deviation=max_dev,
        tolerance=tolerance,
        consistent=consistent,
        exact=False,
        notes=notes,
    )


def calibrate_scale_ratio(
    file_id: str,
    ratio: float,
    drawing_unit: Unit,
    target_unit: Unit = Unit.M,
    page: int | None = None,
) -> Calibration:
    """Calibrate from a drawing scale 1:``ratio`` (e.g. 100 for 1:100).

    ``drawing_unit`` must be a physical paper unit (PDF points, or paper-space mm).
    """
    if not (math.isfinite(ratio) and ratio > 0):
        raise CalibrationError("Scale ratio must be a positive number")
    if not is_physical(drawing_unit):
        raise CalibrationError(
            f"A scale ratio needs physical drawing units; this drawing uses '{drawing_unit}'. "
            "Use a known-distance calibration instead."
        )
    scale = convert_length(1.0, drawing_unit, target_unit) * ratio
    return Calibration(
        id=_new_id(),
        file_id=file_id,
        page=page,
        method="scale_ratio",
        drawing_unit=drawing_unit,
        target_unit=target_unit,
        scale=scale,
        exact=True,
        notes=[
            f"Assumes the drawing is printed/plotted at 1:{ratio:g} and the PDF page size is the true sheet size."
        ],
    )


def calibrate_declared_units(file_id: str, declared_unit: Unit, target_unit: Unit = Unit.M) -> Calibration:
    """Accept the file's declared units (e.g. DXF $INSUNITS) as real-world units."""
    if not is_physical(declared_unit):
        raise CalibrationError(
            f"The drawing declares no usable units ('{declared_unit}'); a known-distance calibration is required."
        )
    return Calibration(
        id=_new_id(),
        file_id=file_id,
        method="declared_units",
        drawing_unit=declared_unit,
        target_unit=target_unit,
        scale=convert_length(1.0, declared_unit, target_unit),
        exact=True,
        notes=["Based on the unit declared in the file header; header units are not always correct."],
    )
