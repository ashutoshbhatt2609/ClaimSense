"""Employee portal API: chat with the policy assistant, conversation history, personal entitlements."""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, guard
from ..config import Levers
from ..privacy import erase_history, export_user
from ..db import utcnow
from ..kb import changes
from ..kb.knowledge import KnowledgeBase, Snapshot
from ..kb.params import GAZETTEER
from ..models import Conversation, ConversationState, Message, User
from . import reviews
from .deps import current_user, get_db, services
from .schemas import ChatIn, FeedbackIn

router = APIRouter(prefix="/api", tags=["employee"])
log = logging.getLogger("claimsense.chat")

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
    """The cost levers HR has switched on. Read on every chat, so cached briefly (keyed by database and company)."""
    key = s.info["db_key"]
    hit = _LEVERS.get(key)
    if hit and not fresh and time.monotonic() - hit[0] < LEVERS_TTL:
        return hit[1]
    levers = Levers.from_dict(KnowledgeBase.get_config(s, "live_levers"))
    _LEVERS[key] = (time.monotonic(), levers)
    return levers


def forget_levers(s: Session) -> None:
    _LEVERS.pop(s.info["db_key"], None)


def entitlements(snap: Snapshot, grade: str | None, city: str | None) -> list[dict]:
    """The employee's own limits, worked out from the published clauses. Deterministic: no LLM call."""
    params, updates = snap.params, snap.updates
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
                           "text": lim["text"], "effective_from": c.effective_from,
                           "updated": updates.get(c.id, {}).get("kind")})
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
    updates = snap.updates
    cats = {c.category for c in snap.clauses}
    order = [c for c in PREFERRED if c in cats] + sorted(c for c in cats if c in SUGGESTIONS and c not in PREFERRED)
    tier = snap.params.tier_of(user.city) if user.city else None
    return {
        "kb_version": snap.version, "clauses": len(snap.clauses),
        "updates": [{"id": c.id, "title": c.title, "kind": updates[c.id]["kind"], "on": updates[c.id]["on"],
                     **changes.brief(changes.with_diff(updates[c.id], c.body)["diff"])}
                    for c in snap.clauses if c.id in updates and c.matches(user.grade, tier)],
        "suggestions": [SUGGESTIONS[c] for c in order][:6],
        "profile": {"grade": user.grade, "city": user.city, "tier": snap.params.tier_label(tier) if tier else None,
                    "department": user.department},
    }


def _start_turn(body: ChatIn, request: Request, user: User, s: Session) -> tuple[str, list[str]]:
    """Checks shared by both chat endpoints: rate limit, masking, and that the conversation is the caller's."""
    svc = services(request)
    if not svc.limiter.allow(f"chat:{user.id}", svc.settings.chat_per_minute, 60):
        raise HTTPException(429, "You are sending messages too quickly. Please wait a moment.")
    company = svc.settings.company_chat_per_minute
    if company > 0 and not svc.limiter.allow("chat-company", company, 60):
        raise HTTPException(429, "The assistant is very busy right now. Please try again in a minute.")
    text, removed = svc.redactor.redact(" ".join(body.message.split()))
    if not text:
        raise HTTPException(400, "Type a question first")
    if body.conversation_id:
        conv = s.get(Conversation, body.conversation_id)
        if conv is None or conv.user_id != user.id or conv.channel != "employee":
            raise HTTPException(404, "Conversation not found")
    return text, removed


def _run_turn(svc, user: User, conversation_id: str | None, text: str, removed: list[str], s: Session,
              progress=None, on_clause=None) -> dict:
    """Answer one masked message, store both sides of it, and return the reply."""
    conv = s.get(Conversation, conversation_id) if conversation_id else None
    if conv is None:
        conv = Conversation(id=uuid.uuid4().hex[:16], user_id=user.id, channel="employee", title=text[:80])
    levers = live_levers(s)
    grade, city, uid = user.grade, user.city, user.id
    # End the read transaction so no database connection is held while the model answers (connections are the
    # scarce resource under load). Everything this turn writes is committed together at the end, in one transaction.
    s.commit()
    result = svc.assistant.chat(conv.id, text, {"grade": grade, "city": city}, levers, run="live",
                                user_id=uid, db=s, progress=progress, on_clause=on_clause)
    s.add(conv)
    if "guardrail" in result["route_reason"]:            # HR sees that it happened and what kind, not the chat text
        audit.record(s, "guard.blocked", user, "assistant", {"where": "question to the assistant",
                     "kind": guard.kinds(text) or ["reply withheld"]})
    s.add(Message(conversation_id=conv.id, role="user", content=text, meta={"redacted": removed}))
    reply = Message(conversation_id=conv.id, role="assistant", content=result["answer"],
                    meta={"type": result["type"], "citations": result["citations"], "kb_version": result["kb_version"],
                          "cost_inr": result["cost_inr"]["total"], "model": result["model"],
                          "cache_hit": result["cache_hit"], "standalone": result["standalone"]})
    s.add(reply)
    if result["type"] == "fallback":                     # withheld by the grounding check: HR should look
        s.flush()
        reviews.add_item(s, reply, "fallback", user)
    conv.updated_at = utcnow()
    s.commit()
    return {"conversation_id": conv.id, "message_id": reply.id, "type": result["type"], "answer": result["answer"],
            "policy_excerpt": result["model"] == "extractive" and result["type"] == "answer",
            "limit_reached": result["limit_reached"],
            "citations": result["citations"], "question": text, "redacted": removed, "profile": result["profile"]}


