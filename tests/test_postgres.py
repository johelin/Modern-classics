"""Moving the shelf from SQLite into Postgres, and backups from Postgres.

These run only when SHELF_TEST_DATABASE_URL points at a throwaway Postgres
server (see conftest.py); each test gets its own empty database.
"""

import hashlib
import importlib
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from conftest import TEST_URL  # noqa: E402

pytestmark = pytest.mark.skipif(not TEST_URL, reason="needs SHELF_TEST_DATABASE_URL")


def start(monkeypatch, data: Path, url: str | None):
    """Reload the app on SQLite (url None) or Postgres, with the shelf in data/."""
    monkeypatch.setenv("SHELF_DB", str(data / "shelf.db"))
    monkeypatch.setenv("SHELF_LEGACY_DB", str(data / "no-legacy.db"))
    if url:
        monkeypatch.setenv("DATABASE_URL", url)
    else:
        monkeypatch.delenv("DATABASE_URL", raising=False)
    import main

    importlib.reload(main)
    return main


def by_id(client) -> dict:
    return {b["id"]: b for b in client.get("/api/books").json()}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def sqlite_shelf(tmp_path, monkeypatch, database):
    """A SQLite shelf with marks, a deleted starter book and an added one."""
    data = tmp_path / "data"
    main = start(monkeypatch, data, None)
    with TestClient(main.app) as c:
        books = c.get("/api/books").json()
        c.patch(f"/api/books/{books[0]['id']}", json={"owned": True, "rating": 4.25})
        c.patch(f"/api/books/{books[1]['id']}", json={"read_state": "read", "notes": "Loved it"})
        c.patch(f"/api/books/{books[2]['id']}", json={"language": "sv", "pages": 321})
        c.put(f"/api/books/{books[3]['id']}/cover", json={"cover_id": 12345})
        c.delete(f"/api/books/{books[4]['id']}")
        custom = c.post(
            "/api/books", json={"title": "My Own", "author": "Me", "series": "Vintage Classics"}
        ).json()
        before = by_id(c)
    return data, before, books[4], custom


def test_first_start_copies_everything_and_leaves_sqlite_untouched(
    sqlite_shelf, monkeypatch, database
):
    data, before, deleted, custom = sqlite_shelf
    sqlite_file = data / "shelf.db"
    original = digest(sqlite_file)
    main = start(monkeypatch, data, database)
    with TestClient(main.app) as c:
        after = by_id(c)
        assert after == before  # same ids, same marks, same everything
        assert deleted["id"] not in after  # a removed starter book stays removed
        assert after[custom["id"]]["custom"] is True
        new = c.post(
            "/api/books", json={"title": "Newer", "author": "Me", "series": "Vintage Classics"}
        ).json()
        assert new["id"] > max(before)
    assert digest(sqlite_file) == original


def test_copy_happens_only_once(sqlite_shelf, monkeypatch, database):
    data, before, _, _ = sqlite_shelf
    main = start(monkeypatch, data, database)
    first = next(iter(before))
    with TestClient(main.app) as c:
        c.patch(f"/api/books/{first}", json={"notes": "Changed in Postgres"})
    main = start(monkeypatch, data, database)
    with TestClient(main.app) as c:
        after = by_id(c)
    assert len(after) == len(before)
    assert after[first]["notes"] == "Changed in Postgres"  # not copied over again


def test_older_sqlite_shelf_without_new_columns_is_copied(tmp_path, monkeypatch, database):
    data = tmp_path / "data"
    data.mkdir()
    conn = sqlite3.connect(data / "shelf.db")
    conn.execute(
        "CREATE TABLE books (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, "
        "author TEXT NOT NULL, series TEXT NOT NULL, year INTEGER, owned INTEGER NOT NULL "
        "DEFAULT 0, wishlist INTEGER NOT NULL DEFAULT 0, read_state TEXT NOT NULL "
        "DEFAULT 'unread', rating INTEGER NOT NULL DEFAULT 0, notes TEXT NOT NULL "
        "DEFAULT '', cover_url TEXT, cover_checked INTEGER NOT NULL DEFAULT 0, "
        "custom INTEGER NOT NULL DEFAULT 0, acquired_at TEXT, updated_at TEXT, "
        "UNIQUE (title, author, series))"
    )
    conn.execute(
        "INSERT INTO books (id, title, author, series, owned) "
        "VALUES (7, 'Old', 'Me', 'Penguin Classics', 1)"
    )
    conn.commit()
    conn.close()
    main = start(monkeypatch, data, database)
    with TestClient(main.app) as c:
        old = by_id(c)[7]
    assert old["title"] == "Old" and old["owned"] is True
    assert old["pages"] is None and old["language"] is None


