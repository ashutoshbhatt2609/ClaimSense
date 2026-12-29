"""Stored files: encryption with per-company keys, object stores, migration, and the analytics export."""
import base64
import gzip
import json
import secrets
from datetime import timedelta

import httpx
import pytest

from claimsense import analytics
from claimsense.db import utcnow
from claimsense.models import ConfigEntry, Document, DocumentFile, Job, Turn
from claimsense.services import Services
from claimsense.storage import (BlobStore, DiskStore, GCSStore, GoogleKMSKey, LocalMasterKey, S3Store, StorageError)

from .conftest import make_settings


def new_key() -> str:
    return base64.b64encode(secrets.token_bytes(32)).decode()


def services(tmp_path, **kw) -> Services:
    n = len(list(tmp_path.glob("run-*")))
    (tmp_path / f"run-{n}").mkdir()
    s = make_settings(tmp_path / f"run-{n}")
    s.data_dir, s.database_url = tmp_path / "data", f"sqlite:///{(tmp_path / 'data.db').as_posix()}"   # kept between runs
    for k, v in kw.items():
        setattr(s, k, v)
    svc = Services(s)
    svc.startup()
    return svc


@pytest.fixture()
def disk(tmp_path):
    svc = services(tmp_path, file_storage="disk", data_encryption_key=new_key())
    yield svc
    svc.shutdown()


def files_on_disk(svc):
    return [p for p in (svc.settings.data_dir / "files").rglob("*") if p.is_file()]


def test_files_are_encrypted_outside_the_database_and_read_back(disk):
    with disk.db.session() as s:
        doc = s.query(Document).first()
        original = (disk.settings.seed_dir / doc.filename).read_bytes()
        row = s.get(DocumentFile, doc.sha256)
        assert row.content == b"" and row.enc == "aesgcm1"
        assert disk.kb.file_bytes(s, doc) == original
        wrapped = s.get(ConfigEntry, "data_key").value["wrapped"]
    stored = files_on_disk(disk)
    assert len(stored) == 4 and all(original[:40] not in p.read_bytes() for p in stored)
    assert base64.b64encode(disk.blobs._dek).decode() not in wrapped


def test_the_wrong_master_key_or_a_damaged_file_is_detected(disk):
    st = disk.settings
    with disk.db.session() as s:
        sha = s.query(DocumentFile).first().sha256
        other = BlobStore(st, master=LocalMasterKey(new_key()))
        with pytest.raises(StorageError, match="does not match"):
            other.get(s, sha)
        path = st.data_dir / "files" / s.get(DocumentFile, sha).location
        raw = path.read_bytes()
        path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))               # one bit flipped, so the byte is always different
        with pytest.raises(StorageError, match="damaged"):
            disk.blobs.get(s, sha)


def test_a_data_key_only_opens_for_the_company_it_belongs_to(disk):
    with disk.db.session() as s:
        wrapped = s.get(ConfigEntry, "data_key").value["wrapped"]
    with pytest.raises(StorageError):
        disk.blobs.master.unwrap(wrapped, b"claimsense:other")


def test_migrate_moves_and_encrypts_existing_files_and_changes_the_master_key(tmp_path):
    svc = services(tmp_path)                                       # plain files in the database, as before
    svc.shutdown()
    old, new = new_key(), new_key()
    moved = services(tmp_path, file_storage="disk", data_encryption_key=old)
    with moved.db.session() as s:
        assert s.query(DocumentFile).first().content != b""
    assert moved.blobs.migrate(moved.db) == {"moved": 4, "already_current": 0}
    assert moved.blobs.migrate(moved.db) == {"moved": 0, "already_current": 4}
    moved.shutdown()

    both = services(tmp_path, file_storage="disk", data_encryption_key=f"{new},{old}")
    both.blobs.migrate(both.db)
    both.shutdown()
    only_new = services(tmp_path, file_storage="disk", data_encryption_key=new)
    with only_new.db.session() as s:
        doc = s.query(Document).first()
        assert only_new.kb.file_bytes(s, doc) == (only_new.settings.seed_dir / doc.filename).read_bytes()
    only_new.shutdown()


def test_deleting_a_document_deletes_its_stored_file(tmp_path):
    from fastapi.testclient import TestClient

    from claimsense.main import create_app

    from .conftest import ADMIN, Api

    st = make_settings(tmp_path)
    st.file_storage = "disk"
    with TestClient(create_app(st)) as c:
        api = Api(c)
        api.login(*ADMIN)
        before = len(files_on_disk(c.app.state.services))
        r = api.post("/api/admin/documents", files=[("files", ("gym.txt", b"Gym Policy\n\n1. Gym\nAll grades may claim up to Rs. 900 per month for a gym.\n", "text/plain"))])
        doc_id = r.json()["results"][0]["document_id"]
        assert api.get(f"/api/admin/documents/{doc_id}/file").content.startswith(b"Gym Policy")
        assert len(files_on_disk(c.app.state.services)) == before + 1
        assert api.delete(f"/api/admin/documents/{doc_id}").status_code == 200
        assert len(files_on_disk(c.app.state.services)) == before


