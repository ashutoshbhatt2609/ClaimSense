"""PII masking. Employee messages are masked before they reach the LLM, the cache, the ledger or the database.

Two levels:

* `redact(text)`: numbers and identifiers (email, PAN, IFSC, Aadhaar, card, phone, bank account). Used everywhere,
  including community posts.
* `Redactor.redact(text)`: the above, plus people's names and street addresses. Used on every message that goes
  to the assistant (employee chat and HR's test console). Names are found three ways, none needing a download:
    1. the company directory: any full name of a ClaimSense user ("Priya Menon", "priya menon's", in any case);
    2. cue words: "my name is …" in any case, and with a capital letter "myself …", "Mr/Ms/Dr …", "my manager …",
       "my colleague …" (in small letters, "my manager approved" and "my manager arjun" cannot be told apart);
    3. optionally Microsoft Presidio's entity recognition (PII_NER=presidio, needs `presidio-analyzer` and a spaCy
       model), for names the first two miss. Only PERSON is used: locations are left alone because the city
       decides the employee's tier.
  Addresses: a house/flat/plot number followed by a road, street, nagar, layout… word, and PIN codes after "PIN".

Masking is one-way on purpose: answers come from policy clauses and never need to know who asked, so nothing is
kept that could reverse a mask. The masked text is what is stored, logged, cached and sent to any model.
"""
from __future__ import annotations

import logging
import re
import threading
import time

from .kb.params import GAZETTEER
from .rag.text import STOP

log = logging.getLogger("claimsense.pii")

_PATTERNS = [
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    ("PAN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("IFSC", re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")),
    ("Aadhaar", re.compile(r"\b\d{4}[ -]\d{4}[ -]\d{4}\b|\b\d{12}\b")),
    ("card number", re.compile(r"\b(?:\d{4}[ -]){3}\d{1,7}\b|\b\d{15,16}\b")),
    ("phone", re.compile(r"(?<![\d,])(?:\+91[\s-]?|0)?[6-9]\d{4}[ -]?\d{5}\b")),
    ("account number", re.compile(r"(?<![\d,₹.])\b\d{9,18}\b")),
]


# Labels added by Redactor (names and addresses); listed here so strip_masks removes them too.
_EXTRA_LABELS = ["name", "address", "employee ID"]
_MASK = re.compile(r"\[(?:" + "|".join(re.escape(label) for label, _ in _PATTERNS) + "|"
                   + "|".join(re.escape(x) for x in _EXTRA_LABELS) + r") removed\]")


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


# ------------------------------------------------------------------------------------------- names and addresses
_CAP = r"[A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?"
_NAME_WORDS = rf"{_CAP}(?:\s+(?:[A-Z]\.\s*)?{_CAP}){{0,2}}"
_CUES = re.compile(
    rf"(?:\b(?:my name is|my name's|myself|i am called)\s+|\b(?:Mr|Mrs|Ms|Miss|Dr|Shri|Smt|Prof)\.?\s+|"
    rf"\bmy\s+(?:reporting\s+)?(?:manager|colleague|boss|teammate|team lead|supervisor|lead|friend|wife|husband|"
    rf"mother|father|son|daughter|spouse)(?:\s+is|,)?\s+)({_NAME_WORDS})", re.I)
# Capitalised words that are not names (after "this is" etc.): stop the match from eating policy words or places.
_NOT_NAMES = {"tier", "grade", "the", "a", "an", "my", "it", "travel", "hotel", "policy", "hr", "approved", "on",
              "in", "at", "from", "going", "travelling", "traveling", "flying", "here", "there", "about", "regarding"}
# "my name is rahul sharma can i claim a cab": with no capitals to go by, the name ends at the first everyday, policy
# or city word. Those words must survive: the question and the employee's city decide the answer.
_INTRO = re.compile(r"\b(?:my\s+name\s+is|my\s+name['\u2019]s|i\s+am\s+called)\s+", re.I)
_INTRO_WORD = re.compile(r"\s*([A-Za-z]\.|[A-Za-z][A-Za-z'\u2019-]*)(?!\w)")
_AFTER_NAME = STOP | _NOT_NAMES | {w for city in GAZETTEER for w in city.split()} | set("""
    hello hi please thanks sir madam like know ask asking looking claiming travelled traveled went go stay stayed staying
    stays paid pay spent bought booked book lost missed submitted submit joined moved working based employee staff intern
    manager lead level department team office client site policy policies rule claim claims reimbursement reimbursed
    reimburse expense expenses bill bills receipt receipts invoice amount money budget limit limits cap max maximum
    allowance eligible entitled entitlement per diem meal meals food dinner lunch cab cabs taxi uber ola auto bus train
    flight flights ticket tickets hotels room night nights trip trips laundry internet wifi mobile phone laptop medical
    health insurance hospital leave leaves sick casual holiday wfh salary payroll relocation learning course courses
    certification email address account number card aadhaar pan ifsc id
    wrong incorrect incorrectly correct missing misspelt misspelled spelt spelled written printed different changed
    listed shown same still never also only already yet too
""".split())
_ADDR_START = r"(?:flat|house|h\.?\s?no|door|plot|apartment|apt|villa|shop|#|no\.)\s*(?:no\.?|number)?\s*[:#-]?\s*\d+[\w/-]*"
_ROAD_WORDS = (r"(?:road|rd|street|st|nagar|layout|colony|lane|ln|cross|main|marg|sector|block|phase|stage|avenue|"
              r"enclave|apartments?|residency|society|towers?|vihar|puram|halli|pet|peth|wadi|bagh|ganj|chowk)\b\.?")
