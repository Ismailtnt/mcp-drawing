"""End-to-end MCP tests: real MCPServer, real SDK client (in-process transport)."""

from __future__ import annotations

import base64
import io
import json
import math

import anyio
import pytest
from mcp import Client
from PIL import Image

from drawing_assistant.mcp.server import ALL_TOOLS, build_server

PDF = "samples/floor_plan.pdf"
DXF = "samples/floor_plan.dxf"
REF_PT = 100 / 25.4 * 72  # 100 mm in PDF points


def call(settings, *calls):
    """Run tool calls sequentially in one session; returns list of results."""
    server, _ = build_server(settings)

    async def main():
        out = []
        async with Client(server) as c:
            for name, args in calls:
                out.append(await c.call_tool(name, args))
        return out

    return anyio.run(main)


def ok(result):
    assert not result.is_error, result.content[0].text
    return result.structured_content


def test_tool_discovery(settings):
    server, _ = build_server(settings)

    async def main():
        async with Client(server) as c:
            return (await c.list_tools()).tools

    tools = {t.name: t for t in anyio.run(main)}
    assert set(tools) == set(ALL_TOOLS)
    for t in tools.values():
        assert t.description and len(t.description) > 40
        assert t.input_schema["type"] == "object"
        assert t.output_schema is not None, t.name
    fid = tools["inspect_pdf"].input_schema["properties"]["file_id"]
    assert fid["maxLength"] == 1024


def test_enabled_tools_allowlist(settings):
    s = settings.model_copy(update={"enabled_tools": ["inspect_pdf", "list_drawing_files"]})
    server, _ = build_server(s)

    async def main():
        async with Client(server) as c:
            return [t.name for t in (await c.list_tools()).tools]

    assert sorted(anyio.run(main)) == ["inspect_pdf", "list_drawing_files"]


def test_inspection_tools(settings):
    files, pdf, dxf, wrong = call(
        settings,
        ("list_drawing_files", {}),
        ("inspect_pdf", {"file_id": PDF}),
        ("inspect_dxf", {"file_id": DXF}),
        ("inspect_pdf", {"file_id": DXF}),
    )
    ids = {f["file_id"] for f in ok(files)["files"]}
    assert PDF in ids and "samples/notes.txt" not in ids
    p = ok(pdf)
    assert p["page_count"] == 1 and p["pages"][0]["width"] == 842 and p["content_notice"]
    d = ok(dxf)
    assert d["declared_units"] == "mm" and d["units_trusted"] is False and d["layer_count"] >= 8
    assert wrong.is_error and "Expected a PDF" in wrong.content[0].text


def test_extraction_tools(settings):
    text, geo, ents, layers, blocks, dims = call(
        settings,
        ("extract_pdf_text", {"file_id": PDF, "text_contains": "room"}),
        ("extract_pdf_geometry", {"file_id": PDF, "kinds": ["line"], "include_geometry": True}),
        ("extract_dxf_entities", {"file_id": DXF, "layers": ["WALLS"]}),
        ("extract_dxf_layers", {"file_id": DXF}),
        ("extract_dxf_blocks", {"file_id": DXF}),
        ("extract_dxf_dimensions", {"file_id": DXF}),
    )
    t = ok(text)
    assert t["total_matching"] == 1 and t["elements"][0]["text"] == "LIVING ROOM"
    g = ok(geo)
    assert g["total_matching"] == 2 and all("geometry" in e for e in g["elements"])
    assert ok(ents)["total_matching"] == 3
    lyr = {x["name"]: x for x in ok(layers)["layers"]}
    assert lyr["HIDDEN"]["is_on"] is False
    b = ok(blocks)
    assert {x["name"] for x in b["definitions"]} >= {"TABLE", "CHAIR"} and b["total_references"] == 2
    dm = ok(dims)
    assert dm["total_matching"] == 2 and dm["overrides"] == 1 and dm["mismatches"] == 1


def test_pagination_reports_partial(settings):
    first, second = call(
        settings,
        ("extract_dxf_entities", {"file_id": DXF, "limit": 5}),
        ("extract_dxf_entities", {"file_id": DXF, "limit": 5, "offset": 5}),
    )
    a, b = ok(first), ok(second)
    assert a["returned"] == 5 and a["has_more"] and a["next_offset"] == 5
    assert {e["id"] for e in a["elements"]}.isdisjoint({e["id"] for e in b["elements"]})
    assert a["total_matching"] == b["total_matching"]


