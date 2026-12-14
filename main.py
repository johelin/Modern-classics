"""Shelf — a personal tracker for Penguin Random House classics.

Runs a small FastAPI app backed by SQLite. Book state (owned, wishlist,
read, rating, notes) is stored in /data/shelf.db. docker-compose.yml mounts
the project's data/ folder there, so the shelf lives on the host and no Docker
command can delete it. Daily backups go to data/backups.
"""

from __future__ import annotations

import asyncio
import csv
import os
import re
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

import goodreads
from books_seed import SEED_BOOKS

BASE_DIR = Path(__file__).parent
DB_PATH = Path(os.environ.get("SHELF_DB", BASE_DIR / "data" / "shelf.db"))
# "key" must be requested too, or Open Library leaves the editions list empty.
COVER_FIELDS = "key,cover_i,editions,editions.cover_i,number_of_pages_median"
OPEN_LIBRARY = "https://openlibrary.org"
OL_HEADERS = {"User-Agent": "shelf-local/1.0"}
BACKUP_DIR = DB_PATH.parent / "backups"
KEEP_BACKUPS = 14  # per kind: daily, and before-import
BACKUP_CHECK_SECONDS = 3600
# Where the shelf lived before it moved to the data/ folder (the old Docker
# volume, mounted read-only). Copied over once if the new database is missing.
LEGACY_DB = Path(os.environ.get("SHELF_LEGACY_DB", "/legacy/shelf.db"))
SERIES = ("Penguin Classics", "Penguin Modern Classics", "Vintage Classics")

Series = Literal["Penguin Classics", "Penguin Modern Classics", "Vintage Classics"]
ReadState = Literal["unread", "reading", "read"]
Language = Literal["sv", "en"]


# ---------------------------------------------------------------- database


