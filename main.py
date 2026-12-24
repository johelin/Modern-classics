"""Shelf — a personal tracker for Penguin Random House classics.

Runs a small FastAPI app backed by SQLite, or by Postgres when DATABASE_URL is
set. Book state (owned, wishlist, read, rating, notes) is stored in
/data/shelf.db. docker-compose.yml mounts the project's data/ folder there, so
the shelf lives on the host and no Docker command can delete it. Daily backups
go to data/backups, as SQLite files, with either database.

With Postgres, the first start copies the shelf from /data/shelf.db into the
empty database once; the SQLite file is only read, never changed.
"""

from __future__ import annotations

import asyncio
import contextvars
import csv
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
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
# postgresql://user:password@host:5432/dbname: use Postgres instead of SQLite.
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
POSTGRES = DATABASE_URL.startswith(("postgres://", "postgresql://"))
IntegrityError = (sqlite3.IntegrityError, psycopg.IntegrityError)
DatabaseError = (sqlite3.Error, psycopg.Error)
# The same order as SQLite's byte-wise sort, whatever Postgres's locale is.
# Left in the data folder once the shelf has moved into Postgres. From then on
# data/shelf.db is out of date, so it must not be copied into Postgres again.
MOVED_MARKER = DB_PATH.parent / "moved-to-postgres.txt"
BY_AUTHOR_TITLE = 'author COLLATE "C", title COLLATE "C"' if POSTGRES else "author, title"
SERIES = ("Penguin Classics", "Penguin Modern Classics", "Vintage Classics")

Series = Literal["Penguin Classics", "Penguin Modern Classics", "Vintage Classics"]
ReadState = Literal["unread", "reading", "read"]
Language = Literal["sv", "en"]


# ---------------------------------------------------------------- database


class PostgresConnection:
    """Lets the app's SQLite-style SQL (? placeholders, 0/1 flags) run on Postgres."""

    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    @staticmethod
    def _sql(sql: str) -> str:
        return sql.replace("?", "%s")

    @staticmethod
    def _params(params) -> tuple:
        # Flags are INTEGER columns, as in SQLite: store True/False as 1/0.
        return tuple(int(p) if isinstance(p, bool) else p for p in params)

    def execute(self, sql: str, params=()):
        cur = self.conn.cursor()
        cur.execute(self._sql(sql), self._params(params))
        return cur

    def executemany(self, sql: str, seq) -> None:
        with self.conn.cursor() as cur:
            cur.executemany(self._sql(sql), [self._params(p) for p in seq])


def pg_connect() -> psycopg.Connection:
    # Client-side binding, like SQLite: "? IS NULL" needs no type for the value.
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, cursor_factory=psycopg.ClientCursor)


# Set per request: the SQLite file of the guest making it (None for the owner).
GUEST_DB: contextvars.ContextVar[Path | None] = contextvars.ContextVar("guest_db", default=None)


@contextmanager
def db():
    guest = GUEST_DB.get()
    if POSTGRES and guest is None:
        with pg_connect() as conn:  # commits on success, rolls back on an error
            yield PostgresConnection(conn)
        return
    conn = sqlite3.connect(guest or DB_PATH)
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


