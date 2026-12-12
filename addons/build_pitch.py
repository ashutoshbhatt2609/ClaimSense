"""Build the updated pitch deck from the add-on results. The original deck is never changed.

    python -m addons.build_pitch            # uses addons/results/gemini if it exists, else addons/results/mock
    python -m addons.build_pitch --mode mock

Reads   ../claimsense-pitch/index.html                (original deck, read only)
        addons/results/<mode>/results.json, loadtest.json
Writes  ../claimsense-pitch/index-v2.html

Changes in v2
  * real question count and measured numbers (cost ladder, accuracy, load test) from the add-on runs
  * new slides: Evidence (all test sets, cache safety, public policy), Full cost receipt (energy, HR support,
    infra lines, saving vs HR by hand), Announcements and Community, Market and revenue (calculator with the
    inputs marked as hypotheses), Scope (now / phase 2 / later)
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
DECK = ROOT.parent / "claimsense-pitch"


def rung_row(g: dict) -> dict:
    pc = g["cost"]["per_conversation"]
    return {"rung": g["rung"], "accuracy": g["accuracy"], "cost_per_conversation": pc["total_core"],
            "variable_cost_per_conversation": pc["variable"], "cache_hit_rate": g["cache_hit_rate"],
            "strong_model_share": g["strong_share"], "prompt_tokens_per_call": g.get("prompt_tokens_per_call", 0),
            "llm_calls": g.get("llm_calls", 0), "turns": g["turns"], "conversations": g["conversations"],
            "full_cost_per_conversation": pc["total_full"], "p50": g["latency_p50_ms"], "p95": g["latency_p95_ms"]}


def data(mode: str) -> dict:
    r = json.loads((HERE / "results" / mode / "results.json").read_text(encoding="utf-8"))
    s = r["sets"]
    rungs = s["core"]["rungs"]
    f = rungs[-1]
    pc = f["cost"]["per_conversation"]
    core_q = f["turns"] // max(f["passes"], 1)
    sets = [{"label": "Core test set", "convs": f["conversations"] // max(f["passes"], 1), "questions": core_q,
             "accuracy": f["accuracy_first_pass"], "note": "the questions the system was built and tuned on"}]
    if "heldout" in s:
        sc = s["heldout"]["score"]
        sets.append({"label": "Held-out set", "convs": sc["conversations"], "questions": sc["turns"],
                     "accuracy": sc["accuracy"], "note": "new wording, never used while tuning"})
    if "hard" in s:
        sc = s["hard"]["score"]
        sets.append({"label": "Hard cases", "convs": sc["conversations"], "questions": sc["turns"],
                     "accuracy": sc["accuracy"], "note": "injection, personal data, trick questions, typos"})
    pub = None
    if "public" in s:
        p = s["public"]
        pub = {"source": p["source"], "as_is": p["as_is"]["score"]["accuracy"],
               "normalised": p["normalised"]["score"]["accuracy"], "questions": p["normalised"]["score"]["turns"]}
        sets.append({"label": "Real government policy", "convs": p["normalised"]["score"]["conversations"],
                     "questions": pub["questions"], "accuracy": pub["normalised"],
                     "note": f"as uploaded {pub['as_is']:.0%}; after normalising grade names"})
    misses = [x["question"] for x in s.get("heldout", {}).get("score", {}).get("failures", [])][:4]
    load = None
    for m in (mode, "mock"):
        lp = HERE / "results" / m / "loadtest.json"
        if lp.exists():
            load = json.loads(lp.read_text(encoding="utf-8"))
            break
    return {
        "mode": r["model"]["provider"], "generated": r["generated"], "eval": [rung_row(g) for g in rungs],
        "passes": f["passes"], "core_questions": core_q, "core_convs": sets[0]["convs"], "sets": sets,
        "public": pub, "misses": misses, "cache": r["cache_safety"],
        "cost": {k: pc[k] for k in ("llm", "embedding", "vector_db", "rerank_cpu", "ingestion_amortised",
                                     "infra_amortised", "energy", "hr_support", "total_core", "total_full", "kwh", "kg_co2")},
        "infra": f["cost"]["infra_lines"], "hr_only": f["cost"]["hr_only_per_conversation"],
        "saving": f["cost"]["saving_per_conversation"], "saving_share": f["cost"]["saving_share"],
        "assume": r["assumptions"], "load": load,
    }


SLIDES_AFTER_LADDER = """
<section class="scene" id="s-ev" data-name="Evidence"><div class="inner">
  <p class="kick">Evidence</p>
  <h2 style="margin-top:10px;max-width:24ch">Tested on new wording, hard cases and a real government policy</h2>
  <div class="evg">
    <div class="card"><div class="evt" id="evt"></div><p class="small" id="evnote" style="margin-top:12px"></p></div>
    <div class="card dark" id="evside"></div>
  </div>
