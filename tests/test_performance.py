"""Performance: the arithmetic against numbers worked by hand, and who may see and decide what."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select

from claimsense import cli, holidays
from claimsense import performance as perf
from claimsense.db import utcnow
from claimsense.models import AuditLog, ExpenseBill, LeaveRequest, PerfCheck, PerfGoal, PerfNote, Promotion, User
from claimsense.security import hash_password

from .conftest import ADMIN, EMPLOYEE_PASSWORD, Api

ASHA, VIKRAM, MEERA, HR2 = "asha.rao@example.com", "vikram.shetty@example.com", "meera.iyer@example.com", "hr.two@example.com"
RULES = perf.DEFAULT_RULES
END = "2026-12-30"                                   # the 90 days start on 2026-10-02
G, C = perf.Goal, perf.Check


@pytest.fixture()
def org(app):
    with TestClient(app) as first:
        svc = app.state.services
        with svc.db.session() as s:
            s.add(User(email=HR2, name="Second Admin", role="admin", password_hash=hash_password(ADMIN[1])))
        apis = {"svc": svc}
        for name, email in (("asha", ASHA), ("vikram", VIKRAM), ("hr", ADMIN[0]), ("hr2", HR2)):
            api = Api(first if name == "asha" else TestClient(app))
            assert api.login(email, ADMIN[1] if name.startswith("hr") else EMPLOYEE_PASSWORD).status_code == 200
            apis[name] = api
        with svc.db.session() as s:
            apis["ids"] = dict(s.execute(select(User.email, User.id)).all())
        yield apis


def day(ago):
    return (holidays.today_in_india() - timedelta(days=ago)).isoformat()


def ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def fill(org, email, goals=3, items=20, errors=0, sent=10, due=9, months=8):
    """Confirmed goals and one check, written straight to the database because their dates are in the past."""
    uid = org["ids"][email]
    with org["svc"].db.session() as s:
        s.get(User, uid).created_at = utcnow() - timedelta(days=31 * months)
        for i in range(goals):
            s.add(PerfGoal(user_id=uid, title=f"Goal {i}", target=10, actual=10, weight=1, due_on=day(due), status="done",
                           sent_on=day(sent), created_at=utcnow() - timedelta(days=40)))
        if items:
            s.add(PerfCheck(user_id=uid, what="Reports", items=items, errors=errors, checked_by=ADMIN[0], checked_on=day(5)))
    return uid


# ================================================================== arithmetic
def test_score_matches_hand_worked_numbers():
    goals = [G("done", 100, 3, "2026-11-10", "2026-11-10", 80), G("done", 80, 1, "2026-11-20", "2026-11-19", 60),
             G("done", 50, 1, "2026-12-01", "2026-12-03", 90), G("open", 20, 5, "2026-12-29", None),
             G("done", 0, 5, "2026-10-01", "2026-10-01"),                                    # one day too old
             G("dropped", 0, 5, "2026-12-01", None), G("sent", 0, 5, "2026-12-21", "2026-12-20"),   # none of these count
             G("open", 0, 5, END, None), G("proposed", 0, 5, "2026-12-01", None)]
    m = perf.measure(goals, [C("2026-11-05", 40, 1), C("2026-12-30", 20, 2), C("2026-10-01", 50, 50)], END, RULES)
    # goals (3*100 + 80 + 50) / 5 = 86; accuracy 57 of 60 = 95%; on time 2 of 4 = 50%
    assert m["values"] == {"goals": 86, "accuracy": 95, "on_time": 50}
    # 43 + 28.5 + 10 = 81.5
    assert m["score"] == 82 and m["points"] == {"goals": 43, "accuracy": 29, "on_time": 10}
    # goals 86 -/+ 1.64*25.17/sqrt(3) = 62.2 to 100; accuracy 88.1 to 98.0; on time 18.2 to 81.8
    assert (m["low"], m["high"]) == (61, 96)
    # (0.2^2 + 0.4^2 + 0.9^2) / 3
    assert m["forecast"] == {"n": 3, "stated": 77, "happened": 67, "brier": 0.34}


def test_wilson_interval():
    low, high = perf.wilson(57, 60)
    assert low == pytest.approx(88.13, abs=0.01) and high == pytest.approx(97.98, abs=0.01)
    low, high = perf.wilson(10, 10)
    assert low == pytest.approx(78.70, abs=0.01) and high == 100
    assert perf.wilson(0, 0) == (0, 100)


def test_equal_goals_still_leave_a_range_and_two_forecasts_say_nothing():
    goals = [G("done", 80, 1, END, END, 90), G("done", 80, 1, END, END, 90), G("done", 80, 1, END, END)]
    m = perf.measure(goals, [C(END, 20, 0)], END, RULES)
    assert m["score"] == 90 and m["low"] < 90 < m["high"] and m["forecast"] is None      # 40 + 30 + 20


def test_not_ready_says_what_is_missing():
    m = perf.measure([G("done", 100, 1, END, END)], [C(END, 12, 0)], END, RULES)
    out = perf.explain(m, RULES)
    assert out["score"] is None and out["low"] is None and not out["ready"]
    assert out["missing"] == ["2 more confirmed goals (1 of 3 so far)", "8 more checked items (12 of 20 so far)"]
    assert [p["points"] for p in out["parts"]] == [None] * 3 and out["parts"][0]["value"] == 100


def test_leave_moves_the_due_date_by_working_days():
    # Friday 22 January 2027 to Wednesday 27: Saturday, Sunday and Republic Day (Tuesday 26) are not counted, so 3 days.
    assert perf.move_due("2027-01-04", "2027-01-28", [("2027-01-22", "2027-01-27")]) == "2027-02-02"
    assert perf.move_due("2027-01-25", "2027-01-28", [("2027-01-22", "2027-01-27")]) == "2027-02-01"   # only 25 and 27
    assert perf.move_due("2027-01-04", "2027-01-20", [("2027-01-22", "2027-01-27")]) == "2027-01-20"


def test_trend_looks_at_each_month_end_as_it_was():
    assert perf.month_ends("2027-01-15", 3) == [("2026-11", "2026-11-30"), ("2026-12", "2026-12-31"), ("2027-01", "2027-01-15")]
    goals = [G("done", 100, 1, "2026-10-20", "2026-10-20")] * 3 + [G("done", 100, 1, "2026-11-25", "2026-12-05")]
    out = perf.trend(goals, [C("2026-10-21", 20, 0)], END, RULES)
    assert [x["month"] for x in out] == ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
    # In November the fourth goal was past its date and not sent: on time 3 of 4, so 50 + 30 + 15.
    assert [x["score"] for x in out] == [None, None, None, 100, 95, 95]


def test_fairness_needs_two_teams_and_never_claims_bias():
    team = lambda name, *scores: [{"team": name, "score": x} for x in scores]   # noqa: E731
    assert not perf.fairness(perf.teams(team("A", 90, 90, 90) + team("B", 50, 50, None)))["enough"]
    far = perf.fairness(perf.teams(team("A", 90, 90, 90) + team("B", 70, 70, 70)))
    assert far["enough"] and "20 points" in far["text"] and "how goals are set" in far["text"] and "not a finding of bias" in far["text"]
    assert "Nothing stands out" in perf.fairness(perf.teams(team("A", 80, 80, 80) + team("B", 79, 79, 79)))["text"]


# ================================================================== goals
def test_goal_from_proposal_to_confirmed(org):
    asha, vikram, hr, ids = org["asha"], org["vikram"], org["hr"], org["ids"]
    body = {"title": "Write tests, call 9876543210", "target": 10, "unit": "tests", "due_on": day(-10), "weight": 3, "confidence": 80}
    gid = ok(asha.post("/api/performance/goals", json=body))["id"]
    url = f"/api/performance/goals/{gid}"
    g = asha.get("/api/performance/me").json()["goals"][0]
    assert g["status"] == "proposed" and "9876543210" not in g["title"]
    assert g["can"] == {"edit": True, "send": False, "decide": False, "drop": False}
    assert asha.post(url + "/send").status_code == 409                                        # not agreed yet
    assert asha.post(url + "/decision", json={"action": "agree"}).status_code == 403
    assert ok(hr.get("/api/performance/count")) == {"waiting": 1}
    assert hr.post(url + "/decision", json={"action": "decline"}).status_code == 422          # needs a note
    ok(hr.post(url + "/decision", json={"action": "agree"}))
    ok(asha.post(url + "/progress", json={"actual": 8, "confidence": 90}))
    for who in (vikram, hr):
        assert who.post(url + "/progress", json={"actual": 1}).status_code == 404
        assert who.post(url + "/send").status_code == 404
    ok(asha.post(url + "/send"))
    assert asha.post(url + "/progress", json={"actual": 10}).status_code == 409
    ok(hr.post(url + "/decision", json={"action": "return", "note": "Two are missing"}))
    g = asha.get("/api/performance/me").json()["goals"][0]
    assert g["status"] == "open" and g["sent_on"] is None and g["note"] == "Two are missing"
    ok(asha.post(url + "/send"))
    ok(hr.post(url + "/decision", json={"action": "confirm", "actual": 9}))
    assert hr.post(url + "/decision", json={"action": "confirm"}).status_code == 409
    g = asha.get("/api/performance/me").json()["goals"][0]
    assert g["status"] == "done" and g["progress"] == 90 and g["confidence"] == 90 and not g["late"]
    with org["svc"].db.session() as s:
        seen = list(s.scalars(select(AuditLog.action).where(AuditLog.target == f"goal:{gid}").order_by(AuditLog.id)))
    assert seen == ["performance." + x for x in ("goal_added", "goal_agree", "goal_progress", "goal_sent", "goal_return",
                                                 "goal_sent", "goal_confirm")]
    made = ok(hr.post("/api/performance/goals", json={**body, "user_id": ids[VIKRAM]}))
    assert made["status"] == "open"
    assert asha.post("/api/performance/goals", json={**body, "user_id": ids[VIKRAM]}).status_code == 404
    assert asha.post("/api/performance/goals", json={**body, "due_on": day(1)}).status_code == 422


def test_approved_leave_moves_a_goal_and_confidence_closes_at_the_date(org):
    asha, uid = org["asha"], org["ids"][ASHA]
    with org["svc"].db.session() as s:
        s.add(PerfGoal(user_id=uid, title="Report", target=1, weight=1, due_on=day(1), status="open", confidence=50,
                       created_at=utcnow() - timedelta(days=30)))
    g = asha.get("/api/performance/me").json()["goals"][0]
    assert g["late"] and g["due_moved_to"] is None
    url = f"/api/performance/goals/{g['id']}/progress"
    assert asha.post(url, json={"actual": 0.5, "confidence": 99}).status_code == 409
    ok(asha.post(url, json={"actual": 0.5, "confidence": 50}))                                # unchanged is fine
    with org["svc"].db.session() as s:
        r = LeaveRequest(user_id=uid, employee=ASHA, name="Asha Rao", team="Engineering", kind="sick", start_on=day(15),
                         end_on=day(4), days=8, reason="Fever", status="pending")
        s.add(r)
    assert asha.get("/api/performance/me").json()["goals"][0]["late"]                          # not approved yet
    with org["svc"].db.session() as s:
        s.get(LeaveRequest, r.id).status = "approved"
    g = asha.get("/api/performance/me").json()["goals"][0]
    assert not g["late"] and g["due_moved_to"] > day(0)


# ================================================================== who sees and decides what
def test_employees_reach_only_their_own_page(org):
    asha, ids = org["asha"], org["ids"]
    assert asha.get("/api/performance/me").json()["person"]["email"] == ASHA
    for path in (f"people/{ids[VIKRAM]}", "team", "count", "hr-desk"):
        assert asha.get("/api/performance/" + path).status_code == 403
    assert asha.put("/api/performance/rules", json=RULES).status_code == 403
    check = {"user_id": ids[ASHA], "what": "Reports", "items": 10, "errors": 0}
    assert asha.post("/api/performance/checks", json=check).status_code == 403
    assert asha.post("/api/performance/messages", json={"text": "Hi", "user_id": ids[VIKRAM]}).status_code == 404
    assert asha.post("/api/performance/promotion", json={"note": "Please", "user_id": ids[VIKRAM]}).status_code == 404
    names = asha.get("/api/performance/people-list").json()
    assert ids[ASHA] not in [p["id"] for p in names] and {"id", "name", "team"} == set(names[0])
    assert TestClient(asha.c.app).get("/api/performance/me").status_code == 401


def test_hr_never_decides_about_themselves(org):
    hr, hr2, me = org["hr"], org["hr2"], org["ids"][ADMIN[0]]
    goal = {"title": "Finish the policy review", "target": 5, "due_on": day(-5), "weight": 2}
    assert hr.post("/api/performance/goals", json={**goal, "user_id": me}).status_code == 409
    gid = ok(hr.post("/api/performance/goals", json=goal))["id"]                               # proposed like anyone else
    assert hr.post(f"/api/performance/goals/{gid}/decision", json={"action": "agree"}).status_code == 409
    assert hr.post("/api/performance/checks", json={"user_id": me, "what": "Reviews", "items": 5, "errors": 0}).status_code == 409
    assert ok(hr.get("/api/performance/count"))["waiting"] == 0 and ok(hr2.get("/api/performance/count"))["waiting"] == 1
    assert not hr.get("/api/performance/me").json()["goals"][0]["can"]["decide"]
    ok(hr2.post(f"/api/performance/goals/{gid}/decision", json={"action": "agree"}))
    with org["svc"].db.session() as s:
        s.get(User, me).grade = "L2"
    pid = ok(hr.post("/api/performance/promotion", json={"note": "I am ready"}))["id"]
    decision = {"status": "approved", "note": "Well earned"}
    assert hr.post(f"/api/performance/promotion/{pid}/decision", json=decision).status_code == 409
    ok(hr2.post(f"/api/performance/promotion/{pid}/decision", json=decision))
    assert hr.get("/api/performance/me").json()["person"]["grade"] == "L3"


def test_questioned_check_is_paused_until_hr_answers(org):
    asha, vikram, hr, uid = org["asha"], org["vikram"], org["hr"], fill(org, ASHA)
    add = {"user_id": uid, "what": "Invoices", "items": 20, "errors": 20}
    assert hr.post("/api/performance/checks", json={**add, "errors": 21}).status_code == 422
    cid = ok(hr.post("/api/performance/checks", json=add))["id"]
    page = lambda: hr.get(f"/api/performance/people/{uid}").json()   # noqa: E731
    mine = asha.get("/api/performance/me").json()
    assert mine["score"] is None and mine["checks"] == [] and mine["trend"] == [] and mine["promotion"]["rules"] == []
    score = lambda: page()["score"]["score"]   # noqa: E731
    assert score() == 85                                                                       # 20 of 40 right: 50 + 15 + 20
    url = f"/api/performance/checks/{cid}"
    assert vikram.post(url + "/question", json={"text": "Why?"}).status_code == 404
    assert hr.post(url + "/answer", json={"text": "No question yet"}).status_code == 409
    ok(asha.post(url + "/question", json={"text": "These were not mine"}))
    assert asha.post(url + "/question", json={"text": "Again"}).status_code == 409
    seen = page()
    check = next(c for c in seen["checks"] if c["id"] == cid)
    assert check["paused"] and not check["can"]["question"] and seen["score"]["score"] == 100
    assert "1 questioned check not counted until HR answers" in seen["score"]["parts"][1]["how"]
    row = next(p for p in hr.get("/api/performance/team").json()["people"] if p["id"] == uid)
    assert row["score"] == 100 and row["accuracy"] == 100
    ok(hr.post(url + "/answer", json={"text": "They were yours", "void": False}))
    assert score() == 85 and not next(c for c in page()["checks"] if c["id"] == cid)["paused"]
    second = ok(hr.post("/api/performance/checks", json=add))["id"]
    ok(asha.post(f"/api/performance/checks/{second}/question", json={"text": "Wrong file"}))
    ok(hr.post(f"/api/performance/checks/{second}/answer", json={"text": "You are right", "void": True}))
    assert score() == 85 and next(c for c in page()["checks"] if c["id"] == second)["void"]


# ================================================================== check-ins, thanks, messages, views
def test_checkins_thanks_and_messages(org):
    asha, vikram, hr, ids = org["asha"], org["vikram"], org["hr"], org["ids"]
    ok(asha.post("/api/performance/checkins", json={"working_on": "The report", "blocked": "Waiting for data"}))
    assert asha.post("/api/performance/thanks", json={"user_id": ids[ASHA], "text": "Me"}).status_code == 409
    ok(vikram.post("/api/performance/thanks", json={"user_id": ids[ASHA], "text": "Thanks Asha Rao and Meera Iyer, PAN ABCDE1234F"}))
    ok(asha.post("/api/performance/messages", json={"text": "Can we talk?"}))
    ok(hr.post("/api/performance/messages", json={"text": "Yes, today", "user_id": ids[ASHA]}))
    page = asha.get("/api/performance/me").json()
    assert page["now"]["blocked"] == "Waiting for data"
    assert page["thanks"][0] == {"from": "Vikram Shetty", "at": page["thanks"][0]["at"],
                                 "text": "Thanks Asha Rao and Meera Iyer, PAN [PAN removed]"}
    assert [(m["hr"], m["mine"]) for m in page["messages"]] == [(False, True), (True, False)]
    assert vikram.get("/api/performance/me").json()["messages"] == []


def test_opening_a_page_is_listed_once_a_day(org):
    asha, hr, hr2, uid = org["asha"], org["hr"], org["hr2"], org["ids"][ASHA]
    for _ in range(3):
        page = ok(hr.get(f"/api/performance/people/{uid}"))
    assert page["hr"] and not page["own"]
    ok(hr2.get(f"/api/performance/people/{uid}"))
    assert len(asha.get("/api/performance/me").json()["viewed"]) == 2
    with org["svc"].db.session() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "performance.viewed")) == 2
        s.scalars(select(PerfNote).where(PerfNote.kind == "view")).first().day = day(1)          # yesterday
    ok(hr.get(f"/api/performance/people/{uid}"))
    assert len(asha.get("/api/performance/me").json()["viewed"]) == 3
    own = ok(hr.get(f"/api/performance/people/{org['ids'][ADMIN[0]]}"))
    assert own["own"] and own["viewed"] == []
    assert hr.get("/api/performance/people/99999").status_code == 404


# ================================================================== promotion
def test_promotion_changes_the_grade_and_the_limits_once(org):
    asha, hr, hr2, uid = org["asha"], org["hr"], org["hr2"], fill(org, ASHA, months=8)
    before = asha.get("/api/entitlements").json()
    promo = hr.get(f"/api/performance/people/{uid}").json()["promotion"]
    assert promo["ready"] and promo["next_grade"] == "L3" and [r["have"] for r in promo["rules"][:2]] == [100, 100]
    assert asha.post("/api/performance/promotion", json={"note": "Please", "to_grade": "L6"}).status_code == 422
    pid = ok(asha.post("/api/performance/promotion", json={"note": "I led two launches"}))["id"]
    assert hr.post("/api/performance/promotion", json={"note": "Me too", "user_id": uid}).status_code == 409
    url = f"/api/performance/promotion/{pid}/decision"
    assert asha.post(url, json={"status": "approved", "note": "Yes"}).status_code == 403
    assert hr.post(url, json={"status": "approved", "note": ""}).status_code == 422
    with ThreadPoolExecutor(2) as pool:                                                          # both press at once
        codes = list(pool.map(lambda api: api.post(url, json={"status": "approved", "note": "Well earned"}).status_code, (hr, hr2)))
    assert sorted(codes) == [200, 409]
    after = asha.get("/api/entitlements").json()
    preview = hr.get("/api/admin/entitlements", params={"grade": "L3", "city": before["city"]}).json()["groups"]
    assert (before["grade"], after["grade"]) == ("L2", "L3")
    assert after["groups"] == preview and after["groups"] != before["groups"]
    promo = hr.get(f"/api/performance/people/{uid}").json()["promotion"]
    assert promo["open"] is None and promo["history"][0]["status"] == "approved" and not promo["ready"]
    assert next(r for r in promo["rules"] if r["key"] == "months")["have"] == 0                  # counts from the promotion
    with org["svc"].db.session() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "performance.promotion_approved")) == 1


def test_promotion_is_not_applied_over_a_changed_grade_and_can_be_rejected(org):
    asha, hr, uid = org["asha"], org["hr"], org["ids"][ASHA]
    pid = ok(hr.post("/api/performance/promotion", json={"note": "Strong year", "user_id": uid, "to_grade": "L4"}))["id"]
    with org["svc"].db.session() as s:
        s.get(User, uid).grade = "L5"
    url = f"/api/performance/promotion/{pid}/decision"
    assert hr.post(url, json={"status": "approved", "note": "Yes"}).status_code == 409
    assert asha.get("/api/performance/me").json()["promotion"]["open"]["id"] == pid               # nothing half done
    ok(hr.post(url, json={"status": "rejected", "note": "Grade already changed"}))
    page = asha.get("/api/performance/me").json()
    assert page["person"]["grade"] == "L5" and page["promotion"]["history"][0]["note"] == "Grade already changed"


# ================================================================== HR's view
def test_team_and_count(org):
    hr, ids = org["hr"], org["ids"]
    fill(org, ASHA)
    fill(org, VIKRAM, goals=1, items=0)
    with org["svc"].db.session() as s:
        s.add(PerfGoal(user_id=ids[VIKRAM], title="Late one", target=1, weight=1, due_on=day(100), status="open",
                       created_at=utcnow() - timedelta(days=120)))
    ok(org["vikram"].post("/api/performance/checkins", json={"working_on": "Quotes", "blocked": "No price list"}))
    ok(org["asha"].post("/api/performance/goals", json={"title": "New goal", "target": 1, "due_on": day(-3), "weight": 1}))
    statements = []
    engine = org["svc"].db.engine
    event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    out = ok(hr.get("/api/performance/team"))
    first = len(statements)
    people = {p["id"]: p for p in out["people"]}
    asha, vikram = people[ids[ASHA]], people[ids[VIKRAM]]
    assert asha["score"] == 100 and asha["promotion_ready"] and asha["goals_done"] == 3
    assert asha["attention"] == ["No check-in for 14 days", "No thanks or message from HR for 60 days",
                                 "Meets the promotion rules, no request open"]
    assert vikram["score"] is None and vikram["overdue"] == 1 and vikram["now"]["blocked"] == "No price list"
    assert vikram["attention"][:2] == ["1 goal past the due date", "Blocked in the latest check-in"]
    assert people[ids[MEERA]]["attention"] == []                                                  # joined today
    assert ids[ADMIN[0]] not in people
    assert out["waiting"] == {"goals": 1, "questions": 0, "promotions": 0} and not out["fairness"]["enough"]
    assert ok(hr.get("/api/performance/count")) == {"waiting": 1}
    page = hr.get(f"/api/performance/people/{asha['id']}").json()["score"]
    assert (page["score"], page["low"], page["high"]) == (asha["score"], asha["low"], asha["high"])
    with org["svc"].db.session() as s:
        s.add_all([User(email=f"p{i}@example.com", name=f"Person {i}", department="Sales") for i in range(30)])
    statements.clear()
    assert len(ok(hr.get("/api/performance/team"))["people"]) == 33
    assert len(statements) <= first                                                               # no query per person


def test_rules_can_be_changed_by_hr(org):
    asha, hr = org["asha"], org["hr"]
    uid = fill(org, ASHA, goals=1, items=5)
    seen = lambda: hr.get(f"/api/performance/people/{uid}").json()   # noqa: E731
    assert ok(asha.get("/api/performance/rules")) == RULES
    assert seen()["score"]["score"] is None
    new = {"window_days": 60, "min_goals": 1, "min_items": 5, "promotion": {"min_score": 80, "min_accuracy": 90, "min_months": 12}}
    assert ok(hr.put("/api/performance/rules", json=new)) == new
    assert hr.put("/api/performance/rules", json={**new, "min_goals": 0}).status_code == 422
    page = seen()
    assert page["window_days"] == 60 and page["score"]["score"] == 100 and page["promotion"]["rules"][2]["need"] == 12


def test_hr_desk_shows_answer_times_for_hr_as_a_whole(org):
    hr, uid, now = org["hr"], org["ids"][ASHA], utcnow()
    assert all(r["answered"] == 0 and r["median_hours"] is None and r["within_2_days"] is None and r["oldest_waiting_days"] is None
               for r in ok(hr.get("/api/performance/hr-desk"))["rows"])
    ago = lambda **kw: now - timedelta(**kw)   # noqa: E731
    leave = {"user_id": uid, "employee": ASHA, "name": "Asha Rao", "team": "Engineering", "kind": "sick", "start_on": day(1),
             "end_on": day(1), "days": 1, "reason": "Fever"}
    bill = {"user_id": uid, "employee": ASHA, "team": "Engineering", "spent_on": day(9), "category": "meals", "paise": 100,
            "check": "", "version": "v1", "mime": "image/png", "receipt": b"x"}
    with org["svc"].db.session() as s:
        for hours in (10, 20, 72):
            s.add(LeaveRequest(**leave, status="approved", requested_at=ago(days=10), decided_at=ago(days=10) + timedelta(hours=hours)))
        s.add(LeaveRequest(**leave, status="rejected", requested_at=ago(days=200), decided_at=ago(days=199)))    # too old
        s.add(LeaveRequest(**leave, status="cancelled", requested_at=ago(days=3)))
        s.add(LeaveRequest(**leave, status="pending", requested_at=ago(days=4, hours=2)))
        s.add(ExpenseBill(**bill, digest="a", status="approved", submitted_at=ago(days=5), decided_at=ago(days=4)))
        s.add(PerfCheck(user_id=uid, what="Reports", items=5, errors=1, checked_by=ADMIN[0], checked_on=day(3), question="Why?",
                        questioned_at=ago(days=2, hours=1)))
    gid = ok(hr.post("/api/performance/goals", json={"title": "One goal", "target": 1, "due_on": day(-3), "weight": 1, "user_id": uid}))["id"]
    for action in ("return", "confirm"):                          # a returned goal is an answer too, and is not forgotten
        ok(org["asha"].post(f"/api/performance/goals/{gid}/send"))
        ok(hr.post(f"/api/performance/goals/{gid}/decision", json={"action": action, "note": "Seen"}))
    out = ok(hr.get("/api/performance/hr-desk"))
    rows = {r["key"]: r for r in out["rows"]}
    assert out["days"] == 90 and list(rows) == ["leave", "claims", "goals", "questions"]
    assert rows["leave"] == {"key": "leave", "label": "Leave requests", "answered": 3, "median_hours": 20.0, "within_2_days": 67,
                             "waiting": 1, "oldest_waiting_days": 4}
    assert rows["claims"]["answered"] == 1 and rows["claims"]["median_hours"] is None and rows["claims"]["within_2_days"] == 100
    assert rows["goals"]["answered"] == 2 and rows["goals"]["waiting"] == 0
    assert rows["questions"]["answered"] == 0 and rows["questions"]["waiting"] == 1 and rows["questions"]["oldest_waiting_days"] == 2
    assert "example.com" not in str(out)


# ================================================================== export and sample data
def test_export_contains_everything_about_the_person(org):
    asha, vikram, hr, uid = org["asha"], org["vikram"], org["hr"], fill(org, ASHA)
    ok(asha.post("/api/performance/checkins", json={"working_on": "The report"}))
    ok(vikram.post("/api/performance/thanks", json={"user_id": uid, "text": "Great help"}))
    ok(hr.post("/api/performance/messages", json={"text": "Well done", "user_id": uid}))
    ok(asha.post("/api/performance/promotion", json={"note": "Ready"}))
    ok(hr.get(f"/api/performance/people/{uid}"))
    data = asha.get("/api/me/export").json()["performance"]
    assert len(data["goals"]) == 3 and data["checks"][0]["items"] == 20 and data["checkins"][0]["text"] == "The report"
    assert data["thanks_received"][0]["from"] == "Vikram Shetty" and data["messages"][0]["text"] == "Well done"
    assert len(data["page_opened_by_hr"]) == 1 and data["promotions"][0]["to_grade"] == "L3"
    other = vikram.get("/api/me/export").json()["performance"]
    assert other["goals"] == [] and other["thanks_given"][0]["text"] == "Great help"


def test_demo_data_fills_the_page_once_and_never_in_production(org, monkeypatch, capsys):
    svc = org["svc"]
    monkeypatch.setattr(cli, "_services", lambda: svc)
    monkeypatch.setattr(svc, "shutdown", lambda: None)
    monkeypatch.setattr(svc.settings, "app_env", "production")
    assert svc.settings.is_production and cli.main(["demo-performance"]) == 1
    monkeypatch.setattr(svc.settings, "app_env", "development")
    assert cli.main(["demo-performance"]) == 0 and "SAMPLE" in capsys.readouterr().out
    assert cli.main(["demo-performance"]) == 1 and "Refused" in capsys.readouterr().out
    out = ok(org["hr"].get("/api/performance/team"))
    people = {p["name"]: p for p in out["people"]}
    asha, vikram, meera = people["Asha Rao"], people["Vikram Shetty"], people["Meera Iyer"]
    print({n: (p["low"], p["score"], p["high"], p["accuracy"], p["attention"]) for n, p in people.items()}, out["waiting"])
    assert asha["score"] > vikram["score"] > 0 and asha["promotion_open"]
    assert vikram["overdue"] == 1 and vikram["now"]["blocked"] and meera["score"] is None
    assert out["waiting"] == {"goals": 1, "questions": 1, "promotions": 1}
    page = org["hr"].get(f"/api/performance/people/{asha['id']}").json()
    print(page["trend"], page["score"]["forecast"])
    assert sum(t["score"] is not None for t in page["trend"]) >= 5 and page["score"]["score"] == asha["score"]
    with svc.db.session() as s:
        assert s.scalar(select(func.count(Promotion.id))) == 2
        assert set(s.scalars(select(PerfGoal.user_id))) == {org["ids"][e] for e in (ASHA, VIKRAM, MEERA)}
        assert all(isinstance(g.created_at, datetime) and g.created_at <= utcnow() for g in s.scalars(select(PerfGoal)))


def test_sending_a_late_goal_does_not_raise_the_score():
    done = [perf.Goal("done", 100, 3, "2026-12-01", "2026-12-01") for _ in range(3)]
    checks = [perf.Check("2026-12-02", 100, 0)]

    def score(status, sent_on):
        late = [perf.Goal(status, 0, 5, "2026-12-10", sent_on)] * 3
        return perf.measure(done + late, checks, "2026-12-30", perf.DEFAULT_RULES)["score"]
    assert score("sent", "2026-12-30") == score("open", None) == 90
    assert score("sent", "2026-12-10") == 100                       # sent in time: waiting for HR costs nothing


def test_extra_days_skip_leave_that_runs_past_the_due_date():
    # Three working days of leave fall on or before 18 November; the person is back on Monday the 30th.
    assert perf.move_due("2026-11-02", "2026-11-18", [("2026-11-16", "2026-11-27")]) == "2026-12-02"


def test_hr_cannot_change_their_own_grade(admin_api):
    me = admin_api.get("/api/auth/me").json()
    me = me.get("user") or me
    path = f"/api/admin/users/{me['id']}"
    grades = [g for g in ("L2", "L4") if g != me.get("grade")]
    if not me.get("grade"):
        assert admin_api.patch(path, json={"grade": grades.pop()}).status_code == 200          # filling it in once is setup
    r = admin_api.patch(path, json={"grade": grades[0]})
    assert r.status_code == 409 and "your own grade" in r.json()["detail"]
    csv = f"Email,Name,Grade\n{me['email']},HR,{grades[0]}\n"
    r = admin_api.post("/api/admin/users/import", files={"file": ("list.csv", csv, "text/csv")})
    assert r.json()["updated"] == 0 and "own grade" in r.json()["errors"][0]