@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _copy_db(src: Path, dest: Path) -> None:
    """Copy a SQLite database consistently, writing to a temp file first."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.unlink(missing_ok=True)
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    target = sqlite3.connect(tmp)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()
    tmp.replace(dest)


def migrate_legacy_db() -> bool:
    """Bring the shelf over from the old Docker volume, once, if needed."""
    if DB_PATH.exists() or not LEGACY_DB.exists():
        return False
    _copy_db(LEGACY_DB, DB_PATH)
    return True


def backup_db(kind: str = "daily") -> Path | None:
    """Save a copy of the shelf in BACKUP_DIR and prune old copies.

    "daily" makes at most one copy per day (shelf-YYYY-MM-DD.db); any other
    kind is timestamped (shelf-YYYY-MM-DDTHHMMSS-<kind>.db). The newest
    KEEP_BACKUPS of each kind are kept.
    """
    if not DB_PATH.exists():
        return None
    stamp = datetime.now(UTC)
    if kind == "daily":
        dest = BACKUP_DIR / f"shelf-{stamp:%Y-%m-%d}.db"
        pattern = "shelf-????-??-??.db"
        if dest.exists():
            return dest
    else:
        dest = BACKUP_DIR / f"shelf-{stamp:%Y-%m-%dT%H%M%S}-{kind}.db"
        pattern = f"shelf-*-{kind}.db"
    _copy_db(DB_PATH, dest)
    for old in sorted(BACKUP_DIR.glob(pattern))[:-KEEP_BACKUPS]:
        old.unlink(missing_ok=True)
    return dest


async def backup_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(backup_db)
        except (OSError, sqlite3.Error) as err:
            print(f"shelf: daily backup failed: {err}", flush=True)
        await asyncio.sleep(BACKUP_CHECK_SECONDS)


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS books (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                title         TEXT NOT NULL,
                author        TEXT NOT NULL,
                series        TEXT NOT NULL,
                year          INTEGER,
                owned         INTEGER NOT NULL DEFAULT 0,
                wishlist      INTEGER NOT NULL DEFAULT 0,
                read_state    TEXT NOT NULL DEFAULT 'unread',
                rating        INTEGER NOT NULL DEFAULT 0,
                notes         TEXT NOT NULL DEFAULT '',
                cover_url     TEXT,
                cover_checked INTEGER NOT NULL DEFAULT 0,
                custom        INTEGER NOT NULL DEFAULT 0,
                language      TEXT,
                pages         INTEGER,
                pages_checked INTEGER NOT NULL DEFAULT 0,
                cover_choice  INTEGER,
                acquired_at   TEXT,
                updated_at    TEXT,
                UNIQUE (title, author, series)
            )
            """
        )
        # Databases created before these columns existed need them added.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(books)")}
        for column, kind in (
            ("language", "TEXT"),
            ("pages", "INTEGER"),
            ("pages_checked", "INTEGER NOT NULL DEFAULT 0"),
            ("cover_choice", "INTEGER"),
        ):
            if column not in columns:
                conn.execute(f"ALTER TABLE books ADD COLUMN {column} {kind}")
        # Original keys of starter books the user removed or renamed, so the
        # seed merge below does not bring them back.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS seed_skip (
                title  TEXT NOT NULL,
                author TEXT NOT NULL,
                series TEXT NOT NULL,
                PRIMARY KEY (title, author, series)
            )
            """
        )
        # Merge the seed list in: new seed titles appear, existing state is kept.
        conn.executemany(
            "INSERT OR IGNORE INTO books (title, author, series, year, updated_at) "
            "SELECT ?, ?, ?, ?, ? WHERE NOT EXISTS ("
            "SELECT 1 FROM seed_skip WHERE title = ? AND author = ? AND series = ?)",
            [(b[0], b[1], b[2], b[3], now(), b[0], b[1], b[2]) for b in SEED_BOOKS],
        )


def row_to_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    # The rating column has INTEGER affinity, so SQLite stores 4.25 as REAL
    # and 4.0 as 4; both come back as plain numbers.
    for key in ("owned", "wishlist", "cover_checked", "pages_checked", "custom"):
        d[key] = bool(d[key])
    return d


def get_book(conn: sqlite3.Connection, book_id: int) -> dict:
    row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Book not found")
    return row_to_dict(row)


def remember_seed_removed(conn: sqlite3.Connection, book: dict) -> None:
    """Record a starter book's original key so init_db does not re-add it."""
    conn.execute(
        "INSERT OR IGNORE INTO seed_skip (title, author, series) VALUES (?, ?, ?)",
        (book["title"], book["author"], book["series"]),
    )


# ---------------------------------------------------------------- models


# Earliest seed year is -1200 (BC); nothing can be published after this year.
YEAR_MIN = -5000


def _year_max() -> int:
    return datetime.now().year


def _check_year(value):
    if value is not None and not YEAR_MIN <= value <= _year_max():
        raise ValueError(f"year must be between {YEAR_MIN} and {_year_max()}")
    return value


def _strip(value):
    return value.strip() if isinstance(value, str) else value


class BookIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    author: str = Field(min_length=1, max_length=200)
    series: Series
    year: int | None = None

    # Strip before the length checks so whitespace-only values are rejected.
    _strip_text = field_validator("title", "author", mode="before")(_strip)
    _check_year = field_validator("year")(_check_year)


NULLABLE_FIELDS = {"year", "language", "pages", "acquired_at"}


class BookPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    author: str | None = Field(default=None, min_length=1, max_length=200)
    series: Series | None = None
    year: int | None = None
    owned: bool | None = None
    wishlist: bool | None = None
    read_state: ReadState | None = None
    # Quarter stars: 0 (not rated) to 5 in steps of 0.25, e.g. 4.25.
    rating: float | None = Field(default=None, ge=0, le=5, multiple_of=0.25)
    notes: str | None = Field(default=None, max_length=10_000)
    language: Language | None = None  # explicit null clears the tag
    pages: int | None = Field(default=None, gt=0, le=100_000)  # null clears it
    # Only sent by Undo, to restore the original "Since" date.
    acquired_at: str | None = Field(default=None, max_length=64)

    _strip_text = field_validator("title", "author", mode="before")(_strip)
    _check_year = field_validator("year")(_check_year)