COLUMNS = (
    "id",
    "title",
    "author",
    "series",
    "year",
    "owned",
    "wishlist",
    "read_state",
    "rating",
    "notes",
    "cover_url",
    "cover_checked",
    "custom",
    "language",
    "pages",
    "pages_checked",
    "cover_choice",
    "acquired_at",
    "updated_at",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    id            {id},
    title         TEXT NOT NULL,
    author        TEXT NOT NULL,
    series        TEXT NOT NULL,
    year          INTEGER,
    owned         INTEGER NOT NULL DEFAULT 0,
    wishlist      INTEGER NOT NULL DEFAULT 0,
    read_state    TEXT NOT NULL DEFAULT 'unread',
    rating        {rating} NOT NULL DEFAULT 0,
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
# SQLite's INTEGER column keeps 4.25 as a real number; Postgres needs a real type.
SQLITE_SCHEMA = SCHEMA.format(id="INTEGER PRIMARY KEY AUTOINCREMENT", rating="INTEGER")
POSTGRES_SCHEMA = SCHEMA.format(
    id="INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY", rating="DOUBLE PRECISION"
)
# Original keys of starter books the user removed or renamed, so the seed merge
# does not bring them back.
SEED_SKIP_SCHEMA = """
CREATE TABLE IF NOT EXISTS seed_skip (
    title  TEXT NOT NULL,
    author TEXT NOT NULL,
    series TEXT NOT NULL,
    PRIMARY KEY (title, author, series)
)
"""
# Books removed or renamed away, kept so a phone syncing with Shelf learns of
# the removal instead of the book coming back on the next sync.
SYNC_DELETIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_deletions (
    title      TEXT NOT NULL,
    author     TEXT NOT NULL,
    series     TEXT NOT NULL,
    deleted_at TEXT NOT NULL,
    PRIMARY KEY (title, author, series)
)
"""


def _pg_has_shelf(conn) -> bool:
    return conn.execute("SELECT to_regclass('books') AS t").fetchone()["t"] is not None


def _pg_to_sqlite(dest: Path) -> bool:
    """Write the Postgres shelf to a new SQLite file (a backup), via a temp file."""
    with db() as conn:
        if not _pg_has_shelf(conn):
            return False
        books = conn.execute(f"SELECT {', '.join(COLUMNS)} FROM books ORDER BY id").fetchall()
        skips = conn.execute("SELECT title, author, series FROM seed_skip").fetchall()
        deletions = conn.execute(
            "SELECT title, author, series, deleted_at FROM sync_deletions"
        ).fetchall()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.unlink(missing_ok=True)
    target = sqlite3.connect(tmp)
    try:
        target.execute(SQLITE_SCHEMA)
        target.execute(SEED_SKIP_SCHEMA)
        target.execute(SYNC_DELETIONS_SCHEMA)
        marks = ", ".join("?" * len(COLUMNS))
        target.executemany(
            f"INSERT INTO books ({', '.join(COLUMNS)}) VALUES ({marks})",
            [tuple(b[c] for c in COLUMNS) for b in books],
        )
        target.executemany(
            "INSERT INTO seed_skip (title, author, series) VALUES (?, ?, ?)",
            [(s["title"], s["author"], s["series"]) for s in skips],
        )
        target.executemany(
            "INSERT INTO sync_deletions (title, author, series, deleted_at) VALUES (?, ?, ?, ?)",
            [(d["title"], d["author"], d["series"], d["deleted_at"]) for d in deletions],
        )
        target.commit()
    finally:
        target.close()
    tmp.replace(dest)
    return True


def backup_db(kind: str = "daily") -> Path | None:
    """Save a copy of the shelf in BACKUP_DIR and prune old copies.

    "daily" makes at most one copy per day (shelf-YYYY-MM-DD.db); any other
    kind is timestamped (shelf-YYYY-MM-DDTHHMMSS-<kind>.db). The newest
    KEEP_BACKUPS of each kind are kept. With Postgres the copy is a SQLite
    file too, so any backup can be opened, or restored, as data/shelf.db.
    """
    if GUEST_DB.get() is not None:
        return None  # a guest's request must never copy or prune the owner's backups
    if not POSTGRES and not DB_PATH.exists():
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
    if POSTGRES:
        if not _pg_to_sqlite(dest):
            return None  # no shelf in Postgres yet
    else:
        _copy_db(DB_PATH, dest)
    for old in sorted(BACKUP_DIR.glob(pattern))[:-KEEP_BACKUPS]:
        old.unlink(missing_ok=True)
    return dest


async def backup_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(backup_db)
            await asyncio.to_thread(cleanup_guests)
        except (OSError, *DatabaseError) as err:
            print(f"shelf: daily backup failed: {err}", flush=True)
        await asyncio.sleep(BACKUP_CHECK_SECONDS)


def _seed(conn) -> None:
    """Merge the seed list in: new seed titles appear, existing state is kept."""
    conn.executemany(
        "INSERT INTO books (title, author, series, year, updated_at) "
        "SELECT ?, ?, ?, ?, ? WHERE NOT EXISTS ("
        "SELECT 1 FROM seed_skip WHERE title = ? AND author = ? AND series = ?) "
        "ON CONFLICT (title, author, series) DO NOTHING",
        [(b[0], b[1], b[2], b[3], now(), b[0], b[1], b[2]) for b in SEED_BOOKS],
    )


def copy_sqlite_into_postgres(conn) -> int:
    """Copy the shelf from DB_PATH into an empty Postgres database, once.

    The SQLite file is opened read-only and never changed. Returns the number
    of books copied; raises (so nothing is saved) if the counts don't match, or
    if the shelf already moved and Postgres has lost it (see MOVED_MARKER).
    """
    if conn.execute("SELECT 1 FROM books LIMIT 1").fetchone():
        return 0
    if MOVED_MARKER.exists():
        raise RuntimeError(
            f"Postgres has no books, but the shelf already moved there ({MOVED_MARKER}). "
            f"{DB_PATH.name} is older than your shelf, so it is not copied again. "
            "Point DATABASE_URL at the right database, or restore a backup: see "
            "'If something goes wrong' in the README."
        )
    if not DB_PATH.exists():
        return 0
    source = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    try:
        tables = {r["name"] for r in source.execute("SELECT name FROM sqlite_master")}
        if "books" not in tables:
            return 0
        present = {r["name"] for r in source.execute("PRAGMA table_info(books)")}
        cols = [c for c in COLUMNS if c in present]  # older shelves lack newer columns
        books = source.execute(f"SELECT {', '.join(cols)} FROM books").fetchall()
        skips = (
            source.execute("SELECT title, author, series FROM seed_skip").fetchall()
            if "seed_skip" in tables
            else []
        )
        deletions = (  # older shelves have no deletion records
            source.execute(
                "SELECT title, author, series, deleted_at FROM sync_deletions"
            ).fetchall()
            if "sync_deletions" in tables
            else []
        )
    finally:
        source.close()
    conn.executemany(
        f"INSERT INTO books ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        [tuple(b) for b in books],
    )
    conn.executemany(
        "INSERT INTO seed_skip (title, author, series) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
        [tuple(s) for s in skips],
    )
    conn.executemany(
        "INSERT INTO sync_deletions (title, author, series, deleted_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT DO NOTHING",
        [tuple(d) for d in deletions],
    )
    # New books must get ids after the copied ones.
    conn.execute(
        "SELECT setval(pg_get_serial_sequence('books', 'id'), "
        "(SELECT COALESCE(MAX(id), 0) + 1 FROM books), false)"
    )
    copied = conn.execute("SELECT COUNT(*) AS n FROM books").fetchone()["n"]
    if copied != len(books):
        raise RuntimeError(f"copied {copied} of {len(books)} books into Postgres; stopping")
    print(f"shelf: copied {copied} books from {DB_PATH} into Postgres", flush=True)
    return copied


def _mark_moved(copied: int) -> None:
    MOVED_MARKER.write_text(
        f"{now()}: copied {copied} books from {DB_PATH.name} into Postgres.\n"
        f"Since then {DB_PATH.name} is not updated: the shelf lives in Postgres, with\n"
        "daily copies in backups/. Delete this file only when restoring a backup\n"
        "into an empty Postgres database (see the README).\n"
    )


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if POSTGRES:
        with db() as conn:
            conn.execute(POSTGRES_SCHEMA)
            conn.execute(SEED_SKIP_SCHEMA)
            conn.execute(SYNC_DELETIONS_SCHEMA)
            copied = copy_sqlite_into_postgres(conn)
            _seed(conn)
        if copied:  # written only once the copy is saved
            _mark_moved(copied)
        return
    with db() as conn:
        conn.execute(SQLITE_SCHEMA)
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
        conn.execute(SEED_SKIP_SCHEMA)
        conn.execute(SYNC_DELETIONS_SCHEMA)
        _seed(conn)


def row_to_dict(row) -> dict:
    d = dict(row)
    # The rating column has INTEGER affinity, so SQLite stores 4.25 as REAL
    # and 4.0 as 4; both come back as plain numbers.
    for key in ("owned", "wishlist", "cover_checked", "pages_checked", "custom"):
        d[key] = bool(d[key])
    return d


def get_book(conn, book_id: int) -> dict:
    row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Book not found")
    return row_to_dict(row)


def remember_seed_removed(conn, book: dict) -> None:
    """Record a starter book's original key so init_db does not re-add it."""
    conn.execute(
        "INSERT INTO seed_skip (title, author, series) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
        (book["title"], book["author"], book["series"]),
    )


def remember_deleted(conn, book: dict) -> None:
    """Keep a deletion record so syncing phones remove the book too."""
    conn.execute(
        "INSERT INTO sync_deletions (title, author, series, deleted_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (title, author, series) DO UPDATE SET deleted_at = excluded.deleted_at",
        (book["title"], book["author"], book["series"], now()),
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
    notes: str = Field(default="", max_length=10_000)  # same limit as editing a book
    language: Language | None = None
    pages: int | None = Field(default=None, gt=0, le=100_000)
    cover_choice: int | None = Field(default=None, gt=0)
    acquired_at: str | None = Field(default=None, max_length=64)

    # Same rule as BookIn: blank titles/authors are rejected, not imported.
    _strip_text = field_validator("title", "author", mode="before")(_strip)
    _check_year = field_validator("year")(_check_year)

    @field_validator("acquired_at")
    @classmethod
    def _check_acquired_at(cls, value):
        if value is not None:
            try:
                datetime.fromisoformat(value)
            except ValueError as err:
                raise ValueError("acquired_at must be an ISO date") from err
        return value


class SeedKey(BaseModel):
    title: str = Field(max_length=300)
    author: str = Field(max_length=200)
    series: Series


class ImportBundle(BaseModel):
    """The backup file: the books plus the starter books the user removed or renamed."""

    books: list[ImportItem]
    removed_seeds: list[SeedKey] = Field(default_factory=list, max_length=10_000)


# ------------------------------------------------------------------ guests
#
# A friend with an access code gets a private, empty shelf in its own SQLite
# file under data/guests/ for 24 hours. A signed cookie picks the file; the
# owner's shelf (data/shelf.db or Postgres) and data/backups are never read,
# written or deleted by any of this. Set SHELF_OWNER_TOKEN to also require
# the owner to sign in, so that visitors without a session see no shelf at all.

GUEST_DIR = DB_PATH.parent / "guests"
GUEST_HOURS = 24
GUEST_CODE_DAYS = 7
COOKIE = "shelf_session"
OWNER_TOKEN = os.environ.get("SHELF_OWNER_TOKEN", "").strip()
GUEST_ID = re.compile(r"^[0-9]{10}-[0-9a-f]{32}$")
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _secret() -> bytes:
    GUEST_DIR.mkdir(parents=True, exist_ok=True)
    path = GUEST_DIR / "secret"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    return path.read_text().strip().encode()


def _sign(value: str) -> str:
    return hmac.new(_secret(), value.encode(), hashlib.sha256).hexdigest()


def _cookie_value(kind_id: str) -> str:
    return f"{kind_id}.{_sign(kind_id)}"


def _read_cookie(raw: str | None) -> str | None:
    """The signed value inside a cookie, or None if it was not signed by us."""
    if not raw or "." not in raw:
        return None
    value, _, sig = raw.rpartition(".")
    return value if hmac.compare_digest(sig, _sign(value)) else None


def _codes_path() -> Path:
    return GUEST_DIR / "codes.json"


def _load_codes() -> dict[str, int]:
    try:
        return json.loads(_codes_path().read_text())
    except (OSError, ValueError):
        return {}


def create_guest_code(days: int = GUEST_CODE_DAYS) -> str:
    """Make an access code that can start guest shelves for `days` days."""
    GUEST_DIR.mkdir(parents=True, exist_ok=True)
    now_s = int(time.time())
    codes = {c: e for c, e in _load_codes().items() if e > now_s}
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(10))
    codes[code] = now_s + days * 86400
    tmp = _codes_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(codes))
    tmp.replace(_codes_path())
    return code


