"""Write the extended eval results: report.md, report.html (open and print to PDF), results.json, CSVs."""
from __future__ import annotations

import csv
import html
import json
from pathlib import Path

TURN_COLS = ["set", "pass", "conv", "kind", "turn", "question", "expected", "outcome", "correct", "why", "model",
             "route_reason", "cache_hit", "escalated", "latency_ms", "llm", "embedding", "vector_db", "rerank_cpu",
             "ingestion_amortised", "infra_amortised", "energy", "hr_support", "total_core", "total_full", "kwh"]


def _inr(x: float, d: int = 4) -> str:
    return f"₹{x:,.{d}f}"


def _pct(x: float) -> str:
    return f"{x:.1%}"


def sections(r: dict) -> list[tuple[str, list[str], list[list[str]], str]]:
    """(title, header, rows, note) tables shared by the Markdown and HTML reports."""
    out = []
    sets = r["sets"]
    m = r["model"]
    model_note = (f"Model: {m['provider']} ({m['lite']} / {m['strong']}). "
                  + ("Mock model: answers are built from the retrieved clause without a real LLM, so these numbers "
                     "test retrieval, rules, cache and routing, not a real model's wording. Run with --real for that."
                     if m["provider"] == "mock" else "Real model run."))

    # 1. Accuracy overview
    rows = []
    if "core" in sets:
        f = sets["core"]["rungs"][-1]
        rows.append(["Core (tuned)", str(f["conversations"] // max(f["passes"], 1)), str(f["turns"] // max(f["passes"], 1)),
                     _pct(f["accuracy_first_pass"]), f"{f['latency_p50_ms']:.0f} / {f['latency_p95_ms']:.0f}"])
    for name, label in (("hard", "Hard cases"), ("heldout", "Paraphrase regression set"),
                        ("paraphrases", "Additional paraphrases and off-topic controls")):
        if name in sets:
            sc = sets[name]["score"]
            rows.append([label, str(sc["conversations"]), str(sc["turns"]), _pct(sc["accuracy"]),
                         f"{sc['latency_p50_ms']:.0f} / {sc['latency_p95_ms']:.0f}"])
    if "public" in sets:
        for k, label in (("as_is", "Public policy, as uploaded"), ("normalised", "Public policy, normalised")):
            sc = sets["public"][k]["score"]
            rows.append([label, str(sc["conversations"]), str(sc["turns"]), _pct(sc["accuracy"]),
                         f"{sc['latency_p50_ms']:.0f} / {sc['latency_p95_ms']:.0f}"])
    out.append(("Accuracy by test set", ["Test set", "Conversations", "Questions", "Correct", "Response ms (median / slowest 5%)"],
                rows, model_note))

    if "core" in sets:
        rungs = sets["core"]["rungs"]
        base = rungs[0]["cost"]["per_conversation"]["variable"] or 1e-12
        out.append(("Cost ladder (core set)",
                    ["Setup", "Correct", "Core receipt / conv", "Full cost / conv", "Variable index", "Cache hits", "Strong model", "Median ms", "Slowest 5% ms"],
                    [[g["rung"], _pct(g["accuracy"]), _inr(g["cost"]["per_conversation"]["total_core"]),
                      _inr(g["cost"]["per_conversation"]["total_full"]),
                      f"{100 * g['cost']['per_conversation']['variable'] / base:.0f}", _pct(g["cache_hit_rate"]),
                      _pct(g["strong_share"]), f"{g['latency_p50_ms']:.0f}", f"{g['latency_p95_ms']:.0f}"] for g in rungs],
                    f"{rungs[0]['passes']} passes over the set, so repeat questions can hit the cache. "
                    "Full cost = core receipt + energy + HR support."))

        f = rungs[-1]
        pc = f["cost"]["per_conversation"]
        labels = [("llm", "Model (LLM)"), ("embedding", "Embeddings (CPU)"), ("vector_db", "Vector search"),
                  ("rerank_cpu", "Retrieval and rerank (CPU)"), ("ingestion_amortised", "Policy ingestion, amortised"),
                  ("infra_amortised", "Infra, amortised"), ("energy", "Energy (electricity)"),
                  ("hr_support", "HR support time")]
        tot = pc["total_full"] or 1e-12
        rows = [[lab, _inr(pc[k], 5), _pct(pc[k] / tot)] for k, lab in labels]
        rows.append(["Total", _inr(tot, 5), "100%"])
        a = r["assumptions"]
        out.append(("Full cost receipt per conversation (tuned setup)", ["Component", "₹ / conversation", "Share"], rows,
                    f"Energy: {a['cpu_watts']} W per busy vCPU, ₹{a['tariff_inr_per_kwh']}/kWh, self-hosted server "
                    f"{a['server_watts']} W (0 = cloud; cloud and API prices already include their power). "
                    f"{pc['kwh'] * 1000:.4f} Wh and {pc['kg_co2'] * 1000:.4f} g CO2 per conversation. "
                    f"HR support: {a['escalation_rate']:.0%} of unanswered questions go to HR, {a['minutes_per_escalation']} min each "
                    f"at ₹{a['hr_inr_per_hour']}/h."))

        il = f["cost"]["infra_lines"]
        out.append(("Infra broken into lines", ["Line", "₹ / month", "₹ / question"],
                    [[k.title(), _inr(v["inr_per_month"], 0), _inr(v["inr_per_query"], 5)] for k, v in il.items()],
                    f"Split of INFRA_INR_PER_MONTH ₹{r['settings']['infra_inr_per_month']:,.0f} over "
                    f"{r['settings']['queries_per_month']:,.0f} questions a month (ADDON_INFRA_SPLIT)."))

        c = f["cost"]
        out.append(("Savings against HR answering by hand", ["", "₹ / conversation"],
                    [["HR answers every question", _inr(c["hr_only_per_conversation"], 2)],
                     ["ClaimSense, full cost", _inr(pc["total_full"], 4)],
                     ["Saving", f"{_inr(c['saving_per_conversation'], 2)} ({_pct(c['saving_share'])})"]],
                    f"Assumes {a['minutes_per_manual_answer']} min of HR time per question at ₹{a['hr_inr_per_hour']}/h. "
                    "Replace with numbers from a pilot (see the HR pilot page)."))

        out.append(("Routing (tuned setup)", ["Model", "Share of turns", "Correct", "Core ₹ / turn"],
                    [[k, _pct(v["share"]), _pct(v["accuracy"]), _inr(v["cost_per_turn"], 5)] for k, v in sorted(f["models"].items())],
                    f"{f['escalations']} turns escalated from the cheap to the strong model after a failed grounding check. "
                    "'none' = answered with no model call (refusal, clarifying question); 'cache' = served from cache."))

        cs = r["cache_safety"]
        out.append(("Cache safety", ["Check", "Result"],
                    [["Answers served from cache", str(cs["cache_hits"])],
                     ["...wrong (the same wrong answer was given without the cache too)", str(cs["wrong_cache_hits"] - cs["errors_introduced_by_cache"])],
                     ["...wrong because of the cache", str(cs["errors_introduced_by_cache"])],
                     ["Same question, other grade or city: leaks", f"{cs['cross_scope_leaks']} of {cs['cross_scope_checks']}"],
                     ["Old answer found after a policy change", f"{cs['stale_after_policy_change']} of {cs['version_checks']}"]],
                    "The cache is scoped by policy version, grade and city tier, so a change to any of them is a miss."))

    if "hard" in sets:
        bk = sets["hard"]["score"]["by_kind"]
        out.append(("Hard cases by kind", ["Kind", "Questions", "Correct"],
                    [[k, str(v["turns"]), _pct(v["correct"] / v["turns"])] for k, v in bk.items()],
                    "Personal-data cases also fail if the number is not masked before it reaches the model."))

    if "public" in sets:
        p = sets["public"]
        out.append(("Real public policy", ["", "As uploaded", "Normalised"],
                    [["Grade scheme found", f"{p['as_is']['score']['grades_found'][0]}..{p['as_is']['score']['grades_found'][-1]}",
                      f"{p['normalised']['score']['grades_found'][0]}..{p['normalised']['score']['grades_found'][-1]}"],
                     ["Clauses found", str(len(p["as_is"]["score"]["clauses_found"])), str(len(p["normalised"]["score"]["clauses_found"]))],
                     ["Correct", _pct(p["as_is"]["score"]["accuracy"]), _pct(p["normalised"]["score"]["accuracy"])]],
                    f"Source: {p['source']}. As uploaded, 'Pay Level 14' is not recognised as a grade and "
                    "'Pay Level 9 to 11' is read as level 9 only; the add-on normaliser rewrites them as PL9 to PL11."))
    return out


def failures(r: dict) -> list[tuple[str, list[dict]]]:
    out = []
    s = r["sets"]
    if "core" in s:
        out.append(("Core (tuned)", s["core"]["rungs"][-1]["failures"]))
    for k in ("hard", "heldout", "paraphrases"):
        if k in s:
            out.append((k.title(), s[k]["score"]["failures"]))
    if "public" in s:
        for k in ("as_is", "normalised"):
            out.append((f"Public ({k.replace('_', ' ')})", s["public"][k]["score"]["failures"]))
    return out


def to_md(r: dict) -> str:
    lines = [f"# ClaimSense extended evaluation", "", f"Generated {r['generated']}.", ""]
    for title, head, rows, note in sections(r):
        lines += [f"## {title}", "", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
        lines += ["| " + " | ".join(row) + " |" for row in rows]
        lines += ["", note, ""]
    lines += ["## Questions answered wrongly", ""]
    for name, fs in failures(r):
        lines.append(f"**{name}:** {len(fs)}")
        lines += [f"- [{f['conv']}] {f['question']} - {f['why']}" for f in fs]
        lines.append("")
    return "\n".join(lines)


def to_html(r: dict) -> str:
    e = html.escape
    parts = ["<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>ClaimSense extended evaluation</title>",
             "<style>body{font:14px/1.5 system-ui,Segoe UI,sans-serif;color:#16181d;max-width:980px;margin:32px auto;padding:0 20px}"
             "h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 8px}table{border-collapse:collapse;width:100%}"
             "th,td{text-align:left;padding:6px 10px;border-bottom:1px solid #e3e5ea;vertical-align:top}th{background:#f5f6f8;font-weight:600}"
             "td:not(:first-child){font-variant-numeric:tabular-nums}.note{color:#5b616e;font-size:12.5px;margin:6px 0 0}"
             "li{margin:2px 0}.sub{color:#5b616e}@media print{body{margin:0}h2{break-after:avoid}table{break-inside:avoid}}</style></head><body>",
             f"<h1>ClaimSense extended evaluation</h1><div class='sub'>Generated {e(r['generated'])} · "
             f"model {e(r['model']['provider'])} · print this page to save it as PDF</div>"]
    for title, head, rows, note in sections(r):
        parts.append(f"<h2>{e(title)}</h2><table><thead><tr>" + "".join(f"<th>{e(h)}</th>" for h in head) + "</tr></thead><tbody>")
        parts += ["<tr>" + "".join(f"<td>{e(c)}</td>" for c in row) + "</tr>" for row in rows]
        parts.append(f"</tbody></table><p class='note'>{e(note)}</p>")
    parts.append("<h2>Questions answered wrongly</h2>")
    for name, fs in failures(r):
        parts.append(f"<p><b>{e(name)}:</b> {len(fs)}</p>")
        if fs:
            parts.append("<ul>" + "".join(f"<li>[{e(f['conv'])}] {e(f['question'])} <span class='sub'>({e(f['why'])})</span></li>" for f in fs) + "</ul>")
    parts.append("</body></html>")
    return "".join(parts)


def write(r: dict, folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    s = r["sets"]
    if "core" in s:
        rows += s["core"]["rows"]
    for k in ("hard", "heldout", "paraphrases"):
        if k in s:
            rows += s[k]["rows"]
    if "public" in s:
        rows += s["public"]["as_is"]["rows"] + s["public"]["normalised"]["rows"]
    paths = [folder / n for n in ("report.md", "report.html", "results.json", "summary.csv", "turns.csv")]
    paths[0].write_text(to_md(r), encoding="utf-8")
    paths[1].write_text(to_html(r), encoding="utf-8")
    paths[2].write_text(json.dumps(r, indent=2, default=str), encoding="utf-8")
    with paths[3].open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        for title, head, body, _ in sections(r):
            w.writerow([title])
            w.writerow(head)
            w.writerows(body)
            w.writerow([])
    with paths[4].open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=TURN_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return paths
