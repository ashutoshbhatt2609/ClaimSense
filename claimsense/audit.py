"""Audit trail for administrative and security-relevant actions, sealed so that later changes show.

Every hour the new entries are "sealed": a fingerprint of those entries plus the previous seal is stored. Changing,
adding or deleting a sealed entry breaks its seal and every one after it, and `verify` says where. With
AUDIT_SIGNING_KEY set (kept outside the database) the fingerprints are signed, so someone who can edit the database
still cannot forge them. Not covered: entries newer than the last seal, and removal of the newest seals together with
their entries; keep a regular CSV export or a database backup elsewhere for that.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .db import utcnow
from .models import AuditLog, AuditSeal

log = logging.getLogger("claimsense.audit")
BATCH = 5000


def record(db: Session, action: str, actor=None, target: str | None = None, detail: dict | None = None,
           ip: str | None = None) -> None:
    db.add(AuditLog(action=action, actor_id=getattr(actor, "id", None), actor_email=getattr(actor, "email", None),
                    target=target, detail=detail or {}, ip=ip))
    log.info("%s by=%s target=%s", action, getattr(actor, "email", "-"), target)


def _digest(previous: str, rows, key: str) -> str:
    h = hmac.new(key.encode(), digestmod=hashlib.sha256) if key else hashlib.sha256()
    h.update(previous.encode())
    for r in rows:
        h.update(json.dumps([r.id, r.ts.isoformat(), r.actor_id, r.actor_email, r.action, r.target, r.detail, r.ip],
                            sort_keys=True).encode() + b"\n")
    return h.hexdigest()


def seal(db, key: str = "", wait_seconds: int = 120) -> int:
    """Seal new entries. The last two minutes wait, because entries can commit slightly out of order."""
    sealed = 0
    while True:
        try:
            with db.session() as s:
                last = s.scalars(select(AuditSeal).order_by(AuditSeal.from_id.desc()).limit(1)).first()
                rows = s.scalars(select(AuditLog).where(AuditLog.id > (last.to_id if last else 0),
                                                        AuditLog.ts <= utcnow() - timedelta(seconds=wait_seconds))
                                 .order_by(AuditLog.id).limit(BATCH)).all()
                if not rows:
                    return sealed
                s.add(AuditSeal(from_id=rows[0].id, to_id=rows[-1].id, entries=len(rows), signed=bool(key),
                                digest=_digest(last.digest if last else "", rows, key)))
                n = len(rows)
            sealed += n
        except IntegrityError:
            return sealed                        # another instance sealed these at the same moment


def verify(db, key: str = "") -> dict:
    problems: list[str] = []
    previous, end, entries, unsigned, was_signed = "", 0, 0, 0, False
    with db.session() as s:
        seals = s.scalars(select(AuditSeal).order_by(AuditSeal.from_id)).all()
        for x in seals:
            rows = s.scalars(select(AuditLog).where(AuditLog.id > end, AuditLog.id <= x.to_id).order_by(AuditLog.id)).all()
            where = f"entries {x.from_id} to {x.to_id}"
            if x.signed and not key:
                problems.append(f"{where}: signed, but AUDIT_SIGNING_KEY is not set, so they cannot be checked")
            elif was_signed and not x.signed:
                problems.append(f"{where}: not signed, although earlier entries are")
            elif not hmac.compare_digest(_digest(previous, rows, key if x.signed else ""), x.digest):
                problems.append(f"{where}: changed after they were sealed")
            was_signed |= x.signed
            unsigned += not x.signed
            previous, end, entries = x.digest, x.to_id, entries + x.entries
        waiting = s.scalar(select(func.count(AuditLog.id)).where(AuditLog.id > end)) or 0
    return {"ok": not problems, "problems": problems[:20], "sealed_entries": entries, "seals": len(seals),
            "unsigned_seals": unsigned, "not_sealed_yet": waiting}
