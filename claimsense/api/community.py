"""Community API: HR announcements, public channels, and each employee's private HR desk thread.

Everyone signed in can read announcements meant for them, chat in public channels and message HR privately.
Only HR admins can post announcements, see who acknowledged them, create or archive channels, close HR desk threads
and remove other people's messages. Messages are PII-masked before they are stored, like assistant chats.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit, holidays
from ..community import CATEGORIES, audience_matches, audience_text, clean_audience, slugify
from ..db import utcnow
from ..models import (Announcement, AnnouncementReceipt, Channel, ChannelMessage, ChannelRead, Conversation, Message,
                      User)
from ..pii import redact
from .deps import client_ip, current_user, get_db, require_admin, services
from .schemas import AnnouncementIn, AnnouncementPatch, ChannelIn, ChannelPatch, HelpdeskIn, PostIn, ReadIn

router = APIRouter(prefix="/api/community", tags=["community"])

PAGE = 50
FEED_LIMIT = 200
AUTOMATIC = {"id": None, "name": "HR team", "role": "system", "department": "Sent automatically"}   # festival wishes


def _iso(t: datetime | None) -> str | None:
    return t.isoformat() + "Z" if t else None


def _params(request: Request):
    return services(request).kb.current().params


def _tier(params, user: User) -> str | None:
    return params.tier_of(user.city) if user.city else None


def _person(u: User | None) -> dict:
    if u is None:
        return {"id": None, "name": "Former employee", "role": "employee", "department": None}
    return {"id": u.id, "name": u.name, "role": u.role, "department": u.department}


def _clean_text(text: str) -> str:
    lines = [" ".join(line.split()) for line in text.replace("\r\n", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines).strip())


def _throttle(request: Request, user: User) -> None:
    svc = services(request)
    if not svc.limiter.allow(f"community:{user.id}", svc.settings.chat_per_minute, 60):
        raise HTTPException(429, "You are posting too quickly. Please wait a moment.")


def _commit_quietly(s: Session) -> None:
    """Commit a read marker. Two tabs marking the same thing read at once is harmless, so a duplicate is ignored."""
    try:
        s.commit()
    except IntegrityError:
        s.rollback()


# ================================================================== announcements
def _visible_announcements(s: Session, user: User, tier: str | None, include_archived: bool = False) -> list[Announcement]:
    q = select(Announcement).order_by(Announcement.created_at.desc()).limit(FEED_LIMIT)
    if not (include_archived and user.role == "admin"):
        q = q.where(Announcement.archived_at.is_(None))
    return [a for a in s.scalars(q) if audience_matches(a.audience, user, tier)]


def _receipts(s: Session, user_id: int, ids: list[int]) -> dict[int, AnnouncementReceipt]:
    if not ids:
        return {}
    rows = s.scalars(select(AnnouncementReceipt).where(AnnouncementReceipt.user_id == user_id,
                                                       AnnouncementReceipt.announcement_id.in_(ids)))
    return {r.announcement_id: r for r in rows}


def _employees(s: Session, params) -> list[tuple[User, str | None]]:
    users = s.scalars(select(User).where(User.is_active.is_(True), User.role == "employee").order_by(User.name))
    return [(u, _tier(params, u)) for u in users]


def _stats(s: Session, items: list[Announcement], people: list[tuple[User, str | None]]) -> dict[int, dict]:
    """Reach, reads and acknowledgements per announcement, counting only the employees it was meant for."""
    ids = [a.id for a in items]
    got: dict[int, dict[int, AnnouncementReceipt]] = {i: {} for i in ids}
    if ids:
        for r in s.scalars(select(AnnouncementReceipt).where(AnnouncementReceipt.announcement_id.in_(ids))):
            got[r.announcement_id][r.user_id] = r
    out = {}
    for a in items:
        reach = [u.id for u, t in people if audience_matches(a.audience, u, t)]
        recs = got[a.id]
        out[a.id] = {"audience": len(reach), "read": sum(1 for uid in reach if uid in recs),
                     "acked": sum(1 for uid in reach if uid in recs and recs[uid].acked_at)}
    return out


def _announcement_out(a: Announcement, rec: AnnouncementReceipt | None, params, stats: dict | None = None) -> dict:
    edited = a.updated_at and (a.updated_at - a.created_at).total_seconds() > 60
    return {"id": a.id, "title": a.title, "body": a.body, "category": a.category,
            "category_label": CATEGORIES.get(a.category, a.category.title()), "important": a.important,
            "requires_ack": a.requires_ack, "pinned": a.pinned, "audience": a.audience or {},
            "audience_text": audience_text(a.audience, params.tier_label),
            "author": AUTOMATIC if a.auto_key and a.author is None else _person(a.author),
            "created_at": _iso(a.created_at), "edited_at": _iso(a.updated_at) if edited else None,
            "archived": a.archived_at is not None, "read": rec is not None,
            "acked_at": _iso(rec.acked_at) if rec else None, "stats": stats}


def _needs_attention(a: Announcement, rec: AnnouncementReceipt | None, user: User) -> bool:
    """Unread, or still waiting for this employee's acknowledgement (HR admins are never asked to acknowledge)."""
    return rec is None or (a.requires_ack and rec.acked_at is None and user.role != "admin")


