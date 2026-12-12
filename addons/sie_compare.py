"""Does SIE make answers better? Runs the same test sets with the built-in search and with SIE (add-on).

    python -m addons.sie_compare            # needs SIE_URL in .env (and SIE_API_KEY for a private Space)
    python -m addons.sie_compare --real     # with the real Gemini model too (uses Gemini requests twice over)

Writes addons/results/sie-compare.md. The full reports for each side are in addons/results/compare-builtin
and addons/results/compare-sie.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from claimsense.config import load_dotenv  # noqa: E402

from . import eval_plus  # noqa: E402


def _acc(res: dict) -> dict[str, tuple[float, int]]:
    s = res["sets"]
    out = {}
    if "core" in s:
        r = s["core"]["rungs"][-1]
        out["Core set"] = (r["accuracy"], r["turns"])
    for k, label in (("heldout", "Held-out (new wording)"), ("hard", "Hard cases")):
        if k in s:
            out[label] = (s[k]["score"]["accuracy"], len(s[k]["rows"]))
    if "public" in s:
        for k, label in (("as_is", "Public policy, as-is"), ("normalised", "Public policy, normalised")):
            out[label] = (s["public"][k]["score"]["accuracy"], len(s["public"][k]["rows"]))
    return out


def _misses(res: dict, key: str) -> set[str]:
    sec = res["sets"].get(key)
    if not sec:
        return set()
    rows = sec["rows"]
    return {f"{r['conv']}#{r['turn']}" for r in rows if not r.get("correct")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--real", action="store_true")
    ap.add_argument("--sets", default="core,heldout,hard,public")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    load_dotenv()
    if not os.getenv("SIE_URL"):
        print("Needs SIE_URL. Add it to .env (SIE_URL=https://...) and run again.")
        return 2
    common = ["--final-only", "--passes", "1", "--sets", a.sets] + (["--real"] if a.real else [])
    print("== built-in search ==")
    if eval_plus.main(common + ["--out", "compare-builtin"]):
        return 1
    print("\n== SIE search ==")
    if eval_plus.main(common + ["--sie", "--out", "compare-sie"]):
        return 1

    base = json.loads((HERE / "results" / "compare-builtin" / "results.json").read_text(encoding="utf-8"))
    sie = json.loads((HERE / "results" / "compare-sie" / "results.json").read_text(encoding="utf-8"))
    ab, asie = _acc(base), _acc(sie)
    lines = [f"# Built-in search vs SIE ({time.strftime('%Y-%m-%d %H:%M')})", "",
             f"Answer model: {base['model']['provider']}. Built-in: {base['model']['embedder']} + {base['model']['reranker']}. "
             f"SIE: {sie['model']['embedder']} + {sie['model']['reranker']} at {os.getenv('SIE_URL')}.", "",
             "| Test set | Questions | Built-in | SIE | Change |", "|---|---|---|---|---|"]
    for label, (acc, n) in ab.items():
        s_acc = asie.get(label, (float("nan"), n))[0]
        lines.append(f"| {label} | {n} | {acc:.1%} | {s_acc:.1%} | {(s_acc - acc) * 100:+.1f} pts |")
    if "unreachable" in sie["model"]["embedder"]:
        lines += ["", "**SIE did not answer while the policies were indexed, so the SIE column used the built-in "
                  "embedder. Wake the Space and run again.**"]
    for key, label in (("heldout", "Held-out"), ("hard", "Hard cases")):
        fixed, broke = _misses(base, key) - _misses(sie, key), _misses(sie, key) - _misses(base, key)
        if fixed or broke:
            lines += ["", f"**{label}:** fixed by SIE: {', '.join(sorted(fixed)) or 'none'}; "
                          f"newly wrong with SIE: {', '.join(sorted(broke)) or 'none'}"]
    out = HERE / "results" / "sie-compare.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n" + "\n".join(lines) + f"\n\nWrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
