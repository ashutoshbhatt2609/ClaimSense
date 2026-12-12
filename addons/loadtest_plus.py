"""Load test on a throwaway server (add-on). Your dev database is never touched.

    python -m addons.loadtest_plus                       # mock model with realistic delay, 50..500 users
    python -m addons.loadtest_plus --real                # real model (GEMINI_API_KEY in .env); costs real money
    python -m addons.loadtest_plus --steps 25,50 --seconds 20

Starts ClaimSense on a free local port with its own temporary database and one-off passwords, replays the golden
conversations with scripts/loadtest.py at each step of simultaneous users, then stops the server.
Writes addons/results/<mock|gemini>/loadtest.json and loadtest.md.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_ready(url: str, timeout: float = 120) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(url + "/ready", timeout=3) as r:
                if r.status == 200:
                    return
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1)
    raise RuntimeError("test server did not become ready")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--real", action="store_true", help="use the real model (LLM_PROVIDER=gemini)")
    ap.add_argument("--steps", default="50,100,250,500")
    ap.add_argument("--seconds", type=int, default=20)
    ap.add_argument("--mock-latency-ms", type=float, default=800, help="model delay to imitate when not --real")
    ap.add_argument("--workers", type=int, default=1, help="uvicorn worker processes")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, str(ROOT))
    from claimsense.config import load_dotenv
    load_dotenv()
    if a.real and not os.getenv("GEMINI_API_KEY"):
        print("--real needs GEMINI_API_KEY. Add it to .env and run again.")
        return 2

    port = free_port()
    url = f"http://127.0.0.1:{port}"
    admin_pw, emp_pw = secrets.token_urlsafe(12), secrets.token_urlsafe(12)
    mode = "gemini" if a.real else "mock"
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "DATA_DIR": tmp, "APP_ENV": "development", "CHAT_PER_MINUTE": "1000000",
               "ADMIN_EMAIL": "loadtest.admin@example.com", "ADMIN_PASSWORD": admin_pw,
               "DEMO_EMPLOYEE_PASSWORD": emp_pw, "SEED_SAMPLE_POLICIES": "1", "CACHE_BACKEND": "memory",
               "LLM_PROVIDER": "gemini" if a.real else "mock",
               "MOCK_LLM_LATENCY_MS": "0" if a.real else str(a.mock_latency_ms)}
        env.pop("DATABASE_URL", None)
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "addons.app:app", "--host", "127.0.0.1",
                                   "--port", str(port), "--workers", str(a.workers), "--log-level", "warning"],
                                  cwd=ROOT, env=env)
        try:
            print(f"Test server on {url} ({mode} model), waiting for it to start…")
            wait_ready(url)
            out = Path(tmp) / "loadtest.json"
            lt_env = {**os.environ, "LOADTEST_PASSWORD": emp_pw, "ADMIN_LOADTEST_PASSWORD": admin_pw,
                      "PYTHONIOENCODING": "utf-8"}   # the core script prints ₹, which cp1252 consoles cannot
            subprocess.run([sys.executable, str(ROOT / "scripts" / "loadtest.py"), "--url", url,
                            "--email", "asha.rao@example.com", "--admin-email", "loadtest.admin@example.com",
                            "--steps", a.steps, "--seconds", str(a.seconds), "--json", str(out)],
                           cwd=ROOT, env=lt_env, check=True)
            res = json.loads(out.read_text())
        finally:
            server.terminate()
            try:
                server.wait(15)
            except subprocess.TimeoutExpired:
                server.kill()

    res.update({"model": mode, "mock_latency_ms": None if a.real else a.mock_latency_ms, "workers": a.workers,
                "seconds_per_step": a.seconds, "generated": time.strftime("%Y-%m-%d %H:%M")})
    folder = HERE / "results" / mode
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "loadtest.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    md = [f"# Load test ({mode} model)", "",
          f"{a.workers} worker process(es), {a.seconds} s per step, every user sends the next message as soon as the "
          "answer arrives (no pause)." + ("" if a.real else f" Mock model delayed {a.mock_latency_ms:.0f} ms per call "
                                          "to imitate a real one."), "",
          "| Users at once | Answers / s | Median ms | Slowest 5% ms | Slowest 1% ms | Errors | Error rate |",
          "|---|---|---|---|---|---|---|"]
    md += [f"| {s['users']} | {s['rps']:.1f} | {s['p50']:.0f} | {s['p95']:.0f} | {s['p99']:.0f} | {s['errors']} | "
           f"{s['error_rate']:.2%} |" for s in res["steps"]]
    (folder / "loadtest.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\nWrote addons/results/{mode}/loadtest.json and loadtest.md")
    return 0 if all(s["errors"] == 0 for s in res["steps"]) else 1


if __name__ == "__main__":
    sys.exit(main())
