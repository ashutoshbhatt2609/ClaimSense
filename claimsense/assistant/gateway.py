"""LLM gateway: one front door to every model provider, with failover.

Nothing else in ClaimSense talks to a provider directly. The gateway:

* tries providers in order (primary first, e.g. Claude or Gemini; then a backup such as OpenAI, Groq, Together, OpenRouter,
  or a self-hosted vLLM / Ollama server through the OpenAI-compatible API);
* keeps a circuit breaker per provider, so a failing one is skipped at once instead of after a timeout;
* can "hedge": if the primary has not answered after LLM_HEDGE_MS, the same request goes to the backup and the
  first good reply wins (this catches slow providers, not just dead ones);
* tags every call with the provider's own prices, so the cost receipt stays exact whichever model answered.

Each provider is asked for the same tier the router chose: "lite" for simple lookups, "strong" for hard questions.
The grounding check in the pipeline runs on every answer, whichever provider wrote it, so a weaker backup model
cannot slip a wrong number past it. If every provider fails, the pipeline quotes the clause instead (no error page).
"""
from __future__ import annotations

import json
import logging
import re
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field

from ..rag.text import est_tokens
from .llm import CircuitBreaker, LLMResult, LLMUnavailable, Reply, post
from .quota import Quota, QuotaExceeded

log = logging.getLogger("claimsense.gateway")

_CITE = re.compile(r"\b[A-Z]{2,8}-[\w.\-]+\b")


