"""The parts that behave differently on Postgres. CI runs these against a real server; elsewhere they are skipped.

    TEST_DATABASE_URL=postgresql://user:pass@localhost:5432/claimsense_test python -m pytest tests/test_postgres.py

Every schema in that database is dropped first, so it must be a throwaway database whose name ends in "_test".
"""
import os
import threading

import pytest
from sqlalchemy import create_engine, inspect, select, text

from claimsense import audit
from claimsense.db import Database
from claimsense.models import AuditSeal, Job, User
from claimsense.services import Services
from claimsense.tenants import TenantRegistry

from .conftest import make_settings

URL = os.getenv("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture()
def pg(tmp_path):
    assert URL.split("?")[0].endswith("_test"), "refusing to wipe a database whose name does not end in _test"
    engine = create_engine(Database(URL).url)
    with engine.begin() as c:
        for name in inspect(engine).get_schema_names():
            if name == "public" or name.startswith("t_"):
                c.execute(text(f'DROP SCHEMA "{name}" CASCADE'))
        c.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    s = make_settings(tmp_path)
    s.database_url, s.tenancy, s.public_url = URL, "multi", "http://testserver"
    svc = Services(s)
    svc.startup()
    yield svc
    svc.shutdown()


def test_start_answer_and_restart(pg):
    r = pg.assistant.chat("a", "What is my hotel limit per night?", {"grade": "L2", "city": "Bengaluru"}, user_id=1)
    assert r["type"] == "answer" and "3,500" in r["answer"]
    assert pg.ledger.stats()["turns"] == 1 and pg.budget.spent() >= 0
    again = Services(pg.settings)                              # an existing database: nothing is created twice
    again.startup()
    assert again.kb.current().version == pg.kb.current().version
    again.shutdown()


def test_each_company_lives_in_its_own_schema_on_one_pool(pg):
    reg = TenantRegistry(pg)
    reg.add("acme", "Acme", ["acme.example.com"])
    reg.add("globex", "Globex", ["globex.example.com"])
    acme, globex = reg.get("acme"), reg.get("globex")
    assert acme.db.engine.pool is pg.db.engine.pool            # no extra connections
    with acme.db.session() as s:
        s.add(User(email="only@acme.example", name="Only Acme", role="employee"))
    for other in (globex, pg):
        with other.db.session() as s:
            assert s.scalar(select(User.id).where(User.email == "only@acme.example")) is None
    with pg.db.engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM t_acme.users")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM t_globex.users")).scalar() == 0
    reg.delete("acme")
    names = inspect(pg.db.engine).get_schema_names()
    assert "t_acme" not in names and "t_globex" in names and "public" in names
    reg.shutdown()


def test_workers_never_run_the_same_job_twice(pg):
    seen, lock = [], threading.Lock()

    def handler(payload):
        with lock:
            seen.append(payload["n"])

    pg.settings.job_mode = "background"
    pg.jobs.register("test", handler)
    with pg.db.session() as s:
        for n in range(60):
            pg.jobs.enqueue(s, "test", {"n": n})

    def work():
        while pg.jobs.run_one():
            pass

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert sorted(seen) == list(range(60))
    with pg.db.session() as s:
        assert set(s.scalars(select(Job.status).where(Job.kind == "test"))) == {"done"}


def test_two_instances_sealing_together_leave_one_valid_chain(pg):
    with pg.db.session() as s:
        for i in range(50):
            audit.record(s, "test.event", None, f"t:{i}", {"amount": 0.1 * i, "nested": {"b": 1, "a": 2}})
    threads = [threading.Thread(target=audit.seal, args=(pg.db, "key", 0)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    r = audit.verify(pg.db, "key")
    assert r["ok"], r["problems"]
    assert r["not_sealed_yet"] == 0
    with pg.db.session() as s:
        s.execute(text("UPDATE audit_log SET target = 'changed' WHERE target = 't:7'"))
    assert not audit.verify(pg.db, "key")["ok"]
    with pg.db.session() as s:
        assert s.scalars(select(AuditSeal.signed)).all()


def test_new_columns_are_added_to_an_older_database(pg):
    with pg.db.engine.begin() as c:
        c.execute(text("ALTER TABLE users DROP COLUMN sso_sub"))
        c.execute(text("ALTER TABLE document_files DROP COLUMN location"))
    Database(URL).create_all()
    assert "sso_sub" in {c["name"] for c in inspect(pg.db.engine).get_columns("users")}
    assert any(i["unique"] and i["column_names"] == ["sso_sub"] for i in inspect(pg.db.engine).get_indexes("users"))
