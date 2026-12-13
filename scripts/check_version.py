"""Fail unless this branch's version is a higher semantic version than main's.

Usage: python scripts/check_version.py <base pyproject.toml> <head pyproject.toml>
A missing base file (main has no version yet) counts as passing.
"""

import re
import sys
import tomllib
from pathlib import Path

SEMVER = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


def parse(version: str) -> tuple:
    m = SEMVER.match(version)
    if not m:
        sys.exit(f"'{version}' is not a valid semantic version (MAJOR.MINOR.PATCH)")
    major, minor, patch, pre = m.groups()
    # Per semver, a pre-release sorts before the release; compare its parts in order.
    pre_key = (
        tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split("."))
        if pre
        else None
    )
    return (int(major), int(minor), int(patch)), pre_key


def greater(a: str, b: str) -> bool:
    (core_a, pre_a), (core_b, pre_b) = parse(a), parse(b)
    if core_a != core_b:
        return core_a > core_b
    if pre_a == pre_b:
        return False
    if pre_a is None:
        return True  # 1.0.0 > 1.0.0-rc.1
    if pre_b is None:
        return False
    return pre_a > pre_b


def read_version(path: Path) -> str:
    return tomllib.loads(path.read_text())["project"]["version"]


def main() -> None:
    base_path, head_path = map(Path, sys.argv[1:3])
    head = read_version(head_path)
    parse(head)
    if not base_path.exists():
        print(f"main has no version yet; {head} is accepted")
        return
    base = read_version(base_path)
    if not greater(head, base):
        sys.exit(f"Version {head} must be higher than main's {base}. Bump it in pyproject.toml.")
    print(f"Version bumped: {base} -> {head}")


if __name__ == "__main__":
    main()
