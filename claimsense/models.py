"""ORM models.

Documents and clauses are HR's working draft. A publish freezes them, together with the policy parameters, into
an immutable KBVersion that every API worker serves. Turns are the cost ledger.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, utcnow


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(16), default="employee")          # admin | employee
    employee_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    department: Mapped[str | None] = mapped_column(String(80), nullable=True)
    grade: Mapped[str | None] = mapped_column(String(16), nullable=True)
    city: Mapped[str | None] = mapped_column(String(80), nullable=True)
    shift: Mapped[str | None] = mapped_column(String(8), nullable=True)                      # day | night
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    google_sub: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)   # linked Google account
    sso_sub: Mapped[str | None] = mapped_column(String(300), nullable=True, unique=True)     # "<issuer>|<subject>" (company SSO)
    external_id: Mapped[str | None] = mapped_column(String(200), nullable=True)              # id in the company directory (SCIM)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    invite_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    invite_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def status(self) -> str:
        if not self.is_active:
            return "deactivated"
        if not self.password_hash and not self.google_sub and not self.sso_sub:
            return "invited"
        return "active"


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)

    user: Mapped[User] = relationship(lazy="joined")


class OAuthState(Base):
    """One pending "Sign in with Google" attempt: single use, expires in minutes, bound to the browser by a cookie."""
    __tablename__ = "oauth_states"

    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    nonce: Mapped[str] = mapped_column(String(64))
    code_verifier: Mapped[str] = mapped_column(String(128))
    next_path: Mapped[str | None] = mapped_column(String(200), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str] = mapped_column(String(500))             # "db:<sha256>" (or a legacy file path)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    file_type: Mapped[str] = mapped_column(String(16))
    size_bytes: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200))
    code: Mapped[str] = mapped_column(String(12))                     # clause-id prefix, e.g. TRV
    policy: Mapped[str] = mapped_column(String(64))                   # short policy name, e.g. travel
    doc_version: Mapped[str] = mapped_column(String(40), default="1")
    status: Mapped[str] = mapped_column(String(16), default="processing")   # processing | ready | failed | archived
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    warnings: Mapped[list] = mapped_column(JSON, default=list)
    method: Mapped[str] = mapped_column(String(16), default="rules")  # structured | rules | llm
    extraction_cost_inr: Mapped[float] = mapped_column(Float, default=0.0)
    text_chars: Mapped[int] = mapped_column(Integer, default=0)
    uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    clauses: Mapped[list["ClauseRow"]] = relationship(back_populates="document", cascade="all, delete-orphan",
                                                      order_by="ClauseRow.position")


class DocumentFile(Base):
    """The original bytes of an uploaded file, keyed by content hash. Kept in the database so app servers hold no
    state and can be replaced or scaled freely (no shared disk needed)."""
    __tablename__ = "document_files"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    content: Mapped[bytes] = mapped_column(LargeBinary)
    size_bytes: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    location: Mapped[str | None] = mapped_column(String(300), nullable=True)   # key in object storage (content is then empty)
    enc: Mapped[str | None] = mapped_column(String(16), nullable=True)         # how it is encrypted; see storage.py


class ClauseRow(Base):
    __tablename__ = "clauses"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(255))
    body: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(64), default="general")
    grades: Mapped[list | None] = mapped_column(JSON, nullable=True)      # None = every grade
    tiers: Mapped[list | None] = mapped_column(JSON, nullable=True)       # None = every city tier
    supersedes: Mapped[list] = mapped_column(JSON, default=list)
    effective_from: Mapped[str | None] = mapped_column(String(40), nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    flags: Mapped[list] = mapped_column(JSON, default=list)              # e.g. ["possible prompt injection"]
    included: Mapped[bool] = mapped_column(Boolean, default=True)        # HR can exclude a clause from the KB
    edited: Mapped[bool] = mapped_column(Boolean, default=False)

    document: Mapped[Document] = relationship(back_populates="clauses")


class KBVersion(Base):
    """An immutable, published knowledge base: clauses + parameters exactly as they were approved."""
    __tablename__ = "kb_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[str] = mapped_column(String(16), index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    published_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    published_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    clause_count: Mapped[int] = mapped_column(Integer, default=0)
    document_ids: Mapped[list] = mapped_column(JSON, default=list)
    clauses: Mapped[list] = mapped_column(JSON, default=list)
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    ingest_cost_inr: Mapped[float] = mapped_column(Float, default=0.0)


class Job(Base):
    """Background work (document processing). Any instance can run any job; see claimsense/jobs.py."""
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_status_run_after", "status", "run_after"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="queued")      # queued | running | done | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    run_after: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    locked_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ConfigEntry(Base):
    __tablename__ = "config"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ConversationState(Base):
    """Working memory of a chat (profile, last question, short history). In the database, not in a process or a
    cache, so any worker or replica can answer the next turn and nothing is lost when a cache is flushed."""
    __tablename__ = "conversation_state"

    conv_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_user_channel_updated", "user_id", "channel", "updated_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    channel: Mapped[str] = mapped_column(String(16), default="employee")   # employee | console
    title: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    messages: Mapped[list["Message"]] = relationship(back_populates="conversation", cascade="all, delete-orphan",
                                                     order_by="Message.id")


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))           # user | assistant
    content: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    feedback: Mapped[int | None] = mapped_column(Integer, nullable=True)   # 1 helpful, -1 not helpful
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class Turn(Base):
    """Cost ledger: one row per assistant turn, every component priced."""
    __tablename__ = "turns"
    __table_args__ = (Index("ix_turns_run_ts", "run", "ts"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    run: Mapped[str] = mapped_column(String(64), index=True)
    conv_id: Mapped[str] = mapped_column(String(64), index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kb_version: Mapped[str] = mapped_column(String(16), default="")
    turn: Mapped[int] = mapped_column(Integer)
    question: Mapped[str] = mapped_column(Text)
    standalone: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(64))
    route_reason: Mapped[str] = mapped_column(String(255))
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    grounded: Mapped[bool] = mapped_column(Boolean, default=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    llm: Mapped[float] = mapped_column(Float, default=0.0)
    embedding: Mapped[float] = mapped_column(Float, default=0.0)
    vector_db: Mapped[float] = mapped_column(Float, default=0.0)
    rerank_cpu: Mapped[float] = mapped_column(Float, default=0.0)
    ingestion_amortised: Mapped[float] = mapped_column(Float, default=0.0)
    infra_amortised: Mapped[float] = mapped_column(Float, default=0.0)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)


class ModelTrial(Base):
    """One answer by a candidate model, shadow or canary (assistant/rollout.py). Statistics only, no text."""
    __tablename__ = "model_trials"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    mode: Mapped[str] = mapped_column(String(16))                              # shadow | canary
    model: Mapped[str] = mapped_column(String(64))
    grounded: Mapped[bool] = mapped_column(Boolean)
    same_source: Mapped[bool | None] = mapped_column(Boolean, nullable=True)   # cited the same clause as the live answer
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    cost_inr: Mapped[float] = mapped_column(Float, default=0.0)


class ReviewItem(Base):
    """An answer HR should look at: rated not helpful, or withheld because it failed the grounding check."""
    __tablename__ = "review_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)
    conversation_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    reason: Mapped[str] = mapped_column(String(16))                            # not_helpful | fallback
    question: Mapped[str] = mapped_column(Text)                                # masked, and complete if it was a follow-up
    answer: Mapped[str] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(JSON, default=list)
    grade: Mapped[str | None] = mapped_column(String(16), nullable=True)
    city: Mapped[str | None] = mapped_column(String(80), nullable=True)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kb_version: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)   # open | corrected | fine | dismissed
    expected: Mapped[dict] = mapped_column(JSON, default=dict)                 # {"type", "clauses", "must"}: the test case
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(254), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuditSeal(Base):
    """A fingerprint of a run of audit entries, chained to the seal before it (audit.py)."""
    __tablename__ = "audit_seals"

    from_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    to_id: Mapped[int] = mapped_column(Integer)
    entries: Mapped[int] = mapped_column(Integer)
    digest: Mapped[str] = mapped_column(String(64))
    signed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor_email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str | None] = mapped_column(String(255), nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)


# ================================================================== community
class Announcement(Base):
    """A notice from HR to every employee, or to a targeted audience (grades, city tiers, departments)."""
    __tablename__ = "announcements"
    __table_args__ = (Index("ix_announcements_archived_created", "archived_at", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(24), default="general")      # general | policy | payroll | event
    important: Mapped[bool] = mapped_column(Boolean, default=False)
    requires_ack: Mapped[bool] = mapped_column(Boolean, default=False)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    audience: Mapped[dict] = mapped_column(JSON, default=dict)                 # {"grades": [...], "tiers": [...], "departments": [...]}
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    auto_key: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)   # festival wishes (holidays.py)

    author: Mapped[User | None] = relationship(lazy="joined")


class AnnouncementReceipt(Base):
    """When an employee read an announcement, and acknowledged it if HR asked them to."""
    __tablename__ = "announcement_receipts"

    announcement_id: Mapped[int] = mapped_column(ForeignKey("announcements.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)
    read_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    acked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Channel(Base):
    """A place to talk. Public channels are open to everyone; a helpdesk channel is one employee's private thread
    with the HR team (visible to that employee and to HR admins only)."""
    __tablename__ = "channels"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), default="public", index=True)   # public | helpdesk
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default="open")              # helpdesk: open | resolved
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)

    owner: Mapped[User | None] = relationship(foreign_keys=[owner_id], lazy="joined")


class ChannelMessage(Base):
    __tablename__ = "channel_messages"
    __table_args__ = (Index("ix_channel_messages_channel_id", "channel_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id", ondelete="CASCADE"))
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    body: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)          # {"redacted": [...], "from_assistant": {...}}
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    author: Mapped[User | None] = relationship(lazy="joined")


class ChannelRead(Base):
    """How far each person has read in each channel, for unread counts."""
    __tablename__ = "channel_reads"

    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    last_read_id: Mapped[int] = mapped_column(Integer, default=0)


class AccessRequest(Base):
    """Someone signed in with Google but has no ClaimSense account yet, and asks HR to let them in.

    Google has verified `email` and `sub`; the person adds their name and the email of their HR contact. HR then
    approves (which creates the account, already linked to that Google login) or rejects. A request starts as a
    "draft" bound to the browser by a short-lived cookie, so nobody can file a request for an email they don't own.
    """
    __tablename__ = "access_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), index=True)
    google_sub: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(120), default="")
    hr_email: Mapped[str | None] = mapped_column(String(254), nullable=True, index=True)
    department: Mapped[str | None] = mapped_column(String(80), nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)   # draft | pending | approved | rejected
    token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

class ExpenseBill(Base):
    __tablename__ = "expense_bills"
    __table_args__ = (Index("unique_employee_receipt", "user_id", "digest", unique=True),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    employee: Mapped[str] = mapped_column(String(254))
    team: Mapped[str] = mapped_column(String(80))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow)
    spent_on: Mapped[str] = mapped_column(String(10), index=True)
    category: Mapped[str] = mapped_column(String(80))
    paise: Mapped[int] = mapped_column(Integer)
    check: Mapped[str] = mapped_column(Text)
    version: Mapped[str] = mapped_column(String(80))
    digest: Mapped[str] = mapped_column(String(64))
    mime: Mapped[str] = mapped_column(String(32))
    priority: Mapped[str | None] = mapped_column(String(8))
    receipt: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    status: Mapped[str] = mapped_column(String(12), default="pending")
    reviewer: Mapped[str | None] = mapped_column(String(254))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decision_note: Mapped[str | None] = mapped_column(Text)                   # HR's reason, shown to the employee
    nights: Mapped[int | None] = mapped_column(Integer)
    vendor: Mapped[str | None] = mapped_column(String(120))
    purpose: Mapped[str | None] = mapped_column(Text)                         # what it was for, in the employee's words
    late_reason: Mapped[str | None] = mapped_column(Text)                     # set = sent after the deadline
    declaration: Mapped[str | None] = mapped_column(Text)                     # set = lost receipt, no file
    ai_check: Mapped[dict | None] = mapped_column(JSON)                       # assistant/bill_check.py; only HR sees it


class LeaveRequest(Base):
    """An employee's request for time off. The day count leaves out weekends and the holidays in holidays.py, and is
    fixed when the request is sent. Only a person in HR changes the status; nothing here is decided by a model."""
    __tablename__ = "leave_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    employee: Mapped[str] = mapped_column(String(254))
    name: Mapped[str] = mapped_column(String(120))
    team: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(16))                            # leave.KINDS
    start_on: Mapped[str] = mapped_column(String(10), index=True)
    end_on: Mapped[str] = mapped_column(String(10))
    days: Mapped[int] = mapped_column(Integer)                               # working days only
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="pending")       # pending | approved | rejected | cancelled
    requested_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    reviewer: Mapped[str | None] = mapped_column(String(254))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decision_note: Mapped[str | None] = mapped_column(Text)                  # HR's reason, shown to the employee


class SavedAnswer(Base):
    """The answer cache on disk, so a restart does not empty it (only used with CACHE_BACKEND=memory). The question
    itself is not kept, only its hash: chat text must not outlive a chat the employee deletes."""
    __tablename__ = "saved_answers"
    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(String(255), index=True)
    digest: Mapped[str] = mapped_column(String(64))
    embedder: Mapped[str] = mapped_column(String(40))
    entry: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class TeamAllowance(Base):
    __tablename__ = "team_allowances"
    month: Mapped[str] = mapped_column(String(7), primary_key=True)
    team: Mapped[str] = mapped_column(String(80), primary_key=True)
    paise: Mapped[int] = mapped_column(Integer)


# ================================================================== performance
class PerfGoal(Base):
    """One agreed piece of work: a number to reach by a date. Only HR agrees it and confirms it (performance.py)."""
    __tablename__ = "perf_goals"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    detail: Mapped[str] = mapped_column(Text, default="")
    unit: Mapped[str] = mapped_column(String(40), default="")
    target: Mapped[float] = mapped_column(Float)
    actual: Mapped[float] = mapped_column(Float, default=0.0)
    weight: Mapped[int] = mapped_column(Integer, default=1)                  # 1 to 5
    due_on: Mapped[str] = mapped_column(String(10))                          # as agreed; leave moves it when it is read
    confidence: Mapped[int | None] = mapped_column(Integer)                  # the employee's own chance of being on time
    status: Mapped[str] = mapped_column(String(12), default="proposed", index=True)   # proposed | open | sent | done | declined | dropped
    note: Mapped[str | None] = mapped_column(Text)                           # HR's reason, shown to the employee
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    sent_on: Mapped[str | None] = mapped_column(String(10))                  # India's date
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by: Mapped[str | None] = mapped_column(String(254))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)   # last time HR confirmed or returned it
    reviews: Mapped[list] = mapped_column(JSON, default=list)                # hours each of those took: [[answered at, hours]]


class PerfCheck(Base):
    """A sample of finished work that a person in HR looked at: how many items, and how many had an error."""
    __tablename__ = "perf_checks"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    goal_id: Mapped[int | None] = mapped_column(ForeignKey("perf_goals.id", ondelete="SET NULL"))
    what: Mapped[str] = mapped_column(String(200))
    items: Mapped[int] = mapped_column(Integer)
    errors: Mapped[int] = mapped_column(Integer)
    checked_by: Mapped[str] = mapped_column(String(254))
    checked_on: Mapped[str] = mapped_column(String(10), index=True)
    note: Mapped[str | None] = mapped_column(Text)
    question: Mapped[str | None] = mapped_column(Text)                       # the employee disagrees: not counted until answered
    questioned_at: Mapped[datetime | None] = mapped_column(DateTime)
    answer: Mapped[str | None] = mapped_column(Text)
    answered_by: Mapped[str | None] = mapped_column(String(254))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    void: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PerfNote(Base):
    """Something written on a person's performance page, or the fact that HR opened it. `user_id` is whose page."""
    __tablename__ = "perf_notes"
    __table_args__ = (Index("ix_perf_notes_kind_user", "kind", "user_id", "id"),
                      Index("unique_perf_view_per_day", "user_id", "author_id", "day", unique=True))
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(12))                            # checkin | thanks | message | view
    text: Mapped[str] = mapped_column(Text, default="")
    blocked: Mapped[str | None] = mapped_column(Text)                        # check-ins only: what is in the way
    day: Mapped[str | None] = mapped_column(String(10))                      # views only, so each is kept once a day
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Promotion(Base):
    """A request for the next grade. Only a person in HR approves it, and that changes the grade on the account."""
    __tablename__ = "promotions"
    __table_args__ = (Index("one_open_promotion", "user_id", unique=True, sqlite_where=text("status = 'open'"),
                            postgresql_where=text("status = 'open'")),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    from_grade: Mapped[str | None] = mapped_column(String(16), nullable=True)
    to_grade: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(Text)
    requested_by: Mapped[str] = mapped_column(String(254))
    by_employee: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(12), default="open")          # open | approved | rejected
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_by: Mapped[str | None] = mapped_column(String(254))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decision_note: Mapped[str | None] = mapped_column(Text)                  # HR's reason, shown to the employee


