"""Answers survive a restart, and the policy clause is sent before the model writes."""
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from claimsense.assistant.state import fingerprint
from claimsense.models import SavedAnswer
from claimsense.services import Services

from .test_streaming import _employee_api, events

CAB = "Can I claim a cab to the client site?"
WHO = {"grade": "L2", "city": "Bengaluru"}


def restarted(svc):
    again = Services(svc.settings)
    again.startup()
    return again


def test_answers_survive_a_restart(svc):
    first = svc.assistant.chat(None, CAB, WHO)
    assert not first["cache_hit"]
    with svc.db.session() as s:
        row = s.scalars(select(SavedAnswer)).one()
        assert "client site" not in row.entry.lower().split('"p"')[0]       # the question itself is not stored
    again = restarted(svc)
    try:
        hit = again.assistant.chat(None, CAB, WHO)
        assert hit["cache_hit"] and hit["answer"] == first["answer"] and hit["tokens"]["calls"] == 0
        assert not again.assistant.chat(None, CAB, {"grade": "L2", "city": "Mysuru"})["cache_hit"]
    finally:
        again.shutdown()


def test_old_answers_and_other_versions_are_not_restored(svc):
    svc.assistant.chat(None, CAB, WHO)
    assert svc.assistant.cache.restore("another-version") == 0
    with svc.db.session() as s:
        s.scalars(select(SavedAnswer)).one().created_at -= timedelta(days=8)
    assert svc.assistant.cache.restore(svc.kb.current().version) == 0
    svc.housekeeping()
    with svc.db.session() as s:
        assert s.scalars(select(SavedAnswer)).all() == []


def test_clause_arrives_before_the_answer(app):
    with TestClient(app) as c:
        e = _employee_api(c)
        ev = events(e.post("/api/chat/stream", json={"message": CAB}).text)
        names = [n if n != "stage" else d["stage"] for n, d in ev]
        assert names.index("clause") < names.index("writing") < names.index("answer")
        clause, answer = dict(ev)["clause"], dict(ev)["answer"]
        assert clause["id"] in [x["id"] for x in answer["citations"]] and clause["text"]
        again = events(e.post("/api/chat/stream", json={"message": CAB}).text)
        assert "clause" not in [n for n, _ in again]                        # a saved answer needs no stand-in


@pytest.mark.parametrize("one, other", [
    ("What can I claim for food on a 2 hour flight?", "What can I claim for food on a 9 hour flight?"),
    ("Can I claim a cab to the client site?", "Can't I claim a cab to the client site?"),
    ("Can I submit a claim after 30 days?", "Can I submit a claim before 30 days?"),
    ("Do I need a receipt for expenses above 500?", "Do I need a receipt for expenses below 500?"),
    ("Is alcohol reimbursed?", "Is alcohol not reimbursed?"),
    ("Must I attach a receipt?", "Can I attach a receipt?"),
    ("Is a 1.5 hour trip covered?", "Is a 15 hour trip covered?"),
    ("Can I claim lunch instead of dinner?", "Can I claim dinner instead of lunch?"),
    ("\u0c39\u0c4b\u0c1f\u0c32\u0c4d \u0c2a\u0c30\u0c3f\u0c2e\u0c3f\u0c24\u0c3f", "\u0c39\u0c4b\u0c1f\u0c32\u0c4d \u0c2a\u0c30\u0c3f\u0c2e\u0c3f\u0c24\u0c41"),
])
def test_different_questions_never_share_an_answer(svc, one, other):
    assert fingerprint(one) != fingerprint(other)
    svc.assistant.chat(None, one, WHO)
    assert not svc.assistant.chat(None, other, WHO)["cache_hit"]


def test_the_same_question_in_other_filler_still_shares(svc):
    svc.assistant.chat(None, CAB, WHO)
    r = svc.assistant.chat(None, "can i claim cab to client site", WHO)
    assert r["cache_hit"] and r["tokens"]["calls"] == 0
    assert fingerprint("What is the limit above 1,000?") == fingerprint("What\u2019s my limit above 1000")


def test_answers_saved_before_this_rule_match_only_the_exact_question(svc):
    svc.assistant.chat(None, CAB, WHO)
    with svc.db.session() as s:
        row = s.scalars(select(SavedAnswer)).one()
        old = json.loads(row.entry)
        del old["f"], old["s"]
        row.entry = json.dumps(old)
    again = restarted(svc)
    try:
        assert not again.assistant.chat(None, "can i claim cab to client site", WHO)["cache_hit"]
        assert again.assistant.chat(None, CAB, WHO)["cache_hit"]
    finally:
        again.shutdown()
