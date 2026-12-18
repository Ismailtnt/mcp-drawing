"""Application configuration loaded from environment variables (optionally a .env file).

All settings are validated with Pydantic.  Insecure combinations (for example an
unauthenticated remote server in production) are rejected at load time rather
than discovered at runtime.
"""

from __future__ import annotations

import os
from enum import StrEnum
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator, model_validator


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class AuthMode(StrEnum):
    OAUTH = "oauth"  # JWT access tokens issued by an external OAuth 2.1 authorization server
    DEV_API_KEY = "dev_api_key"  # static hashed bearer keys; development only
    NONE = "none"  # only allowed for local STDIO or loopback development


class Settings(BaseModel):
    """Validated runtime settings."""

    app_env: Environment = Environment.DEVELOPMENT
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_file: Path | None = None

    # Filesystem.  Input roots are named; clients address files as "<root>/<relative path>".
    input_roots: dict[str, Path] = Field(default_factory=lambda: {"samples": Path("samples")})
    output_dir: Path = Path("output")

    # Limits
    max_file_size_mb: float = Field(default=100.0, gt=0)
    max_pdf_pages: int = Field(default=500, gt=0)
    processing_timeout_s: float = Field(default=60.0, gt=0)
    max_concurrent_jobs: int = Field(default=4, gt=0)
    max_elements_per_document: int = Field(default=500_000, gt=0)
    default_result_limit: int = Field(default=100, gt=0)
    max_result_limit: int = Field(default=1000, gt=0)
    max_render_dpi: int = Field(default=300, gt=0)
    max_render_pixels: int = Field(default=40_000_000, gt=0)
    max_inline_image_bytes: int = Field(default=1_500_000, gt=0)
    max_block_nesting_depth: int = Field(default=16, gt=0)
    document_cache_size: int = Field(default=8, ge=0)

    # Transport
    mcp_transport: Literal["stdio", "streamable-http"] = "stdio"
    http_host: str = "127.0.0.1"
    http_port: int = Field(default=8000, gt=0, lt=65536)
    mcp_path: str = "/mcp"
    public_base_url: str | None = None  # e.g. https://drawings.example.com (no trailing slash)
    allowed_hosts: list[str] = Field(
        default_factory=list
    )  # Host header allowlist for DNS-rebinding protection
    # Browser Origin allowlist (exact origins, e.g. https://inspector.example.com). Requests without an
    # Origin header (server-to-server clients) are unaffected; loopback origins are always allowed.
    allowed_origins: list[str] = Field(default_factory=list)
    stateless_http: bool = False

    # Authentication
    auth_mode: AuthMode = AuthMode.NONE
    oauth_issuer: str | None = None
    oauth_jwks_url: str | None = None
    oauth_audience: str | None = None
    oauth_algorithms: list[str] = Field(default_factory=lambda: ["RS256", "ES256"])
    oauth_required_scopes: list[str] = Field(default_factory=lambda: ["drawings:read"])
    oauth_leeway_s: int = Field(default=30, ge=0, le=300)
    dev_api_key_hashes: list[str] = Field(default_factory=list)  # sha256 hex digests of dev keys

    # Authorization
    access_policy_file: Path | None = None
    enabled_tools: list[str] | None = None  # None = all tools

    @field_validator("mcp_path")
    @classmethod
    def _path_starts_with_slash(cls, v: str) -> str:
        if not v.startswith("/"):
            raise ValueError("MCP_PATH must start with '/'")
        return v.rstrip("/") or "/"

    @field_validator("public_base_url")
    @classmethod
    def _strip_slash(cls, v: str | None) -> str | None:
        return v.rstrip("/") if v else v

    @field_validator("allowed_origins")
    @classmethod
    def _valid_origins(cls, v: list[str]) -> list[str]:
        out = []
        for o in v:
            o = o.rstrip("/")
            if "*" in o or o == "null" or not o.startswith(("https://", "http://")) or o.count("/") != 2:
                raise ValueError(
                    f"ALLOWED_ORIGINS entries must be exact origins like https://host[:port], got {o!r}"
                )
            out.append(o)
        return out

    @field_validator("dev_api_key_hashes")
    @classmethod
    def _valid_hashes(cls, v: list[str]) -> list[str]:
        for h in v:
            if len(h) != 64 or any(c not in "0123456789abcdef" for c in h.lower()):
                raise ValueError("DEV_API_KEY_HASHES must contain sha256 hex digests, not raw keys")
        return [h.lower() for h in v]

    @model_validator(mode="after")
    def _security_checks(self) -> Settings:
        remote = self.mcp_transport == "streamable-http"
        loopback = self.http_host in ("127.0.0.1", "localhost", "::1")
        if (
            remote
            and self.auth_mode == AuthMode.NONE
            and (self.app_env == Environment.PRODUCTION or not loopback)
        ):
            raise ValueError(
                "Refusing to start an unauthenticated remote MCP server. "
                "Set AUTH_MODE=oauth (or dev_api_key for local development)."
            )
        if self.app_env == Environment.PRODUCTION and self.auth_mode == AuthMode.DEV_API_KEY:
            raise ValueError("AUTH_MODE=dev_api_key is not permitted when APP_ENV=production.")
        if self.auth_mode == AuthMode.OAUTH:
            missing = [
                n
                for n, val in (
                    ("OAUTH_ISSUER", self.oauth_issuer),
                    ("OAUTH_JWKS_URL", self.oauth_jwks_url),
                    ("OAUTH_AUDIENCE", self.oauth_audience),
                    ("PUBLIC_BASE_URL", self.public_base_url),
                )
                if not val
            ]
            if missing:
                raise ValueError(f"AUTH_MODE=oauth requires: {', '.join(missing)}")
            bad_algs = [a for a in self.oauth_algorithms if a.upper() in ("NONE",) or a.startswith("HS")]
            if bad_algs:
                raise ValueError(f"Insecure or symmetric JWT algorithms are not allowed: {bad_algs}")
        if (
            self.app_env == Environment.PRODUCTION
            and self.auth_mode == AuthMode.OAUTH
            and self.access_policy_file is None
        ):
            raise ValueError(
                "Production OAuth deployments require ACCESS_POLICY_FILE (per-user root access; default deny)."
            )
        if self.auth_mode == AuthMode.DEV_API_KEY and not self.dev_api_key_hashes:
            raise ValueError("AUTH_MODE=dev_api_key requires DEV_API_KEY_HASHES")
        if (
            self.app_env == Environment.PRODUCTION
            and remote
            and not (self.public_base_url or "").startswith("https://")
        ):
            raise ValueError("Production remote deployments require an https:// PUBLIC_BASE_URL")
        if not self.input_roots:
            raise ValueError("At least one input root is required")
        for name in self.input_roots:
            if not name or "/" in name or "\\" in name or name in (".", ".."):
                raise ValueError(f"Invalid input root name: {name!r}")
        return self

    @property
    def max_file_size_bytes(self) -> int:
        return int(self.max_file_size_mb * 1024 * 1024)

    @property
    def resource_url(self) -> str | None:
        return f"{self.public_base_url}{self.mcp_path}" if self.public_base_url else None


