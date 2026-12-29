"""Staying inside the model provider's request quota, and sharing one call between identical questions."""
import threading
import time

import httpx
import pytest

from claimsense.assistant import quota as quota_mod
from claimsense.assistant.gateway import LLMGateway, OpenAICompatLLM, Provider
from claimsense.assistant.llm import GeminiLLM, LLMResult, LLMUnavailable, MockLLM
from claimsense.assistant.quota import Quota, QuotaExceeded
from claimsense.config import Levers

ASK = ("What if I lose a receipt?", {"grade": "L2", "city": "Bengaluru"})
MODEL_ONLY = Levers(cache=False, rules=False)


class Clock:
    """time.monotonic and time.sleep without the waiting."""

    def __init__(self):
        self.now, self.slept = 1000.0, []

    def monotonic(self):
        return self.now

    def sleep(self, s):
        self.slept.append(round(s, 3))
        self.now += s


@pytest.fixture()
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(quota_mod, "time", c)
    return c


def test_calls_are_spaced_to_the_quota(clock):
    q = Quota(3)
    for _ in range(3):
        q.take("lite")
    assert clock.slept == []
    with pytest.raises(QuotaExceeded):
        q.take("lite")                              # the next turn is 60 s away: fail now, do not hold the employee
    q.take("strong")                                # quotas are per model
    clock.now += 55
    q.take("lite")                                  # 5 s away: worth waiting
    assert clock.slept == [5.0]


def test_over_quota_pauses_as_asked_and_longer_when_it_keeps_happening(clock):
    q = Quota()
    q.over("lite", 30)
    q.over("lite", 30)                              # another call that was already in flight: same event
    assert q.status()["paused"] == {"lite": 30} and not q.spare()
    with pytest.raises(QuotaExceeded):
        q.take("lite")
    for _ in range(8):
        clock.now += 601
        q.over("lite", 1)
    assert q.status()["paused"] == {"lite": 600}    # the daily quota: try again every ten minutes
    clock.now += 601
    q.take("lite")
    q.ok("lite")
    q.over("lite", None)
    assert q.status()["paused"] == {"lite": 15}


def test_background_work_leaves_half_the_quota_to_employees(clock):
    q = Quota(4)
    q.take("lite")
    assert q.spare()
    q.take("lite")
    assert not q.spare()
    clock.now += 61
    assert q.spare()


def test_long_provider_pause_is_respected(clock):
    quota = Quota()
    quota.over("lite", 3600)
    clock.now += 601
    with pytest.raises(QuotaExceeded):
        quota.take("lite")


@pytest.mark.parametrize("status", [429, 503, 200])
def test_saver_uses_one_http_attempt_and_returns_a_citation(svc, status):
    from claimsense.assistant.llm import get_llm
    from claimsense.config import Settings

    settings = Settings(llm_provider="gemini", gemini_api_key="test-key", gemini_saver=True,
                        candidate_mode="shadow", llm_fallback_url="https://unused.test")
    assert settings.prewarm_questions == 0 and not settings.llm_annotation
    assert settings.candidate_mode == "off" and not settings.llm_fallback_url
    assert Settings(llm_provider="gemini", gemini_api_key="", gemini_saver=True).llm_provider == "mock"
    llm = get_llm(settings)
    calls = []

    def handler(req):
        calls.append(req.url.path)
        # A successful HTTP response still needs to pass the grounding check.
        return httpx.Response(status, headers={"retry-after": "1"}, json={"candidates": [
            {"content": {"parts": [{"text": '{"answer":"Claim 987654 rupees","citations":[]}'}]}}]})

    llm.http.close()
    with httpx.Client(transport=httpx.MockTransport(handler)) as llm.http:
        svc.settings.gemini_saver = True
        svc.assistant.llm = llm
        reply = svc.assistant.chat("saver", *ASK, Levers(cache=False, rules=False, routing=False))
        assert len(calls) == 1 and svc.settings.model_lite in calls[0]
        assert reply["model"] == "extractive" and reply["grounded"] and reply["citations"]
        assert "987654" not in reply["answer"]


