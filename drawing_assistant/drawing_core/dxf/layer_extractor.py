"""DXF layer table extraction with per-layer entity counts."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from ..geometry.unified_model import LayerInfo


def extract_layers(doc: Any, include_paperspace: bool = False) -> list[LayerInfo]:
    """Layers with on/off, frozen, locked, plot flags and top-level entity counts.

    Counts are for entities placed directly in model space (and paper space layouts
    when requested); entities inside block definitions are counted by block, not here.
    """
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    layouts = [doc.modelspace()]
    if include_paperspace:
        layouts += [doc.paperspace(name) for name in doc.layout_names() if name != "Model"]
    for layout in layouts:
        for e in layout:
            counts[e.dxf.get("layer", "0")][e.dxftype()] += 1
    layers: list[LayerInfo] = []
    seen = set()
    for layer in doc.layers:
        name = layer.dxf.name
        seen.add(name)
        c = counts.get(name, Counter())
        layers.append(
            LayerInfo(
                name=name,
                color=abs(int(layer.dxf.get("color", 7))),
                linetype=layer.dxf.get("linetype"),
                is_on=not layer.is_off(),
                is_frozen=layer.is_frozen(),
                is_locked=layer.is_locked(),
                plot=bool(layer.dxf.get("plot", 1)),
                entity_count=sum(c.values()),
                entity_types=dict(c),
            )
        )
    # Entities may reference layers that are not defined in the layer table.
    for name, c in counts.items():
        if name not in seen:
            layers.append(LayerInfo(name=name, entity_count=sum(c.values()), entity_types=dict(c)))
    return layers