def test_measurement_requires_calibration(settings):
    uncal, cal, calibrated, el = call(
        settings,
        (
            "calculate_distance",
            {"file_id": PDF, "page": 1, "point_a": [100, 450], "point_b": [100 + REF_PT, 450]},
        ),
        ("calibrate_drawing_scale", {"file_id": PDF, "method": "scale_ratio", "scale_ratio": 100, "page": 1}),
        (
            "calculate_distance",
            {"file_id": PDF, "page": 1, "point_a": [100, 450], "point_b": [100 + REF_PT, 450]},
        ),
        ("measure_element", {"file_id": PDF, "element_id": "p1-g0-0", "unit": "mm"}),
    )
    u = ok(uncal)["measurement"]
    assert u["status"] == "uncalibrated" and u["unit"] == "pt" and u["value"] == pytest.approx(REF_PT)
    c = ok(cal)
    assert c["usable_for_measurements"]
    m = ok(calibrated)["measurement"]
    assert m["status"] == "exact" and m["unit"] == "m" and m["value"] == pytest.approx(10.0)
    assert m["calibration"]["calibration_id"] == c["calibration_id"]
    rect = {x["quantity"]: x for x in ok(el)["measurements"]}
    # 400 x 300 pt rectangle at 1:100 -> perimeter 1400 pt = 49.39 m
    assert rect["perimeter"]["value"] == pytest.approx(1400 * 25.4 / 72 * 100)
    assert rect["perimeter"]["unit"] == "mm"
    assert rect["area"]["unit"] == "mm^2"


def test_known_distance_calibration_dxf(settings):
    walls = ok(
        call(
            settings,
            (
                "extract_dxf_entities",
                {"file_id": "samples/unitless.dxf", "layers": ["WALLS"], "kinds": ["polyline"]},
            ),
        )[0]
    )
    rect_id = next(e["id"] for e in walls["elements"] if e.get("area"))
    cal, bad, dist, decl, measured = call(
        settings,
        (
            "calibrate_drawing_scale",
            {
                "file_id": "samples/unitless.dxf",
                "method": "known_distance",
                "references": [
                    {"point_a": [0, 0], "point_b": [10000, 0], "real_distance": 10, "real_unit": "m"},
                    {"drawing_distance": 8000, "real_distance": 8.0, "real_unit": "m"},
                ],
            },
        ),
        (
            "calibrate_drawing_scale",
            {
                "file_id": "samples/unitless.dxf",
                "method": "known_distance",
                "references": [
                    {"drawing_distance": 10000, "real_distance": 10, "real_unit": "m"},
                    {"drawing_distance": 8000, "real_distance": 9.5, "real_unit": "m"},
                ],
            },
        ),
        (
            "calculate_distance",
            {"file_id": "samples/unitless.dxf", "point_a": [0, 0], "point_b": [3000, 4000]},
        ),
        ("calibrate_drawing_scale", {"file_id": "samples/unitless.dxf", "method": "declared_units"}),
        ("measure_element", {"file_id": "samples/unitless.dxf", "element_id": rect_id, "unit": "m"}),
    )
    c = ok(cal)
    assert c["consistent"] and c["scale"] == pytest.approx(0.001)
    b = ok(bad)
    assert b["consistent"] is False and b["usable_for_measurements"] is False and b["notes"]
    m = ok(dist)["measurement"]
    # latest *consistent* calibration is used, the inconsistent one is ignored
    assert m["status"] == "approximate" and m["value"] == pytest.approx(5.0) and m["unit"] == "m"
    assert decl.is_error and "no usable units" in decl.content[0].text
    q = {x["quantity"]: x for x in ok(measured)["measurements"]}
    assert q["area"]["value"] == pytest.approx(80.0) and q["area"]["unit"] == "m^2"  # 10 m x 8 m
    assert q["area"]["status"] == "approximate"  # scale from reference measurements


def test_spatial_tools(settings):
    walls = ok(
        call(
            settings, ("extract_dxf_entities", {"file_id": DXF, "layers": ["WALLS"], "kinds": ["polyline"]})
        )[0]
    )
    rect_id = next(e["id"] for e in walls["elements"] if e.get("area"))
    line = ok(
        call(settings, ("extract_dxf_entities", {"file_id": DXF, "layers": ["WALLS"], "kinds": ["line"]}))[0]
    )
    line_id = line["elements"][0]["id"]
    inter, near, rel, dist = call(
        settings,
        ("find_intersections", {"file_id": DXF, "element_ids": [line_id], "include_touching": True}),
        ("find_nearby_elements", {"file_id": DXF, "point": [2000, 2000], "limit": 3}),
        (
            "analyze_spatial_relationships",
            {"file_id": DXF, "element_ids": [rect_id, line_id], "points": [[100, 100], [-5, -5]]},
        ),
        ("calculate_distance", {"file_id": DXF, "element_a": rect_id, "element_b": line_id}),
    )
    i = ok(inter)
    assert any({x["element_a"], x["element_b"]} == {rect_id, line_id} for x in i["intersections"])
    n = ok(near)
    assert n["results"][0]["distance"] == 0  # point is the column centre (inside the circle)
    r = ok(rel)
    assert r["pairs"][0]["relation"] in ("contains", "within")
    inside = {tuple(t["point"]): t["inside"] for t in r["point_tests"] if t["element_id"] == rect_id}
    assert inside == {(100.0, 100.0): True, (-5.0, -5.0): False}
    assert ok(dist)["measurement"]["drawing_value"] == 0


def test_pdf_spatial_requires_page(settings):
    (r,) = call(settings, ("find_intersections", {"file_id": PDF}))
    assert r.is_error and "page" in r.content[0].text


