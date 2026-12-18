"""Authorization: scopes per tool, tool allowlisting and per-principal root access.

Access policy file (JSON)::

    {
      "default": {"roots": [], "tools": null},
      "principals": {
        "auth0|user-123":        {"roots": ["projectA"], "tools": null},
        "client:claude-connector": {"roots": ["projectA", "projectB"],
                                    "tools": ["inspect_pdf", "extract_pdf_text"]}
      }
    }

Principals are matched by token subject (``sub``) first, then by
``client:<client_id>``.  ``tools: null`` means every enabled tool.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field

SCOPE_READ = "drawings:read"
SCOPE_EXPORT = "drawings:export"
ALL_SCOPES = frozenset({SCOPE_READ, SCOPE_EXPORT})


class AuthorizationError(PermissionError):
    """Client-safe authorization failure."""


@dataclass(frozen=True)
class Principal:
    subject: str
    client_id: str
    issuer: str | None
    scopes: frozenset[str]
    auth_method: str  # "oauth" | "dev_api_key" | "local"
    roots: frozenset[str] | None = None  # None = all configured roots
    tools: frozenset[str] | None = None  # None = all enabled tools
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def key(self) -> str:
        """Stable, non-reversible identifier used for per-principal state and output isolation."""
        raw = f"{self.issuer or ''}|{self.subject}|{self.client_id}"
        return hashlib.sha256(raw.encode()).hexdigest()[:32]


class PolicyEntry(BaseModel):
    roots: list[str] | None = Field(default_factory=list)
    tools: list[str] | None = None


class AccessPolicyFile(BaseModel):
    default: PolicyEntry = Field(default_factory=PolicyEntry)
    principals: dict[str, PolicyEntry] = Field(default_factory=dict)


class AccessPolicy:
    def __init__(self, policy: AccessPolicyFile | None, enabled_tools: set[str] | None) -> None:
        self.policy = policy
        self.enabled_tools = enabled_tools

    @staticmethod
    def load(path: Path | None, enabled_tools: list[str] | None) -> AccessPolicy:
        policy = None
        if path is not None:
            policy = AccessPolicyFile.model_validate(json.loads(path.read_text(encoding="utf-8")))
        return AccessPolicy(policy, set(enabled_tools) if enabled_tools else None)

    def entry_for(self, subject: str, client_id: str) -> PolicyEntry | None:
        if self.policy is None:
            return None
        return (
            self.policy.principals.get(subject)
            or self.policy.principals.get(f"client:{client_id}")
            or self.policy.default
        )

    def bind(self, principal: Principal) -> Principal:
        """Attach root/tool restrictions from the policy to an authenticated principal."""
        entry = self.entry_for(principal.subject, principal.client_id)
        if entry is None:
            return principal
        return Principal(
            subject=principal.subject,
            client_id=principal.client_id,
            issuer=principal.issuer,
            scopes=principal.scopes,
            auth_method=principal.auth_method,
            roots=frozenset(entry.roots) if entry.roots is not None else None,
            tools=frozenset(entry.tools) if entry.tools is not None else None,
        )

    def is_tool_enabled(self, tool: str) -> bool:
        return self.enabled_tools is None or tool in self.enabled_tools

    def authorize_tool(self, principal: Principal, tool: str, required_scope: str) -> None:
        if not self.is_tool_enabled(tool):
            raise AuthorizationError(f"Tool '{tool}' is disabled on this server")
        if principal.tools is not None and tool not in principal.tools:
            raise AuthorizationError(f"Not authorised to use tool '{tool}'")
        if required_scope not in principal.scopes:
            raise AuthorizationError(f"Missing required scope '{required_scope}'")
