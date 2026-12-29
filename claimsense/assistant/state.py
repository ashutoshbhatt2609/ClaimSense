"""Semantic cache (Redis when configured, shared by every replica; a dict otherwise) and conversation memory."""
from __future__ import annotations

import hashlib
import json
import re
import threading
from contextlib import contextmanager
from collections import OrderedDict
from datetime import timedelta

import numpy as np


class _MemoryKV:
    """In-process stand-in for the few Redis commands we use (single process, development and tests)."""

    def __init__(self):
        self.d: dict[str, str] = {}
        self.lists: dict[str, list[str]] = {}
        self._lock = threading.Lock()

    def get(self, k):
        return self.d.get(k)

    def set(self, k, v, ex=None):
        self.d[k] = v

    def incr(self, k):
        with self._lock:
            self.d[k] = str(int(self.d.get(k) or 0) + 1)
            return int(self.d[k])

    def expire(self, k, seconds):
        return True

    def rpush(self, k, v):
        with self._lock:
            self.lists.setdefault(k, []).append(v)

    def lrange(self, k, a, b):
        lst = self.lists.get(k, [])
        end = None if b == -1 else b + 1
        return lst[a:end]

    def ltrim(self, k, a, b):
        with self._lock:
            lst = self.lists.get(k, [])
            self.lists[k] = lst[a:] if b == -1 else lst[a:b + 1]

    def flushdb(self):
        self.d.clear()
        self.lists.clear()


def get_kv(settings):
    if settings.cache_backend == "redis":
        import redis

        return redis.Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=2,
                                    socket_connect_timeout=2, health_check_interval=30, max_connections=200)
    return _MemoryKV()


class PrefixedKV:
    """One company's view of a shared Redis: every key starts with the company's name."""

    def __init__(self, kv, prefix: str):
        self.kv, self.prefix = kv, prefix

    def __getattr__(self, name):
        if name not in ("get", "set", "incr", "expire", "rpush", "lrange", "ltrim"):
            raise AttributeError(name)               # nothing that could reach other companies' keys (flushdb...)
        fn = getattr(self.kv, name)
        return lambda key, *args, **kw: fn(self.prefix + key, *args, **kw)


def _norm(q: str) -> str:
    return " ".join(q.lower().split())


# Words that never change what is being asked. Everything else does: "2 hour" and "9 hour", "before" and "after",
# "can" and "must", "not". Keep this list short: a word missing from it costs one model call, a wrong one a wrong answer.
_FILLER = {"a", "an", "the", "my", "please", "kindly", "hi", "hello", "hey"}


def fingerprint(question: str) -> str:
    """Equal for two questions only if they have the same words and numbers in the same order, leaving out filler.
    A hash, because the question itself is not kept with a cached answer. Works in any language."""
    q = _norm(question).replace("\u2019", "'")
    q = re.sub(r"(?<=\d),(?=\d)", "", q)                                      # 1,000 is 1000
    q = q.replace("can't", "can not").replace("cannot", "can not").replace("won't", "will not").replace("n't", " not")
    q = re.sub(r"\b(what|who|where|when|how)'s\b", r"\1 is", q)
    words = [w.strip(".,;:!?\"'()") for w in q.split()]
    return hashlib.sha1(" ".join(w for w in words if w and w not in _FILLER).encode()).hexdigest()[:16]


def for_everyone(hits, params) -> bool:
    """True if these clauses say the same to every employee, whatever their grade or city."""
    return all(not (h.clause.depends_grade or h.clause.depends_tier or h.clause.supersedes or h.superseded_by)
               and set(h.clause.grades) >= set(params.grades) and set(h.clause.tiers) >= set(params.tiers)
               and not params.find_city(h.clause.text) for h in hits)


def clause_scope(hits, who: str) -> str:
    """Names the exact clauses an answer is written from, by their content. The same clauses give the same scope after
    HR publishes, and any change to one of them gives another. `who`: grade and city tier, or "all"."""
    seen = [[h.clause.id, h.clause.title, h.clause.policy, h.clause.body, h.clause.grades, h.clause.tiers, h.superseded_by]
            for h in hits]
    return f"shared:{who}:{hashlib.sha256(json.dumps(seen).encode()).hexdigest()[:32]}"


