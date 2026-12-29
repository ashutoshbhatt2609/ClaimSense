"""Cost accounting: every turn is priced in full, not just the LLM call (brief: full cost accounting)."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import Integer, cast, delete, func, select
from sqlalchemy.exc import OperationalError, TimeoutError as PoolTimeout

from .db import Database, utcnow
from .models import Turn

log = logging.getLogger("claimsense.costs")

COMPONENTS = ["llm", "embedding", "vector_db", "rerank_cpu", "ingestion_amortised", "infra_amortised"]
VARIABLE = ["llm", "embedding", "vector_db", "rerank_cpu"]


def llm_cost(settings, model: str, tokens_in: int, tokens_out: int, price: tuple | None = None) -> float:
    """USD per 1M tokens → INR. `price` is the answering provider's own rate (set by the LLM gateway)."""
    pin, pout = price or settings.price(model)
    return (tokens_in * pin + tokens_out * pout) / 1e6 * settings.usd_inr


# Claude's prompt cache, next to the normal input price: a write costs 1.25x and a read 0.05x (Opus and Sonnet 5.5 and 5.6).
CACHE_WRITE, CACHE_READ = 1.25, 0.05


def calls_cost(settings, calls: list[dict]) -> float:
    """`usd` is a fee on top of the tokens, such as web searches. `written` and `read` are the part of the tokens in that
    went into, or came from, the provider's prompt cache."""
    return sum(llm_cost(settings, c["model"], c["in"] + (CACHE_WRITE - 1) * c.get("written", 0)
                        - (1 - CACHE_READ) * c.get("read", 0), c["out"], c.get("price"))
               + c.get("usd", 0.0) * settings.usd_inr for c in calls)


@dataclass
class Meter:
    calls: list[dict] = field(default_factory=list)   # {"model","in","out"}
    embed_seconds: float = 0.0
    cpu_seconds: float = 0.0
    vector_ops: int = 0

    def price(self, s, ingest_cost: float) -> dict:
        return {
            "llm": calls_cost(s, self.calls),
            "embedding": self.embed_seconds * s.cpu_inr_per_sec,
            "vector_db": self.vector_ops * s.vector_inr_per_op,
            "rerank_cpu": self.cpu_seconds * s.cpu_inr_per_sec,
            "ingestion_amortised": ingest_cost / s.queries_per_policy_version,
            "infra_amortised": s.infra_inr_per_month / s.queries_per_month,
        }