# ================================================================== projects and tasks
class Project(Base):
    """A piece of work with members and one leader. Only HR creates it and names the leader (api/projects.py)."""
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    detail: Mapped[str] = mapped_column(Text, default="")
    due_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(String(8), default="active", index=True)        # active | closed
    leader_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    target_title: Mapped[str | None] = mapped_column(String(200), nullable=True)        # what the project must reach
    target: Mapped[float | None] = mapped_column(Float, nullable=True)
    target_unit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reached: Mapped[float | None] = mapped_column(Float, nullable=True)                 # kept up to date by the leader or HR
    created_by: Mapped[str] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ProjectMember(Base):
    __tablename__ = "project_members"
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)


class ProjectTask(Base):
    """One task for one person, with the day and time it is due. The leader of the project, or HR, reviews it."""
    __tablename__ = "project_tasks"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    detail: Mapped[str] = mapped_column(Text, default="")
    due_on: Mapped[str] = mapped_column(String(10))                          # India's date
    due_time: Mapped[str] = mapped_column(String(5))                         # India's time, HH:MM
    due_at: Mapped[datetime] = mapped_column(DateTime, index=True)           # the same moment in UTC
    status: Mapped[str] = mapped_column(String(10), default="assigned", index=True)   # assigned | started | done | reviewed | cancelled
    assigned_by: Mapped[str] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    done_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    marks: Mapped[dict | None] = mapped_column(JSON, nullable=True)          # {criterion: strong | fine | weak}
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)     # the reviewer's words, shown to the person
    reviewed_by: Mapped[str | None] = mapped_column(String(254), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
