"""Streaming chat: progress events while the turn runs, then the verified answer, stored like /api/chat."""
import json

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from claimsense.config import Levers
from claimsense.models import Message, User

from .conftest import EMPLOYEE_PASSWORD, Api


def events(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.split("\n\n"):
        ev = next((ln[7:] for ln in block.splitlines() if ln.startswith("event: ")), None)
        data = next((ln[6:] for ln in block.splitlines() if ln.startswith("data: ")), None)
        if ev and data is not None:
            out.append((ev, json.loads(data)))
    return out


def _employee_api(c):
    with c.app.state.services.db.session() as s:
        email = s.scalars(select(User.email).where(User.role == "employee").order_by(User.id)).first()
    e = Api(c)
    e.login(email, EMPLOYEE_PASSWORD)
    return e


def test_stream_sends_stages_then_the_answer_and_stores_it(app):
    with TestClient(app) as c:
        e = _employee_api(c)
        r = e.post("/api/chat/stream", json={"message": "My phone is 9876543210. Can I claim a cab to the client site?"})
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        ev = events(r.text)
        stages = [d["stage"] for name, d in ev if name == "stage"]
        assert stages[0] == "received" and "searching" in stages
        assert ev[0][1]["redacted"] == ["phone"] and "9876543210" not in r.text
        name, ans = ev[-1]
        assert name == "answer" and ans["type"] in ("answer", "clarify") and ans["message_id"]
        # the turn is stored exactly as the normal endpoint stores it, and the next turn continues the conversation
        conv = e.get(f"/api/conversations/{ans['conversation_id']}").json()
        assert [m["role"] for m in conv["messages"]] == ["user", "assistant"]
        r2 = e.post("/api/chat/stream", json={"message": "Bengaluru, L2", "conversation_id": ans["conversation_id"]})
        assert events(r2.text)[-1][0] == "answer"
        with c.app.state.services.db.session() as s:
            assert s.scalar(select(func.count(Message.id))) == 4


def test_model_answers_report_writing_and_checking(app):
    with TestClient(app) as c:
        e = _employee_api(c)
        ans_stages = [d["stage"] for n, d in events(e.post("/api/chat/stream", json={
            "message": "Can I claim a cab to the client site?"}).text) if n == "stage"]
        # demo employee has a grade and city, so this goes to the model (amended clause): all stages appear in order
        assert ans_stages == ["received", "searching", "writing", "checking"]


def test_rules_and_cache_answers_skip_the_model_stages(app):
    with TestClient(app) as c:
        e = _employee_api(c)
        stages = [d["stage"] for n, d in events(e.post("/api/chat/stream", json={
            "message": "What is my hotel limit per night?"}).text) if n == "stage"]
        assert "writing" not in stages


def test_errors_before_streaming_are_plain_json(app):
    with TestClient(app) as c:
        e = _employee_api(c)
        assert e.post("/api/chat/stream", json={"message": "hi", "conversation_id": "not-mine"}).status_code == 404
        assert c.post("/api/chat/stream", json={"message": "hi"}).status_code in (401, 403)


def test_failure_inside_the_turn_becomes_an_error_event(app, monkeypatch):
    with TestClient(app) as c:
        e = _employee_api(c)
        svc = c.app.state.services

        def boom(*a, **k):
            raise RuntimeError("model exploded")
        monkeypatch.setattr(svc.assistant, "chat", boom)
        ev = events(e.post("/api/chat/stream", json={"message": "What is my hotel limit?"}).text)
        assert ev[-1][0] == "error" and "model exploded" not in json.dumps(ev)


def test_pipeline_progress_callback(svc):
    seen = []
    svc.assistant.chat(None, "Can I claim a cab to the client site?", {"grade": "L2", "city": "Bengaluru"},
                       Levers(cache=False), progress=seen.append)
    assert seen == ["searching", "writing", "checking"]
