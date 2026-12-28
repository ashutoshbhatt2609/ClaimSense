"""The RAG pipeline: retrieval, amendments, cache isolation, multi-turn, grounding, cost levers, ledger."""
from claimsense import Levers
from claimsense.assistant import grounding
from claimsense.rag.retrieval import Hit


def test_sample_policies_published_with_derived_parameters(svc):
    snap = svc.kb.current()
    assert len(snap.clauses) >= 26 and len(snap.version) == 10
    p = snap.params
    assert p.grades == ["L1", "L2", "L3", "L4", "L5"] and p.sources["grades"] == "documents"
    assert p.tier_of("Pune") == "tier1" and p.tier_of("Mysuru") == "tier2" and p.default_tier == "tier2"
    by = snap.by_id
    assert by["EXP-2.1"].grades == ["L4", "L5"]
    assert by["AMD-2026-01"].tiers == ["tier1"] and by["AMD-2026-01"].supersedes == ["TRV-1.1"]
    assert by["TRV-3.1"].depends_grade and by["TRV-3.1"].depends_tier and not by["LV-1.1"].depends_grade


def test_amendment_applies_only_to_tier1(svc):
    t1 = svc.assistant.chat("a", "Can I claim a cab to the client site?", {"grade": "L2", "city": "Bengaluru"})
    t2 = svc.assistant.chat("b", "Can I claim a cab to the client site?", {"grade": "L2", "city": "Mysuru"})
    assert t1["citations"][0]["id"] == "AMD-2026-01" and "1,000" in t1["answer"]
    assert t2["citations"][0]["id"] == "TRV-1.1" and "500" in t2["answer"]


def test_cache_never_crosses_city_tier(svc):
    a = svc.assistant
    a.chat("a", "Can I claim a cab to the client site?", {"grade": "L2", "city": "Bengaluru"})
    same = a.chat("b", "Can I claim a cab to the client site?", {"grade": "L2", "city": "Mumbai"})
    other = a.chat("c", "Can I claim a cab to the client site?", {"grade": "L2", "city": "Mysuru"})
    assert same["cache_hit"] and same["cost_inr"]["llm"] == 0
    assert not other["cache_hit"]


def test_publish_invalidates_cache(svc):
    a = svc.assistant
    a.chat("a", "When will my claim be paid?", {"grade": "L2", "city": "Pune"})
    with svc.db.session() as s:
        from sqlalchemy import select
        from claimsense.models import ClauseRow
        row = s.scalars(select(ClauseRow).where(ClauseRow.key == "EXP-1.5")).one()
        row.body = row.body.replace("20th", "18th")
        s.flush()
        svc.kb.publish(s, None, "payment date change")
    r = a.chat("b", "When will my claim be paid?", {"grade": "L2", "city": "Pune"})
    assert not r["cache_hit"] and "18th" in r["answer"]


def test_clarify_then_resume(svc):
    a = svc.assistant
    r1 = a.chat("x", "Can I claim a cab to the client site?")
    assert r1["type"] == "clarify" and r1["tokens"]["calls"] == 0
    r2 = a.chat("x", "Bengaluru, L2")
    assert r2["type"] == "answer" and r2["citations"][0]["id"] == "AMD-2026-01"
    r3 = a.chat("x", "And if I lose the receipt?")
    assert r3["citations"][0]["id"] == "EXP-1.3"


def test_no_clarification_when_profile_known(svc):
    r = svc.assistant.chat("p", "What is the hotel limit per night?", {"grade": "L3", "city": "Pune"})
    assert r["type"] == "answer" and "5,000" in r["answer"]


def test_room_allowance_uses_employee_grade_and_destination(svc):
    for grade, city, cap in (("L2", "Mumbai", "3,500"), ("L3", "Mysuru", "3,500"),
                             ("L4", "Mumbai", "8,000")):
        reply = svc.assistant.chat(f"room-{grade}", "What's the most I can spend on a room for one night?",
                                   {"grade": grade, "city": city})
        assert reply["type"] == "answer"
        assert reply["citations"][0]["id"] == "TRV-3.1"
        assert cap in reply["answer"]


def test_not_eligible_by_grade(svc):
    r = svc.assistant.chat("m", "Can I claim my mobile bill?", {"grade": "L2", "city": "Pune"})
    assert "not eligible" in r["answer"] and r["citations"][0]["id"] == "EXP-3.2"