class ImportItem(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    author: str = Field(min_length=1, max_length=200)
    series: Series
    year: int | None = None
    owned: bool = False
    wishlist: bool = False
    read_state: ReadState = "unread"
    rating: float = Field(default=0, ge=0, le=5, multiple_of=0.25)
    notes: str = ""
    language: Language | None = None
    pages: int | None = Field(default=None, gt=0, le=100_000)
    cover_choice: int | None = Field(default=None, gt=0)
    acquired_at: str | None = None

    # Same rule as BookIn: blank titles/authors are rejected, not imported.
    _strip_text = field_validator("title", "author", mode="before")(_strip)
    _check_year = field_validator("year")(_check_year)


# ---------------------------------------------------------------- app


@asynccontextmanager
async def lifespan(_: FastAPI):
    migrate_legacy_db()
    backup_db()  # before init_db changes anything
    init_db()
    task = asyncio.create_task(backup_loop())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="Shelf", lifespan=lifespan)


@app.get("/api/books")
def list_books() -> list[dict]:
    with db() as conn:
        rows = conn.execute("SELECT * FROM books ORDER BY author, title").fetchall()
        return [row_to_dict(r) for r in rows]


MIN_LOOKUP_CHARS = 2
MAX_LOOKUP_RESULTS = 5


@app.get("/api/books/lookup")
async def lookup_books(q: str = Query(min_length=MIN_LOOKUP_CHARS, max_length=500)) -> dict:
    """Books already on the shelf, and Open Library suggestions, matching a search.

    Used by the Add form so a book is not added twice. If Open Library cannot
    be reached, the shelf matches are still returned.
    """
    words = goodreads.norm(q).split()
    wanted_keys = goodreads.title_keys(q)
    with db() as conn:
        rows = conn.execute("SELECT id, title, author, series FROM books ORDER BY author, title")
        local = [
            dict(r)
            for r in rows
            if all(w in goodreads.norm(f"{r['title']} {r['author']}") for w in words)
            or goodreads.title_score(wanted_keys, goodreads.title_keys(r["title"]))
        ][:MAX_LOOKUP_RESULTS]

    suggestions: list[dict] = []
    open_library_ok = True
    try:
        async with httpx.AsyncClient(timeout=8, headers=OL_HEADERS) as client:
            r = await client.get(
                f"{OPEN_LIBRARY}/search.json",
                params={
                    "q": q,
                    "limit": MAX_LOOKUP_RESULTS,
                    "fields": "key,title,author_name,first_publish_year",
                },
            )
            r.raise_for_status()
            for doc in r.json().get("docs", []):
                authors = doc.get("author_name") or []
                if not doc.get("title") or not authors:
                    continue
                year = doc.get("first_publish_year")
                suggestions.append(
                    {
                        "title": str(doc["title"]),
                        "author": str(authors[0]),
                        "year": year if isinstance(year, int) else None,
                    }
                )
    except (httpx.HTTPError, ValueError, AttributeError):
        open_library_ok = False
    return {"local": local, "open_library": suggestions, "open_library_ok": open_library_ok}


@app.post("/api/books", status_code=201)
def add_book(book: BookIn) -> dict:
    with db() as conn:
        # The UNIQUE key is case-sensitive; "the odyssey" must not slip past it.
        same = conn.execute(
            "SELECT 1 FROM books WHERE lower(title) = lower(?) AND lower(author) = lower(?) "
            "AND series = ?",
            (book.title, book.author, book.series),
        ).fetchone()
        if same:
            raise HTTPException(409, "That book is already on the list")
        try:
            cur = conn.execute(
                "INSERT INTO books (title, author, series, year, custom, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?)",
                (book.title.strip(), book.author.strip(), book.series, book.year, now()),
            )
        except sqlite3.IntegrityError as err:
            raise HTTPException(409, "That book is already on the list") from err
        return get_book(conn, cur.lastrowid)


