"""Sign-in, sign-out, invitations and password changes."""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import audit
from ..db import utcnow
from ..models import AuthSession, User
from ..security import (LOCK_MINUTES, MAX_FAILED_LOGINS, SESSION_COOKIE, hash_password, needs_rehash, new_token,
                        password_problems, token_hash, verify_password)
from .deps import client_ip, current_session, get_db, services
from .schemas import ActivateIn, ChangePasswordIn, LoginIn

router = APIRouter(prefix="/api/auth", tags=["auth"])


def user_out(user: User, request: Request | None = None) -> dict:
    tier = None
    if request is not None and user.city:
        params = services(request).kb.current().params
        tier = params.tier_label(params.tier_of(user.city))
    return {"id": user.id, "email": user.email, "name": user.name, "role": user.role, "grade": user.grade,
            "city": user.city, "tier": tier, "department": user.department, "employee_code": user.employee_code,
            "must_change_password": user.must_change_password, "has_password": bool(user.password_hash),
            "google_linked": bool(user.google_sub)}


def _start_session(request: Request, response: Response, s: Session, user: User) -> AuthSession:
    st = services(request).settings
    token = new_token()
    row = AuthSession(token_hash=token_hash(token), csrf_token=new_token(24), user_id=user.id,
                      expires_at=utcnow() + timedelta(hours=st.session_hours), ip=client_ip(request),
                      user_agent=(request.headers.get("user-agent") or "")[:255])
    s.add(row)
    user.last_login_at = utcnow()
    response.set_cookie(SESSION_COOKIE, token, max_age=int(st.session_hours * 3600), httponly=True,
                        secure=st.cookie_secure, samesite="lax", path="/")
    return row


def finish_sso(request: Request, s: Session, user: User, next_path: str | None, method: str,
               first_link: bool) -> RedirectResponse:
    """Sign in someone an identity provider has vouched for (Google or company SSO). The caller commits."""
    if user.invite_token_hash:                          # signing in this way completes an invitation
        user.invite_token_hash = user.invite_expires_at = None
    user.failed_logins, user.locked_until = 0, None
    home = "/admin" if user.role == "admin" else "/app"
    allowed = next_path and (user.role == "admin" or not next_path.startswith("/admin"))
    response = RedirectResponse(next_path if allowed else home, status_code=303)
    _start_session(request, response, s, user)
    audit.record(s, "auth.login", user, f"user:{user.id}", {"method": method, "linked": first_link}, ip=client_ip(request))
    return response


@router.get("/providers")
def providers(request: Request):
    """Which sign-in methods this deployment offers (the sign-in page only shows buttons that work)."""
    st = services(request).settings
    return {"password": True, "google": st.google_enabled, **({"sso": st.oidc_name} if st.oidc_enabled else {})}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, s: Session = Depends(get_db)):
    svc = services(request)
    ip = client_ip(request)
    email = body.email.strip().lower()
    if not svc.limiter.allow(f"login-ip:{ip}", 20, 300) or not svc.limiter.allow(f"login:{email}", 10, 300):
        raise HTTPException(429, "Too many sign-in attempts. Wait a few minutes and try again.")
    user = s.scalars(select(User).where(User.email == email)).first()
    now = utcnow()
    if user and user.locked_until and user.locked_until > now:
        raise HTTPException(429, f"This account is locked after repeated failed sign-ins. Try again in "
                                 f"{max(1, int((user.locked_until - now).total_seconds() // 60))} minutes.")
    ok = verify_password(user.password_hash if user else None, body.password)
    if not ok or not user or not user.is_active:
        if user:
            user.failed_logins += 1
            if user.failed_logins >= MAX_FAILED_LOGINS:
                user.locked_until, user.failed_logins = now + timedelta(minutes=LOCK_MINUTES), 0
                audit.record(s, "auth.locked", user, f"user:{user.id}", ip=ip)
        audit.record(s, "auth.login_failed", None, email[:120], ip=ip)
        s.commit()
        raise HTTPException(401, "Email or password is incorrect")
    user.failed_logins, user.locked_until = 0, None
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
    sess = _start_session(request, response, s, user)
    audit.record(s, "auth.login", user, f"user:{user.id}", ip=ip)
    s.commit()
    return {"user": user_out(user, request), "csrf": sess.csrf_token}


@router.post("/logout")
def logout(request: Request, response: Response, sess: AuthSession = Depends(current_session),
           s: Session = Depends(get_db)):
    row = s.get(AuthSession, sess.id)
    row.revoked_at = utcnow()
    s.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(request: Request, sess: AuthSession = Depends(current_session)):
    return {"user": user_out(sess.user, request), "csrf": sess.csrf_token}


@router.post("/change-password")
def change_password(body: ChangePasswordIn, request: Request, sess: AuthSession = Depends(current_session),
                    s: Session = Depends(get_db)):
    user = s.get(User, sess.user_id)
    if not verify_password(user.password_hash, body.current_password):
        raise HTTPException(400, "Your current password is not correct")
    problems = password_problems(body.new_password, user.email)
    if problems:
        raise HTTPException(400, "The new password needs " + ", ".join(problems))
    user.password_hash, user.must_change_password = hash_password(body.new_password), False
    s.execute(update(AuthSession).where(AuthSession.user_id == user.id, AuthSession.id != sess.id,
                                        AuthSession.revoked_at.is_(None)).values(revoked_at=utcnow()))
    audit.record(s, "auth.password_changed", user, f"user:{user.id}", ip=client_ip(request))
    s.commit()
    return {"ok": True}


def _invited_user(s: Session, token: str) -> User:
    user = s.scalars(select(User).where(User.invite_token_hash == token_hash(token))).first()
    if user is None or not user.is_active or not user.invite_expires_at or user.invite_expires_at < utcnow():
        raise HTTPException(400, "This activation link is invalid or has expired. Ask HR for a new one.")
    return user


@router.get("/invite")
def invite_info(token: str, s: Session = Depends(get_db)):
    user = _invited_user(s, token)
    return {"email": user.email, "name": user.name}


@router.post("/activate")
def activate(body: ActivateIn, request: Request, response: Response, s: Session = Depends(get_db)):
    if not services(request).limiter.allow(f"activate:{client_ip(request)}", 20, 300):
        raise HTTPException(429, "Too many attempts. Wait a few minutes and try again.")
    user = _invited_user(s, body.token)
    problems = password_problems(body.password, user.email)
    if problems:
        raise HTTPException(400, "The password needs " + ", ".join(problems))
    user.password_hash = hash_password(body.password)
    user.invite_token_hash = user.invite_expires_at = None
    user.must_change_password = False
    sess = _start_session(request, response, s, user)
    audit.record(s, "auth.activated", user, f"user:{user.id}", ip=client_ip(request))
    s.commit()
    return {"user": user_out(user, request), "csrf": sess.csrf_token}
