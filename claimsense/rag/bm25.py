"""Okapi BM25 over clause text. Catches exact terms (per diem, Tier-1, 3AC) that dense search can miss."""
from __future__ import annotations

import math
from collections import Counter, defaultdict

import numpy as np

from .text import tokens


class BM25:
    def __init__(self, docs: list[str], k1: float = 1.4, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = [Counter(tokens(d)) for d in docs]
        self.lens = [sum(d.values()) for d in self.docs]
        self.avg = sum(self.lens) / max(1, len(self.lens))
        df = Counter()
        for d in self.docs:
            df.update(d.keys())
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        # postings: term -> (doc indexes, precomputed BM25 weight of the term in each doc)
        post: dict[str, tuple[list[int], list[float]]] = defaultdict(lambda: ([], []))
        for i, (d, ln) in enumerate(zip(self.docs, self.lens)):
            norm = self.k1 * (1 - self.b + self.b * ln / (self.avg or 1))
            for t, tf in d.items():
                post[t][0].append(i)
                post[t][1].append(self.idf[t] * tf * (self.k1 + 1) / (tf + norm))
        self.postings = {t: (np.asarray(ix, dtype=np.int32), np.asarray(w, dtype=np.float32)) for t, (ix, w) in post.items()}
        self.n = n

    def scores(self, query: str) -> list[float]:
        out = np.zeros(self.n, dtype=np.float32)
        for t in tokens(query):
            p = self.postings.get(t)
            if p is not None:
                np.add.at(out, p[0], p[1])
        return out.tolist()
