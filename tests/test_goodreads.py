import csv
import importlib
import io
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import goodreads  # noqa: E402

HEADER = [
    "Book Id", "Title", "Author", "Author l-f", "Additional Authors", "ISBN", "ISBN13",
    "My Rating", "Average Rating", "Publisher", "Binding", "Number of Pages",
    "Year Published", "Original Publication Year", "Date Read", "Date Added",
    "Bookshelves", "Bookshelves with positions", "Exclusive Shelf", "My Review",
    "Spoiler", "Private Notes", "Read Count", "Owned Copies",
]  # fmt: skip


def export(*rows: dict) -> str:
    """A Goodreads 'Export Library' CSV with the given rows."""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=HEADER)
    writer.writeheader()
    for i, row in enumerate(rows, 1):
        writer.writerow(
            {"Book Id": i, "ISBN": '="0140449132"', "My Rating": 0, "Owned Copies": 0} | row
        )
    return "﻿" + out.getvalue()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELF_DB", str(tmp_path / "data" / "shelf.db"))
    monkeypatch.setenv("SHELF_LEGACY_DB", str(tmp_path / "none.db"))
    import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        yield c


def books_by_title(client) -> dict:
    return {b["title"]: b for b in client.get("/api/books").json()}


# ---------------------------------------------------------------- matching


DOSTO, DOSTO_GR = "Fyodor Dostoyevsky", "Fyodor Dostoevsky"
HEMINGWAY = "Ernest Hemingway"


@pytest.mark.parametrize(
    ("ours", "theirs", "author_ours", "author_theirs"),
    [
        ("The Odyssey", "The Odyssey (Penguin Classics)", "Homer", "Homer"),
        ("The Odyssey", "Odyssey", "Homer", "Homer"),
        ("Crime and Punishment", "Crime and Punishment", DOSTO, DOSTO_GR),
        ("Frankenstein", "Frankenstein: The 1818 Text", "Mary Shelley", "M. W. Shelley"),
        ("Frankenstein", "Frankenstein; or, The Modern Prometheus", "Mary Shelley", "Mary Shelley"),
        ("Fiesta: The Sun Also Rises", "The Sun Also Rises", HEMINGWAY, HEMINGWAY),
        ("Madame Bovary", "Madame Bovary", "Gustave Flaubert", "Gustave Flaubert"),
        ("The Brothers Karamazov", "The Brothers Karamasov", DOSTO, DOSTO_GR),
        ("Pride and Prejudice", "Pride & Prejudice", "Jane Austen", "Jane Austen"),
        ("Les Misérables", "Les Miserables", "Victor Hugo", "Victor Hugo"),
    ],
)  # fmt: skip
def test_title_and_author_variants_match(ours, theirs, author_ours, author_theirs):
    shelf = [{"id": 1, "title": ours, "author": author_ours, "owned": False}]
    gr = goodreads.GoodreadsBook(title=theirs, author=author_theirs)
    matches, unmatched = goodreads.match_books([gr], shelf)
    assert list(matches) == [1] and not unmatched


@pytest.mark.parametrize(
    ("ours", "theirs", "author_ours", "author_theirs"),
    [
        ("Emma", "Emma", "Jane Austen", "Emma Donoghue"),  # different author
        ("Persuasion", "Pride and Prejudice", "Jane Austen", "Jane Austen"),
        ("The Idiot", "The Gambler", "Fyodor Dostoyevsky", "Fyodor Dostoevsky"),
        ("Hard Times", "Great Expectations", "Charles Dickens", "Charles Dickens"),
    ],
)
def test_different_books_do_not_match(ours, theirs, author_ours, author_theirs):
    shelf = [{"id": 1, "title": ours, "author": author_ours, "owned": False}]
    gr = goodreads.GoodreadsBook(title=theirs, author=author_theirs)
    matches, unmatched = goodreads.match_books([gr], shelf)
    assert not matches and len(unmatched) == 1


def test_review_html_is_cleaned():
    assert goodreads.clean_review("Loved it.<br/><br/>Tom &amp; <b>Jerry</b>") == (
        "Loved it.\n\nTom & Jerry"
    )


# ---------------------------------------------------------------- API


def test_preview_lists_matches_and_changes_nothing(client):
    csv_text = export(
        {"Title": "The Odyssey (Penguin Classics)", "Author": "Homer",
         "Exclusive Shelf": "read", "My Rating": 5},
        {"Title": "Anna Karenina", "Author": "Leo Tolstoy", "Exclusive Shelf": "to-read"},
        {"Title": "Some Thriller", "Author": "Nobody Inparticular", "Exclusive Shelf": "read"},
    )  # fmt: skip
    before = client.get("/api/books").json()
    r = client.post("/api/goodreads/preview", json={"csv": csv_text})
    assert r.status_code == 200
    data = r.json()
    assert data["total"] == 3
    changes = {m["title"]: m["changes"] for m in data["matched"]}
    assert changes == {
        "The Odyssey": ["Mark as read", "Rate 5 ★"],
        "Anna Karenina": ["Add to wishlist"],
    }
    assert [u["title"] for u in data["unmatched"]] == ["Some Thriller"]
    assert client.get("/api/books").json() == before


