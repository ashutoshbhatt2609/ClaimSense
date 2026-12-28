"""Load test (standard library only). Replays the golden-set conversations as many simultaneous employees.

    LOADTEST_PASSWORD=... python scripts/loadtest.py --url http://localhost:8100 --email asha.rao@example.com \
        --steps 10,25,50,100,200 --seconds 30

Each step runs N simulated employees at once and reports answers per second, p50/p95/p99 latency and errors.
Users send their next message as soon as the previous answer arrives (no "think time") unless --think is set, so N
is the number of chats being processed *at the same moment*. Real people pause 20-60 s between messages, so the
number of people who can be online together is roughly  throughput x average pause.

Use a test server: the simulated users share one employee session, so set CHAT_PER_MINUTE high there
(for example 100000), and MOCK_LLM_LATENCY_MS to imitate a real model's response time when running offline.
With --admin-email (password in ADMIN_LOADTEST_PASSWORD) the run can switch the semantic cache off (--no-cache)
to measure the uncached path, and prints the cost per answer from the ledger. Passwords are never taken from the
command line.
"""
from __future__ import annotations

import argparse
import getpass
import http.cookiejar
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

GOLDEN = Path(__file__).resolve().parent.parent / "eval" / "golden.jsonl"


class Client:
    def __init__(self, base: str, jar: http.cookiejar.CookieJar | None = None, csrf: str = ""):
        self.base, self.csrf = base.rstrip("/"), csrf
        self.jar = jar if jar is not None else http.cookiejar.CookieJar()
        self.http = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method: str, path: str, body: dict | None = None, timeout: float = 120) -> dict:
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "X-CSRF-Token": self.csrf})
        with self.http.open(req, timeout=timeout) as r:
            return json.loads(r.read())

    def login(self, email: str, password: str) -> None:
        self.csrf = self.call("POST", "/api/auth/login", {"email": email, "password": password})["csrf"]


def pct(sorted_vals: list[float], p: float) -> float:
    return sorted_vals[min(len(sorted_vals) - 1, int(p * (len(sorted_vals) - 1)))] if sorted_vals else 0.0


def run_step(a, convs, session: Client, users: int, *, employee_sessions=None) -> dict:
    lat, errors, outcomes, lock = [], {}, {}, threading.Lock()
    stop = time.time() + a.seconds

    def user(uid: int):
        rnd = random.Random(uid * 7919 + users)
        c = employee_sessions[uid] if employee_sessions else Client(a.url, session.jar, session.csrf)
        while time.time() < stop:
            conv, conv_id = rnd.choice(convs), None
            for t in conv["turns"]:
                if time.time() >= stop:
                    return
                t0 = time.perf_counter()
                try:
                    reply = c.call("POST", "/api/chat", {"message": t["q"], "conversation_id": conv_id})
                    conv_id = reply["conversation_id"]
                    outcome = reply["type"]
                    with lock:
                        lat.append((time.perf_counter() - t0) * 1000)
                        outcomes[outcome] = outcomes.get(outcome, 0) + 1
                except urllib.error.HTTPError as e:
                    with lock:
                        errors[f"HTTP {e.code}"] = errors.get(f"HTTP {e.code}", 0) + 1
                except Exception as e:  # noqa: BLE001
                    with lock:
                        errors[type(e).__name__] = errors.get(type(e).__name__, 0) + 1
                if a.think:
                    time.sleep(rnd.uniform(0.5, 1.5) * a.think)

    threads = [threading.Thread(target=user, args=(u,), daemon=True) for u in range(users)]
    t_start = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = max(time.time() - t_start, a.seconds)
    lat.sort()
    n, err = len(lat), sum(errors.values())
    return {"users": users, "answers": n, "errors": err, "error_kinds": errors, "rps": n / elapsed,
            "p50": pct(lat, .50), "p95": pct(lat, .95), "p99": pct(lat, .99),
            "error_rate": err / max(1, n + err), "outcomes": outcomes}


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")      # Windows consoles and files: the rupee sign
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--email", required=True, help="employee test account (password in LOADTEST_PASSWORD)")
    ap.add_argument("--admin-email", help="HR admin account (password in ADMIN_LOADTEST_PASSWORD)")
    ap.add_argument("--steps", default="10,25,50,100", help="comma-separated numbers of simultaneous users")
    ap.add_argument("--users", type=int, help="run a single step with this many users")
    ap.add_argument("--seconds", type=int, default=30, help="length of each step")
    ap.add_argument("--think", type=float, default=0.0, help="average pause between a user's messages, seconds")
    ap.add_argument("--no-cache", action="store_true", help="switch the semantic cache off during the run (needs admin)")
    ap.add_argument("--json", help="also write the results to this file")
    a = ap.parse_args()
    steps = [a.users] if a.users else [int(x) for x in a.steps.split(",") if x.strip()]
    password = os.getenv("LOADTEST_PASSWORD") or getpass.getpass(f"Password for {a.email}: ")
    convs = [json.loads(line) for line in GOLDEN.read_text(encoding="utf-8").splitlines() if line.strip()]

    admin, saved = None, None
    if a.admin_email:
        admin = Client(a.url)
        admin.login(a.admin_email, os.getenv("ADMIN_LOADTEST_PASSWORD") or getpass.getpass("Admin password: "))
        if a.no_cache:
            saved = admin.call("GET", "/api/admin/settings")["levers"]
            admin.call("PUT", "/api/admin/settings", {"levers": {**saved, "cache": False}})
    elif a.no_cache:
        ap.error("--no-cache needs --admin-email")

    session = Client(a.url)
    session.login(a.email, password)
    results = []
    print(f"{'users':>6} {'answers/s':>10} {'p50 ms':>8} {'p95 ms':>8} {'p99 ms':>8} {'errors':>8}")
    try:
        for users in steps:
            r = run_step(a, convs, session, users)
            results.append(r)
            print(f"{r['users']:>6} {r['rps']:>10.1f} {r['p50']:>8.0f} {r['p95']:>8.0f} {r['p99']:>8.0f} "
                  f"{r['errors']:>8} {r['error_kinds'] or ''}", flush=True)
    finally:
        if admin and saved is not None:
            admin.call("PUT", "/api/admin/settings", {"levers": saved})
    if admin:
        st = admin.call("GET", "/api/admin/stats?run=live&days=1")
        print(f"ledger (last 24 h): ₹{st.get('cost_per_turn', 0):.4f} per answer, "
              f"cache hit rate {st.get('cache_hit_rate', 0):.0%}")
    if a.json:
        Path(a.json).write_text(json.dumps({"think": a.think, "no_cache": a.no_cache, "steps": results}, indent=2))


if __name__ == "__main__":
    main()