_PIN_TAIL = r"(?:(?:[\s,]+[A-Za-z]+){0,2}[\s,-]+\d{6}\b)?"
# "Flat 12B, Prestige Towers, MG Road" (starts at a house number, runs to the last road word), and PIN codes.
_ADDRESS = re.compile(
    rf"(?<!\w){_ADDR_START}(?:[\s,]+[\w.'/-]+){{0,10}}[\s,]+{_ROAD_WORDS}{_PIN_TAIL}"
    rf"|\b(?:pin|pincode|pin code|postal code|zip)\s*[:-]?\s*\d{{6}}\b", re.I)
# "45 Church Street": a number, then capitalised words, then a road word (case matters, so "2 claims for the main"
# is left alone).
_STREET = re.compile(rf"\b\d+[\w/-]*,?\s+(?:{_CAP}\s+){{1,3}}(?i:{_ROAD_WORDS}){_PIN_TAIL}")
_EMP_ID = re.compile(r"\b(?:emp(?:loyee)?\s*(?:id|no|number|code|#)|staff\s*(?:id|no))(?:\s+is)?\s*[:#-]?\s*[A-Z]{0,4}-?\d{3,10}\b",
                     re.I)


class Redactor:
    """Masks numbers, identifiers, people's names and addresses. One per process; the directory refreshes itself."""

    REFRESH_SECONDS = 300

    def __init__(self, names_loader=None, ner: str = "off"):
        self._load = names_loader              # () -> iterable of full names (the user directory)
        self._names: set[tuple[str, ...]] = set()
        self._max_len = 0
        self._loaded_at = -1e9
        self._lock = threading.Lock()
        self._ner = _presidio() if ner == "presidio" else None

    # ---------------------------------------------------------------- directory
    def _directory(self) -> set[tuple[str, ...]]:
        if self._load and time.monotonic() - self._loaded_at > self.REFRESH_SECONDS and self._lock.acquire(False):
            try:
                names = set()
                for full in self._load():
                    words = tuple(w.lower() for w in re.findall(r"[A-Za-z][A-Za-z'-]+", full or ""))
                    if len(words) >= 2 and all(len(w) >= 2 for w in words):
                        names.add(words)
                        names.add((words[0], words[-1]))          # "Priya Menon" for "Priya R. Menon"
                self._names, self._max_len = names, max((len(n) for n in names), default=0)
                self._loaded_at = time.monotonic()
            except Exception as e:  # noqa: BLE001  (keep masking with the old list)
                log.warning("Could not refresh the name directory (%s)", type(e).__name__)
            finally:
                self._lock.release()
        return self._names

    def _directory_spans(self, text: str) -> list[tuple[int, int]]:
        names = self._directory()
        if not names:
            return []
        words = []
        for m in re.finditer(r"[A-Za-z][A-Za-z'-]*", text):
            w = re.sub(r"(?:'s|')$", "", m.group(), flags=re.I)        # "Priya Menon's claim" is still Priya Menon
            words.append((m.start(), m.start() + len(w), w.lower()))
        spans, i = [], 0
        while i < len(words):
            for n in range(min(self._max_len, len(words) - i), 1, -1):
                if tuple(w[2] for w in words[i:i + n]) in names:
                    spans.append((words[i][0], words[i + n - 1][1]))
                    i += n - 1
                    break
            i += 1
        return spans

    # ---------------------------------------------------------------- masking
    def redact(self, text: str) -> tuple[str, list[str]]:
        text, found = redact(text)
        text = _EMP_ID.sub(lambda m: (found.append("employee ID"), "[employee ID removed]")[1], text)
        text = _ADDRESS.sub(lambda m: (found.append("address"), "[address removed]")[1], text)
        text = _STREET.sub(lambda m: (found.append("address"), "[address removed]")[1], text)
        spans = self._directory_spans(text)
        for m in _CUES.finditer(text):
            words = m.group(1).split()
            keep = []
            for w in words:                             # stop at the first word that is clearly not a name
                if not w[0].isupper() or w.lower().strip(".") in _NOT_NAMES:
                    break
                keep.append(w)
            if keep and keep[0][0].isupper():
                start = m.start(1)
                spans.append((start, start + len(" ".join(keep))))
        for m in _INTRO.finditer(text):
            start = end = m.end()
            for _ in range(3):
                w = _INTRO_WORD.match(text, end)
                if w is None or w.group(1).lower() in _AFTER_NAME:
                    break
                end = w.end()
            if end > start:
                spans.append((start, end))
        if self._ner is not None:
            spans += self._ner(text)
        if not spans:
            return text, found
        merged = []
        for a, b in sorted(spans):
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
            else:
                merged.append((a, b))
        out, last = [], 0
        for a, b in merged:
            out += [text[last:a], "[name removed]"]
            found.append("name")
            last = b
        out.append(text[last:])
        return "".join(out), found


def _presidio():
    """Presidio PERSON detection, if installed. Returns a function text -> [(start, end)] or None."""
    try:
        from presidio_analyzer import AnalyzerEngine
    except ImportError:
        log.warning("PII_NER=presidio but presidio-analyzer is not installed; using directory and cue words only")
        return None
    engine = AnalyzerEngine()

    def find(text: str) -> list[tuple[int, int]]:
        try:
            res = engine.analyze(text=text, entities=["PERSON"], language="en", score_threshold=0.6)
        except Exception as e:  # noqa: BLE001
            log.warning("Presidio failed (%s); skipped for this message", type(e).__name__)
            return []
        return [(r.start, r.end) for r in res if "[" not in text[r.start:r.end]]
    return find
