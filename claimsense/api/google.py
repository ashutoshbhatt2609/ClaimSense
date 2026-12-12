"""Sign in with Google (OpenID Connect, authorization code flow with PKCE).

Only people HR has added can sign in: Google proves who they are, and their HR record (role, grade, city)
decides what they can see. Nobody gets an account just by having a Google login: someone without one is offered a
request form, and HR approves or rejects it (see access.py).

Checks on every sign-in:
  * `state` is single use, expires after 10 minutes, and must match an HttpOnly cookie set in the same browser
    (stops login CSRF and replay);
  * PKCE (S256) binds the authorization code to this attempt;
  * the ID token comes straight from Google's token endpoint over TLS with our client secret, so per OpenID
    Connect Core 3.1.3.7 the TLS check stands in for the signature; we still verify issuer, audience, expiry, nonce
    and that Google has verified the email address;
  * optional allow-list of email domains (GOOGLE_ALLOWED_DOMAINS), also matched against the Workspace `hd` claim.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import audit
from ..db import utcnow
from ..models import OAuthState, User
from ..security import new_token, token_hash
from .access import start_request
from .auth import _start_session
from .deps import client_ip, get_db, services

log = logging.getLogger("claimsense.google")
router = APIRouter(prefix="/api/auth/google", tags=["auth"])

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = {"accounts.google.com", "https://accounts.google.com"}
STATE_COOKIE = "cs_oauth"
STATE_MINUTES = 10


class GoogleError(Exception):
    """A sign-in that must not go ahead. The message is safe to show."""


def _safe_next(path: str | None) -> str | None:
    if path and path.startswith("/") and not path.startswith("//") and "\\" not in path and len(path) <= 200 \
            and path.split("?")[0] in {"/app", "/admin"}:
        return path
    return None


def _fail(code: str) -> RedirectResponse:
    r = RedirectResponse(f"/login?error={code}", status_code=303)
    r.delete_cookie(STATE_COOKIE, path="/api/auth/google")
    return r


@router.get("/start")
def start(request: Request, next: str | None = None, s: Session = Depends(get_db)):
    svc = services(request)
    st = svc.settings
    if not st.google_enabled:
        raise HTTPException(404, "Google sign-in is not set up")
    if not svc.limiter.allow(f"google:{client_ip(request)}", 30, 300):
        return _fail("rate_limited")
    state, nonce, verifier = new_token(), new_token(), new_token(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    s.execute(delete(OAuthState).where(OAuthState.expires_at < utcnow()))
    s.add(OAuthState(state_hash=token_hash(state), nonce=nonce, code_verifier=verifier, next_path=_safe_next(next),
                     expires_at=utcnow() + timedelta(minutes=STATE_MINUTES)))
    s.commit()
    params = {"client_id": st.google_client_id, "redirect_uri": st.google_redirect_uri, "response_type": "code",
              "scope": "openid email profile", "state": state, "nonce": nonce, "code_challenge": challenge,
              "code_challenge_method": "S256", "prompt": "select_account"}
    if len(st.google_domains) == 1:
        params["hd"] = min(st.google_domains)     # a hint for the account chooser; enforced on return
    r = RedirectResponse(f"{AUTH_URL}?{urllib.parse.urlencode(params)}", status_code=303)
    r.set_cookie(STATE_COOKIE, state, max_age=STATE_MINUTES * 60, httponly=True, secure=st.cookie_secure,
                 samesite="lax", path="/api/auth/google")
    return r


def exchange_code(settings, code: str, verifier: str) -> dict:
    """Swap the authorization code for tokens at Google's token endpoint. Returns the ID token claims."""
    body = urllib.parse.urlencode({"code": code, "client_id": settings.google_client_id,
                                   "client_secret": settings.google_client_secret, "redirect_uri": settings.google_redirect_uri,
                                   "grant_type": "authorization_code", "code_verifier": verifier}).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:   # noqa: S310 (fixed https URL)
            tokens = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        log.warning("Google token exchange failed: HTTP %s", e.code)
        raise GoogleError("exchange_failed") from None
    except (urllib.error.URLError, TimeoutError, ValueError):
        log.warning("Google token endpoint unreachable")
        raise GoogleError("exchange_failed") from None
    id_token = tokens.get("id_token", "")
    try:
        payload = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        raise GoogleError("exchange_failed") from None


