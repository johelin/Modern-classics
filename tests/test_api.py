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
    # A title that is not on the starter list.
    new = {"title": "A Novel Nobody Wrote", "author": "Ann Example", "series": "Vintage Classics"}
    r = client.post("/api/books", json=new)
    assert r.status_code == 201
    assert r.json()["custom"] is True

    assert client.post("/api/books", json=new).status_code == 409

    assert client.delete(f"/api/books/{r.json()['id']}").status_code == 204
    titles = [b["title"] for b in client.get("/api/books").json()]
    assert "A Novel Nobody Wrote" not in titles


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


def test_language_can_be_set_and_cleared(client):
    book = first_book(client)
    assert book["language"] is None
    for code in ("sv", "en"):
        r = client.patch(f"/api/books/{book['id']}", json={"language": code})
        assert r.status_code == 200
        assert r.json()["language"] == code
    r = client.patch(f"/api/books/{book['id']}", json={"language": None})
    assert r.status_code == 200
    assert r.json()["language"] is None


def test_invalid_language_is_rejected(client):
    book = first_book(client)
    r = client.patch(f"/api/books/{book['id']}", json={"language": "fr"})
    assert r.status_code == 422
    assert client.get("/api/books").json()[0]["language"] is None


def test_language_survives_export_and_import(client):
    book = first_book(client)
    client.patch(f"/api/books/{book['id']}", json={"language": "sv"})
    exported = client.get("/api/export").json()["books"]
    assert [b["language"] for b in exported] == ["sv"]
    client.patch(f"/api/books/{book['id']}", json={"language": None})
    assert client.post("/api/import", json=exported).status_code == 200
    assert client.get("/api/books").json()[0]["language"] == "sv"


@pytest.mark.sqlite_only
def test_old_database_without_language_column_is_migrated(tmp_path, monkeypatch):
    import sqlite3

    db_file = tmp_path / "old.db"
    conn = sqlite3.connect(db_file)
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
        "INSERT INTO books (title, author, series, owned) "
        "VALUES ('Old', 'Me', 'Penguin Classics', 1)"
    )
    conn.commit()
    conn.close()
    monkeypatch.setenv("SHELF_DB", str(db_file))
    import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        old = next(b for b in c.get("/api/books").json() if b["title"] == "Old")
        assert old["owned"] is True
        assert old["language"] is None
        assert (
            c.patch(f"/api/books/{old['id']}", json={"language": "en"}).json()["language"] == "en"
        )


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


@pytest.mark.parametrize("rating", [0, 0.25, 2.5, 3.75, 4.25, 5])
def test_quarter_star_ratings_are_accepted(client, rating):
    book = first_book(client)
    r = client.patch(f"/api/books/{book['id']}", json={"rating": rating})
    assert r.status_code == 200
    assert r.json()["rating"] == rating
    again = next(b for b in client.get("/api/books").json() if b["id"] == book["id"])
    assert again["rating"] == rating


@pytest.mark.parametrize("rating", [4.3, 0.1, 5.25, 5.5, -0.25])
def test_ratings_off_the_quarter_scale_are_rejected(client, rating):
    book = first_book(client)
    assert client.patch(f"/api/books/{book['id']}", json={"rating": rating}).status_code == 422


def test_quarter_ratings_survive_export_and_import(client):
    book = first_book(client)
    client.patch(f"/api/books/{book['id']}", json={"rating": 4.75})
    exported = client.get("/api/export").json()["books"]
    assert [b["rating"] for b in exported] == [4.75]
    client.patch(f"/api/books/{book['id']}", json={"rating": 0})
    assert client.post("/api/import", json=exported).status_code == 200
    restored = next(b for b in client.get("/api/books").json() if b["id"] == book["id"])
    assert restored["rating"] == 4.75


def test_import_rejects_rating_off_the_quarter_scale(client):
    book = first_book(client)
    item = {"title": book["title"], "author": book["author"], "series": book["series"]}
    assert client.post("/api/import", json=[{**item, "rating": 3.3}]).status_code == 422


def test_sort_by_year_shows_year_on_cards(client):
    assert "sort-year" in client.get("/static/app.js").text
    assert ".books.sort-year .book-year" in client.get("/static/styles.css").text


