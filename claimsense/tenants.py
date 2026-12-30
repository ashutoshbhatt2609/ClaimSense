"""Several companies on one deployment (TENANCY=multi).

Isolation is structural, not a filter someone can forget: each company has its own Postgres schema (`t_acme`), or its
own SQLite file in development, and its own `Services` object: knowledge base, cache prefix, rate limits, job queue,
audit log, settings and data key. Application queries are the same as for one company; SQLAlchemy sends them to the
company's schema. A customer who needs more can have a database of their own (TENANT_<SLUG>_DATABASE_URL).

The company is chosen by the address in the browser (acme.claimsense.example). Sign-in cookies are tied to that
address and sessions live in that company's schema, so a session from one company means nothing in another.

The registry (slug, name, addresses, settings) sits in the main schema. Secrets are never stored in it; they are read
from the environment as TENANT_<SLUG>_<NAME>. Companies are managed from the command line only:

    python -m claimsense tenant add acme --name "Acme Ltd" --host acme.claimsense.example --admin-email hr@acme.example
    python -m claimsense tenant set acme monthly_ai_budget_inr=5000 chat_retention_days=90
    python -m claimsense tenant list | suspend acme | resume acme | delete acme --yes
"""
from __future__ import annotations

import dataclasses
import logging
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from sqlalchemy import JSON, DateTime, String, select, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .db import utcnow

log = logging.getLogger("claimsense.tenants")

SLUG = re.compile(r"^[a-z][a-z0-9]{1,29}$")
HOST = re.compile(r"^[a-z0-9]([a-z0-9.\-]{0,251}[a-z0-9])?$")

# What can be set per company, stored in the registry.
SETTABLE = {"tokens_per_person_per_day": int, "tokens_per_company_per_day": int,
            "monthly_ai_budget_inr": float, "company_chat_per_minute": int, "chat_per_minute": int,
            "chat_retention_days": int, "session_hours": float, "google_allowed_domains": str,
            "oidc_issuer": str, "oidc_client_id": str, "oidc_name": str}
# Secrets (and the dedicated database), from TENANT_<SLUG>_<NAME>. Never inherited from the main company.
SECRETS = {"DATABASE_URL": "database_url", "OIDC_CLIENT_SECRET": "oidc_client_secret", "SCIM_TOKEN": "scim_token"}


class PlatformBase(DeclarativeBase):
    """Tables that belong to the platform, not to any one company."""


class Tenant(PlatformBase):
    __tablename__ = "platform_tenants"

    slug: Mapped[str] = mapped_column(String(30), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    hosts: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="active")       # active | suspended
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UnknownTenant(LookupError):
    pass


def clean_host(host: str | None) -> str:
    """'Acme.Example.com:8443' -> 'acme.example.com'."""
    return (host or "").strip().lower().split(":", 1)[0].rstrip(".")


def parse_settings(pairs: list[str]) -> dict:
    out = {}
    for pair in pairs:
        key, eq, value = pair.partition("=")
        key = key.strip().lower()
        if not eq or key not in SETTABLE:
            raise ValueError(f"'{pair}': use key=value with one of {', '.join(sorted(SETTABLE))}")
        out[key] = SETTABLE[key](value.strip())
    return out


def settings_for(base, t: Tenant):
    """The deployment's settings with this company's own values on top."""
    env = f"TENANT_{t.slug.upper()}_"
    own = {field: os.getenv(env + name, "") for name, field in SECRETS.items()}
    # Sign-in settings and the first admin belong to one company: nothing is inherited from the main one.
    own |= {"oidc_issuer": "", "oidc_client_id": "", "google_allowed_domains": "", "admin_email": "",
            "admin_password": "", "demo_password": ""}
    own |= {k: v for k, v in (t.settings or {}).items() if k in SETTABLE}
    dedicated = own.pop("database_url")
    if dedicated:
        # The shared read replica does not hold this company's data.
        own |= {"database_url": dedicated, "db_schema": "", "database_replica_url": ""}
    elif base.database_url.startswith("sqlite"):
        own |= {"database_url": f"sqlite:///{(base.data_dir / 'tenants' / (t.slug + '.db')).as_posix()}", "db_schema": ""}
    else:
        own["db_schema"] = f"t_{t.slug}"
    scheme = "https" if base.public_url.startswith("https") else "http"
    if t.hosts:
        own["public_url"] = f"{scheme}://{t.hosts[0]}"
    own |= {"tenant": t.slug, "tenancy": "single", "seed_sample_policies": False}
    return dataclasses.replace(base, **own)


