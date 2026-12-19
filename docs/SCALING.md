# ClaimSense at scale: design and implementation plan

Goal: serve **100,000+ employees a month** (designed to grow to 1M) across many companies, with **99.9% availability**, **answers in under 2.5 s for 95% of questions**, and **privacy by design** (data in India, isolated per company, never used for model training).

Status legend: ✅ done · 🔨 in progress · ⬜ planned

---

## 1. Design principles

1. **Answer from the cheapest layer that can.** Rules, then cache, then a small model, then a strong model, then quote the clause. Most questions never need a model call.
2. **Nothing talks to an AI provider directly.** One LLM gateway handles routing, failover, quotas, cost metering and the PII guard.
3. **Stateless services.** All state is in Postgres, Redis and object storage, so any copy serves any request and copies scale up and down freely.
4. **Separate the fast path from the slow path.** Chat answers in seconds; uploads, OCR and indexing run in background workers.
5. **Isolation by default.** Every row, vector, cache key, file and log line carries a tenant ID, and the database enforces it.
6. **The model sees as little as possible.** Masked question plus policy clauses; never names, IDs or history.
7. **Every change is measured.** The evaluation gate, live quality signals and cost per tenant decide what ships.

## 2. Target architecture

```
 Users ─▶ CDN + WAF ─▶ load balancer / API gateway ─▶ chat service (autoscaled) ─┬─▶ Redis (cache, sessions, rate limits)
                                                    └▶ admin service ─▶ job queue ─▶ ingestion workers
 chat service ─▶ retrieval (vector DB + BM25, per tenant)
 chat service ─▶ LLM gateway ─▶ Gemini (Vertex AI, India) │ 2nd provider │ self-hosted model (GPU) │ quote clause
 data: Postgres primary + replicas + PgBouncer (row-level security) · object storage (per-tenant keys) · analytics queue → warehouse
 observability: OpenTelemetry traces, metrics, logs, alerts on every service
```

## 3. Capacity model

| | 100K users/month | 1M users/month |
|---|---|---|
| Questions/month (~5 each) | 500K | 5M |
| Busy-moment load | 5–25 answers/s | 50–250 answers/s |
| AI calls after rules and cache (~25–50%) | 125K–250K/month | 1.25M–2.5M/month |
| Chat service | 2–4 instances | 10–20, autoscaled |
| Database | primary + 1 replica | primary + 2–3 replicas + PgBouncer |

Measured today: ~66 answers/s per worker, 0 errors at 500 simultaneous chats (`docs/CAPACITY.md`). The constraint at scale is model quota and reliability, which phases 1 and 2 address.

---

## 4. Implementation plan

### Phase 1 · Production-ready on the current stack (weeks 1–4) → 100K users/month

