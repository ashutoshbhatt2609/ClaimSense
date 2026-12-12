"""Grounding check: the answer must cite a retrieved clause, and every number in it must appear in what it cites."""
from __future__ import annotations

import re

from ..rag.text import numbers, tokens


def _strip_labels(text: str, params) -> str:
    """Remove clause ids, grade and tier labels (TRV-3.1, L3, Tier-1) so their digits are not taken for amounts."""
    text = re.sub(r"\b[A-Z]{2,8}-\d[\w.\-]*", " ", text)
    if params is None:
        return re.sub(r"\b(L[1-9]|tier-?\d)\b", " ", text, flags=re.I)
    text = params._grade_one.sub(" ", text)
    for _, rx in params._tier_rx:
        text = rx.sub(" ", text)
    return text


def check(answer: str, citations: list[str], hits, params=None) -> tuple[bool, str]:
    by_id = {h.clause.id: h.clause for h in hits}
    cited = [by_id[c] for c in citations if c in by_id]
    if not cited:
        return False, "no valid citation"
    source = " ".join(c.text for c in cited)
    extra = numbers(_strip_labels(answer, params)) - numbers(source)
    if extra:
        return False, f"numbers not in cited clause: {sorted(extra)}"
    a = set(tokens(answer))
    if a and len(a & set(tokens(source))) / len(a) < 0.5:
        return False, "answer drifts from cited clause"
    return True, "ok"
