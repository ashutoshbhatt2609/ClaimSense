"""Employee receipts and HR's monthly review."""
import hashlib
from datetime import date, timezone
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

from ..models import ExpenseBill, TeamAllowance, User
from .deps import current_user, get_db, require_admin, services
from .employee import entitlements

router = APIRouter(prefix="/api/bills", tags=["expenses"])
Month = Annotated[str, Query(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]
Money = Annotated[Decimal, Field(ge=0, le=10000000, decimal_places=2)]
TYPES = {b"%PDF-": "application/pdf", b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png"}


def check_limit(snap, user, category, city, amount):
    if not user.grade or not city:
        return "Manual review: missing grade or expense city"
    if category != "hotel":
        return "Manual review: check receipt against policy"
    for group in entitlements(snap, user.grade, city):
        if group["category"] == "hotel":
            limits = [i for i in group["items"] if i["eligible"] and i["unit"] == "night"]
            if len(limits) == 1:
                limit = limits[0]
                verdict = "Within nightly cap" if amount <= Decimal(str(limit["amount"])) else "Above nightly cap"
                return f"{verdict}: INR {limit['amount']:g} ({limit['clause']}, {city}, {user.grade})"
    return "Manual review: no single applicable nightly cap"


@router.post("")
def submit(request: Request, spent_on: Annotated[date, Form()], amount: Annotated[Decimal, Form(gt=0, le=10000000, decimal_places=2)],
           category: Annotated[Literal["hotel", "lodging", "travel", "meals", "medical", "office", "other"], Form()], receipt: Annotated[UploadFile, File()],
           city: Annotated[str, Form(max_length=80)] = "", user: User = Depends(current_user), s: Session = Depends(get_db)):
    if spent_on > date.today():
        raise HTTPException(422, "Expense date is in the future")
    data = receipt.file.read(5 * 1024**2 + 1)
    mime = next((kind for prefix, kind in TYPES.items() if data.startswith(prefix)), None)
    if not mime or len(data) > 5 * 1024**2:
        raise HTTPException(422, "Upload a PDF, PNG or JPEG receipt up to 5 MiB")
    snap = services(request).kb.current()
    bill = ExpenseBill(user_id=user.id, employee=user.email, team=user.department or "Unassigned",
                       spent_on=spent_on.isoformat(), paise=int(amount * 100), category=category,
                       check=check_limit(snap, user, category, city.strip(), amount), version=snap.version,
                       receipt=data, mime=mime, digest=hashlib.sha256(data).hexdigest())
    s.add(bill)
    try:
        s.commit()
    except IntegrityError:
        s.rollback()
        if s.scalar(select(ExpenseBill.id).where(ExpenseBill.user_id == user.id, ExpenseBill.digest == bill.digest)):
            raise HTTPException(409, "You already submitted this receipt")
        raise
    return {"id": bill.id}


def monthly(month, user, s):
    q = select(ExpenseBill, User.grade).outerjoin(User, ExpenseBill.user_id == User.id).options(defer(ExpenseBill.receipt))
    if month:
        q = q.where(ExpenseBill.spent_on.startswith(month + "-"))
    if user.role != "admin":
        q = q.where(ExpenseBill.user_id == user.id)
    rows = s.execute(q.order_by(ExpenseBill.spent_on, ExpenseBill.id)).all()
    return [{"grade": grade, "submitted_at": b.submitted_at.replace(tzinfo=timezone.utc).isoformat() if b.submitted_at else None,
             **{field: getattr(b, field) for field in ("id", "employee", "team", "spent_on", "category", "paise",
                                                     "check", "version", "status", "reviewer", "priority")}} for b, grade in rows]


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
def decide(bill_id: int, status: Literal["approved", "rejected"], admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    result = s.execute(update(ExpenseBill).where(ExpenseBill.id == bill_id, ExpenseBill.status == "pending",
                      ExpenseBill.user_id != admin.id).values(status=status, reviewer=admin.email))
    if result.rowcount != 1:
        raise HTTPException(409, "Select a pending bill submitted by another person")
    s.commit()
    return {"status": status}


@router.get("/{bill_id}/receipt")
def download(bill_id: int, user: User = Depends(current_user), s: Session = Depends(get_db)):
    b = s.get(ExpenseBill, bill_id)
    if not b or (user.role != "admin" and b.user_id != user.id):
        raise HTTPException(404, "Receipt unavailable")
    ext = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}[b.mime]
    return Response(b.receipt, media_type=b.mime, headers={"Content-Disposition": f'attachment; filename="receipt-{b.id}.{ext}"',
                    "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/excel")
def export(month: Month, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    rows = monthly(month, admin, s)
    book = Workbook()
    sheet = book.active
    sheet.title = "Bills"
    sheet.append(["Employee", "Team", "Expense date", "Category", "INR", "Policy check", "Policy version", "Decision", "Reviewed by", "Bill ID"])
    for r in rows:
        sheet.append([r["employee"], r["team"], r["spent_on"], r["category"], r["paise"]/100, r["check"], r["version"], r["status"], r["reviewer"], r["id"]])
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
