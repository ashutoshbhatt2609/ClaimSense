"""Background job queue: uploads return at once, a worker reads the file, failures retry then show HR why."""
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from claimsense.db import utcnow
from claimsense.main import create_app
from claimsense.models import Document, Job
from claimsense.services import Services

from .conftest import ADMIN, Api, make_settings

POLICY = b"""Wellness Policy

1. Gym Membership
Employees in all grades may claim a gym membership up to Rs. 1,500 per month. The receipt must be attached.
"""


@pytest.fixture()
def bg(tmp_path):
    """Background mode, but no worker threads: the test runs jobs itself with drain()."""
    s = make_settings(tmp_path)
    s.job_mode, s.job_workers = "background", 0
    return s


@pytest.fixture()
def bg_api(bg):
    app = create_app(bg)
    with TestClient(app) as c:
        api = Api(c)
        assert api.login(*ADMIN).status_code == 200
        api.svc = app.state.services
        yield api


def test_upload_returns_at_once_and_a_worker_reads_the_file(bg_api):
    r = bg_api.post("/api/admin/documents", files=[("files", ("wellness.txt", POLICY, "text/plain"))])
    res = r.json()["results"][0]
    assert res["ok"] and res["status"] == "processing" and res["clauses"] == 0
    assert bg_api.get("/api/admin/kb").json()["processing"] == 1
    assert bg_api.svc.jobs.drain() == 1
    doc = bg_api.get(f"/api/admin/documents/{res['document_id']}").json()
    assert doc["status"] == "ready" and doc["clause_list"][0]["limits"][0]["amount"] == 1500.0
    assert bg_api.get("/api/admin/kb").json()["processing"] == 0
    st = bg_api.get("/api/admin/settings").json()["runtime"]["jobs"]
    assert st["mode"] == "background" and st["done"] == 1 and st["queued"] == 0


def test_reprocess_is_queued_too(bg_api):
    res = bg_api.post("/api/admin/documents", files=[("files", ("wellness.txt", POLICY, "text/plain"))]).json()["results"][0]
    bg_api.svc.jobs.drain()
    r = bg_api.post(f"/api/admin/documents/{res['document_id']}/reprocess")
    assert r.json()["status"] == "processing"
    assert bg_api.post(f"/api/admin/documents/{res['document_id']}/reprocess").status_code == 400   # already queued
    bg_api.svc.jobs.drain()
    assert bg_api.get(f"/api/admin/documents/{res['document_id']}").json()["clauses"] == 1


def test_a_failing_job_retries_then_marks_the_document_failed(bg):
    bg.job_max_attempts = 2
    svc = Services(bg)
    svc.startup()
    try:
        with svc.db.session() as s:
            doc = svc.kb.ingest(s, "wellness.txt", POLICY, defer=True)
            svc.jobs.enqueue(s, "process_document", {"document_id": doc.id})
            doc_id = doc.id
        calls = []

        def boom(payload):
            calls.append(payload)
            raise RuntimeError("extractor crashed")
        boom.on_final_failure = svc.kb.processing_failed
        svc.jobs.register("process_document", boom)

        assert svc.jobs.run_one()                                 # attempt 1 fails, waits before retrying
        assert not svc.jobs.run_one()                             # not due yet
        with svc.db.session() as s:
            s.query(Job).update({Job.run_after: utcnow() - timedelta(seconds=1)})
        assert svc.jobs.run_one()                                 # attempt 2 fails: gives up
        with svc.db.session() as s:
            job = s.query(Job).one()
            doc = s.get(Document, doc_id)
            assert job.status == "failed" and job.attempts == 2 and "extractor crashed" in job.error
            assert doc.status == "failed" and "after several attempts" in doc.error
        assert len(calls) == 2
    finally:
        svc.shutdown()


def test_a_job_left_running_by_a_dead_worker_is_picked_up_again(bg):
    svc = Services(bg)
    svc.startup()
    try:
        with svc.db.session() as s:
            doc = svc.kb.ingest(s, "wellness.txt", POLICY, defer=True)
            svc.jobs.enqueue(s, "process_document", {"document_id": doc.id})
            s.flush()
            s.query(Job).update({Job.status: "running", Job.locked_by: "dead:1",
                                 Job.locked_at: utcnow() - timedelta(hours=1)})
        assert not svc.jobs.run_one()
        assert svc.jobs._recover_stale() == 1
        assert svc.jobs.run_one()
        with svc.db.session() as s:
            assert s.query(Document).filter_by(filename="wellness.txt").one().status == "ready"
    finally:
        svc.shutdown()


def test_archived_while_queued_is_skipped(bg):
    svc = Services(bg)
    svc.startup()
    try:
        with svc.db.session() as s:
            doc = svc.kb.ingest(s, "wellness.txt", POLICY, defer=True)
            svc.jobs.enqueue(s, "process_document", {"document_id": doc.id})
            doc.status = "archived"
        assert svc.jobs.drain() == 1
        with svc.db.session() as s:
            assert s.query(Job).one().status == "done"
            assert s.query(Document).filter_by(filename="wellness.txt").one().clauses == []
    finally:
        svc.shutdown()


def test_worker_threads_process_uploads_on_their_own(bg):
    bg.job_workers = 1
    svc = Services(bg)
    svc.jobs.POLL_SECONDS = 0.05
    svc.startup()
    try:
        with svc.db.session() as s:
            doc = svc.kb.ingest(s, "wellness.txt", POLICY, defer=True)
            svc.jobs.enqueue(s, "process_document", {"document_id": doc.id})
            doc_id = doc.id
        svc.jobs.wake()
        for _ in range(100):
            with svc.db.session() as s:
                if s.get(Document, doc_id).status == "ready":
                    break
            time.sleep(0.05)
        with svc.db.session() as s:
            assert s.get(Document, doc_id).status == "ready"
    finally:
        svc.shutdown()


def test_unknown_job_kind_is_refused(bg):
    svc = Services(bg)
    svc.startup()
    try:
        with svc.db.session() as s, pytest.raises(ValueError):
            svc.jobs.enqueue(s, "nope", {})
    finally:
        svc.shutdown()
