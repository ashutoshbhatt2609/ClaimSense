"""Which clauses changed: shown to HR before publishing, and to employees afterwards."""
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import select

from claimsense.db import utcnow
from claimsense.kb import changes
from claimsense.models import AuditLog, ClauseRow


def clause(ident, body, title="Hotel stay", **kw):
    return {"id": ident, "title": title, "body": body, "grades": ["B1"], "tiers": ["tier1"], "claims": ["hotel"], "supersedes": [],
            "effective_from": None, **kw}


def kinds(found):
    return {c["id"]: c["kind"] for c in found}


def test_word_diff_rebuilds_both_texts():
    old, new = "The cap is INR 3500 per night in all cities.", "The cap is INR 4200 per night in all cities."
    parts = changes.word_diff(old, new)
    assert "".join(p["text"] for p in parts if p["is"] != "removed") == new
    assert "".join(p["text"] for p in parts if p["is"] != "added") == old
    assert {"text": "4200", "is": "added"} in parts and {"text": "3500", "is": "removed"} in parts
    rewritten = changes.word_diff("Keep the bill for a year", "Send the photo for one month")
    assert [p["is"] for p in rewritten] == ["removed", "added"]                        # not word by word



def test_brief_shows_the_first_change_with_a_few_words_around_it():
    old, new = "The cap for hotels is INR 3500 per night in all cities.", "The cap for hotels is INR 4200 per night in all cities."
    assert changes.brief(changes.word_diff(old, new)) == {"now": "The cap for hotels is INR 4200 per night in all cities.",
                                                          "old": "The cap for hotels is INR 3500 per night in all cities."}
    assert changes.brief([]) == {"now": "", "old": ""}
    assert changes.brief(changes.word_diff("Keep the bill.", "Keep the bill. Send it by Friday now, please."))["old"] == ""


P = {"grades": ["B1", "B2"], "tiers": ["tier1"]}


def compare(old, new, a=P, b=P):
    return changes.compare(old, new, a, b)


def test_new_changed_removed_and_renumbered():
    old = [clause("T-1", "Cap 3500 a night"), clause("T-2", "Taxi", title="Taxi"), clause("T-3", "Gym", title="Gym")]
    new = [clause("T-1", "Cap  4200 a night"), clause("T9-2", "Taxi", title="Taxi"), clause("T-4", "Meals", title="Meals")]
    found = compare(old, new)
    assert kinds(found) == {"T-1": "changed", "T-4": "new", "T-3": "removed"}          # a new number alone is no change
    assert found[0]["what"] == ["Wording"] and found[0]["was"] == "Cap 3500 a night"
    assert compare(old, old) == []
    other = compare(old[:1], [clause("T-1", "Cap 3500 a night", grades=["B1", "B2"])])
    assert other[0]["what"] == ["Grades"] and other[0]["was"] is None


def test_a_section_added_at_the_top_moves_nothing():
    names = ["Scope", "Hotel", "Taxi", "Laundry"]
    old = [clause(f"G-{i}", f"About {n}", title=n) for i, n in enumerate(names, 1)]
    new = [clause(f"G-{i}", f"About {n}", title=n) for i, n in enumerate(["Gym", *names], 1)]
    assert kinds(compare(old, new)) == {"G-1": "new"}


def test_a_new_grade_changes_no_clause_that_is_for_everyone():
    more = P | {"grades": ["B1", "B2", "B9"]}
    assert compare([clause("T-1", "x", grades=["B1", "B2"])], [clause("T-1", "x", grades=["B1", "B2", "B9"])], P, more) == []


def live(*states):
    """(days ago, clauses) for each version employees were served; the same list means the same version."""
    seen = {}
    return [(utcnow() - timedelta(days=d), seen.setdefault(id(c), SimpleNamespace(clauses=c, params=P))) for d, c in states]


