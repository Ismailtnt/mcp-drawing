"""Application context shared by all MCP tools, and the per-call guard."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

from ..config import AuthMode, Settings
from ..drawing_core.dxf.processor import DxfProcessingError
from ..drawing_core.geometry.calibration import CalibrationError
from ..drawing_core.pdf.processor import PdfProcessingError
from ..security.authorization import ALL_SCOPES, AccessPolicy, AuthorizationError, Principal
from ..security.file_validator import FileValidationError
from ..security.limits import JobLimiter, ProcessingTimeout
from ..security.path_manager import PathManager, PathSecurityError
from ..services.drawing_service import DrawingService, ServiceError
from ..services.export_service import ExportService

log = logging.getLogger("drawing_assistant.tools")
T = TypeVar("T")

# Exceptions whose messages are written to be safe for clients.
_SAFE_ERRORS = (
    PathSecurityError,
    FileValidationError,
    AuthorizationError,
    ServiceError,
    PdfProcessingError,
    DxfProcessingError,
    CalibrationError,
    ProcessingTimeout,
)


@dataclass
class AppContext:
    settings: Settings
    paths: PathManager
    drawings: DrawingService
    exports: ExportService
    policy: AccessPolicy
    limiter: JobLimiter
    remote: bool  # True when serving over HTTP

    @staticmethod
    def create(settings: Settings, remote: bool) -> AppContext:
        paths = PathManager(settings.input_roots, settings.output_dir)
        drawings = DrawingService(settings, paths)
        return AppContext(
            settings=settings,
            paths=paths,
            drawings=drawings,
            exports=ExportService(drawings),
            policy=AccessPolicy.load(settings.access_policy_file, settings.enabled_tools),
            limiter=JobLimiter(settings.max_concurrent_jobs, settings.processing_timeout_s),
            remote=remote,
        )

    def current_principal(self) -> Principal:
        tok = get_access_token()
        if tok is None:
            if self.remote and self.settings.auth_mode != AuthMode.NONE:
                # The HTTP layer should already have rejected this; fail closed regardless.
                raise AuthorizationError("Authentication required")
            p = Principal(
                subject="local",
                client_id="local",
                issuer=None,
                scopes=ALL_SCOPES,
                auth_method="local" if not self.remote else "unauthenticated-loopback",
            )
        else:
            p = Principal(
                subject=tok.subject or tok.client_id,
                client_id=tok.client_id,
                issuer=str((tok.claims or {}).get("iss")) if (tok.claims or {}).get("iss") else None,
                scopes=frozenset(tok.scopes),
                auth_method=self.settings.auth_mode.value,
            )
        return self.policy.bind(p)

    async def guard(self, tool: str, scope: str, fn: Callable[[Principal], Awaitable[T]]) -> T:
        """Authorize, time, log and translate errors for one tool call."""
        start = time.perf_counter()
        principal: Principal | None = None
        try:
            principal = self.current_principal()
            self.policy.authorize_tool(principal, tool, scope)
            result = await fn(principal)
        except ToolError:
            self._log(tool, principal, start, "error", "tool_error")
            raise
        except AuthorizationError as exc:
            self._log(tool, principal, start, "denied", type(exc).__name__)
            raise ToolError(str(exc)) from None
        except _SAFE_ERRORS as exc:
            self._log(tool, principal, start, "error", type(exc).__name__)
            raise ToolError(str(exc)) from None
        except ValidationError as exc:
            fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
            self._log(tool, principal, start, "error", "ValidationError")
            raise ToolError(f"Invalid arguments: {', '.join(fields) or 'input'}") from None
        except Exception:
            log.exception("tool.crash", extra={"tool": tool})
            self._log(tool, principal, start, "error", "internal")
            raise ToolError("Internal error while processing the drawing. The incident was logged.") from None
        self._log(tool, principal, start, "ok", None)
        return result

    def _log(
        self, tool: str, principal: Principal | None, start: float, outcome: str, err: str | None
    ) -> None:
        log.info(
            "tool.call",
            extra={
                "tool": tool,
                "outcome": outcome,
                "error_type": err,
                "duration_ms": round((time.perf_counter() - start) * 1000, 1),
                "principal": principal.key[:12] if principal else None,
                "auth_method": principal.auth_method if principal else None,
            },
        )

    async def run(self, fn: Callable[..., T], *args: object) -> T:
        return await self.limiter.run(fn, *args)
