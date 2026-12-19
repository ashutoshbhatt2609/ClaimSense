"""Request dependencies: database session, authentication, CSRF and role checks."""
from __future__ import annotations

import hmac
from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from ..db import utcnow
from ..models import AuthSession, User
from ..security import SESSION_COOKIE, token_hash
from ..services import Services
from ..tenants import UnknownTenant

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
PASSWORD_CHANGE_ALLOWED = {"/api/auth/me", "/api/auth/logout", "/api/auth/change-password"}


def services(request: Request) -> Services:
    """The company this request is for: the only one on a single-company deployment, else chosen by address."""
    svc = getattr(request.state, "company", None)
    if svc is None:
        registry = getattr(request.app.state, "tenants", None)
        if registry is None:
            svc = request.app.state.services
        else:
            try:
                svc = registry.for_host(request.headers.get("host"))
            except UnknownTenant:
                raise HTTPException(404, "No company uses this address") from None
        request.state.company = svc
    return svc


def get_db(request: Request) -> Iterator[Session]:
    with services(request).db.session() as s:
        yield s


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "-"


def session_from_cookie(request: Request, s: Session) -> AuthSession | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token or len(token) > 200:
        return None
    row = s.scalars(select(AuthSession).options(joinedload(AuthSession.user))
                    .where(AuthSession.token_hash == token_hash(token))).first()
    if row is None or row.revoked_at is not None or row.expires_at < utcnow() or not row.user.is_active:
        return None
    return row


def current_session(request: Request, s: Session = Depends(get_db)) -> AuthSession:
    row = session_from_cookie(request, s)
    if row is None:
        raise HTTPException(401, "Please sign in")
    if request.method not in SAFE_METHODS:
        sent = request.headers.get("X-CSRF-Token", "")
        if not hmac.compare_digest(sent, row.csrf_token):
            raise HTTPException(403, "Missing or invalid CSRF token. Reload the page and try again.")
    if row.user.must_change_password and request.url.path not in PASSWORD_CHANGE_ALLOWED:
        raise HTTPException(403, "password_change_required")
    # End the read transaction now. The endpoint runs on another worker thread, and under load the request can queue
    # for one; it must not hold a database connection while it waits.
    s.commit()
    return row


def current_user(sess: AuthSession = Depends(current_session)) -> User:
    return sess.user


def require_admin(user: User = Depends(current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(403, "HR administrator access is required")
    return user