@app.patch("/api/books/{book_id}")
def update_book(book_id: int, patch: BookPatch) -> dict:
    changes = patch.model_dump(exclude_unset=True)
    # year and language may be cleared; every other field is NOT NULL.
    nulls = [k for k, v in changes.items() if v is None and k not in NULLABLE_FIELDS]
    if nulls:
        raise HTTPException(422, f"Fields cannot be null: {', '.join(nulls)}")
    with db() as conn:
        current = get_book(conn, book_id)
        if not changes:
            return current
        if not current["custom"] and any(
            k in changes and changes[k] != current[k] for k in ("title", "author", "series")
        ):
            remember_seed_removed(conn, current)
        if changes.get("owned") and not current["owned"]:
            if "acquired_at" not in changes:  # Undo supplies the original date
                changes["acquired_at"] = now()
            changes["wishlist"] = False  # owning it takes it off the wishlist
        if changes.get("owned") is False:
            changes["acquired_at"] = None
        if "title" in changes or "author" in changes:
            changes["cover_checked"] = False
            changes["cover_url"] = None
            changes["cover_choice"] = None
            # A renamed book may be a different work: look its page count up
            # again, unless one is already set (typed values are never replaced).
            if current["pages"] is None and "pages" not in changes:
                changes["pages_checked"] = False
        if "pages" in changes:
            # Typed or cleared by hand: never fill it in automatically again.
            changes["pages_checked"] = True
        changes["updated_at"] = now()
        cols = ", ".join(f"{k} = ?" for k in changes)
        try:
            conn.execute(f"UPDATE books SET {cols} WHERE id = ?", (*changes.values(), book_id))
        except sqlite3.IntegrityError as err:
            raise HTTPException(
                409, "Another book already has that title, author and series"
            ) from err
        return get_book(conn, book_id)


@app.delete("/api/books/{book_id}", status_code=204, response_class=Response)
def delete_book(book_id: int):
    with db() as conn:
        book = get_book(conn, book_id)
        if not book["custom"]:
            remember_seed_removed(conn, book)
        conn.execute("DELETE FROM books WHERE id = ?", (book_id,))


@app.post("/api/books/{book_id}/cover")
async def lookup_cover(book_id: int) -> dict:
    """Find a cover image on Open Library once, then cache the result."""
    with db() as conn:
        book = get_book(conn, book_id)
    if book["cover_checked"]:
        return book

    # Prefer an edition from the series' own publisher, so the cover looks
    # like the book on the shelf; fall back to the work's main cover.
    publisher = "Vintage" if book["series"] == "Vintage Classics" else "Penguin"
    title = book["title"].replace('"', "")
    author = book["author"].replace('"', "")
    cover_id = None
    pages = None
    try:
        headers = {"User-Agent": "shelf-local/1.0"}
        async with httpx.AsyncClient(timeout=8, headers=headers) as client:
            for query in (
                f'title:"{title}" author:"{author}" publisher:{publisher}',
                f'title:"{title}" author:"{author}"',
            ):
                r = await client.get(
                    "https://openlibrary.org/search.json",
                    params={"q": query, "limit": 1, "fields": COVER_FIELDS},
                )
                r.raise_for_status()
                docs = r.json().get("docs", [])
                if not docs:
                    continue
                if pages is None:
                    pages = page_count_of(docs[0])
                editions = docs[0].get("editions", {}).get("docs", [])
                if "publisher:" in query and editions and editions[0].get("cover_i"):
                    cover_id = editions[0]["cover_i"]
                else:
                    cover_id = docs[0].get("cover_i")
                if cover_id:
                    break
        cover_url = f"https://covers.openlibrary.org/b/id/{cover_id}-L.jpg" if cover_id else None
    except (httpx.HTTPError, ValueError):
        # Network trouble: leave unchecked so it is retried next visit.
        return book

    with db() as conn:
        conn.execute(
            "UPDATE books SET cover_url = ?, cover_checked = 1, "
            "pages = COALESCE(pages, ?), "  # never overwrite a typed value
            "pages_checked = CASE WHEN ? IS NULL THEN pages_checked ELSE 1 END "
            "WHERE id = ?",
            (cover_url, pages, pages, book_id),
        )
        return get_book(conn, book_id)


