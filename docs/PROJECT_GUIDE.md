# ClaimSense: what it is and how it works

## 1. The problem

Employees ask HR the same reimbursement questions all day. "What is my hotel limit in Pune?" "Can I claim a cab to a client site?" "What if I lose the receipt?" The answers sit in long policy PDFs, and they depend on the employee's grade and city. Generic chatbots give wrong numbers, cannot show where an answer came from, and cost more than they should because every question goes to a large model.

ClaimSense is an HR policy assistant that:

- learns only from the company's own policy files, uploaded by HR;
- answers each employee for their own grade and city, and cites the clause it used;
- prices every answer in full and uses four cost levers to keep that price low without losing accuracy.

## 2. Who uses it

| Person | Where | What they do |
|---|---|---|
| HR admin | `/admin` | Upload policies, check and correct what was extracted, publish versions, roll back, manage employees, see live cost and quality, test any grade and city, read the audit log |
| Employee | `/app` | Ask questions in a chat, open the cited clause, rate answers, see their own entitlements |

Both portals use one sign-in page (`/login`). Accounts sign in with a password or with Google. Only people HR has added can sign in. Google proves who someone is; HR's record decides their role, grade and city.

## 3. End-to-end flow

### 3.1 HR sets it up

```
HR signs in (password or Google)
  -> uploads policy files (PDF, Word, Excel, CSV, Markdown, text)
  -> ClaimSense extracts the text and splits it into clauses
  -> each clause is tagged: category, grades, city tiers, effective date, which older clause it replaces
  -> every money limit is read: amount, unit (per night, per month...), grade range, tier
  -> policy parameters are derived from the documents: grade scheme, city tiers, city list, default tier
  -> HR reviews: fixes tags, links amendments, holds clauses back; conflicting limits are flagged
  -> HR publishes -> an immutable knowledge-base version goes live for every employee
  -> HR adds employees (one by one or a CSV/Excel roster), each gets a one-time activation link
     (or simply signs in with Google using the same email)
```

### 3.2 An employee asks a question

```
"My phone is 98xxxxxx, what is my hotel limit in Pune?"
  1. PII masking         phone, PAN, Aadhaar, card, bank, email, employee IDs, addresses and people's names removed first
  2. Context             follow-ups rewritten into a standalone question; a rolling summary, not the whole chat
  3. Profile             grade and city come from HR's record, never from what the employee types
  4. Semantic cache      same question + same policy version + same grade and tier -> reuse the answer (cost ~0)
  5. Hybrid retrieval    dense vectors + BM25 keywords, fused (RRF), filtered by city tier
  6. Rerank, keep top 3  amendments replace the clauses they supersede
  7. Off-policy?         weak match -> polite refusal, no model call
  8. Missing details?    answer depends on an unknown grade or city -> one clarifying question, no model call
     Same clauses?       already answered from exactly these clauses -> reuse it (cost ~0)
  9. Router              cheap model by default; the stronger model only for comparisons, sums, amendments
 10. LLM answer          clauses passed as data with strict rules; must cite a clause
 11. Grounding check     cited clause must be one we retrieved, and every number must appear in it;
                         otherwise retry once on the stronger model, otherwise a safe fallback
 12. Cost ledger         LLM tokens, embeddings, vector search, rerank CPU, plus amortised ingestion and infra
```

The employee sees the answer, a citation chip that opens the exact clause, and thumbs up/down buttons. HR sees the same turn on the dashboard with its route, model, latency and cost.

### 3.3 Keeping it correct over time

- **Versions.** Every publish is a frozen snapshot of clauses and parameters. Employees never see a half-edited draft. HR can make any earlier version live again.
- **Amendments.** A newer clause can replace an older one. Retrieval then serves the newer clause only.
- **Conflict detection.** Two documents that give different caps for the same thing are flagged until HR links them.
- **Audit log.** Sign-ins, uploads, edits, publishes, rollbacks and account changes are recorded and can be exported.

## 4. Architecture

```
Browser (plain JS modules, no build step)
   │  HTTPS, session cookie + CSRF token
   ▼
FastAPI app (stateless; any number of copies)
   ├── auth         passwords (Argon2), sessions, invitations, Google OpenID Connect
   ├── admin API    documents, clauses, parameters, publish/rollback, employees, stats, audit
   ├── employee API chat, conversations, feedback, entitlements
   ├── kb/          extract -> segment -> annotate -> derive parameters -> publish
   ├── rag/         embeddings, BM25, vector store, hybrid retrieval, reranker
   └── assistant/   PII masking, dialogue state, cache, router, LLM client, grounding, costs
   │
   ├── PostgreSQL   users, sessions, documents and their original files, clauses, versions, chats, ledger, audit
   ├── Redis        (optional) shared semantic cache and chat state when running several copies
   ├── Qdrant       (optional) external vector store for very large policy sets
   └── Gemini API   (optional) the language model; an offline mock is used when no key is set
```

The app server keeps nothing on its own disk. Uploaded files live in Postgres, so the service can be restarted, redeployed or scaled without losing data.

## 5. What uses an outside API, and what is built in

The design rule: **call a paid API only where it clearly beats local code, and make every external piece optional.**

