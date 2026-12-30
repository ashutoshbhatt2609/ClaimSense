"""Employee claims and HR's monthly review."""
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
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from .. import audit, claims
from ..assistant import bill_check, receipts
from ..db import utcnow
from ..models import ExpenseBill, TeamAllowance, User
from .deps import client_ip, current_user, get_db, require_admin, services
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
            "receipt_reading": receipts.reads(svc), "readers": receipts.readers(svc),
            "bill_check": bill_check.enabled(svc), "place_check": bill_check.looks_up(svc)}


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
    if not receipts.reads(svc):
        raise HTTPException(404, "Reading receipts is not switched on")
    if not svc.limiter.allow(f"receipt:{user.id}", 10, 60):
        raise HTTPException(429, "Too many receipts at once. Please wait a minute.")
    data, mime = read_upload(receipt)
    if not svc.budget.allows_model():
        raise HTTPException(503, "This month's AI budget is used up. Please fill in the details yourself.")
    if svc.tokens.company_used_up():
        raise HTTPException(503, "Today's AI limit is used up. Please fill in the details yourself.")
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
           declaration: Annotated[str, Form(max_length=500)] = "", purpose: Annotated[str, Form(max_length=300)] = "",
           user: User = Depends(current_user), s: Session = Depends(get_db)):
    if spent_on > date.today():
        raise HTTPException(422, "Expense date is in the future")
    svc = services(request)
    st, late_reason, declaration = svc.settings, late_reason.strip(), declaration.strip()
    late = claims.days_late(spent_on, st.claim_deadline_days)
    if late and not late_reason:
        raise HTTPException(422, f"This expense is older than {st.claim_deadline_days} days. Give a reason, so HR "
                                 "can decide on it.")
    if receipt is not None and receipt.filename:
        data, mime = read_upload(receipt)
        digest, declaration = hashlib.sha256(data).hexdigest(), None
    else:
        if not declaration:
            raise HTTPException(422, "Attach the receipt, or say how it was lost")
        if amount > Decimal(str(st.declaration_max_inr)):
            raise HTTPException(422, f"Without a receipt you can claim up to ₹{claims.inr(st.declaration_max_inr)}")
        s.execute(select(User.id).where(User.id == user.id).with_for_update())      # two at once cannot both be the last
        if claims.declarations_used(s, user.id) >= st.declarations_per_quarter:
            raise HTTPException(409, f"You have used your {st.declarations_per_quarter} lost-receipt claims for this quarter")
        data, mime, digest = b"", "", f"declaration-{uuid.uuid4().hex}"
    snap = svc.kb.current()
    bill = ExpenseBill(user_id=user.id, employee=user.email, team=user.department or "Unassigned",
                       spent_on=spent_on.isoformat(), paise=int(amount * 100), category=category,
                       check=check_limit(snap, user, category, city.strip(), amount, nights)["text"], version=snap.version,
                       nights=nights if category in claims.STAY else None, vendor=vendor.strip() or None,
                       purpose=" ".join(purpose.split()) or None,
                       late_reason=late_reason if late else None, declaration=declaration,
                       receipt=data, mime=mime, digest=digest)
    s.add(bill)
    checked = bool(mime) and bill_check.enabled(svc)          # a lost receipt leaves nothing to compare
    if checked:
        bill.ai_check = {"state": "waiting"}
    try:
        s.flush()
        audit.record(s, "claim.submitted", user, f"claim:{bill.id}",
                     {"amount_inr": bill.paise / 100, "spent_on": bill.spent_on, "type": category, "vendor": bill.vendor,
                      "receipt": bool(mime), "late": bool(late)}, client_ip(request))
        if checked:
            svc.jobs.enqueue(s, bill_check.KIND, {"bill_id": bill.id, "city": city.strip()})
        s.commit()
    except IntegrityError:
        s.rollback()
        if s.scalar(select(ExpenseBill.id).where(ExpenseBill.user_id == user.id, ExpenseBill.digest == digest)):
            raise HTTPException(409, "You already submitted this receipt")
        raise
    if checked:
        svc.jobs.wake()
        if not svc.jobs.background:
            svc.jobs.drain()
    return {"id": bill.id}


FIELDS = ("id", "employee", "team", "spent_on", "category", "paise", "check", "version", "status", "reviewer",
          "priority", "nights", "vendor", "purpose", "late_reason", "declaration", "decision_note")


def claim_rows(q, user, s, digests=None) -> list[dict]:
    """Claims with their tracker, and whether `user` can decide on them (HR, but never on their own claim)."""
    out = []
    for b, owner in s.execute(q.options(defer(ExpenseBill.receipt)).order_by(ExpenseBill.spent_on, ExpenseBill.id)).all():
        if digests is not None:
            digests[b.id] = b.digest
        out.append({**{f: getattr(b, f) for f in FIELDS}, "grade": owner.grade if owner else None,
                    "submitted_at": claims.iso(b.submitted_at), "has_receipt": bool(b.mime),
                    "receipt_type": b.mime,
                    "steps": claims.steps(b),
                    "ai_check": b.ai_check if user.role == "admin" and b.user_id != user.id else None,
                    "can_decide": b.status == "pending" and user.role == "admin" and b.user_id != user.id})
    return out


def with_owner():
    return select(ExpenseBill, User).outerjoin(User, ExpenseBill.user_id == User.id)


def everyone(admin, s) -> list[dict]:
    """Every claim for HR. Open ones carry what the checks found: `reasons`, and the claims they may duplicate."""
    digests: dict[int, str] = {}
    rows = claim_rows(with_owner(), admin, s, digests)
    twins = claims.twins(rows, digests)
    why = claims.attention(rows, twins)
    return [{**r, "reasons": why.get(r["id"], []), "duplicates": twins.get(r["id"], [])} for r in rows]


