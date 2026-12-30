"""LLM clients. Gemini over plain REST (no SDK needed); Claude is in claude.py. MockLLM is an offline, extractive stand-in for dev and CI."""
from __future__ import annotations

import base64
import json
import random
import re
import threading
import time
from dataclasses import dataclass, field, replace

from ..rag.text import est_tokens, sentences, tokens
from .quota import LLMUnavailable, Quota, QuotaExceeded, retry_after


@dataclass
class LLMResult:
    answer: str
    citations: list[str]
    model: str
    prompt_tokens: int
    output_tokens: int
    calls: list[dict] = field(default_factory=list)


def _grade_fit(sentence: str, grade: str | None, params) -> float:
    if not grade or params is None:
        return 0.0
    spans = params.grade_spans(sentence)
    if not spans:
        return 0.0
    return 2.0 if any(grade in s for s in spans) else -3.0


def _tier_fit(sentence: str, tier: str | None, params) -> float:
    if not tier or params is None:
        return 0.0
    found = params.tiers_in(sentence)
    if len(found) != 1:
        return 0.0
    return 1.0 if found[0] == tier else -1.0


# Asking "what document do I need?" should land on the sentence naming the invoice, receipt or ticket.
_DOC_Q = {"document", "proof", "paper", "attach", "upload", "invoice", "receipt", "bill", "ticket"}
_DOC_S = {"invoice", "receipt", "bill", "ticket", "attach", "declaration", "form"}


class MockLLM:
    """Deterministic extractive answerer. Lets the whole pipeline, ledger and eval run with no API key.

    Token counts are estimated from the real prompt, so cost comparisons between levers stay meaningful.
    """

    name = "mock"

    def __init__(self, latency_ms: float = 0.0):
        # Load tests can simulate a real model's response time (MOCK_LLM_LATENCY_MS) to measure concurrency.
        self.latency = latency_ms / 1000.0

    def generate(self, system: str, user: str, model: str, *, question: str, hits, grade, tier,
                 params=None) -> LLMResult:
        q = set(tokens(question))
        if not hits:
            answer, cites = "The policy does not cover this. Please contact the HR team.", []
        else:
            # 1) pick the clause: retrieval rank first, then word overlap with the question
            def clause_score(rank_hit):
                rank, h = rank_hit
                return len(q & set(tokens(h.clause.text))) + max(0.0, 2.0 - 0.7 * rank)
            _, best = max(enumerate(hits), key=clause_score)
            clause = best.clause
            # 2) pick sentences inside it: overlap, plus fit to the employee's grade and city tier
            # Grade and city fit only lift a sentence that shares a word with the question, unless no sentence
            # does (a bare follow-up such as "What about L4?"), so "Do I need bills?" finds the bills sentence.
            sents = sentences(clause.body) or [clause.body]
            toks = [set(tokens(x)) for x in sents]
            overlap = [len(q & t) for t in toks]
            any_overlap = any(overlap)
            wants_doc = bool(q & _DOC_Q)
            scored = []
            for i, x in enumerate(sents):
                fit = _grade_fit(x, grade, params) + _tier_fit(x, tier, params)
                if any_overlap and not overlap[i]:
                    fit = min(fit, 0.0)
                doc = 2.0 if wants_doc and toks[i] & _DOC_S else 0.0
                scored.append((overlap[i] + doc + fit + (0.5 if i == 0 else 0), i, x))
            scored.sort(key=lambda t: (-t[0], t[1]))
            chosen = [scored[0]] + [x for x in scored[1:2] if x[0] >= scored[0][0] - 2.5]
            if not any("₹" in x[2] for x in chosen):
                money = [x for x in scored if "₹" in x[2] and _grade_fit(x[2], grade, params) >= 0 and x not in chosen]
                money.sort(key=lambda t: (-(_grade_fit(t[2], grade, params) + _tier_fit(t[2], tier, params)), t[1]))
                chosen += money[:1]
            answer = " ".join(x[2] for x in sorted(chosen, key=lambda x: x[1]))
            cites = [clause.id]
            if grade and clause.grades and grade not in clause.grades:
                span = params.grade_range_text(clause.grades) if params else f"{clause.grades[0]} to {clause.grades[-1]}"
                answer = f"You are not eligible at grade {grade}: this applies only to grades {span}. " + answer
        pt, ot = est_tokens(system + user), est_tokens(answer) + 12
        if self.latency:
            time.sleep(self.latency)
        return LLMResult(answer, cites, model, pt, ot, [{"model": model, "in": pt, "out": ot}])


