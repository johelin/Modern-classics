import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from release_info import release_info, slugify  # noqa: E402

PYPROJECT = {"project": {"version": "0.19.1"}, "tool": {"shelf": {"release-name": "Odyssey"}}}


def test_matching_tag_gives_everything_to_publish():
    assert release_info("v0.19.1", PYPROJECT) == {
        "version": "0.19.1",
        "minor": "0.19",
        "name": "Odyssey",
        "slug": "odyssey",
        "title": "v0.19.1 · Odyssey",
    }


@pytest.mark.parametrize("tag", ["v0.19.0", "0.19.1", "v0.19.1-rc1", "release"])
def test_tag_must_match_the_version(tag):
    with pytest.raises(ValueError, match="does not match"):
        release_info(tag, PYPROJECT)


def test_release_name_is_required():
    with pytest.raises(ValueError, match="release-name"):
        release_info("v0.19.1", {"project": {"version": "0.19.1"}})


def test_version_must_be_plain_semver():
    with pytest.raises(ValueError, match="MAJOR.MINOR.PATCH"):
        release_info("v1.0", {"project": {"version": "1.0"}, **PYPROJECT["tool"]})


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("Odyssey", "odyssey"),
        ("The Brothers Karamazov", "the-brothers-karamazov"),
        ("Madame Bovary!", "madame-bovary"),
        ("Les Misérables", "les-miserables"),
        ("Nineteen Eighty-Four", "nineteen-eighty-four"),
    ],
)
def test_release_names_become_docker_tags(name, slug):
    assert slugify(name) == slug


def test_repo_release_name_and_version_are_valid():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    version = pyproject["project"]["version"]
    info = release_info(f"v{version}", pyproject)
    assert info["name"] and info["slug"]


def test_script_prints_github_outputs_and_fails_on_a_wrong_tag():
    script = str(ROOT / "scripts" / "release_info.py")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    ok = subprocess.run([sys.executable, script, f"v{version}"], capture_output=True, text=True)
    assert ok.returncode == 0
    assert f"version={version}" in ok.stdout.splitlines()
    bad = subprocess.run([sys.executable, script, "v9.9.9"], capture_output=True, text=True)
    assert bad.returncode == 1 and "::error::" in bad.stderr