def test_what_employees_see():
    taxi, taxi2 = clause("T-2", "Taxi up to 10", title="Taxi"), clause("T-2", "Taxi up to 20", title="Taxi")
    a, b = [clause("T-1", "Cap 1 a night"), taxi], [clause("T-1", "Cap 2 a night"), taxi]
    c = [clause("T-1", "Cap 2 a night"), taxi2]
    got = changes.recent(live((60, a), (5, b), (1, c)))
    assert kinds(got.values()) == {"T-1": "changed", "T-2": "changed"} and got["T-1"]["on"] < got["T-2"]["on"]
    assert got["T-1"]["was"] == "Cap 1 a night"
    assert set(changes.recent(live((45, b), (1, c)))) == {"T-2"}
    assert changes.recent(live((3, a))) == {} and changes.recent([]) == {}
    assert changes.recent(live((60, a), (5, b), (1, a))) == {}                          # changed and changed back
    typo = [*a, clause("T-3", "Meals up to 5", title="Meals")], [*a, clause("T-3", "Meals up to 50", title="Meals")]
    assert changes.recent(live((60, a), (5, typo[0]), (1, typo[1])))["T-3"]["kind"] == "new"

    sample = [clause("T-1", "Something else entirely", title="Sample"), clause("S-9", "q", title="Other")]
    assert changes.recent(live((3, sample), (2, a))) == {}                              # a different policy, not an update
    assert set(changes.recent(live((3, sample), (2, a), (1, b)))) == {"T-1"}


def test_marks_go_after_a_month_without_a_restart():
    got = changes.recent(live((20, [clause("T-1", "Cap 1 a night")]), (10, [clause("T-1", "Cap 2 a night")])))
    assert changes.fresh(got) and not changes.fresh(got, utcnow() + timedelta(days=21))


def test_a_rollback_is_part_of_the_history(app, admin_api, employee_api):
    svc = app.state.services
    first = admin_api.get("/api/admin/kb").json()["active"]["id"]
    live_id = svc.kb.current().clauses[0].id
    with svc.db.session() as s:
        s.scalars(select(ClauseRow).where(ClauseRow.key == live_id)).first().body += " A sentence nobody wanted."
    assert admin_api.post("/api/admin/kb/publish", json={"note": ""}).status_code == 200
    assert live_id in svc.kb.current().updates
    assert admin_api.post(f"/api/admin/kb/versions/{first}/activate").status_code == 200
    assert svc.kb.current().updates == {}                                               # employees are back where they were


def test_hr_then_employees_see_the_change(app, admin_api, employee_api):
    svc, admin, employee = app.state.services, admin_api, employee_api
    assert admin.get("/api/admin/kb").json()["draft"]["changes"] == []
    live = svc.kb.current().clauses[0]
    with svc.db.session() as s:
        row = s.scalars(select(ClauseRow).where(ClauseRow.key == live.id)).first()
        row.body += " Keep the original bill for ninety days."
        doc = row.document_id
    assert kinds(admin.get("/api/admin/kb").json()["draft"]["changes"]) == {live.id: "changed"}
    assert any("ninety" in p["text"] for p in admin.get("/api/admin/kb/changes").json()[0]["diff"])
    assert employee.get("/api/admin/kb/changes").status_code == 403
    shown = next(c for c in admin.get(f"/api/admin/documents/{doc}").json()["clause_list"] if c["key"] == live.id)
    assert shown["change"]["kind"] == "changed" and shown["updated"] is None
    assert employee.get(f"/api/clauses/{live.id}").json()["updated"] is None            # nothing until HR publishes

    assert admin.post("/api/admin/kb/publish", json={"note": ""}).status_code == 200
    got = employee.get(f"/api/clauses/{live.id}").json()["updated"]
    assert got["kind"] == "changed" and any("ninety" in p["text"] and p["is"] == "added" for p in got["diff"])
    assert live.id in [u["id"] for u in employee.get("/api/home").json()["updates"]] or not live.matches("L2", None)
    svc.kb.refresh(force=True)                                                         # another server, or a restart
    assert live.id in svc.kb.current().updates
    with svc.db.session() as s:
        assert s.scalars(select(AuditLog).where(AuditLog.action == "kb.publish").order_by(AuditLog.id.desc())).first().detail["changed"] == [live.id]


def test_brief_starts_at_the_sentence_and_marks_a_cut():
    was = "This policy says how to claim. It covers every full-time employee of the company. Ask HR if unsure."
    got = changes.brief(changes.word_diff(was, was.replace("full-time", "permanent")))
    assert got == {"now": "It covers every permanent employee of the company.", "old": "It covers every full-time employee of the company."}
    long = " ".join(f"w{i}" for i in range(20))
    assert changes.brief(changes.word_diff(f"{long} old {long}", f"{long} new {long}"))["now"] == "… w14 w15 w16 w17 w18 w19 new w0 w1 w2 w3 w4 w5 …"
    two = changes.word_diff("Your manager must approve every single claim that is over the 500 limit.", "HR must approve every single claim that is over the 900 limit.")
    assert changes.brief(two)["now"] == "HR must approve every single claim that is over the …"