class _Resp:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def _fake_open_library(monkeypatch, docs=None, fail=False):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params=None):
            if fail:
                raise httpx.ConnectError("offline")
            return _Resp({"docs": docs or []})

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)


def test_lookup_finds_books_already_on_the_shelf(client, monkeypatch):
    _fake_open_library(monkeypatch)
    book = next(b for b in client.get("/api/books").json() if b["title"] == "Frankenstein")
    r = client.get("/api/books/lookup", params={"q": "frankenstein shelley"})
    assert r.status_code == 200
    assert book["id"] in [b["id"] for b in r.json()["local"]]
    assert r.json()["open_library_ok"] is True


def test_lookup_returns_open_library_suggestions(client, monkeypatch):
    docs = [
        {"title": "A Brand New Book", "author_name": ["Some Author"], "first_publish_year": 1999},
        {"title": "No author", "author_name": []},
    ]
    _fake_open_library(monkeypatch, docs)
    r = client.get("/api/books/lookup", params={"q": "a brand new book"})
    assert r.json()["local"] == []
    assert r.json()["open_library"] == [
        {"title": "A Brand New Book", "author": "Some Author", "year": 1999}
    ]


def test_lookup_falls_back_to_the_shelf_when_open_library_is_down(client, monkeypatch):
    _fake_open_library(monkeypatch, fail=True)
    r = client.get("/api/books/lookup", params={"q": "frankenstein"})
    assert r.status_code == 200
    assert r.json()["local"]
    assert r.json()["open_library"] == []
    assert r.json()["open_library_ok"] is False


def test_lookup_needs_a_search_term(client):
    assert client.get("/api/books/lookup", params={"q": "a"}).status_code == 422


def test_duplicate_book_is_refused_even_with_different_case(client):
    new = {"title": "My Own Book", "author": "Me Myself", "series": "Penguin Classics"}
    assert client.post("/api/books", json=new).status_code == 201
    again = {**new, "title": "my own BOOK", "author": "me myself"}
    r = client.post("/api/books", json=again)
    assert r.status_code == 409
    assert len([b for b in client.get("/api/books").json() if b["custom"]]) == 1


def test_pages_can_be_set_and_cleared(client):
    book = first_book(client)
    assert book["pages"] is None
    r = client.patch(f"/api/books/{book['id']}", json={"pages": 320})
    assert r.status_code == 200
    assert r.json()["pages"] == 320
    r = client.patch(f"/api/books/{book['id']}", json={"pages": None})
    assert r.status_code == 200
    assert r.json()["pages"] is None


@pytest.mark.parametrize("bad", [0, -5, "many", 1.5, 1_000_000])
def test_invalid_pages_are_rejected(client, bad):
    book = first_book(client)
    r = client.patch(f"/api/books/{book['id']}", json={"pages": bad})
    assert r.status_code == 422
    assert client.get("/api/books").json()[0]["pages"] is None


def test_pages_survive_export_and_import(client):
    book = first_book(client)
    client.patch(f"/api/books/{book['id']}", json={"pages": 211})
    exported = client.get("/api/export").json()["books"]
    assert [b["pages"] for b in exported] == [211]
    client.patch(f"/api/books/{book['id']}", json={"pages": None})
    assert client.post("/api/import", json=exported).status_code == 200
    assert client.get("/api/books").json()[0]["pages"] == 211


@pytest.mark.sqlite_only
def test_old_database_without_pages_column_is_migrated(tmp_path, monkeypatch):
    import sqlite3

    db_file = tmp_path / "old.db"
    conn = sqlite3.connect(db_file)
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
        "INSERT INTO books (title, author, series, owned) "
        "VALUES ('Old', 'Me', 'Penguin Classics', 1)"
    )
    conn.commit()
    conn.close()
    monkeypatch.setenv("SHELF_DB", str(db_file))
    import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        old = next(b for b in c.get("/api/books").json() if b["title"] == "Old")
        assert old["owned"] is True
        assert old["pages"] is None
        assert c.patch(f"/api/books/{old['id']}", json={"pages": 99}).json()["pages"] == 99


