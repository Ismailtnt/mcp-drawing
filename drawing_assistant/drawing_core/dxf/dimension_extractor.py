"""DXF DIMENSION handling.

The geometric measurement (computed from the definition points by ezdxf) is
kept separate from the displayed text.  A text override is anything other than
"" or "<>" (the measured-value placeholder); numeric overrides are compared
against the measurement to flag mismatches.
"""

from __future__ import annotations

import re
from typing import Any

from ..geometry.unified_model import DimensionGeometry

DIMTYPES = {
    0: "linear",
    1: "aligned",
    2: "angular",
    3: "diameter",
    4: "radius",
    5: "angular_3p",
    6: "ordinate",
}
_NUMBER = re.compile(r"[-+]?\d+(?:[.,]\d+)?")
_FORMAT_CODES = re.compile(r"\\[A-Za-z][^;\\]*;|[{}]|%%[cdp]", re.IGNORECASE)


def _xy(v: Any) -> tuple[float, float]:
    return (float(v[0]), float(v[1]))


def parse_override_number(text: str) -> float | None:
    clean = _FORMAT_CODES.sub("", text)
    m = _NUMBER.search(clean)
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", "."))
    except ValueError:
        return None


def convert_dimension(dim: Any, mismatch_tolerance: float = 0.005) -> DimensionGeometry:
    dimtype_code = int(dim.dxf.get("dimtype", 0)) & 0x0F
    dimtype = DIMTYPES.get(dimtype_code, f"unknown_{dimtype_code}")
    defpoints = []
    for attr in ("defpoint", "defpoint2", "defpoint3", "defpoint4", "defpoint5"):
        if dim.dxf.hasattr(attr):
            defpoints.append(_xy(dim.dxf.get(attr)))
    # For linear/aligned dimensions put the two measured points first (defpoint2/3).
    if dimtype in ("linear", "aligned") and dim.dxf.hasattr("defpoint2") and dim.dxf.hasattr("defpoint3"):
        defpoints = [_xy(dim.dxf.defpoint2), _xy(dim.dxf.defpoint3), _xy(dim.dxf.defpoint)]
    measurement: float | None
    try:
        m = dim.get_measurement()
        measurement = float(m) if isinstance(m, int | float) else float(abs(m))  # Vec3 for ordinate
    except Exception:
        measurement = None
    kind = "angle_deg" if dimtype in ("angular", "angular_3p") else "length"
    raw_text = dim.dxf.get("text", "")
    override = raw_text not in ("", "<>") and "<>" not in raw_text
    override_value = parse_override_number(raw_text) if override else None
    mismatch = None
    if override and override_value is not None and measurement not in (None, 0):
        # Compare as-is; dimension scale factors (DIMLFAC) may legitimately differ.
        mismatch = abs(override_value - measurement) / abs(measurement) > mismatch_tolerance
    text_pos = _xy(dim.dxf.text_midpoint) if dim.dxf.hasattr("text_midpoint") else None
    return DimensionGeometry(
        dimension_type=dimtype,
        defpoints=defpoints,
        measurement=measurement,
        measurement_kind=kind,
        display_text=raw_text if raw_text else "<>",
        text_override=override,
        override_value=override_value,
        override_mismatch=mismatch,
        text_position=text_pos,
    )
