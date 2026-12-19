"""Database engine and sessions. SQLite (WAL) for a single node; set DATABASE_URL to Postgres for production."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    """Naive UTC timestamp (portable across SQLite and Postgres)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Database:
    def __init__(self, url: str, pool_size: int = 10, max_overflow: int = 20, schema: str = "", share=None,
                 pgbouncer: bool = False):
        """`schema`: Postgres schema that holds the tables (one per company). `share`: another Database on the same
        server whose connection pool to use, so more companies do not mean more connections."""
        self.schema = schema or None
        # Hosting platforms hand out postgres:// URLs; SQLAlchemy needs the driver named (psycopg 3).
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                url = "postgresql+psycopg://" + url[len(prefix):]
        self.url = url
        self.key = f"{url}#{schema}"             # identifies this company's data in process-wide caches
        kwargs: dict = {"pool_pre_ping": True}
        if not url.startswith("sqlite"):
            # Each process holds at most pool_size + max_overflow connections; keep the total across processes and
            # replicas under the database's max_connections (Postgres default 100), or put PgBouncer in front.
            kwargs.update(pool_size=pool_size, max_overflow=max_overflow, pool_timeout=10, pool_recycle=1800,
                          pool_use_lifo=True)
            if pgbouncer:                        # transaction pooling: prepared statements cannot outlive a transaction
                kwargs["connect_args"] = {"prepare_threshold": None}
        if url.startswith("sqlite"):
            path = url.split("///", 1)[-1]
            if path and path != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
            if path and path != ":memory:":
                kwargs.update(pool_size=pool_size, max_overflow=max_overflow, pool_timeout=30)
        self.is_sqlite = url.startswith("sqlite")
        if self.schema and self.is_sqlite:
            raise ValueError("DB_SCHEMA needs Postgres")
        self._shared = share is not None and share.url == url and not self.is_sqlite
        self.engine = share.engine if self._shared else create_engine(url, **kwargs)
        if not self.is_sqlite:
            # Every query built from the models goes to this schema (None = the default one). Set in both cases,
            # because a shared engine may carry another company's schema.
            self.engine = self.engine.execution_options(schema_translate_map={None: self.schema})
        if url.startswith("sqlite"):
            @event.listens_for(self.engine, "connect")
            def _pragmas(conn, _):
                cur = conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA foreign_keys=ON")
                cur.execute("PRAGMA synchronous=NORMAL")
                cur.close()
        self.Session = sessionmaker(self.engine, expire_on_commit=False, info={"db_key": self.key})
        if self.is_sqlite:
            self._serialise_sqlite_writes()

    def _serialise_sqlite_writes(self) -> None:
        """SQLite allows one writer at a time. Left alone, concurrent writers spin in SQLite's busy handler while each
        holds a pooled connection, and under load the backlog snowballs into timeouts. Instead, writers in this
        process queue on a lock (taken at the first flush, released when the transaction ends), so only one of them
        talks to SQLite at a time and the others wait without holding anything. Postgres needs none of this."""
        # A plain Lock, not an RLock: FastAPI may finish a request's session on a different worker thread than the
        # one that flushed it, so the lock belongs to the session, not to a thread. The timeout means a nested write
        # (a second session writing while the first holds the lock) falls back to SQLite's own busy wait instead of
        # deadlocking.
        lock = threading.Lock()

        @event.listens_for(self.Session, "before_flush")
        def _take(session, *_):
            if "_wlock" not in session.info:
                session.info["_wlock"] = lock.acquire(timeout=10)

        @event.listens_for(self.Session, "after_transaction_end")
        def _give(session, transaction):
            if transaction.parent is None and session.info.pop("_wlock", False):
                lock.release()

    def create_all(self) -> None:
        from . import models  # noqa: F401  (registers the tables)

        if self.schema:
            with self.engine.begin() as conn:
                conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}"'))
        Base.metadata.create_all(self.engine)
        self._add_missing_columns()

    def _add_missing_columns(self) -> None:
        """Additive schema upgrades: new nullable columns on existing tables are added in place, so an existing
        database keeps working after an upgrade. (Renames and type changes would need a real migration.)"""
        insp = inspect(self.engine)
        prefix = f'"{self.schema}".' if self.schema else ""
        with self.engine.begin() as conn:
            for table in Base.metadata.sorted_tables:
                if not insp.has_table(table.name, schema=self.schema):
                    continue
                have = {c["name"] for c in insp.get_columns(table.name, schema=self.schema)}
                for col in table.columns:
                    if col.name in have or not col.nullable:
                        continue
                    ddl = col.type.compile(dialect=self.engine.dialect)
                    conn.execute(text(f'ALTER TABLE {prefix}"{table.name}" ADD COLUMN "{col.name}" {ddl}'))
                    if col.unique:
                        conn.execute(text(f'CREATE UNIQUE INDEX IF NOT EXISTS "uq_{table.name}_{col.name}" '
                                          f'ON {prefix}"{table.name}" ("{col.name}")'))
            for table in Base.metadata.sorted_tables:          # indexes added in later versions
                for index in table.indexes:
                    index.create(conn, checkfirst=True)

    @contextmanager
    def session(self) -> Session:
        s = self.Session()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    def dispose(self) -> None:
        if not self._shared:                     # never close a pool other companies are using
            self.engine.dispose()
