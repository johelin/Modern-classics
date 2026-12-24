"""The Docker healthcheck must work when SHELF_OWNER_TOKEN is set (BUG-20261223-3)."""

import importlib
import re
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def test_healthcheck_url_answers_200_without_a_session(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELF_DB", str(tmp_path / "shelf.db"))
    monkeypatch.setenv("SHELF_OWNER_TOKEN", "tok")
    import main

    importlib.reload(main)
    line = next(ln for ln in (ROOT / "Dockerfile").read_text().splitlines() if "HEALTHCHECK" in ln)
    path = re.search(r"http://127\.0\.0\.1:8000(/[^']*)", line)[1]
    with TestClient(main.app) as client:
        assert client.get("/api/books").status_code == 401  # why /api/books was wrong
        assert client.get(path).status_code == 200
