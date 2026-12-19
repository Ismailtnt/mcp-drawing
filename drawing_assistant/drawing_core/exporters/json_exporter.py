"""JSON export of a DrawingDocument, streamed element-by-element to bound memory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import IO

from ..geometry.unified_model import DrawingDocument

SCHEMA_VERSION = "1.0"


def write_document_json(doc: DrawingDocument, fp: IO[str], include_elements: bool = True) -> int:
    """Write the document; returns the number of elements written."""
    header = doc.model_dump(mode="json", exclude={"elements"})
    header["schema_version"] = SCHEMA_VERSION
    body = json.dumps(header, ensure_ascii=False)
    fp.write(body[:-1])  # drop closing brace, append elements array
    count = 0
    if include_elements:
        fp.write(', "elements": [')
        for i, el in enumerate(doc.elements):
            if i:
                fp.write(",")
            fp.write(el.model_dump_json())
            count += 1
        fp.write("]")
    fp.write("}")
    return count


def export_json(doc: DrawingDocument, path: Path, include_elements: bool = True) -> int:
    with path.open("w", encoding="utf-8") as fp:
        return write_document_json(doc, fp, include_elements)
