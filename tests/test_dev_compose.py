"""Production runs released images; dev never shares anything with the real shelf."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN = (ROOT / "docker-compose.yml").read_text()
DEV = (ROOT / "docker-compose.dev.yml").read_text()


def values(text: str, key: str) -> set[str]:
    return set(re.findall(rf"^\s*{key}:\s*(\S+)\s*$", text, re.M))


def mounts(text: str) -> set[str]:
    return {m.split(":")[0] for m in re.findall(r'^\s*- "?([^"\s]+:/[^"\s]*)"?\s*$', text, re.M)}


def ports(text: str) -> set[str]:
    return set(re.findall(r'^\s*- "?127\.0\.0\.1:(\d+):\d+"?\s*$', text, re.M))


def test_production_runs_the_odyssey_release_and_keeps_the_data_folder():
    assert values(MAIN, "image") == {
        "${SHELF_IMAGE:-johansson99/shelf}:${SHELF_TAG:-odyssey}",
        "postgres:17-alpine",
    }
    assert not values(MAIN, "build")
    assert mounts(MAIN) == {"./data", "./data-postgres", "shelf-data"}
    assert "shelf-data:/legacy:ro" in MAIN
    assert ports(MAIN) == {"8080"}


def test_release_name_in_production_matches_pyproject():
    name = re.search(r'^release-name = "(.+)"$', (ROOT / "pyproject.toml").read_text(), re.M)
    assert name and f":-{name[1].lower()}}}" in MAIN


def test_dev_builds_this_folder_and_can_run_a_release():
    assert values(DEV, "build") == {"."}
    assert any(":${SHELF_TAG:-latest}" in v for v in values(DEV, "image"))


def test_dev_has_its_own_project_containers_ports_and_data():
    assert values(DEV, "name") == {"shelf-dev"} and values(MAIN, "name") == {"modern-classics"}
    assert values(DEV, "container_name") == {"shelf-dev", "shelf-dev-postgres", "shelf-release"}
    assert values(DEV, "container_name").isdisjoint(values(MAIN, "container_name"))
    assert ports(DEV) == {"8081", "8082"}  # Postgres is not published
    assert mounts(DEV) == {"./data-dev", "./data-dev-postgres", "./data-release"}
    assert mounts(DEV).isdisjoint(mounts(MAIN))


def test_both_run_on_their_own_postgres():
    assert "DATABASE_URL: postgresql://" in DEV and "@postgres-dev:5432/" in DEV
    assert "DATABASE_URL: postgresql://" in MAIN and "@postgres:5432/" in MAIN
    assert values(MAIN, "container_name") == {"shelf", "shelf-postgres"}
    # Postgres is never published on a port in production either.
    assert ports(MAIN) == {"8080"}


def test_dev_data_folders_are_kept_out_of_git_and_images():
    for folder in ("data-dev", "data-release", "data-dev-postgres", "data-postgres"):
        assert f"{folder}/" in (ROOT / ".gitignore").read_text().splitlines()
        assert folder in (ROOT / ".dockerignore").read_text().splitlines()
