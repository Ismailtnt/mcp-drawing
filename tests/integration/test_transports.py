"""Transport tests: real STDIO subprocess and real Streamable HTTP server (uvicorn) with auth."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import anyio
import httpx2
import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

from drawing_assistant.config import Settings
from drawing_assistant.mcp.transport import build_http_app
from drawing_assistant.security.authentication import hash_api_key

ROOT = Path(__file__).resolve().parents[2]
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def serve(app, port: int) -> Iterator[str]:
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    deadline = time.time() + 10
    while not server.started:
        if time.time() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        th.join(timeout=10)


# ------------------------------------------------------------------ STDIO
def test_stdio_transport(sample_dir, tmp_path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "drawing_assistant", "--transport", "stdio", "--env-file", ""],
        cwd=str(ROOT),
        env={
            "INPUT_ROOTS": f"samples={sample_dir}",
            "OUTPUT_DIR": str(tmp_path / "out"),
            "LOG_LEVEL": "WARNING",
            "PYTHONPATH": str(ROOT),
        },
    )

    async def main():
        async with Client(params) as c:
            tools = (await c.list_tools()).tools
            res = await c.call_tool("inspect_dxf", {"file_id": "samples/floor_plan.dxf"})
            return tools, res

    tools, res = anyio.run(main)
    assert len(tools) == 21
    assert not res.is_error and res.structured_content["declared_units"] == "mm"


# ------------------------------------------------------------------ HTTP + dev API key
@pytest.fixture()
def dev_key_settings(sample_dir, tmp_path):
    port = free_port()
    s = Settings(
        app_env="development",
        input_roots={"samples": sample_dir},
        output_dir=tmp_path / "out",
        mcp_transport="streamable-http",
        http_host="127.0.0.1",
        http_port=port,
        auth_mode="dev_api_key",
        dev_api_key_hashes=[hash_api_key("test-key-123")],
    )
    return s


def test_http_requires_authentication(dev_key_settings):
    s = dev_key_settings
    with serve(build_http_app(s), s.http_port) as base:
        r = httpx2.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r.status_code == 401
        assert r.headers["www-authenticate"].startswith("Bearer")
        r = httpx2.post(
            f"{base}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": "Bearer wrong-key"},
        )
        assert r.status_code == 401
        h = httpx2.get(f"{base}/healthz")
        assert h.status_code == 200 and h.json()["status"] == "ok"


def test_http_rejects_foreign_host_header(dev_key_settings):
    s = dev_key_settings
    with serve(build_http_app(s), s.http_port) as base:
        r = httpx2.post(
            f"{base}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={
                "Authorization": "Bearer test-key-123",
                "Host": "evil.example.com",
                "Accept": "application/json, text/event-stream",
            },
        )
        assert r.status_code == 421


def test_http_origin_allowlist(dev_key_settings):
    s = dev_key_settings.model_copy(update={"allowed_origins": ["https://inspector.example.com"]})
    hdrs = {"Authorization": "Bearer test-key-123", "Accept": "application/json, text/event-stream"}
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }
    with serve(build_http_app(s), s.http_port) as base:
        bad = httpx2.post(f"{base}/mcp", json=body, headers={**hdrs, "Origin": "https://evil.example.com"})
        assert bad.status_code == 403
        ok = httpx2.post(
            f"{base}/mcp", json=body, headers={**hdrs, "Origin": "https://inspector.example.com"}
        )
        assert ok.status_code == 200
        no_origin = httpx2.post(f"{base}/mcp", json=body, headers=hdrs)
        assert no_origin.status_code == 200


def test_http_full_session_with_dev_key(dev_key_settings):
    s = dev_key_settings
    with serve(build_http_app(s), s.http_port) as base:

        async def main():
            async with httpx2.AsyncClient(headers={"Authorization": "Bearer test-key-123"}, timeout=30) as h:
                async with Client(streamable_http_client(f"{base}/mcp", http_client=h)) as c:
                    tools = (await c.list_tools()).tools
                    res = await c.call_tool("get_drawing_summary", {"file_id": "samples/floor_plan.pdf"})
                    return tools, res

        tools, res = anyio.run(main)
        assert len(tools) == 21
        assert not res.is_error and res.structured_content["summary"]["format"] == "pdf"


# ------------------------------------------------------------------ HTTP + OAuth (JWT / JWKS)
@contextmanager
def jwks_server() -> Iterator[str]:
    jwk = json.loads(RSAAlgorithm.to_jwk(KEY.public_key()))
    jwk.update({"kid": "test-kid", "use": "sig", "alg": "RS256"})
    body = json.dumps({"keys": [jwk]}).encode()

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}/jwks.json"
    finally:
        httpd.shutdown()


def token(scopes: str, aud: str, iss: str, sub: str = "user-42") -> str:
    now = int(time.time())
    return jwt.encode(
        {"iss": iss, "aud": aud, "sub": sub, "iat": now, "exp": now + 300, "scope": scopes, "azp": "claude"},
        KEY,
        algorithm="RS256",
        headers={"kid": "test-kid"},
    )


def test_http_oauth_resource_server(sample_dir, tmp_path):
    port = free_port()
    issuer = "https://idp.example.test/"
    base_url = f"http://127.0.0.1:{port}"
    policy = tmp_path / "policy.json"
    policy.write_text(
        json.dumps({"default": {"roots": []}, "principals": {"user-42": {"roots": ["samples"]}}})
    )
    with jwks_server() as jwks:
        s = Settings(
            app_env="development",
            input_roots={"samples": sample_dir},
            output_dir=tmp_path / "out",
            mcp_transport="streamable-http",
            http_port=port,
            auth_mode="oauth",
            oauth_issuer=issuer,
            oauth_jwks_url=jwks,
            oauth_audience=f"{base_url}/mcp",
            public_base_url=base_url,
            access_policy_file=policy,
        )
        with serve(build_http_app(s), port) as base:
            # RFC 9728 protected resource metadata for client discovery
            meta = httpx2.get(f"{base}/.well-known/oauth-protected-resource/mcp").json()
            assert meta["resource"] == f"{base_url}/mcp" and meta["authorization_servers"] == [issuer]
            assert "drawings:read" in meta["scopes_supported"]
            unauth = httpx2.post(f"{base}/mcp", json={})
            assert "resource_metadata=" in unauth.headers["www-authenticate"]

            wrong_aud = token("drawings:read", "https://other/mcp", issuer)
            r = httpx2.post(f"{base}/mcp", json={}, headers={"Authorization": f"Bearer {wrong_aud}"})
            assert r.status_code == 401

            no_scope = token("profile", f"{base_url}/mcp", issuer)
            r = httpx2.post(f"{base}/mcp", json={}, headers={"Authorization": f"Bearer {no_scope}"})
            assert r.status_code == 403  # authenticated but missing drawings:read

            async def session(tok: str):
                async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok}"}, timeout=30) as h:
                    async with Client(streamable_http_client(f"{base}/mcp", http_client=h)) as c:
                        a = await c.call_tool("inspect_pdf", {"file_id": "samples/floor_plan.pdf"})
                        b = await c.call_tool("export_drawing_csv", {"file_id": "samples/floor_plan.pdf"})
                        return a, b

            read_only = token("drawings:read", f"{base_url}/mcp", issuer)
            a, b = anyio.run(session, read_only)
            assert not a.is_error and a.structured_content["page_count"] == 1
            assert b.is_error and "drawings:export" in b.content[0].text  # scope enforced per tool

            full = token("drawings:read drawings:export", f"{base_url}/mcp", issuer)
            a, b = anyio.run(session, full)
            assert not b.is_error

            # Authenticated user without any root in the policy cannot read drawings (least privilege)
            stranger = token("drawings:read", f"{base_url}/mcp", issuer, sub="mallory")

            async def stranger_session():
                async with (
                    httpx2.AsyncClient(headers={"Authorization": f"Bearer {stranger}"}, timeout=30) as h,
                    Client(streamable_http_client(f"{base}/mcp", http_client=h)) as c,
                ):
                    files = await c.call_tool("list_drawing_files", {})
                    insp = await c.call_tool("inspect_pdf", {"file_id": "samples/floor_plan.pdf"})
                    return files, insp

            files, insp = anyio.run(stranger_session)
            assert files.structured_content["files"] == []
            assert insp.is_error and "unauthorised" in insp.content[0].text
