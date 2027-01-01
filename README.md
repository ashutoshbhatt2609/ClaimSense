# ClaimSense

ClaimSense is an HR workspace for employees, project leaders and HR administrators. Employees can check the clause behind a policy answer, ask HR about an exception, apply for leave, submit a receipt and follow the decision. HR controls the published rules and reviews requests. The project began as the CodeRed’26 reimbursement policy assistant.

## What you can do

| Workspace | Main workflows |
| --- | --- |
| Employee | Ask follow-up policy questions with citations, check entitlements, submit leave and reimbursement requests, view decisions, and see assigned project tasks. |
| HR operations | Manage employees and access requests, review leave against working days and team absences, prioritise claims by grade or age, inspect receipts and export monthly claim records. |
| Policy administration | Upload documents, review extracted clauses and conflicts, link amendments, publish a version or roll back. Test answers against a grade and city before announcing a change. |
| Internal communications | Target announcements by employee group, track acknowledgements, browse the newsletter and holiday calendar, or move an unresolved question to a private HR desk thread. |
| Project leaders and HR | HR creates projects and appoints leaders. Leaders assign work and review completed tasks. HR can review goals, checked work and delivery dates in the performance view. |
| Operations and audit | Trace administrative actions and decisions, inspect answer quality and estimated costs, and configure daily AI token limits per person and company. |

## Try an employee-to-HR workflow

1. Start the app using the quick start below. Open the HR portal at `/admin` to review a published sample policy and prepare an employee account.
2. In a separate browser profile, sign in as the employee at `/app`. Ask about a hotel limit and open its cited clause. For leave, choose dates spanning a weekend and check which working days count.
3. Submit the leave request, open it in the HR queue and record a decision. Return to the employee session to see the outcome and reviewer note.

Use `DEMO_DATA=0` before starting a new database for a real organisation to disable the sample activity. Sample policy seeding is controlled separately by `SEED_SAMPLE_POLICIES`.

**Read next:** [docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md) covers the full flow, architecture and which APIs are used versus built in. [docs/DEPLOY.md](docs/DEPLOY.md) covers hosting on Render with Postgres, plus Google sign-in setup. [docs/ENVIRONMENT.md](docs/ENVIRONMENT.md) lists every environment variable and where to get each value. [docs/CAPACITY.md](docs/CAPACITY.md) has the load-test results and how to scale. [docs/BRIEF_COVERAGE.md](docs/BRIEF_COVERAGE.md) maps every requirement of the brief to the code and a way to check it. [docs/DEMO.md](docs/DEMO.md) is a 5-minute demo script.

---

## Quick start (local, no external services, no API key)

```bash
pip install -r requirements-dev.txt
cp .env.example .env          # set APP_ENV=development, COOKIE_SECURE=0, ADMIN_EMAIL, ADMIN_PASSWORD
                              # optional: DEMO_EMPLOYEE_PASSWORD=... to create three demo employees
uvicorn claimsense.main:app --reload
```

Open http://localhost:8000 and sign in with `ADMIN_EMAIL` / `ADMIN_PASSWORD`. On first start the sample policies in `policies/` are loaded and published, so the assistant works straight away (set `SEED_SAMPLE_POLICIES=0` to start empty). With no API key, answers come from an offline mock model, so the full pipeline, costing and evaluation still run.

For real answers set `LLM_PROVIDER=claude` and `ANTHROPIC_API_KEY`, or `LLM_PROVIDER=gemini` and `GEMINI_API_KEY`.

## Deploy

### Render (recommended): web service + managed Postgres + HTTPS

Push the repository to GitHub, then in Render choose **New → Blueprint** with **Blueprint Path** `addons/deploy/render-free.yaml`. It creates a free web service and a free Postgres database. Step-by-step instructions, including Google sign-in, are in [docs/DEPLOY.md](docs/DEPLOY.md).

### Docker Compose (API + Postgres + Redis, optional Qdrant and HTTPS)

```bash
cp .env.example .env     # fill in POSTGRES_PASSWORD, ADMIN_EMAIL, ADMIN_PASSWORD, PUBLIC_URL, GEMINI_API_KEY
docker compose up -d --build                         # http://localhost:8000
docker compose --profile tls up -d                   # + Caddy with automatic HTTPS for DOMAIN=hr.example.com
docker compose --profile qdrant up -d                # + Qdrant (also set VECTOR_BACKEND=qdrant)
FULL_MODELS=1 docker compose build                   # bge-small embeddings + cross-encoder reranker (~2 GB)
```

