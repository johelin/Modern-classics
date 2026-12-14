"""Match a Goodreads library export (CSV) against the books on the shelf.

Goodreads has no public API any more, but "My Books → Import and export →
Export Library" gives a CSV with every book, its shelf (read,
currently-reading, to-read), the user's rating, review and owned copies.

Matching is by author and title, forgiving the usual differences: edition
notes in brackets, subtitles, accents, leading articles, punctuation and
small spelling variants (Dostoevsky / Dostoyevsky).

Applying a match never lowers what the shelf already says: a book marked
read stays read, an existing rating or note is kept.
"""

from __future__ import annotations

import csv
import html
import io
import re
import unicodedata
from difflib import SequenceMatcher

from pydantic import BaseModel, Field

STATE_RANK = {"unread": 0, "reading": 1, "read": 2}
SHELF_STATE = {"read": "read", "currently-reading": "reading"}
ARTICLES = ("the ", "a ", "an ")
TITLE_SIMILARITY = 0.9
SURNAME_SIMILARITY = 0.8
MAX_NOTES = 10_000


class NotGoodreadsCSV(ValueError):
    pass


class GoodreadsBook(BaseModel):
    title: str
    author: str
    shelf: str = ""
    rating: int = 0
    owned: bool = False
    review: str = ""


class Match(BaseModel):
    book: dict
    sources: list[GoodreadsBook] = Field(default_factory=list)

    @property
    def merged(self) -> GoodreadsBook:
        """Several Goodreads editions of one book: keep the strongest of each."""
        rank = {"read": 3, "currently-reading": 2, "to-read": 1}
        best = max(self.sources, key=lambda s: rank.get(s.shelf, 0))
        return GoodreadsBook(
            title=best.title,
            author=best.author,
            shelf=best.shelf,
            rating=max(s.rating for s in self.sources),
            owned=any(s.owned for s in self.sources),
            review=next((s.review for s in self.sources if s.review), ""),
        )


# ---------------------------------------------------------------- parsing


def _int(value: str | None) -> int:
    try:
        return int(float((value or "0").strip() or 0))
    except ValueError:
        return 0


def clean_review(text: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", text or "", flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return text.strip()[:MAX_NOTES]


def parse_csv(text: str) -> list[GoodreadsBook]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    columns = set(reader.fieldnames or [])
    if not {"Title", "Author"} <= columns:
        raise NotGoodreadsCSV(
            "That doesn't look like a Goodreads export: it needs Title and Author columns"
        )
    books = []
    for row in reader:
        title, author = (row.get("Title") or "").strip(), (row.get("Author") or "").strip()
        if not title or not author:
            continue
        books.append(
            GoodreadsBook(
                title=title,
                author=author,
                shelf=(row.get("Exclusive Shelf") or "").strip().lower(),
                rating=max(0, min(5, _int(row.get("My Rating")))),
                owned=_int(row.get("Owned Copies")) > 0,
                review=clean_review(row.get("My Review") or ""),
            )
        )
    return books


# ---------------------------------------------------------------- matching


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = text.replace("&", " and ")
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text)  # edition notes, series
    text = re.sub(r"[^\w:\s]", " ", text)  # keep ":" to split subtitles
    return re.sub(r"\s+", " ", text).strip()


def _drop_article(text: str) -> str:
    for article in ARTICLES:
        if text.startswith(article):
            return text[len(article) :]
    return text


def title_keys(title: str) -> set[str]:
    """The full title and each colon-separated part, without leading articles."""
    full = norm(title)
    parts = [full.replace(":", " ")] + full.split(":")
    return {k for p in parts if (k := _drop_article(re.sub(r"\s+", " ", p).strip()))}


def surname(author: str) -> str:
    words = norm(author).replace(":", " ").split()
    return words[-1] if words else ""


def same_author(a: str, b: str) -> bool:
    sa, sb = surname(a), surname(b)
    if not sa or not sb:
        return False
    return sa == sb or SequenceMatcher(None, sa, sb).ratio() >= SURNAME_SIMILARITY


def title_score(ours: set[str], theirs: set[str]) -> float:
    if ours & theirs:
        return 1.0
    best = 0.0
    for o in ours:
        for t in theirs:
            # "Frankenstein; or, The Modern Prometheus" -> "frankenstein or the ..."
            if t.startswith(o + " or "):
                return 0.97
            best = max(best, SequenceMatcher(None, o, t).ratio())
    return best if best >= TITLE_SIMILARITY else 0.0


def match_books(gr_books: list[GoodreadsBook], shelf: list[dict]):
    """Return (matches by book id, unmatched Goodreads books)."""
    keyed = [(b, title_keys(b["title"])) for b in shelf]
    matches: dict[int, Match] = {}
    unmatched: list[GoodreadsBook] = []
    for gr in gr_books:
        gr_keys = title_keys(gr.title)
        scored = [
            (score, book)
            for book, keys in keyed
            if same_author(book["author"], gr.author) and (score := title_score(keys, gr_keys))
        ]
        if not scored:
            unmatched.append(gr)
            continue
        # Best title first; between equal titles in two series, the one owned.
        _, book = max(scored, key=lambda sb: (sb[0], sb[1]["owned"], -sb[1]["id"]))
        matches.setdefault(book["id"], Match(book=book)).sources.append(gr)
    return matches, unmatched


# ---------------------------------------------------------------- changes


def plan_changes(book: dict, gr: GoodreadsBook) -> tuple[dict, list[str]]:
    """The update for one shelf book, and a plain description of it."""
    changes: dict = {}
    said: list[str] = []
    state = SHELF_STATE.get(gr.shelf)
    if state and STATE_RANK[state] > STATE_RANK.get(book["read_state"], 0):
        changes["read_state"] = state
        said.append("Mark as read" if state == "read" else "Mark as reading")
    if gr.rating and not book["rating"]:
        changes["rating"] = gr.rating
        said.append(f"Rate {gr.rating} ★")
    owned = book["owned"]
    if gr.owned and not owned:
        changes["owned"] = owned = True
        said.append("Add to your collection")
    if (
        gr.shelf == "to-read"
        and not owned
        and not book["wishlist"]
        and book["read_state"] == "unread"
    ):
        changes["wishlist"] = True
        said.append("Add to wishlist")
    if gr.review and not (book.get("notes") or "").strip():
        changes["notes"] = gr.review
        said.append("Copy your review into notes")
    return changes, said
