"""MCP server construction: registers all drawing tools on the SDK's MCPServer."""

from __future__ import annotations

from importlib import resources

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer

from ..config import AuthMode, Settings
from ..security.authentication import DevApiKeyVerifier, JWTTokenVerifier
from ..security.authorization import SCOPE_READ
from .context import AppContext
from .tools import analysis, export, extraction, inspection, visualization

SERVER_NAME = "drawing-assistant"
SERVER_VERSION = "0.1.0"

ALL_TOOLS = (
    "list_drawing_files",
    "inspect_pdf",
    "inspect_dxf",
    "extract_pdf_text",
    "extract_pdf_geometry",
    "extract_dxf_entities",
    "extract_dxf_layers",
    "extract_dxf_blocks",
    "extract_dxf_dimensions",
    "get_drawing_summary",
    "calculate_distance",
    "calibrate_drawing_scale",
    "measure_element",
    "find_intersections",
    "find_nearby_elements",
    "analyze_spatial_relationships",
    "render_pdf_page",
    "create_geometry_overlay",
    "highlight_elements",
    "export_drawing_json",
    "export_drawing_csv",
)


def _instructions() -> str:
    return (
        resources.files("drawing_assistant.ai")
        .joinpath("assistant_guidelines.md")
        .read_text(encoding="utf-8")
    )


def _auth(settings: Settings, remote: bool) -> tuple[AuthSettings | None, object | None]:
    if not remote or settings.auth_mode == AuthMode.NONE:
        return None, None
    if settings.auth_mode == AuthMode.OAUTH:
        assert settings.oauth_issuer and settings.oauth_jwks_url and settings.oauth_audience
        verifier: object = JWTTokenVerifier(
            issuer=settings.oauth_issuer,
            jwks_url=settings.oauth_jwks_url,
            audience=settings.oauth_audience,
            algorithms=settings.oauth_algorithms,
            leeway_s=settings.oauth_leeway_s,
        )
        auth = AuthSettings(
            issuer_url=settings.oauth_issuer,
            resource_server_url=settings.resource_url,
            required_scopes=settings.oauth_required_scopes,
            validate_token_resource=False,  # audience is validated by JWTTokenVerifier
        )
        return auth, verifier
    # DEV_API_KEY: SDK still needs an issuer URL for metadata; there is no real authorization server.
    verifier = DevApiKeyVerifier(settings.dev_api_key_hashes)
    base = settings.public_base_url or f"http://{settings.http_host}:{settings.http_port}"
    auth = AuthSettings(
        issuer_url=base,
        resource_server_url=None,
        required_scopes=[SCOPE_READ],
    )
    return auth, verifier


def build_server(
    settings: Settings, remote: bool = False, app: AppContext | None = None
) -> tuple[MCPServer, AppContext]:
    app = app or AppContext.create(settings, remote)
    auth, verifier = _auth(settings, remote)
    server = MCPServer(
        SERVER_NAME,
        title="AI Drawing Assistant",
        description="Deterministic PDF/DXF engineering drawing analysis (inspection, extraction, measurement, "
        "spatial analysis, previews, exports).",
        instructions=_instructions(),
        version=SERVER_VERSION,
        token_verifier=verifier,  # type: ignore[arg-type]
        auth=auth,
        log_level=settings.log_level,
    )
    for module in (inspection, extraction, analysis, visualization, export):
        module.register(server, app)
    # Remove tools disabled by configuration so they are not even discoverable.
    if settings.enabled_tools is not None:
        unknown = set(settings.enabled_tools) - set(ALL_TOOLS)
        if unknown:
            raise ValueError(f"ENABLED_TOOLS contains unknown tools: {sorted(unknown)}")
        for name in ALL_TOOLS:
            if name not in settings.enabled_tools:
                server.remove_tool(name)

    @server.prompt(name="analyze_drawing", description="Guided, evidence-based analysis of one drawing")
    def analyze_drawing(file_id: str) -> str:
        tmpl = (
            resources.files("drawing_assistant.ai").joinpath("prompts/analyze_drawing.md").read_text("utf-8")
        )
        return tmpl.replace("{file_id}", file_id)

    return server, app
