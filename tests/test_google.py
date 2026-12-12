"""Sign in with Google: state/nonce/PKCE handling, account matching and the refusals."""
import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from claimsense.api import google
from claimsense.main import create_app

from .conftest import make_settings

CLIENT_ID = "test-client.apps.googleusercontent.com"


@pytest.fixture()
def gclient(tmp_path, monkeypatch):
    s = make_settings(tmp_path)
    s.google_client_id, s.google_client_secret = CLIENT_ID, "test-secret"
    s.public_url = "http://testserver"
    seen = {}

    def fake_exchange(settings, code, verifier):
        seen["verifier"] = verifier
        return dict(seen["claims"], aud=seen["claims"].get("aud", CLIENT_ID))

    monkeypatch.setattr(google, "exchange_code", fake_exchange)
    with TestClient(create_app(s)) as c:
        yield c, seen


def start(c, next_path="/app"):
    r = c.get(f"/api/auth/google/start?next={next_path}", follow_redirects=False)
    assert r.status_code == 303
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["redirect_uri"] == ["http://testserver/api/auth/google/callback"]
    return q["state"][0], q["nonce"][0]


def claims(nonce, email="asha.rao@example.com", sub="g-123", **kw):
    return {"iss": "https://accounts.google.com", "sub": sub, "email": email, "email_verified": True,
            "nonce": nonce, "exp": time.time() + 600, **kw}


def test_providers_endpoint_reports_google(gclient):
    c, _ = gclient
    assert c.get("/api/auth/providers").json() == {"password": True, "google": True}


def test_known_employee_signs_in_and_account_is_linked(gclient):
    c, seen = gclient
    state, nonce = start(c)
    seen["claims"] = claims(nonce)
    r = c.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app"
    me = c.get("/api/auth/me").json()["user"]
    assert me["email"] == "asha.rao@example.com" and me["google_linked"] is True
    # the state is single use
    c.cookies.set(google.STATE_COOKIE, state, path="/api/auth/google")
    r = c.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert r.headers["location"] == "/login?error=expired"


def test_unknown_person_is_not_signed_in_but_can_request_access(gclient):
    c, seen = gclient
    state, nonce = start(c)
    seen["claims"] = claims(nonce, email="stranger@gmail.com", sub="g-999")
    r = c.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert r.headers["location"] == "/request-access"
    assert c.get("/api/auth/me").status_code == 401
    assert c.get("/api/access/me").json()["email"] == "stranger@gmail.com"


@pytest.mark.parametrize("bad", [{"email_verified": False}, {"nonce": "other"}, {"aud": "someone-else"},
                                 {"iss": "https://evil.example"}, {"exp": 1}])
def test_bad_tokens_are_refused(gclient, bad):
    c, seen = gclient
    state, nonce = start(c)
    seen["claims"] = {**claims(nonce), **bad}
    r = c.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert r.headers["location"].startswith("/login?error=")
    assert c.get("/api/auth/me").status_code == 401


def test_state_must_match_this_browser(gclient):
    c, seen = gclient
    state, nonce = start(c)
    seen["claims"] = claims(nonce)
    other = TestClient(c.app)                       # login CSRF: the victim's browser never started this sign-in
    r = other.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert r.headers["location"] == "/login?error=expired"


def test_employee_cannot_be_sent_to_admin_and_open_redirects_are_dropped(gclient):
    c, seen = gclient
    state, nonce = start(c, "/admin")
    seen["claims"] = claims(nonce)
    assert c.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False).headers["location"] == "/app"
    assert google._safe_next("//evil.example") is None and google._safe_next("https://evil.example") is None


def test_domain_allow_list(gclient):
    c, seen = gclient
    c.app.state.services.settings.google_allowed_domains = "acme.com"
    state, nonce = start(c)
    seen["claims"] = claims(nonce)
    r = c.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert r.headers["location"] == "/login?error=domain_not_allowed"


def test_google_is_off_without_credentials(client):
    assert client.get("/api/auth/providers").json()["google"] is False
    assert client.get("/api/auth/google/start", follow_redirects=False).status_code == 404
