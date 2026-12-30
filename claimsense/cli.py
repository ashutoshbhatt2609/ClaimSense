"""Management commands.

    python -m claimsense init                    create tables, the first admin, and load sample policies
    python -m claimsense create-admin EMAIL      add an HR admin (or promote an employee); prints an activation link
    python -m claimsense check                   print the effective configuration and any production problems
    python -m claimsense demo-performance        sample performance data for the demo employees (never in production)
    python -m claimsense demo-tasks              sample projects and tasks for the demo employees (never in production)

`init` is run once before the web workers start (the Docker image does this), so several workers never race to
create the first admin or load the sample policies.
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, time, timedelta

from sqlalchemy import func, select

from . import __version__, audit, holidays, leave
from .config import Settings, load_dotenv
from .db import utcnow
from . import tasks as tk
from .models import (ConfigEntry, Document, KBVersion, PerfCheck, PerfGoal, PerfNote, Project, ProjectMember, ProjectTask,
                     Promotion, User)
from .security import new_token, token_hash
from .tenants import TenantRegistry, UnknownTenant, parse_settings


def _services():
    from .services import Services

    load_dotenv()
    return Services(Settings())


def cmd_init(_args) -> int:
    svc = _services()
    svc.startup()
    if svc.settings.tenancy == "multi":
        registry = TenantRegistry(svc)
        print(f"Companies ready: {registry.load_all()}")     # creates or upgrades each company's tables
        registry.shutdown()
    snap = svc.kb.current()
    print(f"ClaimSense {__version__} initialised: database ready, knowledge base "
          f"{snap.version or 'empty'} ({len(snap.clauses)} clauses)")
    svc.shutdown()
    return 0


def cmd_prewarm(_args) -> int:
    svc = _services()
    svc.startup()
    if not svc.prewarm.enabled:
        print("Pre-warming is off (PREWARM_QUESTIONS=0).")
        return 1
    st = svc.prewarm.run("cli")
    print("Cache pre-warmed: " + ", ".join(f"{k}={v}" for k, v in st.items()))
    if svc.settings.cache_backend != "redis":
        print("Note: CACHE_BACKEND is not redis, so this warmed only this process's memory. Use Redis to share it.")
    svc.shutdown()
    return 0


def cmd_worker(args) -> int:
    """Run background jobs (document processing) in this process until stopped. Use with JOB_WORKERS=0 on the web."""
    import signal
    import threading

    logging.getLogger().setLevel(logging.INFO)
    svc = _services()
    svc.settings.job_mode, svc.settings.job_workers = "background", max(1, args.threads)
    svc.startup()                                  # starts the worker threads
    registry = TenantRegistry(svc) if svc.settings.tenancy == "multi" else None
    print(f"ClaimSense worker running ({svc.jobs.worker_id}, {svc.settings.job_workers} thread(s) per company). Ctrl+C to stop.")
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    try:
        while True:
            if registry is not None:
                registry.load_all()                # also picks up companies added while we run
            if done.wait(60 if registry is not None else None):
                break
    except KeyboardInterrupt:
        pass
    if registry is not None:
        registry.shutdown()
    svc.shutdown()
    return 0


def cmd_retention(_args) -> int:
    svc = _services()
    days = svc.settings.chat_retention_days
    if days <= 0:
        print("CHAT_RETENTION_DAYS is 0: chats are kept until deleted. Nothing to do.")
        return 0
    print(f"Retention ({days} days): " + ", ".join(f"{k}={v}" for k, v in svc.housekeeping().items()))
    svc.shutdown()
    return 0


def _each_company(svc):
    """(name, Services) for the main company and, with TENANCY=multi, every active one."""
    yield "main", svc
    if svc.settings.tenancy == "multi":
        registry = TenantRegistry(svc)
        try:
            for t in registry.all():
                if t.status == "active":
                    yield t.slug, registry.get(t.slug)
        finally:
            registry.shutdown()


def cmd_verify(_args) -> int:
    """After a restore, or on a schedule: is the data complete and unchanged?"""
    svc = _services()
    svc.settings.job_workers = 0
    bad = 0
    for name, c in _each_company(svc):
        problems = []
        c.kb.refresh(force=True)
        snap = c.kb.current()
        with c.db.session() as s:
            docs = s.scalars(select(Document)).all()
            for d in docs:
                try:
                    if c.kb.file_bytes(s, d) is None:
                        problems.append(f"original file of document {d.id} is missing")
                except Exception as e:  # noqa: BLE001
                    problems.append(f"original file of document {d.id} cannot be read: {e}")
            users = s.scalar(select(func.count(User.id))) or 0
            if s.scalar(select(KBVersion.id).where(KBVersion.is_active)) and not snap.clauses:
                problems.append("the published policy version could not be loaded")
        log = audit.verify(c.db, c.settings.audit_signing_key)
        problems += [f"audit log, {p}" for p in log["problems"]]
        print(f"{name}: policy version {snap.version or 'none'} ({len(snap.clauses)} clauses), {len(docs)} documents, "
              f"{users} accounts, {log['sealed_entries']} sealed audit entries ({log['not_sealed_yet']} not sealed yet)")
        for p in problems:
            print(f"  PROBLEM: {p}")
        bad += len(problems)
    svc.shutdown()
    print("OK" if not bad else f"{bad} problem(s) found")
    return 1 if bad else 0


def cmd_storage_migrate(_args) -> int:
    svc = _services()
    svc.settings.job_workers = 0
    for name, c in _each_company(svc):
        with c.db.session() as s:
            c.blobs.prepare(s)
        print(f"{name}: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in c.blobs.migrate(c.db).items()))
    svc.shutdown()
    return 0


def cmd_tenant(args) -> int:
    svc = _services()
    svc.settings.job_workers = 0
    if svc.settings.tenancy != "multi":
        print("Set TENANCY=multi first (see claimsense/tenants.py).")
        return 1
    registry = TenantRegistry(svc)
    try:
        if args.action == "list":
            for t in registry.all():
                own = " ".join(f"{k}={v}" for k, v in sorted((t.settings or {}).items()))
                print(f"{t.slug:<16} {t.status:<10} {', '.join(t.hosts)}   {t.name}   {own}".rstrip())
            return 0
        if args.action == "add":
            if not args.admin_email:
                print("--admin-email is required: it is the company's first HR admin")
                return 1
            registry.add(args.slug, args.name or args.slug, args.host or [], parse_settings(args.settings))
            print(f"Company {args.slug} added.")
            _invite_admin(registry.get(args.slug), args.admin_email, None)
        elif args.action == "set":
            t = registry.change(args.slug, settings=parse_settings(args.settings))
            print(f"{t.slug}: {t.settings}")
        elif args.action in ("suspend", "resume"):
            t = registry.change(args.slug, status="suspended" if args.action == "suspend" else "active")
            print(f"{t.slug} is {t.status}")
        elif args.action == "delete":
            if not args.yes:
                print(f"This permanently deletes every account, policy, chat and file of '{args.slug}'. "
                      "Take a backup first, then run it again with --yes.")
                return 1
            registry.delete(args.slug)
            print(f"Company {args.slug} and its data were deleted.")
        return 0
    except UnknownTenant:
        print(f"No company called '{args.slug}'")
        return 1
    except ValueError as e:
        print(e)
        return 1
    finally:
        registry.shutdown()
        svc.shutdown()


# Sample work for the demo employees, in the order of DEMO_EMPLOYEES. Only the raw facts are written here; every score
# comes from performance.py. Days are "days ago". A goal: (what, unit, target, reached, weight, due, sent, own chance in %).
# A check: (what, items, errors, day). A check-in: (day, working on, blocked by).
_DEMO_WORK = [
    {"goals": [("Close open support tickets", "tickets", 40, 40, 3, 172, 174, 85), ("Update the setup guide", "pages", 12, 11, 2, 166, 166, 80),
               ("Fix login bugs", "bugs", 10, 8, 3, 158, 154, 75), ("Move reports to the new service", "reports", 8, 7, 4, 138, 140, 90),
               ("Write tests for the claims screen", "tests", 60, 54, 2, 118, 115, 70), ("Cut page load time", "% faster", 30, 30, 4, 98, 101, 80),
               ("Clear the August bug list", "bugs", 25, 25, 3, 76, 78, 90), ("Launch the receipt screen", "steps", 5, 5, 5, 58, 55, 85),
               ("Train two new joiners", "sessions", 6, 5, 2, 36, 37, 95), ("Close the security review", "points", 20, 18, 4, 16, 18, 85)],
     "checks": [("Code reviews", 24, 2, 170), ("Code reviews", 26, 2, 140), ("Release notes", 22, 1, 110),
                ("Code reviews", 30, 1, 72), ("Bug fixes checked again", 28, 1, 42), ("Code reviews", 32, 0, 12)],
     "sent": ("Prepare the release plan", "plans", 1, 1, 3, 1, 2, 90), "open": ("Move old bills to the new screen", "bills", 200, 120, 4, -25, None, 80),
     "checkins": [(16, "Security review points", None), (9, "Release plan", None), (2, "Moving old bills to the new screen", None)],
     "ask": "I have led two launches and trained two new joiners since my last grade change."},
    {"goals": [("Visit existing customers", "visits", 20, 16, 3, 170, 168, 80), ("Send renewal quotes", "quotes", 30, 27, 2, 164, 165, 85),
               ("New customer meetings", "meetings", 15, 10, 4, 156, 156, 70), ("Collect late payments", "payments", 12, 10, 3, 132, 129, 90),
               ("Send renewal quotes", "quotes", 30, 28, 2, 108, 110, 85), ("New customer meetings", "meetings", 15, 12, 4, 86, 88, 80),
               ("Visit customers in Hassan", "visits", 10, 8, 3, 62, 59, 90), ("Update the price list", "products", 80, 80, 2, 40, 41, 75),
               ("New customer meetings", "meetings", 15, 13, 4, 20, 22, 85)],
     "checks": [("Quotes", 25, 3, 168), ("Quotes", 20, 2, 128), ("Customer records", 25, 2, 98), ("Quotes", 22, 2, 66),
                ("Customer records", 24, 2, 30)],
     "questioned": ("Quotes", 20, 6, 6, "Four of these quotes used the old price list, which was still the right one that week. Please look again."),
     "open": ("Sign the Mandya distributor", "contracts", 1, 0, 5, 5, None, 70),
     "checkins": [(19, "Price list update", None), (10, "Customer meetings", None),
                  (3, "Mandya distributor contract", "Waiting for the legal team to send the contract")]},
    {"goals": [("Close the November books", "accounts", 14, 14, 4, 21, 22, 90)], "checks": [("Ledger entries", 12, 0, 15)],
     "open": ("Prepare the audit papers", "files", 30, 9, 5, -30, None, 75),
     "checkins": [(4, "Audit papers", None)], "promoted": "Led the yearly close without a delay."},
]


def cmd_demo_performance(_args) -> int:
    """Sample performance data, so the page has something to show. For the seeded demo employees only."""
    from .services import DEMO_EMPLOYEES

    svc = _services()
    try:
        if svc.settings.is_production:
            print("Refused: this adds made-up data, so it never runs in production.")
            return 1
        with svc.db.session() as s:
            emails = [e[0] for e in DEMO_EMPLOYEES]
            found = {u.email: u for u in s.scalars(select(User).where(User.email.in_(emails)))}
            people = [found[e] for e in emails if e in found]
            hr = s.scalars(select(User).where(User.role == "admin", User.is_active.is_(True)).order_by(User.id)).first()
            if len(people) < len(emails) or hr is None:
                print("The demo employees or an HR admin are missing. Set DEMO_PASSWORD, start the app once, then run this again.")
                return 1
            if s.get(ConfigEntry, "performance_demo") or s.scalar(select(PerfGoal.id).where(PerfGoal.user_id.in_([u.id for u in people]))):
                print("Refused: the demo employees already have performance data. Nothing was changed.")
                return 1
            s.add(ConfigEntry(key="performance_demo", value={"sample": True}))
            grades = svc.kb.current().params.grades
            for user, work in zip(people, _DEMO_WORK):
                _demo_person(s, user, hr, work, grades)
            for a, b, text in ((1, 0, "Thank you for fixing the receipt screen before my customer visit."),
                               (0, 1, "Thanks for the clear notes from the customer. They saved me a day."),
                               (0, 2, "Thank you for explaining the closing steps so patiently.")):
                s.add(PerfNote(user_id=people[b].id, author_id=people[a].id, kind="thanks", text=text, created_at=_ago(8 + b)))
            audit.record(s, "performance.demo_data", None, "demo", {"sample": True, "people": emails})
        print(f"Added SAMPLE performance data for {len(people)} demo employees: {', '.join(emails)}.")
        print("This is made-up data for showing the page. The scores are worked out from it by the real formula.")
        print("The demo accounts' start dates were moved back 14 months to fit it.")
        return 0
    finally:
        svc.shutdown()


# Sample projects for the demo employees (0 Asha, 1 Vikram, 2 Meera). A task: (who, what, due in days from today, due time,
# state, hours between done and due (minus = early), marks for quality / complete / teamwork, the reviewer's words).
_DEMO_SHIFTS = ["day", "night", "day"]
_S, _F, _W = "strong", "fine", "weak"
_DEMO_PROJECTS = [
    {"name": "New claims screen", "detail": "Rebuild the screen where employees upload a bill, and move the old bills to it. Sample data.",
     "due": 24, "leader": 0, "members": [0, 1, 2], "target": ("Move old bills to the new screen", 200, "bills", 120), "tasks": [
         (1, "List what customers ask about claims", -19, "17:00", "reviewed", -5, (_S, _S, _F), "Clear list. It shaped the first design."),
         (2, "Check the tax fields on the bill form", -16, "18:00", "reviewed", -2, (_S, _S, _S), "Every field was right the first time."),
         (1, "Test the upload on a slow phone line", -12, "23:00", "reviewed", 6, (_F, _F, _S), "Good testing, but it came a morning late."),
         (2, "Write the help text for rejected bills", -9, "18:00", "reviewed", -20, (_S, _F, _S), "Short and friendly. Two cases were missing."),
         (1, "Collect ten sample bills from the sales team", -6, "23:30", "reviewed", 14, (_F, _W, _F), "Only six bills came, and after the date."),
         (0, "Plan the January release", -4, "18:00", "reviewed", -3, (_S, _S, _S), "A plan the whole team could follow."),
         (2, "Match the old bill totals with the ledger", -2, "18:00", "done", -1, None, None),
         (1, "Call three customers about the new screen", -1, "23:00", "done", 3, None, None),
         (1, "Send the test report for the night run", 0, "23:30", "started", None, None, None),
         (2, "Review the wording of the receipt page", 0, "18:00", "assigned", None, None, None),
         (0, "Move 80 old bills to the new screen", 0, "19:00", "started", None, None, None),
         (1, "Demo the screen to the Mysuru office", 2, "22:00", "assigned", None, None, None),
         (2, "Sign off the tax fields", 4, "18:00", "assigned", None, None, None),
         (1, "Update the customer price sheet", -3, "23:00", "assigned", None, None, None)]},
    {"name": "Pune warehouse move", "detail": "Move the stock and the records to the new Pune warehouse. Sample data.",
     "due": 18, "leader": 3, "members": [3, 4, 5], "target": ("Shift the stock racks to the new site", 60, "racks", 22), "tasks": [
         (4, "Label the racks for the first truck", -8, "18:00", "reviewed", -3, (_S, _S, _S), "Every rack was labelled and easy to find."),
         (5, "Tell the Chennai customers about the move", -5, "18:00", "reviewed", 20, (_F, _F, _S), "All customers were told, a day late."),
         (4, "Check the stock count after the first truck", -1, "18:00", "done", -2, None, None),
         (5, "Book the second truck", 0, "17:00", "started", None, None, None),
         (3, "Sign the lease papers for the new site", 1, "23:00", "assigned", None, None, None),
         (4, "Set up the barcode scanner at the new site", 3, "18:00", "assigned", None, None, None)]},
    {"name": "Year-end closing", "detail": "Close the books for the year and get the audit papers ready. Sample data.",
     "due": 12, "leader": 2, "members": [2, 1, 0], "target": ("Close the accounts for the year", 14, "accounts", 9), "tasks": [
         (0, "Send the engineering cost sheet", 1, "18:00", "assigned", None, None, None),
         (1, "Send the list of unpaid customer bills", -14, "23:00", "reviewed", -4, (_S, _S, _S), "Complete and early. Thank you."),
         (1, "Confirm the December sales numbers", -7, "23:00", "reviewed", 2, (_F, _S, _F), "Right numbers, two hours late."),
         (1, "Collect signed delivery notes", -1, "23:00", "done", -6, None, None),
         (1, "Chase the three late payments", 1, "23:00", "assigned", None, None, None),
         (2, "Prepare the audit folder", 3, "18:00", "started", None, None, None)]},
]


def _demo_projects(s, people: list, hr: User) -> int:
    """The sample projects and their tasks. `people` are the employees the task rows point at by position."""
    now, today = utcnow(), holidays.today_in_india()
    for user, shift in zip(people, _DEMO_SHIFTS):
        user.shift = user.shift or shift
    specs = [spec for spec in _DEMO_PROJECTS if max(spec["members"]) < len(people)]     # the third one needs six people
    for spec in specs:
        leader = people[spec["leader"]]
        p = Project(name=spec["name"], detail=spec["detail"], due_on=(today + timedelta(days=spec["due"])).isoformat(),
                    leader_id=leader.id, created_by=hr.email, created_at=now - timedelta(days=21))
        p.target_title, p.target, p.target_unit, p.reached = spec["target"]
        s.add(p)
        s.flush()
        s.add_all(ProjectMember(project_id=p.id, user_id=people[i].id) for i in spec["members"])
        for who, title, days, at, status, gap, marks, words in spec["tasks"]:
            on = (today + timedelta(days=days)).isoformat()
            due = tk.due_at(on, at)
            person = people[who]
            reviewer = hr if person.id == leader.id else leader       # nobody reviews their own task
            t = ProjectTask(project_id=p.id, user_id=person.id, title=title, detail="", due_on=on, due_time=at,
                            due_at=due, status=status, assigned_by=reviewer.email,
                            created_at=min(due, now) - timedelta(days=2))
            if status != "assigned":
                t.started_at = t.created_at + timedelta(hours=3)
            if gap is not None:
                t.done_at = min(due + timedelta(hours=gap), now)
            if marks:
                t.marks, t.review_note = dict(zip(tk.CRITERIA, marks)), words
                t.reviewed_by, t.reviewed_at = reviewer.email, min(t.done_at + timedelta(hours=18), now)
            s.add(t)
    return sum(len(spec["tasks"]) for spec in specs)


def cmd_demo_tasks(_args) -> int:
    """Sample projects, shifts and tasks, so the task pages have something to show. For the seeded demo employees only."""
    from .services import DEMO_EMPLOYEES

    svc = _services()
    try:
        if svc.settings.is_production:
            print("Refused: this adds made-up data, so it never runs in production.")
            return 1
        with svc.db.session() as s:
            emails = [e[0] for e in DEMO_EMPLOYEES]
            found = {u.email: u for u in s.scalars(select(User).where(User.email.in_(emails)))}
            people = [found[e] for e in emails if e in found]
            hr = s.scalars(select(User).where(User.role == "admin", User.is_active.is_(True)).order_by(User.id)).first()
            if len(people) < len(emails) or hr is None:
                print("The demo employees or an HR admin are missing. Set DEMO_PASSWORD, start the app once, then run this again.")
                return 1
            if s.get(ConfigEntry, "tasks_demo") or s.scalar(select(Project.id)):
                print("Refused: there are projects already. Nothing was changed.")
                return 1
            s.add(ConfigEntry(key="tasks_demo", value={"sample": True}))
            _demo_projects(s, people, hr)
            audit.record(s, "projects.demo_data", None, "demo", {"sample": True, "people": emails})
        print(f"Added SAMPLE projects and tasks for {len(people)} demo employees: {', '.join(emails)}.")
        print("This is made-up data for showing the pages. The report is counted from it by the real code.")
        return 0
    finally:
        svc.shutdown()


def _ago(days: int, hour: int = 6) -> datetime:
    """A time that many days ago (UTC), moved back to a working day. Negative = ahead, moved forward to one."""
    d, step = holidays.today_in_india() - timedelta(days=days), timedelta(days=1 if days < 0 else -1)
    while not leave.count(d, d)["days"]:
        d += step
    return datetime.combine(d, time(hour))


def _demo_person(s, user: User, hr: User, work: dict, grades: list[str]) -> None:
    now = utcnow()
    user.created_at = min(user.created_at, now - timedelta(days=425))

    def goal(row: tuple, status: str) -> None:
        title, unit, target, actual, weight, due, sent, chance = row
        due_at, sent_at = _ago(due), _ago(sent, 9) if sent is not None else None
        g = PerfGoal(user_id=user.id, title=title, detail="Sample data.", unit=unit, target=target, actual=actual, weight=weight,
                     due_on=due_at.date().isoformat(), confidence=chance, status=status, decided_by=hr.email,
                     created_at=min(due_at, now) - timedelta(days=28), sent_at=sent_at,
                     sent_on=sent_at.date().isoformat() if sent_at else None)
        if status == "done":
            hours = 20 + 7 * (due % 5)
            g.reviewed_at = min(sent_at + timedelta(hours=hours), now)
            g.reviews = [[g.reviewed_at.isoformat(), round((g.reviewed_at - sent_at).total_seconds() / 3600, 2)]]
        s.add(g)

    def check(what: str, items: int, errors: int, day: int, question: str | None = None) -> None:
        on = _ago(day)
        s.add(PerfCheck(user_id=user.id, what=what, items=items, errors=errors, checked_by=hr.email, note="Sample data.",
                        checked_on=on.date().isoformat(), created_at=on, question=question,
                        questioned_at=min(on + timedelta(hours=26), now) if question else None))

    for row in work["goals"]:
        goal(row, "done")
    if "sent" in work:
        goal(work["sent"], "sent")
    goal(work["open"], "open")
    for row in work["checks"]:
        check(*row)
    if "questioned" in work:
        check(*work["questioned"])
    for day, text, blocked in work["checkins"]:
        s.add(PerfNote(user_id=user.id, author_id=user.id, kind="checkin", text=text, blocked=blocked, created_at=_ago(day)))
    if "ask" in work and user.grade in grades[:-1]:
        s.add(Promotion(user_id=user.id, from_grade=user.grade, to_grade=grades[grades.index(user.grade) + 1], note=work["ask"],
                        requested_by=user.email, by_employee=True, created_at=_ago(3)))
    if "promoted" in work and user.grade in grades[1:]:
        s.add(Promotion(user_id=user.id, from_grade=grades[grades.index(user.grade) - 1], to_grade=user.grade, note=work["promoted"],
                        requested_by=hr.email, by_employee=False, status="approved", created_at=_ago(130), decided_by=hr.email,
                        decided_at=_ago(125), decision_note="Sample data. Approved after a strong yearly close."))


def cmd_create_admin(args) -> int:
    svc = _services()
    _invite_admin(svc, args.email, args.name)
    svc.shutdown()
    return 0


def _invite_admin(svc, email: str, name: str | None) -> None:
    email = email.strip().lower()
    with svc.db.session() as s:
        user = s.scalars(select(User).where(User.email == email)).first()
        if user:
            user.role, user.is_active = "admin", True
            action = "promoted"
        else:
            user = User(email=email, name=name or email.split("@")[0].replace(".", " ").title(), role="admin")
            s.add(user)
            action = "created"
        token = new_token()
        user.invite_token_hash = token_hash(token)
        user.invite_expires_at = utcnow() + timedelta(hours=svc.settings.invite_hours)
        s.flush()
        audit.record(s, "user.cli_admin", None, f"user:{user.id}", {"email": email, "action": action})
    print(f"Admin {email} {action}. Send them this one-time link to set a password "
          f"(valid {svc.settings.invite_hours:g} hours):")
    print(f"{svc.settings.public_url.rstrip('/')}/activate?token={token}")


def cmd_check(args) -> int:
    """Pre-flight: print the effective configuration, refuse unsafe production settings, warn about risky ones,
    and with --live actually reach the database, Redis and the model provider (free lookups only)."""
    load_dotenv()
    st = Settings()
    db = st.database_url.split("@")[-1] if "@" in st.database_url else (st.database_url or "SQLite in DATA_DIR")
    print(f"environment     {st.app_env}")
    print(f"database        {db}")
    print(f"llm             {st.llm_provider} ({st.model_lite} / {st.model_strong})")
    if st.second_provider:
        print(f"llm second      {st.second_provider} ({st.second_models['lite']} / {st.second_models['strong']})")
    if st.llm_provider == "claude":
        print(f"claude sign-in  {'ANTHROPIC_API_KEY' if st.anthropic_api_key else 'no key: uses `ant auth login` on this computer, if done'}")
        print(f"claude reads    policy PDFs, receipts={'on' if st.receipt_reading else 'off'}, bill checks={'on' if st.bill_check else 'off'}")
    if st.llm_fallback_url:
        print(f"llm backup      {st.llm_fallback_name} ({st.fallback_model_lite} / {st.fallback_model_strong or st.fallback_model_lite})"
              f" via OpenAI-compatible API{f', hedge after {st.llm_hedge_ms:g} ms' if st.llm_hedge_ms else ''}")
    print(f"retrieval       embedder={st.embedder} reranker={st.reranker} vectors={st.vector_backend}")
    print(f"answer cache    {st.cache_backend}   (conversation memory: database)")
    print(f"public url      {st.public_url}  secure cookies={st.cookie_secure}")
    if st.google_enabled:
        domains = ", ".join(sorted(st.google_domains)) or "any (HR-added accounts only)"
        print(f"google sign-in  on, domains: {domains}")
        print(f"                redirect URI to register: {st.google_redirect_uri}")
    else:
        print("google sign-in  off (set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)")

    problems = st.validate()
    warnings = []
    if st.is_production:
        if st.llm_provider == "mock":
            warnings.append("LLM_PROVIDER is mock: answers are quoted from the clause by the offline model")
        if not st.database_url or st.database_url.startswith("sqlite"):
            warnings.append("SQLite in production: data is lost on redeploy unless DATA_DIR is on a persistent disk")
        if not st.admin_email:
            warnings.append("ADMIN_EMAIL is empty: no one can sign in to the HR portal on a fresh database")
        elif not st.admin_password and not st.google_enabled:
            warnings.append("Set ADMIN_PASSWORD or Google sign-in, or the first admin cannot sign in")
    warnings += st.scale_advice()
    if getattr(args, "live", False):
        problems += _live_checks(st)
    for w in warnings:
        print(f"WARNING: {w}")
    for p in problems:
        print(f"PROBLEM: {p}")
    if not problems:
        print("OK" + (" (with warnings)" if warnings else ""))
    return 1 if problems else 0


def _live_checks(st: Settings) -> list[str]:
    problems = []
    try:
        from sqlalchemy import text

        from .db import Database

        Database(st.database_url or f"sqlite:///{(st.data_dir / 'claimsense.db').as_posix()}").engine.connect().execute(text("SELECT 1"))
        print("live            database reachable")
    except Exception as e:  # noqa: BLE001
        problems.append(f"Database not reachable: {type(e).__name__}: {str(e)[:120]}")
    if st.cache_backend == "redis":
        try:
            from .assistant.state import get_kv

            get_kv(st).ping()
            print("live            redis reachable")
        except Exception as e:  # noqa: BLE001
            problems.append(f"Redis not reachable at REDIS_URL: {type(e).__name__}")
    if st.llm_provider == "claude":
        import anthropic

        client = anthropic.Anthropic(api_key=st.anthropic_api_key or None, timeout=10, max_retries=0)
        for model in sorted({st.model_lite, st.model_strong}):
            try:
                client.models.retrieve(model)                # a lookup: free, and proves the sign-in and the name
                print(f"live            claude model {model} available")
            except anthropic.NotFoundError:
                problems.append(f"Claude model '{model}' does not exist; check CLAUDE_MODEL_LITE/CLAUDE_MODEL_STRONG")
            except anthropic.APIStatusError as e:
                problems.append("Anthropic rejected the sign-in" if e.status_code in (401, 403)
                                else f"Claude API answered HTTP {e.status_code} for {model}")
                break
            except Exception as e:  # noqa: BLE001  (not signed in at all is a plain TypeError)
                problems.append("Not signed in to Claude: set ANTHROPIC_API_KEY" if isinstance(e, TypeError)
                                else f"Claude API not reachable: {type(e).__name__}")
                break
    if (st.llm_provider == "gemini" or st.second_provider == "gemini") and st.gemini_api_key:
        import httpx

        for model in sorted({(st.second_models or {}).get("lite", st.model_lite), (st.second_models or {}).get("strong", st.model_strong)}):
            try:
                # Model lookup: free, and proves both the key and the model name.
                r = httpx.get(f"https://generativelanguage.googleapis.com/v1beta/models/{model}",
                              headers={"x-goog-api-key": st.gemini_api_key}, timeout=10)
                if r.status_code == 200:
                    print(f"live            gemini model {model} available")
                elif r.status_code == 404:
                    problems.append(f"Gemini model '{model}' does not exist; set MODEL_LITE/MODEL_STRONG to a current model")
                elif r.status_code in (400, 401, 403):
                    problems.append("GEMINI_API_KEY was rejected by Google")
                    break
                else:
                    problems.append(f"Gemini API answered HTTP {r.status_code} for {model}")
            except httpx.HTTPError as e:
                problems.append(f"Gemini API not reachable: {type(e).__name__}")
                break
    return problems


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(prog="python -m claimsense", description="ClaimSense management commands")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create tables, the first admin and sample policies").set_defaults(fn=cmd_init)
    p = sub.add_parser("create-admin", help="add or promote an HR admin and print an activation link")
    p.add_argument("email")
    p.add_argument("--name")
    p.set_defaults(fn=cmd_create_admin)
    p = sub.add_parser("worker", help="run background jobs (document processing); pair with JOB_WORKERS=0 on the web")
    p.add_argument("--threads", type=int, default=2)
    p.set_defaults(fn=cmd_worker)
    sub.add_parser("retention", help="delete chats older than CHAT_RETENTION_DAYS now (also runs every 6 hours)"
                   ).set_defaults(fn=cmd_retention)
    sub.add_parser("prewarm", help="answer the top questions for every grade and city tier now (fills the cache)"
                   ).set_defaults(fn=cmd_prewarm)
    sub.add_parser("verify", help="check that data is complete and the audit log is unchanged (run after a restore)"
                   ).set_defaults(fn=cmd_verify)
    sub.add_parser("storage-migrate", help="move and encrypt stored files to match the current settings"
                   ).set_defaults(fn=cmd_storage_migrate)
    p = sub.add_parser("tenant", help="manage companies (TENANCY=multi)")
    p.add_argument("action", choices=["list", "add", "set", "suspend", "resume", "delete"])
    p.add_argument("slug", nargs="?", default="")
    p.add_argument("settings", nargs="*", help="key=value, for example monthly_ai_budget_inr=5000")
    p.add_argument("--name")
    p.add_argument("--host", action="append", help="address employees use; repeat for more than one")
    p.add_argument("--admin-email")
    p.add_argument("--yes", action="store_true", help="really delete")
    p.set_defaults(fn=cmd_tenant)
    sub.add_parser("demo-performance", help="add sample performance data for the demo employees (not in production)"
                   ).set_defaults(fn=cmd_demo_performance)
    sub.add_parser("demo-tasks", help="add sample projects and tasks for the demo employees (not in production)"
                   ).set_defaults(fn=cmd_demo_tasks)
    p = sub.add_parser("check", help="pre-flight: show the configuration and find problems")
    p.add_argument("--live", action="store_true", help="also connect to the database, Redis and the Gemini API")
    p.set_defaults(fn=cmd_check)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
