"""Synthetic, non-confidential drawing fixtures generated with PyMuPDF and ezdxf.

The same builders feed the test-suite and ``scripts/generate_samples.py``.
Geometry is deliberately simple so expected values can be computed by hand.
"""

from __future__ import annotations

from pathlib import Path

import ezdxf
import pymupdf


def make_floor_plan_pdf(path: Path) -> Path:
    """A4 landscape page (842 x 595 pt): 1:100 floor plan sketch.

    Contents (unrotated page coordinates, points):
      * outer wall rectangle 100,100 -> 500,400 (stroke 2pt)
      * interior line 300,100 -> 300,400 (red)
      * a quadrilateral, a Bézier curve
      * 3 text labels incl. "SCALE 1:100"
      * a reference line 100,450 -> 383.4646,450 = 100 mm printed = 10 m at 1:100
    """
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    page.draw_rect(pymupdf.Rect(100, 100, 500, 400), color=(0, 0, 0), width=2)
    page.draw_line((300, 100), (300, 400), color=(1, 0, 0), width=1)
    page.draw_quad(pymupdf.Quad((550, 100), (650, 100), (550, 180), (650, 180)), color=(0, 0, 1))
    page.draw_bezier((550, 300), (600, 250), (650, 350), (700, 300), color=(0, 0.5, 0))
    ref_len = 100 / 25.4 * 72  # 100 mm in points
    page.draw_line((100, 450), (100 + ref_len, 450), color=(0, 0, 0), width=1)
    page.insert_text((150, 250), "LIVING ROOM", fontsize=14, fontname="helv")
    page.insert_text((350, 250), "KITCHEN", fontsize=12, fontname="helv")
    page.insert_text((100, 480), "SCALE 1:100", fontsize=10, fontname="helv")
    doc.set_metadata({"title": "Sample floor plan", "author": "drawing-assistant fixtures"})
    doc.save(path)
    doc.close()
    return path


def make_multipage_pdf(path: Path, pages: int = 3, rotate_second: bool = True) -> Path:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=400, height=300)
        page.draw_line((10, 20), (110, 20), color=(1, 0, 0), width=2)
        page.insert_text((20, 60), f"PAGE {i + 1}", fontsize=12)
        if rotate_second and i == 1:
            page.set_rotation(90)
    doc.save(path)
    doc.close()
    return path


def make_scanned_pdf(path: Path) -> Path:
    """A page that only contains a raster image covering the page (simulated scan)."""
    from PIL import Image

    img_path = path.with_suffix(".png")
    Image.new("RGB", (200, 150), (240, 240, 240)).save(img_path)
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=300)
    page.insert_image(page.rect, filename=str(img_path))
    doc.save(path)
    doc.close()
    img_path.unlink()
    return path


def make_empty_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    doc.new_page(width=200, height=200)
    doc.save(path)
    doc.close()
    return path


