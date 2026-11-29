"""Corporate session transport contract (07I.5A.4-B).

Decision: prefer dedicated HttpOnly Secure cookie transport for Corporate
access tokens. Do NOT reuse individual ``eza_token`` / authTokenStore.

Activation remains off. Cookie helpers are prepared for the activation sprint;
fixture/tests may still use Authorization Bearer with require_corporate_principal.

Cross-origin deployment requirements (when activating):
- Corporate UI origin(s) must be explicitly allow-listed for credentialed CORS.
- Cookie: HttpOnly; Secure (HTTPS); SameSite=Lax (or Strict for same-site deploys).
- CSRF: require Origin/Referer checks on state-changing Corporate routes, or
  double-submit CSRF token for cross-site SameSite=None deployments.
- Path/Domain scoped to Corporate API host — never share with platform cookie jar.
- Do not implement parallel refresh-token persistence in this phase.
- Corporate OAuth remains disabled.
"""
from __future__ import annotations

from typing import Any

from starlette.responses import Response

from backend.auth.identity_realm import CORPORATE_PUBLIC_AUTH_ENABLED

CORPORATE_SESSION_COOKIE = "eza_corporate_session"
CORPORATE_CSRF_COOKIE = "eza_corporate_csrf"


def corporate_cookie_params(*, secure: bool = True) -> dict[str, Any]:
    return {
        "key": CORPORATE_SESSION_COOKIE,
        "httponly": True,
        "secure": secure,
        "samesite": "lax",
        "path": "/api/corporate-onboarding",
        "max_age": 8 * 3600,
    }


def attach_corporate_session_cookie(
    response: Response,
    access_token: str,
    *,
    secure: bool = True,
) -> Response:
    """Attach Corporate session cookie. No-op side effects when public auth is off
    unless the caller is an activation path that already passed the gate.
    """
    params = corporate_cookie_params(secure=secure)
    response.set_cookie(
        params["key"],
        access_token,
        httponly=params["httponly"],
        secure=params["secure"],
        samesite=params["samesite"],
        path=params["path"],
        max_age=params["max_age"],
    )
    return response


def clear_corporate_session_cookie(response: Response, *, secure: bool = True) -> Response:
    params = corporate_cookie_params(secure=secure)
    response.delete_cookie(
        params["key"],
        path=params["path"],
        secure=params["secure"],
        httponly=params["httponly"],
        samesite=params["samesite"],
    )
    return response


def transport_contract() -> dict[str, Any]:
    return {
        "preferred": "http_only_secure_cookie",
        "cookieName": CORPORATE_SESSION_COOKIE,
        "csrfCookieName": CORPORATE_CSRF_COOKIE,
        "reuseEzaToken": False,
        "parallelSessionStore": False,
        "oauthEnabled": False,
        "refreshTokens": False,
        "publicAuthEnabled": CORPORATE_PUBLIC_AUTH_ENABLED,
        "crossOrigin": {
            "credentialedCorsAllowlistRequired": True,
            "csrfOriginCheckRequired": True,
        },
    }
