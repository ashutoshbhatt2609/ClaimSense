"""Employee portal API: chat with the policy assistant, conversation history, personal entitlements."""
from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Levers
from ..db import utcnow
from ..kb.knowledge import KnowledgeBase, Snapshot
from ..models import Conversation, ConversationState, Message, User
from ..pii import redact
from .deps import current_user, get_db, services
from .schemas import ChatIn, FeedbackIn

router = APIRouter(prefix="/api", tags=["employee"])

SUGGESTIONS = {
    "cab": "Can I claim a cab to a client site?", "hotel": "What is my hotel limit per night?",
    "per_diem": "What per diem do I get on outstation travel?", "lost_receipt": "What if I lose a receipt?",
    "process": "When will my claim be paid?", "mobile": "Can I claim my mobile bill?",
    "flight": "Which class can I fly in?", "train": "Which train class can I book?",
    "leave": "How many earned leaves do I get?", "internet": "Can I claim home internet?",
    "learning": "Will my certification be reimbursed?", "relocation": "What relocation allowance do I get?",
    "mileage": "What is the mileage rate for my car?", "entertainment": "Can I claim client entertainment?",
    "insurance": "What does the health insurance cover?", "wfh": "How many days can I work from home?",
}
PREFERRED = ["cab", "hotel", "lost_receipt", "process", "per_diem", "mobile", "flight", "leave"]


_LEVERS: dict[str, tuple[float, Levers]] = {}
LEVERS_TTL = 3.0      # seconds; a change in Settings reaches this process at once and other processes within 3 s


def live_levers(s: Session, fresh: bool = False) -> Levers:
    """The cost levers HR has switched on. Read on every chat, so cached briefly (keyed by database)."""
    key = str(s.get_bind().url)
    hit = _LEVERS.get(key)
    if hit and not fresh and time.monotonic() - hit[0] < LEVERS_TTL:
        return hit[1]
    levers = Levers.from_dict(KnowledgeBase.get_config(s, "live_levers"))
    _LEVERS[key] = (time.monotonic(), levers)
    return levers


def forget_levers(s: Session) -> None:
    _LEVERS.pop(str(s.get_bind().url), None)


def entitlements(snap: Snapshot, grade: str | None, city: str | None) -> list[dict]:
    """The employee's own limits, worked out from the published clauses. Deterministic: no LLM call."""
    params = snap.params
    tier = params.tier_of(city) if city else None
    replaced = {t for c in snap.clauses if c.matches(grade, tier) for t in c.supersedes}
    groups: dict[str, dict] = {}
    for lim in snap.limits:
        c = snap.by_id.get(lim["clause"])
        if c is None or c.id in replaced or lim["kind"] == "threshold":
            continue
        if tier and (tier not in c.tiers or (lim["tier"] and lim["tier"] != tier)):
            continue
        eligible = grade is None or grade in c.grades
        if eligible and grade and lim["grades"] and grade not in lim["grades"]:
            continue
        g = groups.setdefault(c.category, {"category": c.category, "label": params.category_label(c.category),
                                           "items": []})
        g["items"].append({"clause": c.id, "title": c.title, "amount": lim["amount"], "unit": lim["unit"],
                           "tier": params.tier_label(lim["tier"]) if lim["tier"] else None, "eligible": eligible,
                           "text": lim["text"], "effective_from": c.effective_from})
    for g in groups.values():
        seen, items = set(), []
        for it in g["items"]:
            k = (it["clause"], it["amount"], it["unit"], it["tier"])
            if k not in seen:
                seen.add(k)
                items.append(it)
        g["items"] = items
    return sorted(groups.values(), key=lambda g: g["label"])


@router.get("/home")
def home(request: Request, user: User = Depends(current_user)):
    snap = services(request).kb.current()
    cats = {c.category for c in snap.clauses}
    order = [c for c in PREFERRED if c in cats] + sorted(c for c in cats if c in SUGGESTIONS and c not in PREFERRED)
    tier = snap.params.tier_of(user.city) if user.city else None
    return {
        "kb_version": snap.version, "clauses": len(snap.clauses),
        "suggestions": [SUGGESTIONS[c] for c in order][:6],
        "profile": {"grade": user.grade, "city": user.city, "tier": snap.params.tier_label(tier) if tier else None,
                    "department": user.department},
    }