def cleanup_guests() -> int:
    """Delete expired guest shelves. Only files named like a guest id are touched."""
    if not GUEST_DIR.exists():
        return 0
    removed = 0
    for path in GUEST_DIR.glob("*.db"):
        if GUEST_ID.match(path.stem) and int(path.stem[:10]) < time.time():
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(f"{path}{suffix}").unlink(missing_ok=True)
            removed += 1
    return removed


def _start_guest() -> str:
    guest_id = f"{int(time.time()) + GUEST_HOURS * 3600:010d}-{secrets.token_hex(16)}"
    conn = sqlite3.connect(GUEST_DIR / f"{guest_id}.db")  # empty: no starter books
    try:
        conn.executescript(SQLITE_SCHEMA + ";" + SEED_SKIP_SCHEMA + ";" + SYNC_DELETIONS_SCHEMA)
        conn.commit()
    finally:
        conn.close()
    return guest_id


class AccessCode(BaseModel):
    code: str = Field(min_length=1, max_length=100)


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


@app.middleware("http")
async def sessions(request: Request, call_next):
    """Point guests at their own shelf; keep everyone else out of the owner's."""
    path = request.url.path
    raw = request.cookies.get(COOKIE)
    value = _read_cookie(raw)
    reset = None
    if value and value.startswith("g-"):
        guest_id = value[2:]
        file = GUEST_DIR / f"{guest_id}.db"
        if GUEST_ID.match(guest_id) and int(guest_id[:10]) > time.time() and file.exists():
            reset = GUEST_DB.set(file)
        elif path.startswith("/api/") and path != "/api/session":
            return JSONResponse({"detail": "Your guest session has ended"}, status_code=401)
        else:
            value = None  # expired: treated like no session
            raw = None
    owner = value == "owner"
    if (
        OWNER_TOKEN
        and not owner
        and GUEST_DB.get() is None
        and path.startswith("/api/")
        and path not in ("/api/session", "/api/sync")  # /api/sync checks the bearer token itself
    ):
        return JSONResponse({"detail": "Enter your access code"}, status_code=401)
    try:
        return await call_next(request)
    finally:
        if reset is not None:
            GUEST_DB.reset(reset)


