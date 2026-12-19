"""Data retention and employees' rights: download their data, delete their chat history."""
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from claimsense.db import utcnow
from claimsense.main import create_app
from claimsense.models import AuditLog, Conversation, ConversationState, Message, Turn, User
from claimsense.privacy import apply_retention

from .conftest import ADMIN, EMPLOYEE_PASSWORD, Api, make_settings


def _employee(c):
    with c.app.state.services.db.session() as s:
        u = s.scalars(select(User).where(User.role == "employee").order_by(User.id)).first()
        return u.id, u.email


def _count(svc, model, *where):
    with svc.db.session() as s:
        return s.scalar(select(func.count()).select_from(model).where(*where))


def test_export_has_profile_chats_and_masked_text(app):
    with TestClient(app) as c:
        uid, email = _employee(c)
        e = Api(c)
        e.login(email, EMPLOYEE_PASSWORD)
        e.post("/api/chat", json={"message": "My phone is 9876543210, what is my hotel limit per night?"})
        r = e.get("/api/me/export")
        assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
        data = r.json()
        assert data["profile"]["email"] == email
        msgs = data["conversations"][0]["messages"]
        assert "9876543210" not in r.text and msgs[0]["removed_before_storing"] == ["phone"]
        assert msgs[1]["role"] == "assistant" and msgs[1]["sources"]
        assert data["cost_log_rows_linked_to_you"] == 1


def test_delete_history_removes_chats_and_unlinks_costs(app):
    with TestClient(app) as c:
        svc = c.app.state.services
        uid, email = _employee(c)
        e = Api(c)
        e.login(email, EMPLOYEE_PASSWORD)
        e.post("/api/chat", json={"message": "What is my hotel limit per night?"})
        e.post("/api/chat", json={"message": "Can I claim a cab to the client site?"})
        assert c.delete("/api/me/history").status_code == 403          # CSRF header required
        r = e.c.delete("/api/me/history", headers={"X-CSRF-Token": e.csrf})
        assert r.status_code == 200 and r.json()["conversations_deleted"] == 2
        assert _count(svc, Conversation, Conversation.user_id == uid) == 0
        assert _count(svc, Message) == 0 and _count(svc, ConversationState) == 0
        assert _count(svc, Turn, Turn.user_id == uid) == 0
        assert _count(svc, Turn, Turn.question == "") == 2                # costs kept, text and person removed
        assert e.get("/api/me/export").json()["conversations"] == []
        with svc.db.session() as s:
            entry = s.scalars(select(AuditLog).where(AuditLog.action == "user.history_deleted")).one()
            assert entry.detail == {"conversations_deleted": 2, "turns_anonymised": 2}


def test_deleting_my_history_leaves_other_peoples_chats(app):
    with TestClient(app) as c:
        svc = c.app.state.services
        uid, email = _employee(c)
        hr = Api(c)
        hr.login(*ADMIN)
        hr.post("/api/admin/console/chat", json={"message": "What is my hotel limit?", "profile": {"grade": "L2", "city": "Pune"}})
        hr.post("/api/auth/logout")
        e = Api(c)
        e.login(email, EMPLOYEE_PASSWORD)
        e.post("/api/chat", json={"message": "What is my hotel limit per night?"})
        e.c.delete("/api/me/history", headers={"X-CSRF-Token": e.csrf})
        assert _count(svc, Conversation) == 1                               # HR's console chat is untouched


def test_retention_deletes_old_chats_and_anonymises_their_costs(svc):
    svc.assistant.chat("old", "What is my hotel limit per night?", {"grade": "L2", "city": "Pune"}, user_id=1)
    svc.assistant.chat("new", "What is my hotel limit per night?", {"grade": "L2", "city": "Pune"}, user_id=1)
    old = utcnow() - timedelta(days=100)
    with svc.db.session() as s:
        s.add(Conversation(id="old", user_id=1, title="old", created_at=old, updated_at=old))
        s.add(Message(conversation_id="old", role="user", content="hi"))
        s.add(Conversation(id="new", user_id=1, title="new"))
        s.flush()
        s.query(Turn).filter(Turn.conv_id == "old").update({"ts": old})
        s.query(ConversationState).filter(ConversationState.conv_id == "old").update({"updated_at": old})
    with svc.db.session() as s:
        assert apply_retention(s, 0) == {"conversations_deleted": 0, "turns_anonymised": 0}     # 0 = keep
        done = apply_retention(s, 90)
    assert done == {"conversations_deleted": 1, "turns_anonymised": 1}
    assert _count(svc, Conversation) == 1 and _count(svc, Message) == 0
    with svc.db.session() as s:
        t_old = s.scalars(select(Turn).where(Turn.conv_id == "old")).one()
        t_new = s.scalars(select(Turn).where(Turn.conv_id == "new")).one()
        assert (t_old.user_id, t_old.question) == (None, "") and t_old.embedding > 0
        assert t_new.user_id == 1 and t_new.question


def test_housekeeping_applies_the_retention_setting(svc):
    svc.settings.chat_retention_days = 30
    old = utcnow() - timedelta(days=31)
    with svc.db.session() as s:
        s.add(Conversation(id="stale", user_id=1, title="x", created_at=old, updated_at=old))
    assert svc.housekeeping()["conversations_deleted"] == 1


def test_privacy_endpoint_reports_retention(tmp_path):
    s = make_settings(tmp_path)
    s.chat_retention_days = 90
    with TestClient(create_app(s)) as c:
        uid, email = _employee(c)
        e = Api(c)
        e.login(email, EMPLOYEE_PASSWORD)
        assert e.get("/api/me/privacy").json() == {"retention_days": 90}
        assert "90 days" in e.get("/api/me/export").json()["retention"]
