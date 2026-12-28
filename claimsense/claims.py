"""Claim rules: hotel limits, the submission deadline, lost receipts, and the claim tracker.

The numbers follow the sample expense policy (EXP-1.1 and EXP-1.3) and can be changed in the settings.
HR is the only level that decides on a claim.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select

from .db import utcnow
from .models import ExpenseBill

STAY = ("hotel", "lodging")
SLOW_DAYS = 7                    # a claim waiting this long is shown to HR as "waiting longest"


# ------------------------------------------------------------------ limits
def check_limit(groups: list[dict], grade: str | None, category: str, city: str, amount: Decimal,
                nights: int | None) -> dict:
    """`groups` are the employee's entitlements in `city`. Returns {"level": ok | over | manual, "text", "limit", "spare"}."""
    def manual(why):
        return {"level": "manual", "text": f"Manual review: {why}", "limit": None, "spare": None}

    if not grade or not city:
        return manual("missing grade or expense city")
    if category not in STAY:
        return manual("check receipt against policy")
    nights = nights or (1 if category == "hotel" else None)
    if nights is None:
        return manual("enter the number of nights")
    limits = [i for g in groups if g["category"] == "hotel" for i in g["items"] if i["eligible"] and i["unit"] == "night"]
    if len(limits) != 1:
        return manual("no single applicable nightly cap")
    nightly = Decimal(str(limits[0]["amount"]))
    total = nightly * nights
    level = "ok" if amount <= total else "over"
    stay = f" x {nights} nights" if nights > 1 else ""
    return {"level": level, "limit": float(total), "spare": float(total - amount),
            "text": f"{'Within' if level == 'ok' else 'Above'} nightly cap: INR {float(nightly):g}{stay} "
                    f"({limits[0]['clause']}, {city}, {grade})"}


def days_late(spent_on: date, allowed: int) -> int:
    """How many days past the deadline an expense is (0 = on time)."""
    return max(0, (date.today() - spent_on).days - allowed)


def quarter_start(now: datetime | None = None) -> datetime:
    now = now or utcnow()
    return now.replace(month=(now.month - 1) // 3 * 3 + 1, day=1, hour=0, minute=0, second=0, microsecond=0)


def declarations_used(s, user_id: int) -> int:
    """Lost-receipt forms sent this calendar quarter. Rejected ones do not count."""
    return s.scalar(select(func.count(ExpenseBill.id)).where(
        ExpenseBill.user_id == user_id, ExpenseBill.declaration.is_not(None), ExpenseBill.status != "rejected",
        ExpenseBill.submitted_at >= quarter_start())) or 0


# ------------------------------------------------------------------ the tracker
def steps(bill) -> list[dict]:
    """Submitted, then HR: each step with its state (done | current | rejected), who and when."""
    state = {"approved": "done", "rejected": "rejected"}.get(bill.status, "current")
    return [{"key": "submitted", "label": "Submitted", "state": "done", "who": None, "at": iso(bill.submitted_at)},
            {"key": "hr", "label": "HR", "state": state, "who": bill.reviewer, "at": iso(bill.decided_at)}]


def iso(at: datetime | None) -> str | None:
    return at.replace(tzinfo=timezone.utc).isoformat() if at else None


# ------------------------------------------------------------------ what HR should look at first
def attention(rows: list[dict], digests: dict[int, str]) -> dict[int, list[str]]:
    """Why each open claim needs a person: over the limit, late, a possible duplicate, doubted by the
    AI check, or waiting too long.

    `rows` are all claims (a duplicate of a decided claim matters too); only open ones get reasons.
    Possible duplicate = the same file from anyone, or the same person, day and amount again."""
    live = [r for r in rows if r["status"] != "rejected"]
    files = Counter(digests[r["id"]] for r in live if r["has_receipt"])
    same = Counter((r["employee"], r["spent_on"], r["paise"]) for r in live)
    slow = (utcnow() - timedelta(days=SLOW_DAYS)).replace(tzinfo=timezone.utc)
    out = {}
    for r in rows:
        if r["status"] != "pending":
            continue
        why = []
        if r["check"].startswith("Above"):
            why.append("over")
        if r["late_reason"]:
            why.append("late")
        if (r["has_receipt"] and files[digests[r["id"]]] > 1) or same[(r["employee"], r["spent_on"], r["paise"])] > 1:
            why.append("duplicate")
        if (r.get("ai_check") or {}).get("verdict") in ("look", "reject"):
            why.append("ai")
        if r["submitted_at"] and datetime.fromisoformat(r["submitted_at"]) < slow:
            why.append("waiting")
        if why:
            out[r["id"]] = why
    return out
