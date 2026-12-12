# Environment variables

Every variable has a safe default, so you only fill in a handful. The tables are grouped by when you need them.

On Render, the Blueprint (`addons/deploy/render-free.yaml`) sets everything marked **auto**. It then asks you only for the ones marked **you**. For local development, copy `.env.example` to `.env`.

## 1. Required to go live

| Variable | Value | Who sets it on Render | Where to get it |
|---|---|---|---|
| `ADMIN_EMAIL` | The first HR admin's email | **you** | Your own work email |
| `ADMIN_PASSWORD` | 10+ characters, with letters and numbers | **you** (leave empty if you use Google sign-in) | Choose one. You must change it at first sign-in |
| `ADMIN_NAME` | e.g. `Priya Sharma` | **you** | Shown in the admin portal and audit log |
| `GEMINI_API_KEY` | Your Gemini key | **you** | [Google AI Studio](https://aistudio.google.com/apikey) → Create API key |
| `DATABASE_URL` | Postgres connection string | auto (from `claimsense-db`) | Elsewhere: any Postgres 14+. `postgres://` URLs work as-is |
| `PUBLIC_URL` | `https://<your-app>.onrender.com` | auto (falls back to Render's own address) | Set it yourself only with a custom domain |
| `APP_ENV` | `production` | auto | — |
| `COOKIE_SECURE` | `1` | auto | — |
| `LLM_PROVIDER` | `gemini` (`mock` = offline, free, no key) | auto | — |

Production refuses to start if any of these is wrong:
- `COOKIE_SECURE` is off.
- `PUBLIC_URL` is not `https://`.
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
| `CACHE_BACKEND` | `memory` (Render: `redis`) | `redis` shares the answer cache and rate limits across processes and instances |
| `REDIS_URL` | — (Render: auto from `claimsense-cache`) | Any Redis or Valkey URL (`redis://` or `rediss://`) |
| `WEB_CONCURRENCY` | `2` | Worker processes per instance. Chat memory is in the database, so any number is safe |
| `THREADPOOL_SIZE` | `64` | Requests handled at once per process |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | `10` / `20` | Postgres connections per process. Keep processes × (pool + overflow) under the database's limit |
| `LLM_MAX_CONCURRENCY` | `32` | Model calls in flight per process |
| `LLM_TIMEOUT_SECONDS` | `20` | After this, the answer quotes the policy clause instead |
| `FORWARDED_ALLOW_IPS` | Render: `*` | Trust the platform proxy's client IP (rate limits and audit log) |

## 4. Behaviour (optional)

| Variable | Default | Meaning |
|---|---|---|
| `SEED_SAMPLE_POLICIES` | `1` | Load the sample policies on first start. Set `0` to start empty |
| `CHAT_PER_MINUTE` | `30` | Messages per employee per minute |
| `SESSION_HOURS` | `12` | Sign-in lifetime |
| `INVITE_HOURS` | `72` | Lifetime of an activation link |
| `MAX_UPLOAD_MB` | `15` | Largest policy file HR can upload |
| `KB_REFRESH_SECONDS` | `5` | How fast every worker picks up a publish or rollback |
| `MODEL_LITE` / `MODEL_STRONG` | `gemini-2.5-flash-lite` / `gemini-2.5-flash` | Cheap model for most questions, and the stronger model it escalates to. Check the current model names in Google AI Studio |
| `LLM_ANNOTATION` | `1` | Let the model help tag uploaded documents (counted as ingestion cost) |
| `EMBEDDER` / `RERANKER` | `auto` | `hash` / `lexical` are the free local fallbacks. `bge` / `cross` need `requirements-full.txt` |
| `VECTOR_BACKEND` / `QDRANT_URL` | `memory` | `qdrant` for very large policy libraries |
| `CACHE_THRESHOLD` | `0.86` | How similar a question must be to reuse a cached answer |
| `REFUSE_BELOW` | `0.34` | If less than this share of the question's words (rare words count for more) appear in the matched clauses, the assistant says it does not know |

## 5. Cost model (for the dashboard; update with today's prices)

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
