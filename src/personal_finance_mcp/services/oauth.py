from __future__ import annotations

import base64
import hashlib
import html
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

from personal_finance_mcp.db import Database, utc_now_iso

SUPPORTED_SCOPES = ("finance:read", "finance:write")
CODE_TTL_SECONDS = 300
ACCESS_TOKEN_TTL_SECONDS = 86400  # 24 hours
REFRESH_TOKEN_TTL_SECONDS = 86400 * 90  # 90 days


def _utc_in(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_expired(iso_ts: str) -> bool:
    dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
    return datetime.now(timezone.utc) >= dt


def _pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def protected_resource_metadata(issuer: str) -> dict[str, Any]:
    base = issuer.rstrip("/")
    return {
        "resource": f"{base}/mcp",
        "authorization_servers": [base],
        "scopes_supported": list(SUPPORTED_SCOPES),
        "bearer_methods_supported": ["header"],
    }


def authorization_server_metadata(issuer: str) -> dict[str, Any]:
    base = issuer.rstrip("/")
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "scopes_supported": list(SUPPORTED_SCOPES),
    }


def register_client(db: Database, payload: dict[str, Any]) -> dict[str, Any]:
    redirect_uris = payload.get("redirect_uris")
    if not isinstance(redirect_uris, list) or not redirect_uris or not all(isinstance(u, str) and u.strip() for u in redirect_uris):
        raise ValueError("redirect_uris must be a non-empty list of URLs.")

    client_name = str(payload.get("client_name") or "MCP OAuth Client").strip()
    auth_method = str(payload.get("token_endpoint_auth_method") or "none").strip()
    if auth_method not in {"none", "client_secret_post", "client_secret_basic"}:
        auth_method = "none"

    client_id = f"pf_{secrets.token_urlsafe(18)}"
    client_secret = "" if auth_method == "none" else secrets.token_urlsafe(32)
    now = utc_now_iso()

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO oauth_clients (
                client_id, client_secret, client_name, redirect_uris_json,
                token_endpoint_auth_method, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (client_id, client_secret, client_name, json.dumps(redirect_uris), auth_method, now),
        )

    resp: dict[str, Any] = {
        "client_id": client_id,
        "client_name": client_name,
        "redirect_uris": redirect_uris,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": auth_method,
    }
    if client_secret:
        resp["client_secret"] = client_secret
    return resp


def get_client(db: Database, client_id: str) -> dict[str, Any] | None:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM oauth_clients WHERE client_id = ?", (client_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["redirect_uris"] = json.loads(d["redirect_uris_json"])
    return d


def validate_authorize_request(
    db: Database,
    *,
    client_id: str,
    redirect_uri: str,
    response_type: str,
    code_challenge: str,
    code_challenge_method: str,
) -> dict[str, Any]:
    if response_type != "code":
        raise ValueError("Only response_type=code is supported.")
    if not code_challenge or code_challenge_method != "S256":
        raise ValueError("PKCE with code_challenge_method=S256 is required.")

    client = get_client(db, client_id)
    if client is None:
        raise ValueError(f"Unknown client_id '{client_id}'. Register via /oauth/register first.")
    if redirect_uri not in client["redirect_uris"]:
        raise ValueError("redirect_uri is not registered for this client_id.")
    return client


def create_authorization_code(
    db: Database,
    *,
    client_id: str,
    redirect_uri: str,
    scope: str,
    code_challenge: str,
    code_challenge_method: str,
    resource: str = "",
) -> str:
    code = secrets.token_urlsafe(32)
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO oauth_codes (
                code, client_id, redirect_uri, scope, code_challenge,
                code_challenge_method, resource, expires_at, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                code,
                client_id,
                redirect_uri,
                scope or " ".join(SUPPORTED_SCOPES),
                code_challenge,
                code_challenge_method,
                resource,
                _utc_in(CODE_TTL_SECONDS),
                utc_now_iso(),
            ),
        )
    return code


def exchange_authorization_code(
    db: Database,
    *,
    code: str,
    client_id: str,
    redirect_uri: str,
    code_verifier: str,
    client_secret: str | None = None,
) -> dict[str, Any]:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM oauth_codes WHERE code = ?", (code,)).fetchone()
        if row is None:
            raise ValueError("invalid_grant: authorization code not found or already used.")
        # Single-use authorization code
        conn.execute("DELETE FROM oauth_codes WHERE code = ?", (code,))

    if _is_expired(row["expires_at"]):
        raise ValueError("invalid_grant: authorization code expired.")
    if row["client_id"] != client_id:
        raise ValueError("invalid_grant: client_id mismatch.")
    if row["redirect_uri"] != redirect_uri:
        raise ValueError("invalid_grant: redirect_uri mismatch.")

    client = get_client(db, client_id)
    if client and client["client_secret"]:
        if not client_secret or not secrets.compare_digest(client_secret, client["client_secret"]):
            raise ValueError("invalid_client: invalid client_secret.")

    if not code_verifier or not secrets.compare_digest(_pkce_s256(code_verifier), row["code_challenge"]):
        raise ValueError("invalid_grant: PKCE code_verifier verification failed.")

    return _issue_token_pair(
        db,
        client_id=client_id,
        scope=row["scope"],
        resource=row["resource"],
    )


