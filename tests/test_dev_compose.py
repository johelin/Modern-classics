"""The dev compose file must never share anything with the real shelf."""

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


def test_dev_runs_a_published_image_and_never_builds():
    assert values(DEV, "image") and not values(DEV, "build")


def test_dev_has_its_own_project_container_port_and_data():
    assert values(DEV, "name") == {"shelf-dev"} and values(MAIN, "name") == {"modern-classics"}
    assert values(DEV, "container_name").isdisjoint(values(MAIN, "container_name"))
    assert ports(DEV) == {"8081"} and ports(DEV).isdisjoint(ports(MAIN))
    assert mounts(DEV) == {"./data-dev"}
    assert mounts(DEV).isdisjoint(mounts(MAIN))


def test_dev_data_folder_is_kept_out_of_git_and_images():
    assert "data-dev/" in (ROOT / ".gitignore").read_text().splitlines()
    assert "data-dev" in (ROOT / ".dockerignore").read_text().splitlines()
