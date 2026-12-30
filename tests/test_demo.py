"""The sample data that fills every page once (demo.py), and the extra HR admin."""
from sqlalchemy import func, select

from claimsense import demo
from claimsense.models import (Announcement, AuditLog, ChannelMessage, ExpenseBill, LeaveRequest, PerfGoal, Project, ProjectTask,
                               User)
from claimsense.services import Services
from tests.conftest import ADMIN, EMPLOYEE_PASSWORD, Api, make_settings
from fastapi.testclient import TestClient
from claimsense.main import create_app


def count(s, model):
    return s.scalar(select(func.count(model.id)))


def test_fill_adds_everything_once(svc):
    added = demo.fill(svc)
    assert added == {"people": 6, "performance": 3, "tasks": 26, "claims": 6, "leave": 5, "announcements": 6, "messages": 11}
    with svc.db.session() as s:
        assert count(s, User) == 7 and count(s, Project) == 3 and count(s, ProjectTask) == 26
        assert count(s, ExpenseBill) == 6 and count(s, LeaveRequest) == 5 and count(s, Announcement) == 6
        assert count(s, ChannelMessage) == 11 and count(s, PerfGoal) > 3
        assert all(u.shift in ("day", "night") and u.grade for u in s.scalars(select(User).where(User.role == "employee")))
        assert all(r.days >= 1 and r.start_on <= r.end_on for r in s.scalars(select(LeaveRequest)))
        bills = list(s.scalars(select(ExpenseBill)))
        assert all(b.receipt.startswith(b"%PDF-") and b.check for b in bills)
        assert {b.status for b in bills} == {"pending", "approved", "rejected"} and len({b.digest for b in bills}) == 6
        assert s.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "demo.filled")) == 1
    assert demo.fill(svc) is None                                   # never twice
    with svc.db.session() as s:
        assert count(s, ExpenseBill) == 6 and count(s, ProjectTask) == 26


def test_pages_show_the_sample_data(tmp_path):
    st = make_settings(tmp_path)
    st.demo_data = True
    app = create_app(st)
    with TestClient(app) as one, TestClient(app) as two:
        hr, asha = Api(one), Api(two)
        assert hr.login(*ADMIN).status_code == 200
        assert asha.login("asha.rao@example.com", EMPLOYEE_PASSWORD).status_code == 200
        report = hr.get("/api/projects/report?days=30").json()
        assert len(report["projects"]) == 3 and len(report["shifts"]) == 2
        assert len(hr.get("/api/projects").json()["projects"]) == 3
        mine = asha.get("/api/projects/mine").json()
        assert len(mine["projects"]) == 2
        receipt = hr.get("/api/bills/1/receipt")
        assert receipt.status_code == 200 and receipt.content.startswith(b"%PDF-")


def test_demo_data_can_be_switched_off(tmp_path):
    st = make_settings(tmp_path)                                    # the tests' own setting: off
    svc = Services(st)
    svc.startup()
    with svc.db.session() as s:
        assert count(s, Project) == 0 and count(s, ExpenseBill) == 0
    svc.shutdown()


def test_extra_admin_is_created_and_promoted(tmp_path):
    st = make_settings(tmp_path)
    st.extra_admin_emails = "New.Admin@Example.com, asha.rao@example.com"
    svc = Services(st)
    svc.startup()
    with svc.db.session() as s:
        new = s.scalars(select(User).where(User.email == "new.admin@example.com")).one()
        assert new.role == "admin" and new.is_active and new.password_hash is None      # signs in with Google or an invite
    svc.shutdown()
    svc = Services(st)                                              # the demo employee exists now, so it is promoted
    svc.startup()
    with svc.db.session() as s:
        assert s.scalars(select(User).where(User.email == "asha.rao@example.com")).one().role == "admin"
        assert s.scalar(select(func.count(User.id)).where(User.email == "new.admin@example.com")) == 1
    svc.shutdown()
