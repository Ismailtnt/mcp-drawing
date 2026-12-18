# DXF processing

Implementation: `drawing_assistant/drawing_core/dxf/`, built on **ezdxf** (developed against 1.4).

## Loading

`load_dxf(path)` uses `ezdxf.recover.readfile`. It accepts slightly damaged files and returns an
auditor report; audit fixes and errors become diagnostics warnings. Files that cannot be read as a
DXF at all (`DXFStructureError`, plain text, random bytes) raise a user-facing error. Before
parsing, the service layer checks the size and the DXF signature (text `SECTION` header or the
binary DXF sentinel).

ezdxf's recovery mode is deliberately tolerant. A truncated file can still load, with fewer
entities, so check `diagnostics.warnings` when results look incomplete.

## Units (`$INSUNITS`)

| Code | Unit | Code | Unit |
|---|---|---|---|
| 0 | unitless | 6 | m |
| 1 | in | 7 | km |
| 2 | ft | 10 | yd |
| 3 | mi | 13 | µm |
| 4 | mm | other | unknown (raw code kept) |
| 5 | cm | missing | unitless, "$INSUNITS not set" |

Declared units are reported as `units` and `units_declared` and are **not trusted**: CAD files
often carry wrong or default headers. Real-world values need an explicit calibration:
`known_distance`, `scale_ratio`, or `declared_units` when the user confirms the header. Missing,
unitless or unknown units add a warning.

## Coordinate systems

All extracted geometry is in **WCS** (x/y; a non-zero z is kept in the attributes). Model space is
extracted. Paper-space layouts are not extracted by the tools.

**OCS / extrusion**:

- **CIRCLE / ARC**: for extrusions parallel to Z (±Z) the centre is converted with the entity's
  OCS. Arc angles are recomputed from ezdxf's WCS start and end points. For a mirrored OCS (-Z),
  start and end are swapped so arcs keep the counter-clockwise convention in WCS. Other
  extrusions (tilted planes) are projected through `ezdxf.path` into WCS, flattened, and flagged
  `approximated`.
- **LWPOLYLINE / 2-D POLYLINE**: vertices are converted with the entity's OCS. Bulges are negated
  for -Z extrusion so arc direction stays correct in WCS. 3-D polylines use their WCS vertices.
  Polyface and polygon meshes are counted as unsupported.

## Entities

| DXF type | Unified geometry | Notes |
|---|---|---|
| LINE | `line` | |
| POINT | `point` | |
| CIRCLE / ARC | `circle` / `arc` | Exact centre, radius and angles; length and area analytic |
| LWPOLYLINE / POLYLINE | `polyline` | Vertices plus **bulges**. Segment arcs use the standard bulge formula; lengths are exact (`r·θ`). A flattened approximation is used only for spatial queries. |
| TEXT / ATTRIB / ATTDEF | `text` | Insert point, height, rotation, plain text. Bbox **estimated** from height × width factor × characters. |
| MTEXT | `text` | Plain text (formatting codes removed), char height, width, attachment-based bbox estimate |
| ELLIPSE / SPLINE | `curve` | Flattened; maximum deviation scales with entity size; flagged `approximated` |
| HATCH | `polygon` / `polyline` per boundary path | Boundary paths (polyline and edge paths); the pattern is not expanded |
| DIMENSION | `dimension` | See below |
| SOLID / TRACE / 3DFACE | closed `polyline` | SOLID/TRACE vertex order corrected (0,1,3,2) |
| INSERT | expanded (see Blocks) | |
| Anything else | not converted | Counted in `diagnostics.unsupported[type]` (e.g. `RAY`, `XLINE`, `3DSOLID`, `REGION`, `MESH`, `IMAGE`, `VIEWPORT`, proxies) |

Entities on layers that are off or frozen are still extracted. Their layer state is reported by
`extract_dxf_layers` and can be filtered with `layers`. If one entity fails to convert, that error
is counted (`<TYPE>:conversion_error`) and extraction continues.

## Layers

`extract_dxf_layers` returns every layer table entry with:

- ACI colour and linetype;
- on/off, frozen, locked and plot flags;
- model-space entity counts per layer and per type (including entities expanded from blocks).

## Blocks

- **Definitions** (`extract_dxf_blocks`): entity counts, nested block names, attribute
  definitions (ATTDEF tags), and how many times each block is referenced. Anonymous blocks
  (`*D`, `*U`, …) are hidden unless `include_anonymous=true`.
- **References**: every model-space INSERT with block name, insert point, scale, rotation,
  MINSERT grid, and attribute values (ATTRIB tag → text; untrusted content).
- **Expansion**: for entity extraction, each INSERT is expanded through ezdxf's virtual entities
  (`virtual_entities` / `multi_insert` for MINSERT arrays), so nested content comes back in WCS
  with the full transform applied.
  - Expanded element ids are `h{insert handle}/{i}` (nested: `h…/{i}/{j}`).
  - Each element's `processing.block_path` lists the chain of blocks.
  - **Layer-0 inheritance**: an entity on layer `0` inside a block takes the INSERT's layer, as
    in CAD.
  - **Protection**: reference cycles are detected and reported. Nesting deeper than
    `MAX_BLOCK_NESTING_DEPTH` is cut off with a warning, and the total element count is capped by
    `MAX_ELEMENTS_PER_DOCUMENT`.

`include_block_contents=false` returns only top-level entities.

## Dimensions (`dimension_extractor.py`)

For each DIMENSION the extractor reports:

- the type (linear, aligned, angular, diameter, radius, angular_3p, ordinate) and the definition
  points;
- the **geometric measurement** from ezdxf (`get_measurement()`), in drawing units for lengths and
  **degrees** for angular types (`measurement_kind = "angle_deg"`);
- the **displayed text**: an empty text or `<>` means the measured value is shown. Anything else
  is a **text override**.
- for overrides, the first number in the text (after removing MTEXT format codes such as `\A1;`,
  `{}`, `%%c`) is parsed as `override_value`. It is compared with the measurement, and
  `override_mismatch = true` when they differ by more than 0.5 % relative.

Example: in the sample drawing an 8 000 mm dimension carries the override text `9.5 m`. It reports
`measurement = 8000`, `text_override = true`, `override_value = 9.5` and `override_mismatch = true`. The
check does not interpret units written in the override text (see limitations). Angular
dimensions are never treated as lengths in distance calculations.

## Measurements

Every element also reports its axis-aligned bbox width and height (marked approximate).

| Geometry | Measures |
|---|---|
| line | length |
| polyline | length, or perimeter and area if closed. Lengths are exact, including bulge arcs. The area of a bulged polyline uses flattened arcs and is marked approximate. |
| circle | radius, diameter, circumference, area |
| arc | radius, arc length |
| curve (ellipse/spline) | length (approximate); closed → area (approximate) |
| polygon (hatch boundary, solid) | perimeter, area |
| text | estimated bbox width/height (approximate) |
| dimension | `distance` = the stored geometric measurement (not for angular types) |

## Limitations

- Paper space and layouts are not extracted. Viewports are not resolved.
- Linetypes, lineweights and text styles do not change the geometry; previews are schematic.
- Text bboxes are estimates without font metrics.
- XREFs are not resolved: external files are never opened.
- 3-D entities (3DSOLID, BODY, REGION, MESH, SURFACE) and proxy or custom objects are not
  converted.
- The override comparison is numeric only. An override of `10 m` on a 10 000 mm dimension is
  flagged as a mismatch even though the values agree once units are considered.
