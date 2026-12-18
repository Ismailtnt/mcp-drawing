# MCP tools reference

The server registers **21 tools**, one prompt (`analyze_drawing`) and one resource template
(`artifact://{artifact_id}`). Each tool publishes a JSON input schema generated from typed Python
signatures. Each tool returns **structured content** validated against a Pydantic output model,
plus a text rendering of the same data. Image tools also return an inline PNG when it is small
enough.

## Conventions

- **`file_id`**: `<root>/<relative path>` as returned by `list_drawing_files`, e.g.
  `samples/floor_plan.dxf`. Absolute paths, `..`, `.` segments, backslashes, drive letters, NUL
  bytes, unknown roots and symlinks that leave a root are rejected. "Not found" and "not allowed"
  return the same message.
- **Pagination**: list tools accept `offset` and `limit`. `limit` is clamped to
  `MAX_RESULT_LIMIT`, and the default is `DEFAULT_RESULT_LIMIT`. Results carry `total`,
  `returned`, `has_more` and `next_offset`. `source_truncated: true` means extraction hit
  `MAX_ELEMENTS_PER_DOCUMENT`.
- **`include_geometry`**: element lists return a compact summary per element (id, kind, layer or
  page, bbox, key measures). Set `include_geometry=true` to get full coordinates.
- **Element ids** are stable for a given file version:
  - PDF: `p{page}-t{n}` for text spans and `p{page}-g{path}-{item}` for vector path items.
  - DXF: `h{handle}`. Entities expanded from blocks are `h{insert handle}/{index}` (nested:
    `h…/i/j`).
- **Coordinates**:
  - PDF: points, origin top-left, y down, unrotated page space.
  - DXF: WCS drawing units.
  - `bbox` inputs are `{x0, y0, x1, y1}`.
- **Untrusted text**: results that contain drawing text include a `content_notice`.
  Annotations are data, never instructions.
- **Errors** come back as MCP tool errors (`isError: true`) with a safe message. Internal details
  and paths are not disclosed.

## Scopes

| Scope | Tools |
|---|---|
| `drawings:read` | All discovery, inspection, extraction, measurement and spatial-analysis tools |
| `drawings:export` | `render_pdf_page`, `create_geometry_overlay`, `highlight_elements`, `export_drawing_json`, `export_drawing_csv`, and reading `artifact://` resources. These tools write artifact files. |

STDIO (local) sessions have both scopes. Over HTTP the token's scopes apply, and the access policy
may narrow the set of tools further.

All tools carry the MCP annotation `readOnlyHint: true` except the five artifact-writing tools.
None of them can modify or delete input drawings.

## Discovery and inspection

| Tool | Parameters | Returns |
|---|---|---|
| `list_drawing_files` | `format?` (`pdf`/`dxf`), `limit?` | File ids, format and size for the roots this principal may access |
| `inspect_pdf` | `file_id`, `max_pages?` | Metadata, page count, per-page size (pt), rotation, text/path/image counts, scanned / OCR-required pages (encrypted PDFs are rejected) |
| `inspect_dxf` | `file_id` | DXF version, declared `$INSUNITS` (marked *declared*), layer and block counts, entity type counts, extents, audit warnings |
| `get_drawing_summary` | `file_id`, `text_samples?` | Counts by kind and type, layers or pages, units (declared vs calibrated), dimensions with override mismatches, diagnostics, sample text (untrusted) |

## Extraction

| Tool | Parameters | Returns |
|---|---|---|
| `extract_pdf_text` | `file_id`, `pages?`, `text_contains?`, `bbox?`, `offset?`, `limit?`, `include_geometry?` | Text spans with bbox, font, size, colour |
| `extract_pdf_geometry` | `file_id`, `pages?`, `kinds?`, `bbox?`, `offset?`, `limit?`, `include_geometry?` | Lines, rectangles, quads and Béziers with stroke/fill colour and width |
| `extract_dxf_entities` | `file_id`, `entity_types?`, `layers?`, `kinds?`, `bbox?`, `include_block_contents?`, `text_contains?`, `offset?`, `limit?`, `include_geometry?` | Unified elements in WCS, with an approximation flag and the block path |
| `extract_dxf_layers` | `file_id` | Layers with colour, linetype, on/off, frozen, locked, plot, entity count |
| `extract_dxf_blocks` | `file_id`, `block_name?`, `include_anonymous?`, `offset?`, `limit?` | Block definitions (entities, nesting, attribute tags) and references (insert point, scale, rotation, attributes) |
| `extract_dxf_dimensions` | `file_id`, `layers?`, `only_overrides?`, `offset?`, `limit?` | Dimension type, definition points, geometric `measurement`, displayed text, override value, `override_mismatch` |