</div></section>

<section class="scene" id="s-full" data-name="Full cost"><div class="inner">
  <p class="kick">Full cost</p>
  <h2 style="margin-top:10px;max-width:24ch">Every rupee counted, including electricity and HR time</h2>
  <div class="evg">
    <div class="card"><div class="rcpt" id="rcpt"></div><p class="small" id="rcptnote" style="margin-top:12px"></p></div>
    <div class="card dark" id="save"></div>
  </div>
</div></section>
"""

SLIDE_COMMUNITY = """
<section class="scene" data-name="Announcements and Community"><div class="inner">
  <p class="kick">Beyond answers</p>
  <h2 style="margin-top:10px;max-width:24ch">HR reaches everyone at once. Employees can always reach HR.</h2>
  <div class="three" id="comm"></div>
  <p class="sub" style="max-width:none">Every question sent to HR is counted, so the HR time ClaimSense saves, and the HR time it still needs, show up on the pilot page and in the cost receipt.</p>
</div></section>
"""

SLIDE_MARKET = """
<section class="scene" id="s-mkt" data-name="Market and revenue"><div class="inner">
  <p class="kick">Market and revenue</p>
  <h2 style="margin-top:10px">How the business works</h2>
  <div class="calc">
    <div class="card">
      <label class="f" for="mco">Companies we can sell to <span id="mcov"></span></label>
      <input type="range" id="mco" min="1000" max="50000" step="1000" value="10000">
      <label class="f" for="mem">Average employees per company <span id="memv"></span></label>
      <input type="range" id="mem" min="200" max="10000" step="100" value="1000">
      <label class="f" for="mpr">Price per employee per month <span id="mprv"></span></label>
      <input type="range" id="mpr" min="5" max="100" step="5" value="25">
      <label class="f" for="mcv">Conversations per employee per month <span id="mcvv"></span></label>
      <input type="range" id="mcv" min="1" max="20" step="1" value="4">
      <p class="small" style="margin-top:14px">Every input is a hypothesis to check with customers. Our cost per conversation comes from the test set (core receipt plus energy).</p>
    </div>
    <div class="outs" id="mouts"></div>
  </div>
</div></section>
"""

SLIDE_SCOPE = """
<section class="scene" data-name="Scope"><div class="inner">
  <p class="kick">Scope</p>
  <h2 style="margin-top:10px;max-width:24ch">What is built now, and what waits for a pilot</h2>
  <div class="three" id="scope"></div>