def test_apply_updates_only_the_ticked_books(client):
    csv_text = export(
        {"Title": "The Odyssey", "Author": "Homer", "Exclusive Shelf": "read", "My Rating": 4,
         "Owned Copies": 1, "My Review": "Wine-dark.<br/>Great."},
        {"Title": "Anna Karenina", "Author": "Leo Tolstoy", "Exclusive Shelf": "currently-reading"},
    )  # fmt: skip
    ids = {m["title"]: m["book_id"] for m in client.post(
        "/api/goodreads/preview", json={"csv": csv_text}).json()["matched"]}  # fmt: skip
    r = client.post(
        "/api/goodreads/apply", json={"csv": csv_text, "book_ids": [ids["The Odyssey"]]}
    )
    assert r.json() == {"updated": 1}
    books = books_by_title(client)
    odyssey = books["The Odyssey"]
    assert (odyssey["read_state"], odyssey["rating"], odyssey["owned"]) == ("read", 4, True)
    assert odyssey["acquired_at"] and odyssey["notes"] == "Wine-dark.\nGreat."
    assert books["Anna Karenina"]["read_state"] == "unread"  # not ticked


def test_apply_never_lowers_existing_state(client):
    book = books_by_title(client)["The Odyssey"]
    client.patch(
        f"/api/books/{book['id']}",
        json={"read_state": "read", "rating": 4.75, "notes": "Mine", "owned": True},
    )
    csv_text = export(
        {"Title": "The Odyssey", "Author": "Homer", "Exclusive Shelf": "to-read",
         "My Rating": 2, "My Review": "Theirs"},
    )  # fmt: skip
    preview = client.post("/api/goodreads/preview", json={"csv": csv_text}).json()
    assert preview["matched"][0]["changes"] == []
    client.post("/api/goodreads/apply", json={"csv": csv_text, "book_ids": [book["id"]]})
    after = books_by_title(client)["The Odyssey"]
    assert (after["read_state"], after["rating"], after["notes"], after["wishlist"]) == (
        "read", 4.75, "Mine", False,
    )  # fmt: skip


def test_reading_on_goodreads_does_not_undo_read(client):
    book = books_by_title(client)["The Odyssey"]
    client.patch(f"/api/books/{book['id']}", json={"read_state": "read"})
    csv_text = export(
        {"Title": "The Odyssey", "Author": "Homer", "Exclusive Shelf": "currently-reading"}
    )
    assert (
        client.post("/api/goodreads/preview", json={"csv": csv_text}).json()["matched"][0][
            "changes"
        ]
        == []
    )


def test_two_goodreads_editions_merge_into_one_book(client):
    csv_text = export(
        {"Title": "The Odyssey", "Author": "Homer", "Exclusive Shelf": "to-read"},
        {"Title": "Odyssey (Penguin Classics)", "Author": "Homer", "Exclusive Shelf": "read",
         "My Rating": 3},
    )  # fmt: skip
    matched = client.post("/api/goodreads/preview", json={"csv": csv_text}).json()["matched"]
    assert len(matched) == 1
    assert matched[0]["changes"] == ["Mark as read", "Rate 3 ★"]


def test_apply_makes_a_backup_first(client, tmp_path):
    csv_text = export({"Title": "The Odyssey", "Author": "Homer", "Exclusive Shelf": "read"})
    book_id = books_by_title(client)["The Odyssey"]["id"]
    client.post("/api/goodreads/apply", json={"csv": csv_text, "book_ids": [book_id]})
    assert list((tmp_path / "data" / "backups").glob("shelf-*-before-goodreads.db"))


@pytest.mark.parametrize("text", ["", "just some text", "name,score\nx,1\n"])
def test_files_that_are_not_goodreads_exports_are_rejected(client, text):
    r = client.post("/api/goodreads/preview", json={"csv": text})
    assert r.status_code == 422
    assert "Goodreads" in r.json()["detail"]


def test_goodreads_book_is_a_validated_pydantic_model():
    from pydantic import BaseModel, ValidationError

    assert issubclass(goodreads.GoodreadsBook, BaseModel)
    book = goodreads.GoodreadsBook(title="Emma", author="Jane Austen", rating="4")
    assert book.rating == 4 and book.shelf == "" and book.owned is False
    with pytest.raises(ValidationError):
        goodreads.GoodreadsBook(title="Emma")
