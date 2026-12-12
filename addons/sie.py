"""SIE (Superlinked Inference Engine) for search: embeddings and reranking from an SIE server (add-on).

The core app is not changed. When SIE_URL is set, `install()` swaps in SIE-backed versions of the embedder and
reranker before the app builds its services; without SIE_URL nothing happens and the built-in search is used.

    SIE_URL            https://<you>-claimsense-sie.hf.space   (or http://localhost:8080, or https://api.superlinked.com)
    SIE_API_KEY        optional. Sent as "Authorization: Bearer ...": a Hugging Face token for a private Space,
                       or an sk-sie-... key for Superlinked's managed cloud
    SIE_EMBED_MODEL    default sentence-transformers/all-MiniLM-L6-v2   (none = keep the built-in embedder)
    SIE_RERANK_MODEL   default cross-encoder/ms-marco-MiniLM-L-6-v2     (none = keep the built-in reranker)
    SIE_TIMEOUT        seconds per search call, default 8
    SIE_WAIT           seconds to wait for a sleeping server when policies are indexed, default 180

SIE API used (https://superlinked.com/docs/reference/api/), JSON via "Accept: application/json":
    GET  /readyz
    POST /v1/encode/<model>   {"items": [{"text": ...}]}               -> {"items": [{"dense": {"values": [...]}}]}
    POST /v1/score/<model>    {"query": {"text": ...}, "items": [...]} -> {"scores": [{"item_id", "score", "rank"}]}

Never breaks the app:
  * Indexing (startup, publish): waits up to SIE_WAIT for a sleeping server. If SIE still does not answer, that
    index uses the built-in embedder, and so do its questions, so vectors always match. The next publish or
    restart tries SIE again.
  * A question while SIE is unreachable: the vector half of hybrid search is skipped for that question (keyword
    search still runs) and the built-in reranker scores the candidates. After a failure SIE is left alone for
    30 seconds so employees don't wait on timeouts.
"""
from __future__ import annotations

import logging
import math
import os
import time

import httpx
import numpy as np

log = logging.getLogger("claimsense.addons.sie")

DEFAULT_EMBED = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_RERANK = "cross-encoder/ms-marco-MiniLM-L-6-v2"
COOLDOWN = 30.0


class SIEError(RuntimeError):
    pass


class SIEClient:
    """Minimal JSON client for an SIE server. `http` can be any httpx.Client (tests pass a TestClient)."""

    def __init__(self, url: str, api_key: str = "", timeout: float = 8.0, http: httpx.Client | None = None):
        self.url = url.rstrip("/")
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self.http = http or httpx.Client(timeout=httpx.Timeout(timeout, connect=min(timeout, 5.0)))
        self.headers = headers
        self.timeout = timeout
        self.down_until = 0.0

    def _post(self, path: str, body: dict, timeout: float | None = None) -> dict:
        try:
            r = self.http.post(self.url + path, json=body, headers=self.headers, timeout=timeout or self.timeout)
        except httpx.HTTPError as e:
            raise SIEError(f"{type(e).__name__}") from e
        if r.status_code != 200:
            raise SIEError(f"HTTP {r.status_code} {r.text[:200]}")
        try:
            return r.json()
        except ValueError as e:
            raise SIEError("response was not JSON") from e

    def ready(self, timeout: float = 5.0) -> bool:
        try:
            r = self.http.get(self.url + "/readyz", headers=self.headers, timeout=timeout)
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    def encode(self, model: str, texts: list[str], timeout: float | None = None) -> np.ndarray:
        data = self._post(f"/v1/encode/{model}", {"items": [{"text": t} for t in texts]}, timeout)
        try:
            vecs = [it["dense"]["values"] for it in data["items"]]
        except (KeyError, TypeError) as e:
            raise SIEError(f"unexpected encode response: {str(data)[:200]}") from e
        if len(vecs) != len(texts):
            raise SIEError(f"asked for {len(texts)} vectors, got {len(vecs)}")
        return np.asarray(vecs, dtype=np.float32)

    def score(self, model: str, query: str, texts: list[str], timeout: float | None = None) -> list[float]:
        body = {"query": {"text": query}, "items": [{"id": str(i), "text": t} for i, t in enumerate(texts)]}
        data = self._post(f"/v1/score/{model}", body, timeout)
        try:
            by_id = {str(s["item_id"]): float(s["score"]) for s in data["scores"]}
            return [by_id[str(i)] for i in range(len(texts))]
        except (KeyError, TypeError, ValueError) as e:
            raise SIEError(f"unexpected score response: {str(data)[:200]}") from e

    # one shared "is it down?" flag, so a sleeping server costs at most one timeout per COOLDOWN
    def available(self) -> bool:
        return time.monotonic() >= self.down_until

    def mark_down(self, why: str) -> None:
        if self.available():
            log.warning("SIE unreachable (%s); using built-in search for %ds", why, int(COOLDOWN))
        self.down_until = time.monotonic() + COOLDOWN


