"""Leave requests: which days count, and the checks a request must pass before it reaches HR.

A request is for a run of calendar days. Saturdays, Sundays and the holidays in holidays.py are not counted, so an
employee does not spend leave on a day the office is closed anyway. HR approves or rejects; nothing here decides.
"""
from __future__ import annotations

from datetime import date, timedelta

from . import holidays

KINDS = {"sick": "Sick leave", "casual": "Casual leave", "earned": "Earned leave", "other": "Other leave"}
MAX_SPAN = 60            # calendar days in one request
BACK_DAYS = 30           # sick leave is often applied for after the fact
AHEAD_DAYS = 365
OPEN = ("pending", "approved")


def count(start: date, end: date) -> dict:
    """The working days from `start` to `end`, both included, and the days left out with the reason for each."""
    closed = {h["date"]: h["name"] for year in range(start.year, end.year + 1) for h in holidays.for_year(year)}
    days, skipped = 0, []
    for i in range((end - start).days + 1):
        d = start + timedelta(days=i)
        if d in closed:
            skipped.append({"date": d.isoformat(), "why": closed[d]})
        elif d.weekday() >= 5:
            skipped.append({"date": d.isoformat(), "why": "Saturday" if d.weekday() == 5 else "Sunday"})
        else:
            days += 1
    return {"days": days, "skipped": skipped}


def problem(start: date, end: date, today: date) -> str | None:
    """Why these dates cannot be requested, in words for the employee. None when they are fine."""
    if end < start:
        return "The last day cannot be before the first day."
    if (end - start).days + 1 > MAX_SPAN:
        return f"One request can cover up to {MAX_SPAN} days. Please send a second request for the rest."
    if start < today - timedelta(days=BACK_DAYS):
        return f"Leave can be requested for up to {BACK_DAYS} days back. For older dates please message HR."
    if start > today + timedelta(days=AHEAD_DAYS):
        return "Leave can be requested up to one year ahead."
    if not count(start, end)["days"]:
        return "These dates are all weekends or holidays, so no leave is needed."
    return None
