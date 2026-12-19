"""Where uploaded policy files live, and how they are encrypted.

Storage (FILE_STORAGE): `db` keeps files in the database (the default, nothing to set up); `disk` in DATA_DIR/files;
`s3` in Amazon S3 or an S3-compatible server such as MinIO (STORAGE_ENDPOINT); `gcs` in Google Cloud Storage.

Encryption (envelope): each company has its own random 256-bit data key, which encrypts its files with AES-GCM. The
data key is stored only in wrapped form, locked by a master key that is not in the database: DATA_ENCRYPTION_KEY (in
the server's environment) or a Google Cloud KMS key (KMS_KEY_NAME). Deleting a company deletes its data key, which
makes any remaining copy of its files unreadable.

What this covers: the original uploaded files. Clause text, chats and accounts are normal database rows, protected by
the database's own disk encryption and by schema separation, because search and the app need to read them.

    python -c "import secrets,base64; print(base64.b64encode(secrets.token_bytes(32)).decode())"     a new master key
    python -m claimsense storage-migrate      move existing files to the current settings, and re-wrap the data key
To change the master key, set DATA_ENCRYPTION_KEY="<new>,<old>", run storage-migrate, then drop the old one.
"""
from __future__ import annotations

import base64
import binascii
import os
import secrets
import shutil
import uuid
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import ConfigEntry, DocumentFile

KEY_ENTRY = "data_key"
SCHEME = "aesgcm1"
_CLOUD = "https://www.googleapis.com/auth/cloud-platform"


class StorageError(RuntimeError):
    pass


class GoogleIdentity:
    """Access tokens for Google Cloud from the server's own identity (no key file needed on Google Cloud)."""

    def __init__(self):
        try:
            import google.auth
            import google.auth.transport.requests
        except ImportError:
            raise StorageError("Google Cloud features need: pip install -r requirements-cloud.txt") from None
        self._creds, _ = google.auth.default(scopes=[_CLOUD])
        self._request = google.auth.transport.requests.Request()

    def headers(self) -> dict:
        if not self._creds.valid:
            self._creds.refresh(self._request)
        return {"Authorization": f"Bearer {self._creds.token}"}


# ================================================================== object stores
class DiskStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise StorageError("bad storage key")
        return path

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, path)                    # never leaves a half-written file under the real name

    def get(self, key: str) -> bytes | None:
        path = self._path(key)
        return path.read_bytes() if path.is_file() else None

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def delete_prefix(self, prefix: str) -> None:
        shutil.rmtree(self._path(prefix), ignore_errors=True)


class S3Store:
    """Amazon S3 or any S3-compatible server. Credentials come from the usual AWS_* variables or the server's role."""

    def __init__(self, bucket: str, endpoint: str = "", client=None):
        if client is None:
            try:
                import boto3
            except ImportError:
                raise StorageError("FILE_STORAGE=s3 needs: pip install -r requirements-cloud.txt") from None
            client = boto3.client("s3", endpoint_url=endpoint or None)
        self.c, self.bucket = client, bucket

    def put(self, key: str, data: bytes) -> None:
        self.c.put_object(Bucket=self.bucket, Key=key, Body=data)

    def get(self, key: str) -> bytes | None:
        try:
            return self.c.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except Exception as e:  # noqa: BLE001  (botocore's error classes are created at run time)
            if getattr(e, "response", {}).get("Error", {}).get("Code") in ("NoSuchKey", "404"):
                return None
            raise

    def delete(self, key: str) -> None:
        self.c.delete_object(Bucket=self.bucket, Key=key)

    def delete_prefix(self, prefix: str) -> None:
        while True:
            found = self.c.list_objects_v2(Bucket=self.bucket, Prefix=prefix).get("Contents", [])
            if not found:
                return
            for obj in found:
                self.delete(obj["Key"])


