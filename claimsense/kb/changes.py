"""What changed between two versions of the policy, clause by clause, so that people see it and do not have to look for it.

HR sees it before publishing (the draft against the live version). Employees see it afterwards, for a month (what is live
now against what was live a month ago). Everything is worked out from the stored versions; no model is asked.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from functools import lru_cache

from ..db import utcnow

FRESH_DAYS = 30
AROUND = 12                     # words of the same sentence shown on each side of a change
FIELDS = (("grades", "Grades"), ("tiers", "City tiers"), ("claims", "Category"), ("supersedes", "Replaces"),
          ("effective_from", "Effective date"))


@lru_cache(maxsize=1024)
def _word_diff(old: str, new: str) -> tuple:
    a, b = (re.findall(r"\s+|[^\s]+", t) for t in (old, new))
    ops: list[list] = []
    found = SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    for i, (op, a1, a2, b1, b2) in enumerate(found):
        # a word or two left standing between two changes is noise: a rewritten sentence reads better as a whole
        stray = op == "equal" and 0 < i < len(found) - 1 and b2 - b1 <= 5
        same = op == "equal" and not stray
        if ops and not same and not ops[-1][0]:
            ops[-1][2], ops[-1][4] = a2, b2
        else:
            ops.append([same, a1, a2, b1, b2])
    out = []
    for same, a1, a2, b1, b2 in ops:
        parts = ((b[b1:b2], "same"),) if same else ((a[a1:a2], "removed"), (b[b1:b2], "added"))
        out += [("".join(words), kind) for words, kind in parts if words]
    return tuple(out)


def word_diff(old: str, new: str) -> list[dict]:
    """The new text with the old one folded in: a list of {"text", "is": "same" | "added" | "removed"}."""
    return [{"text": text, "is": kind} for text, kind in _word_diff(old, new)]


def with_diff(change: dict | None, body: str) -> dict | None:
    """A change as the screens want it: marked words in place of the old text. Slow on long texts, so done only when shown."""
    if change is None:
        return None
    was = change["was"]
    return {k: v for k, v in change.items() if k != "was"} | {"diff": word_diff(was, body) if was is not None else []}


def _ends(word: str) -> bool:
    return word.rstrip("\"')”’").endswith((".", "!", "?")) and not re.fullmatch(r"(?i)(rs|no|dr|mr|ms|e\.g|i\.e)\.", word)


def _tail(words: list[str]) -> str:
    """The start of the sentence that these words lead into."""
    start = next((k + 1 for k in range(len(words) - 1, -1, -1) if _ends(words[k])), 0)
    return " ".join(words[start:] if len(words) - start <= AROUND else ["…", *words[-AROUND // 2:]])


def _head(words: list[str]) -> str:
    """The rest of the sentence that these words finish."""
    end = next((k + 1 for k, w in enumerate(words) if _ends(w)), len(words))
    return " ".join(words[:end] if end <= AROUND else [*words[:AROUND // 2], "…"])


def brief(diff: list[dict]) -> dict:
    """The first change alone, inside its own sentence: {"now", "old"} for a list that has no room for the clause. Only a
    long sentence is cut, and then it shows where."""
    i = next((i for i, p in enumerate(diff) if p["is"] != "same"), None)
    if i is None:
        return {"now": "", "old": ""}
    j = next((j for j in range(i, len(diff)) if diff[j]["is"] == "same"), len(diff))
    before = _tail(diff[i - 1]["text"].split()) if i else ""
    after = _head(diff[j]["text"].split()) if j < len(diff) else ""
    if after and j < len(diff) - 1 and not after.endswith("…") and not _ends(after.split()[-1]):
        after += " …"                                                              # the sentence goes on into another change
    if all(p["text"].rstrip().endswith((".", "!", "?")) for p in diff[i:j]):       # whole sentences changed
        after = ""

    def side(kind: str) -> str:
        words = " ".join("".join(p["text"] for p in diff[i:j] if p["is"] == kind).split())
        return " ".join(x for x in (before, words, after) if x) if words else ""

    return {"now": side("added"), "old": side("removed")}


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", text.lower()).split())


def _alike(a: str, b: str) -> bool:
    x, y = set(_plain(a).split()), set(_plain(b).split())
    return 2 * len(x & y) >= len(x | y)


def _pair(old: list[dict], new: list[dict]) -> dict[str, dict]:
    """The old clause behind each new one, by the new one's id. A new upload of a policy may number it differently, so the
    title counts for more than the id; the id alone is trusted only if the texts are alike."""
    pairs: dict[str, dict] = {}
    left = {c["id"]: c for c in old}

    def take(c: dict, was: dict | None) -> None:
        if was is not None:
            pairs[c["id"]] = left.pop(was["id"])

    for c in new:
        was = left.get(c["id"])
        take(c, was if was and _plain(was["title"]) == _plain(c["title"]) else None)
    by_title: dict[str, list[dict]] = {}
    for c in left.values():
        by_title.setdefault(_plain(c["title"]), []).append(c)
    for c in new:
        same = by_title.get(_plain(c["title"])) if c["id"] not in pairs else None
        if same:
            take(c, same.pop(next((i for i, x in enumerate(same) if _alike(x["body"], c["body"])), 0)))
    for c in new:
        was = left.get(c["id"]) if c["id"] not in pairs else None
        take(c, was if was and _alike(was["body"], c["body"]) else None)
    return pairs


def _applies(c: dict, key: str, params: dict):
    """A field's value for comparing. "Every grade" stays the same when a grade is added to the scheme."""
    value = c.get(key) or None
    return None if key in ("grades", "tiers") and value and set(value) >= set(params.get(key) or value) else value


