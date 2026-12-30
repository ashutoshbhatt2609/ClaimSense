"""Sample data, so no page is empty when the product is shown.

It runs once for a database (the `demo_fill` config entry remembers it) and only ever adds rows. Set DEMO_DATA=0 to
switch it off. The sample employees get a password only where DEMO_EMPLOYEE_PASSWORD is set outside production, so on a
live site nobody can sign in as them. Every number on the pages is still worked out from these rows by the real code.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from . import audit, claims, holidays, leave
from .db import utcnow
from .models import (Announcement, Channel, ChannelMessage, ConfigEntry, ExpenseBill, LeaveRequest, PerfGoal, Project, User)
from .security import hash_password

log = logging.getLogger("claimsense.demo")

# email, name, index into the company's grade list, city, department, code, shift
PEOPLE = [
    ("asha.rao@example.com", "Asha Rao", 1, "Bengaluru", "Engineering", "E1001", "day"),
    ("vikram.shetty@example.com", "Vikram Shetty", 2, "Mysuru", "Sales", "E1002", "night"),
    ("meera.iyer@example.com", "Meera Iyer", 4, "Mumbai", "Finance", "E1003", "day"),
    ("rahul.nair@example.com", "Rahul Nair", 1, "Pune", "Operations", "E1004", "night"),
    ("sana.khan@example.com", "Sana Khan", 2, "Hyderabad", "Engineering", "E1005", "day"),
    ("arjun.das@example.com", "Arjun Das", 0, "Chennai", "Sales", "E1006", "day"),
]

# who, days ago, category, city, rupees, nights, vendor, what it was for, status, HR's reason
CLAIMS = [
    (0, 3, "hotel", "Pune", 5800, 1, "Lake View Residency", "One night in Pune for the customer workshop", "pending", None),
    (1, 5, "travel", "Mysuru", 1240, None, "City Cabs", "Cab to the distributor meeting and back", "pending", None),
    (4, 8, "meals", "Hyderabad", 860, None, "Deccan Kitchen", "Dinner with the vendor team after the review", "pending", None),
    (2, 12, "office", "Mumbai", 2150, None, "Paper Point", "Files and labels for the audit papers", "approved",
     "Within the limit and the bill matches."),
    (3, 15, "travel", "Pune", 3400, None, "Sahyadri Travels", "Bus tickets for the warehouse visit", "approved",
     "Approved. Trip was planned with the team."),
    (5, 18, "meals", "Chennai", 4200, None, "Marina Grill", "Team lunch", "rejected",
     "A team lunch needs approval before the day. Please ask first next time."),
]

# who, first day (days from today), calendar days, kind, reason, status, HR's reason
LEAVES = [
    (0, 6, 2, "earned", "Family function in Mysuru", "pending", None),
    (4, 3, 1, "casual", "Bank work that needs a weekday", "pending", None),
    (1, -9, 2, "sick", "Fever, the doctor advised two days of rest", "approved", "Get well soon."),
    (2, 20, 3, "earned", "Short trip with family", "approved", "Approved. The closing work is covered."),
    (3, 2, 5, "casual", "Personal work", "rejected", "Two people in Operations are already away that week. Please pick other dates."),
]

# title, body, category, important, needs a tick, pinned, days ago
NEWS = [
    ("Claims for December close on 5 January", "Please send every December bill by 5 January. A bill sent later needs a reason, "
     "and HR decides on it one by one.", "payroll", True, True, True, 1),
    ("Hotel limits updated for Tier-1 cities", "The policy has new hotel limits for Tier-1 cities. Ask the assistant for your own "
     "limit before you book. The old wording is shown crossed out under the new one.", "policy", False, False, False, 3),
    ("Day and night shift lists for January", "Your team leader has the shift list for January. Tell HR this week if a date does "
     "not work for you.", "general", False, False, False, 5),
    ("Quarterly town hall on 9 January", "The town hall is on 9 January at 4 pm in the main hall. Night shift can join on the "
     "call. Send your questions to HR before the day.", "event", False, False, False, 7),
    ("Salary slips for December are ready", "December salary slips are ready. Message HR in private if a number looks wrong.",
     "payroll", False, False, False, 10),
    ("Health camp on 16 January", "A free health check is planned on 16 January, 10 am to 2 pm. Give your name to HR by "
     "12 January.", "event", False, False, False, 12),
]

# channel -> (who (-1 = HR), hours ago, words)
TALK = {
    "general": [
        (-1, 70, "Welcome, everyone. Use this channel for anything the whole company should see."),
        (0, 52, "The new claims screen goes to testing this week. Tell me if you want to try it early."),
        (2, 49, "Finance will need the test bills by Thursday, please."),
        (3, 28, "Night shift: the Pune warehouse visit moved to Friday."),
        (4, 9, "Thanks to Vikram for covering the customer call yesterday."),
        (1, 6, "Happy to help. Notes from the call are with the sales team."),
    ],
    "travel-and-claims": [
        (1, 60, "Does a cab from the airport count as travel or as local transport?"),
        (-1, 58, "Travel. Keep the bill and write the trip in the reason box."),
        (5, 31, "I lost a parking slip. Can I still claim it?"),
        (-1, 30, "Yes, use the lost receipt box on the claim form. There is a limit on how many you can use in a quarter."),
        (0, 12, "Tip: ask the assistant for your hotel limit before you book. It saved me a rejected claim."),
    ],
}


def _pdf(lines: list[str]) -> bytes:
    """A one-page text PDF, so a sample claim has a receipt to open."""
    safe = [line.encode("latin-1", "replace").decode("latin-1").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            for line in lines]
    text = "BT /F1 13 Tf 60 760 Td 18 TL " + " ".join(f"({line}) Tj T*" for line in safe) + " ET"
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 420 800] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text), text.encode("latin-1")),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, start)
    return bytes(out)


def _working(day: date, step: int = 1) -> date:
    while not leave.count(day, day)["days"]:
        day += timedelta(days=step)
    return day


def _people(svc, s, grades: list[str]) -> list[User]:
    st, out = svc.settings, []
    password = hash_password(st.demo_password) if st.demo_password and not st.is_production else None
    for email, name, g, city, dept, code, shift in PEOPLE:
        user = s.scalars(select(User).where(User.email == email)).first()
        if user is None:
            user = User(email=email, name=name, role="employee", grade=grades[min(g, len(grades) - 1)] if grades else None,
                        city=city, department=dept, employee_code=code, password_hash=password)
            s.add(user)
        user.shift = user.shift or shift
        out.append(user)
    s.flush()
    return out


def _claims(svc, s, people: list[User], hr: User, today: date) -> int:
    from .api.bills import check_limit                    # here, not at the top: the API imports the services

    snap, now, added = svc.kb.current(), utcnow(), 0
    for i, (who, ago, category, city, rupees, nights, vendor, purpose, status, note) in enumerate(CLAIMS, 1):
        user, spent = people[who], today - timedelta(days=ago)
        data = _pdf([vendor, city, "", f"Bill no. S-{1040 + i}", f"Date: {spent.strftime('%d %b %Y')}", "",
                     purpose, "", f"Total: Rs {rupees:,}.00", "", "Sample receipt, made for showing the product."])
        bill = ExpenseBill(user_id=user.id, employee=user.email, team=user.department or "Unassigned", spent_on=spent.isoformat(),
                           paise=rupees * 100, category=category, version=snap.version, nights=nights, vendor=vendor,
                           purpose=purpose, receipt=data, mime="application/pdf", digest=hashlib.sha256(data).hexdigest(),
                           check=check_limit(snap, user, category, city, Decimal(rupees), nights)["text"], status=status,
                           submitted_at=now - timedelta(days=ago - 1, hours=3 * i))
        if status != "pending":
            bill.reviewer, bill.decision_note = hr.email, note
            bill.decided_at = min(bill.submitted_at + timedelta(days=1), now)
        s.add(bill)
        added += 1
    return added


def _leaves(s, people: list[User], hr: User, today: date) -> int:
    now, added = utcnow(), 0
    for who, first, span, kind, reason, status, note in LEAVES:
        user = people[who]
        start = _working(today + timedelta(days=first))
        end = _working(start + timedelta(days=span - 1), -1)
        end = max(end, start)
        asked = now - timedelta(days=4) if first > 0 else now - timedelta(days=-first + 1)
        row = LeaveRequest(user_id=user.id, employee=user.email, name=user.name, team=user.department or "Unassigned", kind=kind,
                           start_on=start.isoformat(), end_on=end.isoformat(), days=leave.count(start, end)["days"],
                           reason=reason, status=status, requested_at=asked)
        if status != "pending":
            row.reviewer, row.decision_note, row.decided_at = hr.email, note, min(asked + timedelta(hours=20), now)
        s.add(row)
        added += 1
    return added


def _news(s, hr: User) -> int:
    now = utcnow()
    for title, body, category, important, ack, pinned, ago in NEWS:
        at = now - timedelta(days=ago, hours=2)
        s.add(Announcement(title=title, body=body, category=category, important=important, requires_ack=ack, pinned=pinned,
                           audience={}, author_id=hr.id, created_at=at, updated_at=at))
    return len(NEWS)


def _talk(s, people: list[User], hr: User) -> int:
    now, added = utcnow(), 0
    for channel in s.scalars(select(Channel).where(Channel.kind == "public", Channel.archived.is_(False))):
        lines = TALK.get(channel.slug)
        if not lines or s.scalar(select(func.count(ChannelMessage.id)).where(ChannelMessage.channel_id == channel.id)):
            continue
        for who, hours, words in lines:
            at = now - timedelta(hours=hours)
            s.add(ChannelMessage(channel_id=channel.id, author_id=(hr if who < 0 else people[who]).id, body=words, meta={},
                                 created_at=at))
            channel.last_message_at = max(channel.last_message_at or at, at)
            added += 1
    return added


def fill(svc) -> dict | None:
    """Add the sample data once. Returns what was added, or None when there was nothing to do."""
    from .cli import _DEMO_WORK, _demo_person, _demo_projects       # the same sample work the two demo commands add

    with svc.db.session() as s:
        if s.get(ConfigEntry, "demo_fill"):
            return None
        hr = s.scalars(select(User).where(User.role == "admin", User.is_active.is_(True)).order_by(User.id)).first()
        if hr is None:
            return None
        s.add(ConfigEntry(key="demo_fill", value={"sample": True}))
        s.flush()                                                  # two workers at once: the second one stops here
        grades, today = list(svc.kb.current().params.grades), holidays.today_in_india()
        people = _people(svc, s, grades)
        ids, added = [u.id for u in people], {"people": len(people)}
        if not s.get(ConfigEntry, "performance_demo") and not s.scalar(select(PerfGoal.id).where(PerfGoal.user_id.in_(ids))):
            s.add(ConfigEntry(key="performance_demo", value={"sample": True}))
            for user, work in zip(people, _DEMO_WORK):
                _demo_person(s, user, hr, work, grades)
            added["performance"] = len(_DEMO_WORK)
        if not s.get(ConfigEntry, "tasks_demo") and not s.scalar(select(Project.id)):
            s.add(ConfigEntry(key="tasks_demo", value={"sample": True}))
            added["tasks"] = _demo_projects(s, people, hr)
        if s.scalar(select(func.count(ExpenseBill.id))) < 5:
            added["claims"] = _claims(svc, s, people, hr, today)
        if s.scalar(select(func.count(LeaveRequest.id))) < 4:
            added["leave"] = _leaves(s, people, hr, today)
        if s.scalar(select(func.count(Announcement.id)).where(Announcement.auto_key.is_(None))) < 5:
            added["announcements"] = _news(s, hr)
        added["messages"] = _talk(s, people, hr)
        audit.record(s, "demo.filled", None, "demo", {"sample": True, **added})
    log.info("Added sample data: %s", added)
    return added
