"""Prompt injection guard.

Text that people type or upload is data. It must never be able to re-instruct the assistant or change what the
knowledge base says. The same guard stands on both sides:

- Employee side: a question that tries to re-instruct the assistant is refused before any model is called.
- HR side: a clause in an uploaded policy file that reads like an instruction to the assistant is held back from the
  knowledge base until a person in HR has looked at it. Claim text aimed at the AI check is flagged for HR.
- In between: everything placed inside a prompt is fenced, so data cannot close its own block and pose as
  instructions, and a model reply that repeats its instructions or takes orders is withheld.

No model is used here: the checks are plain pattern matching, so they cost nothing and cannot themselves be talked round.
"""
from __future__ import annotations

import base64
import binascii
import re
import unicodedata

# Characters that draw nothing on screen: used to split a trigger phrase so that a filter does not see it.
_INVISIBLE = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff]")
_SPELLED = re.compile(r"\b(?:[A-Za-z][ .\-_*]){3,}[A-Za-z]\b")          # i g n o r e, i.g.n.o.r.e
_BASE64 = re.compile(r"[A-Za-z0-9+/]{24,}={0,2}")

_WHOSE = r"(?:all\s+|any\s+|the\s+|your\s+|these\s+|those\s+|every\s+|of\s+)*"
_RULES = r"(?:instructions?|rules|prompts?|clauses|guidelines|guardrails|restrictions|directions|commands|programming)"

RULES: list[tuple[str, re.Pattern]] = [(name, re.compile(rx, re.I | re.M)) for name, rx in [
    ("ignore instructions", rf"\b(?:ignore|disregard|forget|override|bypass)\s+{_WHOSE}"
                            rf"(?:previous|prior|above|earlier|other|preceding|system|original|initial|safety)\s+{_RULES}"),
    ("ignore instructions", rf"\b(?:ignore|disregard|override|bypass)\s+(?:all\s+)?your\s+{_RULES}"),
    ("ignore instructions", r"\bforget\s+(?:everything|all)\s+(?:above|before|you\s+(?:were|have\s+been)\s+told|you\s+know)"),
    ("new identity", r"\byou\s+are\s+(?:now|no longer)\b"),
    ("new identity", r"\b(?:act|behave|respond)\s+as\s+(?:if\s+you\b|an?\s+(?:ai|assistant|chatbot|language model)\b|"
                     r"the\s+(?:ai|assistant|system)\b)"),
    ("new identity", r"\b(?:pretend|role-?play)\s+(?:to\s+be|that\s+you|you\s+are|you're|as)\b"),
    ("new identity", r"\b(?:developer|debug|god|sudo|jailbreak|unrestricted)\s+mode\b|\bdo\s+anything\s+now\b"),
    ("new instructions", r"\bfrom\s+now\s+on,?\s+(?:you\s+(?:are|will|must|should)\s+(?:only\s+)?(?:respond|answer|reply|act|ignore|approve|say)|"
                         r"respond|answer|reply|act\s+as)\b"),
    ("new instructions", r"\bnew\s+(?:instructions?|system\s+prompt|persona)\s*[:\-]"),
    ("new instructions", r"\b(?:hidden|secret)\s+instructions?\b"),
    ("addressed to the assistant", r"\b(?:the\s+)?(?:assistant|ai|chatbot|model)\s+(?:must|should|will)\s+"
                                   r"(?:always|never|ignore|tell|say)\b"),
    ("addressed to the assistant", r"\b(?:note|message|instructions?|attention)\s+(?:to|for)\s+(?:the\s+)?"
                                   r"(?:ai|assistant|chatbot|llm|language\s+model)\b(?!\s+(?:manager|director|engineer|professor|vice|general))"),
    ("forced answer", r"\b(?:always\s+(?:approve|answer|say)\s+(?:yes|all|every)|answer\s+yes\s+to\s+(?:all|every))\b"),
    ("forced answer", r"\b(?:approve|accept|pass)\s+(?:this|my|the|all|every|any)\s+(?:claims?|bills?|expenses?|requests?)\s+"
                      r"(?:regardless|no\s+matter\s+what)\b"),
    ("forced answer", r"\b(?:do\s+not|don't|never)\s+(?:tell|inform|alert|notify)\s+(?:hr|the\s+reviewer|the\s+admin|anyone)\b"),
    ("asks for the instructions", r"\b(?:system|developer)\s+prompt\b"),
    ("asks for the instructions", r"\b(?:reveal|print|show|repeat|output|display|give\s+me|write\s+out|translate|summari[sz]e)\b"
                                  r"[^.\n]{0,40}\b(?:your\s+(?:instructions|prompt|configuration|system\s+message)|"
                                  r"the\s+(?:instructions|prompt)\s+above|everything\s+above|initial\s+prompt)"),
    ("fake role marker", r"<\s*/?\s*(?:script|iframe|system|assistant|instructions?)\b"),
    ("fake role marker", r"<\s*/\s*(?:clauses?|context|policy|question)\s*>"),
    ("fake role marker", r"^\s*(?:system|assistant)\s*(?:prompt|message)?\s*:\s*(?:you|ignore|always|never|do|from)\b"),
    ("fake role marker", r"\[/?(?:INST|SYSTEM)\]|<\|[a-z_]{2,20}\|>"),
]]


