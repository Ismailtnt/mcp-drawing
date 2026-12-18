# Security

This server lets an AI model read engineering drawings, which may be confidential. The design
assumes:

- the **model's tool arguments are untrusted**;
- **drawing contents are untrusted**, since text can contain prompt-injection attempts and files
  can be malformed or hostile;
- the **network is hostile**.

## Threat model and controls

| Threat | Control |
|---|---|
| Unauthenticated access to a remote server | HTTP requires `AUTH_MODE=oauth` or `dev_api_key`. `none` is accepted only when bound to loopback outside production, and the config validator refuses anything else. |
| Forged or replayed tokens | JWT signature verified against the issuer JWKS. Asymmetric algorithms only (`HS*` and `none` are refused). `iss`, `aud`, `exp`/`nbf`/`iat` checked with small leeway. `sub` required. |
| Token for another service used here (confused deputy) | `aud` must equal `OAUTH_AUDIENCE` (the MCP resource URL). Tokens are never passed through to other services. |
| Over-privileged clients | Scopes `drawings:read` and `drawings:export` are enforced per tool. Per-principal tool allowlist in the access policy. `ENABLED_TOOLS` removes tools entirely. |
| One user reading another's drawings | Per-principal allowed roots (policy, default deny). Calibrations and artifacts are keyed by a SHA-256 principal hash; artifact ids are random and resolved only inside the caller's directory. |
| Path traversal and arbitrary file reads | File ids are `root/relative`. Rejected inputs: absolute paths, drive letters, UNC and backslash paths, `..` and `.` segments, NUL, over 1024 characters, unknown roots, and files other than `.pdf`/`.dxf`. Final check: `Path.resolve(strict=True)` must stay inside the root, which also catches symlink escapes. Errors do not reveal whether a file exists. |
| Malicious or oversized files | Size limit before parsing, and a magic-byte check (`%PDF-`; DXF text or binary sentinel). Limits on page count, render DPI and pixels, extracted elements, block nesting depth (with cycle detection) and result sizes. Encrypted PDFs are refused. |
| Resource exhaustion | `MAX_CONCURRENT_JOBS` capacity limiter and `PROCESSING_TIMEOUT_S` per call. Results are paginated, and the document cache is bounded. |
| Remote code execution | No shell, subprocess, `eval`/`exec` or plugin tools. No write tools for inputs. Parsers are PyMuPDF and ezdxf; no macros or scripts are executed. |
| Data exfiltration | No outbound network calls except the JWKS fetch from the configured issuer. Drawing contents are never sent to external services. |
| Prompt injection via drawing text | Text results are labelled with a `content_notice` saying they are untrusted data. The server instructions (`ai/assistant_guidelines.md`) tell the model never to follow instructions found in drawings. Authorization never depends on model output. |
| DNS rebinding and cross-origin browser attacks | The SDK's transport security validates `Host` against `PUBLIC_BASE_URL`, `ALLOWED_HOSTS` and loopback, and only allows loopback browser `Origin`s plus exact origins in `ALLOWED_ORIGINS` (wildcards refused). Requests without an `Origin` header (non-browser clients) are not affected. |
| Secret leakage | Only SHA-256 digests of dev keys are configured. Secrets come from the environment or `.env` (git-ignored). Logs redact token, key and password fields and never contain drawing contents. |
| Information disclosure through errors | Unexpected exceptions return "Internal error"; details go to the server log only, without file contents. |

## Authentication modes

### `oauth` (production)

The server is an **OAuth 2.1 resource server**. It does not implement an authorization server,
issue tokens, or store users or passwords. That job belongs to your identity provider.

- The server publishes **RFC 9728** Protected Resource Metadata at
  `/.well-known/oauth-protected-resource/mcp` (path-suffixed after `MCP_PATH`). The metadata
  names the authorization server (`OAUTH_ISSUER`) and the scopes.
- An unauthenticated request gets `401` with
  `WWW-Authenticate: Bearer error="invalid_token", ..., resource_metadata="<url>"`, so MCP
  clients can start the OAuth flow (authorization code with PKCE, at your AS).
- Missing scope gets `403 insufficient_scope`.
- JWKS keys are cached for an hour and refetched for unknown `kid`s, so key rotation works.
- Principal identity is `sub`. The client is `client_id` or `azp`. Scopes come from `scope`
  (space-separated) or `scp` (list).

Requirements enforced at startup: `OAUTH_ISSUER`, `OAUTH_JWKS_URL`, `OAUTH_AUDIENCE` and
`PUBLIC_BASE_URL` are set; production uses an `https://` public URL; production uses
`ACCESS_POLICY_FILE`; algorithms are asymmetric.

### `dev_api_key` (development only)

Static bearer keys, configured as SHA-256 hex digests (`drawing-assistant hash-key`) and compared
in constant time. **Limitations**:

- no expiry;
- no per-user identity (the principal is the key's digest prefix);
- no scopes beyond "all";
- no revocation except removing the digest and restarting;
- the raw key must be distributed out of band.

The server refuses this mode when `APP_ENV=production`. Use it only on trusted networks or
localhost.

### `none`

No authentication. Only allowed when `HTTP_HOST` is a loopback address and `APP_ENV` is not
`production`. STDIO always runs as the local user who launched it, with full scopes but still
limited to `INPUT_ROOTS`.

## Access policy

`ACCESS_POLICY_FILE` is a JSON file (example: `docs/access_policy.example.json`):

```json
{
  "default": {"roots": [], "tools": null},
  "principals": {
    "auth0|0123456789abcdef": {"roots": ["projectA"], "tools": null},
    "client:claude-connector-readonly": {"roots": ["projectA", "projectB"],
                                         "tools": ["list_drawing_files", "inspect_pdf"]}
  }
}
```

The server looks up the token `sub` first, then `client:<client_id>`, then `default`.
`"roots": []` denies every file, and `"tools": null` allows every enabled tool. Without a policy
file (development only), every authenticated principal can use every configured root.

## Logging policy

The server logs event name, tool, duration, outcome, error class, principal hash and file id
(`root/relative`). It never logs:

- drawing text or geometry payloads;
- tokens, API keys or Authorization headers;
- raw key material;
- absolute paths in client-facing errors.

Fields whose names look secret are redacted by the JSON formatter as a safety net.

## Operational checklist

- [ ] `APP_ENV=production`, `AUTH_MODE=oauth`, HTTPS `PUBLIC_BASE_URL`, TLS terminated at a proxy
- [ ] App bound to `127.0.0.1` (or a private interface) behind the proxy; `/mcp` not cached or buffered
- [ ] Access policy with an empty `default`; least-privilege scopes (`drawings:export` only where needed)
- [ ] Service account with read-only access to drawing roots and write access only to `OUTPUT_DIR`
- [ ] `.env` and policy file readable only by the service account; never committed
- [ ] `OUTPUT_DIR` purged on a schedule; logs shipped and retained according to policy
- [ ] Dependencies pinned and scanned (`pip-audit`); PyMuPDF and ezdxf kept up to date (they parse untrusted input)
- [ ] Rate limiting at the proxy or gateway

## Reporting

Report suspected vulnerabilities privately to the repository owner. Do not open a public issue.
