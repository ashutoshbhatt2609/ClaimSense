"""Cost rows and feedback for a data warehouse, so long-range reporting never queries the live database.

With ANALYTICS_EXPORT=1 a background job runs every 6 hours (with housekeeping) and writes gzipped JSON lines to the
file storage, which BigQuery, Redshift, Snowflake or DuckDB can load directly:

    <company>/analytics/turns/<first id>-<last id>.ndjson.gz      new cost rows since the last run (never rewritten)
    <company>/analytics/feedback.ndjson.gz                        ratings from the last 90 days (rewritten each run)

No question text, no answer text and no user ids are exported. If a run fails after writing but before it records its
position, the next run writes the same rows again under the same first id: load with `id` as the key.
"""
from __future__ import annotations

import gzip
import json
from datetime import timedelta

from sqlalchemy import func, select

from .db import utcnow
from .models import ConfigEntry, Job, Message, Turn

KIND = "export_analytics"
POSITION = "analytics_position"
BATCH = 50_000
FIELDS = ["id", "run", "kb_version", "turn", "outcome", "model", "cache_hit", "grounded", "prompt_tokens",
          "output_tokens", "llm_calls", "llm", "embedding", "vector_db", "rerank_cpu", "ingestion_amortised",
          "infra_amortised", "total", "latency_ms"]


def _pack(rows: list[dict]) -> bytes:
    return gzip.compress("".join(json.dumps(r) + "\n" for r in rows).encode())


def export(db, objects, tenant: str, read=None) -> dict:
    """Write everything new. `read` is where the rows come from (a replica); the position is kept in `db`."""
    read = read or db
    written = files = 0
    while True:
        with db.session() as s:
            entry = s.get(ConfigEntry, POSITION)
            after = int(entry.value["turn_id"]) if entry else 0
            # Rows of the last two minutes wait for the next run: ids can commit slightly out of order.
            with read.session() as r:
                rows = r.scalars(select(Turn).where(Turn.id > after, Turn.ts < utcnow() - timedelta(minutes=2))
                                 .order_by(Turn.id).limit(BATCH)).all()
            if not rows:
                break
            out = [{"company": tenant, "ts": r.ts.isoformat() + "Z", **{f: getattr(r, f) for f in FIELDS}} for r in rows]
            last = rows[-1].id
            objects.put(f"{tenant}/analytics/turns/{rows[0].id:012d}-{last:012d}.ndjson.gz", _pack(out))
            if entry is None:
                s.add(ConfigEntry(key=POSITION, value={"turn_id": last}))
            else:
                entry.value = {"turn_id": last}
        written, files = written + len(out), files + 1
    with read.session() as s:
        ratings = s.execute(select(Message.id, Message.created_at, Message.feedback, Message.meta)
                            .where(Message.feedback.is_not(None), Message.created_at > utcnow() - timedelta(days=90))).all()
    objects.put(f"{tenant}/analytics/feedback.ndjson.gz", _pack([
        {"company": tenant, "id": i, "ts": ts.isoformat() + "Z", "helpful": f > 0, "model": m.get("model"),
         "kb_version": m.get("kb_version"), "clauses": [c["id"] for c in m.get("citations", [])]}
        for i, ts, f, m in ratings]))
    return {"turns": written, "files": files, "ratings": len(ratings)}


def schedule(s, jobs) -> bool:
    """Queue an export unless one is already waiting or running (several instances call this)."""
    if s.scalar(select(func.count(Job.id)).where(Job.kind == KIND, Job.status.in_(("queued", "running")))):
        return False
    jobs.enqueue(s, KIND, {})
    return True
