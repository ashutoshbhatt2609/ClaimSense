# Deploying ClaimSense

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

The recommended paid route is **Render**: one Blueprint creates the web service, a managed PostgreSQL database and a Redis-compatible cache, with HTTPS included. It takes about 15 minutes. You need a GitHub account, a Render account, a Google Cloud project (for Google sign-in) and a Gemini API key (for real answers).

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

1. In the Render dashboard choose **New → Blueprint**, pick the repository and set **Blueprint Path** to `addons/deploy/render-free.yaml`. After it is created, upgrade the web service (for example to **Starter**) and the database to paid plans from their **Settings** pages, and add a Render **Key Value** (Redis) instance with `CACHE_BACKEND=redis` and `REDIS_URL` set to its internal URL. (The separate paid Blueprint was removed.)
2. Fill in the values it asks for:
   - `ADMIN_EMAIL`: the first HR admin (for example your work Google address).
   - `ADMIN_NAME`: their display name.
   - `ADMIN_PASSWORD`: leave empty if you will use Google sign-in. Otherwise use 10+ characters with letters and numbers; it must be changed at first sign-in.
   - `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_ALLOWED_DOMAINS`: see step 3. You can add them later.
   - `GEMINI_API_KEY`: from https://aistudio.google.com/apikey.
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

## 5. Costs and limits on Render

- The `starter` web service and `basic-256mb` Postgres are small paid plans. The `free` web plan works for a demo but sleeps when idle.
- Conversation memory is stored in the database, so any number of processes or instances is safe. Add Redis (`CACHE_BACKEND=redis`, `REDIS_URL`; the Blueprint does) so the answer cache and rate limits are shared too; without it each process keeps its own.
- Back up the database: Render Postgres has point-in-time recovery on paid plans.

## Other ways to host

| Option | How |
|---|---|
| Any VM (Docker) | `cp .env.example .env`, fill it in, `docker compose up -d --build`; add `--profile tls` with `DOMAIN=` for automatic HTTPS through Caddy |
| Google Cloud Run | Build the `Dockerfile`, deploy with `--port 8000`, use Cloud SQL Postgres for `DATABASE_URL`, and set `PUBLIC_URL`, `COOKIE_SECURE=1`, `FORWARDED_ALLOW_IPS=*` |
| Railway / Fly.io | Deploy the `Dockerfile` and attach their Postgres (`DATABASE_URL`); Railway's public domain is detected automatically |
| Neon or Supabase Postgres | Use their connection string as `DATABASE_URL` with any of the above (`postgres://` URLs are accepted as-is) |

## Checklist before real employees use it

- [ ] `APP_ENV=production`, `COOKIE_SECURE=1`, served over HTTPS (`python -m claimsense check` shows no problems)
- [ ] `LLM_PROVIDER=gemini` with a key, plus an eval run with it: `python -m eval.run_eval`
- [ ] Google sign-in tested with an HR account and an employee account
- [ ] Prices in the environment (`PRICE_*`, `USD_INR`) match current Gemini pricing
- [ ] Database backups turned on
