"""Daily token limits (TOKENS_PER_PERSON_PER_DAY and TOKENS_PER_COMPANY_PER_DAY, or `tenant set <company> ...`).

A day starts at midnight in India. Used tokens are the prompt and output tokens in the cost ledger (`turns`): for a
person, their own chat turns; for the company, the runs its AI budget counts, as far as they write tokens to the ledger
(reading policy documents and shadow model trials do not). When a limit is reached no model is called for that person,
or for anyone in the company, until midnight: employees still get saved answers, the limits table or a quoted clause.

The ledger is read at most every 30 seconds per process. Between reads, every call's tokens are added the moment it
returns, and the prompt of a call still under way is reserved before it starts, so a burst of questions cannot slip
through. One process can pass a limit by the replies already being written plus one prompt; several processes also by
what the others spent since the last read.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from . import audit
from .budget import RUNS
from .db import utcnow
from .holidays import INDIA
from .models import ConfigEntry, Turn

log = logging.getLogger("claimsense.tokens")

PERSON = "daily token limit for this person used"
COMPANY = "daily token limit for the company used"
ERASED = "tokens_erased:"             # config key + user id: today's tokens of someone who deleted their chats
SPENT = func.coalesce(func.sum(Turn.prompt_tokens + Turn.output_tokens), 0)


def day_start() -> datetime:
    """Midnight in India, as the naive UTC time the ledger uses."""
    midnight = datetime.now(INDIA).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(timezone.utc).replace(tzinfo=None)


def keep_count(s, user_id: int) -> None:
    """Before someone's ledger rows are unlinked from them: remember how many tokens they used today, and nothing else,
    so that deleting one's chats does not hand out a fresh daily limit."""
    today = day_start()
    used = int(s.scalar(select(SPENT).where(Turn.ts >= today, Turn.run == "live", Turn.user_id == user_id)) or 0)
    if not used:
        return
    key, day = f"{ERASED}{user_id}", today.isoformat()
    row = s.get(ConfigEntry, key, with_for_update=True)
    if row is None:
        s.add(ConfigEntry(key=key, value={"day": day, "tokens": used}))
    else:
        row.value = {"day": day, "tokens": used + (row.value["tokens"] if row.value["day"] == day else 0)}
        row.updated_at = utcnow()


def reached(route_reason: str) -> str | None:
    """Which limit kept the model out of this turn: "person", "company" or None."""
    return "company" if COMPANY in route_reason else "person" if PERSON in route_reason else None


@dataclass
class _Count:
    used: int = 0
    held: int = 0                     # prompts of calls still under way
    at: float | None = None           # when the ledger was last read


