# PDF processing

Implementation: `drawing_assistant/drawing_core/pdf/`, built on **PyMuPDF** (`import pymupdf`;
the legacy `fitz` name is not used).

## Opening and validation

`open_pdf(path, max_pages)` refuses three kinds of file:

- files PyMuPDF cannot open (corrupt, or not a PDF);
- encrypted, password-protected PDFs (`needs_pass`), since the server never prompts for passwords;
- PDFs with zero pages or more than `MAX_PDF_PAGES`.

Before that, the service layer has already checked the file size and the `%PDF-` magic bytes.

## Coordinate system

| Space | Description |
|---|---|
| **PDF page space** (`pdf_page`) | Units are PDF points (1 pt = 1/72 in on the sheet). Origin at the top-left of the *unrotated* page, y pointing down. This is PyMuPDF's convention for `get_text` and `get_drawings`, and every extracted coordinate uses it. |
| **Rotated page / pixel space** | What a viewer shows. `page.rotation_matrix` maps unrotated → rotated, and the render zoom (`dpi/72`) maps points → pixels. |

`transformations.pdf_to_pixel_transform(rotation_matrix, dpi, clip_origin)` builds the full
point-to-pixel affine map, and `render_pdf_page` returns it with each image. This keeps overlays
correct on pages with `/Rotate 90/180/270`. The `multipage.pdf` sample and the tests cover a
rotated page.

A PDF length is a length **on paper**. Without calibration, 100 pt is 35.28 mm on the sheet,
whatever the drawing scale. Use `calibrate_drawing_scale` with `method="scale_ratio"` (e.g. 100
for 1:100) or with known distances to get real-world values.

## Page inspection

For each page the processor reports:

- width, height and rotation;
- text span count, vector path count, image count;
- **image coverage**, the fraction of page area covered by raster images.

A page is `likely_scanned` when image coverage is at least 0.6 and it has at most 2 text spans.
It is `ocr_required` when it is likely scanned, or when it has images but neither text nor
vectors. OCR is **not** performed. Affected pages are listed with a warning, so the model can say
the page cannot be read.

## Text extraction (`text_extractor.py`)

The extractor uses `page.get_text("dict")` with whitespace preserved and media-box clipping. Each
**span** becomes a `text` element with:

- `bbox`, the origin point, font name, size and sRGB colour;
- bold/italic decoded from span flags;
- the block and line numbers, kept in the attributes.

Filters: pages, case-insensitive substring (`text_contains`) and bbox intersection. Text is
untrusted content (see SECURITY).

## Vector geometry (`geometry_extractor.py`)

The extractor uses `page.get_drawings()`. Each drawing *item* inside a path becomes one element:

| PDF op | Unified geometry |
|---|---|
| `l` | `line` |
| `re` | `polygon` (rectangle) |
| `qu` | `polygon` (quad) |
| `c` | `bezier` (4 control points, plus a 24-segment flattened approximation for spatial ops, flagged as approximated) |

Path-level style (stroke and fill colour, width, dashes, closePath, fill opacity) and the optional
content group (`layer`) are kept. Any other operator is counted in
`diagnostics.unsupported["pdf_path_op:<op>"]`, never silently dropped. Extraction stops at
`MAX_ELEMENTS_PER_DOCUMENT` and sets `diagnostics.truncated`.

The extractor makes **no semantic claims**: a rectangle is a rectangle, not a wall or a room.
Interpretation is the model's job, based on evidence it cites.

## Rendering (`renderer.py`)

`render_page(page, dpi, clip)`:

- rejects DPI above `MAX_RENDER_DPI`;
- rejects estimated output above `MAX_RENDER_PIXELS` before allocating anything;
- intersects the clip region (rotated-page coordinates) with the page;
- renders with `get_pixmap(matrix=Matrix(zoom, zoom), clip=…, alpha=False)` and returns PNG bytes
  with the transform.

Images are saved as per-principal artifacts, and returned inline only when below
`MAX_INLINE_IMAGE_BYTES`.

## Overlays

`create_geometry_overlay` on a PDF renders the page, then uses the transform to draw the
extracted lines, polygons, curves and (optionally) text boxes and bboxes in colour on top. If the
overlay does not line up with the drawing, extraction or coordinates are wrong. This is the main
visual check. `highlight_elements` draws only the selected ids, labelled, optionally zoomed to the
selection.

## Measurements on PDFs

| Element | Measures (drawing units = pt) |
|---|---|
| line | length |
| polygon | perimeter, area |
| bezier | length of the flattened curve (approximate) |
| text | bbox width and height |

With a calibration they convert to real units. Areas scale by the square of the scale factor.

## Limitations

- No OCR, and no vectorisation of raster content.
- Text inside Form XObjects and annotations is extracted as far as PyMuPDF's `get_text` returns
  it. Annotation appearance streams are not analysed separately.
- Optional-content (layer) visibility is reported as PyMuPDF exposes it on paths. It does not
  model complex OCG visibility expressions.
- Very complex pages (hundreds of thousands of paths) are truncated by the element limit.
