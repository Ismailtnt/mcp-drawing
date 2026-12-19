"""Command-line entry point.

python -m drawing_assistant                      # transport from MCP_TRANSPORT (default stdio)
python -m drawing_assistant --transport http     # remote Streamable HTTP
python -m drawing_assistant hash-key             # print a new dev API key and its SHA-256 digest
"""

from __future__ import annotations

import argparse
import secrets
import sys

from pydantic import ValidationError

from .config import load_settings
from .logging_config import configure_logging


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="drawing-assistant", description="AI Drawing Assistant MCP server")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "hash-key", "check-config"])
    parser.add_argument("--transport", choices=["stdio", "http", "streamable-http"], default=None)
    parser.add_argument("--env-file", default=".env")
    args = parser.parse_args(argv)

    if args.command == "hash-key":
        from .security.authentication import hash_api_key

        key = secrets.token_urlsafe(32)
        print(f"API key (give to the client, store securely): {key}")
        print(f"DEV_API_KEY_HASHES entry (server config):      {hash_api_key(key)}")
        return 0

    overrides: dict[str, object] = {}
    if args.transport:
        overrides["mcp_transport"] = (
            "streamable-http" if args.transport in ("http", "streamable-http") else "stdio"
        )
    try:
        settings = load_settings(args.env_file, **overrides)
    except ValidationError as exc:
        print(f"Configuration error:\n{exc}", file=sys.stderr)
        return 2
    configure_logging(settings.log_level, settings.log_file)

    if args.command == "check-config":
        safe = settings.model_dump(mode="json", exclude={"dev_api_key_hashes"})
        print(safe, file=sys.stderr)
        return 0

    from .mcp.transport import run_http, run_stdio

    try:
        if settings.mcp_transport == "stdio":
            run_stdio(settings)
        else:
            run_http(settings)
    except ValueError as exc:  # e.g. missing input roots
        print(f"Startup error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
