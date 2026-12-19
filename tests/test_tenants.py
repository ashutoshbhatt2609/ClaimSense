"""Several companies on one deployment: routing by address, and nothing shared that should not be."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from claimsense import cli
from claimsense.assistant.state import PrefixedKV, _MemoryKV
from claimsense.main import create_app
from claimsense.models import Conversation, Document, User
from claimsense.security import hash_password
from claimsense.tenants import UnknownTenant, clean_host, parse_settings, settings_for

from .conftest import ADMIN, Api, make_settings

PW = "Shared-pass-2026"
POLICY = b"""Travel Policy

1. Hotel stay
Employees in all grades may claim hotel stays up to Rs. 9,999 per night. The invoice must be attached.
"""


@pytest.fixture()
def multi(tmp_path):
    s = make_settings(tmp_path)
    s.tenancy, s.public_url = "multi", "http://testserver"
    with TestClient(create_app(s)) as c:
        reg = c.app.state.tenants
        for slug in ("acme", "globex"):
            reg.add(slug, slug.title(), [f"{slug}.example.com"])
            with reg.get(slug).db.session() as db:            # the same person is HR at both companies
                db.add(User(email="hr@both.example", name="Hari Both", role="admin", password_hash=hash_password(PW)))
        yield c, reg


def at(c, host) -> Api:
    """A separate browser at one company's address."""
    return Api(TestClient(c.app, base_url=f"http://{host}"))


def test_each_company_has_its_own_accounts_policies_and_chats(multi):
    c, reg = multi
    acme, globex = at(c, "acme.example.com"), at(c, "globex.example.com")
    assert acme.login("hr@both.example", PW).status_code == 200 and globex.login("hr@both.example", PW).status_code == 200
    assert acme.login(*ADMIN).status_code == 401                        # the main company's admin is unknown here
    acme.login("hr@both.example", PW)

    r = acme.post("/api/admin/documents", files=[("files", ("travel.txt", POLICY, "text/plain"))]).json()["results"][0]
    assert r["ok"]
    assert acme.post("/api/admin/kb/publish", json={"note": ""}).status_code == 200
    assert globex.get("/api/admin/documents").json() == []
    assert globex.get(f"/api/admin/documents/{r['document_id']}").status_code == 404
    assert "9,999" in acme.post("/api/chat", json={"message": "What is my hotel limit per night?"}).json()["answer"]
    assert "9,999" not in globex.post("/api/chat", json={"message": "What is my hotel limit per night?"}).json()["answer"]
    with reg.main.db.session() as s:
        assert s.scalar(select(User.id).where(User.email == "hr@both.example")) is None
        assert s.scalar(select(Document.id).where(Document.filename == "travel.txt")) is None
        assert s.scalar(select(Conversation.id)) is None


def test_a_session_from_one_company_is_worthless_at_another(multi):
    c, _ = multi
    acme, globex = at(c, "acme.example.com"), at(c, "globex.example.com")
    acme.login("hr@both.example", PW)
    cookie = acme.c.cookies.get("cs_session") or next(iter(acme.c.cookies.jar)).value
    name = next(iter(acme.c.cookies.jar)).name
    assert globex.c.get("/api/auth/me", headers={"Cookie": f"{name}={cookie}"}).status_code == 401
    assert acme.get("/api/auth/me").status_code == 200


def test_cost_levers_are_per_company(multi):
    c, _ = multi
    acme, globex = at(c, "acme.example.com"), at(c, "globex.example.com")
    for api in (acme, globex):
        api.login("hr@both.example", PW)
    off = {"cache": False, "routing": True, "retrieval": True, "trimming": True, "rules": False}
    assert acme.put("/api/admin/settings", json={"levers": off}).json()["levers"]["cache"] is False
    assert globex.get("/api/admin/settings").json()["levers"]["cache"] is True


def test_unknown_and_suspended_addresses_are_refused(multi):
    c, reg = multi
    assert at(c, "nobody.example.com").get("/api/auth/providers").status_code == 404
    assert at(c, "acme.example.com").get("/api/auth/providers").status_code == 200
    assert [at(c, f"{n}.example.com").get("/login").status_code for n in ("nobody", "acme")] == [404, 200]
    reg.change("acme", status="suspended")
    assert at(c, "acme.example.com").get("/api/auth/providers").status_code == 404
    assert c.get("/health").status_code == 200 and c.get("/ready", headers={"Host": "10.0.0.7"}).status_code == 200
    with pytest.raises(UnknownTenant):
        reg.get("acme")


