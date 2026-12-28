"""Management commands.

    python -m claimsense init                    create tables, the first admin, and load sample policies
    python -m claimsense create-admin EMAIL      add an HR admin (or promote an employee); prints an activation link
    python -m claimsense check                   print the effective configuration and any production problems

`init` is run once before the web workers start (the Docker image does this), so several workers never race to
create the first admin or load the sample policies.
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import timedelta

from sqlalchemy import func, select

from . import __version__, audit
from .config import Settings, load_dotenv
from .db import utcnow
from .models import Document, KBVersion, User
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
    p = sub.add_parser("check", help="pre-flight: show the configuration and find problems")
    p.add_argument("--live", action="store_true", help="also connect to the database, Redis and the Gemini API")
    p.set_defaults(fn=cmd_check)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