| # | Work item | How | Files | Status |
|---|---|---|---|---|
| 1.1 | **LLM gateway with provider failover** | Provider chain (Gemini → any OpenAI-compatible provider: OpenAI, Groq, Together, OpenRouter, vLLM, Ollama), a circuit breaker per provider, optional hedged requests, per-provider prices in the cost receipt, status for HR. Off unless `LLM_FALLBACK_URL` is set | `assistant/gateway.py`, `assistant/llm.py`, `costs.py`, `config.py`, `api/admin.py`, `cli.py`, `tests/test_gateway.py` | ✅ |
| 1.2 | **L0 rules answers** | Answer "what is my limit for X" straight from the published limits table when exactly one limit matches the employee's grade and tier, with the clause cited and the grounding check still applied; no model call | `assistant/rules.py`, `pipeline.py`, `config.py` (lever `rules`), `tests/test_rules.py` | ✅ |
| 1.3 | **Cache pre-warming** | After publish, a background job answers the most-asked questions for every grade × tier scope | `assistant/prewarm.py`, `pipeline.py`, `api/admin.py`, `cli.py` (`prewarm`), `tests/test_prewarm.py` | ✅ |
| 1.4 | **Stronger PII masking** | Names (from the company directory, after cue words like "my manager …", and optionally Presidio with `PII_NER=presidio`), street addresses, PIN codes and employee IDs, on top of the number patterns, for every message sent to the assistant. Masking stays one-way: answers never need the identity, so nothing reversible is kept | `pii.py`, `services.py`, `api/employee.py`, `api/admin.py`, `tests/test_pii_names.py` | ✅ |
| 1.5 | **Metrics and tracing** | `/metrics` in Prometheus format (no extra package): requests and latency by route template, turns by outcome and answering layer (cache, rules, lite, strong, extractive), tokens, spend by component, grounding failures, provider calls, failures and breaker state, served KB, pre-warming. Bearer `METRICS_TOKEN`; off in production without one. OpenTelemetry tracing when `OTEL_EXPORTER_OTLP_ENDPOINT` is set; Sentry when `SENTRY_DSN` is set, with request bodies, cookies and headers stripped | `observability.py`, `main.py`, `services.py`, `pipeline.py`, `tests/test_observability.py` | ✅ |
| 1.6 | **Data retention and employee rights** | `CHAT_RETENTION_DAYS` deletes chats untouched that long and anonymises their cost rows (costs stay, text and person go); runs at start and every 6 hours, or `python -m claimsense retention`. Employees: account menu → Your data → download everything held about them (JSON) or delete all their chats; both audited without content (DPDP Act access and erasure) | `privacy.py`, `services.py`, `api/employee.py`, `web/assets/js/employee.js`, `cli.py`, `tests/test_privacy.py` | ✅ |
| 1.7 | **Streaming answers** | `POST /api/chat/stream` (server-sent events): progress at once (reading → searching the policies → writing → checking every number), then the verified answer, which the page types out. Model text is deliberately not streamed raw, because every answer must pass the grounding check before anyone sees it. Falls back to `/api/chat` if a proxy buffers the stream; keep-alive comments every 15 s | `api/employee.py`, `pipeline.py` (progress callback), `web/assets/js/employee.js`, `app.css`, `tests/test_streaming.py` | ✅ |
| 1.8 | **Production hosting** | Paid Render Blueprint `addons/deploy/render-production.yaml`: 2 always-on Standard instances, Postgres 16 `basic-1gb` with backups and PITR, Key Value (Redis) for cache and rate limits, all on the private network; image `Dockerfile.production` with bge + cross-encoder baked in on CPU PyTorch, Sentry and OpenTelemetry installed. Database connections capped at 80; `check` and start-up print production advice (memory cache with several workers, fallback search, no backup model, no retention, no metrics token, too many DB connections). Image not yet built here (no Docker on this machine) | `addons/deploy/`, `config.py`, `cli.py`, `services.py`, `docs/DEPLOY.md`, `tests/test_production_config.py` | ✅ |
| 1.9 | **Real-model evaluation in CI** | `.github/workflows/real-eval.yml` runs the evaluation on Gemini for release tags, PRs into `release/*` and by hand; skipped without the `GEMINI_API_KEY` secret; one paid run at a time. `--max-spend-inr` (default ₹25 in CI) stops the run with exit 3; `--gate` fails it (exit 1) on an accuracy drop of more than 2 points per set against `eval/baseline-gemini.json`, or on any cache leak or stale answer. Normal CI now runs the same gate on the mock model (`eval/baseline-mock.json`). The Gemini baseline is created by the first reviewed run | `addons/gate.py`, `addons/eval_plus.py`, `.github/workflows/`, `eval/baseline-mock.json`, `addons/tests/test_gate.py` | ✅ |

### Phase 2 · Multi-company platform in India (months 2–3)

