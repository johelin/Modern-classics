import importlib
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from books_seed import SEED_BOOKS  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELF_DB", str(tmp_path / "shelf.db"))
    import main

    importlib.reload(main)  # pick up the temporary database path
    with TestClient(main.app) as c:
        yield c


def first_book(client):
    return client.get("/api/books").json()[0]


def test_seed_is_loaded(client):
    books = client.get("/api/books").json()
    assert len(books) == len(SEED_BOOKS)
    assert {b["series"] for b in books} == {
        "Penguin Classics",
        "Penguin Modern Classics",
        "Vintage Classics",
    }


def test_seed_has_no_duplicates():
    keys = [(t, a, s) for t, a, s, _ in SEED_BOOKS]
    assert len(keys) == len(set(keys))


def test_index_and_static_files_are_served(client):
    assert client.get("/").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200


def test_owning_a_book_sets_acquired_and_clears_wishlist(client):
    book = first_book(client)
    client.patch(f"/api/books/{book['id']}", json={"wishlist": True})
    owned = client.patch(f"/api/books/{book['id']}", json={"owned": True}).json()
    assert owned["owned"] is True
    assert owned["wishlist"] is False
    assert owned["acquired_at"]

    unowned = client.patch(f"/api/books/{book['id']}", json={"owned": False}).json()
    assert unowned["acquired_at"] is None


def test_rating_read_state_and_notes(client):
    book = first_book(client)
    r = client.patch(
        f"/api/books/{book['id']}",
        json={"rating": 5, "read_state": "read", "notes": "Lovely edition"},
    )
    assert r.status_code == 200
    assert r.json()["rating"] == 5
    assert r.json()["read_state"] == "read"
    assert r.json()["notes"] == "Lovely edition"


@pytest.mark.parametrize(
    "patch",
    [{"rating": 6}, {"rating": -1}, {"read_state": "skimmed"}, {"series": "Other Classics"}],
)
def test_invalid_updates_are_rejected(client, patch):
    book = first_book(client)
    assert client.patch(f"/api/books/{book['id']}", json=patch).status_code == 422


def test_unknown_book_returns_404(client):
    assert client.patch("/api/books/99999", json={"rating": 3}).status_code == 404
    assert client.delete("/api/books/99999").status_code == 404


def test_add_and_delete_custom_book(client):
    new = {"title": "The Waves", "author": "Virginia Woolf", "series": "Vintage Classics"}
    r = client.post("/api/books", json=new)
    assert r.status_code == 201
    assert r.json()["custom"] is True

    assert client.post("/api/books", json=new).status_code == 409

    assert client.delete(f"/api/books/{r.json()['id']}").status_code == 204
    titles = [b["title"] for b in client.get("/api/books").json()]
    assert "The Waves" not in titles


def test_export_then_import_round_trip(client):
    book = first_book(client)
    client.patch(f"/api/books/{book['id']}", json={"owned": True, "rating": 4})
    client.post(
        "/api/books",
        json={"title": "Custom", "author": "Someone", "series": "Penguin Classics"},
    )
    exported = client.get("/api/export").json()["books"]
    assert {b["title"] for b in exported} == {book["title"], "Custom"}

    # Wipe the state, then restore it from the export.
    client.patch(f"/api/books/{book['id']}", json={"owned": False, "rating": 0})
    assert client.post("/api/import", json=exported).json() == {"imported": 2}
    restored = next(b for b in client.get("/api/books").json() if b["id"] == book["id"])
    assert restored["owned"] is True
    assert restored["rating"] == 4


def test_cover_lookup_failure_leaves_book_unchecked(client, monkeypatch):
    class FailingClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "AsyncClient", FailingClient)
    book = first_book(client)
    r = client.post(f"/api/books/{book['id']}/cover")
    assert r.status_code == 200
    assert r.json()["cover_checked"] is False


def test_cover_lookup_prefers_publisher_edition(client, monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"docs": [{"cover_i": 1, "editions": {"docs": [{"cover_i": 42}]}}]}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    book = first_book(client)
    r = client.post(f"/api/books/{book['id']}/cover").json()
    assert r["cover_checked"] is True
    assert r["cover_url"] == "https://covers.openlibrary.org/b/id/42-L.jpg"


def test_delete_handler_does_not_swallow_failed_delete(client):
    js = client.get("/static/app.js").text
    start = js.index('method: "DELETE"')
    line_start = js.rfind("\n", 0, start)
    line_end = js.index("\n", start)
    call = js[line_start:line_end]
    # A .catch here would let the book be removed locally even if the DELETE failed.
    assert ".catch" not in call
    # The failure must stop the handler before local state is changed.
    after = js[line_end : line_end + 120]
    assert "return" in after
    assert js.index("return", line_end) < js.index("state.books = state.books.filter", line_end)


def test_whitespace_only_title_or_author_is_rejected(client):
    base = {"title": "T", "author": "A", "series": "Penguin Classics"}
    assert client.post("/api/books", json={**base, "title": "   "}).status_code == 422
    assert client.post("/api/books", json={**base, "author": "\t "}).status_code == 422
    book = first_book(client)
    assert client.patch(f"/api/books/{book['id']}", json={"title": "  "}).status_code == 422


def test_patch_strips_title_and_author(client):
    book = first_book(client)
    r = client.patch(f"/api/books/{book['id']}", json={"title": " x ", "author": " y "})
    assert r.status_code == 200
    assert r.json()["title"] == "x"
    assert r.json()["author"] == "y"


def test_removed_and_renamed_seed_books_do_not_return_after_restart(client):
    import main

    books = client.get("/api/books").json()
    removed, renamed = books[0], books[1]
    assert client.delete(f"/api/books/{removed['id']}").status_code == 204
    r = client.patch(f"/api/books/{renamed['id']}", json={"title": "My Own Title"})
    assert r.status_code == 200

    main.init_db()  # simulates an app restart

    after = client.get("/api/books").json()
    assert len(after) == len(SEED_BOOKS) - 1
    keys = {(b["title"], b["author"], b["series"]) for b in after}
    assert (removed["title"], removed["author"], removed["series"]) not in keys
    assert (renamed["title"], renamed["author"], renamed["series"]) not in keys
    assert any(b["title"] == "My Own Title" for b in after)


@pytest.mark.parametrize(
    "field", ["title", "author", "series", "owned", "wishlist", "read_state", "rating", "notes"]
)
def test_patch_null_is_rejected_and_book_unchanged(client, field):
    book = first_book(client)
    r = client.patch(f"/api/books/{book['id']}", json={field: None})
    assert r.status_code == 422
    after = client.get("/api/books").json()
    assert next(b for b in after if b["id"] == book["id"]) == book


def test_patch_null_year_is_allowed(client):
    book = first_book(client)
    assert client.patch(f"/api/books/{book['id']}", json={"year": None}).status_code == 200
