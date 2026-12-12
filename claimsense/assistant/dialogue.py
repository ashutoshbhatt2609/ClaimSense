"""Multi-turn handling: rewrite follow-ups into standalone questions and ask for details only when they matter.

Whether a detail matters is read from the retrieved clause itself (does its answer change with grade or city
tier?), not from a hard-coded keyword list, so it keeps working when HR uploads new policies.
"""
from __future__ import annotations

import re

FOLLOWUP_START = ("and ", "what if", "what about", "how about", "also ", "but ", "then ", "if i ",
                  "if my ", "same for", "is that", "does that", "does it", "is it", "can i also")
PRONOUNS = {"it", "that", "this", "those", "them", "they", "same"}


def is_followup(msg: str, last_q: str | None) -> bool:
    if not last_q:
        return False
    low = msg.lower().strip()
    if low.startswith(FOLLOWUP_START):
        return True
    words = re.findall(r"[a-z']+", low)
    return len(words) <= 7 and bool(PRONOUNS & set(words))


def standalone(msg: str, state: dict) -> str:
    """Cheap, rule-based rewrite: no LLM call is spent on it."""
    if is_followup(msg, state.get("last_q")):
        return f"{state['last_q']} Follow-up: {msg.strip()}"
    return msg.strip()


def missing_details(hits, grade: str | None, tier: str | None) -> list[str]:
    """Details the top clause needs that we do not have yet."""
    if not hits:
        return []
    top = hits[0].clause
    need = []
    if top.depends_tier and not tier:
        need.append("city")
    if top.depends_grade and not grade:
        need.append("grade")
    return need


def clarify_text(missing: list[str], params) -> str:
    tiers = " or ".join(params.tier_label(t) for t in params.tiers)
    span = f"{params.grades[0]} to {params.grades[-1]}" if params.grades else ""
    if missing == ["city"]:
        return f"Which city is this for? The limit depends on whether it is a {tiers} city."
    if missing == ["grade"]:
        return f"What is your grade ({span})? The entitlement depends on it."
    return f"Which city is this for, and what is your grade ({span})? The limit depends on both."
