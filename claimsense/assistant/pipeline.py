"""The ClaimSense turn pipeline.

message → context builder → cache → hybrid retrieval → rerank → refuse? → clarify? → router → LLM
        → grounding check (escalate or fall back) → cache store → cost ledger
"""
from __future__ import annotations

import logging
import re
import time
import uuid

from ..config import Levers, Settings
from .. import guard
from ..costs import Ledger, Meter
from ..tokens import TokenLimits, reached
from ..kb.annotate import scan_injection
from ..kb.knowledge import KnowledgeBase
from ..pii import strip_masks
from ..rag.text import est_tokens, search_wording
from . import grounding, prompts, rules, trip
from .dialogue import clarify_text, is_followup, missing_details, standalone
from .llm import CircuitBreaker, MockLLM, paid_for
from .router import route
from .quota import QuotaExceeded
from .state import Flights, SemanticCache, Sessions, clause_scope, fingerprint, for_everyone

log = logging.getLogger("claimsense.assistant")

FALLBACK = "I couldn't confirm this from the policy documents. Please raise it with the HR team."
REFUSE = ("I couldn't find this in the HR policies I have. Please check with the HR team, "
          "or ask about travel, expenses, reimbursements, leave or benefits.")
NO_KB = "The HR policy library has not been published yet. Please check back once HR has uploaded the policies."
BLOCKED = ("I can only answer questions about the HR policies, and I can't change how I work. "
           "Please ask about a limit, a claim or a policy.")
ONLY_PII = ("I removed the personal details from your message and there was no question left to answer. "
            "Please ask again without phone, PAN, bank or card numbers.")


SEARCH = 2          # raise this when the search changes, so answers found the old way are not reused

GREETING_PREFIX = re.compile(
    r"^(?:hi+|hello+|hey+|good morning|good afternoon|good evening)\b"
    r"(?:\s+(?:there|claimsense|team|assistant)\b)?[\s,.!?:;\-–—👋]*",
    re.IGNORECASE,
)
WELCOME = ("Hello! I can help you check your company’s HR policies. "
           "What would you like to know? For example, “What’s my hotel limit in Pune?”")


