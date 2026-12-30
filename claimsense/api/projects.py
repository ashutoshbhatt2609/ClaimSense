"""Projects and tasks: who works on what, what is due today, and how each task went.

Only HR creates a project and names its leader. The leader (or HR) gives tasks to members and reviews finished ones on
three fixed points, with a few words. Nobody reviews their own task: a leader's own tasks go to HR. A member sees the
project, their own tasks and the reviewer's words. The marks, the task report and the performance score are for the
leader and HR only. No model is involved anywhere here; the counting is in tasks.py.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from .. import audit
from .. import performance as perf
from .. import tasks as tk
from ..db import utcnow
from ..models import PerfCheck, PerfGoal, Project, ProjectMember, ProjectTask, User
from .deps import client_ip, current_user, get_db, require_admin
from .performance import _away, _clean, _due, _facts, _iso, _rules, _today, _written

router = APIRouter(prefix="/api/projects", tags=["projects"])
Mark = Literal["strong", "fine", "weak"]
DAY = r"^\d{4}-\d{2}-\d{2}$"


class ProjectIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    detail: str = Field("", max_length=2000)
    due_on: str | None = Field(None, pattern=DAY)
    leader_id: int
    member_ids: list[int] = Field(..., min_length=1, max_length=200)
    target_title: str | None = Field(None, max_length=200)
    target: float | None = Field(None, gt=0, le=1e9)
    target_unit: str | None = Field(None, max_length=40)
    reached: float | None = Field(None, ge=0, le=1e9)


class ProjectPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    detail: str | None = Field(None, max_length=2000)
    due_on: str | None = Field(None, pattern=DAY)
    leader_id: int | None = None
    member_ids: list[int] | None = Field(None, min_length=1, max_length=200)
    status: Literal["active", "closed"] | None = None
    target_title: str | None = Field(None, max_length=200)
    target: float | None = Field(None, gt=0, le=1e9)
    target_unit: str | None = Field(None, max_length=40)
    reached: float | None = Field(None, ge=0, le=1e9)


class ProgressIn(BaseModel):
    reached: float = Field(..., ge=0, le=1e9)


class TaskIn(BaseModel):
    user_id: int
    title: str = Field(..., min_length=1, max_length=200)
    detail: str = Field("", max_length=2000)
    due_on: str = Field(..., pattern=DAY)
    due_time: str = Field("18:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class DoneIn(BaseModel):
    note: str = Field("", max_length=1000)


class ReviewIn(BaseModel):
    """`back` returns the task to the person to finish properly: then only the words are needed."""
    back: bool = False
    quality: Mark | None = None
    complete: Mark | None = None
    teamwork: Mark | None = None
    note: str = Field(..., min_length=1, max_length=1000)


# ================================================================== helpers
def _log(s: Session, request: Request, user: User, action: str, target: str, detail: dict) -> None:
    audit.record(s, f"projects.{action}", user, target, detail, client_ip(request))
    s.commit()


def _people(s: Session, ids: set[int]) -> dict[int, User]:
    return {u.id: u for u in s.scalars(select(User).where(User.id.in_(ids)))} if ids else {}


def _active(s: Session, ids: list[int]) -> list[int]:
    found = _people(s, set(ids))
    for i in ids:
        if i not in found or not found[i].is_active:
            raise HTTPException(404, "One of these people was not found")
    return list(dict.fromkeys(ids))


def _project(s: Session, project_id: int) -> Project:
    p = s.get(Project, project_id)
    if p is None:
        raise HTTPException(404, "Project not found")
    return p


def _members(s: Session, project_ids: list[int]) -> dict[int, list[int]]:
    out: dict[int, list[int]] = {i: [] for i in project_ids}
    if project_ids:
        for pid, uid in s.execute(select(ProjectMember.project_id, ProjectMember.user_id)
                                  .where(ProjectMember.project_id.in_(project_ids))):
            out[pid].append(uid)
    return out


def _runs(p: Project, user: User) -> bool:
    """May this person give and review tasks in the project?"""
    return user.role == "admin" or p.leader_id == user.id


def _scores(request: Request, s: Session, ids: set[int]) -> dict[int, int | None]:
    """The performance score of each person, as HR's Performance page works it out. None until there is enough work."""
    if not ids:
        return {}
    today, rules, away = _today(), _rules(request, s), _away(s)
    start = (date.fromisoformat(today) - timedelta(days=rules["window_days"] - 1)).isoformat()
    G, C = PerfGoal, PerfCheck
    goals: dict[int, list] = {}
    for g in s.execute(select(G.user_id, G.status, G.actual, G.target, G.weight, G.due_on, G.sent_on, G.confidence, G.created_at)
                       .where(G.user_id.in_(ids), or_(G.status.in_(("open", "sent")), (G.status == "done") & (G.sent_on >= start)))):
        goals.setdefault(g.user_id, []).append(_facts(g, _due(g, away.get(g.user_id))))
    checks: dict[int, list] = {}
    for uid, *c in s.execute(select(C.user_id, C.checked_on, C.items, C.errors).where(
            C.user_id.in_(ids), C.checked_on >= start, C.void.is_(False), or_(C.question.is_(None), C.answer.is_not(None)))):
        checks.setdefault(uid, []).append(perf.Check(*c))
    return {i: perf.measure(goals.get(i, []), checks.get(i, []), today, rules)["score"] for i in ids}


