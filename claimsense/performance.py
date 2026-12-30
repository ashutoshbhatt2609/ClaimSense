"""How the performance score is worked out. Plain arithmetic: no database, no model, nothing hidden.

Three things count, all of them results: goals HR and the employee agreed (50), checked work (30) and delivery dates
(20). Screens, keystrokes, location and private chats are never read. The same functions make the number an employee
sees and the number HR sees, and every part comes with a sentence that shows the figures behind it.

Dates here are "YYYY-MM-DD" text, which sorts and compares in the right order.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from statistics import median, stdev
from typing import NamedTuple

from . import holidays, leave

WEIGHTS = {"goals": 50, "accuracy": 30, "on_time": 20}
LABELS = {"goals": "Goals reached", "accuracy": "Accuracy of checked work", "on_time": "Delivered on time"}
DEFAULT_RULES = {"window_days": 90, "min_goals": 3, "min_items": 20,
                 "promotion": {"min_score": 75, "min_accuracy": 95, "min_months": 6}}
WILSON_Z = 1.645                 # 90% range
MEAN_Z = 1.64
MIN_SPREAD = 10                  # three equal goals do not prove that the next one will be equal too
CHECKIN_DAYS, RECOGNITION_DAYS = 14, 60
TEAM_MIN, TEAM_GAP = 3, 10
NOT_MEASURED = ["Your screen, keystrokes or mouse", "Your camera or microphone", "Your location",
                "Your private chats with the assistant", "Hours online or how fast you reply",
                "Approved leave: it moves your dates later and never counts against you"]


class Goal(NamedTuple):
    status: str                  # open | sent | done count; the others are ignored
    progress: float              # 0 to 100
    weight: int
    due: str                     # after leave has moved it
    sent_on: str | None
    confidence: int | None = None


class Check(NamedTuple):
    on: str
    items: int
    errors: int


# ================================================================== small pieces
def whole(x: float) -> int:
    """Round halves up, the way people do it by hand."""
    return math.floor(x + 0.5)


def progress(actual: float, target: float) -> float:
    return min(actual / target, 1.0) * 100 if target > 0 else 0.0


def wilson(good: int, n: int, z: float = WILSON_Z) -> tuple[float, float]:
    """The range (in percent) the true share probably lies in, after seeing `good` out of `n`."""
    if n <= 0:
        return 0.0, 100.0
    p, z2 = good / n, z * z
    mid = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return max(0.0, mid - half) * 100, min(1.0, mid + half) * 100


def india_day(t: datetime) -> str:
    """India's date for a stored (UTC, naive) time."""
    return t.replace(tzinfo=timezone.utc).astimezone(holidays.INDIA).date().isoformat()


@lru_cache(maxsize=4096)
def _works(day: date) -> bool:
    return leave.count(day, day)["days"] == 1


def move_due(created_on: str, due_on: str, away: list[tuple[str, str]]) -> str:
    """The due date, later by one working day for each working day of approved leave between `created_on` and it.
    Days the person is still away do not count as the extra days either."""
    days = set()
    for start, end in away:
        d, last = date.fromisoformat(max(start, created_on)), date.fromisoformat(end)
        while d <= last:
            if _works(d):
                days.add(d)
            d += timedelta(days=1)
    due, left = date.fromisoformat(due_on), sum(d.isoformat() <= due_on for d in days)
    while left:
        due += timedelta(days=1)
        left -= _works(due) and due not in days
    return due.isoformat()


def months_between(start: str, end: str) -> int:
    """Whole months from one date to another."""
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    return max(0, (b.year - a.year) * 12 + b.month - a.month - (b.day < a.day))


def _n(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else many or one + 's'}"


