"""Audit trail for administrative and security-relevant actions."""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from .models import AuditLog

log = logging.getLogger("claimsense.audit")


def record(db: Session, action: str, actor=None, target: str | None = None, detail: dict | None = None,
           ip: str | None = None) -> None:
    db.add(AuditLog(action=action, actor_id=getattr(actor, "id", None), actor_email=getattr(actor, "email", None),
                    target=target, detail=detail or {}, ip=ip))
    log.info("%s by=%s target=%s", action, getattr(actor, "email", "-"), target)
