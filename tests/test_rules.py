"""L0 rules answers: plain limit lookups answered from the limits table, with no model call."""
import pytest

from sqlalchemy import select

from claimsense.assistant.rules import _inr, is_lookup, only_changes_city, without_city
from claimsense.config import Levers
from claimsense.models import ClauseRow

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


# ---------------------------------------------------------------- a city in the question picks the amount, not the clause
def with_city_list(svc):
    """A policy that lists its cities in a clause of its own, as most real ones do, and names the head office."""
    with svc.db.session() as s:
        row = s.scalars(select(ClauseRow).where(ClauseRow.key == "TRV-3.1")).one()
        for key, title, body in (
                ("CTY-1", "City classification", "Tier-1 cities are Bengaluru, Mumbai, Delhi, New Delhi, Hyderabad, Chennai and "
                 "Pune. Tier-2 cities are all other cities. Limits for hotels, meals and cabs depend on the city."),
                ("CTY-2", "Where we work", "The head office is in Bengaluru, with a second office in Pune.")):
            copy = {c.name: getattr(row, c.name) for c in ClauseRow.__table__.columns if c.name != "id"}
            s.add(ClauseRow(**copy | {"key": key, "title": title, "body": body}))
        s.flush()
        svc.kb.publish(s, None, "city list")


@pytest.mark.parametrize("q", ["What is my hotel limit in Pune?", "How much can I spend on a hotel in Pune?",
                               "How much can I claim for a hotel in Pune?", "Hotel budget for Bangalore?",
                               "What is my hotel limit per night in New Delhi?"])
def test_naming_the_city_finds_the_limit_not_the_city_list(svc, q):
    with_city_list(svc)
    r = ask(svc, q, {"grade": "L2", "city": "Mysuru"})
    assert "₹3,500 per night" in r["answer"] and [c["id"] for c in r["citations"]] == ["TRV-3.1"] and r["model"] == "rules"


def test_a_follow_up_with_only_a_city_repeats_the_question_for_that_city(svc):
    with_city_list(svc)
    svc.assistant.chat("c", "What is my hotel limit in Pune?", {"grade": "L4", "city": "Pune"})
    r = svc.assistant.chat("c", "And in Mysuru?", {"grade": "L4", "city": "Pune"})
    assert "₹5,500 per night" in r["answer"] and r["tokens"]["calls"] == 0


def test_a_question_about_the_city_itself_still_finds_the_list(svc):
    with_city_list(svc)
    assert ask(svc, "Is Pune a Tier-1 city?", L2_PUNE)["citations"][0]["id"] == "CTY-1"


def test_a_city_with_an_amount_of_its_own_is_kept(svc):
    snap = svc.kb.current()

    class C:
        text = "Employees in Mumbai get a parking allowance of ₹2,000 per month."
    assert "Mumbai" in without_city("parking allowance in Mumbai", snap.params, [C])
    assert "Pune" not in without_city("parking allowance in Pune", snap.params, [C])


@pytest.mark.parametrize("q", ["And when in Mysuru?", "And for two nights in Mysuru?", "And for flights?"])
def test_other_follow_ups_are_not_treated_as_a_change_of_city(svc, q):
    assert not only_changes_city(q, svc.kb.current().params)