def _fact(t: ProjectTask) -> tk.Task:
    return tk.Task(t.status, t.created_at, t.due_at, t.done_at, t.marks)


def _task(t: ProjectTask, names: dict[int, User], project: Project, viewer: User, now: datetime) -> dict:
    runs, own = _runs(project, viewer), t.user_id == viewer.id
    person = names.get(t.user_id)
    return {"id": t.id, "project_id": t.project_id, "project": project.name, "user_id": t.user_id,
            "person": person.name if person else "Former employee", "title": t.title, "detail": t.detail,
            "due_on": t.due_on, "due_time": t.due_time, "due_at": _iso(t.due_at), "status": t.status,
            "late": t.status != "cancelled" and (t.done_at or now) > t.due_at,
            "created_at": _iso(t.created_at), "started_at": _iso(t.started_at), "done_at": _iso(t.done_at),
            "done_note": t.done_note, "review_note": t.review_note, "reviewed_at": _iso(t.reviewed_at),
            # The marks are for the leader and HR. The person reads the reviewer's words only.
            "marks": t.marks if (runs and not own) or viewer.role == "admin" else None,
            "can": {"start": own and t.status == "assigned", "done": own and t.status in ("assigned", "started"),
                    "review": runs and not own and t.status == "done",
                    "cancel": runs and not own and t.status in ("assigned", "started")}}


def _target(p: Project) -> dict | None:
    if not p.target:
        return None
    reached = p.reached or 0.0
    return {"title": p.target_title or p.name, "target": p.target, "unit": p.target_unit or "", "reached": reached,
            "pct": min(100, round(reached / p.target * 100))}


def _set_target(p: Project, changes: dict) -> None:
    if "target_title" in changes:
        p.target_title = _clean(changes["target_title"], 200) or None
    if "target_unit" in changes:
        p.target_unit = _clean(changes["target_unit"], 40) or None
    for key in ("target", "reached"):
        if key in changes:
            setattr(p, key, changes[key])


