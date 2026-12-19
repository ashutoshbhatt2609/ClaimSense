"""Metrics, tracing and error reporting.

* `/metrics` serves Prometheus text format: HTTP requests and latency by route, chat turns by outcome and model,
  cache hits, tokens and model spend, model-provider calls and failures, circuit-breaker state, the live knowledge
  base and pre-warming. No extra package needed. Protected by METRICS_TOKEN (Bearer); in production the endpoint
  is off unless a token is set. Numbers are per process: run one worker per container (as the Docker image does)
  and let Prometheus, Grafana Cloud or Render's metrics scrape each instance.
* OpenTelemetry tracing when OTEL_EXPORTER_OTLP_ENDPOINT is set and the opentelemetry packages are installed.
* Sentry error reporting when SENTRY_DSN is set and sentry-sdk is installed. Request bodies, cookies and headers
  are never sent: a chat message is only masked inside the handler, so the raw body could hold personal data.
"""
from __future__ import annotations

import bisect
import logging
import threading
import time
from collections import defaultdict

log = logging.getLogger("claimsense.observability")

LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)


def _labels(names: tuple, values: tuple) -> str:
    if not names:
        return ""
    esc = (str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") for v in values)
    return "{" + ",".join(f'{n}="{v}"' for n, v in zip(names, esc)) + "}"


class Counter:
    def __init__(self, name: str, help_: str, labels: tuple = ()):
        self.name, self.help, self.labels = name, help_, labels
        self._v: dict[tuple, float] = defaultdict(float)
        self._lock = threading.Lock()

    def inc(self, *values, by: float = 1.0) -> None:
        with self._lock:
            self._v[tuple(values)] += by

    def get(self, *values) -> float:
        return self._v.get(tuple(values), 0.0)

    def render(self) -> list[str]:
        out = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} counter"]
        with self._lock:
            out += [f"{self.name}{_labels(self.labels, k)} {v:g}" for k, v in sorted(self._v.items())]
        return out


class Histogram:
    def __init__(self, name: str, help_: str, labels: tuple = (), buckets=LATENCY_BUCKETS):
        self.name, self.help, self.labels, self.buckets = name, help_, labels, tuple(buckets)
        self._v: dict[tuple, list] = {}
        self._lock = threading.Lock()

    def observe(self, value: float, *values) -> None:
        with self._lock:
            row = self._v.setdefault(tuple(values), [[0] * len(self.buckets), 0.0, 0])
            i = bisect.bisect_left(self.buckets, value)
            if i < len(self.buckets):
                row[0][i] += 1
            row[1] += value
            row[2] += 1

    def count(self, *values) -> int:
        row = self._v.get(tuple(values))
        return row[2] if row else 0

    def render(self) -> list[str]:
        out = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} histogram"]
        with self._lock:
            for k, (counts, total, n) in sorted(self._v.items()):
                acc = 0
                for b, c in zip(self.buckets, counts):
                    acc += c
                    out.append(f"{self.name}_bucket{_labels(self.labels + ('le',), k + (f'{b:g}',))} {acc}")
                out.append(f"{self.name}_bucket{_labels(self.labels + ('le',), k + ('+Inf',))} {n}")
                out.append(f"{self.name}_sum{_labels(self.labels, k)} {total:g}")
                out.append(f"{self.name}_count{_labels(self.labels, k)} {n}")
        return out


class Metrics:
    """All ClaimSense metrics for one process. Gauges are read live from the services when /metrics is scraped."""

    def __init__(self):
        self.started = time.time()
        self.http = Counter("claimsense_http_requests_total", "HTTP requests by route and status",
                            ("method", "route", "status"))
        self.http_seconds = Histogram("claimsense_http_request_seconds", "HTTP request latency by route", ("route",))
        self.turns = Counter("claimsense_chat_turns_total", "Assistant turns by outcome and answering layer",
                             ("outcome", "layer"))
        self.chat_seconds = Histogram("claimsense_chat_turn_seconds", "Assistant turn latency by layer", ("layer",))
        self.tokens = Counter("claimsense_llm_tokens_total", "Model tokens used by assistant turns", ("direction",))
        self.spend = Counter("claimsense_cost_inr_total", "Cost of assistant turns in INR by component", ("component",))
        self.grounding_failures = Counter("claimsense_grounding_failures_total",
                                          "Answers withheld because they failed the grounding check")
        self.collectors: list = []          # callables returning extra exposition lines (gauges)

    def chat_turn(self, result: dict, s, run: str) -> None:
        """Record one assistant turn (live traffic only; evaluation and pre-warm runs are not counted)."""
        if run != "live":
            return
        model = result["model"]
        layer = ("cache" if result["cache_hit"] else "rules" if model == "rules" else
                 "extractive" if model == "extractive" else "none" if model == "none" else
                 "strong" if model == s.model_strong else "lite")
        self.turns.inc(result["type"], layer)
        self.chat_seconds.observe(result["latency_ms"] / 1000.0, layer)
        self.tokens.inc("in", by=result["tokens"]["prompt"])
        self.tokens.inc("out", by=result["tokens"]["output"])
        for k, v in result["cost_inr"].items():
            if k != "total":
                self.spend.inc(k, by=v)
        if result["type"] == "fallback":
            self.grounding_failures.inc()

    def render(self) -> str:
        lines = ["# HELP claimsense_uptime_seconds Seconds since this process started",
                 "# TYPE claimsense_uptime_seconds gauge", f"claimsense_uptime_seconds {time.time() - self.started:.0f}"]
        for m in (self.http, self.http_seconds, self.turns, self.chat_seconds, self.tokens, self.spend,
                  self.grounding_failures):
            lines += m.render()
        for collect in self.collectors:
            try:
                lines += collect()
            except Exception as e:  # noqa: BLE001  (a broken gauge must not break the scrape)
                log.warning("Metrics collector failed (%s)", type(e).__name__)
        return "\n".join(lines) + "\n"


