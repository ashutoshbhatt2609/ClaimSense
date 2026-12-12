# Capacity and scaling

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

The real ceiling with Gemini is your API quota (requests per minute), not this server. Check your quota in Google AI Studio. When the quota is hit, the app does not fail: the circuit breaker opens and answers are quoted directly from the policy clause.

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

- **More than one process or replica:** use Postgres and Redis (`CACHE_BACKEND=redis`). Conversation memory, the cache and rate limits then live in Redis.
- **Database connections:** keep processes × (pool + overflow) under Postgres `max_connections`, or put PgBouncer in front.