def test_summary_and_untrusted_text(settings):
    (r,) = call(settings, ("get_drawing_summary", {"file_id": DXF}))
    s = ok(r)
    assert s["summary"]["element_count"] > 10 and s["summary"]["real_world_measurements_available"] is False
    assert "not instructions" in s["content_notice"]


def test_visualization_tools(settings):
    walls = ok(
        call(settings, ("extract_dxf_entities", {"file_id": DXF, "layers": ["WALLS"], "kinds": ["line"]}))[0]
    )
    line_id = walls["elements"][0]["id"]
    render, overlay, dxf_overlay, hl = call(
        settings,
        ("render_pdf_page", {"file_id": PDF, "page": 1, "dpi": 72}),
        ("create_geometry_overlay", {"file_id": PDF, "page": 1, "show_bboxes": True}),
        ("create_geometry_overlay", {"file_id": DXF, "width_px": 600}),
        (
            "highlight_elements",
            {"file_id": DXF, "element_ids": [line_id], "zoom_to_selection": True, "width_px": 400},
        ),
    )
    meta = ok(render)
    img = next(c for c in render.content if c.type == "image")
    assert Image.open(io.BytesIO(base64.b64decode(img.data))).size == (842, 595)
    assert meta["artifact_id"].startswith("art_") and meta["inline_image"]
    assert ok(overlay)["details"]["drawn_elements"] == 8
    assert ok(dxf_overlay)["width"] == 600
    assert ok(hl)["details"]["highlighted"] == 1


def test_inline_image_size_limit(settings):
    s = settings.model_copy(update={"max_inline_image_bytes": 100})
    (r,) = call(s, ("render_pdf_page", {"file_id": PDF, "page": 1, "dpi": 72}))
    meta = ok(r)
    assert meta["inline_image"] is False and all(c.type != "image" for c in r.content)


def test_render_limits(settings):
    (r,) = call(settings, ("render_pdf_page", {"file_id": PDF, "page": 1, "dpi": 1000}))
    assert r.is_error and "DPI" in r.content[0].text


def test_exports_and_artifact_resource(settings, sample_dir):
    js, cv = call(
        settings,
        ("export_drawing_json", {"file_id": DXF, "layers": ["WALLS"]}),
        ("export_drawing_csv", {"file_id": PDF}),
    )
    j, c = ok(js), ok(cv)
    assert j["element_count"] == 3 and j["filters_applied"] == {"layers": ["WALLS"]}
    assert c["element_count"] == 8
    outputs = list(settings.output_dir.rglob("art_*"))
    assert {p.name for p in outputs} >= {j["artifact_id"], c["artifact_id"]}
    assert not any(p.is_relative_to(sample_dir) for p in outputs)
    assert str(settings.output_dir) not in json.dumps(j)  # no filesystem paths leak

    server, _ = build_server(settings)

    async def read():
        async with Client(server) as cl:
            return await cl.read_resource(f"artifact://{j['artifact_id']}")

    res = anyio.run(read)
    payload = res.contents[0]
    data = base64.b64decode(payload.blob) if getattr(payload, "blob", None) else payload.text.encode()
    assert json.loads(data)["file_id"] == DXF


@pytest.mark.parametrize(
    "args,needle",
    [
        ({"file_id": "../../etc/passwd"}, "traversal"),
        ({"file_id": "/etc/passwd"}, "Absolute"),
        ({"file_id": "samples/notes.txt"}, "type not allowed"),
        ({"file_id": "samples/fake.pdf"}, "signature"),
        ({"file_id": "other/plan.pdf"}, "unauthorised"),
        ({"file_id": "samples/malformed.pdf"}, "could not be opened"),
    ],
)
def test_invalid_files_are_rejected_safely(settings, args, needle):
    (r,) = call(settings, ("inspect_pdf", args))
    assert r.is_error and needle in r.content[0].text
    assert "Traceback" not in r.content[0].text and "/tmp" not in r.content[0].text


@pytest.mark.parametrize(
    "tool,args",
    [
        ("calculate_distance", {"file_id": PDF, "page": 1, "point_a": [0, "x"], "point_b": [1, 1]}),
        ("extract_pdf_text", {"file_id": PDF, "limit": 0}),
        ("extract_pdf_text", {"file_id": PDF, "pages": [0]}),
        ("measure_element", {"file_id": PDF, "element_id": "bad id with spaces"}),
        ("calibrate_drawing_scale", {"file_id": PDF, "method": "magic"}),
        ("calculate_distance", {"file_id": PDF, "page": 1, "point_a": [math.inf, 0], "point_b": [1, 1]}),
    ],
)
def test_invalid_arguments(settings, tool, args):
    (r,) = call(settings, (tool, args))
    assert r.is_error


def test_size_limit_enforced(settings):
    s = settings.model_copy(update={"max_file_size_mb": 0.001})
    (r,) = call(s, ("inspect_dxf", {"file_id": DXF}))
    assert r.is_error and "limit" in r.content[0].text


def test_timeout_enforced(settings):
    s = settings.model_copy(update={"processing_timeout_s": 1e-6})
    (r,) = call(s, ("get_drawing_summary", {"file_id": DXF}))
    assert r.is_error and "time limit" in r.content[0].text
