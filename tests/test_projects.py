"""Projects and tasks: the counting against numbers worked by hand, and who may see and do what."""
from datetime import datetime, timedelta

from sqlalchemy import select

from claimsense import cli, holidays
from claimsense import tasks as tk
from claimsense.db import utcnow
from claimsense.models import AuditLog, ProjectTask

from .conftest import ADMIN
from .test_performance import ASHA, MEERA, VIKRAM, fill, ok, org  # noqa: F401  (org is a fixture)

T = tk.Task
NOW = datetime(2026, 12, 30, 12, 0)
GOOD = {"quality": "strong", "complete": "strong", "teamwork": "fine", "note": "Clean work, on time."}


def hours(n):
    return NOW + timedelta(hours=n)


def soon(days=1):
    return (holidays.today_in_india() + timedelta(days=days)).isoformat()


def test_due_time_is_indian_time():
    assert tk.due_at("2026-12-30", "18:00") == datetime(2026, 12, 30, 12, 30)
    assert tk.due_at("2026-12-30", "02:00") == datetime(2026, 12, 29, 20, 30)


def test_summary_matches_hand_worked_numbers():
    marks = {"quality": "strong", "complete": "fine", "teamwork": "weak"}
    rows = [T("reviewed", hours(-10), hours(-2), hours(-4), marks),          # on time, took 6 hours
            T("done", hours(-10), hours(-5), hours(-2), None),               # late, took 8 hours
            T("started", hours(-10), hours(-1), None, None),                 # overdue
            T("assigned", hours(-1), hours(5), None, None)]                  # still open
    out = tk.summarise(rows, NOW)
    assert (out["assigned"], out["done"], out["on_time"], out["late"], out["overdue"], out["open"]) == (4, 2, 1, 1, 1, 1)
    assert out["on_time_pct"] == 33 and out["avg_hours"] == 7.0              # 1 of the 3 whose time has come
    assert (out["reviewed"], out["waiting_review"]) == (1, 1)
    assert out["marks"] == {"strong": 1, "fine": 1, "weak": 1} and out["strong_pct"] == 33 and out["weak_pct"] == 33
    empty = tk.summarise([], NOW)
    assert empty["on_time_pct"] is None and empty["avg_hours"] is None and empty["strong_pct"] is None


def make(org, leader=ASHA, members=(ASHA, VIKRAM)):
    ids = org["ids"]
    return ok(org["hr"].post("/api/projects", json={"name": "New claims screen", "detail": "Ship by January",
                                                    "leader_id": ids[leader], "member_ids": [ids[m] for m in members]}))["id"]


def test_only_hr_creates_projects_and_names_the_leader(org):
    asha, hr, ids = org["asha"], org["hr"], org["ids"]
    body = {"name": "X", "leader_id": ids[ASHA], "member_ids": [ids[VIKRAM]]}
    assert asha.post("/api/projects", json=body).status_code == 403
    assert hr.post("/api/projects", json={**body, "member_ids": [999999]}).status_code == 404
    pid = ok(hr.post("/api/projects", json=body))["id"]
    seen = ok(asha.get("/api/projects/mine"))["projects"][0]
    assert seen["id"] == pid and seen["is_leader"] and seen["runs"]
    assert {m["id"] for m in seen["members"]} == {ids[ASHA], ids[VIKRAM]}        # the leader is always a member
    assert asha.patch(f"/api/projects/{pid}", json={"name": "Mine"}).status_code == 403
    assert asha.get("/api/projects").status_code == 403 and asha.get("/api/projects/report").status_code == 403
    ok(hr.patch(f"/api/projects/{pid}", json={"leader_id": ids[VIKRAM]}))
    assert not ok(asha.get("/api/projects/mine"))["projects"][0]["runs"]
    ok(hr.patch(f"/api/projects/{pid}", json={"status": "closed"}))
    assert ok(asha.get("/api/projects/mine"))["projects"] == []