def gemini(handler) -> GeminiLLM:
    llm = GeminiLLM("test-key")
    llm.http = httpx.Client(transport=httpx.MockTransport(handler))
    return llm


def test_gemini_is_not_asked_again_while_over_quota():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(429, json={"error": {"code": 429, "details": [
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "37s"}]}})

    llm = gemini(handler)
    for _ in range(5):
        with pytest.raises(QuotaExceeded):
            llm.generate("s", "u", "gemini-2.5-flash-lite")
    assert len(calls) == 1 and 35 <= llm.quota.status()["paused"]["gemini-2.5-flash-lite"] <= 37


def test_thinking_is_switched_off_only_for_models_that_allow_it():
    seen = []

    def handler(req):
        import json
        seen.append("thinkingConfig" in json.loads(req.content)["generationConfig"])
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"answer":"x","citations":[]}'}]}}]})

    for m in ("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.5-pro", "gemini-3-flash"):
        gemini(handler).generate("s", "u", m)
    assert seen == [True, True, False, False]


class OverQuota:
    """Answers like the mock, but the listed models are over quota."""

    def __init__(self, *over):
        self.over, self.mock, self.asked = over, MockLLM(), []

    def generate(self, system, user, model, **gen):
        self.asked.append(model)
        if model in self.over:
            raise QuotaExceeded(model)
        return self.mock.generate(system, user, model, **gen)


def test_the_other_model_answers_when_one_is_over_quota(svc):
    st = svc.settings
    svc.assistant.llm = llm = OverQuota(st.model_lite)
    r = svc.assistant.chat("a", *ASK, MODEL_ONLY)
    assert r["model"] == st.model_strong and "over quota" in r["route_reason"]
    svc.assistant.llm = llm = OverQuota(st.model_lite, st.model_strong)
    for i in range(8):
        r = svc.assistant.chat(f"b{i}", *ASK, MODEL_ONLY)
        assert r["type"] == "answer" and r["model"] == "extractive" and "quota used up" in r["route_reason"]
    assert len(llm.asked) == 16 and svc.assistant.breaker.state == "closed"      # over quota is not an outage


@pytest.mark.parametrize("primary_status,backup_status,expected", [
    (401, 200, ["gemini", "backup"]), (429, 200, ["gemini", "backup"]),
    (503, 503, ["gemini", "backup"]), (None, 200, ["backup"]),
])
def test_hosted_saver_failover(svc, primary_status, backup_status, expected):
    from claimsense.assistant.llm import get_llm
    from claimsense.config import Settings

    st = Settings(llm_provider="gemini", gemini_api_key="example" if primary_status else "",
                  gemini_saver=True, saver_hosted_backup=True, llm_fallback_name="backup",
                  llm_fallback_url="https://backup.test/v1", fallback_model_lite="small",
                  llm_hedge_ms=1)
    gateway = get_llm(st)
    assert gateway.hedge == 0
    calls = []

    def respond(req):
        if req.url.host == "backup.test":
            calls.append("backup")
            return httpx.Response(backup_status, json={"choices": [{"message": {
                "content": '{"answer":"A lost receipt needs a self-declaration.","citations":["EXP-1.3"]}'}}]})
        calls.append("gemini")
        return httpx.Response(primary_status, headers={"retry-after": "60"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        for provider in gateway.providers:
            provider.client.http.close()
            provider.client.http = http
        svc.settings.gemini_saver = True
        svc.assistant.llm = gateway
        reply = svc.assistant.chat("outage", *ASK, MODEL_ONLY)
        assert calls == expected
        assert reply["grounded"] and reply["citations"]
        if backup_status == 503:
            assert reply["model"] == "extractive"
        else:
            assert "answered by backup provider" in reply["route_reason"]


def test_employee_sees_policy_excerpt_on_quota_failure_and_in_history(employee_api):
    svc = employee_api.c.app.state.services
    svc.settings.gemini_saver = True
    svc.assistant.llm = llm = OverQuota(svc.settings.model_lite)
    reply = employee_api.post("/api/chat", json={"message": ASK[0]}).json()
    assert llm.asked == [svc.settings.model_lite]
    assert reply["policy_excerpt"] and reply["citations"]
    history = employee_api.get(f"/api/conversations/{reply['conversation_id']}").json()
    assert history["messages"][-1]["policy_excerpt"]


def test_gateway_uses_the_backup_without_calling_the_primary_broken():
    main = OpenAICompatLLM("https://a.test/v1", http=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(429, headers={"retry-after": "60"}))))
    backup = OpenAICompatLLM("https://b.test/v1", http=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"choices": [{"message": {"content": '{"answer":"ok","citations":[]}'}}]}))))
    prices = {"lite": (1, 1), "strong": (1, 1)}
    gw = LLMGateway([Provider("a", main, {"lite": "m", "strong": "n"}, prices),
                     Provider("b", backup, {"lite": "m", "strong": "n"}, prices)], "n")
    for _ in range(7):
        assert gw.generate("s", "u", "m").provider == "b"
    assert gw.providers[0].breaker.state == "closed" and gw.quota.status()["paused"]
    assert not issubclass(LLMUnavailable, QuotaExceeded)
    gw.providers.pop()
    with pytest.raises(QuotaExceeded):
        gw.generate("s", "u", "m")


