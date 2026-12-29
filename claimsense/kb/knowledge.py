"""Knowledge-base lifecycle.

    HR uploads a file ─► extract text ─► split into clauses ─► tag grades / tiers / category / amendments
                     ─► derive policy parameters (grade scheme, city tiers, categories, limits)
                     ─► HR reviews and corrects ─► publish ─► immutable KBVersion ─► every worker serves it

The draft (documents + clause rows + parameter overrides) is mutable; a published version never changes, so a
rollback is simply re-activating an older version.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .. import audit
from ..assistant.llm import can
from ..costs import calls_cost
from ..db import Database, utcnow
from ..models import AuditLog, ClauseRow, ConfigEntry, Document, KBVersion
from ..rag.retrieval import PolicyIndex
from ..rag.store import get_store
from ..storage import BlobStore
from . import changes, claude_pdf
from .annotate import annotate, extract_limits, limit_conflicts, llm_annotate
from .clause import Clause
from .extract import SUPPORTED, ExtractionError, NoTextError, extract, pdf_pages
from .params import Params, derive, merge
from .segment import ParsedDoc, segment

log = logging.getLogger("claimsense.kb")

_STOP = {"policy", "policies", "and", "the", "of", "hr", "document", "doc", "final", "v", "version", "company",
         "india", "manual", "guidelines", "guideline", "draft", "new", "updated", "copy"}


def _slug(text: str) -> str:
    words = [w for w in re.findall(r"[a-z]+", text.lower()) if w not in _STOP]
    return "-".join(words[:3]) or "policy"


def grade_clash(texts: list[str], params: Params) -> str:
    """A warning when a document names its grades differently (L1 to L5) from the scheme in use (B1 to B6). Its limits
    can then not be tied to anyone's grade, so every one of them would seem to apply to everybody."""
    own, _ = derive(texts, [])
    if own.sources["grades"] != "documents" or set(own.grades) & set(params.grades):
        return ""
    return (f"It uses grades {own.grades[0]} to {own.grades[-1]}, but the app is using {params.grades[0]} to "
            f"{params.grades[-1]} from another policy or the settings, so its limits cannot be matched to an employee's "
            "grade. Keep one grade scheme: archive the policy that does not belong.")


def derive_code(name: str, taken: set[str]) -> str:
    words = [w for w in re.findall(r"[a-z]+", name.lower()) if w not in _STOP] or ["doc"]
    if len(words) >= 2:
        code = "".join(w[0] for w in words[:3]).upper()
    else:
        w = words[0]
        code = (w[0] + "".join(ch for ch in w[1:] if ch not in "aeiou"))[:3].upper()
        code = code if len(code) >= 2 else w[:3].upper()
    base, n = code, 2
    while code in taken:
        code, n = f"{base}{n}", n + 1
    return code


@dataclass
class Draft:
    clauses: list[Clause]
    params: Params
    extracted: Params
    notes: list[str]
    warnings: list[str]
    version: str
    document_ids: list[int]
    limits: list[dict] = field(default_factory=list)
    served: dict[int, str] = field(default_factory=dict)       # clause row id -> the id it is served under


@dataclass
class Snapshot:
    id: int | None
    version: str
    params: Params
    index: PolicyIndex
    limits: list[dict]
    ingest_cost_inr: float
    published_at: datetime | None
    build: dict = field(default_factory=dict)
    changed: dict[str, dict] = field(default_factory=dict)      # clauses changed lately, by id; see changes.recent

    @property
    def updates(self) -> dict[str, dict]:
        return changes.fresh(self.changed)

    @property
    def clauses(self) -> list[Clause]:
        return self.index.clauses

    @property
    def by_id(self) -> dict[str, Clause]:
        return self.index.by_id


@dataclass
class Reading:
    """One file, read and split into sections, before anything is written to the database."""
    kind: str = ""
    parsed: ParsedDoc | None = None
    error: str | None = None
    labels: list[dict] | None = None         # from Claude, one per section
    warnings: list[str] = field(default_factory=list)
    calls: list[dict] = field(default_factory=list)        # model calls that were paid for


