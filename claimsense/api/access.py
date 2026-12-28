"""Request access: someone with no account signs in with Google, asks their HR contact to let them in, HR approves.

Flow
  1. Google sign-in finds no account -> `start_request` keeps the Google-verified email in a draft request and sets a
     short-lived HttpOnly cookie, then sends the browser to /request-access.
  2. The person adds their name, their HR contact's email and an optional note -> request is "pending".
  3. Any HR admin sees pending requests (those naming them are marked "sent to you"), sets grade and city, and
     approves (the account is created already linked to that Google login, so the next Google sign-in just works)
     or rejects.
Nobody can file a request for an email they don't own: the email always comes from Google, never from the form.
"""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit
from ..db import utcnow
from ..models import AccessRequest, User
from ..security import new_token, token_hash
from .deps import client_ip, get_db, require_admin, services
from .schemas import _email

COOKIE = "cs_access"
COOKIE_PATH = "/api/access"
DRAFT_MINUTES = 30
MAX_PENDING = 500            # a ceiling so a flood of Google accounts can't fill the table

public = APIRouter(prefix="/api/access", tags=["access"])
admin = APIRouter(prefix="/api/admin/access-requests", tags=["admin"], dependencies=[Depends(require_admin)])


def _out(r: AccessRequest, me: User | None = None) -> dict:
    return {"id": r.id, "email": r.email, "name": r.name, "hr_email": r.hr_email, "department": r.department,
            "note": r.note, "status": r.status, "decision_note": r.decision_note,
            "submitted_at": r.submitted_at.isoformat() + "Z" if r.submitted_at else None,
            "decided_at": r.decided_at.isoformat() + "Z" if r.decided_at else None,
            "for_me": bool(me and r.hr_email and r.hr_email == me.email)}


def start_request(request: Request, s: Session, email: str, sub: str, name: str) -> RedirectResponse:
    """Called by the Google callback when no account matches. Reuses an open request for this email."""
    st = services(request).settings
    row = s.scalars(select(AccessRequest).where(AccessRequest.email == email,
                                                AccessRequest.status.in_(("draft", "pending")))
                    .order_by(AccessRequest.id.desc())).first()
    if row is None:
        if s.scalar(select(func.count(AccessRequest.id)).where(AccessRequest.status.in_(("draft", "pending")))) >= MAX_PENDING:
            return RedirectResponse("/login?error=no_account", status_code=303)
        row = AccessRequest(email=email, google_sub=sub, name=(name or "")[:120])
        s.add(row)
    row.google_sub = sub                       # the latest Google account that proved this email
    token = new_token()
    row.token_hash, row.token_expires_at = token_hash(token), utcnow() + timedelta(minutes=DRAFT_MINUTES)
    s.flush()
    audit.record(s, "access.started", None, f"access:{row.id}", {"email": email}, ip=client_ip(request))
    r = RedirectResponse("/request-access", status_code=303)
    r.set_cookie(COOKIE, token, max_age=DRAFT_MINUTES * 60, httponly=True, secure=st.cookie_secure,
                 samesite="strict", path=COOKIE_PATH)
    return r


def _mine(request: Request, s: Session) -> AccessRequest:
    token = request.cookies.get(COOKIE, "")
    if not token or len(token) > 200:
        raise HTTPException(401, "Sign in with Google first")
    row = s.scalars(select(AccessRequest).where(AccessRequest.token_hash == token_hash(token))).first()
    if row is None or row.token_expires_at is None or row.token_expires_at < utcnow():
        raise HTTPException(401, "This page expired. Sign in with Google again.")
    return row


class RequestIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    hr_email: str
    department: str | None = Field(None, max_length=80)
    note: str | None = Field(None, max_length=500)

    _v_hr = field_validator("hr_email")(_email)


@public.get("/me")
def my_request(request: Request, s: Session = Depends(get_db)):
    row = _mine(request, s)
    contacts = s.scalars(select(User).where(User.role == "admin", User.is_active.is_(True)).order_by(User.name))
    return {**_out(row), "contacts": [{"name": u.name, "email": u.email} for u in contacts]}


