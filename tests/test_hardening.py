"""Hardening: hostile uploads, file downloads, error pages and headers."""
import io
import zipfile

import pytest

from claimsense.kb.extract import ExtractionError, check_office_zip


def _bomb() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"\0" * (160 * 1024 * 1024))
    return buf.getvalue()


def test_zip_bombs_are_refused_before_parsing():
    with pytest.raises(ExtractionError):
        check_office_zip(_bomb(), "Word document")
    with pytest.raises(ExtractionError):
        check_office_zip(b"not a zip at all", "Word document")


def test_hostile_docx_upload_fails_cleanly(admin_api):
    r = admin_api.c.post("/api/admin/documents", files={"files": ("policy.docx", _bomb())},
                         headers={"X-CSRF-Token": admin_api.csrf})
    assert r.status_code == 200
    result = r.json()["results"][0]
    doc = admin_api.get(f"/api/admin/documents/{result['document_id']}").json() if result.get("document_id") else None
    assert not result.get("ok") or (doc and doc["status"] == "failed")


def test_original_file_is_served_from_the_database_as_a_download(admin_api):
    doc = admin_api.get("/api/admin/documents").json()[0]
    r = admin_api.get(f"/api/admin/documents/{doc['id']}/file")
    assert r.status_code == 200 and r.content
    assert r.headers["content-disposition"].startswith("attachment;")
    assert r.headers["content-type"] == "application/octet-stream"


def test_unknown_pages_get_a_page_and_api_gets_json(client):
    r = client.get("/no-such-page")
    assert r.status_code == 404 and "text/html" in r.headers["content-type"]
    r = client.get("/api/no-such-endpoint")
    assert r.status_code == 404 and r.json()["detail"]


def test_security_headers(client):
    h = client.get("/login").headers
    assert "frame-ancestors 'none'" in h["content-security-policy"] and "script-src 'self'" in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
