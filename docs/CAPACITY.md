# Capacity and scaling

## Pitch benchmark with independent employees

One local Uvicorn worker served authenticated HTTP chat requests from distinct employee accounts. Each simulated employee had a separate session, cookie, CSRF token, and conversation history. Five grades and two cities were represented. The benchmark replayed sample conversations with no pause between replies, and kept the cache and database between 60-second steps. Sign-in sessions were provisioned before timing. The client and server shared a Windows machine. The server used SQLite, in-memory caching, hash embeddings, lexical reranking and a mock model configured for 800 ms per call. The test relaxed chat rate limits, disabled prewarming and used no external model quota.

| Active employees | Completed chat requests | Successful requests/s | p95 latency | Request errors |
|---:|---:|---:|---:|---:|
| 25 | 2,836 | 47.0 | 1.16 s | 0 |
| 100 | 2,921 | 47.8 | 2.41 s | 0 |
| 250 | 3,014 | 47.3 | 5.63 s | 41 (1.34%) |
| 500 | 3,138 | 45.3 | 9.30 s | 671 (17.62%) |

**100 active employees was the highest tested step meeting both pitch targets** of p95 below five seconds and request errors below 1%. The exact boundary between 100 and 250 was not measured. Throughput flattened near 47 successful requests/s as the queue grew. The client recorded URL/transport exceptions at the two highest steps. The run did not isolate the client, network stack or server as the cause. Latency percentiles include completed requests, and throughput includes draining in-flight requests. A completed chat can be a policy answer, clarification, or refusal.

**Repeatability.** A fresh two-minute run at 100 employees completed 4,025 requests with zero errors, 31.1 successful requests/s and a 2.76 s p95. The p99 reached **55.26 seconds**, versus 2.55 seconds in the first 100-user step. Both runs met the p95 target. The long tail limits stronger latency promises. Of the 4,025 responses, 3,797 were answers and 228 were policy refusals. Correctness was assessed separately in the labeled evaluation.

**Final build check.** After the last retrieval adjustment, a fresh one-minute run at 100 active employees completed 2,942 requests with zero errors, 48.2 requests/s, p95 of 2.81 seconds and p99 of 3.26 seconds. The run recorded 2,782 answers and 160 policy refusals.

The older shared-session figures below describe a different workload. For customer sizing, repeat the independent-account workload on staging with production data services, realistic cache diversity, an external load generator and the provider quota you intend to buy. [Reproduce the test](../addons/employee_capacity.py)

**In short:** capacity depends on processor time (about 32 ms per answer on a slowed-down laptop core) and, with a real model, on your Gemini quota, which is usually the lower limit.

| Setup | Rough capacity (estimated from processor time, not measured there) |
|---|---|
| Free Render (a tenth of a processor) | about 3 answers/s, or 50-100 people chatting at once |
| One full processor | about 30 answers/s, or about 900 people |

## Laptop measurements

Measured with `scripts/loadtest.py` on one 12-core Windows laptop. The load generator ran on the same machine, which makes these numbers conservative. Setup:

- SQLite database.
- Mock model with a simulated **800 ms** response time (`MOCK_LLM_LATENCY_MS=800`).
- Hash embedder and lexical reranker.
- No pause between a user's messages, so "users" means chats being processed at the same moment.

| Setup | Simultaneous chats | Answers/s | p50 | p95 | Errors |
|---|---|---|---|---|---|
| Before the fixes (4 workers) | 200 | 10 | 0.9 s | 85 s | 118 × HTTP 500 |
| 1 worker, cache off | 100 | 66 | 1.4 s | 1.6 s | 0 |
| 1 worker, cache off | 500 | 68 | 4.2 s | 7.4 s | 0 |
| 4 workers, cache off | 200 | 144 | 1.0 s | 2.0 s | 0 |
| 4 workers, cache off | 500 | 138 | 1.6 s | 5.5 s | 0 |
| 4 workers, cache on (43% hits) | 500 | 178 | 0.8 s | 6.9 s | 0 |

