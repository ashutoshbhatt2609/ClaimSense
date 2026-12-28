"""Benchmark already-signed-in employees against a disposable local SQLite deployment.

Run with python -m addons.employee_capacity. Session setup is outside the timed
workload. Requests still traverse the real HTTP, session, CSRF and database paths.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from addons.loadtest_plus import ROOT, free_port, wait_ready
from claimsense.db import utcnow
from claimsense.models import AuthSession, User
from claimsense.security import SESSION_COOKIE, new_token, token_hash
from scripts.loadtest import Client, GOLDEN, run_step


def make_sessions(db_url, url, count):
    engine = create_engine(db_url)
    clients = []
    try:
        with Session(engine) as db:
            for i in range(count):
                user = User(name=f"Employee {i}", email=f"user{i}@example.test",
                            grade=f"L{1 + i % 5}", city=("Pune", "Mysuru")[i % 2])
                db.add(user)
                db.flush()
                token, csrf = new_token(), new_token(24)
                db.add(AuthSession(user_id=user.id, token_hash=token_hash(token), csrf_token=csrf,
                                   expires_at=utcnow() + timedelta(hours=2)))
                client = Client(url, csrf=csrf)
                client.http.addheaders = [("Cookie", f"{SESSION_COOKIE}={token}")]
                clients.append(client)
            db.commit()
    finally:
        engine.dispose()
    return clients


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--steps", type=int, nargs="+", default=[25, 100, 250, 500])
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--out", type=Path, default=ROOT / "addons/results/employee-capacity.json")
    args = parser.parse_args()
    if min(args.steps) < 1 or args.seconds < 1:
        parser.error("users and duration must be positive")
    args.think = 0
    port = free_port()
    args.url = f"http://127.0.0.1:{port}"
    conversations = [json.loads(line) for line in GOLDEN.read_text(encoding="utf-8").splitlines() if line.strip()]
    with tempfile.TemporaryDirectory() as tmp:
        db_url = f"sqlite:///{Path(tmp).as_posix()}/bench.db"
        env = dict(os.environ, APP_ENV="development", TENANCY="single", DATABASE_URL=db_url,
                   DATA_DIR=tmp, LLM_PROVIDER="mock", MOCK_LLM_LATENCY_MS="800", EMBEDDER="hash",
                   RERANKER="lexical", VECTOR_BACKEND="memory", CACHE_BACKEND="memory",
                   CHAT_PER_MINUTE="100000", COMPANY_CHAT_PER_MINUTE="0", SEED_SAMPLE_POLICIES="1",
                   PREWARM_QUESTIONS="0", MONTHLY_AI_BUDGET_INR="0", LLM_REQUESTS_PER_MINUTE="0",
                   DATABASE_REPLICA_URL="", LLM_FALLBACK_URL="", SIE_URL="", COOKIE_SECURE="0")
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "claimsense.main:app",
                                   "--host", "127.0.0.1", "--port", str(port), "--workers", "1",
                                   "--log-level", "warning", "--no-access-log"], cwd=ROOT, env=env)
        try:
            wait_ready(args.url)
            sessions = make_sessions(db_url, args.url, max(args.steps))
            results = []
            for count in args.steps:
                row = run_step(args, conversations, sessions[0], count, employee_sessions=sessions)
                results.append(row)
                print(row, flush=True)
            args.out.write_text(json.dumps(dict(seconds_per_step=args.seconds, workers=1,
                                mock_latency_ms=800, separate_employee_sessions=True, think_seconds=0,
                                steps=results), indent=2), encoding="utf-8")
        finally:
            server.terminate()
            server.wait()


if __name__ == "__main__":
    main()
