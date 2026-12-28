"""Request access: Google sign-in with no account -> request to HR -> approve or reject."""
from fastapi.testclient import TestClient

from .conftest import ADMIN, Api
from .test_google import claims, gclient, start  # noqa: F401  (gclient is a fixture)


def google_in(c, seen, email="new.person@gmail.com", sub="g-new"):
    state, nonce = start(c)
    seen["claims"] = claims(nonce, email=email, sub=sub, name="New Person")
    return c.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)


def admin_of(c):
    api = Api(TestClient(c.app))
    assert api.login(*ADMIN).status_code == 200
    return api


def test_request_approve_then_google_sign_in_works(gclient):
    c, seen = gclient
    assert google_in(c, seen).headers["location"] == "/request-access"
    me = c.get("/api/access/me").json()
    assert me["status"] == "draft" and me["email"] == "new.person@gmail.com" and me["name"] == "New Person"
    r = c.post("/api/access/submit", json={"name": "New Person", "hr_email": "HR.Admin@example.com", "note": "Code E-77"})
    assert r.status_code == 200 and r.json()["status"] == "pending"

    hr = admin_of(c)
    assert hr.get("/api/admin/access-requests/count").json() == {"pending": 1, "for_me": 1}
    reqs = hr.get("/api/admin/access-requests").json()
    assert len(reqs) == 1 and reqs[0]["for_me"] and reqs[0]["note"] == "Code E-77"
    r = hr.post(f"/api/admin/access-requests/{reqs[0]['id']}/approve",
                json={"name": "New Person", "grade": "L2", "city": "pune"})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["google"] is True and r.json()["user"]["city"] == "Pune"
    assert hr.post(f"/api/admin/access-requests/{reqs[0]['id']}/approve", json={"name": "x"}).status_code == 409

    assert c.get("/api/access/me").json()["status"] == "approved"
    assert google_in(c, seen).headers["location"] == "/app"          # signs straight in now
    assert c.get("/api/auth/me").json()["user"]["email"] == "new.person@gmail.com"


def test_reject_and_ask_again(gclient):
    c, seen = gclient
    google_in(c, seen)
    c.post("/api/access/submit", json={"name": "New Person", "hr_email": "hr.admin@example.com"})
    hr = admin_of(c)
    rid = hr.get("/api/admin/access-requests").json()[0]["id"]
    assert hr.post(f"/api/admin/access-requests/{rid}/reject", json={"note": "Not an employee"}).status_code == 200
    me = c.get("/api/access/me").json()
    assert me["status"] == "rejected" and me["decision_note"] == "Not an employee"
    assert c.post("/api/access/submit", json={"name": "N", "hr_email": "hr.admin@example.com"}).status_code == 409
    assert hr.get("/api/admin/access-requests/count").json()["pending"] == 0
    google_in(c, seen)                                                 # a later sign-in starts a fresh request
    assert c.get("/api/access/me").json()["status"] == "draft"


def test_request_needs_the_google_cookie_and_valid_input(gclient):
    c, seen = gclient
    assert c.get("/api/access/me").status_code == 401
    assert c.post("/api/access/submit", json={"name": "X", "hr_email": "hr@x.com"}).status_code == 401
    google_in(c, seen)
    assert c.post("/api/access/submit", json={"name": "X", "hr_email": "not-an-email"}).status_code == 422
    assert c.post("/api/access/submit", json={"name": "X", "hr_email": "new.person@gmail.com"}).status_code == 400
    assert c.post("/api/access/submit", json={"name": "X", "hr_email": "hr@x.com"}).status_code == 422
    # signing in again reuses the same open request instead of making duplicates
    c.post("/api/access/submit", json={"name": "X", "hr_email": "hr.admin@example.com"})
    google_in(c, seen)
    assert c.get("/api/access/me").json()["status"] == "pending"
    hr = admin_of(c)
    assert len(hr.get("/api/admin/access-requests").json()) == 1


def test_only_admins_see_or_decide_requests(gclient):
    c, seen = gclient
    google_in(c, seen)
    c.post("/api/access/submit", json={"name": "X", "hr_email": "hr.admin@example.com"})
    from .conftest import EMPLOYEE_PASSWORD
    emp = Api(TestClient(c.app))
    assert emp.login("asha.rao@example.com", EMPLOYEE_PASSWORD).status_code == 200
    assert emp.get("/api/admin/access-requests").status_code == 403
    assert emp.post("/api/admin/access-requests/1/approve", json={"name": "X"}).status_code == 403


def test_deactivated_account_is_still_refused(gclient):
    c, seen = gclient
    hr = admin_of(c)
    uid = next(u["id"] for u in hr.get("/api/admin/users").json() if u["email"] == "asha.rao@example.com")
    hr.patch(f"/api/admin/users/{uid}", json={"is_active": False})
    assert google_in(c, seen, email="asha.rao@example.com", sub="g-asha").headers["location"] == "/login?error=no_account"
