"""LLM gateway: failover between providers, circuit breakers, hedged requests, exact per-provider costs."""
import json
import time

import httpx
import pytest

from claimsense.assistant.gateway import LLMGateway, OpenAICompatLLM, Provider
from claimsense.assistant.llm import LLMResult, LLMUnavailable, MockLLM, get_llm
from claimsense.config import Levers, Settings
from claimsense.costs import Meter

STRONG = "strong-model"


class Fake:
    """A provider client that answers, fails, or answers slowly."""

    def __init__(self, answer="ok", fail=False, delay=0.0):
        self.answer, self.fail, self.delay, self.calls = answer, fail, delay, 0

    def generate(self, system, user, model, **_):
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise LLMUnavailable("down")
        return LLMResult(self.answer, ["TRV-1.1"], model, 100, 20, [{"model": model, "in": 100, "out": 20}])

    def complete(self, system, user, model, max_tokens=1024):
        self.calls += 1
        if self.fail:
            raise LLMUnavailable("down")
        return self.answer, 10, 5


def gateway(primary, backup, hedge_ms=0):
    return LLMGateway([
        Provider("gemini", primary, {"lite": "lite-model", "strong": STRONG}, {"lite": (0.1, 0.4), "strong": (0.3, 2.5)}),
        Provider("backup", backup, {"lite": "b-lite", "strong": "b-strong"}, {"lite": (1.0, 2.0), "strong": (3.0, 4.0)}),
    ], STRONG, hedge_ms)


def test_primary_answers_and_backup_is_not_called():
    p, b = Fake("from primary"), Fake("from backup")
    res = gateway(p, b).generate("s", "u", "lite-model")
    assert res.answer == "from primary" and res.provider == "gemini"
    assert b.calls == 0
    assert res.calls[0]["price"] == (0.1, 0.4)


def test_fails_over_to_backup_with_its_own_model_and_price():
    p, b = Fake(fail=True), Fake("from backup")
    gw = gateway(p, b)
    res = gw.generate("s", "u", STRONG)                      # the router asked for the strong tier
    assert res.answer == "from backup" and res.provider == "backup"
    assert res.model == "b-strong"                            # backup's own strong model
    assert res.calls[0]["price"] == (3.0, 4.0)                # priced at the backup's rate
    st = {x["name"]: x for x in gw.status()}
    assert st["gemini"]["failures"] == 1 and st["backup"]["served"] == 1


def test_all_providers_down_raises_so_the_pipeline_quotes_the_clause():
    with pytest.raises(LLMUnavailable):
        gateway(Fake(fail=True), Fake(fail=True)).generate("s", "u", "lite-model")


def test_breaker_skips_a_failing_primary_without_calling_it():
    p, b = Fake(fail=True), Fake("from backup")
    gw = gateway(p, b)
    for _ in range(5):                                        # 5 failures open the primary's circuit
        gw.generate("s", "u", "lite-model")
    calls = p.calls
    gw.generate("s", "u", "lite-model")
    assert p.calls == calls                                   # skipped: no waiting on a dead provider
    assert gw.status()[0]["state"] == "open"


def test_hedging_returns_the_fast_backup_when_the_primary_is_slow():
    p, b = Fake("slow primary", delay=1.0), Fake("fast backup")
    t0 = time.perf_counter()
    res = gateway(p, b, hedge_ms=50).generate("s", "u", "lite-model")
    assert res.answer == "fast backup"
    assert time.perf_counter() - t0 < 0.8


def test_hedging_keeps_the_primary_when_it_is_fast():
    p, b = Fake("primary"), Fake("backup")
    res = gateway(p, b, hedge_ms=500).generate("s", "u", "lite-model")
    assert res.answer == "primary" and b.calls == 0


def test_complete_used_for_upload_tagging_also_fails_over():
    text, pt, ot = gateway(Fake(fail=True), Fake("tags")).complete("s", "u", "lite-model")
    assert text == "tags"