class TokenLimits:
    TTL = 30.0
    MAX_PEOPLE = 5000                 # people remembered per process; the longest idle is forgotten and read again

    def __init__(self, settings, db):
        self.s, self.db = settings, db
        self._day: datetime | None = None
        self._counts: OrderedDict[int | None, _Count] = OrderedDict()      # user id -> count; None = the company
        self._told: datetime | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ around each model call
    def take(self, run: str, user_id: int | None, size: int = 0) -> str | None:
        """May this model call start? None = yes, and `size` tokens stay reserved until `settle`. Otherwise the reason."""
        over, full = None, None
        try:
            with self._lock:
                counts = []
                for key, limit, why in self._limits(run, user_id):
                    c = self._count(key)
                    counts.append(c)
                    if c.used + c.held >= limit:
                        over = why
                        full = c.used if key is None and c.used >= limit else None
                        break
                else:
                    for c in counts:
                        c.held += size
        except Exception:  # noqa: BLE001  (a database blip must not stop answers)
            log.exception("Could not read today's tokens; allowing the call")
            return None
        if full is not None:
            self._announce(full)
        return over

    def settle(self, run: str, user_id: int | None, size: int, calls: list[dict]) -> None:
        """The call is over: swap its reservation for what it really used. Call this before the turn is committed."""
        used, full = sum(c["in"] + c["out"] for c in calls), None
        with self._lock:
            for key, limit, _ in self._limits(run, user_id):
                c = self._counts.get(key)
                if c is None:                            # forgotten meanwhile: the next read finds it in the ledger
                    continue
                c.held = max(0, c.held - size)
                c.used += used
                if key is None and c.used >= limit:
                    full = c.used
        if full is not None:
            self._announce(full)

    def company_used_up(self) -> bool:
        """For background work and receipts, which no single person's limit covers."""
        return self.take("prewarm", None) is not None

    def _limits(self, run: str, user_id: int | None) -> list[tuple[int | None, int, str]]:
        """Evaluation runs have no limit. Only live chats count towards a person: cache warming belongs to nobody, and
        HR's test console is the company's work, so both count towards the company alone."""
        if run not in RUNS:
            return []
        out = []
        if self.s.tokens_per_company_per_day > 0:
            out.append((None, self.s.tokens_per_company_per_day, COMPANY))
        if run == "live" and user_id is not None and self.s.tokens_per_person_per_day > 0:
            out.append((user_id, self.s.tokens_per_person_per_day, PERSON))
        return out

    def _count(self, key: int | None) -> _Count:
        """Today's count, read from the ledger when it is old. Called with the lock held."""
        today = day_start()
        if self._day != today:
            self._day = today
            self._counts.clear()
        c = self._counts.get(key)
        if c is None:
            if len(self._counts) >= self.MAX_PEOPLE:
                idle = next((k for k, x in self._counts.items() if k is not None and not x.held), None)
                if idle is not None:
                    del self._counts[idle]
            c = self._counts[key] = _Count()
        self._counts.move_to_end(key)
        if c.at is None or time.monotonic() - c.at >= self.TTL:
            # Never lower than what this process saw: a turn may not be committed yet.
            c.used = max(c.used, self._read(key, today))
            c.at = time.monotonic()
        return c

    def _read(self, key: int | None, since: datetime) -> int:
        whose = [Turn.run.in_(RUNS)] if key is None else [Turn.run == "live", Turn.user_id == key]
        with self.db.session() as s:
            used = int(s.scalar(select(SPENT).where(Turn.ts >= since, *whose)) or 0)
            kept = s.get(ConfigEntry, f"{ERASED}{key}") if key is not None else None
            return used + (kept.value["tokens"] if kept is not None and kept.value["day"] == since.isoformat() else 0)

    def _announce(self, used: int) -> None:
        """One audit entry a day, whichever instance notices first. It says nothing about who asked, or what."""
        today = day_start()
        with self._lock:
            if self._told == today:
                return
            self._told = today
        day = datetime.now(INDIA).date().isoformat()
        try:
            with self.db.session() as s:
                row = s.get(ConfigEntry, "tokens_company_limit", with_for_update=True)
                if row is not None and row.value.get("day") == day:
                    return
                if row is None:
                    s.add(ConfigEntry(key="tokens_company_limit", value={"day": day}))
                    s.flush()
                else:
                    row.value = {"day": day}
                audit.record(s, "tokens.company_limit", None, day,
                             {"tokens": used, "limit": self.s.tokens_per_company_per_day})
        except IntegrityError:
            log.info("Today's token limit notice was already recorded")
        except Exception:  # noqa: BLE001  (the notice must not stop answers)
            log.exception("Could not record that today's token limit was reached")

    # ------------------------------------------------------------------ figures for HR
    def report(self, s, days: int = 30) -> dict:
        """Totals only. `avoided` is an estimate: answers given without a model, times what an answer by a model used
        on average in the same period. Refusals, greetings and clarifying questions are not counted as avoided."""
        today, person = day_start(), self.s.tokens_per_person_per_day
        used = s.scalar(select(SPENT).where(Turn.ts >= today, Turn.run.in_(RUNS))) or 0
        over = 0
        if person > 0:
            full = (select(Turn.user_id).where(Turn.ts >= today, Turn.run == "live", Turn.user_id.is_not(None))
                    .group_by(Turn.user_id).having(SPENT >= person).subquery())
            over = s.scalar(select(func.count()).select_from(full)) or 0

        live = [Turn.run == "live", Turn.ts >= utcnow() - timedelta(days=days)]
        turns, tokens = s.execute(select(func.count(Turn.id), SPENT).where(*live)).one()
        no_model = s.scalar(select(func.count(Turn.id)).where(*live, Turn.llm_calls == 0)) or 0
        answered = [*live, Turn.outcome == "answer"]
        free = dict(s.execute(select(Turn.model, func.count(Turn.id)).where(*answered, Turn.llm_calls == 0)
                              .group_by(Turn.model)).all())
        by_model, by_model_tokens = s.execute(select(func.count(Turn.id), SPENT).where(
            *answered, Turn.llm_calls > 0, Turn.model != "extractive")).one()
        average = int(by_model_tokens) / by_model if by_model else None
        free_answers = sum(free.values())
        return {
            "estimated": self.s.llm_provider == "mock",       # no provider reports real counts to the offline model
            "today": {"company_used": int(used), "company_limit": self.s.tokens_per_company_per_day or None,
                      "person_limit": person or None, "people_at_limit": over},
            "prompt_limit": self.s.prompt_max_tokens or None,
            "period": {"days": days, "turns": turns, "turns_without_model": no_model, "tokens_used": int(tokens),
                       "free_answers": free_answers,
                       "free_by": {"saved": free.get("cache", 0), "rules": free.get("rules", 0),
                                   "quoted": free.get("extractive", 0)},
                       "model_answers": by_model, "avg_tokens_per_model_answer": round(average, 1) if by_model else None,
                       "tokens_avoided": round(free_answers * average) if by_model else None},
        }