The container runs as a non-root user, runs `python -m claimsense init` once before starting the workers, and has a health check on `/ready`. Everything, including the original uploaded files, lives in Postgres, so app containers keep no state.

### Any container platform

Build the `Dockerfile` (it listens on `$PORT`, default 8000) and set at least `DATABASE_URL` (Postgres), `PUBLIC_URL`, `COOKIE_SECURE=1`, `ADMIN_EMAIL`, `ADMIN_PASSWORD` (or Google sign-in) and, with more than one replica, `CACHE_BACKEND=redis` + `REDIS_URL`. Serve over HTTPS (production refuses to start without secure cookies). `postgres://` URLs from hosting providers are accepted as-is.

### Management commands

```bash
python -m claimsense check                         # effective configuration and production problems
python -m claimsense init                          # tables, first admin, sample policies (idempotent)
python -m claimsense create-admin someone@corp.com # add or promote an HR admin; prints a one-time activation link
```

---

## How HR works with it

1. **Upload** PDF, Word, Excel, CSV, Markdown or text files (up to 20 at once, 15 MB each). Duplicates are refused.
2. **Extraction.** Each file is split into clauses (headings, numbered sections, tables turned into sentences). For each clause ClaimSense infers the category, the grades and city tiers it applies to, the effective date and whether it replaces another clause, and reads every money limit with its grade range, tier and unit. Rules do this offline; with `LLM_ANNOTATION=1` and Gemini, one extra call per document helps, and its cost is counted as ingestion. Structured files (`## KEY | Title` plus `applies:` / `supersedes:` lines) are taken as written.
3. **Parameters.** The grade scheme (L1–L5, M1–M4, Band A…), city tiers, the city list ("Tier-1 cities are …") and the default tier are derived from the documents themselves. HR can override any of them; overrides survive later uploads.
4. **Review.** HR can correct categories, grades, tiers and "Replaces" links, and hold clauses back. Uploaded text that looks like instructions to the assistant (prompt injection) is held back automatically. ClaimSense also flags **conflicting limits across documents**, for example an old ₹20,000 learning cap next to a new ₹25,000 one, until HR links them.
5. **Publish.** A publish creates an immutable version (clauses, parameters, index). Employees keep the previous version until then, and HR can make any earlier version live again. Every worker picks up a publish or rollback within `KB_REFRESH_SECONDS`.
6. **People.** Add employees one by one or import a CSV/XLSX roster. Each gets a one-time activation link and sets their own password. Their grade and city come from HR's record, so the assistant never has to trust what an employee claims about themselves.

## How a question is answered

```
Employee message
  → PII masking            phone, PAN, Aadhaar, card, bank and email numbers removed before anything else
  → Context builder        follow-ups rewritten into standalone questions; rolling summary, not full history
  → Semantic cache         scoped to policy version + grade + city tier → a hit costs almost nothing
  → Hybrid retrieval       dense (bge-small / Qdrant, filtered by city tier) + BM25, fused with RRF
  → Rerank, keep top 3     cross-encoder (or lexical); amendments replace the clauses they supersede
  → Off-policy?            low coverage → polite refusal, no model call
  → Missing details?       answer depends on an unknown grade or city → one clarifying question, no model call
  → Router                 Flash-Lite by default; Flash for comparisons, calculations, amendments or weak retrieval
  → LLM answer + citation  clauses are passed as data, never as instructions
  → Grounding check        must cite a retrieved clause and every number must appear in it → else escalate once → else fall back
  → Cost ledger            every component priced per answer and per conversation
```

Employees' entitlements panel is computed directly from the published limits (no LLM call), so it is exact and free.

## Cost ladder (`python -m eval.run_eval`)

Each rung switches on one more lever over 44 golden conversations (53 turns) replayed twice, so every saving is measured. HR can switch the levers for live traffic in **Cost optimisation**.

