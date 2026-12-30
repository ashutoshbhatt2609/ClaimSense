"""Performance and promotion: agreed goals, checked work, check-ins, thanks, and the next grade.

An employee reaches only their own page: goals, work updates, thanks, messages and the promotion request, and which HR
people opened it. The score, its parts and the checked work are for HR (and, in a project, its leader). HR
agrees goals, records checks and decides promotions, but never about themselves. The arithmetic is in performance.py.
Text people type is masked like community messages: numbers and IDs go, colleagues' names stay, because a thank-you
without the name of the person would make no sense.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit, holidays
from .. import performance as perf
from ..db import utcnow
from ..models import ExpenseBill, LeaveRequest, PerfCheck, PerfGoal, PerfNote, Promotion, User
from ..pii import redact
from .community import _clean_text, _throttle
from .deps import client_ip, current_user, get_db, require_admin, services

router = APIRouter(prefix="/api/performance", tags=["performance"])
RULES_KEY = "performance_rules"
DESK_DAYS = 90


# ================================================================== what the browser sends
class GoalIn(BaseModel):
    title: str = Field(min_length=3, max_length=160)
    detail: str = Field("", max_length=1000)
    target: float = Field(gt=0, le=1e9, allow_inf_nan=False)
    unit: str = Field("", max_length=40)
    due_on: date
    weight: int = Field(ge=1, le=5)
    confidence: int | None = Field(None, ge=0, le=100)
    user_id: int | None = None


class ProgressIn(BaseModel):
    actual: float = Field(ge=0, le=1e9, allow_inf_nan=False)
    confidence: int | None = Field(None, ge=0, le=100)


class GoalDecision(BaseModel):
    action: Literal["agree", "decline", "confirm", "return", "drop"]
    actual: float | None = Field(None, ge=0, le=1e9, allow_inf_nan=False)
    note: str = Field("", max_length=500)


class CheckIn(BaseModel):
    user_id: int
    goal_id: int | None = None
    what: str = Field(min_length=3, max_length=160)
    items: int = Field(ge=1, le=100000)
    errors: int = Field(ge=0)
    checked_on: date | None = None
    note: str = Field("", max_length=500)


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


class AnswerIn(TextIn):
    void: bool = False


class CheckinIn(BaseModel):
    working_on: str = Field(min_length=1, max_length=500)
    blocked: str | None = Field(None, max_length=500)


class ThanksIn(TextIn):
    user_id: int


class MessageIn(TextIn):
    user_id: int | None = None


class PromotionIn(BaseModel):
    note: str = Field(min_length=3, max_length=1000)
    user_id: int | None = None
    to_grade: str | None = Field(None, max_length=16)


class PromotionDecision(BaseModel):
    status: Literal["approved", "rejected"]
    note: str = Field(min_length=3, max_length=500)


class PromotionRules(BaseModel):
    min_score: int = Field(ge=0, le=100)
    min_accuracy: int = Field(ge=0, le=100)
    min_months: int = Field(ge=0, le=60)


class RulesIn(BaseModel):
    window_days: int = Field(ge=30, le=365)
    min_goals: int = Field(ge=1, le=20)
    min_items: int = Field(ge=1, le=1000)
    promotion: PromotionRules


# ================================================================== helpers
def _iso(t: datetime | None) -> str | None:
    return t.isoformat() + "Z" if t else None


def _today() -> str:
    return holidays.today_in_india().isoformat()


def _clean(text: str | None, limit: int | None = None) -> str:
    """Tidy and mask. A mask can be longer than what it hides, so columns with a length get a limit."""
    out = redact(_clean_text(text or ""))[0]
    return out[:limit] if limit else out


def _written(text: str) -> str:
    out = _clean(text)
    if not out:
        raise HTTPException(422, "Please write something first")
    return out


def _rules(request: Request, s: Session) -> dict:
    saved = services(request).kb.get_config(s, RULES_KEY)
    return {**perf.DEFAULT_RULES, **saved, "promotion": {**perf.DEFAULT_RULES["promotion"], **saved.get("promotion", {})}}


def _next_grade(grades: list[str], grade: str | None) -> str | None:
    i = grades.index(grade) if grade in grades else -1
    return grades[i + 1] if 0 <= i < len(grades) - 1 else None


def _colleague(s: Session, user_id: int) -> User:
    u = s.get(User, user_id)
    if u is None or not u.is_active:
        raise HTTPException(404, "Person not found")
    return u


def _not_self(user_id: int, admin: User) -> None:
    if user_id == admin.id:
        raise HTTPException(409, "Another person in HR has to do this for you")


def _away(s: Session, user_id: int | None = None) -> dict[int, list[tuple[str, str]]]:
    q = select(LeaveRequest.user_id, LeaveRequest.start_on, LeaveRequest.end_on).where(LeaveRequest.status == "approved")
    out: dict[int, list] = {}
    for uid, start, end in s.execute(q if user_id is None else q.where(LeaveRequest.user_id == user_id)):
        out.setdefault(uid, []).append((start, end))
    return out


def _due(g, away: list | None) -> str:
    return perf.move_due(perf.india_day(g.created_at), g.due_on, away) if away else g.due_on


def _facts(g, due: str) -> perf.Goal:
    return perf.Goal(g.status, perf.progress(g.actual, g.target), g.weight, due, g.sent_on, g.confidence)


def _paused(c) -> bool:
    return c.question is not None and c.answer is None and not c.void


def _done(s: Session, request: Request, user: User, action: str, target: str, detail: dict) -> None:
    audit.record(s, f"performance.{action}", user, target, detail, client_ip(request))
    s.commit()


def _waiting(s: Session, admin: User) -> dict:
    """What HR still has to answer. This admin's own items are for another person in HR, so they are left out."""
    def n(model, *where):
        return s.scalar(select(func.count(model.id)).join(User, User.id == model.user_id)
                        .where(User.is_active.is_(True), model.user_id != admin.id, *where)) or 0
    return {"goals": n(PerfGoal, PerfGoal.status.in_(("proposed", "sent"))),
            "questions": n(PerfCheck, PerfCheck.question.is_not(None), PerfCheck.answer.is_(None)),
            "promotions": n(Promotion, Promotion.status == "open")}


