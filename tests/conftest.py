"""Run the tests on SQLite, or on Postgres when SHELF_TEST_DATABASE_URL is set.

SHELF_TEST_DATABASE_URL must point at a throwaway server (it is never the
shelf's own database): every test gets a new, empty database there, which is
dropped afterwards. Tests marked sqlite_only check SQLite files directly and
are skipped on Postgres.
"""

import os
import sys
import uuid
from urllib.parse import urlsplit, urlunsplit

import pytest

TEST_URL = os.environ.get("SHELF_TEST_DATABASE_URL", "").strip()


def pytest_configure(config):
    config.addinivalue_line("markers", "sqlite_only: needs the SQLite backend")


def pytest_collection_modifyitems(config, items):
    if TEST_URL:
        skip = pytest.mark.skip(reason="checks SQLite files directly")
        for item in items:
            if "sqlite_only" in item.keywords:
                item.add_marker(skip)


def _with_database(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path=f"/{name}"))


@pytest.fixture(autouse=True)
def database(monkeypatch):
    """Each test's database: SQLite (the default) or a fresh Postgres one."""
    if not TEST_URL:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        yield None
        return
    import psycopg

    name = f"shelf_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(TEST_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = _with_database(TEST_URL, name)
    monkeypatch.setenv("DATABASE_URL", url)
    try:
        yield url
    finally:
        with psycopg.connect(TEST_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(autouse=True)
def empty_cover_cache():
    """Start every test without cached Open Library edition lists."""
    main = sys.modules.get("main")
    if main is not None and hasattr(main, "_edition_cache"):
        main._edition_cache.clear()
    yield
