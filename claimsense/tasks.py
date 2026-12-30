"""Tasks: the arithmetic behind the task report. No model is involved and nothing here is an opinion of the software.

A task is on time when it was marked done at or before the moment it was due. The marks are the reviewer's own choice
on three fixed points; this file only counts them.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import NamedTuple

CRITERIA = {"quality": "Quality of the work", "complete": "Did everything that was asked",
            "teamwork": "Worked well with the team"}
MARKS = {"strong": "Strong", "fine": "Fine", "weak": "Needs work"}
SHIFTS = {"day": "Day shift", "night": "Night shift"}
INDIA = timedelta(hours=5, minutes=30)                 # India has one time zone and no summer time


class Task(NamedTuple):
    status: str
    created_at: datetime
    due_at: datetime
    done_at: datetime | None
    marks: dict | None


def due_at(due_on: str, due_time: str) -> datetime:
    """India's date and time as a naive UTC moment. Raises ValueError for a date or time that does not exist."""
    return datetime.fromisoformat(f"{due_on}T{due_time}:00") - INDIA


def summarise(tasks: list[Task], now: datetime) -> dict:
    """Counts for one group of tasks. Cancelled tasks must be left out by the caller."""
    done = [t for t in tasks if t.done_at is not None]
    on_time = sum(t.done_at <= t.due_at for t in done)
    overdue = sum(t.done_at is None and now > t.due_at for t in tasks)
    hours = [(t.done_at - t.created_at).total_seconds() / 3600 for t in done]
    counts = dict.fromkeys(MARKS, 0)
    reviewed = 0
    for t in tasks:
        if t.status == "reviewed" and t.marks:
            reviewed += 1
            for mark in t.marks.values():
                if mark in counts:
                    counts[mark] += 1
    given = sum(counts.values())
    closed = len(done) + overdue                        # every task whose time has come, finished or not
    return {"assigned": len(tasks), "done": len(done), "on_time": on_time, "late": len(done) - on_time,
            "overdue": overdue, "open": len(tasks) - len(done) - overdue,
            "on_time_pct": round(on_time / closed * 100) if closed else None,
            "avg_hours": round(sum(hours) / len(hours), 1) if hours else None,
            "reviewed": reviewed, "waiting_review": sum(t.status == "done" for t in tasks), "marks": counts,
            "strong_pct": round(counts["strong"] / given * 100) if given else None,
            "weak_pct": round(counts["weak"] / given * 100) if given else None}
