"""Pilot metrics for HR (add-on API). Read-only: it only queries tables the core app already writes.

GET /api/addons/pilot?days=30   (HR admins only)

  adoption       employees who used the assistant / all employees
  deflection     questions answered without HR, refused, fell back
  escalations    HR desk threads, questions sent from the assistant, time to first HR reply, resolved
  satisfaction   thumbs up / down on answers
  announcements  audience, read and acknowledged, per announcement
  cost           core receipt from the ledger + energy + HR time measured from HR desk replies
  savings        HR hours and money saved against answering every question by hand
"""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import timedelta

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from claimsense.api.deps import get_db, require_admin, services
from claimsense.community import audience_matches
from claimsense.costs import COMPONENTS, VARIABLE
from claimsense.db import utcnow
from claimsense.models import (Announcement, AnnouncementReceipt, Channel, ChannelMessage, Conversation, Message,
                               Turn, User)

from . import costs_plus

router = APIRouter(prefix="/api/addons", tags=["add-ons"])


def _hours(td) -> float:
    return td.total_seconds() / 3600


@router.get("/pilot")
def pilot(request: Request, days: int = Query(30, ge=1, le=365), _: User = Depends(require_admin),
          s: Session = Depends(get_db)):
    svc = services(request)
    st = svc.settings
    a = costs_plus.Assumptions()
    since = utcnow() - timedelta(days=days)

    employees = s.scalars(select(User).where(User.role == "employee", User.is_active.is_(True))).all()
    admins = {u for (u,) in s.execute(select(User.id).where(User.role == "admin"))}

    # ---- questions and outcomes (cost ledger, live traffic only) ----
    turns = s.scalars(select(Turn).where(Turn.run == "live", Turn.ts >= since)).all()
    emp_ids = {u.id for u in employees}
    emp_turns = [t for t in turns if t.user_id in emp_ids] or turns
    outcomes = Counter(t.outcome for t in emp_turns)
    n_q = len(emp_turns)
    answered = outcomes.get("answer", 0)
    unanswered = outcomes.get("refuse", 0) + outcomes.get("fallback", 0)
    active = {t.user_id for t in emp_turns if t.user_id}
    convs = len({t.conv_id for t in emp_turns})

    daily = defaultdict(lambda: {"questions": 0, "answered": 0})
    for t in emp_turns:
        d = daily[t.ts.date().isoformat()]
        d["questions"] += 1
        d["answered"] += t.outcome == "answer"

    # ---- satisfaction (thumbs on assistant answers) ----
    fb = Counter(v for (v,) in s.execute(
        select(Message.feedback).join(Conversation, Conversation.id == Message.conversation_id)
        .where(Message.role == "assistant", Message.feedback.is_not(None), Message.created_at >= since,
               Conversation.channel == "employee")))
    rated = fb.get(1, 0) + fb.get(-1, 0)

    # ---- HR desk ----
    desks = s.scalars(select(Channel).where(Channel.kind == "helpdesk")).all()
    desk_ids = [c.id for c in desks]
    msgs = s.scalars(select(ChannelMessage).where(ChannelMessage.channel_id.in_(desk_ids),
                                                  ChannelMessage.created_at >= since,
                                                  ChannelMessage.deleted_at.is_(None))
                     .order_by(ChannelMessage.channel_id, ChannelMessage.id)).all() if desk_ids else []
    by_ch = defaultdict(list)
    for m in msgs:
        by_ch[m.channel_id].append(m)
    waits, hr_replies, from_assistant, threads_active = [], 0, 0, 0
    for ch_msgs in by_ch.values():
        threads_active += 1
        pending = None
        for m in ch_msgs:
            is_hr = m.author_id in admins
            if is_hr:
                hr_replies += 1
                if pending is not None:
                    waits.append(_hours(m.created_at - pending))
                    pending = None
            else:
                from_assistant += bool((m.meta or {}).get("from_assistant"))
                pending = pending or m.created_at
    open_threads = sum(c.status == "open" and not c.archived for c in desks)
    resolved = sum(c.status == "resolved" for c in desks if c.id in by_ch)

    # ---- announcements ----
    params = svc.kb.current().params
    anns = s.scalars(select(Announcement).where(Announcement.archived_at.is_(None), Announcement.created_at >= since)
                     .order_by(Announcement.created_at.desc())).all()
    receipts = defaultdict(dict)
    if anns:
        for r in s.scalars(select(AnnouncementReceipt).where(
                AnnouncementReceipt.announcement_id.in_([x.id for x in anns]))):
            receipts[r.announcement_id][r.user_id] = r
    ann_rows = []
    for x in anns:
        aud = [u for u in employees if audience_matches(x.audience, u, params.tier_of(u.city))]
        rec = receipts[x.id]
        read = sum(u.id in rec for u in aud)
        acked = sum(u.id in rec and rec[u.id].acked_at is not None for u in aud)
        ann_rows.append({"id": x.id, "title": x.title, "created_at": x.created_at.isoformat() + "Z",
                         "requires_ack": x.requires_ack, "audience": len(aud), "read": read, "acked": acked,
                         "read_rate": read / len(aud) if aud else 0.0,
                         "ack_rate": acked / len(aud) if aud and x.requires_ack else None})
    total_aud = sum(r["audience"] for r in ann_rows)

    # ---- cost: ledger + energy + measured HR time ----
    comp = {c: sum(getattr(t, c) for t in emp_turns) for c in COMPONENTS}
    core_total = sum(comp.values())
    energy_inr = sum(costs_plus.energy({c: getattr(t, c) for c in COMPONENTS}, st, a)["inr"] for t in emp_turns)
    hr_minutes = hr_replies * a.minutes_per_hr_reply
    hr_inr = hr_minutes / 60 * a.hr_inr_per_hour
    full = core_total + energy_inr + hr_inr
    manual_minutes = n_q * a.minutes_per_manual_answer
    manual_inr = manual_minutes / 60 * a.hr_inr_per_hour

    return {
        "days": days, "since": since.isoformat() + "Z",
        "adoption": {"employees": len(employees), "active": len(active),
                     "rate": len(active) / len(employees) if employees else 0.0,
                     "conversations": convs, "questions": n_q,
                     "questions_per_active": n_q / len(active) if active else 0.0},
        "deflection": {"answered": answered, "clarify": outcomes.get("clarify", 0),
                       "refused": outcomes.get("refuse", 0), "fallback": outcomes.get("fallback", 0),
                       "answered_rate": answered / max(1, answered + unanswered),
                       "cache_hit_rate": sum(t.cache_hit for t in emp_turns) / max(1, n_q)},
        "escalations": {"threads_active": threads_active, "from_assistant": from_assistant,
                        "hr_replies": hr_replies, "open": open_threads, "resolved": resolved,
                        "escalation_rate": from_assistant / max(1, n_q),
                        "median_hours_to_reply": statistics.median(waits) if waits else None},
        "satisfaction": {"up": fb.get(1, 0), "down": fb.get(-1, 0),
                         "rate": fb.get(1, 0) / rated if rated else None},
        "announcements": {"items": ann_rows, "audience": total_aud,
                          "read_rate": sum(r["read"] for r in ann_rows) / total_aud if total_aud else None,
                          "ack_rate": (sum(r["acked"] for r in ann_rows if r["requires_ack"]) /
                                       max(1, sum(r["audience"] for r in ann_rows if r["requires_ack"])))
                          if any(r["requires_ack"] for r in ann_rows) else None},
        "cost": {"components": comp, "core": core_total, "variable": sum(comp[c] for c in VARIABLE),
                 "energy": energy_inr, "hr_support": hr_inr, "full": full,
                 "per_question": full / n_q if n_q else 0.0, "per_conversation": full / convs if convs else 0.0,
                 "infra_lines": costs_plus.infra_lines(st, a)},
        "savings": {"manual_hours": manual_minutes / 60, "hr_hours_spent": hr_minutes / 60,
                    "hours_saved": (manual_minutes - hr_minutes) / 60, "manual_inr": manual_inr,
                    "inr_saved": manual_inr - full,
                    "monthly_inr_saved": (manual_inr - full) * 30 / days},
        "daily": [{"date": k, **v} for k, v in sorted(daily.items())],
        "assumptions": {k: v for k, v in a.to_dict().items() if k != "infra_split"},
    }