def test_without_a_sqlite_shelf_postgres_starts_with_the_starter_list(
    tmp_path, monkeypatch, database
):
    from books_seed import SEED_BOOKS

    main = start(monkeypatch, tmp_path / "data", database)
    with TestClient(main.app) as c:
        assert len(c.get("/api/books").json()) == len(SEED_BOOKS)


def test_backups_are_sqlite_files_that_open_as_a_shelf(
    sqlite_shelf, tmp_path, monkeypatch, database
):
    data, before, _, _ = sqlite_shelf
    main = start(monkeypatch, data, database)
    with TestClient(main.app):
        pass
    backup = main.backup_db("test")
    assert backup.suffix == ".db" and backup.parent == data / "backups"
    restored = tmp_path / "restored"
    restored.mkdir()
    (restored / "shelf.db").write_bytes(backup.read_bytes())
    main = start(monkeypatch, restored, None)
    with TestClient(main.app) as c:
        assert by_id(c) == before


def test_import_and_ratings_work_on_postgres(client_pg):
    c = client_pg
    book = c.get("/api/books").json()[0]
    assert c.patch(f"/api/books/{book['id']}", json={"rating": 3.75}).json()["rating"] == 3.75
    exported = c.get("/api/export").json()["books"]
    c.patch(f"/api/books/{book['id']}", json={"rating": 0})
    assert c.post("/api/import", json=exported).status_code == 200
    assert next(b for b in c.get("/api/books").json() if b["id"] == book["id"])["rating"] == 3.75


@pytest.fixture
def client_pg(tmp_path, monkeypatch, database):
    main = start(monkeypatch, tmp_path / "data", database)
    with TestClient(main.app) as c:
        yield c


def test_move_leaves_a_marker(sqlite_shelf, monkeypatch, database):
    data, _, _, _ = sqlite_shelf
    main = start(monkeypatch, data, database)
    with TestClient(main.app):
        pass
    marker = data / "moved-to-postgres.txt"
    assert marker.exists() and "copied" in marker.read_text()


def test_lost_database_is_not_silently_refilled_with_the_old_shelf(
    sqlite_shelf, tmp_path, monkeypatch, database
):
    """After the move data/shelf.db is out of date: never copy it in again."""
    import uuid

    import psycopg

    data, before, _, _ = sqlite_shelf
    main = start(monkeypatch, data, database)
    with TestClient(main.app):
        pass
    # The Postgres folder is lost: Shelf meets a new, empty database.
    empty = f"shelf_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(TEST_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{empty}"')
    try:
        url = database.rsplit("/", 1)[0] + f"/{empty}"
        main = start(monkeypatch, data, url)
        with pytest.raises(RuntimeError, match="already moved"):
            with TestClient(main.app):
                pass
        # Restoring on purpose: remove the marker, and the backup is copied in.
        (data / "moved-to-postgres.txt").unlink()
        main = start(monkeypatch, data, url)
        with TestClient(main.app) as c:
            assert by_id(c) == before
    finally:
        with psycopg.connect(TEST_URL, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{empty}" WITH (FORCE)')


def test_backup_and_the_copy_into_postgres_keep_deletion_records(tmp_path, monkeypatch, database):
    """BUG-20261223-2: a restored shelf must still know which books were deleted."""
    data = tmp_path / "data"
    main = start(monkeypatch, data, None)
    with TestClient(main.app) as c:
        victim = c.get("/api/books").json()[0]
        c.delete(f"/api/books/{victim['id']}")
    key = (victim["title"], victim["author"], victim["series"])
    sql = "SELECT title, author, series FROM sync_deletions"
    KEYS = ("title", "author", "series")

    # The one-time copy from SQLite carries the record into Postgres.
    main = start(monkeypatch, data, database)
    with TestClient(main.app), main.db() as conn:
        assert [tuple(r[k] for k in KEYS) for r in conn.execute(sql).fetchall()] == [key]

    # A backup made from Postgres holds it too, and restoring it keeps it.
    backup = main.backup_db("test")
    with sqlite3.connect(backup) as lite:
        assert lite.execute(sql).fetchall() == [key]
    restored = tmp_path / "restored"
    restored.mkdir()
    (restored / "shelf.db").write_bytes(backup.read_bytes())
    main = start(monkeypatch, restored, None)
    with TestClient(main.app), main.db() as conn:
        assert [tuple(r[k] for k in KEYS) for r in conn.execute(sql).fetchall()] == [key]
