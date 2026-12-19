"""Company single sign-on with OpenID Connect: Microsoft Entra ID, Okta, Google Workspace, Keycloak and others.

Set OIDC_ISSUER, OIDC_CLIENT_ID and OIDC_CLIENT_SECRET (per company: `tenant set` and TENANT_<SLUG>_OIDC_CLIENT_SECRET),
and register <PUBLIC_URL>/api/auth/sso/callback with the identity provider.

Same checks as Google sign-in (google.py): single-use state bound to the browser by a cookie, PKCE, a nonce, and an ID
token taken straight from the provider's token endpoint over TLS, with issuer, audience and expiry verified. Only
people who already have an account, added by HR or by SCIM, can sign in. SAML is not supported; the providers above all
offer OpenID Connect.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
from datetime import timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import audit
from ..db import utcnow
from ..models import OAuthState, User
from ..security import new_token, token_hash
from .auth import finish_sso
from .deps import client_ip, get_db, services
from .google import STATE_MINUTES, GoogleError as SignInError, _safe_next

log = logging.getLogger("claimsense.sso")
router = APIRouter(prefix="/api/auth/sso", tags=["auth"])

COOKIE, COOKIE_PATH = "cs_sso", "/api/auth/sso"
_METADATA: dict[str, tuple[float, dict]] = {}        # public provider metadata, by issuer


def _fail(code: str) -> RedirectResponse:
    r = RedirectResponse(f"/login?error={code}", status_code=303)
    r.delete_cookie(COOKIE, path=COOKIE_PATH)
    return r


def _redirect_uri(st) -> str:
    return st.public_url.rstrip("/") + COOKIE_PATH + "/callback"


def discover(issuer: str) -> dict:
    """The provider's published endpoints, cached for an hour."""
    issuer = issuer.rstrip("/")
    hit = _METADATA.get(issuer)
    if hit and time.monotonic() - hit[0] < 3600:
        return hit[1]
    try:
        r = httpx.get(f"{issuer}/.well-known/openid-configuration", timeout=10)
        r.raise_for_status()
        meta = r.json()
    except (httpx.HTTPError, ValueError):
        raise SignInError("exchange_failed") from None
    urls = [meta.get("authorization_endpoint", ""), meta.get("token_endpoint", "")]
    if str(meta.get("issuer", "")).rstrip("/") != issuer or not all(str(u).startswith("https://") for u in urls):
        log.error("The metadata at %s does not match OIDC_ISSUER", issuer)
        raise SignInError("invalid_token")
    _METADATA[issuer] = (time.monotonic(), meta)
    return meta


def exchange_code(st, code: str, verifier: str) -> dict:
    """Swap the authorization code for tokens. Returns the ID token's claims."""
    meta = discover(st.oidc_issuer)
    try:
        r = httpx.post(meta["token_endpoint"], timeout=10, headers={"Accept": "application/json"}, data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": _redirect_uri(st),
            "client_id": st.oidc_client_id, "client_secret": st.oidc_client_secret, "code_verifier": verifier})
        r.raise_for_status()
        payload = r.json()["id_token"].split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (httpx.HTTPError, KeyError, IndexError, ValueError, AttributeError) as e:
        log.warning("Single sign-on token exchange failed: %s", type(e).__name__)
        raise SignInError("exchange_failed") from None


def check_claims(st, claims: dict, nonce: str) -> tuple[str, list[str]]:
    """Returns ("issuer|subject", addresses this person may be known by)."""
    aud = claims.get("aud")
    audiences = aud if isinstance(aud, list) else [aud]
    issuer = st.oidc_issuer.rstrip("/")
    if str(claims.get("iss", "")).rstrip("/") != issuer or st.oidc_client_id not in audiences:
        raise SignInError("invalid_token")
    if len(audiences) > 1 and claims.get("azp") != st.oidc_client_id:
        raise SignInError("invalid_token")
    if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < time.time() - 30 or claims.get("nonce") != nonce:
        raise SignInError("invalid_token")
    if claims.get("email_verified") in (False, "false"):
        raise SignInError("email_unverified")
    emails = []
    for name in ("email", "preferred_username", "upn"):
        v = str(claims.get(name) or "").strip().lower()
        if "@" in v and v not in emails:
            emails.append(v)
    if not claims.get("sub") or not emails:
        raise SignInError("invalid_token")
    return f"{issuer}|{claims['sub']}"[:300], emails


@router.get("/start")
def start(request: Request, next: str | None = None, s: Session = Depends(get_db)):
    svc = services(request)
    st = svc.settings
    if not st.oidc_enabled:
        raise HTTPException(404, "Company sign-in is not set up")
    if not svc.limiter.allow(f"sso:{client_ip(request)}", 30, 300):
        return _fail("rate_limited")
    try:
        meta = discover(st.oidc_issuer)
    except SignInError as e:
        return _fail("sso_unavailable" if str(e) == "exchange_failed" else str(e))
    state, nonce, verifier = new_token(), new_token(), new_token(48)
    s.execute(delete(OAuthState).where(OAuthState.expires_at < utcnow()))
    s.add(OAuthState(state_hash=token_hash(state), nonce=nonce, code_verifier=verifier, next_path=_safe_next(next),
                     expires_at=utcnow() + timedelta(minutes=STATE_MINUTES)))
    s.commit()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = urlencode({"client_id": st.oidc_client_id, "redirect_uri": _redirect_uri(st), "response_type": "code",
                       "scope": "openid email profile", "state": state, "nonce": nonce, "code_challenge": challenge,
                       "code_challenge_method": "S256"})
    url = meta["authorization_endpoint"]
    r = RedirectResponse(f"{url}{'&' if '?' in url else '?'}{query}", status_code=303)
    r.set_cookie(COOKIE, state, max_age=STATE_MINUTES * 60, httponly=True, secure=st.cookie_secure, samesite="lax",
                 path=COOKIE_PATH)
    return r


@router.get("/callback")
def callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
             s: Session = Depends(get_db)):
    st = services(request).settings
    ip = client_ip(request)
    if not st.oidc_enabled:
        raise HTTPException(404, "Company sign-in is not set up")
    if error:
        return _fail("sso_refused")
    cookie = request.cookies.get(COOKIE, "")
    if not code or not state or len(state) > 200 or len(code) > 8000 or not cookie or cookie != state:
        return _fail("expired")
    row = s.get(OAuthState, token_hash(state))
    if row is None or row.expires_at < utcnow():
        return _fail("expired")
    nonce, verifier, next_path = row.nonce, row.code_verifier, row.next_path
    s.delete(row)                                       # single use, whatever happens next
    s.commit()
    try:
        sub, emails = check_claims(st, exchange_code(st, code, verifier), nonce)
    except SignInError as e:
        audit.record(s, "auth.sso_failed", None, None, {"reason": str(e)}, ip=ip)
        s.commit()
        return _fail(str(e))
    user = s.scalars(select(User).where(User.sso_sub == sub)).first()
    if user is None:
        user = s.scalars(select(User).where(func.lower(User.email).in_(emails), User.sso_sub.is_(None))).first()
    if user is None or not user.is_active:
        audit.record(s, "auth.sso_no_account", None, emails[0][:120], {"deactivated": user is not None}, ip=ip)
        s.commit()
        return _fail("sso_no_account")
    first_link, user.sso_sub = user.sso_sub is None, sub
    response = finish_sso(request, s, user, next_path, "sso", first_link)
    response.delete_cookie(COOKIE, path=COOKIE_PATH)
    s.commit()
    return response