def test_cost_uses_the_answering_providers_price():
    s = Settings()
    m = Meter(calls=[{"model": "b-lite", "in": 1_000_000, "out": 0, "price": (1.0, 2.0)}])
    assert m.price(s, 0)["llm"] == pytest.approx(1.0 * s.usd_inr)
    m = Meter(calls=[{"model": s.model_lite, "in": 1_000_000, "out": 0}])     # no tag: configured Gemini price
    assert m.price(s, 0)["llm"] == pytest.approx(s.price_lite[0] * s.usd_inr)


# ---------------------------------------------------------------- OpenAI-compatible client
def _client(handler):
    return OpenAICompatLLM("https://llm.example.test/v1", "test-key", http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_openai_compatible_client_parses_json_answer_and_usage():
    seen = {}

    def handler(req):
        seen["url"], seen["auth"], seen["body"] = str(req.url), req.headers.get("authorization"), json.loads(req.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
            {"answer": "The cap is ₹800.", "citations": ["TRV-1.1"]})}}], "usage": {"prompt_tokens": 210, "completion_tokens": 30}})

    res = _client(handler).generate("sys", "user", "llama-3.1-8b")
    assert seen["url"] == "https://llm.example.test/v1/chat/completions"
    assert seen["auth"] == "Bearer test-key"
    assert seen["body"]["model"] == "llama-3.1-8b" and seen["body"]["response_format"] == {"type": "json_object"}
    assert res.answer == "The cap is ₹800." and res.citations == ["TRV-1.1"]
    assert (res.prompt_tokens, res.output_tokens) == (210, 30)


def test_openai_compatible_client_retries_rate_limits(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda _: None)
    n = {"calls": 0}

    def handler(req):
        n["calls"] += 1
        if n["calls"] == 1:
            return httpx.Response(429, headers={"retry-after": "1"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "Plain text, see TRV-3.1."}}]})

    res = _client(handler).generate("sys", "user", "m")
    assert n["calls"] == 2
    assert res.citations == ["TRV-3.1"]                       # non-JSON reply: citations read from the text


def test_openai_compatible_client_gives_up_on_auth_errors():
    with pytest.raises(LLMUnavailable):
        _client(lambda req: httpx.Response(401)).generate("sys", "user", "m")


# ---------------------------------------------------------------- wiring and the full pipeline
def test_no_backup_configured_means_no_gateway():
    s = Settings()
    s.llm_provider, s.llm_fallback_url = "mock", ""
    assert isinstance(get_llm(s), MockLLM)


def test_backup_configured_builds_the_chain():
    s = Settings()
    s.llm_provider, s.llm_fallback_url, s.fallback_model_lite = "mock", "http://ollama.internal:11434/v1", "llama3.2:3b"
    gw = get_llm(s)
    assert isinstance(gw, LLMGateway)
    assert [p.name for p in gw.providers] == ["mock", "backup"]
    assert gw.providers[1].models == {"lite": "llama3.2:3b", "strong": "llama3.2:3b"}


def test_production_requires_a_backup_model_name():
    s = Settings()
    s.app_env, s.llm_fallback_url, s.fallback_model_lite = "production", "https://api.example.test/v1", ""
    assert any("FALLBACK_MODEL_LITE" in p for p in s.validate())


def test_pipeline_answers_from_the_backup_when_the_primary_is_down(svc):
    backup = MockLLM()
    svc.assistant.llm = LLMGateway([
        Provider("gemini", Fake(fail=True), {"lite": svc.settings.model_lite, "strong": svc.settings.model_strong},
                 {"lite": (0.1, 0.4), "strong": (0.3, 2.5)}),
        Provider("backup", backup, {"lite": "b-lite", "strong": "b-strong"}, {"lite": (1.0, 2.0), "strong": (3.0, 4.0)}),
    ], svc.settings.model_strong)
    r = svc.assistant.chat(None, "What is my hotel limit per night?", {"grade": "L2", "city": "Pune"},
                           Levers(cache=False, rules=False), run="test")
    assert r["type"] == "answer" and r["citations"]
    assert "backup provider backup" in r["route_reason"]
    assert r["cost_inr"]["llm"] > 0                            # priced at the backup's rate, not zero
