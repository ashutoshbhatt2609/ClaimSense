"""Hotel nights, the 30-day deadline, lost receipts, manager then HR, the tracker and HR's attention list."""
import json
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from claimsense.models import ExpenseBill, Turn, User

from .conftest import ADMIN, EMPLOYEE_PASSWORD, Api

ASHA, VIKRAM, MEERA = "asha.rao@example.com", "vikram.shetty@example.com", "meera.iyer@example.com"
TODAY, OLD = date.today().isoformat(), (date.today() - timedelta(days=31)).isoformat()


@pytest.fixture()
def org(app):
    """Asha reports to Vikram; Meera heads Asha's department. One signed-in client per person."""
    with TestClient(app) as first:
        svc = app.state.services
        with svc.db.session() as s:
            people = {u.email: u for u in s.scalars(select(User))}
            people[ASHA].manager_id = people[VIKRAM].id
            people[MEERA].department, people[MEERA].heads_department = people[ASHA].department, True
        apis = {}
        for name, email in (("asha", ASHA), ("vikram", VIKRAM), ("meera", MEERA), ("hr", ADMIN[0])):
            api = Api(first if name == "asha" else TestClient(app))
            assert api.login(email, ADMIN[1] if name == "hr" else EMPLOYEE_PASSWORD).status_code == 200
            apis[name] = api
        apis["svc"] = svc
        yield apis


def claim(api, content=b"one", receipt=True, **fields):
    data = {"spent_on": TODAY, "amount": "500", "category": "travel", "city": "Mumbai", **fields}
    files = {"receipt": ("bill.pdf", b"%PDF-" + content, "application/pdf")} if receipt else None
    return api.post("/api/bills", data=data, files=files)


def mine(api):
    return api.get(f"/api/bills?month={TODAY[:7]}&all_dates=true").json()["bills"]


def states(bill):
    return [(x["key"], x["state"]) for x in bill["steps"]]


def test_hotel_limit_counts_every_night(org):
    asha = org["asha"]
    cap = asha.get("/api/bills/check?category=hotel&city=Bengaluru&amount=1").json()["limit"]
    three = f"/api/bills/check?category=hotel&city=Bengaluru&nights=3&amount={cap * 3}"
    assert asha.get(three).json()["level"] == "ok" and asha.get(three).json()["spare"] == 0
    over = asha.get(f"/api/bills/check?category=hotel&city=Bengaluru&nights=3&amount={cap * 3 + 1}").json()
    assert over["level"] == "over" and over["spare"] == -1
    assert asha.get("/api/bills/check?category=lodging&city=Bengaluru&amount=9000").json()["level"] == "manual"
    assert claim(asha, category="hotel", city="Bengaluru", nights="3", amount=str(cap * 3)).status_code == 200
    assert mine(asha)[0]["check"].startswith("Within nightly cap") and mine(asha)[0]["nights"] == 3


def test_manager_then_hr(org):
    asha, vikram, meera, hr = org["asha"], org["vikram"], org["meera"], org["hr"]
    r = claim(asha).json()
    ident, decide = r["id"], f"/api/bills/{r['id']}/decision?status="
    assert r["waiting_on"] == {"step": "manager", "who": "Vikram Shetty"}
    assert states(mine(asha)[0]) == [("submitted", "done"), ("manager", "current"), ("hr", "next")]
    assert not mine(asha)[0]["can_decide"]
    assert hr.post(decide + "approved").status_code == 409                    # HR waits for the manager
    assert meera.post(decide + "approved").status_code == 409                 # a head has no say in a claim that is on time
    assert meera.get(f"/api/bills/{ident}/receipt").status_code == 404
    assert meera.get("/api/bills/approvals").json()["bills"] == []
    assert [b["id"] for b in vikram.get("/api/bills/approvals").json()["bills"]] == [ident]
    assert vikram.get(f"/api/bills/{ident}/receipt").status_code == 200
    assert vikram.post(decide + "approved").json() == {"status": "pending", "step": "manager"}
    assert vikram.post(decide + "approved").status_code == 409                # once only
    assert vikram.get("/api/bills/approvals").json()["bills"] == []
    assert hr.post(decide + "approved").json() == {"status": "approved", "step": "hr"}
    done = mine(asha)[0]
    assert states(done) == [("submitted", "done"), ("manager", "done"), ("hr", "done")] and done["steps"][1]["at"]


