# Architecture

## Layers

| Layer | Package | Responsibility | Depends on |
|---|---|---|---|
| Transport & protocol | `drawing_assistant.mcp` | MCP server, tool registration, STDIO/HTTP transports, auth wiring, error mapping | services, security, `mcp` SDK |
| Security | `drawing_assistant.security` | Path sandboxing, file validation, limits, token verification, authorization policy | stdlib, PyJWT |
| Services | `drawing_assistant.services` | Caching, filtering/pagination, per-principal calibrations, artifacts | drawing_core, security |
| Core engine | `drawing_assistant.drawing_core` | Format readers, unified model, geometry, measurement, visualization, exporters | PyMuPDF, ezdxf, Shapely, Pydantic, Pillow |

Dependencies point downwards only. `drawing_core` never imports MCP, security or service code, so
it can be used and tested as a plain library:

```python
from pathlib import Path
from drawing_assistant.drawing_core.dxf.processor import extract_dxf

doc = extract_dxf(Path("samples/floor_plan.dxf"), file_id="samples/floor_plan.dxf")
print(len(doc.elements), doc.units, doc.units_declared, doc.diagnostics.unsupported)
```

## Request flow (one tool call)

1. **Transport**. STDIO: the SDK reads JSON-RPC from stdin. HTTP: Starlette and uvicorn handle
   the request, and the SDK checks Host/Origin (DNS-rebinding protection). The SDK's bearer-auth
   middleware calls our `TokenVerifier` (`JWTTokenVerifier` or `DevApiKeyVerifier`) and enforces
   the required scope. A missing or invalid token gets a 401 with RFC 9728 `resource_metadata`.
   A token without the required scope gets a 403.
2. **Argument validation**. The SDK validates arguments against the JSON schema generated from
   the tool's type annotations. File ids, layer names, limits and bboxes are constrained types
   (`mcp/schemas.py`).
3. **`AppContext.guard`**:
   - builds a `Principal` from the access token (or the local principal for STDIO);
   - binds the access-policy entry (allowed roots and tools);
   - checks the tool allowlist and the tool's scope;
   - runs the body, times it, logs a safe audit line, and maps exceptions to client-safe
     `ToolError`s. Unexpected exceptions become "Internal error" with no details.
4. **`AppContext.run`**. Blocking engine work runs in `JobLimiter`: an anyio `CapacityLimiter`
   (`MAX_CONCURRENT_JOBS`), `to_thread`, and `fail_after(PROCESSING_TIMEOUT_S)`.
5. **`DrawingService`**:
   - `PathManager.resolve_input` turns the file id into a real path inside an allowed root;
   - `file_validator` checks size and magic bytes;
   - the document comes from the LRU cache, keyed by path, mtime, size and variant, or is
     extracted;
   - filters, pagination and analysis run, and Pydantic output models are returned.
6. **Output**. The SDK serialises the model as `structuredContent` plus a text block. Image tools
   also return `ImageContent` inline when the PNG is small.

## Unified drawing model (`geometry/unified_model.py`)

```
DrawingDocument
├── file_id, source_format (pdf|dxf), coordinate_space (pdf_page|dxf_wcs)
├── units, units_declared (raw, e.g. "$INSUNITS=4"), metadata, extents
├── pages[]   (PDF: size, rotation, counts, scanned / OCR-required flags)
├── layers[]  (DXF: colour, linetype, on/frozen/locked/plot, entity counts)
├── elements[] DrawingElement
│     id, source_format, source_file (file id, never an absolute path), entity_type,
│     layer, page, layout, handle, coordinate_space, units, bbox, style, attributes,
│     processing {approximated, block_path, insert_handle, transform},
│     geometry: point | line | polyline (bulges) | polygon | circle | arc | bezier | curve | text | dimension
└── diagnostics {warnings[], unsupported{type: count}, truncated, truncation_note}
```

Geometry is a discriminated union on `kind`. Exact primitives (circle, arc, bulge segment) are
measured analytically, for example arc length = r·θ and the exact bulge-segment length.
Approximations (flattened ellipse, spline, Bézier) are marked `approximated=true` and their
measurements are reported as `approximate`.

## Geometry engine

- `adapters.py`: converts elements to Shapely geometries for spatial queries, flattens arcs,
  bulges and Béziers, and computes bboxes.
- `measurements.py`: raw measurements in drawing units, then optional calibration. Lengths scale
  by `s`, areas by `s²`. Angular dimensions are never converted as lengths.
- `spatial_analysis.py`: an STRtree index per document (and per page for PDFs). Provides bbox
  query, k-nearest, intersection pairs (deduplicated, optionally restricted to candidates), DE-9IM
  classification and point-in-polygon.
- `calibration.py`: `known_distance` (median of implied scales, relative-deviation check),
  `scale_ratio` (1:N with PDF points converted to mm on paper), `declared_units` (explicit opt-in).
- `transformations.py`: a 2-D affine type. `pdf_to_pixel_transform` combines PyMuPDF's
  `rotation_matrix` with the render zoom and clip origin, so overlays line up on rotated pages.

## State

| State | Where | Lifetime |
|---|---|---|
| Extracted documents | `DrawingService` LRU (`DOCUMENT_CACHE_SIZE`) | Process; invalidated when mtime or size changes |
| Spatial indexes | Alongside cached documents | Same as the document |
| Calibrations | In memory, keyed by principal hash | Process |
| Artifacts | `OUTPUT_DIR/<principal hash>/` | Until the operator purges them |

HTTP sessions use the SDK's session manager. Set `STATELESS_HTTP=true` for horizontally scaled
deployments behind a load balancer without sticky sessions. Note that calibrations are still
per-process (see the limitations in the README).

## Extending

- **New tool**: add a function to the right `mcp/tools/*.py` module, wrap its body in
  `app.guard(name, scope, body)`, add the name to `ALL_TOOLS` in `mcp/server.py`, and write tests
  in `tests/integration`.
- **New DXF entity**: add a converter branch in `dxf/entity_extractor.py::convert_entity` that
  returns unified elements. Unknown types are already counted in diagnostics.
- **New export format**: add a module under `drawing_core/exporters/`, and an `ExportService`
  method that writes through `PathManager.new_artifact_path`.