| Capability | Built in (free, runs in the app) | External API (optional) | When the API is worth it |
|---|---|---|---|
| Answer generation | Offline mock that quotes the best clause (good enough for demos and tests) | **Gemini 2.5 Flash-Lite / Flash** | Always for real users: natural answers, follow-ups, comparisons |
| Embeddings | Hashing n-gram embedder (no download); **bge-small** run locally with `FULL=1` | Gemini / OpenAI embeddings | Rarely. Local bge-small is free and good for policy text |
| Reranking | Lexical reranker; local cross-encoder with `FULL=1` | Cohere / Voyage rerank | Only for very large, messy document sets |
| Vector search | In-memory index (rebuilt from Postgres at start) | Qdrant (self-hosted or cloud) | Beyond ~100k clauses |
| Keyword search | BM25, built in | none | |
| Document parsing | pypdf, python-docx, openpyxl, CSV, Markdown | Google Document AI, AWS Textract | Only for scanned (image) PDFs that need OCR |
| Clause tagging | Rules (headings, grades, tiers, amounts, dates) | One Gemini call per document (`LLM_ANNOTATION=1`) | Free-form policies with unusual wording |
| PII masking | Pattern detectors (phone, PAN, Aadhaar, card, IFSC/bank, email, employee ID, addresses, PIN codes) plus names from the user directory and cue words; optional Presidio (`PII_NER=presidio`) | Google DLP, AWS Comprehend | Names the directory and cue words miss, in many languages |
| Semantic cache | In-process cache | Redis | Several app copies |
| Sign-in | Passwords (Argon2), invitations, sessions | **Google OpenID Connect** | When the company uses Google Workspace |
| Email (invites) | Copyable activation links | SendGrid, SES, Gmail API | To send invites automatically |
| Database | SQLite for one machine | **PostgreSQL** (Render, Neon, Supabase, Cloud SQL) | Any hosted deployment |
| Hosting/TLS | Docker image, Caddy for automatic HTTPS | Render, Railway, Fly.io, Cloud Run | Managed deploys |

### How API spend is kept low

1. **Semantic cache.** Repeated questions, which are most HR questions, never reach the model.
   An answer written from clauses that say the same to everybody is shared by all grades and cities, and every answer is kept when HR publishes a change to other clauses (`clause_scope` in `assistant/state.py`).
2. **No-model paths.** Refusals, clarifying questions and the entitlements panel are answered without an LLM call. So are plain limit lookups ("what is my hotel limit?"): when the best clause holds exactly one limit for the employee's grade and tier, the answer is read from the limits table and quotes the policy sentence (`assistant/rules.py`, lever `rules`).
3. **Routing.** The cheap model handles simple lookups; the stronger model is used only when needed.
4. **Tight retrieval.** Only the top three clauses, and only their relevant sentences, go into the prompt.
5. **Token trimming.** A compact prompt and a rolling summary instead of the full chat history.
6. **Ingestion once.** Tagging a document costs one call at upload time; that cost is shared across every answer it serves.
7. **Cheaper bill checks.** When bills come within five minutes of each other, Claude keeps the policy text between them and charges 5% of the normal price for it. A business that was looked up on the web is remembered for seven days.

In the evaluation (`python -m eval.run_eval`), these levers cut the variable cost per conversation by about 93% while accuracy went from 90.6% to 100% on the 53-turn golden set. Those numbers come from the offline mock model; rerun with `LLM_PROVIDER=gemini` for real figures.

### What could be built next to need even fewer APIs

- **A small local model** (for example Llama 3.2 3B or Qwen 2.5 3B through llama.cpp or Ollama) for simple lookups, keeping Gemini only for hard questions. Trade-off: needs a server with more memory.
- **Local OCR** with Tesseract for scanned PDFs instead of a cloud OCR API.
- **Email through the company's own SMTP server** instead of a mail API.

## 6. Security in brief

- Roles enforced on the server; employees cannot reach any admin endpoint.
- Passwords hashed with Argon2. Accounts lock after repeated failures, and sign-in is rate limited.
- Server-side sessions in HttpOnly, SameSite cookies (Secure in production), with a CSRF token on every change.
- Google sign-in uses state, nonce and PKCE; tokens are checked for issuer, audience, expiry and a verified email. An optional domain allow-list restricts it further.
- Strict Content-Security-Policy with no inline scripts, plus HSTS, `nosniff` and no framing.
- PII is masked before the LLM, cache, logs or database see a message.
- Uploaded documents are screened for prompt injection and treated as data in prompts.
- Hostile files are refused: zip bombs, oversized PDFs, unsupported types and duplicates.
- Original files are only ever served as downloads, never rendered in the app.
- CSV exports are protected against spreadsheet formula injection.
- Everything sensitive is recorded in the audit log.

## 7. Where things are

| Path | What |
|---|---|
| `claimsense/api/` | HTTP endpoints: `auth.py`, `google.py`, `admin.py`, `employee.py` |
| `claimsense/kb/` | Document pipeline and knowledge-base versions |
| `claimsense/rag/` | Embeddings, BM25, vector store, retrieval, reranking |
| `claimsense/assistant/` | The question-answering pipeline |
| `web/` | Sign-in, activation, employee and admin pages |
| `eval/` | Golden conversations and the cost-ladder evaluation |
| `tests/` | Automated tests |
| `Dockerfile`, `docker-compose.yml`, `deploy/`, `addons/deploy/` (free Render Blueprint) | Deployment |
| `docs/DEPLOY.md` | Step-by-step hosting and Google sign-in setup |
