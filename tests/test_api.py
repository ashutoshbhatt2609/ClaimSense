"""HTTP API: authentication, roles, CSRF, the HR document workflow, employee management and the employee portal."""
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from .conftest import ADMIN, EMPLOYEE_PASSWORD, Api

NEW_POLICY = b"""Wellness Policy

1. Gym Membership
Employees in all grades may claim a gym membership up to Rs. 1,500 per month. The receipt must be attached.
"""


def test_pages_redirect_by_role(client, admin_api):
    assert client.get("/login").status_code == 200
    assert client.get("/admin", follow_redirects=False).status_code == 200      # admin_api signed this client in
    fresh = TestClient(client.app)
    assert "What happens to a claim" in client.get("/welcome").text
    landing = fresh.get("/", follow_redirects=False)
    assert landing.status_code == 200 and "What happens to a claim" in landing.text
    assert client.get("/", follow_redirects=False).headers["location"] == "/admin"
    r = fresh.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


def test_login_logout_and_session(client):
    api = Api(client)
    assert api.login(ADMIN[0], "wrong-password-1").status_code == 401
    r = api.login(*ADMIN)
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin"
    assert "httponly" in r.headers["set-cookie"].lower()
    assert api.get("/api/auth/me").json()["user"]["email"] == ADMIN[0]
    assert api.post("/api/auth/logout").status_code == 200
    assert api.get("/api/auth/me").status_code == 401


def test_account_locks_after_repeated_failures(client):
    api = Api(client)
    for _ in range(5):
        assert api.login("asha.rao@example.com", "not-the-password-9").status_code == 401
    r = api.login("asha.rao@example.com", EMPLOYEE_PASSWORD)
    assert r.status_code == 429 and "locked" in r.json()["detail"]


def test_csrf_token_required_for_changes(admin_api):
    r = admin_api.c.post("/api/admin/kb/publish", json={})                 # no X-CSRF-Token header
    assert r.status_code == 403 and "CSRF" in r.json()["detail"]


def test_employee_cannot_use_admin_api(employee_api):
    assert employee_api.get("/api/admin/documents").status_code == 403
    assert employee_api.get("/api/admin/stats").status_code == 403
    assert employee_api.get("/admin", follow_redirects=False).headers["location"] == "/app"


def test_employee_chat_uses_profile_from_hr_records(employee_api):
    # Asha is L2 in Bengaluru (Tier-1): no clarifying question, and the Tier-1 amendment applies
    r = employee_api.post("/api/chat", json={"message": "Can I claim a cab to a client site?"})
    body = r.json()
    assert r.status_code == 200 and body["type"] == "answer" and body["citations"][0]["id"] == "AMD-2026-01"
    assert "cost_inr" not in body and "model" not in body                    # internals stay with HR
    follow = employee_api.post("/api/chat", json={"message": "And if I lose the receipt?",
                                                  "conversation_id": body["conversation_id"]}).json()
    assert follow["citations"][0]["id"] == "EXP-1.3"
    convs = employee_api.get("/api/conversations").json()
    assert len(convs) == 1
    msgs = employee_api.get(f"/api/conversations/{body['conversation_id']}").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    assert employee_api.post(f"/api/messages/{msgs[1]['id']}/feedback", json={"helpful": True}).status_code == 200


def test_pii_is_masked_before_processing(employee_api):
    r = employee_api.post("/api/chat", json={"message": "My PAN is ABCDE1234F and phone 9876543210, when is my claim paid?"})
    body = r.json()
    assert set(body["redacted"]) == {"PAN", "phone"}
    msgs = employee_api.get(f"/api/conversations/{body['conversation_id']}").json()["messages"]
    assert "ABCDE1234F" not in msgs[0]["content"] and "9876543210" not in msgs[0]["content"]
    assert body["question"] == msgs[0]["content"] and "[phone removed]" in body["question"]


def test_masks_do_not_steer_retrieval(employee_api):
    # "[phone removed]" used to pull in the mobile bill clause and the hotel question was refused
    r = employee_api.post("/api/chat", json={"message": "My phone is 9876543210, what is my hotel limit in Pune?"}).json()
    assert r["type"] == "answer" and r["citations"][0]["title"].lower().startswith("hotel")
    only = employee_api.post("/api/chat", json={"message": "9876543210"}).json()
    assert only["type"] == "refuse" and "personal details" in only["answer"]


