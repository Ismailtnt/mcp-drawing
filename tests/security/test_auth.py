from __future__ import annotations

import json
import time
from pathlib import Path

import anyio
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import ValidationError

from drawing_assistant.config import Settings
from drawing_assistant.security.authentication import DevApiKeyVerifier, JWTTokenVerifier, hash_api_key
from drawing_assistant.security.authorization import (
    SCOPE_EXPORT,
    SCOPE_READ,
    AccessPolicy,
    AuthorizationError,
    Principal,
)

ISSUER = "https://idp.example.test/"
AUDIENCE = "https://drawings.example.test/mcp"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class _StaticJWK:
    def __init__(self, key):
        self.key = key


class FakeJWKClient:
    """Stands in for PyJWKClient (no network)."""

    def get_signing_key_from_jwt(self, token):
        return _StaticJWK(KEY.public_key())


def make_token(key=KEY, alg="RS256", **overrides):
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "user-1",
        "iat": now,
        "exp": now + 300,
        "scope": f"{SCOPE_READ} {SCOPE_EXPORT}",
        "azp": "claude-client",
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm=alg)


@pytest.fixture()
def verifier():
    return JWTTokenVerifier(ISSUER, "https://unused/jwks", AUDIENCE, ["RS256"], jwk_client=FakeJWKClient())


def verify(v, token):
    return anyio.run(v.verify_token, token)


class TestJWT:
    def test_valid_token(self, verifier):
        tok = verify(verifier, make_token())
        assert tok is not None and tok.subject == "user-1" and tok.client_id == "claude-client"
        assert set(tok.scopes) == {SCOPE_READ, SCOPE_EXPORT} and tok.claims == {"iss": ISSUER}

    def test_scp_list_claim(self, verifier):
        tok = verify(verifier, make_token(scope=None, scp=[SCOPE_READ]))
        assert tok.scopes == [SCOPE_READ]

    @pytest.mark.parametrize(
        "overrides",
        [
            {"exp": int(time.time()) - 3600},
            {"aud": "https://someone-else/mcp"},
            {"iss": "https://evil.example/"},
            {"sub": None},
            {"nbf": int(time.time()) + 3600},
        ],
    )
    def test_invalid_claims_rejected(self, verifier, overrides):
        assert verify(verifier, make_token(**overrides)) is None

    def test_wrong_signature_rejected(self, verifier):
        assert verify(verifier, make_token(key=OTHER_KEY)) is None

    def test_symmetric_alg_confusion_rejected(self, verifier):
        # HS256 token "signed" with a guessable secret must never be accepted
        tok = jwt.encode(
            {"iss": ISSUER, "aud": AUDIENCE, "sub": "x", "iat": 1, "exp": 9999999999},
            "s" * 32,
            algorithm="HS256",
        )
        assert verify(verifier, tok) is None

    def test_garbage_rejected(self, verifier):
        assert verify(verifier, "not-a-jwt") is None


class TestDevKeys:
    def test_accepts_known_key_only(self):
        v = DevApiKeyVerifier([hash_api_key("k1"), hash_api_key("k2")])
        assert anyio.run(v.verify_token, "k2").client_id.startswith("devkey-")
        assert anyio.run(v.verify_token, "nope") is None
        assert anyio.run(v.verify_token, "") is None


