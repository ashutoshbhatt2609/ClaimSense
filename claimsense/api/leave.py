"""Leave requests: an employee asks, a person in HR approves or rejects."""
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .. import audit, holidays, leave
from ..db import utcnow
from ..models import LeaveRequest, User
from .deps import client_ip, current_user, get_db, require_admin

router = APIRouter(prefix="/api/leave", tags=["leave"])
Kind = Literal["sick", "casual", "earned", "other"]


class LeaveIn(BaseModel):
    kind: Kind
    start_on: date
    end_on: date
    reason: str = Field(min_length=3, max_length=500)


class Decision(BaseModel):
    note: str = Field("", max_length=300)            # the reason, which the employee can read


def row(r: LeaveRequest, user: User) -> dict:
    return {"id": r.id, "employee": r.employee, "name": r.name, "team": r.team, "kind": r.kind,
            "kind_label": leave.KINDS.get(r.kind, r.kind), "start_on": r.start_on, "end_on": r.end_on, "days": r.days,
            "reason": r.reason, "status": r.status, "reviewer": r.reviewer, "decision_note": r.decision_note,
            "requested_at": r.requested_at.isoformat() + "Z", "decided_at": r.decided_at.isoformat() + "Z" if r.decided_at else None,
            "own": r.user_id == user.id,
            "can_decide": r.status == "pending" and user.role == "admin" and r.user_id != user.id,
            "can_cancel": r.user_id == user.id and (r.status == "pending" or (
                r.status == "approved" and r.start_on > holidays.today_in_india().isoformat()))}


@router.get("/preview")
def preview(start_on: date, end_on: date, user: User = Depends(current_user)):
    """The day count for the form, before anything is sent."""
    today = holidays.today_in_india()
    why = leave.problem(start_on, end_on, today)
    return {**(leave.count(start_on, end_on) if end_on >= start_on and (end_on - start_on).days < leave.MAX_SPAN
               else {"days": 0, "skipped": []}), "problem": why}


@router.post("")
def request_leave(body: LeaveIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    today = holidays.today_in_india()
    why = leave.problem(body.start_on, body.end_on, today)
    if why:
        raise HTTPException(422, why)
    start, end = body.start_on.isoformat(), body.end_on.isoformat()
    clash = s.scalars(select(LeaveRequest).where(LeaveRequest.user_id == user.id, LeaveRequest.status.in_(leave.OPEN),
                                                 LeaveRequest.start_on <= end, LeaveRequest.end_on >= start)).first()
    if clash:
        raise HTTPException(409, f"You already have a {clash.status} request from {clash.start_on} to {clash.end_on}. "
                                 "Cancel it first, or choose other dates.")
    r = LeaveRequest(user_id=user.id, employee=user.email, name=user.name, team=(user.department or "Unassigned")[:80],
                     kind=body.kind, start_on=start, end_on=end, days=leave.count(body.start_on, body.end_on)["days"],
                     reason=" ".join(body.reason.split()))
    s.add(r)
    s.flush()
    audit.record(s, "leave.request", user, f"leave:{r.id}", {"kind": r.kind, "from": start, "to": end, "days": r.days},
                 client_ip(request))
    s.commit()
    return {"id": r.id, "days": r.days}


@router.get("")
def my_leave(user: User = Depends(current_user), s: Session = Depends(get_db)):
    """Only this person's own requests, for everyone, HR included."""
    rows = s.scalars(select(LeaveRequest).where(LeaveRequest.user_id == user.id)
                     .order_by(LeaveRequest.start_on.desc(), LeaveRequest.id.desc())).all()
    year = str(holidays.today_in_india().year)
    taken = {k: 0 for k in leave.KINDS}
    for r in rows:
        if r.status == "approved" and r.start_on.startswith(year):
            taken[r.kind] = taken.get(r.kind, 0) + r.days
    return {"kinds": leave.KINDS, "today": holidays.today_in_india().isoformat(), "year": int(year),
            "approved_days": taken, "requests": [row(r, user) for r in rows]}


@router.get("/all")
def all_leave(admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    """Every request, for HR: the ones waiting first, oldest first, then the decided ones, newest first."""
    rows = s.scalars(select(LeaveRequest).order_by(LeaveRequest.id.desc()).limit(500)).all()
    waiting = sorted((r for r in rows if r.status == "pending"), key=lambda r: r.id)
    approved = s.scalars(select(LeaveRequest).where(LeaveRequest.status == "approved")).all() if waiting else []

    def facts(r: LeaveRequest) -> dict:
        """What helps HR decide: days this person already has this year, and who else in the team is away then."""
        return {"taken": sum(a.days for a in approved if a.user_id == r.user_id and a.start_on[:4] == r.start_on[:4]),
                "away": sorted({a.name for a in approved if a.team == r.team and a.user_id != r.user_id
                                and a.start_on <= r.end_on and a.end_on >= r.start_on})}

    return {"pending": [{**row(r, admin), **facts(r)} for r in waiting],
            "decided": [row(r, admin) for r in rows if r.status != "pending"]}


@router.get("/count")
def waiting_count(admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    return {"pending": s.scalar(select(func.count()).select_from(LeaveRequest).where(
        LeaveRequest.status == "pending", LeaveRequest.user_id != admin.id)) or 0}


@router.post("/{leave_id}/decision")
def decide(leave_id: int, status: Literal["approved", "rejected"], request: Request, body: Decision | None = None,
           admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    """The only place a request is approved or rejected, and it takes a person in HR who is not the requester."""
    note = body.note.strip() if body else ""
    result = s.execute(update(LeaveRequest).where(LeaveRequest.id == leave_id, LeaveRequest.status == "pending",
                       LeaveRequest.user_id != admin.id).values(status=status, reviewer=admin.email, decided_at=utcnow(),
                                                              decision_note=note or None))
    if result.rowcount != 1:
        raise HTTPException(409, "Select a waiting request sent by another person")
    r = s.get(LeaveRequest, leave_id)
    audit.record(s, f"leave.{status}", admin, f"leave:{leave_id}",
                 {"employee": r.employee, "kind": r.kind, "from": r.start_on, "to": r.end_on, "days": r.days,
                  "reason": note or None}, client_ip(request))
    s.commit()
    return {"status": status}


@router.post("/{leave_id}/cancel")
def cancel(leave_id: int, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    """The requester takes it back: while it waits, or after approval as long as the leave has not started."""
    r = s.get(LeaveRequest, leave_id)
    if r is None or r.user_id != user.id:
        raise HTTPException(404, "Request not found")
    if not row(r, user)["can_cancel"]:
        raise HTTPException(409, "This request can no longer be cancelled. Please message HR.")
    r.status = "cancelled"
    audit.record(s, "leave.cancelled", user, f"leave:{leave_id}", {"kind": r.kind, "from": r.start_on, "to": r.end_on}, client_ip(request))
    s.commit()
    return {"status": "cancelled"}