# ================================================================== the score
def measure(goals: list[Goal], checks: list[Check], end: str, rules: dict) -> dict:
    """The score for the window that ends on `end`. Voided and paused checks must be left out by the caller."""
    start = (date.fromisoformat(end) - timedelta(days=rules["window_days"] - 1)).isoformat()
    done = [g for g in goals if g.status == "done" and start <= g.sent_on <= end]
    # Agreed, past its date and (on that day) not sent yet, however long ago, or sent late and waiting for HR. So pressing
    # Send on a late goal changes nothing until HR has looked at it.
    missed = [g for g in goals if g.status in ("open", "sent", "done") and g.due < end
              and (g.sent_on is None or g.sent_on > end or (g.status == "sent" and g.sent_on > g.due))]
    on_time = sum(g.sent_on <= g.due for g in done)
    items = errors = 0
    for c in checks:
        if start <= c.on <= end:
            items, errors = items + c.items, errors + c.errors
    n, dated = len(done), len(done) + len(missed)
    exact = {"goals": sum(g.progress * g.weight for g in done) / sum(g.weight for g in done) if n else None,
             "accuracy": (items - errors) / items * 100 if items else None,
             "on_time": on_time / dated * 100 if dated else None}
    ready = n >= rules["min_goals"] and items >= rules["min_items"]
    points = dict.fromkeys(WEIGHTS)
    score = low = high = None
    if ready:
        share = {k: exact[k] * w / 100 for k, w in WEIGHTS.items()}
        score = whole(sum(share.values()))
        points = _share_out(share, score)
        half = MEAN_Z * max(stdev([g.progress for g in done]) if n > 1 else 0.0, MIN_SPREAD) / math.sqrt(n)
        ranges = {"goals": (max(0.0, exact["goals"] - half), min(100.0, exact["goals"] + half)),
                  "accuracy": wilson(items - errors, items), "on_time": wilson(on_time, dated)}
        low, high = (whole(sum(ranges[k][i] * w / 100 for k, w in WEIGHTS.items())) for i in (0, 1))
    return {"ready": ready, "score": score, "low": low, "high": high, "points": points,
            "values": {k: None if v is None else whole(v) for k, v in exact.items()},
            "done": n, "on_time": on_time, "missed": len(missed), "items": items, "errors": errors,
            "forecast": forecast([(g.confidence, g.sent_on <= g.due) for g in done if g.confidence is not None]
                                 + [(g.confidence, False) for g in missed if g.confidence is not None])}


def _share_out(share: dict[str, float], total: int) -> dict[str, int]:
    """Whole points for each part that add up to the score exactly (the largest fractions are rounded up)."""
    out = {k: math.floor(v) for k, v in share.items()}
    for k in sorted(share, key=lambda k: out[k] - share[k])[:total - sum(out.values())]:
        out[k] += 1
    return out


def forecast(pairs: list[tuple[int, bool]]) -> dict | None:
    """How well the employee judges their own dates: (stated chance, was it on time). Shown, never scored."""
    n = len(pairs)
    if n < 3:
        return None
    return {"n": n, "stated": whole(sum(p for p, _ in pairs) / n), "happened": whole(sum(ok for _, ok in pairs) / n * 100),
            "brier": round(sum((p / 100 - ok) ** 2 for p, ok in pairs) / n, 2)}


def explain(m: dict, rules: dict, paused: int = 0) -> dict:
    """The score block of the page, in words. `paused`: checks in the window that wait for HR's answer."""
    v, missing, waiting = m["values"], [], ""
    if paused:
        waiting = f" {_n(paused, 'questioned check')} not counted until HR answers."
    if m["done"] < rules["min_goals"]:
        missing.append(f"{_n(rules['min_goals'] - m['done'], 'more confirmed goal')} "
                       f"({m['done']} of {rules['min_goals']} so far)")
    if m["items"] < rules["min_items"]:
        missing.append(f"{_n(rules['min_items'] - m['items'], 'more checked item')} "
                       f"({m['items']} of {rules['min_items']} so far)")
        if paused:
            missing.append(f"HR's answer on {_n(paused, 'questioned check')}")
    dated = m["done"] + m["missed"]
    how = {"goals": (f"{_n(m['done'], 'confirmed goal')} reached {v['goals']}% of the target on average. "
                     "Goals with more weight count more.") if m["done"] else "No confirmed goals yet.",
           "accuracy": (f"{m['items'] - m['errors']} of {_n(m['items'], 'checked item')} had no error."
                        if m["items"] else "No checked work yet.") + waiting,
           "on_time": (f"{m['on_time']} of {_n(dated, 'goal')} sent on or before the due date."
                       + (f" {m['missed']} past the date and not confirmed yet." if m["missed"] else ""))
           if dated else "No finished goals yet."}
    return {**{k: m[k] for k in ("ready", "score", "low", "high", "forecast")}, "missing": missing,
            "parts": [{"key": k, "label": LABELS[k], "weight": w, "value": v[k], "points": m["points"][k], "how": how[k]}
                      for k, w in WEIGHTS.items()]}


