"""Cache pre-warming: after a publish, answer the questions people ask most, for every grade × city tier.

A publish starts a new cache scope (answers are keyed by policy version, grade and tier), so without this the
first employee in each scope pays for a model call and waits for it. The warmer runs those questions in the
background instead, through the normal pipeline (same retrieval, routing, rules answers and grounding check),
so every answer it stores is one the assistant would have given anyway.

Questions come from the live log (most asked in the last 30 days, answered ones only) plus the starter questions
shown to employees for the topics in the published policies. Questions that name a grade or city are skipped:
they would land in one scope only. Warm-up turns are logged under run "prewarm", so they show up in the cost log
but never count as employee traffic or as "most asked".

Bounded on purpose: PREWARM_QUESTIONS per publish (0 = off) and PREWARM_MAX_CALLS model calls in total; it stops
early if HR publishes again while it runs. With Redis as the cache every worker benefits; with the in-memory cache
only the worker that ran it does.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from datetime import timedelta

from sqlalchemy import select

from .. import audit, tokens
from ..config import Levers

log = logging.getLogger("claimsense.prewarm")
RUN = "prewarm"


def _norm(q: str) -> str:
    return re.sub(r"\s+", " ", q.strip().rstrip("?").lower())


def popular_questions(db, params, categories: set[str], top: int, days: int = 30) -> list[str]:
    """Most-asked answered questions from the live log, then starter questions, de-duplicated, at most `top`."""
    from ..api.employee import PREFERRED, SUGGESTIONS
    from ..db import utcnow
    from ..models import Turn

    since = utcnow() - timedelta(days=days)
    with db.session() as s:
        rows = s.scalars(select(Turn.standalone).where(Turn.run == "live", Turn.outcome == "answer", Turn.ts >= since)
                         .order_by(Turn.id.desc()).limit(20000)).all()
    counts, shown = Counter(), {}
    for q in rows:
        q = (q or "").strip()
        if not q or len(q) > 200 or params.find_grade(q) or params.find_city(q):
            continue
        k = _norm(q)
        counts[k] += 1
        shown.setdefault(k, q)
    out, seen = [], set()
    for k, _ in counts.most_common():
        out.append(shown[k])
        seen.add(k)
    starters = [c for c in PREFERRED if c in categories] + sorted(c for c in categories if c in SUGGESTIONS
                                                                     and c not in PREFERRED)
    for c in starters:
        q = SUGGESTIONS[c]
        if _norm(q) not in seen:
            out.append(q)
            seen.add(_norm(q))
    return out[:top]


class Prewarmer:
    def __init__(self, settings, assistant, db):
        self.s, self.assistant, self.db = settings, assistant, db
        self._lock = threading.Lock()
        self._again = False
        self._stop = threading.Event()
        self.last: dict | None = None        # shown to HR in Cost optimisation → Runtime
        self.running = False

    @property
    def enabled(self) -> bool:
        return self.s.prewarm_questions > 0

    def start(self, actor=None) -> bool:
        """Warm in the background. If a run is already going, one more run follows it (for the newest version)."""
        if not self.enabled:
            return False
        if not self._lock.acquire(blocking=False):
            self._again = True
            return False
        actor_email = getattr(actor, "email", None)

        def work():
            try:
                while True:
                    self._again = False
                    self.run(actor_email)
                    if not self._again or self._stop.is_set():
                        break
            except Exception:  # noqa: BLE001  (warming only saves time; never let it hurt the app)
                log.exception("Cache pre-warming failed")
            finally:
                self.running = False
                self._lock.release()

        self.running = True
        threading.Thread(target=work, name="cache-prewarm", daemon=True).start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def run(self, actor_email: str | None = None) -> dict:
        """Warm the cache for the active version now (blocking). Returns what was done."""
        t0 = time.perf_counter()
        snap = self.assistant.kb.current()
        if not snap.clauses:
            return {"skipped": "nothing published"}
        params = snap.params
        questions = popular_questions(self.db, params, {c.category for c in snap.clauses}, self.s.prewarm_questions)
        grades = list(params.grades) or [None]
        cities = [f"{params.tier_label(t)} city" for t in params.tiers] or [None]
        stats = {"version": snap.version, "questions": len(questions), "scopes": len(grades) * len(cities),
                 "stored": 0, "already_cached": 0, "rules": 0, "not_answered": 0, "llm_calls": 0, "cost_inr": 0.0,
                 "stopped": None}
        for q in questions:
            for g in grades:
                for city in cities:
                    if self._stop.is_set():
                        stats["stopped"] = "shutting down"
                    elif self.assistant.kb.current().version != snap.version:
                        stats["stopped"] = "a newer version was published"
                    elif stats["llm_calls"] >= self.s.prewarm_max_calls:
                        stats["stopped"] = f"reached PREWARM_MAX_CALLS ({self.s.prewarm_max_calls})"
                    elif self.assistant.budget is not None and not self.assistant.budget.allows_model():
                        stats["stopped"] = "monthly AI budget used"
                    elif self.assistant.tokens.company_used_up():
                        stats["stopped"] = tokens.COMPANY
                    elif not self._quota_has_room():
                        stats["stopped"] = "shutting down" if self._stop.is_set() else "the model quota is used up"
                    if stats["stopped"]:
                        return self._done(stats, t0, actor_email)
                    r = self.assistant.chat(None, q, {"grade": g, "city": city}, Levers(), prewarm=True)
                    stats["llm_calls"] += r["tokens"]["calls"]
                    stats["cost_inr"] += r["cost_inr"]["llm"]
                    if r["cache_hit"]:
                        stats["already_cached"] += 1
                    elif r["type"] != "answer" or r["model"] == "extractive":
                        stats["not_answered"] += 1
                    else:
                        stats["stored"] += 1
                        stats["rules"] += r["model"] == "rules"
        return self._done(stats, t0, actor_email)

    QUOTA_PATIENCE = 900.0

    def _quota_has_room(self) -> bool:
        """Employees come first: call only while at least half of this minute's model requests are free."""
        quota = getattr(self.assistant.llm, "quota", None)
        deadline = time.monotonic() + self.QUOTA_PATIENCE
        while quota is not None and not quota.spare():
            if time.monotonic() >= deadline or self._stop.wait(1.0):
                return False
        return True

    def _done(self, stats: dict, t0: float, actor_email: str | None) -> dict:
        stats["seconds"] = round(time.perf_counter() - t0, 1)
        stats["cost_inr"] = round(stats["cost_inr"], 4)
        stats["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self.last = stats
        log.info("Cache pre-warmed for %s: %s", stats["version"], stats)
        try:
            with self.db.session() as s:
                audit.record(s, "kb.prewarm", None, f"kb:{stats['version']}", {**stats, "by": actor_email})
                s.commit()
        except Exception:  # noqa: BLE001
            log.warning("Could not write the pre-warm audit entry")
        return stats
