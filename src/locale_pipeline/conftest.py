"""Shared fixtures. `db_conn` talks to the local dev Postgres and skips, rather
than fails, when it is not reachable, so the suite stays green without docker."""

from __future__ import annotations

import os
from collections.abc import Iterator

import psycopg
import pytest

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"


@pytest.fixture
def db_conn() -> Iterator[psycopg.Connection]:
    """A connection whose work is always rolled back. Code under test must not
    commit on it."""
    dsn = os.environ.get("DATABASE_URL", DEFAULT_DSN)
    try:
        conn = psycopg.connect(dsn, connect_timeout=3)
    except psycopg.OperationalError as e:
        pytest.skip(f"postgres not reachable: {e}")
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def db_conn_no_commit(db_conn: psycopg.Connection) -> psycopg.Connection:
    """`db_conn` for code that commits as it goes (the adapters commit per
    page): the commit is a no-op, so nothing leaves the rolled-back
    transaction."""
    db_conn.commit = lambda: None  # type: ignore[method-assign]
    return db_conn


@pytest.fixture(autouse=True)
def _page_store(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fetched bodies go to a throwaway directory, never `var/pages`."""
    monkeypatch.setenv("LOCALE_PAGE_STORE", str(tmp_path_factory.mktemp("pages")))
