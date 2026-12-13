"""Domestic or international? A question about a trip between Indian cities should be answered from the domestic
travel rules, and one about going abroad from the international ones. Policies usually keep these in separate
clauses with different limits (a business-class threshold of 2.5 hours at home but 6 hours abroad), and the
question rarely says "domestic". This module reads the hint from the places named and steers the search.
"""
from __future__ import annotations

import re

from ..kb.params import CITY_ALIASES, GAZETTEER

TRAVEL = re.compile(r"\b(fly|flies|flying|flew|flights?|air(?:fare|line|port)?s?|plane|business class|economy|"
                    r"premium economy|travel(?:l?ing)?|trips?|tour|visit(?:ing)?)\b", re.I)
# Trains, buses and cabs are domestic by nature, and their clauses say so already: no hint, or it would pull a
# train question towards the domestic *flight* clause.
GROUND = re.compile(r"\b(trains?|rail(?:way)?|3ac|2ac|1ac|ac \d-tier|sleeper|bus(?:es)?|cabs?|taxi|uber|ola|metro|auto)\b", re.I)
SAYS_INTERNATIONAL = re.compile(r"\b(international|abroad|overseas|foreign|outside india|visa|passport)\b", re.I)
SAYS_DOMESTIC = re.compile(r"\b(domestic|within india|inside india|in india|inland)\b", re.I)

# Common destinations outside India (countries and cities). Enough to recognise the usual business trips; a place
# not listed simply gives no hint, and the search works as before.
ABROAD = {
    "usa", "u.s.", "america", "united states", "us", "canada", "mexico", "brazil", "uk", "u.k.", "united kingdom",
    "england", "britain", "ireland", "france", "germany", "netherlands", "belgium", "switzerland", "spain",
    "italy", "portugal", "poland", "sweden", "norway", "denmark", "finland", "europe", "uae", "dubai",
    "abu dhabi", "qatar", "doha", "saudi", "riyadh", "oman", "bahrain", "kuwait", "israel", "egypt", "kenya",
    "south africa", "nigeria", "singapore", "malaysia", "kuala lumpur", "thailand", "bangkok", "vietnam",
    "indonesia", "jakarta", "philippines", "manila", "japan", "tokyo", "china", "beijing", "shanghai",
    "hong kong", "taiwan", "korea", "seoul", "australia", "sydney", "melbourne", "new zealand", "sri lanka",
    "colombo", "nepal", "kathmandu", "bangladesh", "dhaka", "maldives", "bhutan", "london", "paris", "berlin",
    "frankfurt", "munich", "amsterdam", "zurich", "geneva", "new york", "san francisco", "seattle", "chicago",
    "boston", "dallas", "austin", "toronto", "vancouver",
}
_ABROAD_RX = re.compile(r"(?<![\w.])(" + "|".join(sorted((re.escape(p) for p in ABROAD), key=len, reverse=True)) + r")(?![\w])", re.I)

DOMESTIC_HINT = " domestic within India"
INTERNATIONAL_HINT = " international travel abroad"


def _indian_places(params) -> set[str]:
    return GAZETTEER | set(CITY_ALIASES) | set((getattr(params, "cities", None) or {}).keys())


def trip_scope(question: str, params=None) -> str | None:
    """'domestic', 'international' or None when the question gives no hint (or isn't about travel)."""
    q = question.lower()
    if not TRAVEL.search(q) or GROUND.search(q):
        return None
    if SAYS_INTERNATIONAL.search(q):
        return "international"
    # "us" is a word too: count it only when written in capitals ("the US") or with dots
    abroad = [m for m in _ABROAD_RX.finditer(question) if m.group(1).lower() != "us" or m.group(1) == "US"]
    if abroad:
        return "international"
    if SAYS_DOMESTIC.search(q):
        return "domestic"
    places = _indian_places(params)
    if any(re.search(rf"(?<![\w]){re.escape(p)}(?![\w])", q) for p in places):
        return "domestic"
    return None


def hint(scope: str | None) -> str:
    return DOMESTIC_HINT if scope == "domestic" else INTERNATIONAL_HINT if scope == "international" else ""
