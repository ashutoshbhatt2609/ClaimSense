"""SIE connector tests, against the stand-in server (same API as SIE).  python -m pytest addons/tests"""
import sys
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import EMPLOYEE_PASSWORD, Api, make_settings  # noqa: E402

from addons import fake_sie, sie  # noqa: E402
from claimsense.main import create_app  # noqa: E402


@pytest.fixture()
def server():
    state = {}
    with TestClient(fake_sie.make_app(state), base_url="http://sie.test") as http:
        yield state, http


@pytest.fixture()
def sie_env(monkeypatch):
    monkeypatch.setenv("SIE_URL", "http://sie.test")
    monkeypatch.setenv("SIE_WAIT", "0")
    yield
    sie.uninstall()


def test_client_speaks_the_sie_api(server):
    state, http = server
    c = sie.SIEClient("http://sie.test", "secret", http=http)
    assert c.ready()
    v = c.encode("BAAI/bge-m3", ["hotel limit", "taxi"])
    assert v.shape == (2, 1024)
    s = c.score("cross-encoder/ms-marco-MiniLM-L-6-v2", "hotel per night", ["Hotel stay per night", "Taxi fares"])
    assert s[0] > s[1]
    assert state["encode_calls"] == 1 and state["score_calls"] == 1


def test_reranker_squashes_logits_and_falls_back(server):
    state, http = server
    c = sie.SIEClient("http://sie.test", http=http)
    rr = sie.SIEReranker(c, "m")

    class C:
        def __init__(self, t):
            self.title, self.body, self.text = "", t, t

    cl = [C("Hotel stay per night"), C("Taxi fares")]
    s = rr.score("hotel per night", cl)
    assert all(0 <= x <= 1 for x in s) and s[0] > s[1]
    state["down"] = True
    s2 = rr.score("hotel per night", cl)            # SIE down: built-in reranker, no error
    assert rr.stats["fallbacks"] == 1 and s2[0] > s2[1]
    assert not c.available()                         # left alone for the cooldown


def test_embedder_falls_back_when_sie_is_asleep_at_indexing(server):
    state, http = server
    state["down"] = True
    e = sie.SIEEmbedder(sie.SIEClient("http://sie.test", http=http), "m", wait=0)
    docs = e.embed_docs(["a", "b"])
    q = e.embed_query("a")
    assert e.mode == "local" and docs.shape[1] == q.shape[0]   # index and questions always match
    assert "unreachable" in e.name


def test_query_while_sie_down_gives_matching_zero_vector(server):
    state, http = server
    e = sie.SIEEmbedder(sie.SIEClient("http://sie.test", http=http), "m", wait=0)
    docs = e.embed_docs(["hotel", "taxi"])
    state["down"] = True
    q = e.embed_query("hotel")
    assert q.shape == (docs.shape[1],) and not np.any(q)


def test_app_answers_through_sie_and_survives_it_going_down(server, sie_env, tmp_path):
    state, http = server
    sie.install(http=http)
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        svc = app.state.services
        assert svc.embedder.name.startswith("sie:") and svc.reranker.name.startswith("sie:")
        api = Api(client)
        assert api.login("asha.rao@example.com", EMPLOYEE_PASSWORD).status_code == 200
        r = api.post("/api/chat", json={"message": "What is the hotel limit per night?"}).json()
        assert r["type"] == "answer" and state["score_calls"] >= 1
        state["down"] = True
        r2 = api.post("/api/chat", json={"message": "How much can I spend on food per day when travelling?"}).json()
        assert r2["type"] == "answer"                 # keyword search + built-in reranker carry the turn
    sie.uninstall()
    import claimsense.services as services
    assert not getattr(services.get_embedder, "_sie", False)


def test_install_does_nothing_without_sie_url(monkeypatch):
    monkeypatch.delenv("SIE_URL", raising=False)
    monkeypatch.setattr(sie, "settings_from_env", lambda: None)
    assert sie.install() is None
