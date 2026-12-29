"""Leave requests: which days count, an employee's own requests only, and HR as the only approver."""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from claimsense import holidays, leave
from claimsense.models import AuditLog

from .conftest import ADMIN, EMPLOYEE_PASSWORD, Api

ASHA, VIKRAM = "asha.rao@example.com", "vikram.shetty@example.com"


@pytest.fixture()
def org(app):
    with TestClient(app) as first:
        apis = {}
        for name, email in (("asha", ASHA), ("vikram", VIKRAM), ("hr", ADMIN[0])):
            api = Api(first if name == "asha" else TestClient(app))
            assert api.login(email, ADMIN[1] if name == "hr" else EMPLOYEE_PASSWORD).status_code == 200
            apis[name] = api
        apis["svc"] = app.state.services
        yield apis


def week(offset=2):
    """A Monday to Friday that starts `offset` weeks from now."""
    today = holidays.today_in_india()
    monday = today + timedelta(days=7 * offset - today.weekday())
    return monday, monday + timedelta(days=4)


def ask(api, start, end, kind="sick", reason="Fever, the doctor advised rest"):
    return api.post("/api/leave", json={"kind": kind, "start_on": start.isoformat(), "end_on": end.isoformat(), "reason": reason})


def test_weekends_and_holidays_are_not_counted():
    out = leave.count(date(2027, 1, 25), date(2027, 1, 31))       # Monday to Sunday, with Republic Day on the Tuesday
    assert out["days"] == 4
    assert [x["why"] for x in out["skipped"]] == ["Republic Day", "Saturday", "Sunday"]
    today = date(2027, 1, 20)
    assert leave.problem(date(2027, 1, 30), date(2027, 1, 31), today).startswith("These dates are all weekends")
    assert leave.problem(date(2027, 1, 28), date(2027, 1, 27), today).startswith("The last day")
    assert "30 days back" in leave.problem(date(2026, 12, 1), date(2026, 12, 2), today)
    assert leave.problem(date(2027, 1, 25), date(2027, 1, 29), today) is None


def test_employee_asks_and_only_hr_decides(org):
    asha, vikram, hr = org["asha"], org["vikram"], org["hr"]
    start, end = week()
    seen = asha.get(f"/api/leave/preview?start_on={start}&end_on={end + timedelta(days=2)}").json()
    assert seen["problem"] is None and seen["days"] == leave.count(start, end)["days"]
    sent = ask(asha, start, end)
    assert sent.status_code == 200 and sent.json()["days"] == seen["days"]
    ident = sent.json()["id"]
    assert ask(asha, start + timedelta(days=1), end).status_code == 409           # overlaps her own open request

    mine = asha.get("/api/leave").json()
    assert [r["id"] for r in mine["requests"]] == [ident] and mine["requests"][0]["status"] == "pending"
    assert vikram.get("/api/leave").json()["requests"] == []                          # never another person's
    assert vikram.get("/api/leave/all").status_code == 403 and vikram.get("/api/leave/count").status_code == 403
    decide = f"/api/leave/{ident}/decision?status="
    assert vikram.post(decide + "approved").status_code == 403
    assert vikram.post(f"/api/leave/{ident}/cancel").status_code == 404

    assert hr.get("/api/leave/count").json() == {"pending": 1}
    waiting = hr.get("/api/leave/all").json()["pending"]
    assert waiting[0]["employee"] == ASHA and waiting[0]["can_decide"] and waiting[0]["kind_label"] == "Sick leave"
    assert hr.post(decide + "approved", json={"note": "Get well soon"}).status_code == 200
    assert hr.post(decide + "rejected").status_code == 409                            # decided once
    done = asha.get("/api/leave").json()
    assert done["requests"][0]["status"] == "approved" and done["requests"][0]["decision_note"] == "Get well soon"
    assert done["requests"][0]["reviewer"] == ADMIN[0] and done["requests"][0]["can_cancel"]
    if start.year == done["year"]:
        assert done["approved_days"]["sick"] == seen["days"]
    with org["svc"].db.session() as s:
        actions = [a.action for a in s.scalars(select(AuditLog).where(AuditLog.target == f"leave:{ident}").order_by(AuditLog.id))]
        assert actions == ["leave.request", "leave.approved"]


def test_hr_cannot_decide_their_own_request_and_a_request_can_be_cancelled(org):
    asha, hr = org["asha"], org["hr"]
    start, end = week(3)
    own = ask(hr, start, end, kind="casual", reason="Family function").json()["id"]
    assert hr.post(f"/api/leave/{own}/decision?status=approved").status_code == 409
    assert hr.get("/api/leave/count").json() == {"pending": 0}                         # their own does not wait on them
    assert hr.get("/api/leave/all").json()["pending"][0]["can_decide"] is False

    ident = ask(asha, start, end, kind="earned", reason="Trip home").json()["id"]
    assert asha.post(f"/api/leave/{ident}/cancel").json() == {"status": "cancelled"}
    assert hr.post(f"/api/leave/{ident}/decision?status=approved").status_code == 409  # nothing left to decide
    assert ask(asha, start, end, kind="earned", reason="Trip home").status_code == 200  # the dates are free again


def test_bad_requests_are_refused(org):
    asha = org["asha"]
    start, end = week()
    assert ask(asha, end, start).status_code == 422
    assert ask(asha, start, end, reason="x").status_code == 422
    assert ask(asha, start, end, kind="holiday").status_code == 422
    saturday = start + timedelta(days=5)
    assert ask(asha, saturday, saturday + timedelta(days=1)).status_code == 422
    assert asha.get(f"/api/leave/preview?start_on={saturday}&end_on={saturday}").json()["days"] == 0


def test_hr_sees_who_else_is_away_and_days_taken(org):
    asha, vikram, hr = org["asha"], org["vikram"], org["hr"]
    people = {u["email"]: u for u in hr.get("/api/admin/users").json()}
    team = people[ASHA]["department"]
    assert hr.patch(f"/api/admin/users/{people[VIKRAM]['id']}", json={"department": "Moved"}).status_code == 200
    assert hr.patch(f"/api/admin/users/{people[VIKRAM]['id']}", json={"department": team}).status_code == 200
    log = hr.get("/api/admin/audit").json()[0]
    assert log["detail"]["was"] == {"department": "Moved"} and log["about"] == people[VIKRAM]["name"]
    start, end = week()
    first = ask(vikram, start, end).json()
    assert hr.post(f"/api/leave/{first['id']}/decision?status=approved", json={"note": "Fine"}).status_code == 200
    assert hr.get("/api/admin/audit").json()[0]["detail"]["reason"] == "Fine"
    ask(asha, start, start)
    seen = hr.get("/api/leave/all").json()["pending"][0]
    assert seen["away"] == [people[VIKRAM]["name"]] and seen["taken"] == 0
    ask(vikram, end + timedelta(days=7), end + timedelta(days=7))
    late = next(r for r in hr.get("/api/leave/all").json()["pending"] if r["employee"] == VIKRAM)
    assert late["away"] == [] and (late["taken"] == first["days"] or start.year != (end + timedelta(days=7)).year)