# ================================================================== one person's page
def _page(request: Request, s: Session, person: User, viewer: User) -> dict:
    own, hr, today = person.id == viewer.id, viewer.role == "admin", _today()
    decides, rules = hr and not own, _rules(request, s)
    goals = s.scalars(select(PerfGoal).where(PerfGoal.user_id == person.id).order_by(PerfGoal.id.desc())).all()
    checks = s.scalars(select(PerfCheck).where(PerfCheck.user_id == person.id)
                       .order_by(PerfCheck.checked_on.desc(), PerfCheck.id.desc())).all()
    away = _away(s, person.id).get(person.id)
    dues = {g.id: _due(g, away) for g in goals}
    facts = [_facts(g, dues[g.id]) for g in goals]
    counted = [perf.Check(c.checked_on, c.items, c.errors) for c in checks if not c.void and not _paused(c)]
    now = perf.measure(facts, counted, today, rules)
    start = (date.fromisoformat(today) - timedelta(days=rules["window_days"] - 1)).isoformat()

    def notes(kind: str, limit: int):
        return s.execute(select(PerfNote, User.name, User.email)
                         .outerjoin(User, User.id == PerfNote.author_id)
                         .where(PerfNote.user_id == person.id, PerfNote.kind == kind)
                         .order_by(PerfNote.id.desc()).limit(limit)).all()

    def goal(g: PerfGoal) -> dict:
        due = dues[g.id]
        return {"id": g.id, "title": g.title, "detail": g.detail, "unit": g.unit, "target": g.target, "actual": g.actual,
                "progress": perf.whole(perf.progress(g.actual, g.target)), "weight": g.weight, "due_on": g.due_on,
                "due_moved_to": due if due != g.due_on else None, "status": g.status,
                "late": g.status in ("open", "sent", "done") and (g.sent_on or today) > due,
                "confidence": g.confidence, "note": g.note, "created_at": _iso(g.created_at), "sent_on": g.sent_on,
                "decided_by": g.decided_by,
                "can": {"edit": own and g.status in ("proposed", "open"), "send": own and g.status == "open",
                        "decide": decides and g.status in ("proposed", "sent"),
                        "drop": decides and g.status in ("proposed", "open", "sent")}}

    def check(c: PerfCheck) -> dict:
        return {"id": c.id, "goal_id": c.goal_id, "what": c.what, "items": c.items, "errors": c.errors,
                "accuracy": perf.whole((c.items - c.errors) / c.items * 100), "checked_by": c.checked_by,
                "checked_on": c.checked_on, "note": c.note, "question": c.question, "answer": c.answer, "void": c.void,
                "paused": _paused(c), "can": {"question": own and c.question is None and not c.void,
                                              "answer": decides and _paused(c)}}

    checkins = [{"working_on": n.text, "blocked": n.blocked, "at": _iso(n.created_at)} for n, _, _ in notes("checkin", 8)]
    asked = s.scalars(select(Promotion).where(Promotion.user_id == person.id).order_by(Promotion.id.desc())).all()
    waiting = next((p for p in asked if p.status == "open"), None)
    since = max((p.decided_at for p in asked if p.status == "approved"), default=person.created_at)
    nxt = _next_grade(services(request).kb.current().params.grades, person.grade)
    checklist = perf.promotion_rules(now, perf.months_between(perf.india_day(since), today), rules)
    private = own and not hr                     # the score, its parts and the checks are for HR and the project leader
    page = {
        "person": {"id": person.id, "name": person.name, "email": person.email, "team": person.department or "Unassigned",
                   "grade": person.grade, "city": person.city, "joined": perf.india_day(person.created_at)},
        "own": own, "hr": hr, "today": today, "window_days": rules["window_days"],
        "score": perf.explain(now, rules, sum(_paused(c) and start <= c.checked_on <= today for c in checks)),
        "trend": perf.trend(facts, counted, today, rules),
        "goals": [goal(g) for g in goals], "checks": [check(c) for c in checks],
        "now": checkins[0] if checkins else None, "checkins": checkins,
        "thanks": [{"from": name or "Former employee", "text": n.text, "at": _iso(n.created_at)}
                   for n, name, _ in notes("thanks", 20)],
        "messages": [{"id": n.id, "from": name or "Former employee", "hr": n.author_id != person.id,
                      "mine": n.author_id == viewer.id, "text": n.text, "at": _iso(n.created_at)}
                     for n, name, _ in reversed(notes("message", 100))],
        "promotion": {"grade": person.grade, "next_grade": nxt, "ready": bool(nxt) and all(r["ok"] for r in checklist),
                      "rules": checklist,
                      "open": {"id": waiting.id, "to_grade": waiting.to_grade, "note": waiting.note,
                               "at": _iso(waiting.created_at), "by_employee": waiting.by_employee,
                               "can_decide": decides} if waiting else None,
                      "history": [{"from_grade": p.from_grade, "to_grade": p.to_grade, "status": p.status,
                                   "note": p.decision_note, "by": p.decided_by, "at": _iso(p.decided_at)}
                                  for p in asked if p.status != "open"]},
        "viewed": [{"by": name or email or "Former employee", "at": _iso(n.created_at)} for n, name, email in notes("view", 10)],
        "not_measured": perf.NOT_MEASURED}
    if private:
        page.update(score=None, trend=[], checks=[])
        page["promotion"].update(ready=None, rules=[])
    return page