def test_import_rejects_blank_title_or_author(client):
    before = len(client.get("/api/books").json())
    for bad in (
        {"title": "", "author": "A", "series": "Penguin Classics"},
        {"title": "T", "author": "   ", "series": "Penguin Classics"},
        {"title": "   ", "author": "A", "series": "Penguin Classics"},
    ):
        assert client.post("/api/import", json=[bad]).status_code == 422
    assert len(client.get("/api/books").json()) == before


def test_import_strips_title_and_author(client):
    item = {"title": "  Imported  ", "author": " Someone ", "series": "Penguin Classics"}
    assert client.post("/api/import", json=[item]).status_code == 200
    books = client.get("/api/books").json()
    assert any(b["title"] == "Imported" and b["author"] == "Someone" for b in books)


def test_huge_year_is_rejected_with_422(client):
    huge = 10**30
    new = {"title": "T", "author": "A", "series": "Penguin Classics", "year": huge}
    assert client.post("/api/books", json=new).status_code == 422
    book = first_book(client)
    assert client.patch(f"/api/books/{book['id']}", json={"year": huge}).status_code == 422
    item = {"title": "T", "author": "A", "series": "Penguin Classics", "year": huge}
    assert client.post("/api/import", json=[item]).status_code == 422


def test_year_range_and_null(client):
    book = first_book(client)
    url = f"/api/books/{book['id']}"
    assert client.patch(url, json={"year": 1984}).json()["year"] == 1984
    assert client.patch(url, json={"year": -800}).status_code == 200
    assert client.patch(url, json={"year": 9999}).status_code == 422
    assert client.patch(url, json={"year": None}).json()["year"] is None


def test_reowning_with_acquired_at_restores_original_date(client):
    book = first_book(client)
    url = f"/api/books/{book['id']}"
    owned = client.patch(url, json={"owned": True}).json()
    original = owned["acquired_at"]
    assert original
    assert client.patch(url, json={"owned": False}).json()["acquired_at"] is None
    undone = client.patch(url, json={"owned": True, "acquired_at": original}).json()
    assert undone["owned"] is True
    assert undone["acquired_at"] == original


def test_plain_reown_still_stamps_now(client):
    book = first_book(client)
    url = f"/api/books/{book['id']}"
    client.patch(url, json={"owned": True})
    client.patch(url, json={"owned": False})
    again = client.patch(url, json={"owned": True}).json()
    assert again["acquired_at"]


def test_runs_on_the_database_the_test_run_asks_for(client):
    import os

    import main

    assert main.POSTGRES == bool(os.environ.get("SHELF_TEST_DATABASE_URL", "").strip())


def test_notes_textarea_maxlength_matches_the_api_limit():
    import re
    from pathlib import Path

    from main import BookPatch

    limit = next(
        m.max_length
        for m in BookPatch.model_fields["notes"].metadata
        if getattr(m, "max_length", None)
    )
    js = (Path(__file__).resolve().parent.parent / "static" / "app.js").read_text()
    tag = re.search(r'<textarea id="notes"[^>]*>', js).group(0)
    assert f'maxlength="{limit}"' in tag


def test_export_includes_edited_starter_books(tmp_path, monkeypatch):
    import importlib

    from fastapi.testclient import TestClient

    def make(name):
        monkeypatch.setenv("SHELF_DB", str(tmp_path / name / "shelf.db"))
        monkeypatch.setenv("SHELF_LEGACY_DB", str(tmp_path / "none.db"))
        import main

        importlib.reload(main)
        return TestClient(main.app)

    with make("a") as c:
        assert c.get("/api/export").json()["books"] == []
        books = c.get("/api/books").json()
        first, second = books[0], books[1]
        c.patch(f"/api/books/{first['id']}", json={"year": 1999})
        c.patch(f"/api/books/{second['id']}", json={"title": "Renamed starter"})
        exported = c.get("/api/export").json()["books"]
    assert {b["title"] for b in exported} == {first["title"], "Renamed starter"}
    assert next(b for b in exported if b["title"] == first["title"])["year"] == 1999

    with make("b") as c:
        assert c.post("/api/import", json=exported).status_code == 200
        by_title = {b["title"]: b for b in c.get("/api/books").json()}
    assert by_title[first["title"]]["year"] == 1999
    assert "Renamed starter" in by_title


