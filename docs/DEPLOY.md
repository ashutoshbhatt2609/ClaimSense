# Deploying ClaimSense

**Already deployed? See [SETUP.md](SETUP.md) for what is on and what you still have to set.**

There are two routes:

- **[Free deployment](#free-deployment-demo-and-pitch)**: ₹0 a month, for demos, judging and the pitch. Free Render web service, free Render Postgres, free Gemini API key.
- **[Paid deployment](#1-put-the-code-on-github)** (the rest of this guide): one Render Blueprint with a paid web service, Postgres with backups and a Redis cache. Use this before real employees and real data.

## Free deployment (demo and pitch)

Everything below runs on free plans. It takes about 20 minutes, plus 10 for the optional SIE search. The free setup runs the app **with the add-ons** (HR pilot page, SIE search) from `addons/deploy/Dockerfile`; the core `Dockerfile` is unchanged and is used by the paid route.

### What runs where

| Part | Free service | Free-plan limits |
|---|---|---|
| App | Render free web service (Docker) | Sleeps after 15 minutes with no visitors; the next visit takes about a minute to wake it. 750 free hours a month (enough for one service running all month). 512 MB memory |
| Database | Render free PostgreSQL | **Deleted 30 days after it is created** (14 days' grace to upgrade, then the data is gone). 1 GB, no backups |
| Cache | Built-in in-memory cache | No Redis needed with one process |
| Answers | Gemini API free plan (Flash-Lite and Flash) | Requests per minute and per day are capped. When the cap is reached, ClaimSense quotes the matching clause instead of failing |
| Search | Built in (hashing embedder and word-match reranker), or **SIE** on a free Hugging Face Space (optional, step 4b) | The built-in search fits in 512 MB. SIE runs neural search models on Hugging Face's free CPU instead of on Render. The Space sleeps after about 48 idle hours; ClaimSense falls back to built-in search while it wakes |
| Pitch deck | GitHub Pages or a Render static site | Free, never sleeps |

> **Use sample data only on the free plan.** Google's terms say free Gemini API prompts and responses may be used to improve its products and may be read by human reviewers; paid use is excluded. ClaimSense masks phone, PAN, Aadhaar and bank numbers before anything reaches the model, but real employee questions belong on a paid key.

### What you need

- A GitHub account
- A Render account (no card needed for free services)
- A Gemini API key from https://aistudio.google.com/apikey (free)
- The first HR admin's email, name and password
- Optional, for SIE: a Hugging Face account and a **read** access token

### Step 1. Push the code to GitHub

Create an empty **private** repository on GitHub, then run this in the project folder:

```bash
git init
git add .
git commit -m "ClaimSense"
git branch -M main
git remote add origin https://github.com/<you>/claimsense.git
git push -u origin main
```

`.env`, `data/` and `backups/` are git-ignored, so passwords and local data stay on your computer.

### Step 2. Create the free database

1. Render dashboard → **New → Postgres**.
2. Name `claimsense-db`, region **Singapore**, plan **Free**. Click **Create Database**.
3. When it is ready, copy the **Internal Database URL**.
4. Put a reminder in your calendar for **day 25**. On day 30 the database stops working, and 14 days later it is deleted (see [Renewing the free database](#renewing-the-free-database)).

### Step 3. Create the free web service

1. **New → Web Service** → connect your GitHub repository.
2. Language **Docker**, region **Singapore** (same as the database), instance type **Free**.
3. Under **Advanced**: **Dockerfile Path** `./addons/deploy/Dockerfile`, **Docker Build Context Directory** `.`, **Health Check Path** `/ready`.
4. Under **Environment Variables**, add:

| Key | Value |
|---|---|
| `APP_ENV` | `production` |
| `COOKIE_SECURE` | `1` |
| `WEB_CONCURRENCY` | `1` (one process fits the 512 MB free plan) |
| `CACHE_BACKEND` | `memory` |
| `FORWARDED_ALLOW_IPS` | `*` |
| `DATABASE_URL` | the Internal Database URL from step 2 |
| `ADMIN_EMAIL` | the first HR admin's email |
| `ADMIN_NAME` | their name |
| `ADMIN_PASSWORD` | 10+ characters with letters and numbers (must be changed at first sign-in) |
| `LLM_PROVIDER` | `gemini` |
| `GEMINI_API_KEY` | your key from AI Studio |
| `SEED_SAMPLE_POLICIES` | `1` (loads the sample policies) |
| `AUDIT_SIGNING_KEY`, `DATA_ENCRYPTION_KEY`, `METRICS_TOKEN` | recommended: a different random value for each (the command is in [SETUP.md](SETUP.md)). The Blueprint generates them |
| `LLM_REQUESTS_PER_MINUTE` | recommended: your Gemini requests-per-minute limit |
| `SIE_URL`, `SIE_API_KEY` | optional, see step 4b. Leave out to use the built-in search |

5. Click **Create Web Service**. The first build takes a few minutes. The service address looks like `https://claimsense-xxxx.onrender.com`.

**Shortcut:** steps 2 and 3 in one go with the free Blueprint: **New → Blueprint** → pick the repository → set **Blueprint Path** to `addons/deploy/render-free.yaml`. It creates the free database and the web service with the settings above and asks for the secrets.

### Step 4. Check it

1. Open `https://<your-service>.onrender.com/ready`. It should show `"ok": true` and about 27 clauses.
2. In the service's **Shell** tab, run `python -m claimsense check --live`. It ends with `OK` when the database and the Gemini key both work. (The Shell tab may not be available on the free plan; if so, skip this and use step 5.)
3. Sign in as `ADMIN_EMAIL`, change the password when asked, and ask the assistant a question in **Test console**.
4. Open `/addons/pilot` for the HR pilot results page.

### Step 4b. Optional: SIE search on a free Hugging Face Space

SIE (Superlinked Inference Engine) serves the embedding and reranking models; Gemini still writes the answers.

1. Follow [addons/deploy/sie-space/README.md](../addons/deploy/sie-space/README.md): create a **private** Docker Space on free CPU, upload its `Dockerfile` and `README.md`, wait for **Running**, and create a Hugging Face **read** token.
2. On the Render web service, add `SIE_URL=https://<you>-<space>.hf.space` and `SIE_API_KEY=<HF read token>`. Render redeploys.
3. The Render log should say `SIE search on: ...` and then `embedder=sie:sentence-transformers/all-MiniLM-L6-v2`. If it says `(SIE unreachable)`, the Space was asleep while policies were indexed: wake it (open its page), then redeploy or publish policies again.
4. Before relying on it, measure it on your computer with the same two lines in `.env`: `python -m addons.sie_compare`. It runs every test set with the built-in search and with SIE and writes `addons/results/sie-compare.md`. Keep SIE only if it scores better, especially on the held-out set.

To use only one of SIE's two models, set `SIE_EMBED_MODEL=none` or `SIE_RERANK_MODEL=none`.

### Step 5. Optional: Google sign-in

Follow [Turn on Google sign-in](#3-turn-on-google-sign-in) below. It is free. Add `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` to the web service's environment.

### Step 6. Host the pitch deck (optional)

The deck is one HTML file in the `claimsense-pitch` folder next to this project.

First run `python -m addons.deploy.build_pitch_site`. It writes `claimsense-pitch/site/` with the updated deck as `index.html` and the original as `v1.html`, without changing the originals.

- **GitHub Pages:** push the `site` folder to its own public repository, then **Settings → Pages → Deploy from a branch → main / root**.
- **Render static site:** **New → Static Site**, pick that repository, leave the build command empty and set the publish directory to `.`.

### Before a demo

- Open the site a minute early so it is awake. The first page after 15 minutes of no visitors takes about a minute. If you use SIE, open the Space's page too.
- The free Gemini cap is per Google Cloud project and resets daily at midnight Pacific time (1:30 pm IST). A full eval run uses many requests, so don't run `python -m addons.eval_plus --real` with the same key on the day of the demo.
- Everything (users, chats, announcements, uploaded policies) is in the free database. It is gone 44 days after the database was created unless you renew or upgrade it.

### Renewing the free database

Render deletes a free database 14 days after it expires. To keep your data before then:

1. On your computer, with the PostgreSQL tools installed, back it up using the **External Database URL** from the database's page:
   ```bash
   pg_dump "<external database url>" -Fc -f claimsense.dump
   ```
2. Create a new free database (step 2) and restore into it:
   ```bash
   pg_restore --no-owner -d "<new external database url>" claimsense.dump
   ```
3. Change `DATABASE_URL` on the web service to the new **Internal Database URL**. Render redeploys.
4. Delete the old database.

Or upgrade the database to a paid plan from its page to keep it with no move.

If you don't need to keep the data, do nothing: create a new free database, set `DATABASE_URL`, and the app starts fresh with the admin account and the sample policies.

### What the free setup does not include

- **Backups, Redis and more than one process**: use the paid route below for those.

---

# Paid deployment

The recommended paid route is **Render** with the production Blueprint, `addons/deploy/render-production.yaml`. One Blueprint creates everything below, with HTTPS included. It takes about 20 minutes. You need a GitHub account, a Render account with a payment method, a Google Cloud project (for Google sign-in) and a Gemini API key (for real answers).

| Piece | What the Blueprint creates | Why |
|---|---|---|
| Web service | 2 always-on instances, **Standard** (2 GB each), 2 workers each, built from `addons/deploy/Dockerfile.production` | No sleeping; no downtime during deploys or if one instance fails; room for the neural search models |
| Search models | bge-small embeddings + MiniLM cross-encoder, baked into the image | Better search than the free fallbacks; no download at start-up |
| Database | Managed **Postgres 16**, `basic-1gb`, private network only | Daily backups and point-in-time recovery on paid plans |
| Cache | Render **Key Value** (Redis-compatible), `starter`, private network only | One answer cache and one set of rate limits shared by every instance; pre-warming fills it for all of them |
| Settings | `CHAT_RETENTION_DAYS=90`, a generated `METRICS_TOKEN`, `PREWARM_QUESTIONS=20`, database connections capped at 80 | Privacy, monitoring and safe connection use from day one |

Render shows the monthly total before it creates anything; check render.com/pricing. Nothing in the free Blueprint changes, so you can keep a free demo running next to production.

## 1. Put the code on GitHub

```bash
git init
git add .
git commit -m "ClaimSense"
git branch -M main
git remote add origin https://github.com/<you>/claimsense.git
git push -u origin main
```

`.env`, `data/` and `backups/` are git-ignored, so no secrets or local data are pushed.

## 2. Create the service on Render

1. In the Render dashboard choose **New → Blueprint**, pick the repository and set **Blueprint Path** to `addons/deploy/render-production.yaml`.
2. Fill in the values it asks for:
   - `ADMIN_EMAIL`: the first HR admin (for example your work Google address).
   - `ADMIN_NAME`: their display name.
   - `ADMIN_PASSWORD`: leave empty if you will use Google sign-in. Otherwise use 10+ characters with letters and numbers; it must be changed at first sign-in.
   - `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_ALLOWED_DOMAINS`: see step 3. You can add them later.
   - `GEMINI_API_KEY`: from https://aistudio.google.com/apikey.
   - Optional: `LLM_FALLBACK_URL`, `LLM_FALLBACK_KEY`, `FALLBACK_MODEL_LITE` for a backup model provider (for example Groq or OpenAI); `SENTRY_DSN` for error reports. Leave them empty to skip.
3. Click **Apply**. Render builds the Docker image, creates Postgres and the cache, and starts the app. The health check is `/ready`.
4. Open the service URL, for example `https://claimsense.onrender.com`. Render tells the app its own address (`RENDER_EXTERNAL_URL`), so you only need `PUBLIC_URL` if you add a custom domain.

## 3. Turn on Google sign-in

1. Open https://console.cloud.google.com, then create or select a project.
2. **APIs & Services → OAuth consent screen**:
   - User type **Internal** if everyone is in your Google Workspace; otherwise **External**.
   - App name "ClaimSense", plus your support email.
   - Scopes: `openid`, `email`, `profile` (nothing else is needed).
3. **APIs & Services → Credentials → Create credentials → OAuth client ID**:
   - Application type: **Web application**.
   - Authorised redirect URI: `https://<your-service-url>/api/auth/google/callback`
     (run `python -m claimsense check` to print the exact value).
4. Copy the client ID and secret into the Render environment as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`. Optionally set `GOOGLE_ALLOWED_DOMAINS=yourcompany.com`.
5. Render redeploys, and the sign-in page now shows **Continue with Google**.

Who can sign in with Google: only people HR has added, matched by email. The first Google sign-in links the account. After that, the Google account is the key, so a changed email in HR's record still works.

### Verify the deployment

In the service's **Shell** tab on Render, run `python -m claimsense check --live`. It reaches the database, the cache and the Gemini API, and confirms that both model names exist. It ends with `OK` when everything is right. Every variable is described in [ENVIRONMENT.md](ENVIRONMENT.md).

## 4. First steps in the app

1. Sign in as `ADMIN_EMAIL`.
2. **Policy documents**: the sample policies are already loaded. Upload your own and archive the samples, or deploy with `SEED_SAMPLE_POLICIES=0` to start empty.
3. Review the extracted clauses, then **Review and publish**.
4. **Employees**: add people or import a roster (CSV/XLSX with `email, name, grade, city, department, employee_code, role`). They sign in with Google, or with the activation link you send them.

## 5. Running it in production

**Monitoring.**
- Point an uptime monitor (UptimeRobot, Better Stack) at `https://<your-url>/ready` every minute. It checks the database and that a policy version is loaded. Use `/health` only for "is the process up".
- Prometheus or Grafana Cloud can scrape `/metrics` with the header `Authorization: Bearer <METRICS_TOKEN>` (the value is in Render → Environment). Useful alerts:
  - `claimsense_llm_provider_circuit_open == 1`: a model provider is paused;
  - a rising `claimsense_grounding_failures_total`;
  - p95 of `claimsense_chat_turn_seconds` above 2.5 s.
- Each instance reports its own numbers, so add them up in the dashboard.

**Scaling.**
- Instances are stateless: conversation memory and sessions are in Postgres, and the cache and rate limits are in Key Value. Add instances in Render → Settings → Scaling, or turn on autoscaling.
- Each new instance can open up to 40 database connections (2 workers × (10 + 10)). Above about 100 in total, move to a bigger database plan or put PgBouncer in front.
- A publish reaches every instance within `KB_REFRESH_SECONDS` (5 s).
- Uploaded files are read by background workers, one thread in each web process by default, sharing a queue in Postgres. If HR uploads a lot at once, set `JOB_WORKERS=0` on the web service and add a Render **Background Worker** with the same image, environment and start command `python -m claimsense worker`.

**Backups and recovery.**
- Paid Render Postgres keeps daily backups with point-in-time recovery.
- Before a big policy change, you can also keep your own copy: in Render → the database → **Connect**, copy the external URL and run `pg_dump "<url>" > claimsense-backup.sql` from your computer (needs the PostgreSQL client tools).
- Restoring a database snapshot brings back policies, users and chats together.

**Deploys.**
- With 2 instances, Render replaces them one at a time and only sends traffic to a new one once `/ready` passes, so a deploy causes no downtime.
- A bad release can be rolled back from the service's **Events** page.

**What `check` warns about.** Run `python -m claimsense check --live` in the Shell tab after every configuration change. Besides hard problems, it now prints production advice, for example:
- a memory cache with more than one worker;
- the free search fallbacks;
- no backup model provider;
- no retention period;
- no metrics token;
- a database connection total that is too high.

The same advice is logged when the app starts.

## 6. Real-model evaluation before each release

The normal CI runs every test and the evaluation on the free mock model. A second workflow, **Real-model evaluation** (`.github/workflows/real-eval.yml`), runs the evaluation on Gemini, which costs a little money. It runs when you push a release tag (`v1.2.0`), on pull requests into a `release/*` branch, or by hand.

**One-time setup:**
1. Add the secret: GitHub → the repository → **Settings → Secrets and variables → Actions → New repository secret**, name `GEMINI_API_KEY`. Use a separate key with a low budget alert in Google AI Studio. Without the secret, the job is skipped.
2. Create the first baseline: **Actions → Real-model evaluation → Run workflow**, tick **write_baseline**. When it finishes, download `real-eval-report`, read `report.md`, and if the numbers look right, commit its `eval/baseline-gemini.json`.

**What each run does:**
- Answers the core set twice (the second pass tests the cache), plus the hard, held-out and public-policy sets, on the tuned setup.
- Stops with exit code 3 once model spend passes the cap (`max_spend_inr`, default ₹25). A normal run is expected to cost a few rupees.
- Fails if any set drops more than 2 points below the baseline, or if the cache ever serves an answer across grades, cities or policy versions.
- Uploads the full report as an artifact.

The same check runs locally:
```bash
python -m addons.eval_plus --real --final-only --passes 2 --max-spend-inr 25 --gate eval/baseline-gemini.json
```

## 7. Several companies on one deployment

1. Set `TENANCY=multi` and redeploy. Nothing changes for the company already using it.
2. Point the new company's address (for example `acme.claims.example.com`) at the same service, with a certificate for it.
3. In the service's shell:
   ```
   python -m claimsense tenant add acme --name "Acme Ltd" --host acme.claims.example.com --admin-email hr@acme.com
   ```
   It prints an activation link for their first HR admin.
4. Optional settings: `python -m claimsense tenant set acme monthly_ai_budget_inr=5000 chat_retention_days=90`.

`tenant suspend acme` closes their address at once. `tenant delete acme --yes` permanently deletes their data.

## 8. In India on Google Cloud

Files and steps: [infra/gcp](../infra/gcp/README.md). Recovery: [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md).

## 9. In the customer's own network

For customers who allow no outside AI service. Needs a Linux server with an NVIDIA GPU (about 24 GB of memory for a 7-8B model). Not yet run on real hardware.

1. On a machine with internet, build `addons/deploy/Dockerfile.production`, pull the other images in `deploy/sovereign/docker-compose.yml`, and download an open model. Check that its licence allows commercial use.
2. Run the evaluation against that model before choosing it: smaller models follow the answer format less reliably, and every failed answer becomes a quoted clause.
3. Copy everything to the server. In `deploy/sovereign/`, put the certificate in `certs/` and create `.env` with `DOMAIN`, `POSTGRES_PASSWORD`, `VLLM_VERSION`, `MODEL_DIR`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `DATA_ENCRYPTION_KEY` and `AUDIT_SIGNING_KEY`.
4. `docker compose up -d`, then `docker compose exec app python -m claimsense check`.

## Other ways to host

| Option | How |
|---|---|
| Any VM (Docker) | `cp .env.example .env`, fill it in, `docker compose up -d --build`; add `--profile tls` with `DOMAIN=` for automatic HTTPS through Caddy |
| Google Cloud Run | Build the `Dockerfile`, deploy with `--port 8000`, use Cloud SQL Postgres for `DATABASE_URL`, and set `PUBLIC_URL`, `COOKIE_SECURE=1`, `FORWARDED_ALLOW_IPS=*` |
| Railway / Fly.io | Deploy the `Dockerfile` and attach their Postgres (`DATABASE_URL`); Railway's public domain is detected automatically |
| Neon or Supabase Postgres | Use their connection string as `DATABASE_URL` with any of the above (`postgres://` URLs are accepted as-is) |

## Checklist before real employees use it

- [ ] `APP_ENV=production`, `COOKIE_SECURE=1`, served over HTTPS (`python -m claimsense check` shows no problems)
- [ ] `LLM_PROVIDER=gemini` with a key, plus a reviewed real-model run and a committed `eval/baseline-gemini.json` (section 6)
- [ ] Google sign-in tested with an HR account and an employee account
- [ ] Prices in the environment (`PRICE_*`, `USD_INR`) match current Gemini pricing
- [ ] Database backups turned on (automatic on paid Render Postgres)
- [ ] Uptime monitor on `/ready`, and `/metrics` scraped with `METRICS_TOKEN`
- [ ] `python -m claimsense check --live` shows no problems, and the production advice is either acted on or understood
- [ ] `AUDIT_SIGNING_KEY` and `DATA_ENCRYPTION_KEY` set, and a copy of both kept outside the server
- [ ] The open items in [COMPLIANCE.md](COMPLIANCE.md) read by whoever is responsible for privacy
- [ ] `CHAT_RETENTION_DAYS` agreed with HR and legal (the Blueprint sets 90)