@router.get("/announcements")
def list_announcements(request: Request, include_archived: bool = False, user: User = Depends(current_user),
                       s: Session = Depends(get_db)):
    params = _params(request)
    items = _visible_announcements(s, user, _tier(params, user), include_archived)
    recs = _receipts(s, user.id, [a.id for a in items])
    stats = _stats(s, items, _employees(s, params)) if user.role == "admin" else {}
    items.sort(key=lambda a: (not a.pinned, a.archived_at is not None, -a.created_at.timestamp()))
    return {"items": [_announcement_out(a, recs.get(a.id), params, stats.get(a.id)) for a in items],
            "categories": CATEGORIES}


def _visible_announcement(s: Session, request: Request, ann_id: int, user: User) -> Announcement:
    a = s.get(Announcement, ann_id)
    if a is None or a.archived_at is not None or not audience_matches(a.audience, user, _tier(_params(request), user)):
        raise HTTPException(404, "Announcement not found")
    return a


def _receipt(s: Session, ann_id: int, user_id: int) -> AnnouncementReceipt:
    rec = s.get(AnnouncementReceipt, (ann_id, user_id))
    if rec is None:
        rec = AnnouncementReceipt(announcement_id=ann_id, user_id=user_id)
        s.add(rec)
    return rec


@router.post("/announcements/read-all")
def read_all_announcements(request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    items = _visible_announcements(s, user, _tier(_params(request), user))
    have = _receipts(s, user.id, [a.id for a in items])
    for a in items:
        if a.id not in have:
            s.add(AnnouncementReceipt(announcement_id=a.id, user_id=user.id))
    _commit_quietly(s)
    return {"ok": True}


@router.post("/announcements/{ann_id}/ack")
def acknowledge(ann_id: int, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    a = _visible_announcement(s, request, ann_id, user)
    if not a.requires_ack:
        raise HTTPException(400, "This announcement does not ask for an acknowledgement")
    rec = _receipt(s, a.id, user.id)
    rec.acked_at = rec.acked_at or utcnow()
    s.commit()
    return {"ok": True, "acked_at": _iso(rec.acked_at)}


@router.post("/announcements")
def create_announcement(body: AnnouncementIn, request: Request, admin: User = Depends(require_admin),
                        s: Session = Depends(get_db)):
    params = _params(request)
    aud = clean_audience(body.audience.model_dump() if body.audience else None)
    a = Announcement(title=" ".join(body.title.split()), body=_clean_text(body.body), category=body.category,
                     important=body.important, requires_ack=body.requires_ack, pinned=body.pinned, audience=aud,
                     author_id=admin.id)
    if not a.title or not a.body:
        raise HTTPException(400, "Add a title and a message")
    s.add(a)
    s.flush()
    s.add(AnnouncementReceipt(announcement_id=a.id, user_id=admin.id))       # the author has read it
    people = _employees(s, params)
    reach = sum(1 for u, t in people if audience_matches(aud, u, t))
    audit.record(s, "announcement.create", admin, f"announcement:{a.id}",
                 {"title": a.title, "audience": audience_text(aud, params.tier_label), "reach": reach,
                  "requires_ack": a.requires_ack}, client_ip(request))
    s.commit()
    return _announcement_out(a, None, params, _stats(s, [a], people)[a.id])


@router.patch("/announcements/{ann_id}")
def update_announcement(ann_id: int, body: AnnouncementPatch, request: Request, admin: User = Depends(require_admin),
                        s: Session = Depends(get_db)):
    a = s.get(Announcement, ann_id)
    if a is None:
        raise HTTPException(404, "Announcement not found")
    changed = body.model_dump(exclude_none=True)
    if "title" in changed:
        a.title = " ".join(body.title.split())
    if "body" in changed:
        a.body = _clean_text(body.body)
    for k in ("category", "important", "pinned"):
        if k in changed:
            setattr(a, k, changed[k])
    if "archived" in changed:
        a.archived_at = (a.archived_at or utcnow()) if body.archived else None
    if {"title", "body", "category"} & changed.keys():
        a.updated_at = utcnow()
    action = "announcement.archive" if changed.get("archived") else "announcement.update"
    audit.record(s, action, admin, f"announcement:{a.id}", {"title": a.title, "changed": sorted(changed)},
                 client_ip(request))
    s.commit()
    params = _params(request)
    return _announcement_out(a, None, params, _stats(s, [a], _employees(s, params))[a.id])


@router.get("/announcements/{ann_id}/receipts")
def announcement_receipts(ann_id: int, request: Request, admin: User = Depends(require_admin),
                          s: Session = Depends(get_db)):
    a = s.get(Announcement, ann_id)
    if a is None:
        raise HTTPException(404, "Announcement not found")
    recs = {r.user_id: r for r in s.scalars(select(AnnouncementReceipt)
                                            .where(AnnouncementReceipt.announcement_id == a.id))}
    people = [u for u, t in _employees(s, _params(request)) if audience_matches(a.audience, u, t)]
    rows = [{"id": u.id, "name": u.name, "department": u.department, "grade": u.grade, "city": u.city,
             "read_at": _iso(recs[u.id].read_at) if u.id in recs else None,
             "acked_at": _iso(recs[u.id].acked_at) if u.id in recs else None} for u in people]
    done = (lambda r: r["acked_at"]) if a.requires_ack else (lambda r: r["read_at"])
    rows.sort(key=lambda r: (bool(done(r)), r["name"]))
    return {"title": a.title, "requires_ack": a.requires_ack, "audience": len(rows),
            "read": sum(1 for r in rows if r["read_at"]), "acked": sum(1 for r in rows if r["acked_at"]), "people": rows}


@router.get("/audience")
def audience(request: Request, grades: str = "", tiers: str = "", departments: str = "",
             admin: User = Depends(require_admin), s: Session = Depends(get_db)):
    """How many employees an audience reaches, plus the choices for building one."""
    params = _params(request)
    split = lambda v: [x for x in (p.strip() for p in v.split(",")) if x]  # noqa: E731
    aud = clean_audience({"grades": split(grades), "tiers": split(tiers), "departments": split(departments)})
    people = _employees(s, params)
    depts = sorted({(u.department or "").strip() for u, _ in people if (u.department or "").strip()}, key=str.lower)
    return {"count": sum(1 for u, t in people if audience_matches(aud, u, t)), "total": len(people),
            "text": audience_text(aud, params.tier_label),
            "options": {"grades": params.grades, "tiers": [{"value": t, "label": params.tier_label(t)} for t in params.tiers],
                        "departments": depts}}


# ================================================================== newsletter
@router.get("/newsletter")
def newsletter(request: Request, year: int | None = None, user: User = Depends(current_user),
               s: Session = Depends(get_db)):
    """One year on a page: its festivals and public holidays, and the announcements this person could see."""
    today = holidays.today_in_india()
    years = holidays.years(today)
    year = today.year if year is None else year
    if year not in years:
        raise HTTPException(404, "There is no newsletter for that year")
    start, end = (datetime(y, 1, 1, tzinfo=holidays.INDIA).replace(tzinfo=None) - holidays.INDIA.utcoffset(None)
                  for y in (year, year + 1))
    tier = _tier(_params(request), user)
    news = s.scalars(select(Announcement).where(
        Announcement.archived_at.is_(None), Announcement.auto_key.is_(None),      # a wish repeats its holiday
        Announcement.created_at >= start, Announcement.created_at < end).order_by(Announcement.created_at))
    ahead = [h for y in (today.year, today.year + 1) for h in holidays.for_year(y) if h["date"] >= today]
    out = lambda h: {**h, "date": h["date"].isoformat()}  # noqa: E731
    return {"year": year, "years": years, "today": today.isoformat(), "next": out(ahead[0]), "coming": [out(h) for h in ahead[:4]],
            "complete": year in holidays.DATES, "holidays": [out(h) for h in holidays.for_year(year)],
            "news": [{"id": a.id, "title": a.title, "body": a.body, "category": a.category,
                      "category_label": CATEGORIES.get(a.category, a.category.title()), "created_at": _iso(a.created_at),
                      "date": (a.created_at + timedelta(hours=5, minutes=30)).date().isoformat()}
                     for a in news if audience_matches(a.audience, user, tier)]}


# ================================================================== channels
def _can_see(ch: Channel, user: User) -> bool:
    if user.role == "admin":
        return True
    if ch.kind == "helpdesk":
        return ch.owner_id == user.id
    return not ch.archived


def _get_channel(s: Session, channel_id: int, user: User) -> Channel:
    ch = s.get(Channel, channel_id)
    if ch is None or not _can_see(ch, user):
        raise HTTPException(404, "Channel not found")
    return ch


def _visible_channels(s: Session, user: User) -> list[Channel]:
    q = select(Channel)
    if user.role != "admin":
        q = q.where(or_(and_(Channel.kind == "public", Channel.archived.is_(False)),
                        and_(Channel.kind == "helpdesk", Channel.owner_id == user.id)))
    return list(s.scalars(q))


def _unread(s: Session, user: User, ids: list[int]) -> dict[int, int]:
    if not ids:
        return {}
    rows = s.execute(
        select(ChannelMessage.channel_id, func.count(ChannelMessage.id))
        .outerjoin(ChannelRead, and_(ChannelRead.channel_id == ChannelMessage.channel_id, ChannelRead.user_id == user.id))
        .where(ChannelMessage.channel_id.in_(ids), ChannelMessage.deleted_at.is_(None),
               or_(ChannelMessage.author_id.is_(None), ChannelMessage.author_id != user.id),
               ChannelMessage.id > func.coalesce(ChannelRead.last_read_id, 0))
        .group_by(ChannelMessage.channel_id))
    return {cid: n for cid, n in rows}


def _last_messages(s: Session, ids: list[int]) -> dict[int, ChannelMessage]:
    if not ids:
        return {}
    last_ids = s.scalars(select(func.max(ChannelMessage.id)).where(ChannelMessage.channel_id.in_(ids),
                                                                   ChannelMessage.deleted_at.is_(None))
                         .group_by(ChannelMessage.channel_id)).all()
    return {m.channel_id: m for m in s.scalars(select(ChannelMessage).where(ChannelMessage.id.in_(last_ids)))}


def _channel_out(ch: Channel, viewer: User, unread: int = 0, last: ChannelMessage | None = None) -> dict:
    out = {"id": ch.id, "kind": ch.kind, "slug": ch.slug, "name": ch.name, "description": ch.description,
           "status": ch.status, "archived": ch.archived, "unread": unread,
           "last_message_at": _iso(ch.last_message_at),
           "last": {"author": _person(last.author)["name"], "body": last.body[:140], "at": _iso(last.created_at)}
           if last else None}
    if ch.kind == "helpdesk":
        out["owner"] = _person(ch.owner) | ({"grade": ch.owner.grade, "city": ch.owner.city} if ch.owner else {})
        out["name"] = "HR desk" if viewer.role != "admin" else out["owner"]["name"]
        out["description"] = ("Private: only you and the HR team can see this" if viewer.role != "admin"
                              else "Private thread with this employee")
    return out


def _message_out(m: ChannelMessage, viewer: User) -> dict:
    deleted = m.deleted_at is not None
    return {"id": m.id, "author": _person(m.author), "mine": m.author_id == viewer.id, "deleted": deleted,
            "body": "" if deleted else m.body, "redacted": [] if deleted else (m.meta or {}).get("redacted", []),
            "from_assistant": None if deleted else (m.meta or {}).get("from_assistant"),
            "created_at": _iso(m.created_at)}


@router.get("/channels")
def list_channels(user: User = Depends(current_user), s: Session = Depends(get_db)):
    chans = _visible_channels(s, user)
    ids = [c.id for c in chans]
    unread, last = _unread(s, user, ids), _last_messages(s, ids)
    public = sorted((c for c in chans if c.kind == "public"), key=lambda c: (c.archived, c.name.lower()))
    desk = sorted((c for c in chans if c.kind == "helpdesk"),
                  key=lambda c: (c.status != "open", -(c.last_message_at or c.created_at).timestamp()))
    return {"channels": [_channel_out(c, user, unread.get(c.id, 0), last.get(c.id)) for c in public],
            "helpdesk": [_channel_out(c, user, unread.get(c.id, 0), last.get(c.id)) for c in desk]}


@router.get("/channels/{channel_id}/messages")
def channel_messages(channel_id: int, after: int | None = None, before: int | None = None, limit: int = PAGE,
                     user: User = Depends(current_user), s: Session = Depends(get_db)):
    ch = _get_channel(s, channel_id, user)
    limit = max(1, min(limit, 100))
    q = select(ChannelMessage).where(ChannelMessage.channel_id == ch.id)
    if after is not None:                    # polling for new messages: oldest first
        rows = list(s.scalars(q.where(ChannelMessage.id > after).order_by(ChannelMessage.id).limit(200)))
        has_more = None
    else:                                    # the latest page, or the page before an id
        if before is not None:
            q = q.where(ChannelMessage.id < before)
        rows = list(s.scalars(q.order_by(ChannelMessage.id.desc()).limit(limit + 1)))
        has_more = len(rows) > limit
        rows = rows[:limit][::-1]
    return {"channel": _channel_out(ch, user), "messages": [_message_out(m, user) for m in rows], "has_more": has_more}


def _post(s: Session, ch: Channel, user: User, text: str, meta: dict | None = None) -> ChannelMessage:
    text, removed = redact(_clean_text(text))
    if not text:
        raise HTTPException(400, "Type a message first")
    m = ChannelMessage(channel_id=ch.id, author_id=user.id, body=text,
                       meta={**(meta or {}), **({"redacted": removed} if removed else {})})
    s.add(m)
    ch.last_message_at = utcnow()
    if ch.kind == "helpdesk" and user.id == ch.owner_id:
        ch.status = "open"                   # a new question reopens a resolved thread
    s.flush()
    mark = s.get(ChannelRead, (ch.id, user.id))
    if mark is None:
        s.add(ChannelRead(channel_id=ch.id, user_id=user.id, last_read_id=m.id))
    else:
        mark.last_read_id = max(mark.last_read_id, m.id)
    return m


@router.post("/channels/{channel_id}/messages")
def post_message(channel_id: int, body: PostIn, request: Request, user: User = Depends(current_user),
                 s: Session = Depends(get_db)):
    _throttle(request, user)
    ch = _get_channel(s, channel_id, user)
    if ch.archived:
        raise HTTPException(409, "This channel is archived")
    m = _post(s, ch, user, body.body)
    s.commit()
    return _message_out(m, user)


@router.post("/channels/{channel_id}/read")
def mark_read(channel_id: int, body: ReadIn, user: User = Depends(current_user), s: Session = Depends(get_db)):
    ch = _get_channel(s, channel_id, user)
    top = s.scalar(select(func.max(ChannelMessage.id)).where(ChannelMessage.channel_id == ch.id)) or 0
    upto = min(body.last_id, top)
    mark = s.get(ChannelRead, (ch.id, user.id))
    if mark is None:
        s.add(ChannelRead(channel_id=ch.id, user_id=user.id, last_read_id=upto))
    else:
        mark.last_read_id = max(mark.last_read_id, upto)
    _commit_quietly(s)
    return {"ok": True}


@router.delete("/messages/{message_id}")
def delete_message(message_id: int, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    m = s.get(ChannelMessage, message_id)
    if m is None or m.deleted_at is not None or not _can_see(s.get(Channel, m.channel_id), user):
        raise HTTPException(404, "Message not found")
    if m.author_id != user.id and user.role != "admin":
        raise HTTPException(403, "You can only remove your own messages")
    if m.author_id != user.id:
        audit.record(s, "channel.message_removed", user, f"channel:{m.channel_id}",
                     {"author": _person(m.author)["name"], "excerpt": m.body[:80]}, client_ip(request))
    m.deleted_at, m.body, m.meta = utcnow(), "", {}
    s.commit()
    return {"ok": True}


@router.post("/channels")
def create_channel(body: ChannelIn, request: Request, admin: User = Depends(require_admin),
                   s: Session = Depends(get_db)):
    name = " ".join(body.name.split())
    slug = slugify(name)
    if slug.startswith("hr-desk") or s.scalar(select(Channel.id).where(Channel.slug == slug)):
        raise HTTPException(409, "A channel with that name already exists")
    ch = Channel(kind="public", slug=slug, name=name, description=(body.description or "").strip() or None,
                 created_by=admin.id)
    s.add(ch)
    s.flush()
    audit.record(s, "channel.create", admin, f"channel:{ch.id}", {"name": name}, client_ip(request))
    s.commit()
    return _channel_out(ch, admin)


@router.patch("/channels/{channel_id}")
def update_channel(channel_id: int, body: ChannelPatch, request: Request, admin: User = Depends(require_admin),
                   s: Session = Depends(get_db)):
    ch = _get_channel(s, channel_id, admin)
    changed = body.model_dump(exclude_none=True)
    if ch.kind == "helpdesk":
        if changed.keys() - {"status"}:
            raise HTTPException(400, "An HR desk thread can only be marked resolved or reopened")
        ch.status = body.status or ch.status
    else:
        if "status" in changed:
            raise HTTPException(400, "Only HR desk threads have a status")
        if "name" in changed:
            ch.name = " ".join(body.name.split())
        if "description" in changed:
            ch.description = body.description.strip() or None
        if "archived" in changed:
            ch.archived = body.archived
    audit.record(s, "channel.update", admin, f"channel:{ch.id}", {"name": ch.name, **changed}, client_ip(request))
    s.commit()
    return _channel_out(ch, admin)


# ================================================================== HR desk
def _helpdesk_channel(s: Session, user: User) -> Channel:
    slug = f"hr-desk-{user.id}"
    ch = s.scalars(select(Channel).where(Channel.slug == slug)).first()
    if ch is None:
        ch = Channel(kind="helpdesk", slug=slug, name=f"HR desk · {user.name}"[:80], owner_id=user.id)
        s.add(ch)
        try:
            s.flush()
        except IntegrityError:               # the same person opened it from two tabs at once
            s.rollback()
            ch = s.scalars(select(Channel).where(Channel.slug == slug)).one()
    return ch


def _assistant_context(s: Session, message_id: int, user: User) -> dict:
    """The question and the assistant's reply an employee wants HR to look at (only from their own chats)."""
    reply = s.get(Message, message_id)
    if reply is None or reply.role != "assistant":
        raise HTTPException(404, "Message not found")
    conv = s.get(Conversation, reply.conversation_id)
    if conv is None or conv.user_id != user.id or conv.channel != "employee":
        raise HTTPException(404, "Message not found")
    question = s.scalars(select(Message).where(Message.conversation_id == conv.id, Message.role == "user",
                                               Message.id < reply.id).order_by(Message.id.desc())).first()
    meta = reply.meta or {}
    return {"question": question.content if question else "", "answer": reply.content, "type": meta.get("type"),
            "citations": [c.get("id") for c in meta.get("citations", []) if isinstance(c, dict)]}


@router.post("/helpdesk")
def ask_hr(body: HelpdeskIn, request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    """Start (or continue) the employee's private thread with HR, optionally quoting an assistant answer."""
    if user.role == "admin":
        raise HTTPException(400, "HR admins reply inside an employee's HR desk thread")
    _throttle(request, user)
    context = _assistant_context(s, body.assistant_message_id, user) if body.assistant_message_id else None
    text = body.body.strip() or (context or {}).get("question", "")
    if not text:
        raise HTTPException(400, "Type a message first")
    ch = _helpdesk_channel(s, user)
    m = _post(s, ch, user, text, {"from_assistant": context} if context else None)
    s.commit()
    return {"channel_id": ch.id, "message": _message_out(m, user)}


@router.get("/summary")
def summary(request: Request, user: User = Depends(current_user), s: Session = Depends(get_db)):
    """Unread counts for the badges. Polled by the web app, so it stays cheap."""
    items = _visible_announcements(s, user, _tier(_params(request), user))
    recs = _receipts(s, user.id, [a.id for a in items])
    chans = _visible_channels(s, user)
    unread = _unread(s, user, [c.id for c in chans])
    out = {"announcements": sum(1 for a in items if _needs_attention(a, recs.get(a.id), user)),
           "pending_ack": 0 if user.role == "admin" else
           sum(1 for a in items if a.requires_ack and not (recs.get(a.id) and recs[a.id].acked_at)),
           "channels": sum(unread.get(c.id, 0) for c in chans if c.kind == "public"),
           "helpdesk": sum(unread.get(c.id, 0) for c in chans if c.kind == "helpdesk")}
    if user.role == "admin":
        out["open_threads"] = sum(1 for c in chans if c.kind == "helpdesk" and c.status == "open")
    return out
