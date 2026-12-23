"""The sync API the iPhone app uses (FEAT-20261218-1)."""

import importlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from books_seed import SEED_BOOKS  # noqa: E402

TOKEN = "s3cret-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def stamp(seconds: int = 0) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELF_DB", str(tmp_path / "shelf.db"))
    monkeypatch.setenv("SHELF_OWNER_TOKEN", TOKEN)
    import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        # The owner is signed in, as in the browser; sync still needs the bearer token.
        assert c.post("/api/session", json={"code": TOKEN}).status_code == 200
        yield c


def seed_book(client):
    return client.get("/api/books").json()[0]


def phone_book(book, **extra):
    base = {
        "title": book["title"],
        "author": book["author"],
        "series": book["series"],
        "updated_at": stamp(60),
    }
    return {**base, **extra}


def pull(client, since=None):
    params = {"since": since} if since else {}
    r = client.get("/api/sync", params=params, headers=AUTH)
    assert r.status_code == 200, r.text
    return r.json()


def push(client, books=(), deletions=()):
    r = client.post(
        "/api/sync", json={"books": list(books), "deletions": list(deletions)}, headers=AUTH
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_no_token_no_sync(client):
    assert client.get("/api/sync").status_code == 401
    assert client.post("/api/sync", json={"books": []}).status_code == 401
    assert client.get("/api/sync", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_sync_is_off_without_a_server_token(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELF_DB", str(tmp_path / "shelf.db"))
    monkeypatch.delenv("SHELF_OWNER_TOKEN", raising=False)
    import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        assert c.get("/api/sync", headers=AUTH).status_code == 503
        assert c.post("/api/sync", json={"books": []}, headers=AUTH).status_code == 503


def test_pull_returns_changed_books_and_a_server_time(client):
    book = seed_book(client)
    first = pull(client)
    assert first["books"] == [] and first["deletions"] == []  # starter books are not sent
    client.patch(f"/api/books/{book['id']}", json={"owned": True, "rating": 4.5})
    got = pull(client)
    assert [b["title"] for b in got["books"]] == [book["title"]]
    assert got["books"][0]["owned"] is True and got["books"][0]["rating"] == 4.5
    # Asking again from the returned server time gives nothing new.
    later = (datetime.fromisoformat(got["server_time"]) + timedelta(seconds=1)).isoformat()
    assert pull(client, later)["books"] == []
    assert pull(client, "2000-01-01T00:00:00+00:00")["books"]  # everything since then
    assert client.get("/api/sync", params={"since": "junk"}, headers=AUTH).status_code == 422


def test_push_applies_a_newer_phone_change(client):
    book = seed_book(client)
    result = push(client, [phone_book(book, owned=True, rating=3, notes="on the phone")])
    assert result["applied"] == 1
    now_book = client.get("/api/books").json()[0]
    assert now_book["owned"] is True and now_book["notes"] == "on the phone"


def test_push_adds_a_book_made_on_the_phone(client):
    new = {
        "title": "Phone Book",
        "author": "A. Writer",
        "series": "Vintage Classics",
        "updated_at": stamp(5),
        "wishlist": True,
    }
    assert push(client, [new])["applied"] == 1
    added = [b for b in client.get("/api/books").json() if b["title"] == "Phone Book"]
    assert len(added) == 1 and added[0]["custom"] is True and added[0]["wishlist"] is True


def test_conflict_most_recent_change_wins(client):
    book = seed_book(client)
    client.patch(f"/api/books/{book['id']}", json={"notes": "server edit"})
    older = phone_book(book, notes="older phone edit", updated_at=stamp(-3600))
    result = push(client, [older])
    assert result["applied"] == 0 and result["skipped"] == 1
    assert client.get("/api/books").json()[0]["notes"] == "server edit"
    newer = phone_book(book, notes="newer phone edit", updated_at=stamp(3600))
    assert push(client, [newer])["applied"] == 1
    assert client.get("/api/books").json()[0]["notes"] == "newer phone edit"


def test_server_deletion_travels_and_does_not_come_back(client):
    book = seed_book(client)
    client.delete(f"/api/books/{book['id']}")
    got = pull(client)
    assert [(d["title"], d["author"]) for d in got["deletions"]] == [
        (book["title"], book["author"])
    ]
    # A phone that still has an old copy of the book cannot bring it back.
    stale = phone_book(book, owned=True, updated_at=stamp(-3600))
    assert push(client, [stale])["applied"] == 0
    assert all(b["title"] != book["title"] for b in client.get("/api/books").json())


def test_phone_deletion_removes_the_book_and_is_recorded(client):
    book = seed_book(client)
    total = len(client.get("/api/books").json())
    deletion = {
        "title": book["title"],
        "author": book["author"],
        "series": book["series"],
        "deleted_at": stamp(60),
    }
    result = push(client, deletions=[deletion])
    assert result["deleted"] == 1
    assert len(client.get("/api/books").json()) == total - 1
    assert len(pull(client)["deletions"]) == 1
    # A restart does not bring the starter book back.
    import main

    main.init_db()
    assert len(client.get("/api/books").json()) == total - 1


def test_a_change_made_after_the_phone_deleted_wins(client):
    book = seed_book(client)
    client.patch(f"/api/books/{book['id']}", json={"notes": "kept"})
    deletion = {
        "title": book["title"],
        "author": book["author"],
        "series": book["series"],
        "deleted_at": stamp(-3600),
    }
    result = push(client, deletions=[deletion])
    assert result["deleted"] == 0 and result["skipped"] == 1
    assert client.get("/api/books").json()[0]["notes"] == "kept"


def test_a_deletion_for_an_unknown_book_deletes_nothing(client):
    total = len(client.get("/api/books").json())
    ghost = {"title": "No Such", "author": "Nobody", "series": "Penguin Classics"}
    push(client, deletions=[{**ghost, "deleted_at": stamp()}])
    assert len(client.get("/api/books").json()) == total


def test_empty_phone_never_wipes_the_shelf(client):
    book = seed_book(client)
    client.patch(f"/api/books/{book['id']}", json={"owned": True, "notes": "mine"})
    before = client.get("/api/books").json()
    result = push(client)
    assert result["applied"] == result["deleted"] == 0
    assert client.get("/api/books").json() == before
    assert len(before) == len(SEED_BOOKS)
    # A first pull on a new phone only downloads.
    assert pull(client)["books"][0]["notes"] == "mine"


def test_a_removed_then_re_added_book_is_no_longer_a_deletion(client):
    book = seed_book(client)
    client.delete(f"/api/books/{book['id']}")
    client.post(
        "/api/books",
        json={"title": book["title"], "author": book["author"], "series": book["series"]},
    )
    assert pull(client)["deletions"] == []


def test_a_rename_records_the_old_book_as_removed(client):
    book = seed_book(client)
    client.patch(f"/api/books/{book['id']}", json={"title": "Renamed Title"})
    got = pull(client)
    assert [d["title"] for d in got["deletions"]] == [book["title"]]
    assert [b["title"] for b in got["books"]] == ["Renamed Title"]


def test_a_large_push_takes_a_backup_first(client, tmp_path):
    import main

    books = [
        {
            "title": f"Bulk {i}",
            "author": "Bulk Author",
            "series": "Penguin Classics",
            "updated_at": stamp(5),
        }
        for i in range(main.SYNC_BACKUP_ABOVE + 1)
    ]
    assert push(client, books)["applied"] == len(books)
    assert list(main.BACKUP_DIR.glob("shelf-*-before-sync.db"))


def test_bad_input_is_rejected_and_changes_nothing(client):
    book = seed_book(client)
    bad = phone_book(book, updated_at="junk")
    r = client.post("/api/sync", json={"books": [bad]}, headers=AUTH)
    assert r.status_code == 422
    r = client.post("/api/sync", json={"books": [phone_book(book, title="  ")]}, headers=AUTH)
    assert r.status_code == 422
    assert pull(client)["books"] == []


def test_owner_cookie_alone_is_not_enough_for_sync(client):
    assert client.get("/api/books").status_code == 200  # signed in
    assert client.get("/api/sync").status_code == 401


PHONE_BOOK = {"title": "Two Phones", "author": "A. Writer", "series": "Vintage Classics"}


def test_a_later_edit_on_a_second_phone_wins_after_the_first_pushes(client):
    first = {**PHONE_BOOK, "rating": 3, "updated_at": "2020-01-01T10:00:00Z"}
    second = {**PHONE_BOOK, "rating": 5, "updated_at": "2020-01-01T11:00:00Z"}
    assert push(client, [first])["applied"] == 1
    assert push(client, [second])["applied"] == 1
    mine = [b for b in client.get("/api/books").json() if b["title"] == "Two Phones"]
    assert mine[0]["rating"] == 5
    stale = {**PHONE_BOOK, "rating": 1, "updated_at": "2020-01-01T09:00:00Z"}
    assert push(client, [stale])["skipped"] == 1


def test_a_pushed_book_is_still_pulled_by_other_phones(client):
    before = stamp(-5)  # just before the push; the phone's own time is years older
    push(client, [{**PHONE_BOOK, "rating": 4, "updated_at": "2020-01-01T10:00:00Z"}])
    pulled = pull(client, since=before)
    mine = [b for b in pulled["books"] if b["title"] == "Two Phones"]
    assert [b["rating"] for b in mine] == [4]
    assert all("synced_at" not in b for b in pulled["books"])
