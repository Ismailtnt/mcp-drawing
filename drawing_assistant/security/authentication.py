"""Bearer-token verification for the remote (Streamable HTTP) transport.

Production mode (``AUTH_MODE=oauth``): this server is an OAuth 2.1 *resource
server*.  Access tokens are JWTs issued by an external authorization server
(Auth0, Okta, Microsoft Entra ID, Keycloak, ...).  They are validated locally
against the issuer's JWKS: signature (asymmetric algorithms only), ``iss``,
``aud``, ``exp``/``nbf``/``iat`` and required scopes.  The MCP SDK publishes
RFC 9728 Protected Resource Metadata so MCP clients such as Claude can discover
the authorization server.

Development mode (``AUTH_MODE=dev_api_key``): static bearer keys compared by
SHA-256 digest in constant time.  Refused when ``APP_ENV=production``.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from typing import Any

import anyio.to_thread
import jwt
from jwt import PyJWKClient
from mcp.server.auth.provider import AccessToken

from .authorization import ALL_SCOPES

log = logging.getLogger("drawing_assistant.auth")


def _scopes_from_claims(claims: dict[str, Any]) -> list[str]:
    raw = claims.get("scope", claims.get("scp", []))
    if isinstance(raw, str):
        return [s for s in raw.split() if s]
    if isinstance(raw, list):
        return [str(s) for s in raw]
    return []


class JWTTokenVerifier:
    """Validates JWT access tokens against a JWKS endpoint (implements the SDK TokenVerifier protocol)."""

    def __init__(
        self,
        issuer: str,
        jwks_url: str,
        audience: str,
        algorithms: list[str],
        leeway_s: int = 30,
        jwk_client: Any | None = None,
    ) -> None:
        self.issuer = issuer
        self.audience = audience
        self.algorithms = algorithms
        self.leeway_s = leeway_s
        self._jwks = jwk_client or PyJWKClient(jwks_url, cache_keys=True, lifespan=3600, timeout=10)

    def _decode(self, token: str) -> dict[str, Any]:
        signing_key = self._jwks.get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=self.algorithms,
            audience=self.audience,
            issuer=self.issuer,
            leeway=self.leeway_s,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = await anyio.to_thread.run_sync(self._decode, token)
        except jwt.ExpiredSignatureError:
            log.warning("auth.reject", extra={"reason": "expired"})
            return None
        except jwt.InvalidTokenError as exc:
            log.warning("auth.reject", extra={"reason": type(exc).__name__})
            return None
        except Exception as exc:  # JWKS fetch failures etc. -> deny
            log.error("auth.error", extra={"reason": type(exc).__name__})
            return None
        return AccessToken(
            token=token,
            client_id=str(claims.get("client_id") or claims.get("azp") or claims["sub"]),
            scopes=_scopes_from_claims(claims),
            expires_at=int(claims["exp"]),
            subject=str(claims["sub"]),
            claims={"iss": claims["iss"]},
        )


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class DevApiKeyVerifier:
    """Development-only static bearer keys (stored as SHA-256 digests, never plaintext)."""

    def __init__(self, key_hashes: list[str], scopes: list[str] | None = None) -> None:
        if not key_hashes:
            raise ValueError("At least one key hash is required")
        self._hashes = [bytes.fromhex(h) for h in key_hashes]
        self._scopes = scopes or sorted(ALL_SCOPES)

    async def verify_token(self, token: str) -> AccessToken | None:
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        matched = None
        for h in self._hashes:  # compare against all to keep timing uniform
            if hmac.compare_digest(digest, h):
                matched = h
        if matched is None:
            log.warning("auth.reject", extra={"reason": "unknown_api_key"})
            return None
        key_id = "devkey-" + matched.hex()[:8]
        return AccessToken(token=token, client_id=key_id, scopes=list(self._scopes), subject=key_id)
