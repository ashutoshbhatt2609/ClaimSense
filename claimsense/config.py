"""Application settings. Everything is read from environment variables (and from a local .env in development)."""
from __future__ import annotations

import os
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
    return float(os.getenv(key, default))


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

    # ---- Accounts ----
    admin_email: str = field(default_factory=lambda: _env("ADMIN_EMAIL", ""))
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

    # ---- Providers (every one has a local fallback, so the app runs with no external services) ----
    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "mock"))        # mock | gemini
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
    llm_max_concurrency: int = field(default_factory=lambda: int(_f("LLM_MAX_CONCURRENCY", 32)))   # per process
    llm_timeout: float = field(default_factory=lambda: _f("LLM_TIMEOUT_SECONDS", 20))
    mock_llm_latency_ms: float = field(default_factory=lambda: _f("MOCK_LLM_LATENCY_MS", 0))      # load tests only

    # ---- Capacity (per process). Total = these x WEB_CONCURRENCY x replicas. ----
    threadpool_size: int = field(default_factory=lambda: int(_f("THREADPOOL_SIZE", 64)))      # concurrent requests
    db_pool_size: int = field(default_factory=lambda: int(_f("DB_POOL_SIZE", 10)))   # SQLite: raised to threadpool
    db_max_overflow: int = field(default_factory=lambda: int(_f("DB_MAX_OVERFLOW", 20)))
    kb_refresh_seconds: float = field(default_factory=lambda: _f("KB_REFRESH_SECONDS", 5))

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

    def __post_init__(self):
        if not self.database_url:
            self.database_url = f"sqlite:///{(self.data_dir / 'claimsense.db').as_posix()}"

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def google_domains(self) -> set[str]:
        return {d.strip().lower().lstrip("@") for d in self.google_allowed_domains.split(",") if d.strip()}

    @property
    def google_redirect_uri(self) -> str:
        return self.public_url.rstrip("/") + "/api/auth/google/callback"

    def price(self, model: str) -> tuple:
        return self.price_strong if model == self.model_strong else self.price_lite

    def ensure_dirs(self) -> None:
        # Only SQLite needs local disk; with Postgres the app keeps no files of its own.
        if self.database_url.startswith("sqlite"):
            self.data_dir.mkdir(parents=True, exist_ok=True)

    def validate(self) -> list[str]:
        """Problems that must stop a production start."""
        problems = []
        if self.is_production:
            if not self.cookie_secure:
                problems.append("COOKIE_SECURE must be on in production (serve over HTTPS)")
            if not self.public_url.startswith("https://"):
                problems.append("PUBLIC_URL must be the https:// address people use")
            if bool(self.google_client_id) != bool(self.google_client_secret):
                problems.append("Set both GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET, or neither")
            if self.llm_provider == "gemini" and not self.gemini_api_key:
                problems.append("GEMINI_API_KEY is required when LLM_PROVIDER=gemini")
        return problems


@dataclass(frozen=True)
class Levers:
    """The four cost levers from the brief. The eval switches them on one at a time."""
    cache: bool = True
    routing: bool = True
    retrieval: bool = True
    trimming: bool = True

    @classmethod
    def ladder(cls):
        return [
            ("Basic RAG", cls(False, False, False, False)),
            ("+ Cache", cls(True, False, False, False)),
            ("+ Routing", cls(True, True, False, False)),
            ("+ Retrieval", cls(True, True, True, False)),
            ("+ Trimming", cls(True, True, True, True)),
        ]

    @classmethod
    def from_dict(cls, d: dict | None) -> "Levers":
        d = d or {}
        return cls(**{k: bool(d[k]) for k in ("cache", "routing", "retrieval", "trimming") if k in d})

    def to_dict(self) -> dict:
        return {"cache": self.cache, "routing": self.routing, "retrieval": self.retrieval, "trimming": self.trimming}