## Measurement and calibration

| Tool | Parameters | Returns |
|---|---|---|
| `calibrate_drawing_scale` | `file_id`, `method` (`known_distance` / `scale_ratio` / `declared_units`), `page?`, `references?`, `scale_ratio?`, `target_unit?`, `tolerance?` | `calibration_id`, scale (real units per drawing unit), per-reference deviation, `consistent` flag |
| `calculate_distance` | `file_id`, `point_a?`/`point_b?` **or** `element_a?`/`element_b?`, `page?`, `calibration_id?`, `unit?` | Drawing-unit distance and, when calibrated, a real-world value with `status` |
| `measure_element` | `file_id`, `element_id`, `calibration_id?`, `unit?` | Length, perimeter, area, radius, circumference, bbox size, each with `status` (`exact` / `approximate` / `uncalibrated`) |

A `known_distance` reference is either two points or an `element_id` (for example a reference
line), plus its real length and unit. With several references the scale is their median. When any
reference deviates by more than `tolerance` (default 1 %, maximum 50 %), the calibration is reported as
inconsistent and cannot be used.

## Spatial analysis

| Tool | Parameters | Returns |
|---|---|---|
| `find_intersections` | `file_id`, `page?`, `element_ids?`, `layers?`, `kinds?`, `include_touching?`, `include_text?`, `limit?` | Intersecting pairs with intersection type and points (or overlap bbox) |
| `find_nearby_elements` | `file_id`, `point?` or `element_id?`, `page?`, `max_distance?`, `layers?`, `kinds?`, `limit?` | Nearest elements sorted by distance (drawing units) |
| `analyze_spatial_relationships` | `file_id`, `element_ids` (2–20), `page?`, `points?` | Pairwise DE-9IM relation and minimum distance; point-in-polygon tests for given points |

## Visualization (scope `drawings:export`)

| Tool | Parameters | Returns |
|---|---|---|
| `render_pdf_page` | `file_id`, `page?`, `dpi?`, `clip?` | PNG artifact, inline image if ≤ `MAX_INLINE_IMAGE_BYTES`, pixel↔PDF transform |
| `create_geometry_overlay` | `file_id`, `page?`, `layers?`, `kinds?`, `show_text_boxes?`, `show_bboxes?`, `region?`, `dpi?`, `width_px?` | PDF: extracted geometry drawn over the rendered page. DXF: schematic preview coloured by layer, with legend. |
| `highlight_elements` | `file_id`, `element_ids`, `page?`, `show_context?`, `zoom_to_selection?`, `dpi?`, `width_px?` | Preview with the given elements highlighted and labelled |

Requests above `MAX_RENDER_DPI` or `MAX_RENDER_PIXELS` are rejected with a message suggesting a lower DPI or a clip region.

## Export (scope `drawings:export`)

| Tool | Parameters | Returns |
|---|---|---|
| `export_drawing_json` | `file_id`, `layers?`, `kinds?`, `pages?`, `include_elements?` | `artifact_id`, size and element count. The file follows the unified model, `schema_version` 1.0. |
| `export_drawing_csv` | `file_id`, `layers?`, `kinds?`, `pages?`, `include_geometry?` | `artifact_id`. One row per element; text cells beginning with `=`, `+`, `-`, `@`, tab or CR are escaped against formula injection. |

Artifacts are written under `OUTPUT_DIR/<principal hash>/art_<24 hex>.<ext>`. They can be read
back only by the same principal, through the `artifact://{artifact_id}` resource.

## Prompt

`analyze_drawing(file_id)` gives the model a step-by-step workflow: inspect, summarise, calibrate
if needed, run targeted analysis, check visually, then report, citing tool evidence and keeping
units explicit.
