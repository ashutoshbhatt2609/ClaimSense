"""Data retention and employees' rights over their own data (India's DPDP Act 2023: access and erasure).

* Retention: chats older than CHAT_RETENTION_DAYS are deleted automatically, and the cost-log rows for them are
  anonymised (question text and user removed). Costs, outcomes and token counts stay, so dashboards and the cost
  per conversation are unaffected.
* Access: an employee can download everything ClaimSense holds about them as one JSON file.
* Erasure: an employee can delete their whole chat history in one step; their cost-log rows are anonymised the
  same way. The audit log keeps only the fact that it happened (no content).

* Review queue: an item goes with its chat. Once HR has turned one into a test case, only the masked question and the
  expected answer stay, with no link to the chat or the person.

Messages are already masked before they are stored (pii.py), so even before deletion no phone numbers, IDs,
names or addresses sit in these tables.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from .db import utcnow
from .models import ChannelMessage, Conversation, ConversationState, LeaveRequest, Message, ReviewItem, Turn, User


def _delete_conversations(s: Session, conv_ids: list[str]) -> int:
    """Delete conversations, their messages and their working memory (explicitly: SQLite may not cascade)."""
    n = 0
    for i in range(0, len(conv_ids), 500):
        chunk = conv_ids[i:i + 500]
        s.execute(delete(Message).where(Message.conversation_id.in_(chunk)))
        s.execute(delete(ConversationState).where(ConversationState.conv_id.in_(chunk)))
        s.execute(delete(ReviewItem).where(ReviewItem.conversation_id.in_(chunk), ReviewItem.status != "corrected"))
        s.execute(update(ReviewItem).where(ReviewItem.conversation_id.in_(chunk))
                  .values(conversation_id=None, message_id=None, answer=""))
        n += s.execute(delete(Conversation).where(Conversation.id.in_(chunk))).rowcount or 0
    return n


def _anonymise_turns(s: Session, *where) -> int:
    return s.execute(update(Turn).where(*where).where(or_(Turn.user_id.is_not(None), Turn.question != ""))
                     .values(user_id=None, question="", standalone="")).rowcount or 0


def apply_retention(s: Session, days: int) -> dict:
    """Delete chats untouched for `days` days and anonymise their cost-log rows. days <= 0 keeps everything."""
    if days <= 0:
        return {"conversations_deleted": 0, "turns_anonymised": 0}
    cutoff = utcnow() - timedelta(days=days)
    ids = list(s.scalars(select(Conversation.id).where(Conversation.updated_at < cutoff)))
    deleted = _delete_conversations(s, ids)
    s.execute(delete(ConversationState).where(ConversationState.updated_at < cutoff))
    anon = _anonymise_turns(s, Turn.ts < cutoff, Turn.run == "live")
    return {"conversations_deleted": deleted, "turns_anonymised": anon}


def export_user(s: Session, user: User, retention_days: int) -> dict:
    """Everything ClaimSense holds about this person, in one document."""
    convs = s.scalars(select(Conversation).where(Conversation.user_id == user.id).order_by(Conversation.created_at))
    posts = s.scalars(select(ChannelMessage).where(ChannelMessage.author_id == user.id, ChannelMessage.deleted_at.is_(None))
                      .order_by(ChannelMessage.id))
    turns = s.scalar(select(func.count(Turn.id)).where(Turn.user_id == user.id)) or 0
    iso = lambda d: d.isoformat() + "Z" if d else None   # noqa: E731
    return {
        "exported_at": iso(utcnow()),
        "about": "Your data in ClaimSense. Messages were masked (phone, ID, bank, name and address details removed) "
                 "before they were stored.",
        "retention": (f"Chats are deleted automatically after {retention_days} days without activity."
                      if retention_days > 0 else "Chats are kept until you or HR delete them."),
        "profile": {"name": user.name, "email": user.email, "role": user.role, "grade": user.grade, "city": user.city,
                    "department": user.department, "employee_code": user.employee_code,
                    "created_at": iso(user.created_at), "last_login_at": iso(user.last_login_at),
                    "google_sign_in_linked": bool(user.google_sub)},
        "conversations": [{"id": c.id, "channel": c.channel, "title": c.title, "created_at": iso(c.created_at),
                           "messages": [{"role": m.role, "text": m.content, "at": iso(m.created_at),
                                         "removed_before_storing": m.meta.get("redacted", []) if m.role == "user" else None,
                                         "sources": [x.get("id") for x in m.meta.get("citations", [])]
                                         if m.role == "assistant" else None,
                                         "your_rating": {1: "helpful", -1: "not helpful"}.get(m.feedback)}
                                        for m in c.messages]} for c in convs],
        "community_posts": [{"channel_id": p.channel_id, "text": p.body, "at": iso(p.created_at)} for p in posts],
        "leave_requests": [{"type": r.kind, "from": r.start_on, "to": r.end_on, "working_days": r.days, "reason": r.reason,
                            "status": r.status, "decided_by": r.reviewer, "hr_note": r.decision_note,
                            "requested_at": iso(r.requested_at)}
                           for r in s.scalars(select(LeaveRequest).where(LeaveRequest.user_id == user.id).order_by(LeaveRequest.id))],
        "cost_log_rows_linked_to_you": turns,
    }


def erase_history(s: Session, user: User) -> dict:
    """Delete all of this person's chats and anonymise their cost-log rows. Their account and posts are untouched."""
    ids = list(s.scalars(select(Conversation.id).where(Conversation.user_id == user.id)))
    return {"conversations_deleted": _delete_conversations(s, ids),
            "turns_anonymised": _anonymise_turns(s, Turn.user_id == user.id)}