def test_entitlements_are_personal(employee_api):
    groups = {g["category"]: g for g in employee_api.get("/api/entitlements").json()["groups"]}
    hotel = groups["hotel"]["items"]
    assert [i["amount"] for i in hotel] == [3500.0]                           # L2, Tier-1 only
    assert all(not i["eligible"] for i in groups["mobile"]["items"])          # mobile is L3-L5
    assert [i["amount"] for i in groups["cab"]["items"] if i["clause"] == "AMD-2026-01"] == [1000.0]
    assert not [i for i in groups["cab"]["items"] if i["clause"] == "TRV-1.1"]   # superseded for Tier-1


def test_destination_preview_uses_current_grade_and_preserves_profile(employee_api):
    path = "/api/entitlements"
    home = employee_api.get(path).json()
    assert "Mysuru" in home["destinations"]
    preview = employee_api.get(path, params={"destination": "Mysuru"}).json()
    assert (preview["city"], preview["tier"], preview["grade"]) == ("Mysuru", "Tier-2", home["grade"])
    groups = {g["category"]: g["items"] for g in preview["groups"]}
    assert [(i["amount"], i["clause"]) for i in groups["hotel"]] == [(2500.0, "TRV-3.1")]
    assert any(i["amount"] == 500 and i["clause"] == "TRV-1.1" for i in groups["cab"])
    assert employee_api.get(path, params={"destination": "Unknown place"}).status_code == 422
    assert employee_api.get(path).json() == home


def test_hr_upload_review_publish_flow(admin_api, employee_api):
    r = admin_api.post("/api/admin/documents", files=[("files", ("wellness.txt", NEW_POLICY, "text/plain"))])
    res = r.json()["results"][0]
    assert res["ok"] and res["clauses"] == 1
    doc = admin_api.get(f"/api/admin/documents/{res['document_id']}").json()
    clause = doc["clause_list"][0]
    assert clause["key"].endswith("-1") and clause["limits"][0]["amount"] == 1500.0
    # HR corrects the category, then publishes
    assert admin_api.patch(f"/api/admin/clauses/{clause['id']}", json={"category": "wellness"}).status_code == 200
    kb = admin_api.get("/api/admin/kb").json()
    assert kb["pending"]
    pub = admin_api.post("/api/admin/kb/publish", json={"note": "Wellness policy"})
    assert pub.status_code == 200
    assert admin_api.post("/api/admin/kb/publish", json={}).status_code == 400     # nothing changed
    # the employee can now get an answer that cites the new clause
    ans = employee_api.post("/api/chat", json={"message": "Can I claim my gym membership?"}).json()
    assert ans["type"] == "answer" and ans["citations"][0]["id"] == clause["key"] and "1,500" in ans["answer"]
    # duplicate upload is refused; live documents cannot be deleted
    again = admin_api.post("/api/admin/documents", files=[("files", ("copy.txt", NEW_POLICY, "text/plain"))])
    assert not again.json()["results"][0]["ok"]
    assert admin_api.delete(f"/api/admin/documents/{res['document_id']}").status_code == 400
    # rollback to the previous version
    versions = admin_api.get("/api/admin/kb").json()["versions"]
    assert admin_api.post(f"/api/admin/kb/versions/{versions[1]['id']}/activate").status_code == 200
    gone = employee_api.post("/api/chat", json={"message": "Can I claim my gym membership?"}).json()
    assert gone["type"] == "refuse"


LEARNING_POLICY = """Learning and Development Reimbursement Policy

1. Certification fees
Employees in grades L1 to L3 can claim up to ₹25,000 per year for approved certification exam fees. Grades L4 and above can claim up to ₹50,000 per year.

2. Books and online courses
All employees may claim up to ₹6,000 per year for books and online course subscriptions related to their work.
""".encode()


