"""Model router: the cheap model by default, the stronger model only when the question needs it."""
from __future__ import annotations

import re

HARD = re.compile(r"\b(compare|difference|versus|vs\.?|both|total|altogether|calculate|how much in all|"
                  r"for \d+ (nights|days)|unless|except|exception|combined|overall|instead)\b", re.I)


def route(question: str, hits, settings, levers) -> tuple[str, str]:
    if not levers.routing:
        return settings.model_strong, "routing off"
    reasons = []
    if len(question.split()) > 28:
        reasons.append("long question")
    if question.count("?") > 1 or " and also " in question.lower():
        reasons.append("several questions")
    if HARD.search(question):
        reasons.append("comparison or calculation")
    if any(h.superseded_by for h in hits):
        reasons.append("amended clause")
    top = hits[:3]
    if levers.retrieval and hits and hits[0].score < 0.4:      # rerank scores only mean something when tuned
        reasons.append("weak retrieval")
    if len({h.clause.policy for h in top}) > 1 and (not levers.retrieval or top[-1].score >= 0.5):
        reasons.append("spans policies")
    if reasons:
        return settings.model_strong, ", ".join(reasons)
    return settings.model_lite, "simple lookup"
