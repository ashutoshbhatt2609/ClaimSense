"""Background job queue, stored in the database (no extra service to run).

Uploads are slow work: text extraction, splitting into clauses, AI tagging and limit extraction can take many
seconds for a long PDF. The upload request now only stores the file and queues a job; a worker does the rest, so
chat and the HR portal stay fast however big the upload.

* Any instance can run any job. On Postgres a worker claims a job with `SELECT … FOR UPDATE SKIP LOCKED`, so
  several instances never take the same one; on SQLite a guarded UPDATE does the same for one machine.
* Workers run inside each web process by default (JOB_WORKERS=1). For heavy use, set JOB_WORKERS=0 on the web
  service and run `python -m claimsense worker` as a separate Render background worker.
* A failed job is retried (JOB_MAX_ATTEMPTS, with a growing delay). A job left "running" by a crashed process is
  picked up again after JOB_TIMEOUT_SECONDS.
* JOB_MODE=inline processes uploads during the request instead (the old behaviour; used by tests and the CLI).
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from datetime import timedelta

from sqlalchemy import func, select, update

from .db import utcnow
from .models import Job

log = logging.getLogger("claimsense.jobs")


class JobQueue:
    POLL_SECONDS = 2.0

    def __init__(self, settings, db):
        self.s, self.db = settings, db
        self.handlers: dict = {}
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    @property
    def background(self) -> bool:
        return self.s.job_mode == "background"

    def register(self, kind: str, fn) -> None:
        """fn(payload: dict) does the work; raising an exception means "retry later"."""
        self.handlers[kind] = fn

    # ---------------------------------------------------------------- producing
    def enqueue(self, s, kind: str, payload: dict) -> Job:
        """Add a job inside the caller's transaction: it only becomes visible if the caller commits."""
        if kind not in self.handlers:
            raise ValueError(f"unknown job kind {kind}")
        job = Job(kind=kind, payload=payload)
        s.add(job)
        s.flush()
        return job

    def wake(self) -> None:
        self._wake.set()

    # ---------------------------------------------------------------- consuming
    def _claim(self) -> Job | None:
        now = utcnow()
        with self.db.session() as s:
            jid = s.scalar(select(Job.id).where(Job.status == "queued", Job.run_after <= now)
                           .order_by(Job.id).limit(1).with_for_update(skip_locked=True))
            if jid is None:
                return None
            got = s.execute(update(Job).where(Job.id == jid, Job.status == "queued")
                            .values(status="running", locked_by=self.worker_id, locked_at=now,
                                    attempts=Job.attempts + 1)).rowcount
            if not got:
                return None                     # another worker took it first (SQLite)
            job = s.get(Job, jid)
            s.expunge(job)
            return job

    def _recover_stale(self) -> int:
        """Re-queue jobs whose worker died mid-run."""
        cutoff = utcnow() - timedelta(seconds=self.s.job_timeout_seconds)
        with self.db.session() as s:
            return s.execute(update(Job).where(Job.status == "running", Job.locked_at < cutoff)
                             .values(status="queued", locked_by=None, error="worker stopped; retrying")).rowcount or 0

    def run_one(self) -> bool:
        """Claim and run one job. Returns False when there was nothing to do."""
        job = self._claim()
        if job is None:
            return False
        fn = self.handlers.get(job.kind)
        try:
            if fn is None:
                raise RuntimeError(f"no handler for job kind {job.kind}")
            fn(job.payload)
        except Exception as e:  # noqa: BLE001  (any failure: retry or give up, never crash the worker)
            final = job.attempts >= self.s.job_max_attempts
            log.warning("Job %s (%s) failed on attempt %d: %s", job.id, job.kind, job.attempts, e)
            with self.db.session() as s:
                s.execute(update(Job).where(Job.id == job.id).values(
                    status="failed" if final else "queued", error=f"{type(e).__name__}: {e}"[:2000], locked_by=None,
                    run_after=utcnow() + timedelta(seconds=5 * 2 ** job.attempts),
                    finished_at=utcnow() if final else None))
            if final:
                on_fail = getattr(fn, "on_final_failure", None)
                if on_fail:
                    try:
                        on_fail(job.payload, str(e))
                    except Exception:  # noqa: BLE001
                        log.exception("Job %s failure handler failed", job.id)
            return True
        with self.db.session() as s:
            s.execute(update(Job).where(Job.id == job.id).values(status="done", error=None, locked_by=None,
                                                                 finished_at=utcnow()))
        return True

    def drain(self, limit: int = 1000) -> int:
        """Run jobs until none is ready (tests and the CLI)."""
        n = 0
        while n < limit and self.run_one():
            n += 1
        return n

    def _loop(self) -> None:
        last_recover = 0.0
        while not self._stop.is_set():
            try:
                now = utcnow().timestamp()
                if now - last_recover > 60:
                    self._recover_stale()
                    last_recover = now
                if self.run_one():
                    continue
            except Exception:  # noqa: BLE001
                log.exception("Job worker error")
            self._wake.wait(self.POLL_SECONDS)
            self._wake.clear()

    def start(self, workers: int | None = None) -> int:
        n = self.s.job_workers if workers is None else workers
        if not self.background or n <= 0:
            return 0
        for i in range(n):
            t = threading.Thread(target=self._loop, name=f"job-worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        log.info("Started %d job worker(s) (%s)", n, self.worker_id)
        return n

    def stop(self, wait_seconds: float = 5.0) -> None:
        """Ask the workers to finish, and give them a moment: closing the database under a running query leaves its
        connection open. A job still going after that is picked up again by _recover_stale."""
        self._stop.set()
        self._wake.set()
        deadline = time.monotonic() + wait_seconds
        for t in self._threads:
            t.join(max(0.0, deadline - time.monotonic()))

    # ---------------------------------------------------------------- status
    def counts(self) -> dict:
        with self.db.session() as s:
            rows = s.execute(select(Job.status, func.count(Job.id)).group_by(Job.status)).all()
        return {k: 0 for k in ("queued", "running", "done", "failed")} | dict(rows)