def page_count_of(doc: dict) -> int | None:
    median = doc.get("number_of_pages_median")
    return median if isinstance(median, int) and 0 < median <= 100_000 else None


@app.post("/api/books/{book_id}/pages")
async def lookup_pages(book_id: int) -> dict:
    """Fill in a missing page count from Open Library, once per book.

    Separate from the cover lookup, so books whose cover was found before page
    counts existed get one too. A page count typed by the user is never
    replaced, and a book Open Library has no count for is not asked about again.
    """
    with db() as conn:
        book = get_book(conn, book_id)
    if book["pages_checked"] or book["pages"] is not None:
        return book

    title = book["title"].replace('"', "")
    author = book["author"].replace('"', "")
    pages = None
    try:
        async with httpx.AsyncClient(timeout=8, headers=OL_HEADERS) as client:
            r = await client.get(
                f"{OPEN_LIBRARY}/search.json",
                params={
                    "q": f'title:"{title}" author:"{author}"',
                    "limit": 1,
                    "fields": "key,number_of_pages_median",
                },
            )
            r.raise_for_status()
            docs = r.json().get("docs", [])
            if docs:
                pages = page_count_of(docs[0])
    except (httpx.HTTPError, ValueError, AttributeError):
        # Network trouble: leave unchecked so it is retried next visit.
        return book

    with db() as conn:
        conn.execute(
            "UPDATE books SET pages = COALESCE(pages, ?), pages_checked = 1 WHERE id = ?",
            (pages, book_id),
        )
        return get_book(conn, book_id)


# ---------------------------------------------------------------- cover picker

WORK_FIELDS = "key,title,author_name,edition_count"
MAX_COVER_WORKS = 3


def cover_url(cover_id: int, size: str = "L") -> str:
    return f"https://covers.openlibrary.org/b/id/{cover_id}-{size}.jpg"


def cover_id_of(url: str | None) -> int | None:
    m = re.search(r"/b/id/(\d+)-", url or "")
    return int(m.group(1)) if m else None


class CoverChoice(BaseModel):
    cover_id: int | None = Field(gt=0)  # null goes back to the automatic cover


