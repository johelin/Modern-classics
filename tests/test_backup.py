import importlib
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Checks SQLite files and the legacy volume directly.
pytestmark = pytest.mark.sqlite_only


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    """Point the app at temporary paths; returns (main module, data dir, legacy db path)."""
    data = tmp_path / "data"
    legacy = tmp_path / "legacy" / "shelf.db"
    monkeypatch.setenv("SHELF_DB", str(data / "shelf.db"))
    monkeypatch.setenv("SHELF_LEGACY_DB", str(legacy))
    import main

    importlib.reload(main)
    return main, data, legacy


def owned_titles(db_path: Path) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        return {r[0] for r in conn.execute("SELECT title FROM books WHERE owned = 1")}
    finally:
        conn.close()


def make_shelf(main, path: Path, owned_title: str) -> None:
    """Create a seeded shelf at `path` with one owned book."""
    path.parent.mkdir(parents=True, exist_ok=True)
    original = main.DB_PATH
    main.DB_PATH = path
    try:
        main.init_db()
        with main.db() as conn:
            conn.execute("UPDATE books SET owned = 1 WHERE title = ?", (owned_title,))
    finally:
        main.DB_PATH = original


def test_first_start_creates_shelf_and_daily_backup(app_env):
    main, data, _ = app_env
    with TestClient(main.app):
        pass
    assert (data / "shelf.db").exists()
    daily = list((data / "backups").glob("shelf-????-??-??.db"))
    assert len(daily) == 1


def test_restart_backs_up_existing_shelf_before_changes(app_env):
    main, data, _ = app_env
    make_shelf(main, data / "shelf.db", "Emma")
    with TestClient(main.app):
        pass
    (backup,) = (data / "backups").glob("shelf-????-??-??.db")
    assert owned_titles(backup) == {"Emma"}


def test_only_one_daily_backup_per_day(app_env):
    main, data, _ = app_env
    make_shelf(main, data / "shelf.db", "Emma")
    first = main.backup_db()
    second = main.backup_db()
    assert first == second
    assert len(list((data / "backups").glob("*.db"))) == 1


def test_old_backups_are_pruned_to_keep_14(app_env):
    main, data, _ = app_env
    make_shelf(main, data / "shelf.db", "Emma")
    backups = data / "backups"
    backups.mkdir(parents=True)
    for day in range(1, 21):
        (backups / f"shelf-2020-01-{day:02d}.db").write_bytes(b"old")
    main.backup_db()
    daily = sorted(p.name for p in backups.glob("shelf-????-??-??.db"))
    assert len(daily) == main.KEEP_BACKUPS
    assert "shelf-2020-01-01.db" not in daily  # oldest went first


def test_import_makes_a_backup_first(app_env):
    main, data, _ = app_env
    with TestClient(main.app) as client:
        book = client.get("/api/books").json()[0]
        client.patch(f"/api/books/{book['id']}", json={"owned": True})
        item = {"title": book["title"], "author": book["author"], "series": book["series"]}
        assert client.post("/api/import", json=[item]).status_code == 200
    (before,) = (data / "backups").glob("shelf-*-before-import.db")
    assert owned_titles(before) == {book["title"]}  # state from before the import


def test_shelf_is_copied_from_the_old_volume_once(app_env):
    main, data, legacy = app_env
    make_shelf(main, legacy, "Stoner")
    with TestClient(main.app) as client:
        owned = [b["title"] for b in client.get("/api/books").json() if b["owned"]]
    assert owned == ["Stoner"]
    assert owned_titles(legacy) == {"Stoner"}  # the old copy is left untouched


def test_existing_shelf_is_never_overwritten_by_the_old_volume(app_env):
    main, data, legacy = app_env
    make_shelf(main, data / "shelf.db", "Emma")
    make_shelf(main, legacy, "Stoner")
    with TestClient(main.app) as client:
        owned = [b["title"] for b in client.get("/api/books").json() if b["owned"]]
    assert owned == ["Emma"]