@public.post("/submit")
def submit(body: RequestIn, request: Request, s: Session = Depends(get_db)):
    svc = services(request)
    if not svc.limiter.allow(f"access:{client_ip(request)}", 10, 3600):
        raise HTTPException(429, "Too many requests. Try again later.")
    row = _mine(request, s)
    if row.status not in ("draft", "pending"):
        raise HTTPException(409, "This request has already been decided")
    if body.hr_email == row.email:
        raise HTTPException(400, "Enter your HR contact's email, not your own")
    if not s.scalar(select(User.id).where(User.email == body.hr_email, User.role == "admin", User.is_active.is_(True))):
        raise HTTPException(422, "Select an active HR contact")
    row.name, row.hr_email = body.name.strip(), body.hr_email
    row.department = (body.department or "").strip() or None
    row.note = (body.note or "").strip() or None
    first = row.status == "draft"
    row.status, row.submitted_at = "pending", row.submitted_at or utcnow()
    audit.record(s, "access.requested" if first else "access.updated", None, f"access:{row.id}",
                 {"email": row.email, "hr_email": row.hr_email}, ip=client_ip(request))
    s.commit()
    return _out(row)


# ------------------------------------------------------------------ HR side
@admin.get("")
def list_requests(request: Request, status: str = "pending", s: Session = Depends(get_db),
                  me: User = Depends(require_admin)):
    q = select(AccessRequest).where(AccessRequest.status != "draft")
    if status != "all":
        q = q.where(AccessRequest.status == status)
    rows = s.scalars(q.order_by(AccessRequest.submitted_at.desc()).limit(300)).all()
    rows.sort(key=lambda r: (r.hr_email != me.email,))            # requests naming me first
    return [_out(r, me) for r in rows]


@admin.get("/count")
def pending_count(s: Session = Depends(get_db), me: User = Depends(require_admin)):
    n = s.scalar(select(func.count(AccessRequest.id)).where(AccessRequest.status == "pending")) or 0
    mine = s.scalar(select(func.count(AccessRequest.id)).where(AccessRequest.status == "pending",
                                                             AccessRequest.hr_email == me.email)) or 0
    return {"pending": n, "for_me": mine}


class ApproveIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    grade: str | None = Field(None, max_length=16)
    city: str | None = Field(None, max_length=80)
    department: str | None = Field(None, max_length=80)
    employee_code: str | None = Field(None, max_length=40)


class RejectIn(BaseModel):
    note: str | None = Field(None, max_length=300)


def _pending(s: Session, req_id: int) -> AccessRequest:
    row = s.get(AccessRequest, req_id)
    if row is None or row.status == "draft":
        raise HTTPException(404, "Request not found")
    if row.status != "pending":
        raise HTTPException(409, f"This request was already {row.status}")
    return row


@admin.post("/{req_id}/approve")
def approve(req_id: int, body: ApproveIn, request: Request, s: Session = Depends(get_db),
            me: User = Depends(require_admin)):
    from .admin import _normalise_grade, _user_out

    row = _pending(s, req_id)
    params = services(request).kb.current().params
    try:
        grade = _normalise_grade(body.grade, params)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if s.scalar(select(User.id).where(User.email == row.email)):
        raise HTTPException(409, "An account with this email already exists. Edit it under Employees instead.")
    linked = not s.scalar(select(User.id).where(User.google_sub == row.google_sub))
    u = User(email=row.email, name=body.name.strip(), role="employee", grade=grade,
             city=(body.city or "").strip().title() or None, department=(body.department or "").strip() or None,
             employee_code=(body.employee_code or "").strip() or None,
             google_sub=row.google_sub if linked else None)
    s.add(u)
    s.flush()
    row.status, row.decided_at, row.decided_by_id, row.user_id = "approved", utcnow(), me.id, u.id
    audit.record(s, "access.approved", me, f"user:{u.id}", {"email": u.email, "request": row.id}, ip=client_ip(request))
    s.commit()
    return {"request": _out(row, me), "user": _user_out(u, params)}


@admin.post("/{req_id}/reject")
def reject(req_id: int, body: RejectIn, request: Request, s: Session = Depends(get_db),
           me: User = Depends(require_admin)):
    row = _pending(s, req_id)
    row.status, row.decided_at, row.decided_by_id = "rejected", utcnow(), me.id
    row.decision_note = (body.note or "").strip() or None
    audit.record(s, "access.rejected", me, f"access:{row.id}", {"email": row.email}, ip=client_ip(request))
    s.commit()
    return _out(row, me)
