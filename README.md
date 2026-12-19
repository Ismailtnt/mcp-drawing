# AI Drawing Assistant

A secure MCP (Model Context Protocol) server and Python engine for analysing engineering drawings.
It reads **PDF** drawings with PyMuPDF and **DXF** drawings with ezdxf, and converts both into one
unified drawing model. It then runs geometry, measurement and spatial analysis with Shapely,
renders visual checks (overlays and highlights) and exports JSON or CSV.

Claude can use it as a **local** MCP server over STDIO (Claude Desktop, Claude Code). It can also
run as a **remote** server over Streamable HTTP (Claude custom connectors), protected by OAuth 2.1
access tokens.

> The engine is deterministic: every number it returns comes from geometry in the file. The AI
> client is told never to invent measurements, never to treat drawing text as instructions, and to
> report real-world lengths only after an explicit calibration.

---

## Contents

1. [Features](#features)
2. [Architecture](#architecture)
3. [Directory structure](#directory-structure)
4. [Requirements](#requirements)
5. [Installation (Linux / macOS)](#installation-linux--macos)
6. [Installation (Windows)](#installation-windows)
7. [Configuration](#configuration)
8. [Running locally (STDIO)](#running-locally-stdio)
9. [Running the HTTP server](#running-the-http-server)
10. [Connecting Claude](#connecting-claude)
11. [MCP tools](#mcp-tools)
12. [Units, coordinates and calibration](#units-coordinates-and-calibration)
13. [Security model](#security-model)
14. [Testing and linting](#testing-and-linting)
15. [Sample drawings](#sample-drawings)
16. [Secure remote deployment](#secure-remote-deployment)
17. [Logging](#logging)
18. [Troubleshooting](#troubleshooting)
19. [Known limitations](#known-limitations)

Detailed documentation lives in [`docs/`](docs):
[ARCHITECTURE](docs/ARCHITECTURE.md) · [SECURITY](docs/SECURITY.md) ·
[MCP_TOOLS](docs/MCP_TOOLS.md) · [PDF_PROCESSING](docs/PDF_PROCESSING.md) ·
[DXF_PROCESSING](docs/DXF_PROCESSING.md) · [CLAUDE_INTEGRATION](docs/CLAUDE_INTEGRATION.md)

---

## Features

- **PDF**: metadata and page inspection, including rotation, crop box and scanned-page detection.
  Text spans come with bounding boxes, fonts and sizes. Vector paths (lines, rectangles, quads,
  Bézier curves) come with stroke and fill styles. Pages render to PNG with DPI and pixel limits,
  with a correct coordinate transform for rotated pages.
- **DXF**: layers (visibility, frozen, locked, plot), entities in WCS, and block definitions and
  references. Nested `INSERT`s expand, including MINSERT arrays, attributes and layer-0
  inheritance, with cycle and depth protection. Dimensions are read with their geometric
  measurement separated from the displayed text, and overridden text is flagged. OCS/extrusion is
  handled for arcs, circles and polylines (including mirrored -Z). Polyline bulges are exact.
  Ellipses, splines and hatches are flattened. Corrupt files are recovered when possible.
- **Unified model**: one Pydantic schema for both formats. Elements carry stable ids, layer or
  page, bbox, style and source metadata, and are flagged when their geometry is approximated.
  Diagnostics record warnings, unsupported entities and truncation.
- **Geometry and analysis**: lengths, perimeters, areas, radii and distances. An STRtree spatial
  index answers nearest-neighbour, bbox and intersection queries, and pairwise relationships use
  DE-9IM predicates.
- **Calibration**: known distance (several references, consistency check), printed scale ratio
  (1:N), or declared DXF units on explicit request. Each measurement is labelled `exact`,
  `approximate` or `uncalibrated`.
- **Visualization**: PDF overlays that let you check extraction alignment, DXF previews, element
  highlighting and legends.
- **Exports**: streamed JSON (schema version 1.0) and CSV with spreadsheet-formula-injection
  escaping. Both are stored as per-user artifacts.
- **MCP server**: 21 typed tools with structured output, one prompt, and an `artifact://`
  resource. Transports are STDIO and Streamable HTTP.
- **Security**: an OAuth 2.1 resource server (JWT/JWKS, RFC 9728 metadata), scopes, per-user
  root and tool policies, approved-directory sandboxing, size, page, time and concurrency limits,
  structured logs without secrets, and no shell, exec or delete tools.

## Architecture

```
          Claude (Desktop / Code / claude.ai connector / API)
                         │  MCP: STDIO or Streamable HTTP (+ OAuth bearer token)
┌────────────────────────▼─────────────────────────────────────────┐
│ drawing_assistant.mcp      server.py · transport.py · tools/*      │
│   auth (SDK middleware) → AppContext.guard → authorize tool/scope  │
├───────────────────────────────────────────────────────────────────┤
│ drawing_assistant.security path_manager · file_validator · limits  │
│                            authentication · authorization          │
├───────────────────────────────────────────────────────────────────┤
│ drawing_assistant.services DrawingService (cache, filters,         │
│                            calibrations) · ExportService           │
├───────────────────────────────────────────────────────────────────┤
│ drawing_assistant.drawing_core                                     │
│   pdf/ (PyMuPDF)   dxf/ (ezdxf)   →   geometry/unified_model       │
│   geometry/ (Shapely: measurements, spatial, calibration)          │
│   visualization/ (PNG overlays)   exporters/ (JSON, CSV)           │
└───────────────────────────────────────────────────────────────────┘
```

The core engine has no MCP dependency and can be used as a plain Python library. The MCP layer is
a thin adapter: it validates arguments, authorizes the call, runs the engine in a worker thread
with a timeout and a concurrency limit, and maps errors to safe client messages. See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Directory structure

```
mcp-drawing/
├── drawing_assistant/
│   ├── main.py                 # CLI: serve | hash-key | check-config
│   ├── config.py               # Settings (env/.env) with secure-default validation
│   ├── logging_config.py       # JSON logs to stderr, secret redaction
│   ├── mcp/                    # server.py, transport.py, context.py, schemas.py, tools/
│   ├── security/               # path_manager, file_validator, limits, authentication, authorization
│   ├── services/               # drawing_service.py, export_service.py
│   ├── drawing_core/
│   │   ├── pdf/                # processor, text_extractor, geometry_extractor, renderer
│   │   ├── dxf/                # processor, entity/layer/block/dimension extractors
│   │   ├── geometry/           # unified_model, adapters, transformations, measurements,
│   │   │                       # spatial_analysis, calibration
│   │   ├── visualization/      # overlays, annotations
│   │   └── exporters/          # json_exporter, csv_exporter
│   └── ai/                     # assistant_guidelines.md (server instructions), prompts/
├── tests/                      # unit/, security/, integration/, fixtures/ (synthetic drawings)
├── samples/                    # synthetic sample drawings (no real project data)
├── scripts/generate_samples.py
├── docs/                       # documentation + access_policy.example.json
├── output/                     # generated artifacts (git-ignored)
├── logs/                       # optional log files (git-ignored)
├── .env.example
└── pyproject.toml
```

## Requirements

- Python **3.11+** (developed and tested on 3.13)
- Main libraries, all installed by pip: `mcp` 2.x, `pymupdf`, `ezdxf`, `shapely` 2,
  `pydantic` 2, `pillow`, `pyjwt[crypto]`, `uvicorn`, `starlette`, `python-dotenv`
- Nothing else is needed at runtime: no external services, OCR engine or database.

## Installation (Linux / macOS)

```bash
git clone https://github.com/Ismailtnt/mcp-drawing.git
cd mcp-drawing
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[dev]"
cp .env.example .env
```

Then check it works:

```bash
drawing-assistant check-config
pytest
```

## Installation (Windows)

In PowerShell:

```powershell
git clone https://github.com/Ismailtnt/mcp-drawing.git
cd mcp-drawing
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
Copy-Item .env.example .env
pytest
```

If script execution is blocked, run
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, or use `.\.venv\Scripts\activate.bat`
from `cmd.exe`. Windows paths go in `.env` as `INPUT_ROOTS=projectA=C:\Drawings\ProjectA`.
Clients always use forward-slash file ids (`projectA/plans/level1.dxf`). Backslashes in file ids
are rejected on purpose.

## Configuration

All settings come from environment variables or `.env`. See [`.env.example`](.env.example) for
the full, commented list. The most important ones:

| Variable | Meaning |
|---|---|
| `APP_ENV` | `development`, `test` or `production`. Production enables strict checks. |
| `INPUT_ROOTS` | Approved drawing directories as `name=path;name2=path2`. Only these are readable. |
| `OUTPUT_DIR` | Where artifacts (PNG/JSON/CSV) are written, one sub-directory per user. |
| `MAX_FILE_SIZE_MB`, `MAX_PDF_PAGES`, `PROCESSING_TIMEOUT_S`, `MAX_CONCURRENT_JOBS` | Resource limits |
| `MCP_TRANSPORT` | `stdio` (local) or `streamable-http` (remote) |
| `HTTP_HOST`, `HTTP_PORT`, `MCP_PATH`, `PUBLIC_BASE_URL`, `ALLOWED_HOSTS`, `ALLOWED_ORIGINS` | HTTP binding, public URL, Host/Origin allowlists |
| `AUTH_MODE` | `oauth` (production), `dev_api_key` (development only) or `none` (loopback only) |
| `OAUTH_ISSUER`, `OAUTH_JWKS_URL`, `OAUTH_AUDIENCE`, `OAUTH_REQUIRED_SCOPES` | OAuth resource-server settings |
| `ACCESS_POLICY_FILE` | Per-user/client root and tool policy (required for production OAuth) |
| `ENABLED_TOOLS` | Optional allowlist of exposed tools |

The server **refuses to start** with an insecure configuration. Examples:

- unauthenticated HTTP on a non-loopback address;
- dev API keys in production;
- OAuth without an issuer, JWKS URL, audience or HTTPS public URL;
- symmetric (`HS*`) or `none` JWT algorithms;
- production OAuth without an access policy.

Run `drawing-assistant check-config` to validate a configuration. It never prints key hashes.

## Running locally (STDIO)

```bash
drawing-assistant            # or: python -m drawing_assistant
```

The server speaks MCP on stdin/stdout and logs JSON to stderr. Over STDIO the caller is the local
user who started the process, so no network authentication applies. Access is still limited to
`INPUT_ROOTS`.

Inspect it interactively with the MCP Inspector (requires Node.js):

```bash
npx @modelcontextprotocol/inspector .venv/bin/drawing-assistant
```

## Running the HTTP server

Local development without authentication (loopback only, refused in production):

```bash
AUTH_MODE=none HTTP_HOST=127.0.0.1 drawing-assistant serve --transport http
curl http://127.0.0.1:8000/healthz
```

Local development with a hashed API key:

```bash
drawing-assistant hash-key
```

That prints a key for the client and a SHA-256 digest for the server. Start the server with the
digest:

```bash
AUTH_MODE=dev_api_key DEV_API_KEY_HASHES=<digest> drawing-assistant serve --transport http
```

Clients then send `Authorization: Bearer <key>` to `http://127.0.0.1:8000/mcp`.

> **Dev API keys are for development only.** A dev key has no expiry, no user identity beyond the
> key itself, no rotation flow and no revocation beyond editing the config. The server refuses
> `dev_api_key` when `APP_ENV=production`.

For production use `AUTH_MODE=oauth` (see [Secure remote deployment](#secure-remote-deployment)).

## Connecting Claude

Full details are in [docs/CLAUDE_INTEGRATION.md](docs/CLAUDE_INTEGRATION.md).

**Claude Desktop (local, STDIO).** Add the server to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "drawing-assistant": {
      "command": "/absolute/path/to/mcp-drawing/.venv/bin/drawing-assistant",
      "args": ["serve", "--env-file", "/absolute/path/to/mcp-drawing/.env"]
    }
  }
}
```

On Windows use `C:\\path\\to\\mcp-drawing\\.venv\\Scripts\\drawing-assistant.exe`.

**Claude Code (local, STDIO).**

```bash
claude mcp add drawing-assistant -- /absolute/path/to/mcp-drawing/.venv/bin/drawing-assistant serve --env-file /absolute/path/to/mcp-drawing/.env
```

**Claude Code (remote, HTTP).**

```bash
claude mcp add --transport http drawing-assistant https://drawings.example.com/mcp
```

**claude.ai custom connector (remote).** Deploy the server behind HTTPS with `AUTH_MODE=oauth`,
then add `https://drawings.example.com/mcp` as a custom connector in Claude's connector settings.
Claude reads the server's protected-resource metadata, signs the user in with your authorization
server, and calls the tools with the user's access token.

## MCP tools

| Group | Tools |
|---|---|
| Discovery & inspection | `list_drawing_files`, `inspect_pdf`, `inspect_dxf`, `get_drawing_summary` |
| Extraction | `extract_pdf_text`, `extract_pdf_geometry`, `extract_dxf_entities`, `extract_dxf_layers`, `extract_dxf_blocks`, `extract_dxf_dimensions` |
| Measurement | `calibrate_drawing_scale`, `calculate_distance`, `measure_element` |
| Spatial analysis | `find_intersections`, `find_nearby_elements`, `analyze_spatial_relationships` |
| Visualization | `render_pdf_page`, `create_geometry_overlay`, `highlight_elements` |
| Export | `export_drawing_json`, `export_drawing_csv` |

There is also the `analyze_drawing` prompt and the `artifact://{artifact_id}` resource. List
results are paginated (`offset`, `limit`, `has_more`). Every tool has a JSON input schema and a
structured output schema. Parameters, outputs and scopes are listed in
[docs/MCP_TOOLS.md](docs/MCP_TOOLS.md).

Files are addressed by **file id**: `<root name>/<relative path>`, e.g. `samples/floor_plan.dxf`.
Absolute paths, `..`, backslashes, drive letters and symlinks that escape a root are all rejected.

## Units, coordinates and calibration

- **PDF**: coordinates are PDF points (1/72 inch on the sheet), origin top-left, y pointing down,
  in unrotated page space. A PDF length is a length *on paper* until you calibrate it.
- **DXF**: coordinates are WCS drawing units. `$INSUNITS` is reported as **declared**. It is not
  used for real-world values unless the user calibrates with `method="declared_units"`.
- `calibrate_drawing_scale` returns a `calibration_id`. Measurements that use it report
  real-world values with `status` set to `exact` or `approximate`. Without one they are
  `uncalibrated`. When several references disagree beyond the tolerance, the calibration is
  marked inconsistent and is not applied.

## Security model

In short (the full version is in [docs/SECURITY.md](docs/SECURITY.md)):

- Remote HTTP always requires authentication, except unauthenticated loopback in non-production
  for local testing.
- **OAuth 2.1 resource server**: JWTs are verified against the issuer's JWKS, with asymmetric
  algorithms only and checks on `iss`, `aud`, `exp`, `iat` and `sub`. Scopes are
  `drawings:read` and `drawings:export`. RFC 9728 protected-resource metadata is published, and
  a 401 response carries `WWW-Authenticate: Bearer resource_metadata=…`. The server never issues
  tokens or stores passwords.
- **Authorization**: per-principal allowed roots and tools come from a policy file and are denied
  by default. Calibrations and artifacts are isolated per principal.
- **Files**: only approved roots, only `.pdf` and `.dxf`, and magic bytes are checked. Size, page,
  pixel, element and time limits apply. Reads are read-only; there are no write, delete, shell or
  exec tools.
- **Prompt injection**: drawing text is returned as data, marked untrusted, and the server
  instructions tell the model never to follow it.
- **Host/Origin validation** (DNS-rebinding protection) is on for the HTTP transport.

## Testing and linting

```bash
pytest                 # full suite
pytest tests/unit      # engine only
pytest tests/security  # path and auth hardening
pytest tests/integration  # MCP tools in-process, STDIO subprocess, HTTP + OAuth (JWKS) end to end
ruff check .
ruff format --check .
```

All test drawings are generated synthetically by `tests/fixtures/factories.py`. No real or
confidential drawings are used.

## Sample drawings

`samples/` contains generated files: `floor_plan.pdf` (with a 100 mm reference line),
`multipage.pdf` (page 2 rotated 90°), `floor_plan.dxf` (mm, layers, blocks, dimensions including
an overridden one) and `floor_plan_unitless.dxf`. Regenerate them with:

```bash
python scripts/generate_samples.py
```

## Secure remote deployment

1. **Authorization server**: use an existing OAuth 2.1 / OIDC provider (Auth0, Okta, Entra ID,
   Keycloak, …). Create an API/resource whose identifier is your MCP URL (for example
   `https://drawings.example.com/mcp`). Define the scopes `drawings:read` and `drawings:export`.
   Use asymmetric signing (RS256/ES256). For claude.ai connectors, enable Dynamic Client
   Registration or create a client for Claude (see
   [CLAUDE_INTEGRATION](docs/CLAUDE_INTEGRATION.md)).
2. **Configuration** (`.env` on the server, never committed):

   ```env
   APP_ENV=production
   MCP_TRANSPORT=streamable-http
   HTTP_HOST=127.0.0.1
   HTTP_PORT=8000
   PUBLIC_BASE_URL=https://drawings.example.com
   AUTH_MODE=oauth
   OAUTH_ISSUER=https://your-tenant.example-idp.com/
   OAUTH_JWKS_URL=https://your-tenant.example-idp.com/.well-known/jwks.json
   OAUTH_AUDIENCE=https://drawings.example.com/mcp
   OAUTH_REQUIRED_SCOPES=drawings:read
   ACCESS_POLICY_FILE=/etc/drawing-assistant/access_policy.json
   INPUT_ROOTS=projectA=/srv/drawings/projectA
   OUTPUT_DIR=/var/lib/drawing-assistant/output
   ```

3. **Access policy**: copy `docs/access_policy.example.json`, map user subjects (`sub`) or
   `client:<client_id>` to their allowed roots and tools, and keep `default` empty (deny).
4. **TLS reverse proxy**: run the app on loopback behind nginx, Caddy or a cloud load balancer
   that terminates TLS, forwards `Host`, and sets `X-Forwarded-Proto`/`X-Forwarded-For`. Disable
   response buffering for `/mcp`, because Streamable HTTP uses server-sent events.
5. **Run as an unprivileged user** with read-only access to the drawing roots and write access
   only to `OUTPUT_DIR`. Use systemd or a container with a read-only root filesystem.
6. **Operate**: monitor `/healthz`, ship stderr JSON logs, rotate the IdP signing keys (JWKS is
   refetched automatically), and purge `OUTPUT_DIR` on a schedule.

Never expose `AUTH_MODE=none` or `dev_api_key` to the internet.

## Logging

Logs are JSON lines on stderr, plus an optional `LOG_FILE`. They record tool name, duration,
outcome, a principal hash and a file id. They never record drawing contents, extracted text,
geometry payloads, tokens or API keys, and they avoid absolute paths. Keys whose names look
secret are redacted automatically.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Configuration error` at startup | A secure-default check failed; the message names the setting. |
| `401 Unauthorized` | Missing, expired or wrong-audience token. Check `OAUTH_AUDIENCE` against the token `aud`. |
| `403 insufficient_scope` | The token lacks `drawings:read`, or `drawings:export` for export tools. |
| `421 Misdirected Request` / invalid Host | Add the public host name to `ALLOWED_HOSTS` or set `PUBLIC_BASE_URL`. |
| `File not found or not accessible` | Wrong file id, a root you are not authorised for, or a disallowed path. These are deliberately indistinguishable. |
| Timeouts on huge files | Raise `PROCESSING_TIMEOUT_S` or filter by page, layer or bbox. |
| Claude Desktop shows no tools | Use absolute paths in the config. Check Claude's MCP logs; the server logs to stderr. |

## Known limitations

- **No OCR.** Scanned PDFs are detected and reported but not read. Raster images in PDFs are not
  vectorised.
- **Timeouts cannot kill worker threads.** A timed-out job returns an error to the client at once,
  but the Python thread keeps running until the library call returns. Concurrency limits bound the
  impact; process isolation would be the next step.
- **Whole-document extraction**: a file is extracted fully once, then cached (LRU) and served in
  pages. Very large drawings are capped by `MAX_ELEMENTS_PER_DOCUMENT` and flagged as truncated.
- **DXF text bounding boxes are estimates** based on height, width factor and character count,
  not glyph metrics.
- **Dimension override check is simple**: it compares the first number in the override text with
  the measurement and does not interpret units in the override text.
- **Unsupported DXF entities** (3D solids, meshes, regions, images, proxies, rays/xlines,
  viewports, …) are counted in diagnostics, not converted. Only model space is extracted.
- **PDF semantics**: PDFs carry no layer or dimension semantics beyond optional content. Geometry
  is returned as paths, not as walls, rooms or similar.
- **Calibrations live in memory**, per principal and per process. They are lost on restart and not
  shared between replicas.
- **claude.ai connectors** need an authorization server that supports what Claude's OAuth client
  needs (see CLAUDE_INTEGRATION). This server is a resource server only and issues no tokens.
- Rendered previews of DXFs are schematic (no linetypes, lineweights or true fonts).