def test_task_from_given_to_reviewed(org):
    asha, vikram, hr, ids, pid = org["asha"], org["vikram"], org["hr"], org["ids"], make(org)
    task = {"user_id": ids[VIKRAM], "title": "Write the test plan", "due_on": soon(), "due_time": "17:30"}
    assert vikram.post(f"/api/projects/{pid}/tasks", json=task).status_code == 403            # a member cannot give tasks
    assert asha.post(f"/api/projects/{pid}/tasks", json={**task, "user_id": ids[MEERA]}).status_code == 422
    assert asha.post(f"/api/projects/{pid}/tasks", json={**task, "due_on": soon(-2)}).status_code == 422
    assert asha.post(f"/api/projects/{pid}/tasks", json={**task, "due_time": "25:00"}).status_code == 422
    tid = ok(asha.post(f"/api/projects/{pid}/tasks", json=task))["id"]
    url = f"/api/projects/tasks/{tid}"
    mine = ok(vikram.get("/api/projects/mine"))
    assert [t["id"] for t in mine["my_tasks"]] == [tid] and mine["my_tasks"][0]["can"]["start"]
    assert mine["projects"][0]["summary"] is None and "score" not in mine["projects"][0]["members"][0]
    assert asha.post(url + "/start").status_code == 404                                       # not her task
    assert asha.post(url + "/review", json=GOOD).status_code == 409                           # not finished yet
    ok(vikram.post(url + "/start"))
    assert vikram.post(url + "/start").status_code == 409
    ok(vikram.post(url + "/done", json={"note": "Plan is in the shared folder"}))
    assert vikram.post(url + "/done", json={}).status_code == 409
    assert vikram.post(url + "/review", json=GOOD).status_code == 404                         # nobody reviews their own task
    assert asha.post(url + "/review", json={"note": "Good"}).status_code == 422               # all three marks are needed
    ok(asha.post(url + "/review", json={"back": True, "note": "The plan misses the night shift"}))
    back = ok(vikram.get("/api/projects/mine"))["my_tasks"][0]
    assert back["status"] == "started" and back["review_note"] == "The plan misses the night shift" and back["can"]["done"]
    ok(vikram.post(url + "/done", json={}))
    ok(asha.post(url + "/review", json=GOOD))
    assert asha.post(url + "/review", json=GOOD).status_code == 409
    his = ok(vikram.get("/api/projects/mine"))["my_tasks"][0]
    assert his["status"] == "reviewed" and his["review_note"] == GOOD["note"] and his["marks"] is None   # words, not marks
    hers = ok(asha.get("/api/projects/mine"))["projects"][0]
    assert hers["tasks"][0]["marks"]["quality"] == "strong" and hers["summary"]["reviewed"] == 1
    assert next(m for m in hers["members"] if m["id"] == ids[VIKRAM])["tasks"]["on_time_pct"] == 100
    with org["svc"].db.session() as s:
        actions = set(s.scalars(select(AuditLog.action).where(AuditLog.action.like("projects.%"))))
    assert {"projects.created", "projects.task_given", "projects.task_done", "projects.task_returned", "projects.task_reviewed"} <= actions


def test_a_leaders_own_task_is_reviewed_by_hr(org):
    asha, hr, ids, pid = org["asha"], org["hr"], org["ids"], make(org)
    tid = ok(asha.post(f"/api/projects/{pid}/tasks", json={"user_id": ids[ASHA], "title": "Plan the week", "due_on": soon()}))["id"]
    ok(asha.post(f"/api/projects/tasks/{tid}/done", json={}))
    assert asha.post(f"/api/projects/tasks/{tid}/review", json=GOOD).status_code == 409
    assert not ok(asha.get("/api/projects/mine"))["my_tasks"][0]["can"]["review"]
    ok(hr.post(f"/api/projects/tasks/{tid}/review", json=GOOD))


def test_cancelled_tasks_disappear_and_finished_ones_cannot_be_cancelled(org):
    asha, vikram, ids, pid = org["asha"], org["vikram"], org["ids"], make(org)
    give = lambda: ok(asha.post(f"/api/projects/{pid}/tasks", json={"user_id": ids[VIKRAM], "title": "T", "due_on": soon()}))["id"]  # noqa: E731
    first, second = give(), give()
    assert vikram.post(f"/api/projects/tasks/{first}/cancel").status_code == 404
    ok(asha.post(f"/api/projects/tasks/{first}/cancel"))
    ok(vikram.post(f"/api/projects/tasks/{second}/done", json={}))
    assert asha.post(f"/api/projects/tasks/{second}/cancel").status_code == 409
    assert [t["id"] for t in ok(vikram.get("/api/projects/mine"))["my_tasks"]] == [second]


def test_report_by_team_shift_project_and_person(org):
    asha, vikram, hr, ids, pid = org["asha"], org["vikram"], org["hr"], org["ids"], make(org)
    ok(hr.patch(f"/api/admin/users/{ids[VIKRAM]}", json={"shift": "night"}))
    assert hr.patch(f"/api/admin/users/{ids[VIKRAM]}", json={"shift": "noon"}).status_code == 422
    give = lambda who, title: ok(asha.post(f"/api/projects/{pid}/tasks", json={"user_id": ids[who], "title": title, "due_on": soon()}))["id"]  # noqa: E731
    on_time, late, never = give(VIKRAM, "On time"), give(VIKRAM, "Late"), give(VIKRAM, "Never done")
    ok(vikram.post(f"/api/projects/tasks/{on_time}/done", json={}))
    with org["svc"].db.session() as s:                                       # the other two were due an hour ago
        for tid in (late, never):
            s.get(ProjectTask, tid).due_at = utcnow() - timedelta(hours=1)
    ok(vikram.post(f"/api/projects/tasks/{late}/done", json={}))
    ok(asha.post(f"/api/projects/tasks/{on_time}/review", json=GOOD))
    out = ok(hr.get("/api/projects/report", params={"days": 7}))
    total = out["total"]
    assert (total["assigned"], total["done"], total["on_time"], total["late"], total["overdue"]) == (3, 2, 1, 1, 1)
    assert total["on_time_pct"] == 33 and total["marks"] == {"strong": 2, "fine": 1, "weak": 0}
    assert [r["name"] for r in out["shifts"]] == ["Night shift"] and out["shifts"][0]["assigned"] == 3
    assert [r["name"] for r in out["projects"]] == ["New claims screen"]
    person = out["people"][0]
    assert person["id"] == ids[VIKRAM] and person["shift"] == "Night shift" and person["score"] is None
    assert len(out["teams"]) == 1 and out["teams"][0]["waiting_review"] == 1
    assert next(u for u in ok(hr.get("/api/admin/users")) if u["id"] == ids[VIKRAM])["shift"] == "night"


