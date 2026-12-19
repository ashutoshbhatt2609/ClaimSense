"""Release gate: spending cap and accuracy regression check (offline: mock model only, no paid calls)."""
import json

import pytest

from addons import eval_plus, gate


def result(core=0.98, hard=0.8, heldout=0.64, leaks=0, stale=0) -> dict:
    return {"generated": "now", "model": {"provider": "mock"},
            "sets": {"core": {"rungs": [{"accuracy": 0.9}, {"accuracy": core}]},
                     "hard": {"score": {"accuracy": hard}}, "heldout": {"score": {"accuracy": heldout}}},
            "cache_safety": {"cross_scope_leaks": leaks, "stale_after_policy_change": stale}}


BASE = {"accuracy": {"core": 0.98, "hard": 0.8, "heldout": 0.64}}


def test_accuracies_use_the_final_rung():
    assert gate.accuracies(result()) == {"core": 0.98, "hard": 0.8, "heldout": 0.64}


def test_small_drop_within_tolerance_passes():
    failures, notes = gate.check(result(core=0.965), BASE)
    assert failures == [] and any("core: 96.5%" in n for n in notes)


def test_drop_beyond_tolerance_fails():
    failures, _ = gate.check(result(heldout=0.60), BASE)
    assert len(failures) == 1 and "heldout" in failures[0] and "4.0 points" in failures[0]


def test_cache_leaks_fail_even_without_a_baseline():
    failures, notes = gate.check(result(leaks=1, stale=2), None)
    assert len(failures) == 2 and "no baseline yet" in notes[0]


def test_no_baseline_reports_and_passes():
    assert gate.check(result(), None)[0] == []


def test_baseline_round_trip(tmp_path):
    p = gate.write_baseline(tmp_path / "b.json", result())
    data = gate.load_baseline(p)
    assert data["accuracy"]["core"] == 0.98 and gate.load_baseline(tmp_path / "missing.json") is None


def test_budget_stops_past_the_cap():
    b = gate.Budget(1.0)
    b.add(0.6)
    with pytest.raises(gate.SpendCapReached, match="₹1.10 spent"):
        b.add(0.5, "q")
    gate.Budget(0).add(1e9)                                   # 0 = no cap


def test_eval_stops_with_exit_3_when_the_cap_is_reached(capsys):
    # the mock model prices its estimated tokens, so a tiny cap is passed within the first set
    code = eval_plus.main(["--sets", "hard", "--max-spend-inr", "0.0001", "--out", "test-cap"])
    assert code == 3 and "spending cap reached" in capsys.readouterr().out


def test_eval_gate_fails_with_exit_1_on_a_regression(tmp_path, capsys):
    base = tmp_path / "baseline.json"
    base.write_text(json.dumps({"accuracy": {"hard": 0.99}}), encoding="utf-8")   # far above the real 80%
    code = eval_plus.main(["--sets", "hard", "--out", "test-gate", "--gate", str(base)])
    out = capsys.readouterr().out
    assert code == 1 and "FAIL  hard" in out


def teardown_module(_):
    import shutil
    for name in ("test-cap", "test-gate"):
        shutil.rmtree(eval_plus.HERE / "results" / name, ignore_errors=True)
