from __future__ import annotations

import os
from pathlib import Path

import pytest

from drawing_assistant.config import Settings
from drawing_assistant.mcp.context import AppContext
from drawing_assistant.security.authorization import ALL_SCOPES, Principal
from tests.fixtures import factories

# Local test servers must never be reached through an outbound proxy.
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"


@pytest.fixture(scope="session")
def sample_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("drawings")
    factories.make_floor_plan_pdf(d / "floor_plan.pdf")
    factories.make_multipage_pdf(d / "multipage.pdf")
    factories.make_scanned_pdf(d / "scanned.pdf")
    factories.make_empty_pdf(d / "empty.pdf")
    factories.make_floor_plan_dxf(d / "floor_plan.dxf")
    factories.make_floor_plan_dxf(d / "unitless.dxf", insunits=0)
    factories.make_floor_plan_dxf(d / "no_units.dxf", insunits=None)
    factories.make_cyclic_block_dxf(d / "cyclic.dxf")
    factories.make_mirrored_ocs_dxf(d / "mirrored.dxf")
    (d / "malformed.pdf").write_bytes(b"%PDF-1.7\nthis is not really a pdf\n%%EOF")
    (d / "recoverable.dxf").write_text(
        "0\nSECTION\n2\nENTITIES\n0\nLINE\n8\n0\n10\nnot-a-number\n", encoding="utf-8"
    )
    (d / "malformed.dxf").write_bytes(b"this is not a dxf file\n")
    (d / "corrupt.dxf").write_bytes(bytes((i * 37 + 11) % 256 for i in range(3000)))
    (d / "fake.pdf").write_bytes(b"MZ\x90\x00 executable pretending to be a pdf")
    (d / "notes.txt").write_text("not a drawing")
    (d / "sub").mkdir()
    factories.make_floor_plan_pdf(d / "sub" / "nested.pdf")
    return d


@pytest.fixture()
def settings(sample_dir: Path, tmp_path: Path) -> Settings:
    return Settings(
        app_env="test",
        input_roots={"samples": sample_dir},
        output_dir=tmp_path / "out",
        max_file_size_mb=5,
        processing_timeout_s=30,
    )


@pytest.fixture()
def app(settings: Settings) -> AppContext:
    return AppContext.create(settings, remote=False)


@pytest.fixture()
def principal() -> Principal:
    return Principal(subject="tester", client_id="tests", issuer=None, scopes=ALL_SCOPES, auth_method="local")