def _view(request: Request, s: Session, projects: list[Project], viewer: User) -> dict:
    now, today = utcnow(), _today()
    ids = [p.id for p in projects]
    members = _members(s, ids)
    rows = s.scalars(select(ProjectTask).where(ProjectTask.project_id.in_(ids), ProjectTask.status != "cancelled")
                     .order_by(ProjectTask.due_at, ProjectTask.id)).all() if ids else []
    names = _people(s, {u for m in members.values() for u in m} | {p.leader_id for p in projects if p.leader_id}
                    | {t.user_id for t in rows})
    led = [p for p in projects if _runs(p, viewer)]
    scores = _scores(request, s, {u for p in led for u in members[p.id]})
    by_project: dict[int, list[ProjectTask]] = {i: [] for i in ids}
    for t in rows:
        by_project[t.project_id].append(t)
    lookup = {p.id: p for p in projects}

    def person(uid: int, tasks: list[ProjectTask] | None, show_score: bool) -> dict:
        u = names.get(uid)
        out = {"id": uid, "name": u.name if u else "Former employee", "team": (u.department if u else None) or "Unassigned",
               "shift": u.shift if u else None}
        if tasks is not None:
            out["tasks"] = tk.summarise([_fact(t) for t in tasks if t.user_id == uid], now)
        if show_score:
            out["score"] = scores.get(uid)
        return out

    out = []
    for p in projects:
        runs, mine = _runs(p, viewer), by_project[p.id]
        seen = mine if runs else [t for t in mine if t.user_id == viewer.id]
        out.append({"id": p.id, "name": p.name, "detail": p.detail, "due_on": p.due_on, "status": p.status,
                    "leader": person(p.leader_id, None, False) if p.leader_id else None, "runs": runs,
                    "is_leader": p.leader_id == viewer.id, "target": _target(p),
                    "mine": tk.summarise([_fact(t) for t in mine if t.user_id == viewer.id], now)
                    if viewer.id in members[p.id] else None,
                    "members": [person(u, mine if runs else None, runs and (u != viewer.id or viewer.role == "admin"))
                                for u in members[p.id]],
                    "tasks": [_task(t, names, p, viewer, now) for t in seen],
                    "summary": tk.summarise([_fact(t) for t in mine], now) if runs else None})
    own = [_task(t, names, lookup[t.project_id], viewer, now) for t in rows if t.user_id == viewer.id]
    return {"today": today, "now": _iso(now), "me": viewer.id, "hr": viewer.role == "admin", "projects": out, "my_tasks": own,
            "criteria": tk.CRITERIA, "marks": tk.MARKS, "shifts": tk.SHIFTS}