class TestConfig:
    def test_remote_without_auth_refused_on_public_interface(self, tmp_path):
        with pytest.raises(ValidationError, match="unauthenticated"):
            Settings(mcp_transport="streamable-http", http_host="0.0.0.0", auth_mode="none")

    def test_remote_without_auth_refused_in_production(self):
        with pytest.raises(ValidationError, match="unauthenticated"):
            Settings(app_env="production", mcp_transport="streamable-http", auth_mode="none")

    def test_loopback_dev_without_auth_allowed(self):
        assert Settings(mcp_transport="streamable-http", http_host="127.0.0.1", auth_mode="none")

    def test_dev_keys_refused_in_production(self):
        with pytest.raises(ValidationError, match="not permitted"):
            Settings(app_env="production", auth_mode="dev_api_key", dev_api_key_hashes=[hash_api_key("x")])

    @pytest.mark.parametrize(
        "origin", ["*", "https://*.example.com", "null", "example.com", "https://a.com/path"]
    )
    def test_wildcard_or_malformed_origins_rejected(self, origin):
        with pytest.raises(ValidationError, match="ALLOWED_ORIGINS"):
            Settings(allowed_origins=[origin])

    def test_exact_origin_accepted(self):
        assert Settings(allowed_origins=["https://inspector.example.com/"]).allowed_origins == [
            "https://inspector.example.com"
        ]

    def test_raw_keys_rejected(self):
        with pytest.raises(ValidationError, match="sha256"):
            Settings(auth_mode="dev_api_key", dev_api_key_hashes=["my-plain-secret"])

    def test_oauth_requires_settings(self):
        with pytest.raises(ValidationError, match="OAUTH_ISSUER"):
            Settings(auth_mode="oauth")

    def test_oauth_rejects_hs_algorithms(self):
        with pytest.raises(ValidationError, match="symmetric"):
            Settings(
                auth_mode="oauth",
                oauth_issuer=ISSUER,
                oauth_jwks_url="https://x/jwks",
                oauth_audience=AUDIENCE,
                public_base_url="https://d.example",
                oauth_algorithms=["HS256"],
            )

    def test_production_requires_https(self):
        with pytest.raises(ValidationError, match="https"):
            Settings(
                app_env="production",
                mcp_transport="streamable-http",
                auth_mode="oauth",
                oauth_issuer=ISSUER,
                oauth_jwks_url="https://x/jwks",
                oauth_audience=AUDIENCE,
                public_base_url="http://d.example",
                access_policy_file="policy.json",
            )

    def test_production_oauth_requires_policy(self):
        with pytest.raises(ValidationError, match="ACCESS_POLICY_FILE"):
            Settings(
                app_env="production",
                mcp_transport="streamable-http",
                auth_mode="oauth",
                oauth_issuer=ISSUER,
                oauth_jwks_url="https://x/jwks",
                oauth_audience=AUDIENCE,
                public_base_url="https://d.example",
            )

    def test_load_settings_from_env(self, monkeypatch, tmp_path):
        from drawing_assistant.config import load_settings

        monkeypatch.setenv("INPUT_ROOTS", f"projA={tmp_path};projB={tmp_path}")
        monkeypatch.setenv("MAX_FILE_SIZE_MB", "12.5")
        monkeypatch.setenv("ENABLED_TOOLS", "inspect_pdf,inspect_dxf")
        s = load_settings(None)
        assert set(s.input_roots) == {"projA", "projB"}
        assert s.max_file_size_bytes == int(12.5 * 1024 * 1024)
        assert s.enabled_tools == ["inspect_pdf", "inspect_dxf"]


class TestAuthorization:
    def _p(self, scopes=(SCOPE_READ,), subject="alice", client="c1"):
        return Principal(
            subject=subject, client_id=client, issuer=ISSUER, scopes=frozenset(scopes), auth_method="oauth"
        )

    def test_scope_required(self):
        policy = AccessPolicy(None, None)
        policy.authorize_tool(self._p(), "inspect_pdf", SCOPE_READ)
        with pytest.raises(AuthorizationError, match="scope"):
            policy.authorize_tool(self._p(), "export_drawing_csv", SCOPE_EXPORT)

    def test_tool_allowlist(self):
        policy = AccessPolicy(None, {"inspect_pdf"})
        with pytest.raises(AuthorizationError, match="disabled"):
            policy.authorize_tool(self._p(), "inspect_dxf", SCOPE_READ)

    def test_policy_file_binding(self, tmp_path: Path):
        f = tmp_path / "policy.json"
        f.write_text(
            json.dumps(
                {
                    "default": {"roots": []},
                    "principals": {
                        "alice": {"roots": ["projA"], "tools": ["inspect_pdf"]},
                        "client:svc": {"roots": None},
                    },
                }
            )
        )
        policy = AccessPolicy.load(f, None)
        alice = policy.bind(self._p())
        assert alice.roots == frozenset({"projA"}) and alice.tools == frozenset({"inspect_pdf"})
        with pytest.raises(AuthorizationError, match="Not authorised"):
            policy.authorize_tool(alice, "inspect_dxf", SCOPE_READ)
        svc = policy.bind(self._p(subject="robot", client="svc"))
        assert svc.roots is None  # all roots
        nobody = policy.bind(self._p(subject="mallory", client="x"))
        assert nobody.roots == frozenset()  # default deny

    def test_principal_key_is_stable_and_opaque(self):
        a = self._p()
        assert a.key == self._p().key and "alice" not in a.key and len(a.key) == 32
        assert a.key != self._p(subject="bob").key