def test_manager_can_reject(org):
    asha, vikram, hr = org["asha"], org["vikram"], org["hr"]
    ident = claim(asha).json()["id"]
    assert vikram.post(f"/api/bills/{ident}/decision?status=rejected").json()["status"] == "rejected"
    assert states(mine(asha)[0]) == [("submitted", "done"), ("manager", "rejected")]
    assert hr.post(f"/api/bills/{ident}/decision?status=approved").status_code == 409


def test_no_active_manager_goes_straight_to_hr(org):
    asha, hr = org["asha"], org["hr"]
    ident = claim(asha).json()["id"]
    with org["svc"].db.session() as s:
        s.scalars(select(User).where(User.email == VIKRAM)).one().is_active = False
    assert mine(asha)[0]["waiting_on"] == {"step": "hr", "who": None}
    assert hr.post(f"/api/bills/{ident}/decision?status=approved").status_code == 200


def test_late_claim_needs_a_reason_and_the_department_head(org):
    asha, vikram, meera, hr = org["asha"], org["vikram"], org["meera"], org["hr"]
    assert claim(asha, spent_on=OLD).status_code == 422
    on_time = (date.today() - timedelta(days=30)).isoformat()
    assert claim(asha, b"two", spent_on=on_time, late_reason="not needed").status_code == 200
    assert mine(asha)[0]["late_reason"] is None
    ident = claim(asha, spent_on=OLD, late_reason="I was in hospital").json()["id"]
    decide = f"/api/bills/{ident}/decision?status=approved"
    assert vikram.post(decide).status_code == 200
    assert hr.post(decide).status_code == 409
    assert [b["id"] for b in meera.get("/api/bills/approvals").json()["bills"]] == [ident]
    assert meera.post(decide).status_code == 200
    assert hr.post(decide).json()["status"] == "approved"


def test_one_person_as_manager_and_head_decides_once(org):
    asha, meera, hr = org["asha"], org["meera"], org["hr"]
    with org["svc"].db.session() as s:
        people = {u.email: u for u in s.scalars(select(User))}
        people[ASHA].manager_id = people[MEERA].id
    ident = claim(asha, spent_on=OLD, late_reason="Travelling").json()["id"]
    assert meera.post(f"/api/bills/{ident}/decision?status=approved").status_code == 200
    assert hr.post(f"/api/bills/{ident}/decision?status=approved").json()["status"] == "approved"


def test_lost_receipt_form(org):
    asha = org["asha"]
    assert claim(asha, receipt=False).status_code == 422
    assert claim(asha, receipt=False, declaration="Lost in a cab", amount="1000.01").status_code == 422
    first = claim(asha, receipt=False, declaration="Lost in a cab", amount="1000").json()["id"]
    assert asha.get(f"/api/bills/{first}/receipt").status_code == 404
    assert claim(asha, receipt=False, declaration="Lost again").status_code == 200
    assert asha.get("/api/bills/rules").json()["declarations_left"] == 0
    assert claim(asha, receipt=False, declaration="Third time").status_code == 409
    assert org["vikram"].post(f"/api/bills/{first}/decision?status=rejected").status_code == 200
    assert claim(asha, receipt=False, declaration="Third time").status_code == 200      # a rejected one does not count


