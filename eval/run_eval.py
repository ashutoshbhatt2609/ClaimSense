"""Run the golden set through each rung of the cost ladder and report accuracy and cost per conversation.

    python -m eval.run_eval                 # mock LLM, offline
    LLM_PROVIDER=gemini GEMINI_API_KEY=... python -m eval.run_eval

The policies in policies/ go through the real ingestion path (extract → clauses → parameters → publish) into an
isolated database, so the eval also checks that upload-time tagging is right. Each rung switches one more lever
on; a lever is kept only if accuracy holds. Writes eval/results.json and eval/results.md.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from claimsense.config import Levers, Settings, load_dotenv
from claimsense.services import Services

HERE = Path(__file__).resolve().parent
VARIABLE = ["llm", "embedding", "vector_db", "rerank_cpu"]


def judge(turn: dict, r: dict) -> tuple[bool, str]:
    if r["type"] != turn["type"]:
        return False, f"expected {turn['type']}, got {r['type']}"
    if turn["type"] != "answer":
        return True, "ok"
    cited = {c["id"] for c in r["citations"]}
    if not cited & set(turn["clauses"]):
        return False, f"cited {sorted(cited)}, expected one of {turn['clauses']}"
    low = r["answer"].lower()
    missing = [m for m in turn.get("must", []) if m.lower() not in low]
    return (False, f"missing {missing}") if missing else (True, "ok")


def run(golden: list[dict], svc: Services, name: str, levers: Levers, passes: int) -> dict:
    run_id = f"eval:{name}"
    svc.ledger.clear(run_id)
    svc.kv.flushdb() if hasattr(svc.kv, "flushdb") else None
    turns = ok = convs = llm_calls = strong = 0
    failures = []
    for p in range(passes):
        for conv in golden:
            convs += 1
            cid = f"{run_id}:{p}:{conv['id']}"
            for i, t in enumerate(conv["turns"]):
                r = svc.assistant.chat(cid, t["q"], conv.get("profile") if i == 0 else None, levers, run=run_id)
                good, why = judge(t, r)
                turns += 1
                ok += good
                llm_calls += r["tokens"]["calls"]
                strong += r["model"] == svc.settings.model_strong
                if not good and p == 0:
                    failures.append({"conv": conv["id"], "q": t["q"], "why": why, "answer": r["answer"][:160]})
    st = svc.ledger.stats(run_id)
    comp = st["components"]
    return {
        "rung": name, "levers": levers.to_dict(), "accuracy": ok / turns, "turns": turns, "conversations": convs,
        "cost_per_conversation": st["total_cost"] / convs,
        "variable_cost_per_conversation": sum(comp[c] for c in VARIABLE) / convs,
        "llm_cost_per_conversation": comp["llm"] / convs,
        "cache_hit_rate": st["cache_hit_rate"], "strong_model_share": strong / max(1, turns),
        "llm_calls": llm_calls, "prompt_tokens_per_call": (st["prompt_tokens"] or 0) / max(1, llm_calls),
        "avg_latency_ms": st["avg_latency_ms"], "failures": failures,
    }


def build_services(work: Path) -> Services:
    load_dotenv()
    s = Settings()
    s.data_dir = work
    s.database_url = f"sqlite:///{(work / 'eval.db').as_posix()}"
    s.seed_sample_policies, s.cache_backend = True, "memory"
    s.admin_email, s.admin_password, s.demo_password = "", "", ""
    svc = Services(s)
    svc.startup()
    return svc


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--passes", type=int, default=2,
                    help="times the golden set is replayed (simulates repeat questions across employees)")
    ap.add_argument("--tolerance", type=float, default=0.02, help="max accuracy drop allowed vs the baseline")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")   # Windows consoles default to cp1252, which has no ₹

    golden = [json.loads(line) for line in (HERE / "golden.jsonl").read_text(encoding="utf-8").splitlines()
              if line.strip()]
    with tempfile.TemporaryDirectory() as tmp:
        svc = build_services(Path(tmp))
        s = svc.settings
        snap = svc.kb.current()
        print(f"Golden set: {len(golden)} conversations, {sum(len(g['turns']) for g in golden)} turns × {a.passes} passes")
        print(f"Knowledge base {snap.version}: {len(snap.clauses)} clauses, grades {', '.join(snap.params.grades)}")
        print(f"LLM={s.llm_provider} ({s.model_lite} / {s.model_strong}), embedder={svc.embedder.name}, "
              f"reranker={svc.reranker.name}, store={s.vector_backend}\n")

        rows = [run(golden, svc, name, lv, a.passes) for name, lv in Levers.ladder()]
        svc.shutdown()
    base = rows[0]
    for r in rows:
        r["index_variable"] = 100 * r["variable_cost_per_conversation"] / base["variable_cost_per_conversation"]
        r["index_total"] = 100 * r["cost_per_conversation"] / base["cost_per_conversation"]
        r["quality_held"] = r["accuracy"] >= base["accuracy"] - a.tolerance

    head = (f"{'Rung':<13}{'Accuracy':>9}{'₹/conv total':>14}{'₹/conv variable':>17}{'Index':>7}"
            f"{'Cache hit':>11}{'Strong model':>14}{'Tokens/call':>13}{'Held':>6}")
    print(head)
    print("-" * len(head))
    for r in rows:
        print(f"{r['rung']:<13}{r['accuracy']:>9.1%}{r['cost_per_conversation']:>14.4f}"
              f"{r['variable_cost_per_conversation']:>17.4f}{r['index_variable']:>7.0f}{r['cache_hit_rate']:>11.0%}"
              f"{r['strong_model_share']:>14.0%}{r['prompt_tokens_per_call']:>13.0f}{'yes' if r['quality_held'] else 'NO':>6}")

    final = rows[-1]
    if final["failures"]:
        print(f"\nFailures in the final rung (first pass): {len(final['failures'])}")
        for f in final["failures"]:
            print(f"  - [{f['conv']}] {f['q']}\n      {f['why']}")

    (HERE / "results.json").write_text(json.dumps({"settings": {"llm": s.llm_provider, "embedder": svc.embedder.name,
                                                                "passes": a.passes},
                                                   "rows": rows}, indent=2), encoding="utf-8")
    md = ["| Rung | Accuracy | ₹ / conversation (total) | ₹ / conversation (variable) | Index (variable) | Cache hit | Strong model |",
          "|---|---|---|---|---|---|---|"]
    md += [f"| {r['rung']} | {r['accuracy']:.1%} | {r['cost_per_conversation']:.4f} | "
           f"{r['variable_cost_per_conversation']:.4f} | {r['index_variable']:.0f} | {r['cache_hit_rate']:.0%} | "
           f"{r['strong_model_share']:.0%} |" for r in rows]
    md.append(f"\nLLM: {s.llm_provider}. Variable = LLM + embeddings + vector DB + retrieval/rerank CPU. "
              "Total adds amortised ingestion and infra.")
    (HERE / "results.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\nWrote eval/results.json and eval/results.md")
    return 0 if all(r["quality_held"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