def test_duplicate_check_ignores_case_of_accented_letters(client):
    new = {"title": "Émile", "author": "Rousseau", "series": "Penguin Classics"}
    assert client.post("/api/books", json=new).status_code == 201
    assert client.post("/api/books", json={**new, "title": "émile"}).status_code == 409
    assert client.post("/api/books", json={**new, "title": "Émile II"}).status_code == 201


def test_owning_keeps_an_explicit_wishlist_flag(client):
    book = client.get("/api/books").json()[0]
    client.patch(f"/api/books/{book['id']}", json={"wishlist": True})
    both = client.patch(f"/api/books/{book['id']}", json={"owned": True, "wishlist": True})
    assert both.json()["owned"] is True and both.json()["wishlist"] is True
    client.patch(f"/api/books/{book['id']}", json={"owned": False, "wishlist": True})
    plain = client.patch(f"/api/books/{book['id']}", json={"owned": True})
    assert plain.json()["wishlist"] is False


def test_import_rejects_long_notes_and_junk_acquired_at(client):
    base = {"title": "Z", "author": "Y", "series": "Penguin Classics", "owned": True}
    before = len(client.get("/api/books").json())
    assert client.post("/api/import", json=[{**base, "notes": "x" * 10_001}]).status_code == 422
    assert client.post("/api/import", json=[{**base, "acquired_at": "junk"}]).status_code == 422
    assert len(client.get("/api/books").json()) == before
    ok = {**base, "notes": "x" * 10_000, "acquired_at": "2026-01-02T03:04:05+00:00"}
    assert client.post("/api/import", json=[ok]).status_code == 200


def test_backup_restores_removed_and_renamed_starter_books(client, tmp_path, monkeypatch):
    books = client.get("/api/books").json()
    gone, renamed = books[0], books[1]
    client.delete(f"/api/books/{gone['id']}")
    client.patch(f"/api/books/{renamed['id']}", json={"title": "Renamed Starter"})
    backup = client.get("/api/export").json()
    assert len(backup["removed_seeds"]) == 2

    # Restore into a fresh shelf (new database file).
    monkeypatch.setenv("SHELF_DB", str(tmp_path / "fresh" / "shelf.db"))
    import main

    importlib.reload(main)
    with TestClient(main.app) as fresh:
        assert fresh.post("/api/import", json=backup).status_code == 200
        titles = [b["title"] for b in fresh.get("/api/books").json()]
    assert gone["title"] not in titles
    assert renamed["title"] not in titles
    assert titles.count("Renamed Starter") == 1
    assert len(titles) == len(SEED_BOOKS) - 1


def test_plain_list_import_still_works_and_keeps_touched_starters(client):
    book = first_book(client)
    client.patch(f"/api/books/{book['id']}", json={"owned": True})
    key = {k: book[k] for k in ("title", "author", "series")}
    body = {"books": [], "removed_seeds": [key]}
    assert client.post("/api/import", json=body).status_code == 200
    # An owned starter holds user data, so it is not deleted.
    assert book["title"] in [b["title"] for b in client.get("/api/books").json()]
    assert client.post("/api/import", json=[]).json() == {"imported": 0}


def test_renaming_a_starter_back_takes_it_off_the_removed_list(client, tmp_path, monkeypatch):
    book = first_book(client)
    original = book["title"]
    client.patch(f"/api/books/{book['id']}", json={"title": "Zzz"})
    away = client.get("/api/export").json()["removed_seeds"]
    assert original in [k["title"] for k in away]
    client.patch(f"/api/books/{book['id']}", json={"title": original})
    backup = client.get("/api/export").json()
    assert original not in [k["title"] for k in backup["removed_seeds"]]

    monkeypatch.setenv("SHELF_DB", str(tmp_path / "fresh" / "shelf.db"))
    import main

    importlib.reload(main)
    with TestClient(main.app) as fresh:
        assert fresh.post("/api/import", json=backup).status_code == 200
        titles = [b["title"] for b in fresh.get("/api/books").json()]
    assert original in titles
    assert len(titles) == len(SEED_BOOKS)
