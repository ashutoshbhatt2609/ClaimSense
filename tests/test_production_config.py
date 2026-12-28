"""Production hosting: the paid Blueprint and image agree with the app, and risky settings are reported."""
from pathlib import Path

import yaml

from claimsense.config import Settings

ROOT = Path(__file__).resolve().parent.parent
BLUEPRINT = ROOT / "addons" / "deploy" / "render-production.yaml"
DOCKERFILE = ROOT / "addons" / "deploy" / "Dockerfile.production"


def _env(bp: dict) -> dict:
    return {e["key"]: e for e in bp["services"][0]["envVars"]}


def test_blueprint_creates_web_cache_and_database_on_private_networks():
    bp = yaml.safe_load(BLUEPRINT.read_text(encoding="utf-8"))
    web, cache = bp["services"]
    assert web["type"] == "web" and web["numInstances"] >= 2 and web["plan"] != "free"
    assert web["healthCheckPath"] == "/ready"
    assert (ROOT / web["dockerfilePath"]).resolve() == DOCKERFILE.resolve()
    assert cache["type"] == "keyvalue" and cache["ipAllowList"] == []
    assert bp["databases"][0]["ipAllowList"] == [] and bp["databases"][0]["plan"] != "free"


def test_blueprint_settings_are_production_safe():
    env = _env(yaml.safe_load(BLUEPRINT.read_text(encoding="utf-8")))
    assert env["APP_ENV"]["value"] == "production" and env["COOKIE_SECURE"]["value"] == "1"
    assert env["CACHE_BACKEND"]["value"] == "redis" and env["REDIS_URL"]["fromService"]["name"] == "claimsense-cache"
    assert env["METRICS_TOKEN"].get("generateValue") is True
    assert int(env["CHAT_RETENTION_DAYS"]["value"]) > 0
    # secrets are never written into the file: Render asks for them
    for k in ("GEMINI_API_KEY", "ADMIN_PASSWORD", "GOOGLE_CLIENT_SECRET", "LLM_FALLBACK_KEY", "SENTRY_DSN"):
        assert env[k] == {"key": k, "sync": False}


def test_blueprint_database_connections_fit_a_small_postgres():
    bp = yaml.safe_load(BLUEPRINT.read_text(encoding="utf-8"))
    env = _env(bp)
    per_instance = int(env["WEB_CONCURRENCY"]["value"]) * (int(env["DB_POOL_SIZE"]["value"])
                                                             + int(env["DB_MAX_OVERFLOW"]["value"]))
    assert per_instance * bp["services"][0]["numInstances"] <= 90


def test_production_image_bakes_models_and_runs_offline():
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "BAAI/bge-small-en-v1.5" in text and "cross-encoder/ms-marco-MiniLM-L-6-v2" in text
    assert "HF_HUB_OFFLINE=1" in text and "download.pytorch.org/whl/cpu" in text
    assert "USER claimsense" in text and "addons.app:app" in text
    from claimsense.rag import embed, retrieval
    # the names baked into the image are the ones the app loads
    assert "BAAI/bge-small-en-v1.5" in Path(embed.__file__).read_text(encoding="utf-8")
    assert "cross-encoder/ms-marco-MiniLM-L-6-v2" in Path(retrieval.__file__).read_text(encoding="utf-8")


def _prod(**kw) -> Settings:
    s = Settings()
    s.app_env = "production"
    s.database_url = "postgresql+psycopg://u:p@db/claimsense"
    s.cache_backend, s.embedder, s.reranker = "redis", "bge", "cross"
    s.llm_provider, s.llm_fallback_url = "gemini", "https://api.example.test/v1"
    s.chat_retention_days, s.metrics_token = 90, "m" * 32
    s.db_pool_size, s.db_max_overflow = 10, 10
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def test_a_well_configured_production_setup_gets_no_advice(monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    assert _prod().scale_advice() == []


def test_risky_production_settings_are_reported(monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    advice = " | ".join(_prod(cache_backend="memory", embedder="hash", llm_fallback_url="", chat_retention_days=0,
                              metrics_token="", db_max_overflow=20).scale_advice())
    for needle in ("CACHE_BACKEND=memory", "EMBEDDER=hash", "LLM_FALLBACK_URL", "CHAT_RETENTION_DAYS",
                   "METRICS_TOKEN", "60 database connections"):
        assert needle in advice


def test_no_advice_outside_production():
    s = Settings()
    s.app_env = "development"
    assert s.scale_advice() == []


def test_the_free_blueprint_starts_with_everything_on(monkeypatch, tmp_path):
    """The free image's defaults plus Render's generated secrets make a valid start, with blanks for the optional ones."""
    import base64
    import re
    import secrets

    from claimsense.config import Settings
    from claimsense.storage import get_master_key

    deploy = ROOT / "addons" / "deploy"
    web = yaml.safe_load((deploy / "render-free.yaml").read_text(encoding="utf-8"))["services"][0]
    env = dict(re.findall(r"([A-Z_]+)=(\S+)", " ".join(
        line for line in (deploy / "Dockerfile").read_text(encoding="utf-8").splitlines() if line.startswith("ENV "))))
    for e in web["envVars"]:
        if e.get("generateValue"):
            env[e["key"]] = base64.b64encode(secrets.token_bytes(32)).decode()
        elif "fromDatabase" not in e:
            env[e["key"]] = e.get("value", "")
    env |= {"GEMINI_API_KEY": "test", "PUBLIC_URL": "https://x.example.com", "DATA_DIR": str(tmp_path)}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    s = Settings()
    assert s.validate() == []
    assert (s.chat_retention_days, s.monthly_ai_budget_inr, s.llm_requests_per_minute) == (90, 500, 0)
    assert s.audit_signing_key and s.metrics_token and get_master_key(s) is not None