@app.get("/api/books/{book_id}/covers")
async def list_covers(book_id: int) -> dict:
    """Every edition cover Open Library has for this book, own series first."""
    with db() as conn:
        book = get_book(conn, book_id)
        others = [
            r["title"]
            for r in conn.execute(
                "SELECT title, author FROM books WHERE id != ?", (book_id,)
            ).fetchall()
            if goodreads.same_author(r["author"], book["author"])
        ]
    publisher = "vintage" if book["series"] == "Vintage Classics" else "penguin"
    own_keys = goodreads.title_keys(book["title"])
    # Open Library sometimes files one book's editions under another by the
    # same author (Fagles' Iliad under the Odyssey): skip those.
    other_keys = [goodreads.title_keys(t) for t in others]

    def other_book(edition_title: str) -> bool:
        keys = goodreads.title_keys(edition_title)
        return not goodreads.title_score(own_keys, keys) and any(
            goodreads.title_score(k, keys) for k in other_keys
        )

    title = book["title"].replace('"', "")
    author = book["author"].replace('"', "")
    try:
        async with httpx.AsyncClient(timeout=20, headers=OL_HEADERS) as client:
            # A plain search ranks the main work first, even when Open Library
            # files it under the original title (Ὀδύσσεια, L'étranger). Other
            # results with the same title and author add more English editions.
            r = await client.get(
                f"{OPEN_LIBRARY}/search.json",
                params={"q": f"{title} {author}", "limit": 10, "fields": WORK_FIELDS},
            )
            r.raise_for_status()
            docs = r.json().get("docs", [])
            same = [
                d
                for d in docs[1:]
                if goodreads.title_score(own_keys, goodreads.title_keys(d.get("title") or ""))
                and any(
                    goodreads.same_author(book["author"], a) for a in d.get("author_name") or []
                )
            ]
            entries = []
            for work in (docs[:1] + same)[:MAX_COVER_WORKS]:
                r = await client.get(
                    f"{OPEN_LIBRARY}{work['key']}/editions.json", params={"limit": 1000}
                )
                r.raise_for_status()
                entries += r.json().get("entries", [])
    except (httpx.HTTPError, ValueError, KeyError) as err:
        raise HTTPException(502, "Couldn't reach Open Library. Try again in a moment.") from err

    covers, seen = [], set()
    for edition in entries:
        ids = [i for i in edition.get("covers") or [] if isinstance(i, int) and i > 0]
        if not ids or ids[0] in seen or other_book(str(edition.get("title") or "")):
            continue
        seen.add(ids[0])
        publishers = [p for p in edition.get("publishers") or [] if isinstance(p, str)]
        own = [p for p in publishers if publisher in p.lower()]
        year = re.search(r"\b(1[5-9]|20)\d\d\b", str(edition.get("publish_date") or ""))
        covers.append(
            {
                "cover_id": ids[0],
                "publisher": (own or publishers or [""])[0],
                "year": int(year.group()) if year else None,
                "series_edition": bool(own),
            }
        )
    covers.sort(key=lambda c: (not c["series_edition"], -(c["year"] or 0)))
    current = cover_id_of(book["cover_url"])
    if current and current not in seen:
        covers.insert(
            0, {"cover_id": current, "publisher": "", "year": None, "series_edition": False}
        )
    return {"current": current, "chosen": book["cover_choice"], "covers": covers}


@app.put("/api/books/{book_id}/cover")
def choose_cover(book_id: int, choice: CoverChoice) -> dict:
    """Use the cover the user picked, or (null) go back to the automatic one."""
    with db() as conn:
        get_book(conn, book_id)
        if choice.cover_id:
            values = (cover_url(choice.cover_id), 1, choice.cover_id)
        else:
            values = (None, 0, None)  # unchecked: the automatic lookup runs again
        conn.execute(
            "UPDATE books SET cover_url = ?, cover_checked = ?, cover_choice = ?, updated_at = ? "
            "WHERE id = ?",
            (*values, now(), book_id),
        )
        return get_book(conn, book_id)


@app.get("/api/export")
def export_books() -> dict:
    with db() as conn:
        rows = conn.execute(
            "SELECT title, author, series, year, owned, wishlist, read_state, rating, "
            "notes, language, pages, cover_choice, acquired_at FROM books "
            "WHERE owned = 1 OR wishlist = 1 OR rating > 0 OR read_state != 'unread' "
            "OR notes != '' OR language IS NOT NULL OR pages IS NOT NULL "
            "OR cover_choice IS NOT NULL OR custom = 1"
        ).fetchall()
    return {
        "exported_at": now(),
        "books": [
            {**dict(r), "owned": bool(r["owned"]), "wishlist": bool(r["wishlist"])} for r in rows
        ],
    }