@app.get("/api/session")
def session_info() -> dict:
    return {"guest": GUEST_DB.get() is not None, "locked": bool(OWNER_TOKEN)}


@app.post("/api/session")
def start_session(body: AccessCode, response: Response) -> dict:
    code = body.code.strip()
    if OWNER_TOKEN and hmac.compare_digest(code.encode(), OWNER_TOKEN.encode()):
        response.set_cookie(
            COOKIE, _cookie_value("owner"), max_age=365 * 86400, httponly=True, samesite="lax"
        )
        return {"guest": False}
    expires = _load_codes().get(code.upper())
    if not expires or expires <= time.time():
        raise HTTPException(403, "That access code is not valid")
    if POSTGRES:
        raise HTTPException(503, "Guest access is not available with Postgres")
    cleanup_guests()
    guest_id = _start_guest()
    response.set_cookie(
        COOKIE,
        _cookie_value(f"g-{guest_id}"),
        max_age=GUEST_HOURS * 3600,
        httponly=True,
        samesite="lax",
    )
    return {"guest": True, "hours": GUEST_HOURS}


@app.delete("/api/session", status_code=204, response_class=Response)
def end_session(response: Response):
    response.delete_cookie(COOKIE)


@app.get("/api/books")
def list_books() -> list[dict]:
    with db() as conn:
        rows = conn.execute(f"SELECT * FROM books ORDER BY {BY_AUTHOR_TITLE}").fetchall()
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
        rows = conn.execute(
            f"SELECT id, title, author, series FROM books ORDER BY {BY_AUTHOR_TITLE}"
        )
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
        # SQLite's lower() only folds A-Z, so compare with casefold() in Python.
        rows = conn.execute(
            "SELECT title, author FROM books WHERE series = ?", (book.series,)
        ).fetchall()
        title, author = book.title.casefold(), book.author.casefold()
        if any(r["title"].casefold() == title and r["author"].casefold() == author for r in rows):
            raise HTTPException(409, "That book is already on the list")
        try:
            new_id = conn.execute(
                "INSERT INTO books (title, author, series, year, custom, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?) RETURNING id",
                (book.title.strip(), book.author.strip(), book.series, book.year, now()),
            ).fetchone()["id"]
        except IntegrityError as err:
            raise HTTPException(409, "That book is already on the list") from err
        conn.execute(
            "DELETE FROM sync_deletions WHERE title = ? AND author = ? AND series = ?",
            (book.title.strip(), book.author.strip(), book.series),
        )
        return get_book(conn, new_id)