def _split(value: str) -> list[str]:
    return [p.strip() for p in value.split(",") if p.strip()]


def _parse_roots(value: str) -> dict[str, Path]:
    """Parse ``name=path;name2=path2``.  A bare path gets the name of its final directory."""
    roots: dict[str, Path] = {}
    for part in value.split(";"):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            name, path = part.split("=", 1)
        else:
            path = part
            name = Path(part).name
        roots[name.strip()] = Path(path.strip()).expanduser()
    return roots


_ENV_MAP: dict[str, tuple[str, object]] = {
    "APP_ENV": ("app_env", str),
    "LOG_LEVEL": ("log_level", lambda v: v.upper()),
    "LOG_FILE": ("log_file", Path),
    "INPUT_ROOTS": ("input_roots", _parse_roots),
    "OUTPUT_DIR": ("output_dir", Path),
    "MAX_FILE_SIZE_MB": ("max_file_size_mb", float),
    "MAX_PDF_PAGES": ("max_pdf_pages", int),
    "PROCESSING_TIMEOUT_S": ("processing_timeout_s", float),
    "MAX_CONCURRENT_JOBS": ("max_concurrent_jobs", int),
    "MAX_ELEMENTS_PER_DOCUMENT": ("max_elements_per_document", int),
    "DEFAULT_RESULT_LIMIT": ("default_result_limit", int),
    "MAX_RESULT_LIMIT": ("max_result_limit", int),
    "MAX_RENDER_DPI": ("max_render_dpi", int),
    "MAX_RENDER_PIXELS": ("max_render_pixels", int),
    "MAX_INLINE_IMAGE_BYTES": ("max_inline_image_bytes", int),
    "MAX_BLOCK_NESTING_DEPTH": ("max_block_nesting_depth", int),
    "DOCUMENT_CACHE_SIZE": ("document_cache_size", int),
    "MCP_TRANSPORT": ("mcp_transport", str),
    "HTTP_HOST": ("http_host", str),
    "HTTP_PORT": ("http_port", int),
    "MCP_PATH": ("mcp_path", str),
    "PUBLIC_BASE_URL": ("public_base_url", str),
    "ALLOWED_HOSTS": ("allowed_hosts", _split),
    "ALLOWED_ORIGINS": ("allowed_origins", _split),
    "STATELESS_HTTP": ("stateless_http", lambda v: v.lower() in ("1", "true", "yes")),
    "AUTH_MODE": ("auth_mode", str),
    "OAUTH_ISSUER": ("oauth_issuer", str),
    "OAUTH_JWKS_URL": ("oauth_jwks_url", str),
    "OAUTH_AUDIENCE": ("oauth_audience", str),
    "OAUTH_ALGORITHMS": ("oauth_algorithms", _split),
    "OAUTH_REQUIRED_SCOPES": ("oauth_required_scopes", _split),
    "OAUTH_LEEWAY_S": ("oauth_leeway_s", int),
    "DEV_API_KEY_HASHES": ("dev_api_key_hashes", _split),
    "ACCESS_POLICY_FILE": ("access_policy_file", Path),
    "ENABLED_TOOLS": ("enabled_tools", _split),
}


def load_settings(env_file: str | Path | None = ".env", **overrides: object) -> Settings:
    """Load settings from the process environment (after reading ``env_file`` if present)."""
    if env_file and Path(env_file).is_file():
        load_dotenv(env_file, override=False)
    data: dict[str, object] = {}
    for env_name, (field, conv) in _ENV_MAP.items():
        raw = os.environ.get(env_name)
        if raw is None or raw == "":
            continue
        data[field] = conv(raw)  # type: ignore[operator]
    data.update(overrides)
    return Settings(**data)