| Rung | Accuracy | ₹ / conversation (total) | ₹ / conversation (variable) | Index (variable) | Cache hit | Strong model |
|---|---|---|---|---|---|---|
| Basic RAG | 90.6% | 0.0564 | 0.0384 | 100 | 0% | 91% |
| + Cache | 90.6% | 0.0353 | 0.0172 | 45 | 50% | 41% |
| + Routing | 90.6% | 0.0326 | 0.0145 | 38 | 50% | 32% |
| + Retrieval | 100.0% | 0.0221 | 0.0040 | 10 | 50% | 5% |
| + Trimming | 100.0% | 0.0207 | 0.0026 | 7 | 50% | 5% |

Read these carefully: they come from the **mock model**. Token counts are estimated from the real prompts, so the relative savings are meaningful, but rerun with `LLM_PROVIDER=gemini` for real accuracy and real costs. Replaying the set twice is what produces the ~50% cache hit rate (`--passes 1` is the pessimistic case). Prices in `.env.example` are placeholders; check current Gemini prices and the exchange rate. "Variable" is what the levers control; "total" adds amortised ingestion and infrastructure, which depend on volume (`QUERIES_PER_MONTH`, `QUERIES_PER_POLICY_VERSION`).

## Security

- Separate roles: HR admin and employee. The admin API rejects employees; pages redirect by role.
- Sign in with Google (OpenID Connect with state, nonce and PKCE; issuer, audience, expiry and verified email checked; optional domain allow-list). Only accounts HR created can sign in.
- Passwords hashed with Argon2; at least 10 characters with letters and digits; lockout after 5 failed sign-ins for 15 minutes; sign-in and activation are rate limited.
- Opaque server-side sessions in an HttpOnly, SameSite=Lax cookie (Secure in production), CSRF token on every change, sessions revoked on password change or deactivation.
- Strict Content-Security-Policy (no inline scripts), HSTS, `nosniff`, `frame-ancestors 'none'`, `no-store` on API responses.
- PII masked before the LLM, cache, ledger or database see a message.
- Uploaded documents are screened for prompt injection and treated as data in prompts. Zip bombs, oversized PDFs and unsupported types are refused. Originals are only served as downloads.
- CSV exports neutralise spreadsheet formulas.
- Audit log of sign-ins, uploads, edits, publishes, rollbacks and account changes.
- The first admin must change the bootstrap password at first sign-in in production.

## Layout

```
claimsense/
  main.py            app factory, security headers, pages, /health and /ready
  cli.py             init, create-admin, check
  config.py db.py models.py security.py pii.py audit.py services.py costs.py
  community.py       audience rules for announcements, default channels
  api/               auth.py, employee.py, admin.py, community.py, schemas.py, deps.py
  kb/                extract (PDF/DOCX/XLSX/CSV/MD/TXT), segment, annotate (metadata, limits, conflicts),
                     params (grades, tiers, cities), knowledge (draft → publish → versions)
  rag/               embeddings, BM25, vector store, hybrid retrieval and rerank
  assistant/         pipeline, dialogue, router, prompts, LLM clients, grounding, cache and sessions
web/                 login, activate, employee app, admin portal (plain JS modules, no build step)
policies/            sample policies loaded on first start
eval/                golden set and the cost-ladder evaluation
tests/               pytest: ingestion, pipeline, API, security
deploy/              Caddyfile for HTTPS
```

## Tests

```bash
python -m pytest                                   # ingestion, parameters, pipeline, auth, RBAC, CSRF, PII, HR flow, community
python -m eval.run_eval                            # cost ladder + accuracy; fails if a lever costs accuracy
LOADTEST_PASSWORD=... python scripts/loadtest.py --email employee@corp.com --users 20 --seconds 30
```

## Not yet verified

- The Gemini, Qdrant, Redis, Postgres and sentence-transformers code paths, and the Docker image, have not been run in the development environment (no Docker or API key there). CI builds and smoke-tests the image; run the eval with Gemini before quoting accuracy or cost.
- Google sign-in is covered by automated tests with Google's token endpoint stubbed out. Try it once against a real Google OAuth client before go-live.
- Password reset is HR-driven (HR issues a new activation link); invitations are not emailed automatically.
- For multiple workers or replicas, use the shared cache and rate-limit configuration described in [capacity planning](docs/CAPACITY.md).
- Community chat refreshes by polling (every 4 s in an open channel, unread badges every 20 s). Measure polling traffic at the expected peak before increasing the number of active users. Announcements are not emailed or pushed yet.