# ================================================================== reading
@router.get("/mine")
def mine(request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    """The projects this person is in or leads, and their own tasks."""
    ids = set(s.scalars(select(ProjectMember.project_id).where(ProjectMember.user_id == user.id)))
    ids |= set(s.scalars(select(Project.id).where(Project.leader_id == user.id)))
    projects = s.scalars(select(Project).where(Project.id.in_(ids), Project.status == "active").order_by(Project.id.desc())).all() if ids else []
    return _view(request, s, list(projects), user)


@router.get("")
def all_projects(request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    return _view(request, s, list(s.scalars(select(Project).order_by(Project.status, Project.id.desc()))), admin)


@router.get("/people")
def people(_: User = Depends(require_admin), s: Session = Depends(get_db)):
    """Everyone HR can put in a project."""
    rows = s.execute(select(User.id, User.name, User.department, User.shift, User.role)
                     .where(User.is_active.is_(True)).order_by(User.name, User.id))
    return [{"id": i, "name": n, "team": d or "Unassigned", "shift": sh} for i, n, d, sh, role in rows if role != "admin"]


# ================================================================== HR: projects
def _set_members(s: Session, project: Project, leader_id: int, member_ids: list[int]) -> list[int]:
    ids = _active(s, list(dict.fromkeys([*member_ids, leader_id])))       # the leader is always a member
    s.execute(delete(ProjectMember).where(ProjectMember.project_id == project.id))
    s.add_all(ProjectMember(project_id=project.id, user_id=i) for i in ids)
    project.leader_id = leader_id
    return ids


@router.post("")
def create_project(body: ProjectIn, request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    p = Project(name=_clean(body.name, 120) or "Project", detail=_clean(body.detail), due_on=body.due_on, created_by=admin.email)
    _set_target(p, body.model_dump(exclude_unset=True))
    s.add(p)
    s.flush()
    ids = _set_members(s, p, body.leader_id, body.member_ids)
    _log(s, request, admin, "created", f"project:{p.id}", {"name": p.name, "leader": body.leader_id, "members": len(ids)})
    return {"id": p.id}


@router.patch("/{project_id}")
def change_project(project_id: int, body: ProjectPatch, request: Request, admin: User = Depends(require_admin),
                   s: Session = Depends(get_db)):
    p = _project(s, project_id)
    changes = body.model_dump(exclude_unset=True)
    for key in ("name", "detail"):
        if changes.get(key) is not None:
            setattr(p, key, _clean(changes[key], 120 if key == "name" else None) or getattr(p, key))
    if "due_on" in changes:
        p.due_on = changes["due_on"]
    if changes.get("status"):
        p.status = changes["status"]
    _set_target(p, changes)
    if changes.get("leader_id") is not None or changes.get("member_ids") is not None:
        leader = changes.get("leader_id") or p.leader_id
        if leader is None:
            raise HTTPException(422, "Choose a leader")
        current = _members(s, [p.id])[p.id]
        _set_members(s, p, leader, changes.get("member_ids") or current)
    _log(s, request, admin, "changed", f"project:{p.id}", {k: v for k, v in changes.items() if k != "detail"})
    return {"ok": True}


@router.post("/{project_id}/progress")
def set_progress(project_id: int, body: ProgressIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    """How far the project is towards its target. The leader or HR keeps it up to date."""
    p = _project(s, project_id)
    if not _runs(p, user):
        raise HTTPException(403, "Only the project leader or HR can update the progress")
    if not p.target:
        raise HTTPException(409, "This project has no target yet. HR sets it.")
    was, p.reached = p.reached, body.reached
    _log(s, request, user, "progress", f"project:{p.id}", {"from": was, "to": body.reached, "target": p.target})
    return {"ok": True}


# ================================================================== tasks
def _own_task(s: Session, task_id: int, user: User) -> ProjectTask:
    t = s.get(ProjectTask, task_id)
    if t is None or t.user_id != user.id:
        raise HTTPException(404, "Task not found")
    return t


@router.post("/{project_id}/tasks")
def give_task(project_id: int, body: TaskIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    p = _project(s, project_id)
    if not _runs(p, user):
        raise HTTPException(403, "Only the project leader or HR can give tasks")
    if p.status != "active":
        raise HTTPException(409, "This project is closed")
    if body.user_id not in _members(s, [p.id])[p.id]:
        raise HTTPException(422, "This person is not in the project")
    try:
        when = tk.due_at(body.due_on, body.due_time)
    except ValueError:
        raise HTTPException(422, "That date does not exist")
    if when <= utcnow():
        raise HTTPException(422, "The due time has already passed. Choose a later time.")
    t = ProjectTask(project_id=p.id, user_id=body.user_id, title=_clean(body.title, 200) or "Task", detail=_clean(body.detail),
                    due_on=body.due_on, due_time=body.due_time, due_at=when, assigned_by=user.email)
    s.add(t)
    s.flush()
    _log(s, request, user, "task_given", f"task:{t.id}", {"project": p.name, "to": body.user_id, "due": f"{body.due_on} {body.due_time}"})
    return {"id": t.id}


@router.post("/tasks/{task_id}/start")
def start_task(task_id: int, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    t = _own_task(s, task_id, user)
    if t.status != "assigned":
        raise HTTPException(409, "This task was already started")
    t.status, t.started_at = "started", utcnow()
    _log(s, request, user, "task_started", f"task:{t.id}", {})
    return {"ok": True}


@router.post("/tasks/{task_id}/done")
def finish_task(task_id: int, body: DoneIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    t = _own_task(s, task_id, user)
    if t.status not in ("assigned", "started"):
        raise HTTPException(409, "This task is already marked done")
    now = utcnow()
    t.status, t.done_at, t.done_note = "done", now, _clean(body.note) or None
    t.started_at = t.started_at or now
    _log(s, request, user, "task_done", f"task:{t.id}", {"on_time": now <= t.due_at})
    return {"ok": True}


@router.post("/tasks/{task_id}/review")
def review_task(task_id: int, body: ReviewIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    t = s.get(ProjectTask, task_id)
    p = s.get(Project, t.project_id) if t else None
    if t is None or p is None or not _runs(p, user):
        raise HTTPException(404, "Task not found")
    if t.user_id == user.id:
        raise HTTPException(409, "Nobody reviews their own task. HR reviews this one.")
    if t.status != "done":
        raise HTTPException(409, "Only a finished task can be reviewed")
    note = _written(body.note)
    if body.back:
        t.status, t.done_at, t.review_note = "started", None, note
        _log(s, request, user, "task_returned", f"task:{t.id}", {})
        return {"ok": True}
    marks = {k: getattr(body, k) for k in tk.CRITERIA}
    if any(v is None for v in marks.values()):
        raise HTTPException(422, "Choose a mark for each of the three points")
    t.status, t.marks, t.review_note, t.reviewed_by, t.reviewed_at = "reviewed", marks, note, user.email, utcnow()
    _log(s, request, user, "task_reviewed", f"task:{t.id}", {"marks": marks, "on_time": t.done_at <= t.due_at})
    return {"ok": True}


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: int, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    t = s.get(ProjectTask, task_id)
    p = s.get(Project, t.project_id) if t else None
    if t is None or p is None or not _runs(p, user):
        raise HTTPException(404, "Task not found")
    if t.status not in ("assigned", "started"):
        raise HTTPException(409, "A finished task cannot be cancelled")
    t.status = "cancelled"
    _log(s, request, user, "task_cancelled", f"task:{t.id}", {})
    return {"ok": True}


# ================================================================== HR: the report
@router.get("/report")
def report(request: Request, days: int = Query(30, ge=1, le=365), admin: User = Depends(require_admin),
           s: Session = Depends(get_db)):
    """Tasks due in the last `days` days or still to come, counted by team, by shift, by project and by person."""
    now = utcnow()
    since = now - timedelta(days=days)
    rows = s.execute(select(ProjectTask, User.name, User.department, User.shift, Project.name)
                     .join(User, User.id == ProjectTask.user_id).join(Project, Project.id == ProjectTask.project_id)
                     .where(ProjectTask.status != "cancelled", ProjectTask.due_at >= since)).all()
    groups: dict[str, dict] = {"team": {}, "shift": {}, "project": {}, "person": {}}
    people: dict[int, dict] = {}
    for t, name, dept, shift, project in rows:
        fact = _fact(t)
        groups["team"].setdefault(dept or "Unassigned", []).append(fact)
        groups["shift"].setdefault(tk.SHIFTS.get(shift, "No shift set"), []).append(fact)
        groups["project"].setdefault(project, []).append(fact)
        groups["person"].setdefault(t.user_id, []).append(fact)
        people[t.user_id] = {"name": name, "team": dept or "Unassigned", "shift": tk.SHIFTS.get(shift, "No shift set")}
    scores = _scores(request, s, set(people))

    def table(kind: str) -> list[dict]:
        out = []
        for key, facts in groups[kind].items():
            row = {"name": key, **tk.summarise(facts, now)}
            if kind == "person":
                row.update(people[key], id=key, score=scores.get(key))
            out.append(row)
        return sorted(out, key=lambda r: str(r["name"]).lower())

    return {"days": days, "today": _today(), "total": tk.summarise([_fact(r[0]) for r in rows], now),
            "teams": table("team"), "shifts": table("shift"), "projects": table("project"), "people": table("person"),
            "criteria": tk.CRITERIA, "marks": tk.MARKS}