def compare(old: list[dict], new: list[dict], old_params: dict, new_params: dict) -> list[dict]:
    """The clauses that are new, changed or removed, in policy order. `was` is the old text where the wording changed."""
    pairs, out = _pair(old, new), []
    for c in new:
        was = pairs.get(c["id"])
        if was is None:
            out.append({"id": c["id"], "title": c["title"], "kind": "new", "what": [], "was": None})
            continue
        text = " ".join(was["body"].split()) != " ".join(c["body"].split())
        what = (["Wording"] if text else []) + (["Title"] if was["title"] != c["title"] else []) + [
            label for key, label in FIELDS if key != "supersedes" and _applies(was, key, old_params) != _applies(c, key, new_params)]
        if bool(was.get("supersedes")) != bool(c.get("supersedes")):         # the ids in it may only have been renumbered
            what.append("Replaces")
        if what:
            out.append({"id": c["id"], "title": c["title"], "kind": "changed", "what": what, "was": was["body"] if text else None})
    kept = {c["id"] for c in pairs.values()}
    return out + [{"id": c["id"], "title": c["title"], "kind": "removed", "what": [], "was": None} for c in old if c["id"] not in kept]


def recent(live: list[tuple]) -> dict[str, dict]:
    """The clauses that are new or different since the first of `live`, by id, each with the day it became so. `live` is
    (when, version) for everything employees were served, oldest first, ending with what is live now. When a version
    shares less than half of its clauses with the one before, it is another policy and not an update: count from there."""
    if not live:
        return {}
    start = 0
    for i in range(1, len(live)):
        now = live[i][1]
        if now is not live[i - 1][1] and 2 * len(_pair(live[i - 1][1].clauses, now.clauses)) < len(now.clauses):
            start = i
    base, now = live[start][1], live[-1][1]
    if base is now:
        return {}

    def form(c: dict) -> tuple:
        return _plain(c["title"]), " ".join(c["body"].split()), str(c.get("claims")), str(c.get("effective_from"))

    since = {form(c): live[-1][0] for c in now.clauses}
    going = set(since)
    for when, v in reversed(live[start + 1:]):
        going &= {form(c) for c in v.clauses}
        since |= dict.fromkeys(going, when)
    by_id = {c["id"]: c for c in now.clauses}
    return {c["id"]: c | {"on": since[form(by_id[c["id"]])].isoformat() + "Z"}
            for c in compare(base.clauses, now.clauses, base.params, now.params) if c["kind"] != "removed"}


def fresh(updates: dict[str, dict], now: datetime | None = None) -> dict[str, dict]:
    """Only those of the last month: a server can run for longer than that without a publish."""
    since = ((now or utcnow()) - timedelta(days=FRESH_DAYS)).isoformat()
    return {k: v for k, v in updates.items() if v["on"] >= since}
