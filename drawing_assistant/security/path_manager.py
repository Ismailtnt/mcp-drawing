"""Confinement of all file access to approved input roots and the output directory.

Clients never send filesystem paths.  They send *file identifiers* of the form
``<root>/<relative/path>`` where ``<root>`` is the name of a configured input
root.  Resolution rejects absolute paths, drive letters, UNC paths, ``..``
segments, NUL bytes and anything whose fully-resolved (symlink-followed) path
escapes the root.
"""

from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ALLOWED_INPUT_EXTENSIONS = frozenset({".pdf", ".dxf"})
_DRIVE = re.compile(r"^[A-Za-z]:")
_MAX_ID_LEN = 1024


class PathSecurityError(PermissionError):
    """Raised for any path that is not inside an approved location. Message is client-safe."""


@dataclass(frozen=True)
class ResolvedFile:
    file_id: str
    root: str
    path: Path  # absolute, resolved; never returned to clients


def _check_identifier(file_id: str) -> list[str]:
    if not isinstance(file_id, str) or not file_id or len(file_id) > _MAX_ID_LEN:
        raise PathSecurityError("Invalid file identifier")
    if "\x00" in file_id or any(ord(c) < 32 for c in file_id):
        raise PathSecurityError("Invalid characters in file identifier")
    if "\\" in file_id:
        raise PathSecurityError("Backslashes are not allowed in file identifiers; use '/'")
    if file_id.startswith(("/", "~")) or _DRIVE.match(file_id) or file_id.startswith("//"):
        raise PathSecurityError("Absolute paths are not allowed; use '<root>/<relative path>'")
    parts = PurePosixPath(file_id).parts
    if any(p in ("..", ".") for p in file_id.split("/")):
        raise PathSecurityError("Relative path traversal ('..' or '.') is not allowed")
    if len(parts) < 2:
        raise PathSecurityError("File identifier must be '<root>/<relative path>'")
    return list(parts)


class PathManager:
    def __init__(self, input_roots: dict[str, Path], output_dir: Path) -> None:
        self.roots: dict[str, Path] = {}
        for name, p in input_roots.items():
            rp = p.expanduser().resolve()
            if not rp.is_dir():
                raise ValueError(f"Input root '{name}' does not exist or is not a directory")
            self.roots[name] = rp
        output_dir = output_dir.expanduser()
        output_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir = output_dir.resolve()
        for name, rp in self.roots.items():
            if self.output_dir == rp or self.output_dir.is_relative_to(rp):
                raise ValueError(f"Output directory must not be inside input root '{name}'")

    # ------------------------------------------------------------------ input
    def resolve_input(self, file_id: str, allowed_roots: set[str] | None = None) -> ResolvedFile:
        parts = _check_identifier(file_id)
        root_name, rel = parts[0], parts[1:]
        if root_name not in self.roots or (allowed_roots is not None and root_name not in allowed_roots):
            # same message for unknown and forbidden roots: do not leak root names
            raise PathSecurityError(f"Unknown or unauthorised root '{root_name}'")
        root = self.roots[root_name]
        candidate = root.joinpath(*rel)
        try:
            resolved = candidate.resolve(strict=True)
        except (FileNotFoundError, NotADirectoryError):
            raise PathSecurityError("File not found") from None
        except (OSError, RuntimeError):  # symlink loops etc.
            raise PathSecurityError("File cannot be resolved") from None
        if not resolved.is_relative_to(root):
            raise PathSecurityError("Path escapes the approved directory")
        if not resolved.is_file():
            raise PathSecurityError("Not a regular file")
        if resolved.suffix.lower() not in ALLOWED_INPUT_EXTENSIONS:
            raise PathSecurityError("File type not allowed (only .pdf and .dxf)")
        return ResolvedFile(file_id="/".join(parts), root=root_name, path=resolved)

    def list_files(
        self, allowed_roots: set[str] | None, pattern_ext: set[str] | None = None, limit: int = 1000
    ) -> tuple[list[tuple[str, int, float]], bool]:
        """List (file_id, size, mtime) of drawing files; symlinks escaping a root are skipped."""
        exts = pattern_ext or set(ALLOWED_INPUT_EXTENSIONS)
        out: list[tuple[str, int, float]] = []
        truncated = False
        for name, root in sorted(self.roots.items()):
            if allowed_roots is not None and name not in allowed_roots:
                continue
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                for fn in sorted(filenames):
                    if fn.startswith(".") or Path(fn).suffix.lower() not in exts:
                        continue
                    p = Path(dirpath) / fn
                    try:
                        rp = p.resolve(strict=True)
                    except OSError:
                        continue
                    if not rp.is_relative_to(root) or not rp.is_file():
                        continue
                    if len(out) >= limit:
                        truncated = True
                        return out, truncated
                    st = rp.stat()
                    rel = p.relative_to(root).as_posix()
                    out.append((f"{name}/{rel}", st.st_size, st.st_mtime))
        return out, truncated

    # ------------------------------------------------------------------ output
    def principal_output_dir(self, principal_key: str) -> Path:
        """Per-principal output directory (session/user isolation of generated artefacts)."""
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", principal_key)[:64] or "anonymous"
        d = self.output_dir / safe
        d.mkdir(parents=True, exist_ok=True)
        return d

    def new_artifact_path(self, principal_key: str, suffix: str) -> tuple[str, Path]:
        if suffix not in (".png", ".json", ".csv"):
            raise PathSecurityError("Output type not allowed")
        artifact_id = f"art_{secrets.token_hex(12)}{suffix}"
        return artifact_id, self.principal_output_dir(principal_key) / artifact_id

    def resolve_artifact(self, principal_key: str, artifact_id: str) -> Path:
        if not re.fullmatch(r"art_[0-9a-f]{24}\.(png|json|csv)", artifact_id or ""):
            raise PathSecurityError("Invalid artifact identifier")
        p = (self.principal_output_dir(principal_key) / artifact_id).resolve()
        if not p.is_relative_to(self.output_dir) or not p.is_file():
            raise PathSecurityError("Artifact not found")
        return p
