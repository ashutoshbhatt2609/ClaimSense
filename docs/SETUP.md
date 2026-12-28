# Setup checklist

## Run the demo on a free Gemini key

### Optional fully hosted backup

Keep the app and database on hosted services. Use Gemini as primary and, for example, Groq's OpenAI-compatible API as an independent backup. Enable this only for policies you can process with both providers. In Render's environment settings use the following values and redeploy the updated build:

```dotenv
LLM_PROVIDER=gemini
GEMINI_SAVER=1
SAVER_HOSTED_BACKUP=1
LLM_FALLBACK_URL=https://api.groq.com/openai/v1
LLM_FALLBACK_NAME=groq
```

Set `LLM_FALLBACK_KEY` as a host secret and `FALLBACK_MODEL_LITE` to a chat model enabled on your free account that supports JSON object output. Set `GEMINI_API_KEY` as a separate host secret. With these settings a missing primary key starts directly on the backup. With a present key, the app attempts Gemini first and the backup only after a provider failure. Each provider gets at most one HTTP attempt per turn. Grounding failures go to the policy excerpt. With both providers unavailable, the employee can still receive cited text or escalate to HR while the app and database are healthy. [Groq connection settings](https://console.groq.com/docs/openai) · [Account quotas](https://console.groq.com/docs/rate-limits)

**Operator procedure.** For a rate limit, inspect the model quota and provider dashboard, respect the cooldown and monitor backup usage. For rejected credentials, check the provider error, replace or revoke the affected key in the provider console as appropriate, update the host secret and restart. Verify recovery with a new uncached question and inspect its route in the HR console. Monitor grounded answers, excerpts and escalations separately from HTTP successes.

### Single-provider mode

Set `LLM_PROVIDER=gemini` and `GEMINI_SAVER=1`, then restart the app. The free Render image enables saver mode by default. Use the configured `MODEL_LITE` available to your key. With a missing key, saver mode starts the local extractive demo instead. HR can see the effective provider and saver status in the Runtime panel.

Keep caching, retrieval, rules and trimming enabled in HR settings. Repeat questions can use the scoped cache, known limits can use rules, and unsupported questions can go straight to HR. When generation is needed, saver mode allows at most one outgoing Lite request per turn. A quota response, timeout, outage or unsupported generated answer sends the turn back to the retrieved policy text. Employees can open the citation or choose **Ask HR**. Upload tagging uses local rules, and publication skips model-driven cache warming. Candidate models and backup providers stay off in this mode.

Set `LLM_REQUESTS_PER_MINUTE` to a limit suitable for your key and worker count. The app tracks that limit per model client in memory. Saver mode limits attempts per turn. It does not enforce a provider billing plan or a daily project-wide quota. For a fully offline rehearsal, use `LLM_PROVIDER=mock` with no backup provider configured.

What is already on, and what only you can do. Every setting is explained in [ENVIRONMENT.md](ENVIRONMENT.md).

## Already on (nothing to do)

- Policy answers with the clause quoted, cost dashboard, approvals and review screens
- Answer cache, and warming it after each publish
- Background reading of uploaded files
- Gemini quota handling and masking of personal numbers
- On the free Render image: chats idle for 90 days are deleted, and model calls stop for the month at ₹500. Set `CHAT_RETENTION_DAYS` or `MONTHLY_AI_BUDGET_INR` on Render to change either (`0` = off)

## Do now, on Render (about 10 minutes)

Render → the `claimsense` web service → **Environment**. If a name is already listed with a value, leave it.

| Name | Value |
|---|---|
| `GEMINI_API_KEY` | A **new** key from [AI Studio](https://aistudio.google.com/apikey), if the old one was ever shared. Delete the old key there |
| `LLM_REQUESTS_PER_MINUTE` | The "requests per minute" limit shown in AI Studio → Rate limits. Use the lower number if the two models differ |
| `AUDIT_SIGNING_KEY` | Random value (below) |
| `DATA_ENCRYPTION_KEY` | Another random value |
| `METRICS_TOKEN` | Another random value |

Run this three times, once for each random value:

```powershell
python -c "import secrets,base64; print(base64.b64encode(secrets.token_bytes(32)).decode())"
```

Save `DATA_ENCRYPTION_KEY` and `AUDIT_SIGNING_KEY` in a password manager. Without the first, uploaded files cannot be opened again; without the second, old audit entries cannot be checked. Do not change them later just to tidy up.

If the service was made from the Blueprint, Render generates the three random values itself on the next sync. It does **not** add `LLM_REQUESTS_PER_MINUTE`: add that by hand.

## Check it worked

1. `https://<your-app>/ready` shows `"ok": true`.
2. Sign in as HR → **Cost optimisation** → **Runtime**. "Model quota" shows your number, and "Policy files" says encrypted.
3. Ask three different questions in the assistant. Each gives a written answer with its clause.
4. Upload a small policy. It goes from Processing to Draft without you refreshing.

## Optional

| Feature | What you need |
|---|---|
| Keep the site awake, get an alert if it is down | A free uptime monitor on `https://<your-app>/ready` every 10 minutes |
| Google sign-in | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` ([steps](DEPLOY.md#3-turn-on-google-sign-in)) |
| Backup model if Gemini is down | `LLM_FALLBACK_URL`, `LLM_FALLBACK_KEY`, `FALLBACK_MODEL_LITE` from any OpenAI-compatible provider |
| Error reports | `SENTRY_DSN` from a Sentry project |
| Real-model test on each release | GitHub secret `GEMINI_API_KEY`, then one baseline run ([steps](DEPLOY.md#6-real-model-evaluation-before-each-release)). Costs a few rupees a run |

## Off on purpose

These need something from a real customer, and turning them on without it breaks sign-in or stops the app.

| Feature | Needs |
|---|---|
| Several companies (`TENANCY=multi`) | A web address for each company |
| Company sign-in (`OIDC_*`) and staff sync (`SCIM_TOKEN`) | The customer's IT team |
| Cloud file storage and statistics export | A storage bucket |
| Trying a new model (`CANDIDATE_MODE`) | A model to compare |
| Private network mode (`SOVEREIGN`) | Your own GPU server |

## Before real employees use it

- Move to the paid Blueprint ([steps](DEPLOY.md#paid-deployment)). The free database is deleted after 30 days and has no backups.
- Turn on billing for the Gemini key. Google may use free-tier prompts to improve its products.
- Read the open items in [COMPLIANCE.md](COMPLIANCE.md).