class OpenAICompatLLM:
    """Any provider that speaks the OpenAI chat-completions API: OpenAI, Groq, Together, OpenRouter, Azure-style
    proxies, and self-hosted vLLM or Ollama (`http://host:11434/v1`). Same pooling, timeouts and retries as Gemini."""

    name = "openai-compatible"

    def __init__(self, base_url: str, api_key: str = "", max_concurrency: int = 32, timeout: float = 20.0,
                 http=None):
        import httpx

        self.url = base_url.rstrip("/") + "/chat/completions"
        self.key = api_key
        self.http = http or httpx.Client(timeout=httpx.Timeout(timeout, connect=5.0),
                                         limits=httpx.Limits(max_connections=max_concurrency,
                                                             max_keepalive_connections=max_concurrency,
                                                             keepalive_expiry=60))
        self.slots = threading.BoundedSemaphore(max_concurrency)
        self.quota = Quota()                      # no pacing of its own, but a 429 still pauses the model

    def _call(self, system: str, user: str, model: str, max_tokens: int = 300) -> dict:
        body = {"model": model, "temperature": 0.1, "max_tokens": max_tokens,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        return post(self, model, self.url, body, lambda: headers)

    @staticmethod
    def _text(data: dict) -> str:
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise LLMUnavailable("empty response") from None

    @staticmethod
    def _usage(data: dict, prompt: str, text: str) -> tuple[int, int]:
        u = data.get("usage") or {}
        return int(u.get("prompt_tokens") or est_tokens(prompt)), int(u.get("completion_tokens") or est_tokens(text))

    def generate(self, system: str, user: str, model: str, **_) -> LLMResult:
        data = self._call(system, user, model)
        text = self._text(data)
        try:
            obj = json.loads(text)
            answer, cites = str(obj.get("answer", "")), [str(c) for c in obj.get("citations", [])]
        except (json.JSONDecodeError, AttributeError):
            answer, cites = text, _CITE.findall(text)
        if not answer.strip():
            raise LLMUnavailable("empty answer")
        pt, ot = self._usage(data, system + user, text)
        return LLMResult(answer, cites, model, pt, ot, [{"model": model, "in": pt, "out": ot}])

    def complete(self, system: str, user: str, model: str, max_tokens: int = 1024) -> tuple[str, int, int]:
        data = self._call(system, user, model, max_tokens=max_tokens)
        text = self._text(data)
        pt, ot = self._usage(data, system + user, text)
        return text, pt, ot


@dataclass
class Provider:
    """One provider in the chain: its client, the model it uses for each tier, and its prices (USD per 1M tokens)."""
    name: str
    client: object
    models: dict                      # {"lite": "...", "strong": "..."}
    prices: dict                      # {"lite": (in, out), "strong": (in, out)}
    breaker: CircuitBreaker = field(default_factory=CircuitBreaker)
    failures: int = 0                 # lifetime counters, shown to HR
    served: int = 0


class LLMGateway:
    """Drop-in replacement for a single LLM client (same generate / complete interface)."""

    name = "gateway"

    def __init__(self, providers: list[Provider], strong_model: str, hedge_ms: float = 0.0):
        if not providers:
            raise ValueError("the gateway needs at least one provider")
        self.providers = providers
        self.strong_model = strong_model          # the router's name for the strong tier
        self.hedge = hedge_ms / 1000.0
        self._pool = ThreadPoolExecutor(max_workers=64, thread_name_prefix="llm-hedge") if self.hedge > 0 else None

    # ------------------------------------------------------------------ helpers
    def _tier(self, model: str) -> str:
        return "strong" if model == self.strong_model else "lite"

    def _ready(self, method: str) -> list[Provider]:
        return [p for p in self.providers if hasattr(p.client, method) and p.breaker.allow()]

    def _run(self, p: Provider, tier: str, fn):
        """Call one provider, keep its breaker and counters up to date, and price the calls with its own rates."""
        try:
            res = fn(p.client, p.models[tier])
        except QuotaExceeded as e:             # this model is over quota; the provider is not broken
            log.warning("Provider %s: %s", p.name, e)
            raise
        except Exception as e:  # noqa: BLE001  (every other provider failure is handled the same way)
            p.breaker.failure()
            p.failures += 1
            log.warning("Provider %s failed (%s: %s)", p.name, type(e).__name__, e)
            raise
        p.breaker.success()
        p.served += 1
        return res

    def _first_success(self, tier: str, fn, method: str, paid: list):
        """Primary first; on failure the next provider. With hedging on, a slow primary also triggers the next one.
        `paid` collects replies that were billed but could not be used (they have `tokens`)."""
        def failed() -> LLMUnavailable:
            e = (QuotaExceeded if quota else LLMUnavailable)("all providers failed (" + "; ".join(errors) + ")")
            e.reason = next(filter(None, reasons), "")
            return e

        def note(p: Provider, e: Exception) -> None:
            errors.append(f"{p.name}: {type(e).__name__}")
            reasons.append(getattr(e, "reason", ""))
            if any(getattr(e, "tokens", ())):
                paid.append({"model": p.models[tier], "in": e.tokens[0], "out": e.tokens[1], "price": p.prices[tier],
                             "provider": p.name})

        ready = self._ready(method)
        if not ready:
            e = LLMUnavailable("every model provider is paused after repeated failures")
            e.reason = "Claude is paused for half a minute after repeated failures. Wait, then use Re-run"
            raise e
        errors, reasons, quota = [], [], 0
        if self._pool is None or len(ready) == 1:
            for p in ready:
                try:
                    return p, self._run(p, tier, fn)
                except Exception as e:  # noqa: BLE001
                    note(p, e)
                    quota += isinstance(e, QuotaExceeded)
            raise failed()

        pending: dict = {}
        queue = list(ready)

        def launch():
            p = queue.pop(0)
            pending[self._pool.submit(self._run, p, tier, fn)] = p

        launch()
        while pending:
            timeout = self.hedge if queue else None
            done, _ = wait(list(pending), timeout=timeout, return_when=FIRST_COMPLETED)
            if not done:                       # primary is slow: hedge to the next provider
                launch()
                continue
            for f in done:
                p = pending.pop(f)
                try:
                    return p, f.result()
                except Exception as e:  # noqa: BLE001
                    note(p, e)
                    quota += isinstance(e, QuotaExceeded)
                    if queue:
                        launch()
        raise failed()

    # ------------------------------------------------------------------ interface used by the app
    def generate(self, system: str, user: str, model: str, **gen) -> LLMResult:
        tier, paid = self._tier(model), []
        try:
            p, res = self._first_success(tier, lambda client, m: client.generate(system, user, m, **gen), "generate", paid)
        except LLMUnavailable as e:
            e.calls = paid
            raise
        for c in res.calls:
            c["price"] = p.prices[tier]
            c["provider"] = p.name
        res.calls = paid + res.calls
        res.provider = p.name
        return res

    def complete(self, system: str, user: str, model: str, max_tokens: int = 1024) -> tuple[str, int, int]:
        r = self.ask("complete", system, user, model, max_tokens=max_tokens)
        return r.text, r.calls[-1]["in"], r.calls[-1]["out"]

    def ask(self, method: str, system: str, user: str, model: str, *args, **kw) -> Reply:
        """`complete`, `read_file` or `read_policy` from the first provider that offers it and answers, with that
        provider's own model name and price. If none does, the error's `calls` lists what was paid for anyway."""
        tier, paid = self._tier(model), []
        try:
            p, (text, tokens_in, tokens_out, *cached) = self._first_success(
                tier, lambda client, m: getattr(client, method)(system, user, m, *args, **kw), method, paid)
        except LLMUnavailable as e:
            e.calls = paid
            raise
        return Reply(text, p.models[tier], p.name, [*paid, {
            "model": p.models[tier], "in": tokens_in, "out": tokens_out, "price": p.prices[tier], "provider": p.name,
            **(cached[0] if cached else {})}])

    @property
    def quota(self) -> Quota | None:
        return getattr(self.providers[0].client, "quota", None)

    def status(self) -> list[dict]:
        return [{"name": p.name, "lite": p.models["lite"], "strong": p.models["strong"],
                 "state": p.breaker.state, "served": p.served, "failures": p.failures} for p in self.providers]