def test_warming_stops_when_the_quota_is_used_up(svc):
    class Paused(MockLLM):
        quota = Quota()

    svc.assistant.llm = llm = Paused()
    llm.quota.over(svc.settings.model_lite, 500)
    svc.settings.prewarm_questions, svc.prewarm.QUOTA_PATIENCE = 3, 0.0
    out = svc.prewarm.run()
    assert out["stopped"] == "the model quota is used up" and out["llm_calls"] == 0


# ---------------------------------------------------------------- one call for identical questions
class Slow:
    def __init__(self, fail=False):
        self.calls, self.fail, self.mock = 0, fail, MockLLM()

    def generate(self, system, user, model, **gen) -> LLMResult:
        self.calls += 1
        time.sleep(0.4)
        if self.fail:
            raise LLMUnavailable("down")
        return self.mock.generate(system, user, model, **gen)


def ask_together(svc, profiles, question=None):
    out, threads = [], []
    for i, p in enumerate(profiles):
        t = threading.Thread(target=lambda i=i, p=p: out.append(
            svc.assistant.chat(f"t{i}", question or ASK[0], p, Levers(rules=False))))
        threads.append(t)
        t.start()
    for t in threads:
        t.join(30)
    return out


def test_identical_questions_at_the_same_moment_cost_one_call(svc):
    svc.assistant.llm = slow = Slow()
    out = ask_together(svc, [ASK[1]] * 6)
    assert slow.calls == 1 and len({r["answer"] for r in out}) == 1
    assert sum(r["cache_hit"] for r in out) == 5 and sum(r["tokens"]["calls"] for r in out) == 1


def test_different_grades_share_a_call_only_if_the_clause_is_the_same_for_all(svc):
    grades = [{"grade": g, "city": "Bengaluru"} for g in ("L1", "L3", "L5")]
    svc.assistant.llm = slow = Slow()
    ask_together(svc, grades, "What is my hotel limit per night?")
    assert slow.calls == 3
    ask_together(svc, grades, "When will my claim be paid?")
    assert slow.calls == 4


def test_if_the_first_call_fails_everyone_still_gets_an_answer(svc):
    svc.assistant.llm = Slow(fail=True)
    out = ask_together(svc, [ASK[1]] * 4)
    assert len(out) == 4 and all(r["type"] == "answer" and r["model"] == "extractive" for r in out)
    assert not svc.assistant.flights._open


def test_an_empty_setting_means_the_default(monkeypatch):
    from claimsense.config import Settings

    monkeypatch.setenv("LLM_REQUESTS_PER_MINUTE", "")
    assert Settings().llm_requests_per_minute == 0


def test_hr_sees_the_quota(client, admin_api):
    client.app.state.services.llm.quota = Quota(10)
    client.app.state.services.llm.quota.take("lite")
    q = admin_api.get("/api/admin/settings").json()["runtime"]["quota"]
    assert q == {"per_minute": 10, "last_minute": {"lite": 1}, "paused": {}}
