"""Transports: local STDIO and remote Streamable HTTP (official SDK implementations)."""

from __future__ import annotations

import logging
from urllib.parse import urlparse

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..config import Settings
from .server import SERVER_VERSION, build_server

log = logging.getLogger("drawing_assistant.transport")


def transport_security(settings: Settings) -> TransportSecuritySettings:
    """Host-header allowlist (DNS-rebinding protection).

    Hosts come from ALLOWED_HOSTS plus the host of PUBLIC_BASE_URL; loopback hosts
    are always allowed for local development and health checks behind a proxy.
    """
    hosts = list(settings.allowed_hosts)
    if settings.public_base_url:
        netloc = urlparse(settings.public_base_url).netloc
        if netloc:
            hosts.append(netloc)
    hosts += ["127.0.0.1:*", "localhost:*", "[::1]:*", "127.0.0.1", "localhost"]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=sorted(set(hosts)),
        allowed_origins=sorted({*settings.allowed_origins, "http://127.0.0.1:*", "http://localhost:*"}),
    )


def _add_health_route(server: MCPServer) -> None:
    @server.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> Response:  # unauthenticated liveness probe; reveals nothing sensitive
        return JSONResponse({"status": "ok", "version": SERVER_VERSION})


def build_http_app(settings: Settings) -> Starlette:
    server, _ = build_server(settings, remote=True)
    _add_health_route(server)
    app = server.streamable_http_app(
        streamable_http_path=settings.mcp_path,
        stateless_http=settings.stateless_http,
        transport_security=transport_security(settings),
        host=settings.http_host,
    )
    log.info(
        "http.app_built",
        extra={
            "path": settings.mcp_path,
            "auth_mode": settings.auth_mode.value,
            "stateless": settings.stateless_http,
        },
    )
    return app


def run_stdio(settings: Settings) -> None:
    server, _ = build_server(settings, remote=False)
    log.info("startup", extra={"transport": "stdio", "roots": sorted(settings.input_roots)})
    try:
        server.run("stdio")
    finally:
        log.info("shutdown", extra={"transport": "stdio"})


def run_http(settings: Settings) -> None:
    import uvicorn

    app = build_http_app(settings)
    log.info(
        "startup",
        extra={
            "transport": "streamable-http",
            "host": settings.http_host,
            "port": settings.http_port,
            "auth_mode": settings.auth_mode.value,
            "env": settings.app_env.value,
        },
    )
    try:
        uvicorn.run(
            app,
            host=settings.http_host,
            port=settings.http_port,
            log_level=settings.log_level.lower(),
            proxy_headers=True,
            forwarded_allow_ips="127.0.0.1",
            server_header=False,
            log_config=None,
        )
    finally:
        log.info("shutdown", extra={"transport": "streamable-http"})