class Assistant:
    def __init__(self, settings: Settings, kb: KnowledgeBase, ledger: Ledger, llm, kv):
        self.s, self.kb, self.ledger, self.llm = settings, kb, ledger, llm
        self.cache = SemanticCache(kv, settings.cache_threshold, embedder=getattr(kb.embedder, "name", ""),
                                   db=ledger.db if settings.cache_backend == "memory" else None)
        self.sessions = Sessions(ledger.db)
        self.breaker = CircuitBreaker()
        self.flights = Flights()
        self.extractive = MockLLM()          # zero-cost, grounded answers when the model is unavailable
        self.metrics = None                  # observability.Metrics, set by Services
        self.budget = None                   # budget.Budget: no model calls once the month's budget is used
        self.tokens = TokenLimits(settings, ledger.db)      # no model calls once the day's tokens are used
        self.rollout = None                  # rollout.Rollout: a candidate model being tried on live traffic

    def chat(self, conv_id: str | None, message: str, profile: dict | None = None,
             levers: Levers = Levers(), run: str = "live", user_id: int | None = None, db=None,
             prewarm: bool = False, progress=None, on_clause=None) -> dict:
        """One turn. `prewarm=True` (cache warmer): fill the live cache, log the cost under run "prewarm",
        and keep no conversation memory. `progress(stage)` is called as the turn moves on ("searching",
        "writing", "checking"), so the chat can show where it is while the employee waits. `on_clause(clause)` gets
        the best matching policy clause just before a model is called: something true to read in the meantime."""
        step = progress or (lambda _stage: None)
        t0 = time.perf_counter()
        shown = message                       # what the cost log shows HR, masks included ("[phone removed]")
        message = strip_masks(message)        # mask words like "phone" must not steer retrieval
        snap = self.kb.current()              # one consistent knowledge-base version for the whole turn
        params = snap.params
        conv_id = conv_id or uuid.uuid4().hex[:16]
        state = self.sessions.get(conv_id)
        if profile:
            state["profile"].update({k: v for k, v in profile.items() if v})
        state["turn"] += 1
        meter = Meter()
        prof = state["profile"]
        ctx = dict(shown=shown, db=db, conv_id=conv_id, state=state, run=run, t0=t0, meter=meter, message=message, snap=snap,
                   user_id=user_id, prewarm=prewarm)

        if not message:
            return self._finish(ctx, message, "refuse", ONLY_PII, [], "none", "only personal details")
        if scan_injection(message):
            # Guardrail: attempts to re-instruct the assistant stop here, before any model call (no cost, no risk).
            return self._finish(ctx, message, "refuse", BLOCKED, [], "none", "guardrail: instruction override blocked")

        # 1. Answer to our clarifying question? Pick the details out and resume the original question.
        question = GREETING_PREFIX.sub("", message.strip(), count=1)
        if not question:
            reply = ("Hello again! Please send the details I asked for so I can check your earlier question."
                     if state.get("pending_q") else WELCOME)
            return self._finish(ctx, message, "clarify", reply, [], "none", "built-in greeting")
        if not snap.clauses:
            return self._finish(ctx, message, "refuse", NO_KB, [], "none", "knowledge base empty")
        followup = False
        if state.get("pending_q"):
            prof["city"] = params.find_city(message) or prof.get("city")
            prof["grade"] = params.find_grade(message) or prof.get("grade")
            question, state["pending_q"] = state["pending_q"], None
        else:
            followup = is_followup(question, state.get("last_q"))
        full_q = standalone(question, state) if followup else question
        retrieval_q = f"{question} {question} {state['last_q']}" if followup else question
        if levers.retrieval and rules.ASKS_LIMIT.search(retrieval_q):
            retrieval_q = rules.without_city(retrieval_q, params, snap.clauses)
        retrieval_q = search_wording(retrieval_q)

        grade = params.find_grade(full_q) or prof.get("grade")
        if grade and grade not in params.grades:
            grade = params.canonical_grade(grade)
        city = params.find_city(question) or prof.get("city")
        tier = params.tier_of(city)
        # Domestic or international trip? Steers search to the right travel clause, and keeps cached answers apart.
        scope_trip = trip.trip_scope(full_q, params)

        # 2. Semantic cache, scoped to knowledge-base version + grade + tier.
        te = time.perf_counter()
        qvec = snap.index.embedder.embed_query(full_q)
        meter.embed_seconds += time.perf_counter() - te
        scope = f"{run}:" + SemanticCache.scope(snap.version, grade, tier) + f":s{SEARCH}" + (f":{scope_trip}" if scope_trip else "")
        if self.kb.cache_epoch:                          # HR found a wrong answer: everything cached before is stale
            scope += f":e{self.kb.cache_epoch}"
        if levers.cache:
            tc = time.perf_counter()
            hit, sim = self._cache_lookup(scope, qvec, full_q)
            meter.cpu_seconds += time.perf_counter() - tc
            if hit:
                p = hit["p"]
                return self._finish(ctx, full_q, "answer", p["answer"], p["citations"], "cache",
                                    f"cache hit ({sim:.2f})", cache_hit=True, grounded=True,
                                    root=question if not followup else None)

        # 3. Retrieval (dense only in basic mode; hybrid + rerank + top-3 when tuned).
        step("searching")
        hits = snap.index.retrieve(retrieval_q + trip.hint(scope_trip), qvec, grade, tier, levers.retrieval, meter)
        # A domestic city can trigger a travel hint even when the answer is a
        # general nightly cap. Retry the employee's terms if the hint hid all hits.
        if not hits and scope_trip == "domestic" and levers.retrieval:
            hits = snap.index.retrieve(retrieval_q, qvec, grade, tier, True, meter)
        if not hits or snap.index.coverage(retrieval_q, hits) < self.s.refuse_below:
            return self._finish(ctx, full_q, "refuse", REFUSE, [], "none", "not in policy", grounded=True, hits=hits)

        # 4. Does the answer depend on a detail we do not have? Ask once, without a model call.
        missing = missing_details(hits, grade, tier)
        if missing:
            state["pending_q"] = full_q if followup else question
            return self._finish(ctx, full_q, "clarify", clarify_text(missing, params), [], "none",
                                "needs " + " and ".join(missing), hits=hits)

        # 5. Plain limit lookup with exactly one answer for this employee? Read it from the limits table (no model).
        if levers.rules:
            focus_q = question if followup else full_q
            if followup and rules.only_changes_city(question, params):
                focus_q = state["last_q"]
            ruled = rules.answer(focus_q, hits, snap.limits, grade, tier, params)
            if ruled:
                text, cid, why = ruled
                if grounding.check(text, [cid], hits, params)[0]:
                    if levers.cache:
                        self._cache_store(scope, qvec, full_q, {"answer": text, "citations": [cid]}, db)
                    return self._finish(ctx, full_q, "answer", text, [cid], "rules", why, grounded=True, hits=hits,
                                        root=question if not followup else None, used={"grade": grade, "tier": tier})

        # 6. Has anyone been answered from these very clauses? If they say the same to everybody, the answer is shared by
        # all grades and cities; otherwise by the same grade and tier. Either way it outlives a publish that leaves them alone.
        everyone = levers.cache and not followup and for_everyone(hits, params)
        shared = None
        if levers.cache:
            shared = f"{run}:{clause_scope(hits, 'all' if everyone else f'{grade}:{tier}')}:e{self.kb.cache_epoch}"
            told = self._recall(ctx, shared, full_q, hits, root=question if not followup else None)
            if told:
                return told

        # 7. Route, generate, check grounding; escalate once, then fall back.
        focus = question if followup else full_q     # what the employee is asking about right now
        model, reason = route(focus, hits, self.s, levers)
        if self.s.gemini_saver:
            model, reason = self.s.model_lite, "Gemini saver: one Lite attempt"
        # The cap covers everything employees ask. Untrimmed evaluation and console runs stay whole: they show what the
        # basic prompt costs.
        cap = self.s.prompt_max_tokens if levers.trimming or run == "live" else 0
        system, user, sent = prompts.fit(full_q, hits, {**prof, "grade": grade, "city": city}, tier, state,
                                         levers.trimming, params, everyone=everyone, max_tokens=cap)
        gen = dict(question=focus, hits=sent, grade=None if everyone else grade, tier=None if everyone else tier, params=params)
        if on_clause:
            on_clause(self._best_clause(gen, snap))
        asker = ("prewarm" if prewarm else run, user_id)
        step("writing")
        trial = conv_id if run == "live" and not prewarm else None     # candidate models see live conversations only
        with self.flights.join(f"{shared}|{fingerprint(full_q)}" if levers.cache else None) as answered:
            if answered:                                 # a colleague asked exactly this a moment ago
                told = self._recall(ctx, shared, full_q, hits, root=question if not followup else None,
                                    why="asked at the same moment")
                if told:
                    return told
            res, model, reason = self._generate(system, user, model, reason, gen, asker, trial)
            meter.calls += res.calls
            step("checking")
            ok, why = grounding.check(res.answer, res.citations, sent, params)
            if not ok and self.s.gemini_saver and model != "extractive":
                res = self.extractive.generate(system, user, "extractive", **gen)
                model, reason = "extractive", f"{reason}; grounding failed ({why}), quoted the clause"
                ok, why = grounding.check(res.answer, res.citations, sent, params)
            elif not ok and model not in (self.s.model_strong, "extractive"):
                model, reason = self.s.model_strong, f"{reason}; escalated ({why})"
                res, model, reason = self._generate(system, user, model, reason, gen, asker, trial, switch=False)
                meter.calls += res.calls
                ok, why = grounding.check(res.answer, res.citations, sent, params)
            if not ok:
                return self._finish(ctx, full_q, "fallback", FALLBACK, [], model, f"{reason}; {why}", grounded=False,
                                    hits=hits)
            if model != "extractive" and guard.leaked(res.answer, system):
                # Last line of the guard: a reply that repeats its instructions or took orders is never shown or cached.
                return self._finish(ctx, full_q, "fallback", FALLBACK, [], model,
                                    f"{reason}; guardrail: reply withheld", grounded=False, hits=hits)

            if trial and self.rollout is not None and model != "extractive" and self.rollout.picks("shadow", trial):
                self.rollout.shadow(system, user, model, gen, res.citations)
            # A quoted clause is a stand-in while the model is unavailable: do not keep serving it after recovery.
            if levers.cache and model != "extractive":
                self._cache_store(scope, qvec, full_q, {"answer": res.answer, "citations": res.citations}, db, shared)
            return self._finish(ctx, full_q, "answer", res.answer, res.citations, model, reason, grounded=True,
                                hits=hits, root=question if not followup else None, used={"grade": grade, "tier": tier})

    # ------------------------------------------------------------------
    def _cache_lookup(self, scope, qvec, question):
        """The cache only saves money; if it is unreachable the turn goes on as a miss."""
        try:
            return self.cache.lookup(scope, qvec, question)
        except Exception as e:  # noqa: BLE001
            log.warning("Semantic cache unavailable (%s); treating as a miss", type(e).__name__)
            return None, 0.0

    def _recall(self, ctx, shared, question, hits, root, why="same clauses") -> dict | None:
        """Finish the turn with an answer already written from these clauses, checked against them once more."""
        try:
            p = self.cache.recall(shared, question)
        except Exception as e:  # noqa: BLE001
            log.warning("Semantic cache unavailable (%s); treating as a miss", type(e).__name__)
            return None
        if not p or not grounding.check(p["answer"], p["citations"], hits, ctx["snap"].params)[0]:
            return None
        return self._finish(ctx, question, "answer", p["answer"], p["citations"], "cache", f"cache hit, {why}",
                            cache_hit=True, grounded=True, hits=hits, root=root)

    def _best_clause(self, gen, snap) -> dict:
        """The published clause that fits the question best, picked by the same free matcher that quotes clauses when
        no model is available. It is shown as policy text, not as the answer."""
        c = snap.by_id[self.extractive.generate("", "", "extractive", **gen).citations[0]]
        return {"id": c.id, "title": c.title, "document": c.document_title, "text": c.body}

    def _cache_store(self, scope, qvec, question, payload, db=None, shared=None):
        try:
            self.cache.store(scope, qvec, question, payload, db, shared)
        except Exception as e:  # noqa: BLE001
            log.warning("Semantic cache unavailable (%s); answer not cached", type(e).__name__)

    def _generate(self, system, user, model, reason, gen, asker, trial=None, switch=True):
        """Call the model. If it is unavailable (outage, quota, timeout, or the circuit breaker is open), answer
        straight from the best retrieved clause instead of failing: grounded, cited, and free."""
        spent: list = []                                 # a rejected candidate answer is still paid for
        why, size = "model unavailable", est_tokens(system + user)
        if self.budget is not None and not self.budget.allows_model():
            why = "monthly AI budget used"
        elif limit := self.tokens.take(*asker, size):    # from here on `size` is reserved, until settle()
            why = limit
        elif trial and self.rollout is not None and self.rollout.picks("canary", trial):
            res = None
            try:
                res, usable = self.rollout.canary(system, user, model, gen)
            finally:
                spent = res.calls if res else []
                self.tokens.settle(*asker, size, spent)
            if usable:
                return res, model, f"{reason}; canary model {res.model}"
            why = self.tokens.take(*asker, size) or why
        if why == "model unavailable" and not self.breaker.allow():
            self.tokens.settle(*asker, size, [])
        elif why == "model unavailable":
            try:
                res = self._ask(asker, size, system, user, model, gen)
                self.breaker.success()
                res.calls = spent + res.calls
                via = getattr(res, "provider", None)
                if via and via != self.s.llm_provider:
                    reason = f"{reason}; answered by backup provider {via}"
                else:
                    reason = f"{reason}; answered by provider {via or self.s.llm_provider}"
                return res, model, reason
            except QuotaExceeded as e:                   # quotas are per model, so the other one may have room
                log.warning("%s", e)
                spent = spent + paid_for(e, model)
                other = self.s.model_lite if model == self.s.model_strong else self.s.model_strong
                if switch and other != model and not self.s.gemini_saver:
                    res, used, reason = self._generate(system, user, other, f"{reason}; {model} over quota", gen, asker, switch=False)
                    res.calls = spent + res.calls
                    return res, used, reason
                why = "model quota used up"
            except Exception as e:  # noqa: BLE001  (any other provider failure degrades the same way)
                self.breaker.failure()
                spent = spent + paid_for(e, model)
                log.warning("LLM call failed (%s); answering from the clause directly", type(e).__name__)
        res = self.extractive.generate(system, user, "extractive", **gen)
        res.calls = spent                                # only failed calls were paid for: this text is free
        return res, "extractive", f"{reason}; {why}, quoted the clause"

    def _ask(self, asker, size, system, user, model, gen):
        """One model call, its tokens counted towards the day's limits the moment it returns or fails."""
        calls: list = []
        try:
            res = self.llm.generate(system, user, model, **gen)
            calls = res.calls
            return res
        except Exception as e:
            calls = paid_for(e, model)
            raise
        finally:
            self.tokens.settle(*asker, size, calls)

    # ------------------------------------------------------------------
    def _finish(self, ctx, full_q, outcome, answer, citations, model, reason, cache_hit=False, grounded=True,
                hits=None, root=None, used=None) -> dict:
        state, meter, snap, message = ctx["state"], ctx["meter"], ctx["snap"], ctx["message"]
        if root:
            state["last_q"] = root
        if outcome != "clarify":
            state["history"].append([message, answer])
            state["history"] = state["history"][-12:]
            state["summary"] = f"Employee last asked: {full_q[:200]}" + (f" (answered from {', '.join(citations)})"
                                                                           if citations else "")
        if not ctx.get("prewarm"):
            self.sessions.save(ctx["conv_id"], state, db=ctx["db"])
        cost = meter.price(self.s, snap.ingest_cost_inr)
        latency = (time.perf_counter() - ctx["t0"]) * 1000
        pt = sum(c["in"] for c in meter.calls)
        ot = sum(c["out"] for c in meter.calls)
        self.ledger.record("prewarm" if ctx.get("prewarm") else ctx["run"], ctx["conv_id"], state["turn"], {
            "question": ctx.get("shown") or message, "standalone": full_q, "outcome": outcome, "model": model, "route_reason": reason,
            "cache_hit": cache_hit, "grounded": grounded, "prompt_tokens": pt, "output_tokens": ot,
            "llm_calls": len(meter.calls), "latency_ms": latency}, cost, user_id=ctx["user_id"],
            kb_version=snap.version, db=ctx["db"])
        by_id = snap.by_id
        prof = state["profile"]
        tier = snap.params.tier_of(prof.get("city"))
        result = {
            "conv_id": ctx["conv_id"], "type": outcome, "answer": answer,
            "citations": [{"id": c, "title": by_id[c].title, "policy": by_id[c].policy,
                           "document": by_id[c].document_title} for c in citations if c in by_id],
            "model": model, "route_reason": reason, "cache_hit": cache_hit, "grounded": grounded,
            "tokens": {"prompt": pt, "output": ot, "calls": len(meter.calls)},
            "cost_inr": {**{k: round(v, 6) for k, v in cost.items()}, "total": round(sum(cost.values()), 6)},
            "limit_reached": reached(reason),            # person | company | None: a day's token limit kept the model out
            "latency_ms": round(latency, 1), "standalone": full_q, "kb_version": snap.version,
            "profile": {**prof, "tier": snap.params.tier_label(tier) if tier else None},
            "retrieved": [{"id": h.clause.id, "score": round(h.score, 3), "superseded_by": h.superseded_by}
                          for h in (hits or [])],
        }
        if self.metrics is not None:
            self.metrics.chat_turn(result, self.s, "prewarm" if ctx.get("prewarm") else ctx["run"])
        return result
