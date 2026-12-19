"""AI budgets, model rollout, regional and self-hosted models, the review queue, the sealed audit log, the replica."""
import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, update

from claimsense import audit
from claimsense.assistant.llm import LLMResult, LLMUnavailable, VertexLLM, get_llm
from claimsense.assistant.rollout import Rollout
from claimsense.config import Levers, Settings
from claimsense.costs import Ledger
from claimsense.db import utcnow
from claimsense.models import AuditLog, AuditSeal, ModelTrial, ReviewItem, Turn

MODEL_ONLY = Levers(cache=False, rules=False)
ASK = ("What is my hotel limit per night?", {"grade": "L2", "city": "Bengaluru"})


# ---------------------------------------------------------------- budget
def test_a_used_up_budget_stops_model_calls_but_not_answers(svc):
    r = svc.assistant.chat("a", *ASK, MODEL_ONLY)
    assert r["tokens"]["calls"] == 1 and svc.budget.state == "off"
    svc.settings.monthly_ai_budget_inr = 0.000001
    svc.budget._at = 0
    r = svc.assistant.chat("b", *ASK, MODEL_ONLY)
    assert r["type"] == "answer" and r["model"] == "extractive" and r["tokens"]["calls"] == 0
    assert "monthly AI budget used" in r["route_reason"] and "3,500" in r["answer"]
    svc.assistant.chat("c", *ASK, MODEL_ONLY)
    with svc.db.session() as s:
        assert s.query(AuditLog).filter_by(action="budget.exhausted").count() == 1          # told once, not every turn


def test_budget_warns_at_80_percent_and_resets_with_the_month(svc):
    with svc.db.session() as s:
        s.add(Turn(run="live", conv_id="x", turn=1, question="", standalone="", outcome="answer", model="m",
                   route_reason="", llm=85.0))
        s.add(Turn(run="eval:x", conv_id="x", turn=1, question="", standalone="", outcome="answer", model="m",
                   route_reason="", llm=500.0))                                               # evaluation is not the company's spend
    svc.settings.monthly_ai_budget_inr = 100
    assert svc.budget.state == "warning" and svc.budget.allows_model()
    with svc.db.session() as s:
        s.execute(update(Turn).values(ts=utcnow() - timedelta(days=40)))
    svc.budget._at = 0
    assert svc.budget.state == "ok"


def test_a_quoted_clause_is_not_cached(svc):
    svc.settings.monthly_ai_budget_inr = 0.000001
    with svc.db.session() as s:
        s.add(Turn(run="live", conv_id="x", turn=1, question="", standalone="", outcome="answer", model="m", route_reason="", llm=1.0))
    levers = Levers(rules=False)
    assert svc.assistant.chat("a", *ASK, levers)["model"] == "extractive"
    svc.settings.monthly_ai_budget_inr = 0
    r = svc.assistant.chat("b", *ASK, levers)
    assert not r["cache_hit"] and r["tokens"]["calls"] == 1


# ---------------------------------------------------------------- candidate model
class Candidate:
    def __init__(self, good=True, fail=False):
        self.good, self.fail, self.calls = good, fail, 0

    def generate(self, system, user, model, *, hits, **_):
        self.calls += 1
        if self.fail:
            raise LLMUnavailable("down")
        c = hits[0].clause
        text = c.body if self.good else "The limit is ₹123,456 per night."
        return LLMResult(text, [c.id], model, 100, 20, [{"model": model, "in": 100, "out": 20}])


def rollout(svc, mode, client, percent=100):
    st = svc.settings
    st.candidate_mode, st.candidate_percent, st.candidate_model_lite = mode, percent, "new-model"
    st.price_candidate_lite = st.price_candidate_strong = (10.0, 10.0)
    svc.rollout = svc.assistant.rollout = Rollout(st, client, svc.db)
    return svc.rollout


def test_canary_answers_and_is_priced_at_its_own_rate(svc):
    rollout(svc, "canary", Candidate())
    r = svc.assistant.chat("a", *ASK, MODEL_ONLY)
    assert "canary model new-model" in r["route_reason"]
    assert r["cost_inr"]["llm"] == pytest.approx(120 * 10 / 1e6 * svc.settings.usd_inr, rel=1e-3)


@pytest.mark.parametrize("client", [Candidate(good=False), Candidate(fail=True)])
def test_a_bad_canary_answer_never_reaches_the_employee(svc, client):
    rollout(svc, "canary", client)
    r = svc.assistant.chat("a", *ASK, MODEL_ONLY)
    assert "123,456" not in r["answer"] and "3,500" in r["answer"] and r["model"] != "new-model"
    assert r["tokens"]["calls"] == (1 if client.fail else 2)                  # a rejected answer is still paid for


