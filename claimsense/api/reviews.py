"""HR review queue: answers employees rated "not helpful", and answers withheld by the grounding check.

HR decides what should have happened. "Wrong" records the right outcome as a test case (the format the evaluation
uses) and stops serving cached answers, so the mistake is not repeated from the cache. It does not change the policy or
the model: fix the clause or its tags, publish, and run the test cases to see the fix hold:

    python -m addons.eval_plus --sets reviewed --reviewed claimsense-reviewed-cases.jsonl
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit
from ..db import utcnow
from ..models import Message, ReviewItem, User
from .deps import get_db, require_admin, services

router = APIRouter(prefix="/api/admin/reviews", tags=["reviews"], dependencies=[Depends(require_admin)])


# ================================================================== filling the queue (called by the chat API)
def add_item(s: Session, reply: Message, reason: str, user: User) -> None:
    """Queue an assistant message once. The caller commits."""
    if s.scalar(select(ReviewItem.id).where(ReviewItem.message_id == reply.id)):
        return
    question = reply.meta.get("standalone")
    if not question:                             # answered before this feature: use the message just before it
        question = s.scalar(select(Message.content).where(Message.conversation_id == reply.conversation_id,
                                                          Message.id < reply.id, Message.role == "user")
                            .order_by(Message.id.desc()).limit(1)) or ""
    s.add(ReviewItem(message_id=reply.id, conversation_id=reply.conversation_id, reason=reason, question=question,
                     answer=reply.content, citations=[c.get("id") for c in reply.meta.get("citations", [])],
                     grade=user.grade, city=user.city, model=reply.meta.get("model"), kb_version=reply.meta.get("kb_version")))


def rating_changed(s: Session, reply: Message, helpful: bool, user: User) -> None:
    if not helpful:
        add_item(s, reply, "not_helpful", user)
        return
    item = s.scalars(select(ReviewItem).where(ReviewItem.message_id == reply.id, ReviewItem.status == "open",
                                              ReviewItem.reason == "not_helpful")).first()
    if item is not None:                         # they changed their mind before HR looked
        s.delete(item)


# ================================================================== HR's side
class ResolveIn(BaseModel):
    decision: str = Field(..., pattern="^(corrected|fine|dismissed)$")
    expected_type: str | None = Field(None, pattern="^(answer|refuse|clarify)$")
    clauses: list[str] = Field(default_factory=list, max_length=10)
    must: list[str] = Field(default_factory=list, max_length=10)
    note: str | None = Field(None, max_length=500)

    @field_validator("clauses", "must")
    @classmethod
    def _clean(cls, v: list[str]) -> list[str]:
        v = [x.strip() for x in v if x.strip()]
        if any(len(x) > 120 for x in v):
            raise ValueError("each entry must be at most 120 characters")
        return v


def _out(r: ReviewItem) -> dict:
    return {"id": r.id, "reason": r.reason, "question": r.question, "answer": r.answer, "citations": r.citations or [],
            "grade": r.grade, "city": r.city, "model": r.model, "kb_version": r.kb_version, "status": r.status,
            "created_at": r.created_at.isoformat() + "Z", "expected": r.expected or {}, "note": r.note,
            "resolved_by": r.resolved_by, "resolved_at": r.resolved_at.isoformat() + "Z" if r.resolved_at else None}


@router.get("")
def list_reviews(request: Request, status: str = "open", s: Session = Depends(get_db)):
    counts = dict(s.execute(select(ReviewItem.status, func.count(ReviewItem.id)).group_by(ReviewItem.status)).all())
    q = select(ReviewItem).order_by(ReviewItem.id.desc()).limit(200)
    q = q.where(ReviewItem.status == "open") if status == "open" else q.where(ReviewItem.status != "open")
    snap = services(request).kb.current()
    return {"items": [_out(r) for r in s.scalars(q)], "open": counts.get("open", 0), "test_cases": counts.get("corrected", 0),
            "clauses": [{"id": c.id, "title": c.title} for c in snap.clauses]}


@router.get("/count")
def count_reviews(s: Session = Depends(get_db)):
    return {"open": s.scalar(select(func.count(ReviewItem.id)).where(ReviewItem.status == "open")) or 0}


@router.get("/test-cases")
def test_cases(s: Session = Depends(get_db)):
    """HR's corrections as evaluation cases, one JSON object per line."""
    rows = s.scalars(select(ReviewItem).where(ReviewItem.status == "corrected").order_by(ReviewItem.id))
    lines = []
    for r in rows:
        turn = {"q": r.question, "type": r.expected.get("type", "answer")}
        if turn["type"] == "answer":
            turn |= {"clauses": r.expected.get("clauses", []), "must": r.expected.get("must", [])}
        profile = {k: v for k, v in (("grade", r.grade), ("city", r.city)) if v}
        lines.append(json.dumps({"id": f"review-{r.id}", "kind": "reviewed", "profile": profile, "turns": [turn]},
                                ensure_ascii=False))
    return Response("\n".join(lines) + ("\n" if lines else ""), media_type="application/x-ndjson",
                    headers={"Content-Disposition": 'attachment; filename="claimsense-reviewed-cases.jsonl"'})


@router.post("/{item_id}")
def resolve(item_id: int, body: ResolveIn, request: Request, admin: User = Depends(require_admin),
            s: Session = Depends(get_db)):
    r = s.get(ReviewItem, item_id)
    if r is None:
        raise HTTPException(404, "Review item not found")
    if r.status != "open":
        raise HTTPException(409, "Someone has already reviewed this answer")
    kb = services(request).kb
    if body.decision == "corrected":
        if not body.expected_type:
            raise HTTPException(400, "Choose what the assistant should have done")
        expected = {"type": body.expected_type}
        if body.expected_type == "answer":
            unknown = [c for c in body.clauses if c not in kb.current().by_id]
            if not body.clauses or unknown:
                raise HTTPException(400, f"Not in the live policy: {', '.join(unknown)}" if unknown else
                                    "Choose the clause that has the right answer")
            expected |= {"clauses": body.clauses, "must": body.must}
        r.expected = expected
        kb.forget_cached_answers(s, admin)
    r.status, r.note = body.decision, (body.note or "").strip() or None
    r.resolved_by, r.resolved_at = admin.email, utcnow()
    audit.record(s, "review.resolve", admin, f"review:{r.id}", {"decision": r.status, **(r.expected or {})})
    s.commit()
    return _out(r)
