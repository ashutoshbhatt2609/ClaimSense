# Compliance: what is built, and what is still to do

> ClaimSense is **not certified** and has **not had a penetration test**. This page shows what the product already does, so an assessor can start from it. It is not legal advice: have a lawyer check the legal points and dates.

## Digital Personal Data Protection Act (India)

The customer company decides why and how the data is used (Data Fiduciary). Whoever runs ClaimSense processes it on their behalf (Data Processor) and needs a written contract with them.

| Duty | In the product | Still to do |
|---|---|---|
| Notice | Employees can see and download what is held about them | The company's privacy notice must mention ClaimSense, the AI provider and the retention period. Draft below |
| Use only what is needed | Names, IDs, numbers and addresses are masked before storage and before the model sees them | Masking can miss unusual names; say so in the notice |
| Access and erasure | Account menu → Your data: download everything, or delete all chats | A named contact for requests about account data (name, grade, city), which HR holds |
| Retention | `CHAT_RETENTION_DAYS`, set per company | Agree the period with HR and legal |
| Security | See the table below | Penetration test |
| Breach notice | Audit log, alerts, runbook below | Names and phone numbers in the runbook; one rehearsal |
| Processors | All are listed below | Signed agreement with each |

**Draft notice for employees**

> ClaimSense answers questions about our expense and travel policies. It holds your name, work email, grade, city and department, and the questions you ask. Personal details such as names, phone numbers and IDs are removed from questions as far as possible before they are stored or sent to the AI service [provider, location]. HR can see an answer you mark as not helpful, with your grade and city but not your name. Chats are deleted after [N] days without activity. You can download or delete your chats at any time under Your data. Questions or complaints: [contact].

## Performance and promotion

| Question | Answer |
|---|---|
| What is measured | Goals agreed with HR, checked samples of finished work, and delivery dates. The rules and the arithmetic are shown on the page (`claimsense/performance.py`) |
| What else is stored | Check-ins, thanks, messages with HR about work, promotion requests, and which HR person opened the page on which day |
| What is never read | Screens, keystrokes, camera, location, hours online, private chats with the assistant. Approved leave moves due dates later and never lowers a score |
| Who sees it | The employee and HR admins, the same page. Colleagues see nothing. Everyone signed in can see the names and teams of colleagues, to send thanks |
| Who decides | A person in HR, never about themselves. No AI model is used. An employee can question a check, and it is not counted until HR answers |
| How long it is kept | **There is no automatic deletion yet.** Scores are not stored. Goals, checks, notes and promotions stay until the company removes them, also after an account is deactivated. `CHAT_RETENTION_DAYS` and "delete all chats" do not cover them |
| In the download | Everything above is in the employee's own export |

**Still to do:** agree a retention period with HR and legal, add performance data to the draft employee notice above, and have a lawyer check how scores may be used in promotion decisions. A score is a help for a person who decides, not a decision.

## Who receives data (sub-processors)

| Provider | What | Only if |
|---|---|---|
| Hosting (Google Cloud India, or Render in Singapore) | Everything, encrypted at rest | Always, except in the customer's own network |
| Claude (Anthropic) | Masked question and policy clauses; uploaded policy PDFs; receipts, with the claim's amount, date, type, vendor and city and the employee's grade; the business name and area on a bill, for a web search (`PLACE_CHECK`) | `LLM_PROVIDER` is `claude` (receipts: unless `RECEIPT_READING=0` and `BILL_CHECK=0`). Opus 5.6 keeps data for 30 days |
| Gemini (API or Vertex AI) | Masked question and policy clauses; receipts if `RECEIPT_READING` or `BILL_CHECK` is on | `LLM_PROVIDER` is `gemini` or `vertex`, or it is `claude` and Gemini is set up as the second choice |
| Backup model provider | The same | `LLM_FALLBACK_URL` is set |
| Google, Microsoft or Okta | Sign-in | Single sign-on is set up |
| Sentry, OpenTelemetry service | Errors and timings; no request bodies | Configured |

With `SOVEREIGN=1` the app refuses to start if any of these outside services is set.

## Security controls (a starting point for ISO 27001 or SOC 2)

| Area | Control | Evidence |
|---|---|---|
| Access | Invite-only accounts, single sign-on, automatic removal of leavers (SCIM), HR role checked on every admin route | `tests/test_sso_scim.py`, `tests/test_api.py` |
| Company separation | A Postgres schema per company; sessions valid only at that company's address | `tests/test_tenants.py`, `tests/test_postgres.py` |
| Encryption | HTTPS; database and disks by the host; policy files also with a key per company | `tests/test_storage.py` |
| Audit | Every admin action, sealed hourly so later changes show | `python -m claimsense verify`, `tests/test_operations.py` |
| Change control | Tests, accuracy gate and dependency scan in CI | `.github/workflows/` |
| Availability | Health checks, backups, restore drill | `docs/DISASTER_RECOVERY.md` |
| AI safety | Every number in an answer must appear in a cited clause; otherwise the answer is withheld and HR is told | `claimsense/assistant/grounding.py` |

**Not covered today**
- Clause text, chats and accounts are not encrypted with the per-company key, only with the database's own disk encryption. Deleting a company's key makes copies of its files unreadable, but its rows stay in backups until those expire (30 days).
- All companies on a shared deployment use one database login. Separation is by schema, enforced by the app. A company that needs a hard boundary gets its own database (`TENANT_<NAME>_DATABASE_URL`) or its own deployment.
- The audit seal cannot show that the newest entries *and* their seals were both removed. Export the log regularly.

## Breach runbook

1. **Contain.** Suspend the affected company (`python -m claimsense tenant suspend <name>`) or the account, and change any exposed secret. Do not delete anything.
2. **Preserve.** Export the audit log, run `python -m claimsense verify` and keep its output, and clone the database.
3. **Find out** what data, whose, how many people, and since when.
4. **Tell people.** Two clocks start when you become aware. Confirm both with a lawyer now, not during an incident:
   - CERT-In: reportable cyber incidents within **6 hours**.
   - Data Protection Board and affected people under the DPDP Rules: **without delay**, with details to the Board within **72 hours**. Check whether this rule is already in force.
   - The customer company: immediately. As the Data Fiduciary, it makes the Board and employee notices.
5. **Fix, then review** within two weeks: cause, timeline, and what changes.

| Role | Name | Phone |
|---|---|---|
| Incident lead | | |
| Customer contact | | |
| Lawyer | | |

## What needs money or an outside firm

| Item | Why it cannot be done in code |
|---|---|
| Penetration test | Must be independent. In India, use a CERT-In empanelled auditor. Give them a test deployment with two companies |
| ISO 27001 certificate | An accredited body audits how your company works, not only the software |
| SOC 2 Type II report | Needs an auditor, and months of evidence that the controls ran |
| Contracts | Processor agreements with customers and with each provider above |
