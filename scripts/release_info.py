"""Check a release tag against pyproject.toml and print what to publish.

Usage: python scripts/release_info.py <tag> [pyproject.toml]

The tag must be "v" plus the version in pyproject.toml (v0.19.1 for 0.19.1),
and [tool.shelf] must name the release. Prints key=value lines, ready to
append to $GITHUB_OUTPUT:

    version=0.19.1
    minor=0.19
    name=Odyssey
    slug=odyssey
    title=v0.19.1 · Odyssey
"""

import re
import sys
import tomllib
import unicodedata
from pathlib import Path

VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


def slugify(name: str) -> str:
    """'The Odyssey' -> 'the-odyssey': safe as a Docker image tag."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")


def release_info(tag: str, pyproject: dict) -> dict:
    version = pyproject.get("project", {}).get("version", "")
    if not VERSION.match(version):
        raise ValueError(f"pyproject.toml version '{version}' is not MAJOR.MINOR.PATCH")
    if tag != f"v{version}":
        raise ValueError(
            f"Tag '{tag}' does not match pyproject.toml version {version}: "
            f"tag the commit as v{version}, or bump the version first"
        )
    name = str(pyproject.get("tool", {}).get("shelf", {}).get("release-name", "")).strip()
    slug = slugify(name)
    if not slug:
        raise ValueError('Set the release name in pyproject.toml: [tool.shelf] release-name = "…"')
    major, minor, _ = version.split(".")
    return {
        "version": version,
        "minor": f"{major}.{minor}",
        "name": name,
        "slug": slug,
        "title": f"v{version} · {name}",
    }


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    path = Path(argv[2] if len(argv) == 3 else "pyproject.toml")
    try:
        info = release_info(argv[1], tomllib.loads(path.read_text()))
    except ValueError as err:
        print(f"::error::{err}", file=sys.stderr)
        return 1
    for key, value in info.items():
        print(f"{key}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
