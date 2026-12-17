import importlib
import sqlite3
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

WORKS = {
    "docs": [
        # The main work comes first, filed under its original title.
        {"key": "/works/OL1W", "title": "Ὀδύσσεια", "author_name": ["Ὅμηρος"]},
        {"key": "/works/OL2W", "title": "The Iliad", "author_name": ["Homer"]},
        {"key": "/works/OL3W", "title": "Odyssey", "author_name": ["Homer"]},
        {"key": "/works/OL4W", "title": "The Odyssey", "author_name": ["W. Lucas Collins"]},
    ]
}
EDITIONS = {
    "entries": [
        {"covers": [11], "publishers": ["Oxford University Press"], "publish_date": "2008"},
        {"covers": [22, 23], "publishers": ["Penguin Books"], "publish_date": "May 1996"},
        {"covers": [-1], "publishers": ["Penguin"], "publish_date": "2001"},  # no image
        {"publishers": ["Dover"], "publish_date": "1999"},  # no cover at all
        {"covers": [22], "publishers": ["Penguin Books"], "publish_date": "2003"},  # duplicate
        {
            "covers": [33],
            "publishers": ["Random House", "Penguin Classics"],
            "publish_date": "2014",
        },
        {"covers": [44], "publishers": [], "publish_date": "n.d."},
        # Mis-filed: another book on the list by the same author.
        {"covers": [55], "title": "The Iliad", "publishers": ["Penguin"], "publish_date": "1998"},
        # Different English title for this book: kept.
        {
            "covers": [66],
            "title": "Odysseus' Journey",
            "publishers": ["Dover"],
            "publish_date": "1950",
        },
    ]
}


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


@pytest.fixture
def requested():
    return []


@pytest.fixture
def open_library(monkeypatch, requested):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params=None):
            requested.append(url)
            return FakeResponse(WORKS if url.endswith("search.json") else EDITIONS)

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELF_DB", str(tmp_path / "data" / "shelf.db"))
    monkeypatch.setenv("SHELF_LEGACY_DB", str(tmp_path / "none.db"))
    import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        yield c


def odyssey(client) -> dict:
    return next(b for b in client.get("/api/books").json() if b["title"] == "The Odyssey")


def test_covers_list_own_series_first_newest_first(client, open_library, requested):
    data = client.get(f"/api/books/{odyssey(client)['id']}/covers").json()
    assert [c["cover_id"] for c in data["covers"]] == [33, 22, 11, 66, 44]
    assert [c["series_edition"] for c in data["covers"]] == [True, True, False, False, False]
    assert data["covers"][1] == {
        "cover_id": 22, "publisher": "Penguin Books", "year": 1996, "series_edition": True,
    }  # fmt: skip
    assert data["covers"][0]["publisher"] == "Penguin Classics"  # the series' own imprint
    # The main work and the other English entry; not the Iliad or a study guide.
    assert [u.rsplit("/", 2)[-2] for u in requested if "editions" in u] == ["OL1W", "OL3W"]


def test_current_automatic_cover_is_always_offered(client, open_library):
    book = odyssey(client)
    client.put(f"/api/books/{book['id']}/cover", json={"cover_id": 999})
    data = client.get(f"/api/books/{book['id']}/covers").json()
    assert data["current"] == 999 and data["chosen"] == 999
    assert data["covers"][0]["cover_id"] == 999


def test_choosing_a_cover_sticks(client, open_library):
    book = odyssey(client)
    r = client.put(f"/api/books/{book['id']}/cover", json={"cover_id": 22})
    assert r.status_code == 200
    chosen = r.json()
    assert chosen["cover_url"] == "https://covers.openlibrary.org/b/id/22-L.jpg"
    assert chosen["cover_choice"] == 22 and chosen["cover_checked"] is True
    # The automatic lookup leaves a chosen cover alone.
    assert client.post(f"/api/books/{book['id']}/cover").json()["cover_url"] == chosen["cover_url"]


def test_back_to_automatic_cover(client):
    book = odyssey(client)
    client.put(f"/api/books/{book['id']}/cover", json={"cover_id": 22})
    r = client.put(f"/api/books/{book['id']}/cover", json={"cover_id": None}).json()
    assert (r["cover_url"], r["cover_choice"], r["cover_checked"]) == (None, None, False)


@pytest.mark.parametrize("bad", [{"cover_id": 0}, {"cover_id": -5}, {"cover_id": "x"}, {}])
def test_only_open_library_cover_ids_are_accepted(client, bad):
    assert client.put(f"/api/books/{odyssey(client)['id']}/cover", json=bad).status_code == 422


def test_renaming_a_book_drops_its_chosen_cover(client):
    book = odyssey(client)
    client.put(f"/api/books/{book['id']}/cover", json={"cover_id": 22})
    r = client.patch(f"/api/books/{book['id']}", json={"title": "Odyssey (Fagles)"}).json()
    assert r["cover_choice"] is None and r["cover_url"] is None


def test_chosen_cover_survives_export_and_import(client):
    book = odyssey(client)
    client.put(f"/api/books/{book['id']}/cover", json={"cover_id": 22})
    exported = client.get("/api/export").json()["books"]
    assert [b["cover_choice"] for b in exported] == [22]
    client.put(f"/api/books/{book['id']}/cover", json={"cover_id": None})
    client.post("/api/import", json=exported)
    assert odyssey(client)["cover_url"] == "https://covers.openlibrary.org/b/id/22-L.jpg"


