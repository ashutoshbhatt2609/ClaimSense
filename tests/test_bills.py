from datetime import datetime, timezone
from io import BytesIO

from openpyxl import load_workbook


def test_receipt_to_monthly_report(employee_api, admin_api):
    emp, hr = employee_api, admin_api
    fields = {"spent_on": "2025-02-12", "amount": "3700.25", "category": "hotel", "city": "Mumbai",
              "late_reason": "Invoice arrived late"}
    file = {"receipt": ("invoice.pdf", b"%PDF-example", "application/pdf")}
    before_submission = datetime.now(timezone.utc)
    bill = emp.post("/api/bills", data=fields, files=file)
    assert bill.status_code == 200, bill.text
    ident = bill.json()["id"]
    assert emp.post("/api/bills", data=fields, files=file).status_code == 409
    path = "/api/bills?month=2025-02"
    item = hr.get(path).json()["bills"][0]
    assert before_submission <= datetime.fromisoformat(item["submitted_at"]) <= datetime.now(timezone.utc)
    assert "Above nightly cap" in item["check"]
    assert emp.get(f"/api/bills/{ident}/receipt").content == b"%PDF-example"
    saved, shown = hr.get(f"/api/bills/{ident}/receipt"), hr.get(f"/api/bills/{ident}/receipt?view=true")
    assert saved.headers["content-disposition"].startswith("attachment") and saved.headers["x-frame-options"] == "DENY"
    assert shown.headers["content-disposition"].startswith("inline") and shown.headers["x-frame-options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in shown.headers["content-security-policy"] and shown.content == saved.content
    assert item["receipt_type"] == "application/pdf"
    assert emp.post(f"/api/bills/{ident}/decision?status=approved").status_code == 403
    priority = f"/api/bills/{ident}/priority?priority=high"
    assert emp.put(priority, json={}).status_code == 403
    assert hr.put(priority, json={}).status_code == 200
    assert hr.get(path).json()["bills"][0]["priority"] == "high"
    assert hr.put("/api/bills/budget?month=2025-02", json={"team":item["team"], "amount":5000}).status_code == 200
    assert hr.post(f"/api/bills/{ident}/decision?status=approved").status_code == 200
    assert hr.post(f"/api/bills/{ident}/decision?status=rejected").status_code == 409
    assert emp.get(path).json()["bills"][0]["status"] == "approved"
    assert emp.get("/api/bills/excel?month=2025-02").status_code == 403
    march = "/api/bills?month=2025-03"
    assert hr.get(march).json()["bills"] == []
    history = hr.get(march + "&all_dates=true").json()
    assert [row["id"] for row in history["bills"]] == [ident]
    assert history["teams"] == []
    assert emp.get(march + "&all_dates=true").json()["bills"][0]["status"] == "approved"
    assert hr.put(priority, json={}).status_code == 409
    book = load_workbook(BytesIO(hr.get("/api/bills/excel?month=2025-02").content))
    assert book["Bills"]["E2"].value == 3700.25
    assert book["Employee totals"]["D2"].value == 3700.25
    assert book["Monthly budgets"]["F2"].value == 1299.75


def test_hr_sees_only_their_own_claims_on_the_employee_page(employee_api, admin_api):
    fields = {"spent_on": "2025-02-12", "amount": "100", "category": "meals", "late_reason": "Invoice arrived late"}
    ids = [api.post("/api/bills", data=fields, files={"receipt": ("r.pdf", b"%PDF-" + name, "application/pdf")}).json()["id"]
           for api, name in ((employee_api, b"employee"), (admin_api, b"hr"))]
    def listed(api, extra):
        return api.get("/api/bills?month=2025-02&all_dates=true" + extra).json()
    assert [b["id"] for b in listed(admin_api, "&mine=true")["bills"]] == ids[1:]
    assert listed(admin_api, "&mine=true")["teams"] == []
    assert {b["id"] for b in listed(admin_api, "")["bills"]} == set(ids)
    for extra in ("", "&mine=true", "&mine=false"):                    # an employee cannot ask for more than their own
        assert [b["id"] for b in listed(employee_api, extra)["bills"]] == ids[:1]