| # | Work item | How | Status |
|---|---|---|---|
| 2.1 | **Multi-tenancy** | `tenant_id` on every table, Postgres row-level security, tenant in cache keys, vector filters, queue messages and logs; per-tenant settings, budgets and retention | ⬜ |
| 2.2 | **Background job queue** | An upload now only stores the file and queues a job, then returns; a worker extracts, splits, tags and reads limits, and the HR page refreshes itself until it's done. The queue lives in the database (no extra service): Postgres workers claim jobs with `FOR UPDATE SKIP LOCKED`, so any number of instances share it safely. Failed jobs retry with a growing delay (`JOB_MAX_ATTEMPTS`), then the document shows HR why; jobs left by a crashed worker are picked up again after `JOB_TIMEOUT_SECONDS`. Workers run inside each web process (`JOB_WORKERS=1`) or as a separate service (`JOB_WORKERS=0` + `python -m claimsense worker`). `JOB_MODE=inline` keeps the old behaviour. Cache warming already ran in the background (1.3) | `claimsense/jobs.py`, `models.py` (Job), `kb/knowledge.py`, `api/admin.py`, `admin.js`, `cli.py`, `tests/test_jobs.py` | ✅ |
| 2.3 | **Object storage + per-tenant keys** | Policy files move from Postgres to object storage, encrypted with a per-tenant key in a key-management service (envelope encryption; deleting the key shreds the data) | ⬜ |
| 2.4 | **India region** | Containers + managed Postgres + Redis + KMS in an India cloud region; Gemini through Vertex AI in-region with no-training, no-retention terms | ⬜ |
| 2.5 | **SSO and SCIM** | SAML/OIDC for Google Workspace, Microsoft Entra, Okta; SCIM provisioning keeps grades, cities and leavers in sync | ⬜ |
| 2.6 | **Per-tenant quotas and budgets** | Token-bucket limits and monthly AI budgets per company in the gateway; alert at 80%, cheaper layers only at 100% | ⬜ |
| 2.7 | **Read replicas + PgBouncer** | Dashboards and history read from replicas; connection pooling in front of Postgres | ⬜ |
| 2.8 | **Async analytics** | Cost rows and feedback go through a queue into a warehouse | ⬜ |

### Phase 3 · Enterprise (months 4–6) → 1M+ users

| # | Work item | How | Status |
|---|---|---|---|
| 3.1 | **Dedicated and sovereign tiers** | Own schema or own deployment per customer; sovereign tier runs in the customer's cloud with a self-hosted model (vLLM on GPU) and no external AI calls | ⬜ |
| 3.2 | **Disaster recovery** | Multi-zone, point-in-time recovery (RPO ≤ 5 min), standby in a second Indian region (RTO ≤ 1 h), blue-green deploys, monthly failover drills | ⬜ |
| 3.3 | **Model lifecycle** | Shadow testing and canary rollout (5% → 25% → 100%) for new models, scored against the evaluation set | ⬜ |
| 3.4 | **Human review loop** | Low-confidence and 👎 answers go to an HR review queue; corrections become new test cases | ⬜ |
| 3.5 | **Compliance** | Penetration tests, DPDP Act processes (notice, rights, breach response, processor agreements), ISO 27001 / SOC 2 readiness | ⬜ |

---

## 5. Privacy and security model

| Control | Today | Target |
|---|---|---|
| What the model sees | masked question + clauses (numbers, IDs, names, addresses) | same, with ML entity detection on by default |
| Where data lives | Render, Singapore | India region; sovereign tier in the customer's own cloud |
| Encryption | TLS in transit; provider-managed at rest | per-tenant keys in KMS, crypto-shredding on exit |
| Company isolation | one deployment per company | tenant ID + Postgres row-level security; dedicated tiers |
| Identity | invite-only, Google sign-in, HR-approved access requests | SSO (SAML/OIDC) + SCIM |
| AI provider terms | Gemini API | Vertex AI enterprise terms: no training, no retention; DPA with every sub-processor |
| Retention | `CHAT_RETENTION_DAYS` automatic deletion; employees download or delete their own data | per-company retention periods |
| Audit | audit log with CSV export | append-only, tamper-evident, exportable for auditors |

## 6. Reliability targets

| SLO | Target |
|---|---|
| Availability | 99.9% monthly |
| Answer latency (p95) | < 2.5 s |
| Grounded answers | 100% of shown answers pass the grounding check |
| RPO / RTO | ≤ 5 min / ≤ 1 h |
| Model outage impact | 0 error pages: failover, then quote the clause |
