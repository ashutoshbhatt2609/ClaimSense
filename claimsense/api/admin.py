"""HR admin API: policy documents, clause review, parameters, publishing, employees, cost insights, audit."""
from __future__ import annotations

import csv
import io
import json
import re
import uuid
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit, guard
from ..config import ROOT, Levers
from ..db import utcnow
from ..kb import changes
from ..models import AuditLog, ClauseRow, Conversation, Document, KBVersion, Message, User
from ..security import new_token, token_hash
from .deps import client_ip, get_db, require_admin, services
from .employee import entitlements, forget_levers, live_levers
from .schemas import (ClausePatch, ConsoleChatIn, DocumentPatch, ParametersIn, PublishIn, SettingsIn, UserIn,
                      UserPatch)

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_admin)])

_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,15}$")


# ================================================================== documents
def _doc_out(d: Document, live_ids: set[int], with_clauses: bool = False) -> dict:
    out = {"id": d.id, "title": d.title, "filename": d.filename, "file_type": d.file_type, "size_bytes": d.size_bytes,
           "code": d.code, "policy": d.policy, "version": d.doc_version, "status": d.status, "error": d.error,
           "warnings": d.warnings or [], "method": d.method, "extraction_cost_inr": d.extraction_cost_inr,
           "uploaded_at": d.uploaded_at.isoformat() + "Z", "updated_at": d.updated_at.isoformat() + "Z",
           "live": d.id in live_ids, "clauses": len(d.clauses),
           "held_back": sum(1 for c in d.clauses if not c.included)}
    if with_clauses:
        out["clause_list"] = [_clause_out(c) for c in d.clauses]
    return out


def _clause_out(c: ClauseRow) -> dict:
    return {"id": c.id, "key": c.key, "title": c.title, "body": c.body, "category": c.category,
            "grades": c.grades, "tiers": c.tiers, "supersedes": c.supersedes or [], "effective_from": c.effective_from,
            "flags": c.flags or [], "included": c.included, "edited": c.edited, "limits": [], "change": None, "updated": None}


def _live_ids(s: Session) -> set[int]:
    row = s.scalars(select(KBVersion).where(KBVersion.is_active)).first()
    return set(row.document_ids or []) if row else set()


@router.get("/documents")
def list_documents(s: Session = Depends(get_db)):
    live = _live_ids(s)
    docs = s.scalars(select(Document).order_by(Document.uploaded_at.desc())).all()
    return [_doc_out(d, live) for d in docs]


