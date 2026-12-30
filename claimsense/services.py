"""Service container: builds every long-lived component once and wires them together."""
from __future__ import annotations

import logging
import threading

from datetime import timedelta
from urllib.parse import urlparse

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError, OperationalError

from . import analytics, audit, demo, holidays
from .assistant import bill_check
from .assistant.llm import get_llm
from .assistant.prewarm import Prewarmer
from .assistant.rollout import Rollout, get_candidate
from .budget import Budget
from .observability import Metrics, service_gauges
from .jobs import JobQueue
from .pii import Redactor
from .privacy import apply_retention
from .assistant.pipeline import Assistant
from .assistant.state import PrefixedKV, SemanticCache, get_kv
from .community import seed_channels
from .config import Settings
from .costs import Ledger
from .db import Database, utcnow
from .kb.knowledge import KnowledgeBase
from .models import AuthSession, ConversationState, OAuthState, SavedAnswer, User
from .rag.embed import get_embedder
from .rag.retrieval import get_reranker
from .storage import BlobStore
from .security import RateLimiter, hash_password, password_problems

log = logging.getLogger("claimsense")

DEMO_EMPLOYEES = [
    # email, name, grade, city, department, code
    ("asha.rao@example.com", "Asha Rao", "L2", "Bengaluru", "Engineering", "E1001"),
    ("vikram.shetty@example.com", "Vikram Shetty", "L3", "Mysuru", "Sales", "E1002"),
    ("meera.iyer@example.com", "Meera Iyer", "L5", "Mumbai", "Finance", "E1003"),
]


