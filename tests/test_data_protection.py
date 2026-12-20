"""Guards for the shelf's data (FEAT-20261218-3).

The live shelf is in Postgres (data-postgres/, or data-dev-postgres/ in dev).
data/shelf.db is the frozen copy from before the move, data/backups holds the
backups, and data/moved-to-postgres.txt stops Shelf from starting with old data
when Postgres is empty. These tests fail if any of that protection is removed.
"""

import importlib
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

COMPOSE = (ROOT / "docker-compose.yml").read_text()
DEV = (ROOT / "docker-compose.dev.yml").read_text()
MAIN_PY = (ROOT / "main.py").read_text()

# Where the app, CI and helper scripts could run commands.
CODE_FILES = [
    ROOT / "main.py",
    ROOT / "goodreads.py",
    ROOT / "Dockerfile",
    *sorted((ROOT / "scripts").glob("*.py")),
    *sorted((ROOT / ".github" / "workflows").glob("*.yml")),
]


def mounts(text: str) -> set[str]:
    return set(re.findall(r'^\s*- "?(\./[^"\s:]+:/[^"\s]*)"?\s*$', text, re.M))


# ---------------------------------------------------------- bind mounts


def test_production_keeps_its_data_folders_as_bind_mounts():
    assert "./data:/data" in mounts(COMPOSE)
    assert "./data-postgres:/var/lib/postgresql/data" in mounts(COMPOSE)


def test_dev_keeps_its_data_folders_as_bind_mounts():
    assert "./data-dev:/data" in mounts(DEV)
    assert "./data-dev-postgres:/var/lib/postgresql/data" in mounts(DEV)


def test_production_data_mounts_are_writable_not_replaced_by_volumes():
    # A named volume could be removed by a Docker command; the folders cannot.
    assert not re.search(r"^\s*- (data|data-postgres|postgres-data):", COMPOSE, re.M)
    assert not re.search(r"^\s*- (data-dev|data-dev-postgres):", DEV, re.M)
    assert "tmpfs" not in COMPOSE and "tmpfs" not in DEV


def test_production_and_dev_never_share_a_folder():
    assert mounts(COMPOSE).isdisjoint(mounts(DEV))


def test_data_folders_stay_out_of_git_and_the_image():
    ignored_git = (ROOT / ".gitignore").read_text().split()
    ignored_docker = (ROOT / ".dockerignore").read_text().split()
    for folder in ("data-postgres/", "data-dev-postgres/", "data/*"):
        assert folder in ignored_git
    for folder in ("data", "data-postgres", "data-dev-postgres"):
        assert folder in ignored_docker


# ---------------------------------------------------------- nothing destroys data

DESTRUCTIVE = [
    r"down\s+(-\S+\s+)*-v\b",
    r"down\s+.*--volumes",
    r"docker\s+volume\s+(rm|prune)",
    r"rm\s+-\S*r\S*f?\s+\S*data",
    r"git\s+clean",
    r"\bDROP\s+(TABLE|DATABASE|SCHEMA)\b",
    r"\bTRUNCATE\b",
    r"shutil\.rmtree|\brmtree\(",
    r"os\.(remove|unlink|rmdir)\(",
]


@pytest.mark.parametrize("path", CODE_FILES, ids=lambda p: p.name)
def test_no_code_or_ci_step_destroys_data(path):
    text = path.read_text()
    for pattern in DESTRUCTIVE:
        assert not re.search(pattern, text, re.I), f"{path.name} matches {pattern}"


def test_compose_files_do_not_suggest_destructive_commands():
    for text in (COMPOSE, DEV):
        for line in text.splitlines():
            if not line.lstrip().startswith("#"):
                continue
            assert not re.search(r"down\s+.*-v|volume\s+rm|rm\s+-rf\s+data\b|git\s+clean", line)
    # The only delete the dev file mentions is the dev-only Postgres folder.
    assert "delete the\n# data-dev-postgres folder (dev only" in DEV


