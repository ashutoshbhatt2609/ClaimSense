# Environment variables

Every variable has a safe default, so you only fill in a handful. The tables are grouped by when you need them.

On Render, the Blueprint (`addons/deploy/render-free.yaml`) sets everything marked **auto**. It then asks you only for the ones marked **you**. For local development, copy `.env.example` to `.env`.

## 1. Required to go live

| Variable | Value | Who sets it on Render | Where to get it |
|---|---|---|---|
| `ADMIN_EMAIL` | The first HR admin's email | **you** | Your own work email |
| `ADMIN_PASSWORD` | 10+ characters, with letters and numbers | **you** (leave empty if you use Google sign-in) | Choose one. You must change it at first sign-in |
| `ADMIN_NAME` | e.g. `Priya Sharma` | **you** | Shown in the admin portal and audit log |
| `ANTHROPIC_API_KEY` | Your Claude key, with `LLM_PROVIDER=claude` | **you** | [Claude Console](https://platform.claude.com) → API keys. On your own computer `ant auth login` works instead of a key |
| `GEMINI_API_KEY` | Your Gemini key | **you** | [Google AI Studio](https://aistudio.google.com/apikey) → Create API key |
| `DATABASE_URL` | Postgres connection string | auto (from `claimsense-db`) | Elsewhere: any Postgres 14+. `postgres://` URLs work as-is |
| `PUBLIC_URL` | `https://<your-app>.onrender.com` | auto (falls back to Render's own address) | Set it yourself only with a custom domain |
| `APP_ENV` | `production` | auto | — |
| `COOKIE_SECURE` | `1` | auto | — |
| `LLM_PROVIDER` | `gemini`, or `claude` (`mock` = offline, free, no key; `vertex` and `selfhosted`: section 5) | auto | — |

Production refuses to start if any of these is wrong:
- `COOKIE_SECURE` is off.
- `PUBLIC_URL` is not `https://`.
- `LLM_PROVIDER=claude` but no `ANTHROPIC_API_KEY`.
- `LLM_PROVIDER=gemini` but no `GEMINI_API_KEY`.
- Only one of the two Google values is set.

## 2. Google sign-in (optional, recommended)

| Variable | Value | Where to get it |
|---|---|---|
| `GOOGLE_CLIENT_ID` | `…apps.googleusercontent.com` | Google Cloud Console → APIs & Services → Credentials → Create OAuth client ID → Web application |
| `GOOGLE_CLIENT_SECRET` | `GOCSPX-…` | Same screen as the client ID |
| `GOOGLE_ALLOWED_DOMAINS` | e.g. `yourcompany.com` (comma-separated) | Leave empty to allow any Google account that HR has added |

In the OAuth client, add this **Authorised redirect URI**: `https://<your-app>.onrender.com/api/auth/google/callback`

Set both Google values or neither. Only people HR has added (invited or imported) can sign in, Google or not.

## 3. Scaling (the Blueprint already sets these)

| Variable | Default | Meaning |
|---|---|---|
| `CACHE_BACKEND` | `memory` (Render: `redis`) | `redis` shares the answer cache and rate limits across processes and instances. `memory` keeps a week of answers in the database, so they survive a restart |
| `REDIS_URL` | — (Render: auto from `claimsense-cache`) | Any Redis or Valkey URL (`redis://` or `rediss://`) |
| `WEB_CONCURRENCY` | `2` | Worker processes per instance. Chat memory is in the database, so any number is safe |
| `THREADPOOL_SIZE` | `64` | Requests handled at once per process |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | `10` / `20` | Postgres connections per process. Keep processes × (pool + overflow) under the database's limit |
| `LLM_MAX_CONCURRENCY` | `32` | Model calls in flight per process |
| `LLM_REQUESTS_PER_MINUTE` | `0` (not paced) | Your Gemini quota per model, divided by the number of processes. Calls are then spaced to stay inside it, and cache warming uses at most half. Find your quota in Google AI Studio → Rate limits |
| `LLM_TIMEOUT_SECONDS` | `20` | After this, the answer quotes the policy clause instead |
| `FORWARDED_ALLOW_IPS` | Render: `*` | Trust the platform proxy's client IP (rate limits and audit log) |

## 4. Behaviour (optional)

| Variable | Default | Meaning |
|---|---|---|
| `SEED_SAMPLE_POLICIES` | `1` | Load the sample policies on first start. Set `0` to start empty |
| `CHAT_PER_MINUTE` | `30` | Messages per employee per minute |
| `TOKENS_PER_PERSON_PER_DAY` | `20000` | AI tokens (prompt plus reply) one employee's chats may use a day, counted from midnight in India. At the limit no model is called for them: they still get saved answers, the limits table or a quoted clause. Cache warming and the HR test console do not count towards a person. `0` = no limit. Per company: `tenant set acme tokens_per_person_per_day=10000` |
| `TOKENS_PER_COMPANY_PER_DAY` | `0` (no limit) | The same for the whole company: chats, the test console, cache warming, receipts and claim checks. Reading policy documents and shadow model trials are not counted. The audit log notes once a day that it was reached. The total is re-read every 30 seconds, so several processes together can pass it slightly. Per company: `tenant set acme tokens_per_company_per_day=500000` |
| `PROMPT_MAX_TOKENS` | `1500` | Longest prompt a chat question may send, estimated at four characters a token before the provider adds its own wrapping. A longer one loses the earlier conversation first, then the lowest-ranked clauses, then sentences of the best clause. `0` = no cap; otherwise at least `700` |
| `SESSION_HOURS` | `12` | Sign-in lifetime |
| `INVITE_HOURS` | `72` | Lifetime of an activation link |
| `MAX_UPLOAD_MB` | `15` | Largest policy file HR can upload |
| `KB_REFRESH_SECONDS` | `5` | How fast every worker picks up a publish or rollback |
| `CLAUDE_MODEL_LITE` / `CLAUDE_MODEL_STRONG` | `claude-haiku-5-5` / `claude-opus-5-6` | Used with `LLM_PROVIDER=claude`. The first reads receipts and answers simple questions. The second reads policy PDFs, checks claims for HR and answers hard questions. Order: Claude, then Gemini when `GEMINI_API_KEY` (or `VERTEX_PROJECT`) is set, then `LLM_FALLBACK_URL`, then the fixed rules. Opus 5.6 needs 30-day data retention at Anthropic |
| `PRICE_CLAUDE_LITE_IN/_OUT`, `PRICE_CLAUDE_STRONG_IN/_OUT` | `0.10` / `0.50`, `4` / `20` | Claude prices in USD per 1M tokens |
| `MODEL_LITE` / `MODEL_STRONG` | `gemini-2.5-flash-lite` / `gemini-2.5-flash` | Cheap model for most questions, and the stronger model it escalates to. Check the current model names in Google AI Studio |
| `LLM_FALLBACK_URL` | empty | Backup model provider for the LLM gateway: any OpenAI-compatible API, e.g. `https://api.openai.com/v1`, `https://api.groq.com/openai/v1`, or a self-hosted vLLM/Ollama `http://host:11434/v1`. Empty = no backup (answers quote the clause if Gemini fails). The backup receives the same masked prompt, so sign a data processing agreement with it |
| `LLM_FALLBACK_KEY` | empty | The backup provider's API key (leave empty for Ollama on a private network). Secret: set it yourself, never commit it |
| `LLM_FALLBACK_NAME` | `backup` | Name shown to HR in Cost optimisation → Runtime |
| `FALLBACK_MODEL_LITE` / `FALLBACK_MODEL_STRONG` | empty | The backup's model for simple and hard questions (strong defaults to lite). Required when `LLM_FALLBACK_URL` is set |
| `PRICE_FALLBACK_LITE_IN/_OUT`, `PRICE_FALLBACK_STRONG_IN/_OUT` | `0.15` / `0.60` | Backup prices in USD per 1M tokens, so answers it writes are costed exactly |
| `CLAIM_DEADLINE_DAYS` | `30` | Claims older than this need a reason, which HR sees with the claim |
| `DECLARATION_MAX_INR` / `DECLARATIONS_PER_QUARTER` | `1000` / `2` | Lost-receipt claims: the most each may be, and how many an employee may send per calendar quarter |
| `RECEIPT_READING` | `0`, or `1` with `LLM_PROVIDER=claude` | Lets employees fill the claim form from a receipt photo or PDF. The file is sent to Claude or Gemini unmasked, so check your data agreement first. Needs `LLM_PROVIDER=claude`, `gemini` (with `GEMINI_API_KEY`) or `vertex` |
| `BILL_CHECK` | `0`, or `1` with `LLM_PROVIDER=claude` | After an employee submits a claim, the strong model compares the receipt with the form and the policy, and HR sees a suggestion (approve, look closer or reject). It also says whether the bill looks original. HR still decides every claim. The receipt is sent unmasked. The employee's name, email and team are not sent |
| `PLACE_CHECK` | `1` | Part of the bill check, with Claude only: searches the web for the business named on the bill, so HR can see whether it exists. Only the business name and its area are searched for. Each search costs $0.01 plus tokens, at most two per bill. Web search must be allowed in the Claude Console. `0` turns it off |
| `LLM_HEDGE_MS` | `0` | If set (e.g. `2500`), a request the primary hasn't answered within this many ms is also sent to the backup and the first good reply wins. Costs a little more; cuts slow answers |
| `CHAT_RETENTION_DAYS` | `0` (free Render image and production Blueprint: `90`) | Delete chats with no activity for this many days (e.g. `90`) and anonymise their cost-log rows; checked at start and every 6 hours. `0` = keep until the employee or HR deletes them. Employees can always download or delete their own data from the account menu |
| `FESTIVAL_WISHES` | `1` | Posts a short wish in Announcements on each festival and public holiday (dates in `claimsense/holidays.py`), never for an ordinary Sunday or Saturday. HR can edit or archive a wish like any announcement. `0` = off |
| `METRICS_TOKEN` | empty | Turns on `/metrics` (Prometheus format) for scrapers that send `Authorization: Bearer <token>`. At least 24 random characters; set it yourself. Empty = `/metrics` is off in production (open in development) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` / `OTEL_SERVICE_NAME` | empty / `claimsense` | Send request traces to an OpenTelemetry collector (Grafana Cloud, Honeycomb, Jaeger…). Needs `pip install opentelemetry-sdk opentelemetry-exporter-otlp opentelemetry-instrumentation-fastapi`; other `OTEL_*` variables (headers for an API key) are read by the exporter |
| `SENTRY_DSN` / `SENTRY_TRACES_SAMPLE_RATE` | empty / `0` | Report unhandled errors to Sentry (needs `pip install sentry-sdk`). Request bodies, cookies, headers, query strings and user details are never sent |
| `PII_NER` | `off` | `presidio` adds Microsoft Presidio name detection on top of the built-in masking (directory names, cue words, addresses, IDs). Needs `pip install presidio-analyzer` and `python -m spacy download en_core_web_lg` (about 600 MB, so not in the free Docker image). If missing, the app logs a warning and keeps the built-in masking |
| `PREWARM_QUESTIONS` | `20` | After each publish or rollback, answer this many top questions (most asked in the last 30 days, then the starter questions) for every grade × city tier in the background, so the first employee in each group gets a cached answer. `0` = off. Works across workers only with `CACHE_BACKEND=redis`. Also `python -m claimsense prewarm` |
| `JOB_MODE` | `background` | `background`: an upload returns at once and a worker reads the file (the HR page refreshes itself). `inline`: the file is read during the upload request |
| `JOB_WORKERS` | `1` | Worker threads per web process. `0` = none in the web; run `python -m claimsense worker` as a separate service instead (for heavy upload use) |
| `JOB_MAX_ATTEMPTS` | `3` | Tries per job before the document is marked failed with the reason |
| `JOB_TIMEOUT_SECONDS` | `600` | A job still "running" after this long (its worker crashed) is queued again |
| `PREWARM_MAX_CALLS` | `500` | Hard cap on model calls per warm-up (each is billed like an employee question; rules answers and cache hits are free) |
| `LLM_ANNOTATION` | `1` | Let the model help tag uploaded documents (counted as ingestion cost) |
| `EMBEDDER` / `RERANKER` | `auto` | `hash` / `lexical` are the free local fallbacks. `bge` / `cross` need `requirements-full.txt` |
| `VECTOR_BACKEND` / `QDRANT_URL` | `memory` | `qdrant` for very large policy libraries |
| `CACHE_THRESHOLD` | `0.86` | How similar a question must be to reuse a cached answer. Its words and numbers must also match, apart from filler such as "the" or "please" |
| `REFUSE_BELOW` | `0.34` | If less than this share of the question's words (rare words count for more) appear in the matched clauses, the assistant says it does not know |

## 5. Larger and multi-company deployments (all optional, all off by default)

**Several companies on one deployment**

| Variable | Default | Meaning |
|---|---|---|
| `TENANCY` | `single` | `multi`: each company gets its own address, database schema, settings and keys. Add one with `python -m claimsense tenant add acme --host acme.example.com --admin-email hr@acme.com`. Change one with `tenant set acme monthly_ai_budget_inr=5000` |
| `TENANT_<NAME>_OIDC_CLIENT_SECRET`, `TENANT_<NAME>_SCIM_TOKEN` | empty | That company's secrets. Sign-in settings are never inherited from the main company |
| `TENANT_<NAME>_DATABASE_URL` | empty | Give this company a database of its own |
| `DB_SCHEMA` | empty | Postgres schema for the main company (empty = `public`) |

Not settable per company: model, prices and email domain of the main company. Google sign-in works only at addresses added to the Google OAuth client.

**Spending**

| Variable | Default | Meaning |
|---|---|---|
| `MONTHLY_AI_BUDGET_INR` | `0` (no limit; free Render image: `500`) | HR is warned at 80%. At 100%, employees get cached answers, limits and quoted clauses until the next month. The total is re-read every 30 seconds, so it can overshoot slightly |
| `COMPANY_CHAT_PER_MINUTE` | `0` (no limit) | Messages per minute for the whole company |

**Where the model runs**

| Variable | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER=vertex` with `VERTEX_PROJECT`, `VERTEX_LOCATION` | — / `asia-south1` | Gemini through Google Cloud in the chosen region, using the server's own identity (no API key). Needs `requirements-cloud.txt` |
| `LLM_PROVIDER=selfhosted` with `LLM_BASE_URL`, `LLM_API_KEY` | — | Your own model server (vLLM, Ollama) |
| `SOVEREIGN` | `0` | `1`: refuse to start if any setting would send data outside the private network |
| `CANDIDATE_MODE` | `off` | Try a new model. `shadow`: it answers in the background and only statistics are kept. `canary`: it answers real employees, and every answer must still pass the grounding check. A canary stops itself if too many fail |
| `CANDIDATE_PERCENT`, `CANDIDATE_MODEL_LITE`, `CANDIDATE_MODEL_STRONG` | see `config.py` | Share of conversations, and the models to try |
| `PRICE_CANDIDATE_LITE_IN/_OUT`, `PRICE_CANDIDATE_STRONG_IN/_OUT` | see `config.py` | The candidate's prices in USD per 1M tokens |

**Files and keys**

| Variable | Default | Meaning |
|---|---|---|
| `FILE_STORAGE` | `db` | Where uploaded policy files go: `db`, `disk`, `s3` or `gcs` |
| `STORAGE_BUCKET`, `STORAGE_ENDPOINT` | empty | Bucket for `s3`/`gcs`; endpoint for S3-compatible servers such as MinIO |
| `DATA_ENCRYPTION_KEY` | empty | Encrypts stored files with a separate key per company. How to create and change it: top of `claimsense/storage.py`. **Losing it loses the files.** Secret |
| `KMS_KEY_NAME` | empty | Use a Google Cloud KMS key instead |
| `AUDIT_SIGNING_KEY` | empty | Signs the hourly audit seals, so that someone with database access cannot forge them. Secret |
| `ANALYTICS_EXPORT` | `0` | `1`: write cost and feedback statistics (no text, no names) to `FILE_STORAGE` every 6 hours, as files BigQuery or Athena can load |

After changing any of the first three, run `python -m claimsense storage-migrate`.

**Company sign-in and directory**

| Variable | Default | Meaning |
|---|---|---|
| `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_NAME` | empty | Sign-in through Microsoft Entra, Okta, Google Workspace or Keycloak. Redirect address: `<PUBLIC_URL>/api/auth/sso/callback`. The Entra issuer is `https://login.microsoftonline.com/<tenant-id>/v2.0`. SAML is not supported |
| `SCIM_TOKEN` | empty | Lets the company directory add, update and remove employees at `<PUBLIC_URL>/scim/v2`. At least 32 random characters. Secret |

**Database**

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_REPLICA_URL` | empty | HR dashboards read from this copy. If it is down they use the main database |
| `DB_PGBOUNCER` | `0` | `1` when `DATABASE_URL` points at PgBouncer in transaction mode |

## 6. Cost model (for the dashboard; update with today's prices)

`USD_INR`, `PRICE_LITE_IN`, `PRICE_LITE_OUT`, `PRICE_STRONG_IN`, `PRICE_STRONG_OUT` (USD per million tokens), `CPU_INR_PER_SEC`, `VECTOR_INR_PER_OP`, `INFRA_INR_PER_MONTH`, `QUERIES_PER_MONTH`, `QUERIES_PER_POLICY_VERSION`.

## Development only

| Variable | Meaning |
|---|---|
| `DEMO_EMPLOYEE_PASSWORD` | Seeds three demo employees with this password |
| `DATA_DIR` | Folder for the SQLite database when `DATABASE_URL` is empty |
| `MOCK_LLM_LATENCY_MS` | Makes the mock model slow, for load tests |
| `POSTGRES_PASSWORD` | Password for the Postgres bundled in `docker compose` |

## Minimum `.env` to run on Render

```
ADMIN_EMAIL=you@yourcompany.com
ADMIN_NAME=Your Name
ADMIN_PASSWORD=            # or leave empty and use Google
GEMINI_API_KEY=...
GOOGLE_CLIENT_ID=...       # optional
GOOGLE_CLIENT_SECRET=...   # optional
GOOGLE_ALLOWED_DOMAINS=yourcompany.com   # optional
```

Never commit `.env`; it is in `.gitignore`.
