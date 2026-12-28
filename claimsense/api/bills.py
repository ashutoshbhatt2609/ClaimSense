"""Employee claims, the manager's decision, and HR's monthly review."""
import hashlib
import logging
import uuid
from datetime import date
from decimal import Decimal
from io import BytesIO
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from openpyxl import Workbook
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from .. import claims
from ..assistant import receipts
from ..db import utcnow
from ..models import ExpenseBill, TeamAllowance, User
from .deps import current_user, get_db, require_admin, services
from .employee import entitlements

log = logging.getLogger("claimsense.bills")
router = APIRouter(prefix="/api/bills", tags=["expenses"])
Month = Annotated[str, Query(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]
Money = Annotated[Decimal, Field(ge=0, le=10000000, decimal_places=2)]
Category = Literal["hotel", "lodging", "travel", "meals", "medical", "office", "other"]
TYPES = {b"%PDF-": "application/pdf", b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png"}


def check_limit(snap, user, category, city, amount, nights=None) -> dict:
    groups = entitlements(snap, user.grade, city) if user.grade and city else []
    return claims.check_limit(groups, user.grade, category, city, amount, nights)


def read_upload(receipt: UploadFile) -> tuple[bytes, str]:
    data = receipt.file.read(5 * 1024**2 + 1)
    mime = next((kind for prefix, kind in TYPES.items() if data.startswith(prefix)), None)
    if not mime or len(data) > 5 * 1024**2:
        raise HTTPException(422, "Upload a PDF, PNG or JPEG receipt up to 5 MiB")
    return data, mime


@router.get("/rules")
def rules(request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    """What the claim form needs to know before anything is filled in."""
    svc = services(request)
    st = svc.settings
    return {"deadline_days": st.claim_deadline_days, "declaration_max": st.declaration_max_inr,
            "declarations_per_quarter": st.declarations_per_quarter,
            "declarations_left": max(0, st.declarations_per_quarter - claims.declarations_used(s, user.id)),
            "receipt_reading": receipts.reader(svc) is not None}


@router.get("/check")
def check(request: Request, category: Category, amount: Annotated[Decimal, Query(gt=0, le=10000000)],
          city: Annotated[str, Query(max_length=80)] = "", nights: Annotated[int | None, Query(ge=1, le=60)] = None,
          user: User = Depends(current_user)):
    """The same limit check a submitted claim gets, while the form is being filled. Saves nothing."""
    return check_limit(services(request).kb.current(), user, category, city.strip(), amount, nights)


@router.post("/read")
def read_receipt(request: Request, receipt: Annotated[UploadFile, File()], user: User = Depends(current_user)):
    """Suggest the date, amount and vendor from a receipt. Nothing is saved; the employee checks and submits."""
    svc = services(request)
    if receipts.reader(svc) is None:
        raise HTTPException(404, "Reading receipts is not switched on")
    if not svc.limiter.allow(f"receipt:{user.id}", 10, 60):
        raise HTTPException(429, "Too many receipts at once. Please wait a minute.")
    data, mime = read_upload(receipt)
    if not svc.budget.allows_model():
        raise HTTPException(503, "This month's AI budget is used up. Please fill in the details yourself.")
    try:
        return receipts.read(svc, data, mime)
    except Exception as e:  # noqa: BLE001  (any provider failure: the employee can always type the details)
        log.warning("Receipt reading failed (%s)", type(e).__name__)
        raise HTTPException(502, "The receipt could not be read. Please fill in the details yourself.") from None


@router.post("")
def submit(request: Request, spent_on: Annotated[date, Form()], amount: Annotated[Decimal, Form(gt=0, le=10000000, decimal_places=2)],
           category: Annotated[Category, Form()], receipt: Annotated[UploadFile | None, File()] = None,
           city: Annotated[str, Form(max_length=80)] = "", nights: Annotated[int | None, Form(ge=1, le=60)] = None,
           vendor: Annotated[str, Form(max_length=120)] = "", late_reason: Annotated[str, Form(max_length=500)] = "",
           declaration: Annotated[str, Form(max_length=500)] = "",
           user: User = Depends(current_user), s: Session = Depends(get_db)):
    if spent_on > date.today():
        raise HTTPException(422, "Expense date is in the future")
    svc = services(request)
    st, late_reason, declaration = svc.settings, late_reason.strip(), declaration.strip()
    late = claims.days_late(spent_on, st.claim_deadline_days)
    if late and not late_reason:
        raise HTTPException(422, f"This expense is older than {st.claim_deadline_days} days. Give a reason, so your "
                                 "department head can decide on it.")
    if receipt is not None and receipt.filename:
        data, mime = read_upload(receipt)
        digest, declaration = hashlib.sha256(data).hexdigest(), None
    else:
        if not declaration:
            raise HTTPException(422, "Attach the receipt, or say how it was lost")
        if amount > Decimal(str(st.declaration_max_inr)):
            raise HTTPException(422, f"Without a receipt you can claim up to INR {st.declaration_max_inr:g}")
        s.execute(select(User.id).where(User.id == user.id).with_for_update())      # two at once cannot both be the last
        if claims.declarations_used(s, user.id) >= st.declarations_per_quarter:
            raise HTTPException(409, f"You have used your {st.declarations_per_quarter} lost-receipt claims for this quarter")
        data, mime, digest = b"", "", f"declaration-{uuid.uuid4().hex}"
    snap = svc.kb.current()
    bill = ExpenseBill(user_id=user.id, employee=user.email, team=user.department or "Unassigned",
                       spent_on=spent_on.isoformat(), paise=int(amount * 100), category=category,
                       check=check_limit(snap, user, category, city.strip(), amount, nights)["text"], version=snap.version,
                       nights=nights if category in claims.STAY else None, vendor=vendor.strip() or None,
                       late_reason=late_reason if late else None, declaration=declaration,
                       receipt=data, mime=mime, digest=digest)
    s.add(bill)
    try:
        s.commit()
    except IntegrityError:
        s.rollback()
        if s.scalar(select(ExpenseBill.id).where(ExpenseBill.user_id == user.id, ExpenseBill.digest == digest)):
            raise HTTPException(409, "You already submitted this receipt")
        raise
    step, person = claims.Approvers(s).waiting(bill, user)
    return {"id": bill.id, "waiting_on": {"step": step, "who": person.name if person is not None else None}}


FIELDS = ("id", "employee", "team", "spent_on", "category", "paise", "check", "version", "status", "reviewer",
          "priority", "nights", "vendor", "late_reason", "declaration")


def claim_rows(q, user, s, digests=None) -> list[dict]:
    """Claims with their tracker, and whether `user` is the person who decides next."""
    people, out = claims.Approvers(s), []
    for b, owner in s.execute(q.options(defer(ExpenseBill.receipt)).order_by(ExpenseBill.spent_on, ExpenseBill.id)).all():
        step, person = people.waiting(b, owner)
        mine = person.id == user.id if person is not None else user.role == "admin"
        if digests is not None:
            digests[b.id] = b.digest
        out.append({**{f: getattr(b, f) for f in FIELDS}, "grade": owner.grade if owner else None,
                    "submitted_at": claims.iso(b.submitted_at), "has_receipt": bool(b.mime),
                    "waiting_on": {"step": step, "who": person.name if person is not None else None} if step else None,
                    "steps": people.steps(b, owner), "can_decide": bool(step) and mine and b.user_id != user.id})
    return out


def with_owner():
    return select(ExpenseBill, User).outerjoin(User, ExpenseBill.user_id == User.id)


def monthly(month, user, s):
    q = with_owner()
    if month:
        q = q.where(ExpenseBill.spent_on.startswith(month + "-"))
    if user.role != "admin":
        q = q.where(ExpenseBill.user_id == user.id)
    return claim_rows(q, user, s)


def team_totals(month, rows, s):
    totals = {}
    def team(name):
        return totals.setdefault(name, {"team": name, "budget": None, "pending": 0, "approved": 0, "rejected": 0})
    for b in s.scalars(select(TeamAllowance).where(TeamAllowance.month == month)):
        team(b.team)["budget"] = b.paise
    for row in rows:
        team(row["team"])[row["status"]] += row["paise"]
    return sorted(totals.values(), key=lambda item: item["team"])


@router.get("")
def list_bills(month: Month, all_dates: bool = False, user: User = Depends(current_user), s: Session = Depends(get_db)):
    rows = monthly(None if all_dates else month, user, s)
    monthly_rows = [r for r in rows if r["spent_on"].startswith(month)] if all_dates else rows
    return {"bills": rows[::-1], "teams": team_totals(month, monthly_rows, s) if user.role == "admin" else []}


@router.get("/approvals")
def approvals(user: User = Depends(current_user), s: Session = Depends(get_db)):
    """Claims waiting for this person as a manager or department head, oldest first."""
    managed = User.manager_id == user.id
    if user.heads_department and user.department:
        managed = managed | (func.lower(func.trim(User.department)) == user.department.strip().lower())
    rows = claim_rows(with_owner().where(ExpenseBill.status == "pending", managed), user, s)
    return {"bills": [r for r in rows if r["can_decide"] and r["waiting_on"]["step"] != "hr"]}


@router.get("/attention")
def needs_attention(admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    """Open claims that need a person first, each with the reasons why, oldest submission first."""
    digests: dict[int, str] = {}
    rows = claim_rows(with_owner(), admin, s, digests)
    why = claims.attention(rows, digests)
    bills = [{**r, "reasons": why[r["id"]]} for r in rows if r["id"] in why]
    return {"bills": sorted(bills, key=lambda r: (r["submitted_at"] or "", r["id"])),
            "pending": sum(r["status"] == "pending" for r in rows), "slow_days": claims.SLOW_DAYS}


class Budget(BaseModel):
    team: str = Field(min_length=1, max_length=80)
    amount: Money


@router.put("/budget")
def budget(month: Month, body: Budget, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    name = body.team.strip()
    if not name:
        raise HTTPException(422, "Enter a team")
    s.merge(TeamAllowance(month=month, team=name, paise=int(body.amount * 100)))
    try:
        s.commit()
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, "Budget changed concurrently. Refresh and retry.")
    return {"ok": True}


@router.put("/{bill_id}/priority")
def set_priority(bill_id: int, priority: Literal["normal", "high", "low"],
                 admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    result = s.execute(update(ExpenseBill).where(ExpenseBill.id == bill_id, ExpenseBill.status == "pending",
                       ExpenseBill.user_id != admin.id).values(priority=priority))
    if result.rowcount != 1:
        raise HTTPException(409, "Select a pending bill submitted by another person")
    s.commit()
    return {"priority": priority}


@router.post("/{bill_id}/decision")
def decide(bill_id: int, status: Literal["approved", "rejected"], user: User = Depends(current_user),
           s: Session = Depends(get_db)):
    """The manager, the department head (late claims) and HR decide in turn. One rejection ends the claim."""
    found = s.execute(with_owner().options(defer(ExpenseBill.receipt)).where(ExpenseBill.id == bill_id)).first()
    bill, owner = found or (None, None)
    people = claims.Approvers(s)
    chain = [p for p in (people.manager(owner), people.head(owner)) if p is not None]
    if user.role != "admin" and user.id not in [p.id for p in chain]:
        raise HTTPException(403, "Only the approver or HR can decide on this claim")
    if bill is None or bill.status != "pending" or bill.user_id == user.id:
        raise HTTPException(409, "Select a pending bill submitted by another person")
    step, person = people.waiting(bill, owner)
    if person is not None and person.id != user.id:
        raise HTTPException(409, f"This claim is waiting for {person.name} first")
    if person is None and user.role != "admin":
        raise HTTPException(409, "You have already decided. This claim is with HR now.")
    now, still_open = utcnow(), [ExpenseBill.id == bill_id, ExpenseBill.status == "pending"]
    if step != "hr":
        still_open.append((ExpenseBill.manager_by if step == "manager" else ExpenseBill.head_by).is_(None))
    if status == "approved" and step != "hr":
        values = {f"{step}_by": user.email, f"{step}_at": now}
        head = people.head(owner)
        if step == "manager" and bill.late_reason and head is not None and head.id == user.id:
            values |= {"head_by": user.email, "head_at": now}          # the same person need not answer twice
    else:
        values = {"status": status, "reviewer": user.email, "decided_at": now, "decided_step": step}
    if s.execute(update(ExpenseBill).where(*still_open).values(**values)).rowcount != 1:
        raise HTTPException(409, "Someone else has just decided on this claim. Refresh to see it.")
    s.commit()
    return {"status": values.get("status", "pending"), "step": step}


@router.get("/{bill_id}/receipt")
def download(bill_id: int, user: User = Depends(current_user), s: Session = Depends(get_db)):
    b = s.get(ExpenseBill, bill_id)
    allowed = b is not None and (user.role == "admin" or b.user_id == user.id
                                 or user.email in (b.manager_by, b.head_by, b.reviewer))
    if b is not None and not allowed:                     # an approver may open the receipt when it is their turn
        _, person = claims.Approvers(s).waiting(b, s.get(User, b.user_id))
        allowed = person is not None and person.id == user.id
    if not allowed or not b.mime:
        raise HTTPException(404, "Receipt unavailable")
    ext = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}[b.mime]
    return Response(b.receipt, media_type=b.mime, headers={"Content-Disposition": f'attachment; filename="receipt-{b.id}.{ext}"',
                    "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


def waiting_for(waiting_on) -> str | None:
    return None if waiting_on is None else waiting_on["who"] or "HR"


@router.get("/excel")
def export(month: Month, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    rows = monthly(month, admin, s)
    book = Workbook()
    sheet = book.active
    sheet.title = "Bills"
    sheet.append(["Employee", "Team", "Expense date", "Category", "INR", "Policy check", "Policy version", "Decision", "Reviewed by", "Bill ID",
                  "Nights", "Vendor", "Reason for late claim", "Lost receipt statement", "Waiting for"])
    for r in rows:
        sheet.append([r["employee"], r["team"], r["spent_on"], r["category"], r["paise"]/100, r["check"], r["version"], r["status"], r["reviewer"], r["id"],
                      r["nights"], r["vendor"], r["late_reason"], r["declaration"], waiting_for(r["waiting_on"])])
    people = book.create_sheet("Employee totals")
    people.append(["Employee", "Team at submission", "Submitted INR", "Approved INR", "Pending INR", "Rejected INR"])
    by_employee = {}
    for row in rows:
        totals = by_employee.setdefault((row["employee"], row["team"]), {"approved": 0, "pending": 0, "rejected": 0})
        totals[row["status"]] += row["paise"]
    for (employee, team), totals in sorted(by_employee.items()):
        people.append([employee, team, sum(totals.values()) / 100,
                       totals["approved"] / 100, totals["pending"] / 100, totals["rejected"] / 100])
    teams = book.create_sheet("Monthly budgets")
    teams.append(["Team", "Allocated INR", "Pending INR", "Approved INR", "Rejected INR", "Remaining after approvals INR"])
    for t in team_totals(month, rows, s):
        remaining = None if t["budget"] is None else (t["budget"]-t["approved"])/100
        teams.append([t["team"], None if t["budget"] is None else t["budget"]/100, t["pending"]/100, t["approved"]/100, t["rejected"]/100, remaining])
    for ws in book:
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for column in ws.columns:
            ws.column_dimensions[column[0].column_letter].width = min(90, max(len(str(c.value or "")) for c in column)+2)
            for cell in column:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    buf = BytesIO()
    book.save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="expenses-{month}.xlsx"', "Cache-Control": "private, no-store"})
