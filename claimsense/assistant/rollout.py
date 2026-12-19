"""Moving to a new model safely: try it in the shadows, then on a few conversations, then on everyone.

1. Offline: `python -m addons.eval_plus --real` with MODEL_LITE / MODEL_STRONG set to the candidate, and --gate.
2. CANDIDATE_MODE=shadow: for CANDIDATE_PERCENT of conversations the candidate also answers, after the employee already
   has the normal answer. Nobody sees it; we record whether it passed the grounding check, its speed and its cost.
3. CANDIDATE_MODE=canary: those conversations are answered by the candidate. Its answer must pass the same grounding
   check; if it fails, or the model errors, the current model answers instead. Raise the percentage 5 → 25 → 100.
4. Make it the normal model (MODEL_LITE / MODEL_STRONG) and set CANDIDATE_MODE=off.

A conversation always stays on the same side. If more than 10% of at least 20 canary answers fail, this process stops
using the candidate and says so in the log, the audit trail and Cost optimisation → Runtime.
"""
from __future__ import annotations

import logging
import threading
import time
import zlib

from sqlalchemy import Integer, cast, func, select

from ..costs import llm_cost
from ..db import utcnow
from ..models import ModelTrial
from . import grounding

log = logging.getLogger("claimsense.rollout")


class Rollout:
    MIN_SAMPLES, MAX_FAILURE_RATE = 20, 0.10

    def __init__(self, settings, client, db):
        self.s, self.client, self.db = settings, client, db
        self.tried = self.failed = 0
        self.stopped = False
        self._lock = threading.Lock()
        self._shadow_slots = threading.BoundedSemaphore(4)      # shadow calls never crowd out real ones

    def picks(self, mode: str, conv_id: str) -> bool:
        if self.stopped or self.client is None or self.s.candidate_mode != mode:
            return False
        return zlib.crc32(conv_id.encode()) % 10_000 < self.s.candidate_percent * 100

    def _model(self, model: str) -> tuple[str, tuple]:
        if model == self.s.model_strong:
            return (self.s.candidate_model_strong or self.s.candidate_model_lite), self.s.price_candidate_strong
        return self.s.candidate_model_lite, self.s.price_candidate_lite

    def _ask(self, system: str, user: str, model: str, gen: dict):
        """Returns (result or None, passed the grounding check, seconds, INR)."""
        name, price = self._model(model)
        t0 = time.perf_counter()
        try:
            res = self.client.generate(system, user, name, **gen)
        except Exception as e:  # noqa: BLE001
            log.warning("Candidate model %s failed (%s)", name, type(e).__name__)
            return None, False, time.perf_counter() - t0, 0.0
        for c in res.calls:
            c["price"], c["provider"] = price, "candidate"
        ok, _ = grounding.check(res.answer, res.citations, gen["hits"], gen["params"])
        cost = sum(llm_cost(self.s, c["model"], c["in"], c["out"], price) for c in res.calls)
        return res, ok, time.perf_counter() - t0, cost

    def _record(self, mode: str, model: str, ok: bool, seconds: float, cost: float, same_source: bool | None) -> None:
        try:
            with self.db.session() as s:
                s.add(ModelTrial(mode=mode, model=self._model(model)[0], grounded=ok, latency_ms=seconds * 1000,
                                 cost_inr=cost, same_source=same_source))
        except Exception:  # noqa: BLE001  (statistics must never break an answer)
            log.warning("Could not record a model trial")

    def canary(self, system: str, user: str, model: str, gen: dict):
        """The candidate's (result, usable). When not usable, the caller asks the current model."""
        res, ok, seconds, cost = self._ask(system, user, model, gen)
        with self._lock:
            self.tried += 1
            self.failed += not ok
            stop = (not self.stopped and self.tried >= self.MIN_SAMPLES
                    and self.failed / self.tried > self.MAX_FAILURE_RATE)
            self.stopped |= stop
        self._record("canary", model, ok, seconds, cost, None)
        if stop:
            log.error("Canary stopped: %d of %d answers failed", self.failed, self.tried)
            from .. import audit

            with self.db.session() as s:
                audit.record(s, "model.canary_stopped", None, self._model(model)[0],
                             {"failed": self.failed, "tried": self.tried})
        return res, ok

    def shadow(self, system: str, user: str, model: str, gen: dict, current_citations: list[str]) -> threading.Thread | None:
        """Ask the candidate in the background and only take notes."""
        if not self._shadow_slots.acquire(blocking=False):
            return None

        def work():
            try:
                res, ok, seconds, cost = self._ask(system, user, model, gen)
                same = bool(set(res.citations) & set(current_citations)) if res else None
                self._record("shadow", model, ok, seconds, cost, same)
            finally:
                self._shadow_slots.release()

        t = threading.Thread(target=work, name="model-shadow", daemon=True)
        t.start()
        return t

    def status(self) -> dict | None:
        if self.s.candidate_mode == "off":
            return None
        with self.db.session() as s:
            n, good, ms, same, cost = s.execute(
                select(func.count(ModelTrial.id), func.sum(cast(ModelTrial.grounded, Integer)), func.avg(ModelTrial.latency_ms),
                       func.avg(cast(ModelTrial.same_source, Integer)), func.sum(ModelTrial.cost_inr))
                .where(ModelTrial.mode == self.s.candidate_mode, ModelTrial.model.in_(
                    [m for m in (self.s.candidate_model_lite, self.s.candidate_model_strong) if m]))).one()
        return {"mode": self.s.candidate_mode, "percent": self.s.candidate_percent, "model": self.s.candidate_model_lite,
                "stopped": self.stopped, "answers": n, "grounded": (good or 0) / n if n else None,
                "avg_latency_ms": ms, "same_source": float(same) if same is not None else None, "cost_inr": cost or 0.0,
                "as_of": utcnow().isoformat() + "Z"}


def get_candidate(settings):
    """A client for the candidate model, at the same provider as the normal model."""
    if settings.candidate_mode == "off":
        return None
    from .llm import get_primary

    return get_primary(settings)