def test_leader_and_hr_see_the_score_but_the_member_does_not(org):
    asha, vikram, hr, ids = org["asha"], org["vikram"], org["hr"], org["ids"]
    fill(org, VIKRAM)
    make(org)
    led = ok(asha.get("/api/projects/mine"))["projects"][0]
    assert next(m for m in led["members"] if m["id"] == ids[VIKRAM])["score"] == 100
    assert "score" not in next(m for m in led["members"] if m["id"] == ids[ASHA])        # never her own
    assert "score" not in ok(vikram.get("/api/projects/mine"))["projects"][0]["members"][0]
    assert ok(vikram.get("/api/performance/me"))["score"] is None
    assert next(m for m in ok(hr.get("/api/projects"))["projects"][0]["members"] if m["id"] == ids[VIKRAM])["score"] == 100


def test_demo_tasks_fill_the_pages_once_and_never_in_production(org, monkeypatch, capsys):
    svc, hr = org["svc"], org["hr"]
    monkeypatch.setattr(cli, "_services", lambda: svc)
    monkeypatch.setattr(svc, "shutdown", lambda: None)
    monkeypatch.setattr(svc.settings, "app_env", "production")
    assert svc.settings.is_production and cli.main(["demo-tasks"]) == 1
    monkeypatch.setattr(svc.settings, "app_env", "development")
    assert cli.main(["demo-tasks"]) == 0 and "SAMPLE" in capsys.readouterr().out
    assert cli.main(["demo-tasks"]) == 1                                      # only once
    out = ok(hr.get("/api/projects/report", params={"days": 30}))
    assert {r["name"] for r in out["shifts"]} == {"Day shift", "Night shift"} and len(out["projects"]) == 2
    assert out["total"]["assigned"] == 20 and out["total"]["waiting_review"] == 3 and out["total"]["reviewed"] == 8
    asha = ok(org["asha"].get("/api/projects/mine"))
    led = next(p for p in asha["projects"] if p["is_leader"])
    assert any(t["can"]["review"] for t in led["tasks"])
    assert all(not t["can"]["review"] for t in asha["my_tasks"])
    other = next(p for p in asha["projects"] if not p["is_leader"])              # she is a plain member there
    assert not other["runs"] and other["summary"] is None and len(other["tasks"]) == 1
    assert led["target"] == {"title": "Move old bills to the new screen", "target": 200, "unit": "bills", "reached": 120, "pct": 60}
    assert led["mine"]["assigned"] == 2 and other["mine"]["assigned"] == 1
    with svc.db.session() as s:
        assert all(t.done_at is None or t.done_at <= utcnow() for t in s.scalars(select(ProjectTask)))


def test_project_target_and_progress(org):
    asha, vikram, hr, pid = org["asha"], org["vikram"], org["hr"], make(org)
    assert ok(vikram.get("/api/projects/mine"))["projects"][0]["target"] is None
    assert asha.post(f"/api/projects/{pid}/progress", json={"reached": 5}).status_code == 409   # no target yet
    assert asha.patch(f"/api/projects/{pid}", json={"target": 50}).status_code == 403            # only HR sets it
    assert hr.patch(f"/api/projects/{pid}", json={"target": 0}).status_code == 422
    ok(hr.patch(f"/api/projects/{pid}", json={"target_title": "Screens rebuilt", "target": 8, "target_unit": "screens", "reached": 2}))
    assert vikram.post(f"/api/projects/{pid}/progress", json={"reached": 3}).status_code == 403
    ok(asha.post(f"/api/projects/{pid}/progress", json={"reached": 6}))
    seen = ok(vikram.get("/api/projects/mine"))["projects"][0]
    assert seen["target"] == {"title": "Screens rebuilt", "target": 8, "unit": "screens", "reached": 6, "pct": 75}
    assert seen["mine"]["assigned"] == 0 and seen["summary"] is None
    ok(hr.post(f"/api/projects/{pid}/progress", json={"reached": 20}))
    assert ok(asha.get("/api/projects/mine"))["projects"][0]["target"]["pct"] == 100
