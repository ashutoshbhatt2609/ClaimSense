"""Small text helpers shared across modules: tokenising, sentence splitting, numbers."""
from __future__ import annotations

import re

STOP = set("""
a an the and or of to in on for at by with from is are was were be been am i me my we our you your
it its this that these those can could may might will would shall should do does did how what when
where which who whom why if so as not no up down any some than then there here about into over under
per get got have has had just also please tell want need able many much allowed company work
""".split())

_TOKEN = re.compile(r"[a-z0-9]+")
_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def norm(text: str) -> str:
    return text.lower().replace("₹", " rs ").replace("–", "-")


SYNONYMS = {
    "lose": "lost", "losing": "lose", "misplaced": "lost", "taxi": "cab", "uber": "cab", "ola": "cab",
    "rapido": "cab", "hotels": "hotel", "accommodation": "hotel", "lodging": "hotel", "food": "meal",
    "flights": "flight", "fly": "flight", "airfare": "flight", "plane": "flight", "airline": "flight", "airlines": "flight",
    "longer": "long", "used": "use", "using": "use", "twice": "time", "documents": "document", "docs": "document", "paperwork": "document", "reimburse": "reimbursed", "refund": "reimbursed",
    "wifi": "internet", "broadband": "internet", "petrol": "mileage", "bike": "two",
    "bangalore": "bengaluru", "max": "cap", "maximum": "cap", "limit": "cap", "daily": "day",
    "beer": "alcohol", "wine": "alcohol", "liquor": "alcohol", "drinks": "alcohol", "dinner": "meal",
    "lunch": "meal", "submit": "submitted", "submission": "submitted", "late": "deadline", "medical": "health", "checkup": "check", "salary": "salary",
}


def stem(tok: str) -> str:
    if tok.endswith("ies") and len(tok) > 4:
        return tok[:-3] + "y"
    if len(tok) > 5 and tok.endswith("ing"):
        return tok[:-3]
    if len(tok) >= 5 and tok.endswith("ed"):        # "added" -> "add", "booked" -> "book"
        return tok[:-2]
    if tok.endswith("s") and not tok.endswith("ss") and len(tok) > 3:
        return tok[:-1]
    return tok


def tokens(text: str, keep_stop: bool = False) -> list[str]:
    out = []
    for t in _TOKEN.findall(norm(text)):
        if not keep_stop and t in STOP:
            continue
        if len(t) == 1 and t.isalpha():            # the "s" of "client's" carries no meaning
            continue
        t = SYNONYMS.get(t, t)
        t = SYNONYMS.get(t, t)
        out.append(stem(t))
    return out


# Translate employee vocabulary only for retrieval. Preserve the original wording
# for conversation history, cache identity, grounding and the model prompt.
_SEARCH_PHRASES = [
    (r"\b(?:most|maximum) (?:i|we) can spend\b", "spending cap"),
    (r"\bhow much (?:can|could|may) (?:i|we) claim\b", "limit"),
    (r"\bkilomet(?:re|er)s?\b", "km"),
    (r"\broom\b(?=.{0,35}\b(?:night|nightly|overnight)\b)", "hotel room"),
    (r"\b(?:accommodation|lodging|hotel) allowance\b", "hotel cap"),
    (r"\b(?:photo(?:graph)?|picture|scan)\s+of\s+(?:(?:a|the|my|our)\s+)?(?:bill|invoice|receipt)\b", "photo of receipt"),
    (r"\b(?:online|training) courses?\b", "learning courses"),
    (r"\byearly\b", "per year"),
    (r"\b(?:work(?:ing)? remotely|remote work(?:ing)?)\b", "work from home"),
]
_SEARCH_PATTERNS = [(re.compile(pattern, re.I), replacement) for pattern, replacement in _SEARCH_PHRASES]


def search_wording(text: str) -> str:
    # A scooter can also be the subject of a parking or equipment question.
    if re.search(r"\b(?:km|kilomet(?:re|er)s?|mileage|rode|riding)\b", text, re.I):
        text = re.sub(r"\b(?:scooter|motorbike|motorcycle)s?\b", "two-wheeler", text, flags=re.I)
    for pattern, replacement in _SEARCH_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z₹])", text.strip())
    return [p.strip() for p in parts if p.strip()]


def numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in _NUM.findall(text)}


def est_tokens(text: str) -> int:
    """Rough token count (~4 characters per token) used when the provider reports none."""
    return max(1, (len(text) + 3) // 4)
