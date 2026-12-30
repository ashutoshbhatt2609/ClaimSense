"""Daily token limits per person and per company, the cap on prompt size, and the figures HR sees."""
import threading
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import select

from claimsense import privacy
from claimsense.assistant import grounding, prompts
from claimsense.assistant.llm import LLMResult
from claimsense.config import Levers, Settings
from claimsense.db import utcnow
from claimsense.models import AuditLog, Turn, User
from claimsense.rag.retrieval import Hit
from claimsense.rag.text import est_tokens
from claimsense.tenants import Tenant, parse_settings, settings_for
from claimsense.tokens import COMPANY, PERSON, TokenLimits, day_start

MODEL_ONLY = Levers(cache=False, rules=False)
ASK = ("What is my hotel limit per night?", {"grade": "L2", "city": "Bengaluru"})


def spend(svc, tokens, user_id=1, run="live", **kw):
    row = dict(run=run, conv_id="x", turn=1, user_id=user_id, question="", standalone="", outcome="answer", model="m",
               route_reason="", prompt_tokens=tokens - 10, output_tokens=10, llm_calls=1) | kw
    with svc.db.session() as s:
        s.add(Turn(**row))


def ask(svc, conv="a", levers=MODEL_ONLY, user_id=1, **kw):
    return svc.assistant.chat(conv, *ASK, levers, user_id=user_id, **kw)


# ---------------------------------------------------------------- limits
def test_defaults_and_settings_per_company(monkeypatch):
    for name in ("TOKENS_PER_PERSON_PER_DAY", "TOKENS_PER_COMPANY_PER_DAY", "PROMPT_MAX_TOKENS"):
        monkeypatch.delenv(name, raising=False)
    s = Settings()
    assert (s.tokens_per_person_per_day, s.tokens_per_company_per_day, s.prompt_max_tokens) == (20000, 0, 1500)
    own = settings_for(s, Tenant(slug="acme", name="Acme", hosts=[], settings=parse_settings(
        ["tokens_per_person_per_day=500", "tokens_per_company_per_day=9000"])))
    assert (own.tokens_per_person_per_day, own.tokens_per_company_per_day) == (500, 9000)
    assert any("PROMPT_MAX_TOKENS" in p for p in replace(s, prompt_max_tokens=100).validate())


def test_a_person_over_the_limit_gets_the_quoted_clause_and_others_the_model(svc):
    svc.settings.tokens_per_person_per_day = 1000
    spend(svc, 1000)
    r = ask(svc)
    assert r["type"] == "answer" and r["model"] == "extractive" and r["tokens"]["calls"] == 0
    assert PERSON in r["route_reason"] and r["limit_reached"] == "person" and "3,500" in r["answer"]
    other = ask(svc, "b", user_id=2)
    assert other["tokens"]["calls"] == 1 and other["limit_reached"] is None


def test_free_answers_still_work_over_the_limit_and_quotes_are_not_cached(svc):
    levers = Levers(rules=False)
    svc.settings.tokens_per_person_per_day = 1000
    spend(svc, 1000)
    assert ask(svc, "a", levers)["model"] == "extractive"
    assert ask(svc, "b", levers, user_id=2)["tokens"]["calls"] == 1             # the quote was not saved, this one is
    assert ask(svc, "c", levers)["cache_hit"]
    r = ask(svc, "d", Levers(cache=False))
    assert r["model"] == "rules" and r["limit_reached"] is None


def test_only_todays_live_turns_of_that_person_count(svc):
    svc.settings.tokens_per_person_per_day = 1000
    spend(svc, 5000, ts=day_start() - timedelta(seconds=1))
    spend(svc, 5000, run="console")
    spend(svc, 5000, user_id=2)
    assert ask(svc)["tokens"]["calls"] == 1
    spend(svc, 1000, ts=day_start(), user_id=3)
    assert ask(svc, "b", user_id=3)["limit_reached"] == "person"


def test_a_day_starts_at_midnight_in_india():
    start = day_start()
    assert (start.hour, start.minute, start.second) == (18, 30, 0) and timedelta(0) <= utcnow() - start < timedelta(days=1)


def test_a_new_day_starts_from_zero(svc, monkeypatch):
    svc.settings.tokens_per_person_per_day = 1000
    spend(svc, 1000)
    assert ask(svc)["limit_reached"] == "person"
    tomorrow = day_start() + timedelta(days=1)
    monkeypatch.setattr("claimsense.tokens.day_start", lambda: tomorrow)
    assert ask(svc, "b")["tokens"]["calls"] == 1


