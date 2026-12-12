"""Community: HR announcements with targeting and acknowledgements, public channels, private HR desk threads."""
import pytest
from fastapi.testclient import TestClient

from .conftest import EMPLOYEE_PASSWORD, Api


@pytest.fixture()
def vikram_api(app):
    # Vikram is L3 in Mysuru (Tier-2), Sales. Asha (employee_api) is L2 in Bengaluru (Tier-1), Engineering.
    with TestClient(app) as c:
        api = Api(c)
        assert api.login("vikram.shetty@example.com", EMPLOYEE_PASSWORD).status_code == 200
        yield api


def _channel(api, slug):
    return next(c for c in api.get("/api/community/channels").json()["channels"] if c["slug"] == slug)


def test_announcement_reaches_everyone_and_tracks_acknowledgements(admin_api, employee_api, vikram_api):
    r = admin_api.post("/api/community/announcements", json={
        "title": "New cab cap from 1 October", "body": "Tier-1 cab cap is now ₹1,000 a day.\n\nRead AMD-2026-01.",
        "category": "policy", "important": True, "requires_ack": True})
    assert r.status_code == 200, r.text
    ann = r.json()
    assert ann["stats"] == {"audience": 3, "read": 0, "acked": 0} and ann["audience_text"] == "Everyone"

    assert employee_api.get("/api/community/summary").json()["announcements"] == 1
    feed = employee_api.get("/api/community/announcements").json()["items"]
    assert [a["title"] for a in feed] == ["New cab cap from 1 October"] and feed[0]["read"] is False
    assert feed[0]["body"].endswith("Read AMD-2026-01.") and feed[0]["stats"] is None    # reach stays with HR

    # Reading is not enough when HR asked for an acknowledgement
    assert employee_api.post("/api/community/announcements/read-all").status_code == 200
    s = employee_api.get("/api/community/summary").json()
    assert s["announcements"] == 1 and s["pending_ack"] == 1
    assert employee_api.post(f"/api/community/announcements/{ann['id']}/ack").json()["acked_at"]
    s = employee_api.get("/api/community/summary").json()
    assert s["announcements"] == 0 and s["pending_ack"] == 0

    rec = admin_api.get(f"/api/community/announcements/{ann['id']}/receipts").json()
    assert (rec["audience"], rec["read"], rec["acked"]) == (3, 1, 1)
    assert rec["people"][-1]["name"] == "Asha Rao"                    # people still pending are listed first
    assert admin_api.get("/api/admin/audit").json()[0]["action"] == "announcement.create"


def test_announcement_targeting_by_city_tier_and_department(admin_api, employee_api, vikram_api):
    aud = admin_api.get("/api/community/audience", params={"tiers": "tier2"}).json()
    assert aud["count"] == 1 and aud["total"] == 3 and "tier1" in [t["value"] for t in aud["options"]["tiers"]]
    assert "Sales" in aud["options"]["departments"]
    admin_api.post("/api/community/announcements", json={"title": "Tier-2 hotel caps revised", "body": "Details inside.",
                                                         "audience": {"tiers": ["tier2"]}})
    admin_api.post("/api/community/announcements", json={"title": "Sales offsite", "body": "Goa, March.",
                                                         "category": "event", "audience": {"departments": ["sales"]}})
    asha = [a["title"] for a in employee_api.get("/api/community/announcements").json()["items"]]
    vikram = [a["title"] for a in vikram_api.get("/api/community/announcements").json()["items"]]
    assert asha == [] and sorted(vikram) == ["Sales offsite", "Tier-2 hotel caps revised"]
    # HR sees everything, with the reach of each
    hr = {a["title"]: a for a in admin_api.get("/api/community/announcements").json()["items"]}
    assert hr["Sales offsite"]["stats"]["audience"] == 1 and hr["Sales offsite"]["audience_text"] == "sales"


def test_only_hr_manages_announcements_and_channels(employee_api, admin_api):
    assert employee_api.post("/api/community/announcements", json={"title": "x", "body": "y"}).status_code == 403
    assert employee_api.post("/api/community/channels", json={"name": "random"}).status_code == 403
    assert employee_api.get("/api/community/audience").status_code == 403
    ann = admin_api.post("/api/community/announcements", json={"title": "Old news", "body": "x"}).json()
    assert employee_api.patch(f"/api/community/announcements/{ann['id']}", json={"archived": True}).status_code == 403
    assert admin_api.patch(f"/api/community/announcements/{ann['id']}", json={"archived": True}).status_code == 200
    assert employee_api.get("/api/community/announcements").json()["items"] == []
    assert len(admin_api.get("/api/community/announcements", params={"include_archived": True}).json()["items"]) == 1


def test_public_channel_chat_unread_and_polling(employee_api, vikram_api):
    general = _channel(employee_api, "general")
    assert {c["slug"] for c in employee_api.get("/api/community/channels").json()["channels"]} >= {"general", "travel-and-claims"}
    first = employee_api.post(f"/api/community/channels/{general['id']}/messages",
                              json={"body": "Anyone flying to Pune on Friday?\n\n\n\nLet's share a cab."})
    assert first.status_code == 200 and first.json()["body"] == "Anyone flying to Pune on Friday?\n\nLet's share a cab."
    # The author has read their own message; Vikram has one unread
    assert employee_api.get("/api/community/summary").json()["channels"] == 0
    assert vikram_api.get("/api/community/summary").json()["channels"] == 1
    page = vikram_api.get(f"/api/community/channels/{general['id']}/messages").json()
    assert [m["author"]["name"] for m in page["messages"]] == ["Asha Rao"] and page["messages"][0]["mine"] is False
    reply = vikram_api.post(f"/api/community/channels/{general['id']}/messages", json={"body": "Me! Saturday works."}).json()
    newer = employee_api.get(f"/api/community/channels/{general['id']}/messages", params={"after": first.json()["id"]}).json()
    assert [m["id"] for m in newer["messages"]] == [reply["id"]]
    assert employee_api.post(f"/api/community/channels/{general['id']}/read", json={"last_id": reply["id"]}).status_code == 200
    assert employee_api.get("/api/community/summary").json()["channels"] == 0


