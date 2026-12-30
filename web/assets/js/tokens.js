// Token limits, on the Cost optimisation page: today's use, and a month of tokens used and avoided. Totals only.
import { api, clear, errorBox, h, loader, num, pct } from "./core.js";

const people = (n) => n === 0 ? "Nobody has reached it today." : n === 1 ? "1 person has reached it today." : `${num(n)} people have reached it today.`;

function company(t) {
  if (!t.company_limit) return `${num(t.company_used)} used. No daily limit is set.`;
  return `${num(t.company_used)} of ${num(t.company_limit)} used (${pct(t.company_used / t.company_limit)})`;
}

function howEstimated(p) {
  if (p.tokens_avoided === null) return "There is no estimate of tokens avoided yet, because no AI model has written an answer in this period.";
  const by = p.free_by;
  return `Tokens avoided is an estimate: ${num(p.free_answers)} answers without an AI call × ${num(p.avg_tokens_per_model_answer)} tokens, `
    + `the average for the ${num(p.model_answers)} answers a model wrote in the same period. Of the answers without a call, `
    + `${num(by.saved)} were saved answers, ${num(by.rules)} came from the limits table and ${num(by.quoted)} quoted the policy text. `
    + "Refusals, greetings and questions back to the employee are not counted.";
}

function details(r) {
  const p = r.period;
  return [
    h("p", { class: "small muted" }, "A token is a small piece of text, about four characters. When a daily limit is reached, no AI model is called until midnight in India. Employees still get saved answers, their limits and quoted policy text."),
    h("dl", { class: "kv" }, Object.entries({
      "Company, today": company(r.today),
      "Each person": r.today.person_limit ? `${num(r.today.person_limit)} a day. ${people(r.today.people_at_limit)}` : "No daily limit is set.",
      "Longest prompt": r.prompt_limit ? `About ${num(r.prompt_limit)} tokens. A longer one is shortened before it is sent.` : "No limit is set.",
      [`Chat, last ${p.days} days`]: `${num(p.turns)} messages, ${num(p.turns_without_model)} of them with no AI call`,
      "Tokens used in chat": num(p.tokens_used),
      "Tokens avoided": p.tokens_avoided === null ? "Not known yet" : `About ${num(p.tokens_avoided)}`,
    }).map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])),
    h("p", { class: "small muted" }, howEstimated(p)),
    r.estimated ? h("p", { class: "small muted" }, "The offline mock model is on, so new token counts are estimated from the length of the text.") : null,
  ];
}

export function mountTokenLimits(page) {
  const body = h("div", { class: "card-b stack" }, loader());
  page.append(h("div", { class: "card" }, h("div", { class: "card-h" }, h("h2", {}, "Token limits")), body));
  api.get("/api/admin/tokens").then((r) => clear(body).append(...details(r).filter(Boolean)), (e) => errorBox(body, e.message));
}
