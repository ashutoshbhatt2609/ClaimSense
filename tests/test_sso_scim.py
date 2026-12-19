"""Company single sign-on (OpenID Connect) and SCIM provisioning."""
import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from claimsense.api import oidc
from claimsense.api.scim import ENTERPRISE, OURS
from claimsense.main import create_app
from claimsense.models import AuditLog, AuthSession, User

from .conftest import ADMIN, EMPLOYEE_PASSWORD, Api, make_settings

ISSUER, CLIENT, TOKEN = "https://login.example/tenant-1/v2.0", "client-1", "scim-" + "x" * 40


@pytest.fixture()
def c(tmp_path, monkeypatch):
    s = make_settings(tmp_path)
    s.oidc_issuer, s.oidc_client_id, s.oidc_client_secret, s.oidc_name = ISSUER, CLIENT, "secret", "Acme"
    s.scim_token, s.public_url = TOKEN, "http://testserver"
    monkeypatch.setattr(oidc, "discover", lambda issuer: {"authorization_endpoint": "https://login.example/authorize",
                                                          "token_endpoint": "https://login.example/token"})
    with TestClient(create_app(s)) as client:
        yield client


def sign_in(c, monkeypatch, next_path="/app", **claims):
    r = c.get(f"/api/auth/sso/start?next={next_path}", follow_redirects=False)
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["redirect_uri"] == ["http://testserver/api/auth/sso/callback"]
    full = {"iss": ISSUER, "aud": CLIENT, "sub": "s-1", "email": "asha.rao@example.com", "nonce": q["nonce"][0],
            "exp": time.time() + 600, **claims}
    monkeypatch.setattr(oidc, "exchange_code", lambda st, code, verifier: full)
    return c.get(f"/api/auth/sso/callback?code=abc&state={q['state'][0]}", follow_redirects=False)


def test_a_known_employee_signs_in_and_is_linked(c, monkeypatch):
    assert c.get("/api/auth/providers").json()["sso"] == "Acme"
    assert sign_in(c, monkeypatch).headers["location"] == "/app"
    assert c.get("/api/auth/me").json()["user"]["email"] == "asha.rao@example.com"
    with c.app.state.services.db.session() as s:
        assert s.scalar(select(User.sso_sub).where(User.email == "asha.rao@example.com")) == f"{ISSUER}|s-1"
    # From now on the subject decides, even if the address changes or is reused by someone else.
    assert sign_in(c, monkeypatch, email="asha.new@example.com").headers["location"] == "/app"
    assert "sso_no_account" in sign_in(c, monkeypatch, sub="s-2").headers["location"]


def test_preferred_username_is_used_when_there_is_no_email(c, monkeypatch):
    assert sign_in(c, monkeypatch, email=None, preferred_username="Asha.Rao@example.com").headers["location"] == "/app"


@pytest.mark.parametrize("bad, error", [
    ({"iss": "https://login.example/other-tenant/v2.0"}, "invalid_token"), ({"aud": "someone-else"}, "invalid_token"),
    ({"exp": 1}, "invalid_token"), ({"nonce": "wrong"}, "invalid_token"), ({"email_verified": False}, "email_unverified"),
    ({"aud": [CLIENT, "x"], "azp": "x"}, "invalid_token"), ({"email": "stranger@example.com"}, "sso_no_account")])
def test_bad_tokens_and_strangers_are_refused(c, monkeypatch, bad, error):
    assert sign_in(c, monkeypatch, **bad).headers["location"] == f"/login?error={error}"
    assert c.get("/api/auth/me").status_code == 401


def test_state_is_single_use_and_bound_to_the_browser(c, monkeypatch):
    r = c.get("/api/auth/sso/start", follow_redirects=False)
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    other = TestClient(c.app)                                             # another browser, no cookie
    assert "expired" in other.get(f"/api/auth/sso/callback?code=a&state={state}", follow_redirects=False).headers["location"]


def test_employees_cannot_be_sent_to_the_hr_portal(c, monkeypatch):
    assert sign_in(c, monkeypatch, next_path="/admin").headers["location"] == "/app"


def test_settings_refuse_issuers_anyone_can_sign_in_with(tmp_path):
    s = make_settings(tmp_path)
    s.oidc_issuer = "https://login.microsoftonline.com/common/v2.0"
    assert any("own Entra tenant" in p for p in s.validate())


