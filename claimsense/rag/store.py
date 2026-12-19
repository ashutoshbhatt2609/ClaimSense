"""Vector store. Qdrant in production (payload filters on grade and city tier); numpy in memory for dev."""
from __future__ import annotations

import numpy as np


class MemoryStore:
    name = "memory"

    def __init__(self):
        self.ids: list[str] = []
        self.vecs = np.zeros((0, 1), dtype=np.float32)
        self.payloads: list[dict] = []

    def prepare(self, version: str, dim: int) -> bool:
        """Get ready for this policy version. Returns True if the vectors still need to be written."""
        self.ids, self.payloads = [], []
        self.vecs = np.zeros((0, dim), dtype=np.float32)
        return True

    def upsert(self, ids: list[str], vecs: np.ndarray, payloads: list[dict]) -> None:
        self.ids += ids
        self.payloads += payloads
        self.vecs = np.vstack([self.vecs, vecs]) if len(self.vecs) else vecs
        self._masks: dict = {}

    def search(self, vec: np.ndarray, k: int, grade: str | None, tier: str | None) -> list[tuple[str, float]]:
        if not len(self.ids):
            return []
        sims = self.vecs @ vec
        key = (grade, tier)
        mask = getattr(self, "_masks", {}).get(key)
        if mask is None:
            mask = np.array([(grade is None or grade in p["grades"]) and (tier is None or tier in p["tiers"])
                             for p in self.payloads])
            self._masks = {**getattr(self, "_masks", {}), key: mask}
        sims = np.where(mask, sims, -np.inf)
        k = min(k, len(sims))
        top = np.argpartition(-sims, k - 1)[:k]
        order = top[np.argsort(-sims[top])]
        return [(self.ids[i], float(sims[i])) for i in order if np.isfinite(sims[i])]


class QdrantStore:
    name = "qdrant"

    def __init__(self, url: str, tenant: str = "main"):
        self.prefix = "claimsense" if tenant == "main" else f"claimsense_{tenant}"
        from qdrant_client import QdrantClient

        self.client = QdrantClient(url=url)
        self.collection = ""

    def prepare(self, version: str, dim: int) -> bool:
        """One collection per policy version, so several API workers starting at once never wipe each other."""
        from qdrant_client import models as m

        self.collection = f"{self.prefix}_{version}_{dim}"
        if self.client.collection_exists(self.collection):
            info = self.client.get_collection(self.collection)
            if (info.points_count or 0) > 0:
                return False
        else:
            try:
                self.client.create_collection(self.collection,
                                              vectors_config=m.VectorParams(size=dim, distance=m.Distance.COSINE))
                for key in ("grades", "tiers"):
                    self.client.create_payload_index(self.collection, key,
                                                     field_schema=m.PayloadSchemaType.KEYWORD)
            except Exception:
                if not self.client.collection_exists(self.collection):   # lost a race with another worker: fine
                    raise
        return True

    def upsert(self, ids: list[str], vecs: np.ndarray, payloads: list[dict]) -> None:
        from qdrant_client import models as m

        points = [m.PointStruct(id=i, vector=v.tolist(), payload={**p, "clause_id": cid})
                  for i, (cid, v, p) in enumerate(zip(ids, vecs, payloads))]
        self.client.upsert(self.collection, points=points, wait=True)

    def search(self, vec: np.ndarray, k: int, grade: str | None, tier: str | None) -> list[tuple[str, float]]:
        from qdrant_client import models as m

        must = []
        if grade:
            must.append(m.FieldCondition(key="grades", match=m.MatchValue(value=grade)))
        if tier:
            must.append(m.FieldCondition(key="tiers", match=m.MatchValue(value=tier)))
        res = self.client.query_points(self.collection, query=vec.tolist(), limit=k, with_payload=True,
                                       query_filter=m.Filter(must=must) if must else None)
        return [(p.payload["clause_id"], float(p.score)) for p in res.points]


def get_store(settings):
    if settings.vector_backend == "qdrant":
        return QdrantStore(settings.qdrant_url, settings.tenant)
    return MemoryStore()