@app.patch("/api/books/{book_id}")
def update_book(book_id: int, patch: BookPatch) -> dict:
    changes = patch.model_dump(exclude_unset=True)
    # year and language may be cleared; every other field is NOT NULL.
    nulls = [k for k, v in changes.items() if v is None and k not in NULLABLE_FIELDS]
    if nulls:
        raise HTTPException(422, f"Fields cannot be null: {', '.join(nulls)}")
    with db() as conn:
        current = get_book(conn, book_id)
        # Edit details always sends pages; an unchanged value is not a hand edit.
        if "pages" in changes and changes["pages"] == current["pages"]:
            del changes["pages"]
        if not changes:
            return current
        if not current["custom"] and any(
            k in changes and changes[k] != current[k] for k in ("title", "author", "series")
        ):
            remember_seed_removed(conn, current)
        if any(k in changes and changes[k] != current[k] for k in ("title", "author", "series")):
            remember_deleted(conn, current)  # the old key is gone for syncing phones
        if changes.get("owned") and not current["owned"]:
            if "acquired_at" not in changes:  # Undo supplies the original date
                changes["acquired_at"] = now()
            if "wishlist" not in changes:  # Undo may restore owned and wishlisted
                changes["wishlist"] = False  # owning it takes it off the wishlist
        if changes.get("owned") is False:
            changes["acquired_at"] = None
        # Edit details always sends title and author; only a real change is a rename.
        if any(k in changes and changes[k] != current[k] for k in ("title", "author")):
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
        except IntegrityError as err:
            raise HTTPException(
                409, "Another book already has that title, author and series"
            ) from err
        updated = get_book(conn, book_id)
        if not updated["custom"]:
            # Renamed back to a starter key: it is on the shelf again, so it is no
            # longer a removed starter (only the skip entry goes, never a book).
            conn.execute(
                "DELETE FROM seed_skip WHERE title = ? AND author = ? AND series = ?",
                (updated["title"], updated["author"], updated["series"]),
            )
        conn.execute(
            "DELETE FROM sync_deletions WHERE title = ? AND author = ? AND series = ?",
            (updated["title"], updated["author"], updated["series"]),
        )
        return updated