def _normalise(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    n[n == 0] = 1
    return (v / n).astype(np.float32)


class SIEEmbedder:
    """Dense embeddings from SIE, with the built-in hashing embedder as the fallback."""

    def __init__(self, client: SIEClient, model: str, wait: float = 180.0, batch: int = 32):
        from claimsense.rag.embed import HashEmbedder

        self.client, self.model, self.wait, self.batch = client, model, wait, batch
        self.local = HashEmbedder()
        self.mode = "pending"      # what the current index was built with: "sie" or "local" ("pending" = none yet)
        self.dim = None
        self.stats = {"sie_calls": 0, "fallbacks": 0}

    @property
    def name(self) -> str:
        if self.mode == "local":
            return f"{self.local.name} (SIE unreachable)"
        return f"sie:{self.model}"

    def _encode(self, texts: list[str], timeout: float | None = None) -> np.ndarray:
        out = [self.client.encode(self.model, texts[i:i + self.batch], timeout) for i in range(0, len(texts), self.batch)]
        self.stats["sie_calls"] += len(out)
        return _normalise(np.vstack(out))

    def embed_docs(self, texts: list[str]) -> np.ndarray:
        deadline = time.monotonic() + self.wait
        delay, last = 3.0, ""
        while True:
            try:
                vecs = self._encode(texts, timeout=max(self.client.timeout, 60.0))
                self.mode, self.dim = "sie", vecs.shape[1]
                self.client.down_until = 0.0
                return vecs
            except SIEError as e:
                last = str(e)
            if time.monotonic() + delay > deadline:
                break
            log.info("SIE not ready for indexing (%s); retrying in %.0fs", last, delay)
            time.sleep(delay)
            delay = min(delay * 1.6, 20.0)
        log.warning("SIE did not answer within %ds (%s); this index uses the built-in embedder", int(self.wait), last)
        self.mode = "local"
        self.stats["fallbacks"] += 1
        return self.local.embed_docs(texts)

    def embed_query(self, text: str) -> np.ndarray:
        if self.mode != "sie":
            return self.local.embed_query(text)
        if self.client.available():
            try:
                return self._encode([text])[0]
            except SIEError as e:
                self.client.mark_down(str(e))
        # Vectors must match the index, so no local vector can stand in. A zero vector matches nothing:
        # keyword search and the reranker still find the clause.
        self.stats["fallbacks"] += 1
        return np.zeros(self.dim, dtype=np.float32)


class SIEReranker:
    """Cross-encoder scores from SIE, squashed to 0..1 like the built-in one; built-in word-match fallback."""

    def __init__(self, client: SIEClient, model: str):
        from claimsense.rag.retrieval import LexicalReranker

        self.client, self.model = client, model
        self.local = LexicalReranker()
        self.name = f"sie:{model}"
        self.stats = {"sie_calls": 0, "fallbacks": 0}

    def score(self, query: str, clauses, idf=None) -> list[float]:
        if clauses and self.client.available():
            try:
                raw = self.client.score(self.model, query, [c.text for c in clauses])
                self.stats["sie_calls"] += 1
                if all(0.0 <= x <= 1.0 for x in raw):
                    return raw
                return [1 / (1 + math.exp(-max(-50.0, min(50.0, x)))) for x in raw]   # logits -> 0..1
            except SIEError as e:
                self.client.mark_down(str(e))
        self.stats["fallbacks"] += 1
        return self.local.score(query, clauses, idf)


def settings_from_env() -> dict | None:
    url = os.getenv("SIE_URL", "").strip()
    if url.lower() in ("", "none", "off"):     # "none" for hosts that won't accept an empty value
        return None
    def model(key: str, default: str) -> str:
        v = os.getenv(key, default).strip()
        return "" if v.lower() in ("", "none", "off", "builtin", "built-in") else v

    return {"url": url, "api_key": os.getenv("SIE_API_KEY", "").strip(),
            "embed": model("SIE_EMBED_MODEL", DEFAULT_EMBED), "rerank": model("SIE_RERANK_MODEL", DEFAULT_RERANK),
            "timeout": float(os.getenv("SIE_TIMEOUT", "8")), "wait": float(os.getenv("SIE_WAIT", "180"))}


def install(http: httpx.Client | None = None) -> dict | None:
    """Make the next Services(...) use SIE. Returns the settings used, or None when SIE_URL is not set."""
    from claimsense.config import load_dotenv

    load_dotenv()
    cfg = settings_from_env()
    if cfg is None:
        return None
    import claimsense.services as services

    client = SIEClient(cfg["url"], cfg["api_key"], cfg["timeout"], http)
    core_embedder, core_reranker = services.get_embedder, services.get_reranker
    if getattr(core_embedder, "_sie", False):          # already installed in this process
        core_embedder, core_reranker = core_embedder._core, core_reranker._core

    def get_embedder(kind: str = "auto"):
        return SIEEmbedder(client, cfg["embed"], cfg["wait"]) if cfg["embed"] else core_embedder(kind)

    def get_reranker(kind: str = "auto"):
        return SIEReranker(client, cfg["rerank"]) if cfg["rerank"] else core_reranker(kind)

    for fn, core in ((get_embedder, core_embedder), (get_reranker, core_reranker)):
        fn._sie, fn._core = True, core
    services.get_embedder, services.get_reranker = get_embedder, get_reranker
    log.info("SIE search on: %s (embed %s, rerank %s)", cfg["url"], cfg["embed"] or "built-in", cfg["rerank"] or "built-in")
    return cfg


def uninstall() -> None:
    import claimsense.services as services

    if getattr(services.get_embedder, "_sie", False):
        services.get_embedder, services.get_reranker = services.get_embedder._core, services.get_reranker._core
