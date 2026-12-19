"""Guest access: private, empty, 24-hour shelves that never touch the owner's."""

import importlib
import sqlite3
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

pytestmark = pytest.mark.sqlite_only


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELF_DB", str(tmp_path / "data" / "shelf.db"))
    monkeypatch.setenv("SHELF_LEGACY_DB", str(tmp_path / "none.db"))
    monkeypatch.delenv("SHELF_OWNER_TOKEN", raising=False)
    import main

    importlib.reload(main)
    return main


@pytest.fixture
def owner(app):
    with TestClient(app.app) as c:
        yield c


def guest_client(app, code):
    c = TestClient(app.app)
    assert c.post("/api/session", json={"code": code}).status_code == 200
    return c


def test_guest_gets_own_empty_shelf_and_owner_is_untouched(app, owner):
    owned_before = len(owner.get("/api/books").json())
    assert owned_before > 100
    guest = guest_client(app, app.create_guest_code())
    assert guest.get("/api/books").json() == []
    r = guest.post(
        "/api/books", json={"title": "Mine", "author": "Me", "series": "Penguin Classics"}
    )
    assert r.status_code == 201
    assert [b["title"] for b in guest.get("/api/books").json()] == ["Mine"]
    books = owner.get("/api/books").json()
    assert len(books) == owned_before and all(b["title"] != "Mine" for b in books)


def test_two_guests_are_separate(app, owner):
    code = app.create_guest_code()
    a, b = guest_client(app, code), guest_client(app, code)
    a.post("/api/books", json={"title": "A", "author": "x", "series": "Penguin Classics"})
    assert b.get("/api/books").json() == []


def test_bad_or_expired_code_is_refused(app, owner):
    assert owner.post("/api/session", json={"code": "NOPE"}).status_code == 403
    code = app.create_guest_code(days=-1)
    assert owner.post("/api/session", json={"code": code}).status_code == 403
    assert not list((app.GUEST_DIR).glob("*.db"))


def test_forged_cookie_does_not_reach_a_guest_shelf(app, owner):
    guest_client(app, app.create_guest_code())
    gid = next(app.GUEST_DIR.glob("*.db")).stem
    c = TestClient(app.app, cookies={app.COOKIE: f"g-{gid}.deadbeef"})
    # An unsigned cookie is just no session: the owner's own view, never the guest's.
    assert len(c.get("/api/books").json()) > 100


def test_expired_guest_session_ends_and_is_cleaned_up(app, owner, monkeypatch):
    guest = guest_client(app, app.create_guest_code())
    file = next(app.GUEST_DIR.glob("*.db"))
    cookie = guest.cookies[app.COOKIE]  # a browser that kept the cookie past its date
    guest = TestClient(app.app, cookies={app.COOKIE: cookie})
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 25 * 3600)
    r = guest.get("/api/books")
    assert r.status_code == 401  # never falls through to the owner's shelf
    assert app.cleanup_guests() == 1
    assert not file.exists()


def test_cleanup_only_removes_expired_guest_files(app, owner):
    app.create_guest_code()
    app.GUEST_DIR.mkdir(parents=True, exist_ok=True)
    other = app.GUEST_DIR / "notes.db"
    other.write_text("x")
    old = app.GUEST_DIR / f"{int(time.time()) - 5:010d}-{'a' * 32}.db"
    sqlite3.connect(old).close()
    assert app.cleanup_guests() == 1
    assert other.exists() and not old.exists()
    assert app.DB_PATH.exists()


def test_owner_token_locks_the_shelf(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELF_DB", str(tmp_path / "data" / "shelf.db"))
    monkeypatch.setenv("SHELF_LEGACY_DB", str(tmp_path / "none.db"))
    monkeypatch.setenv("SHELF_OWNER_TOKEN", "sesame")
    import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        assert c.get("/api/books").status_code == 401
        assert c.post("/api/session", json={"code": "wrong"}).status_code == 403
        assert c.post("/api/session", json={"code": "sesame"}).status_code == 200
        assert len(c.get("/api/books").json()) > 100
        guest = guest_client(main, main.create_guest_code())
        assert guest.get("/api/books").json() == []
    monkeypatch.delenv("SHELF_OWNER_TOKEN")
    importlib.reload(main)


def test_guest_imports_never_touch_owner_backups(app, owner):
    for _ in range(3):
        assert owner.post("/api/import", json=[]).status_code == 200
        time.sleep(1.1)
    before = sorted(p.name for p in app.BACKUP_DIR.glob("shelf-*-before-import.db"))
    assert len(before) == 3
    guest = guest_client(app, app.create_guest_code())
    for _ in range(16):
        assert guest.post("/api/import", json=[]).status_code == 200
    after = sorted(p.name for p in app.BACKUP_DIR.glob("shelf-*-before-import.db"))
    assert after == before
