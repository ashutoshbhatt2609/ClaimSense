"""Name, address and employee-ID masking on messages that go to the assistant."""
import pytest

from claimsense.pii import Redactor, redact, strip_masks

from .conftest import ADMIN, EMPLOYEE_PASSWORD, Api


@pytest.fixture()
def r():
    return Redactor(lambda: ["Priya Menon", "Arjun K. Rao", "Admin"])


@pytest.mark.parametrize("text,kind,gone", [
    ("My name is Rahul Sharma, what is my hotel limit in Pune?", "name", "Rahul Sharma"),
    ("my manager Arjun Rao said I can claim a cab", "name", "Arjun Rao"),
    ("priya menon asked about per diem", "name", "priya menon"),              # directory, any case
    ("Dr. Mehta prescribed medicine, does insurance cover it?", "name", "Mehta"),
    ("I live at Flat 12B, Prestige Towers, MG Road, Bengaluru 560001. Can I claim relocation?", "address", "MG Road"),
    ("Ship it to 45 Church Street please", "address", "Church Street"),
    ("My PIN 560034, what is my internet limit?", "address", "560034"),
    ("My employee ID is EMP-10234, can I claim mobile?", "employee ID", "10234"),
])
def test_personal_details_are_masked(r, text, kind, gone):
    out, found = r.redact(text)
    assert kind in found and gone not in out and f"[{kind} removed]" in out


@pytest.mark.parametrize("text", [
    "Can I claim a cab to the client site in Bengaluru?",
    "What is the hotel limit for Tier-1 cities for L3?",
    "my manager approved a business class flight, is that ok?",
    "I have 2 claims for the main office trip",
    "I stayed 3 nights at the Taj in Mumbai, total ₹24,000",
    "Which train class can I book from New Delhi?",
])
def test_policy_questions_are_left_alone(r, text):
    out, found = r.redact(text)
    assert out == text and found == []


def test_only_the_name_is_masked_not_the_words_after_it(r):
    out, _ = r.redact("my colleague Sameer said the cab is covered")
    assert out == "my colleague [name removed] said the cab is covered"


@pytest.mark.parametrize("text,masked", [
    ("my name is rahul, can I claim 40,000 rupees?", "my name is [name removed], can I claim 40,000 rupees?"),
    ("my name is rahul sharma can i claim a cab", "my name is [name removed] can i claim a cab"),
    ("my name is rahul sharma hotel limit pune", "my name is [name removed] hotel limit pune"),
    ("my name's s. kumar and i am in mysuru", "my name's [name removed] and i am in mysuru"),
    ("i am called rahul. what is my per diem?", "i am called [name removed]. what is my per diem?"),
    ("my name is rahul L3 bengaluru, cab limit?", "my name is [name removed] L3 bengaluru, cab limit?"),
    ("My name is Rahul sharma, what is my hotel limit?", "My name is [name removed], what is my hotel limit?"),
])
def test_a_name_in_small_letters_is_masked_and_the_question_survives(r, text, masked):
    out, found = r.redact(text)
    assert out == masked and set(found) == {"name"}


@pytest.mark.parametrize("text,masked", [
    ("Priya Menon's claim is late", "[name removed]'s claim is late"),
    ("priya menon's cab bill", "[name removed]'s cab bill"),
    ("PRIYA MENON'S cab bill", "[name removed]'S cab bill"),
    ("Priya Menon\u2019s Aadhaar is 1234 5678 9012", "[name removed]\u2019s Aadhaar is [Aadhaar removed]"),
    ("is this 'Priya Menon' or not", "is this '[name removed]' or not"),
])
def test_a_directory_name_is_masked_when_something_belongs_to_it(r, text, masked):
    assert r.redact(text)[0] == masked


@pytest.mark.parametrize("text", [
    "my name is wrong on the ticket, can I still claim?",
    "my name is not on the hotel bill",
    "what if my name is misspelt on the invoice?",
    "can I book my flight myself instead of the travel desk?",
    "my manager's approval is late, what now?",
])
def test_small_letter_sentences_without_a_name_are_left_alone(r, text):
    assert r.redact(text) == (text, [])


def test_one_word_directory_names_are_ignored(r):
    assert r.redact("Can the admin approve my claim?")[1] == []      # "Admin" alone is not a full name


def test_masks_do_not_steer_search():
    assert strip_masks("I live at [address removed]. What is my [name removed] hotel limit?") == \
        "I live at. What is my hotel limit?"


def test_plain_redact_still_only_masks_numbers():
    # community posts use the number-only masking: colleagues naming each other there is normal
    assert redact("Thanks Priya Menon for the tip!") == ("Thanks Priya Menon for the tip!", [])


def test_directory_refreshes_and_survives_a_failing_loader():
    names = [["Old Name"]]
    calls = {"n": 0}

    def load():
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("db down")
        return names[0]

    r = Redactor(load)
    assert "name" in r.redact("ask Old Name")[1]
    r._loaded_at = -1e9                                   # force a refresh: the loader fails, the old list stays
    assert "name" in r.redact("ask Old Name")[1]
    names[0], r._loaded_at = ["New Person"], -1e9
    assert "name" in r.redact("ask New Person")[1] and r.redact("ask Old Name")[1] == []


def test_presidio_spans_are_added_when_enabled(r):
    r._ner = lambda text: [(text.index("Kavya"), text.index("Kavya") + 5)] if "Kavya" in text else []
    out, found = r.redact("Kavya booked my hotel, what is the limit?")
    assert out == "[name removed] booked my hotel, what is the limit?" and found == ["name"]


def test_presidio_missing_falls_back_quietly():
    r = Redactor(None, ner="presidio")                    # not installed in CI
    assert r.redact("My name is Rahul Sharma")[0] == "My name is [name removed]"


def test_chat_masks_a_colleagues_name_from_the_directory(app):
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        hr = Api(c)
        hr.login(*ADMIN)
        admin_name = c.app.state.services.db
        with admin_name.session() as s:
            from claimsense.models import User
            emp = s.query(User).filter(User.role == "employee").first()
            emp_email, other = emp.email, s.query(User).filter(User.role == "admin").first().name
        hr.post("/api/auth/logout")
        e = Api(c)
        e.login(emp_email, EMPLOYEE_PASSWORD)
        r = e.post("/api/chat", json={"message": f"{other} told me my hotel limit is high, what is it?"})
        assert r.status_code == 200
        body = r.json()
        assert "name" in body["redacted"] and other not in body["question"]
        assert body["question"].startswith("[name removed] told me")
