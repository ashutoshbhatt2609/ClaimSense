"""Metrics endpoint, what it counts, and the privacy of error reporting."""
import re

from fastapi.testclient import TestClient

from claimsense.config import Levers
from claimsense.main import create_app
from claimsense.observability import Counter, Histogram, Metrics, _scrub, setup_sentry, setup_tracing

from .conftest import ADMIN, EMPLOYEE_PASSWORD, Api, make_settings

TOKEN = "t" * 32


def metric(text: str, name: str, **labels) -> float:
    lab = ",".join(f'{k}="{v}"' for k, v in labels.items())
    m = re.search(rf"^{re.escape(name)}{re.escape('{' + lab + '}') if lab else ''} (\S+)$", text, re.M)
    assert m, f"{name} {labels} not found"
    return float(m.group(1))


def test_counter_and_histogram_render_prometheus_text():
    c = Counter("x_total", "help", ("a",))
    c.inc("1")
    c.inc("1", by=2)
    h = Histogram("lat", "help", ("r",), buckets=(0.1, 1.0))
    h.observe(0.05, "/a")
    h.observe(0.5, "/a")
    h.observe(5, "/a")
    out = "\n".join(c.render() + h.render())
    assert 'x_total{a="1"} 3' in out
    assert 'lat_bucket{r="/a",le="0.1"} 1' in out and 'lat_bucket{r="/a",le="1"} 2' in out
    assert 'lat_bucket{r="/a",le="+Inf"} 3' in out and 'lat_count{r="/a"} 3' in out


def test_label_values_are_escaped():
    c = Counter("y_total", "help", ("q",))
    c.inc('say "hi"\n')
    assert 'y_total{q="say \\"hi\\" "} 1' in "\n".join(c.render())


def test_chat_turns_are_counted_by_layer(svc):
    q, p = "What is my hotel limit per night?", {"grade": "L2", "city": "Pune"}
    svc.assistant.chat(None, q, p)                           # rules answer, stored in the cache
    svc.assistant.chat(None, q, p)                           # cache hit
    svc.assistant.chat(None, "Can I claim a cab to the client site?", p, Levers(rules=False))
    svc.assistant.chat(None, q, p, run="eval")              # evaluation runs are not live traffic
    m = svc.metrics
    assert m.turns.get("answer", "rules") == 1 and m.turns.get("answer", "cache") == 1
    assert m.turns.get("answer", "lite") + m.turns.get("answer", "strong") == 1
    assert m.tokens.get("in") > 0 and m.spend.get("llm") > 0
    text = m.render()
    assert metric(text, "claimsense_kb_clauses") == len(svc.kb.current().clauses)
    assert metric(text, "claimsense_llm_circuit_open") == 0


def test_prewarm_turns_are_not_counted(svc):
    svc.settings.prewarm_questions = 2
    svc.prewarm.run()
    assert sum(svc.metrics.turns._v.values()) == 0
    assert "claimsense_prewarm_last_stored" in svc.metrics.render()


def _client(tmp_path, env="development", token=""):
    s = make_settings(tmp_path)
    s.app_env, s.metrics_token = env, token
    if env == "production":
        s.cookie_secure = True
    return s


def test_metrics_endpoint_counts_requests_by_route_template(tmp_path):
    with TestClient(create_app(_client(tmp_path, token=TOKEN))) as c:
        api = Api(c)
        api.login(*ADMIN)
        api.get("/api/admin/kb/versions/999999/whatever")       # unmatched path
        assert c.get("/metrics").status_code == 401
        assert c.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
        r = c.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
        assert metric(r.text, "claimsense_http_requests_total", method="POST", route="/api/auth/login", status="200") == 1
        assert 'route="unmatched"' in r.text and "999999" not in r.text
        assert metric(r.text, "claimsense_uptime_seconds") >= 0


def test_live_chat_shows_up_in_metrics(tmp_path):
    with TestClient(create_app(_client(tmp_path))) as c:
        svc = c.app.state.services
        with svc.db.session() as s:
            from claimsense.models import User
            email = s.query(User).filter(User.role == "employee").first().email
        e = Api(c)
        e.login(email, EMPLOYEE_PASSWORD)
        assert e.post("/api/chat", json={"message": "What is my hotel limit per night?"}).status_code == 200
        text = c.get("/metrics").text                            # development, no token: open
        assert metric(text, "claimsense_chat_turns_total", outcome="answer", layer="rules") == 1
        assert 'claimsense_chat_turn_seconds_count{layer="rules"} 1' in text


def test_metrics_off_in_production_without_a_token(tmp_path, monkeypatch):
    s = _client(tmp_path, env="production")
    monkeypatch.setattr(type(s), "validate", lambda self: [])   # skip unrelated production checks
    with TestClient(create_app(s)) as c:
        assert c.get("/metrics").status_code == 404


def test_short_metrics_token_is_rejected_in_production():
    s = make_settings.__globals__["Settings"]()
    s.app_env, s.metrics_token = "production", "short"
    assert any("METRICS_TOKEN" in p for p in s.validate())


def test_sentry_events_carry_no_request_data_or_user():
    event = {"request": {"url": "/api/chat", "data": {"message": "My PAN is ABCDE1234F"}, "cookies": {"cs_session": "x"},
                         "headers": {"Authorization": "Bearer x"}, "query_string": "a=b"},
             "user": {"email": "someone@example.com"}, "exception": {}}
    out = _scrub(event, None)
    assert out["request"] == {"url": "/api/chat"} and "user" not in out


def test_tracing_and_sentry_stay_off_unless_configured():
    s = make_settings.__globals__["Settings"]()
    s.otel_endpoint, s.sentry_dsn = "", ""
    assert setup_tracing(None, s) is False and setup_sentry(s) is False


def test_tracing_configured_without_packages_warns_and_carries_on(caplog):
    s = make_settings.__globals__["Settings"]()
    s.otel_endpoint = "http://collector.internal:4318"
    assert setup_tracing(None, s) is False                    # opentelemetry is not installed in CI
    assert "opentelemetry" in caplog.text


def test_metrics_object_is_independent_per_process_instance():
    a, b = Metrics(), Metrics()
    a.turns.inc("answer", "lite")
    assert b.turns.get("answer", "lite") == 0
