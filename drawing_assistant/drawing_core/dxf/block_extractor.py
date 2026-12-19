"""DXF block definition and reference extraction."""

from __future__ import annotations

from collections import Counter
from typing import Any

from pydantic import BaseModel, Field


class BlockInfo(BaseModel):
    name: str
    base_point: tuple[float, float, float]
    entity_count: int
    entity_types: dict[str, int] = Field(default_factory=dict)
    nested_blocks: list[str] = Field(default_factory=list)
    reference_count: int = 0  # INSERTs in model/paper space and other blocks
    is_anonymous: bool = False
    is_xref: bool = False
    has_attribute_definitions: bool = False
    attribute_tags: list[str] = Field(default_factory=list)


class BlockReference(BaseModel):
    handle: str
    block_name: str
    layer: str
    insert: tuple[float, float, float]
    rotation: float
    scale: tuple[float, float, float]
    columns: int = 1
    rows: int = 1
    attributes: dict[str, str] = Field(default_factory=dict)
    layout: str


def _is_layout_block(name: str) -> bool:
    upper = name.upper()
    return upper.startswith("*MODEL_SPACE") or upper.startswith("*PAPER_SPACE")


def extract_block_definitions(doc: Any) -> list[BlockInfo]:
    ref_counts: Counter[str] = Counter()
    for block in doc.blocks:
        for e in block:
            if e.dxftype() == "INSERT":
                ref_counts[e.dxf.name] += 1
    out = []
    for block in doc.blocks:
        name = block.name
        if _is_layout_block(name):
            continue
        types: Counter[str] = Counter(e.dxftype() for e in block)
        nested = sorted({e.dxf.name for e in block if e.dxftype() == "INSERT"})
        tags = [e.dxf.tag for e in block if e.dxftype() == "ATTDEF"]
        base = block.block.dxf.get("base_point", (0, 0, 0))
        out.append(
            BlockInfo(
                name=name,
                base_point=(float(base[0]), float(base[1]), float(base[2])),
                entity_count=sum(types.values()),
                entity_types=dict(types),
                nested_blocks=nested,
                reference_count=ref_counts.get(name, 0),
                is_anonymous=name.startswith("*"),
                is_xref=bool(block.block.is_xref) if hasattr(block.block, "is_xref") else False,
                has_attribute_definitions=bool(tags),
                attribute_tags=tags,
            )
        )
    return out


def extract_block_references(doc: Any, include_paperspace: bool = False) -> list[BlockReference]:
    layouts = [doc.modelspace()]
    if include_paperspace:
        layouts += [doc.paperspace(n) for n in doc.layout_names() if n != "Model"]
    refs = []
    for layout in layouts:
        for e in layout.query("INSERT"):
            ins = e.dxf.insert
            refs.append(
                BlockReference(
                    handle=e.dxf.handle,
                    block_name=e.dxf.name,
                    layer=e.dxf.get("layer", "0"),
                    insert=(float(ins.x), float(ins.y), float(ins.z)),
                    rotation=float(e.dxf.get("rotation", 0.0)),
                    scale=(
                        float(e.dxf.get("xscale", 1)),
                        float(e.dxf.get("yscale", 1)),
                        float(e.dxf.get("zscale", 1)),
                    ),
                    columns=int(e.dxf.get("column_count", 1)),
                    rows=int(e.dxf.get("row_count", 1)),
                    attributes={a.dxf.tag: a.dxf.text for a in e.attribs},
                    layout=layout.name,
                )
            )
    return refs
