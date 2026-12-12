"""Add-on tests.  python -m pytest addons/tests"""
import json
import sys
from pathlib import Path

import pytest
from fastapi.responses import FileResponse
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import ADMIN, EMPLOYEE_PASSWORD, Api, make_settings  # noqa: E402

from addons import costs_plus, pilot, public_policy  # noqa: E402
from claimsense.main import create_app  # noqa: E402

DATA = ROOT / "addons" / "data"


@pytest.fixture()
def addon_client(tmp_path):
    app = create_app(make_settings(tmp_path))
    app.include_router(pilot.router)
    with TestClient(app) as c:
        yield c


def signed_in(client, email, password):
    api = Api(client)
    assert api.login(email, password).status_code == 200
    return api


def test_pilot_metrics_from_real_use(addon_client):
    emp = signed_in(addon_client, "asha.rao@example.com", EMPLOYEE_PASSWORD)
    good = emp.post("/api/chat", json={"message": "What is the hotel limit per night?"}).json()
    bad = emp.post("/api/chat", json={"message": "Can I claim my daughter's school bus fees?"}).json()
    assert good["type"] == "answer" and bad["type"] == "refuse"
    emp.post(f"/api/messages/{good['message_id']}/feedback", json={"helpful": True})
    assert emp.post("/api/community/helpdesk", json={"assistant_message_id": bad["message_id"]}).status_code == 200

    admin = signed_in(addon_client, *ADMIN)
    desk = admin.get("/api/community/channels").json()["helpdesk"][0]
    assert admin.post(f"/api/community/channels/{desk['id']}/messages", json={"body": "Not covered, sorry."}).status_code == 200
    admin.post("/api/community/announcements", json={"title": "Payroll date", "body": "Salaries on the 30th.",
                                                     "category": "payroll", "requires_ack": True})

    d = admin.get("/api/addons/pilot?days=30").json()
    assert d["adoption"]["questions"] == 2 and d["adoption"]["active"] == 1
    assert d["deflection"]["answered"] == 1 and d["deflection"]["refused"] == 1
    assert d["deflection"]["answered_rate"] == 0.5
    assert d["escalations"]["from_assistant"] == 1 and d["escalations"]["hr_replies"] == 1
    assert d["escalations"]["median_hours_to_reply"] is not None
    assert d["satisfaction"]["up"] == 1
    assert d["cost"]["hr_support"] > 0 and d["cost"]["full"] > d["cost"]["core"]
    assert d["savings"]["manual_inr"] > 0
    ann = d["announcements"]["items"][0]
    assert ann["audience"] == 3 and ann["read"] == 0 and ann["requires_ack"]


def test_pilot_is_hr_only(addon_client):
    emp = signed_in(addon_client, "asha.rao@example.com", EMPLOYEE_PASSWORD)
    assert emp.get("/api/addons/pilot").status_code == 403


def test_energy_and_support_maths(monkeypatch):
    monkeypatch.setenv("ADDON_CPU_WATTS", "36")
    monkeypatch.setenv("ADDON_TARIFF_INR_PER_KWH", "10")
    a = costs_plus.Assumptions()

    class S:
        cpu_inr_per_sec, queries_per_month, infra_inr_per_month = 0.001, 1000, 3000

    e = costs_plus.energy({"embedding": 0.05, "rerank_cpu": 0.05}, S, a)       # 100 CPU seconds
    assert abs(e["kwh"] - 100 * 36 / 3.6e6) < 1e-12 and abs(e["inr"] - e["kwh"] * 10) < 1e-12
    assert costs_plus.support_estimate("answer", a) == 0
    assert costs_plus.support_estimate("refuse", a) == a.escalation_rate * a.minutes_per_escalation / 60 * a.hr_inr_per_hour
    lines = costs_plus.infra_lines(S, a)
    assert abs(sum(v["inr_per_month"] for v in lines.values()) - 3000) < 1e-6


def test_public_policy_normaliser():
    assert public_policy.normalise("Pay Level 9 to 11 and Pay Level 14 and above") == \
        "Pay Level PL9 to PL11 and Pay Level PL14 and above"


def test_test_sets_point_at_real_clauses():
    """Every clause a test expects must exist in the sample policies, and ids must be unique."""
    text = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "policies").glob("*.md"))
    ids = []
    for name in ("golden_extra", "golden_hard", "golden_heldout"):
        for line in (DATA / f"{name}.jsonl").read_text(encoding="utf-8").splitlines():
            conv = json.loads(line)
            ids.append(conv["id"])
            for t in conv["turns"]:
                for c in t.get("clauses", []):
                    assert f"## {c} |" in text, f"{conv['id']}: unknown clause {c}"
    core = [json.loads(x)["id"] for x in (ROOT / "eval" / "golden.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(set(ids + core)) == len(ids + core)
    assert len(core) + sum(1 for i in ids if i.startswith("x-")) >= 50