@router.post("/documents")
async def upload_documents(request: Request, files: list[UploadFile] = File(...),
                           admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    svc = services(request)
    if len(files) > 20:
        raise HTTPException(400, "Upload at most 20 files at a time")
    limit = int(svc.settings.max_upload_mb * 1024 * 1024)
    results = []
    for f in files:
        data = await f.read(limit + 1)
        try:
            if len(data) > limit:
                raise ValueError(f"The file is larger than {svc.settings.max_upload_mb:g} MB")
            background = svc.jobs.background
            doc = svc.kb.ingest(s, f.filename or "upload", data, admin, defer=background)
            if background:
                svc.jobs.enqueue(s, "process_document", {"document_id": doc.id, "actor_id": admin.id})
            s.commit()
            results.append({"filename": f.filename, "ok": doc.status in ("ready", "processing"), "document_id": doc.id,
                            "status": doc.status, "error": doc.error,
                            "clauses": 0 if doc.status == "processing" else len(doc.clauses)})
        except ValueError as e:
            s.rollback()
            results.append({"filename": f.filename, "ok": False, "error": str(e)})
    svc.jobs.wake()
    return {"results": results}


def _get_doc(s: Session, doc_id: int) -> Document:
    d = s.get(Document, doc_id)
    if d is None:
        raise HTTPException(404, "Document not found")
    return d


@router.get("/documents/{doc_id}")
def get_document(doc_id: int, request: Request, s: Session = Depends(get_db)):
    d = _get_doc(s, doc_id)
    kb = services(request).kb
    draft = kb.draft(s)
    out = _doc_out(d, _live_ids(s), with_clauses=True)
    # against the live version, and, for what is live already, what the latest publishes changed
    change = {c["id"]: c for c in kb.draft_changes(s, draft)}
    updated = kb.current().updates
    body = {c.id: c.body for c in draft.clauses}
    lims: dict[str, list] = {}
    for lim in services(request).kb.draft_limits(draft):
        lims.setdefault(lim["clause"], []).append(lim)
    for c in out["clause_list"]:
        key = draft.served.get(c["id"])                # not c["key"]: two documents can use the same one
        if key:
            c["change"] = changes.with_diff(change.get(key), body[key])
            c["updated"] = {k: updated[key][k] for k in ("kind", "on")} if out["live"] and key in updated else None
        c["limits"] = [{"amount": x["amount"], "unit": x["unit"], "tier": x["tier"], "grades": x["grades"],
                        "kind": x["kind"]} for x in lims.get(key or c["key"], [])]
    out["grades"], out["tiers"] = draft.params.grades, draft.params.tiers
    return out


@router.patch("/documents/{doc_id}")
def patch_document(doc_id: int, body: DocumentPatch, admin: User = Depends(require_admin),
                   s: Session = Depends(get_db)):
    d = _get_doc(s, doc_id)
    d.title, d.updated_at = body.title.strip(), utcnow()
    audit.record(s, "document.rename", admin, f"document:{d.id}", {"title": d.title})
    s.commit()
    return {"ok": True}


@router.post("/documents/{doc_id}/archive")
def archive_document(doc_id: int, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    d = _get_doc(s, doc_id)
    d.status, d.updated_at = "archived", utcnow()
    audit.record(s, "document.archive", admin, f"document:{d.id}", {"title": d.title})
    s.commit()
    return {"ok": True}


@router.post("/documents/{doc_id}/restore")
def restore_document(doc_id: int, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    d = _get_doc(s, doc_id)
    if d.status != "archived":
        raise HTTPException(400, "Only archived documents can be restored")
    d.status = "ready" if d.clauses else "failed"
    d.updated_at = utcnow()
    audit.record(s, "document.restore", admin, f"document:{d.id}", {"title": d.title})
    s.commit()
    return {"ok": True}


@router.post("/documents/{doc_id}/reprocess")
def reprocess_document(doc_id: int, request: Request, admin: User = Depends(require_admin),
                       s: Session = Depends(get_db)):
    d = _get_doc(s, doc_id)
    if d.status == "archived":
        raise HTTPException(400, "Restore the document before re-running extraction")
    svc = services(request)
    if svc.jobs.background:
        if d.status == "processing":
            raise HTTPException(400, "This document is already being read")
        d.status, d.error = "processing", None
        svc.jobs.enqueue(s, "process_document", {"document_id": d.id, "actor_id": admin.id, "reprocess": True})
        s.commit()
        svc.jobs.wake()
        return {"ok": True, "status": "processing", "clauses": len(d.clauses)}
    try:
        svc.kb.reprocess(s, d, admin)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    s.commit()
    return {"ok": True, "status": d.status, "clauses": len(d.clauses)}


@router.delete("/documents/{doc_id}")
def delete_document(doc_id: int, request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    d = _get_doc(s, doc_id)
    if d.id in _live_ids(s):
        raise HTTPException(400, "This document is in the live knowledge base. Archive it and publish first.")
    sha, legacy = d.sha256, Path(d.stored_path)
    blobs, location = services(request).blobs, None
    audit.record(s, "document.delete", admin, f"document:{d.id}", {"title": d.title, "filename": d.filename})
    s.delete(d)
    s.flush()
    if not s.scalar(select(func.count(Document.id)).where(Document.sha256 == sha)):
        location = blobs.forget(s, sha)
        if not d.stored_path.startswith("db:") and legacy.is_file():
            legacy.unlink()
    s.commit()
    blobs.drop(location)                         # only after the commit: never lose a file the database still lists
    return {"ok": True}


@router.get("/documents/{doc_id}/file")
def download_document(doc_id: int, request: Request, s: Session = Depends(get_db)):
    d = _get_doc(s, doc_id)
    data = services(request).kb.file_bytes(s, d)
    if data is None:
        raise HTTPException(404, "The original file is no longer stored")
    s.commit()
    # Always a download, never rendered inline: uploaded content must not run in our origin.
    return Response(data, media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(d.filename)}", "X-Content-Type-Options": "nosniff"})


@router.patch("/clauses/{clause_id}")
def patch_clause(clause_id: int, body: ClausePatch, request: Request, admin: User = Depends(require_admin),
                 s: Session = Depends(get_db)):
    c = s.get(ClauseRow, clause_id)
    if c is None:
        raise HTTPException(404, "Clause not found")
    params = services(request).kb.draft(s).params
    changes = body.model_dump(exclude_unset=True)
    was = {k: getattr(c, k) for k in changes}
    if "grades" in changes:
        bad = [g for g in changes["grades"] or [] if g not in params.grades]
        if bad:
            raise HTTPException(400, f"Unknown grades {bad}. The grade scheme is {', '.join(params.grades)}.")
        g = [x for x in params.grades if x in (changes["grades"] or [])]
        c.grades = None if not g or len(g) == len(params.grades) else g
    if "tiers" in changes:
        bad = [t for t in changes["tiers"] or [] if t not in params.tiers]
        if bad:
            raise HTTPException(400, f"Unknown city tiers {bad}")
        t = [x for x in params.tiers if x in (changes["tiers"] or [])]
        c.tiers = None if not t or len(t) == len(params.tiers) else t
    if "category" in changes:
        c.category = re.sub(r"[^a-z0-9_]", "_", changes["category"].strip().lower()).strip("_") or "general"
    if "title" in changes:
        if guard.scan(changes["title"]):          # HR's own typing goes into prompts too
            raise HTTPException(400, "This title reads like an instruction to the assistant. Please use the clause's real title.")
        c.title = changes["title"].strip()
    if "supersedes" in changes:
        c.supersedes = [x.strip() for x in changes["supersedes"] or [] if x.strip()][:10]
    if "included" in changes:
        if changes["included"] and not c.included and c.flags:      # a person in HR let a held-back clause through
            audit.record(s, "guard.released", admin, f"clause:{c.key}", {"flags": len(c.flags)}, client_ip(request))
        c.included = bool(changes["included"])
    c.edited = True
    c.document.updated_at = utcnow()
    audit.record(s, "clause.edit", admin, f"clause:{c.key}", {**changes, "was": was}, client_ip(request))
    s.commit()
    return _clause_out(c)


# ================================================================== knowledge base
@router.get("/kb")
def kb_status(request: Request, s: Session = Depends(get_db)):
    return services(request).kb.status(s)


@router.get("/kb/changes")
def kb_changes(request: Request, s: Session = Depends(get_db)):
    """What publishing the draft would change, with the words marked. Apart from /kb, which every HR page asks for."""
    kb = services(request).kb
    d = kb.draft(s)
    body = {c.id: c.body for c in d.clauses}
    return [changes.with_diff(c, body.get(c["id"], "")) for c in kb.draft_changes(s, d)]


@router.post("/kb/publish")
def kb_publish(body: PublishIn, request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    try:
        row = services(request).kb.publish(s, admin, body.note)
    except ValueError as e:
        raise HTTPException(400, str(e))
    warming = services(request).prewarm.start(admin)
    return {"ok": True, "version": row.version, "clauses": row.clause_count, "ingest_cost_inr": row.ingest_cost_inr,
            "prewarming": warming}


@router.post("/kb/versions/{version_id}/activate")
def kb_activate(version_id: int, request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    try:
        row = services(request).kb.activate(s, version_id, admin)
    except LookupError as e:
        raise HTTPException(404, str(e))
    return {"ok": True, "version": row.version, "prewarming": services(request).prewarm.start(admin)}


# ================================================================== parameters
@router.get("/parameters")
def get_parameters(request: Request, s: Session = Depends(get_db)):
    kb = services(request).kb
    d = kb.draft(s)
    cats: dict[str, dict] = {}
    for c in d.clauses:
        meta = cats.setdefault(c.category, {"name": c.category, "label": d.params.category_label(c.category),
                                            "clauses": 0, "depends_grade": False, "depends_tier": False})
        meta["clauses"] += 1
        meta["depends_grade"] |= c.depends_grade
        meta["depends_tier"] |= c.depends_tier
    limits = kb.draft_limits(d)
    return {
        "effective": d.params.to_dict(), "extracted": d.extracted.to_dict(),
        "overrides": kb.get_config(s, "param_overrides"), "notes": d.notes, "warnings": d.warnings,
        "categories": sorted(cats.values(), key=lambda x: x["label"]),
        "limits": [{**lim, "tier_label": d.params.tier_label(lim["tier"]) if lim["tier"] else None,
                    "category_label": d.params.category_label(lim["category"])} for lim in limits],
        "draft_version": d.version,
    }


@router.put("/parameters")
def put_parameters(body: ParametersIn, request: Request, admin: User = Depends(require_admin),
                   s: Session = Depends(get_db)):
    kb = services(request).kb
    o = {k: v for k, v in body.model_dump().items() if v not in (None, [], {})}
    if "grades" in o:
        grades = [g.strip() for g in o["grades"] if g.strip()]
        if len(set(grades)) != len(grades) or not all(_LABEL.match(g) for g in grades) or len(grades) > 30:
            raise HTTPException(400, "Grades must be unique short labels such as L1, L2, L3")
        o["grades"] = grades
    if "tiers" in o:
        tiers = [re.sub(r"[^a-z0-9]", "", t.lower()) for t in o["tiers"]]
        if len(set(tiers)) != len(tiers) or not all(tiers) or len(tiers) > 6:
            raise HTTPException(400, "City tiers must be unique, for example tier1, tier2")
        o["tiers"] = tiers
    tiers_now = o.get("tiers") or kb.draft(s).extracted.tiers
    if "cities" in o:
        clean = {}
        for city, tier in o["cities"].items():
            name = " ".join(city.lower().split())
            if not name or len(name) > 60:
                continue
            if tier not in (None, "", "remove") and tier not in tiers_now:
                raise HTTPException(400, f"Unknown tier '{tier}' for {city}")
            clean[name] = tier or "remove"
        o["cities"] = clean
    if "default_tier" in o and o["default_tier"] not in tiers_now:
        raise HTTPException(400, "The default tier must be one of the city tiers")
    kb.set_config(s, "param_overrides", o, admin)
    audit.record(s, "parameters.update", admin, "parameters", o)
    s.commit()
    return get_parameters(request, s)


@router.delete("/parameters")
def reset_parameters(request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    services(request).kb.set_config(s, "param_overrides", {}, admin)
    audit.record(s, "parameters.reset", admin, "parameters")
    s.commit()
    return get_parameters(request, s)


# ================================================================== settings
@router.get("/settings")
def get_settings(request: Request, s: Session = Depends(get_db)):
    st = services(request).settings
    svc = services(request)
    return {
        "levers": live_levers(s, fresh=True).to_dict(),
        "runtime": {"environment": st.app_env, "llm_provider": st.llm_provider, "model_lite": st.model_lite,
                    "model_strong": st.model_strong, "embedder": svc.embedder.name, "reranker": svc.reranker.name,
                    "vector_store": st.vector_backend, "cache": st.cache_backend,
                    "database": st.database_url.split(":", 1)[0], "llm_annotation": st.llm_annotation,
                    "gemini_saver": st.gemini_saver,
                    "llm_providers": svc.llm.status() if hasattr(svc.llm, "status") else None,
                    "quota": q.status() if (q := getattr(svc.llm, "quota", None)) else None,
                    "prewarm": {"enabled": svc.prewarm.enabled, "running": svc.prewarm.running,
                                "questions": st.prewarm_questions, "last": svc.prewarm.last},
                    "jobs": {"mode": st.job_mode, "workers": st.job_workers if svc.jobs.background else 0,
                             **svc.jobs.counts()},
                    "files": {"storage": st.file_storage, "encrypted": svc.blobs.master is not None},
                    "replica": bool(st.database_replica_url), "rollout": svc.rollout.status()},
        "budget": svc.budget.to_dict(),
        "costs": {"usd_inr": st.usd_inr, "price_lite": st.price_lite, "price_strong": st.price_strong,
                  "infra_inr_per_month": st.infra_inr_per_month, "queries_per_month": st.queries_per_month,
                  "queries_per_policy_version": st.queries_per_policy_version},
    }


@router.put("/settings")
def put_settings(body: SettingsIn, request: Request, admin: User = Depends(require_admin),
                 s: Session = Depends(get_db)):
    levers = Levers.from_dict(body.levers).to_dict()
    services(request).kb.set_config(s, "live_levers", levers, admin)
    audit.record(s, "settings.levers", admin, "levers", levers)
    s.commit()
    forget_levers(s)
    return get_settings(request, s)


# ================================================================== employees
def _user_out(u: User, params) -> dict:
    return {"id": u.id, "email": u.email, "name": u.name, "role": u.role, "grade": u.grade, "city": u.city,
            "tier": params.tier_label(params.tier_of(u.city)) if u.city else None, "department": u.department, "shift": u.shift,
            "employee_code": u.employee_code, "status": u.status, "is_active": u.is_active, "google": bool(u.google_sub),
            "last_login_at": u.last_login_at.isoformat() + "Z" if u.last_login_at else None,
            "created_at": u.created_at.isoformat() + "Z",
            "grade_known": u.grade in params.grades if u.grade else None}


def _issue_invite(request: Request, u: User) -> str:
    st = services(request).settings
    token = new_token()
    u.invite_token_hash = token_hash(token)
    u.invite_expires_at = utcnow() + timedelta(hours=st.invite_hours)
    base = st.public_url.rstrip("/") if st.is_production else str(request.base_url).rstrip("/")
    return f"{base}/activate?token={token}"


def _normalise_grade(grade: str | None, params) -> str | None:
    if not grade:
        return None
    g = params.canonical_grade(grade) or params.find_grade(grade)
    if g is None:
        raise ValueError(f"Grade '{grade}' is not in the grade scheme ({', '.join(params.grades)})")
    return g


@router.get("/users")
def list_users(request: Request, s: Session = Depends(get_db)):
    params = services(request).kb.current().params
    return [_user_out(u, params) for u in s.scalars(select(User).order_by(User.role, User.name))]


@router.post("/users")
def create_user(body: UserIn, request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    params = services(request).kb.current().params
    if s.scalar(select(User.id).where(User.email == body.email)):
        raise HTTPException(409, "An account with this email already exists")
    try:
        grade = _normalise_grade(body.grade, params)
    except ValueError as e:
        raise HTTPException(400, str(e))
    u = User(email=body.email, name=body.name.strip(), role=body.role, grade=grade,
             city=(body.city or "").strip().title() or None, department=body.department, shift=body.shift,
             employee_code=body.employee_code)
    s.add(u)
    s.flush()
    link = _issue_invite(request, u)
    audit.record(s, "user.create", admin, f"user:{u.id}", {"email": u.email, "role": u.role}, ip=client_ip(request))
    s.commit()
    return {"user": _user_out(u, params), "invite_link": link}


@router.patch("/users/{user_id}")
def patch_user(user_id: int, body: UserPatch, request: Request, admin: User = Depends(require_admin),
               s: Session = Depends(get_db)):
    params = services(request).kb.current().params
    u = s.get(User, user_id)
    if u is None:
        raise HTTPException(404, "User not found")
    changes = body.model_dump(exclude_unset=True)
    if u.id == admin.id and (changes.get("role") == "employee" or changes.get("is_active") is False):
        raise HTTPException(400, "You cannot remove your own admin access")
    if "grade" in changes:
        try:
            changes["grade"] = _normalise_grade(changes["grade"], params)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if u.id == admin.id and u.grade and changes["grade"] != u.grade:
            raise HTTPException(409, "You cannot change your own grade. Ask another HR person.")
    if "city" in changes:
        changes["city"] = (changes["city"] or "").strip().title() or None
    was = {k: getattr(u, k) for k in changes}
    for k, v in changes.items():
        setattr(u, k, v)
    if changes.get("is_active") is False:
        from ..models import AuthSession
        for sess in s.scalars(select(AuthSession).where(AuthSession.user_id == u.id, AuthSession.revoked_at.is_(None))):
            sess.revoked_at = utcnow()
    audit.record(s, "user.update", admin, f"user:{u.id}", {**changes, "was": was}, ip=client_ip(request))
    s.commit()
    return _user_out(u, params)


@router.post("/users/{user_id}/invite")
def reinvite_user(user_id: int, request: Request, admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    u = s.get(User, user_id)
    if u is None:
        raise HTTPException(404, "User not found")
    if not u.is_active:
        raise HTTPException(400, "Reactivate the account first")
    link = _issue_invite(request, u)
    audit.record(s, "user.invite", admin, f"user:{u.id}", {"reset": bool(u.password_hash)}, ip=client_ip(request))
    s.commit()
    return {"invite_link": link, "note": "The current password keeps working until the link is used."
            if u.password_hash else None}


_ALIASES = {
    "email": ["email", "e-mail", "email address", "work email", "mail"],
    "name": ["name", "full name", "employee name", "employee"],
    "grade": ["grade", "band", "level", "designation level"],
    "city": ["city", "location", "base location", "work location", "office"],
    "department": ["department", "dept", "function", "team"],
    "employee_code": ["employee code", "employee id", "emp id", "emp code", "id", "staff id"],
    "role": ["role", "access"],
}


def _read_roster(filename: str, data: bytes) -> list[dict]:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext == "csv":
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig", "replace"))))
    elif ext == "xlsx":
        from openpyxl import load_workbook

        from ..kb.extract import ExtractionError, check_office_zip
        try:
            check_office_zip(data, "employee list")
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except ExtractionError as e:
            raise HTTPException(400, str(e)) from None
        except Exception:
            raise HTTPException(400, "The employee list could not be read. Upload a CSV or XLSX file.") from None
        rows = [["" if v is None else str(v) for v in r] for r in wb.worksheets[0].iter_rows(values_only=True)]
        wb.close()
    else:
        raise HTTPException(400, "Upload the employee list as CSV or XLSX")
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if len(rows) < 2:
        raise HTTPException(400, "The file needs a header row and at least one employee")
    header = [str(h).strip().lower() for h in rows[0]]
    cols = {}
    for field, names in _ALIASES.items():
        for i, h in enumerate(header):
            if h in names and field not in cols:
                cols[field] = i
    if "email" not in cols or "name" not in cols:
        raise HTTPException(400, "The header row must include Email and Name columns")
    return [{f: (str(r[i]).strip() if i < len(r) else "") for f, i in cols.items()} for r in rows[1:]]


@router.post("/users/import")
async def import_users(request: Request, file: UploadFile = File(...), admin: User = Depends(require_admin),
                       s: Session = Depends(get_db)):
    params = services(request).kb.current().params
    data = await file.read(5 * 1024 * 1024 + 1)
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(400, "The employee list is larger than 5 MB")
    records = _read_roster(file.filename or "", data)
    if len(records) > 5000:
        raise HTTPException(400, "Import at most 5,000 employees at a time")
    created, updated, errors, invites = 0, 0, [], []
    for n, r in enumerate(records, start=2):
        email = r.get("email", "").lower()
        if "@" not in email:
            errors.append(f"Row {n}: missing or invalid email")
            continue
        try:
            grade = _normalise_grade(r.get("grade"), params)
        except ValueError as e:
            errors.append(f"Row {n} ({email}): {e}")
            continue
        fields = {"name": r.get("name") or email.split("@")[0], "grade": grade,
                  "city": (r.get("city") or "").title() or None, "department": r.get("department") or None,
                  "employee_code": r.get("employee_code") or None}
        u = s.scalars(select(User).where(User.email == email)).first()
        if u:
            if u.id == admin.id and u.grade and grade and grade != u.grade:
                errors.append(f"Row {n} ({email}): you cannot change your own grade. Ask another HR person.")
                continue
            for k, v in fields.items():
                if v:
                    setattr(u, k, v)
            updated += 1
        else:
            role = "admin" if r.get("role", "").lower() in ("admin", "hr admin", "administrator") else "employee"
            u = User(email=email, role=role, **fields)
            s.add(u)
            s.flush()
            invites.append({"email": email, "name": u.name, "invite_link": _issue_invite(request, u)})
            created += 1
    audit.record(s, "user.import", admin, file.filename, {"created": created, "updated": updated,
                                                          "errors": len(errors)}, ip=client_ip(request))
    s.commit()
    return {"created": created, "updated": updated, "errors": errors[:50], "invites": invites}


# ================================================================== insights
@router.get("/stats")
def stats(request: Request, run: str = "live", days: int | None = None, s: Session = Depends(get_db)):
    svc = services(request)
    snap = svc.kb.current()
    out = svc.ledger.stats(run, days)
    fb = dict(s.execute(select(Message.feedback, func.count()).where(Message.feedback.is_not(None))
                        .group_by(Message.feedback)).all())
    out["feedback"] = {"helpful": fb.get(1, 0), "not_helpful": fb.get(-1, 0)}
    out["kb"] = {"version": snap.version, "clauses": len(snap.clauses), "ingest_cost_inr": snap.ingest_cost_inr,
                 "published_at": snap.published_at.isoformat() + "Z" if snap.published_at else None}
    out["users"] = {"employees": s.scalar(select(func.count(User.id)).where(User.role == "employee")) or 0,
                    "active_7d": s.scalar(select(func.count(func.distinct(Conversation.user_id)))
                                          .where(Conversation.updated_at >= utcnow() - timedelta(days=7))) or 0}
    out["models"] = {"lite": svc.settings.model_lite, "strong": svc.settings.model_strong,
                     "provider": svc.settings.llm_provider}
    out["budget"] = svc.budget.to_dict()
    return out


@router.get("/tokens")
def token_limits(request: Request, s: Session = Depends(get_db)):
    """Today's token limits and a month of tokens used and avoided. Totals only: never who used them."""
    return services(request).tokens.report(s)


@router.get("/eval")
def eval_results():
    path = ROOT / "eval" / "results.json"
    if not path.exists():
        return {"available": False}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {"available": True, **data}


@router.get("/audit")
def audit_log(limit: int = 100, before: int | None = None, s: Session = Depends(get_db)):
    """Newest first. `before` is the id of the oldest entry already shown, for the next page."""
    q = select(AuditLog).order_by(AuditLog.id.desc()).limit(min(max(limit, 1), 500))
    rows = s.scalars(q.where(AuditLog.id < before) if before else q).all()

    def number(r) -> int | None:
        kind, _, ident = (r.target or "").partition(":")
        return int(ident) if kind == "user" and ident.isdecimal() else None

    ids = {r.actor_id for r in rows} | {number(r) for r in rows}
    names = dict(s.execute(select(User.id, User.name).where(User.id.in_(ids - {None}))).all())
    return [{"id": r.id, "ts": r.ts.isoformat() + "Z", "actor": r.actor_email, "name": names.get(r.actor_id), "action": r.action,
             "target": r.target, "about": names.get(number(r)), "detail": r.detail, "ip": r.ip} for r in rows]


@router.get("/audit/integrity")
def audit_integrity(request: Request):
    """Recompute every seal over the audit log (see audit.py)."""
    svc = services(request)
    audit.seal(svc.db, svc.settings.audit_signing_key)
    return audit.verify(svc.db, svc.settings.audit_signing_key)


# ================================================================== test console
@router.post("/console/chat")
def console_chat(body: ConsoleChatIn, request: Request, admin: User = Depends(require_admin),
                 s: Session = Depends(get_db)):
    """Try the assistant as any grade and city, with the cost levers of your choice, and see the full trace."""
    svc = services(request)
    text, removed = svc.redactor.redact(" ".join(body.message.split()))
    if body.conversation_id:
        conv = s.get(Conversation, body.conversation_id)
        if conv is None or conv.user_id != admin.id or conv.channel != "console":
            raise HTTPException(404, "Conversation not found")
    else:
        conv = Conversation(id=uuid.uuid4().hex[:16], user_id=admin.id, channel="console", title=text[:80])
    profile = body.profile.model_dump() if body.profile else {}
    levers = Levers.from_dict(body.levers) if body.levers is not None else live_levers(s)
    s.commit()                                   # hold no connection while the model answers
    result = svc.assistant.chat(conv.id, text, profile, levers, run="console", user_id=admin.id, db=s)
    if "guardrail" in result["route_reason"]:
        audit.record(s, "guard.blocked", admin, "assistant", {"where": "test console",
                     "kind": guard.kinds(text) or ["reply withheld"]}, client_ip(request))
    conv.updated_at = utcnow()
    s.add(conv)
    s.commit()
    result["redacted"] = removed
    result["levers"] = levers.to_dict()
    return result


@router.get("/entitlements")
def preview_entitlements(request: Request, grade: str | None = None, city: str | None = None):
    snap = services(request).kb.current()
    return {"groups": entitlements(snap, grade or None, city or None)}