def gauge(name: str, help_: str, rows: list[tuple[dict, float]]) -> list[str]:
    out = [f"# HELP {name} {help_}", f"# TYPE {name} gauge"]
    for labels, value in rows:
        out.append(f"{name}{_labels(tuple(labels), tuple(labels.values()))} {value:g}")
    return out


def service_gauges(svc):
    """Live state read at scrape time: knowledge base, model providers and breakers, pre-warming."""
    def collect() -> list[str]:
        snap = svc.kb.current()
        lines = gauge("claimsense_kb_info", "Knowledge base being served (value is always 1)",
                      [({"version": snap.version or "none"}, 1)])
        lines += gauge("claimsense_kb_clauses", "Clauses in the served knowledge base", [({}, len(snap.clauses))])
        a = svc.assistant
        lines += gauge("claimsense_llm_circuit_open", "1 while the pipeline's model circuit breaker is open",
                       [({}, 1 if a.breaker.failures >= a.breaker.threshold else 0)])
        if hasattr(svc.llm, "status"):
            st = svc.llm.status()
            lines += gauge("claimsense_llm_provider_served", "Answers written by each model provider",
                           [({"provider": p["name"]}, p["served"]) for p in st])
            lines += gauge("claimsense_llm_provider_failures", "Failed calls to each model provider",
                           [({"provider": p["name"]}, p["failures"]) for p in st])
            lines += gauge("claimsense_llm_provider_circuit_open", "1 while a provider is paused after failures",
                           [({"provider": p["name"]}, 1 if p["state"] == "open" else 0) for p in st])
        budgets = [({"company": c.settings.tenant}, c.budget.spent() / c.settings.monthly_ai_budget_inr)
                   for c in svc.companies() if c.settings.monthly_ai_budget_inr > 0]
        if budgets:
            lines += gauge("claimsense_ai_budget_used_ratio", "Share of this month's AI budget used", budgets)
        pw = svc.prewarm
        lines += gauge("claimsense_prewarm_running", "1 while the cache warmer is running", [({}, int(pw.running))])
        if pw.last:
            lines += gauge("claimsense_prewarm_last_stored", "Answers stored by the last warm-up",
                           [({"version": pw.last["version"]}, pw.last["stored"])])
        return lines
    return collect


# ------------------------------------------------------------------------------------------ tracing and errors
def setup_tracing(app, settings) -> bool:
    if not settings.otel_endpoint:
        return False
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        log.warning("OTEL_EXPORTER_OTLP_ENDPOINT is set but the opentelemetry packages are not installed "
                    "(pip install opentelemetry-sdk opentelemetry-exporter-otlp opentelemetry-instrumentation-fastapi)")
        return False
    provider = TracerProvider(resource=Resource.create({"service.name": settings.otel_service_name,
                                                        "deployment.environment": settings.app_env}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))   # reads the OTEL_* env vars itself
    trace.set_tracer_provider(provider)
    # Span names use route templates; request bodies and query strings are not recorded.
    FastAPIInstrumentor.instrument_app(app, excluded_urls="health,ready,metrics,assets")
    log.info("OpenTelemetry tracing on (%s)", settings.otel_endpoint)
    return True


def _scrub(event, _hint):
    """Never send request bodies, cookies, headers or query strings to Sentry."""
    req = event.get("request")
    if isinstance(req, dict):
        for k in ("data", "cookies", "headers", "query_string", "env"):
            req.pop(k, None)
    event.pop("user", None)
    return event


def setup_sentry(settings) -> bool:
    if not settings.sentry_dsn:
        return False
    try:
        import sentry_sdk
    except ImportError:
        log.warning("SENTRY_DSN is set but sentry-sdk is not installed (pip install sentry-sdk)")
        return False
    from . import __version__

    sentry_sdk.init(dsn=settings.sentry_dsn, environment=settings.app_env, release=f"claimsense@{__version__}",
                    send_default_pii=False, max_request_body_size="never", before_send=_scrub,
                    traces_sample_rate=settings.sentry_traces_rate)
    log.info("Sentry error reporting on")
    return True