class CircuitBreaker:
    """Stops sending traffic to a failing provider for a while, so requests do not pile up behind timeouts.

    After `threshold` consecutive failures the circuit opens for `cooldown` seconds; then one trial call is let
    through, and a success closes it again.
    """

    def __init__(self, threshold: int = 5, cooldown: float = 30.0):
        self.threshold, self.cooldown = threshold, cooldown
        self.failures, self.opened_at = 0, 0.0
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self.failures < self.threshold:
                return True
            if time.monotonic() - self.opened_at >= self.cooldown:
                self.opened_at = time.monotonic()        # half-open: one trial call per cooldown window
                return True
            return False

    def success(self) -> None:
        with self._lock:
            self.failures = 0

    def failure(self) -> None:
        with self._lock:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = time.monotonic()

    @property
    def state(self) -> str:
        return "open" if self.failures >= self.threshold else "closed"


def post(client, model: str, url: str, body: dict, headers) -> dict:
    """One model request over a client's pooled connection: waits its turn in the quota, caps how many run at once,
    and retries outages and dropped connections. `headers` is called for each attempt (tokens can expire)."""
    import httpx

    if not client.slots.acquire(timeout=10):            # back-pressure: never queue forever behind a slow provider
        raise LLMUnavailable("too many model calls in flight")
    try:
        delay, attempts = 0.8, getattr(client, "max_attempts", 3)
        for attempt in range(1, attempts + 1):
            client.quota.take(model)
            try:
                r = client.http.post(url, json=body, headers=headers())
            except httpx.TransportError as e:
                if attempt == attempts:
                    raise LLMUnavailable(f"network: {type(e).__name__}") from None
            else:
                if r.status_code == 200:
                    client.quota.ok(model)
                    return r.json()
                wait = retry_after(r)
                if r.status_code == 429 and (attempt == attempts or attempt > 1 or wait is None or wait > 2):
                    client.quota.over(model, wait)
                    raise QuotaExceeded(f"{model}: over the provider's quota")
                if r.status_code not in (429, 500, 502, 503, 504) or attempt == attempts:
                    raise LLMUnavailable(f"HTTP {r.status_code}")
                if wait is not None:
                    delay = min(wait, 8.0)
            time.sleep(delay + random.uniform(0, delay / 2))
            delay *= 2
        raise LLMUnavailable("retries exhausted")
    finally:
        client.slots.release()