def test_community_messages_are_pii_masked_and_csrf_protected(employee_api):
    general = _channel(employee_api, "general")
    url = f"/api/community/channels/{general['id']}/messages"
    m = employee_api.post(url, json={"body": "Call me on 9876543210 about the offsite"}).json()
    assert "9876543210" not in m["body"] and m["redacted"] == ["phone"]
    assert employee_api.c.post(url, json={"body": "no token"}).status_code == 403


def test_message_removal_rules(admin_api, employee_api, vikram_api):
    general = _channel(employee_api, "general")
    url = f"/api/community/channels/{general['id']}/messages"
    mine = employee_api.post(url, json={"body": "Typo in this one"}).json()
    other = vikram_api.post(url, json={"body": "Something off-topic"}).json()
    assert employee_api.delete(f"/api/community/messages/{other['id']}").status_code == 403
    assert employee_api.delete(f"/api/community/messages/{mine['id']}").status_code == 200
    assert admin_api.delete(f"/api/community/messages/{other['id']}").status_code == 200
    msgs = employee_api.get(url).json()["messages"]
    assert all(m["deleted"] and m["body"] == "" for m in msgs)
    assert admin_api.get("/api/admin/audit").json()[0]["action"] == "channel.message_removed"


def test_archived_channel_is_read_only_and_hidden(admin_api, employee_api):
    ch = admin_api.post("/api/community/channels", json={"name": "Hackathon 2026", "description": "Teams and ideas"}).json()
    assert ch["slug"] == "hackathon-2026"
    assert admin_api.post("/api/community/channels", json={"name": "hackathon 2026"}).status_code == 409
    assert employee_api.post(f"/api/community/channels/{ch['id']}/messages", json={"body": "Count me in"}).status_code == 200
    admin_api.patch(f"/api/community/channels/{ch['id']}", json={"archived": True})
    assert "hackathon-2026" not in {c["slug"] for c in employee_api.get("/api/community/channels").json()["channels"]}
    assert employee_api.post(f"/api/community/channels/{ch['id']}/messages", json={"body": "hello?"}).status_code == 404
    assert admin_api.post(f"/api/community/channels/{ch['id']}/messages", json={"body": "hello?"}).status_code == 409


def test_hr_desk_is_private_between_one_employee_and_hr(admin_api, employee_api, vikram_api):
    r = employee_api.post("/api/community/helpdesk", json={"body": "My reimbursement from August is still pending."})
    assert r.status_code == 200
    desk = r.json()["channel_id"]
    mine = employee_api.get("/api/community/channels").json()["helpdesk"]
    assert [c["id"] for c in mine] == [desk] and mine[0]["name"] == "HR desk"
    # Another employee can neither list, read nor post in it
    assert vikram_api.get("/api/community/channels").json()["helpdesk"] == []
    assert vikram_api.get(f"/api/community/channels/{desk}/messages").status_code == 404
    assert vikram_api.post(f"/api/community/channels/{desk}/messages", json={"body": "hi"}).status_code == 404
    # HR sees the thread by the employee's name, replies, and resolves it
    threads = admin_api.get("/api/community/channels").json()["helpdesk"]
    assert threads[0]["name"] == "Asha Rao" and threads[0]["unread"] == 1 and threads[0]["status"] == "open"
    assert admin_api.get("/api/community/summary").json()["open_threads"] == 1
    admin_api.post(f"/api/community/channels/{desk}/messages", json={"body": "Checking with finance today."})
    assert employee_api.get("/api/community/summary").json()["helpdesk"] == 1
    assert admin_api.patch(f"/api/community/channels/{desk}", json={"status": "resolved"}).json()["status"] == "resolved"
    # A new question from the employee reopens it, in the same thread
    again = employee_api.post("/api/community/helpdesk", json={"body": "Thanks! One more question."}).json()
    assert again["channel_id"] == desk
    assert admin_api.get("/api/community/channels").json()["helpdesk"][0]["status"] == "open"
    assert admin_api.post("/api/community/helpdesk", json={"body": "x"}).status_code == 400


def test_escalate_an_assistant_answer_to_hr(employee_api, vikram_api):
    chat = employee_api.post("/api/chat", json={"message": "What is the stock price of Infosys today?"}).json()
    assert chat["type"] == "refuse"
    msg_id = chat["message_id"]
    # Someone else cannot quote Asha's conversation
    assert vikram_api.post("/api/community/helpdesk", json={"assistant_message_id": msg_id}).status_code == 404
    r = employee_api.post("/api/community/helpdesk", json={"assistant_message_id": msg_id}).json()
    m = r["message"]
    assert m["body"] == "What is the stock price of Infosys today?"
    assert m["from_assistant"]["type"] == "refuse" and m["from_assistant"]["answer"] == chat["answer"]
