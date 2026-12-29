"""Fewer paid calls: answers shared by everyone the same clauses apply to, kept across a publish, and cheaper bill checks."""
import json

import pytest
from sqlalchemy import select

from claimsense.assistant import bill_check
from claimsense.assistant.claude import ClaudeLLM
from claimsense.assistant.llm import ask
from claimsense.assistant.state import for_everyone
from claimsense.config import Levers, Settings
from claimsense.costs import calls_cost
from claimsense.models import ClauseRow

from .test_claim_rules import claim, org  # noqa: F401  (org is a fixture)
from .test_claude import OPUS, SEEN, Server, Web, chain, claude, verdict
from .test_saved_answers import restarted

LOST, PAID = "What if I lose a receipt?", "When will my claim be paid?"
CAB, HOTEL = "Can I claim a cab to the client site?", "What is my hotel limit per night?"
A, B = {"grade": "L2", "city": "Bengaluru"}, {"grade": "L5", "city": "Mysuru"}


def edit(svc, key, old, new):
    with svc.db.session() as s:
        row = s.scalars(select(ClauseRow).where(ClauseRow.key == key)).one()
        assert old in row.body
        row.body = row.body.replace(old, new)
        s.flush()
        svc.kb.publish(s, None, "one clause changed")


def test_an_answer_that_is_the_same_for_all_is_paid_for_once(svc):
    first = svc.assistant.chat(None, PAID, A)
    other = svc.assistant.chat(None, PAID, B)
    assert first["tokens"]["calls"] and other["cache_hit"] and other["tokens"]["calls"] == 0
    assert other["answer"] == first["answer"] and other["citations"] == first["citations"]


@pytest.mark.parametrize("question", [CAB, HOTEL])
def test_answers_that_depend_on_grade_or_city_are_not_shared(svc, question):
    levers = Levers(rules=False)
    svc.assistant.chat(None, question, A, levers)
    assert not svc.assistant.chat(None, question, B, levers)["cache_hit"]
    assert not svc.assistant.chat(None, question, {"grade": "L5", "city": "Bengaluru"}, levers)["cache_hit"]


def test_a_shared_answer_is_written_without_knowing_who_asked(svc, monkeypatch):
    sent, real = [], svc.assistant.llm.generate
    monkeypatch.setattr(svc.assistant.llm, "generate", lambda system, user, model, **kw: sent.append(user) or real(system, user, model, **kw))
    svc.assistant.chat("c", CAB, A)
    svc.assistant.chat("c", PAID, A)
    assert "grade L2" in sent[0] and "Bengaluru" in sent[0]
    assert "L2" not in sent[1] and "Bengaluru" not in sent[1] and "cab" not in sent[1].lower()
    assert "every employee" in sent[1]


def test_every_clause_must_be_for_everyone(svc):
    snap = svc.kb.current()
    by = snap.by_id

    class Hit:
        def __init__(self, cid):
            self.clause, self.superseded_by = by[cid], None
    assert for_everyone([Hit("EXP-1.5")], snap.params)
    assert not for_everyone([Hit("EXP-1.5"), Hit("TRV-3.1")], snap.params)
    assert not for_everyone([Hit("AMD-2026-01")], snap.params)


def test_a_publish_keeps_answers_from_clauses_it_did_not_touch(svc):
    levers = Levers(rules=False)
    old = [svc.assistant.chat(None, q, A, levers) for q in (LOST, CAB, PAID)]
    edit(svc, "EXP-1.5", "20th", "18th")
    lost, cab, paid = (svc.assistant.chat(None, q, A, levers) for q in (LOST, CAB, PAID))
    assert lost["cache_hit"] and cab["cache_hit"] and [lost["answer"], cab["answer"]] == [old[0]["answer"], old[1]["answer"]]
    assert lost["kb_version"] != old[0]["kb_version"]
    assert not paid["cache_hit"] and "18th" in paid["answer"]


def test_kept_answers_survive_a_publish_and_then_a_restart(svc):
    svc.assistant.chat(None, LOST, A)
    svc.assistant.chat(None, PAID, A)
    edit(svc, "EXP-1.5", "20th", "18th")
    again = restarted(svc)
    try:
        assert again.assistant.chat(None, LOST, B)["cache_hit"]
        assert not again.assistant.chat(None, PAID, B)["cache_hit"]
    finally:
        again.shutdown()


