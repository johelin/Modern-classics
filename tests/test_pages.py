"""Page counts: looked up once per book, separately from covers."""

import importlib
import sqlite3
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELF_DB", str(tmp_path / "shelf.db"))
    import main

    importlib.reload(main)  # pick up the temporary database path
    with TestClient(main.app) as c:
        yield c


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


@pytest.fixture
def open_library(monkeypatch):
    """Fake Open Library: answers with `reply["docs"]`, counts the requests."""
    reply = {"docs": [{"key": "/works/OL1W", "number_of_pages_median": 320}], "calls": 0}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params=None):
            reply["calls"] += 1
            if reply.get("fail"):
                raise httpx.ConnectError("offline")
            return FakeResponse({"docs": reply["docs"]})

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    return reply


def first_book(client):
    return client.get("/api/books").json()[0]


def test_missing_page_count_is_looked_up_once(client, open_library):
    book = first_book(client)
    assert book["pages"] is None and book["pages_checked"] is False
    r = client.post(f"/api/books/{book['id']}/pages").json()
    assert r["pages"] == 320 and r["pages_checked"] is True
    client.post(f"/api/books/{book['id']}/pages")
    assert open_library["calls"] == 1  # not asked again


def test_books_whose_cover_was_already_found_still_get_pages(client, open_library):
    """The bug this fixes: the cover lookup ran before page counts existed."""
    book = first_book(client)
    import main

    with main.db() as conn:
        conn.execute("UPDATE books SET cover_checked = 1 WHERE id = ?", (book["id"],))
    r = client.post(f"/api/books/{book['id']}/pages").json()
    assert r["pages"] == 320


def test_typed_page_count_is_never_replaced(client, open_library):
    book = first_book(client)
    client.patch(f"/api/books/{book['id']}", json={"pages": 111})
    r = client.post(f"/api/books/{book['id']}/pages").json()
    assert r["pages"] == 111
    assert open_library["calls"] == 0


def test_cleared_page_count_is_not_filled_back_in(client, open_library):
    book = first_book(client)
    client.patch(f"/api/books/{book['id']}", json={"pages": 111})
    r = client.patch(f"/api/books/{book['id']}", json={"pages": None}).json()
    assert r["pages"] is None and r["pages_checked"] is True
    assert client.post(f"/api/books/{book['id']}/pages").json()["pages"] is None
    assert open_library["calls"] == 0


def test_book_without_a_known_count_is_not_asked_about_again(client, open_library):
    open_library["docs"] = [{"key": "/works/OL1W"}]
    book = first_book(client)
    r = client.post(f"/api/books/{book['id']}/pages").json()
    assert r["pages"] is None and r["pages_checked"] is True
    client.post(f"/api/books/{book['id']}/pages")
    assert open_library["calls"] == 1


def test_network_failure_leaves_it_to_retry(client, open_library):
    open_library["fail"] = True
    book = first_book(client)
    r = client.post(f"/api/books/{book['id']}/pages").json()
    assert r["pages"] is None and r["pages_checked"] is False


def test_nonsense_counts_are_ignored(client, open_library):
    open_library["docs"] = [{"key": "/works/OL1W", "number_of_pages_median": -4}]
    book = first_book(client)
    assert client.post(f"/api/books/{book['id']}/pages").json()["pages"] is None


def test_renaming_a_book_looks_its_page_count_up_again(client, open_library):
    open_library["docs"] = [{"key": "/works/OL1W"}]
    book = first_book(client)
    client.post(f"/api/books/{book['id']}/pages")  # nothing found, marked checked
    r = client.patch(f"/api/books/{book['id']}", json={"title": "A Different Title"}).json()
    assert r["pages_checked"] is False


def test_renaming_keeps_a_page_count_already_set(client, open_library):
    book = first_book(client)
    client.patch(f"/api/books/{book['id']}", json={"pages": 111})
    r = client.patch(f"/api/books/{book['id']}", json={"title": "A Different Title"}).json()
    assert r["pages"] == 111 and r["pages_checked"] is True


def test_cover_lookup_that_finds_pages_marks_them_checked(client, open_library):
    book = first_book(client)
    r = client.post(f"/api/books/{book['id']}/cover").json()
    assert r["pages"] == 320 and r["pages_checked"] is True


@pytest.mark.sqlite_only
def test_older_database_gets_the_column_and_keeps_its_data(tmp_path, monkeypatch):
    db = tmp_path / "shelf.db"
    monkeypatch.setenv("SHELF_DB", str(db))
    import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        book = c.get("/api/books").json()[0]
        c.patch(f"/api/books/{book['id']}", json={"pages": 250, "owned": True})
    with sqlite3.connect(db) as conn:  # make it look like a 0.18.0 database
        conn.execute("ALTER TABLE books DROP COLUMN pages_checked")
    importlib.reload(main)
    with TestClient(main.app) as c:
        again = next(b for b in c.get("/api/books").json() if b["id"] == book["id"])
    assert again["pages"] == 250 and again["owned"] is True
    assert again["pages_checked"] is False  # filled in only when pages is missing anyway


def test_detail_shows_pages_right_under_author():
    js = (Path(__file__).resolve().parent.parent / "static" / "app.js").read_text()
    title = js.index("<h2", js.index("function renderDetail"))
    author = js.index('<p class="by">')
    pages = js.index('id="detail-pages"')
    assert title < author < pages


def test_sort_by_pages_option_exists_and_nulls_last():
    root = Path(__file__).resolve().parent.parent / "static"
    assert '<option value="pages">Pages</option>' in (root / "index.html").read_text()
    js = (root / "app.js").read_text()
    assert "pages: (a, b)" in js
    assert "b.pages == null" in js


def test_saving_other_edits_keeps_the_page_lookup_alive(client, open_library):
    book = first_book(client)
    assert book["pages"] is None and book["pages_checked"] is False
    r = client.patch(f"/api/books/{book['id']}", json={"year": 1900, "pages": None}).json()
    assert r["year"] == 1900 and r["pages"] is None and r["pages_checked"] is False


def test_edit_form_resend_of_same_pages_is_not_a_hand_edit(client, open_library):
    book = first_book(client)
    client.patch(f"/api/books/{book['id']}", json={"pages": 111})
    r = client.patch(f"/api/books/{book['id']}", json={"year": 1901, "pages": 111}).json()
    assert r["pages"] == 111 and r["pages_checked"] is True


def test_rename_during_lookup_discards_result(client, monkeypatch):
    """A cover/page lookup that finishes after a rename must not land on the renamed book."""
    import main

    book = next(b for b in client.get("/api/books").json() if b["title"] == "Manon Lescaut")
    path = f"/api/books/{book['id']}"

    class RenamingClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params=None):
            # The user renames the book while Open Library is being asked.
            with main.db() as conn:
                conn.execute("UPDATE books SET title = 'Renamed' WHERE id = ?", (book["id"],))
            doc = {"key": "/works/1", "number_of_pages_median": 321, "cover_i": 111}
            return FakeResponse({"docs": [doc]})

    monkeypatch.setattr(httpx, "AsyncClient", RenamingClient)
    cover = client.post(f"{path}/cover").json()
    assert cover["cover_url"] is None and not cover["cover_checked"]
    assert cover["pages"] is None and not cover["pages_checked"]

    with main.db() as conn:
        conn.execute("UPDATE books SET title = 'Manon Lescaut' WHERE id = ?", (book["id"],))
    pages = client.post(f"{path}/pages").json()
    assert pages["pages"] is None and not pages["pages_checked"]