def test_open_library_down_gives_a_clear_error(client, monkeypatch):
    class Offline:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "AsyncClient", Offline)
    r = client.get(f"/api/books/{odyssey(client)['id']}/covers")
    assert r.status_code == 502 and "Open Library" in r.json()["detail"]


@pytest.mark.sqlite_only
def test_old_database_gets_the_cover_choice_column(tmp_path, monkeypatch):
    db_path = tmp_path / "data" / "shelf.db"
    db_path.parent.mkdir()
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE books (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, "
        "author TEXT NOT NULL, series TEXT NOT NULL, year INTEGER, owned INTEGER NOT NULL "
        "DEFAULT 0, wishlist INTEGER NOT NULL DEFAULT 0, read_state TEXT NOT NULL DEFAULT "
        "'unread', rating INTEGER NOT NULL DEFAULT 0, notes TEXT NOT NULL DEFAULT '', "
        "cover_url TEXT, cover_checked INTEGER NOT NULL DEFAULT 0, custom INTEGER NOT NULL "
        "DEFAULT 0, language TEXT, acquired_at TEXT, updated_at TEXT, "
        "UNIQUE (title, author, series))"
    )
    conn.commit()
    conn.close()
    monkeypatch.setenv("SHELF_DB", str(db_path))
    monkeypatch.setenv("SHELF_LEGACY_DB", str(tmp_path / "none.db"))
    import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        book = c.get("/api/books").json()[0]
        assert book["cover_choice"] is None
        assert c.put(f"/api/books/{book['id']}/cover", json={"cover_id": 7}).status_code == 200


def test_cover_lookup_stores_open_library_page_count(client, open_library, monkeypatch):
    WORKS["docs"][0]["number_of_pages_median"] = 416
    try:
        book = odyssey(client)
        assert book["pages"] is None
        r = client.post(f"/api/books/{book['id']}/cover")
        assert r.json()["pages"] == 416
    finally:
        WORKS["docs"][0].pop("number_of_pages_median")


def test_cover_lookup_keeps_a_page_count_you_typed(client, open_library):
    WORKS["docs"][0]["number_of_pages_median"] = 416
    try:
        book = odyssey(client)
        client.patch(f"/api/books/{book['id']}", json={"pages": 300})
        r = client.post(f"/api/books/{book['id']}/cover")
        assert r.json()["pages"] == 300
    finally:
        WORKS["docs"][0].pop("number_of_pages_median")


def test_editing_other_fields_keeps_chosen_cover(client):
    book = odyssey(client)
    client.put(f"/api/books/{book['id']}/cover", json={"cover_id": 22})
    r = client.patch(
        f"/api/books/{book['id']}",
        json={"title": book["title"], "author": book["author"], "year": 1900},
    ).json()
    assert r["cover_url"].endswith("/22-L.jpg")
    assert r["cover_checked"] is True
    assert r["cover_choice"] == 22


def test_real_rename_still_clears_cover(client):
    book = odyssey(client)
    client.put(f"/api/books/{book['id']}/cover", json={"cover_id": 22})
    r = client.patch(f"/api/books/{book['id']}", json={"title": "The Odyssey (rev.)"}).json()
    assert r["cover_url"] is None
    assert r["cover_checked"] is False


def test_automatic_lookup_never_replaces_a_cover_picked_meanwhile(client, monkeypatch):
    """A cover the user picks while the slow lookup runs must win."""
    book = odyssey(client)

    class PicksDuringLookup:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params=None):
            # The user picks cover 999 while Open Library is still answering.
            import main

            with main.db() as conn:
                conn.execute(
                    "UPDATE books SET cover_url = ?, cover_checked = 1, cover_choice = 999 "
                    "WHERE id = ?",
                    (main.cover_url(999), book["id"]),
                )
            return FakeResponse({"docs": [{"cover_i": 111}]})

    monkeypatch.setattr(httpx, "AsyncClient", PicksDuringLookup)
    result = client.post(f"/api/books/{book['id']}/cover").json()
    assert result["cover_choice"] == 999
    assert result["cover_url"] == "https://covers.openlibrary.org/b/id/999-L.jpg"


def test_covers_are_cached_and_a_rename_asks_again(client, open_library, requested):
    book = odyssey(client)
    url = f"/api/books/{book['id']}/covers"
    first = client.get(url).json()
    calls = len(requested)
    assert client.get(url).json() == first
    assert len(requested) == calls  # second open: no new Open Library calls
    client.patch(f"/api/books/{book['id']}", json={"title": "The Odyssey (Fagles)"})
    client.get(url)
    assert len(requested) > calls  # a renamed book is looked up again


def test_cover_cache_drops_expired_lists_and_stays_small(client, monkeypatch):
    import main

    clock = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(main, "COVER_CACHE_MAX", 3)
    main._cache_editions(("Old", "A"), [])
    clock[0] += main.COVER_CACHE_SECONDS
    main._cache_editions(("B", "A"), [])
    assert ("Old", "A") not in main._edition_cache  # expired lists are dropped
    for title in ("C", "D", "E"):
        main._cache_editions((title, "A"), [])
    assert len(main._edition_cache) == 3
    assert ("B", "A") not in main._edition_cache  # the oldest goes first
    assert ("E", "A") in main._edition_cache
