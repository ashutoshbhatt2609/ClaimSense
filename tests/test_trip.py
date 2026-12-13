"""Domestic vs international trip detection, used to pick the right travel clause."""
import pytest

from claimsense.assistant.trip import hint, trip_scope


@pytest.mark.parametrize("q,expected", [
    ("Can I fly business class to Chennai?", "domestic"),
    ("Flight from Mumbai to Kolkata, which class?", "domestic"),
    ("domestic flight booking rules", "domestic"),
    ("Can I fly business class to London?", "international"),
    ("flight from Pune to Dubai", "international"),
    ("Do I need approval to travel to Singapore?", "international"),
    ("Is a trip to the US office covered?", "international"),
    ("Do I need a visa letter for my trip?", "international"),
    ("Can I fly business class?", None),                         # no place named: no hint
    ("can you help us with flights", None),                     # "us" the word, not the USA
    ("Which train class can I book to Mysuru?", None),          # ground travel: no hint
    ("What is the cab limit in Pune?", None),
    ("What is my hotel limit?", None),                           # not about travel between places
])
def test_trip_scope(q, expected):
    assert trip_scope(q) == expected


def test_hint_text():
    assert "domestic" in hint("domestic") and "international" in hint("international") and hint(None) == ""
