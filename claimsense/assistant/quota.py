"""Living within a model provider's request quota (on free keys, only a few requests a minute per model).

* LLM_REQUESTS_PER_MINUTE, when set, spaces calls so the quota is not exceeded. A call waits a few seconds for its
  turn; if the wait would be longer it fails at once, and the pipeline tries the other model or quotes the clause.
* When the provider still answers "over quota" (HTTP 429), that model is left alone for as long as the provider asks,
  or for a growing pause. Repeating the request would only use up more of the quota.
* `spare()` tells background work (cache warming) whether it may call now without taking an employee's turn.

Counted per model and per process: with several processes, set the variable to the quota divided by their number.
"""
from __future__ import annotations

import threading
import time
from collections import deque


class LLMUnavailable(RuntimeError):
    """The model could not be used for this turn (busy, failing, or timed out). The pipeline degrades."""

    reason = ""             # the cause in plain words for HR, when the client knows it


class QuotaExceeded(LLMUnavailable):
    """This model is over its quota for now. The provider itself is fine, so other models may still work."""


class Quota:
    MAX_WAIT = 8.0          # seconds an employee's question may wait for its turn
    MAX_PAUSE = 600.0
    WINDOW = 60.0

    def __init__(self, per_minute: int = 0):
        self.per_minute = max(0, per_minute)
        self._turns: dict[str, deque] = {}        # start times, including turns already promised to waiting calls
        self._paused: dict[str, float] = {}       # model -> when it may be used again
        self._strikes: dict[str, int] = {}
        self._lock = threading.Lock()

    def take(self, model: str) -> None:
        """Wait for a turn, or raise QuotaExceeded if it is too far away."""
        with self._lock:
            now = time.monotonic()
            start = max(now, self._paused.get(model, 0.0))
            turns = self._recent(model, now)
            if self.per_minute and len(turns) >= self.per_minute:
                start = max(start, turns[-self.per_minute] + self.WINDOW)
            if start - now > self.MAX_WAIT:
                raise QuotaExceeded(f"{model} is over its request quota for another {start - now:.0f} s")
            turns.append(start)
        if start > now:
            time.sleep(start - now)

    def over(self, model: str, retry_after: float | None = None) -> None:
        """The provider said 429. Calls already in flight may all report it; that counts once."""
        with self._lock:
            now = time.monotonic()
            if now < self._paused.get(model, 0.0):
                return
            strikes = self._strikes[model] = self._strikes.get(model, 0) + 1
            pause = min(15.0 * 2 ** min(strikes - 1, 6), self.MAX_PAUSE)
            if retry_after is not None:
                pause = retry_after if strikes < 3 else max(retry_after, pause)
            self._paused[model] = now + max(pause, 1.0)

    def ok(self, model: str) -> None:
        with self._lock:
            self._strikes.pop(model, None)

    def spare(self) -> bool:
        """No model is paused, and at least half of every minute's requests are still free."""
        with self._lock:
            now = time.monotonic()
            if any(until > now for until in self._paused.values()):
                return False
            half = max(1, self.per_minute // 2)
            return not self.per_minute or all(len(self._recent(m, now)) < half for m in list(self._turns))

    def status(self) -> dict:
        with self._lock:
            now = time.monotonic()
            return {"per_minute": self.per_minute,
                    "last_minute": {m: n for m in list(self._turns) if (n := len(self._recent(m, now)))},
                    "paused": {m: round(t - now) for m, t in self._paused.items() if t > now}}

    def _recent(self, model: str, now: float) -> deque:
        turns = self._turns.setdefault(model, deque())
        while turns and turns[0] <= now - self.WINDOW:
            turns.popleft()
        return turns


def retry_after(response) -> float | None:
    """Seconds the provider asks us to wait: the Retry-After header, or Gemini's RetryInfo in the body."""
    header = response.headers.get("retry-after", "")
    if header.isdigit():
        return float(header)
    try:
        for d in response.json()["error"]["details"]:
            if "retryDelay" in d:
                return float(str(d["retryDelay"]).rstrip("s"))
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return None