def test_settings_change_reloads_the_company_and_secrets_come_from_the_environment(multi, monkeypatch):
    _, reg = multi
    before = reg.get("acme")
    monkeypatch.setenv("TENANT_ACME_SCIM_TOKEN", "t" * 40)
    reg.change("acme", settings=parse_settings(["monthly_ai_budget_inr=500", "chat_retention_days=30"]))
    after = reg.get("acme")
    assert after is not before
    assert (after.settings.monthly_ai_budget_inr, after.settings.chat_retention_days) == (500.0, 30)
    assert after.settings.scim_token == "t" * 40 and reg.get("globex").settings.scim_token == ""
    assert after.llm is reg.main.llm and after.kb is not reg.main.kb          # models shared, knowledge not


def test_nothing_about_sign_in_is_inherited(multi):
    _, reg = multi
    base = reg.main.settings
    base.oidc_issuer, base.scim_token, base.google_allowed_domains = "https://idp.example", "m" * 40, "main.example"
    st = settings_for(base, reg._rows["acme"])
    assert (st.oidc_issuer, st.scim_token, st.google_allowed_domains, st.admin_email, st.demo_password) == ("",) * 5


def test_bad_names_addresses_and_settings_are_refused(multi):
    _, reg = multi
    for slug, host in (("Bad Name", "x.example.com"), ("main", "x.example.com"), ("acme", "x.example.com"),
                       ("newco", "globex.example.com"), ("newco", "testserver"), ("newco", "bad host")):
        with pytest.raises(ValueError):
            reg.add(slug, "x", [host])
    with pytest.raises(ValueError):
        parse_settings(["database_url=postgres://x"])
    assert clean_host("Acme.Example.com:8443") == "acme.example.com"


def test_delete_removes_the_companys_data_and_nobody_elses(multi):
    _, reg = multi
    path = reg.get("acme").settings.data_dir / "tenants" / "acme.db"
    assert path.exists()
    reg.delete("acme")
    assert not path.exists() and [t.slug for t in reg.all()] == ["globex"]
    with reg.get("globex").db.session() as s:
        assert s.scalar(select(User.id))


def test_shared_redis_keys_carry_the_companys_name():
    kv = _MemoryKV()
    a, b = PrefixedKV(kv, "acme:"), PrefixedKV(kv, "globex:")
    a.set("cache:v1", "secret")
    a.rpush("list", "x")
    assert b.get("cache:v1") is None and b.lrange("list", 0, -1) == [] and kv.get("acme:cache:v1") == "secret"
    with pytest.raises(AttributeError):
        a.flushdb()                                            # would empty every company's cache


def test_postgres_queries_are_sent_to_the_companys_schema():
    """No Postgres needed: check the SQL. tests/test_postgres.py runs the real thing in CI."""
    opts = {"schema_translate_map": {None: "t_acme"}, "render_schema_translate": True}
    sql = str(select(User.email).compile(dialect=postgresql.dialect(), **opts))
    assert "t_acme.users" in sql
    ddl = str(CreateTable(Conversation.__table__).compile(dialect=postgresql.dialect(), **opts))
    assert "CREATE TABLE t_acme.conversations" in ddl and "REFERENCES t_acme.users" in ddl


def test_command_line(tmp_path, monkeypatch, capsys):
    s = make_settings(tmp_path)
    s.tenancy, s.public_url = "multi", "http://testserver"
    from claimsense.services import Services

    monkeypatch.setattr(cli, "_services", lambda: Services(s))
    assert cli.main(["tenant", "add", "acme", "--name", "Acme Ltd", "--host", "acme.example.com", "--admin-email", "hr@acme.example"]) == 0
    assert "http://acme.example.com/activate?token=" in capsys.readouterr().out
    assert cli.main(["tenant", "set", "acme", "monthly_ai_budget_inr=500"]) == 0
    assert cli.main(["tenant", "list"]) == 0
    assert "monthly_ai_budget_inr=500.0" in capsys.readouterr().out
    assert cli.main(["verify"]) == 0
    assert "acme: policy version none" in capsys.readouterr().out
    assert cli.main(["tenant", "delete", "acme"]) == 1                       # asks for --yes
    assert cli.main(["tenant", "delete", "acme", "--yes"]) == 0
    assert cli.main(["tenant", "suspend", "acme"]) == 1
