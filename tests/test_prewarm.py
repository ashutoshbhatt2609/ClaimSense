"""Cache pre-warming: after a publish, the top questions are answered for every grade × city tier in advance."""
import time

from claimsense.assistant.prewarm import popular_questions
from claimsense.config import Levers

from .conftest import ADMIN, Api, make_settings


def test_questions_come_from_live_traffic_then_starters(svc):
    for _ in range(3):
        svc.assistant.chat(None, "Do I need a receipt for a taxi?", {"grade": "L2", "city": "Pune"})
    svc.assistant.chat(None, "What is the hotel limit for L3?", {"grade": "L2", "city": "Pune"})   # names a grade
    snap = svc.kb.current()
    qs = popular_questions(svc.db, snap.params, {c.category for c in snap.clauses}, top=5)
    assert qs[0] == "Do I need a receipt for a taxi?"
    assert not any("L3" in q for q in qs)
    assert "What is my hotel limit per night?" in qs and len(qs) == 5


def test_warm_up_fills_every_scope_so_employees_hit_the_cache(svc):
    svc.settings.prewarm_questions = 3
    st = svc.prewarm.run()
    snap = svc.kb.current()
    assert st["scopes"] == len(snap.params.grades) * len(snap.params.tiers)
    assert st["stored"] > 0 and st["stored"] + st["already_cached"] + st["not_answered"] == 3 * st["scopes"]
    # a real employee asking a starter question now gets the stored answer
    r = svc.assistant.chat(None, "What is my hotel limit per night?", {"grade": "L4", "city": "Mysuru"})
    assert r["cache_hit"] and "5,500" in r["answer"]
    # a second run finds everything already cached and calls no model
    again = svc.prewarm.run()
    assert again["llm_calls"] == 0 and again["stored"] == 0


def test_warm_up_is_not_counted_as_employee_traffic(svc):
    svc.settings.prewarm_questions = 2
    svc.prewarm.run()
    assert svc.ledger.stats("live")["turns"] == 0
    assert svc.ledger.stats("prewarm")["turns"] > 0


def test_cap_on_model_calls_stops_the_run(svc):
    svc.settings.prewarm_questions, svc.settings.prewarm_max_calls = 10, 2
    st = svc.prewarm.run()
    assert st["stopped"].startswith("reached PREWARM_MAX_CALLS") and st["llm_calls"] <= 3


def test_off_by_setting(svc):
    svc.settings.prewarm_questions = 0
    assert not svc.prewarm.enabled and svc.prewarm.start() is False


def test_publish_starts_warming_in_the_background(tmp_path):
    from fastapi.testclient import TestClient

    from claimsense.main import create_app

    s = make_settings(tmp_path)
    s.prewarm_questions = 2
    with TestClient(create_app(s)) as c:
        api = Api(c)
        api.login(*ADMIN)
        svc = c.app.state.services
        svc.kb.current()
        # change the draft so there is something new to publish
        docs = api.get("/api/admin/documents").json()
        api.post(f"/api/admin/documents/{docs[0]['id']}/archive")
        r = api.post("/api/admin/kb/publish", json={"note": "test"})
        assert r.status_code == 200 and r.json()["prewarming"] is True
        for _ in range(200):
            if svc.prewarm.last and not svc.prewarm.running:
                break
            time.sleep(0.05)
        last = api.get("/api/admin/settings").json()["runtime"]["prewarm"]["last"]
        assert last["version"] == r.json()["version"] and last["stored"] > 0
