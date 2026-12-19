# ClaimSense at scale: design and implementation plan

Goal: serve **100,000+ employees a month** (designed to grow to 1M) across many companies, with **99.9% availability**, **answers in under 2.5 s for 95% of questions**, and **privacy by design** (data in India, isolated per company, never used for model training).

Status legend: ✅ built and tested here · 🔨 written, still needs an account, hardware or outside firm to finish

---

## 1. Design principles

1. **Answer from the cheapest layer that can.** Rules, then cache, then a small model, then a strong model, then quote the clause. Most questions never need a model call.
2. **Nothing talks to an AI provider directly.** One LLM gateway handles routing, failover, quotas, cost metering and the PII guard.
3. **Stateless services.** All state is in Postgres, Redis and object storage, so any copy serves any request and copies scale up and down freely.
4. **Separate the fast path from the slow path.** Chat answers in seconds; uploads, OCR and indexing run in background workers.
5. **Isolation by default.** Every company has its own database schema, cache keys, files, encryption key and audit log.
6. **The model sees as little as possible.** Masked question plus policy clauses; never names, IDs or history.
7. **Every change is measured.** The evaluation gate, live quality signals and cost per tenant decide what ships.

## 2. Target architecture

```
 Users ─▶ CDN + WAF ─▶ load balancer / API gateway ─▶ chat service (autoscaled) ─┬─▶ Redis (cache, sessions, rate limits)
                                                    └▶ admin service ─▶ job queue ─▶ ingestion workers
 chat service ─▶ retrieval (vector DB + BM25, per tenant)
 chat service ─▶ LLM gateway ─▶ Gemini (Vertex AI, India) │ 2nd provider │ self-hosted model (GPU) │ quote clause
 data: Postgres primary + replicas + PgBouncer (a schema per company) · object storage (per-tenant keys) · analytics queue → warehouse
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

| # | Work item | How | Files | Status |
|---|---|---|---|---|
| 2.1 | **Multi-tenancy** | Each company has its own Postgres schema, cache prefix, rate limits, job queue, audit log, settings and data key, chosen by the address in the browser. **Changed from the plan:** schemas instead of a `tenant_id` column with row-level security, because a forgotten filter then cannot leak data, one company can be restored or deleted alone, and existing queries stay as they are. Limit: thousands of companies on one database would need splitting. Managed from the command line | `tenants.py`, `services.py`, `db.py`, `cli.py`, `tests/test_tenants.py`, `tests/test_postgres.py` | ✅ |
| 2.2 | **Background job queue** | An upload now only stores the file and queues a job, then returns; a worker extracts, splits, tags and reads limits, and the HR page refreshes itself until it's done. The queue lives in the database (no extra service): Postgres workers claim jobs with `FOR UPDATE SKIP LOCKED`, so any number of instances share it safely. Failed jobs retry with a growing delay (`JOB_MAX_ATTEMPTS`), then the document shows HR why; jobs left by a crashed worker are picked up again after `JOB_TIMEOUT_SECONDS`. Workers run inside each web process (`JOB_WORKERS=1`) or as a separate service (`JOB_WORKERS=0` + `python -m claimsense worker`). `JOB_MODE=inline` keeps the old behaviour. Cache warming already ran in the background (1.3) | `claimsense/jobs.py`, `models.py` (Job), `kb/knowledge.py`, `api/admin.py`, `admin.js`, `cli.py`, `tests/test_jobs.py` | ✅ |
| 2.3 | **Object storage + per-tenant keys** | Policy files in the database, on disk, S3 or Google Cloud Storage, encrypted with a key per company that is itself locked by `DATA_ENCRYPTION_KEY` or Cloud KMS. Covers original files only; clause text, chats and accounts rely on database disk encryption | `storage.py`, `kb/knowledge.py`, `tests/test_storage.py` | ✅ |
| 2.4 | **India region** | Terraform for Mumbai: Cloud Run, Cloud SQL, Redis, Cloud Storage, secrets, load balancer, alerts. Gemini through Vertex AI in a chosen region. **Never applied: needs your Google Cloud account** | `infra/gcp/`, `assistant/llm.py` (VertexLLM) | 🔨 written |
| 2.5 | **SSO and SCIM** | OpenID Connect sign-in (Entra, Okta, Google Workspace, Keycloak) and SCIM 2.0 for joiners, changes and leavers. SAML not built, since those providers all offer OpenID Connect. **Not yet tried against a real Entra or Okta account** | `api/oidc.py`, `api/scim.py`, `tests/test_sso_scim.py` | ✅ |
| 2.6 | **Per-tenant quotas and budgets** | Monthly AI budget per company: warning at 80%, cheaper layers only at 100%. Messages per minute for a whole company | `budget.py`, `pipeline.py`, `api/employee.py`, `tests/test_operations.py` | ✅ |
| 2.7 | **Read replicas + PgBouncer** | HR cost dashboards read from `DATABASE_REPLICA_URL` and fall back to the main database. `DB_PGBOUNCER=1` for transaction pooling. Chat history still reads the main database, so people always see their latest message | `costs.py`, `db.py`, `services.py` | ✅ |
| 2.8 | **Async analytics** | Every 6 hours a job writes new cost rows and feedback to object storage as compressed files BigQuery or Athena can load. Statistics only: no questions, no names | `analytics.py`, `tests/test_storage.py` | ✅ |

### Phase 3 · Enterprise (months 4–6) → 1M+ users

| # | Work item | How | Files | Status |
|---|---|---|---|---|
| 3.1 | **Dedicated and sovereign tiers** | Own schema (default), own database (`TENANT_<NAME>_DATABASE_URL`) or own deployment. Customer's own network: Docker Compose with a vLLM model and no route to the internet; `SOVEREIGN=1` refuses outside services. **Not yet run on a GPU server** | `config.py`, `deploy/sovereign/` | 🔨 written |
| 3.2 | **Disaster recovery** | Runbook, two-zone database, Delhi standby, point-in-time recovery, and `claimsense verify` after a restore. CI backs up and restores two companies on every change. **Failover never timed, so RPO and RTO are still targets** | `docs/DISASTER_RECOVERY.md`, `infra/gcp/`, `cli.py`, `ci.yml` | 🔨 written |
| 3.3 | **Model lifecycle** | `CANDIDATE_MODE=shadow` compares a new model silently; `canary` gives it a share of conversations. Every canary answer must pass the grounding check, or the current model answers instead; it stops itself if too many fail. Raising the share is a manual setting | `assistant/rollout.py`, `tests/test_operations.py` | ✅ |
| 3.4 | **Human review loop** | HR portal → Answer reviews: answers rated not helpful, and answers withheld by the grounding check. Marking one wrong saves a test case, clears cached answers, and can be run with `eval_plus --sets reviewed` | `api/reviews.py`, `admin.js`, `tests/test_operations.py` | ✅ |
| 3.5 | **Compliance** | DPDP duties, breach runbook, draft employee notice, control list, sealed audit log, weekly dependency scan. **Penetration test, ISO 27001, SOC 2 and contracts need outside firms** | `docs/COMPLIANCE.md`, `audit.py`, `security.yml` | 🔨 needs auditors |

---

## 5. Privacy and security model

| Control | Today | Target |
|---|---|---|
| What the model sees | masked question + clauses (numbers, IDs, names, addresses) | same, with ML entity detection on by default |
| Where data lives | Render, Singapore (India setup written, not applied) | India region; sovereign tier in the customer's own cloud |
| Encryption | TLS in transit; provider-managed at rest; policy files also with a key per company when set | the same for every deployment, key in KMS |
| Company isolation | a schema per company, or its own database or deployment | a database login per company |
| Identity | invite-only, Google sign-in, HR-approved access requests, company SSO (OIDC) + SCIM | tried with each customer's provider |
| AI provider terms | Gemini API | Vertex AI enterprise terms: no training, no retention; DPA with every sub-processor |
| Retention | automatic deletion, set per company; employees download or delete their own data | periods agreed with each company |
| Audit | audit log with CSV export, sealed hourly so changes show | seals also copied outside the database |

## 6. Reliability targets

| SLO | Target |
|---|---|
| Availability | 99.9% monthly |
| Answer latency (p95) | < 2.5 s |
| Grounded answers | 100% of shown answers pass the grounding check |
| RPO / RTO | ≤ 5 min / ≤ 1 h |
| Model outage impact | 0 error pages: failover, then quote the clause |