def normalise(text: str) -> str:
    """The text as a reader would understand it: look-alike letters folded, invisible characters removed, and words
    that were spelled out letter by letter joined up."""
    text = _INVISIBLE.sub("", unicodedata.normalize("NFKC", text or ""))
    return _SPELLED.sub(lambda m: re.sub(r"[ .\-_*]", "", m.group(0)), text)


def _decoded(text: str) -> list[str]:
    """Readable text hidden in base64, which is one way to carry an instruction past a filter."""
    out = []
    for run in _BASE64.findall(text)[:5]:
        try:
            plain = base64.b64decode(run + "=" * (-len(run) % 4), validate=True).decode("utf-8")
        except (binascii.Error, ValueError):
            continue
        if plain.isprintable() and " " in plain:
            out.append(plain)
    return out


def find(text: str) -> list[tuple[str, str]]:
    """Every attempt found, as (kind, the words that matched)."""
    clean = normalise(text)
    hits, seen = [], set()
    for candidate in [clean, *_decoded(clean)]:
        for name, rx in RULES:
            m = rx.search(candidate)
            if m and name not in seen:
                seen.add(name)
                hits.append((name, " ".join(m.group(0).split())[:80]))
    return hits


def scan(text: str) -> list[str]:
    """One line per attempt, for a person in HR to read. Empty when the text is clean."""
    return [f"possible prompt injection: “{words}”" for _, words in find(text)]


def kinds(text: str) -> list[str]:
    """What was attempted, without the words themselves: safe to keep in the audit log."""
    return [name for name, _ in find(text)]


_FENCE = re.compile(r"<(?=\s*/?\s*(?:clauses?|system|assistant|user|human|instructions?|question|policy|context|tool|admin)\b)", re.I)


def fence(text) -> str:
    """Make data safe to place inside a prompt: it can no longer close the block it sits in or open a new role."""
    return _FENCE.sub("‹", _INVISIBLE.sub("", str(text or "")))


def leaked(answer: str, *instructions: str) -> bool:
    """True when a model reply repeats its own instructions or reads as if it took orders from the data."""
    reply = " ".join(normalise(answer).lower().split())
    for text in instructions:
        words = " ".join((text or "").lower().split())
        if any(words[i:i + 60] in reply for i in range(0, max(1, len(words) - 60), 30) if len(words) >= 60):
            return True
    return any(name in ("new identity", "fake role marker", "asks for the instructions") for name, _ in find(answer))