def test_only_known_files_are_unlinked_by_the_app():
    """Temp files, expired guest shelves and old backups: nothing else."""
    calls = re.findall(r"^\s*(.+?)\.unlink\(", MAIN_PY, re.M)
    assert sorted(calls) == sorted(
        [
            "tmp",  # _copy_db temp file
            "tmp",  # _pg_to_sqlite temp file
            "old",  # pruning backups beyond KEEP_BACKUPS
            'Path(f"{path}{suffix}")',  # expired guest shelves only
        ]
    )


def test_the_app_deletes_rows_only_from_books_and_the_sync_log():
    tables = set(re.findall(r"DELETE FROM (\w+)", MAIN_PY))
    # seed_skip (the removed-starter list) only loses an entry when a book is
    # renamed back to its starter key; it never holds user data.
    assert "books" in tables and tables <= {"books", "sync_deletions", "seed_skip"}


def test_the_marker_is_only_checked_and_written_never_removed():
    uses = re.findall(r"MOVED_MARKER(\.\w+)?", MAIN_PY)
    assert set(uses) <= {"", ".exists", ".write_text"}
    assert ".unlink" not in "".join(uses) and ".rename" not in "".join(uses)
    # It is still written when the shelf moves, and still checked before copying in.
    assert "MOVED_MARKER.write_text" in MAIN_PY and "if MOVED_MARKER.exists()" in MAIN_PY


def test_backups_are_still_kept_and_scheduled():
    import main

    assert main.KEEP_BACKUPS >= 14
    assert "backup_loop" in MAIN_PY.split("async def lifespan")[1]


# ---------------------------------------------------------- the empty-database check


class EmptyShelf:
    """Stands in for a Postgres connection whose books table has no rows."""

    class _Cursor:
        def fetchone(self):
            return None

    def execute(self, *_args, **_kwargs):
        return self._Cursor()


@pytest.fixture
def moved_shelf(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "shelf.db").write_bytes(b"frozen copy")
    (data / "moved-to-postgres.txt").write_text("moved")
    (data / "backups").mkdir()
    (data / "backups" / "shelf-2026-01-01.db").write_bytes(b"backup")
    monkeypatch.setenv("SHELF_DB", str(data / "shelf.db"))
    import main

    importlib.reload(main)
    return main, data


def test_empty_postgres_with_the_marker_refuses_to_start(moved_shelf):
    main, data = moved_shelf
    with pytest.raises(RuntimeError, match="already moved"):
        main.copy_sqlite_into_postgres(EmptyShelf())
    # Refusing changes nothing on disk.
    assert (data / "shelf.db").read_bytes() == b"frozen copy"
    assert (data / "moved-to-postgres.txt").read_text() == "moved"
    assert (data / "backups" / "shelf-2026-01-01.db").read_bytes() == b"backup"


def test_without_the_marker_an_empty_database_is_not_refused(moved_shelf):
    main, data = moved_shelf
    (data / "moved-to-postgres.txt").unlink()
    (data / "shelf.db").unlink()  # nothing to copy either: starts empty, no error
    assert main.copy_sqlite_into_postgres(EmptyShelf()) == 0


@pytest.mark.sqlite_only  # on Postgres a new database plus the marker is refused, by design
def test_running_the_app_leaves_the_marker_and_backups_alone(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "backups").mkdir(parents=True)
    (data / "moved-to-postgres.txt").write_text("moved")
    (data / "backups" / "shelf-2026-01-01.db").write_bytes(b"backup")
    folder = tmp_path / "data-postgres"
    folder.mkdir()
    (folder / "PG_VERSION").write_text("17")
    monkeypatch.setenv("SHELF_DB", str(data / "shelf.db"))
    import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        book = c.get("/api/books").json()[0]
        c.patch(f"/api/books/{book['id']}", json={"owned": True})
        c.delete(f"/api/books/{book['id']}")
        c.post("/api/import", json=[])
    assert (data / "moved-to-postgres.txt").read_text() == "moved"
    assert (data / "backups" / "shelf-2026-01-01.db").read_bytes() == b"backup"
    assert (folder / "PG_VERSION").read_text() == "17"