def test_a_failing_canary_stops_itself(svc):
    ro, client = rollout(svc, "canary", Candidate(good=False)), None
    client = ro.client
    for i in range(ro.MIN_SAMPLES + 3):
        svc.assistant.chat(f"c{i}", *ASK, MODEL_ONLY)
    assert ro.stopped and client.calls == ro.MIN_SAMPLES
    with svc.db.session() as s:
        assert s.query(AuditLog).filter_by(action="model.canary_stopped").count() == 1


def test_shadow_only_takes_notes(svc):
    ro = rollout(svc, "shadow", Candidate())
    r = svc.assistant.chat("a", *ASK, MODEL_ONLY)
    assert r["tokens"]["calls"] == 1 and "canary" not in r["route_reason"]
    for _ in range(4):                                                        # wait for the background call
        assert ro._shadow_slots.acquire(timeout=5)
    with svc.db.session() as s:
        t = s.query(ModelTrial).one()
        assert (t.mode, t.model, t.grounded, t.same_source) == ("shadow", "new-model", True, True)
    assert ro.status()["grounded"] == 1.0


def test_a_conversation_stays_on_one_side(svc):
    ro = rollout(svc, "canary", Candidate(), percent=25)
    picked = [ro.picks("canary", f"conv-{i}") for i in range(4000)]
    assert 0.2 < sum(picked) / 4000 < 0.3 and picked == [ro.picks("canary", f"conv-{i}") for i in range(4000)]
    svc.assistant.chat("t", *ASK, MODEL_ONLY, run="console")
    assert ro.client.calls == 0                                               # live employee chats only


# ---------------------------------------------------------------- where the model runs
def test_vertex_uses_the_chosen_region_and_the_servers_identity():
    class Identity:
        def headers(self):
            return {"Authorization": "Bearer abc"}

    seen = {}

    def handler(req):
        seen["url"], seen["auth"], seen["key"] = str(req.url), req.headers["authorization"], req.headers.get("x-goog-api-key")
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps({"answer": "ok", "citations": ["A-1"]})}]}}]})

    llm = VertexLLM("my-project", "asia-south1", identity=Identity())
    llm.http = httpx.Client(transport=httpx.MockTransport(handler))
    assert llm.generate("s", "u", "gemini-2.5-flash").answer == "ok"
    assert seen["url"] == ("https://asia-south1-aiplatform.googleapis.com/v1/projects/my-project/locations/asia-south1"
                           "/publishers/google/models/gemini-2.5-flash:generateContent")
    assert seen["auth"] == "Bearer abc" and seen["key"] is None


def test_self_hosted_model_and_sovereign_mode():
    s = Settings(llm_provider="selfhosted", llm_base_url="http://vllm:8000/v1", sovereign=True, llm_fallback_url="",
                 google_client_id="", google_client_secret="", sentry_dsn="", otel_endpoint="")
    assert s.validate() == [] and get_llm(s).url == "http://vllm:8000/v1/chat/completions"
    for field, value in (("llm_base_url", "https://api.openai.com/v1"), ("llm_fallback_url", "https://api.groq.com/openai/v1"),
                         ("sentry_dsn", "https://x@sentry.io/1"), ("llm_provider", "gemini"), ("file_storage", "gcs"),
                         ("otel_endpoint", "https://otel.example.com")):
        old = getattr(s, field)
        setattr(s, field, value)
        assert any("SOVEREIGN" in p for p in s.validate()), field
        setattr(s, field, old)


# ---------------------------------------------------------------- review queue
def rate(api, message_id, helpful):
    assert api.post(f"/api/messages/{message_id}/feedback", json={"helpful": helpful}).status_code == 200


def test_unhelpful_answers_reach_hr_and_become_test_cases(admin_api, employee_api):
    a = employee_api.post("/api/chat", json={"message": "What is my hotel limit per night?"}).json()
    rate(employee_api, a["message_id"], False)
    rate(employee_api, a["message_id"], False)                                # once, however often it is clicked
    q = admin_api.get("/api/admin/reviews").json()
    assert q["open"] == 1 and q["items"][0]["reason"] == "not_helpful" and "hotel" in q["items"][0]["question"]
    item = q["items"][0]["id"]
    url = f"/api/admin/reviews/{item}"
    assert admin_api.post(url, json={"decision": "corrected", "expected_type": "answer"}).status_code == 400
    assert admin_api.post(url, json={"decision": "corrected", "expected_type": "answer", "clauses": ["NOPE-1"]}).status_code == 400
    right = a["citations"][0]["id"]
    r = admin_api.post(url, json={"decision": "corrected", "expected_type": "answer", "clauses": [right], "must": ["3,500"]})
    assert r.status_code == 200 and admin_api.post(url, json={"decision": "fine"}).status_code == 409
    case = json.loads(admin_api.get("/api/admin/reviews/test-cases").text)
    assert case["turns"] == [{"q": q["items"][0]["question"], "type": "answer", "clauses": [right], "must": ["3,500"]}]
    assert employee_api.get("/api/admin/reviews").status_code == 403


