"""Retrieval over one published knowledge-base version: hybrid dense + BM25, RRF fusion, rerank, amendments."""
from __future__ import annotations

import math
import time
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from ..kb.clause import Clause
from .bm25 import BM25
from .text import tokens


@dataclass
class Hit:
    clause: Clause
    score: float               # 0..1 after rerank (or dense cosine in basic mode)
    superseded_by: str | None = None


# Words that say what the employee wants ("will they pay / cover / reimburse it?") rather than what it is about.
INTENT = {"cover", "pay", "paid", "reimburs", "reimbursable", "claim", "eligible", "entitled", "expense", "expens"}


def term_weights(query: str, idf: dict[str, float] | None) -> dict[str, float]:
    """Weight each query word by how rare it is in the policy library, so "minibar" or "flight" count for more
    than "covered" or "claim". Words the library never uses get the average weight of the ones it does."""
    q = Counter(tokens(query))              # repeated words (the follow-up part) weigh more
    if not idf:
        return dict(q)
    seen = [idf[t] for t in q if t in idf]
    unseen = sum(seen) / len(seen) if seen else 1.0
    return {t: n * idf.get(t, unseen) * (0.35 if t in INTENT else 1.0) for t, n in q.items()}


class LexicalReranker:
    """Fallback reranker: rarity-weighted query-term coverage, clause title weighted higher. Local CPU, no fee."""

    name = "lexical"

    def score(self, query: str, clauses: list[Clause], idf: dict[str, float] | None = None) -> list[float]:
        w = term_weights(query, idf)
        total = sum(w.values())
        if not total:
            return [0.0] * len(clauses)
        out = []
        for c in clauses:
            title, body = _token_set(c.title), _token_set(c.body)
            cov = sum(x * (1.0 if t in title else 0.8 if t in body else 0.0) for t, x in w.items()) / total
            out.append(min(1.0, cov))
        return out


@lru_cache(maxsize=50_000)
def _token_set(text: str) -> frozenset:
    return frozenset(tokens(text))


class CrossEncoderReranker:
    name = "cross-encoder/ms-marco-MiniLM-L-6-v2"

    def __init__(self):
        from sentence_transformers import CrossEncoder

        self._m = CrossEncoder(self.name, device="cpu")

    def score(self, query: str, clauses: list[Clause], idf=None) -> list[float]:
        raw = self._m.predict([(query, c.text) for c in clauses])
        return [float(1 / (1 + np.exp(-x))) for x in raw]


def get_reranker(kind: str = "auto"):
    if kind in ("auto", "cross"):
        try:
            return CrossEncoderReranker()
        except Exception:
            if kind == "cross":
                raise
    return LexicalReranker()


class PolicyIndex:
    """Immutable once built. A new publish builds a new index and swaps it in atomically."""

    def __init__(self, clauses: list[Clause], embedder, store, reranker, settings):
        self.clauses = clauses
        self.by_id = {c.id: c for c in clauses}
        self.embedder, self.store, self.reranker, self.s = embedder, store, reranker, settings
        self.bm25: BM25 | None = None
        self.idf: dict[str, float] = {}
        self._amends: dict[str, list[Clause]] = {}

    def build(self, version: str) -> dict:
        t0 = time.perf_counter()
        if self.clauses:
            vecs = self.embedder.embed_docs([c.text for c in self.clauses])
            if self.store.prepare(version, vecs.shape[1]):
                self.store.upsert([c.id for c in self.clauses], vecs,
                                  [{"grades": c.grades, "tiers": c.tiers, "policy": c.policy} for c in self.clauses])
        self.bm25 = BM25([c.text for c in self.clauses])
        df = Counter(t for c in self.clauses for t in _token_set(c.text))
        n = len(self.clauses)
        self.idf = {t: math.log(1 + (n + 1) / (d + 0.5)) for t, d in df.items()}
        for c in self.clauses:
            for target in c.supersedes:
                self._amends.setdefault(target, []).append(c)
        secs = time.perf_counter() - t0
        cost = secs * self.s.cpu_inr_per_sec + len(self.clauses) * self.s.vector_inr_per_op
        return {"seconds": round(secs, 3), "cost_inr": cost}

    # ---------- retrieval ----------
    def _bm25_top(self, query: str, k: int, grade, tier) -> list[tuple[str, float]]:
        sc = self.bm25.scores(query)
        pairs = [(c.id, s) for c, s in zip(self.clauses, sc) if s > 0 and c.matches(grade, tier)]
        return sorted(pairs, key=lambda x: -x[1])[:k]

    def retrieve(self, query: str, qvec: np.ndarray, grade, tier, tuned: bool, meter) -> list[Hit]:
        if not self.clauses:
            return []
        if not tuned:
            # Basic RAG: dense only, top 8, everything goes to the model.
            dense = self.store.search(qvec, 8, None, tier)
            meter.vector_ops += 1
            hits = [Hit(self.by_id[i], s) for i, s in dense if i in self.by_id]
        else:
            # City tier is a hard filter. Grade is not: a clause the employee is NOT eligible for
            # still has to be found, so the answer can say so.
            dense = self.store.search(qvec, 20, None, tier)
            meter.vector_ops += 1
            t0 = time.perf_counter()
            sparse = self._bm25_top(query, 20, None, tier)
            fused: dict[str, float] = {}
            for ranked in (dense, sparse):
                for r, (cid, _) in enumerate(ranked):
                    if cid in self.by_id:
                        fused[cid] = fused.get(cid, 0.0) + 1.0 / (60 + r)
            cand = [self.by_id[c] for c, _ in sorted(fused.items(), key=lambda x: -x[1])[:12]]
            scores = self.reranker.score(query, cand, idf=self.idf) if cand else []
            meter.cpu_seconds += time.perf_counter() - t0
            ranked = sorted(zip(cand, scores), key=lambda x: -x[1])
            top = ranked[0][1] if ranked else 0
            hits = [Hit(c, s) for c, s in ranked[:3] if s >= max(0.3, top * 0.6)]
        return self._apply_amendments(hits, grade, tier, drop_superseded=tuned)

    def _apply_amendments(self, hits: list[Hit], grade, tier, drop_superseded: bool) -> list[Hit]:
        """Swap in amendments that apply to this employee. An amendment inherits the rank of the clause it
        replaces: if "taxi to a client" best matches TRV-1.1, its Tier-1 amendment must come first too."""
        best: dict[str, Hit] = {}

        def add(h: Hit) -> None:
            cur = best.get(h.clause.id)
            if cur is None:
                best[h.clause.id] = h
            elif h.score > cur.score:
                cur.score = h.score

        for h in hits:
            amend = next((c for c in self._amends.get(h.clause.id, []) if c.matches(grade, tier)), None)
            if amend is not None:
                add(Hit(amend, h.score))
                h.superseded_by = amend.id
                if drop_superseded:
                    continue
            if h.clause.supersedes and not h.clause.matches(grade, tier):
                continue
            add(h)
        out = list(best.values())
        if drop_superseded:
            out.sort(key=lambda h: -h.score)
        # keep amendments ahead of the clause they replace
        return sorted(out, key=lambda h: (h.superseded_by is not None,))

    def coverage(self, query: str, hits: list[Hit]) -> float:
        """Share of the question's content words found in the retrieved clauses (used to refuse off-policy asks)."""
        w = term_weights(query, self.idf)
        total = sum(w.values())
        if not total or not hits:
            return 0.0
        words = set()
        for h in hits:
            words |= _token_set(h.clause.text)
        return sum(x for t, x in w.items() if t in words) / total