**Users online at once ≈ answers/s × average pause between messages.** With a 30 s pause, one worker serves about 2,000 employees chatting at the same time. Four workers serve about 4,000–5,000.

**Repeated on 19 December 2026** on the same laptop, on battery power (processor at 2 GHz): 33 answers/s with 1 worker and 100 chats, p95 2.9 s, no errors. The version these tables were measured on gave 32-33 answers/s under the same conditions, so later features did not slow it down. The lower figure is the slower processor.

## The Gemini quota

With a real model, the quota (requests per minute, per model) is usually what limits you, not this server. How the app stays inside it (`claimsense/assistant/quota.py`):

- `LLM_REQUESTS_PER_MINUTE` spaces calls. A question waits up to 8 s for its turn.
- When one model is over quota, the other answers. If both are, the policy clause is quoted.
- After an "over quota" reply, that model is left alone for as long as Gemini asks. Before, the app retried, which used up more quota.
- Cache warming after a publish uses at most half of each minute's quota.
- Identical questions from the same grade and city type at the same moment share one call.

Simulated with a quota of 10 requests a minute per model, cache warming running, and 12 employees asking different questions over 40 s:

| | Employees who got only a quoted clause | Slowest answer | Requests refused |
|---|---|---|---|
| Before | 5 of 12 | 2.8 s | 27 of 40 |
| After, quota not set | 0 | 0.8 s | 1 of 20 |
| After, `LLM_REQUESTS_PER_MINUTE=10` | 0 | 0.8 s | 0 of 13 |

## What was fixed

1. **Connection pool exhaustion.** Requests held a database connection while queueing for a worker thread, and while the model answered. They now release it after the sign-in check, and again before the model call. Each chat turn writes once: messages and cost row in one transaction, previously three.
2. **SQLite write contention.** Writers in a process now queue on a lock instead of spinning in SQLite's busy handler. For SQLite, the pool is sized to the thread pool.
3. **Overload is a clean 503 with `Retry-After`,** never a 500.
4. **Semantic cache.** An exact repeat is now one key lookup. A near-duplicate is checked against an in-memory copy of the cache, kept in sync incrementally through a version counter. Before, every question downloaded and parsed up to 2,000 entries.
5. **Model resilience.**
   - Pooled HTTP client with a per-process concurrency cap (`LLM_MAX_CONCURRENCY`).
   - 20 s timeout and jittered retries that honour `Retry-After`.
   - Circuit breaker, with a zero-cost extractive fallback while it is open.
6. **Rate limiter shared through Redis** when `CACHE_BACKEND=redis`, so the limits hold across processes and replicas.
7. **Hot paths.**
   - BM25 uses an inverted index.
   - Vector filter masks are cached, and top-k uses a partial sort.
   - Reranker tokens are cached.
   - Dashboard stats are aggregated per day in SQL and shared for 4 s.
   - Levers are cached for 3 s.
   - The session and its user load in one query.
   - Composite indexes on `turns(run, ts)` and `conversations(user_id, channel, updated_at)`.
   - The policy-version check never blocks requests.

8. **Conversation memory is in the database** (`conversation_state`), not in a process or the cache. Any worker or instance can continue any chat, and a Redis restart loses nothing. If Redis is unreachable, the cache is skipped and chats carry on.

## Scaling out

| Setting | Meaning |
|---|---|
| `THREADPOOL_SIZE` (64) | Concurrent requests per process |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` (10/20) | Postgres connections per process |
| `WEB_CONCURRENCY` | Processes per instance |
| `LLM_MAX_CONCURRENCY` (32) | Model calls in flight per process |

- **More than one process or replica:** use Postgres and Redis (`CACHE_BACKEND=redis`). Conversation memory is stored in the database. Redis shares cached answers and rate limits across workers.
- **Database connections:** keep processes × (pool + overflow) under Postgres `max_connections`, or put PgBouncer in front.
