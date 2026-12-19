"""L0 rules answers: plain limit lookups answered from the limits table, with no model call."""
import pytest

from claimsense.assistant.rules import _inr, is_lookup
from claimsense.config import Levers

L2_PUNE = {"grade": "L2", "city": "Pune"}


def ask(svc, q, profile, **levers):
    return svc.assistant.chat(None, q, profile, Levers(cache=False, **levers), run="test")


@pytest.mark.parametrize("q", ["What is my hotel limit per night?", "How much can I spend on hotels?",
                               "What is the learning budget?"])
def test_plain_limit_questions_are_lookups(q):
    assert is_lookup(q)


@pytest.mark.parametrize("q", ["Can I claim ₹5,000 for a hotel?", "Compare hotel limits for L2 and L3",
                               "What documents do I need for a hotel?", "Can I fly business class?",
                               "What is the hotel limit and the meal limit?", "What if I exceed the hotel cap?"])
def test_questions_that_need_reasoning_are_not(q):
    assert not is_lookup(q)


def test_indian_digit_grouping():
    assert [_inr(3500), _inr(150000), _inr(800), _inr(1234.5)] == ["3,500", "1,50,000", "800", "1,234.50"]


def test_hotel_limit_answered_without_a_model_call(svc):
    r = ask(svc, "What is my hotel limit per night?", L2_PUNE)
    assert r["model"] == "rules" and r["type"] == "answer" and r["grounded"]
    assert "₹3,500 per night" in r["answer"] and [c["id"] for c in r["citations"]] == ["TRV-3.1"]
    assert r["tokens"]["calls"] == 0 and r["cost_inr"]["llm"] == 0


def test_tier_decides_the_amount(svc):
    r = ask(svc, "What is my hotel limit per night?", {"grade": "L4", "city": "Mysuru"})
    assert r["model"] == "rules" and "₹5,500 per night" in r["answer"]


def test_wrong_clause_goes_to_the_model(svc):
    # "daily allowance" retrieves the relocation clause; the topic guard refuses to read a number from it
    r = ask(svc, "How much is the daily allowance?", {"grade": "L3", "city": "Bengaluru"})
    assert r["model"] != "rules"


def test_ineligible_grade_goes_to_the_model(svc):
    r = ask(svc, "What is the mobile phone reimbursement limit?", {"grade": "L1", "city": "Pune"})
    assert r["model"] != "rules" and "not eligible" in r["answer"]


def test_amended_clause_goes_to_the_model(svc):
    r = ask(svc, "What is the cab limit to a client site?", {"grade": "L2", "city": "Bengaluru"})
    assert r["model"] != "rules" and "1,000" in r["answer"]


def test_lever_off_uses_the_model(svc):
    r = ask(svc, "What is my hotel limit per night?", L2_PUNE, rules=False)
    assert r["model"] != "rules" and "3,500" in r["answer"]


def test_lever_round_trips_through_settings():
    assert Levers.from_dict({"rules": False}).rules is False
    assert Levers().to_dict()["rules"] is True
    assert Levers.ladder()[-1][0] == "+ Rules" and not Levers.ladder()[-2][1].rules
