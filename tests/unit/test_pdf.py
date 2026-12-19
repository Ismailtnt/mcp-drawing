from __future__ import annotations

import io
from collections import Counter

import pymupdf
import pytest
from PIL import Image

from drawing_assistant.drawing_core.pdf.processor import PdfProcessingError, extract_pdf, inspect_pdf
from drawing_assistant.drawing_core.pdf.renderer import RenderLimitError, render_page
from drawing_assistant.drawing_core.visualization.overlays import overlay_on_png


def test_inspect_metadata(sample_dir):
    doc = inspect_pdf(sample_dir / "floor_plan.pdf", "s/floor_plan.pdf", 100)
    assert doc.metadata["page_count"] == 1
    assert doc.metadata["title"] == "Sample floor plan"
    p = doc.pages[0]
    assert (p.width, p.height) == (842, 595)
    assert p.text_span_count == 3 and p.vector_path_count >= 5
    assert not p.ocr_required


def test_text_extraction_bbox_and_font(sample_dir):
    doc = extract_pdf(sample_dir / "floor_plan.pdf", "s/f.pdf", 100, include_geometry=False)
    texts = {e.geometry.text: e for e in doc.elements}
    assert set(texts) == {"LIVING ROOM", "KITCHEN", "SCALE 1:100"}
    lr = texts["LIVING ROOM"]
    assert lr.style.font_size == pytest.approx(14)
    assert lr.style.font == "Helvetica"
    assert lr.bbox.min_x == pytest.approx(150, abs=0.5)
    assert lr.bbox.max_y == pytest.approx(250, abs=5)  # baseline at y=250 (y down)
    assert lr.units.value == "pt" and lr.page == 1


def test_vector_geometry_extraction(sample_dir):
    doc = extract_pdf(sample_dir / "floor_plan.pdf", "s/f.pdf", 100, include_text=False)
    ops = Counter(e.entity_type for e in doc.elements)
    assert ops == {"l": 2, "re": 1, "qu": 1, "c": 1}
    rect = next(e for e in doc.elements if e.entity_type == "re")
    assert rect.geometry.exterior[0] == (100, 100) and rect.geometry.exterior[2] == (500, 400)
    assert rect.style.line_width == 2
    red = next(e for e in doc.elements if e.entity_type == "l" and e.style.stroke_color == (1.0, 0.0, 0.0))
    assert red.geometry.start == (300, 100)
    bez = next(e for e in doc.elements if e.entity_type == "c")
    assert len(bez.geometry.control_points) == 4 and len(bez.geometry.approximation) > 4


def test_page_selection_and_rotation(sample_dir):
    doc = extract_pdf(sample_dir / "multipage.pdf", "s/m.pdf", 100, pages=[2])
    assert {e.page for e in doc.elements} == {2}
    assert doc.pages[0].rotation == 90
    with pytest.raises(PdfProcessingError):
        extract_pdf(sample_dir / "multipage.pdf", "s/m.pdf", 100, pages=[9])


def test_element_limit_truncates_and_reports(sample_dir):
    doc = extract_pdf(sample_dir / "floor_plan.pdf", "s/f.pdf", 100, max_elements=4)
    assert len(doc.elements) == 4
    assert doc.diagnostics.truncated and doc.diagnostics.truncation_note


def test_page_limit(sample_dir):
    with pytest.raises(PdfProcessingError, match="limit"):
        inspect_pdf(sample_dir / "multipage.pdf", "s/m.pdf", max_pages=2)


def test_scanned_page_detected(sample_dir):
    doc = inspect_pdf(sample_dir / "scanned.pdf", "s/scan.pdf", 100)
    assert doc.pages[0].likely_scanned and doc.pages[0].ocr_required
    assert any("OCR" in w for w in doc.diagnostics.warnings)


def test_empty_page(sample_dir):
    doc = extract_pdf(sample_dir / "empty.pdf", "s/e.pdf", 100)
    assert doc.elements == [] and not doc.pages[0].ocr_required


def test_malformed_pdf(sample_dir):
    with pytest.raises(PdfProcessingError):
        inspect_pdf(sample_dir / "malformed.pdf", "s/bad.pdf", 100)


def test_encrypted_pdf_rejected(tmp_path):
    d = pymupdf.open()
    d.new_page()
    p = tmp_path / "enc.pdf"
    d.save(p, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    with pytest.raises(PdfProcessingError, match="password"):
        inspect_pdf(p, "s/enc.pdf", 10)


def test_render_and_limits(sample_dir):
    with pymupdf.open(sample_dir / "floor_plan.pdf") as d:
        r = render_page(d[0], 1, 72, 300, 10_000_000)
        assert (r.width, r.height) == (842, 595)
        assert Image.open(io.BytesIO(r.png)).size == (842, 595)
        with pytest.raises(RenderLimitError):
            render_page(d[0], 1, 600, 300, 10_000_000)
        with pytest.raises(RenderLimitError):
            render_page(d[0], 1, 300, 300, 1000)
        c = render_page(d[0], 1, 72, 300, 10_000_000, clip=(100, 100, 200, 150))
        assert (c.width, c.height) == (100, 50)


def test_overlay_alignment_on_rotated_page(sample_dir):
    """The extracted red line must land on the red pixels of the rendered (rotated) page."""
    doc = extract_pdf(sample_dir / "multipage.pdf", "s/m.pdf", 100, pages=[2])
    line = next(e for e in doc.elements if e.entity_type == "l")
    with pymupdf.open(sample_dir / "multipage.pdf") as d:
        r = render_page(d[1], 2, 72, 300, 10_000_000)
    img = Image.open(io.BytesIO(r.png)).convert("RGB")
    (x0, y0), (x1, y1) = line.geometry.start, line.geometry.end
    for frac in (0.25, 0.5, 0.75):
        x, y = r.transform.apply((x0 + (x1 - x0) * frac, y0 + (y1 - y0) * frac))
        px = img.getpixel((round(x) - 1, round(y)))
        assert px[0] > 200 and px[1] < 80 and px[2] < 80, f"expected red at {(x, y)}, got {px}"
    ov = overlay_on_png(r.png, doc.elements, r.transform, highlight_ids={line.id})
    assert ov.highlighted == 1 and ov.png.startswith(b"\x89PNG")
