"""Claim rules: hotel limits, the submission deadline, lost receipts, and who decides next.

The numbers follow the sample expense policy (EXP-1.1 and EXP-1.3) and can be changed in the settings.
A claim goes to the employee's manager, then to the department head if it is late, then to HR. A step with nobody to
do it (no manager set, or the account is closed) is skipped, so a claim can never get stuck: HR sees every claim.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, or_, select

from .db import utcnow
from .models import ExpenseBill, User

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


# ------------------------------------------------------------------ who decides
class Approvers:
    """Everyone who can decide on somebody's claim: managers and department heads with an open account."""

    def __init__(self, s):
        managers = select(User.manager_id).where(User.manager_id.is_not(None))
        rows = s.execute(select(User.id, User.name, User.email, User.department, User.heads_department)
                         .where(User.is_active.is_(True), or_(User.heads_department.is_(True), User.id.in_(managers)))
                         .order_by(User.id)).all()
        self.by_id = {r.id: r for r in rows}
        self.names = {r.email: r.name for r in rows}
        self.heads: dict[str, list] = {}
        for r in rows:
            if r.heads_department and r.department:
                self.heads.setdefault(r.department.strip().casefold(), []).append(r)

    def manager(self, owner):
        found = self.by_id.get(owner.manager_id) if owner is not None else None
        return found if found is not None and found.id != owner.id else None

    def head(self, owner):
        team = (owner.department or "").strip().casefold() if owner is not None else ""
        return next((r for r in self.heads.get(team, []) if r.id != owner.id), None)

    def waiting(self, bill, owner):
        """(step, person) for a claim that is still open; the person is None at the HR step."""
        if bill.status != "pending":
            return None, None
        manager, head = self.manager(owner), self.head(owner)
        if manager is not None and not bill.manager_by:
            return "manager", manager
        if bill.late_reason and head is not None and not bill.head_by:
            return "head", head
        return "hr", None

    def steps(self, bill, owner) -> list[dict]:
        """The tracker: every step with who, when and its state (done | current | next | rejected | skipped)."""
        now, _ = self.waiting(bill, owner)
        stopped = (bill.decided_step or "hr") if bill.status == "rejected" else None

        def step(key, label, by, at, person):
            state = ("rejected" if stopped == key else "done" if by else "current" if now == key else
                     "next" if person is not None and now else "skipped")
            if state == "rejected":
                by, at = bill.reviewer, bill.decided_at
            who = self.names.get(by, by) if by else person.name if person is not None else None
            return {"key": key, "label": label, "state": state, "who": who, "at": iso(at)}

        out = [{"key": "submitted", "label": "Submitted", "state": "done", "who": None, "at": iso(bill.submitted_at)},
               step("manager", "Manager", bill.manager_by, bill.manager_at, self.manager(owner))]
        if bill.late_reason:
            out.append(step("head", "Department head", bill.head_by, bill.head_at, self.head(owner)))
        approved = bill.reviewer if bill.status == "approved" else None
        hr = step("hr", "HR", approved, bill.decided_at, None)
        if hr["state"] == "skipped" and now:
            hr["state"] = "next"
        return [x for x in [*out, hr] if x["state"] != "skipped"]


def iso(at: datetime | None) -> str | None:
    return at.replace(tzinfo=timezone.utc).isoformat() if at else None


# ------------------------------------------------------------------ what HR should look at first
def attention(rows: list[dict], digests: dict[int, str]) -> dict[int, list[str]]:
    """Why each open claim needs a person: over the limit, late, a possible duplicate, or waiting too long.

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
        if r["submitted_at"] and datetime.fromisoformat(r["submitted_at"]) < slow:
            why.append("waiting")
        if why:
            out[r["id"]] = why
    return out