# ---------------------------------------------------------------- SCIM
class Scim:
    def __init__(self, c):
        self.c, self.h = c, {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/scim+json"}

    def __call__(self, method, path, body=None):
        return self.c.request(method, "/scim/v2" + path, json=body, headers=self.h)


NEW = {"schemas": [], "userName": "Nila.Das@example.com", "externalId": "ext-9", "active": True,
       "name": {"givenName": "Nila", "familyName": "Das"},
       ENTERPRISE: {"department": "Legal", "employeeNumber": "E77"}, OURS: {"grade": "l3", "city": "mumbai"}}


def test_scim_needs_its_token(c, tmp_path):
    assert c.get("/scim/v2/Users").status_code == 401
    r = c.get("/scim/v2/Users", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401 and r.json()["status"] == "401"
    c.app.state.services.settings.scim_token = ""
    assert c.get("/scim/v2/Users", headers={"Authorization": "Bearer "}).status_code == 404


def test_scim_creates_finds_and_updates_an_employee(c):
    scim = Scim(c)
    r = scim("POST", "/Users", NEW)
    assert r.status_code == 201 and r.headers["content-type"].startswith("application/scim+json")
    u = r.json()
    assert u["userName"] == "nila.das@example.com" and u["displayName"] == "Nila Das"
    assert u[OURS] == {"grade": "L3", "city": "Mumbai"} and u[ENTERPRISE]["department"] == "Legal"
    assert scim("POST", "/Users", NEW).status_code == 409
    for f in ('userName eq "nila.das@example.com"', 'externalId eq "ext-9"'):
        assert scim("GET", f"/Users?filter={f}").json()["totalResults"] == 1
    assert scim("GET", '/Users?filter=userName eq "no@example.com"').json()["Resources"] == []
    assert scim("GET", '/Users?filter=userName co "a"').status_code == 400

    # Entra style: one operation per path, booleans as strings
    r = scim("PATCH", f"/Users/{u['id']}", {"Operations": [
        {"op": "Replace", "path": f"{OURS}:grade", "value": "L4"}, {"op": "Add", "path": "name.familyName", "value": "Das Rao"},
        {"op": "Replace", "path": "title", "value": "ignored"}, {"op": "Replace", "path": "active", "value": "True"}]})
    assert r.json()[OURS]["grade"] == "L4" and r.json()["displayName"] == "Nila Das Rao"
    # A full replace leaves out what the directory does not manage: HR's values stay
    r = scim("PUT", f"/Users/{u['id']}", {"userName": "nila.das@example.com", "active": True})
    assert r.json()[OURS] == {"grade": "L4", "city": "Mumbai"}


def test_a_leaver_is_signed_out_everywhere(c):
    emp = Api(TestClient(c.app))
    emp.login("asha.rao@example.com", EMPLOYEE_PASSWORD)
    assert emp.get("/api/home").status_code == 200
    scim = Scim(c)
    uid = scim("GET", '/Users?filter=userName eq "asha.rao@example.com"').json()["Resources"][0]["id"]
    # Okta style: no path
    assert scim("PATCH", f"/Users/{uid}", {"Operations": [{"op": "replace", "value": {"active": False}}]}).json()["active"] is False
    assert emp.get("/api/home").status_code == 401
    assert emp.login("asha.rao@example.com", EMPLOYEE_PASSWORD).status_code == 401
    with c.app.state.services.db.session() as s:
        assert not s.scalars(select(AuthSession).where(AuthSession.user_id == int(uid), AuthSession.revoked_at.is_(None))).all()
        assert s.scalar(select(AuditLog.id).where(AuditLog.action == "user.scim_update"))


def test_scim_cannot_make_or_remove_the_last_admin(c):
    scim = Scim(c)
    u = scim("POST", "/Users", {**NEW, "roles": [{"value": "admin"}], "role": "admin"}).json()
    with c.app.state.services.db.session() as s:
        assert s.get(User, int(u["id"])).role == "employee"
    admin = scim("GET", f'/Users?filter=userName eq "{ADMIN[0]}"').json()["Resources"][0]
    assert scim("DELETE", f"/Users/{admin['id']}").status_code == 400
    assert scim("DELETE", f"/Users/{u['id']}").status_code == 204
    assert scim("GET", f"/Users/{u['id']}").json()["active"] is False


@pytest.mark.parametrize("body", [{"userName": "no-at-sign"}, {}, {**NEW, "active": "maybe"}, {**NEW, "externalId": "x" * 300},
                                  {**NEW, OURS: {"grade": ["L1"]}}])
def test_bad_scim_input_is_refused_and_stores_nothing(c, body):
    scim = Scim(c)
    before = scim("GET", "/Users").json()["totalResults"]
    assert scim("POST", "/Users", body).status_code == 400
    assert scim("GET", "/Users").json()["totalResults"] == before
    assert scim("GET", "/Users/abc").status_code == 404


def test_scim_description_endpoints(c):
    scim = Scim(c)
    for path in ("/ServiceProviderConfig", "/ResourceTypes", "/Schemas"):
        assert scim("GET", path).status_code == 200