def test_an_answer_hr_marked_wrong_is_not_shared_either(svc):
    svc.assistant.chat(None, LOST, A)
    with svc.db.session() as s:
        svc.kb.forget_cached_answers(s)
    assert not svc.assistant.chat(None, LOST, B)["cache_hit"]


def test_a_saved_answer_is_checked_again_and_a_broken_cache_does_no_harm(svc, monkeypatch):
    svc.assistant.chat(None, PAID, A)
    monkeypatch.setattr(svc.assistant.cache, "recall", lambda *_: {"answer": "You are paid on the 99th.", "citations": ["EXP-1.5"]})
    r = svc.assistant.chat(None, PAID, B)
    assert not r["cache_hit"] and "99" not in r["answer"]

    def down(*_):
        raise ConnectionError
    monkeypatch.setattr(svc.assistant.cache, "recall", down)
    assert svc.assistant.chat(None, PAID, {"grade": "L1", "city": "Mysuru"})["type"] == "answer"


def test_the_same_shop_is_searched_for_once(org):  # noqa: F811
    svc = org["svc"]
    server = Web("{}", {"found": "yes", "note": "It is listed in Baner.", "url": "https://citycabs.example/pune"})
    svc.llm = chain(server)
    first = bill_check.find_place(svc, "City Cabs", "Baner, Pune")
    assert first["found"] == "yes" and bill_check.find_place(svc, "CITY CABS", "Baner, Pune") == first and len(server.asked) == 1
    bill_check.find_place(svc, "City Cabs", "Mumbai")
    assert len(server.asked) == 2
    server.place = {"found": "unsure", "note": "Too common a name.", "url": ""}
    for _ in range(2):
        bill_check.find_place(svc, "City Sweets", "Pune")
    assert len(server.asked) == 4                                                       # no result: worth another try


def test_a_remembered_shop_is_forgotten_after_a_week(org, monkeypatch):  # noqa: F811
    svc = org["svc"]
    server = Web("{}", {"found": "no", "note": "Nothing shows it.", "url": ""})
    svc.llm = chain(server)
    bill_check.find_place(svc, "City Cabs", "Pune")
    now = bill_check.time.time()
    monkeypatch.setattr(bill_check.time, "time", lambda: now + 8 * 86400)
    bill_check.find_place(svc, "City Cabs", "Pune")
    assert len(server.asked) == 2


def test_the_policy_is_held_only_when_bills_come_in_a_row(org):  # noqa: F811
    asha, svc = org["asha"], org["svc"]
    server = Server(verdict(**SEEN))
    svc.llm, svc.settings.bill_check, svc.settings.place_check, svc.settings.model_strong = chain(server), True, False, OPUS
    bill_check._sent.clear()
    for n in range(2):
        assert claim(asha, vendor="City Cabs", content=bytes([n])).status_code == 200
    one, two = (body["messages"][0]["content"] for body, _ in server.asked)
    assert [b["type"] for b in one] == ["text", "document", "text"] and one[0]["text"] == two[0]["text"]
    assert "policy_clauses" in one[0]["text"] and "City Cabs" not in one[0]["text"] and "City Cabs" in one[2]["text"]
    assert "cache_control" not in one[0] and two[0]["cache_control"] == {"type": "ephemeral"}


def test_held_text_is_priced_as_claude_bills_it():
    st = Settings(usd_inr=100)
    call = {"model": "m", "in": 1000, "out": 0, "price": (10, 0)}
    assert calls_cost(st, [call]) == pytest.approx(1.0)
    assert calls_cost(st, [call | {"written": 800}]) == pytest.approx(1.2)
    assert calls_cost(st, [call | {"read": 800}]) == pytest.approx(0.24)


def test_what_claude_reports_reaches_the_cost_log():
    class Held(Server):
        def __call__(self, request):
            r = super().__call__(request)
            body = json.loads(r.content)
            body["usage"] |= {"input_tokens": 100, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 900}
            return type(r)(200, json=body)
    for llm in (claude(Held()), chain(Held())):
        r = ask(llm, "read_file", "claude", "s", "u", OPUS, b"abc", "image/png", shared="policy", keep=True)
        assert (r.calls[-1]["in"], r.calls[-1]["read"], r.calls[-1]["written"]) == (1000, 900, 0)


def test_connections_to_claude_stay_open_between_questions():
    pool = ClaudeLLM("test-only").sdk._client._transport._pool
    assert pool._keepalive_expiry == 60