@app.delete("/api/books/{book_id}", status_code=204, response_class=Response)
def delete_book(book_id: int):
    with db() as conn:
        book = get_book(conn, book_id)
        if not book["custom"]:
            remember_seed_removed(conn, book)
        remember_deleted(conn, book)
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
        # A cover the user picked while the lookup ran (cover_choice set) always wins.
        conn.execute(
            "UPDATE books SET "
            "cover_url = CASE WHEN cover_choice IS NULL THEN ? ELSE cover_url END, "
            "cover_checked = 1, "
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
COVER_CACHE_SECONDS = 600
COVER_CACHE_MAX = 200
# Open Library's edition lists by (title, author): (fetched at, entries). Kept in
# memory only; a rename changes the key, so it is never served stale.
_edition_cache: dict[tuple[str, str], tuple[float, list]] = {}


def _cache_editions(key: tuple[str, str], entries: list) -> None:
    """Remember one book's edition list; drop expired lists and keep at most COVER_CACHE_MAX."""
    now = time.monotonic()
    for old in [k for k, (at, _) in _edition_cache.items() if now - at >= COVER_CACHE_SECONDS]:
        del _edition_cache[old]
    _edition_cache.pop(key, None)
    while len(_edition_cache) >= COVER_CACHE_MAX:
        del _edition_cache[next(iter(_edition_cache))]  # oldest first: dicts keep insertion order
    _edition_cache[key] = (now, entries)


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
    cache_key = (book["title"], book["author"])
    cached = _edition_cache.get(cache_key)
    if cached and time.monotonic() - cached[0] < COVER_CACHE_SECONDS:
        entries = cached[1]
    else:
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

                async def editions(work: dict) -> list:
                    r = await client.get(
                        f"{OPEN_LIBRARY}{work['key']}/editions.json", params={"limit": 1000}
                    )
                    r.raise_for_status()
                    return r.json().get("entries", [])

                # The works' edition lists are independent: fetch them together.
                lists = await asyncio.gather(
                    *(editions(w) for w in (docs[:1] + same)[:MAX_COVER_WORKS])
                )
                entries = [e for part in lists for e in part]
        except (httpx.HTTPError, ValueError, KeyError) as err:
            raise HTTPException(502, "Couldn't reach Open Library. Try again in a moment.") from err
        _cache_editions(cache_key, entries)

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
        # Starter books the user only edited (year, title, author, series) differ
        # from their starter entry; include those too, so the edits survive a restore.
        seed = {(t, a, sr): y for t, a, sr, y in SEED_BOOKS}
        have = {(r["title"], r["author"], r["series"]) for r in rows}
        edited = [
            r
            for r in conn.execute(
                "SELECT title, author, series, year, owned, wishlist, read_state, rating, "
                "notes, language, pages, cover_choice, acquired_at FROM books"
            ).fetchall()
            if (r["title"], r["author"], r["series"]) not in have
            and seed.get((r["title"], r["author"], r["series"]), object()) != r["year"]
        ]
        rows = [*rows, *edited]
        skipped = conn.execute("SELECT title, author, series FROM seed_skip").fetchall()
    return {
        "exported_at": now(),
        "books": [
            {**dict(r), "owned": bool(r["owned"]), "wishlist": bool(r["wishlist"])} for r in rows
        ],
        "removed_seeds": sorted(
            ({"title": r["title"], "author": r["author"], "series": r["series"]} for r in skipped),
            key=lambda k: (k["series"], k["author"], k["title"]),
        ),
    }


@app.post("/api/import")
def import_books(body: list[ImportItem] | ImportBundle) -> dict:
    """Restore a backup: either the plain list of books or the full export object."""
    items, removed = (body, []) if isinstance(body, list) else (body.books, body.removed_seeds)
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
                "UPDATE books SET year = COALESCE(?, year), owned = ?, wishlist = ?, "
                "read_state = ?, rating = ?, notes = ?, language = ?, pages = COALESCE(?, pages), "
                "acquired_at = ?, "
                "updated_at = ? "
                "WHERE title = ? AND author = ? AND series = ?",
                (
                    it.year,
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
        # Starter books the backup says were removed or renamed stay gone. Only a
        # starter row nobody touched is deleted; anything with user data is kept.
        restored = {(it.title, it.author, it.series) for it in items}
        for key in removed:
            k = (key.title, key.author, key.series)
            conn.execute(
                "INSERT INTO seed_skip (title, author, series) VALUES (?, ?, ?) "
                "ON CONFLICT DO NOTHING",
                k,
            )
            if k in restored:
                continue
            conn.execute(
                "DELETE FROM books WHERE title = ? AND author = ? AND series = ? "
                "AND custom = 0 AND owned = 0 AND wishlist = 0 AND rating = 0 "
                "AND read_state = 'unread' AND notes = '' AND language IS NULL "
                "AND pages IS NULL AND cover_choice IS NULL",
                k,
            )
    return {"imported": imported}


# ---------------------------------------------------------------- sync
#
# The iPhone app keeps its own shelf and syncs with this one. Books are matched
# by (title, author, series). The most recent change wins. A removed book is
# kept in sync_deletions so it does not come back. Nothing is ever deleted
# without a deletion record, and an empty push changes nothing.

SYNC_BACKUP_ABOVE = 50  # back the shelf up first when a push has more entries than this
SYNC_FIELDS = (
    "title", "author", "series", "year", "owned", "wishlist", "read_state", "rating", "notes",
    "language", "pages", "cover_choice", "cover_url", "acquired_at", "custom", "updated_at",
)  # fmt: skip


def require_owner_token(request: Request) -> None:
    if GUEST_DB.get() is not None:
        raise HTTPException(403, "Guests cannot sync")
    if not OWNER_TOKEN:
        raise HTTPException(503, "Sync is off: set SHELF_OWNER_TOKEN to turn it on")
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        token.strip().encode(), OWNER_TOKEN.encode()
    ):
        raise HTTPException(401, "Missing or wrong token", headers={"WWW-Authenticate": "Bearer"})


def _moment(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _check_moment(value):
    try:
        _moment(value)
    except ValueError as err:
        raise ValueError("must be an ISO date and time") from err
    return value


class SyncBook(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    author: str = Field(min_length=1, max_length=200)
    series: Series
    year: int | None = None
    owned: bool = False
    wishlist: bool = False
    read_state: ReadState = "unread"
    rating: float = Field(default=0, ge=0, le=5, multiple_of=0.25)
    notes: str = Field(default="", max_length=10_000)
    language: Language | None = None
    pages: int | None = Field(default=None, gt=0, le=100_000)
    cover_choice: int | None = Field(default=None, gt=0)
    acquired_at: str | None = Field(default=None, max_length=64)
    updated_at: str = Field(max_length=64)  # when the phone last changed this book

    _strip_text = field_validator("title", "author", mode="before")(_strip)
    _check_year = field_validator("year")(_check_year)
    _check_updated = field_validator("updated_at")(_check_moment)

    @field_validator("acquired_at")
    @classmethod
    def _check_acquired_at(cls, value):
        return value if value is None else _check_moment(value)


class SyncDeletion(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    author: str = Field(min_length=1, max_length=200)
    series: Series
    deleted_at: str = Field(max_length=64)

    _strip_text = field_validator("title", "author", mode="before")(_strip)
    _check_deleted = field_validator("deleted_at")(_check_moment)


class SyncPush(BaseModel):
    books: list[SyncBook] = Field(default_factory=list, max_length=20_000)
    deletions: list[SyncDeletion] = Field(default_factory=list, max_length=20_000)


def _untouched_starter(book: dict, seed: dict) -> bool:
    return (
        not book["custom"]
        and seed.get((book["title"], book["author"], book["series"]), object()) == book["year"]
        and not (book["owned"] or book["wishlist"] or book["rating"] or book["notes"])
        and book["read_state"] == "unread"
        and book["language"] is None
        and book["pages"] is None
        and book["cover_choice"] is None
        and book["acquired_at"] is None
    )


@app.get("/api/sync", dependencies=[Depends(require_owner_token)])
def sync_pull(since: str | None = Query(default=None, max_length=64)) -> dict:
    """Books and deletions changed after `since`, plus the server time to send next time."""
    if since:
        try:
            _moment(since)
        except ValueError as err:
            raise HTTPException(422, "since must be an ISO date and time") from err
    server_time = now()
    with db() as conn:
        # Unchanged starter books have no updated_at: the phone has the same list.
        books = [
            {k: v for k, v in row_to_dict(r).items() if k in SYNC_FIELDS}
            for r in conn.execute(
                f"SELECT * FROM books WHERE updated_at IS NOT NULL ORDER BY {BY_AUTHOR_TITLE}"
            ).fetchall()
        ]
        deletions = [
            dict(r)
            for r in conn.execute(
                "SELECT title, author, series, deleted_at FROM sync_deletions "
                "ORDER BY deleted_at, title"
            ).fetchall()
        ]
    if since:
        cut = _moment(since)
        books = [b for b in books if _moment(b["updated_at"]) > cut]
        deletions = [d for d in deletions if _moment(d["deleted_at"]) > cut]
    else:  # a first sync: the phone has the starter list already, so skip untouched ones
        seed = {(t, a, sr): y for t, a, sr, y in SEED_BOOKS}
        books = [b for b in books if not _untouched_starter(b, seed)]
    return {"server_time": server_time, "books": books, "deletions": deletions}


@app.post("/api/sync", dependencies=[Depends(require_owner_token)])
def sync_push(body: SyncPush) -> dict:
    """Apply the phone's changes: newest change wins, deletions only with a record."""
    server_time = now()
    if not body.books and not body.deletions:
        return {"server_time": server_time, "applied": 0, "deleted": 0, "skipped": 0}
    if len(body.books) + len(body.deletions) > SYNC_BACKUP_ABOVE:
        backup_db("before-sync")  # a way back before a large push
    applied = deleted = skipped = 0
    with db() as conn:
        for it in body.books:
            key = (it.title, it.author, it.series)
            row = conn.execute(
                "SELECT updated_at FROM books WHERE title = ? AND author = ? AND series = ?", key
            ).fetchone()
            stamp = _moment(it.updated_at)
            if row is not None:
                if row["updated_at"] and _moment(row["updated_at"]) >= stamp:
                    skipped += 1  # the server's copy is newer
                    continue
            else:
                gone = conn.execute(
                    "SELECT deleted_at FROM sync_deletions "
                    "WHERE title = ? AND author = ? AND series = ?",
                    key,
                ).fetchone()
                if gone and _moment(gone["deleted_at"]) >= stamp:
                    skipped += 1  # removed here after the phone's change
                    continue
                conn.execute(
                    "INSERT INTO books (title, author, series, custom) VALUES (?, ?, ?, 1) "
                    "ON CONFLICT (title, author, series) DO NOTHING",
                    key,
                )
                conn.execute(
                    "DELETE FROM sync_deletions WHERE title = ? AND author = ? AND series = ?", key
                )
            conn.execute(
                "UPDATE books SET year = COALESCE(?, year), owned = ?, wishlist = ?, "
                "read_state = ?, rating = ?, notes = ?, language = ?, "
                "pages = COALESCE(?, pages), acquired_at = ?, updated_at = ? "
                "WHERE title = ? AND author = ? AND series = ?",
                (
                    it.year,
                    it.owned,
                    it.wishlist,
                    it.read_state,
                    it.rating,
                    it.notes,
                    it.language,
                    it.pages,
                    it.acquired_at,
                    server_time,
                    *key,
                ),
            )
            if it.cover_choice:
                conn.execute(
                    "UPDATE books SET cover_url = ?, cover_checked = 1, cover_choice = ? "
                    "WHERE title = ? AND author = ? AND series = ?",
                    (cover_url(it.cover_choice), it.cover_choice, *key),
                )
            applied += 1
        for d in body.deletions:
            key = (d.title, d.author, d.series)
            row = conn.execute(
                "SELECT custom, updated_at FROM books WHERE title = ? AND author = ? "
                "AND series = ?",
                key,
            ).fetchone()
            when = _moment(d.deleted_at)
            if row is not None:
                if row["updated_at"] and _moment(row["updated_at"]) > when:
                    skipped += 1  # changed here after the phone removed it: the change wins
                    continue
                if not row["custom"]:
                    conn.execute(
                        "INSERT INTO seed_skip (title, author, series) VALUES (?, ?, ?) "
                        "ON CONFLICT DO NOTHING",
                        key,
                    )
                conn.execute("DELETE FROM books WHERE title = ? AND author = ? AND series = ?", key)
                deleted += 1
            conn.execute(
                "INSERT INTO sync_deletions (title, author, series, deleted_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT (title, author, series) "
                "DO UPDATE SET deleted_at = excluded.deleted_at",
                (*key, server_time),
            )
    return {"server_time": server_time, "applied": applied, "deleted": deleted, "skipped": skipped}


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
