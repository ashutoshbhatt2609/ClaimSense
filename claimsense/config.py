"""Application settings. Everything is read from environment variables (and from a local .env in development)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env loader: KEY=value lines, '#' comments. Real environment variables always win."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.split(" #", 1)[0].strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def _env(key: str, default: str) -> str:
    return os.getenv(key, default)


def _f(key: str, default: float) -> float:
    return float(os.getenv(key, "").strip() or default)      # set but empty (hosting dashboards do this) = default


def _b(key: str, default: bool) -> bool:
    return os.getenv(key, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    # ---- Runtime ----
    app_env: str = field(default_factory=lambda: _env("APP_ENV", "development"))          # development | production
    database_url: str = field(default_factory=lambda: _env("DATABASE_URL", ""))
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", str(ROOT / "data"))))
    seed_dir: Path = field(default_factory=lambda: Path(_env("SEED_POLICIES_DIR", str(ROOT / "policies"))))
    seed_sample_policies: bool = field(default_factory=lambda: _b("SEED_SAMPLE_POLICIES", True))
    web_dir: Path = field(default_factory=lambda: Path(_env("WEB_DIR", str(ROOT / "web"))))

    # ---- Companies (claimsense/tenants.py) ----
    tenancy: str = field(default_factory=lambda: _env("TENANCY", "single").lower())       # single | multi
    tenant: str = "main"                  # which company this Settings belongs to (set by the tenant registry)
    db_schema: str = field(default_factory=lambda: _env("DB_SCHEMA", ""))                 # Postgres schema; "" = public
    # Read-only copy of the database for dashboards and exports, and PgBouncer (transaction pooling) support.
    database_replica_url: str = field(default_factory=lambda: _env("DATABASE_REPLICA_URL", ""))
    db_pgbouncer: bool = field(default_factory=lambda: _b("DB_PGBOUNCER", False))

    # ---- Stored files (claimsense/storage.py) ----
    file_storage: str = field(default_factory=lambda: _env("FILE_STORAGE", "db").lower())  # db | disk | s3 | gcs
    storage_bucket: str = field(default_factory=lambda: _env("STORAGE_BUCKET", ""))
    storage_endpoint: str = field(default_factory=lambda: _env("STORAGE_ENDPOINT", ""))    # S3-compatible servers (MinIO)
    # Master key that wraps each company's data key: 32 random bytes, base64. Or a Google Cloud KMS key name.
    data_encryption_key: str = field(default_factory=lambda: _env("DATA_ENCRYPTION_KEY", ""))
    kms_key_name: str = field(default_factory=lambda: _env("KMS_KEY_NAME", ""))
    analytics_export: bool = field(default_factory=lambda: _b("ANALYTICS_EXPORT", False))
    audit_signing_key: str = field(default_factory=lambda: _env("AUDIT_SIGNING_KEY", ""))

    # ---- Company sign-in (OpenID Connect: Entra, Okta, Google Workspace) and SCIM provisioning ----
    oidc_issuer: str = field(default_factory=lambda: _env("OIDC_ISSUER", ""))
    oidc_client_id: str = field(default_factory=lambda: _env("OIDC_CLIENT_ID", ""))
    oidc_client_secret: str = field(default_factory=lambda: _env("OIDC_CLIENT_SECRET", ""))
    oidc_name: str = field(default_factory=lambda: _env("OIDC_NAME", "your company account"))
    scim_token: str = field(default_factory=lambda: _env("SCIM_TOKEN", ""))

    # ---- Accounts ----
    admin_email: str = field(default_factory=lambda: _env("ADMIN_EMAIL", ""))
    # More HR admins, comma-separated. Each gets the same rights as the first one and signs in with Google (or with
    # an invite from another admin). Set it empty to have none.
    extra_admin_emails: str = field(default_factory=lambda: _env("EXTRA_ADMIN_EMAILS", "gavinashreddy59@gmail.com"))
    # Sample employees, claims, leave, tasks and notices, added once so no page is empty (demo.py). 0 = off.
    demo_data: bool = field(default_factory=lambda: _b("DEMO_DATA", True))
    admin_password: str = field(default_factory=lambda: _env("ADMIN_PASSWORD", ""))
    admin_name: str = field(default_factory=lambda: _env("ADMIN_NAME", "HR Administrator"))
    demo_password: str = field(default_factory=lambda: _env("DEMO_EMPLOYEE_PASSWORD", ""))  # seeds demo employees if set
    session_hours: float = field(default_factory=lambda: _f("SESSION_HOURS", 12))
    invite_hours: float = field(default_factory=lambda: _f("INVITE_HOURS", 72))
    cookie_secure: bool = field(default_factory=lambda: _b("COOKIE_SECURE", False))
    # Render, Railway and Fly publish the service address themselves; PUBLIC_URL always wins.
    public_url: str = field(default_factory=lambda: _env("PUBLIC_URL", os.getenv("RENDER_EXTERNAL_URL")
                                                         or (f"https://{os.environ['RAILWAY_PUBLIC_DOMAIN']}" if os.getenv("RAILWAY_PUBLIC_DOMAIN") else "")
                                                         or "http://localhost:8000"))
    max_upload_mb: float = field(default_factory=lambda: _f("MAX_UPLOAD_MB", 15))
    google_client_id: str = field(default_factory=lambda: _env("GOOGLE_CLIENT_ID", ""))
    google_client_secret: str = field(default_factory=lambda: _env("GOOGLE_CLIENT_SECRET", ""))
    # Comma-separated email domains allowed to use Google sign-in (e.g. "acme.com"). Empty = any domain, but the
    # person must still have an account that HR created.
    google_allowed_domains: str = field(default_factory=lambda: _env("GOOGLE_ALLOWED_DOMAINS", ""))
    chat_per_minute: int = field(default_factory=lambda: int(_f("CHAT_PER_MINUTE", 30)))
    # Whole-company limits (0 = none). At 80% of the AI budget HR sees a warning; at 100% answers keep coming, but
    # only from the cache, the limits table or a quoted clause, until the next month (claimsense/budget.py).
    company_chat_per_minute: int = field(default_factory=lambda: int(_f("COMPANY_CHAT_PER_MINUTE", 0)))
    monthly_ai_budget_inr: float = field(default_factory=lambda: _f("MONTHLY_AI_BUDGET_INR", 0))
    # Tokens a day, from midnight in India (0 = no limit): at the limit no model is called (claimsense/tokens.py).
    tokens_per_person_per_day: int = field(default_factory=lambda: int(_f("TOKENS_PER_PERSON_PER_DAY", 20000)))
    tokens_per_company_per_day: int = field(default_factory=lambda: int(_f("TOKENS_PER_COMPANY_PER_DAY", 0)))
    # The longest prompt a chat question may send (0 = no cap); see prompts.fit.
    prompt_max_tokens: int = field(default_factory=lambda: int(_f("PROMPT_MAX_TOKENS", 1500)))

    # ---- Providers (every one has a local fallback, so the app runs with no external services) ----
    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "mock"))        # mock | claude | gemini | vertex | selfhosted
    # claude: Claude answers first. Gemini (GEMINI_API_KEY, or VERTEX_PROJECT) becomes the second choice when it is set
    # up, then LLM_FALLBACK_URL, then the fixed rules. See claimsense/assistant/claude.py.
    # A space, line break or quote mark pasted around the key would make every call fail, so they are dropped.
    anthropic_api_key: str = field(default_factory=lambda: _env("ANTHROPIC_API_KEY", "").strip(" \t\r\n\"'"))
    claude_model_lite: str = field(default_factory=lambda: _env("CLAUDE_MODEL_LITE", "claude-haiku-5-5"))
    claude_model_strong: str = field(default_factory=lambda: _env("CLAUDE_MODEL_STRONG", "claude-opus-5-6"))
    price_claude_lite: tuple = field(default_factory=lambda: (_f("PRICE_CLAUDE_LITE_IN", 0.10), _f("PRICE_CLAUDE_LITE_OUT", 0.50)))
    price_claude_strong: tuple = field(default_factory=lambda: (_f("PRICE_CLAUDE_STRONG_IN", 4.0), _f("PRICE_CLAUDE_STRONG_OUT", 20.0)))
    second_models: dict | None = None     # MODEL_LITE / MODEL_STRONG and their prices, kept for the second provider
    # vertex: Gemini on Google Cloud in a chosen region, signed in with the server's own Google Cloud identity.
    vertex_project: str = field(default_factory=lambda: _env("VERTEX_PROJECT", ""))
    vertex_location: str = field(default_factory=lambda: _env("VERTEX_LOCATION", "asia-south1"))
    # selfhosted: your own OpenAI-compatible server (vLLM, Ollama). SOVEREIGN=1 refuses any setting that would send
    # data outside the customer's network.
    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", ""))
    llm_api_key: str = field(default_factory=lambda: _env("LLM_API_KEY", ""))
    sovereign: bool = field(default_factory=lambda: _b("SOVEREIGN", False))
    # Trying a new model on live traffic (claimsense/assistant/rollout.py).
    candidate_mode: str = field(default_factory=lambda: _env("CANDIDATE_MODE", "off").lower())    # off | shadow | canary
    candidate_percent: float = field(default_factory=lambda: _f("CANDIDATE_PERCENT", 5))
    candidate_model_lite: str = field(default_factory=lambda: _env("CANDIDATE_MODEL_LITE", ""))
    candidate_model_strong: str = field(default_factory=lambda: _env("CANDIDATE_MODEL_STRONG", ""))
    price_candidate_lite: tuple = field(default_factory=lambda: (_f("PRICE_CANDIDATE_LITE_IN", 0.10), _f("PRICE_CANDIDATE_LITE_OUT", 0.40)))
    price_candidate_strong: tuple = field(default_factory=lambda: (_f("PRICE_CANDIDATE_STRONG_IN", 0.30), _f("PRICE_CANDIDATE_STRONG_OUT", 2.50)))
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY", ""))
    model_lite: str = field(default_factory=lambda: _env("MODEL_LITE", "gemini-2.5-flash-lite"))
    model_strong: str = field(default_factory=lambda: _env("MODEL_STRONG", "gemini-2.5-flash"))
    llm_annotation: bool = field(default_factory=lambda: _b("LLM_ANNOTATION", True))       # LLM-assisted tagging on upload
    embedder: str = field(default_factory=lambda: _env("EMBEDDER", "auto"))                # auto | bge | hash
    reranker: str = field(default_factory=lambda: _env("RERANKER", "auto"))                # auto | cross | lexical
    vector_backend: str = field(default_factory=lambda: _env("VECTOR_BACKEND", "memory"))  # memory | qdrant
    qdrant_url: str = field(default_factory=lambda: _env("QDRANT_URL", "http://localhost:6333"))
    cache_backend: str = field(default_factory=lambda: _env("CACHE_BACKEND", "memory"))    # memory | redis
    redis_url: str = field(default_factory=lambda: _env("REDIS_URL", "redis://localhost:6379/0"))
    # Backup provider for the LLM gateway (any OpenAI-compatible API: OpenAI, Groq, Together, OpenRouter, vLLM,
    # Ollama at http://host:11434/v1). Empty = no backup; if Gemini fails, answers quote the clause.
    llm_fallback_url: str = field(default_factory=lambda: _env("LLM_FALLBACK_URL", ""))
    llm_fallback_key: str = field(default_factory=lambda: _env("LLM_FALLBACK_KEY", ""))
    llm_fallback_name: str = field(default_factory=lambda: _env("LLM_FALLBACK_NAME", "backup"))
    fallback_model_lite: str = field(default_factory=lambda: _env("FALLBACK_MODEL_LITE", ""))
    fallback_model_strong: str = field(default_factory=lambda: _env("FALLBACK_MODEL_STRONG", ""))
    price_fallback_lite: tuple = field(default_factory=lambda: (_f("PRICE_FALLBACK_LITE_IN", 0.15), _f("PRICE_FALLBACK_LITE_OUT", 0.60)))
    price_fallback_strong: tuple = field(default_factory=lambda: (_f("PRICE_FALLBACK_STRONG_IN", 0.15), _f("PRICE_FALLBACK_STRONG_OUT", 0.60)))
    llm_hedge_ms: float = field(default_factory=lambda: _f("LLM_HEDGE_MS", 0))       # 0 = no hedged requests
    # Cache pre-warming after each publish: how many top questions to answer for every grade × city tier (0 = off),
    # and a hard cap on model calls per warm-up (each call is billed like an employee's question).
    # Extra name detection on top of the directory and cue words: "off" or "presidio" (needs presidio-analyzer
    # and a spaCy English model; see requirements-full.txt).
    pii_ner: str = field(default_factory=lambda: _env("PII_NER", "off").lower())
    # Background jobs (document processing). background = uploads return at once and a worker reads the file;
    # inline = read it during the upload request. JOB_WORKERS threads per process (0 = run `python -m claimsense worker`).
    job_mode: str = field(default_factory=lambda: _env("JOB_MODE", "background").lower())
    job_workers: int = field(default_factory=lambda: int(_f("JOB_WORKERS", 1)))
    job_max_attempts: int = field(default_factory=lambda: int(_f("JOB_MAX_ATTEMPTS", 3)))
    job_timeout_seconds: int = field(default_factory=lambda: int(_f("JOB_TIMEOUT_SECONDS", 600)))
    # Delete chats untouched for this many days and anonymise their cost-log rows (0 = keep until deleted).
    chat_retention_days: int = field(default_factory=lambda: int(_f("CHAT_RETENTION_DAYS", 0)))
    # Post a wish in Announcements on each festival and public holiday (claimsense/holidays.py).
    festival_wishes: bool = field(default_factory=lambda: _b("FESTIVAL_WISHES", True))
    # Observability. /metrics needs METRICS_TOKEN as a Bearer token (in production it is off without one).
    metrics_token: str = field(default_factory=lambda: _env("METRICS_TOKEN", ""))
    otel_endpoint: str = field(default_factory=lambda: _env("OTEL_EXPORTER_OTLP_ENDPOINT", ""))
    otel_service_name: str = field(default_factory=lambda: _env("OTEL_SERVICE_NAME", "claimsense"))
    sentry_dsn: str = field(default_factory=lambda: _env("SENTRY_DSN", ""))
    sentry_traces_rate: float = field(default_factory=lambda: _f("SENTRY_TRACES_SAMPLE_RATE", 0.0))
    prewarm_questions: int = field(default_factory=lambda: int(_f("PREWARM_QUESTIONS", 20)))
    prewarm_max_calls: int = field(default_factory=lambda: int(_f("PREWARM_MAX_CALLS", 500)))
    llm_max_concurrency: int = field(default_factory=lambda: int(_f("LLM_MAX_CONCURRENCY", 32)))   # per process
    # The provider's quota per model, divided by the number of processes; 0 = do not pace calls (assistant/quota.py)
    llm_requests_per_minute: int = field(default_factory=lambda: int(_f("LLM_REQUESTS_PER_MINUTE", 0)))
    llm_timeout: float = field(default_factory=lambda: _f("LLM_TIMEOUT_SECONDS", 20))
    mock_llm_latency_ms: float = field(default_factory=lambda: _f("MOCK_LLM_LATENCY_MS", 0))      # load tests only

    # ---- Capacity (per process). Total = these x WEB_CONCURRENCY x replicas. ----
    threadpool_size: int = field(default_factory=lambda: int(_f("THREADPOOL_SIZE", 64)))      # concurrent requests
    db_pool_size: int = field(default_factory=lambda: int(_f("DB_POOL_SIZE", 10)))   # SQLite: raised to threadpool
    db_max_overflow: int = field(default_factory=lambda: int(_f("DB_MAX_OVERFLOW", 20)))
    kb_refresh_seconds: float = field(default_factory=lambda: _f("KB_REFRESH_SECONDS", 5))

    # ---- Claims (claimsense/claims.py). The defaults are the sample policy's rules: EXP-1.1 and EXP-1.3 ----
    claim_deadline_days: int = field(default_factory=lambda: int(_f("CLAIM_DEADLINE_DAYS", 30)))
    declaration_max_inr: float = field(default_factory=lambda: _f("DECLARATION_MAX_INR", 1000))
    declarations_per_quarter: int = field(default_factory=lambda: int(_f("DECLARATIONS_PER_QUARTER", 2)))
    # Let employees fill the claim form from a receipt photo, and give HR a second opinion on each new claim. Both send
    # the receipt to the model provider, so they are off until switched on, or until LLM_PROVIDER=claude is chosen.
    receipt_reading: bool = field(default_factory=lambda: _b("RECEIPT_READING", _env("LLM_PROVIDER", "") == "claude"))
    bill_check: bool = field(default_factory=lambda: _b("BILL_CHECK", _env("LLM_PROVIDER", "") == "claude"))
    # Part of the bill check: look up on the web whether the business on the bill exists. Needs Claude. Only the business
    # name and its area are searched for.
    place_check: bool = field(default_factory=lambda: _b("PLACE_CHECK", True))

    # ---- Quality thresholds ----
    cache_threshold: float = field(default_factory=lambda: _f("CACHE_THRESHOLD", 0.86))
    refuse_below: float = field(default_factory=lambda: _f("REFUSE_BELOW", 0.34))

    # ---- Cost model (INR). Check current provider prices before quoting numbers. ----
    usd_inr: float = field(default_factory=lambda: _f("USD_INR", 88.0))
    price_lite: tuple = field(default_factory=lambda: (_f("PRICE_LITE_IN", 0.10), _f("PRICE_LITE_OUT", 0.40)))
    price_strong: tuple = field(default_factory=lambda: (_f("PRICE_STRONG_IN", 0.30), _f("PRICE_STRONG_OUT", 2.50)))
    cpu_inr_per_sec: float = field(default_factory=lambda: _f("CPU_INR_PER_SEC", 0.0008))
    vector_inr_per_op: float = field(default_factory=lambda: _f("VECTOR_INR_PER_OP", 0.0004))
    infra_inr_per_month: float = field(default_factory=lambda: _f("INFRA_INR_PER_MONTH", 3000))
    queries_per_month: float = field(default_factory=lambda: _f("QUERIES_PER_MONTH", 200000))
    queries_per_policy_version: float = field(default_factory=lambda: _f("QUERIES_PER_POLICY_VERSION", 50000))

    gemini_saver: bool = field(default_factory=lambda: _b("GEMINI_SAVER", False))
    saver_hosted_backup: bool = field(default_factory=lambda: _b("SAVER_HOSTED_BACKUP", False))

    def __post_init__(self):
        if self.gemini_saver and self.llm_provider == "gemini":
            self.prewarm_questions = 0
            self.llm_annotation = False
            self.candidate_mode = "off"
            self.llm_hedge_ms = 0
            if not self.saver_hosted_backup:
                self.llm_fallback_url = ""
            if not self.gemini_api_key and not self.llm_fallback_url:
                self.llm_provider = "mock"
        else:
            self.gemini_saver = False
        if self.llm_provider == "claude":
            self.prewarm_questions = 0            # Claude is asked only when a person needs it
            if self.second_models is None:        # (a company's copy of these settings has already been through this)
                self.second_models = {"lite": self.model_lite, "strong": self.model_strong,
                                      "prices": {"lite": self.price_lite, "strong": self.price_strong}}
                self.model_lite, self.model_strong = self.claude_model_lite, self.claude_model_strong
                self.price_lite, self.price_strong = self.price_claude_lite, self.price_claude_strong
        if not self.database_url:
            self.database_url = f"sqlite:///{(self.data_dir / 'claimsense.db').as_posix()}"

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def oidc_enabled(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_client_id and self.oidc_client_secret)

    @property
    def google_domains(self) -> set[str]:
        return {d.strip().lower().lstrip("@") for d in self.google_allowed_domains.split(",") if d.strip()}

    @property
    def google_redirect_uri(self) -> str:
        return self.public_url.rstrip("/") + "/api/auth/google/callback"

    @property
    def second_provider(self) -> str | None:
        """Which Gemini stands behind Claude, if one is set up."""
        if self.llm_provider != "claude":
            return None
        return "gemini" if self.gemini_api_key else "vertex" if self.vertex_project else None

    def price(self, model: str) -> tuple:
        return self.price_strong if model == self.model_strong else self.price_lite

    def ensure_dirs(self) -> None:
        # Only SQLite needs local disk; with Postgres the app keeps no files of its own.
        if self.database_url.startswith("sqlite"):
            self.data_dir.mkdir(parents=True, exist_ok=True)

    def scale_advice(self) -> list[str]:
        """Production settings that work but will hurt at scale or under audit. Printed by `check`, logged at start."""
        if not self.is_production:
            return []
        out = []
        workers = int(_f("WEB_CONCURRENCY", 1))
        if self.cache_backend != "redis" and workers > 1:
            out.append(f"WEB_CONCURRENCY={workers} with CACHE_BACKEND={self.cache_backend}: each worker keeps its own "
                       "answer cache and rate limits. Use Redis (CACHE_BACKEND=redis, REDIS_URL) for more than one "
                       "process or instance")
        if self.embedder == "hash" or self.reranker == "lexical":
            out.append("EMBEDDER=hash / RERANKER=lexical are the free-plan fallbacks; use bge / cross "
                       "(addons/deploy/Dockerfile.production) for better search")
        if self.llm_provider == "gemini" and not self.llm_fallback_url:
            out.append("No backup model provider (LLM_FALLBACK_URL): if Gemini is down, answers quote the clause")
        if self.llm_provider == "claude" and not (self.second_provider or self.llm_fallback_url):
            out.append("No second model provider (GEMINI_API_KEY or LLM_FALLBACK_URL): if Claude is down, answers quote the clause")
        if self.chat_retention_days <= 0:
            out.append("CHAT_RETENTION_DAYS=0 keeps chats forever; set a period (e.g. 90) for data minimisation")
        if not self.metrics_token:
            out.append("METRICS_TOKEN is empty, so /metrics is off: no Prometheus monitoring")
        peak = workers * (self.db_pool_size + self.db_max_overflow)
        if self.database_url.startswith("postgres") and peak > 50:
            out.append(f"Up to {peak} database connections per instance (WEB_CONCURRENCY x (DB_POOL_SIZE + "
                       "DB_MAX_OVERFLOW)); times the number of instances, keep it under the database's limit")
        return out

    def validate(self) -> list[str]:
        """Problems that must stop a production start."""
        problems = self._option_problems()
        if self.sovereign:
            problems += self._sovereign_problems()
        if self.is_production:
            if not self.cookie_secure:
                problems.append("COOKIE_SECURE must be on in production (serve over HTTPS)")
            if not self.public_url.startswith("https://"):
                problems.append("PUBLIC_URL must be the https:// address people use")
            if bool(self.google_client_id) != bool(self.google_client_secret):
                problems.append("Set both GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET, or neither")
            if self.llm_provider == "gemini" and not self.gemini_api_key and not (self.gemini_saver and self.llm_fallback_url):
                problems.append("GEMINI_API_KEY is required when LLM_PROVIDER=gemini")
            if self.llm_provider == "claude" and not self.anthropic_api_key:
                problems.append("ANTHROPIC_API_KEY is required when LLM_PROVIDER=claude")
            if self.llm_fallback_url and not self.fallback_model_lite:
                problems.append("FALLBACK_MODEL_LITE is required when LLM_FALLBACK_URL is set")
            if self.metrics_token and len(self.metrics_token) < 24:
                problems.append("METRICS_TOKEN must be at least 24 characters (or leave it empty to turn /metrics off)")
            if self.llm_fallback_url and not self.llm_fallback_url.startswith(("https://", "http://")):
                problems.append("LLM_FALLBACK_URL must start with https:// (or http:// for a private network)")
        return problems


    def _option_problems(self) -> list[str]:
        def one_of(name: str, value: str, allowed: tuple) -> None:
            if value not in allowed:
                out.append(f"{name} must be one of: {', '.join(allowed)}")

        def needs(name: str, value, when: bool, because: str) -> None:
            if when and not value:
                out.append(f"{name} is required when {because}")

        out: list[str] = []
        if 0 < self.prompt_max_tokens < 700:
            out.append("PROMPT_MAX_TOKENS must be at least 700 (or 0 for no cap): the instructions and a long question need that")
        one_of("TENANCY", self.tenancy, ("single", "multi"))
        one_of("LLM_PROVIDER", self.llm_provider, ("mock", "claude", "gemini", "vertex", "selfhosted"))
        one_of("FILE_STORAGE", self.file_storage, ("db", "disk", "s3", "gcs"))
        one_of("CANDIDATE_MODE", self.candidate_mode, ("off", "shadow", "canary"))
        needs("LLM_BASE_URL", self.llm_base_url, self.llm_provider == "selfhosted", "LLM_PROVIDER=selfhosted")
        needs("VERTEX_PROJECT", self.vertex_project, self.llm_provider == "vertex", "LLM_PROVIDER=vertex")
        needs("STORAGE_BUCKET", self.storage_bucket, self.file_storage in ("s3", "gcs"), "FILE_STORAGE is s3 or gcs")
        needs("CANDIDATE_MODEL_LITE", self.candidate_model_lite, self.candidate_mode != "off", "CANDIDATE_MODE is on")
        if self.db_schema and not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", self.db_schema):
            out.append("DB_SCHEMA must be lowercase letters, digits and underscores")
        if self.analytics_export and self.file_storage == "db":
            out.append("ANALYTICS_EXPORT needs FILE_STORAGE=disk, s3 or gcs to write to")
        if self.oidc_issuer:
            if not self.oidc_issuer.startswith("https://"):
                out.append("OIDC_ISSUER must start with https://")
            if any(x in self.oidc_issuer for x in ("/common", "/organizations", "/consumers")):
                out.append("OIDC_ISSUER must name your own Entra tenant, not /common: anyone could sign in")
        if self.scim_token and len(self.scim_token) < 32:
            out.append("SCIM_TOKEN must be at least 32 characters")
        return out

    def _sovereign_problems(self) -> list[str]:
        """SOVEREIGN=1 promises that nothing leaves the customer's network: refuse to start if a setting breaks that."""
        out = []
        for name, url in (("LLM_BASE_URL", self.llm_base_url), ("LLM_FALLBACK_URL", self.llm_fallback_url),
                          ("STORAGE_ENDPOINT", self.storage_endpoint), ("OTEL_EXPORTER_OTLP_ENDPOINT", self.otel_endpoint)):
            if url and not is_private_url(url):
                out.append(f"SOVEREIGN=1: {name} must be a private address")
        if self.llm_provider not in ("selfhosted", "mock"):
            out.append("SOVEREIGN=1: LLM_PROVIDER must be selfhosted")
        if self.receipt_reading:
            out.append("SOVEREIGN=1: RECEIPT_READING must be off (it sends receipts to the model provider)")
        if self.bill_check:
            out.append("SOVEREIGN=1: BILL_CHECK must be off (it sends receipts to the model provider)")
        if self.sentry_dsn:
            out.append("SOVEREIGN=1: SENTRY_DSN must be empty")
        if self.google_enabled:
            out.append("SOVEREIGN=1: turn off Google sign-in (use OIDC_ISSUER with the customer's identity provider)")
        if self.file_storage == "gcs" or self.kms_key_name or (self.file_storage == "s3" and not self.storage_endpoint):
            out.append("SOVEREIGN=1: use FILE_STORAGE=db, disk, or s3 with a private STORAGE_ENDPOINT, and no KMS_KEY_NAME")
        return out