def test_conflicting_caps_across_documents_are_flagged_until_hr_links_them(admin_api, employee_api):
    res = admin_api.post("/api/admin/documents",
                         files=[("files", ("learning.txt", LEARNING_POLICY, "text/plain"))]).json()["results"][0]
    warnings = admin_api.get("/api/admin/kb").json()["draft"]["warnings"]
    conflict = [w for w in warnings if "EXP-3.3" in w]
    # the sample expense policy caps learning at ₹20,000 for everyone; the new file says ₹25,000 for L1-L3.
    # Books (₹6,000) share the category but are a different item, so they are not reported.
    assert len(conflict) == 1 and "₹20,000 vs ₹25,000" in conflict[0] and "L1 to L3" in conflict[0]
    doc = admin_api.get(f"/api/admin/documents/{res['document_id']}").json()
    fees = next(c for c in doc["clause_list"] if c["title"] == "Certification fees")
    assert admin_api.patch(f"/api/admin/clauses/{fees['id']}", json={"supersedes": ["EXP-3.3"]}).status_code == 200
    assert not [w for w in admin_api.get("/api/admin/kb").json()["draft"]["warnings"] if "EXP-3.3" in w]
    # once published, the new cap replaces the old one in answers and in the employee's entitlements
    assert admin_api.post("/api/admin/kb/publish", json={"note": "Learning policy"}).status_code == 200
    ent = employee_api.get("/api/entitlements").json()                         # Asha is L2
    learning = {i["clause"]: i["amount"] for g in ent["groups"] if g["category"] == "learning" for i in g["items"]}
    assert learning.get(fees["key"]) == 25000.0 and "EXP-3.3" not in learning


def test_parameter_overrides(admin_api):
    p = admin_api.put("/api/admin/parameters", json={"cities": {"mysuru": "tier1"}})
    assert p.status_code == 200 and p.json()["effective"]["cities"]["mysuru"] == "tier1"
    assert admin_api.put("/api/admin/parameters", json={"default_tier": "tier9"}).status_code == 400
    assert admin_api.get("/api/admin/kb").json()["pending"]


def test_invite_activate_and_import(admin_api, app):
    r = admin_api.post("/api/admin/users", json={"email": "new.joiner@example.com", "name": "New Joiner",
                                                 "grade": "l3", "city": "pune"})
    assert r.status_code == 200
    body = r.json()
    assert body["user"]["grade"] == "L3" and body["user"]["tier"] == "Tier-1" and body["user"]["status"] == "invited"
    token = parse_qs(urlparse(body["invite_link"]).query)["token"][0]
    with TestClient(app) as c:
        assert c.get(f"/api/auth/invite?token={token}").json()["email"] == "new.joiner@example.com"
        assert c.post("/api/auth/activate", json={"token": token, "password": "short"}).status_code == 400
        ok = c.post("/api/auth/activate", json={"token": token, "password": "Joiner-pass-2026"})
        assert ok.status_code == 200 and c.get("/api/auth/me").json()["user"]["grade"] == "L3"
        assert c.post("/api/auth/activate", json={"token": token, "password": "Joiner-pass-2026"}).status_code == 400
    bad = admin_api.post("/api/admin/users", json={"email": "x@example.com", "name": "X", "grade": "Z9"})
    assert bad.status_code == 400
    csv = b"Employee ID,Full Name,Email,Band,Location\nE9,Ravi K,ravi.k@example.com,L4,Chennai\nE10,No Grade,bad-email,L1,Pune\n"
    imp = admin_api.post("/api/admin/users/import", files={"file": ("staff.csv", csv, "text/csv")}).json()
    assert imp["created"] == 1 and len(imp["invites"]) == 1 and len(imp["errors"]) == 1


def test_admin_insights_and_console(admin_api):
    trace = admin_api.post("/api/admin/console/chat", json={
        "message": "What is the hotel limit per night?", "profile": {"grade": "L4", "city": "Mysuru"},
        "levers": {"cache": False, "routing": True, "retrieval": True, "trimming": True}}).json()
    assert trace["type"] == "answer" and "5,500" in trace["answer"] and trace["cost_inr"]["total"] > 0
    assert admin_api.get("/api/admin/stats?run=console").json()["turns"] == 1
    assert admin_api.get("/api/admin/stats").json()["kb"]["clauses"] >= 26
    actions = {a["action"] for a in admin_api.get("/api/admin/audit").json()}
    assert {"auth.login", "kb.publish"} <= actions


def test_activation_rejects_weak_passwords_and_marks_account_active(admin_api, app):
    r = admin_api.post("/api/admin/users", json={"email": "priya@example.com", "name": "Priya"})
    token = parse_qs(urlparse(r.json()["invite_link"]).query)["token"][0]
    with TestClient(app) as c:
        weak = c.post("/api/auth/activate", json={"token": token, "password": "Priya-2026-pass"})
        assert weak.status_code == 400 and "email name" in weak.json()["detail"]
        assert c.post("/api/auth/activate", json={"token": token, "password": "Blue-river-2026"}).status_code == 200
    users = {u["email"]: u for u in admin_api.get("/api/admin/users").json()}
    assert users["priya@example.com"]["status"] == "active"