class GeminiLLM:
    """Gemini over REST with a pooled HTTP/1.1 client (connections and TLS sessions are reused), a cap on
    concurrent calls per process, short timeouts, and jittered retries that honour Retry-After."""

    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, api_key: str, max_concurrency: int = 32, timeout: float = 20.0, per_minute: int = 0):
        if not api_key:
            raise ValueError("GEMINI_API_KEY is not set")
        import httpx

        self.key = api_key
        self.http = httpx.Client(timeout=httpx.Timeout(timeout, connect=5.0),
                                 limits=httpx.Limits(max_connections=max_concurrency, max_keepalive_connections=max_concurrency,
                                                     keepalive_expiry=60))
        self.slots = threading.BoundedSemaphore(max_concurrency)
        self.quota = Quota(per_minute)

    def _url(self, model: str) -> str:
        return self.URL.format(model=model)

    def _headers(self) -> dict:
        return {"x-goog-api-key": self.key}

    def _call(self, system: str, user: str, model: str, max_tokens: int = 300, file: dict | None = None) -> dict:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [*([{"inlineData": file}] if file else []), {"text": user}]}],
            "generationConfig": {"temperature": 0.1, "maxOutputTokens": max_tokens,
                                 "responseMimeType": "application/json"},
        }
        # 2.5 Flash models "think" before answering by default. The answers here are short and taken from the clauses,
        # so that only adds delay and cost, and uses up the output limit above.
        if model.startswith("gemini-2.5-flash"):
            body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
        return post(self, model, self._url(model), body, self._headers)

    @staticmethod
    def _usage(data: dict, prompt: str, text: str) -> tuple[int, int]:
        usage = data.get("usageMetadata", {})
        pt = int(usage.get("promptTokenCount", est_tokens(prompt)))
        ot = int(usage.get("candidatesTokenCount", est_tokens(text))) + int(usage.get("thoughtsTokenCount", 0))
        return pt, ot

    def generate(self, system: str, user: str, model: str, **_) -> LLMResult:
        data = self._call(system, user, model)
        try:
            text = data["candidates"][0]["content"]["parts"][0].get("text", "")
        except (KeyError, IndexError):
            raise LLMUnavailable("empty or blocked response") from None
        try:
            obj = json.loads(text)
            answer, cites = str(obj.get("answer", "")), [str(c) for c in obj.get("citations", [])]
        except json.JSONDecodeError:
            answer, cites = text, re.findall(r"\b[A-Z]{2,8}-[\w.\-]+\b", text)
        pt, ot = self._usage(data, system + user, text)
        return LLMResult(answer, cites, model, pt, ot, [{"model": model, "in": pt, "out": ot}])

    def complete(self, system: str, user: str, model: str, max_tokens: int = 1024) -> tuple[str, int, int]:
        """Raw JSON completion, used for document annotation at upload time."""
        data = self._call(system, user, model, max_tokens=max_tokens)
        text = data["candidates"][0]["content"]["parts"][0].get("text", "")
        pt, ot = self._usage(data, system + user, text)
        return text, pt, ot


    def read_file(self, system: str, user: str, model: str, data: bytes, mime: str, max_tokens: int = 300,
                  shared: str = "", **_) -> tuple[str, int, int]:
        """Raw JSON completion about one image or PDF (receipt reading, bill checks). `shared`: text to put first."""
        user = f"{shared}\n\n{user}" if shared else user
        file = {"mimeType": mime, "data": base64.b64encode(data).decode()}
        reply = self._call(system, user, model, max_tokens=max_tokens, file=file)
        try:
            text = reply["candidates"][0]["content"]["parts"][0].get("text", "")
        except (KeyError, IndexError):
            raise LLMUnavailable("empty or blocked response") from None
        return text, *self._usage(reply, system + user, text)


class VertexLLM(GeminiLLM):
    """The same Gemini models through Vertex AI: processed in the region you choose (Mumbai by default), under Google
    Cloud's enterprise terms, and signed in with the server's own identity instead of an API key."""

    name = "vertex"
    URL = ("https://{location}-aiplatform.googleapis.com/v1/projects/{project}/locations/{location}"
           "/publishers/google/models/{model}:generateContent")

    def __init__(self, project: str, location: str, max_concurrency: int = 32, timeout: float = 20.0, identity=None,
                 per_minute: int = 0):
        if identity is None:
            from ..storage import GoogleIdentity

            identity = GoogleIdentity()
        super().__init__("vertex", max_concurrency, timeout, per_minute)
        self.project, self.location, self.identity = project, location, identity

    def _url(self, model: str) -> str:
        return self.URL.format(location=self.location, project=self.project, model=model)

    def _headers(self) -> dict:
        try:
            return self.identity.headers()
        except Exception as e:  # noqa: BLE001  (no identity or token service down: degrade like any provider failure)
            raise LLMUnavailable(f"Google Cloud sign-in: {type(e).__name__}") from None


@dataclass
class Reply:
    """What a model wrote, who wrote it, and every call that was paid for on the way (also a first, unusable one)."""
    text: str
    model: str
    provider: str
    calls: list[dict]                    # {"model", "in", "out", "price"?}, as in LLMResult.calls