def is_private_url(url: str) -> bool:
    """A host on a private network: a private or loopback IP, a bare container name, or an internal-only suffix."""
    import ipaddress
    from urllib.parse import urlparse

    host = urlparse(url).hostname or ""
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback
    except ValueError:
        return bool(host) and ("." not in host or host.endswith((".internal", ".local", ".svc", ".lan")))


@dataclass(frozen=True)
class Levers:
    """The four cost levers from the brief, plus rules answers. The eval switches them on one at a time."""
    cache: bool = True
    routing: bool = True
    retrieval: bool = True
    trimming: bool = True
    rules: bool = True          # answer plain limit lookups from the limits table, with no model call

    @classmethod
    def ladder(cls):
        return [
            ("Basic RAG", cls(False, False, False, False, False)),
            ("+ Cache", cls(True, False, False, False, False)),
            ("+ Routing", cls(True, True, False, False, False)),
            ("+ Retrieval", cls(True, True, True, False, False)),
            ("+ Trimming", cls(True, True, True, True, False)),
            ("+ Rules", cls(True, True, True, True, True)),
        ]

    @classmethod
    def from_dict(cls, d: dict | None) -> "Levers":
        d = d or {}
        return cls(**{k: bool(d[k]) for k in ("cache", "routing", "retrieval", "trimming", "rules") if k in d})

    def to_dict(self) -> dict:
        return {"cache": self.cache, "routing": self.routing, "retrieval": self.retrieval, "trimming": self.trimming,
                "rules": self.rules}
