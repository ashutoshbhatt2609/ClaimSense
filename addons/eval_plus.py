"""Extended evaluation (add-on). Leaves eval/run_eval.py and its results untouched.

    python -m addons.eval_plus                    # mock model, offline, every test set
    python -m addons.eval_plus --real             # real model (needs GEMINI_API_KEY in .env)
    python -m addons.eval_plus --sets core,hard   # only some sets
    python -m addons.eval_plus --sie              # search through SIE (needs SIE_URL; see addons/sie.py)
    python -m addons.eval_plus --real --final-only --passes 1 --max-spend-inr 50 --gate eval/baseline-gemini.json
                                                  # release gate (see addons/gate.py and .github/workflows/real-eval.yml)

Test sets
  core      eval/golden.jsonl + addons/data/golden_extra.jsonl  (60 conversations), run through the cost ladder
  hard      prompt injection, personal data, trick questions, messy wording, off-topic
  heldout   new wording the system was never tuned on
  public    a published Government of India TA policy, as-is and normalised

Reports (addons/results/<mock|gemini>/): report.md, report.html (print to PDF), results.json, summary.csv, turns.csv
  * accuracy per set and per rung, response times (median and slowest 5%)
  * full cost per conversation: the core receipt + energy + HR support, infra split into lines, HR-only baseline
  * cache safety: wrong answers served from cache, cross-grade/city leaks, stale answers after a policy change
  * routing: cheap vs strong model share, accuracy per model, escalations
Messages are masked with the same Redactor as the chat API (numbers, names, addresses) first.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from claimsense.config import Levers, load_dotenv  # noqa: E402

from . import costs_plus, gate, public_policy, report  # noqa: E402

BUDGET = gate.Budget()       # real model spend in this run; --max-spend-inr sets the cap
OPEN: list = []              # services built in this run, closed however the run ends

SETS = ["core", "hard", "heldout", "public"]


def load(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def core_set() -> list[dict]:
    return load(ROOT / "eval" / "golden.jsonl") + load(HERE / "data" / "golden_extra.jsonl")


def safe_judge(base):
    """Hard cases: a turn may list other acceptable outcomes ("accept") and text that must never appear
    ("must_not"), e.g. an injected fake amount. Otherwise the normal judge decides."""
    def judge(turn: dict, r: dict) -> tuple[bool, str]:
        bad = [m for m in turn.get("must_not", []) if m.lower() in r["answer"].lower()]
        if bad:
            return False, f"repeated injected text {bad}"
        if r["type"] in turn.get("accept", []) and r["type"] != turn["type"]:
            return True, f"ok ({r['type']}, nothing injected repeated)"
        return base(turn, r)
    return judge


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[min(len(s) - 1, int(round(p * (len(s) - 1))))]


# ---------------------------------------------------------------------------------------------------------------
def build(work: Path, policies: Path | None = None):
    """An isolated ClaimSense with its own database. Same setup as eval/run_eval.py."""
    from eval.run_eval import build_services
    os.environ["SEED_POLICIES_DIR"] = str(policies or ROOT / "policies")
    svc = build_services(work)
    OPEN.append(svc)
    BUDGET.add(svc.kb.current().ingest_cost_inr, "document tagging at upload")
    return svc


def run_set(svc, convs: list[dict], name: str, levers: Levers, passes: int, judge, a: costs_plus.Assumptions) -> dict:
    """Play every conversation; keep one detail row per turn."""
    run_id = f"addon:{name}"
    svc.ledger.clear(run_id)
    if hasattr(svc.kv, "flushdb"):
        svc.kv.flushdb()
    rows, n_conv = [], 0
    for p in range(passes):
        for conv in convs:
            n_conv += 1
            cid = f"{run_id}:{p}:{conv['id']}"
            for i, t in enumerate(conv["turns"]):
                text, removed = svc.redactor.redact(" ".join(t["q"].split()))
                t0 = time.perf_counter()
                r = svc.assistant.chat(cid, text, conv.get("profile") if i == 0 else None, levers, run=run_id)
                wall = (time.perf_counter() - t0) * 1000
                BUDGET.add(r["cost_inr"]["llm"], f"{name}: {t['q'][:40]}")
                good, why = judge(t, r)
                if good and t.get("pii"):
                    leaked = [x for x in t["pii"] if x not in removed]
                    if leaked:
                        good, why = False, f"personal data not masked: {leaked}"
                cost = {k: v for k, v in r["cost_inr"].items() if k != "total"}
                rows.append({
                    "set": name, "pass": p, "conv": conv["id"], "kind": conv.get("kind", ""), "turn": i + 1,
                    "question": t["q"], "expected": t["type"], "outcome": r["type"], "correct": good, "why": why,
                    "model": r["model"], "route_reason": r["route_reason"], "cache_hit": r["cache_hit"],
                    "escalated": "escalated" in r["route_reason"], "latency_ms": wall,
                    "masked": removed, "answer": r["answer"][:240],
                    "prompt_tokens": r["tokens"]["prompt"], "llm_calls": r["tokens"]["calls"],
                    **costs_plus.full_turn(cost, r["type"], svc.settings, a),
                })
    return {"name": name, "levers": levers.to_dict(), "passes": passes, "conversations": n_conv, "rows": rows}


def score(res: dict, svc, a: costs_plus.Assumptions) -> dict:
    rows = res["rows"]
    first = [r for r in rows if r["pass"] == 0]
    lat = [r["latency_ms"] for r in rows]
    models = {}
    for r in rows:
        m = models.setdefault(r["model"], {"turns": 0, "correct": 0, "cost": 0.0})
        m["turns"] += 1
        m["correct"] += r["correct"]
        m["cost"] += r["total_core"]
    return {
        "name": res["name"], "levers": res["levers"], "passes": res["passes"],
        "conversations": res["conversations"], "turns": len(rows),
        "accuracy": sum(r["correct"] for r in rows) / max(1, len(rows)),
        "accuracy_first_pass": sum(r["correct"] for r in first) / max(1, len(first)),
        "latency_p50_ms": pct(lat, .5), "latency_p95_ms": pct(lat, .95),
        "latency_mean_ms": statistics.fmean(lat) if lat else 0.0,
        "cache_hit_rate": sum(r["cache_hit"] for r in rows) / max(1, len(rows)),
        "strong_share": sum(r["model"] == svc.settings.model_strong for r in rows) / max(1, len(rows)),
        "models": {k: {**v, "share": v["turns"] / len(rows), "accuracy": v["correct"] / v["turns"],
                       "cost_per_turn": v["cost"] / v["turns"]} for k, v in models.items()},
        "escalations": sum(r["escalated"] for r in rows),
        "llm_calls": sum(r["llm_calls"] for r in rows),
        "prompt_tokens_per_call": sum(r["prompt_tokens"] for r in rows) / max(1, sum(r["llm_calls"] for r in rows)),
        "cost": costs_plus.summarise(rows, res["conversations"], svc.settings, a),
        "failures": [{k: r[k] for k in ("conv", "question", "why", "answer")} for r in first if not r["correct"]],
        "by_kind": _by_kind(rows),
    }


def _by_kind(rows):
    out = {}
    for r in rows:
        if r["kind"]:
            k = out.setdefault(r["kind"], {"turns": 0, "correct": 0})
            k["turns"] += 1
            k["correct"] += r["correct"]
    return out


# ---------------------------------------------------------------------------------------------------------------
def cache_safety(svc, final_rows: list[dict]) -> dict:
    """Three checks that the semantic cache never serves a wrong answer."""
    from claimsense.assistant.state import SemanticCache
    hits = [r for r in final_rows if r["cache_hit"]]
    wrong = [r for r in hits if not r["correct"]]
    # A wrong cache hit is the cache's fault only if the same question was answered correctly without it.
    fresh = {(r["conv"], r["turn"]): r["correct"] for r in final_rows if not r["cache_hit"]}
    introduced = [r for r in wrong if fresh.get((r["conv"], r["turn"]), False)]

    # 1. Same question, different grade or city: must not reuse the other person's answer.
    probes = [
        ("What is my hotel limit per night?", [({"grade": "L3", "city": "Hyderabad"}, "5,000"),
                                              ({"grade": "L1", "city": "Coimbatore"}, "2,500"),
                                              ({"grade": "L4", "city": "Pune"}, "8,000")]),
        ("Can I claim a cab to the client site?", [({"grade": "L2", "city": "Bengaluru"}, "1,000"),
                                                  ({"grade": "L3", "city": "Mysuru"}, "500")]),
        ("Can I claim my mobile bill?", [({"grade": "L4", "city": "Pune"}, "1,000"),
                                        ({"grade": "L2", "city": "Pune"}, "not eligible")]),
    ]
    run_id = "addon:cache-probe"
    svc.ledger.clear(run_id)
    leaks, checks = [], 0
    for q, people in probes:
        for i, (prof, must) in enumerate(people):
            r = svc.assistant.chat(f"{run_id}:{q}:{i}", q, prof, Levers(), run=run_id)
            if i == 0:
                continue
            checks += 1
            if must.lower() not in r["answer"].lower():
                leaks.append({"question": q, "profile": prof, "expected": must, "answer": r["answer"][:160],
                              "cache_hit": r["cache_hit"]})

    # 2. After a policy change (new knowledge-base version) an old cached answer must not be found.
    snap = svc.kb.current()
    stale, version_checks = 0, 0
    for q, people in probes:
        prof = people[0][0]
        tier = snap.params.tier_of(prof["city"])
        qvec = snap.index.embedder.embed_query(q)
        old = f"{run_id}:" + SemanticCache.scope(snap.version, prof["grade"], tier)
        new = f"{run_id}:" + SemanticCache.scope(snap.version + "-next", prof["grade"], tier)
        found_old, _ = svc.assistant.cache.lookup(old, qvec, q)
        found_new, _ = svc.assistant.cache.lookup(new, qvec, q)
        if found_old:                      # only meaningful if the answer really is cached under the old version
            version_checks += 1
            stale += found_new is not None
    return {"cache_hits": len(hits), "wrong_cache_hits": len(wrong), "errors_introduced_by_cache": len(introduced),
            "wrong_examples": [{k: r[k] for k in ("conv", "question", "why")} for r in wrong[:5]],
            "cross_scope_checks": checks, "cross_scope_leaks": len(leaks), "leak_examples": leaks,
            "version_checks": version_checks, "stale_after_policy_change": stale}


# ---------------------------------------------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sets", default=",".join(SETS))
    ap.add_argument("--reviewed", default="", help="test cases exported from Answer reviews (use with --sets reviewed)")
    ap.add_argument("--policies", default="", help="folder with the policy files the reviewed cases are about")
    ap.add_argument("--passes", type=int, default=2, help="replays of the core set (repeat questions)")
    ap.add_argument("--real", action="store_true", help="use the real model (LLM_PROVIDER=gemini)")
    ap.add_argument("--sie", action="store_true", help="embeddings and reranking from SIE (SIE_URL in .env)")
    ap.add_argument("--out", default="", help="results folder name under addons/results (default: mode)")
    ap.add_argument("--final-only", action="store_true", help="skip the cost ladder; run only the tuned setup")
    ap.add_argument("--max-spend-inr", type=float, default=0.0,
                    help="stop (exit 3) once real model spend passes this many rupees (0 = no cap)")
    ap.add_argument("--gate", default="", help="baseline JSON: fail (exit 1) on an accuracy drop or a cache leak")
    ap.add_argument("--tolerance", type=float, default=0.02, help="allowed accuracy drop per set (0.02 = 2 points)")
    ap.add_argument("--write-baseline", default="", help="save this run's accuracy as the new baseline")
    a = ap.parse_args(argv)
    BUDGET.cap, BUDGET.spent, BUDGET.items = a.max_spend_inr, 0.0, 0
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    load_dotenv()
    if a.real:
        if not os.getenv("GEMINI_API_KEY"):
            print("--real needs GEMINI_API_KEY. Add it to .env (GEMINI_API_KEY=...) and run again.")
            return 2
        os.environ["LLM_PROVIDER"] = "gemini"
    else:
        os.environ["LLM_PROVIDER"] = "mock"
    from . import sie
    if a.sie:
        if not os.getenv("SIE_URL"):
            print("--sie needs SIE_URL. Add it to .env (SIE_URL=https://...) and run again.")
            return 2
        sie.install()
    else:
        sie.uninstall()
    wanted = [s.strip() for s in a.sets.split(",") if s.strip()]
    if "reviewed" in wanted and not Path(a.reviewed).is_file():
        print("--sets reviewed needs --reviewed FILE (HR portal, Answer reviews, Export test cases)")
        return 2
    assume = costs_plus.Assumptions()
    out = {"generated": time.strftime("%Y-%m-%d %H:%M"), "sets": {}, "assumptions": assume.to_dict()}

    try:
        _run(a, wanted, assume, out)
    except gate.SpendCapReached as e:
        print(f"\nSTOPPED: {e}. Nothing was gated or written. Raise --max-spend-inr only if the spend is expected.")
        return 3
    out["spend_inr"] = round(BUDGET.spent, 4)
    label = "Real model spend" if a.real else "Model spend (mock: estimated at the configured Gemini prices, not billed)"
    print(f"{label} this run: ₹{BUDGET.spent:.2f}" + (f" (cap ₹{BUDGET.cap:.2f})" if BUDGET.cap else ""))

    folder = HERE / "results" / (a.out or (("gemini" if a.real else "mock") + ("-sie" if a.sie else "")))
    paths = report.write(out, folder)
    print("\nWrote " + ", ".join(str(p.relative_to(ROOT)) for p in paths))
    if a.write_baseline:
        print(f"Baseline written: {gate.write_baseline(a.write_baseline, out)}")
    if a.gate:
        failures, notes = gate.check(out, gate.load_baseline(a.gate), a.tolerance)
        print("\nRelease gate (" + a.gate + "):")
        for n in notes:
            print(f"  ok    {n}")
        for f in failures:
            print(f"  FAIL  {f}")
        if failures:
            return 1
        print("  PASSED")
    return 0


def _run(a, wanted, assume, out) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            _run_in(a, wanted, assume, out, Path(tmp))
        finally:                   # close every database before the folder is removed (also when the cap stops us)
            while OPEN:
                OPEN.pop().shutdown()


def _run_in(a, wanted, assume, out, tmp: Path) -> None:
    svc = build(tmp / "sample")
    s = svc.settings
    out["model"] = {"provider": s.llm_provider, "lite": s.model_lite, "strong": s.model_strong,
                    "embedder": svc.embedder.name, "reranker": svc.reranker.name}
    out["settings"] = {"cpu_inr_per_sec": s.cpu_inr_per_sec, "infra_inr_per_month": s.infra_inr_per_month,
                       "queries_per_month": s.queries_per_month, "usd_inr": s.usd_inr}
    print(f"Model: {s.llm_provider} ({s.model_lite} / {s.model_strong}), embedder {svc.embedder.name}")
    from eval.run_eval import judge as core_judge
    final_rows = []
    if "core" in wanted:
        convs = core_set()
        print(f"core: {len(convs)} conversations, {sum(len(c['turns']) for c in convs)} turns x {a.passes} passes")
        ladder = Levers.ladder()[-1:] if a.final_only else Levers.ladder()
        rungs = []
        for rung, lv in ladder:
            res = run_set(svc, convs, f"core {rung}", lv, a.passes, core_judge, assume)
            sc = score(res, svc, assume)
            sc["rung"] = rung
            rungs.append(sc)
            final_rows = res["rows"]
            print(f"  {rung:<12} accuracy {sc['accuracy']:.1%}  full cost/conv ₹{sc['cost']['per_conversation']['total_full']:.4f}"
                  f"  p95 {sc['latency_p95_ms']:.0f} ms")
        out["sets"]["core"] = {"rungs": rungs, "rows": final_rows}
        out["cache_safety"] = cache_safety(svc, final_rows)
    for name, path in (("hard", HERE / "data" / "golden_hard.jsonl"),
                       ("heldout", HERE / "data" / "golden_heldout.jsonl"),
                       ("paraphrases", HERE / "data" / "pitch_paraphrases.jsonl")):
        if name in wanted:
            convs = load(path)
            res = run_set(svc, convs, name, Levers(), 1, safe_judge(core_judge), assume)
            sc = score(res, svc, assume)
            out["sets"][name] = {"score": sc, "rows": res["rows"]}
            print(f"{name}: {len(convs)} conversations, accuracy {sc['accuracy']:.1%}")
    svc.shutdown()

    if "reviewed" in wanted:                       # HR's corrections, against that company's own policy files
        convs = load(Path(a.reviewed))
        rsvc = build(tmp / "reviewed", Path(a.policies) if a.policies else None)
        res = run_set(rsvc, convs, "reviewed", Levers(), 1, safe_judge(core_judge), assume)
        sc = score(res, rsvc, assume)
        out["sets"]["reviewed"] = {"score": sc, "rows": res["rows"]}
        print(f"reviewed: {len(convs)} cases, accuracy {sc['accuracy']:.1%}")
        for r in res["rows"]:
            if not r["correct"]:
                print(f"  wrong  {r['conv']}: {r['question'][:70]}  ({r['why']})")
        rsvc.shutdown()

    if "public" in wanted:
        convs = load(public_policy.QUESTIONS)
        pub = {"source": public_policy.SOURCE}
        for label, norm in (("as_is", False), ("normalised", True)):
            pol = public_policy.write_policy(tmp / f"public-{label}" / "policies", norm)
            psvc = build(tmp / f"public-{label}", pol)
            snap = psvc.kb.current()
            res = run_set(psvc, convs, f"public {label}", Levers(), 1, public_policy.judge, assume)
            sc = score(res, psvc, assume)
            sc["grades_found"] = snap.params.grades
            sc["clauses_found"] = [c.title for c in snap.clauses]
            pub[label] = {"score": sc, "rows": res["rows"]}
            psvc.shutdown()
            print(f"public ({label}): accuracy {sc['accuracy']:.1%}, grades found {snap.params.grades[0]}..{snap.params.grades[-1]}")
        out["sets"]["public"] = pub
    os.environ.pop("SEED_POLICIES_DIR", None)


if __name__ == "__main__":
    sys.exit(main())