class TenantRegistry:
    REFRESH_SECONDS = 10.0          # a company added, changed or suspended elsewhere reaches this process within this

    def __init__(self, main):
        self.main = main            # the main company's Services (also owns the shared connections and models)
        self._rows: dict[str, Tenant] = {}
        self._hosts: dict[str, str] = {}
        self._loaded: dict[str, tuple[dict, object]] = {}     # slug -> (registry values it was built from, Services)
        self._lock = threading.RLock()
        self._checked = 0.0
        PlatformBase.metadata.create_all(main.db.engine)
        main.companies = lambda: [main] + [svc for _, svc in list(self._loaded.values())]
        self.refresh(force=True)

    # ---------------------------------------------------------------- lookup
    @staticmethod
    def _fingerprint(t: Tenant) -> dict:
        return {"hosts": list(t.hosts or []), "settings": dict(t.settings or {})}

    def refresh(self, force: bool = False) -> None:
        if not force and time.monotonic() - self._checked < self.REFRESH_SECONDS:
            return
        if not self._lock.acquire(blocking=force):           # someone is refreshing or loading: use what we have
            return
        try:
            self._checked = time.monotonic()
            with self.main.db.session() as s:
                rows = {t.slug: t for t in s.scalars(select(Tenant))}
            self._rows = rows
            self._hosts = {h: t.slug for t in rows.values() if t.status == "active" for h in t.hosts or []}
            for slug in list(self._loaded):
                built, svc = self._loaded[slug]
                row = rows.get(slug)
                if row is None or row.status != "active" or self._fingerprint(row) != built:
                    del self._loaded[slug]
                    svc.shutdown()
        finally:
            self._lock.release()

    def all(self) -> list[Tenant]:
        self.refresh(force=True)
        return sorted(self._rows.values(), key=lambda t: t.slug)

    def for_host(self, host: str | None):
        """The Services for a browser address. Unknown addresses are refused, never sent to some default company."""
        host = clean_host(host)
        if host in self.main.own_hosts:
            return self.main
        self.refresh()
        slug = self._hosts.get(host)
        if slug is None:
            raise UnknownTenant(host)
        return self.get(slug)

    def get(self, slug: str):
        hit = self._loaded.get(slug)
        if hit:
            return hit[1]
        with self._lock:                         # one thread loads a company; the others wait for it
            hit = self._loaded.get(slug)
            if hit:
                return hit[1]
            row = self._rows.get(slug)
            if row is None or row.status != "active":
                raise UnknownTenant(slug)
            from .services import Services

            svc = Services(settings_for(self.main.settings, row), shared=self.main)
            svc.startup()
            self._loaded[slug] = (self._fingerprint(row), svc)
            log.info("Loaded company %s", slug)
            return svc

    def load_all(self) -> int:
        """Load every active company (background workers need this; the web loads each on its first request)."""
        active = [t.slug for t in self.all() if t.status == "active"]
        for slug in active:
            self.get(slug)
        return len(active)

    # ---------------------------------------------------------------- management (command line)
    def add(self, slug: str, name: str, hosts: list[str], settings: dict | None = None) -> Tenant:
        slug, hosts = slug.strip().lower(), [clean_host(h) for h in hosts]
        if not SLUG.match(slug) or slug == "main":
            raise ValueError("The short name must be 2-30 lowercase letters and digits, starting with a letter "
                             "(and not 'main')")
        if not hosts or not all(HOST.match(h) for h in hosts):
            raise ValueError("Give at least one valid address, for example acme.claimsense.example")
        self.refresh(force=True)
        if slug in self._rows:
            raise ValueError(f"Company '{slug}' already exists")
        taken = {h for t in self._rows.values() for h in t.hosts or []} | self.main.own_hosts
        for h in hosts:
            if h in taken:
                raise ValueError(f"The address {h} is already in use")
        with self.main.db.session() as s:
            s.add(Tenant(slug=slug, name=name.strip() or slug, hosts=hosts, settings=settings or {}))
        self.refresh(force=True)
        return self._rows[slug]

    def change(self, slug: str, status: str | None = None, settings: dict | None = None) -> Tenant:
        with self.main.db.session() as s:
            row = s.get(Tenant, slug)
            if row is None:
                raise UnknownTenant(slug)
            if status:
                row.status = status
            if settings:
                row.settings = {**(row.settings or {}), **settings}
        self.refresh(force=True)
        return self._rows[slug]

    def delete(self, slug: str) -> None:
        """Remove a company and all its data: stored files, then its schema (or SQLite file), then its registry row.
        Its data key goes with the schema, so a leftover copy of an encrypted file can no longer be read."""
        row = self._rows.get(slug)
        if row is None:
            raise UnknownTenant(slug)
        self.change(slug, status="suspended")                 # no new requests while it is being removed
        from .services import Services

        st = settings_for(self.main.settings, row)
        svc = Services(st, shared=self.main)
        try:
            svc.blobs.delete_all()
        finally:
            svc.shutdown()
        if st.database_url.startswith("sqlite"):
            path = Path(st.database_url.split("///", 1)[-1])
            for p in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
                p.unlink(missing_ok=True)
        elif st.db_schema:
            with self.main.db.engine.begin() as conn:
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{st.db_schema}" CASCADE'))     # the slug is validated
        else:
            log.warning("Company %s had its own database; delete that database yourself", slug)
        with self.main.db.session() as s:
            s.delete(s.get(Tenant, slug))
        self.refresh(force=True)

    def shutdown(self) -> None:
        with self._lock:
            for _, svc in self._loaded.values():
                svc.shutdown()
            self._loaded.clear()