def check_claims(settings, claims: dict, nonce: str) -> tuple[str, str, str]:
    if claims.get("iss") not in ISSUERS or claims.get("aud") != settings.google_client_id:
        raise GoogleError("invalid_token")
    if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < time.time() - 30:
        raise GoogleError("invalid_token")
    if claims.get("nonce") != nonce:
        raise GoogleError("invalid_token")
    email = str(claims.get("email") or "").strip().lower()
    if not email or claims.get("email_verified") not in (True, "true"):
        raise GoogleError("email_unverified")
    domains = settings.google_domains
    if domains and email.rsplit("@", 1)[-1] not in domains and str(claims.get("hd", "")).lower() not in domains:
        raise GoogleError("domain_not_allowed")
    sub = str(claims.get("sub") or "")
    if not sub:
        raise GoogleError("invalid_token")
    return sub, email, str(claims.get("name") or "")


@router.get("/callback")
def callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
             s: Session = Depends(get_db)):
    svc = services(request)
    st = svc.settings
    ip = client_ip(request)
    if not st.google_enabled:
        raise HTTPException(404, "Google sign-in is not set up")
    if error:                                           # the person cancelled at Google, or Google refused
        return _fail("cancelled" if error == "access_denied" else "google_error")
    cookie = request.cookies.get(STATE_COOKIE, "")
    if not code or not state or len(state) > 200 or len(code) > 2000 or not cookie or cookie != state:
        return _fail("expired")
    row = s.get(OAuthState, token_hash(state))
    if row is None or row.expires_at < utcnow():
        return _fail("expired")
    nonce, verifier, next_path = row.nonce, row.code_verifier, row.next_path
    s.delete(row)                                       # single use, whatever happens next
    s.commit()
    try:
        sub, email, gname = check_claims(st, exchange_code(st, code, verifier), nonce)
    except GoogleError as e:
        audit.record(s, "auth.google_failed", None, None, {"reason": str(e)}, ip=ip)
        s.commit()
        return _fail(str(e))

    user = s.scalars(select(User).where(User.google_sub == sub)).first()
    if user is None:
        user = s.scalars(select(User).where(User.email == email)).first()
        if user is not None and user.google_sub and user.google_sub != sub:
            user = None                                 # that HR record is already linked to another Google account
    if user is None:                                    # no account: offer to ask HR for one
        audit.record(s, "auth.google_no_account", None, email[:120], ip=ip)
        response = start_request(request, s, email, sub, gname)
        response.delete_cookie(STATE_COOKIE, path="/api/auth/google")
        s.commit()
        return response
    if not user.is_active:
        audit.record(s, "auth.google_no_account", None, email[:120], {"deactivated": True}, ip=ip)
        s.commit()
        return _fail("no_account")
    first_link = user.google_sub is None
    user.google_sub = sub
    if user.invite_token_hash:                          # signing in with Google completes an invitation
        user.invite_token_hash = user.invite_expires_at = None
    user.failed_logins, user.locked_until = 0, None
    dest = next_path if next_path and (user.role == "admin" or not next_path.startswith("/admin")) else \
        ("/admin" if user.role == "admin" else "/app")
    response = RedirectResponse(dest, status_code=303)
    _start_session(request, response, s, user)
    response.delete_cookie(STATE_COOKIE, path="/api/auth/google")
    audit.record(s, "auth.login", user, f"user:{user.id}", {"method": "google", "linked": first_link}, ip=ip)
    s.commit()
    return response
