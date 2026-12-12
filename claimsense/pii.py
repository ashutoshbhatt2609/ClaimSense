"""PII masking. Employee messages are masked before they reach the LLM, the cache, the ledger or the database."""
from __future__ import annotations

import re

_PATTERNS = [
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    ("PAN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("IFSC", re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")),
    ("Aadhaar", re.compile(r"\b\d{4}[ -]\d{4}[ -]\d{4}\b|\b\d{12}\b")),
    ("card number", re.compile(r"\b(?:\d{4}[ -]){3}\d{1,7}\b|\b\d{15,16}\b")),
    ("phone", re.compile(r"(?<![\d,])(?:\+91[\s-]?|0)?[6-9]\d{9}\b")),
    ("account number", re.compile(r"(?<![\d,₹.])\b\d{9,18}\b")),
]


_MASK = re.compile(r"\[(?:" + "|".join(re.escape(label) for label, _ in _PATTERNS) + r") removed\]")


def strip_masks(text: str) -> str:
    """Drop the "[phone removed]" style masks before search and generation.

    The mask words ("phone", "card", "account number") would otherwise match unrelated policy clauses, such as
    the mobile bill rule for "My phone is …, what is my hotel limit?".
    """
    return re.sub(r"\s+([,.;:?!])", r"\1", " ".join(_MASK.sub(" ", text).split()))


def redact(text: str) -> tuple[str, list[str]]:
    """Return the masked text and the kinds of data that were removed."""
    found: list[str] = []
    for label, rx in _PATTERNS:
        def _sub(_m, label=label):
            found.append(label)
            return f"[{label} removed]"
        text = rx.sub(_sub, text)
    return text, found
