from __future__ import annotations

import os
from pathlib import Path

import pytest

from drawing_assistant.security.file_validator import FileValidationError, validate_input_file
from drawing_assistant.security.path_manager import PathManager, PathSecurityError
from tests.fixtures.factories import make_floor_plan_pdf


@pytest.fixture()
def pm(sample_dir, tmp_path) -> PathManager:
    return PathManager({"samples": sample_dir}, tmp_path / "out")


@pytest.mark.parametrize(
    "bad",
    [
        "../etc/passwd",
        "samples/../../etc/passwd.pdf",
        "samples/./floor_plan.pdf",
        "/etc/passwd",
        "/samples/floor_plan.pdf",
        "C:/Windows/win.ini",
        "c:\\Windows\\win.ini",
        "samples\\floor_plan.pdf",
        "\\\\server\\share\\x.pdf",
        "//server/share/x.pdf",
        "~/secret.pdf",
        "samples/floor_plan.pdf\x00.txt",
        "samples",
        "",
        "x" * 2000,
    ],
)
def test_rejects_traversal_and_absolute(pm, bad):
    with pytest.raises(PathSecurityError):
        pm.resolve_input(bad)


def test_resolves_valid_file(pm, sample_dir):
    rf = pm.resolve_input("samples/floor_plan.pdf")
    assert rf.path == (sample_dir / "floor_plan.pdf").resolve()
    assert rf.file_id == "samples/floor_plan.pdf"
    assert pm.resolve_input("samples/sub/nested.pdf").root == "samples"


def test_unknown_root_and_unauthorised_root_same_error(pm):
    with pytest.raises(PathSecurityError, match="Unknown or unauthorised"):
        pm.resolve_input("secret/plan.pdf")
    with pytest.raises(PathSecurityError, match="Unknown or unauthorised"):
        pm.resolve_input("samples/floor_plan.pdf", allowed_roots={"other"})


def test_invalid_extension(pm):
    with pytest.raises(PathSecurityError, match="type not allowed"):
        pm.resolve_input("samples/notes.txt")


def test_missing_file(pm):
    with pytest.raises(PathSecurityError, match="not found"):
        pm.resolve_input("samples/does_not_exist.pdf")


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_symlink_escape_blocked(tmp_path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    secret = make_floor_plan_pdf(outside / "secret.pdf")
    (root / "link.pdf").symlink_to(secret)
    (root / "linkdir").symlink_to(outside, target_is_directory=True)
    inside = make_floor_plan_pdf(root / "real.pdf")
    (root / "ok_link.pdf").symlink_to(inside)
    pm = PathManager({"r": root}, tmp_path / "out")
    with pytest.raises(PathSecurityError, match="escapes"):
        pm.resolve_input("r/link.pdf")
    with pytest.raises(PathSecurityError, match="escapes"):
        pm.resolve_input("r/linkdir/secret.pdf")
    assert pm.resolve_input("r/ok_link.pdf").path == inside.resolve()
    listed = {f for f, _, _ in pm.list_files(None)[0]}
    assert listed == {"r/real.pdf", "r/ok_link.pdf"}


def test_list_files_respects_roots_and_extensions(pm):
    files, truncated = pm.list_files(None)
    ids = {f for f, _, _ in files}
    assert "samples/notes.txt" not in ids and "samples/floor_plan.pdf" in ids
    assert "samples/sub/nested.pdf" in ids and not truncated
    assert pm.list_files({"nope"})[0] == []
    few, truncated = pm.list_files(None, limit=2)
    assert len(few) == 2 and truncated


def test_output_dir_not_inside_input(sample_dir):
    with pytest.raises(ValueError):
        PathManager({"s": sample_dir}, sample_dir / "out")


def test_artifact_ids_validated_and_isolated(pm):
    aid, path = pm.new_artifact_path("alice", ".png")
    path.write_bytes(b"x")
    assert pm.resolve_artifact("alice", aid) == path.resolve()
    with pytest.raises(PathSecurityError):
        pm.resolve_artifact("bob", aid)  # other principal cannot read it
    for bad in ("../alice/" + aid, "art_123.png", aid.replace(".png", ".exe"), "/etc/passwd"):
        with pytest.raises(PathSecurityError):
            pm.resolve_artifact("alice", bad)
    with pytest.raises(PathSecurityError):
        pm.new_artifact_path("alice", ".sh")


def test_file_size_limit(sample_dir):
    with pytest.raises(FileValidationError, match="limit"):
        validate_input_file(sample_dir / "floor_plan.dxf", max_size_bytes=1000)


def test_magic_bytes(sample_dir, tmp_path):
    with pytest.raises(FileValidationError, match="signature"):
        validate_input_file(sample_dir / "fake.pdf", 10_000_000)
    assert validate_input_file(sample_dir / "floor_plan.pdf", 10_000_000) == "pdf"
    assert validate_input_file(sample_dir / "floor_plan.dxf", 10_000_000) == "dxf"
    bad = tmp_path / "x.dxf"
    bad.write_bytes(b"\x00\x01\x02binary junk")
    with pytest.raises(FileValidationError):
        validate_input_file(bad, 10_000_000)
    empty = tmp_path / "e.pdf"
    empty.write_bytes(b"")
    with pytest.raises(FileValidationError, match="empty"):
        validate_input_file(empty, 10_000_000)


def test_no_absolute_paths_in_listing(pm):
    for fid, _, _ in pm.list_files(None)[0]:
        assert not Path(fid).is_absolute() and str(pm.roots["samples"]) not in fid