@router.post("/chat")
def chat(body: ChatIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    svc = services(request)
    if not svc.limiter.allow(f"chat:{user.id}", svc.settings.chat_per_minute, 60):
        raise HTTPException(429, "You are sending messages too quickly. Please wait a moment.")
    text, removed = redact(" ".join(body.message.split()))
    if not text:
        raise HTTPException(400, "Type a question first")
    if body.conversation_id:
        conv = s.get(Conversation, body.conversation_id)
        if conv is None or conv.user_id != user.id or conv.channel != "employee":
            raise HTTPException(404, "Conversation not found")
    else:
        conv = Conversation(id=uuid.uuid4().hex[:16], user_id=user.id, channel="employee", title=text[:80])
    levers = live_levers(s)
    # End the read transaction so no database connection is held while the model answers (connections are the
    # scarce resource under load). Everything this turn writes is committed together at the end, in one transaction.
    s.commit()
    result = svc.assistant.chat(conv.id, text, {"grade": user.grade, "city": user.city}, levers, run="live",
                                user_id=user.id, db=s)
    s.add(conv)
    s.add(Message(conversation_id=conv.id, role="user", content=text, meta={"redacted": removed}))
    reply = Message(conversation_id=conv.id, role="assistant", content=result["answer"],
                    meta={"type": result["type"], "citations": result["citations"], "kb_version": result["kb_version"],
                          "cost_inr": result["cost_inr"]["total"], "model": result["model"],
                          "cache_hit": result["cache_hit"]})
    s.add(reply)
    conv.updated_at = utcnow()
    s.commit()
    return {"conversation_id": conv.id, "message_id": reply.id, "type": result["type"], "answer": result["answer"],
            "citations": result["citations"], "question": text, "redacted": removed, "profile": result["profile"]}


@router.get("/conversations")
def conversations(user: User = Depends(current_user), s: Session = Depends(get_db)):
    rows = s.scalars(select(Conversation).where(Conversation.user_id == user.id, Conversation.channel == "employee")
                     .order_by(Conversation.updated_at.desc()).limit(50))
    return [{"id": c.id, "title": c.title, "updated_at": c.updated_at.isoformat() + "Z"} for c in rows]


def _own_conversation(s: Session, conv_id: str, user: User) -> Conversation:
    conv = s.get(Conversation, conv_id)
    if conv is None or conv.user_id != user.id or conv.channel != "employee":
        raise HTTPException(404, "Conversation not found")
    return conv


@router.get("/conversations/{conv_id}")
def conversation(conv_id: str, user: User = Depends(current_user), s: Session = Depends(get_db)):
    conv = _own_conversation(s, conv_id, user)
    return {"id": conv.id, "title": conv.title,
            "messages": [{"id": m.id, "role": m.role, "content": m.content, "feedback": m.feedback,
                          "type": m.meta.get("type"), "citations": m.meta.get("citations", []),
                          "redacted": m.meta.get("redacted", []), "created_at": m.created_at.isoformat() + "Z"}
                         for m in conv.messages]}


@router.delete("/conversations/{conv_id}")
def delete_conversation(conv_id: str, user: User = Depends(current_user), s: Session = Depends(get_db)):
    s.delete(_own_conversation(s, conv_id, user))
    state = s.get(ConversationState, conv_id)
    if state is not None:
        s.delete(state)
    s.commit()
    return {"ok": True}


@router.post("/messages/{message_id}/feedback")
def feedback(message_id: int, body: FeedbackIn, user: User = Depends(current_user), s: Session = Depends(get_db)):
    m = s.get(Message, message_id)
    if m is None or m.role != "assistant" or m.conversation.user_id != user.id:
        raise HTTPException(404, "Message not found")
    m.feedback = 1 if body.helpful else -1
    s.commit()
    return {"ok": True}


@router.get("/entitlements")
def my_entitlements(request: Request, user: User = Depends(current_user)):
    snap = services(request).kb.current()
    return {"grade": user.grade, "city": user.city,
            "tier": snap.params.tier_label(snap.params.tier_of(user.city)) if user.city else None,
            "kb_version": snap.version, "groups": entitlements(snap, user.grade, user.city)}


@router.get("/clauses/{key}")
def clause(key: str, request: Request, user: User = Depends(current_user)):
    snap = services(request).kb.current()
    c = snap.by_id.get(key)
    if c is None:
        raise HTTPException(404, "Clause not found")
    return {"id": c.id, "title": c.title, "body": c.body, "document": c.document_title, "policy": c.policy,
            "effective_from": c.effective_from, "supersedes": c.supersedes,
            "grades": snap.params.grade_range_text(c.grades), "tiers": [snap.params.tier_label(t) for t in c.tiers]}
