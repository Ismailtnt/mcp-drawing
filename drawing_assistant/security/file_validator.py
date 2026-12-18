"""Content validation for input files: size limits and magic-byte checks."""

from __future__ import annotations

from pathlib import Path

from .path_manager import PathSecurityError

BINARY_DXF_SENTINEL = b"AutoCAD Binary DXF"


class FileValidationError(ValueError):
    """Client-safe validation error."""


def validate_input_file(path: Path, max_size_bytes: int) -> str:
    """Check size and content signature. Returns detected format ('pdf' or 'dxf')."""
    try:
        size = path.stat().st_size
    except OSError:
        raise PathSecurityError("File not accessible") from None
    if size == 0:
        raise FileValidationError("File is empty")
    if size > max_size_bytes:
        raise FileValidationError(
            f"File is {size / 1048576:.1f} MB; the limit is {max_size_bytes / 1048576:.1f} MB"
        )
    with path.open("rb") as fp:
        head = fp.read(4096)
    ext = path.suffix.lower()
    if ext == ".pdf":
        # PDF header may be preceded by up to 1024 bytes of junk per the spec's tolerance
        if b"%PDF-" not in head[:1024]:
            raise FileValidationError("File does not have a PDF signature")
        return "pdf"
    if ext == ".dxf":
        if head.startswith(BINARY_DXF_SENTINEL):
            return "dxf"
        try:
            text = head.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            text = head.decode("latin-1")
        if "\x00" in text:
            raise FileValidationError("File does not look like a DXF")
        tokens = [t.strip() for t in text.splitlines()[:8]]
        if "SECTION" not in tokens and "0" not in tokens[:2]:
            raise FileValidationError("File does not look like a DXF (no SECTION header)")
        return "dxf"
    raise FileValidationError("Unsupported file type")