def paid_for(e: Exception, model: str) -> list[dict]:
    """The calls a failed request was billed for anyway: a refused, empty or cut-off reply still costs its tokens."""
    calls, used = getattr(e, "calls", None), getattr(e, "tokens", None)
    if calls is not None:
        return list(calls)
    return [{"model": model, "in": used[0], "out": used[1]}] if used and any(used) else []


def ask(llm, method: str, provider: str, system: str, user: str, model: str, *args, **kw) -> Reply:
    """Call `complete`, `read_file` or `read_policy` on a single client or on the gateway (then with failover)."""
    if hasattr(llm, "ask"):
        return llm.ask(method, system, user, model, *args, **kw)
    try:
        text, tokens_in, tokens_out, *cached = getattr(llm, method)(system, user, model, *args, **kw)
    except Exception as e:
        e.calls = paid_for(e, model)
        raise
    return Reply(text, model, provider, [{"model": model, "in": tokens_in, "out": tokens_out, **(cached[0] if cached else {})}])


def can(llm, method: str) -> list[str]:
    """Names of the providers that offer `method`, in the order they are tried ("" for a single client)."""
    if hasattr(llm, "providers"):
        return [p.name for p in llm.providers if hasattr(p.client, method)]
    return [getattr(llm, "name", "")] if hasattr(llm, method) else []


def get_primary(settings):
    """A client for LLM_PROVIDER."""
    if settings.llm_provider == "claude":
        from .claude import ClaudeLLM

        return ClaudeLLM(settings.anthropic_api_key, settings.llm_max_concurrency, settings.llm_timeout,
                         settings.llm_requests_per_minute)
    if settings.llm_provider == "gemini":
        client = GeminiLLM(settings.gemini_api_key, settings.llm_max_concurrency, settings.llm_timeout,
                           settings.llm_requests_per_minute)
        if settings.gemini_saver:
            client.max_attempts = 1
        return client
    if settings.llm_provider == "vertex":
        return VertexLLM(settings.vertex_project, settings.vertex_location, settings.llm_max_concurrency,
                         settings.llm_timeout, per_minute=settings.llm_requests_per_minute)
    if settings.llm_provider == "selfhosted":
        from .gateway import OpenAICompatLLM

        return OpenAICompatLLM(settings.llm_base_url, settings.llm_api_key, settings.llm_max_concurrency, settings.llm_timeout)
    return MockLLM(settings.mock_llm_latency_ms)


def get_llm(settings):
    """The primary model client, wrapped in the LLM gateway when a backup provider is configured."""
    second = settings.second_provider
    if not settings.llm_fallback_url and settings.llm_provider != "claude":
        return get_primary(settings)
    from .gateway import LLMGateway, OpenAICompatLLM, Provider

    providers = []
    if not (settings.gemini_saver and not settings.gemini_api_key):
        providers.append(Provider(settings.llm_provider, get_primary(settings),
                                  {"lite": settings.model_lite, "strong": settings.model_strong},
                                  {"lite": settings.price_lite, "strong": settings.price_strong}))
    if second:                                       # Claude first, Gemini behind it
        kept = settings.second_models
        providers.append(Provider(second, get_primary(replace(settings, llm_provider=second)),
                                  {"lite": kept["lite"], "strong": kept["strong"]}, kept["prices"]))
    if not settings.llm_fallback_url:
        return LLMGateway(providers, settings.model_strong, settings.llm_hedge_ms)
    lite = settings.fallback_model_lite
    backup = OpenAICompatLLM(settings.llm_fallback_url, settings.llm_fallback_key, settings.llm_max_concurrency,
                             settings.llm_timeout)
    if settings.gemini_saver:
        backup.max_attempts = 1
    providers.append(Provider(settings.llm_fallback_name, backup,
                              {"lite": lite, "strong": settings.fallback_model_strong or lite},
                              {"lite": settings.price_fallback_lite, "strong": settings.price_fallback_strong}))
    return LLMGateway(providers, settings.model_strong, settings.llm_hedge_ms)