@router.post("/chat")
def chat(body: ChatIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    text, removed = _start_turn(body, request, user, s)
    return _run_turn(services(request), user, body.conversation_id, text, removed, s)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/chat/stream")
def chat_stream(body: ChatIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    """The same turn as /chat, as server-sent events: `stage` events while it works ("searching", "writing",
    "checking"), a `clause` event with the policy text found, if a model has to write the answer, then one `answer`
    event with the reply (or `error`).

    Model text is not streamed word by word on purpose: every answer must pass the grounding check (cited clause,
    no number that is not in it) before anyone sees it. Progress is shown at once instead, and the page types out
    the verified answer. Cache hits and rules answers arrive in milliseconds anyway.
    """
    svc = services(request)
    text, removed = _start_turn(body, request, user, s)     # errors here are normal JSON responses
    uid, conversation_id = user.id, body.conversation_id
    events: queue.Queue = queue.Queue()

    def work():
        try:
            with svc.db.session() as own:                     # the request's session closes before streaming
                result = _run_turn(svc, own.get(User, uid), conversation_id, text, removed, own,
                                   progress=lambda stage: events.put(("stage", {"stage": stage})),
                                   on_clause=lambda clause: events.put(("clause", clause)))
            events.put(("answer", result))
        except Exception:  # noqa: BLE001
            log.exception("Streaming chat turn failed")
            events.put(("error", {"detail": "Something went wrong on our side. Please try again."}))
        events.put(None)

    def stream():
        yield _sse("stage", {"stage": "received", "question": text, "redacted": removed})
        threading.Thread(target=work, name="chat-turn", daemon=True).start()
        while True:
            try:
                item = events.get(timeout=15)
            except queue.Empty:
                yield ": still working\n\n"                  # keeps proxies from closing a quiet connection
                continue
            if item is None:
                return
            yield _sse(*item)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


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
                          "policy_excerpt": m.meta.get("model") == "extractive" and m.meta.get("type") == "answer",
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


@router.get("/me/export")
def export_my_data(request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    """Download everything ClaimSense holds about you (DPDP Act: right of access)."""
    data = export_user(s, user, services(request).settings.chat_retention_days)
    audit.record(s, "user.data_export", user, f"user:{user.id}")
    s.commit()
    day = utcnow().strftime("%Y-%m-%d")
    return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="claimsense-my-data-{day}.json"'})


@router.delete("/me/history")
def delete_my_history(user: User = Depends(current_user), s: Session = Depends(get_db)):
    """Delete all your chats and unlink your cost-log rows (DPDP Act: right of erasure). Your account stays."""
    done = erase_history(s, user)
    audit.record(s, "user.history_deleted", user, f"user:{user.id}", done)
    s.commit()
    return {"ok": True, **done}


@router.get("/me/privacy")
def my_privacy(request: Request, user: User = Depends(current_user)):
    days = services(request).settings.chat_retention_days
    return {"retention_days": days}


@router.post("/messages/{message_id}/feedback")
def feedback(message_id: int, body: FeedbackIn, user: User = Depends(current_user), s: Session = Depends(get_db)):
    m = s.get(Message, message_id)
    if m is None or m.role != "assistant" or m.conversation.user_id != user.id:
        raise HTTPException(404, "Message not found")
    m.feedback = 1 if body.helpful else -1
    reviews.rating_changed(s, m, body.helpful, user)
    s.commit()
    return {"ok": True}


@router.get("/entitlements")
def my_entitlements(request: Request, user: User = Depends(current_user), destination: str | None = None):
    snap = services(request).kb.current()
    params = snap.params
    cities = {c for c in GAZETTEER.union(params.cities) if params.tier_of(c) in params.tiers}
    city = user.city
    if destination is not None:
        canonical = params.canonical_city(destination)
        if canonical not in cities or not user.grade:
            raise HTTPException(422, "A recognized destination and an employee grade are required.")
        city = canonical.title()
    return {"grade": user.grade, "city": city, "destinations": sorted(c.title() for c in cities),
            "tier": params.tier_label(params.tier_of(city)) if city else None,
            "kb_version": snap.version, "groups": entitlements(snap, user.grade, city)}


@router.get("/clauses/{key}")
def clause(key: str, request: Request, user: User = Depends(current_user)):
    snap = services(request).kb.current()
    c = snap.by_id.get(key)
    if c is None:
        raise HTTPException(404, "Clause not found")
    return {"id": c.id, "title": c.title, "body": c.body, "document": c.document_title, "policy": c.policy,
            "effective_from": c.effective_from, "supersedes": c.supersedes, "updated": changes.with_diff(snap.updates.get(c.id), c.body),
            "grades": snap.params.grade_range_text(c.grades), "tiers": [snap.params.tier_label(t) for t in c.tiers]}