def test_disk_keys_cannot_leave_the_folder(tmp_path):
    with pytest.raises(StorageError):
        DiskStore(tmp_path / "files").put("../escape", b"x")


class FakeS3:
    def __init__(self):
        self.d = {}

    def put_object(self, Bucket, Key, Body):
        self.d[Key] = Body

    def get_object(self, Bucket, Key):
        if Key not in self.d:
            e = Exception("missing")
            e.response = {"Error": {"Code": "NoSuchKey"}}
            raise e
        import io

        return {"Body": io.BytesIO(self.d[Key])}

    def delete_object(self, Bucket, Key):
        self.d.pop(Key, None)

    def list_objects_v2(self, Bucket, Prefix):
        found = [{"Key": k} for k in sorted(self.d) if k.startswith(Prefix)][:1]      # one per page
        return {"Contents": found} if found else {}


class Identity:
    def headers(self):
        return {"Authorization": "Bearer test"}


def fake_gcs() -> GCSStore:
    d = {}

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"] == "Bearer test"
        if req.method == "POST":
            d[req.url.params["name"]] = req.content
            return httpx.Response(200, json={})
        if req.url.path.endswith("/o"):
            return httpx.Response(200, json={"items": [{"name": k} for k in d if k.startswith(req.url.params["prefix"])]})
        key = req.url.path.split("/o/", 1)[1]
        if key not in d:
            return httpx.Response(404)
        return httpx.Response(200, content=d[key]) if req.method == "GET" else httpx.Response(204, content=d.pop(key) and b"")

    return GCSStore("bucket", http=httpx.Client(transport=httpx.MockTransport(handler)), identity=Identity())


@pytest.mark.parametrize("make", [lambda p: DiskStore(p), lambda p: S3Store("b", client=FakeS3()), lambda p: fake_gcs()])
def test_every_object_store_behaves_the_same(make, tmp_path):
    store = make(tmp_path)
    store.put("acme/files/1", b"one")
    store.put("acme/files/2", b"two")
    store.put("globex/files/1", b"other")
    assert store.get("acme/files/1") == b"one" and store.get("acme/files/9") is None
    store.delete("acme/files/1")
    assert store.get("acme/files/1") is None
    store.delete_prefix("acme/")
    assert store.get("acme/files/2") is None and store.get("globex/files/1") == b"other"


def test_google_kms_wraps_the_data_key():
    def handler(req):
        body = json.loads(req.content)
        aad = body["additionalAuthenticatedData"]
        if req.url.path.endswith(":encrypt"):
            return httpx.Response(200, json={"ciphertext": base64.b64encode(f"{aad}|{body['plaintext']}".encode()).decode()})
        seen, _, plain = base64.b64decode(body["ciphertext"]).decode().partition("|")
        return httpx.Response(200, json={"plaintext": plain}) if seen == aad else httpx.Response(400)

    kms = GoogleKMSKey("projects/p/locations/asia-south1/keyRings/r/cryptoKeys/k", identity=Identity(),
                       http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert kms.unwrap(kms.wrap(b"k" * 32, b"acme"), b"acme") == b"k" * 32
    with pytest.raises(httpx.HTTPStatusError):
        kms.unwrap(kms.wrap(b"k" * 32, b"acme"), b"globex")


def test_analytics_export_is_incremental_and_holds_no_personal_text(tmp_path):
    svc = services(tmp_path, file_storage="disk")
    try:
        svc.assistant.chat("c1", "What is my hotel limit per night?", {"grade": "L2", "city": "Bengaluru"}, user_id=7)
        assert analytics.export(svc.db, svc.blobs.objects, "main")["turns"] == 0           # too recent
        with svc.db.session() as s:
            s.query(Turn).update({Turn.ts: utcnow() - timedelta(minutes=5)})
        assert analytics.export(svc.db, svc.blobs.objects, "main")["turns"] == 1
        assert analytics.export(svc.db, svc.blobs.objects, "main")["turns"] == 0
        path = next((svc.settings.data_dir / "files" / "main" / "analytics" / "turns").iterdir())
        row = json.loads(gzip.decompress(path.read_bytes()))
        assert row["outcome"] == "answer" and row["company"] == "main"
        assert not {"question", "standalone", "user_id", "conv_id"} & set(row)
    finally:
        svc.shutdown()


def test_the_export_job_is_queued_once(tmp_path):
    svc = services(tmp_path, file_storage="disk", analytics_export=True)
    try:
        svc.housekeeping()
        with svc.db.session() as s:
            assert s.query(Job).filter_by(kind=analytics.KIND).count() == 1
        assert svc.jobs.drain() == 1
        with svc.db.session() as s:
            assert s.query(Job).filter_by(kind=analytics.KIND).one().status == "done"
    finally:
        svc.shutdown()