class Flights:
    """One model call for identical questions asked at the same moment; the others wait and read the cached answer."""

    def __init__(self):
        self._open: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    @contextmanager
    def join(self, key: str | None, timeout: float = 20.0):
        """Yields True if someone else was already working on `key` (look in the cache again), else False."""
        if key is None:
            yield False
            return
        with self._lock:
            leader = self._open.get(key)
            mine = self._open[key] = threading.Event() if leader is None else leader
        if leader is not None:
            leader.wait(timeout)
            yield True
            return
        try:
            yield False
        finally:
            with self._lock:
                self._open.pop(key, None)
            mine.set()


class SemanticCache:
    """Answers are reused only inside one scope: same policy version, grade and city tier.

    That is what stops a cached "₹1,000 cap" for a Bengaluru employee leaking to a Mysuru employee,
    and what makes a policy upload invalidate the cache automatically.

    Inside a scope, similar text is not enough: "a 2 hour flight" and "a 9 hour flight" are 0.996 alike. An answer
    is reused only if the questions also have the same fingerprint.

    Scales with traffic: an exact repeat is one key lookup; a near-duplicate is one matrix-vector product against
    a local mirror of the scope. The mirror is kept in step with Redis through a per-scope version counter, so each
    process only downloads entries it has not seen yet (never the whole list per question).
    """

    MAX_PER_SCOPE = 2000
    MIRROR_SCOPES = 256          # scopes kept in memory per process (least recently used are dropped)
    KEEP_DAYS = 7
    MAX_RESTORED = 2000

    def __init__(self, kv, threshold: float, db=None, embedder: str = ""):
        """`db`: also write answers to the database, so an in-memory cache can be refilled after a restart.
        Not needed with Redis, which outlives the app."""
        self.kv, self.threshold, self.db, self.embedder = kv, threshold, db, embedder
        self._mirror: OrderedDict[str, dict] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def scope(version: str, grade, tier) -> str:
        return f"cache:{version}:{grade or '-'}:{tier or '-'}"

    @staticmethod
    def _exact_key(scope: str, question: str) -> str:
        return f"{scope}:q:{hashlib.sha1(_norm(question).encode()).hexdigest()}"

    def _sync(self, scope: str) -> dict:
        ver = int(self.kv.get(f"{scope}:ver") or 0)
        with self._lock:
            m = self._mirror.get(scope)
            if m is not None and m["ver"] == ver:
                self._mirror.move_to_end(scope)
                return m
            seen = m["ver"] if m is not None else 0
            new = ver - seen
            if m is None or new <= 0 or new > self.MAX_PER_SCOPE:      # first look, reset, or too far behind
                raw, m = self.kv.lrange(scope, 0, -1), {"vecs": None, "payloads": [], "prints": []}
            else:
                raw = self.kv.lrange(scope, -new, -1)
            entries = [json.loads(r) for r in raw]
            if entries:
                add = np.asarray([e["v"] for e in entries], dtype=np.float32)
                m["vecs"] = add if m["vecs"] is None else np.vstack([m["vecs"], add])
                m["payloads"] += [e["p"] for e in entries]
                m["prints"] += [e.get("f") for e in entries]     # none on answers saved by an older version
                if len(m["payloads"]) > self.MAX_PER_SCOPE:
                    for part in ("vecs", "payloads", "prints"):
                        m[part] = m[part][-self.MAX_PER_SCOPE:]
            m["ver"] = ver
            self._mirror[scope] = m
            self._mirror.move_to_end(scope)
            while len(self._mirror) > self.MIRROR_SCOPES:
                self._mirror.popitem(last=False)
            return m

    def lookup(self, scope: str, qvec: np.ndarray, question: str):
        raw = self.kv.get(self._exact_key(scope, question))
        if raw:
            return {"p": json.loads(raw)}, 1.0
        m = self._sync(scope)
        wanted = fingerprint(question)
        same = [i for i, f in enumerate(m["prints"]) if f == wanted]
        if not same:
            return None, 0.0
        sims = m["vecs"][same] @ qvec.astype(np.float32)
        best = int(np.argmax(sims))
        i, best_sim = same[best], float(sims[best])
        if best_sim >= self.threshold:
            return {"p": m["payloads"][i]}, best_sim
        return None, best_sim

    def recall(self, shared: str, question: str) -> dict | None:
        """The answer someone already got to this question from the same clauses (see clause_scope), or None."""
        raw = self.kv.get(f"{shared}:{fingerprint(question)}")
        return json.loads(raw) if raw else None

    def store(self, scope: str, qvec: np.ndarray, question: str, payload: dict, db=None, shared: str | None = None) -> None:
        """Pass the request's session as `db` to save the answer together with the rest of the turn. `shared`: also keep
        it for everyone whose question leads to the same clauses."""
        entry = {"v": [round(float(x), 5) for x in qvec], "f": fingerprint(question), "p": payload}
        if shared:
            entry["s"] = f"{shared}:{entry['f']}"
            self._share(entry)
        entry = json.dumps(entry)
        key = self._exact_key(scope, question)
        self._put(scope, key, entry, payload)
        if self.db is None or not scope.startswith("live:"):
            return
        from ..models import SavedAnswer

        row = SavedAnswer(scope=scope, digest=key.rsplit(":", 1)[-1], embedder=self.embedder, entry=entry)
        if db is not None:
            db.add(row)
            return
        with self.db.session() as s:
            s.add(row)

    def _share(self, entry: dict) -> None:
        self.kv.set(entry["s"], json.dumps(entry["p"]), ex=self.KEEP_DAYS * 86400)

    def _put(self, scope: str, key: str, entry: str, payload: dict) -> None:
        self.kv.set(key, json.dumps(payload), ex=self.KEEP_DAYS * 86400)
        self.kv.rpush(scope, entry)
        self.kv.ltrim(scope, -self.MAX_PER_SCOPE, -1)
        self.kv.incr(f"{scope}:ver")          # after the push: readers that see the new version find the entry

    def restore(self, version: str) -> int:
        """At start: put back this policy version's answers from the last week. Returns how many. Answers from other
        versions come back only under the clauses they were written from."""
        if self.db is None:
            return 0
        from sqlalchemy import select

        from ..db import utcnow
        from ..models import SavedAnswer

        with self.db.session() as s:
            rows = s.execute(select(SavedAnswer.scope, SavedAnswer.digest, SavedAnswer.entry).where(
                SavedAnswer.scope.startswith("live:cache:"),
                SavedAnswer.embedder == self.embedder,
                SavedAnswer.created_at >= utcnow() - timedelta(days=self.KEEP_DAYS))
                .order_by(SavedAnswer.id.desc()).limit(self.MAX_RESTORED)).all()
        restored = 0
        for scope, digest, entry in reversed(rows):
            saved = json.loads(entry)
            if saved.get("s"):
                self._share(saved)
            if scope.startswith(f"live:cache:{version}:"):
                self._put(scope, f"{scope}:q:{digest}", entry, saved["p"])
                restored += 1
        return restored


class Sessions:
    """Conversation working memory, stored in the database (see models.ConversationState)."""

    def __init__(self, db):
        self.db = db

    @staticmethod
    def blank() -> dict:
        return {"profile": {"grade": None, "city": None}, "turn": 0, "last_q": None,
                "pending_q": None, "history": [], "summary": ""}

    def get(self, conv_id: str) -> dict:
        from ..models import ConversationState

        with self.db.session() as s:
            row = s.get(ConversationState, conv_id)
            return dict(row.state) if row is not None else self.blank()

    def save(self, conv_id: str, state: dict, db=None) -> None:
        """Pass the request's session as `db` to write together with the rest of the turn."""
        from ..db import utcnow
        from ..models import ConversationState

        row = ConversationState(conv_id=conv_id, state=state, updated_at=utcnow())
        if db is not None:
            db.merge(row)
            return
        with self.db.session() as s:
            s.merge(row)