def exchange_refresh_token(
    db: Database,
    *,
    refresh_token: str,
    client_id: str | None = None,
    client_secret: str | None = None,
) -> dict[str, Any]:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM oauth_tokens WHERE refresh_token = ? AND revoked = 0",
            (refresh_token,),
        ).fetchone()
        if row is None:
            raise ValueError("invalid_grant: refresh token not found or revoked.")
        if _is_expired(row["refresh_expires_at"]):
            raise ValueError("invalid_grant: refresh token expired.")
        if client_id and row["client_id"] != client_id:
            raise ValueError("invalid_grant: client_id mismatch.")

        client = get_client(db, row["client_id"])
        if client and client["client_secret"]:
            if not client_secret or not secrets.compare_digest(client_secret, client["client_secret"]):
                raise ValueError("invalid_client: invalid client_secret.")

        # Rotate old token
        conn.execute("UPDATE oauth_tokens SET revoked = 1 WHERE access_token = ?", (row["access_token"],))

    return _issue_token_pair(
        db,
        client_id=row["client_id"],
        scope=row["scope"],
        resource=row["resource"],
    )


def _issue_token_pair(
    db: Database,
    *,
    client_id: str,
    scope: str,
    resource: str,
) -> dict[str, Any]:
    access_token = f"pfa_{secrets.token_urlsafe(32)}"
    refresh_token = f"pfr_{secrets.token_urlsafe(32)}"
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO oauth_tokens (
                access_token, refresh_token, client_id, scope, resource,
                access_expires_at, refresh_expires_at, revoked, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                access_token,
                refresh_token,
                client_id,
                scope,
                resource,
                _utc_in(ACCESS_TOKEN_TTL_SECONDS),
                _utc_in(REFRESH_TOKEN_TTL_SECONDS),
                utc_now_iso(),
            ),
        )
    return {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": ACCESS_TOKEN_TTL_SECONDS,
        "refresh_token": refresh_token,
        "scope": scope,
    }


def is_valid_access_token(db: Database, token: str) -> bool:
    if not token.startswith("pfa_"):
        return False
    with db.connect() as conn:
        row = conn.execute(
            "SELECT access_expires_at, revoked FROM oauth_tokens WHERE access_token = ?",
            (token,),
        ).fetchone()
    if row is None or row["revoked"]:
        return False
    return not _is_expired(row["access_expires_at"])


def build_redirect_url(redirect_uri: str, params: dict[str, str]) -> str:
    sep = "&" if "?" in redirect_uri else "?"
    return f"{redirect_uri}{sep}{urlencode(params)}"


def render_authorize_html(
    *,
    client_name: str,
    client_id: str,
    redirect_uri: str,
    scope: str,
    state: str,
    code_challenge: str,
    code_challenge_method: str,
    resource: str,
    error_msg: str | None = None,
) -> str:
    err_html = (
        f"<div class='err'>{html.escape(error_msg)}</div>" if error_msg else ""
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
<title>Authorize Personal Finance MCP</title>
<style>
  body {{ margin: 0; background: #f2f2f7; font-family: -apple-system, BlinkMacSystemFont, sans-serif; color: #111827; padding: 24px 16px; }}
  .box {{ max-width: 420px; margin: 24px auto; background: #ffffff; border-radius: 18px; padding: 22px 20px; box-shadow: 0 8px 24px rgba(15,23,42,0.08); }}
  h1 {{ font-size: 20px; margin: 0 0 6px; }}
  p {{ font-size: 13px; color: #4b5563; margin: 0 0 14px; line-height: 1.45; }}
  .meta {{ background: #f8fafc; border: 1px solid #e5e7eb; border-radius: 12px; padding: 10px 12px; font-size: 12px; margin-bottom: 14px; word-break: break-all; }}
  .err {{ background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c; padding: 9px 12px; border-radius: 10px; font-size: 13px; margin-bottom: 12px; }}
  input {{ width: 100%; box-sizing: border-box; padding: 11px 12px; font-size: 16px; border: 1px solid #d1d5db; border-radius: 10px; margin-bottom: 10px; }}
  button {{ width: 100%; padding: 12px; font-size: 15px; font-weight: 650; border: none; border-radius: 10px; cursor: pointer; }}
  .approve {{ background: #007aff; color: #ffffff; margin-bottom: 8px; }}
  .deny {{ background: #f3f4f6; color: #374151; }}
</style>
</head>
<body>
  <div class="box">
    <h1>Authorize MCP Access</h1>
    <p><strong>{html.escape(client_name)}</strong> is requesting OAuth access to your Personal Finance MCP server.</p>
    <div class="meta">
      <div><strong>Scopes:</strong> {html.escape(scope or 'finance:read finance:write')}</div>
      <div><strong>Callback:</strong> {html.escape(redirect_uri)}</div>
    </div>
    {err_html}
    <form method="post" action="/oauth/authorize">
      <input type="hidden" name="client_id" value="{html.escape(client_id)}" />
      <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}" />
      <input type="hidden" name="response_type" value="code" />
      <input type="hidden" name="scope" value="{html.escape(scope)}" />
      <input type="hidden" name="state" value="{html.escape(state)}" />
      <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}" />
      <input type="hidden" name="code_challenge_method" value="{html.escape(code_challenge_method)}" />
      <input type="hidden" name="resource" value="{html.escape(resource)}" />
      <input type="text" name="username" placeholder="Username" autocomplete="username" required />
      <input type="password" name="password" placeholder="Password" autocomplete="current-password" required />
      <button type="submit" name="decision" value="approve" class="approve">Approve &amp; Connect</button>
      <button type="submit" name="decision" value="deny" class="deny" formnovalidate>Cancel</button>
    </form>
  </div>
</body>
</html>"""