class Services:
    def __init__(self, settings: Settings | None = None, shared: "Services | None" = None):
        """`shared`: the main company's Services. Other companies use its connection pool, search models, model
        clients, Redis and metrics; everything that holds data or state is their own."""
        self.settings = s = settings or Settings()
        s.ensure_dirs()
        sqlite = s.database_url.startswith("sqlite")
        # SQLite connections are free (no server), so give every worker thread one; Postgres connections are a
        # shared server resource, so keep the per-process pool small (requests hold a connection only briefly).
        self.db = Database(s.database_url, max(s.db_pool_size, s.threadpool_size) if sqlite else s.db_pool_size,
                           s.db_max_overflow, schema=s.db_schema, share=shared.db if shared else None,
                           pgbouncer=s.db_pgbouncer)
        self.db.create_all()
        self.replica = Database(s.database_replica_url, s.db_pool_size, s.db_max_overflow, schema=s.db_schema,
                                share=shared.replica if shared else None, pgbouncer=s.db_pgbouncer
                                ) if s.database_replica_url else None
        self.embedder = shared.embedder if shared else get_embedder(s.embedder)
        self.reranker = shared.reranker if shared else get_reranker(s.reranker)
        self.llm = shared.llm if shared else get_llm(s)
        self.candidate = shared.candidate if shared else get_candidate(s)
        redis = None
        if s.cache_backend == "redis":
            redis = shared.redis if shared else get_kv(s)
        self.redis = redis                       # the shared connection; self.kv is this company's view of it
        self.kv = PrefixedKV(redis, f"{s.tenant}:") if redis is not None and s.tenant != "main" else redis or get_kv(s)
        self.blobs = BlobStore(s)
        self.budget = Budget(s, self.db)
        self.rollout = Rollout(s, self.candidate, self.db)
        self.ledger = Ledger(self.db, self.replica)
        self.kb = KnowledgeBase(s, self.db, self.embedder, self.reranker, self.llm, self.blobs)
        self.kb.budget = self.budget
        self.assistant = Assistant(s, self.kb, self.ledger, self.llm, self.kv)
        self.assistant.budget, self.assistant.rollout = self.budget, self.rollout
        self.tokens = self.assistant.tokens
        self.prewarm = Prewarmer(s, self.assistant, self.db)
        self.redactor = Redactor(self._directory_names, s.pii_ner)
        self.jobs = JobQueue(s, self.db)
        self.jobs.register("process_document", _with_failure(self.kb.run_processing_job, self.kb.processing_failed))
        self.jobs.register(bill_check.KIND, _with_failure(lambda payload: bill_check.run(self, payload),
                                                          lambda payload, error: bill_check.failed(self, payload, error)))
        self.jobs.register(analytics.KIND, lambda _payload: analytics.export(
            self.db, self.blobs.objects, s.tenant, read=self.replica))
        self.metrics = shared.metrics if shared else Metrics()
        self._stopping = threading.Event()
        self.companies = lambda: [self]          # the company registry replaces this with every loaded company
        if shared is None:
            self.metrics.collectors.append(service_gauges(self))
        self.assistant.metrics = self.metrics
        self.limiter = RateLimiter(redis, "" if s.tenant == "main" else f"{s.tenant}:")
        # Browser addresses that mean this company (only used with TENANCY=multi).
        self.own_hosts = {(urlparse(s.public_url).hostname or "").lower()} - {""}
        if not s.is_production:
            self.own_hosts |= {"localhost", "127.0.0.1"}

    def _directory_names(self) -> list[str]:
        """Full names of everyone with an account, so the masker can remove them from chat messages."""
        with self.db.session() as s:
            return list(s.scalars(select(User.name)))

    def startup(self) -> None:
        for problem in self.settings.validate():
            raise RuntimeError(f"Configuration error: {problem}")
        for advice in self.settings.scale_advice():
            log.warning("Production advice: %s", advice)
        try:
            self._bootstrap_admin()
            self._extra_admins()
            self._seed_demo_employees()
            with self.db.session() as s:
                seed_channels(s)
                self.blobs.prepare(s)
            if self.settings.seed_sample_policies:
                with self.db.session() as s:
                    admin = s.scalars(select(User).where(User.role == "admin").order_by(User.id)).first()
                if self.kb.seed(self.settings.seed_dir, admin):
                    log.info("Loaded sample policies from %s", self.settings.seed_dir)
        except (IntegrityError, OperationalError) as e:
            # Another worker is setting up the same fresh database at this moment; it will finish the job.
            # (Run `python -m claimsense init` before starting several workers to avoid this entirely.)
            log.warning("First-start setup skipped in this worker: %s", e.__class__.__name__)
        self.kb.refresh(force=True)
        restored = self.assistant.cache.restore(self.kb.current().version)
        if restored:
            log.info("Put back %d saved answers", restored)
        self.housekeeping()
        self.festival_wishes()
        if self.settings.demo_data:
            try:
                demo.fill(self)
            except Exception:  # noqa: BLE001  (sample data must never stop the site from starting)
                log.exception("Sample data was not added")
        threading.Thread(target=self._housekeeping_loop, name="housekeeping", daemon=True).start()
        self.jobs.start()

    HOUSEKEEPING_HOURS = 6

    def housekeeping(self) -> dict:
        """Delete rows nobody can use any more: expired sign-ins and Google hand-offs, chat memory untouched for
        30 days, and chats older than CHAT_RETENTION_DAYS (their cost rows are anonymised). Runs at start and then
        every 6 hours; cheap because each delete hits an index."""
        try:
            with self.db.session() as s:
                now = utcnow()
                s.execute(delete(AuthSession).where(AuthSession.expires_at < now - timedelta(days=1)))
                s.execute(delete(OAuthState).where(OAuthState.expires_at < now))
                s.execute(delete(SavedAnswer).where(SavedAnswer.created_at < now - timedelta(days=SemanticCache.KEEP_DAYS)))
                s.execute(delete(ConversationState).where(ConversationState.updated_at < now - timedelta(days=30)))
                kept = apply_retention(s, self.settings.chat_retention_days)
            if kept["conversations_deleted"] or kept["turns_anonymised"]:
                log.info("Retention (%d days): %s", self.settings.chat_retention_days, kept)
            if self.settings.analytics_export:
                with self.db.session() as s:
                    analytics.schedule(s, self.jobs)
                self.jobs.wake()
            return kept
        except OperationalError as e:
            log.warning("Housekeeping skipped: %s", e.__class__.__name__)
            return {}

    def festival_wishes(self) -> int:
        """Wish everyone in Announcements if today is a festival in India. Runs at start and then every hour."""
        if not self.settings.festival_wishes:
            return 0
        try:
            with self.db.session() as s:
                return holidays.post_wishes(s, holidays.today_in_india())
        except OperationalError as e:
            log.warning("Festival wishes skipped: %s", e.__class__.__name__)
            return 0

    def _housekeeping_loop(self) -> None:
        hours = 0
        while not self._stopping.wait(3600):
            hours += 1
            try:
                self.festival_wishes()
                audit.seal(self.db, self.settings.audit_signing_key)
                if hours % self.HOUSEKEEPING_HOURS == 0:
                    self.housekeeping()
            except Exception:  # noqa: BLE001
                log.exception("Housekeeping failed")

    def _bootstrap_admin(self) -> None:
        st = self.settings
        with self.db.session() as s:
            if s.scalar(select(func.count(User.id)).where(User.role == "admin")):
                return
            if not st.admin_email or not (st.admin_password or st.google_enabled):
                log.warning("No admin account exists. Set ADMIN_EMAIL and ADMIN_PASSWORD (or Google sign-in) and restart.")
                return
            if st.admin_password:
                problems = password_problems(st.admin_password, st.admin_email)
                if problems and st.is_production:
                    raise RuntimeError("ADMIN_PASSWORD is too weak: needs " + ", ".join(problems))
            # With no ADMIN_PASSWORD the first admin signs in with Google only.
            user = User(email=st.admin_email.strip().lower(), name=st.admin_name, role="admin",
                        password_hash=hash_password(st.admin_password) if st.admin_password else None,
                        must_change_password=st.is_production and bool(st.admin_password))
            s.add(user)
            s.flush()
            audit.record(s, "user.bootstrap_admin", None, f"user:{user.id}", {"email": user.email})
            log.info("Created admin account %s", user.email)

    def _extra_admins(self) -> None:
        """Give the accounts in EXTRA_ADMIN_EMAILS the HR admin role, creating an account where there is none."""
        emails = {e.strip().lower() for e in self.settings.extra_admin_emails.split(",") if "@" in e}
        with self.db.session() as s:
            for email in sorted(emails):
                user = s.scalars(select(User).where(User.email == email)).first()
                if user is not None and user.role == "admin" and user.is_active:
                    continue
                if user is None:
                    user = User(email=email, name=email.split("@")[0].replace(".", " ").title(), role="admin")
                    s.add(user)
                user.role, user.is_active = "admin", True
                s.flush()
                audit.record(s, "user.extra_admin", None, f"user:{user.id}", {"email": email})
                log.info("HR admin rights given to %s", email)

    def _seed_demo_employees(self) -> None:
        if not self.settings.demo_password or self.settings.is_production:
            return
        with self.db.session() as s:
            for email, name, grade, city, dept, code in DEMO_EMPLOYEES:
                if s.scalar(select(User.id).where(User.email == email)):
                    continue
                s.add(User(email=email, name=name, role="employee", grade=grade, city=city, department=dept,
                           employee_code=code, password_hash=hash_password(self.settings.demo_password)))

    def shutdown(self) -> None:
        self.prewarm.stop()
        self.jobs.stop()
        self._stopping.set()
        if self.replica is not None:
            self.replica.dispose()
        self.db.dispose()


def _with_failure(fn, on_final_failure):
    """Wrap a job handler so the queue can tell it when the last retry has failed."""
    def run(payload):
        return fn(payload)
    run.on_final_failure = on_final_failure
    return run