def month_ends(today: str, n: int = 6) -> list[tuple[str, str]]:
    """[(month, last day to count)] for the last `n` months, oldest first. The current month ends today."""
    out, d = [], date.fromisoformat(today)
    for _ in range(n):
        out.append((d.isoformat()[:7], d.isoformat()))
        d = d.replace(day=1) - timedelta(days=1)
    return out[::-1]


def trend(goals: list[Goal], checks: list[Check], today: str, rules: dict) -> list[dict]:
    return [{"month": month, "score": measure(goals, checks, end, rules)["score"]} for month, end in month_ends(today)]


# ================================================================== promotion, team view
def promotion_rules(m: dict, months: int, rules: dict) -> list[dict]:
    p = rules["promotion"]
    rows = (("score", "Score", p["min_score"], m["score"]),
            ("accuracy", "Accuracy of checked work (%)", p["min_accuracy"], m["values"]["accuracy"]),
            ("months", "Months in this grade", p["min_months"], months))
    return [{"key": k, "label": label, "need": need, "have": have, "ok": have is not None and have >= need}
            for k, label, need, have in rows]


def attention(overdue: int, blocked: str | None, quiet: bool, unthanked: bool, ready_unasked: bool) -> list[str]:
    """Why HR should talk to this person now. Reasons to help, not marks against them."""
    out = []
    if overdue:
        out.append(f"{_n(overdue, 'goal')} past the due date")
    if blocked:
        out.append("Blocked in the latest check-in")
    if quiet:
        out.append(f"No check-in for {CHECKIN_DAYS} days")
    if unthanked:
        out.append(f"No thanks or message from HR for {RECOGNITION_DAYS} days")
    if ready_unasked:
        out.append("Meets the promotion rules, no request open")
    return out


def teams(people: list[dict]) -> list[dict]:
    groups: dict[str, list] = {}
    for p in people:
        groups.setdefault(p["team"], []).append(p["score"])
    out = []
    for team, scores in sorted(groups.items()):
        scored = [x for x in scores if x is not None]
        out.append({"team": team, "people": len(scores), "scored": len(scored),
                    "average": whole(sum(scored) / len(scored)) if scored else None})
    return out


def fairness(rows: list[dict]) -> dict:
    able = [t for t in rows if t["scored"] >= TEAM_MIN]
    if len(able) < 2:
        return {"enough": False, "text": f"Not enough scores to compare teams yet. It needs two teams with {TEAM_MIN} "
                                         "or more scored people each."}
    top, bottom = max(able, key=lambda t: t["average"]), min(able, key=lambda t: t["average"])
    gap = top["average"] - bottom["average"]
    if gap >= TEAM_GAP:
        return {"enough": True, "text": f"{top['team']} averages {top['average']} and {bottom['team']} averages "
                f"{bottom['average']}, a gap of {_n(gap, 'point')}. Please look at how goals are set in both teams. "
                "This is a reason to look, not a finding of bias."}
    return {"enough": True, "text": f"Team averages are within {_n(gap, 'point')} of each other. Nothing stands out."}


def answer_times(hours: list[float], waiting_since: list[datetime], now: datetime) -> dict:
    """How quickly HR answers one kind of request, for the team as a whole."""
    return {"answered": len(hours), "median_hours": round(median(hours), 1) if len(hours) >= 3 else None,
            "within_2_days": whole(sum(h <= 48 for h in hours) / len(hours) * 100) if hours else None,
            "waiting": len(waiting_since),
            "oldest_waiting_days": max(0, (now - min(waiting_since)).days) if waiting_since else None}