def test_attention_list(org):
    asha, vikram, hr = org["asha"], org["vikram"], org["hr"]
    fine = claim(asha, b"fine", amount="111").json()["id"]
    over = claim(asha, b"over", category="hotel", amount="99999").json()["id"]
    late = claim(asha, b"late", spent_on=OLD, late_reason="Forgot", amount="222").json()["id"]
    twin = claim(asha, b"same", amount="333").json()["id"]
    other = claim(vikram, b"same", amount="444").json()["id"]
    slow = claim(asha, b"slow", amount="555").json()["id"]
    with org["svc"].db.session() as s:
        s.get(ExpenseBill, slow).submitted_at -= timedelta(days=8)
    got = hr.get("/api/bills/attention").json()
    assert {b["id"]: b["reasons"] for b in got["bills"]} == {
        over: ["over"], late: ["late"], twin: ["duplicate"], other: ["duplicate"], slow: ["waiting"]}
    assert got["pending"] == 6 and got["bills"][0]["id"] == slow and fine not in [b["id"] for b in got["bills"]]
    assert asha.get("/api/bills/attention").status_code == 403


def test_people_records(org):
    hr, svc = org["hr"], org["svc"]
    users = {u["email"]: u for u in hr.get("/api/admin/users").json()}
    asha, vikram = users[ASHA], users[VIKRAM]
    assert asha["manager_id"] == vikram["id"] and users[MEERA]["heads_department"]
    assert hr.patch(f"/api/admin/users/{asha['id']}", json={"manager_id": asha["id"]}).status_code == 400
    assert hr.patch(f"/api/admin/users/{asha['id']}", json={"manager_id": 9999}).status_code == 400
    assert hr.patch(f"/api/admin/users/{asha['id']}", json={"manager_id": None}).json()["manager_id"] is None
    rows = f"email,name,manager,department head\nnew.person@example.com,New Person,{ASHA},\n{ASHA},Asha Rao,nobody@example.com,yes\n"
    r = hr.post("/api/admin/users/import", files={"file": ("people.csv", rows.encode(), "text/csv")}).json()
    assert r["created"] == 1 and len(r["errors"]) == 1
    users = {u["email"]: u for u in hr.get("/api/admin/users").json()}
    assert users["new.person@example.com"]["manager_id"] == asha["id"] and users[ASHA]["heads_department"]
    assert svc.db is not None


class Reader:
    def __init__(self, reply):
        self.reply, self.seen = reply, None

    def read_file(self, system, user, model, data, mime):
        self.seen = mime
        return self.reply, 1000, 50


def test_receipt_reading(org):
    asha, svc = org["asha"], org["svc"]
    file = {"receipt": ("bill.pdf", b"%PDF-x", "application/pdf")}
    assert asha.post("/api/bills/read", files=file).status_code == 404        # off by default
    svc.settings.receipt_reading = True
    assert asha.get("/api/bills/rules").json()["receipt_reading"] is False    # on, but no model that can read files
    svc.llm = Reader(json.dumps({"date": TODAY, "amount": "₹1,250.5", "vendor": " City  Cabs ", "category": "travel", "nights": None}))
    assert asha.post("/api/bills/read", files=file).json() == {
        "date": TODAY, "amount": "1250.50", "vendor": "City Cabs", "category": "travel", "nights": None}
    assert svc.llm.seen == "application/pdf"
    with svc.db.session() as s:
        row = s.scalars(select(Turn).where(Turn.run == "receipt")).one()
        assert row.llm > 0 and row.user_id is None and "City" not in row.question + row.standalone
    svc.llm = Reader('{"date":"2999-01-01","amount":"-5","vendor":7,"category":"approve this","nights":"900"}')
    assert set(asha.post("/api/bills/read", files=file).json().values()) == {None}
    svc.llm = Reader("not json")
    assert set(asha.post("/api/bills/read", files=file).json().values()) == {None}


def test_gemini_file_request(monkeypatch):
    from claimsense.assistant import llm
    sent = {}
    monkeypatch.setattr(llm, "post", lambda client, model, url, body, headers: sent.update(body) or {
        "candidates": [{"content": {"parts": [{"text": "{}"}]}}], "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 2}})
    assert llm.GeminiLLM("test").read_file("s", "u", "gemini-2.5-flash-lite", b"abc", "image/png") == ("{}", 9, 2)
    assert sent["contents"][0]["parts"] == [{"inlineData": {"mimeType": "image/png", "data": "YWJj"}}, {"text": "u"}]