@router.get("/me")
def my_page(request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    return _page(request, s, user, user)


@router.get("/people/{user_id}")
def person_page(user_id: int, request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    """The same page, for HR. The person can see that it was opened; one line a day for each HR person."""
    person = s.get(User, user_id)
    if person is None:
        raise HTTPException(404, "Person not found")
    if user_id != admin.id:
        seen = {"user_id": user_id, "author_id": admin.id, "day": _today()}
        if not s.scalar(select(PerfNote.id).filter_by(**seen)):
            try:
                s.add(PerfNote(kind="view", **seen))
                s.flush()
                _done(s, request, admin, "viewed", f"user:{user_id}", {"employee": person.email})
            except IntegrityError:                   # the same person opened it in two tabs at once
                s.rollback()
                person = s.get(User, user_id)
    return _page(request, s, person, admin)


@router.get("/people-list")
def people_list(user: User = Depends(current_user), s: Session = Depends(get_db)):
    rows = s.execute(select(User.id, User.name, User.department).where(User.is_active.is_(True), User.id != user.id)
                     .order_by(User.name, User.id))
    return [{"id": i, "name": name, "team": team or "Unassigned"} for i, name, team in rows]


# ================================================================== goals
def _own_goal(s: Session, goal_id: int, user: User) -> PerfGoal:
    g = s.get(PerfGoal, goal_id)
    if g is None or g.user_id != user.id:
        raise HTTPException(404, "Goal not found")
    return g


@router.post("/goals")
def add_goal(body: GoalIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    """An employee proposes a goal for themselves. A goal HR writes for someone is agreed from the start."""
    by_hr = user.role == "admin" and body.user_id is not None
    if by_hr:
        _not_self(body.user_id, user)
        _colleague(s, body.user_id)
    elif body.user_id not in (None, user.id):
        raise HTTPException(404, "Person not found")
    today = holidays.today_in_india()
    if not today <= body.due_on <= today + timedelta(days=366):
        raise HTTPException(422, "The due date must be from today up to one year ahead")
    g = PerfGoal(user_id=body.user_id if by_hr else user.id, title=_written(body.title)[:200], detail=_clean(body.detail),
                 unit=_clean(body.unit, 40), target=body.target, due_on=body.due_on.isoformat(), weight=body.weight,
                 confidence=body.confidence, status="open" if by_hr else "proposed", decided_by=user.email if by_hr else None)
    s.add(g)
    s.flush()
    _done(s, request, user, "goal_added", f"goal:{g.id}",
          {"user_id": g.user_id, "title": g.title, "target": g.target, "unit": g.unit, "due_on": g.due_on,
           "weight": g.weight, "status": g.status})
    return {"id": g.id, "status": g.status}


@router.post("/goals/{goal_id}/progress")
def goal_progress(goal_id: int, body: ProgressIn, request: Request, user: User = Depends(current_user),
                  s: Session = Depends(get_db)):
    g = _own_goal(s, goal_id, user)
    values: dict = {"actual": body.actual}
    if body.confidence is not None and body.confidence != g.confidence:
        if _today() > _due(g, _away(s, user.id).get(user.id)):
            raise HTTPException(409, "The chance of finishing on time can only be changed until the due date")
        values["confidence"] = body.confidence
    done = s.execute(update(PerfGoal).where(PerfGoal.id == goal_id, PerfGoal.status.in_(("proposed", "open"))).values(**values))
    if done.rowcount != 1:
        s.rollback()
        raise HTTPException(409, "This goal can no longer be changed")
    status = g.status
    _done(s, request, user, "goal_progress", f"goal:{goal_id}", values)
    return {"id": goal_id, "status": status}


@router.post("/goals/{goal_id}/send")
def send_goal(goal_id: int, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    _own_goal(s, goal_id, user)
    today = _today()
    done = s.execute(update(PerfGoal).where(PerfGoal.id == goal_id, PerfGoal.status == "open")
                     .values(status="sent", sent_on=today, sent_at=utcnow()))
    if done.rowcount != 1:
        s.rollback()
        raise HTTPException(409, "Only an agreed goal that is still open can be sent")
    _done(s, request, user, "goal_sent", f"goal:{goal_id}", {"sent_on": today})
    return {"id": goal_id, "status": "sent"}


# action -> (the statuses it works on, the status it leads to)
STEPS = {"agree": (("proposed",), "open"), "decline": (("proposed",), "declined"), "confirm": (("sent",), "done"),
         "return": (("sent",), "open"), "drop": (("proposed", "open", "sent"), "dropped")}


@router.post("/goals/{goal_id}/decision")
def decide_goal(goal_id: int, body: GoalDecision, request: Request, admin: User = Depends(require_admin),
                s: Session = Depends(get_db)):
    g = s.get(PerfGoal, goal_id)
    if g is None:
        raise HTTPException(404, "Goal not found")
    _not_self(g.user_id, admin)
    note = _clean(body.note)
    if not note and body.action in ("decline", "return", "drop"):
        raise HTTPException(422, "Please add a note. The employee will read it.")
    before, after = STEPS[body.action]
    if body.action == "agree" and g.status == "proposed" and _due(g, _away(s, g.user_id).get(g.user_id)) < _today():
        raise HTTPException(409, "The due date has already passed. Decline this goal and agree a new date.")
    values: dict = {"status": after, "note": note or None, "decided_by": admin.email}
    if body.action == "confirm" and body.actual is not None:
        values["actual"] = body.actual
    if body.action in ("confirm", "return"):
        at = utcnow()
        values["reviewed_at"] = at
        if g.sent_at:
            values["reviews"] = [*(g.reviews or []), [at.isoformat(), round((at - g.sent_at).total_seconds() / 3600, 2)]]
    if body.action == "return":
        values |= {"sent_on": None, "sent_at": None}
    if s.execute(update(PerfGoal).where(PerfGoal.id == goal_id, PerfGoal.status.in_(before),
                                        PerfGoal.user_id != admin.id).values(**values)).rowcount != 1:
        s.rollback()
        raise HTTPException(409, "This goal is no longer waiting for that decision")
    _done(s, request, admin, f"goal_{body.action}", f"goal:{goal_id}",
          {"user_id": g.user_id, "actual": values.get("actual"), "note": note or None})
    return {"id": goal_id, "status": after}


# ================================================================== checked work
@router.post("/checks")
def add_check(body: CheckIn, request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    _not_self(body.user_id, admin)
    _colleague(s, body.user_id)
    if body.errors > body.items:
        raise HTTPException(422, "There cannot be more errors than checked items")
    today = holidays.today_in_india()
    on = body.checked_on or today
    if not today - timedelta(days=366) <= on <= today:
        raise HTTPException(422, "The check date must be in the last year and not in the future")
    if body.goal_id is not None:
        g = s.get(PerfGoal, body.goal_id)
        if g is None or g.user_id != body.user_id:
            raise HTTPException(404, "Goal not found")
    c = PerfCheck(user_id=body.user_id, goal_id=body.goal_id, what=_written(body.what)[:200], items=body.items,
                  errors=body.errors, checked_by=admin.email, checked_on=on.isoformat(), note=_clean(body.note) or None)
    s.add(c)
    s.flush()
    _done(s, request, admin, "check_added", f"check:{c.id}",
          {"user_id": c.user_id, "what": c.what, "items": c.items, "errors": c.errors, "checked_on": c.checked_on})
    return {"id": c.id}


@router.post("/checks/{check_id}/question")
def question_check(check_id: int, body: TextIn, request: Request, user: User = Depends(current_user),
                   s: Session = Depends(get_db)):
    """The employee disagrees, once for each check. The check is not counted until HR answers."""
    c = s.get(PerfCheck, check_id)
    if c is None or c.user_id != user.id:
        raise HTTPException(404, "Check not found")
    if s.execute(update(PerfCheck).where(PerfCheck.id == check_id, PerfCheck.question.is_(None), PerfCheck.void.is_(False))
                 .values(question=_written(body.text), questioned_at=utcnow())).rowcount != 1:
        s.rollback()
        raise HTTPException(409, "You have already questioned this check")
    _done(s, request, user, "check_questioned", f"check:{check_id}", {})
    return {"id": check_id}


@router.post("/checks/{check_id}/answer")
def answer_check(check_id: int, body: AnswerIn, request: Request, admin: User = Depends(require_admin),
                 s: Session = Depends(get_db)):
    c = s.get(PerfCheck, check_id)
    if c is None:
        raise HTTPException(404, "Check not found")
    _not_self(c.user_id, admin)
    text = _written(body.text)
    if s.execute(update(PerfCheck).where(PerfCheck.id == check_id, PerfCheck.question.is_not(None), PerfCheck.answer.is_(None))
                 .values(answer=text, void=body.void, answered_by=admin.email, answered_at=utcnow())).rowcount != 1:
        s.rollback()
        raise HTTPException(409, "There is no open question on this check")
    _done(s, request, admin, "check_answered", f"check:{check_id}", {"user_id": c.user_id, "void": body.void, "answer": text})
    return {"id": check_id, "void": body.void}


# ================================================================== check-ins, thanks, messages
def _add_note(s: Session, request: Request, user: User, action: str, **values) -> dict:
    n = PerfNote(author_id=user.id, **values)
    s.add(n)
    s.flush()
    _done(s, request, user, action, f"note:{n.id}", {"user_id": n.user_id})
    return {"id": n.id}


@router.post("/checkins")
def check_in(body: CheckinIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    _throttle(request, user)
    return _add_note(s, request, user, "checkin", user_id=user.id, kind="checkin", text=_written(body.working_on),
                     blocked=_clean(body.blocked) or None)


@router.post("/thanks")
def thank(body: ThanksIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    _throttle(request, user)
    if body.user_id == user.id:
        raise HTTPException(409, "You cannot thank yourself")
    _colleague(s, body.user_id)
    return _add_note(s, request, user, "thanks", user_id=body.user_id, kind="thanks", text=_written(body.text))


@router.post("/messages")
def message(body: MessageIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    """The private thread between one employee and HR about their work."""
    _throttle(request, user)
    owner = body.user_id or user.id
    if owner != user.id:
        if user.role != "admin":
            raise HTTPException(404, "Person not found")
        _colleague(s, owner)
    return _add_note(s, request, user, "message", user_id=owner, kind="message", text=_written(body.text))


# ================================================================== promotion
@router.post("/promotion")
def ask_promotion(body: PromotionIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    by_hr = user.role == "admin" and body.user_id is not None
    if by_hr:
        _not_self(body.user_id, user)
    elif body.user_id not in (None, user.id):
        raise HTTPException(404, "Person not found")
    person = _colleague(s, body.user_id) if by_hr else user
    grades = services(request).kb.current().params.grades
    nxt = _next_grade(grades, person.grade)
    to = body.to_grade or nxt
    if to is None:
        raise HTTPException(409, "There is no higher grade in the published policy" if person.grade in grades else
                            "HR has to set a grade on the account first")
    if to not in grades or (person.grade in grades and grades.index(to) <= grades.index(person.grade)) \
            or (not by_hr and to != nxt):
        raise HTTPException(422, f"Choose a grade above {person.grade or 'the current one'}" if by_hr else
                            "You can ask for your next grade only")
    p = Promotion(user_id=person.id, from_grade=person.grade, to_grade=to, note=_written(body.note),
                  requested_by=user.email, by_employee=not by_hr)
    email = person.email
    try:
        s.add(p)
        s.flush()
    except IntegrityError:                           # the database allows one open request for each person
        s.rollback()
        raise HTTPException(409, "There is already an open promotion request") from None
    _done(s, request, user, "promotion_asked", f"promotion:{p.id}", {"employee": email, "from": p.from_grade, "to": to})
    return {"id": p.id, "to_grade": to}


@router.post("/promotion/{promotion_id}/decision")
def decide_promotion(promotion_id: int, body: PromotionDecision, request: Request, admin: User = Depends(require_admin),
                     s: Session = Depends(get_db)):
    """The only place a promotion is approved. Two people pressing at once: the first one counts, the second gets 409."""
    p = s.get(Promotion, promotion_id)
    if p is None:
        raise HTTPException(404, "Request not found")
    _not_self(p.user_id, admin)
    note = _written(body.note)
    if s.execute(update(Promotion).where(Promotion.id == promotion_id, Promotion.status == "open", Promotion.user_id != admin.id)
                 .values(status=body.status, decided_by=admin.email, decided_at=utcnow(), decision_note=note)).rowcount != 1:
        s.rollback()
        raise HTTPException(409, "This request has already been decided")
    if body.status == "approved":
        # Only from the grade the request was written for, so a grade HR changed meanwhile is never overwritten.
        known = p.to_grade in services(request).kb.current().params.grades
        if not known or s.execute(update(User).where(User.id == p.user_id, User.grade.is_not_distinct_from(p.from_grade))
                                  .values(grade=p.to_grade)).rowcount != 1:
            s.rollback()
            raise HTTPException(409, "The employee's grade or the grade list has changed since this request. "
                                     "Reject it and start a new one.")
    _done(s, request, admin, f"promotion_{body.status}", f"promotion:{promotion_id}",
          {"user_id": p.user_id, "from": p.from_grade, "to": p.to_grade, "note": note})
    return {"id": promotion_id, "status": body.status}


# ================================================================== rules and the team view
@router.get("/rules")
def get_rules(request: Request, _: User = Depends(current_user), s: Session = Depends(get_db)):
    """Open to everyone: people should know the rules they are measured by."""
    return _rules(request, s)


@router.put("/rules")
def put_rules(body: RulesIn, request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    before, after = _rules(request, s), body.model_dump()
    services(request).kb.set_config(s, RULES_KEY, after, admin)
    _done(s, request, admin, "rules_changed", "config:" + RULES_KEY, {"before": before, "after": after})
    return after


@router.get("/count")
def waiting_count(admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    return {"waiting": sum(_waiting(s, admin).values())}


@router.get("/team")
def team(request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    """Every employee in one table, from a fixed number of queries. HR people appear once they have goals or checks."""
    today, rules, clock = _today(), _rules(request, s), utcnow()
    start = (date.fromisoformat(today) - timedelta(days=rules["window_days"] - 1)).isoformat()
    grades = services(request).kb.current().params.grades
    away = _away(s)
    G, C, N, P = PerfGoal, PerfCheck, PerfNote, Promotion
    goals: dict[int, list] = {}
    for g in s.execute(select(G.user_id, G.status, G.actual, G.target, G.weight, G.due_on, G.sent_on, G.confidence, G.created_at)
                       .where(or_(G.status.in_(("open", "sent")), (G.status == "done") & (G.sent_on >= start)))):
        goals.setdefault(g.user_id, []).append(_facts(g, _due(g, away.get(g.user_id))))
    checks: dict[int, list] = {}
    for uid, *c in s.execute(select(C.user_id, C.checked_on, C.items, C.errors).where(
            C.checked_on >= start, C.void.is_(False), or_(C.question.is_(None), C.answer.is_not(None)))):
        checks.setdefault(uid, []).append(perf.Check(*c))
    last = select(func.max(N.id)).where(N.kind == "checkin").group_by(N.user_id)
    checkin = {uid: (text, blocked, at) for uid, text, blocked, at in
               s.execute(select(N.user_id, N.text, N.blocked, N.created_at).where(N.id.in_(last)))}
    kind_words = dict(s.execute(select(N.user_id, func.max(N.created_at)).where(
        or_(N.kind == "thanks", (N.kind == "message") & (N.author_id.is_distinct_from(N.user_id)))).group_by(N.user_id)).all())
    promoted = dict(s.execute(select(P.user_id, func.max(P.decided_at)).where(P.status == "approved").group_by(P.user_id)).all())
    asked = set(s.scalars(select(P.user_id).where(P.status == "open")))
    quiet_before, thanks_before = clock - timedelta(days=perf.CHECKIN_DAYS), clock - timedelta(days=perf.RECOGNITION_DAYS)
    months: dict[str, int] = {}
    people = []
    for uid, name, dept, grade, role, joined in s.execute(
            select(User.id, User.name, User.department, User.grade, User.role, User.created_at)
            .where(User.is_active.is_(True)).order_by(User.name, User.id)):
        if role == "admin" and uid not in goals and uid not in checks:
            continue
        mine = goals.get(uid, [])
        m = perf.measure(mine, checks.get(uid, []), today, rules)
        since = perf.india_day(promoted.get(uid) or joined)
        if since not in months:
            months[since] = perf.months_between(since, today)
        ready = _next_grade(grades, grade) is not None and all(
            r["ok"] for r in perf.promotion_rules(m, months[since], rules))
        overdue = sum(g.status == "open" and g.due < today for g in mine)
        text, blocked, at = checkin.get(uid, (None, None, None))
        people.append({"id": uid, "name": name, "team": dept or "Unassigned", "grade": grade, "score": m["score"],
                       "low": m["low"], "high": m["high"], "ready": m["ready"], "accuracy": m["values"]["accuracy"],
                       "goals_done": m["done"], "overdue": overdue,
                       "now": {"working_on": text, "blocked": blocked, "at": _iso(at)} if at else None,
                       "promotion_ready": ready, "promotion_open": uid in asked,
                       "attention": perf.attention(overdue, blocked, (at or joined) < quiet_before,
                                                   (kind_words.get(uid) or joined) < thanks_before,
                                                   ready and uid not in asked)})
    groups = perf.teams(people)
    return {"today": today, "people": people, "teams": groups, "fairness": perf.fairness(groups), "waiting": _waiting(s, admin)}


@router.get("/hr-desk")
def hr_desk(_: User = Depends(require_admin), s: Session = Depends(get_db)):
    """How quickly HR answers, for the HR team as a whole. No HR person is named or counted on their own."""
    now = utcnow()
    since = now - timedelta(days=DESK_DAYS)

    def row(key: str, label: str, answered: list[tuple], waiting) -> dict:
        hours = [(done - asked).total_seconds() / 3600 for asked, done in answered]
        return {"key": key, "label": label, **perf.answer_times(hours, list(waiting), now)}

    def decided(model, asked):
        return (s.execute(select(asked, model.decided_at).where(model.status.in_(("approved", "rejected")),
                                                                 model.decided_at >= since, asked.is_not(None))).all(),
                s.scalars(select(asked).where(model.status == "pending", asked.is_not(None))))

    since_text = since.isoformat()
    hours = [h for reviews in s.scalars(select(PerfGoal.reviews).where(PerfGoal.reviewed_at >= since))
             for at, h in reviews or [] if at >= since_text]
    sent = s.scalars(select(PerfGoal.sent_at).where(PerfGoal.status == "sent", PerfGoal.sent_at.is_not(None)))
    questions = s.execute(select(PerfCheck.questioned_at, PerfCheck.answered_at).where(PerfCheck.answered_at >= since)).all()
    asked = s.scalars(select(PerfCheck.questioned_at).where(PerfCheck.question.is_not(None), PerfCheck.answer.is_(None)))
    return {"days": DESK_DAYS, "rows": [
        row("leave", "Leave requests", *decided(LeaveRequest, LeaveRequest.requested_at)),
        row("claims", "Expense claims", *decided(ExpenseBill, ExpenseBill.submitted_at)),
        {"key": "goals", "label": "Finished goals", **perf.answer_times(hours, list(sent), now)},
        row("questions", "Questions about checks", questions, asked)]}