@app.post("/api/import")
def import_books(items: list[ImportItem]) -> dict:
    backup_db("before-import")  # an import overwrites state, so keep a way back
    imported = 0
    with db() as conn:
        for it in items:
            conn.execute(
                "INSERT INTO books (title, author, series, year, custom, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT (title, author, series) DO NOTHING",
                (it.title, it.author, it.series, it.year, now()),
            )
            conn.execute(
                "UPDATE books SET owned = ?, wishlist = ?, read_state = ?, rating = ?, "
                "notes = ?, language = ?, pages = COALESCE(?, pages), acquired_at = ?, "
                "updated_at = ? "
                "WHERE title = ? AND author = ? AND series = ?",
                (
                    it.owned,
                    it.wishlist,
                    it.read_state,
                    it.rating,
                    it.notes,
                    it.language,
                    it.pages,
                    it.acquired_at,
                    now(),
                    it.title,
                    it.author,
                    it.series,
                ),
            )
            if it.cover_choice:  # older backups have none: keep the current cover then
                conn.execute(
                    "UPDATE books SET cover_url = ?, cover_checked = 1, cover_choice = ? "
                    "WHERE title = ? AND author = ? AND series = ?",
                    (cover_url(it.cover_choice), it.cover_choice, it.title, it.author, it.series),
                )
            imported += 1
    return {"imported": imported}


# ---------------------------------------------------------------- goodreads

MAX_CSV_CHARS = 20_000_000


class GoodreadsCSV(BaseModel):
    csv: str = Field(max_length=MAX_CSV_CHARS)


class GoodreadsApply(GoodreadsCSV):
    book_ids: list[int]


def _goodreads_plan(text: str) -> tuple[list[dict], list[goodreads.GoodreadsBook], int]:
    try:
        gr_books = goodreads.parse_csv(text)
    except (goodreads.NotGoodreadsCSV, csv.Error) as err:
        raise HTTPException(422, str(err)) from err
    with db() as conn:
        shelf = [row_to_dict(r) for r in conn.execute("SELECT * FROM books")]
    matches, unmatched = goodreads.match_books(gr_books, shelf)
    plan = []
    for match in matches.values():
        gr = match.merged
        changes, said = goodreads.plan_changes(match.book, gr)
        plan.append(
            {
                "book": match.book,
                "goodreads": {"title": gr.title, "author": gr.author, "shelf": gr.shelf},
                "changes": changes,
                "summary": said,
            }
        )
    plan.sort(key=lambda p: (not p["changes"], p["book"]["author"], p["book"]["title"]))
    return plan, unmatched, len(gr_books)


@app.post("/api/goodreads/preview")
def goodreads_preview(body: GoodreadsCSV) -> dict:
    """What a Goodreads export would change. Changes nothing."""
    plan, unmatched, total = _goodreads_plan(body.csv)
    return {
        "total": total,
        "matched": [
            {
                "book_id": p["book"]["id"],
                "title": p["book"]["title"],
                "author": p["book"]["author"],
                "series": p["book"]["series"],
                "goodreads_title": p["goodreads"]["title"],
                "shelf": p["goodreads"]["shelf"],
                "changes": p["summary"],
            }
            for p in plan
        ],
        "unmatched": [
            {"title": u.title, "author": u.author, "shelf": u.shelf}
            for u in sorted(unmatched, key=lambda u: (u.author, u.title))
        ],
    }


@app.post("/api/goodreads/apply")
def goodreads_apply(body: GoodreadsApply) -> dict:
    """Apply the previewed changes to the books the user ticked."""
    plan, _, _ = _goodreads_plan(body.csv)
    chosen = set(body.book_ids)
    todo = [p for p in plan if p["book"]["id"] in chosen and p["changes"]]
    if not todo:
        return {"updated": 0}
    backup_db("before-goodreads")  # a way back if the import was not what you wanted
    with db() as conn:
        for p in todo:
            changes = dict(p["changes"])
            if changes.get("owned"):
                changes["acquired_at"] = now()
                changes["wishlist"] = False
            changes["updated_at"] = now()
            cols = ", ".join(f"{k} = ?" for k in changes)
            conn.execute(
                f"UPDATE books SET {cols} WHERE id = ?", (*changes.values(), p["book"]["id"])
            )
    return {"updated": len(todo)}


app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "index.html")