def make_floor_plan_dxf(path: Path, insunits: int | None = 4) -> Path:
    """Model-space floor plan in millimetres (when insunits=4).

    * WALLS: closed LWPOLYLINE rectangle 0,0 -> 10000,8000 (perimeter 36000, area 80e6)
    * WALLS: LINE 5000,0 -> 5000,8000 (length 8000)
    * FURNITURE: block TABLE (rect 1000x500 + nested CHAIR circle r=200) inserted twice,
      one rotated 90 deg and scaled 2x
    * COLUMNS: CIRCLE c=(2000,2000) r=300; ARC c=(8000,6000) r=500 0..90 deg
    * TEXT/MTEXT annotations on ANNOTATION layer
    * DIMENSIONS: linear 0,0 -> 10000,0 (measured 10000) and one with a text override "9.5 m"
    * HIDDEN layer turned off, FROZEN layer frozen
    * A bulged LWPOLYLINE (semicircle) and an unsupported RAY entity
    """
    doc = ezdxf.new("R2018", setup=True)
    if insunits is None:
        del doc.header["$INSUNITS"]
    else:
        doc.header["$INSUNITS"] = insunits
    for name, color in (("WALLS", 7), ("FURNITURE", 3), ("COLUMNS", 1), ("ANNOTATION", 2), ("DIMENSIONS", 4)):
        doc.layers.add(name, color=color)
    hidden = doc.layers.add("HIDDEN", color=8)
    hidden.off()
    frozen = doc.layers.add("FROZEN", color=9)
    frozen.freeze()

    chair = doc.blocks.new("CHAIR")
    chair.add_circle((0, 0), 200)  # layer 0 -> inherits insert layer
    table = doc.blocks.new("TABLE")
    table.add_lwpolyline([(0, 0), (1000, 0), (1000, 500), (0, 500)], close=True)
    table.add_blockref("CHAIR", (500, -300))

    msp = doc.modelspace()
    msp.add_lwpolyline(
        [(0, 0), (10000, 0), (10000, 8000), (0, 8000)], close=True, dxfattribs={"layer": "WALLS"}
    )
    msp.add_line((5000, 0), (5000, 8000), dxfattribs={"layer": "WALLS"})
    msp.add_blockref("TABLE", (1000, 5000), dxfattribs={"layer": "FURNITURE"})
    msp.add_blockref(
        "TABLE", (7000, 1000), dxfattribs={"layer": "FURNITURE", "rotation": 90, "xscale": 2, "yscale": 2}
    )
    msp.add_circle((2000, 2000), 300, dxfattribs={"layer": "COLUMNS"})
    msp.add_arc((8000, 6000), 500, 0, 90, dxfattribs={"layer": "COLUMNS"})
    msp.add_text("LIVING ROOM", height=250, dxfattribs={"layer": "ANNOTATION", "insert": (1500, 6500)})
    msp.add_mtext(
        "KITCHEN\\PAREA 40 m2", dxfattribs={"layer": "ANNOTATION", "insert": (6000, 7000), "char_height": 200}
    )
    d1 = msp.add_linear_dim(base=(0, -1000), p1=(0, 0), p2=(10000, 0), dxfattribs={"layer": "DIMENSIONS"})
    d1.render()
    d2 = msp.add_linear_dim(
        base=(-1000, 0), p1=(0, 0), p2=(0, 8000), angle=90, text="9.5 m", dxfattribs={"layer": "DIMENSIONS"}
    )
    d2.render()
    msp.add_line((0, 0), (100, 100), dxfattribs={"layer": "HIDDEN"})
    msp.add_line((0, 0), (100, -100), dxfattribs={"layer": "FROZEN"})
    msp.add_lwpolyline([(12000, 0, 1.0), (14000, 0, 0.0)], format="xyb", dxfattribs={"layer": "WALLS"})
    msp.add_ray((0, 0), (1, 1))
    doc.saveas(path)
    return path


def make_cyclic_block_dxf(path: Path) -> Path:
    """A block that (indirectly) references itself; must not recurse forever."""
    doc = ezdxf.new("R2018")
    a = doc.blocks.new("A")
    b = doc.blocks.new("B")
    a.add_line((0, 0), (1, 0))
    a.add_blockref("B", (0, 0))
    b.add_blockref("A", (1, 1))
    doc.modelspace().add_blockref("A", (0, 0))
    doc.saveas(path)
    return path


def make_mirrored_ocs_dxf(path: Path) -> Path:
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    msp.add_arc((10, 0), 5, 0, 90, dxfattribs={"extrusion": (0, 0, -1)})
    msp.add_circle((10, 0), 2, dxfattribs={"extrusion": (0, 0, -1)})
    doc.saveas(path)
    return path


def make_all_samples(directory: Path) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    return [
        make_floor_plan_pdf(directory / "floor_plan.pdf"),
        make_multipage_pdf(directory / "multipage.pdf"),
        make_floor_plan_dxf(directory / "floor_plan.dxf"),
        make_floor_plan_dxf(directory / "floor_plan_unitless.dxf", insunits=0),
    ]
