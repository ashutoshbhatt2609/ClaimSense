"""L0 answers: "What is my hotel limit?" answered straight from the published limits table, with no model call.

When HR publishes, every money limit is extracted and tied to the grades and city tier it applies to
(kb/annotate.extract_limits). For a plain limit lookup we already know the employee's grade and tier, so if the
best-matching clause holds exactly one limit for them, the answer is that number plus the policy sentence it
comes from. It is free, instant and deterministic, and it still goes through the same grounding check.

Deliberately conservative: anything that needs reasoning goes to the model instead —
comparisons and totals, several questions, amended clauses, a grade the clause does not cover, thresholds
("flights over 6 hours"), questions that already contain an amount ("can I claim ₹5,000?"), or a clause with
more than one limit that fits (e.g. a hotel cap and a laundry cap).
"""
from __future__ import annotations

import re

from ..rag.text import sentences, tokens
from .router import HARD

ASKS_LIMIT = re.compile(
    r"\b(how much|limit|limits|cap|capped|maximum|max|allowance|allowed|entitle\w*|eligible amount|up to|"
    r"ceiling|per diem|daily allowance|rate|budget)\b", re.I)
NOT_LOOKUP = re.compile(
    r"(₹|\brs\.?\s?\d|\binr\s?\d|\d{3,}|\b(document|receipt|bill|invoice|proof|when|how long|how many|which class|"
    r"business class|why|process|approve|approval|submit|deadline|exceed|over the|more than|above|beyond|lose|lost)\b)",
    re.I)


_MONEY = re.compile(r"₹|\brs\b|\binr\b", re.I)

# Words that say "I want a number", not what the number is about.
_ASK_WORDS = set(tokens("what whats is my the a an for of on in to how much limit limits cap capped maximum max "
                        "allowance allowed entitled entitlement eligible amount up ceiling rate budget can i "
                        "claim reimbursement reimbursed reimburse spend get per there any do does our employee "
                        "company policy"))


def without_city(question: str, params, clauses=()) -> str:
    """The question without its city names, for finding the clause. In "hotel limit in Pune" the city decides which
    amount applies, not which rule to read; left in, it pulls up the clause that merely lists the cities. A city that
    some clause sets an amount of its own for stays."""
    rx = params._city_rx
    if not rx or not rx.search(question):
        return question
    own = set()
    for c in clauses:
        for s in sentences(c.text):
            if _MONEY.search(s):
                own |= {params.canonical_city(m.group(1)) for m in rx.finditer(s)}
    return rx.sub(lambda m: m.group(0) if params.canonical_city(m.group(1)) in own else " ", question)


def only_changes_city(question: str, params) -> bool:
    """A follow-up such as "And in Mysuru?": the same question again, for another city."""
    return (params.find_city(question) is not None and not HARD.search(question) and not NOT_LOOKUP.search(question)
            and not set(tokens(without_city(question, params))) - _ASK_WORDS)


def on_topic(question: str, clause, params) -> bool:
    """Every subject word of the question (hotel, night, learning, daily...) must appear in the clause; city and
    grade names are ignored. Stops a confident number from the wrong clause ("daily allowance" → relocation)."""
    words = [w for w in set(tokens(without_city(question, params))) - _ASK_WORDS
             if not params.find_city(w) and not params.find_grade(w.upper())]
    have = set(tokens(clause.title + " " + clause.text))
    return bool(words) and all(w in have for w in words)


def _inr(x: float) -> str:
    """Indian digit grouping: 3500 → 3,500; 150000 → 1,50,000."""
    whole, frac = f"{x:.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    while len(head) > 2:
        tail, head = head[-2:] + "," + tail, head[:-2]
    s = (head + "," + tail) if head else tail
    return s + ("" if frac == "00" else "." + frac)


def is_lookup(question: str) -> bool:
    q = question.strip()
    return (bool(ASKS_LIMIT.search(q)) and not HARD.search(q) and not NOT_LOOKUP.search(q)
            and q.count("?") <= 1 and " and " not in q.lower() and len(q.split()) <= 20)


def answer(question: str, hits, limits: list[dict], grade: str | None, tier: str | None, params):
    """(answer, clause_id, reason) when a limit lookup has exactly one answer for this employee, else None."""
    if not grade or not hits or not is_lookup(question):
        return None
    if any(h.superseded_by for h in hits) or any(h.clause.supersedes for h in hits[:1]):
        return None                                    # amendments need the model to explain what changed
    clause = hits[0].clause
    if not on_topic(question, clause, params):
        return None
    if clause.grades and grade not in clause.grades:
        return None                                    # "not eligible" answers are worded by the model
    rows = []
    for lim in limits:
        if lim["clause"] != clause.id or lim["kind"] not in ("cap", "amount"):
            continue
        if lim["grades"] and grade not in lim["grades"]:
            continue
        if lim["tier"] and lim["tier"] != tier:
            continue
        if not lim["tier"] and tier is None and len(clause.tiers) > 1 and len(clause.tiers) < len(params.tiers):
            continue
        rows.append(lim)
    if len({(r["amount"], r["unit"]) for r in rows}) != 1:
        return None
    lim = rows[0]
    who = f"grade {grade}" + (f" in {params.tier_label(tier)} cities" if lim["tier"] else "")
    per = f" per {lim['unit']}" if lim["unit"] else ""
    text = f"For {who}, the limit is ₹{_inr(lim['amount'])}{per}. The policy says: \"{lim['text'].strip()}\""
    return text, clause.id, f"rules: limit read from {clause.id}, no model call"