def test_off_policy_refused_without_llm_call(svc):
    r = svc.assistant.chat("g", "Can I claim my gym membership?", {"grade": "L2", "city": "Pune"})
    assert r["type"] == "refuse" and r["tokens"]["calls"] == 0


def test_grounding_rejects_invented_numbers(svc):
    snap = svc.kb.current()
    hit = Hit(snap.by_id["TRV-1.4"], 1.0)
    p = snap.params
    assert grounding.check("You can claim up to ₹1,200 per trip (TRV-1.4).", ["TRV-1.4"], [hit], p)[0]
    assert not grounding.check("You can claim up to ₹1,500 per trip.", ["TRV-1.4"], [hit], p)[0]
    assert not grounding.check("You can claim up to ₹1,200 per trip.", [], [hit], p)[0]


def test_levers_cut_tokens(svc):
    q, p = "What is the hotel limit per night?", {"grade": "L3", "city": "Pune"}
    basic = svc.assistant.chat("p1", q, p, Levers(False, False, False, False, False), run="t")
    tuned = svc.assistant.chat("p2", q, p, Levers(False, True, True, True, False), run="t")
    assert tuned["tokens"]["prompt"] < basic["tokens"]["prompt"] / 2
    assert tuned["cost_inr"]["llm"] < basic["cost_inr"]["llm"]


def test_ledger_prices_every_component(svc):
    svc.assistant.chat("l", "How many earned leaves do I get?", {"grade": "L2", "city": "Pune"})
    st = svc.ledger.stats()
    assert st["turns"] == 1 and st["cost_per_conversation"] > 0
    assert set(st["components"]) >= {"llm", "embedding", "vector_db", "rerank_cpu", "ingestion_amortised",
                                     "infra_amortised"}
    assert st["components"]["ingestion_amortised"] > 0 and st["daily"]


def test_rare_words_outweigh_common_ones(svc):
    # "flight" and "class" must beat "long trip" (laundry); "minibar" must beat "bill" (mobile bill).
    a = svc.assistant
    fly = a.chat("f", "Can I fly business class on a long trip?", {"grade": "L2", "city": "Pune"})
    bar = a.chat("m", "Is a minibar bill covered?", {"grade": "L3", "city": "Pune"})
    assert fly["citations"][0]["id"] == "TRV-2.1" and "economy" in fly["answer"]
    assert bar["citations"][0]["id"] == "EXP-2.2" and "never reimbursed" in bar["answer"]


def test_amendment_keeps_the_rank_of_the_clause_it_replaces(svc):
    r = svc.assistant.chat("t", "Can I get reimbursed for a taxi to my client's office?", {"grade": "L2", "city": "Bengaluru"})
    assert r["citations"][0]["id"] == "AMD-2026-01" and "1,000" in r["answer"]
    assert r["retrieved"][0]["id"] == "AMD-2026-01"


def test_offline_answer_picks_the_sentence_asked_about(svc):
    a = svc.assistant
    a.chat("p", "What is the per diem for meals on travel?", {"grade": "L4", "city": "Pune"})
    assert "No bills" in a.chat("p", "Do I need bills for it?")["answer"]
    a.chat("h", "How much can I spend on a hotel per night?", {"grade": "L1", "city": "Coimbatore"})
    assert "GST invoice" in a.chat("h", "What document do I need from the hotel?")["answer"]
    ins = a.chat("i", "Can I add my parents to the health insurance?", {"grade": "L2", "city": "Pune"})
    assert "own premium" in ins["answer"]


def test_greeting_preserves_pending_policy_question(svc):
    chat = svc.assistant.chat
    chat("hello-thread", "Can I claim a cab to the client site?")
    welcome = chat("hello-thread", "Hello there!")
    assert welcome["tokens"]["calls"] == 0 and not welcome["retrieved"]
    assert "earlier question" in welcome["answer"]
    answer = chat("hello-thread", "Hi, Bengaluru, L2")
    assert answer["citations"][0]["id"] == "AMD-2026-01"


def test_greet_then_ask_with_grounded_model(svc):
    chat = svc.assistant.chat
    welcome = chat("welcome", "Hi!")
    assert "hotel limit" in welcome["answer"] and not welcome["citations"]
    result = chat("welcome", "Hello! What's the most I can spend on a room for one night?",
                  {"grade": "L2", "city": "Mumbai"}, levers=Levers(rules=False, cache=False))
    assert result["tokens"]["calls"] > 0
    assert result["citations"][0]["id"] == "TRV-3.1"
