"""Release gate for the extended evaluation: spending cap and accuracy regression check.

    python -m addons.eval_plus --real --final-only --passes 1 --max-spend-inr 50 --gate eval/baseline-gemini.json
    python -m addons.eval_plus --real --final-only --passes 1 --write-baseline eval/baseline-gemini.json

* Spending cap: real model spend (answers, plus AI tagging of documents at upload) is added up as the run goes;
  past the cap the run stops with exit code 3, so a bug or a price change can never run up a large bill.
* Gate: accuracy per test set is compared with a saved baseline. Any set more than `tolerance` (2 points) below
  its baseline fails the run (exit code 1). Cache safety is absolute: one cross-grade/city leak or one stale answer
  after a policy change fails it, whatever the baseline says.
* Baselines are written on purpose (`--write-baseline`), after a run someone has looked at, and committed. With no
  baseline yet, the gate reports the numbers and passes, saying so.
"""
from __future__ import annotations

import json
from pathlib import Path


class SpendCapReached(RuntimeError):
    pass


class Budget:
    """Adds up real model spend in INR; raises SpendCapReached once it passes the cap (0 = no cap)."""

    def __init__(self, cap_inr: float = 0.0):
        self.cap, self.spent, self.items = cap_inr, 0.0, 0

    def add(self, inr: float, what: str = "") -> None:
        self.spent += max(0.0, inr)
        self.items += 1
        if self.cap and self.spent > self.cap:
            raise SpendCapReached(f"spending cap reached: ₹{self.spent:.2f} spent of ₹{self.cap:.2f}"
                                  + (f" (last: {what})" if what else ""))


def accuracies(out: dict) -> dict[str, float]:
    """One accuracy per test set from an eval_plus result: core uses the final (fully tuned) rung."""
    sets, acc = out.get("sets", {}), {}
    if "core" in sets and sets["core"].get("rungs"):
        acc["core"] = sets["core"]["rungs"][-1]["accuracy"]
    for name in ("hard", "heldout", "reviewed"):
        if name in sets:
            acc[name] = sets[name]["score"]["accuracy"]
    for label in ("as_is", "normalised"):
        if label in sets.get("public", {}):
            acc[f"public_{label}"] = sets["public"][label]["score"]["accuracy"]
    return acc


def check(out: dict, baseline: dict | None, tolerance: float = 0.02) -> tuple[list[str], list[str]]:
    """(failures, notes). Failures stop a release."""
    failures, notes = [], []
    cs = out.get("cache_safety") or {}
    if cs.get("cross_scope_leaks"):
        failures.append(f"cache served an answer across grades or cities {cs['cross_scope_leaks']} time(s)")
    if cs.get("stale_after_policy_change"):
        failures.append(f"cache served {cs['stale_after_policy_change']} stale answer(s) after a policy change")
    acc = accuracies(out)
    if not baseline:
        notes.append("no baseline yet: accuracy reported, not gated (write one with --write-baseline)")
        return failures, notes
    base = baseline.get("accuracy", {})
    for name, value in acc.items():
        if name not in base:
            notes.append(f"{name}: {value:.1%} (not in the baseline)")
            continue
        drop = base[name] - value
        line = f"{name}: {value:.1%} (baseline {base[name]:.1%})"
        if drop > tolerance + 1e-9:
            failures.append(f"{line}, down {drop * 100:.1f} points, more than the {tolerance * 100:.0f}-point tolerance")
        else:
            notes.append(line)
    missing = sorted(set(base) - set(acc))
    if missing:
        notes.append("not run this time: " + ", ".join(missing))
    return failures, notes


def load_baseline(path: str | Path) -> dict | None:
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def write_baseline(path: str | Path, out: dict) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {"written": out.get("generated"), "model": out.get("model"), "accuracy": accuracies(out),
            "note": "Accuracy floor for the release gate (addons/gate.py). Update only after reviewing a run."}
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return p
