"""Embeddings. bge-small runs locally on CPU (no per-call fee). A hashing embedder is the zero-install fallback."""
from __future__ import annotations

from functools import lru_cache

import numpy as np


class HashEmbedder:
    """Character n-gram hashing. No model download, deterministic; good enough for dev and tests."""

    name = "hash-ngrams"
    dim = 1024

    def __init__(self):
        from sklearn.feature_extraction.text import HashingVectorizer

        self._char = HashingVectorizer(analyzer="char_wb", ngram_range=(3, 5), n_features=768,
                                       alternate_sign=False, norm="l2", lowercase=True)
        self._word = HashingVectorizer(analyzer="word", ngram_range=(1, 2), n_features=256,
                                       alternate_sign=False, norm="l2", lowercase=True,
                                       stop_words="english")

    def _embed(self, texts: list[str]) -> np.ndarray:
        a = self._char.transform(texts).toarray()
        b = self._word.transform(texts).toarray()
        v = np.hstack([a * 0.6, b * 0.8]).astype(np.float32)
        n = np.linalg.norm(v, axis=1, keepdims=True)
        n[n == 0] = 1
        return v / n

    def embed_docs(self, texts: list[str]) -> np.ndarray:
        return self._embed(texts)

    @lru_cache(maxsize=4096)                       # one embedder lives for the whole process; callers never modify it
    def embed_query(self, text: str) -> np.ndarray:
        return self._embed([text])[0]


class BGEEmbedder:
    name = "bge-small-en-v1.5"
    dim = 384
    _prefix = "Represent this sentence for searching relevant passages: "

    def __init__(self):
        from sentence_transformers import SentenceTransformer

        self._m = SentenceTransformer("BAAI/bge-small-en-v1.5", device="cpu")

    def embed_docs(self, texts: list[str]) -> np.ndarray:
        return np.asarray(self._m.encode(texts, normalize_embeddings=True, batch_size=32), dtype=np.float32)

    @lru_cache(maxsize=4096)
    def embed_query(self, text: str) -> np.ndarray:
        return np.asarray(self._m.encode([self._prefix + text], normalize_embeddings=True)[0], dtype=np.float32)


def get_embedder(kind: str = "auto"):
    if kind in ("auto", "bge"):
        try:
            return BGEEmbedder()
        except Exception:
            if kind == "bge":
                raise
    return HashEmbedder()