class Ledger:
    STATS_TTL = 4.0          # seconds; every open dashboard polls every 5 s, they share one query per window

    def __init__(self, db: Database, replica: Database | None = None):
        self.db, self.replica = db, replica      # dashboards read the replica when there is one
        self._stats_cache: dict[tuple, tuple[float, dict]] = {}
        self._stats_lock = threading.Lock()

    def record(self, run: str, conv_id: str, turn: int, row: dict, cost: dict, user_id: int | None = None,
               kb_version: str = "", db=None) -> None:
        """Write the cost row. Pass the request's open session as `db` to commit it together with the chat messages
        (one write transaction per turn instead of two)."""
        if db is not None:
            db.add(self._row(run, conv_id, turn, row, cost, user_id, kb_version))
            return
        with self.db.session() as s:
            s.add(self._row(run, conv_id, turn, row, cost, user_id, kb_version))

    @staticmethod
    def _row(run, conv_id, turn, row, cost, user_id, kb_version) -> Turn:
        return Turn(run=run, conv_id=conv_id, turn=turn, user_id=user_id, kb_version=kb_version,
                    question=row["question"], standalone=row["standalone"], outcome=row["outcome"],
                    model=row["model"], route_reason=row["route_reason"][:255], cache_hit=bool(row["cache_hit"]),
                    grounded=bool(row["grounded"]), prompt_tokens=row["prompt_tokens"],
                    output_tokens=row["output_tokens"], llm_calls=row["llm_calls"], latency_ms=row["latency_ms"],
                    total=sum(cost.values()), **{c: cost[c] for c in COMPONENTS})

    def stats(self, run: str = "live", days: int | None = None) -> dict:
        key = (run, days)
        hit = self._stats_cache.get(key)
        if hit and time.monotonic() - hit[0] < self.STATS_TTL:
            return hit[1]
        out = None
        if self.replica is not None:
            try:
                out = self._stats(run, days, self.replica)
            except (OperationalError, PoolTimeout) as e:
                log.warning("Read replica unavailable (%s); reading the main database", type(e).__name__)
        if out is None:
            out = self._stats(run, days, self.db)
        with self._stats_lock:
            self._stats_cache[key] = (time.monotonic(), out)
        return out

    def _stats(self, run: str, days: int | None, db: Database) -> dict:
        since = utcnow() - timedelta(days=days) if days else None
        with db.session() as s:
            cond = [Turn.run == run] + ([Turn.ts >= since] if since else [])
            n_turns, n_conv = s.execute(select(func.count(Turn.id), func.count(func.distinct(Turn.conv_id)))
                                        .where(*cond)).one()
            if not n_turns:
                return {"turns": 0, "conversations": 0, "components": {c: 0.0 for c in COMPONENTS},
                        "model_mix": {}, "outcomes": {}, "recent": [], "daily": []}
            sums = s.execute(select(*[func.sum(getattr(Turn, c)) for c in COMPONENTS], func.sum(Turn.total),
                                    func.sum(cast(Turn.cache_hit, Integer)), func.avg(Turn.latency_ms),
                                    func.sum(Turn.prompt_tokens), func.sum(Turn.output_tokens),
                                    func.sum(Turn.llm_calls)).where(*cond)).one()
            comp = {c: float(v or 0) for c, v in zip(COMPONENTS, sums[:6])}
            total, hits, lat, pt, ot, calls = sums[6:]
            mix = dict(s.execute(select(Turn.model, func.count()).where(*cond).group_by(Turn.model)).all())
            outcomes = dict(s.execute(select(Turn.outcome, func.count()).where(*cond).group_by(Turn.outcome)).all())
            recent = [{"conv_id": t.conv_id, "turn": t.turn, "question": t.question, "outcome": t.outcome,
                       "model": t.model, "cache_hit": t.cache_hit, "total": t.total, "latency_ms": t.latency_ms,
                       "route_reason": t.route_reason, "ts": t.ts.isoformat() + "Z", "tokens": t.prompt_tokens + t.output_tokens}
                      for t in s.scalars(select(Turn).where(*cond).order_by(Turn.id.desc()).limit(15))]
            cutoff = utcnow() - timedelta(days=14)
            day = func.date(Turn.ts)
            variable = sum((getattr(Turn, c) for c in VARIABLE[1:]), getattr(Turn, VARIABLE[0]))
            daily = {str(d): {"turns": int(n), "total": float(t or 0), "variable": float(v or 0)}
                     for d, n, t, v in s.execute(select(day, func.count(Turn.id), func.sum(Turn.total), func.sum(variable))
                                                 .where(Turn.run == run, Turn.ts >= cutoff).group_by(day))}
        return {
            "turns": n_turns, "conversations": n_conv,
            "cost_per_conversation": total / n_conv, "cost_per_turn": total / n_turns,
            "total_cost": total, "components": comp, "cache_hit_rate": (hits or 0) / n_turns,
            "avg_latency_ms": lat, "prompt_tokens": pt, "output_tokens": ot, "llm_calls": calls,
            "variable_per_turn": sum(comp[c] for c in VARIABLE) / n_turns,
            "model_mix": mix, "outcomes": outcomes, "recent": recent,
            "daily": [{"date": k, **v} for k, v in sorted(daily.items())],
        }

    def clear(self, run: str) -> None:
        self._stats_cache.clear()
        with self.db.session() as s:
            s.execute(delete(Turn).where(Turn.run == run))