</div></section>
"""

CSS = """
/* v2 slides */
.evg{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(0,1fr);gap:18px;margin-top:clamp(22px,4vh,40px);align-items:start}
.evt .r,.rcpt .r{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 14px;padding:12px 0;border-bottom:1px solid var(--line)}
.evt .r:last-child,.rcpt .r:last-child{border:0}
.evt .r b,.rcpt .r b{font-variant-numeric:tabular-nums;font-weight:600;font-size:20px;text-align:right}
.evt .r span.n,.rcpt .r span.n{grid-column:1/-1;font-size:14px;color:var(--muted)}
.evt .r b.ok{color:var(--ok)}.evt .r b.mid{color:var(--warn)}.evt .r b.low{color:var(--bad)}
.rcpt .bar{grid-column:1/-1;height:8px;border-radius:99px;background:var(--card2);overflow:hidden}
.rcpt .bar i{display:block;height:100%;background:var(--brand);border-radius:99px}
.rcpt .r.tot{font-weight:600}
.dl{display:grid;gap:10px;margin-top:14px}
.dl div{background:var(--dark2);border-radius:16px;padding:12px 14px}
.dl b{display:block;font-size:26px;color:var(--lime);font-weight:600;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.dl span{font-size:14px;color:var(--darkmuted)}
.miss{margin:10px 0 0;padding-left:18px;color:#c9ccd2;font-size:15px}
.scopecol h3{display:flex;align-items:center;gap:10px}
.scopecol ul{margin:12px 0 0;padding-left:18px;color:var(--muted)}
.scopecol li{margin:6px 0}
.scopecol .tagx{font-size:13px;font-weight:600;padding:3px 10px;border-radius:99px;background:var(--oksoft);color:var(--ok)}
.scopecol .tagx.p2{background:var(--warnsoft);color:var(--warn)}.scopecol .tagx.p3{background:var(--card2);color:var(--muted)}
@media(max-width:820px){.evg{grid-template-columns:minmax(0,1fr)}}
"""

JS = r"""
/* ---------------- v2: measured numbers from the add-on runs ---------------- */
{
const X = __X__;
const pctX = (v, d = 0) => v === null || v === undefined ? "–" : (v * 100).toFixed(d) + "%";
const inrX = (v, d = 4) => v > 0 && v < Math.pow(10, -d) ? "under ₹" + Math.pow(10, -d).toFixed(d) : "₹" + Number(v).toLocaleString("en-IN", {minimumFractionDigits: d, maximumFractionDigits: d});
const cut = 1 - X.eval.at(-1).variable_cost_per_conversation / X.eval[0].variable_cost_per_conversation;
document.getElementById("cutpct").textContent = pctX(cut);
const lt = X.load && X.load.steps.filter((s) => s.errors === 0).sort((a, b) => b.users - a.users)[0];

/* Evidence */
const cls = (a) => a >= 0.95 ? "ok" : a >= 0.8 ? "mid" : "low";
document.getElementById("evt").innerHTML = X.sets.map((s) =>
  `<div class="r"><span><b style="font-size:17px;text-align:left">${esc(s.label)}</b></span><b class="${cls(s.accuracy)}">${pctX(s.accuracy, 1)}</b>
   <span class="n">${s.questions} questions in ${s.convs} conversations · ${esc(s.note)}</span></div>`).join("");
document.getElementById("evnote").textContent = X.mode === "mock"
  ? "Offline answer model (no paid AI calls): these scores test search, rules, cache and routing. The same sets run against Gemini with one command once an API key is added."
  : `Measured with the real Gemini model on ${X.generated}.`;
const C = X.cache;
document.getElementById("evside").innerHTML = `<p class="kick">Cache safety</p><h3 style="margin-top:8px">Saved answers never reach the wrong person</h3>
  <div class="dl"><div><b>${C.errors_introduced_by_cache} of ${C.cache_hits}</b><span>cached answers made wrong by the cache${C.wrong_cache_hits > C.errors_introduced_by_cache ? ` (${C.wrong_cache_hits - C.errors_introduced_by_cache} repeated an answer that was already wrong without it)` : ""}</span></div>
  <div><b>${C.cross_scope_leaks} of ${C.cross_scope_checks}</b><span>leaks when someone with another grade or city asks the same thing</span></div>
  <div><b>${C.stale_after_policy_change} of ${C.version_checks}</b><span>old answers found after a policy change</span></div></div>
  ${X.misses.length ? `<p class="kick" style="margin-top:18px">Fixing next</p><ul class="miss">${X.misses.map((m) => `<li>“${esc(m)}”</li>`).join("")}</ul>` : ""}`;

/* Full cost */
const K = X.cost, tot = K.total_full;
const lines = [["llm", "AI model"], ["embedding", "Embeddings"], ["vector_db", "Vector search"], ["rerank_cpu", "Retrieval and rerank"],
  ["ingestion_amortised", "Policy setup, shared"], ["infra_amortised", "Hosting, database, backups"], ["energy", "Electricity"], ["hr_support", "HR time for unanswered questions"]];
document.getElementById("rcpt").innerHTML = lines.map(([k, l]) =>
  `<div class="r"><span>${l}</span><b>${inrX(K[k], 4)}</b><div class="bar"><i style="width:${Math.max(0.6, 100 * K[k] / tot)}%"></i></div></div>`).join("")
  + `<div class="r tot"><span>Total per conversation</span><b>${inrX(tot, 4)}</b></div>`;
const A = X.assume;
document.getElementById("rcptnote").textContent = `Electricity: ${A.cpu_watts} W per busy processor at ₹${A.tariff_inr_per_kwh}/kWh (${(K.kwh * 1000).toFixed(4)} Wh a conversation). HR time: ${pctX(A.escalation_rate)} of unanswered questions go to HR, ${A.minutes_per_escalation} min each at ₹${A.hr_inr_per_hour}/h. Hosting split: ` +
  Object.entries(X.infra).map(([k, v]) => `${k} ₹${Math.round(v.inr_per_month).toLocaleString("en-IN")}`).join(", ") + " a month.";
document.getElementById("save").innerHTML = `<p class="kick">Against HR answering by hand</p><h3 style="margin-top:8px">${pctX(X.saving_share)} cheaper per conversation</h3>
  <div class="dl"><div><b>${inrX(X.hr_only, 2)}</b><span>HR answers by hand (${A.minutes_per_manual_answer} min a question at ₹${A.hr_inr_per_hour}/h)</span></div>
  <div><b>${inrX(tot, 2)}</b><span>ClaimSense, everything included</span></div>
  <div><b>${inrX(X.saving, 2)}</b><span>saved per conversation</span></div></div>
  <p class="small" style="margin-top:14px">The HR minutes are assumptions until a pilot measures them; the pilot page does that from real use.</p>`;

/* Community */
document.getElementById("comm").innerHTML = [
  [IC.inbox, "Announcements", "HR posts once to everyone, or only to some grades, city tiers or departments, and can ask people to acknowledge. HR sees who has read it."],
  [IC.ctx, "Community", "Open channels for employees and HR. Phone, PAN and bank numbers are removed before posting; HR can archive channels and remove messages, all audited."],
  [IC.ground, "Ask HR in one click", "When the assistant can't answer, the employee sends the question and the assistant's reply to a private HR desk. HR replies and marks it resolved."],
].map(([i, h, p]) => `<div class="pcard"><div class="ic">${svg(i)}</div><h3>${h}</h3><p>${esc(p)}</p></div>`).join("");

/* Market and revenue */
const ourCost = K.total_core + K.energy;
const fmt = (v) => v >= 1e7 ? "₹" + (v / 1e7).toLocaleString("en-IN", {maximumFractionDigits: 1}) + " crore" : v >= 1e5 ? "₹" + (v / 1e5).toLocaleString("en-IN", {maximumFractionDigits: 1}) + " lakh" : "₹" + Math.round(v).toLocaleString("en-IN");
function mkt() {
  const co = +$("#mco").value, em = +$("#mem").value, pr = +$("#mpr").value, cv = +$("#mcv").value;
  $("#mcov").textContent = co.toLocaleString("en-IN"); $("#memv").textContent = em.toLocaleString("en-IN");
  $("#mprv").textContent = "₹" + pr; $("#mcvv").textContent = cv;
  const perEmpCost = cv * ourCost, margin = 1 - perEmpCost / pr;
  $("#mouts").innerHTML = [["Market a year (companies × employees × price × 12)", fmt(co * em * pr * 12), ""],
    [`One ${em.toLocaleString("en-IN")}-person customer`, fmt(em * pr) + "/mo", "hl"],
    ["Our cost per employee per month", inrX(perEmpCost, 2), ""],
    ["Gross margin", pctX(margin, 1), ""],
    ["1% of the market", fmt(co * em * pr * 12 * 0.01) + "/yr", ""]]
    .map(([s, b, c]) => `<div class="o ${c}"><span class="small">${s}</span><b>${b}</b></div>`).join("");
}
["#mco", "#mem", "#mpr", "#mcv"].forEach((s) => $(s).oninput = mkt); mkt();

/* Scope */
document.getElementById("scope").innerHTML = [
  ["Now", "", "Built and tested", ["Policy answers with the clause, for the employee's grade and city", "Full cost receipt on every answer", "HR policy upload, review and one-click publish", "Announcements, Community and the HR desk", "Pilot results page for HR"]],
  ["Phase 2", "p2", "After a pilot", ["Check a claim against the policy before it is submitted", "Route claims to the right approver", "Needs real claims data from a pilot, so it is not in the tested scope"]],
  ["Later", "p3", "On request", ["Payroll and HRMS connections", "Teams and WhatsApp", "More languages"]],
].map(([h, c, t, li]) => `<div class="card scopecol"><h3>${h}<span class="tagx ${c}">${t}</span></h3><ul>${li.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>`).join("");

/* Scale: add-on load test */
if (X.load) {
  const rows = X.load.steps.map((s) => `${s.users} at once: ${s.rps.toFixed(0)}/s, slowest 5% ${(s.p95 / 1000).toFixed(1)} s, ${s.errors} errors`).join(" · ");
  document.getElementById("ltline").textContent = `Re-measured (${X.load.model === "mock" ? `offline model with ${X.load.mock_latency_ms} ms delay` : "real Gemini model"}, ${X.load.workers} process, ${X.load.generated}): ${rows}.`;
}

/* Title + close */
const st = [[pctX(X.eval.at(-1).accuracy, 1), `answers correct on ${X.core_questions} test questions, against ${pctX(X.eval[0].accuracy, 1)} for a basic chatbot`],
  ["−" + pctX(cut), "model and search cost per conversation"],
  lt ? ["0 errors", `with ${lt.users} people chatting at once`] : ["0 errors", "with 500 people chatting at once"]]
  .map(([b, s]) => `<div class="stat"><b>${b}</b><span>${s}</span></div>`).join("");
$("#stats").innerHTML = st; $("#stats2").innerHTML = st;
$("#method").textContent = `How the numbers were made: ${X.core_convs} test conversations (${X.core_questions} questions) on the sample policy library, replayed ${X.passes} times so repeat questions can use the cache, plus a held-out set, hard cases and a published Government of India travel policy. ` +
  (X.mode === "mock" ? "Answers came from the app's offline answer model, priced at the Gemini rates set in the app; " : "Answers came from the real Gemini model; ") +
  `full cost adds electricity and HR time with the assumptions shown on the cost slide. Generated ${X.generated}.`;
}
"""


def replace_once(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise SystemExit(f"Could not find a unique match for: {old[:70]}")
    return text.replace(old, new)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["mock", "gemini"])
    a = ap.parse_args(argv)
    mode = a.mode or ("gemini" if (HERE / "results" / "gemini" / "results.json").exists() else "mock")
    if not (HERE / "results" / mode / "results.json").exists():
        print(f"No results for {mode}. Run: python -m addons.eval_plus" + (" --real" if mode == "gemini" else ""))
        return 2
    x = data(mode)
    html = (DECK / "index.html").read_text(encoding="utf-8")

    html = replace_once(html, "</style>", CSS + "</style>")
    html = replace_once(html, "Five changes. Cost fell 93% and accuracy went up.",
                        'Five changes. Cost fell <span id="cutpct">93%</span> and accuracy went up.')
    html = replace_once(html, '<section class="scene" data-name="HR setup">',
                        SLIDES_AFTER_LADDER + '\n<section class="scene" data-name="HR setup">')
    html = replace_once(html, '<section class="scene" data-name="Safety">',
                        SLIDE_COMMUNITY + '\n<section class="scene" data-name="Safety">')
    html = replace_once(html, '<section class="scene" data-name="Scale">',
                        SLIDE_MARKET + '\n<section class="scene" data-name="Scale">')
    html = replace_once(html, '<section class="scene dark" data-name="Close">',
                        SLIDE_SCOPE + '\n<section class="scene dark" data-name="Close">')
    html = replace_once(html, '<div class="card" style="margin-top:14px"><h3>One paid service.',
                        '<p class="small" id="ltline" style="margin-top:12px"></p>\n  '
                        '<div class="card" style="margin-top:14px"><h3>One paid service.')
    # Use the new measured cost ladder everywhere the deck reads D.eval.
    html = re.sub(r'("eval":)\[.*?\]\};', lambda m: m.group(1) + json.dumps(x["eval"]) + "};", html, count=1, flags=re.S)
    html = replace_once(html, "\ngo(0);\n}\n</script>",
                        "\n" + JS.replace("__X__", json.dumps(x, ensure_ascii=False)) + "\ngo(0);\n}\n</script>")
    html = replace_once(html, "<title>ClaimSense pitch</title>", "<title>ClaimSense pitch (v2)</title>")
    out = DECK / "index-v2.html"
    out.write_text(html, encoding="utf-8")
    print(f"Wrote {out} from {mode} results ({len(re.findall(r'<section class=.scene', html))} slides)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