class GCSStore:
    """Google Cloud Storage over its JSON API, with the server's own identity."""

    API = "https://storage.googleapis.com"

    def __init__(self, bucket: str, http=None, identity=None):
        import httpx

        self.bucket = bucket
        self.http = http or httpx.Client(timeout=60)
        self.identity = identity or GoogleIdentity()

    def _url(self, key: str) -> str:
        return f"{self.API}/storage/v1/b/{self.bucket}/o/{quote(key, safe='')}"

    def put(self, key: str, data: bytes) -> None:
        r = self.http.post(f"{self.API}/upload/storage/v1/b/{self.bucket}/o", params={"uploadType": "media", "name": key},
                           content=data, headers={**self.identity.headers(), "Content-Type": "application/octet-stream"})
        r.raise_for_status()

    def get(self, key: str) -> bytes | None:
        r = self.http.get(self._url(key), params={"alt": "media"}, headers=self.identity.headers())
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.content

    def delete(self, key: str) -> None:
        r = self.http.delete(self._url(key), headers=self.identity.headers())
        if r.status_code != 404:
            r.raise_for_status()

    def delete_prefix(self, prefix: str) -> None:
        while True:
            r = self.http.get(f"{self.API}/storage/v1/b/{self.bucket}/o", params={"prefix": prefix},
                              headers=self.identity.headers())
            r.raise_for_status()
            items = r.json().get("items", [])
            if not items:
                return
            for it in items:
                self.delete(it["name"])


def get_object_store(settings):
    """None when files stay in the database."""
    kind = settings.file_storage
    if kind == "disk":
        return DiskStore(settings.data_dir / "files")
    if kind == "s3":
        return S3Store(settings.storage_bucket, settings.storage_endpoint)
    if kind == "gcs":
        return GCSStore(settings.storage_bucket)
    return None


