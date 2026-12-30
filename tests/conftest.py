import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from claimsense.config import Settings
from claimsense.main import create_app
from claimsense.services import Services

ROOT = Path(__file__).resolve().parent.parent
ADMIN = ("hr.admin@example.com", "Admin-pass-2026")
EMPLOYEE_PASSWORD = "Employee-pass-2026"


def make_settings(tmp_path: Path) -> Settings:
    pol = tmp_path / "policies"
    shutil.copytree(ROOT / "policies", pol)
    s = Settings()
    s.app_env, s.data_dir, s.seed_dir = "development", tmp_path / "data", pol
    s.database_url = f"sqlite:///{(tmp_path / 'data' / 'test.db').as_posix()}"
    s.llm_provider, s.cache_backend, s.vector_backend = "mock", "memory", "memory"
    s.receipt_reading = s.bill_check = False
    s.embedder, s.reranker = "hash", "lexical"
    s.admin_email, s.admin_password = ADMIN
    s.demo_password = EMPLOYEE_PASSWORD
    s.seed_sample_policies, s.kb_refresh_seconds, s.cookie_secure = True, 0.0, False
    s.prewarm_questions = 0          # no background threads in tests; test_prewarm turns it on
    s.demo_data, s.extra_admin_emails = False, ""      # test_demo turns them on
    s.festival_wishes = False        # or tests would count one announcement more on a festival; see test_holidays
    s.job_mode = "inline"            # uploads processed in the request; test_jobs covers background mode
    return s


@pytest.fixture()
def svc(tmp_path):
    services = Services(make_settings(tmp_path))
    services.startup()
    yield services
    services.shutdown()


@pytest.fixture()
def app(tmp_path):
    return create_app(make_settings(tmp_path))


class Api:
    """TestClient wrapper that signs in and sends the CSRF header like the web app does."""

    def __init__(self, client: TestClient):
        self.c, self.csrf = client, ""

    def login(self, email, password):
        r = self.c.post("/api/auth/login", json={"email": email, "password": password})
        if r.status_code == 200:
            self.csrf = r.json()["csrf"]
        return r

    def _h(self):
        return {"X-CSRF-Token": self.csrf}

    def get(self, url, **kw):
        return self.c.get(url, **kw)

    def post(self, url, **kw):
        return self.c.post(url, headers=self._h(), **kw)

    def put(self, url, **kw):
        return self.c.put(url, headers=self._h(), **kw)

    def patch(self, url, **kw):
        return self.c.patch(url, headers=self._h(), **kw)

    def delete(self, url, **kw):
        return self.c.delete(url, headers=self._h(), **kw)


@pytest.fixture()
def client(app):
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def admin_api(client):
    api = Api(client)
    assert api.login(*ADMIN).status_code == 200
    return api


@pytest.fixture()
def employee_api(app):
    with TestClient(app) as c:
        api = Api(c)
        assert api.login("asha.rao@example.com", EMPLOYEE_PASSWORD).status_code == 200
        yield api
