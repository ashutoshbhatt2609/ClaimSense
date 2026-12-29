"""A company's monthly AI budget (MONTHLY_AI_BUDGET_INR, or `tenant set <company> monthly_ai_budget_inr=5000`).

Counts what was paid to model providers this calendar month (UTC): employee chats, the test console, cache warming,
document reading, receipts, bill checks and model trials. At 80% HR sees a warning. At 100% no more model calls are made until next month:
employees still get answers from the cache, the limits table or a quoted clause, and uploads are tagged by the rules.

The total is read from the database at most every 30 seconds per process, so a busy company can overshoot by what it
spends in that time. Use a budget alert at the provider as well; this is a product limit, not a billing guarantee.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime

from sqlalchemy import func, select

from . import audit
from .db import utcnow
from .models import ConfigEntry, Document, ModelTrial, Turn

log = logging.getLogger("claimsense.budget")
RUNS = ("live", "console", "prewarm", "receipt", "bill_check", "place_check")


class Budget:
    TTL = 30.0
    WARN_AT = 0.8

    def __init__(self, settings, db):
        self.s, self.db = settings, db
        self._at, self._month, self._spent = 0.0, None, 0.0
        self._lock = threading.Lock()

    @staticmethod
    def month_start() -> datetime:
        return utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def spent(self) -> float:
        month = self.month_start()
        with self._lock:
            if self._month == month and time.monotonic() - self._at < self.TTL:
                return self._spent
            with self.db.session() as s:
                total = s.scalar(select(func.sum(Turn.llm)).where(Turn.ts >= month, Turn.run.in_(RUNS))) or 0.0
                total += s.scalar(select(func.sum(Document.extraction_cost_inr)).where(Document.uploaded_at >= month)) or 0.0
                total += s.scalar(select(func.sum(ModelTrial.cost_inr)).where(ModelTrial.ts >= month,
                                                                              ModelTrial.mode == "shadow")) or 0.0
            self._at, self._month, self._spent = time.monotonic(), month, float(total)
            return self._spent

    @property
    def state(self) -> str:
        """off | ok | warning | exhausted"""
        limit = self.s.monthly_ai_budget_inr
        if limit <= 0:
            return "off"
        used = self.spent() / limit
        return "exhausted" if used >= 1 else "warning" if used >= self.WARN_AT else "ok"

    def allows_model(self) -> bool:
        try:
            state = self.state
        except Exception:  # noqa: BLE001  (a database blip must not stop answers)
            log.exception("Could not read the AI budget; allowing the call")
            return True
        if state in ("warning", "exhausted"):
            self._announce(state)
        return state != "exhausted"

    def _announce(self, state: str) -> None:
        """One audit entry per month for each threshold, whichever instance notices first."""
        key = f"budget_{state}"
        month = self.month_start().strftime("%Y-%m")
        if getattr(self, "_told", {}).get(state) == month:
            return
        self._told = {**getattr(self, "_told", {}), state: month}
        try:
            with self.db.session() as s:
                row = s.get(ConfigEntry, key)
                if row is not None and row.value.get("month") == month:
                    return
                if row is None:
                    s.add(ConfigEntry(key=key, value={"month": month}))
                else:
                    row.value = {"month": month}
                audit.record(s, f"budget.{state}", None, month, {"spent_inr": round(self.spent(), 2),
                                                                 "budget_inr": self.s.monthly_ai_budget_inr})
        except Exception:  # noqa: BLE001  (another instance wrote it at the same moment)
            log.info("Budget notice for %s was already recorded", month)

    def to_dict(self) -> dict:
        limit, state = self.s.monthly_ai_budget_inr, self.state
        return {"state": state, "spent_inr": round(self.spent(), 4), "budget_inr": limit,
                "used": round(self.spent() / limit, 4) if limit > 0 else None, "month": self.month_start().strftime("%Y-%m")}