# ================================================================== master keys
class LocalMasterKey:
    """DATA_ENCRYPTION_KEY: the first key wraps; every listed key can unwrap (for changing the key)."""

    name = "local"

    def __init__(self, value: str):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        self.keys = []
        for part in value.split(","):
            try:
                raw = base64.b64decode(part.strip(), validate=True)
            except (binascii.Error, ValueError):
                raw = b""
            if len(raw) != 32:
                raise StorageError("DATA_ENCRYPTION_KEY must be 32 random bytes in base64")
            self.keys.append(AESGCM(raw))

    def wrap(self, key: bytes, aad: bytes) -> str:
        nonce = secrets.token_bytes(12)
        return base64.b64encode(nonce + self.keys[0].encrypt(nonce, key, aad)).decode()

    def unwrap(self, wrapped: str, aad: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag

        raw = base64.b64decode(wrapped)
        for k in self.keys:
            try:
                return k.decrypt(raw[:12], raw[12:], aad)
            except InvalidTag:
                continue
        raise StorageError("DATA_ENCRYPTION_KEY does not match the key this data was encrypted with")


class GoogleKMSKey:
    """A key in Google Cloud KMS: it never leaves the service, and every use is logged there."""

    name = "gcpkms"

    def __init__(self, key_name: str, http=None, identity=None):
        import httpx

        self.url = f"https://cloudkms.googleapis.com/v1/{key_name}"
        self.http = http or httpx.Client(timeout=20)
        self.identity = identity or GoogleIdentity()

    def _call(self, verb: str, body: dict) -> dict:
        r = self.http.post(f"{self.url}:{verb}", json=body, headers=self.identity.headers())
        r.raise_for_status()
        return r.json()

    def wrap(self, key: bytes, aad: bytes) -> str:
        return self._call("encrypt", {"plaintext": base64.b64encode(key).decode(),
                                      "additionalAuthenticatedData": base64.b64encode(aad).decode()})["ciphertext"]

    def unwrap(self, wrapped: str, aad: bytes) -> bytes:
        return base64.b64decode(self._call("decrypt", {"ciphertext": wrapped,
                                                       "additionalAuthenticatedData": base64.b64encode(aad).decode()})["plaintext"])


def get_master_key(settings):
    if settings.kms_key_name:
        return GoogleKMSKey(settings.kms_key_name)
    if settings.data_encryption_key:
        return LocalMasterKey(settings.data_encryption_key)
    return None


# ================================================================== the app's view
class BlobStore:
    """Uploaded files for one company, keyed by the hash of their contents."""

    def __init__(self, settings, objects=None, master=None):
        self.tenant = settings.tenant
        self.objects = objects if objects is not None else get_object_store(settings)
        self.master = master if master is not None else get_master_key(settings)
        self._aad = f"claimsense:{self.tenant}".encode()
        self._dek: bytes | None = None

    def _data_key(self, s: Session) -> bytes:
        if self.master is None:
            raise StorageError("This file is encrypted, but no DATA_ENCRYPTION_KEY or KMS_KEY_NAME is set")
        if self._dek is None:
            row = s.get(ConfigEntry, KEY_ENTRY)
            if row is None:
                key = secrets.token_bytes(32)
                s.add(ConfigEntry(key=KEY_ENTRY, value={"wrapped": self.master.wrap(key, self._aad), "by": self.master.name}))
                s.flush()
                return key                       # remembered only once it is certainly saved (read back next time)
            self._dek = self.master.unwrap(row.value["wrapped"], self._aad)
        return self._dek

    def prepare(self, s: Session) -> None:
        """Create the company's data key on first start, before anything needs it."""
        if self.master is not None:
            self._data_key(s)

    def _seal(self, s: Session, sha: str, data: bytes) -> bytes:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = secrets.token_bytes(12)
        return nonce + AESGCM(self._data_key(s)).encrypt(nonce, data, self._aad + sha.encode())

    def _open(self, s: Session, sha: str, data: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        try:
            return AESGCM(self._data_key(s)).decrypt(data[:12], data[12:], self._aad + sha.encode())
        except InvalidTag:
            raise StorageError("A stored file is damaged or was encrypted with another key") from None

    def _write(self, s: Session, row: DocumentFile, data: bytes) -> None:
        stored = self._seal(s, row.sha256, data) if self.master is not None else data
        row.enc = SCHEME if self.master is not None else None
        if self.objects is None:
            row.content, row.location = stored, None
        else:
            key = f"{self.tenant}/files/{uuid.uuid4().hex}"
            self.objects.put(key, stored)
            row.content, row.location = b"", key

    def put(self, s: Session, sha: str, data: bytes) -> None:
        if s.get(DocumentFile, sha) is None:
            row = DocumentFile(sha256=sha, size_bytes=len(data))
            self._write(s, row, data)
            s.add(row)

    def get(self, s: Session, sha: str) -> bytes | None:
        row = s.get(DocumentFile, sha)
        return None if row is None else self._read(s, row)

    def _read(self, s: Session, row: DocumentFile) -> bytes | None:
        data = row.content
        if row.location:
            if self.objects is None:
                raise StorageError("This file is in object storage; set FILE_STORAGE back to where it was saved")
            data = self.objects.get(row.location)
            if data is None:
                return None
        return self._open(s, row.sha256, data) if row.enc else data

    def forget(self, s: Session, sha: str) -> str | None:
        """Delete the database row. Returns the object key for `drop` to remove once the transaction has committed."""
        row = s.get(DocumentFile, sha)
        if row is None:
            return None
        s.delete(row)
        return row.location

    def drop(self, location: str | None) -> None:
        if location and self.objects is not None:
            self.objects.delete(location)

    def delete_all(self) -> None:
        if self.objects is not None:
            self.objects.delete_prefix(f"{self.tenant}/")

    def migrate(self, db) -> dict:
        """Bring every file, and the wrapped data key, in line with the current settings."""
        moved = same = 0
        with db.session() as s:
            entry = s.get(ConfigEntry, KEY_ENTRY)
            if entry is not None and self.master is not None:
                key = self.master.unwrap(entry.value["wrapped"], self._aad)
                entry.value = {"wrapped": self.master.wrap(key, self._aad), "by": self.master.name}
            shas = list(s.scalars(select(DocumentFile.sha256)))
        for sha in shas:
            with db.session() as s:
                row = s.get(DocumentFile, sha)
                if bool(row.location) == (self.objects is not None) and bool(row.enc) == (self.master is not None):
                    same += 1
                    continue
                old = row.location
                data = self._read(s, row)
                if data is None:
                    raise StorageError(f"File {sha[:12]} is missing from storage")
                self._write(s, row, data)
            self.drop(old)
            moved += 1
        return {"moved": moved, "already_current": same}