def test_changing_to_helpful_withdraws_the_item(admin_api, employee_api):
    a = employee_api.post("/api/chat", json={"message": "What if I lose a receipt?"}).json()
    rate(employee_api, a["message_id"], False)
    rate(employee_api, a["message_id"], True)
    assert admin_api.get("/api/admin/reviews/count").json() == {"open": 0}


def test_a_wrong_answer_is_no_longer_served_from_the_cache(svc):
    levers = Levers(rules=False)
    svc.assistant.chat("a", *ASK, levers)
    assert svc.assistant.chat("b", *ASK, levers)["cache_hit"]
    with svc.db.session() as s:
        svc.kb.forget_cached_answers(s)
    assert not svc.assistant.chat("c", *ASK, levers)["cache_hit"]
    svc.kb.cache_epoch = 0                                                    # another instance, before it hears about it
    svc.kb.refresh()
    assert svc.kb.cache_epoch == 1


def test_deleting_chats_deletes_review_items_and_unlinks_test_cases(client, admin_api, employee_api):
    ids = []
    for q in ("What if I lose a receipt?", "Can I claim my mobile bill?"):
        a = employee_api.post("/api/chat", json={"message": q}).json()
        rate(employee_api, a["message_id"], False)
        ids.append(admin_api.get("/api/admin/reviews").json()["items"][0]["id"])
    assert admin_api.post(f"/api/admin/reviews/{ids[0]}", json={"decision": "corrected", "expected_type": "refuse"}).status_code == 200
    assert employee_api.delete("/api/me/history").status_code == 200
    with client.app.state.services.db.session() as s:
        left = s.scalars(select(ReviewItem)).all()
        assert [(r.id, r.conversation_id, r.message_id, r.answer) for r in left] == [(ids[0], None, None, "")]


# ---------------------------------------------------------------- audit log
def test_changes_to_sealed_audit_entries_are_detected(svc):
    with svc.db.session() as s:
        for i in range(5):
            audit.record(s, "test.event", None, f"t:{i}", {"n": i, "x": 0.1})
    n = audit.seal(svc.db, "signing-key", wait_seconds=0)
    assert n >= 5 and audit.verify(svc.db, "signing-key")["ok"]
    with svc.db.session() as s:
        audit.record(s, "test.later", None)
    audit.seal(svc.db, "signing-key", wait_seconds=0)
    assert audit.verify(svc.db, "signing-key")["seals"] == 2
    assert not audit.verify(svc.db, "another-key")["ok"]

    with svc.db.session() as s:
        row = s.scalars(select(AuditLog).where(AuditLog.target == "t:2")).one()
        saved, row.detail = row.detail, {"n": 99}
    assert "changed after they were sealed" in audit.verify(svc.db, "signing-key")["problems"][0]
    with svc.db.session() as s:
        s.get(AuditLog, row.id).detail = saved
    assert audit.verify(svc.db, "signing-key")["ok"]
    with svc.db.session() as s:
        s.delete(s.get(AuditLog, row.id))
    assert not audit.verify(svc.db, "signing-key")["ok"]


def test_replacing_signed_seals_with_unsigned_ones_is_detected(svc):
    audit.seal(svc.db, "k", wait_seconds=0)
    with svc.db.session() as s:
        audit.record(s, "x", None)
    audit.seal(svc.db, "", wait_seconds=0)
    assert any("not signed" in p for p in audit.verify(svc.db, "k")["problems"])
    with svc.db.session() as s:
        assert s.query(AuditSeal).count() == 2


def test_integrity_endpoint(admin_api):
    r = admin_api.get("/api/admin/audit/integrity").json()
    assert r["ok"] and r["problems"] == []


# ---------------------------------------------------------------- replica
def test_dashboards_read_the_replica_and_fall_back_to_the_main_database(svc, tmp_path):
    from sqlalchemy.exc import OperationalError

    from claimsense.db import Database

    replica = Database(f"sqlite:///{(tmp_path / 'replica.db').as_posix()}")
    replica.create_all()
    svc.assistant.chat("a", *ASK)
    ledger = Ledger(svc.db, replica)
    assert ledger.stats()["turns"] == 0                                       # the (empty) replica answered

    class Down:
        def session(self):
            raise OperationalError("connect", {}, Exception("down"))

    assert Ledger(svc.db, Down()).stats()["turns"] == 1
    replica.dispose()
