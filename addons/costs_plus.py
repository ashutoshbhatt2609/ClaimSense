"""Full cost: the parts of running ClaimSense the core cost receipt leaves out.

The core receipt (claimsense/costs.py) prices the model, embeddings, vector search, CPU, policy ingestion and a flat
infra share. This add-on adds, without changing it:

  * energy        electricity for the compute the receipt already counts (CPU seconds x watts x tariff), plus an
                  always-on server if you self-host. Cloud and model API prices already include their own power,
                  so by default only the marginal compute is counted, to avoid counting it twice.
  * hr_support    HR time spent on the questions the assistant could not answer (refused or fell back) and that the
                  employee then took to HR. Measured from the HR desk in the live app; estimated in the eval.
  * infra lines   the flat infra share split into hosting, database, backups and monitoring.

It also gives the HR-only baseline: what the same questions cost when HR answers every one of them by hand.
Every assumption is an environment variable (ADDON_*) and is printed next to the numbers it produces.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field

BASE = ["llm", "embedding", "vector_db", "rerank_cpu", "ingestion_amortised", "infra_amortised"]
VARIABLE = ["llm", "embedding", "vector_db", "rerank_cpu"]


def _f(key: str, default: float) -> float:
    return float(os.getenv(key, default))


def _split(raw: str) -> dict[str, float]:
    out = {}
    for part in raw.split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip()] = float(v)
    total = sum(out.values()) or 1.0
    return {k: v / total for k, v in out.items()}


@dataclass
class Assumptions:
    # Energy
    cpu_watts: float = field(default_factory=lambda: _f("ADDON_CPU_WATTS", 15.0))             # one busy vCPU
    server_watts: float = field(default_factory=lambda: _f("ADDON_SERVER_WATTS", 0.0))        # self-hosted box; 0 = cloud
    tariff_inr_per_kwh: float = field(default_factory=lambda: _f("ADDON_TARIFF_INR_PER_KWH", 8.0))
    grid_kg_co2_per_kwh: float = field(default_factory=lambda: _f("ADDON_GRID_KG_CO2_PER_KWH", 0.71))   # India grid
    # HR time
    hr_inr_per_hour: float = field(default_factory=lambda: _f("ADDON_HR_INR_PER_HOUR", 500.0))
    escalation_rate: float = field(default_factory=lambda: _f("ADDON_ESCALATION_RATE", 0.5))  # unanswered -> HR
    minutes_per_escalation: float = field(default_factory=lambda: _f("ADDON_MINUTES_PER_ESCALATION", 6.0))
    minutes_per_hr_reply: float = field(default_factory=lambda: _f("ADDON_MINUTES_PER_HR_REPLY", 4.0))
    minutes_per_manual_answer: float = field(default_factory=lambda: _f("ADDON_MINUTES_PER_MANUAL_ANSWER", 8.0))
    # Infra split of INFRA_INR_PER_MONTH
    infra_split: dict = field(default_factory=lambda: _split(os.getenv(
        "ADDON_INFRA_SPLIT", "hosting:0.6,database:0.25,backups:0.1,monitoring:0.05")))

    def to_dict(self) -> dict:
        return asdict(self)


def cpu_seconds(cost: dict, settings) -> float:
    """The core receipt prices CPU time at CPU_INR_PER_SEC, so the seconds can be read back from it."""
    return (cost.get("embedding", 0.0) + cost.get("rerank_cpu", 0.0)) / max(settings.cpu_inr_per_sec, 1e-12)


def energy(cost: dict, settings, a: Assumptions) -> dict:
    """Electricity for one turn: marginal compute plus this turn's share of an always-on self-hosted server."""
    kwh = cpu_seconds(cost, settings) * a.cpu_watts / 3.6e6
    kwh += a.server_watts * 24 * 30 / 1000 / max(settings.queries_per_month, 1)
    return {"kwh": kwh, "inr": kwh * a.tariff_inr_per_kwh, "kg_co2": kwh * a.grid_kg_co2_per_kwh}


def support_estimate(outcome: str, a: Assumptions) -> float:
    """Expected HR cost of one turn: unanswered turns are taken to HR at ESCALATION_RATE."""
    if outcome not in ("refuse", "fallback"):
        return 0.0
    return a.escalation_rate * a.minutes_per_escalation / 60 * a.hr_inr_per_hour


def manual_answer_cost(a: Assumptions) -> float:
    """What one question costs when HR answers it by hand (the world without ClaimSense)."""
    return a.minutes_per_manual_answer / 60 * a.hr_inr_per_hour


def infra_lines(settings, a: Assumptions) -> dict:
    per_query = settings.infra_inr_per_month / max(settings.queries_per_month, 1)
    return {k: {"inr_per_month": settings.infra_inr_per_month * share, "inr_per_query": per_query * share}
            for k, share in a.infra_split.items()}


def full_turn(cost: dict, outcome: str, settings, a: Assumptions) -> dict:
    """The core receipt for one turn plus energy and HR support."""
    e = energy(cost, settings, a)
    out = {k: float(cost.get(k, 0.0)) for k in BASE}
    out["energy"] = e["inr"]
    out["hr_support"] = support_estimate(outcome, a)
    out["total_core"] = sum(out[k] for k in BASE)
    out["total_full"] = out["total_core"] + out["energy"] + out["hr_support"]
    out["kwh"], out["kg_co2"] = e["kwh"], e["kg_co2"]
    return out


def summarise(turns: list[dict], conversations: int, settings, a: Assumptions) -> dict:
    """Per-conversation full cost from a list of full_turn() rows, with the HR-only baseline and the saving."""
    n = max(conversations, 1)
    keys = BASE + ["energy", "hr_support", "total_core", "total_full", "kwh", "kg_co2"]
    per_conv = {k: sum(t[k] for t in turns) / n for k in keys}
    per_conv["variable"] = sum(per_conv[k] for k in VARIABLE)
    manual = manual_answer_cost(a) * len(turns) / n
    return {
        "per_conversation": per_conv,
        "infra_lines": infra_lines(settings, a),
        "hr_only_per_conversation": manual,
        "saving_per_conversation": manual - per_conv["total_full"],
        "saving_share": (manual - per_conv["total_full"]) / manual if manual else 0.0,
    }