def monthly(month, user, s, mine=False):
    q = with_owner()
    if month:
        q = q.where(ExpenseBill.spent_on.startswith(month + "-"))
    if mine or user.role != "admin":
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
def list_bills(month: Month, all_dates: bool = False, mine: bool = False, user: User = Depends(current_user),
               s: Session = Depends(get_db)):
    """An employee's own claims, or everyone's for HR. `mine` gives HR only their own, for the employee pages."""
    if mine or user.role != "admin":
        return {"bills": monthly(None if all_dates else month, user, s, mine)[::-1], "teams": []}
    rows = everyone(user, s)
    monthly_rows = [r for r in rows if r["spent_on"].startswith(month + "-")]
    return {"bills": (rows if all_dates else monthly_rows)[::-1], "teams": team_totals(month, monthly_rows, s)}


@router.get("/attention")
def needs_attention(admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    """Every open claim, because only HR can decide one, with what the checks found. Oldest submission first."""
    bills = [r for r in everyone(admin, s) if r["status"] == "pending"]
    return {"bills": sorted(bills, key=lambda r: (r["submitted_at"] or "", r["id"])),
            "checking": sum((r["ai_check"] or {}).get("state") == "waiting" for r in bills),
            "slow_days": claims.SLOW_DAYS}


class Budget(BaseModel):
    team: str = Field(min_length=1, max_length=80)
    amount: Money


@router.put("/budget")
def budget(month: Month, body: Budget, request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    name = body.team.strip()
    if not name:
        raise HTTPException(422, "Enter a team")
    old = s.get(TeamAllowance, (month, name))
    audit.record(s, "claim.allowance", admin, f"team:{name}"[:255], {"team": name, "month": month, "amount_inr": float(body.amount),
                 "was_inr": old.paise / 100 if old else None}, client_ip(request))
    s.merge(TeamAllowance(month=month, team=name, paise=int(body.amount * 100)))
    try:
        s.commit()
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, "Budget changed concurrently. Refresh and retry.")
    return {"ok": True}


@router.put("/{bill_id}/priority")
def set_priority(bill_id: int, priority: Literal["normal", "high", "low"], request: Request,
                 admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    result = s.execute(update(ExpenseBill).where(ExpenseBill.id == bill_id, ExpenseBill.status == "pending",
                       ExpenseBill.user_id != admin.id).values(priority=priority))
    if result.rowcount != 1:
        raise HTTPException(409, "Select a pending bill submitted by another person")
    audit.record(s, "claim.priority", admin, f"claim:{bill_id}", {"priority": priority}, client_ip(request))
    s.commit()
    return {"priority": priority}


class Decision(BaseModel):
    note: str = Field("", max_length=300)            # the reason, which the employee can read


@router.post("/{bill_id}/decision")
def decide(bill_id: int, status: Literal["approved", "rejected"], request: Request, body: Decision | None = None,
           admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    """The only place a claim's status changes, and it takes a person in HR."""
    note = body.note.strip() if body else ""
    warnings = next((r["reasons"] for r in everyone(admin, s) if r["id"] == bill_id), [])      # what HR was shown
    result = s.execute(update(ExpenseBill).where(ExpenseBill.id == bill_id, ExpenseBill.status == "pending",
                       ExpenseBill.user_id != admin.id).values(status=status, reviewer=admin.email, decided_at=utcnow(),
                                                             decision_note=note or None))
    if result.rowcount != 1:
        raise HTTPException(409, "Select a pending bill submitted by another person")
    b = s.get(ExpenseBill, bill_id)
    audit.record(s, f"claim.{status}", admin, f"claim:{bill_id}",
                 {"employee": b.employee, "amount_inr": b.paise / 100, "spent_on": b.spent_on,
                  "warnings": warnings, "reason": note or None}, client_ip(request))
    s.commit()
    return {"status": status}


@router.get("/{bill_id}/receipt")
def download(bill_id: int, view: bool = False, user: User = Depends(current_user), s: Session = Depends(get_db)):
    b = s.get(ExpenseBill, bill_id)
    if b is None or not b.mime or (user.role != "admin" and b.user_id != user.id):
        raise HTTPException(404, "Receipt unavailable")
    ext = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}[b.mime]
    headers = {"Content-Disposition": f'{"inline" if view else "attachment"}; filename="receipt-{b.id}.{ext}"',
               "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if view:                       # shown in a box on our own claims page, and still never on another site
        headers |= {"X-Frame-Options": "SAMEORIGIN", "Content-Security-Policy": "default-src 'none'; frame-ancestors 'self'"}
    return Response(b.receipt, media_type=b.mime, headers=headers)


@router.get("/excel")
def export(month: Month, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    rows = monthly(month, admin, s)
    book = Workbook()
    sheet = book.active
    sheet.title = "Bills"
    sheet.append(["Employee", "Team", "Expense date", "Category", "INR", "Policy check", "Policy version", "Decision", "Reviewed by", "Bill ID",
                  "Nights", "Vendor", "Reason for late claim", "Lost receipt statement", "HR's reason", "What it was for"])
    for r in rows:
        sheet.append([r["employee"], r["team"], r["spent_on"], r["category"], r["paise"]/100, r["check"], r["version"], r["status"], r["reviewer"], r["id"],
                      r["nights"], r["vendor"], r["late_reason"], r["declaration"], r["decision_note"], r["purpose"]])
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