def test_own_tokens_count_at_once_without_reading_the_ledger_again(svc, monkeypatch):
    first = ask(svc)
    svc.settings.tokens_per_person_per_day = first["tokens"]["prompt"] + first["tokens"]["output"] + 1
    monkeypatch.setattr(svc.tokens, "TTL", 1e9)
    assert ask(svc, "b")["tokens"]["calls"] == 1                                # one token left, so one call may start
    reads = []
    monkeypatch.setattr(svc.tokens, "_read", lambda *a: reads.append(a) or 0)
    assert ask(svc, "c")["limit_reached"] == "person" and not reads


def test_questions_sent_at_the_same_moment_cannot_pass_together(svc):
    limits = TokenLimits(replace(svc.settings, tokens_per_person_per_day=1000), svc.db)
    start, got = threading.Barrier(12), []

    def one():
        start.wait()
        got.append(limits.take("live", 1, 400))

    threads = [threading.Thread(target=one) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert got.count(None) == 3 and got.count(PERSON) == 9
    for _ in range(3):
        limits.settle("live", 1, 400, [])                                      # the calls failed and used nothing
    assert limits.take("live", 1, 400) is None


def test_erasing_the_chat_history_does_not_give_a_new_limit(svc):
    svc.settings.tokens_per_person_per_day = 1000
    with svc.db.session() as s:
        user = s.query(User).filter_by(email="asha.rao@example.com").one()
        uid = user.id
    spend(svc, 1000, user_id=uid)
    assert ask(svc, user_id=uid)["limit_reached"] == "person"
    with svc.db.session() as s:
        privacy.erase_history(s, s.get(User, uid))
    svc.tokens._counts[uid].at = None
    assert ask(svc, "b", user_id=uid)["limit_reached"] == "person"


def test_people_remembered_are_bounded(svc, monkeypatch):
    monkeypatch.setattr(svc.tokens, "MAX_PEOPLE", 10)
    for uid in range(50):
        assert svc.tokens.take("live", uid, 5) is None
        svc.tokens.settle("live", uid, 5, [])
    assert len(svc.tokens._counts) == 10


def test_a_database_error_allows_the_call(svc, monkeypatch):
    svc.settings.tokens_per_company_per_day = 1

    def broken(*_):
        raise RuntimeError("database is away")

    monkeypatch.setattr(svc.tokens, "_read", broken)
    assert ask(svc)["tokens"]["calls"] == 1


def test_the_company_limit_covers_the_console_and_warming_but_not_the_evaluation(svc):
    svc.settings.tokens_per_person_per_day, svc.settings.tokens_per_company_per_day = 10, 1000
    assert ask(svc, "a", run="console")["tokens"]["calls"] == 1                 # no person limit in the console
    assert ask(svc, "b", prewarm=True)["tokens"]["calls"] == 1                  # or for cache warming
    spend(svc, 1000, run="bill_check", user_id=None)
    svc.tokens._counts[None].at = None
    for kw in ({}, {"run": "console"}, {"prewarm": True}):
        r = ask(svc, None, **kw)
        assert COMPANY in r["route_reason"] and r["limit_reached"] == "company"
    assert ask(svc, "e", run="eval:x")["tokens"]["calls"] == 1
    svc.settings.prewarm_questions = 3
    done = svc.prewarm.run()
    assert done["stopped"] == COMPANY and done["llm_calls"] == 0


def test_the_audit_log_notes_the_company_limit_once_a_day(svc):
    svc.settings.tokens_per_person_per_day, svc.settings.tokens_per_company_per_day = 10, 100
    ask(svc)                                                                    # this turn itself reaches both limits
    ask(svc, "b")
    svc.tokens._told = None                                                     # another process
    ask(svc, "c", user_id=2)
    with svc.db.session() as s:
        rows = s.query(AuditLog).filter(AuditLog.action.like("tokens.%")).all()
        assert [r.action for r in rows] == ["tokens.company_limit"]
        assert rows[0].actor_id is None and set(rows[0].detail) == {"tokens", "limit"}


def test_the_stronger_model_is_not_asked_when_the_first_try_used_the_limit(svc, monkeypatch):
    asked = []

    def bad_answer(system, user, model, **_):
        asked.append(model)
        return LLMResult("You may spend ₹99,999.", ["NOPE-1"], model, 900, 200, [{"model": model, "in": 900, "out": 200}])

    monkeypatch.setattr(svc.llm, "generate", bad_answer)
    monkeypatch.setattr("claimsense.assistant.pipeline.route", lambda *_: (svc.settings.model_lite, "simple"))
    svc.settings.tokens_per_person_per_day = 0
    ask(svc)
    assert asked == [svc.settings.model_lite, svc.settings.model_strong]
    asked.clear()
    svc.settings.tokens_per_person_per_day = 1000
    r = ask(svc, "b", user_id=2)
    assert asked == [svc.settings.model_lite] and r["tokens"]["calls"] == 1
    assert r["type"] == "answer" and r["model"] == "extractive" and r["limit_reached"] == "person"


# ---------------------------------------------------------------- prompt size
def fit(svc, hits, cap, trimming=True, question="What is the hotel limit?", **state):
    params = svc.kb.current().params
    return prompts.fit(question, hits, {"grade": "L2", "city": "Pune"}, "tier1", state, trimming, params, max_tokens=cap)


@pytest.fixture()
def hits(svc):
    return [Hit(c, 1 - i / 10) for i, c in enumerate(svc.kb.current().clauses[:4])]


def test_a_prompt_that_fits_is_unchanged(svc, hits):
    params, state = svc.kb.current().params, {"summary": "Employee last asked: x", "history": []}
    args = ("What is the hotel limit?", hits, {"grade": "L2", "city": "Pune"}, "tier1", state, True, params)
    assert prompts.fit(*args, max_tokens=5000) == (*prompts.build(*args), hits)


def test_the_summary_goes_first_then_the_lowest_clauses(svc, hits):
    def size(*a, **kw):
        system, user, _ = fit(svc, *a, **kw)
        return est_tokens(system + user)

    summary = "Employee last asked: " + "about trains " * 30
    system, user, sent = fit(svc, hits, size(hits, 0), summary=summary)
    assert "Conversation so far" not in user and sent == hits
    cap = size(hits[:2], 0)
    system, user, sent = fit(svc, hits, cap, summary=summary)
    assert sent == hits[:2] and est_tokens(system + user) <= cap
    assert f"[{hits[2].clause.id}]" not in user and "Question: What is the hotel limit?" in user


@pytest.mark.parametrize("trimming", [True, False])
def test_the_best_clause_is_shortened_at_a_sentence_end(svc, hits, trimming):
    filler = [f"Paragraph {i} is about an unrelated matter that goes on for quite a while." for i in range(40)]
    long = replace(hits[0].clause, body=" ".join([*filler, "The hotel limit is ₹3,500 per night.", *filler]))
    cap = est_tokens("".join(fit(svc, [Hit(replace(long, body="x."), 1)], 0, trimming)[:2])) + 40
    system, user, sent = fit(svc, [Hit(long, 1), *hits[1:]], cap, trimming)
    assert est_tokens(system + user) <= cap and [h.clause for h in sent] == [long]
    text = user.split("<clauses>")[1].split("</clauses>")[0].strip()
    assert "₹3,500 per night." in text and text.endswith(".")


def test_a_clause_without_sentence_ends_is_cut_between_words(svc, hits):
    table = replace(hits[0].clause, body="hotel 3,500 " * 2000)
    system, user, _ = fit(svc, [Hit(table, 1)], 700)
    assert est_tokens(system + user) <= 700 and ("3,500 …" in user or "hotel …" in user)


def test_an_answer_may_only_cite_a_clause_that_was_sent(svc, monkeypatch):
    sent = {}

    def cites_a_dropped_clause(system, user, model, *, hits, **_):
        sent["ids"] = [h.clause.id for h in hits]
        dropped = next(h.clause for h in sent["all"] if h.clause.id not in sent["ids"])
        return LLMResult(dropped.body, [dropped.id], model, 10, 10, [{"model": model, "in": 10, "out": 10}])

    whole = prompts.fit

    def spy(question, hits, *a, max_tokens=0, **kw):
        sent["all"] = hits
        return whole(question, hits, *a, max_tokens=1, **kw)

    monkeypatch.setattr(prompts, "fit", spy)
    monkeypatch.setattr(svc.llm, "generate", cites_a_dropped_clause)
    r = svc.assistant.chat("a", "Can I claim a cab to the client site and a hotel?", ASK[1], Levers(cache=False, rules=False, retrieval=False))
    assert len(sent["all"]) > 1 and sent["ids"] == [sent["all"][0].clause.id]
    assert r["type"] == "fallback" and "no valid citation" in r["route_reason"]
    assert grounding.check(sent["all"][1].clause.body, [sent["all"][1].clause.id], sent["all"])[0]      # it was a good clause


def test_the_basic_evaluation_prompt_is_never_cut(svc, monkeypatch):
    seen = []
    real = svc.llm.generate
    monkeypatch.setattr(svc.llm, "generate", lambda system, user, model, **g: seen.append(system + user) or real(system, user, model, **g))
    basic = Levers(False, False, False, False, False)
    svc.settings.prompt_max_tokens = 0
    ask(svc, "a", basic, run="eval:a")
    svc.settings.prompt_max_tokens = 500
    ask(svc, "b", basic, run="eval:b")
    assert seen[0] == seen[1] and est_tokens(seen[0]) > 500
    ask(svc, "c", basic)                                                        # an employee's prompt is capped either way
    assert est_tokens(seen[2]) <= 500


# ---------------------------------------------------------------- figures and API
def test_report_and_its_formula(admin_api, client):
    svc = client.app.state.services
    empty = admin_api.get("/api/admin/tokens").json()
    assert empty["period"]["tokens_avoided"] is None and empty["today"]["company_limit"] is None
    svc.settings.tokens_per_person_per_day, svc.settings.tokens_per_company_per_day = 500, 10000
    spend(svc, 600, user_id=1)
    spend(svc, 200, user_id=2)
    free = dict(prompt_tokens=0, output_tokens=0, llm_calls=0)
    for model in ("cache", "cache", "rules", "extractive"):
        spend(svc, 0, user_id=2, model=model, **free)
    for outcome in ("refuse", "clarify"):
        spend(svc, 0, user_id=2, model="none", outcome=outcome, **free)
    spend(svc, 300, run="prewarm", user_id=None)
    spend(svc, 9999, run="eval:x", user_id=None)
    spend(svc, 7777, ts=utcnow() - timedelta(days=31))
    r = admin_api.get("/api/admin/tokens").json()
    assert r["today"] == {"company_used": 1100, "company_limit": 10000, "person_limit": 500, "people_at_limit": 1}
    p = r["period"]
    assert (p["turns"], p["turns_without_model"], p["tokens_used"]) == (8, 6, 800)
    assert (p["free_answers"], p["model_answers"], p["avg_tokens_per_model_answer"]) == (4, 2, 400)
    assert p["free_by"] == {"saved": 2, "rules": 1, "quoted": 1} and p["tokens_avoided"] == 1600
    assert "example.com" not in str(r)


def test_only_hr_sees_the_figures(employee_api):
    assert employee_api.get("/api/admin/tokens").status_code == 403


def test_the_chat_reply_says_that_the_limit_was_reached(employee_api, app):
    svc = app.state.services
    question = {"message": "Can I claim a cab to the client site?"}
    svc.settings.tokens_per_person_per_day = 1
    first = employee_api.post("/api/chat", json=question).json()
    assert first["limit_reached"] is None
    second = employee_api.post("/api/chat", json={"message": "What if I lose a receipt?"}).json()
    assert second["limit_reached"] == "person" and second["policy_excerpt"]


def test_a_failed_reply_that_was_billed_counts(svc):
    from claimsense.assistant.claude import ClaudeFailed
    from claimsense.config import Levers
    asked = []

    class Cut:
        name = "x"

        def generate(self, *a, **k):
            asked.append(1)
            raise ClaudeFailed("max_tokens", (1500, 6000))
    svc.assistant.llm = Cut()
    svc.settings.tokens_per_person_per_day = 1000
    for i in range(3):
        r = svc.assistant.chat(f"cut{i}", "What is my hotel limit per night?", {"grade": "L2", "city": "Bengaluru"},
                               Levers(cache=False, rules=False), user_id=1)
    assert len(asked) == 1 and r["limit_reached"] == "person"
    with svc.db.session() as s:
        assert [t.prompt_tokens + t.output_tokens for t in s.scalars(select(Turn).order_by(Turn.id))] == [7500, 0, 0]


def test_deleting_chats_does_not_give_a_fresh_limit_after_a_restart(svc):
    from claimsense import privacy
    from claimsense.models import User
    from claimsense.tokens import TokenLimits
    svc.settings.tokens_per_person_per_day = 1000

    def spend(uid):
        with svc.db.session() as s:
            s.add(Turn(run="live", conv_id="x", turn=1, user_id=uid, question="", standalone="", outcome="answer", model="m",
                       route_reason="", prompt_tokens=600, output_tokens=0, llm_calls=1))
        with svc.db.session() as s:
            privacy.erase_history(s, s.get(User, uid))
    with svc.db.session() as s:
        uid = s.scalar(select(User.id).where(User.email == "asha.rao@example.com"))
    spend(uid)
    assert TokenLimits(svc.settings, svc.db).take("live", uid, 1) is None
    spend(uid)
    assert TokenLimits(svc.settings, svc.db).take("live", uid, 1) is not None