class KnowledgeBase:
    def __init__(self, settings, db: Database, embedder, reranker, llm, blobs=None):
        self.blobs = blobs or BlobStore(settings)
        self.budget = None                   # budget.Budget, set by Services
        self.cache_epoch = 0                 # goes up when HR marks an answer wrong; part of every cache key
        self.s, self.db, self.embedder, self.reranker, self.llm = settings, db, embedder, reranker, llm
        self._lock = threading.RLock()
        self._checked = 0.0
        empty = Params()
        self._snap = Snapshot(None, "", empty, PolicyIndex([], embedder, get_store(settings), reranker, settings),
                              [], 0.0, None)
        self._snap.index.build("empty")

    # =========================================================== serving
    def current(self) -> Snapshot:
        """The active version. Workers re-check the database every few seconds, so a publish reaches all of them.

        Never blocks a request: one thread does the check (a single indexed id lookup) while the others keep serving
        the current snapshot, and a database hiccup during the check leaves the current snapshot in place.
        """
        if time.monotonic() - self._checked > self.s.kb_refresh_seconds and self._lock.acquire(blocking=False):
            try:
                self._refresh_locked(force=False)
            except Exception:  # noqa: BLE001
                log.exception("Knowledge-base refresh failed; still serving %s", self._snap.version or "nothing")
            finally:
                self._lock.release()
        return self._snap

    def refresh(self, force: bool = False) -> None:
        with self._lock:
            self._refresh_locked(force)

    def _refresh_locked(self, force: bool) -> None:
        self._checked = time.monotonic()
        with self.db.session() as s:
            self.cache_epoch = int(self.get_config(s, "cache_epoch").get("n", 0))
            active_id = s.scalar(select(KBVersion.id).where(KBVersion.is_active).order_by(KBVersion.id.desc()).limit(1))
            if active_id is None or (not force and active_id == self._snap.id):
                return
            row = s.get(KBVersion, active_id)
            snap = self._build(row)
            snap.changed = self._changed(s, row)
        self._snap = snap
        log.info("Serving knowledge base %s (%d clauses)", snap.version, len(snap.clauses))

    def _build(self, row: KBVersion) -> Snapshot:
        params = Params.from_dict(row.params)
        clauses = [Clause.from_dict(d) for d in row.clauses]
        index = PolicyIndex(clauses, self.embedder, get_store(self.s), self.reranker, self.s)
        info = index.build(row.version)
        limits = [lim for c in clauses for lim in extract_limits(c, params)]
        return Snapshot(row.id, row.version, params, index, limits, row.ingest_cost_inr, row.published_at, info)

    @staticmethod
    def _changed(s: Session, row: KBVersion) -> dict[str, dict]:
        """What was served in the last month is read from the audit log, because a rollback makes no new version."""
        since = utcnow() - timedelta(days=changes.FRESH_DAYS)
        log_ = select(AuditLog.ts, AuditLog.target).where(AuditLog.action.in_(("kb.publish", "kb.rollback")))
        events = s.execute(log_.where(AuditLog.ts <= since).order_by(AuditLog.id.desc()).limit(1)).all()
        events += s.execute(log_.where(AuditLog.ts > since).order_by(AuditLog.id.desc()).limit(40)).all()[::-1]
        names = {target.removeprefix("kb:") for _, target in events}
        rows = {v.version: v for v in s.scalars(select(KBVersion).where(KBVersion.version.in_(names)).order_by(KBVersion.id))}
        live = [(ts, rows[v]) for ts, target in events if (v := target.removeprefix("kb:")) in rows]
        if not live or live[-1][1].version != row.version:
            live.append((row.published_at, row))
        return changes.recent(live)

    @staticmethod
    def _active_row(s: Session) -> KBVersion | None:
        return s.scalars(select(KBVersion).where(KBVersion.is_active).order_by(KBVersion.id.desc())).first()

    def forget_cached_answers(self, s: Session, actor=None) -> None:
        """Stop serving every answer cached so far. Other instances follow within KB_REFRESH_SECONDS."""
        n = int(self.get_config(s, "cache_epoch").get("n", 0)) + 1
        self.set_config(s, "cache_epoch", {"n": n}, actor)
        self.cache_epoch = n

    # =========================================================== config
    @staticmethod
    def get_config(s: Session, key: str) -> dict:
        row = s.get(ConfigEntry, key)
        return dict(row.value) if row else {}

    @staticmethod
    def set_config(s: Session, key: str, value: dict, actor=None) -> None:
        row = s.get(ConfigEntry, key)
        if row is None:
            s.add(ConfigEntry(key=key, value=value, updated_by=getattr(actor, "id", None)))
        else:
            row.value, row.updated_at, row.updated_by = value, utcnow(), getattr(actor, "id", None)

    # =========================================================== authoring
    def ingest(self, s: Session, filename: str, data: bytes, actor=None, defer: bool = False) -> Document:
        """Store an upload. With defer=True the slow part (extraction, tagging) is left to a background job and
        the document stays "processing"; see claimsense/jobs.py."""
        name = Path(filename.replace("\\", "/")).name.strip()[:200] or "upload"
        ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext not in SUPPORTED:
            raise ValueError(f"Unsupported file type '{ext or name}'. Upload PDF, DOCX, XLSX, CSV, MD or TXT.")
        if len(data) > self.s.max_upload_mb * 1024 * 1024:
            raise ValueError(f"The file is larger than {self.s.max_upload_mb:g} MB")
        if not data:
            raise ValueError("The file is empty")
        sha = hashlib.sha256(data).hexdigest()
        dup = s.scalars(select(Document).where(Document.sha256 == sha, Document.status != "archived")).first()
        if dup:
            raise ValueError(f"This file is already uploaded as “{dup.title}”")
        reading = None if defer else self._read(name, data)
        self.blobs.put(s, sha, data)
        doc = Document(filename=name, stored_path=f"db:{sha}", sha256=sha, file_type=ext.lstrip("."),
                       size_bytes=len(data), title=Path(name).stem[:200], code="DOC", policy=_slug(Path(name).stem),
                       status="processing", uploaded_by=getattr(actor, "id", None))
        s.add(doc)
        s.flush()
        if not defer:
            self._process(s, doc, reading, actor)
        audit.record(s, "document.upload", actor, f"document:{doc.id}",
                     {"filename": name, "status": doc.status, "clauses": len(doc.clauses)})
        return doc

    def file_bytes(self, s: Session, doc: Document) -> bytes | None:
        """Original upload. Very old installs may still have it as a plain file on disk."""
        data = self.blobs.get(s, doc.sha256)
        if data is not None:
            return data
        path = Path(doc.stored_path)
        if not doc.stored_path.startswith("db:") and path.is_file():
            data = path.read_bytes()
            self.blobs.put(s, doc.sha256, data)                                          # migrate on first read
            doc.stored_path = f"db:{doc.sha256}"
            return data
        return None

    def reprocess(self, s: Session, doc: Document, actor=None) -> Document:
        data = self.file_bytes(s, doc)
        if data is None:
            raise ValueError("The original file is no longer stored, so it cannot be read again")
        reading = self._read(doc.filename, data)
        doc.clauses.clear()
        s.flush()
        self._process(s, doc, reading, actor)
        audit.record(s, "document.reprocess", actor, f"document:{doc.id}", {"clauses": len(doc.clauses)})
        return doc

    def run_processing_job(self, payload: dict) -> None:
        """Job handler: extract, split and tag one uploaded document (or re-read it, with reprocess=True)."""
        from ..models import User

        with self.db.session() as s:
            doc = s.get(Document, payload["document_id"])
            if doc is None or doc.status == "archived":
                return                                   # deleted or archived while queued: nothing to do
            name, data = doc.filename, self.file_bytes(s, doc)
            if data is None:
                doc.status, doc.error = "failed", "The original file is no longer stored, so it cannot be read"
                return
        reading = self._read(name, data)                 # can take minutes: no transaction is open meanwhile
        with self.db.session() as s:
            doc = s.get(Document, payload["document_id"])
            if doc is None or doc.status == "archived":
                return
            actor = s.get(User, payload["actor_id"]) if payload.get("actor_id") else None
            if payload.get("reprocess"):
                doc.clauses.clear()
                s.flush()
            self._process(s, doc, reading, actor)
            audit.record(s, "document.reprocess" if payload.get("reprocess") else "document.processed", actor,
                         f"document:{doc.id}", {"status": doc.status, "clauses": len(doc.clauses)})

    def processing_failed(self, payload: dict, error: str) -> None:
        """Called when a processing job has used up its retries: show HR why, instead of "processing" forever."""
        with self.db.session() as s:
            doc = s.get(Document, payload["document_id"])
            if doc is not None and doc.status == "processing":
                doc.status, doc.error = "failed", f"Processing failed after several attempts ({error[:300]}). Try Re-run extraction."

    def _read(self, filename: str, data: bytes) -> Reading:
        """Extract and split a file. A PDF that does not state its clauses itself is read by Claude, when it is set up;
        if that fails, the rules below read it as before. Writes nothing."""
        title = Path(filename).stem.replace("_", " ").replace("-", " ").title()
        out = Reading()
        try:
            out.kind, blocks = extract(filename, data)
            out.parsed = segment(blocks, title)
        except NoTextError as e:
            out.error = str(e)
        except ExtractionError as e:
            return Reading(error=str(e))
        is_pdf = data.startswith(b"%PDF") and filename.lower().endswith(".pdf")
        if not is_pdf or (out.parsed and out.parsed.structured) or not can(self.llm, "read_policy"):
            return out
        out.kind = "pdf"
        pages = pdf_pages(data)
        if len(pages) > claude_pdf.MAX_PAGES:
            why = f"it has more than {claude_pdf.MAX_PAGES} pages. Split it into separate policies"
        elif self.budget is not None and not self.budget.allows_model():
            why = "this month's AI budget is used up"
        else:
            try:
                got = claude_pdf.read(self.llm, self.s.model_strong, data, pages, title, self.current().params,
                                      0.8 * self.s.job_timeout_seconds)
                return Reading("pdf", got.parsed, None, got.labels, got.warnings, got.calls)
            except Exception as e:  # noqa: BLE001  (any failure: the rules still work)
                log.warning("Claude could not read a policy PDF (%s: %s)", type(e).__name__, e)
                out.calls = list(getattr(e, "calls", []))
                why = getattr(e, "reason", "") or "its reply could not be used. Use Re-run to try again"
        if out.parsed is None:
            out.error = f"This PDF is a scan, and Claude could not read it: {why}."
        else:
            out.warnings.append(f"Claude did not read this file, so the usual rules split it: {why}")
        return out

    def _process(self, s: Session, doc: Document, reading: Reading, actor=None) -> None:
        # Added to what earlier runs of this document cost, so that a re-run cannot hide money from the monthly budget.
        doc.extraction_cost_inr = (doc.extraction_cost_inr or 0.0) + calls_cost(self.s, reading.calls)
        parsed, kind = reading.parsed, reading.kind
        if reading.error or not parsed.sections:
            doc.status, doc.error = "failed", reading.error or "No policy sections could be found in the file."
            return
        doc.file_type = kind
        doc.title = parsed.title[:200]
        doc.policy = _slug(parsed.meta.get("policy") or doc.title or doc.filename)
        doc.doc_version = parsed.meta.get("version", "1")[:40]
        taken = {c for (c,) in s.execute(select(Document.code).where(Document.id != doc.id,
                                                                      Document.status != "archived"))}
        doc.code = re.sub(r"[^A-Z0-9]", "", (parsed.meta.get("code") or "").upper())[:8] or derive_code(doc.policy, taken)

        # Parameters as they would be with this document added (so a new grade scheme is understood at once)
        texts, cats = self._draft_texts(s, exclude=doc.id)
        texts += [f"{x.title}. {x.body}" for x in parsed.sections]
        extracted, _ = derive(texts, cats)
        params = merge(extracted, self.get_config(s, "param_overrides"))

        clash = grade_clash([f"{x.title}. {x.body}" for x in parsed.sections], params)

        labels = [annotate(sec, params) for sec in parsed.sections]
        method = "structured" if parsed.structured else "rules"
        if reading.labels:
            method = "claude"
            for lab, row in zip(labels, reading.labels):
                lab["category"] = row["category"] or lab["category"]
                lab["grades"] = params.expand_grade_spec(",".join(row["grades"]))
                lab["tiers"] = params.tiers_in(", ".join(row["tiers"])) or None
                lab["supersedes"] = sorted(set(lab["supersedes"]) | set(row["supersedes"]))
                lab["effective_from"] = row["effective_from"] or lab["effective_from"]
                lab["flags"] = lab["flags"] + row["flags"]
        elif not parsed.structured and self.s.llm_annotation and self.s.llm_provider != "mock" \
                and (self.budget is None or self.budget.allows_model()):
            llm_labels, calls = llm_annotate(parsed.sections, params, self.llm, self.s.model_lite)
            doc.extraction_cost_inr += calls_cost(self.s, calls)
            for row in llm_labels or []:
                if 0 <= row["i"] < len(labels) and not parsed.sections[row["i"]].explicit:
                    lab = labels[row["i"]]
                    lab["category"] = row["category"] or lab["category"]
                    lab["grades"], lab["tiers"] = row["grades"], row["tiers"]
                    lab["supersedes"] = sorted(set(lab["supersedes"]) | set(row["supersedes"]))
            if llm_labels:
                method = "llm"

        used: set[str] = set()
        warnings: list[str] = [*reading.warnings, *([f"{clash} Then use Re-run on this file."] if clash else [])]
        for i, (sec, lab) in enumerate(zip(parsed.sections, labels), 1):
            if sec.key and not sec.numbered:
                key = sec.key
            elif sec.key:
                key = f"{doc.code}-{sec.key}"
            else:
                key = f"{doc.code}-{i}"
            base, n = key, 2
            while key in used:
                key, n = f"{base}-{n}", n + 1
            used.add(key)
            if lab["flags"]:
                warnings.append(f"{key} was held back for review: {lab['flags'][0]}")
            doc.clauses.append(ClauseRow(key=key[:64], title=sec.title[:255], body=sec.body, category=lab["category"][:64],
                                         grades=lab["grades"], tiers=lab["tiers"], supersedes=lab["supersedes"],
                                         effective_from=lab["effective_from"], position=i, flags=lab["flags"],
                                         included=not lab["flags"]))
        if not parsed.structured:
            warnings.append(f"Applicability was inferred ({method.capitalize() if method == 'claude' else method}); check the grades, tiers and categories below")
        doc.warnings, doc.method = warnings, method
        doc.text_chars = sum(len(x.body) for x in parsed.sections)
        doc.status, doc.error, doc.updated_at = "ready", None, utcnow()
        held = [c.key for c in doc.clauses if c.flags]
        if held:                                         # the guard kept these out of the knowledge base
            s.flush()
            audit.record(s, "guard.held", actor, f"document:{doc.id}", {"where": "uploaded policy file", "clauses": held[:20]})

    def _draft_texts(self, s: Session, exclude: int | None = None) -> tuple[list[str], list[str]]:
        q = (select(ClauseRow.title, ClauseRow.body, ClauseRow.category).join(Document)
             .where(Document.status == "ready", ClauseRow.included))
        if exclude is not None:
            q = q.where(Document.id != exclude)
        rows = s.execute(q).all()
        return [f"{t}. {b}" for t, b, _ in rows], [c for _, _, c in rows]

    # =========================================================== draft and publish
    def draft(self, s: Session) -> Draft:
        docs = s.scalars(select(Document).where(Document.status == "ready").order_by(Document.id)).all()
        rows = [(d, r) for d in docs for r in d.clauses if r.included]
        extracted, notes = derive([f"{r.title}. {r.body}" for _, r in rows], [r.category for _, r in rows])
        params = merge(extracted, self.get_config(s, "param_overrides"))
        clauses: list[Clause] = []
        warnings: list[str] = []
        for d in docs:
            if clash := grade_clash([f"{r.title}. {r.body}" for r in d.clauses if r.included], params):
                warnings.append(f"“{d.title}”: {clash}")
        seen: set[str] = set()
        served: dict[int, str] = {}
        for d, r in rows:
            key, n = r.key, 2
            while key in seen:
                key, n = f"{r.key}-{n}", n + 1
            if key != r.key:
                warnings.append(f"Clause id {r.key} in “{d.title}” is used twice; served as {key}")
            seen.add(key)
            served[r.id] = key
            if r.grades and set(r.grades) - set(params.grades):
                warnings.append(f"{key} names grades outside the grade scheme: {sorted(set(r.grades) - set(params.grades))}")
            grades = [g for g in params.grades if g in (r.grades or params.grades)] or list(params.grades)
            tiers = [t for t in params.tiers if t in (r.tiers or params.tiers)] or list(params.tiers)
            text = f"{r.title}. {r.body}"
            clauses.append(Clause(
                id=key, title=r.title, policy=d.policy, version=d.doc_version, body=r.body, grades=grades,
                tiers=tiers, claims=[r.category], supersedes=list(r.supersedes or []), effective_from=r.effective_from,
                document_id=d.id, document_title=d.title,
                depends_grade=len(grades) < len(params.grades) or bool(params.grade_spans(text)),
                depends_tier=len(tiers) < len(params.tiers) or bool(params.tiers_in(text))))
        ids = {c.id for c in clauses}
        for c in clauses:
            for t in c.supersedes:
                if t not in ids:
                    warnings.append(f"{c.id} says it supersedes {t}, which is not in the knowledge base")
        limits = [lim for c in clauses for lim in extract_limits(c, params)]
        warnings += limit_conflicts(clauses, limits, params)
        core = {k: v for k, v in params.to_dict().items() if k != "sources"}
        version = hashlib.sha1(json.dumps({"c": [c.to_dict() for c in clauses], "p": core}, sort_keys=True,
                                          ensure_ascii=False).encode()).hexdigest()[:10]
        return Draft(clauses, params, extracted, notes, warnings, version, [d.id for d in docs], limits, served)

    def draft_changes(self, s: Session, draft: Draft) -> list[dict]:
        """What publishing the draft would change for employees. Empty before the first publish."""
        active = self._active_row(s)
        return changes.compare(active.clauses, [c.to_dict() for c in draft.clauses], active.params,
                               draft.params.to_dict()) if active else []

    def draft_limits(self, draft: Draft) -> list[dict]:
        return draft.limits

    def publish(self, s: Session, actor=None, note: str | None = None) -> KBVersion:
        with self._lock:
            d = self.draft(s)
            if not d.clauses:
                raise ValueError("There is nothing to publish yet. Upload at least one policy document.")
            active = self._active_row(s)
            if active and active.version == d.version:
                raise ValueError("Nothing has changed since the last publish.")
            prev = set(active.document_ids) if active else set()
            extraction = sum(doc.extraction_cost_inr for doc in s.scalars(
                select(Document).where(Document.id.in_(d.document_ids))) if doc.id not in prev)
            row = KBVersion(version=d.version, is_active=False, published_by=getattr(actor, "id", None),
                            note=(note or "")[:255] or None, clause_count=len(d.clauses), document_ids=d.document_ids,
                            clauses=[c.to_dict() for c in d.clauses], params=d.params.to_dict())
            snap = self._build(row)          # builds embeddings + index; fails before anything is switched
            row.ingest_cost_inr = snap.build["cost_inr"] + extraction
            s.execute(update(KBVersion).values(is_active=False))
            row.is_active = True
            s.add(row)
            found = changes.compare(active.clauses, row.clauses, active.params, row.params) if active else []
            audit.record(s, "kb.publish", actor, f"kb:{d.version}",
                         {"clauses": len(d.clauses), "documents": len(d.document_ids), "warnings": d.warnings[:20],
                          **{kind: [c["id"] for c in found if c["kind"] == kind][:40] for kind in ("new", "changed", "removed")}})
            s.commit()
            snap.id, snap.ingest_cost_inr, snap.published_at = row.id, row.ingest_cost_inr, row.published_at
            snap.changed = self._changed(s, row)
            self._snap, self._checked = snap, time.monotonic()
            log.info("Published knowledge base %s (%d clauses)", d.version, len(d.clauses))
            return row

    def activate(self, s: Session, version_id: int, actor=None) -> KBVersion:
        row = s.get(KBVersion, version_id)
        if row is None:
            raise LookupError("Version not found")
        s.execute(update(KBVersion).values(is_active=False))
        row.is_active = True
        audit.record(s, "kb.rollback", actor, f"kb:{row.version}")
        s.commit()
        self.refresh(force=True)
        return row

    def status(self, s: Session) -> dict:
        d = self.draft(s)
        active = self._active_row(s)
        versions = s.scalars(select(KBVersion).order_by(KBVersion.id.desc()).limit(20)).all()
        total_ingest = s.scalar(select(func.sum(KBVersion.ingest_cost_inr))) or 0.0
        return {
            "active": _version_info(active) if active else None,
            "pending": active is None or active.version != d.version,
            "processing": s.scalar(select(func.count(Document.id)).where(Document.status == "processing")) or 0,
            "draft": {"version": d.version, "clauses": len(d.clauses), "documents": len(d.document_ids),
                      "warnings": d.warnings, "notes": d.notes, "changes": [{"id": c["id"], "kind": c["kind"]} for c in self.draft_changes(s, d)]},
            "versions": [_version_info(v) for v in versions],
            "ingestion_spend_inr": total_ingest,
        }

    def seed(self, folder: Path, actor=None) -> bool:
        """Load the sample policies on first start, so a fresh install works out of the box."""
        with self.db.session() as s:
            if s.scalar(select(func.count(Document.id))):
                return False
            files = sorted(p for p in Path(folder).glob("*") if p.suffix.lower() in SUPPORTED)
            if not files:
                return False
            for f in files:
                self.ingest(s, f.name, f.read_bytes(), actor)
            s.flush()
            self.publish(s, actor, note="Sample policies loaded at first start")
        return True


def _version_info(v: KBVersion) -> dict:
    return {"id": v.id, "version": v.version, "active": v.is_active, "published_at": v.published_at.isoformat() + "Z",
            "clauses": v.clause_count, "documents": len(v.document_ids or []), "note": v.note,
            "ingest_cost_inr": v.ingest_cost_inr}
